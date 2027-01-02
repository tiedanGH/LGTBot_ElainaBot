#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""胜点商店与背包测试 —— users.shop 的商品与背包读写校验、购买与使用,titles.open_pack 的开包范围,points 的扣点与退回,以及「商店」「背包」两条指令。

被测行为:
  · 商品:分类下要有头衔、颜色要在头衔库里有头衔(只有限定头衔不算)才能上架,名称留空用默认名且不能重名,价格为正整数,行序即序号
  · 购买:按序号或名称买,胜点不够不扣、不放;买到的放进背包,同一种叠加数量
  · 使用:头衔包按范围开出头衔并扣掉一个,不重复模式下已集齐也照样开出重复的;不能使用、没有可获得的头衔都不扣;分类包只开该分类,颜色包只开该颜色,都开不出限定头衔
  · 胜利获得的头衔包:与买到的同一种就叠加,没获得或今日次数用完时背包不变,放不下时标 full
  · 自定义奖章:和自定义物品一样不能使用,同名也各算一种;背包图里画成花边奖章,自定义与认不出的物品画问号
  · 批量添加:同样的物品放进多位玩家的背包,同一种叠加,没有胜点与背包的玩家也可以;有一位放不下或物品不合法时谁的都不写
  · 上限:商店最多 100 件商品;背包最多 100 种物品,每种最多 99 个,买不下时不扣胜点;读到超过 99 个的按 99 算
  · 限定包:只有限定头衔的分类是限定包,只开这个分类的限定头衔;分类里加了库内头衔立刻变成活动包;类型与能否使用都实时判断
  · 放入背包:头衔包不用先上架,有可获得的头衔就能放入,开不出头衔的不放行;背包里原本就有的照常能保存
  · 改名:颜色 / 分类改名后商品与背包里的头衔包一起换,默认名称跟着换、自己起的不变;背包里成了同一种的合并数量,商品会重名时保留原名称;改名前打开的页面写不回旧名
  · 指令:按钮一律回填;购买成功挂「立即使用」与「我的背包」并记审计;找不到不复述输入;使用的提示同胜利获取,还有剩下的挂「继续使用」与「我的头衔」,不能使用的带 ❌,找不到物品只挂「我的背包」;「商店」「背包」把胜点与带类型的物品交给图片渲染,走图床时买得起才挂「购买物品」,背包图始终挂「查看商店」、有能使用的物品时左边再挂「使用物品」
