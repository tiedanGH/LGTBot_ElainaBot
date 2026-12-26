#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玩家头衔测试 —— users.titles 数据层(颜色、分类、头衔库、玩家头衔)、头衔图片、「头衔」主指令(我的 / 列表 / 装备 / 卸下,其余回帮助)与「我的头衔」、新建 / 加入房间后的头衔播报。

被测行为:
  · 玩家头衔整份保存时逐项校验(32 位 OpenID / 名字字符 / 颜色与分类存在 / 重名 / 装备必须持有),清空等于删除,数量不设上限;与头衔库同名的颜色分类以库为准
  · 颜色、分类按行序整份保存:头衔按名引用,改名连同头衔库与玩家头衔一起换(互换名字不串)、改色立即生效、在用的不能删、至少留一个;「长期」分类不能改名和删除、可以换位置,数据里没有时自动补上
  · 头衔库整份保存:改名、改颜色分类同步到持有者(装备跟着换名),同名的限定头衔并入库内,删掉的头衔持有者照常保留成限定头衔
  · 批量编辑时可把头衔移到另一个库,持有者照常保留;限定库有人持有的不能批量删;单个删除不论在哪个库都彻底删掉,持有者手里的一起移除
  · 批量授予:与头衔库同名的按库内样式发放,否则是限定头衔;已持有的跳过,原本没有头衔的顺带装备;不合法时不写盘
  · 排序先分类再颜色;装备 / 卸下按序号或名字,序号按展示顺序(限定在前、库内在后)计,越界再按名字找,一次可以写多个(空格隔开),有一个找不到就都不动;可以装备多个,equipped 存头衔名列表,旧格式的单个头衔名照样认,引擎启动前转成列表;旧代码读到列表当作没装备,不出错;颜色分类已不存在的头衔照常保留并兜底;坏文件改名留证
  · 「头衔」后接任何内容都由头衔指令处理,子指令不存在时回帮助(挂「我的背包」「查看商店」),全量群里没叫机器人时不回;「头衔 列表」五列、限定头衔在「限定」、其余按分类分组;「头衔 我的」三列(已收集满 15 个五列,限定不算)、「限定」与「已收集」两组并写分类,没有头衔也回图片;有图床走 markdown,没有直接回图;缺依赖提示安装;装备着多个时「头衔 列表」与「我的头衔」标题右侧都写已装备几个,今日获取次数用完时标题下写已用完;「我的头衔」同「头衔 我的」;装备 / 卸下回复挂「我的头衔」按钮,用法提示另加「装备头衔」/「卸下头衔」
  · 播报「【头衔名】」加粗上色,后接展示昵称(查不到才 @),装备着多个时随机播报一个;播报对象:建房取派发线程上记下的发起人,加入取加入的玩家,退出不播;标记只在打标的线程上可见
  · 播报排在回复限制 / 主动私信提示之后
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from plugins.LGTBot_ElainaBot.mod import callbacks, dispatcher, state
from plugins.LGTBot_ElainaBot.mod.users import titles

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'
HOST = 'A1B2C3D4E5F60718293A4B5C6D7E8F90'


