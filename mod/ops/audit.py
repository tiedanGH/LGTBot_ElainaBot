#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""破坏性 / 状态变更操作审计 —— 持久化最近一年到 ``data/audit/audit.db``(SQLite)。

谁在写:各状态变更端点的**入口层**(webui pages 的按钮端点、dispatcher 的 /重启 与 /计划重启 指令、backup 的自动备份),
每个入口一行 ``audit.record(cat, action, detail, ok, src)`` 并标注来源;共享 helper 不挂钩。
谁在读:``webui/pages/audit``(只读展示,按类别 / 来源 / 结果筛选后分批查询)。

设计:
  · 一条记录一行,按时间建索引:记一条只插一行,耗时与总条数无关;过期清理按时间删除,同样走索引。
  · record() 同步提交,返回即已持久化,os.execv 也不丢;每次操作按当前 ``AUDIT_PATH`` 现开连接,热重载与测试换路径都拿不到旧连接。
  · **record() 永不抛异常** —— 审计失败绝不影响业务动作本身。
  · 损坏容错:库文件打不开时尽力改名 ``.corrupt_<ts>`` 留证,从空续记。
  · 放 ``data/audit/`` 子目录:框架配置入口看不到;backup 的打包白名单不含此目录,恢复旧备份不会把审计历史一起回滚。
  · **不提供任何清空 API / 端点**(防自毁审计);容量靠保留期到点清理,不限条数。
  · 结果要过一阵才知道的操作(引擎编译)先记 ``pending``,结果出来后 ``finish()`` 按 id 改写同一条;分批出结果的(同一时刻的多群订阅推送)也用它逐次改写同一条。
  · 成功 / 失败之外还有两种结果(``result``):几项里有成有败记 ``PARTIAL``,做成了但带警告记 ``WARN``;``ok`` 照旧表示是否全部做成,部分成功为假、警告为真。
  · ``actor`` 记具体是谁操作的(子账号的账号名),主账号与指令、自动任务留空;子账号经子账号入口操作时入口设上 ``ACTOR``,面板来源的记录自动改记成子账号来源。
"""

from __future__ import annotations

import contextvars
import os
import sqlite3
import threading
import time
import uuid

from core.base.logger import get_logger, PLUGIN

from .. import boot

log = get_logger(PLUGIN, 'LGTBot')

# 保留期(固定常量)。不限条数,到点清理
RETENTION_DAYS = 365
RETENTION_S = RETENTION_DAYS * 86400

# 说明的长度上限,容得下同一时刻多群订阅推送合记的群列表
DETAIL_MAX = 2000

# 面板每次加载的条数
PAGE_SIZE = 50

AUDIT_DIR = os.path.join(boot.DATA_DIR, 'audit')
AUDIT_PATH = os.path.join(AUDIT_DIR, 'audit.db')

# 触发来源 —— 双入口操作(重启 / 计划重启)靠它区分从哪里发起
SRC_PANEL = '面板'
SRC_CMD = '指令'
SRC_AUTO = '自动'
SRC_API = 'API'      # 编译 API 等对其他插件开放的 HTTP 接口触发
SRC_SUB = '子账号'   # 子账号在面板上的操作,actor 写是哪个账号
# 面板筛选里来源的顺序,子账号排在这些后面
SOURCES = (SRC_PANEL, SRC_CMD, SRC_API, SRC_AUTO)

# 成功 / 失败之外的两种结果,存在记录的 result 字段;没有这个字段的记录按 ok 显示
PARTIAL = 'partial'   # 几项里有成有败
WARN = 'warn'         # 成功了,但带警告

# 面板按结果筛选的键 → SQL 条件;与面板的显示一致:等待优先,其次部分、警告,剩下的按 ok 分成功失败
RESULT_FILTERS = {
    'ok': "(pending = 0 AND result = '' AND ok = 1)",
    'err': "(pending = 0 AND result = '' AND ok = 0)",
    'partial': f"(pending = 0 AND result = '{PARTIAL}')",
    'warn': f"(pending = 0 AND result = '{WARN}')",
    'pending': '(pending = 1)',
}

# cat 短码 → (图标 id, 中文标签)。后端只存短码,webui/pages/audit 把此映射随 payload 下发,前端据此渲染类别徽标与筛选按钮。
CATEGORIES = {
    'build':   ('#i-build', '引擎编译'),
    'restart': ('#i-restart', '引擎重启'),
    'config':  ('#i-config', '配置变更'),
    'update':  ('#i-upgrade', '更新维护'),
    'cache':   ('#i-broom', '缓存清理'),
    'title':   ('#i-title', '头衔系统'),
    'points':  ('#i-medal', '胜点商店'),
    'schedule': ('#i-clock', '定时任务'),
    'backup':  ('#i-backup', '数据备份'),
    'message': ('#i-logs', '消息 API'),
    'match':   ('#i-gamepad', '对局干预'),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    ts INTEGER NOT NULL,
    cat TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 1,
    src TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '',
    pending INTEGER NOT NULL DEFAULT 0,
    actor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit (ts);
"""
_COLUMNS = 'id, ts, cat, action, detail, ok, src, result, pending, actor'

