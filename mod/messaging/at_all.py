#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""@全体成员 —— 发送前校验(当日次数 / 主动消息额度 / 管理员身份 / 主动推送权限)+ 发送 + 记账,以及定时发送的预约与取消。

官方限制(群聊):机器人须是群管理员,每个群每个自然日只能 @全体 1 次,文本与 markdown 消息都支持。
群聊 @全体 只有新版标签一种写法,不受 config.new_at_format 开关影响。
由其他插件经 API 触发,不挂在任何对话上,只能以主动消息发出:群要开通主动推送权限,并计入每群每日主动消息上限。
预约在约定的那一天就占掉次数:当天已有预约时,其他 @全体(包括在预约时刻之前的立即发送)都按次数用完拒绝;到点由 ops.scheduler 发出。
"""

from __future__ import annotations

from datetime import datetime

from core.base.logger import get_logger, PLUGIN

from .. import helpers, identity
from . import log_attribution
from ..ops import audit, scheduler
from ..stats import metrics
from ..webui.pages import logs as page_logs

log = get_logger(PLUGIN, 'LGTBot')

# 每个群每个自然日上限 1 次
DAILY_LIMIT = 1

# 正在发 @全体 / 正在预约的群:同一个群并发两次请求时,第二次在第一次记账之前读到的当日次数还是旧的
_inflight: set = set()


class AtAllError(Exception):
    """校验没过 / 发送失败。``status`` 是给 API 的 HTTP 状态码,``code`` 是机器可读的错误码(见 webui.api.at_all)。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _check_quota(gid: str, day: str, exclude: str = '') -> None:
    """``day`` 这一天已发的(只有今天有)加上预约的达到上限就拒绝;``exclude`` 是正在执行的预约自己。"""
    today = scheduler.day_of(datetime.now().timestamp())
    used = metrics.at_all_used(gid) if day == today else 0
    reserved = scheduler.at_all_reserved(gid, day, exclude)
    if used + len(reserved) < DAILY_LIMIT:
        return
    if reserved:
        when = datetime.fromtimestamp(reserved[0]['send_at']).strftime('%H:%M:%S')
        scope = '该群今日' if day == today else f'该群 {day[5:]}'
        raise AtAllError(429, 'at_all_limit', f'{scope}已有 {when} 的 @全体成员 预约，次数已用完（每天 {DAILY_LIMIT} 次）')
    raise AtAllError(429, 'at_all_limit', f'该群今日的 @全体成员 次数已用完（每天 {DAILY_LIMIT} 次）')


async def _check_bot_state(sender, gid: str) -> None:
    """机器人须是该群管理员 / 群主,且该群开了主动推送权限。"""
    try:
        data, _err = await sender.get_group_bot_state(gid, return_error=True)
    except identity.UnknownTarget as e:
        raise AtAllError(404, 'group_unknown', '机器人还没有该群的记录，群里有人发过消息后才能发送') from e
    except Exception as e:
        log.warning(f'[@全体] 查询群 {gid} 的 bot_state 失败: {e}')
        data = None
    if not isinstance(data, dict):
        raise AtAllError(502, 'bot_state_failed', '查询机器人在该群的状态失败')
    if str(data.get('member_role') or '') not in ('admin', 'owner'):
        raise AtAllError(403, 'not_admin', '机器人不是该群管理员，无法 @全体成员')
    if not data.get('allow_proactive_msg'):
        raise AtAllError(403, 'no_push_permission', '该群未开启主动消息权限')


