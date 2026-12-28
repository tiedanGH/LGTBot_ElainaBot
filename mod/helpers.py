#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""通用辅助：sender 查找 / target_key / mention 美化 / 指令链接 / 群主动推送权限"""

from __future__ import annotations
import os
import re
import time
import asyncio
import contextlib
from urllib.parse import unquote

from core.base.logger import get_logger, PLUGIN
from . import boot, identity, state
from .users import userinfo

log = get_logger(PLUGIN, 'LGTBot')

# 媒体消息（msg_type=7）的 content 字段是 QQ 协议层不解析 <@openid> 的纯文本，
# 图文同条场景下把 mention 退化为 "@昵称"（损失：无 ping 通知）
_MENTION_RE = re.compile(r'<@([^>\s]+)>')

# ──── 官方 @ 标签 ────────────────────────────────────────────────────────
# 官方 @ 写法是 <qqbot-at-user id="…" /> 与 <qqbot-at-everyone />,旧的 <@openid> / @everyone 即将弃用。
# 插件内部(C++ 桥接层、引擎回执、各处文案)仍统一用 <@openid> 表示提及,发出前由 outbound_text 按场景改写。
AT_EVERYONE = '<qqbot-at-everyone />'
# 临时开关(config.new_at_format 下发,默认关):主框架还没适配新版 @ 接口,关闭时群聊沿用 <@openid>
NEW_AT_FORMAT = False
# 只认插件拼出来的 <@openid>;前面带反斜杠的是 sanitize_md_name 转义过的昵称文字
_INTERNAL_MENTION_RE = re.compile(r'(?<!\\)<@([0-9A-Za-z_-]+)>')
# 现成的 <qqbot-…> 标签,除了引擎消息里的指令链接都不可信
_QQ_TAG_RE = re.compile(r'<(?=\s*qqbot-)', re.IGNORECASE)


def at_user(uid: str) -> str:
    """群聊里 @ 一个成员:开了 NEW_AT_FORMAT 用官方标签,否则用 ``<@openid>``。"""
    return f'<qqbot-at-user id="{uid}" />' if NEW_AT_FORMAT else f'<@{uid}>'


def neutralize_qq_tags(text: str) -> str:
    """拆掉文本里现成的 ``<qqbot-…>`` 标签:``<`` 换成全角 ``＜``,文字照常可读。"""
    if not text or 'qqbot-' not in text.lower():
        return text
    return _QQ_TAG_RE.sub('＜', text)


def dm_mentions(text: str) -> str:
    """私信不支持 @:把内部的 ``<@openid>`` 换成引擎同款玩家昵称 ``<昵称(前4…后4)>``(见 C++ GetUserName)。

    昵称同 cb_get_user_name 按 markdown 语境转义,纯文本出口照常用 ``strip_md_escapes`` 还原。
    """
    if not text or '<@' not in text:
        return text

    def _repl(m):
        uid = m.group(1)
        short = f'{uid[:4]}…{uid[-4:]}' if len(uid) > 8 else uid
        return f'<{sanitize_md_name(userinfo.display_name(uid) or uid)}({short})>'

    return _INTERNAL_MENTION_RE.sub(_repl, text)


def outbound_text(text: str, group: bool) -> str:
    """消息发出前的最后一步:只留指令链接、拆掉其余 ``<qqbot-…>`` 标签(见 _open_cmd_links),再改写内部的 ``<@openid>``(群聊见 at_user,私信见 dm_mentions)。"""
    if text and 'qqbot-' in text.lower():
        text = _open_cmd_links(text, group)
    if not group:
        return dm_mentions(text)
    if NEW_AT_FORMAT and text and '<@' in text:
        text = _INTERNAL_MENTION_RE.sub(lambda m: at_user(m.group(1)), text)
    return text


