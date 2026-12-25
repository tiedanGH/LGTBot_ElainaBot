#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玩家与群的 ID 映射,以及绑定统一 ID 时收发两头的转换。

QQ 给每个机器人发各自的 openid:同一位玩家、同一个群在不同机器人那里是不同的串,而战绩、头衔、胜点、订阅等数据全按 openid 存。
在 QQ 管理端关联了主机器人的机器人,消息事件里另带 union_openid / union_group_openid(统一 ID),值就是主机器人的 openid,按它绑定可以接着用原有数据。

两种 ID:
  · 原生 ID   机器人自己的 openid,QQ 接口与主框架的库只认它
  · 内部 ID   引擎与本插件全部数据用的 ID:绑定 OpenID 时就是原生 ID,绑定统一 ID 时是统一 ID(``state.bind_id_type``)

记录:``before_event`` 钩子把每个机器人每个事件里的「原生 ID → 统一 ID」记下来,按 appid 分开存 ``data/identity.db``;收不到事件的时段由 ``backfill`` 从主框架留存的消息日志补上。
按钮回调只带原生 ID,全靠这份记录认人。两种 ID 相等的机器人(主机器人)只记状态。查找只读内存,新的一对攒几秒在线程里一次写盘,不占事件循环。
同一个人的统一 ID 变了,说明机器人关联的应用换了:旧记录全部作废,清掉重新记(``_new_link``),补录也只认更换之后的消息。

转换只在收发两头做,绑定 OpenID 时全部原样返回:
  · 收   dispatcher 的 handler 拿到 ``localize(event)``:user_id / group_id 是内部 ID,回复仍由原事件按原生 ID 发出
  · 发   ``helpers.get_sender`` 给出 ``outbound(...)``:目标与正文里的 @ 换成发送它的那个机器人的原生 ID
  · 查   读主框架的库、收下调用方填写的 ID 时用 ``to_native`` / ``to_internal`` / ``accept``

认不出的 ID 绝不拿原生 ID 顶替,那会在原有数据之外另建一份档案:收到的事件由 dispatcher 拦下提示(``is_unresolved``),要发的消息抛 ``UnknownTarget``。
"""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import threading
import time
from contextlib import closing

from core.base.logger import get_logger, PLUGIN
from core.message.event import C2C_MESSAGE_CREATE, GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE

from . import boot, state

log = get_logger(PLUGIN, 'LGTBot')

DB_PATH = os.path.join(boot.DATA_DIR, 'identity.db')

# config.yaml 的 bind_id_type 可选值
OPENID, UNION = 'openid', 'union_openid'
ID_TYPES = (OPENID, UNION)

# 机器人的统一 ID 状态,没收到过消息的是空串
SAME = 'same'       # 统一 ID 与 openid 相同:主机器人,或没有关联其他机器人
LINKED = 'linked'   # 已关联主机器人
NONE = 'none'       # 消息里没有统一 ID,或关联已解除

# 已有统一 ID 的机器人连续这么多条消息不带,才算关联解除
_LOST_AFTER = 5
_FLUSH_DELAY = 3.0
_HOOK_OWNER = 'LGTBot_ElainaBot.identity'
# 只有这些消息必带统一 ID,状态只看它们
_MESSAGE_EVENTS = frozenset({GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE, C2C_MESSAGE_CREATE})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_ids (appid TEXT NOT NULL, native TEXT NOT NULL, uni TEXT NOT NULL, PRIMARY KEY (appid, native)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS group_ids (appid TEXT NOT NULL, native TEXT NOT NULL, uni TEXT NOT NULL, PRIMARY KEY (appid, native)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bots (appid TEXT PRIMARY KEY, state TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS links (appid TEXT PRIMARY KEY, since TEXT NOT NULL) WITHOUT ROWID;
"""
_COLUMNS = {'user_ids': 'appid, native, uni', 'group_ids': 'appid, native, uni', 'bots': 'appid, state', 'links': 'appid, since'}

