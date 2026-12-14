#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「胜点商店」标签 —— 玩家胜点的查看与编辑,获取配置(重置时间、当天第几次第一获得的胜点、开放群聊)与批量调整(为多位玩家分别增加 / 减少 / 设定)两个弹窗。

Python 侧职责:
  · ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS`` 从 ``templates/points/`` 加载
  · ``get_data()`` 首屏 payload
  · ``list`` / ``search`` / ``config`` / ``apply`` 四条真路由(``*_handler``);改动类接口都回完整 payload,前端整页重绘

数据与规则都在 ``users.points``,这里只做请求解析、审计与组装。
"""

from __future__ import annotations

import json
import os
import time

from aiohttp import web

from ...ops import audit
from ...users import points, titles, userinfo

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('points/points.html')
TAB_CSS = _load('points/points.css')
TAB_JS = _load('points/points.js')


def _player(uid: str, **extra) -> dict:
    return {'openid': uid, 'name': userinfo.get_name(uid), 'avatar': userinfo.avatar_url(uid), **extra}


def _payload() -> dict:
    """首屏与各接口共用的完整 payload;玩家按胜点从高到低,同分按昵称。"""
    pts, counts = points.all_points(), points.today_counts()
    players = [_player(uid, points=v, today=counts.get(uid, 0)) for uid, v in pts.items()]
    players.sort(key=lambda p: (-p['points'], not p['name'], p['name'], p['openid']))
    return {
        'config': points.config(),
        'values_max': points.VALUES_MAX,
        'value_max': points.VALUE_MAX,
        'points_max': points.POINTS_MAX,
        'batch_max': points.BATCH_MAX,
        'players': players,
        'query_time': int(time.time()),
    }


def get_data() -> str:
    """返回可嵌入 ``<script id="points-data">`` 的 JSON。"""
    data_json = json.dumps(_payload(), ensure_ascii=False, default=str)
    return data_json.replace('</script>', '<\\/script>')


async def _json_body(request) -> dict | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


def _join(label: str, items: list) -> str:
    return f'{label} ' + '、'.join(items) if items else ''


def _config_diff(before: dict, after: dict) -> str:
    """胜点配置审计详情:重置时间与每日胜点写「旧 → 新」,开放群聊写新增 / 移除了哪些(带注释),注释改了的群另列。"""
    values = lambda vs: ' '.join(map(str, vs)) or '无'
    parts = [f'重置时间 {before["reset"]} → {after["reset"]}' if before['reset'] != after['reset'] else '',
             f'每日胜点 {values(before["values"])} → {values(after["values"])}' if before['values'] != after['values'] else '']
    note = lambda cfg, g: cfg['group_notes'].get(g, '').strip()
    group = lambda cfg, g: f'{g}（{note(cfg, g)}）' if note(cfg, g) else g
    parts += [_join('新增开放群聊', [group(after, g) for g in after['groups'] if g not in before['groups']]),
              _join('移除开放群聊', [group(before, g) for g in before['groups'] if g not in after['groups']]),
              _join('修改开放群聊注释', [f'{g}（{note(before, g) or "无"} → {note(after, g) or "无"}）' for g in after['groups'] if g in before['groups'] and note(before, g) != note(after, g)])]
    return '；'.join(p for p in parts if p)


async def list_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/points/list`` —— 刷新整页数据。"""
    return web.json_response({'success': True, **_payload()})


async def search_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/points/search?q=`` 按昵称片段找玩家(最多 20 个),或 ``?openid=`` 按 OpenID 查;都带上当前胜点。"""
    openid = str(request.query.get('openid') or '').strip()
    pts = points.all_points()
    if openid:
        if not titles.valid_openid(openid):
            return _fail('OpenID 应为 32 位字母或数字')
        return web.json_response({'success': True, 'results': [_player(openid, points=pts.get(openid, 0))]})
    q = str(request.query.get('q') or '').strip()
    if not q:
        return _fail('请输入玩家昵称或 OpenID')
    if len(q) > 32:
        return _fail('昵称关键词最多 32 个字')
    return web.json_response({'success': True, 'results': [dict(u, points=pts.get(u['openid'], 0)) for u in userinfo.search_users(q, 20)]})


async def config_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/points/config`` body ``{reset, values, groups}`` —— 保存胜点配置,``groups`` 每项一行、可带行尾注释;有变化才记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    before = points.config()
    err = points.set_config({'reset': body.get('reset'), 'values': body.get('values'), 'groups': body.get('groups')})
    if err:
        return _fail(err)
    diff = _config_diff(before, points.config())
    if diff:
        audit.record('points', '编辑胜点配置', diff)
    return web.json_response({'success': True, 'message': '获取配置已保存' if diff else '获取配置没有变化', **_payload()})


async def apply_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/points/apply`` body ``{rows: [{openid, op, value}]}`` —— 单个编辑与批量调整共用;``op`` 为 add / sub / set,全部校验通过才写盘,有变化才记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    changed, err = points.apply_changes(body.get('rows'))
    if err:
        return _fail(err)
    if changed:
        detail = '、'.join(f'{titles.player_label(c["openid"])} {c["before"]} → {c["after"]}' for c in changed)
        audit.record('points', '调整胜点', (f'共 {len(changed)} 人：' if len(changed) > 1 else '') + detail)
    message = f'已调整 {len(changed)} 位玩家的胜点' if changed else '胜点没有变化'
    return web.json_response({'success': True, 'message': message, **_payload()})