# ──── 指令链接(蓝字指令) ──────────────────────────────────────────────────
# 引擎消息里放行的两种官方标签,只在 markdown 消息里有效:cmd-input 点击后填入输入框;cmd-enter 点击后直接发送,群聊不支持,没有 show。
_QUOTED = r"""(?:"[^"\n]*"|'[^'\n]*')"""
_CMD_LINK_RE = re.compile(rf'<qqbot-cmd-(input|enter)((?: +(?:text|show|reference)={_QUOTED})+) */>')
_CMD_ATTR_RE = re.compile(rf'(text|show|reference)=({_QUOTED})')
_CMD_LINK_OR_TAG_RE = re.compile(_CMD_LINK_RE.pattern + r'|<(?=\s*(?i:qqbot-))')
_CMD_LINK_MAX = 100     # text 与 show 的官方字符上限
_ATTR_FULLWIDTH = str.maketrans('"<>', '＂＜＞')     # 引号会截断属性,尖括号会拼出别的标签
_QQ_WORD_RE = re.compile(r'(qqbot)-', re.IGNORECASE)


def defuse_input(text: str) -> str:
    """玩家的输入进引擎前拆掉 ``qqbot-`` 字样。"""
    return _QQ_WORD_RE.sub(r'\1－', text)


def _parse_cmd_link(m) -> tuple | None:
    """``_CMD_LINK_RE`` 的一处匹配 → ``(text, show, reference)``,值里的 @ 换成昵称;缺 text、属性重复或 reference 不是 true / false 时返回 None。"""
    attrs = _CMD_ATTR_RE.findall(m.group(2))
    vals = {k: strip_md_escapes(humanize_mentions(v[1:-1])).translate(_ATTR_FULLWIDTH) for k, v in attrs}
    text, reference = vals.get('text', ''), vals.get('reference', 'false')
    if len(vals) < len(attrs) or not text.strip() or reference not in ('true', 'false'):
        return None
    return text, vals.get('show') or text, reference


def _cmd_link_label(text: str, show: str) -> str:
    """指令链接的纯文字写法 ``[显示文字]``,与指令不同时附上指令。"""
    text, show = unquote(text).strip(), unquote(show).strip()
    return f'[{show}]' if show == text else f'[{show}（{text}）]'


def _open_cmd_links(content: str, group: bool) -> str:
    """重写指令链接,其余现成的 ``<qqbot-…>`` 标签拆掉。

    cmd-enter 只留给私信里的对局指令:群聊不支持,``/`` ``%`` 开头的指令误触代价大,都换成 cmd-input。超过字符上限的只留文字。
    """
    def _repl(m):
        link = _parse_cmd_link(m) if m.group(1) else None
        if link is None:
            return '＜' + neutralize_qq_tags(m.group(0)[1:])
        text, show, reference = link
        if max(len(text), len(show)) > _CMD_LINK_MAX:
            return sanitize_md_name(_cmd_link_label(text, show))
        if m.group(1) == 'enter' and not group and unquote(text).lstrip()[:1] not in ('', '/', '%'):
            return f'<qqbot-cmd-enter text="{text}" />'
        return f'<qqbot-cmd-input text="{text}" show="{show}" reference="{reference}"/>'

    return _CMD_LINK_OR_TAG_RE.sub(_repl, content)


def plain_cmd_links(content: str) -> str:
    """把指令链接换成纯文字,用于日志与不解析标签的媒体消息。"""
    if not content or '<qqbot-cmd-' not in content:
        return content

    def _repl(m):
        link = _parse_cmd_link(m)
        return _cmd_link_label(*link[:2]) if link else m.group(0)

    return _CMD_LINK_RE.sub(_repl, content)

# ──── markdown 危险字符转义(用户昵称等不可信内容 → 原生 md 消息) ──────────
# 本插件消息默认按原生 markdown 发送,昵称里的 # / * / [ 等会被当作语法解析,统一加反斜杠转义(QQ markdown 支持 \ 转义)。
# ( ) ! . - + 只在特定组合 / 行首才构成语法且昵称里太常见,不转义;[ ] 转义后 ``](`` 链接组合已不可能成立。
# < > 一并转义,防止昵称伪造 <@openid> 提及或截断 C++ 侧 <昵称(uid)> 包装。
# str.translate 单趟替换,新加的反斜杠不会被二次处理。
_MD_ESCAPE_TABLE = str.maketrans({c: '\\' + c for c in '#*_`~[]<>|\\'})