async def send(gid: str, content: str, reservation_id: str = '', keyboard: dict | None = None) -> dict:
    """向群 ``gid`` 发一条 @全体成员,正文是 ``content``;成功返回 ``{'used_today', 'daily_limit'}``,否则抛 AtAllError。

    ``content`` 里现成的 ``<qqbot-…>`` 标签一律拆掉:每次请求只 @ 一次全体,当日次数才对得上。
    次数与主动消息额度只看本地记账,先于 bot_state 查询,用完了就不必再打一次 QQ 接口。
    ``reservation_id`` 是定时任务执行预约时传的,算次数时不把这条预约自己算进去。
    ``keyboard`` 是 QQ 官方的完整按钮 JSON,原样放进消息体;不走 ``buttons`` 参数,那样会改写点击权限。
    """
    from .. import callbacks       # 延迟取:ACTIVE_PUSH_DAILY_LIMIT 是 config 下发后的最新值
    if gid in _inflight:
        raise AtAllError(409, 'busy', '该群上一条 @全体成员 还在发送')
    _inflight.add(gid)
    try:
        _check_quota(gid, scheduler.day_of(datetime.now().timestamp()), reservation_id)
        limit = callbacks.ACTIVE_PUSH_DAILY_LIMIT
        if limit and metrics.active_push_used(gid, False) >= limit:
            raise AtAllError(429, 'push_limit', f'该群今日的主动消息已达上限（{limit} 条）')

        sender = helpers.get_sender('')
        if sender is None:
            raise AtAllError(503, 'bot_unavailable', '没有可用的机器人')
        await _check_bot_state(sender, gid)

        md = f'{helpers.AT_EVERYONE}\n{helpers.neutralize_qq_tags(content)}'
        page_logs.log_outgoing(gid, False, md)
        try:
            with log_attribution.mark_outbound():
                ret = await sender.send_to_group(gid, md, **({'keyboard': keyboard} if keyboard else {}))
        except Exception as e:
            log.warning(f'[@全体] 发送到群 {gid} 失败: {e}')
            raise AtAllError(502, 'send_failed', '发送失败') from e
        ok, code = callbacks._send_result(ret)
        if not ok:
            log.warning(f'[@全体] 群 {gid} 的 @全体成员 被 QQ 拒绝(错误码 {code})')
            raise AtAllError(502, 'send_failed', f'QQ 拒绝了这条消息（错误码 {code}）')
        metrics.record_at_all(gid)
        metrics.record_active_push(gid, False)
        used = metrics.at_all_used(gid)
    finally:
        _inflight.discard(gid)
    log.info(f'📣 [@全体] 已向群 {gid} 发送 @全体成员(今日 {used}/{DAILY_LIMIT})')
    return {'used_today': used, 'daily_limit': DAILY_LIMIT}


async def reserve(gid: str, content: str, send_at: float, keyboard: dict | None = None) -> dict:
    """预约在 ``send_at`` 向群 ``gid`` 发 @全体成员,返回预约(带 ``id``);次数用完 / 机器人身份或权限不够时抛 AtAllError。

    先查 bot_state:身份和权限现在就不满足的预约到点也发不出去,当场拒绝;到点发送时还会再查一遍。``send_at`` 的范围由 API 校验。
    """
    if gid in _inflight:
        raise AtAllError(409, 'busy', '该群上一条 @全体成员 还在处理')
    _inflight.add(gid)
    try:
        _check_quota(gid, scheduler.day_of(send_at))
        sender = helpers.get_sender('')
        if sender is None:
            raise AtAllError(503, 'bot_unavailable', '没有可用的机器人')
        await _check_bot_state(sender, gid)
        item = scheduler.add_at_all(gid, content, send_at, audit.SRC_API, keyboard)
    finally:
        _inflight.discard(gid)
    when = datetime.fromtimestamp(send_at).strftime('%Y-%m-%d %H:%M:%S')
    audit.record('schedule', '预约 @全体成员', f'群 {gid}，{when}', src=audit.SRC_API)
    log.info(f'📣 [@全体] 已预约群 {gid} 在 {when} 发送 @全体成员')
    return item


def cancel(rid: str, src: str = audit.SRC_API) -> dict:
    """取消一条还没发出的预约并记审计,返回被取消的那条,当天的次数随之释放;不存在、已发出或正在发送时抛 AtAllError。"""
    item = scheduler.cancel_at_all(rid)
    if item is None:
        raise AtAllError(404, 'not_found', '预约不存在，或已发出、已取消')
    when = datetime.fromtimestamp(item['send_at']).strftime('%Y-%m-%d %H:%M:%S')
    audit.record('schedule', '取消 @全体预约', f'群 {item["gid"]}，{when}', src=src)
    log.info(f'📣 [@全体] 已取消群 {item["gid"]} 在 {when} 的 @全体成员 预约')
    return item
