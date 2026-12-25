#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""主框架用户数据只读门面 + 昵称写回。

数据源(全部为主框架 per-bot 库,路径 ``data/log/<appid>/``):
  · ``data.db``       users(昵称) / members(好友) / group_members(群内活跃,一人一行)
  · ``wakeup.db``     私信最后活跃日期(仅私信刷新)
  · ``statistics.db`` user_stats 终身消息统计(每日 04:00 聚合昨日,滞后一天)
  · ``message.db``    精确时间戳,仅日志留存期(默认 5 天)内可查
头像不落库 —— QQ 官方头像直链按 appid+openid 即时推导。

★ 消息数口径 ★
  框架聚合只计 ``at_bot != 0`` 的接收消息(``core/storage/statistics.py``),私信与
  「@机器人」的群消息都计入,**全量群里没 @ 机器人的消息不计**。这是框架的既定口径,
  本模块只如实透出。最后活跃日期不受影响 —— 用户追踪(``_enqueue_track``)不过 at_bot 闸。

★ 昵称语义 ★
  框架 ``users.name`` 首见即定(core/bot/event.py 的 upsert 带 ``WHERE name=''``
  守卫,之后不再更新)。本插件用 ``note_username`` 写回最新昵称:内存比对闸门 +
  每用户写入冷却窗,实际落库 ≈ 改名事件频率,写走框架 ``db_queue`` 批量通道(不产生独立事务)。

★ 线程安全 ★
  ``get_name`` 会被 C++ 工作线程同步调用:``log_service.query*`` 使用独立只读
  连接(query_only=ON)+ 每库锁,任意线程安全;``_NAME_CACHE`` 的 dict 读写在
  GIL 下原子(C++ 线程读 / asyncio 线程写,最坏一次陈旧读,无需加锁)。

★ 绑定统一 ID ★
  入参与返回的 openid 都是内部 ID,查库时换成绑定 bot 的原生 ID(见 ``identity``);绑定 bot 没见过的玩家与群再到主机器人的
  ``data.db`` 里按统一 ID 查昵称 / 群名 / 头像(见 ``home_appid``)。

★ 无持久状态 ★
  本模块不持有任何连接(data.db/wakeup.db 连接归 log_service,statistics.db
  为 per-call 只读连接),缓存热重载后冷启动重查即可 —— 不进 boot._get_persistent()。

statistics.db 刻意**不走** ``log_service.query('statistics',…)``:那会顺带为它
建持久写连接并翻 WAL,侵入 StatisticsService 自管的文件;这里自开 ``mode=ro``
URI 连接,用完即关。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta

from core.base.logger import get_logger, PLUGIN

from .. import identity

log = get_logger(PLUGIN, 'LGTBot')

# QQ 官方机器人头像直链(尺寸 40/100/140/640)
_AVATAR_URL_TPL = 'https://q.qlogo.cn/qqapp/{appid}/{openid}/{size}'

# 昵称缓存:仅存非空名。框架不再改写非空的 users.name,最新值由 note_username 同步刷进来,可长期持有;
# 空名不缓存:用户首个事件可能漏 username,之后补上时必须能查到。
# 换绑 bot 不用清:openid 按 bot 隔离,旧 bot 留下的条目不会被新 bot 的 id 命中;按统一 ID 换绑时同一个 ID 就是同一个人。
_NAME_CACHE: dict[str, str] = {}
_NAME_CACHE_MAX = 4096          # 超限整体清空(重查便宜)

# 昵称写回的每用户冷却窗:窗内改名只更新缓存不落库,给恶意刷昵称一个与消息频率无关的硬上限。
_WRITE_COOLDOWN_S = 600.0
_LAST_WRITE_TS: dict[str, float] = {}

# 写回 upsert **无 WHERE 守卫**:框架的 guarded upsert 只在 name 为空时更新,两者任意先后都以本条的最新 username 收尾。
_NAME_UPSERT_SQL = ('INSERT INTO users (user_id, name) VALUES (?, ?) '
                    'ON CONFLICT(user_id) DO UPDATE SET name=excluded.name')