def sanitize_md_name(text: str) -> str:
    """给用户昵称等不可信文本中的 markdown 语法字符加反斜杠转义,并拆掉现成的 ``<qqbot-…>`` 标签。

    **只在 markdown 语境使用**;纯文本语境拿到已转义的引擎文本时用 ``strip_md_escapes`` 还原。
    """
    if not text:
        return text
    return neutralize_qq_tags(text).translate(_MD_ESCAPE_TABLE)


# strip_md_escapes 的反向匹配:sanitize_md_name 加的 \X 序列(X 为转义集内字符)
_MD_UNESCAPE_RE = re.compile(r'\\([#*_`~\[\]<>|\\])')


def strip_md_escapes(text: str) -> str:
    """去掉 ``sanitize_md_name`` 加的反斜杠转义,还原纯文本。

    引擎文本里的昵称在源头(cb_get_user_name)已按 md 语境转义;走**非
    markdown** 出站路径时(媒体兜底 msg_type=7 的 content、WebUI 消息日志
    展示),反斜杠会原样露出 —— 调本函数把 ``\\X`` 还原为 ``X``。
    """
    if not text or '\\' not in text:
        return text
    return _MD_UNESCAPE_RE.sub(r'\1', text)


def target_key(target_id: str, is_uid: bool) -> str:
    """统一 target 标识：群消息 'g:<gid>'，私聊 'u:<uid>'"""
    return ('u:' if is_uid else 'g:') + target_id


_OPENID_RE = re.compile(r'^[0-9A-Za-z]{32}$')


def valid_openid(openid) -> bool:
    """QQ 的用户与群 OpenID 都是 32 位字母数字串。"""
    return isinstance(openid, str) and bool(_OPENID_RE.match(openid))


# ──── 「每行一项」配置的行尾注释:第一个前面是空白的 # 起到行尾 ─────────────
_NOTE_RE = re.compile(r'\s#')


def split_note(line: str) -> tuple[str, str]:
    """一行 → ``(值, 注释)``:值去掉首尾空白;注释是 ``#`` 之后的原样内容,只去掉行尾空白。行首的 ``#`` 前面没有空白,算值的一部分。"""
    text = line.strip()
    m = _NOTE_RE.search(text)
    if not m:
        return text, ''
    return text[:m.start()].rstrip(), text[m.end():].rstrip()


def join_note(value: str, note: str) -> str:
    """``split_note`` 的逆:有注释时拼成「值 #注释」。"""
    return f'{value} #{note}' if note else value


# ──── 管理员可编辑文本的共用工具(dispatcher 的公告 / 疑难解答 / urgent) ─────

def as_quote(text: str) -> str:
    """把多行文本转成 markdown 引用块(每行前缀 ``> ``)。

    引用而非代码块 —— 引用会保留 markdown 行内语法,管理员想给某行加粗 / 加 emoji 直接在 txt 里写即可。
    空行也必须带 ``>``,否则 QQ 客户端会在空行处把引用截断成两块。
    """
    return '\n'.join(f'> {ln}' if ln else '>' for ln in text.split('\n'))


def read_optional_txt(path: str, label: str) -> str:
    """读「按需存在」的可选 txt 并 strip。文件缺失 / 内容全空白 → 返回 ``''``。

    **不自动创建**也不返回默认值:这类文本是按需添加的临时提示,不该在 ``data/`` 留占位文件。
    空返回让调用方把整个区块跳过,不留空标题 / 空行。

    每次调用都重新开文件 —— 管理员在面板改完存盘,下一条消息就拿到新内容。
    """
    if not os.path.isfile(path):
        return ''
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read().strip()
    except Exception as e:
        log.warning(f'读取 {label} 失败: {e}')
        return ''