@pytest.fixture(autouse=True)
def _titles_files(tmp_path, monkeypatch):
    """每个用例一份独立的数据目录。"""
    for attr, name, kind in (('_players', 'titles.json', dict), ('_colors', 'colors.json', list), ('_categories', 'categories.json', list),
                             ('_library', 'library.json', list), ('_limited', 'limited.json', list), ('_sets', 'sets.json', list), ('_draw', 'draw.json', dict),
                             ('_draw_counts', 'draw_counts.json', dict)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
    callbacks._title_mark.kind = ''
    state.engine_request.uid = ''
    yield
    callbacks._title_mark.kind = ''
    state.engine_request.uid = ''


def _t(name, color='蓝', category='长期'):
    return {'name': name, 'color': color, 'category': category}


def _rows(kind):
    """当前颜色 / 分类表原样作为编辑行(每行带原名)。"""
    return [dict(p, orig=p['name']) for p in (titles.colors() if kind == 'color' else titles.categories())]


def _pos(rows, name):
    """编辑行里某个名字所在的位置。"""
    return next(i for i, r in enumerate(rows) if r['name'] == name)


# ─────────────────────────────────────────────────────────────────────────
# 数据层:头衔
# ─────────────────────────────────────────────────────────────────────────


def test_set_record_validates_every_field_and_writes_nothing_on_error():
    bad = [
        ('U1', [_t('A')], None),
        (U1[:-1] + '!', [_t('A')], None),
        (U1 + '0', [_t('A')], None),
        (U1, 'A', None),
        (U1, ['A'], None),
        (U1, [_t('')], None),
        (U1, [_t('一' * (titles.NAME_MAX_LEN + 1))], None),
        (U1, [_t('a\nb')], None),
        (U1, [_t('a\tb')], None),
        (U1, [_t('A', '金')], None),
        (U1, [_t('A', category='限时')], None),
        (U1, [_t('A', ['蓝'])], None),
        (U1, [_t('A'), _t(' A ', '红')], None),
        (U1, [_t('A')], 'B'),
        (U1, [_t('A')], ['A', 'B']),
        (U1, [_t('A')], ['A', 1]),
        (U1, [_t('A')], 1),
    ]
    for openid, ts, eq in bad:
        assert titles.set_record(openid, ts, eq), (openid, ts, eq)
    assert not os.path.exists(titles._players.path)

    assert titles.set_record(U1, [_t(' 铁蛋 '), _t('Ace', '粉')], '铁蛋') is None
    assert titles.get(U1) == {'titles': [_t('铁蛋'), _t('Ace', '粉')], 'equipped': ['铁蛋']}
    assert titles.equipped(U1) == [_t('铁蛋')]
    assert titles.set_record(U1, [_t('铁蛋'), _t('Ace', '粉')], ['Ace', '铁蛋', 'Ace']) is None      # 装备多个:按传入顺序,重复的只算一次
    assert titles.equipped(U1) == [_t('Ace', '粉'), _t('铁蛋')]
    assert titles.set_record(U1, [_t('Ace', '粉')], '') is None
    assert titles.equipped(U1) == []
    many = [_t(f'T{i}') for i in range(30)]                      # 管理端维护,数量不设上限
    assert titles.set_record(U2, many, 'T29') is None and titles.get(U2)['titles'] == many


def test_names_take_symbols_but_not_line_breaks():
    """头衔名、颜色名、分类名只由管理员在面板输入,内容可控:特殊符号照收,只拒换行与制表符。"""
    sym, color, cat = '<A&B>_{x}$%|', '#金^`\\', '[限时]~*'
    assert titles.set_categories(_rows('category') + [{'name': cat}]) is None
    assert titles.set_colors(_rows('color') + [{'name': color, 'hex': '#FFD700'}]) is None
    assert titles.set_library([_lib(sym, color, cat)]) is None
    assert titles.set_record(U1, [_t(sym, color, cat)], sym) is None
    assert titles.equipped(U1) == [_t(sym, color, cat)]
    for bad in ('a\nb', 'a\tb'):
        assert titles.validate_name(bad)


def test_empty_library_deletes_the_record():
    titles.set_record(U1, [_t('A')], 'A')
    assert titles.set_record(U1, [], None) is None
    assert titles.get(U1) is None
    assert titles.delete(U1) is False
    titles.set_record(U2, [_t('B')], None)
    assert titles.delete(U2) is True and titles.all_records() == {}


def test_grant_validates_and_writes_nothing_on_error():
    bad = [([], _t('A')), (U1, _t('A')), ([U1, 'U2'], _t('A')), ([U1], 'A'), ([U1], _t('')), ([U1], _t('a\nb')),
           ([U1], _t('A', '金')), ([U1], _t('A', category='限时')), ([U1], []), ([U1], ['A'])]
    for openids, title in bad:
        res, err = titles.grant(openids, title)
        assert res is None and err, (openids, title)
    assert not os.path.exists(titles._players.path)


def test_grant_uses_the_library_style_skips_holders_and_equips_first_titles():
    U3 = '3' * 32
    titles.set_library([_lib('萌新', '紫')])
    titles.set_record(U1, [_t('铁蛋', '红')], None)                 # 有头衔但没装备:授予后照旧不装备
    titles.set_record(U2, [_t('萌新', '紫')], '萌新')               # 已持有:跳过
    res, err = titles.grant([U1, U2, U3, U3], _t('萌新', '蓝', '活动'))
    assert err is None and res == {'picked': [{'title': _t('萌新', '紫'), 'kind': 'title', 'custom': False}], 'granted': [U1, U3], 'equipped': [U3], 'held': [U2]}
    assert titles.get(U1) == {'titles': [_t('铁蛋', '红'), _t('萌新', '紫')], 'equipped': []}
    assert titles.get(U3) == {'titles': [_t('萌新', '紫')], 'equipped': ['萌新']}
    assert titles.grant([U1], {'name': '限定'}) == (None, '头衔不存在，请刷新后再选')         # 限定头衔要先在限定库里新建
    assert titles.save_title({'orig': '', 'limited': True, 'name': '限定', 'color': '粉', 'category': '长期'})[1] is None
    res, err = titles.grant([U1], {'name': ' 限定 '})
    assert err is None and res['picked'] == [{'title': _t('限定', '粉'), 'kind': 'title', 'custom': True}] and res['equipped'] == []
    assert titles.get(U1)['titles'][-1] == _t('限定', '粉')
    res, _ = titles.grant([U1, U2, U3], _t('萌新'))
    assert res['granted'] == [] and res['held'] == [U1, U2, U3]


def test_equip_by_index_or_name():
    assert titles.equip(U1, '1') == (None, 'none')
    titles.set_record(U1, [_t('2048', '绿'), _t('A'), _t('B', '红')], None)
    res, err = titles.equip(U1, '1')                               # 序号按颜色顺序:红、蓝、绿
    assert err == '' and res == {'titles': [_t('B', '红')], 'added': [_t('B', '红')], 'before': [], 'after': ['B']}
    assert titles.get(U1)['equipped'] == ['B']
    assert titles.equip(U1, ' A ')[0]['after'] == ['B', 'A']        # 追加在已装备的后面
    assert titles.equip(U1, 'B')[0] == {'titles': [_t('B', '红')], 'added': [], 'before': ['B', 'A'], 'after': ['B', 'A']}
    titles.unequip(U1)
    assert titles.equip(U1, '３')[0]['titles'] == [_t('2048', '绿')]          # 全角数字照样当序号
    assert titles.equip(U1, '2048')[0]['titles'] == [_t('2048', '绿')]        # 序号越界再按名字找
    assert titles.equip(U1, '0') == (None, 'missing')
    assert titles.equip(U1, '9' * 5000) == (None, 'missing')
    assert titles.equip(U1, '不存在') == (None, 'missing')
    assert titles.get(U1)['equipped'] == ['2048']
    titles.set_record(U2, [_t(f'T{i}') for i in range(1, 1201)], None)
    assert titles.equip(U2, '1200')[0]['titles'] == [_t('T1200')]             # 头衔多到四位数也能按序号切


def test_equip_and_unequip_take_several_refs_and_change_nothing_when_one_is_missing():
    titles.set_record(U1, [_t('2048', '绿'), _t('A'), _t('B', '红'), _t('C D', '紫')], None)      # 展示顺序:B、C D、A、2048
    res, err = titles.equip(U1, '1 A　4  1')                                    # 空格隔开(全角也算),重复的只算一次
    assert err == '' and [t['name'] for t in res['added']] == ['B', 'A', '2048'] and res['after'] == ['B', 'A', '2048']
    assert titles.equip(U1, '2，3、4') == (None, 'missing')                       # 逗号、顿号不分隔,整串当一个名字找
    assert titles.equip(U1, 'C D')[0]['after'] == ['B', 'A', '2048', 'C D']      # 整串正好是一个头衔名:带空格也按一个算
    assert titles.equip(U1, '2 不存在') == (None, 'missing_some')
    assert titles.unequip(U1, 'A 不存在') == (None, 'missing_some')
    assert titles.unequip(U1, '不存在') == (None, 'missing')
    assert titles.get(U1)['equipped'] == ['B', 'A', '2048', 'C D']              # 有一个找不到就都不动
    res, err = titles.unequip(U1, '4 1')
    assert err == '' and [t['name'] for t in res['removed']] == ['2048', 'B'] and res['before'] == ['B', 'A', '2048', 'C D'] and res['after'] == ['A', 'C D']
    assert titles.unequip(U1, '1')[0]['removed'] == []                           # 写到的没装备着:什么都不卸
    res, _ = titles.unequip(U1)                                                   # 不写就是全部卸下
    assert [t['name'] for t in res['removed']] == ['A', 'C D'] and res['after'] == []
    assert titles.get(U1)['equipped'] == [] and titles.unequip(U1)[0]['removed'] == []
    assert titles.unequip(U2) == (None, 'none') and titles.unequip(U2, '1') == (None, 'none')


def test_pick_equipped_chooses_among_all_equipped_titles():
    assert titles.pick_equipped(U1) is None
    titles.set_record(U1, [_t('A'), _t('B', '红'), _t('C', '紫')], ['C', 'A'])
    rng = random.Random(0)
    assert {titles.pick_equipped(U1, rng)['name'] for _ in range(50)} == {'A', 'C'}


def test_old_code_reads_list_records_without_errors_and_migration_converts_its_writes():
    """热重载后旧回调还在用旧代码读写 titles.json:读到列表形式的装备当作没装备(不报错,也不播报);旧代码写回的单个头衔名或 null 新代码照常读,迁移后都是列表。"""
    titles.set_record(U1, [_t('A'), _t('B', '红')], ['B', 'A'])
    raw = titles._players.load()[U1]
    assert raw == {'titles': [_t('A'), _t('B', '红')], 'equipped': ['B', 'A']}

    def old_clean_record(raw):                                     # 旧代码的 _clean_record 原样
        if not isinstance(raw, dict):
            return None
        out = titles._clean_titles(raw.get('titles'))
        equipped = raw.get('equipped')
        return {'titles': out, 'equipped': equipped if any(t['name'] == equipped for t in out) else None}

    rec = old_clean_record(raw)
    assert rec == {'titles': [_t('A'), _t('B', '红')], 'equipped': None}                       # 旧代码的 equipped() 据此不播报
    U3, U4 = '3' * 32, '4' * 32
    titles._players.save({U1: rec, U2: {'titles': [_t('C')], 'equipped': 'C'}, U3: {'titles': [_t('D'), 'x'], 'equipped': 'D'}, U4: 'garbage'})      # 旧代码整条写回
    assert titles.get(U1)['equipped'] == [] and titles.get(U2)['equipped'] == ['C']
    assert titles.migrate_equipped() == 3
    assert titles._players.load() == {U1: {'titles': [_t('A'), _t('B', '红')], 'equipped': []}, U2: {'titles': [_t('C')], 'equipped': ['C']}, U3: {'titles': [_t('D'), 'x'], 'equipped': ['D']}, U4: 'garbage'}      # 只转装备,头衔与认不出的记录原样不动
    mtime = os.stat(titles._players.path).st_mtime_ns
    assert titles.migrate_equipped() == 0 and os.stat(titles._players.path).st_mtime_ns == mtime          # 都是列表:不写盘


def test_render_uses_inline_katex_colour():
    t = _t('铁蛋', '蓝')
    assert titles.render(t) == '$\\textcolor{#2980B9}{\\text{铁蛋}}$'
    assert titles.join_notice(t, '玩家甲') == '$\\textcolor{#2980B9}{\\textbf{【铁蛋】}}$ 玩家甲 加入游戏'
    assert [c['name'] for c in titles.colors()] == ['黄', '橙', '红', '粉', '紫', '蓝', '青', '绿']
    assert titles.categories() == [{'name': '长期'}]


def test_dirty_file_is_cleaned_but_unknown_styles_survive():
    with open(titles._players.path, 'w', encoding='utf-8') as f:
        json.dump({U1: {'titles': [_t('A'), _t('A', '红'), _t('B', '已删除', '旧分类'), 'x', _t('a\nb'), {'name': 'C', 'color': '蓝'}], 'equipped': [3, 'B', 'C', '不存在', 'B']},
                   U2: 'garbage', HOST: {'titles': [_t('A')], 'equipped': 'A'}}, f, ensure_ascii=False)
    assert titles.get(U1) == {'titles': [_t('A'), _t('B', '已删除', '旧分类')], 'equipped': ['B']}
    assert titles.get(U2) is None and titles.get(HOST) == {'titles': [_t('A')], 'equipped': ['A']}      # 旧格式的单个头衔名照样认
    assert set(titles.all_records()) == {U1, HOST}
    # 颜色已不存在:灰色兜底,玩家装备别的头衔时也不会把它弄丢
    assert titles.render(_t('B', '已删除')) == '$\\textcolor{#808080}{\\text{B}}$'
    titles.equip(U1, 'A')
    assert titles.get(U1)['titles'] == [_t('A'), _t('B', '已删除', '旧分类')]


def test_corrupt_file_is_set_aside_and_saving_starts_fresh(tmp_path):
    with open(titles._players.path, 'w', encoding='utf-8') as f:
        f.write('{not json')
    assert titles.get(U1) is None
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith('titles.json.corrupt_')]
    assert titles.set_record(U1, [_t('A')], 'A') is None
    assert titles.equipped(U1) == [_t('A')]


def test_file_changed_on_disk_is_picked_up():
    titles.set_record(U1, [_t('A')], 'A')
    assert titles.equipped(U1) == [_t('A')]
    with open(titles._players.path, 'w', encoding='utf-8') as f:
        json.dump({U1: {'titles': [_t('Longer', '红')], 'equipped': 'Longer'}}, f)
    assert titles.equipped(U1) == [_t('Longer', '红')]


# ─────────────────────────────────────────────────────────────────────────
# 数据层:颜色与分类
# ─────────────────────────────────────────────────────────────────────────


