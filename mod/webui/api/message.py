#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""外部消息 API —— 以 token 绑定的玩家身份向机器人发私信或群消息,消息与真实消息一样转给引擎(规则见 dispatcher.inject_message);调用参数、示例与错误码见同目录 API.md「外部消息」。

每个 token 只绑定一名玩家,调用方冒用不了其他玩家(尤其是超级管理员)的身份:管理员在面板「消息日志」的「API 管理」新建用户时随机生成 token,用户列表与启用开关落 ``data/message_api.json``(默认启用、没有用户)。「模拟发送」可填任意玩家,走面板登录,不受启用开关影响。

外部 API 的消息只记消息日志与框架日志,不写审计(可能被高频调用);面板的设置改动与模拟发送都记审计。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time

from aiohttp import web

from core.base.logger import get_logger, PLUGIN

from ... import boot, config, helpers, identity
from ...ops import audit
from ...users import userinfo
from .build import _err, request_token
from .restart import _read_json

log = get_logger(PLUGIN, 'LGTBot')

SETTINGS_PATH = os.path.join(boot.DATA_DIR, 'message_api.json')
CONTENT_MAX = 2000
NOTE_MAX = 30
# 消息日志里的来源标记
SRC_API = 'API'
SRC_PANEL = '模拟'
_TOKEN_RE = re.compile(r'^[0-9A-Za-z._~-]{32,128}$')
_AUDIT_CONTENT_MAX = 100


# ─────────────────────────────────────────────────────────────────────────
# 设置:启用开关 + 用户(每人一枚 token)
# ─────────────────────────────────────────────────────────────────────────

def _valid_token(token) -> bool:
    return isinstance(token, str) and bool(_TOKEN_RE.match(token))


def _load() -> dict:
    try:
        with open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning(f'[消息API] 读取设置失败，按默认值处理: {e}')
        return {}
    return data if isinstance(data, dict) else {}


def _save(conf: dict) -> None:
    """整文件原子重写,尽力 chmod 600(Windows 下无效);写盘失败抛 OSError。"""
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    tmp = SETTINGS_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, SETTINGS_PATH)


def settings() -> dict:
    """``{enabled, users}``:默认启用、没有用户;``users`` 每项 ``{openid, token, note, created}``,丢弃 openid 或 token 不合规、openid 重复的条目。"""
    raw = _load()
    users, seen = [], set()
    for u in raw.get('users') if isinstance(raw.get('users'), list) else ():
        if not isinstance(u, dict) or not helpers.valid_openid(u.get('openid')) or u['openid'] in seen or not _valid_token(u.get('token')):
            continue
        seen.add(u['openid'])
        note, created = u.get('note'), u.get('created')
        users.append({'openid': u['openid'], 'token': u['token'], 'note': note if isinstance(note, str) else '', 'created': created if isinstance(created, int) and not isinstance(created, bool) else 0})
    return {'enabled': raw['enabled'] if isinstance(raw.get('enabled'), bool) else True, 'users': users}


def is_admin(openid: str) -> bool:
    """是否为超级管理员(config.yaml 的 ``admin_uids``):持有其 token 即可执行 ``%`` 管理指令。"""
    return openid in config.ADMIN_UIDS


def _bound_user(users: list, token: str) -> str:
    """token 绑定的玩家 openid,没有对应用户返回空串;常数时间逐个比较全部用户,不提前退出。"""
    if not token:
        return ''
    provided, found = token.encode('utf-8', 'replace'), ''
    for u in users:
        if secrets.compare_digest(provided, u['token'].encode('utf-8')):
            found = u['openid']
    return found


def _who(uid: str, name: str) -> str:
    return f'玩家 {name} ({uid})' if name else f'玩家 {uid}'


# ─────────────────────────────────────────────────────────────────────────
# 请求解析(外部 API 与面板模拟发送共用)
# ─────────────────────────────────────────────────────────────────────────