# 补录最多往前看的天数
_BACKFILL_DAYS = 30
# 消息日志里的发送者与群,同一对只取一行,带首次与最后出现的时刻,最近出现的在前;解析与去重都在 SQLite 里做,不占 GIL
_BACKFILL_SQL = """
SELECT MIN(ts) AS first_ts, MIN(id) AS first_id, MAX(ts) AS last_ts, MAX(id) AS last_id, native, uni, bot, gid, uni_gid FROM (
  SELECT id, ts, COALESCE(json_extract(raw, '$.d.author.member_openid'), json_extract(raw, '$.d.author.user_openid')) AS native,
         json_extract(raw, '$.d.author.union_openid') AS uni, COALESCE(json_extract(raw, '$.d.author.bot'), 0) AS bot,
         json_extract(raw, '$.d.group_openid') AS gid, json_extract(raw, '$.d.union_group_openid') AS uni_gid
  FROM (SELECT id, timestamp AS ts, CASE WHEN json_valid(raw_message) THEN raw_message END AS raw FROM log WHERE id > ? AND timestamp >= ? AND direction = 'receive')
) WHERE native IS NOT NULL GROUP BY native, uni, bot, gid, uni_gid ORDER BY last_id DESC
"""
# (appid, 日期) → 已经补录到的行号
_backfilled: dict = {}

# 正文里插件自己拼的 @,两种写法都认;前面带反斜杠的是转义过的昵称
_MENTION_RE = re.compile(r'(?<!\\)(<@|<qqbot-at-user id=")([0-9A-Za-z_-]+)(>|" />)')

# 内存里的映射,跨热重载共享:*_ids 是 appid → {原生: 统一},*_rev 是 appid → {统一: 原生},bots 是 appid → {state, miss},pending 是待写盘的 (表, 行);
# since 是 appid → 关联的应用更换的时刻,没换过的没有;wipes 是待从库里清掉旧记录的,形状同 since
_s: dict = boot._get_persistent().setdefault('identity', {
    'user_ids': {}, 'group_ids': {}, 'user_rev': {}, 'group_rev': {}, 'bots': {},
    'pending': [], 'loaded': False, 'scheduled': False, 'lock': threading.Lock(),
})
for _key in ('since', 'wipes'):         # 热重载前的版本留下的内存里可能没有
    _s.setdefault(_key, {})
# 记录钩子收到过事件;在那之前由 localize 自己记
_hooked = False


class UnknownTarget(Exception):
    """要发给的玩家或群在这个机器人那里还没有记录。"""


# ──────── 记录 ────────────────────────────────────────────────────────────

def _id(v) -> str:
    return v if isinstance(v, str) and len(v) == 32 else ''


def _payload(event) -> dict:
    raw = getattr(event, 'raw', None)
    d = raw.get('d') if isinstance(raw, dict) else None
    return d if isinstance(d, dict) else {}


def _user_pair(d: dict) -> tuple[str, str]:
    """事件里发起人的 (原生 ID, 统一 ID),没有的为空串;成员入群与加好友的原生 ID 写在外层。"""
    author = d.get('author') if isinstance(d.get('author'), dict) else {}
    native = author.get('member_openid') or author.get('user_openid') or author.get('id') or d.get('member_openid') or d.get('openid')
    return _id(native), _id(author.get('union_openid') or d.get('union_openid'))


def _tables(group: bool) -> tuple[dict, dict]:
    return (_s['group_ids'], _s['group_rev']) if group else (_s['user_ids'], _s['user_rev'])


def _put(group: bool, appid: str, native: str, uni: str) -> None:
    ids, rev = (t.setdefault(appid, {}) for t in _tables(group))
    old = ids.get(native)
    if old and rev.get(old) == native:
        del rev[old]
    ids[native] = uni
    rev[uni] = native


def observe(event) -> None:
    """记下事件里的映射与机器人的统一 ID 状态;已知的只查一次字典,不写盘。"""
    appid, d = str(event.appid or ''), _payload(event)
    if not appid or not d:
        return
    native, uni = _user_pair(d)
    if _differs(appid, native, uni):
        _new_link(appid, time.strftime('%Y-%m-%d %H:%M:%S'))
    _learn(False, appid, native, uni)
    _learn(True, appid, _id(d.get('group_openid')), _id(d.get('union_group_openid')))
    author = d.get('author')
    if native and event.event_type in _MESSAGE_EVENTS and not (isinstance(author, dict) and author.get('bot')):
        _note_state(appid, native, uni)