def test_colors_can_be_added_renamed_recoloured_and_reordered():
    titles.set_record(U1, [_t('A', '紫'), _t('B', '红')], 'A')
    titles.set_record(U2, [_t('C', '蓝')], None)
    rows = _rows('color')
    i = _pos(rows, '紫')
    rows[i].update(name='深紫', hex='3498db')                      # 改名改色,不带 # 也认
    rows.append({'name': ' 金 ', 'hex': '#ffd700'})
    assert titles.set_colors(rows) is None
    got = titles.colors()
    assert got[i] == {'name': '深紫', 'hex': '#3498DB'} and got[-1] == {'name': '金', 'hex': '#FFD700'}
    # 头衔里的颜色名跟着改,颜色立即生效;别的头衔不动
    assert titles.get(U1) == {'titles': [_t('A', '深紫'), _t('B', '红')], 'equipped': ['A']}
    assert titles.render(titles.equipped(U1)[0]) == '$\\textcolor{#3498DB}{\\text{A}}$'
    assert titles.get(U2)['titles'] == [_t('C', '蓝')]
    # 两个颜色互换名字:一次映射,不会串成同一个
    rows = _rows('color')
    rows[_pos(rows, '蓝')]['name'], rows[_pos(rows, '深紫')]['name'] = '深紫', '蓝'
    assert titles.set_colors(rows) is None
    assert titles.get(U1)['titles'][0] == _t('A', '蓝') and titles.get(U2)['titles'] == [_t('C', '深紫')]
    # 行序即排序
    order = [c['name'] for c in titles.colors()]
    assert titles.set_colors(list(reversed(_rows('color')))) is None
    assert [c['name'] for c in titles.colors()] == order[::-1]


def test_categories_follow_the_same_rules():
    assert titles.set_categories(_rows('category') + [{'name': '活动'}]) is None
    titles.set_record(U1, [_t('A', category='活动')], None)
    rows = _rows('category')
    rows[_pos(rows, '活动')]['name'] = '圣诞节'
    assert titles.set_categories(rows) is None
    assert titles.categories() == [{'name': '长期'}, {'name': '圣诞节'}]
    assert titles.get(U1)['titles'] == [_t('A', category='圣诞节')]
    err = titles.set_categories([{'name': '长期', 'orig': '长期'}])
    assert err and '圣诞节' in err and '1' in err                 # 还有头衔在用:不能删
    assert titles.set_categories([]) and titles.set_categories([{'name': 'a\nb'}]) and titles.set_categories([{'name': 'X'}, {'name': ' X '}])
    assert len(titles.categories()) == 2


def _keep(*names):
    return [{'name': n, 'orig': n} for n in names]


def test_long_category_cannot_be_renamed_or_deleted_but_can_be_moved():
    """★ 「长期」没有头衔在用时也不能改名、删除,名字不能让给别的分类,整份拒绝;换位置、别的分类改名照常;颜色不受影响。"""
    assert titles.set_categories(_keep('长期') + [{'name': '活动'}, {'name': '赛季'}]) is None
    for rows in ([{'name': '常驻', 'orig': '长期'}] + _keep('活动', '赛季'), _keep('活动', '赛季'), [{'name': '长期', 'orig': '活动'}] + _keep('赛季'),
                 [{'name': '活动', 'orig': '长期'}, {'name': '长期', 'orig': '活动'}] + _keep('赛季'), [{'name': '常驻', 'orig': '长期'}, {'name': '长期'}] + _keep('活动', '赛季')):
        assert titles.set_categories(rows) == '分类「长期」不能改名或删除', rows
    assert titles.categories() == [{'name': '长期'}, {'name': '活动'}, {'name': '赛季'}]
    assert titles.set_categories([{'name': '圣诞节', 'orig': '活动'}] + _keep('赛季', '长期')) is None
    assert titles.categories() == [{'name': '圣诞节'}, {'name': '赛季'}, {'name': '长期'}]
    assert titles.set_colors(_rows('color') + [{'name': '长期', 'hex': '#000000'}]) is None
    assert titles.set_colors([r for r in _rows('color') if r['name'] != '长期']) is None


def test_missing_long_category_is_added_first_and_locked():
    """★ 数据里没有「长期」时自动补在最前并锁定,头衔可以直接选它;补上的同样能换位置,保存后写进文件。"""
    titles._categories.save([{'name': '常驻'}, {'name': '活动'}])
    assert titles.categories() == [{'name': '长期'}, {'name': '常驻'}, {'name': '活动'}]
    assert titles.set_categories(_keep('常驻', '活动')) == '分类「长期」不能改名或删除'
    assert titles.save_title(dict(_lib('A'), limited=False))[1] is None and titles.library() == [_t('A')]
    assert titles.set_categories(_keep('常驻', '长期', '活动')) is None
    assert titles._categories.load() == titles.categories() == [{'name': '常驻'}, {'name': '长期'}, {'name': '活动'}]


def test_presets_have_no_upper_limit():
    rows = _rows('color') + [{'name': f'C{i}', 'hex': '#000000'} for i in range(30)]
    assert titles.set_colors(rows) is None and len(titles.colors()) == len(titles.DEFAULT_COLORS) + 30


def test_style_in_use_cannot_be_deleted():
    titles.set_record(U1, [_t('A', '红'), _t('B', '红')], None)
    rest = [r for r in _rows('color') if r['name'] != '红']
    err = titles.set_colors(rest)
    assert err and '红' in err and '2' in err
    assert any(c['name'] == '红' for c in titles.colors())
    # 删掉又新建同名颜色:头衔挂到新颜色上,不算失去颜色
    assert titles.set_colors(rest + [{'name': '红', 'hex': '#000000'}]) is None
    assert titles.render(_t('A', '红')) == '$\\textcolor{#000000}{\\text{A}}$'
    # 限定头衔跟随限定库:库里改掉颜色或删掉才不再占用
    assert titles.save_title({'orig': 'A', 'limited': True, 'name': 'A', 'color': '蓝', 'category': '长期'})[1] is None
    assert titles.delete_title('B')[1] is None
    assert titles.get(U1)['titles'] == [_t('A', '蓝')]
    assert titles.set_colors([r for r in _rows('color') if r['name'] != '红']) is None
    assert all(c['name'] != '红' for c in titles.colors())


def test_set_colors_validates_and_writes_nothing_on_error():
    base = titles.colors()
    bad = [
        [], 'x',
        [_rows('color')[0]] * 2,
        [{'name': '', 'hex': '#000000'}],
        [{'name': '一' * (titles.PRESET_NAME_MAX_LEN + 1), 'hex': '#000000'}],
        [{'name': 'a\nb', 'hex': '#000000'}],
        [{'name': 'A', 'hex': 'red'}], [{'name': 'A', 'hex': '#12345'}], [{'name': 'A', 'hex': '#1234567'}],
        [{'name': 'A', 'hex': '#000000'}, {'name': ' A ', 'hex': '#111111'}],
        [{'name': 'A', 'hex': '#000000', 'orig': '不存在'}],
        [{'name': 'A', 'hex': '#000000', 'orig': ['蓝']}],
        [{'name': 'A', 'hex': '#000000', 'orig': '蓝'}, {'name': 'B', 'hex': '#000000', 'orig': '蓝'}],
        ['A'],
    ]
    for rows in bad:
        assert titles.set_colors(rows), rows
    assert not os.path.exists(titles._colors.path)
    assert titles.colors() == base


def test_broken_preset_files_fall_back_to_defaults(tmp_path):
    with open(titles._colors.path, 'w', encoding='utf-8') as f:
        f.write('[oops')
    assert titles.colors() == list(titles.DEFAULT_COLORS)
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith('colors.json.corrupt_')]
    with open(titles._colors.path, 'w', encoding='utf-8') as f:
        json.dump([{'name': 'A', 'hex': 'zz'}, 'x', {'name': '金', 'hex': '#ffd700'}, {'name': '金', 'hex': '#000000'}], f)
    assert titles.colors() == [{'name': '金', 'hex': '#FFD700'}]
    with open(titles._categories.path, 'w', encoding='utf-8') as f:
        json.dump([{'name': ''}, 'x'], f)                          # 一项能用的都没有
    assert titles.categories() == list(titles.DEFAULT_CATEGORIES)


# ─────────────────────────────────────────────────────────────────────────
# 数据层:头衔库
# ─────────────────────────────────────────────────────────────────────────


def _lib(name, color='蓝', category='长期', orig=''):
    return {'orig': orig, 'name': name, 'color': color, 'category': category}


def _lib_rows():
    """当前头衔库原样作为编辑行(每行带原名)。"""
    return [dict(t, orig=t['name']) for t in titles.library()]


def test_library_validates_sorts_by_category_then_colour():
    bad = ['x', [_lib('')], [_lib('a\nb')], [_lib('A', '金')], [_lib('A', category='限时')], [_lib('A', ['蓝'])],
           [_lib('A'), _lib(' A ', '红')], [_lib('A', orig='不存在')], [_lib('A', orig=['A'])], ['A']]
    for rows in bad:
        assert titles.set_library(rows), rows
    assert not os.path.exists(titles._library.path)
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    assert titles.set_library([_lib('活动橙', '橙', '活动'), _lib('开发者', '红'), _lib(' Bug猎人 ', '紫'), _lib('萌新', '紫'), _lib('活动蓝', '蓝', '活动')]) is None
    # 先分类(长期、活动)再颜色(黄橙红粉紫蓝青绿),同分类同颜色保持录入顺序
    assert [t['name'] for t in titles.library()] == ['开发者', 'Bug猎人', '萌新', '活动橙', '活动蓝']
    assert titles.set_library([]) is None and titles.library() == []


