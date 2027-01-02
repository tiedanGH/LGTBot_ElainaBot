#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""消息派发 + INTERACTION 处理（@handler 注册入口）

模块 import 时通过装饰器把 handler 注册进框架的 _pending_handlers 列表，
随后 PluginManager 收集到本插件名下。
"""

from __future__ import annotations
import os
import re
import sys
import time
import asyncio
import functools
import threading
from datetime import date as _date, datetime

from core.plugin.decorators import handler
from core.base.logger import get_logger, PLUGIN
from core.message.event import (
    GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE, C2C_MESSAGE_CREATE,
    AT_MESSAGE_CREATE, DIRECT_MESSAGE_CREATE,
    INTERACTION_CREATE,
)
try:
    from core.plugin.decorators import on_nudge
except ImportError:         # 主框架版本较旧,没有戳一戳事件:不注册,其余照常加载
    def on_nudge(**_options):
        return lambda fn: fn

from . import state, helpers, boot, game_switch, identity
from .messaging import quota, buttons, suggestions, uploader
from .users import userinfo, nickname_review, points, shop, shop_image, titles, titles_image
from .ops import audit, scheduler
from .stats import metrics, stats_image, group_report
from .announce import urgent, notice
from .webui.pages import logs as page_logs

log = get_logger(PLUGIN, 'LGTBot')

_MENU_LOGO_PATH = os.path.join(boot.PLUGIN_DIR, '_images', 'logo_transparent_colorful.png')


async def _resolve_menu_logo() -> dict | None:
    """读取 _images/logo_transparent_colorful.png 并通过图床上传 + 23h 缓存。"""
    try:
        if not os.path.isfile(_MENU_LOGO_PATH):
            return None
        with open(_MENU_LOGO_PATH, 'rb') as f:
            data = f.read()
        return await uploader.upload_image_cached(
            data, 'menu_logo.png', cache_key='menu:logo')
    except Exception as e:
        log.debug(f'菜单 logo 解析失败: {e}')
        return None


async def _send_welcome_menu(event) -> None:
    """发出欢迎菜单回复(logo + 按钮组)。四个入口共用本函数:
      · ``lgtbot_dispatch`` 空消息分支(单独 @bot)
      · ``lgtbot_nudge`` 戳一戳机器人(经 ``lgtbot_dispatch`` 的空消息分支)
      · ``lgtbot_welcome_menu`` 接到 ``菜单`` 文本
      · ``lgtbot_welcome_menu`` 接到 ``菜单`` callback INTERACTION

    不同入口的日志标签需要区分(「空消息」「戳一戳」「菜单按钮」「菜单文本」)。
    """
    try:
        logo = await _resolve_menu_logo()
        # 「logo/标题下方,真按钮上方」内容由 buttons.MENU_HEADER_EXTRA_MD 提供。
        if logo and logo.get('url'):
            md = (f'![logo #{logo["width"]}px #{logo["height"]}px]'
                  f'({logo["url"]})\n\n'
                  + buttons.MENU_TEXT_BODY
                  + buttons.MENU_HEADER_EXTRA_MD)
        else:
            md = (buttons.MENU_TEXT_HEADER
                  + buttons.MENU_TEXT_BODY
                  + buttons.MENU_HEADER_EXTRA_MD)
        # 无主动推送资格的群才追加「全量申请」内联指令行;私信无群概念,不加
        menu_gid = event.group_id or event.channel_id or ''
        if event.is_group and menu_gid and not helpers.can_push_group(menu_gid):
            md += buttons.MENU_FULL_VOLUME_CMD_MD
        # 「紧急公告」垫在菜单最后,引用块渲染;未启用 / 文案为空时 menu_block() 返回 ''
        md += urgent.menu_block()
        await suggestions.reply(event, md, suggestions.MENU, buttons=buttons.build_menu_buttons(event.appid or ''))
        uid = event.user_id or ''
        gid = event.group_id or event.channel_id or ''
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), '[欢迎菜单]')
    except Exception as e:
        log.warning(f'菜单回复失败: {e}')

# 本插件监听的消息事件类型，适配「全量群」场景
# handler 内必须再过一道 is_at_self 闸,见 lgtbot_dispatch 第一段。
_LGT_MSG_EVENTS = frozenset({
    GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE, C2C_MESSAGE_CREATE,
    AT_MESSAGE_CREATE, DIRECT_MESSAGE_CREATE,
})


def _bound_bot_only(fn):
    """所有 handler 的第一道闸:多 bot 部署下只服务绑定 bot,其他 bot 的事件静默忽略;绑定统一 ID 时先把事件里的 ID 换成内部 ID(见 identity)。"""
    @functools.wraps(fn)
    async def gate(event, match, **kwargs):
        if not helpers.is_foreign_event(event):
            await fn(identity.localize(event), match, **kwargs)
    return gate


# ──────── 专属指令排除表 ──────────────────────────────────────────────────
# 这些指令都有专属 handler(priority > 0 且 block=True),不该再落进 LGTBot 引擎的 catch-all。
# 防线有两层:
#   ① 框架层:框架把**所有**命中的 handler 按优先级顺序全部执行,只有 block=True 的 handler 命中后才拦截后续。
#   ② 插件层:catch-all(lgtbot_dispatch / lgtbot_interaction_dispatch)派发前
#     调 _is_exclusive_command 主动跳过 —— 即便框架链语义改变,引擎也不会重复收到这些指令。
_P_QUERY_ID = r'^(?i:查询id)\s+(\S+)$'
_P_MENU     = r'^/?菜单$'
_P_MORE     = r'^/?更多功能$'
_P_NOTICE   = r'^/?(历史)?更新公告(?:\s*(\d{8})(?:\s*[-~～]\s*(\d{8}))?|\s+(\S[^\n]*?))?\s*$'
_P_TROUBLE  = r'^/?疑难解答$'
_P_ABOUT    = r'^/?关于$'
_P_RESTART  = r'^重启(?:\s+(.+))?$'
_P_PLANNED  = r'^/?计划重启(?:\s+(.+))?$'
_P_STATS    = r'^/?数据统计\s*(\S[^\n]*?)?\s*$'
_P_MATCHLIST = r'^/?赛事列表$'
_P_ADMIN_INTERRUPT = r'^%中断(?:\s+\S+)?$'
_P_SPONSOR  = r'^/?赞助支持$'
_P_TITLE    = r'^/?(?:头衔\s*(\S[^\n]*?)?|(我的)头衔)\s*$'
_P_SHOP     = r'^/?商店\s*(\S[^\n]*?)?\s*$'
_P_BACKPACK = r'^/?背包\s*(\S[^\n]*?)?\s*$'
_P_SUBSCRIBE   = r'^/?订阅统计\s*(\S[^\n]*?)?\s*$'
_P_UNSUBSCRIBE = r'^/?取消订阅(?:统计)?$'
_P_ADMIN_INTERRUPT_AT = r'^(?:@.+?\s*)?%中断(?:\s+\S+)?$'
_ADMIN_INTERRUPT_RE = re.compile(_P_ADMIN_INTERRUPT)

# 赞助功能**关闭**时 handler 会自己转发给引擎。
_EXCLUSIVE_RES = tuple(re.compile(p, re.DOTALL) for p in (
    _P_QUERY_ID, _P_MENU, _P_MORE, _P_NOTICE, _P_TROUBLE, _P_ABOUT,
    _P_RESTART, _P_PLANNED, _P_STATS, _P_MATCHLIST, _P_ADMIN_INTERRUPT,
    _P_SPONSOR, _P_TITLE, _P_SHOP, _P_BACKPACK, _P_SUBSCRIBE, _P_UNSUBSCRIBE,
))


# 「计划重启」维护模式仅拦「新建房间」类指令:新游戏 + 随机游戏。
# # 与 / 前缀都认(引擎元指令上游为 #,本插件使用 /),不带前缀的裸指令也拦。
_NEW_GAME_RE = re.compile(r'^[/#]?(新游戏|随机游戏)')

# 从「/新游戏 <游戏名> [单机/配置…]」里抓游戏名(第一个 token;lgtbot 游戏名均无空格)。
# 单机局(引擎跳过 new_game 广播、game_started 无 brief)靠这个兜底拿游戏名,
# 见 state.pending_new_game_name / callbacks.cb_match_event。「随机游戏」不含名字,不匹配。
_NEW_GAME_NAME_RE = re.compile(r'^[/#]?新游戏\s+(\S+)')

# 带游戏名的引擎指令:建房(新游戏)与查看游戏信息(规则、成就、配置);排行等战绩类指令不拦。
_GAME_NAME_CMD_RE = re.compile(r'^[/#]?(?:新游戏|规则|成就|配置)\s+(\S+)')
_RANDOM_GAME_RE = re.compile(r'^[/#]?随机游戏')


def _capture_pending_game_name(content: str, event, gid: str, uid: str) -> None:
    """派发给引擎前,把「/新游戏 X …」的游戏名记到 state.pending_new_game_name[key]。

    仅在命令确实带游戏名时记(裸「/新游戏」/「随机游戏」不记)。
    多人局最终以引擎 new_game 的 brief 为准,这份只在 current_game 为空(单机局)时兜底。
    放在屏蔽 / 计划重启闸之后调用,被拦下的命令不会污染。"""
    if event.is_group and gid:
        _remember_game_name(content, helpers.target_key(gid, False))
    elif event.is_direct and uid:
        _remember_game_name(content, helpers.target_key(uid, True))


def _remember_game_name(content: str, key: str) -> None:
    m = _NEW_GAME_NAME_RE.match(content)
    if m:
        state.pending_new_game_name[key] = m.group(1)


def _run_engine(fn, args: tuple, uid: str) -> None:
    """引擎派发线程的线程体,``args`` 第一项是消息正文。引擎在本线程同步处理指令并回调 callbacks,先把发起人记到 ``state.engine_request``:建房广播不带房主,头衔播报靠它认人。"""
    state.engine_request.uid = uid
    fn(helpers.defuse_input(args[0]), *args[1:])


# 玩家投票中断:`/中断`(可带其他参数,但 `取消` 是反向操作,不算)。
# `%中断` 是群管的强制中断,有专属 handler,不走这里。
_USER_INTERRUPT_RE = re.compile(r'^[/#]?中断(?:\s+(?!取消)\S+)?$')
# 群管发过 /中断 的标记有效期 —— 引擎回执紧随命令而来,TTL 只为让"没等到那条广播"的情形
# (全员已确定 → 直接中断,或命令被引擎报错拒绝)自然过期。
_FORCE_INTERRUPT_HINT_TTL = 60.0


def _mark_force_interrupt_hint(event, content: str, gid: str) -> None:
    """群主 / 群管理员发 ``/中断`` 时打个一次性标记。

    随后引擎那条「有玩家确定中断比赛，目前 N 人尚未确定中断…」广播会被
    ``callbacks._force_interrupt_buttons_for`` 认领,挂上「强制中断游戏」按钮。
    普通玩家发 ``/中断`` 不打标记 —— 那条广播就不带任何按钮。

    判定沿用 ``lgtbot_admin_interrupt`` 的同一套 ``member_role``:群管本来就
    只被授权了 ``%中断`` 这一条管理指令,按钮是它的快捷入口。
    """
    if not (event.is_group and gid) or not _USER_INTERRUPT_RE.match(content):
        return
    role = getattr(event, 'member_role', '') or ''
    if role not in _GROUP_ADMIN_ROLES:
        return
    state.force_interrupt_hints[helpers.target_key(gid, False)] = (
        time.time() + _FORCE_INTERRUPT_HINT_TTL)


# 「加入游戏」类命令:昵称即将被引擎写进对局图片
_JOIN_GAME_RE = re.compile(r'^[/#]?(新游戏|随机游戏|加入)')


def _prewarm_nickname(content: str, uid: str) -> None:
    """要进游戏了,把这位玩家的昵称插队送审。

    引擎在开局那一刻就把 display_name 快照进 match_game_runner 子进程
    (lgtbot/bot_core/match.cc),晚于开局的结论救不回这一局的图片。
    """
    if not uid or not _JOIN_GAME_RE.match(content or ''):
        return
    try:
        nickname_review.enqueue(userinfo.get_name(uid), urgent=True)
    except Exception as e:
        log.debug(f'昵称预热送审失败 ({uid}): {e}')


def _prewarm_push_permission(gid: str, content: str) -> None:
    """要开局了,提前探一次本群的主动消息权限。

    非全量群收不到 GROUP_MESSAGE_CREATE,``note_group_message`` 那条快速通道对它们不生效,
    不提前探的话,群主刚授权完的第一局仍按旧结论走。探测带 60s 节流,且已确知可推送的群直接跳过。
    """
    if not gid or not _JOIN_GAME_RE.match(content or ''):
        return
    try:
        helpers.refresh_group_push_permission(gid)
    except Exception as e:
        log.debug(f'群 {gid} 主动消息权限预热失败: {e}')


async def _maybe_notify_urgent(event, content: str, gid: str) -> None:
    """新群第一次建房 → 额外推一条「紧急公告」,发完记下该群,此后不再打扰。

    建房命令的识别复用「计划重启」维护闸的同一枚 ``_NEW_GAME_RE`` —— ``/新游戏`` 与 ``/随机游戏`` 都算,
    **不区分单机局**。调用点与 ``_capture_pending_game_name`` 对称:消息事件与按钮 INTERACTION
    两条路径都要覆盖(菜单快捷开局按钮的 data 就是 ``/新游戏 X``)。

    先发后记:发送失败(网络 / 配额)就不落记录,下次建房还能补上。
    """
    if not (event.is_group and gid) or not _NEW_GAME_RE.match(content):
        return
    md = urgent.pending_notify(gid)
    if not md:
        return
    try:
        # 直接 reply 会真实吃掉一条被动引用额度,和欢迎菜单分支一样先把计数烧掉对齐。
        quota.mark_used(helpers.target_key(gid, False),
                        (event.event_id if event.is_interaction else event.message_id) or '')
        await event.reply(md)
    except Exception as e:
        log.warning(f'紧急公告通知发送失败 ({gid}): {e}')
        return
    page_logs.log_outgoing(gid, False, '[紧急公告通知]')
    if urgent.mark_notified(gid):
        log.info(f'📣 [紧急公告] 已通知新群 {gid}（累计 {urgent.notified_count()} 群）')


# 主动消息额度「即将用尽」告警阈值 —— 用量达上限的该比例即转黄色警告。
PUSH_QUOTA_WARN_RATIO = 0.85


def _push_quota_view(target_id: str, is_uid: bool) -> dict:
    """当前会话目标今日主动消息额度用量,供「数据统计」展示。

    额度是 **per 群 / per 用户** 的(QQ 官方接口限制),所以群里查的是本群、私信里查的是该用户自己的私信额度。
    返回 ``{shown, is_group, used, limit, remaining, ratio, near_limit, exhausted, no_permission, total}``:
      · ``total``          今日全部群(全部私信)的主动消息总条数
      · ``limit=0``        未设上限(仅展示用量,不告警)
      · ``shown=False``    无有效目标(不展示该行)
      · ``near_limit``     用量已达 ``PUSH_QUOTA_WARN_RATIO``(85%)但未用满 —— 黄色警告,提醒即将触顶
      · ``exhausted``      已用满 —— 红色,已退回刷新按钮机制
      · ``no_permission``  **非全量群** —— 该群压根没有主动消息推送权限,额度
        数字对它没有意义,改为黄色警告提示群主发「全量申请」授权。
        私信不适用(私信能否直推由 sandbox_dm_users 决定,不是群权限)。
    """
    if not target_id:
        return {'shown': False, 'is_group': not is_uid, 'used': 0, 'limit': 0,
                'remaining': 0, 'ratio': 0.0, 'near_limit': False,
                'exhausted': False, 'no_permission': False, 'total': 0}
    from . import callbacks as _callbacks      # 函数内导入,避免模块级互引
    limit = int(_callbacks.ACTIVE_PUSH_DAILY_LIMIT or 0)
    used = metrics.active_push_used(target_id, is_uid)
    no_perm = (not is_uid) and not helpers.can_push_group(target_id)
    ratio = (used / limit) if limit else 0.0
    exhausted = bool(limit and used >= limit)
    return {
        'shown': True,
        'is_group': not is_uid,
        'used': used,
        'limit': limit,
        'remaining': max(0, limit - used) if limit else 0,
        'ratio': ratio,
        'near_limit': bool(limit and not exhausted
                           and ratio >= PUSH_QUOTA_WARN_RATIO),
        'exhausted': exhausted,
        'no_permission': no_perm,
        'total': metrics.active_push_today()['dm_total' if is_uid else 'group_total'],
    }


def _should_block_new_game(content: str) -> bool:
    """「计划重启」维护闸的判定:仅**手动模式**拦新建房间。

    自动模式(is_planned_restart_auto)不拦 —— watcher 只在对局自然清空后
    静默重启,期间玩家照常开新局,新局会让静默计时清零、重启顺延。
    """
    return (state.is_planned_restart()
            and not state.is_planned_restart_auto()
            and bool(_NEW_GAME_RE.match(content)))


def _is_disabled_game(content: str) -> bool:
    """建房或查看游戏信息的指令带的是面板里停用的游戏:引擎重启前它还在已加载列表里,重启后引擎不再认识它,两种情况都在这里拦下。"""
    m = _GAME_NAME_CMD_RE.match(content)
    return bool(m) and m.group(1) in game_switch.disabled_names()


def _random_paused(content: str) -> bool:
    """停用后引擎还没重启时,停用的游戏仍在引擎的随机池里,这期间暂停随机游戏。"""
    return bool(_RANDOM_GAME_RE.match(content)) and bool(game_switch.loaded_disabled())


_DISABLED_GAME_NOTICE = (
    '## 🚫 游戏已停用\n'
    '\n'
    '此游戏已被管理员停用，暂时不可用，看看其他游戏吧。'
)

_RANDOM_PAUSED_NOTICE = (
    '## 🚫 随机游戏暂不可用\n'
    '\n'
    '游戏列表更新中，请稍后再试，您也可以发送「/新游戏 游戏名」直接开局。'
)


def _game_gate(content: str) -> tuple[str, str]:
    """停用游戏闸要回的提示与消息日志里的标记;不拦返回两个空串。"""
    if _is_disabled_game(content):
        return _DISABLED_GAME_NOTICE, '[游戏已停用提示]'
    if _random_paused(content):
        return _RANDOM_PAUSED_NOTICE, '[随机游戏暂停提示]'
    return '', ''


def _planned_restart_notice() -> str:
    """构造「计划重启」维护提示 —— 每次现拼,带上当前进行中对局数与维护原因。

    维护原因是管理员可控文本,仍按 markdown 语境转义,防止奇怪字符把整条消息排版搞乱。
    """
    parts = [
        '## 🚧 维护提醒',
        '',
        '机器人**即将重启更新**，已暂停创建新游戏，进行中的对局与已创建的房间不受影响。',
    ]
    reason = state.planned_restart_reason()
    if reason:
        parts += ['', f'📌 维护原因：{helpers.sanitize_md_name(reason)}']
    remaining = len(state.active_matches)
    parts += ['', (f'🎮 剩余对局：**{remaining}** 局'
                   if remaining else '🎮 当前已无进行中的对局，**随时可能重启**')]
    parts += ['', '> 请稍后再试，感谢您的理解 🌹']
    return '\n'.join(parts)


def _is_exclusive_command(text: str) -> bool:
    """content 是否命中任一专属指令(含框架「加/去斜杠」重试的变体)。"""
    if not text:
        return False
    alt = text[1:] if text.startswith('/') else '/' + text
    return any(p.search(text) or p.search(alt) for p in _EXCLUSIVE_RES)


# ──────── 群管理员执行「非 %中断」管理指令时的明确拒绝 ─────────────────────
# 群管拥有 %中断 的代理权(见 lgtbot_admin_interrupt),但**没有**引擎的超级管理员权限。
# 只拦**群管理员**:普通成员没有任何管理能力,引擎原文案本就准确;已配置的超级管理员放行给引擎真执行。
_ADMIN_CMD_SIGN = '%'
# 说明群管到底能用什么,措辞点明是「超级」管理员权限缺失。
_SUPER_ADMIN_DENIED = ('[错误] 您未持有超级管理员权限\n'
                       '群主 / 群管理员仅可使用「%中断」强制中断本群卡死的对局')


def _super_admin_denied_text(uid: str) -> str:
    """拒绝文案(群聊带 @ 前缀,同引擎回执排版)。"""
    return f'{helpers.at_user(uid)}\n{_SUPER_ADMIN_DENIED}' if uid else _SUPER_ADMIN_DENIED
# 已授权给群管的唯一管理指令,拒绝闸需放行(与 lgtbot_admin_interrupt 同一 pattern)
_P_ADMIN_INTERRUPT_RE = re.compile(_P_ADMIN_INTERRUPT)
# 视为「拥有群管理权限」的 QQ member_role 取值(框架 parsers/base.py 从 author 解析)。
_GROUP_ADMIN_ROLES = frozenset({'owner', 'admin'})


def _deny_super_admin_cmd(event, content: str, uid: str) -> bool:
    """是否应由插件拒绝这条 ``%`` 管理指令(群管理员 + 非超级管理员)。

    ``%中断`` 由专属 handler 抢占,正常不会走到本函数;仍显式排除以防
    handler 链语义变化时误拦这条已授权的指令。
    """
    if not content.startswith(_ADMIN_CMD_SIGN):
        return False
    if _P_ADMIN_INTERRUPT_RE.match(content):
        return False
    role = getattr(event, 'member_role', '') or ''
    if not (event.is_group and role in _GROUP_ADMIN_ROLES):
        return False
    from . import config as _config
    return uid not in _config.ADMIN_UIDS


# ──────── 屏蔽指令表(内置 + config.yaml: blocked_commands) ────────────────
# 与上面的专属指令排除表互补:排除表是**本插件自己**的指令,这里是**其他插件**的指令 ——
# 框架把所有命中的 handler 全部执行,其他插件处理完的消息仍会落进本插件的 catch-all,命中屏蔽表的直接跳过。

# 主框架 system 插件的全部指令 —— 每个部署都有。
_SYSTEM_PLUGIN_COMMANDS = (
    '我的id', 'ping', 'dm', '原始数据', '框架更新', '框架备份更新', '用户统计', 'dau',
    '群检测', '删除被踢群', '管理登录', '切换appid',
    'bot列表', 'bot数据', 'bot数据max', 'bot通知',
    '黑名单帮助', '黑名单查看', '黑名单添加', '黑名单删除',
    '群黑名单添加', '群黑名单删除',
)

# 本部署随插件一起分发的其他指令
_BUNDLED_PLUGIN_COMMANDS = ('全量申请', '全量列表', '关闭欢迎', '开启欢迎')

BUILTIN_BLOCKED_COMMANDS: tuple[str, ...] = (
    _SYSTEM_PLUGIN_COMMANDS + _BUNDLED_PLUGIN_COMMANDS)

# 用户配置的追加项(config.yaml: blocked_commands,config.py 热重载时覆写),
# 与内置表共同组成屏蔽表;匹配语义比内置表严格(斜杠按配置原样)。
BLOCKED_COMMANDS: tuple[str, ...] = ()

# 引擎把「荣誉列表」的关键词直接拼进 SQL 字符串,带单引号的能改写查询,按屏蔽指令拦下
_HONOR_INJECTION_RE = re.compile(r"^[/#]?荣誉列表\s.*'", re.S)

# 复制粘贴出来的 @ 只是一段「@机器人名称」纯文本,payload 里没有 mentions,is_at_self 为假 —— 但用户就是在 @ 机器人。
# 开启后把这类消息也当作 @,剥掉前缀再往下走;关闭则只认真实 @。由 config.text_at_as_mention 下发。
TEXT_AT_AS_MENTION: bool = True


def _strip_text_at_prefix(content: str, appid: str) -> str | None:
    """开头是「@机器人名称」时剥掉它返回剩余内容;不是则返回 ``None``。

    只剥开头一处:消息正文里再出现同名 @ 是用户自己写的内容,不能动。
    取不到机器人名字(启动早期尚未拉到)时一律返回 None,退化成只认真实 @。
    """
    sender = helpers.get_sender(appid)
    name = (getattr(sender, '_bot_name', '') or '').strip()
    if not name or not content.startswith('@' + name):
        return None
    # QQ 客户端复制出来的 @ 后面跟的可能是普通空格,也可能是不间断空格
    return content[len(name) + 1:].strip(' \t\u00a0')


def _addressed_content(event) -> str | None:
    """这条消息是不是在叫机器人:是则返回去掉文字 @ 前缀后的正文,不是返回 ``None``。

    只有全量群的 GROUP_MESSAGE_CREATE 要判:认真实 @(is_at_self),开启 TEXT_AT_AS_MENTION 时也认开头的「@机器人名称」。
    GROUP_AT_MESSAGE_CREATE 的 @ 信号来自事件类型(payload 不一定带 mentions,is_at_self 可能为假),私信与按钮回调本就冲着机器人来。
    """
    content = (event.content or '').strip()
    if event.event_type != GROUP_MESSAGE_CREATE or getattr(event, 'is_at_self', False):
        return content
    return _strip_text_at_prefix(content, event.appid or '') if TEXT_AT_AS_MENTION else None


def _note_chat_ref(event) -> None:
    """全量群里没叫机器人的消息不进引擎,但它的 msg_id 同样能被动回复 5 次:登记进引用池,
    对局刷屏时先用这些额度,少发受 20 条/分钟频控的主动消息。别的 bot 的消息不登记。"""
    if event.message_id and event.group_id and getattr(event, 'is_bot', False) is not True:
        quota.refresh_ref(helpers.target_key(event.group_id, False), 'msg_id',
                          event.message_id, event.appid or '', uid=event.user_id or '')


def _is_chatter(event) -> bool:
    """全量群里没叫机器人的消息算闲聊:登记它的被动引用后返回 True,调用方不作回应。"""
    if _addressed_content(event) is not None:
        return False
    _note_chat_ref(event)
    return True


def _is_blocked_command(text: str) -> bool:
    """content 是否命中屏蔽表(BUILTIN_BLOCKED_COMMANDS + BLOCKED_COMMANDS)。

    内置项:斜杠不敏感;完整匹配,或后跟空白 / 数字的前缀匹配。
    配置项:斜杠**严格匹配** —— 配置带 ``/`` 只挡带 ``/`` 的消息,两种写法互不通配;
    完整匹配,或「指令 + 空白 + 参数」前缀匹配。
    另拦下关键词带单引号的「荣誉列表」(见 ``_HONOR_INJECTION_RE``)。
    """
    if not text:
        return False
    if _HONOR_INJECTION_RE.match(text):
        return True
    bare = text[1:] if text.startswith('/') else text
    for cmd in BUILTIN_BLOCKED_COMMANDS:
        if bare == cmd:
            return True
        if bare.startswith(cmd) and (bare[len(cmd)] in ' \t　' or bare[len(cmd)].isdigit()):
            return True
    for cmd in BLOCKED_COMMANDS:
        if text == cmd:
            return True
        if text.startswith(cmd) and len(text) > len(cmd) and text[len(cmd)] in ' \t　':
            return True
    return False


# ──────── 发送者身份为空的问题消息 ──────────────────────────────────────────
# 平台偶发推送 author 的 id / member_openid / union_openid 全为空串的消息事件,解析出的 user_id 为空
# 转给引擎就会以空 uid 建档、写进战绩库 —— 所有转发引擎的入口都必须先过 _reject_anonymous
_ANONYMOUS_NOTICE = (
    '## ⚠️ 消息身份异常\n'
    '\n'
    '平台推送的消息**缺少发送者身份**，为保护数据安全已拦截。\n'
    '\n'
    '> 💡 这不是您的问题，请尝试重新发送'
)


# 绑定统一 ID 时认不出发送者或所在的群。按钮回调不带统一 ID,只能靠对方发过的消息认人;消息本身认不出说明机器人的关联失效了
_UNRESOLVED_BUTTON_NOTICE = (
    '## ⚠️ 暂时无法识别您的身份\n'
    '\n'
    f'机器人还没有您的记录，请先发送任意一条消息（如 {buttons.cmd_input("/菜单", "菜单")}），再重新点击按钮'
)
_UNRESOLVED_NOTICE = (
    '## ⚠️ 无法识别您的身份\n'
    '\n'
    '机器人的账号关联出现异常，为保护数据安全已拦截，请联系管理员处理'
)


async def _reject_unresolved(event) -> bool:
    """绑定统一 ID 时认不出发送者或所在的群 → 拦下并提示,返回 True;全量群里没叫机器人的当闲聊,只拦不提示。"""
    if not identity.is_unresolved(event):
        return False
    if _is_chatter(event):
        return True
    uid, gid = event.user_id or event.native_user_id, event.group_id or event.native_group_id
    log.warning(f'🚫 [统一 ID] 认不出{"所在的群" if event.user_id else "发送者"}，已拦截{"按钮" if event.is_interaction else "消息"} | 群 {gid or "-"} | 用户 {uid}')
    page_logs.log_incoming(uid, gid, (event.content or '').strip())
    page_logs.log_outgoing(gid or uid, not gid, '[身份未识别提示]')
    # 群里看不出按钮是谁点的,要 @ 出来
    md, rows = (_with_at(_at(event), _UNRESOLVED_BUTTON_NOTICE), None) if event.is_interaction else (_UNRESOLVED_NOTICE, buttons.build_support_buttons())
    try:
        await event.reply(md, buttons=rows)
    except Exception as e:
        log.warning(f'身份未识别提示发送失败 ({gid or uid}): {e}')
    return True


async def _reject_anonymous(event, content: str) -> bool:
    """发送者身份为空或认不出 → 拦下并提示,返回 True。身份为空的私信没有可回复的对象,只记日志。"""
    if await _reject_unresolved(event):
        return True
    if (event.user_id or '').strip():
        return False
    gid = event.group_id or event.channel_id or ''
    in_group = bool(event.is_group and gid)
    log.warning(f'🚫 [身份异常] 事件缺少发送者身份,已拦截不转发引擎 | 群 {gid or "-"} | {content[:30]!r}')
    page_logs.log_incoming('', gid if in_group else '', content)
    if in_group:
        page_logs.log_outgoing(gid, False, '[身份异常提示]')
        try:
            await event.reply(_ANONYMOUS_NOTICE, buttons=buttons.build_support_buttons())
        except Exception as e:
            log.warning(f'身份异常提示发送失败 ({gid}): {e}')
    return True


# ──────── 用户查询(所有人可用) ────────────────────────────────────────────

@handler(_P_QUERY_ID,
         name='查询用户',
         desc='查主框架库中的昵称 / 头像 / 最后活跃',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS)
@_bound_bot_only
async def lgtbot_query_user(event, match):
    """以输入的 openid 查主框架用户数据(userinfo 门面),markdown 输出。

    - openid 长度必须严格 32 位,否则只回报错不查库
    - 四源(users / wakeup / 群活跃 / 统计)均查无 → 「查询失败:该 ID 不存在」
    - 活跃时间精度:日志留存期(默认 5 天)内精确到秒,更早降为日粒度(按日),全无记录显示「从未活跃」
    """
    target = match.group(1).strip()
    if len(target) != 32:
        await event.reply(f'❌ ID 长度不正确（需 32 位，当前 {len(target)} 位）')
        return

    # get_user 含多次同步 SQLite 查询(ms 级),丢 executor 不占用事件循环
    user = await asyncio.get_running_loop().run_in_executor(
        None, userinfo.get_user, target)
    if user is None:
        await event.reply('❌ 查询失败：该 ID 不存在')
        return

    # 昵称是用户可控文本(违规的 get_user 已换成匿名),下面要嵌进 **{name}** markdown,先消毒语法字符
    shown = user.get('name') or ''
    name = helpers.sanitize_md_name(shown) if shown else '[未知昵称]'
    avatar = user.get('avatar') or ''
    exact = user.get('last_active_exact') or ''
    day = user.get('last_active_date') or ''
    if exact:
        time_str = exact
    elif day:
        time_str = f'{day}（长期未活跃）'
    else:
        time_str = '从未活跃'
    # 内嵌头像 —— QQ markdown 用 `#WIDTHpx #HEIGHTpx` alt-text 控制尺寸
    avatar_md = (f'![头像 #40px #40px]({avatar})' if avatar else '[未知]')
    total = user.get('total_messages')
    stats_line = (f'累计消息 {total} 条（统计截至昨日）\n'
                  if total is not None else '')
    md = (
        '## ✅ 查询成功\n'
        '\n'
        f'{avatar_md} | **{name}**\n'
        '\n'
        f'```最后活跃\n'
        f'{time_str}\n'
        f'{stats_line}'
        f'```'
    )
    await event.reply(md)


# ──────── 回调按钮应答 + 用户级冷却 ───────────────────────────────────────
# 官方 PUT /interactions 的 code:0 成功 / 1 操作失败 / 2 操作频繁 / 3 重复操作 / 4 没有权限 / 5 仅管理员操作。
# 一律经 set_callback_code 交给框架回执(WS 走 PUT、Webhook 随 op12 返回):每个 interaction 只能应答一次。
_CB_OK, _CB_BUSY, _CB_REPEAT = 0, 2, 3

BUTTON_COOLDOWN = 3.0   # 非刷新回调按钮按用户共用的冷却秒数(config.yaml 的 button_cooldown 下发;0 = 关闭)
# uid → (上次放行的 monotonic 时刻, 那次的按钮 data)。冷却从放行那次起算,冷却中的点击不顺延
_button_last: dict[str, tuple[float, str]] = {}


def _answer_button(event) -> bool:
    """应答一次非刷新回调按钮。冷却中返回 False,调用方直接 return:不回复、不派发、不登记被动引用。

    冷却内再点同一个按钮回「重复操作」,点别的按钮回「操作频繁」。刷新按钮不走这里,每次点击都照常续一轮额度。
    按钮组按钮(buttons.is_group_data)冷却内点别的按钮也放行:客户端点下去就置灰,拦下就再也点不了;点击时刻照常记下,重复点同一个照样拦,免得旧消息里同文案、不在按钮组的按钮被连点。
    """
    uid = event.user_id or (event.native_user_id if identity.is_unresolved(event) else '') or ''
    data = (event.content or '').strip()
    now = time.monotonic()
    if uid and BUTTON_COOLDOWN > 0:
        last = _button_last.get(uid)
        if last is not None and now - last[0] < BUTTON_COOLDOWN and (data == last[1] or not buttons.is_group_data(data)):
            code = _CB_REPEAT if data == last[1] else _CB_BUSY
            event.set_callback_code(code)
            log.debug(f'⏳ [按钮冷却] {uid} 冷却中点击，回{"重复操作" if code == _CB_REPEAT else "操作频繁"}')
            return False
        if len(_button_last) >= 1024:
            for k in [k for k, (t, _) in _button_last.items() if now - t >= BUTTON_COOLDOWN]:
                del _button_last[k]
        _button_last[uid] = (now, data)
    event.set_callback_code(_CB_OK)
    return True


# ──────── 「📋 更多功能」子菜单 + 更新公告(所有人可用) ─────────────────────
# 这些 handler 同时监听消息事件和 INTERACTION_CREATE:按钮在 ``buttons.py`` 里是 type=2(点击回填输入框、
# 用户手动发送),但 bot.yaml 配了 ``button_enter_to_send: true`` 时框架会转成 type=1,点击直接触发 INTERACTION。
# 优先级 50 高于 ``lgtbot_interaction_dispatch``(-100),免得引擎不认得这些元指令报「未预料的元指令」。

_UPDATE_NOTICE_PATH = os.path.join(boot.DATA_DIR, 'update_notice.txt')
# 首次访问时写入的默认内容
_DEFAULT_UPDATE_NOTICE = '暂无更新公告'

# 「重要更新」置顶区域 —— 显示在「更新公告」常规代码块的**上方**。与 update_notice 不同:
# 内容为空 / 文件不存在时完全不渲染,也不自动写入默认占位 —— 这是"按需添加的置顶提示"。
_IMPORTANT_UPDATE_PATH = os.path.join(boot.DATA_DIR, 'important_update.txt')

_TROUBLESHOOTING_PATH = os.path.join(boot.DATA_DIR, 'troubleshooting.txt')

# 赞助鸣谢名单 —— 与其他 txt 同一套「实时读盘 + 面板可编辑」机制。
# 只在 buttons.SPONSOR_ENABLED 打开时才会被读到。
_SPONSORS_PATH = os.path.join(boot.DATA_DIR, 'sponsors.txt')
_DEFAULT_SPONSORS = '暂无赞助记录，你可以成为第一位 ❤️'

# 首次访问时写入的默认 Q&A
_DEFAULT_TROUBLESHOOTING = (
    'Q：为什么 bot 只回了几条就停了？\n'
    'A：QQ 协议限制 —— 普通群里 bot 对同一条消息最多回 5 条，仅 60 分钟内有效；私信为 4 条 / 60 分钟。\n'
    '   ▸ 群主可@bot发送「全量申请」，并根据提示开通全量权限，bot 在全量群可推送主动消息，不受限制\n'
    '   ▸ 私信场景请添加机器人为好友，并保持机器人「权限设置」中的主动消息权限开启，即可正常接收主动私信\n'
    '\n'
    'Q：为什么有些游戏私信 bot 后一直显示省略号？\n'
    'A：部分游戏没有写预设的指令回复，只要没有反馈 "[错误]" 字样就是提交成功了。\n'
    '\n'
    'Q：游戏中部分图片显示不出来/加载失败？\n'
    'A：极少数情况下图床偶发故障，导致已上传图片访问失败。可在游戏中发送「赛况」查看当前游戏进展'
)


def _read_txt_with_default(path: str, default: str, label: str) -> str:
    """实时读取 ``path`` 内容,文件不存在时用 ``default`` 创建并返回。

    · 读取成功但内容为空(全空白)→ 按 ``default`` 兜底
    · 任何异常吞掉返回 ``default``,handler 不会因文件 IO 问题崩
    · 每次调用都重新打开文件 —— 这就是「热更新」:管理员直接编辑 txt,无需重启进程
    """
    try:
        if not os.path.isfile(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(default)
            return default
        with open(path, 'r', encoding='utf-8') as f:
            content = f.read().rstrip()
        return content or default
    except Exception as e:
        log.warning(f'读取 {label} 异常: {e}')
        return default


def _read_update_notice() -> str:
    return _read_txt_with_default(
        _UPDATE_NOTICE_PATH, _DEFAULT_UPDATE_NOTICE, 'update_notice.txt')


# 「按需存在」的可选 txt 读取 / markdown 引用块包装:实现在 helpers,与紧急公告(urgent.py)共用同一份,避免两处漂移。
_read_optional_txt = helpers.read_optional_txt
_as_quote = helpers.as_quote


def _read_important_update() -> str:
    """「重要更新」置顶区 —— 空则 ``lgtbot_update_notice`` 跳过该代码块。"""
    return _read_optional_txt(_IMPORTANT_UPDATE_PATH, 'important_update.txt')


def _read_troubleshooting() -> str:
    return _read_txt_with_default(
        _TROUBLESHOOTING_PATH, _DEFAULT_TROUBLESHOOTING, 'troubleshooting.txt')


def _read_sponsors() -> str:
    return _read_txt_with_default(
        _SPONSORS_PATH, _DEFAULT_SPONSORS, 'sponsors.txt')


@handler(_P_MENU,
         name='欢迎菜单',
         desc='触发欢迎菜单 (等同于单独 @bot)',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_welcome_menu(event, match):
    """收到「菜单」(文本或按钮)→ 回欢迎菜单。

    与 lgtbot_dispatch 空消息分支共享 ``_send_welcome_menu``;入口日志在这里打,标签区分文本 / 按钮路径,方便排查。
    state.started=False(引擎崩溃 30s 窗口)时静默不回 —— 菜单按钮指向的命令都依赖引擎,提前发出去也没用。
    """
    if event.is_interaction and not _answer_button(event):
        return
    if not state.started:
        return
    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    label = '(菜单按钮)' if event.is_interaction else '菜单'
    page_logs.log_incoming(uid, gid if event.is_group else '', label)
    await _send_welcome_menu(event)


@handler(_P_MORE,
         name='更多功能',
         desc='展示「更多功能」子菜单',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_more_features(event, match):
    """收到「更多功能」(文本或按钮)→ 回一条带子菜单按钮的 markdown。

    INTERACTION 路径要先 ack 抑制客户端 3s「请求超时」toast。
    """
    if event.is_interaction and not _answer_button(event):
        return
    md = (
        '## 🧩 更多功能\n'
        '\n'
        '---\n'
        '\n'
        f'{buttons.cmd_input("/排行大图 本群", "🏆 本群排行")} | {buttons.cmd_input("/游戏信息", "🏠 本群房间")}\n'
        f'{buttons.cmd_input("/随机游戏", "🎲 随机游戏")} | {buttons.cmd_input("/规则", "📖 查询规则")}\n'
        f'{buttons.cmd_input("/战绩", "📊 我的战绩")} | {buttons.cmd_input("/头衔", "🏅 头衔系统")}\n'
        f'{buttons.cmd_input("/商店", "🛒 胜点商店")} | {buttons.cmd_input("/背包", "🎒 我的背包")}\n'
    )
    await event.reply(md, buttons=buttons.build_more_features_buttons())


_NOTICE_RE = re.compile(_P_NOTICE)


@handler(_P_NOTICE,
         name='更新公告',
         desc='实时读取公告数据文件：「历史更新公告」列出更早的日期区间，「更新公告 日期」按时间查看，「更新公告 关键词」搜索',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_update_notice(event, match):
    """收到「更新公告」/「历史更新公告」/「更新公告 <日期区间>」/「更新公告 <关键词>」(文本或按钮)。

    · 更新公告:重要更新最近几段 + 公告详情最新一个日期段,底部一个「历史更新公告」回调按钮
    · 历史更新公告:新发一条日期区间列表,每行是回填指令(不占键盘行;cmd-input 回填后由用户发出)
    · 更新公告 <日期区间>:发这段时间的重要更新与公告详情
    · 更新公告 <关键词>:后面跟的不是日期就按关键词搜索
    日期区间与关键词前面带「历史」也认。两份 txt 每次现读,分段规则见 notice 模块。
    """
    if event.is_interaction and not _answer_button(event):
        return
    m = match or _NOTICE_RE.match((event.content or '').strip())
    older, start, end, query = m.groups() if m else (None, None, None, None)
    details = notice.split_sections(_read_update_notice())
    important = notice.split_sections(_read_important_update())
    if query:
        await _reply_notice_search(event, details, important, query)
    elif start:
        await _reply_notice_range(event, details, important, start, end or start)
    elif older:
        await _reply_notice_ranges(event, details, important)
    else:
        await _reply_notice_latest(event, details, important)


async def _reply_notice_latest(event, details: list, important: list) -> None:
    recent = notice.recent(important, notice.IMPORTANT_LINES)
    # 代码块包裹 —— 保留换行 / 缩进 / 特殊字符原样显示,管理员可以贴格式化文本。
    parts = ['## 📢 最新更新公告', '']
    if recent:
        parts.append(f'```重要更新\n{notice.render(recent)}\n```')
        parts.append('')
    parts.append(f'```公告详情\n{notice.render(details[:1])}\n```')
    md = '\n'.join(parts)
    rows = buttons.build_notice_buttons(older=bool(notice.older_ranges(details, important)))
    if rows:
        await event.reply(md, buttons=rows)
    else:
        await event.reply(md)


async def _reply_notice_ranges(event, details: list, important: list) -> None:
    ranges = notice.older_ranges(details, important)
    lines = ['## 📜 历史更新公告', '']
    if ranges:
        lines += ['> 📅 可直接点击下方蓝字，查看历史时间段的更新公告', '']
        lines += [buttons.cmd_input(f'更新公告 {notice.range_arg(a, b)}', f'{notice.range_label(a, b)}')
                  for a, b in ranges]
    else:
        lines.append('暂无历史更新公告')
    lines += ['', '> 🔍 发送「更新公告 关键词」进行搜索']
    await event.reply('\n'.join(lines))


async def _reply_notice_search(event, details: list, important: list, query: str) -> None:
    """「更新公告 <关键词>」:正文含关键词的整段,重要更新与公告详情分两块,只有一块有就只列那一块,都没有回未搜索到;匹配多时从最新起取到行数上限。"""
    imp, det = notice.search(important, query), notice.search(details, query)
    total = len(imp) + len(det)
    if total:
        imp, det = notice.pick_newest(imp, det)
        shown = len(imp) + len(det)
        parts = ['## 🔍 更新公告搜索', f'> 共匹配 {total} 段' + (f'，只显示最近的 {shown} 段' if shown < total else ''), '']
        if imp:
            parts += [f'```重要更新\n{notice.render(imp)}\n```', '']
        if det:
            parts += [f'```公告详情\n{notice.render(det)}\n```', '']
        md = '\n'.join(parts).rstrip()
    else:
        md = '## 🔍 更新公告搜索\n\n未搜索到相关更新公告'
    await event.reply(md, buttons=buttons.build_notice_buttons(older=True, sponsor=False))


async def _reply_notice_range(event, details: list, important: list, a: str, b: str) -> None:
    da, db = notice.parse_day(a), notice.parse_day(b)
    imp = notice.in_range(important, da, db) if da and db else []
    det = notice.in_range(details, da, db) if da and db else []
    days = [s.day for s in imp + det]
    if days:
        parts = ['## 📜 历史更新公告', f'> 📅 {notice.range_label(max(days), min(days))}', '']
        if imp:
            parts += [f'```重要更新\n{notice.render(imp)}\n```', '']
        if det:
            parts += [f'```公告详情\n{notice.render(det)}\n```', '']
        md = '\n'.join(parts).rstrip()
    else:
        md = '## 📜 历史更新公告\n\n这个日期区间里没有更新公告'
    await event.reply(md, buttons=buttons.build_notice_buttons(older=True, sponsor=False))


# ──── 「数据统计」的窗口视图(按日 / 按月 / 本月 / 按年 / 今年 / 累计总计) ────
# 它们与今日视图的差异完全一致:无主动消息行、无趋势图,第 4 卡为该期**对局人次**,双榜 TOP10(今日视图 5);
# 涨跌标识只有本月 / 今年两个视图有(对比上月 / 去年同期)。各视图之间只差下面几项,所以实现只有 _reply_period_stats 一份:
#   period  卡片 / 榜单文案里的期间词(当日 / 当月 / 本月 / 当年 / 今年 / 累计)
#   who     前两卡的前缀(总计视图是"累计玩家 / 累计群聊",其余是"活跃…")
#   empty   该期没有已完成对局时的提示措辞;None = 这一期还没过完,没有对局也照常出统计
#   flags   叠给 stats_image 的子模式开关(date_mode 恒真,是这批视图的总闸)

# 「数据统计YYYY」可查的最早年份
_MIN_STATS_YEAR = 2026

# 参数不是日期时按游戏名查;更长消息整条不响应
_STATS_GAME_MAX_LEN = 10

# 参数既不是日期、也对不上游戏名时附在报错下方（可能是想查日期但写错了格式）
_STATS_DATE_USAGE = (
    '📅 按日期查询：\n'
    '· 周期 数据统计日/月/年\n'
    '· 某日 数据统计MMDD（或 YYYYMMDD）\n'
    '· 某月 数据统计MM（或 YYYYMM）\n'
    '· 某年 数据统计YYYY\n'
    '· 累计 数据统计总'
)

_SPAN_VIEWS = {
    'date':  {'period': '当日', 'who': '活跃', 'flags': {}, 'empty': '该日期没有已完成的对局'},
    'month': {'period': '当月', 'who': '活跃', 'flags': {'month_mode': True}, 'empty': '该月份没有已完成的对局'},
    'this_month': {'period': '本月', 'who': '活跃', 'flags': {'month_mode': True, 'to_date': True}, 'empty': None},
    'year':  {'period': '当年', 'who': '活跃', 'flags': {'year_mode': True}, 'empty': '该年份没有已完成的对局'},
    'this_year': {'period': '今年', 'who': '活跃', 'flags': {'year_mode': True, 'to_date': True}, 'empty': None},
    'total': {'period': '累计', 'who': '累计', 'flags': {'total_mode': True}, 'empty': '数据库中还没有已完成的对局'},
}


def _at(event) -> str:
    """回复开头 @ 发送者:群聊按场景写法(见 helpers.outbound_text),认不出内部 ID 的用原生 ID;私信不支持 @、也不必点名,与没有发送者身份时一样返回空串,由 _with_at 整行省掉。"""
    uid, gid = event.user_id or '', event.group_id or event.channel_id or ''
    if identity.is_unresolved(event):
        uid, gid = uid or event.native_user_id, gid or event.native_group_id
    if not (event.is_group and gid and uid):
        return ''
    return helpers.outbound_text(f'<@{uid}>', True)


def _with_at(at: str, text: str) -> str:
    """正文前接 ``_at`` 给的 @ 前缀,单独一行;私信前缀为空时直接返回正文。"""
    return f'{at}\n{text}' if at else text


def _stats_image_md(at: str, w: int, h: int, url: str) -> str:
    """「数据统计」图片回执的 markdown —— ``at`` 是 ``_at`` 给的 @ 前缀,与图片之间**空一行**。

    不换行时 QQ 客户端会把 @ 和图片挤在同一行的上下沿,视觉上黏成一块。
    """
    return _with_at(at, f'![数据统计 #{w}px #{h}px]({url})')


def _parse_stats_date(year: int, mm: str, dd: str, today, hint: str) -> tuple:
    """把 (年, MM, DD) 解析成目标日期;非法日期 → 报错项。

    输入的就是今天 → 返回 ``'today'``:等价于无参数,仍走带涨跌 / 额度 / 趋势的
    今日视图(带不带年份都一样)。
    """
    try:
        target = _date(year, int(mm), int(dd))
    except ValueError:
        return 'error', None, f'日期无效（格式 {hint}）'
    return ('today', None, '') if target == today else ('date', target, '')


def _stats_month(year: int, month: int, today) -> tuple:
    """按月查询的落点:查的就是本月 → 同「数据统计月」,否则是那个自然月。"""
    if (year, month) == (today.year, today.month):
        return 'this_month', None, ''
    return 'month', (year, month), ''


def _parse_stats_arg(arg: str, today) -> tuple:
    """解析「数据统计」的参数,返回 ``(kind, payload, error)``。

    ``kind`` ∈ ``today`` / ``this_month`` / ``this_year`` / ``total`` / ``group`` / ``year`` / ``month`` / ``date`` /
    ``game`` / ``ignore`` / ``error``;payload 只有 ``year``(年)/ ``month``((年, 月))/ ``date``(``date`` 对象)/
    ``game``(游戏名原文)非 None。

        (无) / 日   今日
        月          本月截至此刻        对比上月同期
        年          今年截至此刻        对比去年同期
        总          全部历史累计
        群          本群今日            对比昨日同时段
        MM          当年某月            如 08
        MMDD        当年某日            如 0803
        YYYY        某年                如 2026
        YYYYMM      某年某月            如 202608
        YYYYMMDD    某年某日            如 20260803
        其他        单个游戏            如 天赋云巢(纯数字只按日期解析;超过 _STATS_GAME_MAX_LEN 字 → ignore)

    查的就是今天 / 本月 / 今年时,落到 ``today`` / ``this_month`` / ``this_year``(带年份与否都一样)。

    **4 位参数的年份与 MMDD 不会撞车**:MMDD 的前两位必须是合法月份 01-12,而 2000-2099 的年份前两位恒为 20,
    所以前两位是合法月份 → 按 MMDD,否则按年份。6 / 8 位只可能带年份。

    纯函数(时间从 ``today`` 传入),错误文案在这里一处产出 —— handler 只负责回。
    """
    if not arg or arg == '日':
        return 'today', None, ''
    if arg == '月':
        return 'this_month', None, ''
    if arg == '年':
        return 'this_year', None, ''
    if arg == '群':
        return 'group', None, ''
    if arg == '总':
        return 'total', None, ''
    if not arg.isdecimal():
        if len(arg) > _STATS_GAME_MAX_LEN:
            return 'ignore', None, ''
        return 'game', arg, ''
    n, this_year = len(arg), today.year
    if n not in (2, 4, 6, 8):
        return 'error', None, f'日期格式无效\n\n{_STATS_DATE_USAGE}'

    if n == 2:                                            # MM —— 当年某月
        month = int(arg)
        if not 1 <= month <= 12:
            return 'error', None, '月份无效（格式 MM，如 数据统计08 查看 8月）'
        return _stats_month(this_year, month, today)
    if n == 4 and 1 <= int(arg[:2]) <= 12:                # MMDD —— 当年某日
        return _parse_stats_date(this_year, arg[:2], arg[2:], today,
                                 'MMDD，如 数据统计0802 查看 8月2日')
    if n == 4:                                            # YYYY —— 某年
        year = int(arg)
        if not _MIN_STATS_YEAR <= year <= this_year:
            return ('error', None,
                    f'参数无效（按年 YYYY 如 数据统计{this_year}，'
                    f'可查 {_MIN_STATS_YEAR}-{this_year}；按日 MMDD 如 数据统计0802）')
        return ('this_year', None, '') if year == this_year else ('year', year, '')

    # 6 / 8 位:前 4 位一定是年份
    year = int(arg[:4])
    if not _MIN_STATS_YEAR <= year <= this_year:
        return ('error', None,
                f'年份无效（可查 {_MIN_STATS_YEAR}-{this_year}）')
    if n == 6:                                            # YYYYMM —— 某年某月
        month = int(arg[4:])
        if not 1 <= month <= 12:
            return ('error', None,
                    f'月份无效（格式 YYYYMM，如 数据统计{this_year}08）')
        return _stats_month(year, month, today)
    return _parse_stats_date(year, arg[4:6], arg[6:], today,   # YYYYMMDD
                            f'YYYYMMDD，如 数据统计{this_year}0802')


def _elapsed_ms(t0: float) -> int:
    """查询耗时(毫秒),起点是 ``time.perf_counter()``;只计查数据,不含渲染与上传。"""
    return round((time.perf_counter() - t0) * 1000)


async def _reply_period_stats(event, view: str, query, prefix: str,
                              label: str, sub_title: str) -> None:
    """窗口视图的统一实现:``query()`` 返回 metrics 的窗口查询结果,``prefix`` 是它的键前缀。

    ``label`` 进文本首行与报错提示(如 ``2026-08-02`` / ``2026`` / ``全部历史``),
    ``sub_title`` 是图片顶栏标题右侧的小标签。图片优先(线程池渲染 → 图床 →
    markdown 内嵌),渲染 / 上传失败回退纯文本(榜单文本仍 TOP3 控制消息长度)。
    查询交给本函数在线程池里调用(不卡事件循环),查询耗时才能和今日视图一样从查库算起。
    结果里带 ``prev_<prefix>_*`` 的(本月 / 今年)四张卡都加涨跌标识。
    """
    t0 = time.perf_counter()
    stats = await asyncio.get_running_loop().run_in_executor(None, query)
    if not stats.get('available'):
        await event.reply(_with_at(_at(event), '❌ 数据统计暂不可用，请稍后再试'))
        return
    cfg = _SPAN_VIEWS[view]
    matches = stats.get(f'{prefix}_matches')
    if not matches and cfg['empty']:
        await event.reply(_with_at(_at(event), f'❌ {label} 无统计数据（{cfg["empty"]}）'))
        return
    players = stats.get(f'{prefix}_players')
    groups = stats.get(f'{prefix}_groups')
    attendances = stats.get(f'{prefix}_attendances')
    top_games = stats.get(f'top_games_{prefix}') or []
    top_players = stats.get(f'top_players_{prefix}') or []
    prev = {k: stats.get(f'prev_{prefix}_{k}') for k in ('matches', 'players', 'groups', 'attendances')}

    # 映射成 stats_image 的通用形状:date_mode 下不含 push_quota / trend / yesterday_*;prev_* 为 None 的卡不画涨跌
    g = {
        'available': True,
        'date_mode': True,
        'rank_limit': 10,
        'today_matches': matches,
        'today_players': players,
        'today_groups': groups,
        'attendances': attendances,
        'top_games_today': top_games,
        'top_players_today': top_players,
        'trend_10d': [],
        **{f'prev_{k}': v for k, v in prev.items()},
    }
    g.update(cfg['flags'])
    # 总计视图带 bot 规模行:好友 / 群聊总数本身就是累计值,与这一屏口径一致。
    # **不给增减角标** —— 角标是「今日净变化」,放在累计视图里没有意义。
    if view == 'total':
        g['bot_groups'] = userinfo.count_groups()
        g['bot_friends'] = userinfo.count_friends()
    elapsed = _elapsed_ms(t0)

    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    is_group = bool(event.is_group and gid)
    if uploader.SELECTED_BACKEND:
        loop = asyncio.get_running_loop()
        img = await loop.run_in_executor(
            None, stats_image.render_stats_image, g, sub_title, elapsed)
        if img:
            url = await uploader.upload_image(
                img, 'lgtbot_stats.png',
                target_id=(gid if is_group else uid),
                target_is_uid=not is_group)
            if url:
                w, h = uploader.get_image_size(img)
                await event.reply(_stats_image_md(_at(event), w, h, url))
                return

    def _n(v):
        return '—' if v is None else v

    period, who = cfg['period'], cfg['who']
    lines = [
        f'📈 LGT-Bot 数据统计 ({label})',
        f'🎮 {period}对局: {_n(matches)} 局{helpers.delta_suffix(matches, prev["matches"])}',
        f'👤 {who}玩家: {_n(players)} 人{helpers.delta_suffix(players, prev["players"])}',
        f'👥 {who}群聊: {_n(groups)} 个{helpers.delta_suffix(groups, prev["groups"])}',
        f'🎫 {period}对局人次: {_n(attendances)} 人次{helpers.delta_suffix(attendances, prev["attendances"])}',
    ]
    if view == 'total':
        # 与图片的 bot 规模行对齐
        lines += [f'👤 好友总数: {_n(g["bot_friends"])} 人',
                  f'👥 群聊总数: {_n(g["bot_groups"])} 个']
    if top_games[:3]:
        lines.append(f'🔥 {period}游戏榜:')
        lines += [f'  {i}、{t["game_name"]} ({t["count"]}局)'
                  for i, t in enumerate(top_games[:3], 1)]
    if top_players[:3]:
        lines.append('👑 玩家参与榜:')
        # 昵称是用户可控文本,文本回复按 markdown 发送
        lines += [f'  {i}、{helpers.sanitize_md_name(p["display"])} ({p["count"]}局)'
                  for i, p in enumerate(top_players[:3], 1)]
    lines.append(f'🕒 查询耗时: {elapsed}ms')
    await event.reply(_with_at(_at(event), '\n'.join(lines)))


async def _reply_group_stats(event) -> None:
    """「数据统计群」:本群今日统计,版式与订阅推送相同(group_report);私信里没有群,直接提示。"""
    gid = event.group_id or ''
    if not (event.is_group and gid):
        await event.reply('❌ 请在群聊中使用此指令')
        return
    md = await group_report.markdown(gid)
    await event.reply(_with_at(_at(event), md or '❌ 数据统计暂不可用，请稍后再试'))


async def _reply_date_stats(event, target_day) -> None:
    """「数据统计MMDD」历史日期视图。"""
    ds = target_day.strftime('%Y-%m-%d')
    await _reply_period_stats(event, 'date', lambda: metrics.query_game_stats_for_date(ds),
                              'day', ds, ds)


async def _reply_month_stats(event, year: int, month: int) -> None:
    """「数据统计MM」按月视图(默认今年)。"""
    ym = f'{year:04d}-{month:02d}'
    await _reply_period_stats(event, 'month',
                              lambda: metrics.query_game_stats_for_month(year, month),
                              'month', ym, f'{ym} 月度统计')


async def _reply_this_month_stats(event, now) -> None:
    """「数据统计月」本月截至此刻,四张卡对比上月同期。"""
    until = now.strftime('%m-%d %H:%M')
    await _reply_period_stats(event, 'this_month', lambda: metrics.query_game_stats_month_to_date(now),
                              'month', f'本月 截至{until}', f'本月统计 · 截至 {until}')


async def _reply_year_stats(event, year: int) -> None:
    """「数据统计YYYY」按年视图。"""
    await _reply_period_stats(event, 'year', lambda: metrics.query_game_stats_for_year(year),
                              'year', f'{year:04d}', f'{year:04d} 年度统计')


async def _reply_this_year_stats(event, now) -> None:
    """「数据统计年」今年截至此刻,四张卡对比去年同期。"""
    until = now.strftime('%m-%d %H:%M')
    await _reply_period_stats(event, 'this_year', lambda: metrics.query_game_stats_year_to_date(now),
                              'year', f'今年 截至{until}', f'今年统计 · 截至 {until}')


async def _reply_total_stats(event) -> None:
    """「数据统计总」全部历史累计视图 —— 唯一额外带 bot 规模行的窗口视图。"""
    await _reply_period_stats(event, 'total', metrics.query_game_stats_total,
                              'total', '全部历史',
                              f'累计总统计 · 截至{time.strftime("%Y-%m-%d")}')


def _game_not_found_md(at: str, suggestions: list) -> str:
    """游戏名对不上:报错 + 候选 + 日期查询用法(``at`` 是 ``_at`` 给的 @ 前缀)。候选取自库里的游戏名(可控白名单),可以列出来。"""
    lines = ['❌ 游戏不存在或暂无计分对局']
    if suggestions:
        lines.append('💡 你要找的可能是：' + '、'.join(helpers.sanitize_md_name(s) for s in suggestions))
    lines += ['', _STATS_DATE_USAGE]
    return _with_at(at, '\n'.join(lines))


def _game_stats_text(at: str, gs: dict, elapsed_ms: int) -> str:
    """单游戏统计的文本保底(``at`` 是 ``_at`` 给的 @ 前缀);榜单 TOP3 控制消息长度,换算文案与图片同源(stats_image.game_labels)。"""
    lab = stats_image.game_labels(gs)
    md = helpers.sanitize_md_name

    def _n(v):
        return '—' if v is None else v

    def _paren(s: str) -> str:
        return f'（{s}）' if s else ''

    att, gm, wr = gs.get('attendances'), gs.get('group_matches'), gs.get('week_rank')
    gp, wn = gs.get('group_players'), gs.get('week_game_count')
    rank, gc = _n(gs.get('rank')), _n(gs.get('game_count'))
    lines = [
        f'🎮 《{md(gs.get("game_name") or "")}》游戏统计 (截至{time.strftime("%H:%M")})',
        f'🎲 累计对局: {_n(gs.get("matches"))} 局{_paren("" if att is None else f"{att} 人次")}',
        f'👤 累计玩家: {_n(gs.get("players"))} 人{_paren("" if gp is None else f"本群 {gp} 人")}',
        f'📅 近7日对局: {_n(gs.get("week_matches"))} 局'
        f'{helpers.delta_suffix(gs.get("week_matches"), gs.get("prev_week_matches"))}',
        f'🕹️ 近7日玩家: {_n(gs.get("week_players"))} 人'
        f'{helpers.delta_suffix(gs.get("week_players"), gs.get("prev_week_players"))}',
        f'👥 平均人数: {lab["avg"]} 人{_paren(lab["range"])}',
        f'💬 游戏群聊: {_n(gs.get("groups"))} 个{_paren("" if gm is None else f"本群 {gm} 局")}',
        f'🏆 近7日热度: {f"第 {wr} / {wn}" if wr else "无对局"}{_paren(f"总排名 第 {rank} / {gc}")}',
        f'🕒 最后一局: {lab["last_full"]}{_paren(lab["ago"])}',
    ]
    tops = (gs.get('top_players') or [])[:3]
    if tops:
        lines.append('👑 局数排行:')
        lines += [f'  {i}、{md(p["display"])} ({p["count"]}局)' for i, p in enumerate(tops, 1)]
    power = (gs.get('top_power') or [])[:3]
    if power:
        lines.append(f'🏅 实力排行（≥{gs.get("power_min")}局）:')
        lines += [f'  {i}、{md(p["display"])} ({stats_image.fmt_power(p["rate"], p["count"])})'
                  for i, p in enumerate(power, 1)]
    me = gs.get('me')
    if me:
        power_rank = (f'第 {me["power_rank"]} 名' if me['power_rank']
                      else f'未满 {gs.get("power_min")} 局')
        lines.append(f'🙋 我的: {me["matches"]} 局（第 {me["rank"]} 名）'
                     f'· 实力 {stats_image.fmt_rate(me["rate"])}（{power_rank}）')
    lines.append(f'🕒 查询耗时: {elapsed_ms}ms')
    return _with_at(at, '\n'.join(lines))


async def _reply_game_stats(event, query: str) -> None:
    """「数据统计<游戏名>」单游戏统计:对上了 → 统计卡片(图片优先,失败回退文本);对不上 → 报错 + 候选按钮。

    走到这里只说明参数不是日期格式,用户也可能是日期写错了,所以报错里同时给出日期查询的用法。
    """
    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    is_group = bool(event.is_group and gid)
    loop = asyncio.get_running_loop()
    t0 = time.perf_counter()
    # 玩家侧各项要扫整张 user_with_match,放进线程池,不卡事件循环
    gs = await loop.run_in_executor(
        None, metrics.query_game_detail, query, uid, gid if is_group else '')
    elapsed = _elapsed_ms(t0)
    if not gs.get('available'):
        await event.reply(_with_at(_at(event), '❌ 数据统计暂不可用，请稍后再试'))
        return
    if not gs.get('found'):
        sugg = gs.get('suggestions') or []
        await event.reply(_game_not_found_md(_at(event), sugg),
                          buttons=buttons.build_game_suggest_buttons(sugg))
        return
    if uploader.SELECTED_BACKEND:
        img = await loop.run_in_executor(
            None, stats_image.render_game_stats_image, gs,
            f'游戏统计 · 截至 {time.strftime("%H:%M")}', elapsed)
        if img:
            url = await uploader.upload_image(
                img, 'lgtbot_game_stats.png',
                target_id=(gid if is_group else uid),
                target_is_uid=not is_group)
            if url:
                w, h = uploader.get_image_size(img)
                await event.reply(_stats_image_md(_at(event), w, h, url))
                return
    await event.reply(_game_stats_text(_at(event), gs, elapsed))


@handler(_P_STATS,
         name='数据统计',
         desc='游戏榜/玩家参与榜/近期趋势，可查周期数据(日/月/年)，'
              '或按日(MMDD/YYYYMMDD)、月(MM/YYYYMM)、年(YYYY)、累计(总)查询，或使用游戏名查询游戏统计',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_data_stats(event, match):
    """收到「数据统计」→ 输出 lgtbot.db 游戏数据摘要。

    窗口视图:
      · 「数据统计MMDD」 / 「数据统计YYYYMMDD」  某个历史日期(不带年 = 今年)
      · 「数据统计MM」   / 「数据统计YYYYMM」    某个自然月(不带年 = 今年)
      · 「数据统计月」                          本月截至此刻,对比上月同期
      · 「数据统计YYYY」                        某个自然年
      · 「数据统计年」                          今年截至此刻,对比去年同期
      · 「数据统计总」                          全部历史累计
      · 「数据统计群」                          本群今日(见 _reply_group_stats)
    共同口径:无主动消息、无趋势图,第 4 卡为该期对局人次,双榜 TOP10;历史日 / 月 / 年无对局直接报错。
    涨跌标识只有本月 / 今年有;查的月份 / 年份就是本月 / 今年时自动换成这两个视图。
    「总」额外带好友 / 群聊总数一行(无增减角标)。「数据统计日」与输入今天的日期都等价于无参数(仍带涨跌)。

    单游戏视图:「数据统计<游戏名>」(不是纯数字、也不是上面几个字的参数),见 _reply_game_stats;
    参数超过 _STATS_GAME_MAX_LEN 字时整条消息不响应。

    配置了图床时优先走**图片通道**: stats_image 渲染统计卡片(线程池,不阻塞事件循环)→
    uploader 上传 → markdown 内嵌图回复;渲染失败(无 PIL / 无中文字体)或上传失败时回退下方纯文本。

    文本口径:两个榜单均为今日口径(00:00 起)且 TOP3 截断控制消息长度;
    玩家无缓存昵称时以脱敏 ID(前3****后3)展示。
    序号用「1、」,QQ 客户端会把「1.」解析成 markdown 有序列表并自行重排编号,导致显示错乱。
    """
    if event.is_interaction and not _answer_button(event):
        return

    # ── 窗口查询分支(总 / 按年 / 按月 / 按日)—— 参数解析见 _parse_stats_arg ──
    arg = ''
    try:
        arg = (match.group(1) or '') if match else ''
    except (AttributeError, IndexError):
        arg = ''
    now = datetime.now()
    kind, payload, err = _parse_stats_arg(arg, now.date())
    if kind == 'ignore':
        return
    if err:
        await event.reply(_with_at(_at(event), f'❌ {err}'))
        return
    if kind == 'game':
        await _reply_game_stats(event, payload)
        return
    if kind == 'group':
        await _reply_group_stats(event)
        return
    if kind == 'total':
        await _reply_total_stats(event)
        return
    if kind == 'this_year':
        await _reply_this_year_stats(event, now)
        return
    if kind == 'year':
        await _reply_year_stats(event, payload)
        return
    if kind == 'this_month':
        await _reply_this_month_stats(event, now)
        return
    if kind == 'month':
        await _reply_month_stats(event, *payload)
        return
    if kind == 'date':
        await _reply_date_stats(event, payload)
        return
    # kind == 'today' —— 无参数 / 「日」,或输入的就是今天(仍带涨跌 / 额度 / 趋势)

    t0 = time.perf_counter()
    loop = asyncio.get_running_loop()
    g = await loop.run_in_executor(None, metrics.query_game_stats)
    if not g.get('available'):
        await event.reply(_with_at(_at(event), '❌ 数据统计暂不可用，请稍后再试'))
        return

    # bot 规模:绑定 bot 当前所在群数 + 好友数,带今日净变化角标。只在今日视图注入。
    _delta = userinfo.today_lifecycle_delta()
    g['bot_groups'] = userinfo.count_groups()
    g['bot_friends'] = userinfo.count_friends()
    g['bot_groups_delta'] = _delta.get('group')
    g['bot_friends_delta'] = _delta.get('friend')

    # 本会话(群 / 私信)的今日主动消息额度用量 —— 群里看本群、私信看本人。
    _uid = event.user_id or ''
    _gid = event.group_id or event.channel_id or ''
    _is_group = bool(event.is_group and _gid)
    g['push_quota'] = _push_quota_view(_gid if _is_group else _uid, not _is_group)
    elapsed = _elapsed_ms(t0)

    # ── 图片通道 ──────────────────────────────────────────────────────────
    if uploader.SELECTED_BACKEND:
        sub = f'截至 {time.strftime("%H:%M")}'
        img = await loop.run_in_executor(
            None, stats_image.render_stats_image, g, sub, elapsed)
        if img:
            uid = event.user_id or ''
            gid = event.group_id or event.channel_id or ''
            is_group = bool(event.is_group and gid)
            url = await uploader.upload_image(
                img, 'lgtbot_stats.png',
                target_id=(gid if is_group else uid),
                target_is_uid=not is_group)
            if url:
                w, h = uploader.get_image_size(img)
                await event.reply(_stats_image_md(_at(event), w, h, url))
                return
        # 渲染 / 上传失败 → 落到下方文本保底

    def _n(v):
        return '—' if v is None else v

    # 涨跌对比昨日同时段
    lines = [
        f'📈 LGT-Bot 数据统计 (截至{time.strftime("%H:%M")})',
        f'🎮 今日对局: {_n(g.get("today_matches"))} 局'
        f'{helpers.delta_suffix(g.get("today_matches"), g.get("yesterday_matches_same_span"))}',
        f'👤 活跃玩家: {_n(g.get("today_players"))} 人'
        f'{helpers.delta_suffix(g.get("today_players"), g.get("yesterday_players_same_span"))}',
        f'👥 活跃群聊: {_n(g.get("today_groups"))} 个'
        f'{helpers.delta_suffix(g.get("today_groups"), g.get("yesterday_groups_same_span"))}',
    ]
    # bot 规模 —— 括号里是今日净变化(不是与昨日对比),0 显示「持平」
    def _net(v):
        if v is None:
            return ''
        v = int(v)
        return f'（↑{v}）' if v > 0 else (f'（↓{abs(v)}）' if v < 0 else '（持平）')

    if g.get('bot_friends') is not None:
        lines.append(f'🧑‍🤝‍🧑 好友总数: {_n(g.get("bot_friends"))} 人'
                     f'{_net(g.get("bot_friends_delta"))}')
    if g.get('bot_groups') is not None:
        lines.append(f'🏠 群聊总数: {_n(g.get("bot_groups"))} 个'
                     f'{_net(g.get("bot_groups_delta"))}')
    top_today = (g.get('top_games_today') or [])[:3]
    if top_today:
        lines.append('🔥 今日游戏榜:')
        lines += [f'  {i}、{t["game_name"]} ({t["count"]}局)'
                  for i, t in enumerate(top_today, 1)]
    top_players = (g.get('top_players_today') or [])[:3]
    if top_players:
        lines.append('👑 玩家参与榜:')
        lines += [f'  {i}、{helpers.sanitize_md_name(p["display"])} ({p["count"]}局)'
                  for i, p in enumerate(top_players, 1)]
    trend = g.get('trend_10d') or []
    if trend:
        # 近10日的涨跌对比「上一个 10 日」整期(prev10_matches,不做时段对齐)
        total10 = sum(t['count'] for t in trend)
        lines.append(f'📅 近10日对局: {total10} 局'
                     f'{helpers.delta_suffix(total10, g.get("prev10_matches"))}')
    pq = g.get('push_quota') or {}
    if pq.get('shown'):
        if pq.get('no_permission'):
            # 非全量群:额度数字无意义,给黄色警告 + 授权指引
            lines.append('⚠️ 本群未开启全量消息权限，无法推送主动消息')
            lines.append('   请 @机器人 发送「全量申请」完成授权')
        else:
            scope = '本群' if pq['is_group'] else '本私信'
            total = f' · {"群" if pq["is_group"] else "私信"}总计 {pq.get("total", 0)} 条'
            if pq['limit']:
                if pq['exhausted']:
                    icon, tail = '⚠️', '（已用满，改用刷新按钮，次日 0 点恢复）'
                elif pq.get('near_limit'):
                    icon = '⚠️'
                    tail = f'（即将用尽，剩余 {pq["remaining"]} 条）'
                else:
                    icon, tail = '📮', ''
                lines.append(f'{icon} {scope}今日主动消息: '
                             f'{pq["used"]}/{pq["limit"]} 条{tail}{total}')
            else:
                lines.append(f'📮 {scope}今日主动消息: {pq["used"]} 条{total}')
    lines.append(f'🕒 查询耗时: {elapsed}ms')
    await event.reply(_with_at(_at(event), '\n'.join(lines)))


def _stats_sub_denied(event, gid: str) -> str:
    """订阅 / 退订的权限闸:只在群聊里、只给群主 / 群管理员;放行返回空串。按钮回调没有群身份,两条指令只认消息事件(菜单里的「订阅统计」是回填按钮)。"""
    if not (event.is_group and gid):
        return '❌ 请在群聊中使用此指令'
    if (getattr(event, 'member_role', '') or '') not in _GROUP_ADMIN_ROLES:
        return '⚠️ 仅群主 / 群管理员可设置本群的统计订阅'
    return ''


@handler(_P_SUBSCRIBE,
         name='订阅统计',
         desc='群主 / 群管理员订阅本群每日数据统计推送（需主动权限），可指定时间（默认 23:00）',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS)
@_bound_bot_only
async def lgtbot_subscribe_stats(event, match):
    """「订阅统计 [HH:MM]」:订阅本群每日数据统计,已订阅时改推送时间;没开主动推送权限的群不能订阅。"""
    if await _reject_unresolved(event):
        return
    gid = event.group_id or ''
    err = _stats_sub_denied(event, gid)
    if err:
        await event.reply(_with_at(_at(event), err))
        return
    if not helpers.can_push_group(gid):
        await event.reply(_with_at(_at(event), '⚠️ 本群未开启主动消息权限，暂时无法订阅统计'), buttons=buttons.build_full_volume_apply_button())
        return
    arg = ((match.group(1) or '') if match else '').strip()
    hhmm = scheduler.parse_hhmm(arg) if arg else scheduler.SUB_DEFAULT_TIME
    if hhmm is None:
        await event.reply(_with_at(_at(event), '❌ 时间格式应为 HH:MM，例如：订阅统计 23:00'))
        return
    new = scheduler.subscribe(gid, hhmm, event.user_id or '')
    audit.record('schedule', '订阅统计' if new else '修改订阅时间', f'群 {gid}，每天 {hhmm}', src=audit.SRC_CMD)
    await event.reply(_with_at(_at(event), f'✅ 已订阅本群数据统计，每天 {hhmm} 推送当日数据' if new else f'✅ 已将本群数据统计的推送时间改为每天 {hhmm}'))


@handler(_P_UNSUBSCRIBE,
         name='取消订阅',
         desc='群主 / 群管理员取消本群每日数据统计推送',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS)
@_bound_bot_only
async def lgtbot_unsubscribe_stats(event, match):
    """「取消订阅」:权限同订阅,没开主动推送权限也能退订。"""
    if await _reject_unresolved(event):
        return
    gid = event.group_id or ''
    err = _stats_sub_denied(event, gid)
    if err:
        await event.reply(_with_at(_at(event), err))
        return
    if not scheduler.unsubscribe(gid):
        await event.reply(_with_at(_at(event), '⚠️ 本群尚未订阅数据统计'))
        return
    audit.record('schedule', '取消订阅统计', f'群 {gid}', src=audit.SRC_CMD)
    await event.reply(_with_at(_at(event), '✅ 已取消订阅本群数据统计'))


@handler(_P_TROUBLE,
         name='疑难解答',
         desc='读取 data/troubleshooting.txt 实时返回常见问题与解答',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_troubleshooting(event, match):
    """收到「疑难解答」(文本或按钮)→ 把 txt 文件内容包在代码块里 reply。

    结构与 ``lgtbot_update_notice`` 完全对称(标题 + 分隔线 + 代码块),
    管理员通过编辑 ``data/troubleshooting.txt`` 热更新内容。首次访问时
    文件不存在,会自动用 ``_DEFAULT_TROUBLESHOOTING`` 中预置的 Q&A 创建。
    """
    if event.is_interaction and not _answer_button(event):
        return
    content = _read_troubleshooting()
    md = (
        '## ❓ 疑难解答\n'
        '\n'
        '---\n'
        '\n'
        f'```常见问题\n{content}\n```'
    )
    await event.reply(md, buttons=buttons.build_support_buttons())


# ──────── 赞助支持(默认关闭) ────────────────────────

_SPONSOR_NOTE = (
    '如果您有游戏投稿、更新建议，欢迎联系铁蛋 🌹'
)


@handler(_P_SPONSOR,
         name='赞助支持',
         desc='读取 data/sponsors.txt 实时返回赞助鸣谢名单（需开启 sponsor_enabled）',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_sponsor(event, match):
    """收到「赞助支持」(文本或按钮)→ 回鸣谢名单 + 简短说明 + 两个链接按钮。

    名单用**引用块**而非代码块渲染:引用保留 markdown 行内语法,管理员想给某个
    名字加粗或加 emoji,直接在 ``sponsors.txt`` 里写就行。

    ``buttons.SPONSOR_ENABLED`` 关闭时**完全隐藏本功能** —— 消息事件按
    ``lgtbot_about`` 的套路原样转发给引擎(``_from_exclusive=True`` 跳过专属指令
    闸),第三方部署方的用户只会看到引擎自己的响应,察觉不到插件里有赞助菜单。
    """
    if not buttons.SPONSOR_ENABLED:
        # INTERACTION 只可能来自历史消息里的旧按钮(开关关闭后不再生成按钮),ack 掉即可 —— 引擎没有对应的元指令可转发。
        if event.is_interaction:
            _answer_button(event)
            return
        await lgtbot_dispatch(event, match, _from_exclusive=True)
        return
    if event.is_interaction and not _answer_button(event):
        return
    md = (
        '## ❤️ 赞助鸣谢\n'
        '\n'
        f'{_as_quote(_read_sponsors())}\n'
        '\n'
        f'{_SPONSOR_NOTE}'
    )
    await event.reply(md, buttons=buttons.build_sponsor_buttons())


# ──────── 玩家头衔(所有人可用) ─────────────────────────────────────────────
# 头衔由面板「头衔系统」发放,玩家只能查看、装备与卸下;新建 / 加入房间时的播报见 callbacks。

_TITLE_RE = re.compile(_P_TITLE)
_TITLE_SUB_RE = re.compile(r'^(我的|列表|获取|装备|卸下)\s*(.*)$')
_NO_TITLES = '您还没有头衔'
_TITLE_MISSING = {'missing': '❌ 您没有这个头衔，发送「头衔 我的」查看序号与名称', 'missing_some': '❌ 其中有您没有的头衔，发送「头衔 我的」查看序号与名称'}
_MY_TITLES_WIDE = 15          # 已收集(不算限定)这么多个起「头衔 我的」也排五列,防止图片拖得太长
# 子指令做成点击回填的指令链接;「头衔 装备」「头衔 卸下」末尾留空格,让玩家接着补序号或名称
_TITLE_HELP_MD = (
    '## 🏅 头衔帮助\n'
    '\n'
    '---\n'
    '\n'
    f'{buttons.cmd_input("/头衔 我的", "我的头衔")}：查看持有的头衔\n'
    f'{buttons.cmd_input("/头衔 列表", "头衔列表")}：查看全部头衔\n'
    f'{buttons.cmd_input("/头衔 获取", "头衔获取")}：查看头衔获取规则\n'
    f'{buttons.cmd_input("/头衔 装备 ", "装备头衔")}：发送「头衔 装备 序号/名称」装备头衔，可同时装备多个（空格分隔）\n'
    f'{buttons.cmd_input("/头衔 卸下 ", "卸下头衔")}：发送「头衔 卸下 序号/名称」卸下头衔，「头衔 卸下 全部」卸下全部头衔\n'
)
_TITLE_DRAW_HEAD = '## 🏆 头衔获取\n\n---\n\n'
_titles_dep_warned = False


def _title_cells(ts: list, b: dict, owned: dict, first: int = 0, label: bool = False) -> list:
    """头衔 → 图片格子;``owned`` 是持有的头衔名 → 数量,``first`` 非 0 时从它开始标序号(与「头衔 装备 序号」一致),``label`` 在名字下方写分类,套装 / 系列的成员标上它的名称。"""
    cats = set(b['categories'])
    set_of = {t: s['name'] for s in b['sets'] for t in s['titles']}
    return [{'name': t['name'], 'hex': b['colors'].get(t['color'], titles.UNKNOWN_COLOR['hex']), 'owned': t['name'] in owned,
             'equipped': t['name'] in b['equipped'], 'index': first + i if first else 0,
             'label': (t['category'] if t['category'] in cats else titles.UNKNOWN_CATEGORY) if label else '', 'tag': set_of.get(t['name'], ''), 'count': owned.get(t['name'], 0)}
            for i, t in enumerate(ts)]


def _list_cells(ts: list, b: dict, owned: dict) -> list:
    """头衔列表的格子:套装 / 系列合成一格放在第一个成员的位置;持有任一成员即点亮,装备着成员就标装备中,整套都有的套装写套数。"""
    sets_ = {t: s for s in b['sets'] for t in s['titles']}
    cells, done = [], set()
    for t in ts:
        s = sets_.get(t['name'])
        if s is None:
            cells += _title_cells([t], b, owned)
        elif s['name'] not in done:
            done.add(s['name'])
            have = sum(m in owned for m in s['titles'])
            full = s['kind'] == 'set' and have == len(s['titles'])
            cells.append({'name': s['name'], 'hex': b['colors'].get(s['color'], titles.UNKNOWN_COLOR['hex']), 'owned': have > 0,
                          'equipped': any(m in b['equipped'] for m in s['titles']), 'index': 0, 'label': '', 'count': min(owned[m] for m in s['titles']) if full else 0,
                          'tag': f'套装 {len(s["titles"])}个' if s['kind'] == 'set' else f'系列 {have} / {len(s["titles"])}'})
    return cells


async def _reply_titles_image(event, title: str, sub: str, sections: list, footer: str, cols: int, empty: str = '', badge: str = '') -> None:
    """头衔图片回执:缺依赖时提示安装,不做文字回退;配了图床走 markdown 内嵌并带 @,否则直接回复图片(媒体消息不解析 @)。``empty`` 是一个格子都没有时图里的提示,``badge`` 写在标题右侧。"""
    global _titles_dep_warned
    missing = titles_image.missing_dependency()
    if missing:
        if not _titles_dep_warned:
            _titles_dep_warned = True
            log.warning(f'头衔图片渲染{missing},「头衔 我的」「头衔 列表」不可用')
        await event.reply(_with_at(_at(event), f'❌ 头衔图片渲染{missing}，请联系管理员安装'))
        return
    loop = asyncio.get_running_loop()
    img = await loop.run_in_executor(None, titles_image.render, title, sub, sections, footer, cols, empty, badge)
    if not img:
        await event.reply(_with_at(_at(event), '❌ 头衔图片生成失败，请稍后再试'))
        return
    await _send_png(event, title, img, 'lgtbot_titles.png')


async def _send_png(event, title: str, img: bytes, filename: str, rows: list | None = None) -> None:
    """配了图床走 markdown 内嵌并带 @ 与按钮 ``rows``,否则直接回复图片(媒体消息不解析 @、挂不了按钮)。"""
    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    is_group = bool(event.is_group and gid)
    if uploader.SELECTED_BACKEND:
        url = await uploader.upload_image(img, filename, target_id=(gid if is_group else uid), target_is_uid=not is_group)
        if url:
            w, h = uploader.get_image_size(img)
            md = _with_at(_at(event), f'![{title} #{w}px #{h}px]({url})')
            await (event.reply(md, buttons=rows) if rows else event.reply(md))
            return
    await event.reply_image(img)


def _whose(uid: str) -> str:
    name = userinfo.display_name(uid)
    return f'{name}　' if name else ''


@handler(_P_TITLE,
         name='头衔',
         desc='查看持有的头衔与全部头衔、装备与卸下头衔',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_title(event, match):
    """「头衔」主指令:后面接什么都在这里处理,「我的」「列表」「获取」「装备 …」「卸下 …」以外一律回头衔帮助(挂「我的背包」「查看商店」),不转给引擎;「我的头衔」同「头衔 我的」;全量群里没叫机器人时只认这五个子指令,其余当闲聊不回。"""
    if event.is_interaction and not _answer_button(event):
        return
    if await _reject_unresolved(event):
        return
    m = match or _TITLE_RE.match((event.content or '').strip())
    sub = _TITLE_SUB_RE.match((m.group(1) or m.group(2) or '').strip() if m else '')
    cmd, arg = (sub.group(1), sub.group(2).strip()) if sub else ('', '')
    if cmd == '装备':
        await _title_equip(event, arg)
    elif cmd == '卸下':
        await _title_unequip(event, arg)
    elif cmd == '我的' and not arg:
        await _title_mine(event)
    elif cmd == '列表' and not arg:
        await _title_list(event)
    elif cmd == '获取' and not arg:
        await event.reply(_TITLE_DRAW_HEAD + titles.draw_rules(event.group_id if event.is_group else '', event.user_id or ''))
    elif not _is_chatter(event):
        await event.reply(_TITLE_HELP_MD, buttons=[[buttons.BTN_BACKPACK, buttons.BTN_SHOP]])


def _equipped_badge(b: dict) -> str:
    """装备着多个时写在标题右侧的数量,头衔列表与我的头衔共用。"""
    return f'已装备 {len(b["equipped"])} 个' if len(b['equipped']) > 1 else ''


async def _title_mine(event) -> None:
    """持有的头衔图片:「限定」是不在头衔库里的头衔,「已收集」是库内头衔,格子下方写分类,已收集的多时排五列;序号与「头衔 装备 序号」一致。标题下写头衔总数,获取开着时加上今日还可获取几次(用完时写已用完);装备着多个时标题右侧写装备了几个;没有头衔时图里只写提示。"""
    uid = event.user_id or ''
    b = titles.board(uid)
    left = titles.draw_remaining(uid)
    sub = f'{_whose(uid)}共 {len(b["mine"])} 个头衔'
    if left is not None:
        sub += f' · 今日还可获取 {left} 次' if left else ' · 今日获取次数已用完'
    if not b['mine']:
        await _reply_titles_image(event, '我的头衔', sub, [], '发送「头衔 列表」查看全部头衔', 3, empty=_NO_TITLES)
        return
    owned = {t['name']: t.get('count', 1) for t in b['mine']}
    collected = b['mine'][len(b['custom']):]
    sections = [('限定', _title_cells(b['custom'], b, owned, 1, label=True)),
                ('已收集', _title_cells(collected, b, owned, len(b['custom']) + 1, label=True))]
    cols = 5 if len(collected) >= _MY_TITLES_WIDE else 3
    await _reply_titles_image(event, '我的头衔', sub, sections, '发送「头衔 装备 序号/名称」装备头衔，「头衔 卸下 序号/名称」卸下头衔', cols, badge=_equipped_badge(b))


async def _title_list(event) -> None:
    """头衔库全表图片:自己的限定头衔在最前,其余按分类分组、组内按颜色,套装 / 系列合成一格;没持有的调淡,装备中的高亮;装备着多个时标题右侧写装备了几个。"""
    uid = event.user_id or ''
    b = titles.board(uid)
    if not b['library'] and not b['custom']:
        await event.reply(_with_at(_at(event), '头衔库里还没有头衔'))
        return
    owned = {t['name']: t.get('count', 1) for t in b['mine']}
    have = sum(t['name'] in owned for t in b['library'])
    sections = [('限定', _list_cells(b['custom'], b, owned))]
    sections += [(cat, _list_cells([t for t in b['library'] if t['category'] == cat], b, owned)) for cat in b['categories']]
    sections.append((titles.UNKNOWN_CATEGORY, _list_cells([t for t in b['library'] if t['category'] not in b['categories']], b, owned)))
    sub = f'{_whose(uid)}已收集 {have} / {len(b["library"])}' + (f' · 限定 {len(b["custom"])}' if b['custom'] else '')
    await _reply_titles_image(event, '头衔列表', sub, sections, '发送「头衔 我的」查看序号，「头衔 装备 序号/名称」装备头衔', 5, badge=_equipped_badge(b))


def _rendered(ts: list) -> str:
    return '、'.join(titles.render(t) for t in ts)


def _random_tail(n: int) -> str:
    """装备着多个时补一行说明播报怎么挑。"""
    return f'\n当前装备 {n} 个，播报时随机选取' if n > 1 else ''


async def _title_equip(event, ref: str) -> None:
    """「头衔 装备 <序号|头衔名 …>」,可以一次写多个,追加在已装备的后面;「无」同「头衔 卸下 全部」;玩家自己换装备不记审计。回复都挂「我的头衔」,用法提示再加「装备头衔」。"""
    uid = event.user_id or ''
    if ref == '无':
        await _title_unequip(event, '全部')
        return
    if not ref:
        text = '💡 用法：头衔 装备 序号/头衔名，多个用空格隔开，可发送「头衔 我的」查看序号与名称；发送「头衔 卸下 序号/头衔名」卸下头衔'
    else:
        res, err = titles.equip(uid, ref)
        if err:
            text = _NO_TITLES if err == 'none' else _TITLE_MISSING[err]
        elif not res['added']:
            text = f'您已经装备：{_rendered(res["titles"])}'
        else:
            text = f'✅ 已装备头衔：{_rendered(res["added"])}' + _random_tail(len(res['after']))
    await event.reply(_with_at(_at(event), text), buttons=buttons.build_title_equip_buttons(None if ref else buttons.BTN_TITLE_EQUIP))


async def _title_unequip(event, ref: str) -> None:
    """「头衔 卸下 <序号|头衔名 …|全部>」,可以一次写多个;玩家自己换装备不记审计。回复都挂「我的头衔」,用法提示再加「卸下头衔」。"""
    uid = event.user_id or ''
    if not ref:
        text = '💡 用法：头衔 卸下 序号/头衔名，多个用空格隔开；发送「头衔 卸下 全部」卸下全部头衔'
    else:
        every = ref == '全部'
        res, err = titles.unequip(uid, None if every else ref)
        if err:
            text = _NO_TITLES if err == 'none' else _TITLE_MISSING[err]
        elif not res['removed']:
            text = '您当前没有装备头衔' if every else '您没有装备' + ('这个头衔' if len(res['titles']) == 1 else '这些头衔')
        else:
            text = ('✅ 已卸下全部头衔' if every else f'✅ 已卸下头衔：{_rendered(res["removed"])}') + _random_tail(len(res['after']))
    await event.reply(_with_at(_at(event), text), buttons=buttons.build_title_equip_buttons(None if ref else buttons.BTN_TITLE_UNEQUIP))


# ──────── 胜点商店与背包(所有人可用) ───────────────────────────────────────
# 商品由面板「胜点商店」上架;买到的先放进背包,在背包里使用。购买与使用记审计(来源为指令)。

_SHOP_RE = re.compile(_P_SHOP)
_BACKPACK_RE = re.compile(_P_BACKPACK)
_SHOP_SUB_RE = re.compile(r'^购买\s*(.*)$')
_BACKPACK_SUB_RE = re.compile(r'^使用\s*(.*)$')
_SHOP_HELP_MD = (
    '## 🛒 商店与背包\n'
    '\n'
    '---\n'
    '\n'
    f'{buttons.cmd_input("/商店", "胜点商店")}：查看商品与价格\n'
    f'{buttons.cmd_input("/商店 购买 ", "购买物品")}：发送「商店 购买 序号/名称」用胜点购买，购买后进入背包\n'
    f'{buttons.cmd_input("/背包", "我的背包")}：查看背包物品与个人胜点\n'
    f'{buttons.cmd_input("/背包 使用 ", "使用物品")}：发送「背包 使用 序号/名称」使用物品\n'
)
_shop_dep_warned = False


def _colors() -> dict:
    return {c['name']: c['hex'] for c in titles.colors()}


async def _reply_shop_image(event, label: str, title: str, render, *args, rows: list | None = None) -> None:
    """商店 / 背包图片回执,``label`` 是缺依赖或渲染失败时提示里的名字,``rows`` 是图下的按钮(走图床时才挂得上);其余同头衔图片。"""
    global _shop_dep_warned
    missing = titles_image.missing_dependency()
    if missing:
        if not _shop_dep_warned:
            _shop_dep_warned = True
            log.warning(f'商店图片渲染{missing},「商店」「背包」不可用')
        await event.reply(_with_at(_at(event), f'❌ {label}图片渲染{missing}，请联系管理员安装'))
        return
    img = await asyncio.get_running_loop().run_in_executor(None, render, *args)
    if not img:
        await event.reply(_with_at(_at(event), f'❌ {label}图片生成失败，请稍后再试'))
        return
    await _send_png(event, title, img, 'lgtbot_shop.png', rows)


@handler(_P_SHOP,
         name='商店',
         desc='查看胜点商店、用胜点购买商品',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_shop(event, match):
    """「商店」看商品图,买得起任一商品时图下挂「购买物品」;「商店 购买 序号/名称」购买;其余回商店帮助,全量群里没叫机器人时当闲聊不回。"""
    if event.is_interaction and not _answer_button(event):
        return
    if await _reject_unresolved(event):
        return
    m = match or _SHOP_RE.match((event.content or '').strip())
    arg = (m.group(1) or '').strip() if m else ''
    sub = _SHOP_SUB_RE.match(arg)
    if not arg:
        uid = event.user_id or ''
        pts, items = points.balance(uid), [shop.describe(p) for p in shop.products()]
        rows = [[buttons.BTN_SHOP_BUY]] if any(p['price'] <= pts for p in items) else None
        await _reply_shop_image(event, '商店', '商店', shop_image.render_shop, _whose(uid), pts, items, _colors(), rows=rows)
    elif sub:
        await _shop_buy(event, sub.group(1).strip())
    elif not _is_chatter(event):
        await event.reply(_SHOP_HELP_MD)


async def _shop_buy(event, ref: str) -> None:
    """「商店 购买 序号/名称」:买到的放进背包,回复挂「立即使用」与「我的背包」;用法与出错的提示都不复述输入。"""
    uid = event.user_id or ''
    if not ref:
        await event.reply(_with_at(_at(event), '💡 用法：商店 购买 序号/名称，可发送「商店」查看商品序号与名称'), buttons=[[buttons.BTN_SHOP]])
        return
    res, err = shop.buy(uid, ref)
    if not err:
        p = res['product']
        audit.record('points', '购买商品', f'{titles.player_label(uid)}：「{p["name"]}」，胜点 -{p["price"]}，剩余 {res["points"]}', src=audit.SRC_CMD)
        await event.reply(_with_at(_at(event), f'✅ 购买成功：「{p["name"]}」已放进背包，剩余胜点 {res["points"]}'), buttons=buttons.build_bought_buttons(p['name']))
        return
    if err == 'poor':
        p = res['product']
        text = f'❌ 胜点不足：「{p["name"]}」需要 {p["price"]} 胜点，您当前有 {res["points"]} 胜点'
    elif err == 'full':
        text = f'❌ 背包最多放 {shop.ITEMS_MAX} 种物品，请先使用一些物品再购买'
    elif err == 'stack':
        text = f'❌ 「{res["product"]["name"]}」最多放 {shop.COUNT_MAX} 个，请先使用一些再购买'
    else:
        text = '❌ 没有这个商品，发送「商店」查看商品序号与名称'
    await event.reply(_with_at(_at(event), text), buttons=[[buttons.BTN_SHOP]])


@handler(_P_BACKPACK,
         name='背包',
         desc='查看背包物品与胜点、使用物品',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_backpack(event, match):
    """「背包」看物品图,图下挂「查看商店」,有能使用的物品时左边再挂「使用物品」;「背包 使用 序号/名称」使用物品;其余回商店帮助,全量群里没叫机器人时当闲聊不回。"""
    if event.is_interaction and not _answer_button(event):
        return
    if await _reject_unresolved(event):
        return
    m = match or _BACKPACK_RE.match((event.content or '').strip())
    arg = (m.group(1) or '').strip() if m else ''
    sub = _BACKPACK_SUB_RE.match(arg)
    if not arg:
        uid = event.user_id or ''
        items = [shop.describe(it) for it in shop.backpack(uid)]
        rows = [[buttons.BTN_BAG_USE, buttons.BTN_SHOP] if any(it['usable'] for it in items) else [buttons.BTN_SHOP]]
        await _reply_shop_image(event, '背包', '背包', shop_image.render_backpack, _whose(uid), points.balance(uid), points.today_counts().get(uid, 0), items, _colors(), rows=rows)
    elif sub:
        await _backpack_use(event, sub.group(1).strip())
    elif not _is_chatter(event):
        await event.reply(_SHOP_HELP_MD)


async def _backpack_use(event, ref: str) -> None:
    """「背包 使用 序号/名称」:头衔包打开后获得一个头衔,提示同胜利获取,还有剩下的再写剩余数量;没有可获得的头衔时不消耗物品,不重复模式下已集齐也照样开出(重复)头衔。回复挂「我的头衔」与「我的背包」,打开后还有剩下的改挂「继续使用」与「我的头衔」,用法提示与找不到物品只挂「我的背包」;不复述输入。"""
    uid = event.user_id or ''
    rows = [[buttons.BTN_MY_TITLES, buttons.BTN_BACKPACK]]
    if not ref:
        text = '💡 用法：背包 使用 序号/名称，可发送「背包」查看物品序号与名称'
        rows = [[buttons.BTN_BACKPACK]]
    else:
        res, err = shop.use(uid, ref)
        name = f'「{res["item"]["name"]}」' if res else ''
        if err == 'missing':
            text = '❌ 背包里没有这个物品，发送「背包」查看物品序号与名称'
            rows = [[buttons.BTN_BACKPACK]]
        elif err == 'unusable':
            text = f'❌ {name}不能使用'
        elif err == 'empty':
            text = f'❌ {name}无法使用：没有可获得的头衔，物品保留在背包中'
        else:
            got = '、'.join(f'「{t["name"]}」' for t in res['result']['titles'])
            audit.record('points', '使用物品', f'{titles.player_label(uid)}：打开{name}，获得 {got}', src=audit.SRC_CMD)
            text = f'🎁 打开{name}\n{titles.draw_notice(res["result"])}' + (f'\n剩余 {res["left"]} 个' if res['left'] else '')
            if res['left']:
                rows = buttons.build_use_again_buttons(res['item']['name'])
    await event.reply(_with_at(_at(event), text), buttons=rows)


# ──────── /关于 抢占(优于系统插件的同名指令) ───────────────────────────────
# 系统插件 ``plugins/system/app/basic.py::about_info`` 也注册了 ``^关于$``(priority=0,展示框架级机器人信息);
# 在本 bot 上发 ``/关于`` 应优先看到引擎自带的 about 回执,所以 priority=50 + block=True 抢占后转发给 lgtbot_dispatch。

@handler(_P_ABOUT,
         name='LGTBot 关于',
         desc='查看 LGTBot 版本、作者、仓库链接',
         priority=50,
         block=True,
         event_types=_LGT_MSG_EVENTS)
@_bound_bot_only
async def lgtbot_about(event, match):
    await lgtbot_dispatch(event, match, _from_exclusive=True)


# ──────── 消息派发 ────────────────────────────────────────────────────────

NUDGE_COOLDOWN = 30.0   # 同一个群 / 私信里戳一戳回菜单的最小间隔秒数
_nudge_last: dict[str, float] = {}      # 群 / 用户 ID → 上次回菜单的 monotonic 时刻


def _nudge_due(chat_id: str) -> bool:
    """这次戳一戳要不要回菜单:连着戳只回第一次,冷却从上次回复起算。"""
    now = time.monotonic()
    for k in [k for k, t in _nudge_last.items() if now - t >= NUDGE_COOLDOWN]:
        del _nudge_last[k]
    if chat_id in _nudge_last:
        return False
    _nudge_last[chat_id] = now
    return True


@handler(r'.*',
         name='LGTBot 消息派发',
         desc='把群 @bot / 私聊 / 全量群 @bot 消息派发给 LGTBot C++ 引擎',
         priority=-100,
         event_types=_LGT_MSG_EVENTS, ignore_at_check=True)
@_bound_bot_only
async def lgtbot_dispatch(event, match, *, _from_exclusive=False, _nudge=False):
    """将所有群 @ / 私聊消息派发给 LGTBot 引擎（不消费事件，其他插件仍可处理）。

    ``ignore_at_check=True`` 让框架把全量群的 non-AT 消息也派进来,但本 handler
    regex 是 ``.*`` 会吞日常对话 —— 所以本体里强制再过一道 is_at_self 闸:
    群里没 @bot 的消息直接 return,等同于 LGTBot 仍只对 @bot 触发响应。
    """
    if not state.started:
        return

    # GROUP_MESSAGE_CREATE 事件本身就是该群开了「全量消息」权限的直接证据(群主没授权根本不会投递),
    # 比框架 non_at_message 配置更准;note_group_message 还借这个最快的变动信号顺带探一次主动推送权限。
    if event.event_type == GROUP_MESSAGE_CREATE and event.group_id:
        helpers.note_group_message(event.group_id)

    # 全量群里的日常对话必须挡掉(避免 r'.*' + ignore_at_check 把所有群消息都派给引擎),判定见 _addressed_content
    content = '' if _nudge else _addressed_content(event)
    if content is None:
        _note_chat_ref(event)
        return

    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''

    # 专属指令排除闸(见 _EXCLUSIVE_RES 注释):不依赖框架 block 语义,引擎不重复收到专属指令。
    if not _from_exclusive and _is_exclusive_command(content):
        return

    # 屏蔽指令闸(内置 BUILTIN_BLOCKED_COMMANDS + config.yaml blocked_commands):其他插件的指令在此拦下,不再转发给引擎。
    if _is_blocked_command(content):
        log.info(f'🚫 [屏蔽指令] 命中屏蔽指令表，跳过引擎派发: {content[:30]!r}')
        return

    # 身份异常闸:放在专属 / 屏蔽两道闸之后,免得与专属 handler 的回复重复;在登记被动引用之前。
    if await _reject_anonymous(event, content):
        return

    # 超级管理员权限闸:群管理员执行**非 %中断** 的管理指令 → 插件明确拒绝,不派发给引擎。
    if _deny_super_admin_cmd(event, content, uid):
        log.info(f'🔒 [超管拒绝] 群管 {uid} 无超级管理员权限: {content[:30]!r}')
        denied = _super_admin_denied_text(uid)
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), denied)
        await event.reply(denied)
        return

    # 「计划重启」维护闸:仅拦新建房间,回维护提示,不派发给引擎。
    # 放在 refresh_ref 之前 —— 该消息不进配额表,提示走消息自己的被动额度。
    # 底部挂官方群 / 问题反馈 link 按钮 —— 与 callback 按钮不同,即将 execv 重启时仍可点。
    if _should_block_new_game(content):
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), '[计划重启维护提示]')
        await event.reply(_planned_restart_notice(), buttons=buttons.build_support_buttons())
        return

    # 停用游戏闸:面板停用的游戏立即不能开局、不能查看信息,无需引擎重启;停用后引擎重启前随机游戏暂停。
    notice, mark = _game_gate(content)
    if notice:
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), mark)
        await event.reply(notice, buttons=buttons.build_game_list_buttons())
        return

    # 昵称写回:框架自身按「首见即定」记录 users.name,这里补"最新化" ——
    # 与内存缓存比对,真变化才经 db_queue 落框架库(活跃跟踪已由框架完成)。
    if uid:
        userinfo.note_username(uid, getattr(event, 'username', '') or '')

    # 用户消息 → 用 msg_id 刷新被动引用配额（新一轮额度,群 5 条 / 私信 4 条）
    # 两条分支互斥:群消息的 msg_id 不进私信池,私信只在没有自己的引用时借发送者本人的(需好友关系,与群内回复共用次数,见 quota.borrow_group_ref)。
    appid_str = event.appid or ''
    if event.message_id:
        if event.is_group and gid:
            quota.refresh_ref(helpers.target_key(gid, False), 'msg_id', event.message_id, appid_str, uid=uid)
        elif event.is_direct and uid:
            quota.refresh_ref(helpers.target_key(uid, True), 'msg_id', event.message_id, appid_str)

    # 空消息（仅 @bot）与戳一戳 → 回欢迎菜单，不进 LGTBot 引擎
    if not content:
        if _nudge and not _nudge_due(gid or uid):
            return
        page_logs.log_incoming(uid, gid, f'({"戳一戳" if _nudge else "空消息"}：触发欢迎菜单)')
        # 欢迎菜单走 event.reply,同样消耗这条 msg_id 一条引用额度(QQ 按 msg_id 计总数,不区分发送入口),先把计数烧掉 1 条对齐;
        # 分支条件与上方 refresh_ref 镜像 —— refresh 没发生就不烧。
        if event.message_id:
            if event.is_group and gid:
                quota.mark_used(helpers.target_key(gid, False), event.message_id)
            elif event.is_direct and uid:
                quota.mark_used(helpers.target_key(uid, True), event.message_id)
        await _send_welcome_menu(event)
        return

    page_logs.log_incoming(uid, gid if event.is_group else '', content)

    # 单机局游戏名兜底:派发前从「/新游戏 X」命令抓游戏名(见 _capture_pending_game_name)
    _capture_pending_game_name(content, event, gid, uid)

    # 新群首次建房 → 额外推一条紧急公告(公告已启用且该群没通知过时才发)
    _prewarm_nickname(content, uid)
    _prewarm_push_permission(event.group_id or '', content)
    await _maybe_notify_urgent(event, content, gid)

    # 群管发的 /中断:给随后那条中断投票广播预约「强制中断游戏」按钮
    _mark_force_interrupt_hint(event, content, gid)

    # 派发给 C++ 引擎（独立线程，避免 C++ match-lock 与 asyncio loop 互锁）
    try:
        if event.is_group and gid:
            threading.Thread(
                target=_run_engine,
                args=(boot.LGTBot_ElainaBot.on_public_message, (content, uid, gid), uid),
                daemon=True,
            ).start()
        elif event.is_direct and uid:
            threading.Thread(
                target=_run_engine,
                args=(boot.LGTBot_ElainaBot.on_private_message, (content, uid), uid),
                daemon=True,
            ).start()
    except Exception as e:
        log.warning(f'派发消息失败: {e}')


@on_nudge(name='欢迎菜单',
          desc='戳一戳机器人，回复欢迎菜单 (等同于单独 @bot)')
async def lgtbot_nudge(event):
    """戳机器人按单独 @ 机器人处理:正文是平台拼的「某某戳了戳你」,不能当指令。只服务绑定 bot 的判断在 ``lgtbot_dispatch`` 里。"""
    await lgtbot_dispatch(event, None, _nudge=True)


# ──────── INTERACTION:两类 callback 按钮 ──────────────────────────────────
# QQ INTERACTION_CREATE 事件由 type=1 callback 按钮点击触发,event.content 是按钮的 data 字段。
# 两个 handler 用互斥 regex 划分职责:
#   1. 「🔄 刷新会话」按钮(data == quota.RELAY_BUTTON_DATA)—— lgtbot_interaction_relay 只 ack + 用 event_id
#      续一轮被动引用配额,不走 LGTBot 引擎,也不受按钮冷却限制:每次点击都是一轮完整的新额度。
#   2. 其他所有 data 等同于用户主动发送这段文字 —— lgtbot_interaction_dispatch 镜像 lgtbot_dispatch 派进引擎,
#      配额用 event_id 续(INTERACTION 没有 msg_id,但 event_id 是独立的一轮新额度)。

@handler(rf'^{re.escape(quota.RELAY_BUTTON_DATA)}$',
         name='LGTBot 刷新按钮回调',
         desc='「🔄 刷新会话」按钮点击 → ack + 用新 event_id 续一轮被动回复额度',
         priority=-200,
         event_types={INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_interaction_relay(event, match):
    event.set_callback_code(_CB_OK)

    if not event.event_id:
        return
    appid_str = event.appid or ''
    # event_id 同样带场景:群里点按钮产生的 event_id 不能用于该用户私信,所以两条分支必须互斥。
    if event.is_group and event.group_id:
        quota.refresh_ref(helpers.target_key(event.group_id, False),
                          'event_id', event.event_id, appid_str)
    elif event.is_direct and event.user_id:
        quota.refresh_ref(helpers.target_key(event.user_id, True),
                          'event_id', event.event_id, appid_str)


@handler(rf'^(?!{re.escape(quota.RELAY_BUTTON_DATA)}$).+',
         name='LGTBot 按钮回调派发',
         desc='非刷新 callback 按钮的 data 当作用户消息派发给 LGTBot 引擎',
         priority=-100,
         event_types={INTERACTION_CREATE})
@_bound_bot_only
async def lgtbot_interaction_dispatch(event, match):
    """非刷新 callback:把 button data 当用户消息派发给 LGTBot 引擎。

    与 lgtbot_dispatch 的消息处理流程几乎一致,差异仅:
      · 必须先应答(_answer_button)—— 否则客户端 3s 后弹"请求超时";按钮冷却中到此为止
      · 配额刷新键用 event.event_id('event_id' 类型),而不是 msg_id
        (INTERACTION 没 msg_id,但 event_id 同样能撑起一轮被动回复额度)
    """
    # 应答优先于一切,确保在 3s 时限内回执
    if not _answer_button(event):
        return

    if not state.started:
        return

    content = (event.content or '').strip()
    if not content:
        return

    # 专属指令排除闸(与 lgtbot_dispatch 对称):菜单 / 更新公告 等按钮的 data 与文本指令同文案,
    # 已由同样监听 INTERACTION_CREATE 的专属 handler 处理。
    if _is_exclusive_command(content):
        return

    # 屏蔽指令闸(内置 + 配置)—— 其他插件的 callback 按钮 data 也会落进本 catch-all,与 lgtbot_dispatch 的闸对称。
    if _is_blocked_command(content):
        log.info(f'🚫 [屏蔽指令] 按钮回调命中屏蔽指令表，跳过引擎派发: {content[:30]!r}')
        return

    # 身份异常闸(与 lgtbot_dispatch 对称)
    if await _reject_anonymous(event, content):
        return

    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''

    # 超级管理员权限闸(与 lgtbot_dispatch 的闸对称)—— 按钮 data 也可能是 % 指令。
    if _deny_super_admin_cmd(event, content, uid):
        log.info(f'🔒 [超管拒绝] 群管 {uid} 无超级管理员权限(按钮): {content[:30]!r}')
        denied = _super_admin_denied_text(uid)
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), denied)
        await event.reply(denied)
        return

    # 「计划重启」维护闸 —— 欢迎菜单的游戏快捷按钮(data 为 /新游戏 X)也从这里进引擎,与 lgtbot_dispatch 的闸对称。
    if _should_block_new_game(content):
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), '[计划重启维护提示]')
        await event.reply(_planned_restart_notice(), buttons=buttons.build_support_buttons())
        return

    # 停用游戏闸(与 lgtbot_dispatch 对称)
    notice, mark = _game_gate(content)
    if notice:
        page_logs.log_incoming(uid, gid if event.is_group else '', content)
        page_logs.log_outgoing(gid or uid, not (event.is_group and gid), mark)
        await event.reply(notice, buttons=buttons.build_game_list_buttons())
        return

    # 昵称写回(与 lgtbot_dispatch 对称);INTERACTION 的 username 常为空,note_username 第一层闸直接返回。
    if uid:
        userinfo.note_username(uid, getattr(event, 'username', '') or '')

    appid_str = event.appid or ''
    # 互斥分支同 lgtbot_interaction_relay:event_id 不能跨场景使用
    if event.event_id:
        if event.is_group and gid:
            quota.refresh_ref(helpers.target_key(gid, False),
                              'event_id', event.event_id, appid_str)
        elif event.is_direct and uid:
            quota.refresh_ref(helpers.target_key(uid, True),
                              'event_id', event.event_id, appid_str)

    page_logs.log_incoming(uid, gid if event.is_group else '', content)

    # 单机局游戏名兜底:与 lgtbot_dispatch 对称,按钮 data 若为「/新游戏 X」也抓一手
    _capture_pending_game_name(content, event, gid, uid)

    # 紧急公告通知:菜单「游戏快捷开局」按钮的 data 也是建房命令,与消息路径对称
    _prewarm_nickname(content, uid)
    await _maybe_notify_urgent(event, content, gid)

    try:
        if event.is_group and gid:
            threading.Thread(
                target=_run_engine,
                args=(boot.LGTBot_ElainaBot.on_public_message, (content, uid, gid), uid),
                daemon=True,
            ).start()
        elif event.is_direct and uid:
            threading.Thread(
                target=_run_engine,
                args=(boot.LGTBot_ElainaBot.on_private_message, (content, uid), uid),
                daemon=True,
            ).start()
    except Exception as e:
        log.warning(f'派发按钮回调失败: {e}')


# ──────── 外部消息(消息 API / 面板模拟发送) ─────────────────────────────────
# 以指定玩家的身份把一条消息转给引擎,闸门与真实消息一致。没有真实消息 ID:引擎的回复走该会话已有的被动引用,没有时看主动消息权限。
# 也没有群身份(member_role),群管代理 %中断与「强制中断游戏」按钮都不生效,%指令按本人 openid 交引擎裁决。

class InjectError(Exception):
    """外部消息被拦下:``status`` 为 HTTP 状态码,``code`` 为错误码。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _engine_bound_exclusive(p) -> bool:
    """专属指令里插件不回复、照样交给引擎的:关于、%中断,以及赞助功能关闭时的赞助支持。"""
    return p.pattern in (_P_ABOUT, _P_ADMIN_INTERRUPT) or (p.pattern == _P_SPONSOR and not buttons.SPONSOR_ENABLED)