def _learn(group: bool, appid: str, native: str, uni: str) -> None:
    if not native or not uni or native == uni or _tables(group)[0].get(appid, {}).get(native) == uni:
        return
    with _s['lock']:
        _put(group, appid, native, uni)
        _s['pending'].append(('group_ids' if group else 'user_ids', (appid, native, uni)))
    _schedule_flush()


def _differs(appid: str, native: str, uni: str) -> bool:
    """这个人的统一 ID 与记录过的不同。没带统一 ID、或变回机器人自己的 openid 是解除关联,不算。"""
    return bool(uni) and uni != native and _s['user_ids'].get(appid, {}).get(native, uni) != uni


def _new_link(appid: str, since: str) -> None:
    """机器人关联的应用换了:记录过的统一 ID 全部作废,``since`` 起重新记录。"""
    users, groups = counts(appid)
    with _s['lock']:
        for table in ('user_ids', 'group_ids', 'user_rev', 'group_rev'):
            _s[table].pop(appid, None)
        _s['pending'] = [p for p in _s['pending'] if p[0] == 'bots' or p[1][0] != appid]
        _s['since'][appid] = _s['wipes'][appid] = since
    _schedule_flush()
    log.warning(f'⚠️ [统一 ID] 机器人 {appid} 关联的应用已更换，清除旧记录（{users} 人 {groups} 群）并重新记录；按统一 ID 绑定着它时，请确认关联的是主机器人')


def _note_state(appid: str, native: str, uni: str) -> None:
    """关联过的机器人两种 ID 又变得相同,同样算解除:这时的「统一 ID」是它自己的 openid,对不上原有数据。"""
    bot = _s['bots'].setdefault(appid, {'state': '', 'miss': 0})
    if uni and uni != native:
        new = LINKED
    elif uni and not _s['user_ids'].get(appid):
        new = SAME
    else:
        new = NONE
    if new != NONE:
        bot['miss'] = 0
    elif bot['state'] in (SAME, LINKED):
        bot['miss'] += 1
        if bot['miss'] < _LOST_AFTER:
            return
    if new == bot['state']:
        return
    lost, bot['state'] = new == NONE and bot['state'] != '', new
    with _s['lock']:
        _s['pending'].append(('bots', (appid, new)))
    _schedule_flush()
    if lost:
        log.warning(f'⚠️ [统一 ID] 机器人 {appid} 的消息里不再带有效的统一 ID，请检查 QQ 管理端的关联设置')
    else:
        log.info(f'🪪 [统一 ID] 机器人 {appid}：' + {SAME: '统一 ID 与 OpenID 相同', LINKED: '已关联主机器人', NONE: '没有统一 ID'}[new])


def _link_start(appid: str, rows: list) -> tuple:
    """补录的各行(从新到旧)里,同一个人先后有两种统一 ID、或与记录过的不同,就是关联的应用换过:返回能确定属于现在这次关联的最早位置 ``(时刻, 行号)``,没换过返回空元组。

    最后一条旧 ID 到首次出现新 ID 之间的消息说不清属于哪一次,不算在内。
    """
    newest, moved, stale = {}, set(), ('', 0)
    rows = [r for r in rows if _id(r['native']) and _id(r['uni']) and r['native'] != r['uni']]
    for r in rows:
        native, uni = r['native'], r['uni']
        if newest.setdefault(native, uni) != uni:
            moved.add(native)
            stale = max(stale, (r['last_ts'], r['last_id']))
        elif _differs(appid, native, uni):
            moved.add(native)
    starts = []
    for r in rows:
        first, last = (r['first_ts'], r['first_id']), (r['last_ts'], r['last_id'])
        if r['native'] in moved and last > stale:
            starts.append(first if first > stale else last)
    return min(starts, default=())