def parse_message(body) -> 'tuple[str, str] | str':
    """请求体 → ``(群的内部 ID, content)``;不合规时返回说明。"""
    if not isinstance(body, dict):
        return '请求体不是合法 JSON 对象'
    gid, content = body.get('group_openid') or '', body.get('content')
    if not isinstance(gid, str) or (gid.strip() and not helpers.valid_openid(gid.strip())):
        return 'group_openid 应为 32 位字母或数字'
    if not isinstance(content, str) or not content.strip():
        return '缺少消息内容（content）'
    if len(content.strip()) > CONTENT_MAX:
        return f'消息内容最多 {CONTENT_MAX} 字'
    return identity.accept(gid.strip(), group=True), content.strip()


# ─────────────────────────────────────────────────────────────────────────
# handlers
# ─────────────────────────────────────────────────────────────────────────

async def message_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message`` —— 外部 API:以 token 绑定的玩家身份转一条消息给引擎。"""
    conf = settings()
    uid = _bound_user(conf['users'], request_token(request))
    if not uid:
        return _err(401, 'token 缺失或错误', code='unauthorized')
    if not conf['enabled']:
        return _err(403, '消息 API 未启用', code='disabled')
    parsed = parse_message(await _read_json(request))
    if isinstance(parsed, str):
        return _err(400, parsed, code='bad_request')
    from ... import dispatcher      # 延迟 import,断开 webui ← dispatcher 循环
    try:
        scene = dispatcher.inject_message(uid, *parsed, src=SRC_API)
    except dispatcher.InjectError as e:
        return _err(e.status, e.message, code=e.code)
    return web.json_response({'success': True, 'message': '已转发给引擎', 'scene': scene})


async def simulate_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message/simulate`` —— 面板「模拟发送」:请求体比外部 API 多一个发送者 ``user_openid``,响应格式相同,走面板登录;每次发送都记审计。

    成功响应另带 ``user_name`` / ``group_name``(查不到为空),供面板确认发送者与群。
    """
    body = await _read_json(request)
    parsed = parse_message(body)
    if isinstance(parsed, str):
        return _err(400, parsed, code='bad_request')
    uid = body.get('user_openid')
    uid = uid.strip() if isinstance(uid, str) else ''
    if not helpers.valid_openid(uid):
        return _err(400, 'user_openid 应为 32 位字母或数字' if uid else '缺少发送者 openid（user_openid）', code='bad_request')
    uid = identity.accept(uid)
    gid, content = parsed
    from ... import dispatcher
    from ..pages import dashboard as page_dashboard
    name = userinfo.get_name(uid)
    group = page_dashboard.group_names([gid]).get(gid, '') if gid else ''
    text = ' '.join(content.split())
    if len(text) > _AUDIT_CONTENT_MAX:
        text = text[:_AUDIT_CONTENT_MAX] + '…'
    where = (f'群 {group} ({gid})' if group else f'群 {gid}') if gid else '私信'
    detail = f'{where}，{_who(uid, name)}：{text}'
    try:
        scene = dispatcher.inject_message(uid, gid, content, src=SRC_PANEL)
    except dispatcher.InjectError as e:
        audit.record('message', '模拟发送消息', f'{detail}；{e.message}', ok=False, src=audit.SRC_PANEL)
        return _err(e.status, e.message, code=e.code)
    audit.record('message', '模拟发送消息', detail, src=audit.SRC_PANEL)
    return web.json_response({'success': True, 'message': '已转发给引擎', 'scene': scene, 'user_name': name, 'group_name': group})


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


def _ok(conf: dict, message: str = '') -> 'web.Response':
    """面板用的设置:每个用户另带昵称 ``name``(查不到为空)与是否超级管理员 ``admin``;``admins`` 供「模拟发送」标出超级管理员。"""
    users = [dict(u, name=userinfo.get_name(u['openid']), admin=is_admin(u['openid'])) for u in conf['users']]
    return web.json_response({'success': True, 'message': message, 'enabled': conf['enabled'], 'users': users, 'admins': list(config.ADMIN_UIDS)})


