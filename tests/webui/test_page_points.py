#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「胜点商店」面板接口测试 —— 首屏数据、找玩家、保存配置、调整胜点、编辑商品、编辑背包、批量添加物品七条路由与审计。

aiohttp 是 webui 的顶层 import,dev 机可能没装 → importorskip 守卫(同 test_webui_pages)。
"""

from __future__ import annotations

import json

import pytest

from plugins.LGTBot_ElainaBot.mod.users import points, shop, titles

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'
G1 = 'A1B2C3D4E5F60718293A4B5C6D7E8F90'


@pytest.fixture
def audits():
    return []


@pytest.fixture
def pp(tmp_path, monkeypatch, audits):
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import points as page_points
    for attr, name, kind in (('_points', 'points.json', dict), ('_config', 'config.json', dict), ('_daily', 'daily.json', dict)):
        monkeypatch.setattr(points, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_draw', 'draw.json', dict), ('_colors', 'colors.json', list), ('_categories', 'categories.json', list), ('_library', 'library.json', list),
                             ('_limited', 'limited.json', list), ('_sets', 'sets.json', list), ('_players', 'titles.json', dict)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_products', 'products.json', list), ('_backpacks', 'backpacks.json', dict)):
        monkeypatch.setattr(shop, attr, titles._JsonFile(str(tmp_path / name), kind))
    monkeypatch.setattr(page_points.userinfo, 'get_name', lambda uid: {U1: '铁蛋'}.get(uid, ''))
    monkeypatch.setattr(page_points.userinfo, 'avatar_url', lambda uid: '')
    monkeypatch.setattr(page_points.userinfo, 'search_users', lambda q, limit=20: [{'openid': U1, 'name': '铁蛋', 'avatar': ''}] if '铁' in q else [])
    monkeypatch.setattr(page_points.audit, 'record', lambda *a, **k: audits.append(a))
    return page_points


class _Req:
    def __init__(self, body=None, **query):
        self._body = body
        self.query = query

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _body(resp):
    return json.loads(resp.text)


async def test_apply_validates_audits_and_returns_the_payload(pp, audits):
    """★ 单个编辑与批量调整共用:不合法不写、不记;有变化的记一条审计(多人写人数),返回整页数据;没有变化不记。"""
    resp = await pp.apply_handler(_Req({'rows': [{'openid': 'bad', 'op': 'add', 'value': 1}]}))
    assert resp.status == 400 and 'OpenID' in _body(resp)['message'] and audits == []
    body = _body(await pp.apply_handler(_Req({'rows': [{'openid': U1, 'op': 'add', 'value': 5}, {'openid': U2, 'op': 'set', 'value': 3}]})))
    assert body['success'] and body['message'] == '已调整 2 位玩家的胜点'
    assert [(p['openid'], p['name'], p['points'], p['today']) for p in body['players']] == [(U1, '铁蛋', 5, 0), (U2, '', 3, 0)]
    assert audits == [('points', '调整胜点', f'共 2 人：铁蛋 ({U1}) 0 → 5、{U2} 0 → 3')]
    assert _body(await pp.apply_handler(_Req({'rows': [{'openid': U1, 'op': 'set', 'value': 5}]})))['message'] == '胜点没有变化' and len(audits) == 1
    await pp.apply_handler(_Req({'rows': [{'openid': U1, 'op': 'sub', 'value': 2}]}))
    assert audits[-1] == ('points', '调整胜点', f'铁蛋 ({U1}) 5 → 3')


async def test_config_saves_valid_values_and_audits_only_changes(pp, audits):
    """★ 胜点配置:不合法不写、不记;有变化记一条审计,开放群聊写新增 / 移除(带注释)与注释的修改;没有变化不记。"""
    resp = await pp.config_handler(_Req({'reset': '25:00', 'values': [1], 'groups': []}))
    assert resp.status == 400 and '重置时间' in _body(resp)['message'] and audits == []
    body = _body(await pp.config_handler(_Req({'reset': '04:00', 'values': [1, 2, 3], 'groups': [f'{G1} #比赛群']})))
    assert body['success'] and body['config'] == {'reset': '04:00', 'values': [1, 2, 3], 'groups': [G1], 'group_notes': {G1: '比赛群'}} and body['message'] == '胜点配置已保存'
    assert audits == [('points', '编辑胜点配置', f'重置时间 00:00 → 04:00；每日胜点 1 1 1 2 2 2 3 3 3 20 → 1 2 3；新增开放群聊 {G1}（比赛群）')]
    assert _body(await pp.config_handler(_Req({'reset': '04:00', 'values': [1, 2, 3], 'groups': [f'{G1} #比赛群']})))['message'] == '胜点配置没有变化' and len(audits) == 1
    await pp.config_handler(_Req({'reset': '04:00', 'values': [], 'groups': [f'{G1} #活动群']}))
    assert audits[-1][2] == f'每日胜点 1 2 3 → 无；修改开放群聊注释 {G1}（比赛群 → 活动群）'
    await pp.config_handler(_Req({'reset': '04:00', 'values': [], 'groups': []}))
    assert audits[-1][2] == f'移除开放群聊 {G1}（活动群）'


async def test_search_by_openid_returns_the_internal_id(pp, union_bind):
    union_bind('E' * 32, U1)
    points.award_win(U1)
    row, = _body(await pp.search_handler(_Req(openid='E' * 32)))['results']
    assert (row['openid'], row['points'], row['exists']) == (U1, 1, True)


async def test_search_by_name_or_openid_carries_points_and_whether_listed(pp):
    """找玩家:带当前胜点、今日第一的次数,以及在不在玩家列表里(有胜点或背包物品);两种查法一致。"""
    points.award_win(U1)
    assert _body(await pp.search_handler(_Req(q='铁')))['results'] == [{'openid': U1, 'name': '铁蛋', 'avatar': '', 'points': 1, 'today': 1, 'exists': True}]
    assert _body(await pp.search_handler(_Req(openid=U2)))['results'] == [{'openid': U2, 'name': '', 'avatar': '', 'points': 0, 'today': 0, 'exists': False}]
    assert shop.set_backpack(U2, [{'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}]) is None
    assert _body(await pp.search_handler(_Req(openid=U2)))['results'][0]['exists'] is True
    for query, msg in (({'openid': 'bad'}, 'OpenID'), ({}, '昵称或 OpenID'), ({'q': 'x' * 33}, '32')):
        resp = await pp.search_handler(_Req(**query))
        assert resp.status == 400 and msg in _body(resp)['message']


async def test_bad_bodies_are_rejected(pp):
    for handler in (pp.config_handler, pp.apply_handler, pp.give_handler):
        resp = await handler(_Req(ValueError('x')))
        assert resp.status == 400 and 'JSON' in _body(resp)['message']


def test_payload_sorts_players_and_counts_today(pp):
    """首屏数据:玩家按物品种类数(不看数量)从多到少,再按胜点从高到低,同分按 OpenID;带今日第一的次数,另带胜点配置。"""
    u3, u4, u5 = 'A' * 32, 'B' * 32, 'C' * 32
    points.award_win(U1)
    points.award_win(U2)
    points.award_win(U2)
    assert points.apply_changes([{'openid': u3, 'op': 'set', 'value': 2}])[1] is None
    for uid, counts in ((U1, (1,)), (u4, (99,)), (u5, (1, 1))):
        assert shop.set_backpack(uid, [{'kind': 'custom', 'value': '', 'name': f'物品{i}', 'count': n} for i, n in enumerate(counts)]) is None
    data = json.loads(pp.get_data())
    assert data['config'] == points.config()
    assert [(p['openid'], p['points'], p['today']) for p in data['players']] == [(u5, 0, 0), (U1, 1, 1), (u4, 0, 0), (u3, 2, 0), (U2, 2, 2)]


def _t(name, color='蓝', category='长期'):
    return {'name': name, 'color': color, 'category': category}


def test_payload_checks_each_pack_once_however_many_players_hold_it(pp, monkeypatch):
    """★ 每次判断都要过一遍头衔库:同一种头衔包不论商店和多少位玩家的背包里有,组装一次数据只判断一次;判断结果照样写在每个物品上。"""
    assert titles.set_library([_t('A')]) is None
    for i in range(3):
        shop._backpacks.save(dict(shop._backpacks.load(), **{f'{i:032X}': [{'kind': 'category', 'value': v, 'name': f'{v}头衔包', 'count': 1} for v in ('长期', '赛季')]}))
    assert shop.set_products([{'kind': 'category', 'value': '长期', 'name': '', 'price': 5}]) is None
    seen, real = [], titles.pack_state
    monkeypatch.setattr(titles, 'pack_state', lambda *a: seen.append(a) or real(*a))
    data = json.loads(pp.get_data())
    assert sorted(seen) == [('category', '赛季'), ('category', '长期')]
    assert [[it['usable'] for it in x['items']] for x in data['players']] == [[True, False]] * 3 and data['products'][0]['usable']


async def test_products_handler_saves_and_audits_changes(pp, audits):
    """★ 编辑商品:不合法整份拒绝;上架、下架、修改与调整排序写进审计详情,没有变化不记;回来的商品带头衔包类型与能否使用,另带能上架的全部头衔包:只有限定头衔的分类是限定包,只有限定头衔的颜色不列。"""
    assert titles.set_categories([{'name': '长期'}, {'name': '活动'}, {'name': '典藏'}, {'name': '赛季'}]) is None
    assert titles.set_library([_t('A'), _t('E', '红', '活动')]) is None
    assert titles.save_title({'orig': '', 'limited': True, 'name': 'L', 'color': '紫', 'category': '典藏'})[1] is None
    resp = await pp.products_handler(_Req({'products': [{'kind': 'color', 'value': '紫', 'name': '', 'price': 9}]}))
    assert resp.status == 400 and audits == [] and shop.products() == []
    body = _body(await pp.products_handler(_Req({'products': [{'kind': 'category', 'value': '长期', 'name': '', 'price': 30}]})))
    assert body['success'] and body['message'] == '商品已保存'
    assert [(x['kind'], x['value'], x['flavor']) for x in body['packs']] == [('category', '长期', 'long'), ('category', '活动', 'event'), ('category', '典藏', 'limited'), ('color', '红', 'color'), ('color', '蓝', 'color')]
    assert body['products'] == [{'kind': 'category', 'value': '长期', 'name': '长期头衔包', 'price': 30, 'flavor': 'long', 'usable': True}]
    assert audits == [('points', '编辑商店商品', '上架 「长期头衔包 · 长期 · 30 胜点」')]
    rows = [{'kind': 'color', 'value': '红', 'name': '', 'price': 50}, {'kind': 'category', 'value': '长期', 'name': '', 'price': 40}]
    body = _body(await pp.products_handler(_Req({'products': rows})))
    assert [p['name'] for p in body['products']] == ['红色头衔包', '长期头衔包']
    assert audits[-1] == ('points', '编辑商店商品', '上架 「红色头衔包 · 红 · 50 胜点」；修改 「长期头衔包 · 长期 · 30 胜点」 → 「长期头衔包 · 长期 · 40 胜点」')
    body = _body(await pp.products_handler(_Req({'products': rows})))
    assert body['message'] == '商品没有变化' and len(audits) == 2


async def test_backpack_handler_saves_points_and_items_with_audit(pp, audits):
    """★ 编辑背包:胜点与物品一起保存,物品的新增 / 移除 / 改数量与胜点变化各记一条审计;胜点或物品不合法整份拒绝、什么都不写;只有背包的玩家也会列出。"""
    assert titles.set_library([_t('A')]) is None
    pack = {'kind': 'category', 'value': '长期', 'name': '长期头衔包', 'count': 2}
    for body in ({'openid': U1, 'points': -1, 'items': []}, {'openid': U1, 'points': 5, 'items': [dict(pack, count=0)]}):
        assert (await pp.backpack_handler(_Req(body))).status == 400
    assert audits == [] and shop.backpack(U1) == [] and points.balance(U1) == 0
    body = _body(await pp.backpack_handler(_Req({'openid': U1, 'points': 12, 'items': [pack, {'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}]})))
    assert body['success'] and body['message'] == '背包已保存'
    assert audits == [('points', '编辑背包', f'铁蛋 ({U1})：新增 「长期头衔包」 ×2、「徽章」'), ('points', '调整胜点', f'铁蛋 ({U1}) 0 → 12')]
    body = _body(await pp.backpack_handler(_Req({'openid': U2, 'points': 0, 'items': [{'kind': 'custom', 'value': '', 'name': '钥匙', 'count': 3}]})))
    assert [(p['openid'], p['points'], [it['name'] for it in p['items']]) for p in body['players']] == [(U1, 12, ['长期头衔包', '徽章']), (U2, 0, ['钥匙'])]
    audits.clear()
    body = _body(await pp.backpack_handler(_Req({'openid': U1, 'points': 12, 'items': [dict(pack, count=5)]})))
    assert audits == [('points', '编辑背包', f'铁蛋 ({U1})：移除 「徽章」；改数量 「长期头衔包」 2 → 5')]
    assert _body(await pp.backpack_handler(_Req({'openid': U1, 'points': 12, 'items': [dict(pack, count=5)]})))['message'] == '背包没有变化'


async def test_give_handler_adds_items_to_everyone_or_no_one(pp, audits):
    """★ 批量添加:每位玩家都放进同样的物品,还没有记录的玩家以 0 胜点进列表,合记一条审计;有一位放不下时整份拒绝,什么都不写、不记。"""
    assert titles.set_library([_t('A')]) is None
    pack, badge = {'kind': 'category', 'value': '长期', 'name': '长期头衔包', 'count': 2}, {'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}
    points.apply_changes([{'openid': U1, 'op': 'set', 'value': 5}])
    body = _body(await pp.give_handler(_Req({'openids': [U1, U2], 'items': [pack, badge]})))
    assert body['success'] and body['message'] == '已为 2 位玩家添加物品'
    assert [(p['openid'], p['points'], [(it['name'], it['count']) for it in p['items']]) for p in body['players']] == [(U1, 5, [('长期头衔包', 2), ('徽章', 1)]), (U2, 0, [('长期头衔包', 2), ('徽章', 1)])]
    assert audits == [('points', '批量添加物品', f'「长期头衔包」 ×2、「徽章」，共 2 人：铁蛋 ({U1})、{U2}')]
    before = shop.all_backpacks()
    resp = await pp.give_handler(_Req({'openids': ['A' * 32, U1], 'items': [dict(badge, count=99)]}))
    assert resp.status == 400 and _body(resp)['message'] == f'铁蛋 ({U1}) 的「徽章」加上后超过 99 个'
    assert shop.all_backpacks() == before and len(audits) == 1