"""

from __future__ import annotations

import random
import re
from unittest.mock import AsyncMock, MagicMock

import pytest

from plugins.LGTBot_ElainaBot.mod import dispatcher
from plugins.LGTBot_ElainaBot.mod.users import points, shop, titles

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    """头衔、胜点、商店各用一份临时数据。"""
    for attr, name, kind in (('_players', 'titles.json', dict), ('_colors', 'colors.json', list), ('_categories', 'categories.json', list),
                             ('_library', 'library.json', list), ('_limited', 'limited.json', list), ('_sets', 'sets.json', list), ('_draw', 'draw.json', dict),
                             ('_draw_counts', 'draw_counts.json', dict)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_points', 'points.json', dict), ('_config', 'points_config.json', dict), ('_daily', 'points_daily.json', dict)):
        monkeypatch.setattr(points, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_products', 'products.json', list), ('_backpacks', 'backpacks.json', dict)):
        monkeypatch.setattr(shop, attr, titles._JsonFile(str(tmp_path / name), kind))
    assert titles.set_categories([{'name': '长期'}, {'name': '活动'}]) is None
    assert titles.set_library([_t('A', '蓝'), _t('B', '红'), _t('E', '蓝', '活动')]) is None
    assert titles.save_title({'orig': '', 'limited': True, 'name': 'L', 'color': '紫', 'category': '长期'})[1] is None


def _t(name, color='蓝', category='长期'):
    return {'name': name, 'color': color, 'category': category}


def _p(kind='category', value='长期', price=10, name=''):
    return {'kind': kind, 'value': value, 'name': name, 'price': price}


def _item(kind='category', value='长期', name='', count=1):
    return {'kind': kind, 'value': value, 'name': name or titles.pack_name(kind, value), 'count': count}


def _more_packs():
    """圣诞节只有限定头衔,赛季的头衔是没有获取概率的绿色,典藏还没有头衔;紫色只有限定头衔。"""
    assert titles.set_categories([{'name': c} for c in ('长期', '活动', '圣诞节', '赛季', '典藏')]) is None
    assert titles.set_library(titles.library() + [_t('G', '绿', '赛季')]) is None
    assert titles.save_title({'orig': '', 'limited': True, 'name': 'M', 'color': '紫', 'category': '圣诞节'})[1] is None


def _rename(kind, **moved):
    """按面板保存的方式改颜色 / 分类的名字:其余照旧。"""
    presets, save = (titles.colors(), titles.set_colors) if kind == 'color' else (titles.categories(), titles.set_categories)
    assert save([dict(p, orig=p['name'], name=moved.get(p['name'], p['name'])) for p in presets]) is None
    shop.rename_packs(kind, {p['name']: moved.get(p['name'], p['name']) for p in presets})


def _give(uid, n):
    assert points.apply_changes([{'openid': uid, 'op': 'set', 'value': n}])[1] is None


# ─────────────────────────────────────────────────────────────────────────
# 数据层
# ─────────────────────────────────────────────────────────────────────────


def test_products_need_obtainable_titles_unique_names_and_positive_prices():
    for rows, err in (([_p('x')], '第 1 个商品格式错误'), ([_p('color', '紫')], '第 1 个商品：这个颜色只有限定头衔或还没有头衔'),     # 紫色只有限定头衔
                      ([_p('category', '赛季')], '第 1 个商品：这个分类下还没有头衔'), ([_p(price=0)], '第 1 个商品的价格应为 1–1000000 的整数'),
                      ([_p(), _p(name='长期头衔包')], '商品「长期头衔包」重复'), ([_p(name='名' * 13)], '第 1 个商品：商品名称最多 12 个字'), ('x', '商品格式错误')):
        assert shop.set_products(rows) == err
    assert shop.products() == []
    assert shop.set_products([_p('color', '蓝', 80), _p(price=30, name=' 新手礼包 '), _p('category', '活动', 50)]) is None
    assert shop.products() == [{'kind': 'color', 'value': '蓝', 'name': '蓝色头衔包', 'price': 80}, {'kind': 'category', 'value': '长期', 'name': '新手礼包', 'price': 30},
                               {'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'price': 50}]


def test_spend_only_when_enough_and_refund_gives_back():
    _give(U1, 30)
    assert points.spend(U1, 50) is None and points.balance(U1) == 30
    assert points.spend(U1, 30) == 0 and points.balance(U1) == 0 and U1 not in points.all_points()
    points.refund(U1, 30)
    assert points.balance(U1) == 30


def test_buy_by_index_or_name_stacks_and_never_charges_on_failure():
    assert shop.set_products([_p(price=30), _p('color', '蓝', 80)]) is None
    _give(U1, 100)
    assert shop.buy(U1, '3') == (None, 'missing') and shop.buy(U1, '不存在') == (None, 'missing')
    res, err = shop.buy(U1, '2')
    assert err == '' and res['points'] == 20 and res['count'] == 1 and res['product']['name'] == '蓝色头衔包'
    res, err = shop.buy(U1, '蓝色头衔包')
    assert err == 'poor' and res['points'] == 20 and points.balance(U1) == 20      # 不够:不扣
    _give(U1, 60)
    shop.buy(U1, '1')
    assert shop.buy(U1, '长期头衔包')[0]['count'] == 2
    assert shop.backpack(U1) == [{'kind': 'color', 'value': '蓝', 'name': '蓝色头衔包', 'count': 1}, {'kind': 'category', 'value': '长期', 'name': '长期头衔包', 'count': 2}]
    assert points.balance(U1) == 0 and shop.backpack(U2) == []


def test_shop_holds_100_products_and_backpacks_100_kinds_of_99_each():
    assert shop.set_products([_p(name=f'商品{i}') for i in range(101)]) == '商品最多 100 个'
    assert shop.set_products([_p(name=f'商品{i}') for i in range(100)]) is None
    assert shop.set_backpack(U1, [{'kind': 'custom', 'value': '', 'name': 'X', 'count': 100}]) == '第 1 个物品的数量应为 1–99 的整数'
    _give(U1, 1000)
    assert shop.set_backpack(U1, [{'kind': 'category', 'value': '长期', 'name': '商品0', 'count': 99}]) is None
    assert shop.buy(U1, '商品0') == ({'product': shop.products()[0]}, 'stack') and points.balance(U1) == 1000      # 这种已有 99 个
    assert shop.set_backpack(U1, [{'kind': 'custom', 'value': '', 'name': f'物品{i}', 'count': 1} for i in range(100)]) is None
    assert shop.buy(U1, '商品1')[1] == 'full' and points.balance(U1) == 1000                                      # 已有 100 种
    shop._backpacks.save({U1: [{'kind': 'custom', 'value': '', 'name': '旧物品', 'count': 500}]})
    assert shop.backpack(U1) == [{'kind': 'custom', 'value': '', 'name': '旧物品', 'count': 99}]                     # 超过上限的按上限读


def test_packs_won_land_in_the_backpack_and_stack_with_bought_ones():
    """★ 胜利获得的头衔包放进背包,和买到的同一种就叠加;没获得、今日次数用完时背包不变;种类或数量到上限时标 full、不放进去。"""
    rng = lambda v: type('R', (), {'random': staticmethod(lambda: v)})
    pack = {'enabled': True, 'daily_limit': 3, 'chance': 50, 'kind': 'category', 'value': '长期', 'name': ''}
    assert titles.set_draw_config(dict(titles.draw_config(), pack=pack)) is None
    assert shop.set_products([_p(price=30)]) is None
    _give(U1, 30)
    shop.buy(U1, '1')
    item = {'kind': 'category', 'value': '长期', 'name': '长期头衔包'}
    assert shop.win_pack(U1, rng(0.9)) == {'remaining': 2, 'hit': False, 'item': None} and shop.backpack(U1) == [dict(item, count=1)]
    assert shop.win_pack(U1, rng(0.0)) == {'remaining': 1, 'hit': True, 'item': item, 'full': False} and shop.backpack(U1) == [dict(item, count=2)]
    assert shop.set_backpack(U1, [dict(item, count=99)]) is None
    assert shop.win_pack(U1, rng(0.0))['full'] is True and shop.backpack(U1) == [dict(item, count=99)]
    assert shop.win_pack(U1, rng(0.0)) is None
    full = [{'kind': 'custom', 'value': '', 'name': f'物品{i}', 'count': 1} for i in range(100)]
    assert shop.set_backpack(U2, full) is None
    assert shop.win_pack(U2, rng(0.0))['full'] is True and shop.backpack(U2) == full


def test_use_opens_packs_within_their_scope_and_never_gives_limited_titles(monkeypatch):
    monkeypatch.setattr(titles, '_rng', random.Random(7))
    assert shop.set_backpack(U1, [{'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'count': 5},
                                  {'kind': 'color', 'value': '红', 'name': '红色头衔包', 'count': 1}]) is None
    res, err = shop.use(U1, '活动头衔包')
    assert err == '' and [t['name'] for t in res['result']['titles']] == ['E'] and res['left'] == 4      # 分类包只开该分类
    res, err = shop.use(U1, '2')
    assert err == '' and [t['name'] for t in res['result']['titles']] == ['B'] and res['left'] == 0      # 颜色包只开该颜色,用完从背包里拿掉
    assert shop.backpack(U1) == [{'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'count': 4}]
    assert {t['name'] for t in titles.get(U1)['titles']} == {'E', 'B'}
    for _ in range(20):
        r = titles.open_pack(U1, 'category', '长期')
        assert all(t['name'] != 'L' for t in r['titles'])               # 长期里的限定头衔开不出来


def test_use_keeps_the_item_only_when_nothing_can_be_given():
    assert titles.set_draw_config(dict(titles.draw_config(), repeat=False)) is None
    shop._backpacks.save({U1: [_item(value='活动', count=2), {'kind': 'custom', 'value': '', 'name': '纪念徽章', 'count': 1}, _item('color', '紫')]})
    assert shop.use(U1, '活动头衔包')[1] == ''
    res, err = shop.use(U1, '活动头衔包')                                    # 不重复模式下已集齐也照样开,发一个重复的
    assert err == '' and res['result']['dup'] and [t['name'] for t in res['result']['titles']] == ['E'] and res['left'] == 0
    assert {t['name']: t.get('count', 1) for t in titles.get(U1)['titles']} == {'E': 2}
    assert shop.use(U1, '纪念徽章')[1] == 'unusable'
    assert shop.use(U1, '紫色头衔包')[1] == 'empty'                         # 紫色只有限定头衔
    assert shop.use(U1, '9') == (None, 'missing')
    assert [it['count'] for it in shop.backpack(U1)] == [1, 1]
    assert [(d['flavor'], d['usable']) for d in map(shop.describe, shop.backpack(U1))] == [('', False), ('color', False)]


def test_limited_only_category_is_a_limited_pack_until_it_gets_library_titles(monkeypatch):
    """★ 分类里只有限定头衔时是限定包,能上架,只开这个分类的限定头衔;分类里加了库内头衔立刻变成活动包,只开库内头衔;没有头衔的分类无法使用。"""
    monkeypatch.setattr(titles, '_rng', random.Random(3))
    assert titles.set_categories([{'name': '长期'}, {'name': '活动'}, {'name': '圣诞节'}, {'name': '赛季'}]) is None
    for name, color in (('M', '紫'), ('N', '红')):
        assert titles.save_title({'orig': '', 'limited': True, 'name': name, 'color': color, 'category': '圣诞节'})[1] is None
    assert [titles.pack_state('category', c) for c in ('长期', '活动', '圣诞节', '赛季')] == [('long', True), ('event', True), ('limited', True), ('event', False)]
    assert shop.set_products([_p('category', '圣诞节', 20)]) is None
    item = shop.products()[0]
    assert item['name'] == '圣诞节头衔包' and shop.describe(item) == dict(item, flavor='limited', usable=True)
    opened = [titles.open_pack(U1, 'category', '圣诞节') for _ in range(30)]
    assert {r['titles'][0]['name'] for r in opened} == {'M', 'N'} and {r['flavor'] for r in opened} == {'limited'}     # 长期里的限定头衔 L 开不出
    assert titles.set_library(titles.library() + [_t('X', '蓝', '圣诞节')]) is None
    assert shop.describe(item) == dict(item, flavor='event', usable=True)
    assert {titles.open_pack(U1, 'category', '圣诞节')['titles'][0]['name'] for _ in range(10)} == {'X'}


def test_packs_lists_every_sellable_pack_with_its_type():
    """★ 先分类后颜色、按预设顺序,带默认名、类型与能否开出头衔;没有头衔的分类、只有限定头衔的颜色不列,和能不能上架一致。"""
    _more_packs()
    assert titles.packs() == [{'kind': kind, 'value': value, 'name': titles.pack_name(kind, value), 'flavor': flavor, 'usable': usable} for kind, value, flavor, usable in (
        ('category', '长期', 'long', True), ('category', '活动', 'event', True), ('category', '圣诞节', 'limited', True), ('category', '赛季', 'event', False),
        ('color', '红', 'color', True), ('color', '蓝', 'color', True), ('color', '绿', 'color', True))]
    listed = {(p['kind'], p['value']) for p in titles.packs()}
    assert all(titles.pack_ok(kind, p['name']) == ((kind, p['name']) in listed) for kind, presets in (('category', titles.categories()), ('color', titles.colors())) for p in presets)


def test_packs_go_in_without_being_on_sale_as_long_as_they_can_give_a_title():
    """★ 编辑背包与批量添加:头衔包不用先上架,有可获得的头衔就行,限定包也可以;颜色只有限定头衔、分类没有头衔或头衔的颜色都没有获取概率时不放行,背包不变;编辑背包时原本就有的照常能保存,批量添加不行。"""
    _more_packs()
    good = [_item(), _item(value='圣诞节'), _item('color', '绿', '绿绿礼包')]
    assert shop.products() == [] and shop.set_backpack(U1, good) is None and shop.give([U2], good)[1] is None
    for bad in (_item('color', '紫'), _item(value='典藏'), _item(value='赛季')):
        assert shop.set_backpack(U1, [*good, bad]) == '第 4 个物品没有可获得的头衔，不能放入背包'
        assert shop.give([U2], [_item(), bad]) == (None, '第 2 个物品没有可获得的头衔，不能放入背包')
    assert shop.backpack(U1) == shop.backpack(U2) == good
    shop._backpacks.save({U1: [_item('color', '紫')]})
    assert shop.give([U1], [_item('color', '紫')])[1] == '第 1 个物品没有可获得的头衔，不能放入背包'
    assert shop.set_backpack(U1, [_item(), _item('color', '紫', count=3)]) is None and shop.backpack(U1) == [_item(), _item('color', '紫', count=3)]


def test_packs_follow_category_and_colour_renames():
    """★ 分类 / 颜色改名后商品与每位玩家背包里的头衔包一起换,照样能用、买到的照样叠加;默认名称跟着换,自己起的名称不变;互换名字不串;自定义物品与不相关的不动。"""
    assert titles.set_draw_config(titles.draw_config()) is None
    assert titles.set_categories([{'name': '长期'}, {'name': '活动'}, {'name': '赛季'}]) is None
    assert titles.set_library(titles.library() + [_t('S', '红', '赛季')]) is None
    assert shop.set_products([_p('category', '活动', 50), _p('category', '活动', 60, '节日礼包'), _p('color', '蓝', 80), _p('category', '赛季')]) is None
    badge = {'kind': 'custom', 'value': '', 'name': '活动头衔包', 'count': 1}
    assert shop.set_backpack(U1, [_item(value='活动', count=2), _item(value='活动', name='节日礼包'), badge, _item('color', '蓝')]) is None
    assert shop.set_backpack(U2, [_item(value='赛季'), _item('color', '蓝', '蓝蓝礼包', 3)]) is None
    _rename('category', 活动='圣诞节')
    _rename('color', 蓝='天蓝')
    assert shop.products() == [_p('category', '圣诞节', 50, '圣诞节头衔包'), _p('category', '圣诞节', 60, '节日礼包'), _p('color', '天蓝', 80, '天蓝色头衔包'), _p('category', '赛季', name='赛季头衔包')]
    assert shop.backpack(U1) == [_item(value='圣诞节', count=2), _item(value='圣诞节', name='节日礼包'), badge, _item('color', '天蓝')]
    assert shop.backpack(U2) == [_item(value='赛季'), _item('color', '天蓝', '蓝蓝礼包', 3)]
    assert all(shop.describe(x)['usable'] for x in shop.products() + shop.backpack(U2))
    _give(U1, 50)
    assert shop.buy(U1, '圣诞节头衔包')[0]['count'] == 3 and shop.use(U1, '圣诞节头衔包')[1] == ''
    _rename('category', 圣诞节='赛季', 赛季='圣诞节')
    assert [(p['value'], p['name']) for p in shop.products()] == [('赛季', '赛季头衔包'), ('赛季', '节日礼包'), ('天蓝', '天蓝色头衔包'), ('圣诞节', '圣诞节头衔包')]
    assert shop.backpack(U2)[0] == _item(value='圣诞节')


def test_renames_never_lose_packs_or_products_that_end_up_alike():
    """★ 换完成了同一种的合并数量,超过上限按上限算;商品换完会重名时名称都不变,一件也不少;分类改名不动同名颜色的头衔包;没有要换的就不写盘。"""
    assert shop.set_products([_p('category', '活动', 50), _p(name='圣诞头衔包')]) is None
    shop._backpacks.save({U1: [_item(value='圣诞', count=2), _item('color', '活动'), _item(value='活动', count=3)], U2: [_item(value='活动', count=98), _item(value='圣诞', count=9)], 'X': '坏数据'})     # 圣诞是早先删掉的分类
    _rename('category', 活动='圣诞')
    assert shop.products() == [_p('category', '圣诞', 50, '活动头衔包'), _p(name='圣诞头衔包')]
    assert shop._backpacks.load() == {U1: [_item(value='圣诞', count=5), _item('color', '活动')], U2: [_item(value='圣诞', count=99)], 'X': '坏数据'}
    saved = [shop._products.load(), shop._backpacks.load()]
    _rename('category')
    assert shop._products.load() is saved[0] and shop._backpacks.load() is saved[1]


def test_pages_opened_before_a_rename_cannot_put_the_old_name_back():
    """★ 改名前打开的编辑背包页面保存时要求刷新,背包不变;背包里原本就有的、分类已经不在的照常能保存。"""
    stale = [_item(), _item(value='活动', count=2)]
    assert shop.set_backpack(U1, stale) is None
    _rename('category', 活动='圣诞节')
    assert shop.set_backpack(U1, stale) == '第 2 个物品的分类已改名或删除，请刷新后再编辑'
    assert shop.set_backpack(U1, [_item('color', '金')]) == '第 1 个物品的颜色已改名或删除，请刷新后再编辑'
    assert shop.backpack(U1) == [_item(), _item(value='圣诞节', count=2)]
    shop._backpacks.save({U1: [_item(value='赛季', count=2)]})
    assert shop.set_backpack(U1, [_item(value='赛季')]) is None and shop.backpack(U1) == [_item(value='赛季')]


def test_custom_medals_are_unusable_and_kept_apart_from_items():
    """★ 自定义奖章和自定义物品一样不能使用、不扣数量,只和同名的奖章叠加,和同名的物品各算一种。"""
    medal, item = {'kind': 'medal', 'value': '', 'name': '冠军', 'count': 2}, {'kind': 'custom', 'value': '', 'name': '冠军', 'count': 1}
    assert shop.set_backpack(U1, [dict(medal, value='ignored'), item]) is None
    assert shop.give([U1, U2], [dict(medal, count=1)])[1] is None
    assert shop.backpack(U1) == [dict(medal, count=3), item] and shop.backpack(U2) == [dict(medal, count=1)]
    assert shop.describe(medal) == dict(medal, flavor='', usable=False)
    assert shop.use(U1, '1')[1] == 'unusable' and shop.backpack(U1)[0]['count'] == 3


def test_give_puts_the_same_items_in_every_backpack():
    """★ 批量添加:每位玩家都放进同样的物品,同一种叠加、其余排到最后,重复选的玩家只算一次;没有胜点与背包的玩家照样放进去;谁的胜点都不变。"""
    badge = {'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}
    key = {'kind': 'custom', 'value': '', 'name': '钥匙', 'count': 4}
    assert shop.set_backpack(U1, [_item(count=3), badge]) is None
    _give(U1, 7)
    assert shop.give([U1, U2, U1], [_item(count=2), dict(key, name=' 钥匙 ')]) == ({'openids': [U1, U2], 'items': [_item(count=2), key]}, None)
    assert shop.backpack(U1) == [_item(count=5), badge, key] and shop.backpack(U2) == [_item(count=2), key]
    assert points.all_points() == {U1: 7}


def test_give_writes_nothing_when_anyone_has_no_room(monkeypatch):
    """★ 有一位放不下就谁的都不写,并说明是谁、哪个物品;刚好放满可以,种类已满时已有的那种照样能叠加。"""
    monkeypatch.setattr(titles.userinfo, 'get_name', lambda uid: {U1: '铁蛋'}.get(uid, ''))
    full, new = [{'kind': 'custom', 'value': '', 'name': f'物品{i}', 'count': 1} for i in range(100)], 'A' * 32
    assert shop.set_backpack(U1, [_item(count=97)]) is None and shop.set_backpack(U2, full) is None
    before = shop.all_backpacks()
    assert shop.give([new, U1], [_item(count=3)]) == (None, f'铁蛋 ({U1}) 的「长期头衔包」加上后超过 99 个')
    assert shop.give([new, U2], [_item()]) == (None, f'{U2} 的背包已有 100 种物品，放不下「长期头衔包」')
    assert shop.all_backpacks() == before
    assert shop.give([new, U1], [_item(count=2)])[1] is None and shop.backpack(U1) == [_item(count=99)] and shop.backpack(new) == [_item(count=2)]
    assert shop.give([U2], [dict(full[0], count=98)])[1] is None and shop.backpack(U2)[0]['count'] == 99


def test_give_refuses_bad_players_items_and_gone_packs():
    many = [f'{i:032X}' for i in range(201)]
    for openids, items, err in (('x', [_item()], '请至少选择一位玩家'), ([], [_item()], '请至少选择一位玩家'), (['bad'], [_item()], 'OpenID 应为 32 位字母或数字'), ([[U1]], [_item()], 'OpenID 应为 32 位字母或数字'),
                                (many, [_item()], '一次最多选择 200 位玩家'), ([U1], [], '请至少加入一个物品'), ([U1], None, '背包格式错误'), ([U1], [_item(count=100)], '第 1 个物品的数量应为 1–99 的整数')):
        assert shop.give(openids, items) == (None, err)
    assert shop.all_backpacks() == {}
    shop._backpacks.save({U1: [_item(value='赛季')]})                              # 分类已经不在的,背包里原本有也不能再添加
    assert shop.give([U1], [_item(), _item(value='赛季')]) == (None, '第 2 个物品的分类已改名或删除，请刷新后再编辑')
    assert shop.all_backpacks() == {U1: [_item(value='赛季')]}
    assert shop.give(many[:200] + many[:1], [_item()])[1] is None and len(shop.all_backpacks()) == 201


def test_set_backpack_validates_and_keeps_unknown_items_unusable():
    for items, err in (('x', '背包格式错误'), ([{'kind': 'category', 'value': '', 'name': 'X', 'count': 1}], '第 1 个物品格式错误'),
                       ([{'kind': 'custom', 'name': '', 'count': 1}], '第 1 个物品：物品名称不能为空'), ([{'kind': 'custom', 'name': 'X', 'count': 0}], '第 1 个物品的数量应为 1–99 的整数'),
                       ([{'kind': 'custom', 'name': 'X', 'count': 1}, {'kind': 'custom', 'name': 'X', 'count': 2}], '物品「X」重复')):
        assert shop.set_backpack(U1, items) == err
    assert shop.set_backpack('bad', []) == 'OpenID 应为 32 位字母或数字'
    assert shop.set_backpack(U1, [{'kind': 'mystery', 'value': 'v', 'name': '神秘物品', 'count': 2}, {'kind': 'custom', 'value': 'ignored', 'name': '徽章', 'count': 1}]) is None
    bag = shop.backpack(U1)
    assert bag == [{'kind': 'mystery', 'value': 'v', 'name': '神秘物品', 'count': 2}, {'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}]
    assert [shop.describe(it) for it in bag] == [dict(it, flavor='', usable=False) for it in bag] and shop.all_backpacks() == {U1: bag}
    assert shop.set_backpack(U1, []) is None and shop.all_backpacks() == {}


# ─────────────────────────────────────────────────────────────────────────
# 指令
# ─────────────────────────────────────────────────────────────────────────


def _ev(content, *, uid=U1, interaction=False):
    ev = MagicMock()
    ev.event_type = dispatcher.GROUP_AT_MESSAGE_CREATE
    ev.is_at_self, ev.message_id = True, 'M1'
    ev.is_group, ev.is_direct = True, False
    ev.group_id, ev.channel_id, ev.appid = 'G1', '', ''
    ev.user_id, ev.content, ev.is_interaction = uid, content, interaction
    ev.reply, ev.reply_image = AsyncMock(), AsyncMock()
    return ev


@pytest.fixture
def audits(monkeypatch):
    out = []
    monkeypatch.setattr(dispatcher.audit, 'record', lambda *a, **k: out.append((a, k.get('src'))))
    monkeypatch.setattr(titles.userinfo, 'get_name', lambda uid: {U1: '铁蛋'}.get(uid, ''))
    return out


async def _shop(content, **kw):
    ev = _ev(content, **kw)
    await dispatcher.lgtbot_shop(ev, re.search(dispatcher._P_SHOP, content))
    return ev


async def _bag(content, **kw):
    ev = _ev(content, **kw)
    await dispatcher.lgtbot_backpack(ev, re.search(dispatcher._P_BACKPACK, content))
    return ev


async def test_buy_command_offers_quick_use_and_never_echoes_the_input(audits):
    assert shop.set_products([_p(price=30)]) is None
    _give(U1, 50)
    ev = await _shop('商店 购买 长期头衔包')
    assert ev.reply.await_args.args[0] == f'<@{U1}>\n✅ 购买成功：「长期头衔包」已放进背包，剩余胜点 20'
    rows = ev.reply.await_args.kwargs['buttons']
    assert (rows[0][0]['data'], rows[0][0]['type'], rows[0][0]['style']) == ('/背包 使用 长期头衔包', 2, 4) and rows[0][1] == dispatcher.buttons.BTN_BACKPACK     # 回填:回调会用掉点击者的物品
    assert audits == [(('points', '购买商品', f'铁蛋 ({U1})：「长期头衔包」，胜点 -30，剩余 20'), '指令')]
    ev = await _shop('商店 购买 1')
    assert ev.reply.await_args.args[0].endswith('❌ 胜点不足：「长期头衔包」需要 30 胜点，您当前有 20 胜点')
    assert shop.set_backpack(U1, [{'kind': 'category', 'value': '长期', 'name': '长期头衔包', 'count': 99}]) is None
    _give(U1, 50)
    assert (await _shop('商店 购买 1')).reply.await_args.args[0].endswith('❌ 「长期头衔包」最多放 99 个，请先使用一些再购买')
    ev = await _shop('商店 购买 神秘大礼包')
    assert '神秘大礼包' not in ev.reply.await_args.args[0] and '没有这个商品' in ev.reply.await_args.args[0]
    assert len(audits) == 1


async def test_use_command_tells_what_was_obtained_and_audits(audits, monkeypatch):
    monkeypatch.setattr(titles, '_rng', random.Random(1))
    assert shop.set_backpack(U1, [{'kind': 'color', 'value': '红', 'name': '红色头衔包', 'count': 2}, {'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}]) is None
    ev = await _bag('背包 使用 1')
    text = ev.reply.await_args.args[0]
    assert text.startswith(f'<@{U1}>\n🎁 打开「红色头衔包」\n🎉 恭喜您获得头衔：') and '{B}' in text and text.endswith('\n剩余 1 个')
    rows = ev.reply.await_args.kwargs['buttons']                           # 还有剩下的:继续使用(回填)与我的头衔
    assert (rows[0][0]['data'], rows[0][0]['type'], rows[0][0]['style']) == ('/背包 使用 红色头衔包', 2, 4) and rows[0][1] == dispatcher.buttons.BTN_MY_TITLES
    assert audits == [(('points', '使用物品', f'铁蛋 ({U1})：打开「红色头衔包」，获得 「B」'), '指令')]
    assert (await _bag('背包 使用 徽章')).reply.await_args.args[0].endswith('❌ 「徽章」不能使用')
    shop._backpacks.save({U1: shop.backpack(U1) + [_item('color', '紫')]})
    assert (await _bag('背包 使用 紫色头衔包')).reply.await_args.args[0].endswith('❌ 「紫色头衔包」无法使用：没有可获得的头衔，物品保留在背包中')
    assert shop.backpack(U1)[-1]['count'] == 1
    ev = await _bag('背包 使用 不存在的东西')
    assert '不存在的东西' not in ev.reply.await_args.args[0] and len(audits) == 1
    assert ev.reply.await_args.kwargs['buttons'] == [[dispatcher.buttons.BTN_BACKPACK]]
    ev = await _bag('背包 使用 红色头衔包')
    text = ev.reply.await_args.args[0]
    assert text.startswith(f'<@{U1}>\n🎁 打开「红色头衔包」\n🎉') and '剩余' not in text           # 用掉最后一个不写剩余
    assert ev.reply.await_args.kwargs['buttons'] == [[dispatcher.buttons.BTN_MY_TITLES, dispatcher.buttons.BTN_BACKPACK]]


async def test_shop_and_backpack_views_hand_points_and_items_to_the_renderers(monkeypatch):
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    calls = []
    monkeypatch.setattr(dispatcher.shop_image, 'render_shop', lambda *a: calls.append(('shop', a)) or b'SHOP')
    monkeypatch.setattr(dispatcher.shop_image, 'render_backpack', lambda *a: calls.append(('bag', a)) or b'BAG')
    monkeypatch.setattr(dispatcher.titles_image, 'missing_dependency', lambda: '')
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(dispatcher.userinfo, 'display_name', lambda uid: '铁蛋')
    assert shop.set_products([_p(price=30)]) is None
    assert shop.set_backpack(U1, [{'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}]) is None
    _give(U1, 7)
    (await _shop('商店')).reply_image.assert_awaited_once_with(b'SHOP')
    (await _bag('背包')).reply_image.assert_awaited_once_with(b'BAG')
    colors = {c['name']: c['hex'] for c in titles.colors()}
    assert calls[0][1] == ('铁蛋　', 7, [dict(shop.products()[0], flavor='long', usable=True)], colors)
    assert calls[1][1] == ('铁蛋　', 7, 0, [dict(shop.backpack(U1)[0], flavor='', usable=False)], colors)
    assert '商店 购买' in (await _shop('商店 帮助')).reply.await_args.args[0]          # 认不出的子指令回帮助


async def test_image_buttons_guide_buying_and_using_only_when_they_apply(monkeypatch):
    """★ 走图床时图下挂按钮:买得起任一商品才挂「购买物品」;背包图始终挂「查看商店」,有能使用的物品时左边再挂「使用物品」,没有可获得头衔的头衔包与自定义物品都不算能使用。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.shop_image, 'render_shop', lambda *a: b'SHOP')
    monkeypatch.setattr(dispatcher.shop_image, 'render_backpack', lambda *a: b'BAG')
    monkeypatch.setattr(dispatcher.titles_image, 'missing_dependency', lambda: '')
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'cos')
    monkeypatch.setattr(uploader, 'upload_image', AsyncMock(return_value='https://img.example/x.png'))
    monkeypatch.setattr(uploader, 'get_image_size', lambda img: (10, 20))
    monkeypatch.setattr(dispatcher.userinfo, 'display_name', lambda uid: '')
    assert shop.set_products([_p(price=30), _p('color', '蓝', 80)]) is None
    _give(U1, 29)
    ev = await _shop('商店')
    assert ev.reply.await_args.args[0] == f'<@{U1}>\n![商店 #10px #20px](https://img.example/x.png)' and 'buttons' not in ev.reply.await_args.kwargs
    _give(U1, 30)
    rows = (await _shop('商店')).reply.await_args.kwargs['buttons']
    assert rows == [[dispatcher.buttons.BTN_SHOP_BUY]] and rows[0][0]['data'] == '/商店 购买 '
    shop._backpacks.save({U1: [{'kind': 'custom', 'value': '', 'name': '徽章', 'count': 1}, _item('color', '紫')]})
    assert (await _bag('背包')).reply.await_args.kwargs['buttons'] == [[dispatcher.buttons.BTN_SHOP]]
    assert shop.set_backpack(U1, shop.backpack(U1) + [{'kind': 'color', 'value': '蓝', 'name': '蓝色头衔包', 'count': 1}]) is None
    rows = (await _bag('背包')).reply.await_args.kwargs['buttons']
    assert rows == [[dispatcher.buttons.BTN_BAG_USE, dispatcher.buttons.BTN_SHOP]] and rows[0][0]['data'] == '/背包 使用 '


