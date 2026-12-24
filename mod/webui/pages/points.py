#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「胜点商店」标签 —— 上方商店(商品格子 + 编辑商品弹窗),下方玩家背包(每张卡片写胜点与背包物品,编辑背包弹窗,可添加还不在列表里的玩家),另有胜点配置、批量调整胜点与批量添加物品三个弹窗。

Python 侧职责:
  · ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS`` 从 ``templates/points/`` 加载
  · ``get_data()`` 首屏 payload
  · ``list`` / ``search`` / ``config`` / ``apply`` / ``products`` / ``backpack`` / ``give`` 七条真路由(``*_handler``);改动类接口都回完整 payload,前端整页重绘

数据与规则在 ``users.points``(胜点)与 ``users.shop``(商品、背包),这里只做请求解析、审计与组装。
"""

from __future__ import annotations

import json
import os
import time

from aiohttp import web

from ... import identity
from ...ops import audit
from ...users import points, shop, titles, userinfo

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('points/points.html')
TAB_CSS = _load('points/points.css')
TAB_JS = _load('points/points.js')


def _player(uid: str, **extra) -> dict:
    return {'openid': uid, 'name': userinfo.get_name(uid), 'avatar': userinfo.avatar_url(uid), **extra}


def _pack_options() -> dict:
    """编辑商品时可选的分类与颜色(能上架的才列,见 ``titles.pack_ok``),按预设顺序。"""
    return {'category': [c['name'] for c in titles.categories() if titles.pack_ok('category', c['name'])],
            'color': [c['name'] for c in titles.colors() if titles.pack_ok('color', c['name'])]}


def _payload() -> dict:
    """首屏与各接口共用的完整 payload;玩家是有胜点或背包里有东西的,按物品种类数(不看数量)从多到少,再按胜点从高到低,同分按 OpenID;商品与物品带 ``shop.describe`` 的字段,``pack_flavors`` 是可选分类此刻的头衔包类型。"""
    pts, counts, bags, opts = points.all_points(), points.today_counts(), shop.all_backpacks(), _pack_options()
    players = [_player(uid, points=pts.get(uid, 0), today=counts.get(uid, 0), items=[shop.describe(it) for it in bags.get(uid, [])]) for uid in {**pts, **bags}]
    players.sort(key=lambda p: (-len(p['items']), -p['points'], p['openid']))
    return {
        'config': points.config(),
        'values_max': points.VALUES_MAX,
        'value_max': points.VALUE_MAX,
        'points_max': points.POINTS_MAX,
        'batch_max': points.BATCH_MAX,
        'players': players,
        'products': [shop.describe(p) for p in shop.products()],
        'pack_options': opts,
        'pack_flavors': {name: titles.pack_state('category', name)[0] for name in opts['category']},
        'colors': {c['name']: c['hex'] for c in titles.colors()},
        'shop_max': {'products': shop.PRODUCTS_MAX, 'price': shop.PRICE_MAX, 'items': shop.ITEMS_MAX, 'count': shop.COUNT_MAX, 'name': shop.NAME_MAX},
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
    """``GET /api/ext/lgtbot/points/search?q=`` 按昵称片段找玩家(最多 20 个),或 ``?openid=`` 按 OpenID 查;都带上当前胜点与今日第一的次数,``exists`` 表示有胜点或背包物品(在玩家列表里)。"""
    openid = str(request.query.get('openid') or '').strip()
    pts, counts, bags = points.all_points(), points.today_counts(), shop.all_backpacks()
    record = lambda uid: {'points': pts.get(uid, 0), 'today': counts.get(uid, 0), 'exists': uid in pts or uid in bags}
    if openid:
        if not titles.valid_openid(openid):
            return _fail('OpenID 应为 32 位字母或数字')
        openid = identity.accept(openid)
        return web.json_response({'success': True, 'results': [_player(openid, **record(openid))]})
    q = str(request.query.get('q') or '').strip()
    if not q:
        return _fail('请输入玩家昵称或 OpenID')
    if len(q) > 32:
        return _fail('昵称关键词最多 32 个字')
    return web.json_response({'success': True, 'results': [dict(u, **record(u['openid'])) for u in userinfo.search_users(q, 20)]})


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
    return web.json_response({'success': True, 'message': '胜点配置已保存' if diff else '胜点配置没有变化', **_payload()})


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


def _product_label(p: dict) -> str:
    return f'「{p["name"]} · {p["value"]} · {p["price"]} 胜点」'


def _products_diff(before: list, after: list) -> str:
    """商品审计详情:按名称对比新增 / 下架 / 修改,留下的几件先后变了记「调整排序」。"""
    b, a = {p['name']: p for p in before}, {p['name']: p for p in after}
    parts = [_join('上架', [_product_label(p) for n, p in a.items() if n not in b]),
             _join('下架', [_product_label(p) for n, p in b.items() if n not in a]),
             _join('修改', [f'{_product_label(b[n])} → {_product_label(p)}' for n, p in a.items() if n in b and b[n] != p])]
    if [n for n in b if n in a] != [n for n in a if n in b]:
        parts.append('调整排序')
    return '；'.join(x for x in parts if x)


async def products_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/points/products`` body ``{products: [{kind, value, name, price}]}`` —— 整份覆盖商店商品,行序即序号;有变化才记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    before = shop.products()
    err = shop.set_products(body.get('products'))
    if err:
        return _fail(err)
    diff = _products_diff(before, shop.products())
    if diff:
        audit.record('points', '编辑商店商品', diff)
    return web.json_response({'success': True, 'message': '商品已保存' if diff else '商品没有变化', **_payload()})


def _item_label(it: dict) -> str:
    return f'「{it["name"]}」' + (f' ×{it["count"]}' if it['count'] > 1 else '')


def _backpack_diff(before: list, after: list) -> str:
    """背包审计详情:新增 / 移除的物品与改了数量的物品。"""
    key = lambda it: (it['kind'], it['value'], it['name'])
    b, a = {key(x): x for x in before}, {key(x): x for x in after}
    parts = [_join('新增', [_item_label(x) for k, x in a.items() if k not in b]),
             _join('移除', [_item_label(x) for k, x in b.items() if k not in a]),
             _join('改数量', [f'「{x["name"]}」 {b[k]["count"]} → {x["count"]}' for k, x in a.items() if k in b and b[k]['count'] != x['count']])]
    return '；'.join(x for x in parts if x)


async def backpack_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/points/backpack`` body ``{openid, points, items: [{kind, value, name, count}]}`` —— 保存一位玩家的胜点与背包(背包整份覆盖,行序即序号);两样都校验通过才写,有变化才记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    openid, value = str(body.get('openid') or '').strip(), body.get('points')
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= points.POINTS_MAX:
        return _fail(f'胜点应为 0–{points.POINTS_MAX} 的整数')
    before = shop.backpack(openid)
    err = shop.set_backpack(openid, body.get('items'))
    if err:
        return _fail(err)
    diff = _backpack_diff(before, shop.backpack(openid))
    if diff:
        audit.record('points', '编辑背包', f'{titles.player_label(openid)}：{diff}')
    changed, err = points.apply_changes([{'openid': openid, 'op': 'set', 'value': value}])
    if err:
        return _fail(err)
    if changed:
        c = changed[0]
        audit.record('points', '调整胜点', f'{titles.player_label(openid)} {c["before"]} → {c["after"]}')
    return web.json_response({'success': True, 'message': '背包已保存' if diff or changed else '背包没有变化', **_payload()})


async def give_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/points/give`` body ``{openids: [...], items: [{kind, value, name, count}]}`` —— 批量添加:把同样的物品放进多位玩家的背包;有一位放不下就都不写。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    res, err = shop.give(body.get('openids'), body.get('items'))
    if err:
        return _fail(err)
    n = len(res['openids'])
    audit.record('points', '批量添加物品', '、'.join(map(_item_label, res['items'])) + f'，共 {n} 人：' + '、'.join(map(titles.player_label, res['openids'])))
    return web.json_response({'success': True, 'message': f'已为 {n} 位玩家添加物品', **_payload()})