# 当前请求的子账号名,由子账号入口设置;不设时为空
ACTOR: contextvars.ContextVar = contextvars.ContextVar('lgtbot_audit_actor', default='')

# 同一进程内串行写;跨热重载的新旧模块各有一把锁,靠 SQLite 自己的文件锁与 busy 超时
_lock = threading.Lock()


def fmt_mb(n: int) -> str:
    """审计文案里的文件大小:MB 保留 2 位小数(同崩溃转储面板)。"""
    return f'{n / 1048576:.2f} MB'


def _open(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=10)
    try:
        con.executescript(_SCHEMA)
    except Exception:
        con.close()
        raise
    return con


def _connect() -> sqlite3.Connection:
    """按当前 ``AUDIT_PATH`` 打开库并确保表在;库文件损坏时改名留证、从空续记。必须在持有 _lock 时调用。"""
    os.makedirs(os.path.dirname(AUDIT_PATH) or '.', exist_ok=True)
    try:
        return _open(AUDIT_PATH)
    except sqlite3.DatabaseError as e:
        log.warning(f'[audit] audit.db 打不开,按损坏处理: {e}')
    try:
        os.replace(AUDIT_PATH, f'{AUDIT_PATH}.corrupt_{int(time.time())}')
    except OSError:
        pass
    return _open(AUDIT_PATH)


def _row(r: tuple) -> dict:
    """数据库的一行 → 记录 dict;``pending`` / ``result`` / ``actor`` 只在有值时出现,形状同改用 SQLite 之前。"""
    e = {'id': r[0], 'ts': r[1], 'cat': r[2], 'action': r[3], 'detail': r[4], 'ok': bool(r[5]), 'src': r[6]}
    if r[8]:
        e['pending'] = True
    if r[7]:
        e['result'] = r[7]
    if r[9]:
        e['actor'] = r[9]
    return e


def record(cat: str, action: str, detail: str = '',
           ok: bool = True, src: str = SRC_PANEL, pending: bool = False, result: str = '', actor: str = '') -> str:
    """追加一条审计记录并同步提交,返回记录 id(失败返回 ``''``),顺手删掉超出保留期的记录。

    永不抛异常 —— 任何失败仅 log.warning,业务动作不受影响。返回即已持久化(重启入口靠这一点保证 os.execv 前落盘)。
    ``action`` 只写固定的短文案,编译目标这类长度不定的内容写进 ``detail``:面板的动作列随最长的动作撑开。
    ``pending`` 的记录面板显示「等待」,之后用 ``finish(id, …)`` 写入结果;``result`` 取 ``PARTIAL`` / ``WARN``,别的值不记;``actor`` 是子账号的账号名。
    """
    try:
        if not actor and src == SRC_PANEL and ACTOR.get():
            src, actor = SRC_SUB, ACTOR.get()
        now = int(time.time())
        rid = uuid.uuid4().hex
        row = (rid, now, str(cat), str(action), str(detail)[:DETAIL_MAX], int(bool(ok)), str(src),
               result if result in (PARTIAL, WARN) else '', int(bool(pending)), str(actor or ''))
        with _lock:
            con = _connect()
            try:
                with con:
                    con.execute(f'INSERT INTO audit ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', row)
                    con.execute('DELETE FROM audit WHERE ts < ?', (now - RETENTION_S,))
            finally:
                con.close()
        return rid
    except Exception as e:
        log.warning(f'[audit] 记录失败: {e}')
        return ''


