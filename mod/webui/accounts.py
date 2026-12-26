#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""面板子账号与公开页面 —— 账号、登录会话与管理日志,子账号入口 ``/api/ext/lgtbot/sub/*``,以及游客免登录的公开页面入口 ``/api/ext/lgtbot/public/*``。

数据在 ``data/accounts/``:
  · ``accounts.json`` 子账号 ``{账号: {pw, pages, restart, created, seen, seen_ip}}``,``pw`` 是加盐的 PBKDF2 摘要,``seen`` / ``seen_ip`` 上次在线(打开或刷新面板、登录)的时刻与 IP
  · ``sessions.json`` 登录会话 ``{令牌摘要: {name, created, expires, ip, tag}}``;只存令牌的 SHA-256,``tag`` 取自密码摘要,密码一改旧会话就失效
  · ``public.json`` 公开页面开关 ``{enabled}``
  · ``logs.db`` 管理日志(SQLite,保留一年):子账号自己的登录、退出、改密码记在它名下,主管理员的操作(含开关公开页面)记在「主管理员」名下并写明对象

主管理员在主框架面板里管理子账号(走框架会话鉴权的路由);子账号凭账号密码登录,会话 7 天内有访问就续期、登录满 30 天必须重新登录,同一 IP 一天内输错 5 次封 12 小时。
子账号的请求一律走 ``/sub/`` 入口:按 ``webui.main`` 交来的路由 / 隐藏动作 → 标签对照逐个核对权限,对照里没有的一律拒绝;转发给原来的 handler 时设上 ``audit.ACTOR``,面板操作记成子账号来源。
公开页面只开放 ``PUBLIC_PAGES`` 里的标签,只认页面与这些标签的隐藏动作;同一 IP 一分钟最多 20 次请求,页面与动作结果缓存一分钟,访客再多也只取一次数据。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from urllib.parse import unquote, urlsplit

from aiohttp import web

from core.base.logger import get_logger, PLUGIN
from core.plugin import web_pages

from .. import boot
from ..ops import audit
from ..users.titles import _JsonFile

log = get_logger(PLUGIN, 'LGTBot')

ADMIN = '主管理员'
# 新建时默认勾上的三个只读页面
DEFAULT_PAGES = ('metrics', 'audit', 'users')
# 只读页面,面板里标蓝;消息日志含聊天内容,不默认勾上
READONLY_PAGES = DEFAULT_PAGES + ('logs',)
# 能更新桥接层代码、换绑机器人、改插件与引擎配置(含管理员名单)的标签,面板里标红
CRITICAL_PAGES = ('dashboard', 'config')
# 能改动服务器上的程序或数据、能放行违规昵称的标签,面板里标黄
RISKY_PAGES = ('prebuilt', 'build', 'backup', 'review')
ACCOUNTS_MAX = 50
# 会话:7 天没有访问就失效,有访问就续期;登录满 30 天无论如何失效
IDLE_DAYS, MAX_DAYS = 7, 30
# 续期最多每小时写一次盘
_TOUCH_S = 3600
# 上次在线:同一 IP 一分钟内重复打开面板不重写
_SEEN_GAP_S = 60
MAX_SESSIONS = 10
RETENTION_DAYS = 365
PAGE_SIZE = 50
# 登录失败:同一 IP 一天内输错 5 次封 12 小时
FAIL_WINDOW, MAX_FAILS, BAN_S = 86400, 5, 43200
# 公开页面能开放的标签
PUBLIC_PAGES = ('metrics',)
# 公开页面:同一 IP 一分钟最多 20 次请求,页面与动作结果缓存一分钟
PUBLIC_WINDOW, PUBLIC_MAX, PUBLIC_CACHE_S = 60, 20, 60
PW_MIN, PW_MAX = 8, 64
NAME_RE = re.compile(r'^[A-Za-z0-9_\-\u4e00-\u9fff]{2,16}$')
KINDS = {'login': '登录成功', 'login_fail': '登录失败', 'logout': '退出登录', 'password': '修改密码',
         'create': '创建账号', 'update': '修改权限', 'reset': '重置密码', 'delete': '删除账号', 'public': '公开页面'}
_ITERATIONS = 200_000
# 账号不存在时也算一遍摘要,响应时间不暴露账号是否存在
_DUMMY = f'pbkdf2_sha256${_ITERATIONS}${"0" * 32}${"0" * 64}'