def _bound_bot():
    """绑定 bot 的 BotInstance;无可用 bot 返回 None(所有 API 兜底空值)。"""
    from .. import helpers          # 函数内导入:helpers 顶层 import 本模块,避免环
    return helpers.get_bound_bot()


def _bound_appid() -> str:
    from .. import helpers
    return helpers.get_bound_appid()


def _row_ids(openid: str) -> tuple:
    """这位玩家在绑定 bot 的框架库里可能用的 ID。绑定统一 ID 时两种都查:主框架开了 ``identity.use_union_id_for_group`` 的 bot 按统一 ID 记消息、按原生 ID 记按钮。"""
    return tuple(dict.fromkeys(i for i in (identity.to_native(_bound_appid(), openid), openid) if i))


def _write_id(openid: str) -> str:
    """昵称写回哪一行:跟主框架记消息用的 ID 一致。"""
    ids = _row_ids(openid)
    if len(ids) > 1:
        try:
            from core.base.config import cfg
            if cfg.get_bot_setting(_bound_appid(), 'identity.use_union_id_for_group', False):
                return openid
        except Exception:
            pass
    return ids[0]


def _marks(ids) -> str:
    return ','.join('?' * len(ids))


# ──────── 主机器人的库(仅绑定统一 ID 时) ────────────────────────────────

_HOME_RECHECK_S = 600.0
# (绑定 bot 的 appid, 它更换关联的时刻) → (主机器人的 appid, 下次再找的时刻);找到了就一直用
_home: dict[tuple, tuple[str, float]] = {}


def _other_rows(base: str, appid: str, sql: str, params: tuple = ()) -> list[dict]:
    """查另一个机器人的 ``data.db``:加载着的走它自己的 log_service;没加载的只读打开文件,旁边没有 -wal 时按 immutable 打开,不留 -wal / -shm。"""
    from .. import helpers
    bot = helpers.get_bot(appid)
    try:
        if bot is not None:
            return bot.log_service.query_data(sql, params) or []
        path = os.path.join(base, appid, 'data.db')
        conn = sqlite3.connect(f'file:{path}?mode=ro' + ('' if os.path.isfile(path + '-wal') else '&immutable=1'), uri=True, timeout=2.0)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()
    except Exception as e:
        log.debug(f'userinfo 查询机器人 {appid} 的库异常: {e}')
        return []


def _log_root() -> str:
    """框架按 appid 分目录存各机器人库的上级目录。"""
    base = getattr(getattr(_bound_bot(), 'log_service', None), '_base_dir', '') or ''
    return os.path.dirname(os.path.abspath(base)) if base else ''


def home_appid() -> str:
    """绑定统一 ID 时主机器人的 appid:统一 ID 就是它的 openid,拿记录到的去各机器人的 users 表里对,对得上的就是。不需要或找不到返回空串。"""
    appid = _bound_appid()
    if not appid or not identity.active() or identity.bot_state(appid) == identity.SAME:
        return ''
    key = (appid, identity.link_since(appid))
    found, retry_at = _home.get(key, ('', 0.0))
    if found or time.monotonic() < retry_at:
        return found
    root, sample = _log_root(), tuple(identity.known_users(appid).values())[:200]
    if not root or not sample:
        return ''
    from .. import helpers
    best, allowed = (False, 0, ''), helpers.allowed_bots()
    for other in os.listdir(root):
        if other == appid or allowed is not None and other not in allowed or not os.path.isfile(os.path.join(root, other, 'data.db')):
            continue
        rows = _other_rows(root, other, f'SELECT COUNT(*) AS n FROM users WHERE user_id IN ({_marks(sample)})', sample)
        n = int(rows[0].get('n') or 0) if rows else 0
        if n:
            best = max(best, (identity.bot_state(other) == identity.SAME, n, other))
    _home[key] = (best[2], time.monotonic() + _HOME_RECHECK_S)
    if best[2]:
        log.info(f'🪪 [统一 ID] 主机器人是 {best[2]}，绑定机器人没见过的玩家与群从它的记录里取昵称和群名')
    return best[2]