def humanize_mentions(text: str) -> str:
    """把 <@openid> 转成 @昵称（用于图文消息 content）

    QQ msg_type=7 的 content 不解析 <@openid> 提及语法，会原样显示为字面字符串。
    昵称取自 ``userinfo``(主框架 data.db users 表),未命中时退化为截短 uid 占位。
    """
    if not text or '<@' not in text:
        return text

    def _repl(m):
        uid = m.group(1)
        name = userinfo.display_name(uid)
        if name:
            # 输出只用于纯文本语境(媒体 caption / 日志),不做 md 转义
            return f'@{name}'
        return f'@{uid[:6]}…' if len(uid) > 6 else f'@{uid}'

    return _MENTION_RE.sub(_repl, text)


def mentioned_ids(text: str) -> list:
    """按出现顺序取出文本里被 @ 的 openid,去重。

    引擎的结算广播用 ``At(pid)`` 点名每个玩家,电脑玩家渲染成纯文本
    (msg_sender.cc::SavePlayer),所以这里拿到的天然只有真人。
    """
    if not text or '<@' not in text:
        return []
    seen, out = set(), []
    for uid in _MENTION_RE.findall(text):
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return out



def delta_suffix(cur, base) -> str:
    """统计文本保底的增减后缀(同图片卡的涨跌胶囊;任一缺数据不显示)。"""
    if cur is None or base is None:
        return ''
    diff = int(cur) - int(base)
    if diff > 0:
        return f'（↑{diff}）'
    if diff < 0:
        return f'（↓{abs(diff)}）'
    return '（持平）'


# ──── bot 绑定(config.yaml: bind_bot_appid) ──────────────────────────────
# 本插件所有出站消息 / 数据库读取都固定走**绑定 bot**:配置了就只认它,没配置用框架第一个 bot。
# 解析每次调用惰性完成(bot 列表在框架侧可能晚于插件加载就绪,启动时缓存会拿到空)。
# 来自其他 bot 的入站事件由 ``is_foreign_event`` 在 dispatcher 各 handler 顶部静默挡掉。

# 两个权限位由**群主分别授权**,一个群可能只有其中之一:
#   · is_full_access      全量消息权限 —— bot 收得到群里非 @ 的普通消息
#   · allow_proactive_msg 主动推送权限 —— bot 可不依赖被动 msg_id 主动发消息
# 已退群的记录不计:框架 _handle_group_del 只置 in_group=0,权限位原样残留。
_SQL_BOT_COUNTS = (
    'SELECT COUNT(*) AS groups_n, SUM(is_full_access = 1) AS full_n, SUM(allow_proactive_msg = 1) AS push_n, '
    '       (SELECT COUNT(*) FROM users) AS users_n, (SELECT COUNT(*) FROM members) AS friends_n '
    'FROM groups_users WHERE COALESCE(in_group, 1) = 1'
)
_BOT_COUNT_KEYS = ('users', 'groups', 'friends', 'full', 'push')


def get_bot(appid: str):
    """按 appid 取框架里已加载的 BotInstance,没有返回 None。"""
    try:
        from core.bot.manager import _bot_manager_ref
        return _bot_manager_ref._bots.get(appid) if _bot_manager_ref is not None else None
    except Exception:
        return None


def allowed_bots() -> set | None:
    """主框架「插件模块」里允许触发本插件的机器人,没有限定返回 None;不在里面的机器人,本插件收不到它的事件。"""
    try:
        from core.bot.manager import _bot_manager_ref
        return set(_bot_manager_ref.plugin_manager.get_plugin_bots().get('LGTBot_ElainaBot') or ()) or None
    except Exception:
        return None


def all_bots_visible():
    """面板统计全部机器人时用的上下文:主框架不让插件查询没被允许的机器人,这里暂时去掉插件身份,只用来读。"""
    try:
        from core.plugin.bot_scope import use_plugin_scope
    except ImportError:             # 旧版主框架没有这层限定
        return contextlib.nullcontext()
    return use_plugin_scope(None)


def bot_avatar(bot, qq: str) -> str:
    """机器人头像直链:主框架启动时拉到的,没有时按 QQ 号推导,都没有返回空串。"""
    url = str(getattr(bot, 'avatar_url', '') or '') or (f'https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100' if qq.isdigit() else '')
    return re.sub(r'^http:', 'https:', url)         # 面板走 https 时浏览器会拦 http 图片