def _answered_by_plugin(text: str) -> bool:
    """引擎收不到的指令:屏蔽表里其他插件的指令,以及插件自己回复的专属指令。"""
    if _is_blocked_command(text):
        return True
    variants = (text, text[1:] if text.startswith('/') else '/' + text)
    return any(not _engine_bound_exclusive(p) and any(p.search(v) for v in variants) for p in _EXCLUSIVE_RES)


def inject_message(uid: str, gid: str, content: str, src: str) -> str:
    """以玩家 ``uid`` 的身份把 ``content`` 转给引擎,``gid`` 为空按私信;返回场景 ``group`` / ``private``,被拦下抛 InjectError。

    ``src`` 是消息日志里的来源标记(``API`` / ``模拟``)。
    """
    if not state.started:
        raise InjectError(503, 'engine_unavailable', '引擎未运行，暂时无法转发消息')
    if _answered_by_plugin(content):
        raise InjectError(400, 'not_engine_command', '该指令不由引擎处理（插件指令或已屏蔽的指令）')
    if _should_block_new_game(content):
        raise InjectError(409, 'maintenance', '机器人即将重启更新，已暂停创建新游戏')
    if _is_disabled_game(content):
        raise InjectError(409, 'game_disabled', '该游戏已被管理员停用')
    if _random_paused(content):
        raise InjectError(409, 'random_paused', '游戏列表更新中，暂不支持随机游戏')
    page_logs.log_incoming(uid, gid, content, src=src)
    _remember_game_name(content, helpers.target_key(gid, False) if gid else helpers.target_key(uid, True))
    _prewarm_nickname(content, uid)
    _prewarm_push_permission(gid, content)
    log.info(f'📨 [{src}消息] {"群 " + gid if gid else "私信"} | 玩家 {uid} | {content[:30]!r}')
    if gid:
        fn, args = boot.LGTBot_ElainaBot.on_public_message, (content, uid, gid)
    else:
        fn, args = boot.LGTBot_ElainaBot.on_private_message, (content, uid)
    try:
        threading.Thread(target=_run_engine, args=(fn, args, uid), daemon=True).start()
    except Exception as e:
        log.warning(f'派发外部消息失败: {e}')
        raise InjectError(500, 'dispatch_failed', '转发给引擎失败，请稍后重试') from e
    return 'group' if gid else 'private'