def _home_rows(sql: str, params: tuple = ()) -> list[dict]:
    """在主机器人的 ``data.db`` 里查,不需要或找不到主机器人时返回 []。"""
    appid = home_appid()
    return _other_rows(_log_root(), appid, sql, params) if appid else []


def _cache_put(openid: str, name: str) -> None:
    if len(_NAME_CACHE) >= _NAME_CACHE_MAX:
        _NAME_CACHE.clear()
    _NAME_CACHE[openid] = name


# ──────── 读路径 ──────────────────────────────────────────────────────────

def _first_name(rows) -> str:
    return next((str(r['name']) for r in rows or [] if r.get('name')), '')


def get_name(openid: str) -> str:
    """查昵称:缓存 → 框架 data.db users 表 → 主机器人的 users 表(仅绑定统一 ID 时)。未命中 / 无 bot / 异常返回 ''。

    同步且线程安全(C++ 引擎线程直调):缓存命中零 I/O;未命中一次 PK SELECT。
    """
    if not openid:
        return ''
    cached = _NAME_CACHE.get(openid)
    if cached:
        return cached
    bot = _bound_bot()
    if bot is None:
        return ''
    ids = _row_ids(openid)
    try:
        rows = bot.log_service.query_data(f'SELECT name FROM users WHERE user_id IN ({_marks(ids)})', ids)
        name = _first_name(rows) or _first_name(_home_rows('SELECT name FROM users WHERE user_id = ?', (openid,)))
    except Exception as e:
        log.debug(f'userinfo.get_name 异常 ({openid}): {e}')
        return ''
    if name:
        _cache_put(openid, name)
    return name


def _shown(openid: str, name: str) -> str:
    """把昵称换成展示用的:判为违规时换成匿名。"""
    try:
        from . import nickname_review
        if nickname_review.should_mask(name):
            return nickname_review.masked_name(openid)
    except Exception as e:                  # 审核出问题就退回真名,绝不影响发消息
        log.debug(f'userinfo 昵称审核查询失败 ({openid}): {e}')
    return name


def display_name(openid: str) -> str:
    """展示用昵称:判为违规时换成匿名。同步且线程安全,可从 C++ 引擎线程直调。"""
    name = get_name(openid)
    return _shown(openid, name) if name else name


def search_users(keyword: str, limit: int = 20) -> list[dict]:
    """按昵称片段找用户,完全相同的排最前、再按昵称长短;返回 ``[{'openid','name','avatar'}]``,无 bot / 异常返回 []。"""
    keyword = (keyword or '').strip()
    bot = _bound_bot()
    if not keyword or bot is None:
        return []
    pattern = '%' + keyword.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    sql = ("SELECT user_id, name FROM users WHERE name LIKE ? ESCAPE '\\' "
           'ORDER BY name <> ?, length(name), name LIMIT ?')
    params = (pattern, keyword, int(limit))
    try:
        rows = bot.log_service.query_data(sql, params) or []
    except Exception as e:
        log.debug(f'userinfo.search_users 异常: {e}')
        return []
    appid = _bound_appid()
    mine = [(identity.to_internal(appid, str(r.get('user_id') or '')), r.get('name')) for r in rows]
    home = [(str(r['user_id']), r['name']) for r in _home_rows(sql, params)]
    found = {}
    for uid, name in mine + home:
        if uid:                         # 认不出内部 ID 的不列,选中后会按错误的 ID 建档
            found.setdefault(uid, str(name or ''))
    hits = sorted(found.items(), key=lambda x: (x[1] != keyword, len(x[1]), x[1]))[:int(limit)]
    return [{'openid': uid, 'name': name, 'avatar': avatar_url(uid)} for uid, name in hits]


def avatar_url(openid: str, size: int = 100) -> str:
    """按绑定 bot 的 appid 推导头像直链,绑定 bot 没见过的玩家用主机器人的;无 appid / openid 返回 ''。"""
    if not openid:
        return ''
    appid = _bound_appid()
    native = identity.to_native(appid, openid)
    if not native:
        appid, native = home_appid(), openid
    return _AVATAR_URL_TPL.format(appid=appid, openid=native, size=size) if appid else ''