def bot_counts(appid: str) -> dict:
    """指定 bot 的规模:``users`` 用户、``groups`` 所在群、``friends`` 好友、``full`` 全量消息群、``push`` 主动推送群。

    数据是框架按实际收到的事件落库的 per-bot 持久事实,每个 bot(含未绑定的)都能各自统计。未加载 / 查询失败时全部为 None(前端显 —)。
    """
    bot = get_bot(appid)
    try:
        rows = bot.log_service.query_data(_SQL_BOT_COUNTS) if bot is not None else None
        if rows:
            # SUM 在空表上返回 NULL,是真的一个都没有
            return {k: int(rows[0].get(f'{k}_n') or 0) for k in _BOT_COUNT_KEYS}
    except Exception as e:
        log.warning(f'查询 bot {appid} 的数据统计失败: {e}')
    return dict.fromkeys(_BOT_COUNT_KEYS)


def list_framework_bots() -> list[dict]:
    """枚举主框架 bot.yaml 里配置的机器人,供面板选择:``[{'appid', 'qq', 'name', 'avatar', 'loaded', 'allowed', **bot_counts}]``;``name`` 是机器人昵称,未加载或还没拉到时为空,``allowed`` 见 ``allowed_bots``。"""
    try:
        from core.base.config import cfg as core_cfg
        out, allowed = [], allowed_bots()
        with all_bots_visible():
            for b in core_cfg.get_bot_configs() or []:
                appid = str(b.get('appid') or '').strip()
                if appid:
                    bot, qq = get_bot(appid), str(b.get('robot_qq') or '').strip()
                    name = str(getattr(bot, 'name', '') or '')
                    out.append({'appid': appid, 'qq': qq, 'name': '' if name == appid else name, 'avatar': bot_avatar(bot, qq), 'loaded': bot is not None,
                                'allowed': allowed is None or appid in allowed, **bot_counts(appid)})
        return out
    except Exception as e:
        log.warning(f'枚举框架 bot 配置失败: {e}')
        return []


def get_bound_appid() -> str:
    """当前绑定 bot 的 appid:配置了就是它,没加载也不拿别的 bot 顶替 —— 各 bot 的 openid 互不通用,顶替会把别的 ID 写进数据。

    没配置时用第一个已加载、且主框架允许触发本插件的 bot,一个都没有返回 ``''``。
    """
    cfgd = (state.bind_bot_appid or '').strip()
    if cfgd:
        return cfgd
    try:
        from core.bot.manager import _bot_manager_ref
        # 引擎线程与整页渲染不在主框架给的插件身份里,看得到全部 bot,要自己按限定挑
        allowed = allowed_bots()
        return next((a for a in _bot_manager_ref._bots if allowed is None or a in allowed), '')
    except Exception:
        return ''


def get_bound_bot():
    """返回绑定 bot 的 BotInstance;没加载返回 None。"""
    appid = get_bound_appid()
    return get_bot(appid) if appid else None


_OFFLINE_WARN_S = 600.0
# 启动阶段各 bot 陆续就绪,头一分钟不提醒
_offline_warn_at = time.monotonic() + 60.0


def is_foreign_event(event) -> bool:
    """事件是否来自**非绑定** bot —— True 时调用方应静默 return。

    多 bot 部署下,其他 bot 收到的消息也会进到本插件的 handler;绑定后本插件
    只服务一个 bot,其余事件完全忽略(不回复、不计日志、不刷配额)。绑定的 bot 没加载时插件整个不响应,隔一阵记一条日志提醒。
    """
    global _offline_warn_at
    bound = get_bound_appid()
    if not bound:
        return False   # 无 bot 可解析时不拦(单以防误伤;此时本来也无事件)
    if (event.appid or '') == bound:
        return False
    now = time.monotonic()
    if now >= _offline_warn_at and get_bot(bound) is None:
        _offline_warn_at = now + _OFFLINE_WARN_S
        log.warning(f'⚠️ 绑定的机器人 {bound} 没有加载，其他机器人的消息不会处理；请检查它的启动日志，或在仪表盘「机器人绑定」换绑')
    return True