def test_library_titles_follow_the_library_style_and_name():
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('开发者', '橙'), _lib('Bug猎人', '紫')])
    titles.set_record(U1, [_t('开发者', '绿', '活动'), _t('自创', '蓝')], ['自创', '开发者'])
    assert titles.get(U1)['titles'] == [_t('开发者', '橙'), _t('自创', '蓝')]        # 库内头衔的颜色分类以库为准
    titles.set_record(U2, [_t('金牌', '绿')], None)
    rows = _lib_rows()
    rows[_pos(rows, '开发者')].update(name='主创', color='红', category='活动')     # 开发者 → 主创,改颜色分类
    assert titles.set_library(rows + [_lib('金牌', '粉')]) == '头衔「金牌」已在限定库里'     # 限定库里的要改成库内头衔才行
    assert titles.set_library(rows) is None
    assert titles.save_title({'orig': '金牌', 'limited': False, 'name': '金牌', 'color': '粉', 'category': '长期'})[1] is None
    assert titles.get(U1) == {'titles': [_t('主创', '红', '活动'), _t('自创', '蓝')], 'equipped': ['自创', '主创']}
    assert titles.get(U2)['titles'] == [_t('金牌', '粉')]
    # 删掉库里的头衔:有人持有时移进限定库,持有者照常保留
    assert titles.set_library([r for r in _lib_rows() if r['name'] != '主创']) is None
    assert titles.get(U1)['titles'][0] == _t('主创', '红', '活动') and titles.limited() == [_t('自创', '蓝'), _t('主创', '红', '活动')]
    assert titles.board(U1)['custom'] == [_t('自创', '蓝'), _t('主创', '红', '活动')]     # 限定头衔也先分类再颜色


def test_library_rename_onto_a_held_name_keeps_one_title():
    titles.set_library([_lib('B')])
    titles.set_record(U1, [_t('A', '紫'), _t('B')], 'B')                  # A 不在头衔库,记进限定库
    assert titles.set_library([_lib('A', '红', orig='B')]) == '头衔「A」已在限定库里'
    # 两个库里都没有的同名头衔(手改的数据):改名撞上时只留一个
    titles._players.save({U1: {'titles': [_t('C', '紫'), _t('B')], 'equipped': 'B'}})
    assert titles.set_library([_lib('C', '红', orig='B')]) is None
    assert titles.get(U1) == {'titles': [_t('C', '红')], 'equipped': ['C']}


def test_missing_limited_library_starts_as_an_empty_file():
    titles._players.save({U1: {'titles': [_t('库外', '粉')], 'equipped': None}})
    assert titles.limited() == []                                            # 不从玩家手里的头衔补
    assert os.path.exists(titles._limited.path) and titles._limited.load() == []


def test_add_titles_adds_a_whole_batch_or_nothing():
    titles.set_library([_lib('A')])
    titles._players.save({U1: {'titles': [_t('旧', '红')], 'equipped': None}})              # 两个库里都没有的旧数据
    for rows, limited in (([], False), ([_t('B')], 1), ([_t('B'), _t('B')], False), ([_t('A')], True), ([_t('B'), _t('C', '金')], False)):
        assert titles.add_titles(rows, limited)[1], rows
    assert [t['name'] for t in titles.library()] == ['A'] and titles.limited() == []      # 有一个不合法就都不写
    assert titles.add_titles([_t('B'), _t('C', '紫')], False) == ([_t('B'), _t('C', '紫')], None)
    assert titles.add_titles([_t('旧', '粉'), _t('D')], True)[1] is None
    assert titles.limited() == [_t('旧', '粉'), _t('D')]
    assert titles.get(U1)['titles'] == [_t('旧', '粉')]                                    # 玩家手里的同名头衔改用新头衔的颜色分类


def test_save_title_moves_between_libraries_and_guards_set_members():
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    assert titles.save_title({'orig': '', 'limited': False, 'name': 'A', 'color': '蓝', 'category': '长期'}) == ({'before': None, 'after': dict(_t('A'), limited=False)}, None)
    assert titles.save_title({'orig': '', 'limited': True, 'name': 'A', 'color': '蓝', 'category': '长期'})[1] == '头衔「A」已存在'
    assert titles.save_title({'orig': '', 'limited': True, 'name': 'L', 'color': '粉', 'category': '活动'})[1] is None
    for bad in ({'orig': '', 'limited': 1, 'name': 'X', 'color': '蓝', 'category': '长期'}, {'orig': '', 'name': 'X', 'color': '金', 'category': '长期'}, {'orig': '没有', 'name': 'X', 'color': '蓝', 'category': '长期'}):
        assert titles.save_title(bad)[1], bad
    titles.set_record(U1, [_t('A'), _t('L')], ['L', 'A'])
    # 头衔库 → 限定库:持有者照常保留,改名、改颜色分类跟着同步
    res, err = titles.save_title({'orig': 'A', 'limited': True, 'name': 'A2', 'color': '红', 'category': '长期'})
    assert err is None and res['before'] == dict(_t('A'), limited=False) and res['after'] == dict(_t('A2', '红'), limited=True)
    assert titles.library() == [] and [t['name'] for t in titles.limited()] == ['A2', 'L']
    assert titles.get(U1)['titles'] == [_t('A2', '红'), _t('L', '粉', '活动')]
    # 套装 / 系列的成员不能单独换库,颜色分类也须与其他成员一致;不能与套装同名;改名同步到套装
    titles.set_library([_lib('B'), _lib('C')])
    assert titles.set_sets([{'name': '星月', 'kind': 'set', 'titles': ['B', 'C']}]) is None
    assert titles.save_title({'orig': 'B', 'limited': True, 'name': 'B', 'color': '蓝', 'category': '长期'}) == (None, '头衔「B」在套装「星月」里，只能随套装一起移动')
    assert '颜色和分类须与其他成员一致' in titles.save_title({'orig': 'B', 'limited': False, 'name': 'B', 'color': '红', 'category': '长期'})[1]
    assert titles.save_title({'orig': '', 'limited': True, 'name': '星月', 'color': '蓝', 'category': '长期'})[1] == '头衔「星月」和套装重名'
    assert titles.save_title({'orig': 'B', 'limited': False, 'name': 'B2', 'color': '蓝', 'category': '长期'})[1] is None
    assert titles.sets()[0]['titles'] == ['B2', 'C']
    # 删除:套装成员不能删;连同持有者手里的一起删,装备着的卸下
    assert '先把它移出套装' in titles.delete_title('B2')[1]
    assert titles.delete_title('L') == ({'title': dict(_t('L', '粉', '活动'), limited=True), 'held': 1, 'worn': 1}, None)
    assert titles.get(U1) == {'titles': [_t('A2', '红')], 'equipped': ['A2']}
    assert titles.delete_title('L') == (None, '头衔已被删除，请刷新后再操作')


def test_deleting_a_library_title_is_final():
    """★ 单个删除头衔库的头衔不再移进限定库:持有者手里的一起移除、装备着的卸下,头衔清空的记录删掉;返回持有与装备着的人数。"""
    titles.set_library([_lib('A'), _lib('B'), _lib('C')])
    titles.set_record(U1, [_t('A'), _t('B')], ['A', 'B'])
    titles.set_record(U2, [_t('A')], None)
    assert titles.delete_title('A') == ({'title': dict(_t('A'), limited=False), 'held': 2, 'worn': 1}, None)
    assert titles.get(U1) == {'titles': [_t('B')], 'equipped': ['B']} and titles.get(U2) is None
    assert titles.delete_title('C') == ({'title': dict(_t('C'), limited=False), 'held': 0, 'worn': 0}, None)
    assert titles.library() == [_t('B')] and titles.limited() == []


def test_batch_edits_move_titles_between_the_two_libraries():
    """★ 批量编辑里带 move 的移到另一个库,同时改的名字与颜色照样生效并同步给持有者,持有与装备都保留;另一个库原有的不动。"""
    titles.set_library([_lib('A'), _lib('B')])
    assert titles.add_titles([_t('L', '粉')], True)[1] is None
    titles.set_record(U1, [_t('A')], ['A'])
    assert titles.set_library([_lib('B', orig='B'), dict(_lib('A2', '红', orig='A'), move=True)]) is None
    assert titles.library() == [_t('B')] and titles.limited() == [_t('A2', '红'), _t('L', '粉')]
    assert titles.get(U1) == {'titles': [_t('A2', '红')], 'equipped': ['A2']}
    assert titles.set_limited([_lib('L', '粉', orig='L'), dict(_lib('A3', orig='A2'), move=True)]) is None
    assert titles.library() == [_t('B'), _t('A3')] and titles.limited() == [_t('L', '粉')]
    assert titles.get(U1) == {'titles': [_t('A3')], 'equipped': ['A3']}
    # 从头衔库删掉的:有人持有的 A3 移进限定库,没人持有的 B 直接删
    assert titles.set_library([]) is None and titles.library() == [] and titles.limited() == [_t('L', '粉'), _t('A3')]
    assert titles.get(U1) == {'titles': [_t('A3')], 'equipped': ['A3']}


