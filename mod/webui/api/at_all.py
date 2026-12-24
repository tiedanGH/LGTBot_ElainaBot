#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""@全体成员 API —— 向一个群立即或定时发 @全体成员(可带按钮),查询与取消预约;调用参数、示例与错误码见同目录 API.md「@全体成员」,发送规则见 messaging/at_all。

认证与编译 API 共用同一枚 token(见 api/build),端点在 webui/main.py 以 ``auth=False`` 注册。
"""

from __future__ import annotations

import re
import time
from datetime import datetime

from aiohttp import web

from ... import helpers, identity
from ...messaging import at_all
from ...ops import scheduler
from .build import _check_auth, _err
from .restart import _read_json

# 官方上限:一条消息最多 5 行按钮,每行最多 5 个
_KEYBOARD_ROWS_MAX = 5
_KEYBOARD_COLS_MAX = 5


def _parse_send_at(v):
    """``send_at`` → 时间戳;没给返回 None,格式不对返回 False。"""
    if v is None or v == '':
        return None
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return False
    text = v.strip()
    if text.isdigit():
        return float(text)
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return False


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')


def _dig(obj, *keys):
    """逐层取字典里的值,中间缺了或不是字典返回 None。"""
    for key in keys:
        obj = obj.get(key) if isinstance(obj, dict) else None
    return obj


def _is_text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _button_error(b) -> str | None:
    """单个按钮哪个字段不对,都对返回 None。"""
    if not _is_text(_dig(b, 'render_data', 'label')):
        return 'render_data.label 应为非空文字'
    kind = _dig(b, 'action', 'type')
    if not _is_int(kind):
        return 'action.type 应为整数'
    if kind in (0, 1, 2) and not _is_text(_dig(b, 'action', 'data')):
        return 'action.data 应为非空文字'
    if not _is_int(_dig(b, 'action', 'permission', 'type')):
        return 'action.permission.type 应为整数'
    bid = b.get('id')
    if bid is not None and not (isinstance(bid, str) and re.fullmatch(r'[0-9]+', bid)):
        return 'id 应为数字字符串'
    return None


def _keyboard_error(kb) -> str | None:
    """按钮 JSON 的问题,没有返回 None。只查必填字段、数量上限与按钮 id,其余字段由 QQ 判断。"""
    rows = _dig(kb, 'content', 'rows')
    if not isinstance(rows, list):
        return 'keyboard 应为 QQ 官方的完整按钮 JSON：{"content": {"rows": [{"buttons": [...]}]}}'
    if not 1 <= len(rows) <= _KEYBOARD_ROWS_MAX:
        return f'keyboard 应有 1～{_KEYBOARD_ROWS_MAX} 行按钮'
    ids = set()
    for i, row in enumerate(rows, 1):
        btns = _dig(row, 'buttons')
        if not isinstance(btns, list) or not 1 <= len(btns) <= _KEYBOARD_COLS_MAX:
            return f'keyboard 第 {i} 行应有 1～{_KEYBOARD_COLS_MAX} 个按钮（buttons）'
        for j, b in enumerate(btns, 1):
            err = _button_error(b) or ('id 不能与其他按钮重复' if b.get('id') in ids else None)
            if err:
                return f'keyboard 第 {i} 行第 {j} 个按钮的 {err}'
            if b.get('id'):
                ids.add(b['id'])
    return None


async def at_all_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/at-all`` —— 向一个群发 @全体成员,带 ``send_at`` 时改为预约。"""
    if not _check_auth(request):
        return _err(401, 'token 缺失或错误', code='unauthorized')
    body = await _read_json(request)
    if body is None:
        return _err(400, '请求体不是合法 JSON 对象', code='bad_request')
    gid = body.get('group_openid')
    content = body.get('content')
    if not isinstance(gid, str) or not gid.strip():
        return _err(400, '缺少群 openid（group_openid）', code='bad_request')
    if not helpers.valid_openid(gid.strip()):
        return _err(400, 'group_openid 应为 32 位字母或数字', code='bad_request')
    if not isinstance(content, str) or not content.strip():
        return _err(400, '缺少消息内容（content）', code='bad_request')
    send_at = _parse_send_at(body.get('send_at'))
    if send_at is False:
        return _err(400, 'send_at 格式无效（Unix 秒或 YYYY-MM-DD HH:MM[:SS]）', code='bad_send_at')
    keyboard = body.get('keyboard')
    bad = None if keyboard is None else _keyboard_error(keyboard)
    if bad:
        return _err(400, bad, code='bad_keyboard')
    gid = identity.accept(gid.strip(), group=True)
    try:
        if send_at is None:
            res = await at_all.send(gid, content.strip(), keyboard=keyboard)
            return web.json_response({'success': True, 'message': '已发送 @全体成员', 'group_openid': gid, **res})
        now = time.time()
        if send_at <= now:
            return _err(400, 'send_at 已经过去；立即发送请移除 send_at 参数', code='bad_send_at')
        if send_at > now + scheduler.AT_ALL_MAX_AHEAD_DAYS * 86400:
            return _err(400, f'send_at 最多提前 {scheduler.AT_ALL_MAX_AHEAD_DAYS} 天', code='bad_send_at')
        item = await at_all.reserve(gid, content.strip(), send_at, keyboard)
    except at_all.AtAllError as e:
        return _err(e.status, e.message, code=e.code)
    return web.json_response({'success': True, 'scheduled': True, 'message': '已预约 @全体成员', 'group_openid': gid, 'task_id': item['id'],
                              'send_at': _fmt(send_at), 'daily_limit': at_all.DAILY_LIMIT})


def _item(r: dict, **extra) -> dict:
    return {'task_id': r['id'], 'group_openid': r['gid'], 'content': r['content'], 'send_at': _fmt(r['send_at']), **extra}


async def list_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/at-all/list?group_openid=`` —— 待发送的预约与最近结束的预约,不传群就是全部。"""
    if not _check_auth(request):
        return _err(401, 'token 缺失或错误', code='unauthorized')
    gid = (request.query.get('group_openid') or '').strip()
    if gid and not helpers.valid_openid(gid):
        return _err(400, 'group_openid 应为 32 位字母或数字', code='bad_request')
    gid = identity.accept(gid, group=True)
    data = scheduler._read()
    pending = [_item(r, keyboard=r['keyboard'], created_at=_fmt(r['created_at'])) for r in data['at_all'] if gid in ('', r['gid'])]
    history = [_item(r, finished_at=_fmt(r['ts']), sent=r['ok'], detail=r['detail']) for r in data['history'] if gid in ('', r['gid'])]
    return web.json_response({'success': True, 'reservations': pending, 'history': history})


async def cancel_handler(request: 'web.Request') -> 'web.Response':
    """``POST /api/ext/lgtbot/at-all/cancel`` body ``{task_id}`` —— 取消一条还没发出的预约。"""
    if not _check_auth(request):
        return _err(401, 'token 缺失或错误', code='unauthorized')
    body = await _read_json(request)
    if body is None:
        return _err(400, '请求体不是合法 JSON 对象', code='bad_request')
    task_id = body.get('task_id')
    if not _is_text(task_id):
        return _err(400, '缺少预约 ID（task_id）', code='bad_request')
    try:
        item = at_all.cancel(task_id.strip())
    except at_all.AtAllError as e:
        return _err(e.status, e.message, code=e.code)
    return web.json_response({'success': True, 'message': '已取消预约', 'task_id': item['id'], 'group_openid': item['gid'], 'send_at': _fmt(item['send_at'])})