# ──────── 重启逻辑(命令 / WebUI 共用) ─────────────────────────────────────
# 拆成两步,让命令 handler 和 WebUI 重启按钮共用同一原子语义:
#   1. check_and_prepare_restart()  同步检查 + (若可)干净释放 C++ 引擎
#   2. schedule_exec_after(delay)    异步任务:延迟后 os.execv 整个 Python 进程
# 调用方在两者之间插入「响应已发出」步骤(event.reply 或 HTTP response),保证
# 用户看到的提示先送达再换进程。
#
# 必须 exec 而不是 plugin_manager.reload:热重载不会 dlclose LGTBot_ElainaBot.so,libbot_core.so 与各 libgame.so
# 一经 dlopen 也驻留进程,要让 build.sh 重编的 C++ 二进制生效只能换一个全新 Python 进程。

def check_and_prepare_restart() -> tuple[bool, str]:
    """同步检查并准备重启。返回 (是否可重启, 给用户的提示文案)。

    · 引擎未加载   → (True, 正在重启提示);没有 C++ 引擎要释放,直接换进程即可 ——
                     无编译产物 / 预编译包待切换时正要靠重启让 boot 按最新 marker
                     重新加载产物,拒绝的话就永远起不来。
    · 活跃 match   → (False, 拒绝原因);引擎保持运行
    · 否则         → (True, 正在重启提示),并已干净释放 C++ 引擎、把
                     state.started / boot.is_engine_running 置 False;
                     调用方接下来必须立刻调度 exec,否则插件会处于
                     「Python 还在 / C++ 引擎已无」的半残状态。
    """
    if not boot.LGTBOT_AVAILABLE:
        state.started = False
        return True, '🔁 LGTBot 正在重启...\n当前引擎未加载，将按最新构建来源重新加载'
    if not boot.LGTBot_ElainaBot.release_bot_if_not_processing_games():
        return False, '⚠️ 当前存在进行中的游戏，请等待对局结束后再重启！'
    state.started = False
    boot.mark_engine_running(False)
    return True, '🔁 LGTBot 正在重启...\n重新加载全部 C++ 引擎与游戏插件'