# ─────────────────────────────────────────────────────────────────────────
# 图片
# ─────────────────────────────────────────────────────────────────────────


def test_shop_and_backpack_images_grow_by_rows_of_four():
    """★ 商品与物品四个一行,多一行图片就加高一格,背包格子没有标价那一行、矮一截;一个都没有时画提示框;各类头衔包与认不出的物品(问号方块)都能画;不能使用的物品顶部标小胶囊。"""
    pytest.importorskip('PIL')
    from io import BytesIO
    from PIL import Image
    from plugins.LGTBot_ElainaBot.mod.stats import stats_image
    from plugins.LGTBot_ElainaBot.mod.users import shop_image
    if not stats_image._find_font():
        pytest.skip('没有中文字体')
    colors = {c['name']: c['hex'] for c in titles.colors()}
    size = lambda png: Image.open(BytesIO(png)).size
    prods = [dict(_p(price=10, name=f'商品{i}'), flavor=f, usable=True) for i, f in enumerate(('long', 'event', 'limited', 'color', 'long'))]
    w4, h4 = size(shop_image.render_shop('铁蛋　', 7, prods[:4], colors))
    w5, h5 = size(shop_image.render_shop('铁蛋　', 7, prods, colors))
    assert w4 == w5 == shop_image.width() and h5 - h4 == shop_image.CELL_H + shop_image.GAP
    assert size(shop_image.render_shop('', 0, [], colors))[1] < h4
    items = [{'kind': 'mystery', 'value': '', 'name': '神秘物品', 'count': 3}, {'kind': 'color', 'value': '紫', 'name': '紫色头衔包', 'count': 1}]
    assert size(shop_image.render_backpack('', 0, 0, [shop.describe(it) for it in items], colors)) == (w4, h4 - shop_image.CELL_H + shop_image.BAG_CELL_H)
    assert [shop_image._tag(shop.describe(it)) for it in items + [{'kind': 'color', 'value': '蓝', 'name': '蓝色头衔包', 'count': 1}]] == ['不可使用', '无法使用', '']


def test_medals_are_drawn_as_medals_instead_of_question_marks():
    """★ 自定义奖章画成带红飘带的金色花边奖章,自定义与认不出的物品仍是同一个灰色问号方块,都标不可使用。"""
    pytest.importorskip('PIL')
    from plugins.LGTBot_ElainaBot.mod.users import shop_image
    items = [shop.describe({'kind': k, 'value': '', 'name': '冠军', 'count': 1}) for k in ('custom', 'medal', 'mystery')]
    square, medal, unknown = (shop_image.icon(it, {}, 100) for it in items)
    assert unknown.tobytes() == square.tobytes() != medal.tobytes()
    near = lambda p, rgb: max(abs(a - b) for a, b in zip(medal.getpixel(p), (*rgb, 255))) <= 3          # 缩小时有取整误差
    assert near((38, 70), (192, 57, 43)) and near((62, 70), (231, 76, 60)) and near((70, 41), (245, 179, 1)) and near((61, 42), (232, 156, 0)) and near((50, 41), (255, 255, 255))      # 两条飘带、花边、牌面、五角星
    assert [shop_image._tag(it) for it in items] == ['不可使用'] * 3