def get_group_names(gids) -> dict:
    """批量查群名:``{gid: group_name}``,只含真的查到非空名字的群。

    只读框架 ``groups_users.group_name``,**不碰接口** —— 群资料接口有频控,面板每次渲染都打会很快撞墙;
    框架自己会在入群 / 面板刷新时把名字写进来。无 bot / 异常 / 空入参一律返回 ``{}``,调用方自行降级。
    """
    gids = [str(g) for g in (gids or []) if g]
    if not gids:
        return {}
    bot = _bound_bot()
    if bot is None:
        return {}
    appid = _bound_appid()
    own = {identity.to_native(appid, g, group=True): g for g in gids}
    own.pop('', None)
    sql = 'SELECT group_id, group_name FROM groups_users WHERE group_id IN (%s)'
    try:
        rows = bot.log_service.query_data(sql % _marks(own), tuple(own)) if own else []
    except Exception as e:
        log.debug(f'userinfo.get_group_names 异常: {e}')
        return {}
    out = {own[str(r['group_id'])]: str(r['group_name']).strip() for r in rows or [] if str(r.get('group_name') or '').strip()}
    need = tuple(g for g in gids if g not in out)
    if need:
        out.update({str(r['group_id']): str(r['group_name']).strip() for r in _home_rows(sql % _marks(need), need) if str(r['group_name'] or '').strip()})
    return out


def count_groups() -> int:
    """绑定 bot **当前所在**的群数量。

    与系统插件「用户统计」同源(``groups_users``),但多带 ``in_group`` 过滤 ——
    框架 ``_handle_group_del`` 只把该列置 0、不删行,不过滤会把早就退掉的群算进来。
    """
    bot = _bound_bot()
    if bot is None:
        return 0
    try:
        rows = bot.log_service.query_data(
            'SELECT COUNT(*) AS n FROM groups_users WHERE COALESCE(in_group, 1) = 1')
        return int(rows[0].get('n') or 0) if rows else 0
    except Exception as e:
        log.debug(f'userinfo.count_groups 异常: {e}')
        return 0


def count_friends() -> int:
    """绑定 bot 的好友数量(``members`` 表,同系统插件「用户统计」的好友总数)。

    注意这是**累计加过好友的人数**:框架 ``_handle_friend_del`` 只记生命周期事件,
    不从 members 删行 —— 口径由框架的数据模型决定,这里不自行修正,保持与「用户统计」一致。
    """
    bot = _bound_bot()
    if bot is None:
        return 0
    try:
        rows = bot.log_service.query_data('SELECT COUNT(*) AS n FROM members')
        return int(rows[0].get('n') or 0) if rows else 0
    except Exception as e:
        log.debug(f'userinfo.count_friends 异常: {e}')
        return 0


def today_lifecycle_delta() -> dict:
    """今日群 / 好友的**净变化**,``{'group': int|None, 'friend': int|None}``。

    数据源是框架按日分库、事件实时落库的 ``lifecycle.db``,**不读 dau 表** —— 后者
    今天那一行要等聚合任务跑过才有。去重复用框架的 ``compute_lifecycle_counts``
    (「先加后删」互相抵消),与主框架可视统计逐项对得上。
    查不到 / 异常返回 None(前端与图片端显示为「无对比数据」而非 0)。
    """
    none = {'group': None, 'friend': None}
    bot = _bound_bot()
    if bot is None:
        return none
    try:
        from core.storage.lifecycle_stats import compute_lifecycle_counts
        rows = bot.log_service.query(
            'lifecycle', 'SELECT type, user_id, group_id FROM log ORDER BY id',
            date=datetime.now().strftime('%Y-%m-%d'))
        if not rows:
            return {'group': 0, 'friend': 0}     # 今天还没有任何生命周期事件
        c = compute_lifecycle_counts(
            (r.get('type', ''), r.get('user_id', ''), r.get('group_id', ''))
            for r in rows)
    except Exception as e:
        log.debug(f'userinfo.today_lifecycle_delta 异常: {e}')
        return none
    return {
        'group': int(c.get('group_join_count', 0)) - int(c.get('group_leave_count', 0)),
        'friend': int(c.get('friend_add_count', 0)) - int(c.get('friend_remove_count', 0)),
    }