SUB_PREFIX = '/api/ext/lgtbot/sub/'
PUBLIC_PREFIX = '/api/ext/lgtbot/public/'
_ROUTE_PREFIX = '/api/ext/lgtbot/'
# 同一主机上多个实例各用各的 Cookie
COOKIE = 'lgtbot_sub_' + hashlib.sha256(boot.DATA_DIR.encode('utf-8')).hexdigest()[:8]

_DIR = os.path.join(boot.DATA_DIR, 'accounts')
_accounts = _JsonFile(os.path.join(_DIR, 'accounts.json'), dict)
_sessions = _JsonFile(os.path.join(_DIR, 'sessions.json'), dict)
_LOG_PATH = os.path.join(_DIR, 'logs.db')
_public = _JsonFile(os.path.join(_DIR, 'public.json'), dict)
_lock = threading.Lock()
# 登录失败记录 {IP: {times, until}} 与公开页面的请求记录 {IP: [时刻]}:挂在持久容器上,热重载后封禁与限流照样有效
_FAILS = boot._get_persistent()['account_login_fails']
_PUBLIC_HITS = boot._get_persistent()['public_hits']
# 公开页面的页面与动作结果 {key: (过期时刻, 文本)};请求记录上次清理的时刻
_public_cache: dict = {}
_public_swept = 0.0

# webui.main 注册时交来:渲染面板、登录页、公开页面与提示页,路由 / 隐藏动作 → 标签,隐藏动作的 provider(公开页面另有一份公开版),全部标签 (id, 名称)
_wiring = {'render': None, 'login': None, 'public': None, 'notice': None, 'route_tabs': {}, 'action_tabs': {}, 'actions': {}, 'public_actions': {}, 'tabs': ()}


def setup(**kw) -> None:
    _wiring.update(kw)


# ──────── 密码与会话凭据 ──────────────────────────────────────────────────

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), salt, _ITERATIONS)
    return f'pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}'