def schedule_exec_after(delay: float = 0.5, on_failure=None) -> None:
    """延迟 delay 秒后 ``os.execv`` 自身。延迟用于让此前的响应送达。

    on_failure 可选,在 execv 失败(罕见,通常仅 sys.executable 丢失时)被调用,
    支持 sync 或 async。任务挂在当前 event loop 上,不依赖任何 Python 模块
    全局状态(本插件被销毁也不影响已经入队的 coroutine)。
    """
    async def _do():
        await asyncio.sleep(delay)
        try:
            os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as e:
            log.error(f'os.execv 重启失败,引擎已释放但进程未替换,需手动重启: {e}')
            if on_failure is not None:
                try:
                    if asyncio.iscoroutinefunction(on_failure):
                        await on_failure()
                    else:
                        on_failure()
                except Exception:
                    pass
    try:
        asyncio.get_running_loop().create_task(_do())
    except RuntimeError:
        log.error('无运行中 asyncio loop,无法调度 exec')


# ──────── 主人专属:本插件全套重启指令 ────────────────────────────────────
# 触发文本 "/重启"(框架自动剥前导 /，regex 不带 / 同样匹配 "重启")。
# `owner_only=True` 框架内置:非主人触发时直接回 owner_only 模板,不进函数体。
# WebUI 重启按钮也走同一对 helper —— 见 webui/main.py::_render_restart。

