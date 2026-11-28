#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本群数据统计 ——「数据统计群」指令与群统计订阅推送共用。

查 ``metrics.query_group_stats``,配了图床时渲染统计卡片(本群模式)上传后以 markdown 内嵌,渲染 / 上传失败回退纯文本。
订阅推送没有可回复的消息,通道同通知群(``callbacks.push_route``):有主动推送权限发主动消息,没有就用群里还剩的被动额度。
"""

from __future__ import annotations

import asyncio
import time

from core.base.logger import get_logger, PLUGIN

from .. import helpers
from ..messaging import log_attribution, uploader
from ..webui.pages import logs as page_logs
from . import metrics, stats_image

log = get_logger(PLUGIN, 'LGTBot')

# 订阅推送正文下方的退订提示
PUSH_FOOTER = '> 每日订阅推送 · 群主 / 管理员发送「取消订阅数据统计」可退订'


def _text(g: dict, elapsed: int) -> str:
    """纯文本保底:四项带增减,两个榜单各取前 3 控制消息长度。"""
    def _n(v):
        return '—' if v is None else v
    trend = g.get('trend_10d') or []
    total10 = sum(t['count'] for t in trend) if trend else None
    lines = [
        f'📈 LGT-Bot 本群数据统计 (截至{time.strftime("%H:%M")})',
        f'👤 今日活跃玩家: {_n(g.get("today_players"))} 人{helpers.delta_suffix(g.get("today_players"), g.get("yesterday_players_same_span"))}',
        f'🎮 今日对局: {_n(g.get("today_matches"))} 局{helpers.delta_suffix(g.get("today_matches"), g.get("yesterday_matches_same_span"))}',
        f'🎫 今日对局人次: {_n(g.get("attendances"))} 人次{helpers.delta_suffix(g.get("attendances"), g.get("yesterday_attendances_same_span"))}',
        f'📅 近10日对局: {_n(total10)} 局{helpers.delta_suffix(total10, g.get("prev10_matches"))}',
    ]
    games = (g.get('top_games_today') or [])[:3]
    if games:
        lines.append('🔥 今日游戏榜:')
        lines += [f'  {i}、{t["game_name"]} ({t["count"]}局)' for i, t in enumerate(games, 1)]
    players = (g.get('top_players_today') or [])[:3]
    if players:
        lines.append('👑 玩家参与榜:')
        # 昵称是用户可控文本,文本按 markdown 发送
        lines += [f'  {i}、{helpers.sanitize_md_name(p["display"])} ({p["count"]}局)' for i, p in enumerate(players, 1)]
    lines.append(f'🕒 查询耗时: {elapsed}ms')
    return '\n'.join(lines)


async def markdown(gid: str) -> str | None:
    """群 ``gid`` 今日统计的消息正文(图片 markdown 或纯文本);统计库不可用返回 None。查询与渲染都在线程池里跑。"""
    t0 = time.perf_counter()
    loop = asyncio.get_running_loop()
    g = await loop.run_in_executor(None, metrics.query_group_stats, gid)
    if not g.get('available'):
        return None
    g['group_mode'] = True
    elapsed = round((time.perf_counter() - t0) * 1000)
    if uploader.SELECTED_BACKEND:
        img = await loop.run_in_executor(None, stats_image.render_stats_image, g, f'截至 {time.strftime("%H:%M")}', elapsed)
        if img:
            url = await uploader.upload_image(img, 'lgtbot_group_stats.png', target_id=gid, target_is_uid=False)
            if url:
                w, h = uploader.get_image_size(img)
                return f'![本群数据统计 #{w}px #{h}px]({url})'
    return _text(g, elapsed)


async def push(gid: str) -> tuple[bool, str]:
    """订阅推送:把本群今日统计发到群里,返回 ``(ok, 说明)``;主动消息成功时计入当日主动消息额度。"""
    from .. import callbacks       # 延迟取:push_route 依赖 config 下发后的运行时状态
    md = await markdown(gid)
    if md is None:
        return False, '数据统计暂不可用'
    md = f'{md}\n\n{PUSH_FOOTER}'
    sender, kwargs = callbacks.push_route(gid)
    if sender is None:
        return False, '没有可用的机器人'
    page_logs.log_outgoing(gid, False, md)
    try:
        with log_attribution.mark_outbound():
            ret = await sender.send_to_group(gid, md, **kwargs)
    except Exception as e:
        log.warning(f'[订阅推送] 群 {gid} 发送失败: {e}')
        return False, f'发送失败：{e}'
    ok, code = callbacks._send_result(ret)
    if not ok:
        hint = '' if kwargs else '（本群可能未开启主动消息权限，且没有可回复的消息）'
        return False, f'QQ 拒绝了这条消息，错误码 {code}{hint}'
    if not kwargs:
        metrics.record_active_push(gid, False)
    return True, '已推送（被动回复）' if kwargs else '已推送（主动消息）'