def backfill(appid: str, days, query) -> None:
    """从机器人 ``appid`` 留存的消息日志补录,同步,放线程里跑:``days`` 是日期,从新到旧;``query(log_type, sql, params, date=)`` 查它的日志库。

    看得出关联的应用换过时先清掉旧记录,只收更换之后的消息;没有关联主机器人的只看最近一天;补录过的行不再读。
    """
    since, rows = link_since(appid), []
    for day in days[:_BACKFILL_DAYS]:
        if day < since[:10]:
            break
        got = query('message', _BACKFILL_SQL, (_backfilled.get((appid, day), 0), since), date=day) or []
        if got:
            _backfilled[(appid, day)] = got[0]['last_id']
        rows += got
        native, uni = next(((_id(r['native']), _id(r['uni'])) for r in got if _id(r['native']) and not r['bot']), ('', ''))
        if native and (uni or not bot_state(appid)):
            _note_state(appid, native, uni)
        if bot_state(appid) not in ('', LINKED):
            break
    start = _link_start(appid, rows)
    if start:
        _new_link(appid, start[0])
    for r in reversed(rows):            # 从旧到新,同一个群以最近的为准
        # 补录期间实时收到的消息也可能刚认出更换,以最新的时刻为准
        if (r['last_ts'], r['last_id']) >= start and r['last_ts'] >= link_since(appid):
            _learn(False, appid, _id(r['native']), _id(r['uni']))
            _learn(True, appid, _id(r['gid']), _id(r['uni_gid']))
    flush()


# ──────── 读写 data/identity.db ───────────────────────────────────────────

def _open() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=10)
    try:
        con.executescript(_SCHEMA)
    except Exception:
        con.close()
        raise
    return con