def test_batch_edits_refuse_bad_moves_and_deleting_held_limited_titles():
    """★ 套装成员不能只移走一部分,限定库有人持有的不能删,名字在两个库、留下的与移走的、套装之间都不能重复;不合法时两个库与玩家都不变。"""
    titles.set_library([_lib('A'), _lib('B'), _lib('C')])
    assert titles.set_sets([{'name': '星月', 'kind': 'set', 'titles': ['A', 'B']}]) is None
    assert titles.add_titles([_t('L'), _t('M')], True)[1] is None
    titles.set_record(U1, [_t('L')], ['L'])
    rows = lambda saved, gone='', **edits: [{**t, 'orig': t['name'], **edits.get(t['name'], {})} for t in saved if t['name'] != gone]
    lib, lim = titles.library(), titles.limited()
    for save, sent, err in ((titles.set_library, rows(lib, A={'move': True}), '套装「星月」的头衔只能一起移动'), (titles.set_library, rows(lib, 'A'), '头衔「A」在套装「星月」里，先把它移出套装再删除'),
                            (titles.set_library, rows(lib, C={'move': True, 'name': 'L'}), '头衔「L」已在限定库里'), (titles.set_library, rows(lib, C={'move': True, 'name': 'B'}), '头衔「B」重复'),
                            (titles.set_library, rows(lib, C={'move': True, 'name': '星月'}), '头衔「星月」和套装重名'), (titles.set_library, rows(lib, C={'move': 1}), '头衔格式错误'),
                            (titles.set_limited, rows(lim, M={'move': True, 'name': 'A'}), '头衔「A」已在头衔库里'), (titles.set_limited, rows(lim, M={'move': True, 'name': '星月'}), '头衔「星月」和套装重名'),
                            (titles.set_limited, rows(lim, L={'move': True, 'name': 'M'}), '头衔「M」重复'), (titles.set_limited, rows(lim, 'L'), '头衔「L」有 1 位玩家持有，不能在批量编辑里删除')):
        assert save(sent) == err
    assert (titles.library(), titles.limited()) == (lib, lim) and titles.get(U1) == {'titles': [_t('L')], 'equipped': ['L']}
    assert titles.set_limited(rows(lim, 'M')) is None and titles.limited() == [_t('L')]           # 没人持有的可以删


def test_styles_used_by_the_library_cannot_be_deleted_and_renames_reach_it():
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('开发者', '红', '活动')])
    titles.set_record(U1, [_t('开发者')], None)
    err = titles.set_colors([r for r in _rows('color') if r['name'] != '红'])
    assert err and '红' in err and '1' in err                     # 头衔库一项,持有者不重复计
    rows = _rows('color')
    rows[_pos(rows, '红')]['name'] = '大红'
    assert titles.set_colors(rows) is None
    rows = _rows('category')
    rows[_pos(rows, '活动')]['name'] = '圣诞节'
    assert titles.set_categories(rows) is None
    assert titles.library() == [_t('开发者', '大红', '圣诞节')] and titles.get(U1)['titles'] == [_t('开发者', '大红', '圣诞节')]


def test_display_order_puts_custom_first_and_drives_equip_index():
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('L橙', '橙'), _lib('L蓝', '蓝'), _lib('L活动', '蓝', '活动')])
    titles.set_record(U1, [_t('L活动', '蓝', '活动'), _t('L橙', '橙'), _t('限定蓝', '蓝'), _t('限定活动', '橙', '活动'), _t('L蓝', '蓝')], 'L蓝')
    b = titles.board(U1)
    assert [t['name'] for t in b['mine']] == ['限定蓝', '限定活动', 'L橙', 'L蓝', 'L活动']
    assert [t['name'] for t in b['custom']] == ['限定蓝', '限定活动'] and b['equipped'] == ['L蓝']
    assert [t['name'] for t in b['library']] == ['L橙', 'L蓝', 'L活动']
    assert b['colors']['橙'] == '#FF8C00' and b['categories'] == ['长期', '活动']
    assert titles.equip(U1, '1')[0]['titles'][0]['name'] == '限定蓝'
    assert titles.equip(U1, '5')[0]['titles'][0]['name'] == 'L活动'
    assert titles.board(U2) == dict(b, custom=[], mine=[], equipped=[])


# ─────────────────────────────────────────────────────────────────────────
# 指令
# ─────────────────────────────────────────────────────────────────────────


def _ev(content, *, group=True, uid=U1, full=False, at=False):
    """``full`` 是全量群里的消息(GROUP_MESSAGE_CREATE),``at`` 表示 @ 了机器人。"""
    ev = MagicMock()
    ev.event_type = dispatcher.GROUP_MESSAGE_CREATE if full else dispatcher.GROUP_AT_MESSAGE_CREATE if group else dispatcher.C2C_MESSAGE_CREATE
    ev.is_at_self = at
    ev.message_id = 'M_CHAT'
    ev.is_group, ev.is_direct = group, not group
    ev.group_id = 'G1' if group else ''
    ev.channel_id = ''
    ev.user_id = uid
    ev.content = content
    ev.appid = ''
    ev.is_interaction = False
    ev.reply = AsyncMock()
    ev.reply_image = AsyncMock()
    return ev


async def _send(content, **kw):
    """经「头衔」主指令发一条消息,返回事件。"""
    ev = _ev(content, **kw)
    await dispatcher.lgtbot_title(ev, re.search(dispatcher._P_TITLE, content))
    return ev


async def _call(content, **kw):
    return (await _send(content, **kw)).reply.await_args.args[0]