def get_bot_uin(appid: str = '') -> str:
    """从主框架 BotManager 拿 bot 的 QQ uin (``BotInstance.robot_qq``)。

    由 ``bot.yaml`` 每个 bot 节下的 ``robot_qq`` 字段配置(框架在
    ``core/bot/instance.py::__init__`` 里读出来挂到 BotInstance)。

    Args:
        appid: bot 的 appid;空 / 未加载时回退**绑定 bot**。

    Returns:
        uin 字符串。bot 未加载 / 字段未配置时返回 ``''``,调用方应能降级
        (「邀我进群」链接里 ``robot_uin=`` 留空仍可生成 URL)。
    """
    try:
        from core.bot.manager import _bot_manager_ref
        if _bot_manager_ref is None or not _bot_manager_ref._bots:
            return ''
        bots = _bot_manager_ref._bots
        if appid and appid in bots:
            return getattr(bots[appid], 'robot_qq', '') or ''
        bot = get_bound_bot()
        if bot is not None:
            return getattr(bot, 'robot_qq', '') or ''
    except Exception as e:
        log.warning(f'获取 bot uin 失败: {e}')
    return ''


def get_sender(appid: str = ''):
    """从 BotManager 全局引用获取 MessageSender。

    appid 为空 / 未加载时返回**绑定 bot** 的 sender ——
    崩溃通知、补发道歉等无事件上下文的出站路径都固定从绑定 bot 发出。
    绑定统一 ID 时返回的是会换算 ID 的包装(见 ``identity.outbound``),调用方一律传内部 ID。
    """
    try:
        from core.bot.manager import _bot_manager_ref
        if _bot_manager_ref is None or not _bot_manager_ref._bots:
            return None
        if appid not in _bot_manager_ref._bots:
            appid = get_bound_appid()
        bot = _bot_manager_ref._bots.get(appid)
        return identity.outbound(appid, bot.sender) if bot is not None else None
    except Exception as e:
        log.warning(f'获取 sender 失败: {e}')
        return None


# ──── 主动推送资格:按群号点查 + TTL 缓存 ────────────────────────────────
# 只为**真正在用**的群付费:缓存条目数取决于活跃群数而非总群数。冷启动 bot 未就绪只是一次短 TTL 的 miss,群主新授予的权限最迟一个 TTL 后生效。
_SQL_GROUP_PUSH = ('SELECT allow_proactive_msg FROM groups_users '
                   'WHERE group_id = ? AND COALESCE(in_group, 1) = 1')
_PUSH_CACHE_KEY = 'group_push_cache'
_PUSH_TTL = 300.0        # 查到确切结果的缓存时长
_PUSH_MISS_TTL = 30.0    # bot 未就绪 / 查不到该群:短 TTL,别把「未知」当「无权限」钉死
_PUSH_CACHE_MAX = 512    # 超过则先清理过期项(活跃群数远小于此,正常不会触发)


def _group_row_id(gid: str) -> str:
    """群在绑定 bot 的框架库里的群号。"""
    return identity.to_native(get_bound_appid(), gid, group=True)


def _push_cache() -> dict:
    """缓存挂持久字典 —— 跨热重载保留,省得每次改代码都把缓存打空。"""
    p = boot._get_persistent()
    c = p.get(_PUSH_CACHE_KEY)
    if c is None:
        c = p[_PUSH_CACHE_KEY] = {}
    return c


def invalidate_push_cache() -> None:
    """换绑 bot / 手动刷新后清空(全量群缓存一并清) —— 权限是 per-bot 的,换个 bot 结论全变。"""
    try:
        _push_cache().clear()
        _full_cache().clear()
    except Exception:
        pass


# ──── 全量消息权限:按群号点查 + TTL 缓存(口径同上) ─────────────────────
_SQL_GROUP_FULL = ('SELECT is_full_access FROM groups_users '
                   'WHERE group_id = ? AND COALESCE(in_group, 1) = 1')
_FULL_CACHE_KEY = 'group_full_cache'