def set_planned_mode(enable: bool, reason: str = '', auto: bool = False) -> tuple[bool, str]:
    """显式开 / 关「计划重启」维护模式,返回 (新状态, 提示文案)。

    ``reason`` 为维护原因,仅在开启时记录并展示给玩家(见 ``_planned_restart_notice``);
    ``auto=True`` 同时启用**自动重启**:watcher 轮询进行中对局,全部结束并静默 30s 后自动执行重启;
    开启时就已经没有进行中的对局则不等静默期,立即重启(见 _auto_restart_watcher 的 ``immediate``)。
    默认手动 —— 管理员自己点重启。两种模式对玩家的差别:手动模式拦下新建房间回维护提示;
    **自动模式不限制新游戏创建**。关闭时 reason / auto 一并清掉。回执带剩余进行中对局数。
    """
    reason = (reason or '').strip()
    auto = bool(auto and enable)
    state.set_planned_restart(enable, reason, auto)
    if enable:
        remaining = len(state.active_matches)
        # 已有 watcher 在跑时沿用它的节奏,不另起
        restart_now = auto and _ensure_auto_restart_watcher(immediate=not remaining) and not remaining
        log.warning(f'🚧 [计划重启] 维护模式已启用'
                    f'（剩余对局 {remaining}，自动重启 {"开" if auto else "关"}，'
                    f'{"不限制" if auto else "禁用"}新游戏创建）'
                    + (f'，原因：{reason}' if reason else '')
                    + ('，当前没有进行中的对局，立即重启' if restart_now else ''))
        if restart_now:
            msg = '🚧 计划重启已启用（自动模式）：当前没有进行中的对局。'
        elif auto:
            msg = (f'🚧 计划重启已启用（自动模式）：不限制新游戏创建'
                   f'（剩余进行中对局 {remaining} 局）。')
        else:
            msg = f'🚧 计划重启已启用：已禁用新游戏创建（剩余进行中对局 {remaining} 局）。'
        if reason:
            msg += f'\n📌 维护原因：{reason}'
        if restart_now:
            msg += '\n🤖 自动重启：立即执行重启。'
        elif auto:
            msg += '\n🤖 自动重启：在无人进行对局时自动执行重启。'
        return True, msg
    log.warning('✅ [计划重启] 维护模式已取消：恢复新游戏创建')
    return False, '✅ 计划重启已取消：已恢复新游戏创建。'


