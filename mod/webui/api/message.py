#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""外部消息 API —— 以指定玩家的身份向机器人发私信或群消息,消息与真实消息一样转给引擎(规则见 dispatcher.inject_message);调用参数、示例与错误码见同目录 API.md「外部消息」。

token 独立于编译 API,与启用开关一起落 ``data/message_api.json``(默认启用,首次读取时随机生成 token);面板「消息日志」的「API 管理」维护这两项,「模拟发送」按同一请求格式走面板登录,不受启用开关影响。

外部 API 的消息只记消息日志与框架日志,不写审计(可能被高频调用);面板的设置改动与模拟发送都记审计。
"""

from __future__ import annotations

import json
import os
import re
import secrets

from aiohttp import web

from core.base.logger import get_logger, PLUGIN

from ... import boot
from ...ops import audit
from ...users import userinfo
from .build import _err, request_token
from .restart import _read_json

log = get_logger(PLUGIN, 'LGTBot')

SETTINGS_PATH = os.path.join(boot.DATA_DIR, 'message_api.json')
CONTENT_MAX = 2000
# 消息日志里的来源标记
SRC_API = 'API'
SRC_PANEL = '模拟'
TOKEN_HINT = 'Token 需为 32～128 位字母、数字或 . _ ~ - 符号'
_ID_RE = re.compile(r'^[0-9A-Za-z_-]{1,64}$')
_TOKEN_RE = re.compile(r'^[0-9A-Za-z._~-]{32,128}$')
_AUDIT_CONTENT_MAX = 100


# ─────────────────────────────────────────────────────────────────────────
# 设置:启用开关 + token
# ─────────────────────────────────────────────────────────────────────────

def valid_token(token) -> bool:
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
    """``{enabled, token}``:默认启用;还没有可用的 token 时随机生成一枚(64 位 hex)并落盘。"""
    raw = _load()
    conf = {'enabled': raw['enabled'] if isinstance(raw.get('enabled'), bool) else True,
            'token': raw['token'] if valid_token(raw.get('token')) else ''}
    if not conf['token']:
        conf['token'] = secrets.token_hex(32)
        try:
            _save(conf)
            log.info(f'[消息API] 已生成新的 API token: {SETTINGS_PATH}')
        except OSError as e:
            log.warning(f'[消息API] 写入 token 失败: {e}')
    return conf


def update(**changes) -> dict:
    """改写设置并落盘,返回新设置;写盘失败抛 OSError。"""
    conf = dict(settings(), **changes)
    _save(conf)
    return conf


# ─────────────────────────────────────────────────────────────────────────
# 请求解析(外部 API 与面板模拟发送共用)
# ─────────────────────────────────────────────────────────────────────────

def parse_message(body) -> 'tuple[str, str, str] | str':
    """请求体 → ``(user_openid, group_openid, content)``;不合规时返回说明。"""
    if not isinstance(body, dict):
        return '请求体不是合法 JSON 对象'
    uid, gid, content = body.get('user_openid'), body.get('group_openid') or '', body.get('content')
    if not isinstance(uid, str) or not uid.strip():
        return '缺少发送者 openid（user_openid）'
    if not _ID_RE.match(uid.strip()):
        return 'user_openid 格式无效（仅限字母、数字、下划线与连字符，最长 64 位）'
    if not isinstance(gid, str) or (gid.strip() and not _ID_RE.match(gid.strip())):
        return 'group_openid 格式无效（仅限字母、数字、下划线与连字符，最长 64 位）'
    if not isinstance(content, str) or not content.strip():
        return '缺少消息内容（content）'
    if len(content.strip()) > CONTENT_MAX:
        return f'消息内容最多 {CONTENT_MAX} 字'
    return uid.strip(), gid.strip(), content.strip()


# ─────────────────────────────────────────────────────────────────────────
# handlers
# ─────────────────────────────────────────────────────────────────────────

async def message_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message`` —— 外部 API:以指定玩家的身份转一条消息给引擎。"""
    conf = settings()
    provided = request_token(request)
    if not provided or not secrets.compare_digest(provided.encode('utf-8', 'replace'), conf['token'].encode('utf-8')):
        return _err(401, 'token 缺失或错误', code='unauthorized')
    if not conf['enabled']:
        return _err(403, '消息 API 未启用', code='disabled')
    parsed = parse_message(await _read_json(request))
    if isinstance(parsed, str):
        return _err(400, parsed, code='bad_request')
    from ... import dispatcher      # 延迟 import,断开 webui ← dispatcher 循环
    try:
        scene = dispatcher.inject_message(*parsed, src=SRC_API)
    except dispatcher.InjectError as e:
        return _err(e.status, e.message, code=e.code)
    return web.json_response({'success': True, 'message': '已转发给引擎', 'scene': scene})