def count_users() -> int:
    """框架 users 表总数(所有给绑定 bot 发过消息 / 点过按钮的用户)。"""
    bot = _bound_bot()
    if bot is None:
        return 0
    try:
        rows = bot.log_service.query_data('SELECT COUNT(*) AS n FROM users')
        return int(rows[0].get('n') or 0) if rows else 0
    except Exception as e:
        log.debug(f'userinfo.count_users 异常: {e}')
        return 0


# ──────── 昵称写回 ────────────────────────────────────────────────────────

def note_username(openid: str, username: str) -> None:
    """dispatcher 每条入站事件调用:昵称有变化时写回框架 users 表。

    四层闸门(逐层截流,常态只到第 2 层):
      1. username 空 → return(INTERACTION 常无 username)
      2. 与缓存相同 → return(热路径:一次 dict 比较,零 I/O)
      3. 缓存冷 → 读框架库比对,相等只填缓存不写
      4. 真变化 → 刷缓存 + 每用户 10 分钟冷却窗内最多一次 db_queue 写回
    """
    if not openid or not username:
        return
    if _NAME_CACHE.get(openid) == username:
        return
    if openid not in _NAME_CACHE:
        # 缓存冷:先看框架库已有值(每用户每进程最多一次 PK 查询)
        if get_name(openid) == username:
            return                          # 库里已是最新,get_name 已填缓存
    _cache_put(openid, username)            # 本地立即生效(引擎 / 面板读到最新)
    # 走到这一层 = 这个昵称本进程第一次见(新用户或刚改名)
    try:
        from . import nickname_review
        nickname_review.enqueue(username)
    except Exception as e:                  # 审核绝不能影响昵称写回本身
        log.debug(f'userinfo.note_username 送审入队失败 ({openid}): {e}')
    # 「从未写过」必须与「时刻 0 写过」区分:monotonic 从开机起算,刚开机时 now 本身就小于冷却窗。
    now = time.monotonic()
    last = _LAST_WRITE_TS.get(openid)
    if last is not None and now - last < _WRITE_COOLDOWN_S:
        return                              # 冷却窗内:只更新缓存,不落库
    bot = _bound_bot()
    if bot is None:
        return
    try:
        if len(_LAST_WRITE_TS) >= _NAME_CACHE_MAX:
            _LAST_WRITE_TS.clear()
        _LAST_WRITE_TS[openid] = now
        bot.log_service.db_queue(_NAME_UPSERT_SQL, (_write_id(openid), username))
    except Exception as e:
        log.debug(f'userinfo.note_username 写回失败 ({openid}): {e}')


# ──────── statistics.db(per-call 只读连接) ───────────────────────────────

def _stats_rows(bot, sql: str, params: tuple = ()) -> list[dict]:
    """statistics.db 只读查询,返回 [dict]。文件不存在 / 异常返回 []。"""
    try:
        base = getattr(bot.log_service, '_base_dir', '') or ''
        path = os.path.join(base, 'statistics.db') if base else ''
        if not path or not os.path.isfile(path):
            return []
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2.0)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()
    except Exception as e:
        log.debug(f'userinfo._stats_rows 异常: {e}')
        return []


def _max_daily_key(raw) -> str:
    """user_stats.daily_messages JSON 的最大日期键('' 表示无 / 解析失败)。"""
    try:
        d = json.loads(raw) if isinstance(raw, str) else (raw or {})
        return max(d.keys(), default='') if isinstance(d, dict) else ''
    except Exception:
        return ''


# ──────── 活跃度合并(列表 / 单用户共用口径) ──────────────────────────────
# 最后活跃 = 三个日粒度来源取 max(均为 'YYYY-MM-DD',字典序即时间序):
#   wakeup.last_msg_date(私信) / group_members.last_active(群内) /
#   user_stats.daily_messages 最大键(统计,滞后一天)。
# 精确时间戳仅 message.db 留存期内可得,由 last_active_exact 单用户查询。