# ──────── 计划重启·自动重启 watcher ──────────────────────────────────────
# 用轮询:挂在新模块的事件钩子不在旧回调执行路径上;轮询读的 state.active_matches 是跨模块共享的持久 dict。
# task 引用挂持久 dict:热重载重复调用 _ensure 不会二次起 task;模式关闭 / execv 后 task 自然终结。
_AUTO_WATCH_KEY = 'planned_auto_watcher'
_AUTO_WATCH_INTERVAL = 20.0
# 对局清空后的静默期:终局结算消息 fire-and-forget 投递,还要排发送队列 + 图床上传,对局移出 active_matches 时
# 往往尚未送达 QQ,立即 execv 会把它们丢掉。持续空满该秒数才真正重启;期间开出新局则计时清零。
_AUTO_RESTART_GRACE = 30.0
# 开启时就已经没有进行中的对局:不进静默期,只让开启回执(指令回复 / 面板 / API 响应)先送达
_AUTO_RESTART_NOW_DELAY = 3.0


def ensure_auto_restart_watcher_on_load() -> None:
    """@on_load 恢复入口:热重载后 planned + auto 仍开启且 watcher 已死时补拉起。

    正常情况下旧 watcher task(引用旧模块代码,读同一份持久 state)跨热重载继续服务,
    _ensure 幂等直接返回;仅在旧 task 因异常终止时真正重建。
    """
    if state.is_planned_restart() and state.is_planned_restart_auto():
        _ensure_auto_restart_watcher()