async def simulate_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message/simulate`` —— 面板「模拟发送」:请求与响应格式同外部 API,走面板登录;每次发送都记审计。

    成功响应另带 ``user_name`` / ``group_name``(查不到为空),供面板确认发送者与群。
    """
    parsed = parse_message(await _read_json(request))
    if isinstance(parsed, str):
        return _err(400, parsed, code='bad_request')
    uid, gid, content = parsed
    from ... import dispatcher
    from ..pages import dashboard as page_dashboard
    name = userinfo.get_name(uid)
    group = page_dashboard.group_names([gid]).get(gid, '') if gid else ''
    text = ' '.join(content.split())
    if len(text) > _AUDIT_CONTENT_MAX:
        text = text[:_AUDIT_CONTENT_MAX] + '…'
    where = (f'群 {group} ({gid})' if group else f'群 {gid}') if gid else '私信'
    detail = f'{where}，玩家 {f"{name} ({uid})" if name else uid}：{text}'
    try:
        scene = dispatcher.inject_message(uid, gid, content, src=SRC_PANEL)
    except dispatcher.InjectError as e:
        audit.record('message', '模拟发送消息', f'{detail}；{e.message}', ok=False, src=audit.SRC_PANEL)
        return _err(e.status, e.message, code=e.code)
    audit.record('message', '模拟发送消息', detail, src=audit.SRC_PANEL)
    return web.json_response({'success': True, 'message': '已转发给引擎', 'scene': scene, 'user_name': name, 'group_name': group})


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


async def settings_get_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/message/settings`` —— 面板「API 管理」打开时读取启用状态与 token。"""
    return web.json_response({'success': True, **settings()})


async def settings_post_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/message/settings`` body 三选一:``{enabled}`` 开关 / ``{regenerate: true}`` 随机生成 / ``{token}`` 自定义;改了才记审计。"""
    body = await _read_json(request)
    if not body:
        return _fail('请求参数无效')
    conf = settings()
    if body.get('regenerate') is True:
        changes, action, msg = {'token': secrets.token_hex(32)}, '重新生成消息 API Token', '已生成新 Token，旧 Token 已失效'
    elif 'token' in body:
        token = body.get('token')
        if not valid_token(token):
            return _fail(TOKEN_HINT)
        if token == conf['token']:
            return web.json_response({'success': True, 'message': '与当前 Token 相同，无需保存', **conf})
        changes, action, msg = {'token': token}, '修改消息 API Token', '已保存新 Token，旧 Token 已失效'
    elif isinstance(body.get('enabled'), bool):
        on = body['enabled']
        if on == conf['enabled']:
            return web.json_response({'success': True, 'message': '消息 API 已启用' if on else '消息 API 已停用', **conf})
        changes, action, msg = {'enabled': on}, '启用消息 API' if on else '停用消息 API', '消息 API 已启用' if on else '消息 API 已停用'
    else:
        return _fail('请求参数无效')
    try:
        conf = update(**changes)
    except OSError as e:
        log.warning(f'[消息API] 保存设置失败: {e}')
        return _fail('保存失败，请检查数据目录权限', status=500)
    audit.record('message', action, '', src=audit.SRC_PANEL)
    return web.json_response({'success': True, 'message': msg, **conf})