def check_password(pw: str, stored: str) -> bool:
    try:
        _algo, rounds, salt, digest = stored.split('$')
        got = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), bytes.fromhex(salt), int(rounds))
    except (ValueError, TypeError, AttributeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def _tag(stored: str) -> str:
    return hashlib.sha256(stored.encode('utf-8')).hexdigest()[:16]


def _key(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _now() -> float:
    return time.time()


def _clean_pages(pages) -> list | None:
    """可访问的标签按标签栏顺序规整;格式不对或一个都没选返回 None。"""
    if not isinstance(pages, (list, tuple)) or not all(isinstance(p, str) for p in pages):
        return None
    out = [t for t, _label in _wiring['tabs'] if t in pages]
    return out or None


def _perm(pages, restart) -> list:
    """权限列表:可访问的标签,有重启权限时末尾加 ``restart``。"""
    return list(pages) + (['restart'] if restart else [])


def _perm_text(perm) -> str:
    """权限的中文名;认不出的(已不存在的标签或权限)不列。"""
    names = dict(_wiring['tabs'], restart='重启')
    return '、'.join(names[p] for p in perm if p in names)


# ──────── 管理日志(SQLite) ────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS logs (
    seq     INTEGER PRIMARY KEY,
    ts      INTEGER NOT NULL,
    account TEXT NOT NULL,
    target  TEXT NOT NULL,
    kind    TEXT NOT NULL,
    ip      TEXT NOT NULL DEFAULT '',
    detail  TEXT NOT NULL DEFAULT '',
    perm    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS logs_ts ON logs (ts);
CREATE INDEX IF NOT EXISTS logs_account ON logs (account);
CREATE INDEX IF NOT EXISTS logs_target ON logs (target);
"""
_COLUMNS = 'seq, ts, account, target, kind, ip, detail, perm'


def _open(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=10)
    try:
        con.executescript(_SCHEMA)
    except Exception:
        con.close()
        raise
    return con


def _db() -> sqlite3.Connection:
    """按当前 ``_LOG_PATH`` 打开日志库并确保表在;库文件损坏时改名留证、从空续记。"""
    os.makedirs(os.path.dirname(_LOG_PATH) or '.', exist_ok=True)
    try:
        return _open(_LOG_PATH)
    except sqlite3.DatabaseError as e:
        log.warning(f'[accounts] logs.db 打不开,按损坏处理: {e}')
    try:
        os.replace(_LOG_PATH, f'{_LOG_PATH}.corrupt_{int(time.time())}')
    except OSError:
        pass
    return _open(_LOG_PATH)


def _log(account: str, kind: str, ip: str = '', detail: str = '', target: str = '', perm=()) -> None:
    """记一条管理日志,顺手删掉超出保留期的;写不进去只记警告,不影响登录与账号操作。"""
    now = int(_now())
    try:
        con = _db()
        try:
            with con:
                con.execute('INSERT INTO logs (ts, account, target, kind, ip, detail, perm) VALUES (?, ?, ?, ?, ?, ?, ?)',
                            (now, account, target or account, kind, ip or '', detail, ','.join(perm)))
                con.execute('DELETE FROM logs WHERE ts < ?', (now - RETENTION_DAYS * 86400,))
        finally:
            con.close()
    except Exception as e:
        log.warning(f'[accounts] 管理日志写入失败: {e}')


def _query(where: str, args: list, offset: int, limit: int) -> tuple[list, int]:
    con = _db()
    try:
        total = con.execute(f'SELECT COUNT(*) FROM logs{where}', args).fetchone()[0]
        rows = con.execute(f'SELECT {_COLUMNS} FROM logs{where} ORDER BY seq DESC LIMIT ? OFFSET ?', args + [limit, offset]).fetchall()
    finally:
        con.close()
    return [{'seq': r[0], 'ts': r[1], 'account': r[2], 'target': r[3], 'kind': r[4], 'kind_label': KINDS.get(r[4], r[4]), 'ip': r[5], 'detail': r[6], 'perm': r[7]}
            for r in rows], total


def logs(account: str = '', kind: str = '', q: str = '', offset: int = 0, limit: int = PAGE_SIZE) -> tuple[list, int]:
    """管理日志的一页(新 → 旧)与总条数:``account`` 只看与这个账号相关的(它自己的与主管理员对它的操作),``kind`` 按类型,``q`` 在账号、IP、说明与类型名里搜索。"""
    where, args = [], []
    if account:
        where.append('(account = ? OR target = ?)')
        args += [account, account]
    if kind:
        where.append('kind = ?')
        args.append(kind)
    if q:
        like = '%' + q.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
        conds = [f"{col} LIKE ? ESCAPE '!'" for col in ('account', 'target', 'ip', 'detail')]
        args += [like] * len(conds)
        kinds = [k for k, label in KINDS.items() if q.lower() in label]
        if kinds:
            conds.append(f'kind IN ({", ".join("?" * len(kinds))})')
            args += kinds
        where.append('(' + ' OR '.join(conds) + ')')
    return _query(' WHERE ' + ' AND '.join(where) if where else '', args, offset, limit)


def own_logs(name: str, since: int = 0, offset: int = 0, limit: int = PAGE_SIZE) -> tuple[list, int]:
    """子账号自己能看的日志:自己的登录、退出、改密码与主管理员对它的操作,只取 ``since``(账号创建时刻)之后的;都不带 IP,只有创建与权限变更带说明(当时持有的权限列表)。"""
    rows, total = _query(' WHERE (account = ? OR target = ?) AND ts >= ?', [name, name, since], offset, limit)
    for r in rows:
        r['ip'] = ''
        r['detail'] = _perm_text(r['perm'].split(',')) if r['kind'] in ('create', 'update') and r['perm'] else ''
    return rows, total


def log_accounts() -> list:
    """管理日志的账号筛选项:主管理员、现有子账号(按创建先后),再是日志里还留着的已删账号。"""
    names = [ADMIN] + [a['name'] for a in list_accounts()]
    con = _db()
    try:
        seen = {n for (n,) in con.execute('SELECT account FROM logs UNION SELECT target FROM logs')}
    finally:
        con.close()
    return names + sorted(seen - set(names))


# ──────── 账号管理(主管理员) ──────────────────────────────────────────────

def _last_logins() -> dict:
    con = _db()
    try:
        rows = con.execute("SELECT account, ts, ip FROM logs WHERE seq IN (SELECT MAX(seq) FROM logs WHERE kind = 'login' GROUP BY account)").fetchall()
    finally:
        con.close()
    return {name: {'ts': ts, 'ip': ip} for name, ts, ip in rows}


def mark_seen(name: str, ip: str = '') -> None:
    """记下子账号上次在线的时刻与 IP:密码登录,或带着有效会话打开 / 刷新面板(自动登录);管理日志只记前者。"""
    now = int(_now())
    with _lock:
        accs = _accounts.load()
        a = accs.get(name)
        if not a or (now - a.get('seen', 0) < _SEEN_GAP_S and a.get('seen_ip') == ip):
            return
        accs = copy.deepcopy(accs)
        accs[name].update(seen=now, seen_ip=ip)
        _accounts.save(accs)


def list_accounts() -> list:
    """全部子账号(按创建先后),带上次在线与在线会话数,不带密码摘要。"""
    now, last = _now(), _last_logins()
    with _lock:
        accs, sess = _accounts.load(), _sessions.load()
        out = []
        for name, a in sorted(accs.items(), key=lambda kv: kv[1].get('created', 0)):
            tag = _tag(a.get('pw', ''))
            online = sum(1 for s in sess.values() if s.get('name') == name and s.get('expires', 0) > now and s.get('tag') == tag)
            # 还没记过上次在线的账号取最近一次登录;同名账号删掉重建后,旧账号的登录不算
            seen = {'ts': a['seen'], 'ip': a.get('seen_ip', '')} if a.get('seen') else (
                last.get(name) if last.get(name, {}).get('ts', 0) >= a.get('created', 0) else None)
            out.append({'name': name, 'pages': list(a.get('pages', [])), 'restart': bool(a.get('restart')), 'created': a.get('created', 0),
                        'last_seen': seen, 'online': online})
    return out


def create(name, pages=None, restart: bool = False, ip: str = '') -> tuple[str, str]:
    """新建子账号,密码随机生成;返回 ``(密码, '')``,不合法时 ``('', 原因)``。``pages`` 不给时用默认的三个只读页面。"""
    name = name.strip() if isinstance(name, str) else ''
    if not NAME_RE.match(name) or name == ADMIN:
        return '', '账号应为 2–16 位字母、数字、下划线、连字符或汉字'
    pages = _clean_pages(DEFAULT_PAGES if pages is None else pages)
    if not pages:
        return '', '请至少选择一个可访问的页面'
    password = secrets.token_urlsafe(9)
    pw = hash_password(password)
    with _lock:
        accs = dict(_accounts.load())
        if name in accs:
            return '', '账号已存在'
        if len(accs) >= ACCOUNTS_MAX:
            return '', f'子账号最多 {ACCOUNTS_MAX} 个'
        accs[name] = {'pw': pw, 'pages': pages, 'restart': bool(restart), 'created': int(_now())}
        _accounts.save(accs)
    perm = _perm(pages, restart)
    _log(ADMIN, 'create', ip, _perm_text(perm), name, perm)
    return password, ''


def update(name: str, pages, restart: bool, ip: str = '') -> str:
    """修改可访问的页面与重启权限,立即生效;没有变化时不记日志。返回不合法的原因或 ``''``。"""
    pages = _clean_pages(pages)
    if not pages:
        return '请至少选择一个可访问的页面'
    with _lock:
        accs = copy.deepcopy(_accounts.load())
        a = accs.get(name)
        if not a:
            return '账号不存在'
        old, new = _perm(a.get('pages', []), a.get('restart')), _perm(pages, restart)
        if old == new:
            return ''
        a['pages'], a['restart'] = pages, bool(restart)
        _accounts.save(accs)
    _log(ADMIN, 'update', ip, _perm_text(new), name, new)
    return ''


def _drop_sessions_unlocked(name: str, keep: str = '', tag: str = '') -> None:
    """作废 ``name`` 的会话;``keep`` 那一个保留并换成新密码的 ``tag``。"""
    sess = dict(_sessions.load())
    for k, s in list(sess.items()):
        if s.get('name') == name:
            if keep and k == _key(keep):
                sess[k] = dict(s, tag=tag)
            else:
                del sess[k]
    _sessions.save(sess)


def reset(name: str, password: str = '', ip: str = '') -> tuple[str, str]:
    """改成主管理员填的密码,不填则随机生成;该账号已登录的会话全部作废。返回 ``(新密码, '')`` 或 ``('', 原因)``。"""
    if password and not PW_MIN <= len(password) <= PW_MAX:
        return '', f'密码长度应为 {PW_MIN}–{PW_MAX} 位'
    detail = '指定新密码' if password else '随机生成新密码'
    password = password or secrets.token_urlsafe(9)
    pw = hash_password(password)
    with _lock:
        accs = copy.deepcopy(_accounts.load())
        if name not in accs:
            return '', '账号不存在'
        accs[name]['pw'] = pw
        _accounts.save(accs)
        _drop_sessions_unlocked(name)
    _log(ADMIN, 'reset', ip, detail, name)
    return password, ''


def delete(name: str, ip: str = '') -> str:
    """删除子账号,会话作废,它自己的日志随之删掉(主管理员那边留着删除记录)。"""
    with _lock:
        accs = dict(_accounts.load())
        if name not in accs:
            return '账号不存在'
        del accs[name]
        _accounts.save(accs)
        _drop_sessions_unlocked(name)
    try:
        con = _db()
        try:
            with con:
                con.execute('DELETE FROM logs WHERE account = ?', (name,))
        finally:
            con.close()
    except Exception as e:
        log.warning(f'[accounts] 删除账号日志失败: {e}')
    _log(ADMIN, 'delete', ip, '', name)
    return ''


# ──────── 登录、会话与改密码(子账号) ──────────────────────────────────────

def login(name, password, ip: str) -> tuple[str, str]:
    """账号密码登录,返回 ``(会话令牌, '')``;失败返回 ``('', 'wrong' / 'banned')``。同一 IP 一天内输错 5 次封 12 小时,登录成功清零。"""
    now = _now()
    fails = _FAILS
    for k in [k for k, r in fails.items() if r.get('until', 0) <= now and all(now - t >= FAIL_WINDOW for t in r.get('times', []))]:
        del fails[k]
    rec = fails.get(ip) or {}
    if rec.get('until', 0) > now:
        return '', 'banned'
    name = name.strip() if isinstance(name, str) else ''
    with _lock:
        a = _accounts.load().get(name)
        stored = a.get('pw', '') if a else _DUMMY
    if not check_password(password if isinstance(password, str) else '', stored) or not a:
        times = [t for t in rec.get('times', []) if now - t < FAIL_WINDOW] + [now]
        fails[ip] = {'times': times, 'until': now + BAN_S if len(times) >= MAX_FAILS else 0}
        if a:
            _log(name, 'login_fail', ip, '密码错误')
        return '', 'wrong'
    fails.pop(ip, None)
    token = secrets.token_urlsafe(32)
    with _lock:
        sess = {k: s for k, s in _sessions.load().items() if s.get('expires', 0) > now}
        mine = sorted((k for k, s in sess.items() if s.get('name') == name), key=lambda k: sess[k].get('created', 0))
        for k in mine[:max(0, len(mine) - MAX_SESSIONS + 1)]:
            del sess[k]
        sess[_key(token)] = {'name': name, 'created': int(now), 'expires': int(now) + IDLE_DAYS * 86400, 'ip': ip, 'tag': _tag(stored)}
        _sessions.save(sess)
    _log(name, 'login', ip)
    mark_seen(name, ip)
    return token, ''


def session(token: str) -> dict | None:
    """会话令牌对应的子账号 ``{name, pages, restart, created}``;过期、账号已删或密码已改时返回 None。有效时顺延 7 天,最晚到登录满 30 天。"""
    if not token:
        return None
    key, now = _key(token), _now()
    with _lock:
        sess = _sessions.load()
        s = sess.get(key)
        a = _accounts.load().get(s.get('name')) if s else None
        if not s or not a or s.get('expires', 0) <= now or s.get('tag') != _tag(a.get('pw', '')):
            return None
        deadline = int(min(now + IDLE_DAYS * 86400, s.get('created', 0) + MAX_DAYS * 86400))
        if deadline - s.get('expires', 0) >= _TOUCH_S:
            _sessions.save(dict(sess, **{key: dict(s, expires=deadline)}))
    return {'name': s['name'], 'pages': list(a.get('pages', [])), 'restart': bool(a.get('restart')), 'created': a.get('created', 0)}


def logout(token: str, ip: str = '') -> None:
    with _lock:
        sess = dict(_sessions.load())
        s = sess.pop(_key(token), None)
        if s is None:
            return
        _sessions.save(sess)
    _log(s['name'], 'logout', ip)


def change_password(name: str, old, new, ip: str = '', keep: str = '') -> str:
    """子账号改自己的密码:要核对当前密码;改完当前会话继续有效,其余会话作废。返回不合法的原因或 ``''``。"""
    with _lock:
        a = _accounts.load().get(name)
        stored = a.get('pw', '') if a else ''
    if not isinstance(new, str) or not PW_MIN <= len(new) <= PW_MAX:
        return f'新密码长度应为 {PW_MIN}–{PW_MAX} 位'
    if not a or not check_password(old if isinstance(old, str) else '', stored):
        return '当前密码不正确'
    pw = hash_password(new)
    with _lock:
        accs = copy.deepcopy(_accounts.load())
        if accs.get(name, {}).get('pw') != stored:
            return '密码已被修改，请重新登录'
        accs[name]['pw'] = pw
        _accounts.save(accs)
        _drop_sessions_unlocked(name, keep, _tag(pw))
    _log(name, 'password', ip)
    return ''


# ──────── 公开页面(游客免登录) ────────────────────────────────────────────

def public_enabled() -> bool:
    return bool(_public.load().get('enabled'))


def set_public(enabled: bool, ip: str = '') -> None:
    """开关公开页面;有变化时清掉缓存并记一条管理日志。"""
    enabled = bool(enabled)
    with _lock:
        if public_enabled() == enabled:
            return
        _public.save({'enabled': enabled})
    _public_cache.clear()
    _log(ADMIN, 'public', ip, '开启' if enabled else '关闭')


def _public_allowed(ip: str) -> bool:
    """同一 IP 一分钟最多 20 次请求;请求记录每分钟清理一次。"""
    global _public_swept
    now = _now()
    if now - _public_swept >= PUBLIC_WINDOW:
        _public_swept = now
        for k in [k for k, ts in _PUBLIC_HITS.items() if not ts or now - ts[-1] >= PUBLIC_WINDOW]:
            del _PUBLIC_HITS[k]
    times = [t for t in _PUBLIC_HITS.get(ip, ()) if now - t < PUBLIC_WINDOW]
    ok = len(times) < PUBLIC_MAX
    _PUBLIC_HITS[ip] = times + [now] if ok else times
    return ok


def _public_cached(key: str, fn) -> str:
    """页面与动作结果按 ``key`` 缓存一分钟。"""
    now = _now()
    hit = _public_cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    text = fn()
    _public_cache[key] = (now + PUBLIC_CACHE_S, text)
    return text


# ──────── HTTP:主管理员的管理接口(框架会话鉴权) ──────────────────────────

def _ip(request) -> str:
    """来访 IP:框架配置开了 ``web.trust_forwarded_headers``(反向代理)时取转发头,否则取直连地址;规则与框架登录一致。"""
    try:
        from web import auth as fw_auth
        return fw_auth.get_real_ip(request)
    except Exception:
        return request.remote or ''


def _page(request) -> int:
    try:
        return max(1, int(request.query.get('page', 1)))
    except (TypeError, ValueError):
        return 1


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


async def _json_body(request) -> dict:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


def _admin_payload() -> dict:
    return {'success': True, 'accounts': list_accounts(), 'tabs': [list(t) for t in _wiring['tabs']], 'default_pages': list(DEFAULT_PAGES),
            'critical': list(CRITICAL_PAGES), 'risky': list(RISKY_PAGES), 'readonly': list(READONLY_PAGES), 'pw_min': PW_MIN}


async def admin_list_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/accounts`` —— 子账号列表与可选的标签。"""
    return web.json_response(await asyncio.to_thread(_admin_payload))


async def admin_post_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/accounts`` body ``{op, name, pages?, restart?, password?}``,``op`` 为 create / update / reset / delete;新建与重置的回包带一次性明文密码。"""
    body = await _json_body(request)
    op, name, ip = body.get('op'), body.get('name'), _ip(request)
    if not isinstance(name, str) or not name:
        return _fail('请填写账号')
    password, err = '', ''
    if op == 'create':
        password, err = await asyncio.to_thread(create, name, body.get('pages'), bool(body.get('restart')), ip)
    elif op == 'update':
        err = await asyncio.to_thread(update, name, body.get('pages'), bool(body.get('restart')), ip)
    elif op == 'reset':
        given = body.get('password')
        password, err = await asyncio.to_thread(reset, name, given.strip() if isinstance(given, str) else '', ip)
    elif op == 'delete':
        err = await asyncio.to_thread(delete, name, ip)
    else:
        return _fail('未知操作')
    if err:
        return _fail(err)
    return web.json_response(dict(await asyncio.to_thread(_admin_payload), password=password))


async def admin_logs_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/accounts/logs?account=&kind=&q=&page=`` —— 全部账号的管理日志,可筛选、搜索与翻页。"""
    q, page = request.query, _page(request)

    def run():
        rows, total = logs(q.get('account', ''), q.get('kind', ''), q.get('q', '').strip()[:50], (page - 1) * PAGE_SIZE)
        return {'success': True, 'logs': rows, 'total': total, 'page': page, 'page_size': PAGE_SIZE, 'accounts': log_accounts(), 'kinds': KINDS,
                'retention_days': RETENTION_DAYS}
    return web.json_response(await asyncio.to_thread(run))


def _public_payload() -> dict:
    return {'success': True, 'enabled': public_enabled(), 'path': PUBLIC_PREFIX + 'panel', 'pages': list(PUBLIC_PAGES), 'tabs': [list(t) for t in _wiring['tabs']],
            'limit': PUBLIC_MAX, 'cache': PUBLIC_CACHE_S}


async def admin_public_handler(request) -> 'web.Response':
    """``GET / POST /api/ext/lgtbot/accounts/public`` —— 公开页面的开关、链接与访问限制;POST body ``{enabled}`` 开关。"""
    if request.method == 'POST':
        enabled = (await _json_body(request)).get('enabled')
        if not isinstance(enabled, bool):
            return _fail('请求格式错误')
        await asyncio.to_thread(set_public, enabled, _ip(request))
    return web.json_response(await asyncio.to_thread(_public_payload))


# ──────── HTTP:子账号入口 /api/ext/lgtbot/sub/* ───────────────────────────

def _same_origin(request) -> bool:
    origin = request.headers.get('Origin')
    return not origin or hmac.compare_digest(urlsplit(origin).netloc.lower(), request.host.lower())


def _set_cookie(resp: 'web.StreamResponse', request, token: str) -> None:
    secure = request.secure or request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip() == 'https'
    # 浏览器留满 30 天,7 天无访问的失效由服务端判
    resp.set_cookie(COOKIE, token, httponly=True, secure=secure, samesite='Strict', max_age=MAX_DAYS * 86400, path=SUB_PREFIX)


def _allowed(acc: dict, tab: str) -> bool:
    return acc['restart'] if tab == 'restart' else tab in acc['pages']


@contextmanager
def _acting(name: str):
    """转发期间设上操作者,面板来源的审计记成这个子账号。"""
    token = audit.ACTOR.set(name)
    try:
        yield
    finally:
        audit.ACTOR.reset(token)


def _html(text: str, status: int = 200) -> 'web.Response':
    return web.Response(text=text, status=status, content_type='text/html', headers={'Cache-Control': 'no-store', 'X-Frame-Options': 'SAMEORIGIN'})


async def _login(request) -> 'web.Response':
    if not _same_origin(request):
        return _fail('跨站请求已拒绝', 403)
    body = await _json_body(request)
    token, err = await asyncio.to_thread(login, body.get('name'), body.get('password'), _ip(request))
    if err == 'banned':
        return _fail('登录失败次数过多，请 12 小时后再试', 429)
    if err:
        return _fail('账号或密码错误', 401)
    resp = web.json_response({'success': True})
    _set_cookie(resp, request, token)
    return resp


async def _me(acc: dict, page: int) -> 'web.Response':
    rows, total = await asyncio.to_thread(own_logs, acc['name'], acc.get('created', 0), (page - 1) * PAGE_SIZE)
    return web.json_response({'success': True, 'account': acc, 'tabs': [list(t) for t in _wiring['tabs']], 'critical': list(CRITICAL_PAGES), 'risky': list(RISKY_PAGES),
                              'readonly': list(READONLY_PAGES),
                              'logs': rows, 'total': total, 'page': page, 'page_size': PAGE_SIZE, 'pw_min': PW_MIN, 'pw_max': PW_MAX})


async def sub_handler(request) -> 'web.Response':
    """子账号入口:``panel`` 登录页 / 面板,``login`` ``logout`` ``me`` ``password`` 账号自身,``action/<key>`` 隐藏动作,其余转发到同名的面板路由;都要会话有效且有对应标签的权限。"""
    rest, method = request.path[len(SUB_PREFIX):], request.method
    if rest in ('', 'panel') and method in ('GET', 'HEAD'):
        acc = session(request.cookies.get(COOKIE, ''))
        # 链接指定的账号与当前登录的不同时给登录页,换号登录
        wanted = request.query.get('u', '')
        if acc and wanted in ('', acc['name']):
            await asyncio.to_thread(mark_seen, acc['name'], _ip(request))
            return _html(_wiring['render'](acc))
        return _html(_wiring['login']())
    if rest == 'login' and method == 'POST':
        return await _login(request)
    token = request.cookies.get(COOKIE, '')
    acc = session(token)
    if acc is None:
        return _fail('登录已过期，请刷新页面重新登录', 401)
    if method not in ('GET', 'HEAD', 'OPTIONS') and not _same_origin(request):
        return _fail('跨站请求已拒绝', 403)
    if rest == 'me' and method == 'GET':
        return await _me(acc, _page(request))
    if rest == 'logout' and method == 'POST':
        await asyncio.to_thread(logout, token, _ip(request))
        resp = web.json_response({'success': True})
        resp.del_cookie(COOKIE, path=SUB_PREFIX)
        return resp
    if rest == 'password' and method == 'POST':
        body = await _json_body(request)
        err = await asyncio.to_thread(change_password, acc['name'], body.get('old'), body.get('new'), _ip(request), token)
        return _fail(err) if err else web.json_response({'success': True, 'message': '密码已修改'})
    if rest.startswith('action/'):
        key = unquote(rest[len('action/'):])
        tab, provider = _wiring['action_tabs'].get(key), _wiring['actions'].get(key)
        if not tab or provider is None:
            return _fail('接口不存在', 404)
        if not _allowed(acc, tab):
            return _fail('没有访问这个页面的权限', 403)
        with _acting(acc['name']):
            return _html(provider())
    real = _ROUTE_PREFIX + rest
    tab = _wiring['route_tabs'].get(real)
    entry = web_pages.match_route(method, real) if tab else None
    if entry is None or not entry.get('auth'):
        return _fail('接口不存在', 404)
    if not _allowed(acc, tab):
        return _fail('没有访问这个页面的权限', 403)
    with _acting(acc['name']):
        return await entry['handler'](request)


# ──────── HTTP:公开页面入口 /api/ext/lgtbot/public/* ──────────────────────

def _public_fail(page: bool, message: str, status: int, links: bool = False) -> 'web.Response':
    """页面请求给提示页(``links`` 带上链接按钮);动作请求给 ``<pre id="result">`` 片段,前端照常解出原因。"""
    if page:
        return _html(_wiring['notice'](message, links), status)
    body = json.dumps({'success': False, 'message': message}, ensure_ascii=False)
    return _html(f'<pre id="result">{html.escape(body)}</pre>', status)


async def public_handler(request) -> 'web.Response':
    """公开页面入口(只注册 GET):``panel`` 页面,``action/<key>`` 开放标签的隐藏动作;没开启时 404,同一 IP 请求过多时 429。"""
    rest = request.path[len(PUBLIC_PREFIX):]
    page = rest in ('', 'panel')
    key = unquote(rest[len('action/'):]) if rest.startswith('action/') else ''
    provider = _wiring['public_actions'].get(key)
    if not page and provider is None:
        return _public_fail(False, '接口不存在', 404)
    if not public_enabled():
        return _public_fail(page, '公开页面未开启', 404, links=True)
    if not _public_allowed(_ip(request)):
        return _public_fail(page, '访问过于频繁，请稍后再试', 429)
    return _html(_public_cached('panel', _wiring['public']) if page else _public_cached('action/' + key, provider))