def _ensure_auto_restart_watcher(immediate: bool = False) -> bool:
    """幂等启动自动重启 watcher,返回是否新起了一个;已在运行 / 无运行中 loop(由下次开启补起)时返回 False。"""
    p = boot._get_persistent()
    t = p.get(_AUTO_WATCH_KEY)
    if t is not None and not t.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning('[计划重启] 无运行中 asyncio loop,自动重启 watcher 未启动')
        return False
    p[_AUTO_WATCH_KEY] = loop.create_task(_auto_restart_watcher(immediate))
    return True


async def _auto_restart_watcher(immediate: bool = False) -> None:
    """「自动重启」轮询:planned + auto 开启期间每 20s 检查进行中对局。

    对局清空后**不立即**重启,先进入 ``_AUTO_RESTART_GRACE`` 秒静默期(见常量注释),期间出现新对局则计时清零。
    ``immediate`` 为真(开启时就已经没有进行中的对局)时不进静默期,等 ``_AUTO_RESTART_NOW_DELAY`` 秒即重启;
    这期间开出新局则照常轮询。
    """
    if immediate:
        await asyncio.sleep(_AUTO_RESTART_NOW_DELAY)
        if (state.is_planned_restart() and state.is_planned_restart_auto() and not state.active_matches
                and await _auto_restart_now('开启时已没有进行中的对局，立即执行计划重启')):
            return
    empty_since = None
    while state.is_planned_restart() and state.is_planned_restart_auto():
        if state.active_matches:
            empty_since = None
        else:
            now = time.monotonic()
            if empty_since is None:
                empty_since = now
                log.info(f'🤖 [自动重启] 对局已全部结束,进入 '
                         f'{_AUTO_RESTART_GRACE:.0f}s 静默期(等待结算消息送达)')
            elif now - empty_since >= _AUTO_RESTART_GRACE:
                if await _auto_restart_now(
                        f'对局已全部结束，静默 {_AUTO_RESTART_GRACE:.0f}s 后自动执行计划重启'):
                    return
                empty_since = None          # 预检被拒(race 新开局)→ 重新计时
        await asyncio.sleep(_AUTO_WATCH_INTERVAL)


