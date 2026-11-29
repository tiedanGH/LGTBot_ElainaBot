#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""@全体成员 API —— 面向框架内其他插件的 HTTP 接口(JSON 请求体 + 响应),发送规则见 messaging/at_all。

认证与编译 API 共用同一枚 token(``data/build/api_token``,见 api/build;``Authorization: Bearer`` / ``X-API-Token``),
端点在 webui/main.py 以 ``auth=False`` 注册,面板登录态不适用。

``POST /api/ext/lgtbot/at-all``  body:
    {"group_openid": "群 openid",   # 必填
     "content":      "消息内容",     # 必填,跟在 @全体成员 后面发出
     "send_at":      …}             # 可选,定时发送时间:Unix 秒,或本地时间 "YYYY-MM-DD HH:MM[:SS]"(ISO 写法与时区后缀也认);不传则立即发送

立即发送成功 200:``{"success": true, "message", "group_openid", "used_today", "daily_limit"}``。
预约成功 200:``{"success": true, "scheduled": true, "message", "group_openid", "task_id", "send_at", "daily_limit"}``;
预约当天就占掉次数,同一天的其他 @全体(包括预约时刻之前的立即发送)按次数用完拒绝,到点发送前还会再校验一次身份与权限。
失败统一 ``{"success": false, "error": 说明, "code": 错误码}``:

    400 bad_request          请求体不是 JSON 对象,或缺少 group_openid / content
    400 bad_send_at          send_at 格式无效、已经过去,或超过最多提前的天数
    401 unauthorized         token 缺失或错误
    403 not_admin            机器人不是该群管理员
    403 no_push_permission   该群未开启主动消息权限
    409 busy                 该群上一条 @全体成员 还在处理
    429 at_all_limit         该群当天的 @全体成员 次数已用完(含已有的预约)
    429 push_limit           该群今日的主动消息已达上限(config.yaml 的 active_push_daily_limit)
    502 bot_state_failed     查询机器人在该群的状态失败
    502 send_failed          发送失败 / QQ 拒绝了这条消息
    503 bot_unavailable      没有可用的机器人
"""

from __future__ import annotations

import time
from datetime import datetime

from aiohttp import web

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