def _full_cache() -> dict:
    p = boot._get_persistent()
    c = p.get(_FULL_CACHE_KEY)
    if c is None:
        c = p[_FULL_CACHE_KEY] = {}
    return c


# ──── 权限时效:主动向 QQ 拉一次 bot_state ────────────────────────────────
# 光靠读 DB 不够新:框架只在 **bot 入群** 与 **面板手动刷新群资料** 时才调 ``get_group_bot_state``
# 写 ``allow_proactive_msg``,群主授权后**没有任何事件**通知框架,DB 里那个 0 会一直留着 —— 所以这里自己去拉。
#
# 触发点(都带节流):
#   · can_push_group 得到否定结论时 —— 正是"可能已经授权但 DB 还没更新"的时刻
#   · dispatcher 收到 GROUP_MESSAGE_CREATE 时 —— 全量消息权限的直接证据,权限刚变动的可能性最高
_PUSH_PROBE_KEY = 'group_push_probe_at'   # gid → 上次发起探测的时刻
_PUSH_PROBE_INTERVAL = 60.0               # 每群最多每 60s 拉一次(群资料接口有频控)
# 已确认有权限的群只做低频复核:权限被收回很罕见,can_push_group 每次过期重读 DB 就够用了。
_PUSH_PROBE_OK_INTERVAL = 1800.0


def _probe_marks() -> dict:
    p = boot._get_persistent()
    m = p.get(_PUSH_PROBE_KEY)
    if m is None:
        m = p[_PUSH_PROBE_KEY] = {}
    return m


def refresh_group_push_permission(gid: str) -> None:
    """异步拉一次该群的 bot_state 刷新权限位(节流 + fire-and-forget)。

    同步可调 —— C++ 工作线程也会走到这里,协程用 run_coroutine_threadsafe 丢给
    事件循环,不阻塞调用方。拉取失败静默(下次节流窗口过后再试)。
    """
    if not gid:
        return
    try:
        marks = _probe_marks()
        now = time.time()
        hit = _push_cache().get(gid)
        known_ok = hit is not None and hit[0]
        if known_ok and now < hit[1]:
            return                      # 结论还新鲜,不必复核
        if now - marks.get(gid, 0.0) < (_PUSH_PROBE_OK_INTERVAL if known_ok
                                        else _PUSH_PROBE_INTERVAL):
            return
        marks[gid] = now
        sender = get_sender()
        loop = state.event_loop
        if sender is None or loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(_do_probe(sender, gid), loop)
    except Exception as e:
        log.debug(f'调度群 {gid} 权限刷新失败: {e}')


async def _do_probe(sender, gid: str) -> None:
    """拉一次 bot_state,**拿返回值直接刷缓存**。

    框架那个方法虽会把权限位写回 DB,但 log_service 缺席时会整段跳过写库;直接落缓存不依赖它,也省掉一次 DB 往返。
    """
    try:
        data, _err = await sender.get_group_bot_state(gid, return_error=True)
    except Exception as e:
        log.debug(f'刷新群 {gid} bot_state 失败: {e}')
        return
    try:
        cache = _push_cache()
        if not isinstance(data, dict):
            cache.pop(gid, None)      # 没拿到结论:清掉,下次重新读 DB
            return
        ok = bool(data.get('allow_proactive_msg'))
        was = cache.get(gid)
        cache[gid] = (ok, time.time() + (_PUSH_TTL if ok else _PUSH_MISS_TTL))
        # 只在检测到权限发生变化时播报
        if ok and was is not None and not was[0]:
            log.info(f'✅ 群 {gid} 已开通主动消息权限，后续不再挂刷新按钮')
    except Exception:
        pass


def note_group_message(gid: str) -> None:
    """收到 ``GROUP_MESSAGE_CREATE`` 时调用 —— 记下该群是全量群,并借机探一次主动推送权限。

    这个事件说明群里开了全量消息,而全量与主动推送通常在同一次授权流程里一起变动,
    它是我们能拿到的**最快**的变动信号(否则要等 DB 被别的路径刷新)。节流由 ``refresh_group_push_permission`` 负责。
    """
    if not gid:
        return
    try:
        _full_cache()[gid] = (True, time.time() + _PUSH_TTL)
    except Exception:
        pass
    refresh_group_push_permission(gid)


