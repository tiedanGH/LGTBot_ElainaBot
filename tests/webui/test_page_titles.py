#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「头衔系统」面板接口测试 —— 玩家头衔保存 / 删除、按 OpenID 查昵称、按昵称找玩家、刷新、颜色 / 分类 / 头衔库 / 套装与系列 / 抽取配置保存、头衔库与限定库批量编辑、批量授予十二条路由与审计。

aiohttp 是 webui 的顶层 import,dev 机可能没装 → importorskip 守卫(同 test_webui_pages)。
"""

from __future__ import annotations

import json
import os

import pytest

from plugins.LGTBot_ElainaBot.mod.users import shop, titles

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'
U9 = '99999999999999999999999999999999'


@pytest.fixture
def audits():
    return []


@pytest.fixture
def pt(tmp_path, monkeypatch, audits):
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import titles as page_titles
    for attr, name, kind in (('_players', 'titles.json', dict), ('_colors', 'colors.json', list), ('_categories', 'categories.json', list),
                             ('_library', 'library.json', list), ('_limited', 'limited.json', list), ('_sets', 'sets.json', list), ('_draw', 'draw.json', dict)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_products', 'products.json', list), ('_backpacks', 'backpacks.json', dict)):
        monkeypatch.setattr(shop, attr, titles._JsonFile(str(tmp_path / name), kind))
    monkeypatch.setattr(page_titles.userinfo, 'get_name', lambda uid: {U1: '铁蛋'}.get(uid, ''))
    monkeypatch.setattr(page_titles.userinfo, 'avatar_url', lambda uid: f'https://a/{uid}')
    monkeypatch.setattr(page_titles.audit, 'record', lambda *a, **k: audits.append(a))
    return page_titles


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


def _t(name, color='蓝', category='长期'):
    return {'name': name, 'color': color, 'category': category}


def _rows(items):
    return [dict(p, orig=p['name']) for p in items]


async def test_save_validates_audits_and_returns_the_whole_payload(pt, audits, tmp_path):
    for bad in (ValueError('x'), [U1], {'openid': U1, 'titles': [_t('a\nb')]}, {'openid': 'U1', 'titles': [_t('A')]}):
        resp = await pt.save_handler(_Req(bad))
        assert resp.status == 400 and _body(resp)['success'] is False
    assert audits == [] and titles.all_records() == {}
    resp = await pt.save_handler(_Req({'openid': U1, 'titles': [_t('铁蛋')], 'equipped': '铁蛋'}))     # 限定头衔要先在限定库里新建
    assert resp.status == 400 and '不在头衔库或限定库里' in _body(resp)['message'] and titles.all_records() == {}
    for name, color in (('铁蛋', '蓝'), ('Ace', '粉'), ('Bee', '粉')):
        assert titles.save_title({'orig': '', 'limited': True, 'name': name, 'color': color, 'category': '长期'})[1] is None
    resp = await pt.save_handler(_Req({'openid': U1, 'titles': [{'name': '铁蛋'}], 'equipped': {'铁蛋': 1}}))
    assert resp.status == 400 and _body(resp)['message'] == '当前装备的头衔格式错误' and titles.all_records() == {}

    resp = await pt.save_handler(_Req({'openid': U1, 'titles': [{'name': '铁蛋'}], 'equipped': ['铁蛋']}))
    body = _body(resp)
    assert body['success'] and body['message'] == '已保存'
    assert body['players'] == [{'openid': U1, 'name': '铁蛋', 'avatar': f'https://a/{U1}', 'titles': [_t('铁蛋')], 'equipped': ['铁蛋']}]
    assert body['colors'] == list(titles.DEFAULT_COLORS) and body['categories'] == list(titles.DEFAULT_CATEGORIES)
    assert body['path'] == str(tmp_path)                                 # 数据有好几份文件,只给目录
    assert audits[-1] == ('title', '编辑头衔', f'铁蛋 ({U1})：新增 「铁蛋」；装备 无 → 铁蛋')

    await pt.save_handler(_Req({'openid': U1, 'titles': [_t('铁蛋', '红'), {'name': 'Ace'}], 'equipped': ['Ace', '铁蛋']}))      # 颜色分类跟随限定库
    assert audits[-1][2] == f'铁蛋 ({U1})：新增 「Ace」；装备 铁蛋 → Ace、铁蛋' and titles.get(U1)['titles'][0] == _t('铁蛋')
    resp = await pt.save_handler(_Req({'openid': U1, 'titles': [{'name': '铁蛋', 'count': 0}], 'equipped': []}))
    assert resp.status == 400 and '数量' in _body(resp)['message']
    body = _body(await pt.save_handler(_Req({'openid': U1, 'titles': [{'name': '铁蛋', 'count': 3}, {'name': 'Ace'}, {'name': 'Bee', 'count': 2}], 'equipped': ['Ace', '铁蛋']})))
    assert body['players'][0]['titles'] == [dict(_t('铁蛋'), count=3), _t('Ace', '粉'), dict(_t('Bee', '粉'), count=2)]
    assert audits[-1][2] == f'铁蛋 ({U1})：新增 「Bee」 ×2；改数量 「铁蛋」 1 → 3'
    n = len(audits)
    await pt.save_handler(_Req({'openid': U1, 'titles': titles.get(U1)['titles'], 'equipped': ['Ace', '铁蛋']}))
    assert len(audits) == n                                      # 没变化不记审计

    body = _body(await pt.save_handler(_Req({'openid': U1, 'titles': [], 'equipped': []})))
    assert body['success'] and '已删除' in body['message'] and body['players'] == []


async def test_delete_removes_the_record_and_audits(pt, audits):
    assert (await pt.delete_handler(_Req({'openid': U9}))).status == 404
    assert (await pt.delete_handler(_Req(ValueError('x')))).status == 400
    titles.set_record(U9, [_t('A', '绿'), _t('B', '红')], 'A')
    body = _body(await pt.delete_handler(_Req({'openid': U9})))
    assert body['success'] and body['players'] == [] and titles.get(U9) is None
    assert audits[-1] == ('title', '删除头衔记录', f'{U9}：共 2 个头衔')


async def test_lookup_returns_the_internal_id(pt, union_bind):
    """绑定统一 ID 时按绑定机器人的 OpenID 查,返回统一 ID,后面的保存都用它。"""
    union_bind('E' * 32, U1)
    body = _body(await pt.lookup_handler(_Req(openid='E' * 32)))
    assert (body['openid'], body['name']) == (U1, '铁蛋')


async def test_lookup_requires_32_chars_and_list_sorts_named_first(pt):
    for bad in ('a b', 'U1', U1[:-1], U1 + 'A'):
        assert (await pt.lookup_handler(_Req(openid=bad))).status == 400, bad
    body = _body(await pt.lookup_handler(_Req(openid=U1)))
    assert body == {'success': True, 'openid': U1, 'name': '铁蛋', 'avatar': f'https://a/{U1}', 'exists': False}
    titles.set_record(U2, [_t('A')], None)
    titles.set_record(U1, [_t('B')], None)
    assert _body(await pt.lookup_handler(_Req(openid=U2)))['exists'] is True
    body = _body(await pt.list_handler(_Req()))
    assert body['success'] and [p['openid'] for p in body['players']] == [U1, U2]
    assert body['name_max'] == titles.NAME_MAX_LEN and body['preset_name_max'] == titles.PRESET_NAME_MAX_LEN and body['count_max'] == titles.COUNT_MAX
    assert body['library'] == []


async def test_search_finds_players_by_nickname_and_never_echoes_the_keyword(pt, monkeypatch):
    seen = []

    def fake_search(q, limit):
        seen.append((q, limit))
        return [{'openid': U1, 'name': '铁蛋', 'avatar': 'a1'}, {'openid': U2, 'name': '铁蛋2', 'avatar': 'a2'}]

    monkeypatch.setattr(pt.userinfo, 'search_users', fake_search)
    titles.set_record(U2, [_t('A')], None)
    body = _body(await pt.search_handler(_Req(q=' 铁蛋 ')))
    assert seen == [('铁蛋', 20)]
    assert body == {'success': True, 'results': [{'openid': U1, 'name': '铁蛋', 'avatar': 'a1', 'exists': False},
                                                 {'openid': U2, 'name': '铁蛋2', 'avatar': 'a2', 'exists': True}]}
    for bad in ('', '  ', '长' * 33):
        resp = await pt.search_handler(_Req(q=bad))
        assert resp.status == 400 and (not bad.strip() or bad not in _body(resp)['message'])
    assert len(seen) == 1


async def test_color_and_category_handlers_save_audit_and_refuse_deleting_used_ones(pt, audits):
    assert (await pt.colors_handler(_Req(ValueError('x')))).status == 400
    assert (await pt.colors_handler(_Req({'colors': []}))).status == 400
    titles.set_record(U1, [_t('A')], None)
    rows = _rows(titles.colors())
    i = next(i for i, r in enumerate(rows) if r['name'] == '蓝')
    rows[i].update(name='天蓝', hex='#00AAFF')
    body = _body(await pt.colors_handler(_Req({'colors': rows + [{'name': '金', 'hex': 'ffd700'}]})))
    assert body['success'] and body['colors'][i] == {'name': '天蓝', 'hex': '#00AAFF'} and body['colors'][-1]['hex'] == '#FFD700'
    assert body['players'][0]['titles'] == [_t('A', '天蓝')]                # 头衔跟着颜色改名
    assert audits[-1] == ('title', '编辑头衔颜色', '新增 「金 #FFD700」；修改 「蓝 #2980B9」 → 「天蓝 #00AAFF」')
    n = len(audits)
    await pt.colors_handler(_Req({'colors': _rows(titles.colors())}))
    assert len(audits) == n                                      # 没变化不记审计
    await pt.colors_handler(_Req({'colors': _rows(titles.colors())[::-1]}))
    assert audits[-1][2] == '调整排序'
    resp = await pt.colors_handler(_Req({'colors': [r for r in _rows(titles.colors()) if r['name'] != '天蓝']}))
    assert resp.status == 400 and '在用' in _body(resp)['message']

    body = _body(await pt.categories_handler(_Req({'categories': _rows(titles.categories()) + [{'name': '活动'}]})))
    assert body['success'] and body['categories'] == [{'name': '长期'}, {'name': '活动'}] and body['long_category'] == '长期'
    assert audits[-1] == ('title', '编辑头衔分类', '新增 「活动」')
    n = len(audits)
    resp = await pt.categories_handler(_Req({'categories': [{'name': '活动', 'orig': '活动'}]}))
    assert resp.status == 400 and _body(resp)['message'] == '分类「长期」不能改名或删除' and len(audits) == n
    body = _body(await pt.categories_handler(_Req({'categories': _rows(titles.categories())[::-1]})))
    assert body['categories'] == [{'name': '活动'}, {'name': '长期'}] and audits[-1] == ('title', '编辑头衔分类', '调整排序')


async def test_renaming_colours_and_categories_carries_the_shop_and_backpacks_along(pt):
    """★ 改分类、颜色的名字时,商店商品与背包里的头衔包跟着换,旧名同时给了新的一行也跟着原来那行走;没存上就都不动。"""
    assert titles.set_categories([{'name': '长期', 'orig': '长期'}, {'name': '活动'}]) is None
    assert titles.set_library([_t('A'), _t('E', category='活动')]) is None
    assert shop.set_products([{'kind': 'category', 'value': '活动', 'price': 5}, {'kind': 'color', 'value': '蓝', 'price': 8}]) is None
    assert shop.set_backpack(U1, [{'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'count': 2}, {'kind': 'color', 'value': '蓝', 'name': '蓝色头衔包', 'count': 1}]) is None
    seen = lambda: ([(p['value'], p['name']) for p in shop.products()], [(x['value'], x['name'], x['count']) for x in shop.backpack(U1)])
    before = seen()
    assert (await pt.categories_handler(_Req({'categories': [{'orig': '活动', 'name': '圣诞节'}]}))).status == 400 and seen() == before      # 少了「长期」
    assert (await pt.categories_handler(_Req({'categories': [{'orig': '长期', 'name': '长期'}, {'orig': '活动', 'name': ' 圣诞节 '}, {'name': '活动'}]}))).status == 200
    assert (await pt.colors_handler(_Req({'colors': [dict(r, name='天蓝') if r['name'] == '蓝' else r for r in _rows(titles.colors())]}))).status == 200
    assert seen() == ([('圣诞节', '圣诞节头衔包'), ('天蓝', '天蓝色头衔包')], [('圣诞节', '圣诞节头衔包', 2), ('天蓝', '天蓝色头衔包', 1)])


async def test_title_handlers_save_move_delete_and_audit(pt, audits):
    assert (await pt.title_handler(_Req(ValueError('x')))).status == 400
    assert (await pt.title_handler(_Req({'name': 'A', 'color': '金', 'category': '长期'}))).status == 400 and audits == []
    body = _body(await pt.title_handler(_Req({'orig': '', 'limited': False, 'name': '开发者', 'color': '橙', 'category': '长期'})))
    assert body['success'] and body['message'] == '已新增' and body['library'] == [_t('开发者', '橙')] and body['limited'] == []
    assert audits[-1] == ('title', '编辑头衔库', '新增 「开发者 · 橙 · 长期」')
    titles.set_record(U1, [_t('开发者')], '开发者')
    body = _body(await pt.title_handler(_Req({'orig': '开发者', 'limited': False, 'name': '主创', 'color': '红', 'category': '长期'})))
    assert audits[-1][2] == '修改 「开发者 · 橙 · 长期」 → 「主创 · 红 · 长期」'
    assert body['players'][0]['titles'] == [_t('主创', '红')] and body['players'][0]['equipped'] == ['主创']      # 同步给持有者
    n = len(audits)
    await pt.title_handler(_Req({'orig': '主创', 'limited': False, 'name': '主创', 'color': '红', 'category': '长期'}))
    assert len(audits) == n                                      # 没变化不记审计
    body = _body(await pt.title_handler(_Req({'orig': '主创', 'limited': True, 'name': '主创', 'color': '红', 'category': '长期'})))
    assert body['library'] == [] and body['limited'] == [_t('主创', '红')]
    assert audits[-1] == ('title', '编辑限定库', '「主创 · 红 · 长期」 从头衔库移到限定库')
    # 不论在哪个库都彻底删除,持有者手里的一起移除
    body = _body(await pt.title_delete_handler(_Req({'name': '主创'})))
    assert body['success'] and body['limited'] == [] and body['players'] == []      # U1 只有这一个头衔,记录跟着删掉
    assert audits[-1] == ('title', '编辑限定库', '删除 「主创 · 红 · 长期」，已从 1 位玩家那里移除（1 位装备着，已卸下）')
    assert (await pt.title_delete_handler(_Req({'name': '主创'}))).status == 400
    await pt.title_handler(_Req({'orig': '', 'limited': False, 'name': 'B', 'color': '蓝', 'category': '长期'}))
    titles.set_record(U2, [_t('B')], None)
    body = _body(await pt.title_delete_handler(_Req({'name': 'B'})))
    assert body['library'] == [] and body['limited'] == [] and body['message'] == '已删除，已从 1 位玩家那里移除'
    assert audits[-1] == ('title', '编辑头衔库', '删除 「B · 蓝 · 长期」，已从 1 位玩家那里移除')
    # 一次新增多个:全放进所选的库,有一个不合法就都不写
    body = _body(await pt.title_handler(_Req({'limited': True, 'titles': [_t('甲', '粉'), _t('乙', '粉')]})))
    assert body['success'] and body['added'] == 2 and body['limited'] == [_t('甲', '粉'), _t('乙', '粉')]
    assert audits[-1] == ('title', '编辑限定库', '新增 「甲 · 粉 · 长期」、「乙 · 粉 · 长期」')
    resp = await pt.title_handler(_Req({'limited': False, 'titles': [_t('丙'), _t('甲')]}))
    assert resp.status == 400 and _body(resp)['message'] == '头衔「甲」已存在' and titles.library() == []


async def test_grant_handler_audits_who_got_it_and_reports_skips(pt, audits):
    assert (await pt.grant_handler(_Req(ValueError('x')))).status == 400
    resp = await pt.grant_handler(_Req({'openids': [], 'title': _t('A')}))
    assert resp.status == 400 and audits == []
    titles.set_record(U2, [_t('A', '红')], 'A')
    body = _body(await pt.grant_handler(_Req({'openids': [U1, U2], 'title': _t('A', '红')})))
    assert body['success'] and body['granted'] == 1 and [p['openid'] for p in body['players']] == [U1, U2]
    assert body['message'] == '已授予 1 位玩家，其中 1 人没有头衔，已自动装备；1 位已持有，已跳过'
    assert audits[-1] == ('title', '批量授予头衔', f'「A · 红 · 长期」（限定），共 1 人：铁蛋 ({U1})；其中 1 人没有头衔，已自动装备；1 人已持有，跳过')
    n = len(audits)
    body = _body(await pt.grant_handler(_Req({'openids': [U1], 'title': _t('A', '红')})))
    assert body['success'] and body['granted'] == 0 and body['message'] == '所选玩家都已持有所选头衔' and len(audits) == n
    pt.titles.set_library([dict(_t('星'), orig=''), dict(_t('月'), orig='')])
    assert pt.titles.set_sets([{'name': '星月', 'kind': 'set', 'titles': ['星', '月']}]) is None
    body = _body(await pt.grant_handler(_Req({'openids': [U1], 'title': {'set': '星月'}})))
    assert body['success'] and [t['name'] for t in body['players'][0]['titles']] == ['A', '星', '月']
    assert audits[-1] == ('title', '批量授予头衔', f'「星月 · 蓝 · 长期」（套装），共 1 人：铁蛋 ({U1})')
    # 面板一次多选:审计列出全部所选
    assert pt.titles.set_library([dict(_t('星'), orig='星'), dict(_t('月'), orig='月'), dict(_t('日'), orig='')]) is None
    body = _body(await pt.grant_handler(_Req({'openids': [U1, U2], 'titles': [{'name': '日'}, {'name': 'A'}]})))
    assert body['success'] and body['granted'] == 2 and [t['name'] for t in body['players'][1]['titles']] == ['A', '日']
    assert audits[-1] == ('title', '批量授予头衔', f'「日 · 蓝 · 长期」、「A · 红 · 长期」（限定），共 2 人：铁蛋 ({U1})、{U2}')


async def test_library_handler_batch_edits_reorders_and_audits(pt, audits):
    """★ 批量编辑头衔库:改名同步给持有者,删掉有人持有的移进限定库,同分类同颜色内调过先后记「调整排序」;格式不对或重名整份拒绝不写盘,没变化不记审计。"""
    assert titles.set_library([_t('A'), _t('B'), _t('C'), _t('D', '粉'), _t('E')]) is None
    assert titles.set_record(U1, [_t('A'), _t('E')], ['E']) is None
    before = titles.library()
    assert [t['name'] for t in before] == ['D', 'A', 'B', 'C', 'E']          # 先分类再颜色,同组按录入顺序
    for bad in (ValueError('x'), {'titles': []}, {'limited': False, 'titles': 'x'}, {'limited': False, 'titles': [dict(_t('A'), orig='A'), dict(_t('A'), orig='B')]}):
        resp = await pt.library_handler(_Req(bad))
        assert resp.status == 400 and _body(resp)['success'] is False
    assert titles.library() == before and audits == []
    rows = [dict(_t('A2'), orig='A'), dict(_t('C'), orig='C'), dict(_t('B'), orig='B'), dict(_t('D', '紫'), orig='D')]
    body = _body(await pt.library_handler(_Req({'limited': False, 'titles': rows})))
    assert body['success'] and body['message'] == '头衔库已保存'
    assert [t['name'] for t in body['library']] == ['D', 'A2', 'C', 'B'] and [t['name'] for t in body['limited']] == ['E']
    assert {t['name'] for t in titles.get(U1)['titles']} == {'A2', 'E'} and titles.get(U1)['equipped'] == ['E']
    assert audits == [('title', '编辑头衔库', '修改 「A · 蓝 · 长期」 → 「A2 · 蓝 · 长期」、「D · 粉 · 长期」 → 「D · 紫 · 长期」；删除 「E · 蓝 · 长期」（有人持有，已移到限定库）；调整排序')]
    audits.clear()
    assert _body(await pt.library_handler(_Req({'limited': False, 'titles': _rows(titles.library())})))['success'] and audits == []
    # 移走的头衔排在哪都不算调整排序,改了名的按新名字写
    rows = [r for r in _rows(titles.library()) if r['name'] != 'A2'] + [dict(_t('A3'), orig='A2', move=True)]
    body = _body(await pt.library_handler(_Req({'limited': False, 'titles': rows})))
    assert [t['name'] for t in body['library']] == ['D', 'C', 'B'] and [t['name'] for t in body['limited']] == ['E', 'A3']
    assert audits == [('title', '编辑头衔库', '修改 「A2 · 蓝 · 长期」 → 「A3 · 蓝 · 长期」；移入限定库 「A3 · 蓝 · 长期」')]


async def test_library_handler_batch_edits_the_limited_library(pt, audits):
    """★ 批量编辑限定库:改名同步给持有者,可以移回头衔库,没人持有的才能删,不能和头衔库重名;审计写明移回、删除了哪些。"""
    assert titles.set_library([_t('L')]) is None
    for name, color in (('X', '粉'), ('Y', '粉'), ('Z', '蓝')):
        assert titles.save_title({'orig': '', 'limited': True, 'name': name, 'color': color, 'category': '长期'})[1] is None
    assert titles.set_record(U1, [_t('X', '粉'), _t('Y', '粉')], ['X']) is None
    resp = await pt.library_handler(_Req({'limited': True, 'titles': [dict(_t('L'), orig='')]}))
    assert resp.status == 400 and _body(resp)['message'] == '头衔「L」已在头衔库里' and audits == []
    resp = await pt.library_handler(_Req({'limited': True, 'titles': [dict(_t('Y', '粉'), orig='Y'), dict(_t('Z'), orig='Z')]}))
    assert resp.status == 400 and _body(resp)['message'] == '头衔「X」有 1 位玩家持有，不能在批量编辑里删除' and audits == []
    rows = [dict(_t('X', '粉'), orig='X', move=True), dict(_t('Y2', '粉'), orig='Y')]
    body = _body(await pt.library_handler(_Req({'limited': True, 'titles': rows})))
    assert body['success'] and body['message'] == '限定库已保存' and [t['name'] for t in body['limited']] == ['Y2'] and [t['name'] for t in body['library']] == ['X', 'L']
    assert titles.get(U1) == {'titles': [_t('X', '粉'), _t('Y2', '粉')], 'equipped': ['X']}
    assert audits == [('title', '编辑限定库', '修改 「Y · 粉 · 长期」 → 「Y2 · 粉 · 长期」；移回头衔库 「X · 粉 · 长期」；删除 「Z · 蓝 · 长期」')]


async def test_sets_handler_saves_and_audits(pt, audits):
    assert (await pt.sets_handler(_Req(ValueError('x')))).status == 400
    pt.titles.set_library([dict(_t('A'), orig=''), dict(_t('B'), orig=''), dict(_t('C', '红'), orig='')])
    resp = await pt.sets_handler(_Req({'sets': [{'name': '星月', 'kind': 'set', 'titles': ['A', 'C']}]}))
    assert resp.status == 400 and '颜色和分类' in _body(resp)['message'] and audits == []
    body = _body(await pt.sets_handler(_Req({'sets': [{'name': '星月', 'kind': 'set', 'titles': ['A', 'B']}]})))
    assert body['success'] and body['sets'] == [{'name': '星月', 'kind': 'set', 'titles': ['A', 'B'], 'color': '蓝', 'category': '长期', 'limited': False}]
    assert audits[-1] == ('title', '编辑套装与系列', '新增 套装「星月」（A、B）')
    body = _body(await pt.sets_handler(_Req({'sets': [{'orig': '星月', 'name': '星辰', 'kind': 'series', 'titles': ['A', 'B']}]})))
    assert audits[-1][2] == '修改 套装「星月」（A、B） → 系列「星辰」（A、B）'
    n = len(audits)
    await pt.sets_handler(_Req({'sets': [{'orig': '星辰', 'name': '星辰', 'kind': 'series', 'titles': ['A', 'B']}]}))
    assert len(audits) == n
    await pt.sets_handler(_Req({'sets': []}))
    assert audits[-1][2] == '删除 系列「星辰」（A、B）'


async def test_sets_move_between_the_libraries_with_the_moved_titles_audited(pt, audits):
    """★ 套装弹窗选另一个库:审计写明套装在哪个库、哪些头衔跟着换了库;批量编辑整组移动照常记,批量授予标「限定套装」。"""
    assert titles.set_library([_t('A'), _t('B')]) is None and titles.add_titles([_t('L')], True)[1] is None
    row = {'name': '星月', 'kind': 'set', 'titles': ['A', 'B', 'L'], 'limited': True}
    body = _body(await pt.sets_handler(_Req({'sets': [row]})))
    assert body['success'] and body['library'] == [] and [t['name'] for t in body['limited']] == ['L', 'A', 'B'] and body['sets'][0]['limited'] is True
    assert audits == [('title', '编辑套装与系列', '新增 限定套装「星月」（A、B、L）；移入限定库 「A · 蓝 · 长期」、「B · 蓝 · 长期」')]
    body = _body(await pt.grant_handler(_Req({'openids': [U1], 'titles': [{'set': '星月'}]})))
    assert body['success'] and audits[-1][2] == f'「星月 · 蓝 · 长期」（限定套装），共 1 人：铁蛋 ({U1})；其中 1 人没有头衔，已自动装备'
    body = _body(await pt.sets_handler(_Req({'sets': [dict(row, orig='星月', titles=['A', 'B'], limited=False)]})))
    assert body['success'] and [t['name'] for t in body['library']] == ['A', 'B'] and [t['name'] for t in body['limited']] == ['L']
    assert audits[-1][2] == '修改 限定套装「星月」（A、B、L） → 套装「星月」（A、B）；移回头衔库 「A · 蓝 · 长期」、「B · 蓝 · 长期」'
    body = _body(await pt.library_handler(_Req({'limited': False, 'titles': [dict(r, move=True) for r in _rows(titles.library())]})))
    assert body['success'] and body['library'] == [] and body['sets'][0]['limited'] is True
    assert audits[-1] == ('title', '编辑头衔库', '移入限定库 「A · 蓝 · 长期」、「B · 蓝 · 长期」')


async def test_draw_handler_saves_and_audits_as_a_config_change(pt, audits):
    assert (await pt.draw_handler(_Req(ValueError('x')))).status == 400
    body = _body(await pt.list_handler(_Req()))
    assert body['draw'] == titles.draw_config() and body['draw_limit_max'] == titles.DRAW_LIMIT_MAX
    cfg = dict(body['draw'], colors=[{'color': '蓝', 'percent': 80}, {'color': '紫', 'percent': 30}])
    resp = await pt.draw_handler(_Req(cfg))
    assert resp.status == 400 and '100%' in _body(resp)['message'] and audits == []
    resp = await pt.draw_handler(_Req({k: v for k, v in body['draw'].items() if k != 'repeat'}))
    assert resp.status == 400 and _body(resp)['message'] == '获取模式格式错误' and audits == []
    cfg = dict(body['draw'], daily_limit=5, chance=3, colors=[{'color': '蓝', 'percent': 90}, {'color': '紫', 'percent': 10}], groups=[U1])
    body = _body(await pt.draw_handler(_Req(cfg)))
    assert body['success'] and body['draw']['groups'] == [U1] and body['draw']['daily_limit'] == 5
    assert audits[-1] == ('config', '编辑头衔获取配置', f'每日上限 3 次 → 5 次；获取概率 2.5% → 3%；颜色概率 蓝 60% / 紫 30% / 粉 7% / 红 3% → 蓝 90% / 紫 10%；新增开放群聊 {U1}')
    n = len(audits)
    await pt.draw_handler(_Req(dict(cfg, groups=[U2])))
    assert len(audits) == n + 1 and audits[-1][2] == f'新增开放群聊 {U2}；移除开放群聊 {U1}'
    await pt.draw_handler(_Req(dict(cfg, groups=[U2])))
    assert len(audits) == n + 1                                  # 没变化不记审计
    body = _body(await pt.draw_handler(_Req(dict(cfg, groups=[U2], repeat=False))))
    assert body['draw']['repeat'] is False and audits[-1][2] == '获取模式 可重复 → 不重复'


async def test_draw_handler_audits_switches_limits_and_the_pack(pt, audits):
    """★ 开关、不限次数与头衔包的改动写进审计,头衔包的几项带「头衔包」,没起名字的写默认名;不合法不写、不记。"""
    pt.titles.set_categories([{'name': '长期', 'orig': '长期'}, {'name': '圣诞节'}])
    pt.titles.set_library([dict(_t('A'), orig=''), dict(_t('B', category='圣诞节'), orig='')])
    cfg = titles.draw_config()
    pack = dict(cfg['pack'], enabled=True, value='圣诞节')
    resp = await pt.draw_handler(_Req(dict(cfg, pack=dict(pack, value=''))))
    assert resp.status == 400 and _body(resp)['message'] == '开启头衔包获取前请选择头衔包' and audits == []
    resp = await pt.draw_handler(_Req({k: v for k, v in cfg.items() if k != 'pack'}))        # 更新前打开的页面不会带上头衔包
    assert resp.status == 400 and '刷新页面' in _body(resp)['message'] and audits == []
    body = _body(await pt.draw_handler(_Req(dict(cfg, enabled=False, daily_limit=None, pack=pack))))
    assert body['draw']['daily_limit'] is None and body['draw']['pack'] == dict(pack, chance=4.0)
    assert audits[-1] == ('config', '编辑头衔获取配置', '头衔获取 开启 → 关闭；每日上限 3 次 → 不限；头衔包获取 关闭 → 开启；头衔包 未选择 → 「圣诞节头衔包」（分类 圣诞节）')
    await pt.draw_handler(_Req(dict(cfg, enabled=False, daily_limit=None, pack=dict(pack, daily_limit=None, chance=5, kind='color', value='蓝', name='节日礼包'))))
    assert audits[-1][2] == '头衔包每日上限 3 次 → 不限；头衔包获取概率 4% → 5%；头衔包 「圣诞节头衔包」（分类 圣诞节） → 「节日礼包」（颜色 蓝）'


async def test_draw_handler_keeps_group_notes_and_audits_them(pt, audits):
    """抽取群的行尾注释随配置保存;审计里新增 / 移除的群带上注释,只改了注释的群另列。"""
    cfg = dict(titles.draw_config(), groups=[U1])
    await pt.draw_handler(_Req(cfg))
    body = _body(await pt.draw_handler(_Req(dict(cfg, groups=[f'{U1} #主群', f'{U2}  # 测试群']))))
    assert body['success'] and body['draw']['groups'] == [U1, U2] and body['draw']['group_notes'] == {U1: '主群', U2: ' 测试群'}
    assert audits[-1][2] == f'新增开放群聊 {U2}（测试群）；修改开放群聊注释 {U1}（无 → 主群）'
    await pt.draw_handler(_Req(dict(cfg, groups=[U1])))
    assert audits[-1][2] == f'移除开放群聊 {U2}（测试群）；修改开放群聊注释 {U1}（主群 → 无）'


def test_get_data_is_safe_to_embed(pt, monkeypatch):
    titles.set_record(U1, [_t('A')], None)
    monkeypatch.setattr(pt.userinfo, 'get_name', lambda uid: '</script><b>')
    assert '</script>' not in pt.get_data()
    assert os.path.isabs(json.loads(pt.get_data())['path'])