def _note(body: dict) -> str:
    """请求里的备注,空白合并成单个空格。"""
    return ' '.join(body['note'].split()) if isinstance(body.get('note'), str) else ''


async def settings_get_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/message/settings`` —— 面板「API 管理」打开时读取启用状态与用户列表,「模拟发送」打开时读取超级管理员。"""
    return _ok(settings())


async def settings_post_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message/settings`` body 五选一,改了才记审计:

    - ``{enabled}``:启用开关
    - ``{create: openid, note, confirm_admin}``:新建用户并随机生成 token;超级管理员须带 ``confirm_admin: true``,否则返回 ``{success: false, confirm: 'admin'}`` 由面板先提示确认
    - ``{update: openid, note}``:修改备注,留空清除
    - ``{regenerate: openid}``:重新生成该用户的 token
    - ``{delete: openid}``:删除用户
    """
    body = await _read_json(request)
    if not body:
        return _fail('请求参数无效')
    conf = settings()
    users = conf['users']
    key = next((k for k in ('update', 'regenerate', 'delete') if k in body), '')
    if 'create' in body:
        openid = body['create'].strip() if isinstance(body['create'], str) else ''
        if not helpers.valid_openid(openid):
            return _fail('OpenID 应为 32 位字母或数字')
        openid = identity.accept(openid)
        if any(u['openid'] == openid for u in users):
            return _fail('该玩家已有 Token，如需更换请重新生成')
        note = _note(body)
        if len(note) > NOTE_MAX:
            return _fail(f'备注最多 {NOTE_MAX} 字')
        admin = is_admin(openid)
        if admin and body.get('confirm_admin') is not True:
            return web.json_response({'success': False, 'confirm': 'admin', 'message': '该玩家是超级管理员，需确认后才能新建'})
        users.append({'openid': openid, 'token': secrets.token_hex(32), 'note': note, 'created': int(time.time())})
        action, msg = '新建消息 API 用户', '已新建用户，Token 已生成'
        detail = _who(openid, userinfo.get_name(openid)) + ('（超级管理员）' if admin else '') + (f'，备注：{note}' if note else '')
    elif key:
        user = next((u for u in users if u['openid'] == body[key]), None)
        if user is None:
            return _fail('该用户不存在，请刷新后重试', status=404)
        detail = _who(user['openid'], userinfo.get_name(user['openid']))
        if key == 'update':
            note = _note(body)
            if len(note) > NOTE_MAX:
                return _fail(f'备注最多 {NOTE_MAX} 字')
            if note == user['note']:
                return _ok(conf, '备注未变化')
            user['note'] = note
            action, msg = '修改消息 API 用户备注', '已保存备注' if note else '已清除备注'
            detail += f'，备注：{note}' if note else '，清除备注'
        elif key == 'regenerate':
            user['token'] = secrets.token_hex(32)
            action, msg = '重新生成消息 API Token', '已重新生成 Token，旧 Token 已失效'
        else:
            users.remove(user)
            action, msg = '删除消息 API 用户', '已删除用户，其 Token 已失效'
    elif isinstance(body.get('enabled'), bool):
        on = body['enabled']
        text = '消息 API 已启用' if on else '消息 API 已停用'
        if on == conf['enabled']:
            return _ok(conf, text)
        conf['enabled'] = on
        action, msg, detail = '启用消息 API' if on else '停用消息 API', text, ''
    else:
        return _fail('请求参数无效')
    try:
        _save(conf)
    except OSError as e:
        log.warning(f'[消息API] 保存设置失败: {e}')
        return _fail('保存失败，请检查数据目录权限', status=500)
    audit.record('message', action, detail, src=audit.SRC_PANEL)
    return _ok(conf, msg)