def is_full_group(gid: str) -> bool:
    """``gid`` 是否开了全量消息权限(``is_full_access``),只用来决定发不发《消息回复限制》教学。

    全量群的闲聊与指令一直在登记新引用,60 分钟的时限基本不会断;没开主动推送时配额耗尽仍要靠刷新按钮,所以刷新按钮不看它。
    收到 ``GROUP_MESSAGE_CREATE`` 即记为 True(``note_group_message``);查不到 / bot 未就绪判 False 并短 TTL 重试。
    """
    if not gid:
        return False
    try:
        cache = _full_cache()
        now = time.time()
        hit = cache.get(gid)
        if hit is not None and now < hit[1]:
            return hit[0]
        bot = get_bound_bot()
        rows = bot.log_service.query_data(_SQL_GROUP_FULL, (_group_row_id(gid),)) if bot is not None else []
        ok = bool(rows) and bool(rows[0].get('is_full_access'))
        if len(cache) >= _PUSH_CACHE_MAX:
            for k in [k for k, v in cache.items() if v[1] <= now]:
                cache.pop(k, None)
        cache[gid] = (ok, now + (_PUSH_TTL if ok else _PUSH_MISS_TTL))
        return ok
    except Exception as e:
        log.warning(f'查询群 {gid} 全量消息权限失败: {e}')
        return False


def can_push_group(gid: str) -> bool:
    """``gid`` 能否让 bot **不依赖刷新按钮**正常发消息(主动推送资格)。

    这是决定「挂不挂刷新按钮」的**唯一**判据;《消息回复限制》教学另外跳过全量群(见 ``is_full_group``)。

    只认 ``allow_proactive_msg``,**不含**全量群 —— 两者是群主分别授权的
    不同权限:全量消息只管 bot 收得到什么,能不能不引用 msg_id 主动发消息完全
    由主动推送权限决定。开了全量却没开主动推送的群,配额耗尽照样发不出去,
    仍要挂刷新按钮。

    数据来源是框架 ``groups_users.allow_proactive_msg``(``get_group_bot_state``
    查 QQ bot_state 接口后落库)。查不到 / bot 未就绪一律判 False 并短 TTL 重试,
    方向安全:宁可多挂一个按钮,也不要往没权限的群硬推(QQ 必拒且烧配额)。
    """
    if not gid:
        return False
    try:
        cache = _push_cache()
        now = time.time()
        hit = cache.get(gid)
        if hit is not None and now < hit[1]:
            return hit[0]

        bot = get_bound_bot()
        if bot is None:
            cache[gid] = (False, now + _PUSH_MISS_TTL)
            return False
        # query_data 失败时**返回 [] 而不抛**(框架 _base.query 吞掉异常),空结果也可能是查询出错,
        # 与"没有该群"一样按无权限 + 短 TTL 处理。
        rows = bot.log_service.query_data(_SQL_GROUP_PUSH, (_group_row_id(gid),))
        if not rows:
            cache[gid] = (False, now + _PUSH_MISS_TTL)
            refresh_group_push_permission(gid)     # 该群还没被框架查过,拉一次
            return False
        ok = bool(rows[0].get('allow_proactive_msg'))
        if len(cache) >= _PUSH_CACHE_MAX:
            for k in [k for k, v in cache.items() if v[1] <= now]:
                cache.pop(k, None)
        # 否定结论只缓存 MISS_TTL 而非 TTL:DB 里的 0 可能只是"授权后还没人刷新过",
        # 同时主动拉一次 bot_state —— 真授权了的话下次判定就能翻过来
        cache[gid] = (ok, now + (_PUSH_TTL if ok else _PUSH_MISS_TTL))
        if not ok:
            refresh_group_push_permission(gid)
        return ok
    except Exception as e:
        log.warning(f'查询群 {gid} 主动推送权限失败: {e}')
        return False