def _connect() -> sqlite3.Connection:
    """打开库并确保表在;库文件损坏时改名留存、从空的重新记录。"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    try:
        return _open()
    except sqlite3.DatabaseError as e:
        if isinstance(e, sqlite3.OperationalError):       # 被占用等,不是损坏
            raise
        log.warning(f'[统一 ID] identity.db 已损坏，改名留存后重新记录: {e}')
    os.replace(DB_PATH, f'{DB_PATH}.corrupt_{int(time.time())}')
    return _open()


def _schedule_flush() -> None:
    """攒 ``_FLUSH_DELAY`` 秒再写;没有事件循环时先留着,等下一次或卸载时写。"""
    if _s['scheduled']:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _s['scheduled'] = True

    def _fire():
        _s['scheduled'] = False
        loop.run_in_executor(None, flush)
    loop.call_later(_FLUSH_DELAY, _fire)


def flush() -> None:
    """把攒着的写盘,失败的放回去等下一次;换过关联的先从库里清掉旧记录。"""
    with _s['lock']:
        batch, _s['pending'] = _s['pending'], []
        wipes, _s['wipes'] = _s['wipes'], {}
    if not batch and not wipes:
        return
    try:
        with closing(_connect()) as con, con:
            for appid, since in wipes.items():
                for table in ('user_ids', 'group_ids'):
                    con.execute(f'DELETE FROM {table} WHERE appid = ?', (appid,))
                con.execute('INSERT OR REPLACE INTO links (appid, since) VALUES (?, ?)', (appid, since))
            for table, row in batch:
                con.execute(f'INSERT OR REPLACE INTO {table} ({_COLUMNS[table]}) VALUES ({",".join("?" * len(row))})', row)
    except (OSError, sqlite3.Error) as e:
        with _s['lock']:
            _s['pending'][:0] = [p for p in batch if p[0] == 'bots' or p[1][0] not in _s['wipes']]
            _s['wipes'] = {**wipes, **_s['wipes']}
        log.warning(f'[统一 ID] 写入 identity.db 失败，稍后重试: {e}')


def load() -> None:
    """把库里的映射并进内存,内存里已有的为准;每个进程只读一次。"""
    if _s['loaded']:
        return
    if os.path.isfile(DB_PATH):
        try:
            with closing(_connect()) as con:
                rows = {t: con.execute(f'SELECT {cols} FROM {t}').fetchall() for t, cols in _COLUMNS.items()}
        except (OSError, sqlite3.Error) as e:       # 读不到也照常记录,只是要重新认人
            log.error(f'[统一 ID] 读取 identity.db 失败: {e}')
            return
        with _s['lock']:
            since = dict(rows['links'])
            for group, table in ((False, 'user_ids'), (True, 'group_ids')):
                for appid, native, uni in rows[table]:
                    # 恢复的备份早于最近一次更换关联时,里面的记录已经作废
                    if native not in _s[table].get(appid, {}) and since.get(appid, '') >= link_since(appid):
                        _put(group, appid, native, uni)
            for appid, at in since.items():
                _s['since'][appid] = max(at, link_since(appid))
            for appid, st in rows['bots']:
                _s['bots'].setdefault(appid, {'state': st, 'miss': 0})
    _s['loaded'] = True


def resync() -> None:
    """恢复备份换掉库文件后调用:文件里的并进内存,内存里的再全部写回,两边合起来才完整。"""
    _s['loaded'] = False
    load()
    with _s['lock']:
        _s['wipes'] = dict(_s['since'])
        _s['pending'] = [(t, (appid, native, uni)) for t in ('user_ids', 'group_ids') for appid, ids in _s[t].items() for native, uni in ids.items()]
        _s['pending'] += [('bots', (appid, b['state'])) for appid, b in list(_s['bots'].items()) if b['state']]
    flush()


# ──────── 生命周期 ────────────────────────────────────────────────────────

async def _on_event(event):
    global _hooked
    _hooked = True
    observe(event)              # 出错由钩子管道记日志,事件照常往下走
    return event


async def start() -> None:
    """@on_load 调用:读库并注册记录钩子;先按 owner 注销,热重载不叠加。"""
    await asyncio.to_thread(load)
    try:
        from core.module.hook import get_hook_manager
        hooks = get_hook_manager()
        hooks.unregister_owner(_HOOK_OWNER)
        # 排在最前:后面的钩子可能把事件拦下
        hooks.register('before_event', _on_event, owner=_HOOK_OWNER, priority=1)
    except Exception as e:
        log.warning(f'[统一 ID] 注册 before_event 钩子失败，只能记录绑定机器人的消息: {e}')


async def stop() -> None:
    try:
        from core.module.hook import get_hook_manager
        get_hook_manager().unregister_owner(_HOOK_OWNER)
    except Exception:
        pass
    await asyncio.to_thread(flush)


# ──────── 查询 ────────────────────────────────────────────────────────────

def bot_state(appid: str) -> str:
    return _s['bots'].get(appid, {}).get('state', '')


def link_since(appid: str) -> str:
    """关联的应用最近一次更换的时刻,没换过为空串。"""
    return _s['since'].get(appid, '')


def counts(appid: str) -> tuple[int, int]:
    """已记录的 (玩家数, 群数)。"""
    return len(_s['user_ids'].get(appid, ())), len(_s['group_ids'].get(appid, ()))


def known_users(appid: str) -> dict:
    """已记录的玩家 {原生 ID: 统一 ID}(副本)。"""
    return dict(_s['user_ids'].get(appid, ()))


def active() -> bool:
    """当前是否绑定统一 ID。"""
    return state.bind_id_type == UNION


def to_internal(appid: str, uid: str, group: bool = False) -> str:
    """机器人 ``appid`` 的原生 ID → 内部 ID;本来就是内部 ID 的原样返回,认不出返回空串。"""
    if not uid or not active() or bot_state(appid) == SAME:
        return uid or ''
    ids, rev = _tables(group)
    return ids.get(appid, {}).get(uid) or (uid if uid in rev.get(appid, ()) else '')


def to_native(appid: str, uid: str, group: bool = False) -> str:
    """内部 ID → 机器人 ``appid`` 的原生 ID;本来就是它的原生 ID 的原样返回,没有记录返回空串。"""
    if not uid or not active() or bot_state(appid) == SAME:
        return uid or ''
    ids, rev = _tables(group)
    return rev.get(appid, {}).get(uid) or (uid if uid in ids.get(appid, ()) else '')


def accept(uid: str, group: bool = False) -> str:
    """调用方填写的 ID:填的是绑定机器人的 OpenID 时换成内部 ID,认不出的原样返回。"""
    from . import helpers
    return to_internal(helpers.get_bound_appid(), uid, group) or uid


# ──────── 收:事件 ────────────────────────────────────────────────────────

class EventView:
    """绑定统一 ID 时交给 handler 的事件:``user_id`` / ``group_id`` 是内部 ID,认不出的为空串(``unresolved``);其余取自原事件。"""

    def __init__(self, event):
        appid = str(event.appid or '')
        self._event = event
        self.native_user_id = event.raw_user_id or event.user_id or ''
        self.native_group_id = event.group_id or ''
        # 频道的发送者 ID 不是 openid,不进映射,直接用消息自带的统一 ID
        self.user_id = to_internal(appid, self.native_user_id) or (_user_pair(_payload(event))[1] if event.is_channel else '')
        self.group_id = to_internal(appid, self.native_group_id, True)
        self.unresolved = bool(self.native_user_id and not self.user_id or self.native_group_id and not self.group_id)

    def __getattr__(self, name):
        return getattr(self._event, name)

    async def reply(self, content=None, *args, **kwargs):
        return await self._event.reply(native_mentions(self._event.appid, content, self.native_user_id), *args, **kwargs)


def localize(event):
    """收到的事件 → handler 用的事件;绑定 OpenID 时就是原事件。"""
    if not active() or isinstance(event, EventView):
        return event
    if not _hooked:
        observe(event)
    return EventView(event)


def is_unresolved(event) -> bool:
    """发送者或所在的群认不出内部 ID。"""
    return isinstance(event, EventView) and event.unresolved


# ──────── 发:消息 ────────────────────────────────────────────────────────

def native_mentions(appid: str, text, sender: str = ''):
    """正文里的 @ 换成机器人 ``appid`` 的原生 ID,没有记录的写成 @昵称;``sender`` 是所回复事件的发送者原生 ID,没有记录也照样 @。"""
    if not active() or not isinstance(text, str) or '<' not in text:
        return text

    def _repl(m):
        native = to_native(appid, m.group(2)) or (sender if m.group(2) == sender else '')
        if native:
            return m.group(1) + native + m.group(3)
        from . import helpers
        return helpers.sanitize_md_name(helpers.humanize_mentions(f'<@{m.group(2)}>'))
    return _MENTION_RE.sub(_repl, text)


class Outbound:
    """绑定统一 ID 时的发送口:目标与正文里的 @ 换成 ``appid`` 的原生 ID,其余取自主框架的 MessageSender。"""

    def __init__(self, appid: str, sender):
        self.appid, self.sender = appid, sender

    def __getattr__(self, name):
        return getattr(self.sender, name)

    def target(self, uid: str, group: bool) -> str:
        native = to_native(self.appid, uid, group)
        if not native:
            raise UnknownTarget(f'{"群" if group else "玩家"} {uid} 在机器人 {self.appid} 还没有记录，对方发过消息后才能送达')
        return native

    async def send_to_user(self, user_id, content=None, *args, **kwargs):
        return await self.sender.send_to_user(self.target(user_id, False), native_mentions(self.appid, content), *args, **kwargs)

    async def send_to_group(self, group_id, content=None, *args, **kwargs):
        return await self.sender.send_to_group(self.target(group_id, True), native_mentions(self.appid, content), *args, **kwargs)

    async def get_group_bot_state(self, group_id, **kwargs):
        return await self.sender.get_group_bot_state(self.target(group_id, True), **kwargs)


# 同一个 sender 始终给同一个包装:图片重发时按 sender 是否相同判断要不要重新上传
_outbounds: dict = {}


def outbound(appid: str, sender):
    """主框架的 sender → 本插件发消息用的 sender;绑定 OpenID 或两种 ID 相同时就是原来那个。"""
    if sender is None or not active() or bot_state(appid) == SAME:
        return sender
    cur = _outbounds.get(appid)
    if cur is None or cur.sender is not sender:
        cur = _outbounds[appid] = Outbound(appid, sender)
    return cur


def unwrap(sender, target_id: str, is_uid: bool) -> tuple:
    """直接调主框架接口时用:``(主框架的 sender, 目标的原生 ID)``。"""
    return (sender.sender, sender.target(target_id, not is_uid)) if isinstance(sender, Outbound) else (sender, target_id)