async def _auto_restart_now(detail: str) -> bool:
    """执行一次自动重启,``detail`` 写进审计与日志。返回 False = 原子预检被拒(race 新开局),引擎保持运行。

    预检与手动重启完全相同(``check_and_prepare_restart``),通过后审计 + 指标 + 通知,再调度 execv。
    """
    rooms = snapshot_waiting_rooms()      # 必须在释放引擎之前
    ok, _msg = check_and_prepare_restart()
    if not ok:
        return False
    reason = state.planned_restart_reason()
    audit.record('restart', '自动重启', detail + (f'（原因：{reason}）' if reason else ''),
                 src=audit.SRC_AUTO)
    metrics.record_restart()
    log.warning(f'🤖 [自动重启] {detail}')
    # 先把通知推到严重问题通知群(带维护原因;仅自动重启),await 保证 HTTP 往返在换进程之前完成。
    await _notify_auto_restart(reason)
    # 再通知还有等待中房间的群;通知群刚收过一条,不重复打扰
    from . import callbacks as _cb
    await _notify_restart_rooms(
        reason, rooms=rooms,
        skip_keys={helpers.target_key(g, False) for g in _cb.NOTIFY_GROUPS})
    schedule_exec_after(0.5)
    return True


# 重启更新内容的长度上限(指令 / 面板 / API 共用);超长截断
_RESTART_REASON_MAX = 200


def snapshot_waiting_rooms() -> list:
    """重启路径在**调 check_and_prepare_restart 之前**先取这一份快照。

    释放引擎会把等待中房间全部解散(理由见 callbacks.snapshot_waiting_rooms),
    之后再读永远是空的 —— 各条重启路径(含热重载换引擎)都必须先快照、后释放。
    """
    from . import callbacks as _callbacks
    try:
        return _callbacks.snapshot_waiting_rooms()
    except Exception as e:
        log.warning(f'快照等待中房间失败: {e}')
        return []


async def _notify_restart_rooms(reason: str = '', *, skip_keys=frozenset(),
                                rooms=None) -> int:
    """重启前通知「还有等待中房间」的群与私信玩家 —— 各条重启路径(指令 / 面板 / API / 自动 / 热重载)共用这一个入口,
    实现在 ``callbacks.notify_restart_rooms``。

    ``rooms`` 传释放引擎**之前**取的快照(``snapshot_waiting_rooms``)。
    异常一律吞掉:通知只是善后,不能反过来把已经释放引擎的重启流程打断。
    """
    from . import callbacks as _callbacks
    try:
        return await _callbacks.notify_restart_rooms(
            reason, skip_keys=skip_keys, rooms=rooms)
    except Exception as e:
        log.warning(f'重启房间通知失败: {e}')
        return 0


async def release_engine_for_reload() -> bool:
    """热重载释放旧引擎(@on_unload / @on_load 共用),返回是否释放成功;有进行中的对局时释放不了,调用方复用旧引擎。

    释放会清掉全部等待中房间,所以同普通重启:先快照、释放成功后再给这些房间推「即将重启」,更新内容取面板更新桥接层时填写的内容,没填过用「框架功能更新」。
    """
    rooms = snapshot_waiting_rooms()
    if not boot.LGTBot_ElainaBot.release_bot_if_not_processing_games():
        return False
    state.started = False
    boot.mark_engine_running(False)
    # 释放后引擎里已没有任何房间,两张表剩下的只可能是没收到解散广播的残留
    state.waiting_rooms.clear()
    state.active_matches.clear()
    await _notify_restart_rooms(state.take_reload_reason(), rooms=rooms)
    return True


async def _notify_auto_restart(reason: str) -> None:
    """自动重启触发时向**全部通知群**推送一条说明(手动重启不推)。

    与崩溃报告 / 熔断告警共用 ``callbacks.broadcast_notify`` 与同一份 ``notify_groups`` 配置
    (有主动推送权限发主动消息,没有就用还剩的被动额度,都没有时失败只 warning)。单条限时 5s:
    通知只是锦上添花,不能卡住已经释放引擎的重启流程。
    """
    from . import callbacks as _callbacks   # 延迟取,拿 config 覆盖后的最新值
    md = (
        '## 🔁 LGT-Bot 自动重启\n'
        '\n'
        '> 当前无人正在进行游戏\n'
        '> 计划重启（自动模式）已触发\n'
        '\n'
        + (f'📌 更新内容：{reason}\n\n' if reason else '') +
        '⏳ 主进程即将重启\n'
        '预计 10 秒内自动恢复服务...'
    )
    await _callbacks.broadcast_notify(md, '自动重启通知', timeout=5.0)


@handler(_P_MATCHLIST,
         name='LGTBot 赛事列表',
         desc='列出全部公开 / 私密赛事 (引擎元指令，限制为主人可用)',
         owner_only=True,
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE},
         priority=100,
         block=True)
@_bound_bot_only
async def lgtbot_match_list(event, match):
    """抢占引擎的「赛事列表」元指令并加主人权限,主人触发时原样透传给引擎。

    引擎的 show_matches(message_handlers.cc)会把**全部**公开 + 私密赛事列成表格,普通玩家不该看到别人的私密房间;
    框架的 ``owner_only=True`` 在非主人触发时直接回模板、不进函数体,主人触发才走到这里由引擎生成真正的列表。
    """
    if event.is_interaction and not _answer_button(event):
        return
    if not state.started:
        await event.reply('⏳ LGTBot 引擎尚未就绪，请稍后再试')
        return
    if await _reject_anonymous(event, (event.content or '').strip()):
        return
    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    # 本 handler block=True 抢在 catch-all 之前,catch-all 里的 refresh_ref 不会执行,
    # 必须自己登记本次事件的引用 —— 否则引擎生成的列表没有可用的被动配额
    appid_str = event.appid or ''
    ref_type, ref_value = ('event_id', event.event_id) if event.is_interaction \
        else ('msg_id', event.message_id)
    if ref_value:
        if event.is_group and gid:
            quota.refresh_ref(helpers.target_key(gid, False), ref_type, ref_value, appid_str, uid=uid)
        elif event.is_direct and uid:
            quota.refresh_ref(helpers.target_key(uid, True), ref_type, ref_value, appid_str)
    # 引擎认的是带前导斜杠的元指令(META_COMMAND_SIGN),框架可能已把 / 剥掉,这里统一补齐再透传。
    cmd = '/赛事列表'
    page_logs.log_incoming(uid, gid if event.is_group else '', cmd)
    try:
        if event.is_group and gid:
            threading.Thread(
                target=boot.LGTBot_ElainaBot.on_public_message,
                args=(cmd, uid, gid),
                daemon=True,
            ).start()
        elif event.is_direct and uid:
            threading.Thread(
                target=boot.LGTBot_ElainaBot.on_private_message,
                args=(cmd, uid),
                daemon=True,
            ).start()
    except Exception as e:
        log.warning(f'派发赛事列表失败: {e}')


@handler(_P_ADMIN_INTERRUPT_AT,
         name='LGTBot 管理中断',
         desc='群管理员可强制中断本群卡死的对局 (仅中断，不含其他管理权限)',
         event_types=_LGT_MSG_EVENTS | {INTERACTION_CREATE},
         priority=100,
         block=True,
         ignore_at_check=True)
@_bound_bot_only
async def lgtbot_admin_interrupt(event, match):
    """抢占引擎管理指令「%中断」,给**群管理员**开放且仅开放这一条管理能力。

    引擎权限是单极的 —— ``bot_core.cc::HandleRequest`` 见 '%' 开头就查 ``HasAdmin(uid)``,
    过了便放行整个 ``admin_cmds``(含 %清除战绩 / %荣誉 等破坏性指令)。
    把群管写进引擎 admins 会连带交出这些权限,所以只在插件层做**受限代理**:

      · 群聊 + 请求者是群主 / 群管理(``event.member_role``)→ 把发给引擎的
        uid 换成**已配置的引擎管理员**(``config.ADMIN_UIDS[0]``),引擎因此
        放行 %中断;审计记录真实操作者。
      · 其他情况(普通群员 / 私信)→ **原样用请求者自己的 uid** 派发,由引擎
        自行裁决:本身在 admins 里(主人)照常执行,否则引擎回「未持有管理员权限」。
        插件不自造拒绝文案,语义与引擎保持一致。

    全量群里与派进引擎的普通指令一样,只认 @ 机器人(含开启文字 @ 时的「@机器人名称」);
    ``ignore_at_check=True`` 让框架把非 @ 消息也交过来,由这里统一判定,没叫机器人就不转发。
    """
    content = _addressed_content(event)
    if content is None:
        _note_chat_ref(event)
        return
    if not _ADMIN_INTERRUPT_RE.match(content):
        return
    if event.is_interaction and not _answer_button(event):
        return
    if not state.started:
        await event.reply('⏳ LGTBot 引擎尚未就绪，请稍后再试')
        return
    # 身份为空时 member_role 同样不可信,不能借引擎管理员身份代为中断
    if await _reject_anonymous(event, content):
        return

    uid = event.user_id or ''
    gid = event.group_id or event.channel_id or ''
    role = getattr(event, 'member_role', '') or ''
    is_group_admin = bool(event.is_group and gid and role in _GROUP_ADMIN_ROLES)

    # 代理身份:群管理 → 用已配置的引擎管理员 uid 发给引擎;否则用本人 uid
    send_uid = uid
    proxied = False
    if is_group_admin:
        from . import config as _config
        engine_admins = _config.ADMIN_UIDS
        if engine_admins and uid not in engine_admins:
            send_uid = engine_admins[0]
            proxied = True
        elif not engine_admins:
            # 群管有资格,但没有可借用的引擎管理员身份 —— 属配置缺失,明确告知
            log.warning('%中断:群管理请求代理中断,但 config.yaml 的 admin_uids 为空')
            await event.reply('⚠️ 未配置 LGTBot 管理员，无法代为中断')
            return

    # 本 handler block=True 抢在 catch-all 之前,catch-all 的 refresh_ref 不会执行,
    # 必须自己登记本次事件的引用 —— 否则引擎的回执没有可用的被动配额(同赛事列表)。
    appid_str = event.appid or ''
    ref_type, ref_value = ('event_id', event.event_id) if event.is_interaction \
        else ('msg_id', event.message_id)
    if ref_value:
        if event.is_group and gid:
            quota.refresh_ref(helpers.target_key(gid, False), ref_type, ref_value, appid_str, uid=uid)
        elif event.is_direct and uid:
            quota.refresh_ref(helpers.target_key(uid, True), ref_type, ref_value, appid_str)

    cmd = content
    page_logs.log_incoming(uid, gid if event.is_group else '', cmd)
    if proxied:
        # 事后追溯要能分辨这次代理中断作用在哪局:有对局但名字未知(单机局兜底失效)与群里根本没有对局分开记
        key = helpers.target_key(gid, False)
        rec = state.active_matches.get(key) or {}
        game = state.current_game.get(key, '') or rec.get('game', '')
        if not game:
            game = '未知游戏' if rec else '无游戏'
        audit.record('match', '群管中断对局',
                     f'群 {gid} / 操作者 {uid} / 游戏 {game}', src=audit.SRC_CMD)
        log.info(f'🎮 [管理中断] 群管 {uid} 代理中断 群 {gid} 的对局({game})')
        # 登记一次性 @ 改写,把下一条回执的 mention 换回真正执行指令的群管
        # (见 callbacks.register_mention_rewrite:限本群 + 5s + 用完即弃)。
        from . import callbacks as _callbacks      # 函数内导入,避免模块级互引
        _callbacks.register_mention_rewrite(key, send_uid, uid)
    try:
        if event.is_group and gid:
            threading.Thread(
                target=boot.LGTBot_ElainaBot.on_public_message,
                args=(cmd, send_uid, gid),
                daemon=True,
            ).start()
        elif event.is_direct and uid:
            threading.Thread(
                target=boot.LGTBot_ElainaBot.on_private_message,
                args=(cmd, send_uid),
                daemon=True,
            ).start()
    except Exception as e:
        log.warning(f'派发管理中断失败: {e}')


@handler(_P_PLANNED,
         name='计划重启',
         desc='切换维护模式:默认自动重启;计划重启 手动 <原因> 则人工重启（阻止新游戏创建）',
         owner_only=True,
         event_types=_LGT_MSG_EVENTS,
         priority=100,
         block=True)
@_bound_bot_only
async def lgtbot_planned_restart(event, match):
    """主人切换「计划重启」维护模式 —— 重启前逐渐清空对局用(重启后本模式自动恢复关闭)。

    默认**自动重启**:不限制新游戏创建,全部对局结束并静默 30s 后自动执行重启;开启时已经没有进行中的对局则立即重启。
    首词恰为「手动」才进入手动模式 —— 拦下新建房间,等对局自然结束后由管理员自己发「重启」。
    全量群里只认叫了机器人的消息,避免主人聊天时随口一句就触发。
    """
    if _is_chatter(event):
        return
    raw = (match.group(1) or '').strip() if match and match.lastindex else ''
    auto = True
    reason = raw
    parts = raw.split(None, 1)
    if parts and parts[0] in ('手动', '自动'):
        auto = parts[0] == '自动'
        reason = parts[1].strip() if len(parts) > 1 else ''
    _on, msg = set_planned_mode(not state.is_planned_restart(), reason, auto)
    audit.record('restart', '计划重启模式',
                 ('已开启维护模式' + (f'（原因：{reason}）' if reason else '')
                  + (' + 自动重启' if auto and _on else ''))
                 if _on else '已取消维护模式', src=audit.SRC_CMD)
    await event.reply(msg)


@handler(_P_RESTART,
         name='框架重启',
         desc='整进程 os.execv 重启，重新加载 C++ 引擎与全部游戏插件',
         owner_only=True,
         event_types=_LGT_MSG_EVENTS,
         priority=100,
         block=True)
@_bound_bot_only
async def lgtbot_restart(event, match):
    """主人发起的本插件「全套」重启 —— exec 整个 Python 进程,把 bridge .so /
    libbot_core.so / 全部 libgame.so 重新 dlopen,等价于让 build.sh 重编后的
    C++ 二进制即刻生效。

    ``/重启 <更新内容>`` 可选:该文案会随重启通知发给还有等待中房间的群与私信玩家。
    **手动重启不推通知群**(那是自动重启的语义),但发起指令的这个群要排除掉。
    全量群里只认叫了机器人的消息,避免主人聊天时随口一句就触发。
    """
    if _is_chatter(event):
        return
    try:
        reason = ((match.group(1) or '').strip() if match else '')[:_RESTART_REASON_MAX]
    except (AttributeError, IndexError):
        reason = ''
    # ★ 先快照:check_and_prepare_restart 会释放引擎,上游顺手把所有等待中房间 Terminate 掉
    rooms = snapshot_waiting_rooms()
    ok, msg = check_and_prepare_restart()
    # record 同步写盘,任何 await 前已持久化 —— 重启换进程也不丢这些记录
    audit.record('restart', '重启 LGTBot',
                 (f'更新内容：{reason}' if reason else '') if ok else msg,
                 ok=ok, src=audit.SRC_CMD)
    if ok:
        metrics.record_restart()
    await event.reply(msg)
    if not ok:
        return

    # 等待中房间的重启通知(排除发起群);await 保证 HTTP 往返在换进程之前完成
    gid = event.group_id or event.channel_id or ''
    skip = {helpers.target_key(gid, False)} if (event.is_group and gid) else set()
    await _notify_restart_rooms(reason, skip_keys=skip, rooms=rooms)

    async def _on_fail():
        try:
            await event.reply('❌ 重启时发生错误，引擎已释放但进程未替换，需手动重启，详情请查看控制台日志。')
        except Exception:
            pass

    schedule_exec_after(0.5, on_failure=_on_fail)