_SQL_GROUP_ACTIVITY = ('SELECT m.user_id AS uid, MAX(m.last_active) AS day '
                       'FROM group_members m JOIN groups_users g ON g.group_id = m.group_id '
                       'WHERE g.in_group = 1')


def _group_activity(bot, ids: tuple = ()) -> dict[str, str]:
    """框架库里的 user_id → 群内最大 last_active 日期,只算机器人还在的群;给了 ``ids`` 就只查这几个。"""
    try:
        sql, params = _SQL_GROUP_ACTIVITY, ()
        if ids:
            sql, params = sql + f' AND m.user_id IN ({_marks(ids)})', ids
        rows = bot.log_service.query_data(sql + ' GROUP BY m.user_id', params)
    except Exception as e:
        log.debug(f'userinfo._group_activity 查询异常: {e}')
        return {}
    return {str(r['uid']): str(r['day']) for r in rows or []
            if r.get('uid') and r.get('day')}


def list_users(limit: int | None = None, offset: int = 0) -> list[dict]:
    """用户列表:以框架 ``users`` 表为**基准集**,按最后活跃日期倒序。

    基准集与 ``count_users`` 同口径,面板分页因此永远能翻到最后一名。wakeup / 群名单 /
    统计三源仅**补充**活跃日期与消息数,不新增行 —— 群成员名单含仅入群未互动的成员,
    为其建行会让列表大于「总用户」。

    ``limit``/``offset`` 供面板分块拉取:合并与排序键跨三源,无法下推 SQL,
    **每次调用仍全量合并排序**后切片。

    ``name`` 是**真名**,不过昵称审核的遮蔽:面板只有管理员能登录,而处理违规
    昵称正需要看见原文。遮蔽只针对会流向玩家的出口(引擎 / 播报 / 排行榜)。

    返回元素:``{'openid','name','avatar','total_messages','private_messages',
    'last_active_date'}``;total/private 无统计行时为 None(前端显 —)。
    无 bot 时返回 []。
    """
    bot = _bound_bot()
    if bot is None:
        return []
    recs: dict[str, dict] = {}
    appid = _bound_appid()

    def _key(row_id) -> str:
        """框架库里的 user_id → 内部 ID;认不出的照原样列出。"""
        row_id = str(row_id or '')
        return identity.to_internal(appid, row_id) or row_id

    try:
        for r in bot.log_service.query_data('SELECT user_id, name FROM users') or []:
            uid = _key(r.get('user_id'))
            if uid and uid in recs:
                recs[uid]['name'] = recs[uid]['name'] or str(r.get('name') or '')
            elif uid:
                recs[uid] = {
                    'openid': uid, 'name': str(r.get('name') or ''),
                    'total_messages': None, 'private_messages': None,
                    'last_active_date': '',
                }
    except Exception as e:
        log.debug(f'userinfo.list_users users 查询异常: {e}')
    try:
        for r in bot.log_service.query(
                'wakeup', 'SELECT openid, last_msg_date FROM log') or []:
            rec = recs.get(_key(r.get('openid')))
            day = str(r.get('last_msg_date') or '')
            if rec is not None and day > rec['last_active_date']:
                rec['last_active_date'] = day
    except Exception as e:
        log.debug(f'userinfo.list_users wakeup 查询异常: {e}')
    for uid, day in _group_activity(bot).items():
        rec = recs.get(_key(uid))
        if rec is not None and day > rec['last_active_date']:
            rec['last_active_date'] = day
    for r in _stats_rows(bot, 'SELECT userid, total_messages, private_messages, '
                              'daily_messages FROM user_stats'):
        rec = recs.get(_key(r.get('userid')))
        if rec is None:
            continue
        rec['total_messages'] = (rec['total_messages'] or 0) + int(r.get('total_messages') or 0)
        rec['private_messages'] = (rec['private_messages'] or 0) + int(r.get('private_messages') or 0)
        day = _max_daily_key(r.get('daily_messages'))
        if day > rec['last_active_date']:
            rec['last_active_date'] = day

    out = sorted(recs.values(),
                 key=lambda r: (r['last_active_date'], r['total_messages'] or 0),
                 reverse=True)
    if offset > 0:
        out = out[offset:]
    if limit is not None:
        out = out[:limit]
    for r in out:
        native = identity.to_native(appid, r['openid']) or r['openid']
        r['avatar'] = _AVATAR_URL_TPL.format(appid=appid, openid=native, size=100) if appid else ''
    return out