def finish(entry_id: str, ok: bool, detail: str, result: str = '') -> bool:
    """按 id 改写 ``record()`` 那条记录的结果与说明(时间仍是发起时刻),``pending`` 的随之落定,``result`` 同 ``record``。

    id 为空 / 记录已过保留期 → False,不新增记录。永不抛异常。
    """
    if not entry_id:
        return False
    try:
        with _lock:
            con = _connect()
            try:
                with con:
                    cur = con.execute('UPDATE audit SET ok = ?, detail = ?, pending = 0, result = ? WHERE id = ?',
                                      (int(bool(ok)), str(detail)[:DETAIL_MAX], result if result in (PARTIAL, WARN) else '', entry_id))
                return cur.rowcount > 0
            finally:
                con.close()
    except Exception as e:
        log.warning(f'[audit] 写入结果失败: {e}')
        return False


def outcome(done: int, failed: int) -> dict:
    """几项操作的结果,当 ``record`` / ``finish`` 的关键字参数:没有失败记成功,全部失败记失败,有成有败记部分成功。"""
    return {'ok': not failed, 'result': PARTIAL if done and failed else ''}


def _in(col: str, values) -> tuple:
    values = [str(v) for v in values if v]
    return (f'{col} IN ({", ".join("?" * len(values))})', values) if values else ('', [])


def _where(cats=(), srcs=(), results=(), actors=()) -> tuple:
    """筛选条件 → (WHERE 子句, 参数);同一排之内取并集(来源与操作者同属来源一排),不同排之间取交集,空的不限。"""
    parts, args = [], []
    cond, values = _in('cat', cats)
    if cond:
        parts.append(cond)
        args += values
    who = [(c, v) for c, v in (_in('src', srcs), _in('actor', actors)) if c]
    if who:
        parts.append('(' + ' OR '.join(c for c, _ in who) + ')')
        args += [x for _, v in who for x in v]
    conds = [RESULT_FILTERS[r] for r in results if r in RESULT_FILTERS]
    if conds:
        parts.append('(' + ' OR '.join(conds) + ')')
    return (' WHERE ' + ' AND '.join(parts)) if parts else '', args


def query(cats=(), srcs=(), results=(), actors=(), offset: int = 0, limit: int = PAGE_SIZE) -> tuple[list, int]:
    """按类别 / 来源 / 结果 / 操作者筛选,新 → 旧取 ``offset`` 起的 ``limit`` 条,返回 ``(记录, 筛选后的总条数)``。异常时返回 ``([], 0)``。"""
    try:
        where, args = _where(cats, srcs, results, actors)
        with _lock:
            con = _connect()
            try:
                total = con.execute(f'SELECT COUNT(*) FROM audit{where}', args).fetchone()[0]
                rows = con.execute(f'SELECT {_COLUMNS} FROM audit{where} ORDER BY ts DESC, seq DESC LIMIT ? OFFSET ?',
                                   args + [max(1, int(limit)), max(0, int(offset))]).fetchall()
            finally:
                con.close()
        return [_row(r) for r in rows], total
    except Exception as e:
        log.warning(f'[audit] 查询失败: {e}')
        return [], 0


def get_entries() -> list:
    """全部审计记录,新 → 旧。异常时返回 []。"""
    try:
        with _lock:
            con = _connect()
            try:
                rows = con.execute(f'SELECT {_COLUMNS} FROM audit ORDER BY ts DESC, seq DESC').fetchall()
            finally:
                con.close()
        return [_row(r) for r in rows]
    except Exception as e:
        log.warning(f'[audit] 读取失败: {e}')
        return []


def list_actors() -> list:
    """出现过的操作者(子账号名),按名称排序,面板拿它列来源筛选。异常时返回 []。"""
    try:
        with _lock:
            con = _connect()
            try:
                return [r[0] for r in con.execute("SELECT DISTINCT actor FROM audit WHERE actor != '' ORDER BY actor")]
            finally:
                con.close()
    except Exception as e:
        log.warning(f'[audit] 读取操作者失败: {e}')
        return []


def file_status() -> dict:
    """审计库概况 {count, oldest_ts, size_bytes},供状态卡展示。异常返零值。"""
    try:
        with _lock:
            con = _connect()
            try:
                count, oldest = con.execute('SELECT COUNT(*), MIN(ts) FROM audit').fetchone()
            finally:
                con.close()
            size = os.path.getsize(AUDIT_PATH) if os.path.isfile(AUDIT_PATH) else 0
        return {'count': count, 'oldest_ts': oldest, 'size_bytes': size}
    except Exception as e:
        log.warning(f'[audit] 状态读取失败: {e}')
        return {'count': 0, 'oldest_ts': None, 'size_bytes': 0}
