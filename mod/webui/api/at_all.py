#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""@全体成员 API —— 向一个群立即或定时发 @全体成员,调用参数、示例与错误码见同目录 API.md「@全体成员」,发送规则见 messaging/at_all。

认证与编译 API 共用同一枚 token(见 api/build),端点在 webui/main.py 以 ``auth=False`` 注册。
"""

from __future__ import annotations

import time
from datetime import datetime

from aiohttp import web

from ... import helpers
from ...messaging import at_all
from ...ops import scheduler
from .build import _check_auth, _err
from .restart import _read_json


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
    gid = gid.strip()
    try:
        if send_at is None:
            res = await at_all.send(gid, content.strip())
            return web.json_response({'success': True, 'message': '已发送 @全体成员', 'group_openid': gid, **res})
        now = time.time()
        if send_at <= now:
            return _err(400, 'send_at 已经过去；立即发送请移除 send_at 参数', code='bad_send_at')
        if send_at > now + scheduler.AT_ALL_MAX_AHEAD_DAYS * 86400:
            return _err(400, f'send_at 最多提前 {scheduler.AT_ALL_MAX_AHEAD_DAYS} 天', code='bad_send_at')
        item = await at_all.reserve(gid, content.strip(), send_at)
    except at_all.AtAllError as e:
        return _err(e.status, e.message, code=e.code)
    return web.json_response({'success': True, 'scheduled': True, 'message': '已预约 @全体成员', 'group_openid': gid, 'task_id': item['id'],
                              'send_at': datetime.fromtimestamp(send_at).strftime('%Y-%m-%d %H:%M:%S'), 'daily_limit': at_all.DAILY_LIMIT})