@pytest.fixture
def renders(monkeypatch):
    """假的头衔图片渲染:记下传进来的参数,回固定字节;依赖齐全、不配图床。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    calls = []

    def fake_render(title, sub, sections, footer, cols, empty='', badge=''):
        calls.append({'title': title, 'sub': sub, 'sections': sections, 'footer': footer, 'cols': cols, 'empty': empty, 'badge': badge})
        return b'PNG'

    monkeypatch.setattr(dispatcher.titles_image, 'render', fake_render)
    monkeypatch.setattr(dispatcher.titles_image, 'missing_dependency', lambda: '')
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(dispatcher.userinfo, 'display_name', lambda uid: {U1: '铁蛋玩家'}.get(uid, ''))
    return calls


def _cells(section):
    return [(c['name'], c['hex'], c['owned'], c['equipped'], c['index'], c['label']) for c in section[1]]


async def test_my_titles_groups_custom_as_limited_and_collected_with_categories(renders):
    from types import SimpleNamespace
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('L橙', '橙'), _lib('L活动', '蓝', '活动'), _lib('没拿到', '红')])
    titles.set_record(U1, [_t('L活动', '蓝', '活动'), _t('限定款', '粉'), _t('L橙', '橙')], 'L橙')
    ev = await _send('头衔 我的')
    ev.reply.assert_not_awaited()
    ev.reply_image.assert_awaited_once_with(b'PNG')                 # 没配图床:直接回图片
    call = renders[0]
    assert call['title'] == '我的头衔' and call['cols'] == 3 and call['sub'] == '铁蛋玩家　共 3 个头衔'      # 获取没开:不写剩余次数
    assert [s[0] for s in call['sections']] == ['限定', '已收集'] and call['empty'] == ''
    assert _cells(call['sections'][0]) == [('限定款', '#E84393', True, False, 1, '长期')]
    assert _cells(call['sections'][1]) == [('L橙', '#FF8C00', True, True, 2, '长期'), ('L活动', '#2980B9', True, False, 3, '活动')]
    assert call['badge'] == ''                                      # 只装备一个:标题旁不写
    assert titles.equip(U1, '3')[0]['added'][0]['name'] == 'L活动'  # 图上的序号就是装备序号
    assert titles.set_draw_config(dict(titles.draw_config(), groups=[HOST])) is None
    await _send('头衔 我的')
    assert renders[-1]['sub'] == '铁蛋玩家　共 3 个头衔 · 今日还可获取 3 次'
    assert [c['equipped'] for c in renders[-1]['sections'][1][1]] == [True, True] and renders[-1]['badge'] == '已装备 2 个'
    for _ in range(3):
        titles.draw(U1, SimpleNamespace(random=lambda: 0.999))       # 都没抽中,次数照样用掉
    await _send('头衔 我的')
    assert renders[-1]['sub'] == '铁蛋玩家　共 3 个头衔 · 今日获取次数已用完'


async def test_my_titles_alias_answers_like_the_subcommand(renders):
    titles.set_record(U1, [_t('A')], 'A')
    for text in ('我的头衔', '/我的头衔'):
        ev = await _send(text, full=True)                           # 全量群里没叫机器人也响应
        ev.reply_image.assert_awaited_once_with(b'PNG')
    await _send('头衔 我的')
    assert len(renders) == 3 and renders[0]['title'] == '我的头衔' and renders[0] == renders[1] == renders[2]


async def test_my_titles_without_titles_is_still_an_image_with_the_hint(renders):
    ev = await _send('头衔我的', uid=U2)
    ev.reply.assert_not_awaited()
    ev.reply_image.assert_awaited_once_with(b'PNG')
    call = renders[0]
    assert call['title'] == '我的头衔' and call['sections'] == [] and call['empty'] == '您还没有头衔' and '头衔 列表' in call['footer']


async def test_my_titles_switch_to_five_columns_from_fifteen_collected_titles(renders):
    assert dispatcher._MY_TITLES_WIDE == 15
    titles.set_library([_lib(f'L{i}') for i in range(15)])
    held = [_t(f'L{i}') for i in range(14)] + [_t(f'限定{i}') for i in range(5)]
    titles.set_record(U1, held, None)                               # 已收集 14 个,限定不算
    await _send('头衔 我的')
    titles.set_record(U1, held + [_t('L14')], None)
    await _send('头衔 我的')
    assert [c['cols'] for c in renders] == [3, 5]


async def test_sets_show_as_one_cell_in_the_list_and_tag_their_members_in_mine(renders):
    """头衔列表里套装 / 系列合成一格放在第一个成员的位置,左上角写「套装 N个」或「系列 已收集 / 总数」,持有任一成员就点亮、装备着成员就标装备中,整套都有的套装写套数;我的头衔里成员各自一格,挂上套装 / 系列名,重复的写数量。"""
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('A'), _lib('B'), _lib('C'), _lib('X', '红'), _lib('E', category='活动'), _lib('F', category='活动'), _lib('G', category='活动')])
    assert titles.set_sets([{'name': '星月', 'kind': 'set', 'titles': ['A', 'B']}, {'name': '浪花', 'kind': 'series', 'titles': ['E', 'F', 'G']}]) is None
    titles.set_record(U1, [_t('A'), _t('F', category='活动')], 'F')
    await _send('头衔 列表')
    secs = dict(renders[-1]['sections'])
    assert [(c['name'], c['owned'], c['equipped'], c['tag'], c['count']) for c in secs['长期']] == [('X', False, False, '', 0), ('星月', True, False, '套装 2个', 0), ('C', False, False, '', 0)]
    assert [(c['name'], c['owned'], c['equipped'], c['tag'], c['count']) for c in secs['活动']] == [('浪花', True, True, '系列 1 / 3', 0)]
    await _send('头衔 我的')
    assert [(c['name'], c['index'], c['tag']) for _label, cells in renders[-1]['sections'] for c in cells] == [('A', 1, '星月'), ('F', 2, '浪花')]
    titles.set_record(U1, [dict(_t('A'), count=3), dict(_t('B'), count=2), dict(_t('F', category='活动'), count=2)], 'F')
    await _send('头衔 列表')
    assert [(c['name'], c['count']) for c in dict(renders[-1]['sections'])['长期']] == [('X', 0), ('星月', 2), ('C', 0)]      # 套数取成员里最少的
    await _send('头衔 我的')
    assert [(c['name'], c['tag'], c['count']) for _label, cells in renders[-1]['sections'] for c in cells] == [('A', '星月', 3), ('B', '星月', 2), ('F', '浪花', 2)]
    titles.equip(U1, 'A')                                           # 装备着多个:套装与系列都标装备中
    await _send('头衔 列表')
    secs = dict(renders[-1]['sections'])
    assert [(c['name'], c['equipped']) for c in secs['长期'] + secs['活动']] == [('X', False), ('星月', True), ('C', False), ('浪花', True)]


async def test_limited_sets_show_as_one_cell_only_to_their_holders(renders):
    """★ 限定库里的套装 / 系列在头衔列表的「限定」里同样合成一格,一个成员都没有的玩家看不到;我的头衔里成员各自一格,挂上它的名称。"""
    titles.set_library([_lib('X')])
    assert titles.add_titles([_t(n) for n in 'LABEF'], True)[1] is None
    assert titles.set_sets([{'name': '星月', 'kind': 'set', 'titles': ['A', 'B'], 'limited': True}, {'name': '浪花', 'kind': 'series', 'titles': ['E', 'F'], 'limited': True}]) is None
    titles.set_record(U1, [_t('B'), _t('L'), _t('A'), _t('E')], ['A'])
    await _send('头衔 列表')
    assert [(c['name'], c['owned'], c['equipped'], c['tag'], c['count']) for c in dict(renders[-1]['sections'])['限定']] == [('星月', True, True, '套装 2个', 1), ('L', True, False, '', 1), ('浪花', True, False, '系列 1 / 2', 0)]
    assert renders[-1]['sub'].endswith('已收集 0 / 1 · 限定 4')
    await _send('头衔 我的')
    assert [(c['name'], c['index'], c['tag']) for c in dict(renders[-1]['sections'])['限定']] == [('B', 1, '星月'), ('A', 2, '星月'), ('L', 3, ''), ('E', 4, '浪花')]
    await _send('头衔 列表', uid=U2)
    assert dict(renders[-1]['sections'])['限定'] == []


async def test_title_list_groups_by_category_in_five_columns_without_labels(renders):
    assert (await _call('头衔 列表')).endswith('头衔库里还没有头衔')
    titles.set_categories(_rows('category') + [{'name': '活动'}])
    titles.set_library([_lib('L蓝', '蓝'), _lib('L橙', '橙'), _lib('L活动', '紫', '活动')])
    titles.set_record(U1, [_t('限定款', '粉'), _t('L橙', '橙')], '限定款')
    ev = await _send('/头衔 列表', group=False)
    call = renders[0]
    assert call['title'] == '头衔列表' and call['cols'] == 5 and call['sub'] == '铁蛋玩家　已收集 1 / 3 · 限定 1' and call['badge'] == ''
    assert [s[0] for s in call['sections']] == ['限定', '长期', '活动', titles.UNKNOWN_CATEGORY]
    assert _cells(call['sections'][0]) == [('限定款', '#E84393', True, True, 0, '')]
    assert _cells(call['sections'][1]) == [('L橙', '#FF8C00', True, False, 0, ''), ('L蓝', '#2980B9', False, False, 0, '')]
    assert _cells(call['sections'][2]) == [('L活动', '#8E44AD', False, False, 0, '')] and call['sections'][3][1] == []
    ev.reply_image.assert_awaited_once_with(b'PNG')
    # 别人的限定头衔不出现在自己的头衔列表里
    await _send('头衔 列表', uid=U2)
    assert renders[1]['sections'][0] == ('限定', [])
    titles.equip(U1, 'L橙')                                        # 装备着的都标装备中,装备着多个时标题右侧写几个
    await _send('头衔 列表')
    assert [(c['name'], c['equipped']) for _label, cells in renders[-1]['sections'] for c in cells] == [('限定款', True), ('L橙', True), ('L蓝', False), ('L活动', False)]
    assert renders[-1]['badge'] == '已装备 2 个'


async def test_title_images_go_through_the_image_host_when_configured(renders, monkeypatch):
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'qq_file')
    monkeypatch.setattr(uploader, 'upload_image', AsyncMock(return_value='https://img/t.png'))
    monkeypatch.setattr(uploader, 'get_image_size', lambda data: (1080, 640))
    titles.set_record(U1, [_t('A')], 'A')
    ev = await _send('头衔 我的')
    ev.reply.assert_awaited_once_with(f'<@{U1}>\n![我的头衔 #1080px #640px](https://img/t.png)')
    ev.reply_image.assert_not_awaited()
    uploader.upload_image.return_value = None                       # 图床上传失败:退回直接回图
    ev = await _send('头衔 我的')
    ev.reply_image.assert_awaited_once_with(b'PNG')


async def test_title_images_ask_for_missing_dependencies_without_a_text_fallback(renders, monkeypatch):
    monkeypatch.setattr(dispatcher.titles_image, 'missing_dependency', lambda: '缺少 Pillow')
    titles.set_record(U1, [_t('A')], 'A')
    for text in ('头衔 我的', '头衔 列表'):
        assert await _call(text) == f'<@{U1}>\n❌ 头衔图片渲染缺少 Pillow，请联系管理员安装'
    assert renders == []


def test_title_image_renders_grids_with_and_without_labels():
    pytest.importorskip('PIL')
    from plugins.LGTBot_ElainaBot.mod.users import titles_image as ti
    if ti.missing_dependency():
        pytest.skip('本机没有中文字体')
    from io import BytesIO
    from PIL import Image, ImageChops
    size = lambda png: Image.open(BytesIO(png)).size
    cell = {'name': '一个很长很长的头衔名字', 'hex': '#FF8C00', 'owned': True, 'equipped': True, 'index': 0, 'label': ''}
    faded = dict(cell, name='未持有', owned=False, equipped=False)
    w, h = size(ti.render('头衔列表', '已收集 1 / 6', [('限定', [cell]), ('长期', [cell] + [faded] * 4 + [dict(cell, tag='套装 2个')]), ('空', [])], '底部提示', 5))
    section = ti.GAP + 58                                           # 小节间距 + 小标题
    assert w == ti.width(5) == 1400 and h == 40 + 124 + (section + ti.CELL_H) + (section + 2 * ti.CELL_H + ti.GAP) + 20 + 56 + 40
    # 头衔列表里有数量:格子稍微加高,数量放在名字下方
    assert size(ti.render('头衔列表', '', [('长期', [cell, dict(cell, tag='套装 2个', count=2)])], '底部提示', 5))[1] == 40 + 124 + section + ti.CELL_H_COUNT + 20 + 56 + 40
    labeled = [('限定', [dict(cell, index=1, label='长期')])]
    w, h = size(ti.render('我的头衔', '', labeled, '底部提示', 3))
    assert w == ti.width(3) == 1080 and h == 40 + 124 + section + ti.CELL_H_LABEL + 20 + 56 + 40
    # 标题右侧的胶囊:只在标题栏里、标题右边多出来,图片尺寸不变
    plain = Image.open(BytesIO(ti.render('我的头衔', '铁蛋　共 1 个头衔', labeled, '底部提示', 3))).convert('RGB')
    badged = Image.open(BytesIO(ti.render('我的头衔', '铁蛋　共 1 个头衔', labeled, '底部提示', 3, badge='已装备 3 个'))).convert('RGB')
    left, top, _right, bottom = ImageChops.difference(plain, badged).getbbox()
    assert badged.size == plain.size == (w, h) and left > 40 + 28 + 150 and 40 < top and bottom < 40 + 124
    # 带分类的格子里有套装 / 系列标签与数量:标签与「装备中」同一行,格子不加高
    tagged = [('已收集', [dict(cell, index=1, label='长期', tag='星月', count=3), dict(cell, index=2, label='长期', tag='一个很长很长的套装名字', equipped=False)])]
    assert size(ti.render('我的头衔', '', tagged, '底部提示', 3)) == (w, h) and size(ti.render('我的头衔', '', tagged, '底部提示', 5)) == (ti.width(5, label=True), h)
    assert ti.width(3, label=True) == ti.width(3) and ti.width(5, label=True) > ti.width(5)
    # 一个格子都没有:正文画提示框;有格子时提示不占地方
    assert size(ti.render('我的头衔', '', [('限定', []), ('已收集', [])], '底部提示', 3, empty='您还没有头衔')) == (1080, 40 + 124 + ti.GAP + ti.EMPTY_H + 20 + 56 + 40)
    assert size(ti.render('我的头衔', '', labeled, '底部提示', 3, empty='您还没有头衔')) == (w, h)


async def test_title_main_command_routes_subcommands_and_answers_the_rest_with_help(renders):
    help_md = await _call('头衔')
    for cmd in ('/头衔 我的', '/头衔 列表', '/头衔 获取', '/头衔 装备 ', '/头衔 卸下 '):
        assert f'text="{cmd}"' in help_md, cmd
    assert '头衔 卸下 全部' in help_md
    assert (await _send('头衔')).reply.await_args.kwargs['buttons'] == [[dispatcher.buttons.BTN_BACKPACK, dispatcher.buttons.BTN_SHOP]]
    # 子指令不存在、或「我的」「列表」「获取」后面还跟着东西:都回帮助,不转给引擎
    for content in ('/头衔', '头衔 1', '头衔真好看', '头衔 我的们', '头衔 列表 2', '头衔 获取 2', '头衔 抽取', '头衔 切换 1'):
        assert await _call(content) == help_md, content
    # 获取规则:没开时只写一句;群里另说包不包括本群,私信写明不能获取
    assert await _call('头衔获取') == dispatcher._TITLE_DRAW_HEAD + '当前未开启头衔获取'
    assert titles.set_draw_config(dict(titles.draw_config(), groups=[HOST])) is None
    md = await _call('/头衔 获取')
    assert md.startswith(dispatcher._TITLE_DRAW_HEAD + '今日剩余：3 / 3（计分第一名）\n' + titles.PER_WIN_RULE + '\n获取模式：') and md.endswith('开放群聊：1 个（不包括本群）')
    assert '抽' not in md
    assert (await _call('头衔 获取', group=False)).endswith('开放群聊：1 个（私信不能获取）')
    assert renders == []
    titles.set_library([_lib('L')])
    await _send('头衔我的')
    await _send('/头衔列表')
    assert [r['title'] for r in renders] == ['我的头衔', '头衔列表']
    assert (await _call('头衔装备 无')).endswith('您还没有头衔')
    assert (await _call('头衔卸下 1')).endswith('您还没有头衔')


async def test_full_group_chatter_gets_help_only_when_the_bot_is_called(renders, monkeypatch):
    """全量群里没叫机器人:单发「头衔」或接不认识的内容当闲聊不回(消息照常登记进引用池),五个子指令照常响应;@ 了机器人(含开头的文字 @)才回帮助。"""
    from types import SimpleNamespace
    from plugins.LGTBot_ElainaBot.mod.messaging import quota
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    monkeypatch.setattr(dispatcher.helpers, 'get_sender', lambda appid='': SimpleNamespace(_bot_name='LGTBot'))
    for content in ('头衔', '/头衔', '头衔 1', '头衔真好看', '头衔 我的们', '头衔 列表 2'):
        (await _send(content, full=True)).reply.assert_not_awaited()
    assert [r['ref_value'] for r in quota._active_ref['g:G1']] == ['M_CHAT']
    titles.set_library([_lib('L')])
    await _send('头衔 我的', full=True)
    await _send('头衔列表', full=True)
    assert [r['title'] for r in renders] == ['我的头衔', '头衔列表']
    assert (await _call('头衔 装备 无', full=True)).endswith('您还没有头衔')
    assert (await _call('头衔 卸下 全部', full=True)).endswith('您还没有头衔')
    assert (await _call('头衔 获取', full=True)).startswith(dispatcher._TITLE_DRAW_HEAD)
    help_md = await _call('头衔')
    assert await _call('头衔 1', full=True, at=True) == help_md
    ev = _ev('@LGTBot 头衔 1', full=True)
    await dispatcher.lgtbot_title(ev, re.search(dispatcher._P_TITLE, '头衔 1'))       # 框架剥掉开头的文字 @ 再匹配
    assert ev.reply.await_args.args[0] == help_md


async def test_equip_title_replies_and_never_echoes_input():
    assert (await _call('头衔 装备 1')).endswith('您还没有头衔')
    titles.set_record(U1, [_t('铁蛋', '蓝'), _t('Ace', '橙')], None)
    assert (await _call('头衔 装备 1')).endswith('✅ 已装备头衔：$\\textcolor{#FF8C00}{\\text{Ace}}$')
    assert titles.get(U1)['equipped'] == ['Ace']
    assert (await _call('头衔 装备 Ace')).endswith('您已经装备：$\\textcolor{#FF8C00}{\\text{Ace}}$')
    assert (await _call('/头衔装备铁蛋')).endswith('✅ 已装备头衔：$\\textcolor{#2980B9}{\\text{铁蛋}}$\n当前装备 2 个，播报时随机选取')
    for arg in ('奇怪的输入', '99', '1 奇怪的输入'):
        text = await _call(f'头衔 装备 {arg}')
        assert arg not in text and '奇怪' not in text and '头衔 我的' in text
    assert titles.get(U1)['equipped'] == ['Ace', '铁蛋']
    usage = await _call('头衔 装备')
    assert '用法' in usage and '头衔 我的' in usage and '头衔 卸下' in usage


async def test_unequip_title_replies_and_never_echoes_input():
    assert (await _call('头衔 卸下 1')).endswith('您还没有头衔')
    titles.set_record(U1, [_t('铁蛋', '蓝'), _t('Ace', '橙'), _t('B', '红')], None)       # 展示顺序:Ace、B、铁蛋
    assert (await _call('头衔 装备 1 2 3')).endswith('✅ 已装备头衔：$\\textcolor{#FF8C00}{\\text{Ace}}$、$\\textcolor{#E74C3C}{\\text{B}}$、$\\textcolor{#2980B9}{\\text{铁蛋}}$\n当前装备 3 个，播报时随机选取')
    assert (await _call('头衔 卸下 3 1')).endswith('✅ 已卸下头衔：$\\textcolor{#2980B9}{\\text{铁蛋}}$、$\\textcolor{#FF8C00}{\\text{Ace}}$')     # 只剩一个:不写随机播报
    assert titles.get(U1)['equipped'] == ['B']
    assert (await _call('头衔 卸下 Ace')).endswith('您没有装备这个头衔')
    assert (await _call('头衔 卸下 1 3')).endswith('您没有装备这些头衔')
    for arg in ('奇怪的输入', '2 奇怪的输入'):
        text = await _call(f'头衔 卸下 {arg}')
        assert '奇怪' not in text and '头衔 我的' in text
    assert titles.get(U1)['equipped'] == ['B']
    assert (await _call('头衔卸下全部')).endswith('✅ 已卸下全部头衔')
    assert (await _call('头衔 卸下 全部')).endswith('您当前没有装备头衔')
    usage = await _call('头衔 卸下')
    assert '用法' in usage and '头衔 卸下 全部' in usage


async def test_equip_and_unequip_replies_carry_input_fill_buttons():
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    mine, equip, unequip = buttons.BTN_MY_TITLES, buttons.BTN_TITLE_EQUIP, buttons.BTN_TITLE_UNEQUIP
    # 都是回填输入框的指令按钮(type=2、不带 enter):「我的头衔」蓝框,「装备头衔」「卸下头衔」蓝底并留空格等玩家补序号
    assert [(b['data'], b['type'], b['style'], 'enter' in b) for b in (mine, equip, unequip)] == [('/头衔 我的', 2, 1, False), ('/头衔 装备 ', 2, 4, False), ('/头衔 卸下 ', 2, 4, False)]
    assert (await _send('头衔 装备')).reply.await_args.kwargs['buttons'] == [[equip, mine]]
    assert (await _send('头衔 卸下')).reply.await_args.kwargs['buttons'] == [[unequip, mine]]
    assert (await _send('头衔 装备 1')).reply.await_args.kwargs['buttons'] == [[mine]]      # 还没有头衔
    titles.set_record(U1, [_t('A')], None)
    for content in ('头衔 装备 1', '头衔 装备 A', '头衔 装备 不存在', '头衔 装备 无', '头衔 卸下 1', '头衔 卸下 全部', '头衔 卸下 不存在'):
        assert (await _send(content)).reply.await_args.kwargs['buttons'] == [[mine]], content


async def test_equip_and_unequip_by_command_are_not_audited(monkeypatch):
    """★ 玩家自己用指令装备 / 卸下头衔不记审计,装备照常生效;「头衔 装备 无」同「头衔 卸下 全部」。"""
    audits = []
    monkeypatch.setattr(dispatcher.audit, 'record', lambda *a, **k: audits.append((a, k)))
    assert (await _call('头衔 装备 无')).endswith('您还没有头衔')
    titles.set_record(U1, [_t('A'), _t('B', '红')], None)
    assert (await _call('头衔 装备 无')).endswith('您当前没有装备头衔')
    await _call('头衔 装备 1')
    await _call('头衔 装备 2')
    assert titles.get(U1)['equipped'] == ['B', 'A']
    await _call('头衔 卸下 A')
    assert titles.get(U1)['equipped'] == ['B']
    assert (await _call('头衔装备无')).endswith('✅ 已卸下全部头衔')
    assert titles.get(U1)['equipped'] == [] and audits == []


def test_title_commands_never_reach_the_engine():
    for text in ('头衔', '/头衔', '头衔 我的', '/头衔我的', '头衔 列表', '头衔 装备', '头衔 装备 2', '/头衔 装备 铁 蛋', '头衔装备2', '头衔 卸下 1 2', '头衔卸下全部', '头衔 1', '头衔真好看', '头衔 我的们', '我的头衔', '/我的头衔'):
        assert dispatcher._is_exclusive_command(text), text
    for text in ('我的', '列表', '我的头衔们', '我的头衔 列表', '看我的头衔', '切换头衔 2', '装备头衔 2', '卸下头衔', '说头衔'):
        assert not dispatcher._is_exclusive_command(text), text


def test_engine_thread_records_the_requester_on_its_own_thread():
    seen = {}
    state.engine_request.uid = 'MAIN'

    def fake_engine(content, uid, gid):
        seen['uid'] = state.engine_request.uid

    t = threading.Thread(target=dispatcher._run_engine, args=(fake_engine, ('/新游戏 五子棋', HOST, 'G1'), HOST))
    t.start()
    t.join()
    assert seen == {'uid': HOST}
    assert state.engine_request.uid == 'MAIN'


# ─────────────────────────────────────────────────────────────────────────
# 播报对象
# ─────────────────────────────────────────────────────────────────────────

_JOIN = f'玩家 <@{U2}> 加入了游戏\n\n游戏名称：五子棋\n- 当前用户数：2'
_LEAVE = f'玩家 <@{U2}> 退出了游戏\n\n游戏名称：五子棋\n- 当前用户数：1'
_NEW = '现在玩家可以在群里通过「/加入」报名比赛\n\n游戏名称：五子棋'


def test_new_game_broadcast_picks_the_requester_once():
    state.engine_request.uid = HOST
    callbacks.cb_match_event('G1', False, 'new_game', '五子棋')
    assert callbacks._take_title_uid(_NEW) == HOST
    assert callbacks._take_title_uid(_NEW) == ''


def test_join_broadcast_picks_the_joiner_and_leave_picks_nobody():
    state.engine_request.uid = 'SOMEONE_ELSE'
    callbacks.cb_match_event('G1', False, 'join_leave', '五子棋')
    assert callbacks._take_title_uid(_JOIN) == U2
    callbacks.cb_match_event('G1', False, 'join_leave', '五子棋')
    assert callbacks._take_title_uid(_LEAVE) == ''


def test_other_broadcasts_reset_the_mark():
    state.engine_request.uid = HOST
    for kind in ('game_started', 'announce', 'all_left'):
        callbacks.cb_match_event('G1', False, 'new_game', '五子棋')
        callbacks.cb_match_event('G1', False, kind, '')
        assert callbacks._take_title_uid(_NEW) == '', kind
    callbacks.cb_match_event('G1', False, 'game_started', '')
    assert callbacks._take_title_uid(_NEW) == ''


def test_mark_is_invisible_to_other_threads():
    callbacks.cb_match_event('G1', False, 'join_leave', '五子棋')
    seen = []
    t = threading.Thread(target=lambda: seen.append(callbacks._take_title_uid(_JOIN)))
    t.start()
    t.join()
    assert seen == ['']
    assert callbacks._take_title_uid(_JOIN) == U2


async def test_send_callbacks_hand_the_title_uid_to_their_task(monkeypatch):
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    got = {}

    async def fake_text(key, tid, is_uid, msg, btns, title_uid='', *_):
        got['text'] = title_uid

    async def fake_mixed(key, tid, is_uid, segs, images, plain, btns, title_uid=''):
        got['mixed'] = title_uid

    monkeypatch.setattr(callbacks, '_serialized_text_send', fake_text)
    monkeypatch.setattr(callbacks, '_serialized_mixed_send', fake_mixed)
    monkeypatch.setattr(callbacks, '_read_rendered_image', lambda p: b'png')
    callbacks.cb_match_event('G1', False, 'join_leave', '五子棋')
    callbacks.cb_send_text_message('G1', False, _JOIN)
    callbacks.cb_match_event('G1', False, 'join_leave', '五子棋')
    callbacks.cb_send_image_message('G1', False, ['/x.png'], _JOIN + '\x01IMG0\x01')
    for _ in range(5):
        await asyncio.sleep(0)
    assert got == {'text': U2, 'mixed': U2}


# ─────────────────────────────────────────────────────────────────────────
# 播报顺序
# ─────────────────────────────────────────────────────────────────────────


async def _run_send(monkeypatch, *, push: bool, game: str, title_uid=HOST, mixed=False):
    """跑一次建房广播的串行发送,返回按送达顺序排列的消息首行。"""
    from plugins.LGTBot_ElainaBot.mod import helpers
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    # 每个用例一个新 loop,上个用例建的锁绑在已关闭的 loop 上,争用时会让排队的 task 直接出错
    monkeypatch.setattr(callbacks, '_send_locks', {})
    monkeypatch.setattr(helpers, 'can_push_group', lambda gid: push)
    monkeypatch.setattr(callbacks.page_logs, 'log_outgoing', lambda *a, **k: None)
    sent = []

    async def fake_send(target_id, is_uid, msg, extra, *_):
        await asyncio.sleep(0)
        sent.append(msg.split('\n')[0])

    monkeypatch.setattr(callbacks, '_send_text_quota_managed', fake_send)
    monkeypatch.setattr(callbacks, '_send_mixed_message', lambda tid, is_uid, segs, images, plain, extra: fake_send(tid, is_uid, plain, extra))
    callbacks._pending_tip_keys.clear()
    callbacks._pending_dm_warn_keys.clear()
    try:
        callbacks.cb_match_event('G1', False, 'new_game', game)
        callbacks._title_mark.kind = ''
        if mixed:
            await callbacks._serialized_mixed_send('g:G1', 'G1', False, [('text', _NEW)], {}, _NEW, None, title_uid)
        else:
            await callbacks._serialized_text_send('g:G1', 'G1', False, _NEW, None, title_uid)
        for _ in range(20):
            await asyncio.sleep(0)
    finally:
        callbacks._pending_tip_keys.clear()
        callbacks._pending_dm_warn_keys.clear()
    return sent


async def test_title_notice_follows_the_reply_limit_tip(monkeypatch):
    monkeypatch.setattr(callbacks.userinfo, 'display_name', lambda uid: {HOST: '房主*'}.get(uid, ''))
    titles.set_record(HOST, [_t('铁蛋', '紫')], '铁蛋')
    sent = await _run_send(monkeypatch, push=False, game='五子棋')
    # 玩家名是展示昵称,按 markdown 转义
    assert sent == [_NEW.split('\n')[0], '## ⚠️ 消息回复限制', '$\\textcolor{#8E44AD}{\\textbf{【铁蛋】}}$ 房主\\* 加入游戏']


async def test_title_notice_follows_the_dm_warning(monkeypatch):
    monkeypatch.setattr(callbacks.userinfo, 'display_name', lambda uid: '')
    titles.set_record(HOST, [_t('铁蛋', '紫')], '铁蛋')
    game = next(iter(callbacks._DM_LIMITED_GAMES))
    sent = await _run_send(monkeypatch, push=True, game=game, mixed=True)
    # 查不到昵称时退回 @,由出站改写成各场景的写法
    assert len(sent) == 3 and sent[1].startswith('## ') and sent[2] == f'$\\textcolor{{#8E44AD}}{{\\textbf{{【铁蛋】}}}}$ <@{HOST}> 加入游戏'


async def test_title_notice_picks_one_equipped_title_at_random(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(callbacks.userinfo, 'display_name', lambda uid: {HOST: '房主'}.get(uid, ''))
    titles.set_record(HOST, [_t('铁蛋', '紫'), _t('Ace', '橙')], ['铁蛋', 'Ace'])
    picks = []
    monkeypatch.setattr(titles, '_rng', SimpleNamespace(choice=lambda ts: picks.append([t['name'] for t in ts]) or ts[-1]))
    sent = await _run_send(monkeypatch, push=True, game='五子棋')
    assert picks == [['铁蛋', 'Ace']] and sent[-1] == '$\\textcolor{#FF8C00}{\\textbf{【Ace】}}$ 房主 加入游戏'


async def test_no_notice_without_an_equipped_title(monkeypatch):
    titles.set_record(HOST, [_t('铁蛋', '紫')], None)
    assert len(await _run_send(monkeypatch, push=True, game='五子棋')) == 1
    assert len(await _run_send(monkeypatch, push=True, game='五子棋', title_uid='')) == 1