def log_days() -> list:
    """框架留存着逐条日志的日期(``logging.retention_days``,默认 5 天),从今天往前。"""
    try:
        from core.base.config import cfg
        retention = int(cfg.get('settings', 'logging.retention_days', 5) or 5)
    except Exception:
        retention = 5
    today = datetime.now().date()
    return [(today - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(max(1, retention))]


def last_active_exact(openid: str) -> str:
    """留存期内的精确最后活跃时间('YYYY-MM-DD HH:MM:SS');查无返回 ''。

    从今天起倒扫 ``logging.retention_days``(默认 5)个日库,命中即停;
    单日探测走 idx_msg_user_agg(user_id,id,timestamp) 覆盖索引。
    """
    if not openid:
        return ''
    bot = _bound_bot()
    if bot is None:
        return ''
    ids = _row_ids(openid)
    for d in log_days():
        try:
            rows = bot.log_service.query(
                'message',
                f"SELECT timestamp FROM log WHERE user_id IN ({_marks(ids)}) AND "
                "direction = 'receive' ORDER BY id DESC LIMIT 1",
                ids, date=d)
        except Exception as e:
            log.debug(f'userinfo.last_active_exact 查询异常 ({d}): {e}')
            continue
        if rows:
            return str(rows[0].get('timestamp') or '')
    return ''


def get_user(openid: str) -> dict | None:
    """单用户信息(查询id 指令用)。四源均查无返回 None;绑定统一 ID 时填 OpenID 或统一 ID 都可以,只有主机器人见过的玩家也查得到昵称与头像。

    返回 ``{'openid','name','avatar','last_active_date','last_active_exact',
    'total_messages','private_messages'}``。
    结果会发到群里,``name`` 同 ``display_name``:判为违规时换成匿名。
    """
    if not openid:
        return None
    bot = _bound_bot()
    if bot is None:
        return None
    openid = identity.accept(openid)
    ids = _row_ids(openid)
    found = False
    name = ''
    try:
        rows = (bot.log_service.query_data(f'SELECT name FROM users WHERE user_id IN ({_marks(ids)})', ids)
                or _home_rows('SELECT name FROM users WHERE user_id = ?', (openid,)))
        if rows:
            found = True
            name = _first_name(rows)
    except Exception as e:
        log.debug(f'userinfo.get_user users 查询异常: {e}')
    last_day = ''
    try:
        rows = bot.log_service.query(
            'wakeup', f'SELECT last_msg_date FROM log WHERE openid IN ({_marks(ids)})', ids)
        if rows:
            found = True
            last_day = max(str(r.get('last_msg_date') or '') for r in rows)
    except Exception as e:
        log.debug(f'userinfo.get_user wakeup 查询异常: {e}')
    gday = max(_group_activity(bot, ids).values(), default='')
    if gday:
        found = True
        if gday > last_day:
            last_day = gday
    total = private = None
    srows = _stats_rows(bot, 'SELECT total_messages, private_messages, '
                             f'daily_messages FROM user_stats WHERE userid IN ({_marks(ids)})',
                        ids)
    if srows:
        found = True
        total = sum(int(r.get('total_messages') or 0) for r in srows)
        private = sum(int(r.get('private_messages') or 0) for r in srows)
        sday = max(_max_daily_key(r.get('daily_messages')) for r in srows)
        if sday > last_day:
            last_day = sday
    if not found:
        return None
    return {
        'openid': openid,
        'name': _shown(openid, name) if name else name,
        'avatar': avatar_url(openid),
        'last_active_date': last_day,
        'last_active_exact': last_active_exact(openid),
        'total_messages': total,
        'private_messages': private,
    }
