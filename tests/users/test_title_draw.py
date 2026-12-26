#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""头衔抽取与套装 / 系列测试 —— users.titles 的套装 / 系列与抽取配置读写校验、抽取规则、抽取提示,以及结算后在抽取群里给第一名抽取的流程。

被测行为:
  · 套装 / 系列:成员至少两个、同色同分类,一个头衔只属于一个,名称不与头衔重名;可以整组在头衔库或限定库,成员不能单独换库;头衔改名同步成员,删成员、改坏颜色分类不放行;
    改套装成员同步给持有整套的玩家(新成员按套数发放,移出的收回),只有部分成员的、系列、改名不动玩家;批量授予整套,已有整套的跳过
  · 头衔数量:1–上限的整数,为 1 时不写进数据,读到不合法的当 1;头衔库改名保留数量
  · 抽取配置:缺省值(默认开启、可重复);次数为整数或不限、开关与模式为布尔、概率大于 0 且不超过 100%、颜色存在且不重复、颜色概率合计 100%、群为合法 OpenID 且可带行尾注释;颜色改名同步,保存过的配置里在用的颜色不能删;没有开关的旧配置里次数或概率为 0 的当作关闭
  · 头衔包获取:默认关闭,开启时要选一种开得出头衔的头衔包;概率与每日次数和头衔获取分开,头衔次数用完后照常获取,此刻开不出头衔时不获取;分类 / 颜色改名同步
  · 抽取:每日次数按胜利计(用完返回 None,次日重算);先按抽中概率,再选池(两池都能抽才按活动池概率)、再按颜色概率选稀有度,抽空的颜色按比例分;
    配置外的颜色抽不到;可重复模式下已获得的照样抽到并加数量(套装先补齐、整套都有才各加一,系列从全部成员里给一个),数量到上限为止;
    不重复模式下已获得的不再抽到,套装给全部未获得的成员,系列给一个,都已获得时标集齐;原本没有头衔的顺带装备
  · 结算后:抽取群里的计分对局(game_over)才打标记,结算广播发完才抽,并列第一各发一条 @ 提示,用完次数的不发;私信、不记录的结算、非抽取群都不抽
  · 同一条提示依次写头衔、头衔包、胜点,没有的不写;胜点的开放群聊与头衔获取分开;全员同分的平局按引擎库判定,不发
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, callbacks, state
from plugins.LGTBot_ElainaBot.mod.users import points, shop, titles
from plugins.LGTBot_ElainaBot.tests.stats.test_metrics import _make_db

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'
U3 = '00112233445566778899AABBCCDDEEFF'
G1 = 'A1B2C3D4E5F60718293A4B5C6D7E8F90'
G2 = 'B1B2C3D4E5F60718293A4B5C6D7E8F91'


@pytest.fixture(autouse=True)
def _titles_files(tmp_path, monkeypatch):
    """每个用例一份独立的数据目录。"""
    for attr, name, kind in (('_players', 'titles.json', dict), ('_colors', 'colors.json', list), ('_categories', 'categories.json', list),
                             ('_library', 'library.json', list), ('_limited', 'limited.json', list), ('_sets', 'sets.json', list), ('_draw', 'draw.json', dict),
                             ('_draw_counts', 'draw_counts.json', dict)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
    monkeypatch.setattr(titles, '_today', lambda: '2026-11-27')
    for attr, name, kind in (('_points', 'points.json', dict), ('_config', 'points_config.json', dict), ('_daily', 'points_daily.json', dict)):
        monkeypatch.setattr(points, attr, titles._JsonFile(str(tmp_path / name), kind))
    monkeypatch.setattr(shop, '_backpacks', titles._JsonFile(str(tmp_path / 'backpacks.json'), dict))


class _Rng:
    """random() 按顺序吐出给定的值;choice 取 ``picks`` 给的下标,没给就取第一个。"""

    def __init__(self, *vals, picks=()):
        self.vals, self.picks = list(vals), list(picks)

    def random(self):
        return self.vals.pop(0)

    def choice(self, seq):
        return seq[self.picks.pop(0) if self.picks else 0]


def _t(name, color='蓝', category='长期'):
    return {'name': name, 'color': color, 'category': category}


def _lib(name, color='蓝', category='长期', orig=''):
    return {'orig': orig, 'name': name, 'color': color, 'category': category}


def _set(name, members, kind='set', orig=''):
    return {'orig': orig, 'name': name, 'kind': kind, 'titles': members}


def _setup_library(*extra):
    titles.set_categories([{'name': '长期', 'orig': '长期'}, {'name': '活动'}])
    assert titles.set_library([_lib('A'), _lib('B'), _lib('C'), _lib('D', '紫'), _lib('E', category='活动'), _lib('F', category='活动'), *extra]) is None


def _config(**over):
    cfg = dict(titles.draw_config(), groups=[G1])
    cfg.update(over)
    assert titles.set_draw_config(cfg) is None


def _pack(**over):
    """开着的头衔包获取:活动分类,缺省 10%、每天 3 次。"""
    return dict({'enabled': True, 'daily_limit': 3, 'chance': 10, 'kind': 'category', 'value': '活动', 'name': ''}, **over)


# ─────────────────────────────────────────────────────────────────────────
# 套装与系列
# ─────────────────────────────────────────────────────────────────────────


def test_sets_validate_members_and_take_the_members_style():
    _setup_library()
    bad = ['x', [_set('', ['A', 'B'])], [_set('套', ['A'])], [_set('套', ['A', 'A'])], [_set('套', ['A', 'Z'])],
           [_set('套', ['A', 'D'])], [_set('套', ['A', 'E'])], [_set('A', ['B', 'C'])], [_set('套', ['A', 'B'], 'pack')],
           [_set('套', ['A', 'B']), _set('套', ['C', 'B'])], [_set('套', ['A', 'B']), _set('列', ['B', 'C'], 'series')],
           [_set('套', ['A', 'B'], orig='不存在')], [_set('套', 'AB')]]
    for rows in bad:
        assert titles.set_sets(rows), rows
    assert not os.path.exists(titles._sets.path)
    assert titles.set_sets([_set(' 星月 ', ['A', 'B']), _set('浪花', ['E', 'F'], 'series')]) is None
    assert titles.sets() == [{'name': '星月', 'kind': 'set', 'titles': ['A', 'B'], 'color': '蓝', 'category': '长期', 'limited': False},
                             {'name': '浪花', 'kind': 'series', 'titles': ['E', 'F'], 'color': '蓝', 'category': '活动', 'limited': False}]


def test_library_renames_reach_sets_and_set_members_stay_consistent():
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B'])]) is None
    rows = [dict(t, orig=t['name']) for t in titles.library()]
    for r in rows:
        if r['name'] == 'A':
            r['name'] = 'A2'
    assert titles.set_library(rows) is None
    assert titles.sets()[0]['titles'] == ['A2', 'B']
    rows = [dict(t, orig=t['name']) for t in titles.library()]
    err = titles.set_library([r for r in rows if r['name'] != 'B'])
    assert err and '星月' in err                                      # 删套装成员先移出套装
    err = titles.set_library([dict(r, color='紫') if r['name'] == 'A2' else r for r in rows])
    assert err and '颜色和分类须一致' in err
    assert titles.set_library(rows + [_lib('星月')])                  # 不能与套装重名
    assert [t['name'] for t in titles.library()] == ['D', 'A2', 'B', 'C', 'E', 'F']    # 紫排在蓝前


def _names(ts):
    return [t['name'] for t in ts]


def _edit(saved, gone='', **edits):
    """批量编辑的请求行:去掉 ``gone``,``edits`` 按头衔名改字段。"""
    return [{**t, 'orig': t['name'], **edits.get(t['name'], {})} for t in saved if t['name'] != gone]


def test_sets_live_in_either_library_and_take_their_members_along():
    """★ 套装 / 系列整组在头衔库或限定库:保存时不在所选库里的成员一起移过去,持有者照常保留;不带 limited 的留在原来的库,新增的放头衔库。"""
    _setup_library()
    assert titles.add_titles([_t('L'), _t('M')], True)[1] is None
    titles.set_record(U1, [_t('A'), _t('B')], ['B'])
    before = (titles.library(), titles.limited())
    for rows, err in (([dict(_set('星月', ['A', 'B']), limited=1)], '套装格式错误'), ([dict(_set('M', ['A', 'B']), limited=True)], '套装「M」和限定库里的头衔重名'),
                      ([dict(_set('C', ['L', 'M']), limited=True)], '套装「C」和头衔库里的头衔重名'), ([dict(_set('星月', ['L', 'D']), limited=True)], '套装「星月」的头衔颜色和分类须一致')):
        assert titles.set_sets(rows) == err
    assert (titles.library(), titles.limited()) == before and titles.sets() == []
    assert titles.set_sets([dict(_set('星月', ['A', 'B', 'L']), limited=True), _set('浪花', ['E', 'F'], 'series')]) is None
    assert [(s['name'], s['titles'], s['color'], s['category'], s['limited']) for s in titles.sets()] == [('星月', ['A', 'B', 'L'], '蓝', '长期', True), ('浪花', ['E', 'F'], '蓝', '活动', False)]
    assert _names(titles.library()) == ['D', 'C', 'E', 'F'] and sorted(_names(titles.limited())) == ['A', 'B', 'L', 'M']
    assert titles.get(U1) == {'titles': [_t('A'), _t('B')], 'equipped': ['B']}
    # 不带 limited:原样留着;系列移进限定库、套装移回头衔库可以同时做
    assert titles.set_sets([_set('星月', ['A', 'B', 'L'], orig='星月'), _set('浪花', ['E', 'F'], 'series', orig='浪花')]) is None
    assert [s['limited'] for s in titles.sets()] == [True, False]
    assert titles.set_sets([dict(_set('星月', ['A', 'B'], orig='星月'), limited=False), dict(_set('浪花', ['E', 'F'], 'series', orig='浪花'), limited=True)]) is None
    assert [s['limited'] for s in titles.sets()] == [False, True]
    assert sorted(_names(titles.library())) == ['A', 'B', 'C', 'D'] and sorted(_names(titles._limited.load())) == ['E', 'F', 'L', 'M']      # 移出套装的 L 留在限定库,移走的不留在文件里
    # 手改成一半在头衔库、一半在限定库的:按第一个成员所在的库算,不足两个就不算套装
    titles._sets.save([{'name': '杂', 'kind': 'set', 'titles': ['A', 'E', 'B']}, {'name': '散', 'kind': 'set', 'titles': ['F', 'C']}])
    assert [(s['name'], s['titles'], s['limited']) for s in titles.sets()] == [('杂', ['A', 'B'], False)]


def test_batch_edits_move_whole_sets_and_guard_limited_members():
    """★ 批量编辑里套装 / 系列整组移到另一个库照样算一组,成员改名跟着换;只移一部分、删成员、颜色不一致、单独换库、与它重名都不放行,限定库里的也一样。"""
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B']), _set('浪花', ['E', 'F'], 'series')]) is None
    titles.set_record(U1, [_t('A'), _t('B')], ['A'])
    move = {'move': True}
    assert titles.set_library(_edit(titles.library(), A=move)) == '套装「星月」的头衔只能一起移动'
    assert titles.set_library(_edit(titles.library(), A=dict(move, name='A2'), B=move)) is None
    assert [(s['name'], s['titles'], s['limited']) for s in titles.sets()] == [('星月', ['A2', 'B'], True), ('浪花', ['E', 'F'], False)]
    assert _names(titles.library()) == ['D', 'C', 'E', 'F'] and _names(titles.limited()) == ['A2', 'B']
    assert titles.get(U1) == {'titles': [_t('A2'), _t('B')], 'equipped': ['A2']}
    lib, lim = titles.library(), titles.limited()
    for save, rows, err in ((titles.set_limited, _edit(lim, B=move), '套装「星月」的头衔只能一起移动'), (titles.set_limited, _edit(lim, 'B'), '头衔「B」在套装「星月」里，先把它移出套装再删除'),
                            (titles.set_limited, _edit(lim, B={'color': '紫'}), '套装「星月」的头衔颜色和分类须一致，先调整套装再修改'), (titles.set_limited, _edit(lim, A2=dict(move, name='星月'), B=move), '头衔「星月」和套装重名'),
                            (titles.set_library, _edit(lib, C={'name': '星月'}), '头衔「星月」和套装重名'), (titles.set_limited, _edit(lim) + [_lib('浪花')], '头衔「浪花」和系列重名')):
        assert save(rows) == err
    assert titles.save_title(dict(_lib('B', orig='B'), limited=False)) == (None, '头衔「B」在套装「星月」里，只能随套装一起移动')
    assert titles.delete_title('B') == (None, '头衔「B」在套装「星月」里，先把它移出套装再删除')
    assert titles.add_titles([_t('星月')], False) == (None, '头衔「星月」和套装重名')
    assert (titles.library(), titles.limited()) == (lib, lim)
    # 限定库里改名同步到套装;整组移回头衔库
    assert titles.save_title(dict(_lib('B2', orig='B'), limited=True))[1] is None and titles.sets()[0]['titles'] == ['A2', 'B2']
    assert titles.set_limited(_edit(titles.limited(), A2={'name': 'A'})) is None and titles.sets()[0]['titles'] == ['A', 'B2']
    assert titles.set_limited(_edit(titles.limited(), A=move, B2=move)) is None
    assert titles.sets()[0] == {'name': '星月', 'kind': 'set', 'titles': ['A', 'B2'], 'color': '蓝', 'category': '长期', 'limited': False} and titles.limited() == []


def test_set_members_are_listed_together():
    """★ 同一个套装 / 系列的成员在头衔库、限定库与我的头衔里都排在一起,放在最靠前的成员的位置,装备序号跟着这个顺序。"""
    _setup_library()
    assert titles.add_titles([_t('L'), _t('M'), _t('N')], True)[1] is None
    assert titles.set_sets([_set('星月', ['A', 'C']), dict(_set('浪花', ['L', 'N'], 'series'), limited=True)]) is None
    assert _names(titles.library()) == ['D', 'A', 'C', 'B', 'E', 'F'] and _names(titles.limited()) == ['L', 'N', 'M']
    titles.set_record(U1, [_t(n) for n in 'NMLBCA'], None)
    b = titles.board(U1)
    assert _names(b['mine']) == ['N', 'L', 'M', 'A', 'C', 'B'] and _names(b['custom']) == ['N', 'L', 'M'] and b['library'] == titles.library()
    assert [titles.equip(U1, str(i))[0]['titles'][0]['name'] for i in (2, 5)] == ['L', 'C']


def test_limited_sets_come_whole_out_of_limited_packs_but_never_from_wins():
    """★ 限定库的套装 / 系列不参与胜利获取;限定头衔包里整体算一个:套装开出整套,系列开出一个成员。"""
    _setup_library()
    titles.set_categories([dict(c, orig=c['name']) for c in titles.categories()] + [{'name': '节日'}])
    assert titles.add_titles([_t(n, '紫', '节日') for n in 'PQRST'] + [_t('U', category='节日')], True)[1] is None
    assert titles.set_sets([dict(_set('礼花', ['P', 'Q']), limited=True), dict(_set('彩灯', ['R', 'S'], 'series'), limited=True)]) is None
    _config(daily_limit=None, chance=100, repeat=False, colors=[{'color': '紫', 'percent': 100}])
    assert _names(titles.draw(U1, _Rng(0.0, 0.0))['titles']) == ['D'] and titles.draw(U1, _Rng(0.0))['complete']      # 库里紫色只有 D
    assert titles.pack_state('category', '节日') == ('limited', True)
    res = titles.open_pack(U1, 'category', '节日', _Rng(0.0, picks=[1]))      # 单位依次是 T、礼花、彩灯
    assert _names(res['titles']) == ['P', 'Q'] and res['flavor'] == 'limited' and res['group'] == {'name': '礼花', 'kind': 'set', 'owned': 2, 'total': 2, 'count': 1}
    res = titles.open_pack(U1, 'category', '节日', _Rng(0.0, picks=[1, 1]))      # 不重复:剩 T、彩灯
    assert _names(res['titles']) == ['S'] and res['group'] == {'name': '彩灯', 'kind': 'series', 'owned': 1, 'total': 2, 'count': 0}
    assert _names(titles.get(U1)['titles']) == ['D', 'P', 'Q', 'S']
    # 4 个单位机会相等:紫色 3 个、蓝色 1 个
    assert [_names(titles.open_pack(U2, 'category', '节日', _Rng(r))['titles']) for r in (0.76, 0.74)] == [['U'], ['T']]


def test_editing_set_members_syncs_players_holding_the_whole_set():
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B']), _set('浪花', ['E', 'F'], 'series')]) is None
    titles.set_record(U1, [dict(_t('A'), count=3), dict(_t('B'), count=2)], ['A', 'B'])     # 整套,套数 2
    titles.set_record(U2, [_t('B')], 'B')                                              # 只有部分成员
    assert titles.set_sets([_set('星月', ['B', 'C'], orig='星月'), _set('浪花', ['E', 'F'], 'series', orig='浪花')]) is None
    assert titles.get(U1) == {'titles': [dict(_t('B'), count=2), dict(_t('C'), count=2)], 'equipped': ['B']}   # 移出的 A 收回,装备着就卸下
    assert titles.get(U2) == {'titles': [_t('B')], 'equipped': ['B']}
    before = titles.all_records()
    assert titles.set_sets([_set('星辰', ['B', 'C'], orig='星月'), _set('浪花', ['E', 'F'], 'series', orig='浪花')]) is None    # 只改名
    assert titles.set_sets([_set('星辰', ['B', 'C', 'A'], 'series', orig='星辰'), _set('浪花', ['E', 'F'], 'series', orig='浪花')]) is None   # 改成系列不发放
    assert titles.all_records() == before


def test_grant_gives_whole_sets_and_skips_players_holding_them():
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B']), _set('浪花', ['E', 'F'], 'series')]) is None
    titles.set_record(U1, [_t('A')], 'A')                          # 只有 A:补上 B
    titles.set_record(U2, [_t('A'), _t('B')], 'B')                 # 整套都有:跳过
    res, err = titles.grant([U1, U2, U3], {'set': '星月'})
    assert err is None and res['picked'] == [{'title': {'name': '星月', 'color': '蓝', 'category': '长期'}, 'kind': 'set', 'custom': False}]
    assert res['granted'] == [U1, U3] and res['held'] == [U2] and res['equipped'] == [U3]
    assert titles.get(U1) == {'titles': [_t('A'), _t('B')], 'equipped': ['A']} and titles.get(U3) == {'titles': [_t('A'), _t('B')], 'equipped': ['A']}
    assert titles.grant([U1], {'set': '浪花'}) == (None, '套装不存在，请刷新后再选')       # 系列的成员各自授予
    assert titles.set_sets([dict(_set('星月', ['A', 'B', 'C'], orig='星月'), limited=True)]) is None      # 整套移进限定库:照样整套授予
    res, err = titles.grant([U3], [{'set': '星月'}])
    assert err is None and res['picked'][0]['custom'] is True and res['held'] == [U3] and _names(titles.get(U1)['titles']) == ['A', 'B', 'C']
    titles.delete(U3)
    assert titles.grant([U3], [{'set': '星月'}])[0]['granted'] == [U3] and titles.get(U3) == {'titles': [_t('A'), _t('B'), _t('C')], 'equipped': ['A']}
    assert titles.grant([U1], {'set': '没有'}) == (None, '套装不存在，请刷新后再选')


def test_grant_takes_several_titles_and_sets_at_once():
    """★ 一次选多个:套装展开成员,与单选的头衔按名去重;所选的都已持有才跳过,缺哪个补哪个;没有头衔的装备第一个;有一个不存在就都不写。"""
    _setup_library()
    assert titles.set_sets([_set('星月', ['B', 'C'])]) is None
    titles.set_record(U1, [_t('A')], 'A')
    titles.set_record(U2, [_t('A'), _t('B'), _t('C')], 'C')
    res, err = titles.grant([U1, U2, U3], [{'name': 'A'}, {'set': '星月'}, {'name': 'C'}, {'name': 'A'}])
    assert err is None and [(p['title']['name'], p['kind']) for p in res['picked']] == [('A', 'title'), ('星月', 'set'), ('C', 'title')]
    assert res['granted'] == [U1, U3] and res['held'] == [U2] and res['equipped'] == [U3]
    assert titles.get(U1) == {'titles': [_t('A'), _t('B'), _t('C')], 'equipped': ['A']}
    assert titles.get(U3) == {'titles': [_t('A'), _t('B'), _t('C')], 'equipped': ['A']}
    before = titles.all_records()
    assert titles.grant([U3], [{'name': 'D'}, {'name': '没有'}]) == (None, '头衔不存在，请刷新后再选')
    assert titles.all_records() == before


def test_title_counts_are_validated_and_left_out_of_the_data_when_one():
    _setup_library()
    for n in (0, titles.COUNT_MAX + 1, 1.5, True, '2'):
        assert titles.set_record(U1, [dict(_t('A'), count=n)], 'A'), n
    assert titles.set_record(U1, [dict(_t('A'), count=1), dict(_t('B'), count=titles.COUNT_MAX)], 'A') is None
    assert titles._players.load()[U1]['titles'] == [_t('A'), dict(_t('B'), count=titles.COUNT_MAX)]
    rows = [dict(t, orig=t['name']) for t in titles.library()]
    assert titles.set_library([dict(r, name='B2') if r['name'] == 'B' else r for r in rows]) is None
    assert titles.get(U1)['titles'] == [_t('A'), dict(_t('B2'), count=titles.COUNT_MAX)]         # 改名保留数量
    titles._players.save({U1: {'titles': [dict(_t('A'), count=0), dict(_t('C'), count='x')], 'equipped': 'A'}})
    assert titles.get(U1)['titles'] == [_t('A'), _t('C')]                                      # 不合法的数量当 1


# ─────────────────────────────────────────────────────────────────────────
# 抽取配置
# ─────────────────────────────────────────────────────────────────────────


def test_draw_config_defaults_and_validation():
    assert titles.draw_config() == {'enabled': True, 'daily_limit': 3, 'repeat': True, 'chance': 2.5, 'event_chance': 60.0, 'groups': [], 'group_notes': {},
                                    'pack': {'enabled': False, 'daily_limit': 3, 'chance': 4.0, 'kind': 'category', 'value': '', 'name': ''},
                                    'colors': [{'color': '蓝', 'percent': 60.0}, {'color': '紫', 'percent': 30.0},
                                               {'color': '粉', 'percent': 7.0}, {'color': '红', 'percent': 3.0}]}
    good = dict(titles.draw_config(), groups=[G1])
    bad = [dict(good, daily_limit=v) for v in (3.5, -1, 0, titles.DRAW_LIMIT_MAX + 1, True, '3')]
    bad += [{k: v for k, v in good.items() if k != 'daily_limit'}]                   # 漏传不能当成不限
    bad += [dict(good, **{k: v}) for k in ('repeat', 'enabled') for v in (None, 1, 'true')]
    bad += [dict(good, chance=v) for v in (101, -0.1, 0, '2', None)] + [dict(good, event_chance=v) for v in (100.5, False)]
    bad += [dict(good, colors=v) for v in ([], 'x', [{'color': '金', 'percent': 100}], [{'color': '蓝', 'percent': 50}] * 2,
                                           [{'color': '蓝', 'percent': 0}, {'color': '紫', 'percent': 100}], [{'color': '蓝', 'percent': 99}])]
    bad += [dict(good, groups=v) for v in ('x', [123], ['bad'], [G1, G1[:-1]])]
    for cfg in bad:
        assert titles.set_draw_config(cfg), cfg
    assert not os.path.exists(titles._draw.path)
    err = titles.set_draw_config(dict(good, groups=[G1, 'bad']))
    assert '第 2 行' in err
    colors = [{'color': '蓝', 'percent': 33.33}, {'color': '紫', 'percent': 33.33}, {'color': '红', 'percent': 33.34}]
    assert titles.set_draw_config(dict(good, enabled=False, daily_limit=None, repeat=False, chance=0.5, colors=colors, groups=[f' {G1} ', G1, ''])) is None
    assert titles.draw_config() == dict(good, enabled=False, daily_limit=None, repeat=False, chance=0.5, colors=colors, groups=[G1])


def test_open_groups_are_saved_by_internal_id(union_bind):
    union_bind('D' * 32, G1, group=True)
    assert titles.set_draw_config(dict(titles.draw_config(), groups=['D' * 32 + ' #比赛群'])) is None
    assert titles.draw_config()['groups'] == [G1] and titles.draw_config()['group_notes'] == {G1: '比赛群'}


def test_configs_saved_without_switches_keep_their_state():
    """★ 没有开关的旧配置:次数上限或概率为 0 的当作关闭,这一项换成默认值;其余照常开着,头衔包获取默认关闭。"""
    old = {'daily_limit': 5, 'repeat': True, 'chance': 4.0, 'event_chance': 0.0, 'colors': [{'color': '蓝', 'percent': 100.0}], 'groups': [G1]}
    for over, want in (({}, (True, 5, 4.0)), ({'daily_limit': 0}, (False, 3, 4.0)), ({'chance': 0.0}, (False, 5, 2.5))):
        titles._draw.save(dict(old, **over))
        cfg = titles.draw_config()
        assert (cfg['enabled'], cfg['daily_limit'], cfg['chance']) == want and cfg['event_chance'] == 0.0, over
        assert titles.draw_enabled(G1) is want[0] and not titles.pack_draw_enabled(G1)
        assert titles.set_draw_config(cfg) is None


def test_pack_config_needs_a_pack_that_can_be_opened_and_follows_renames():
    """★ 开启头衔包获取时要选一种按这次保存的颜色概率开得出头衔的头衔包,关闭时可以不选;分类改名跟着换,自己起的名称不变;读到坏的字段用默认值。"""
    _setup_library()                                                # 活动里只有蓝色,长期里有蓝、紫
    good = dict(titles.draw_config(), groups=[G1])
    purple = [{'color': '紫', 'percent': 100}]
    for pack, err in (('x', '获取配置格式错误'), (_pack(enabled=1), '头衔包获取开关'), (_pack(daily_limit=0), '头衔包每日获取次数上限'), (_pack(chance=0), '头衔包获取概率'),
                      (_pack(kind='custom'), '头衔包格式错误'), (_pack(kind=['category']), '头衔包格式错误'), (_pack(name='名' * 13), '头衔包名称最多 12 个字'),
                      (_pack(value=''), '请选择头衔包'), (_pack(value='赛季'), '没有可获得的头衔'), (_pack(kind='color', value='红'), '没有可获得的头衔')):
        assert err in (titles.set_draw_config(dict(good, pack=pack)) or ''), pack
    assert '没有可获得的头衔' in titles.set_draw_config(dict(good, colors=purple, pack=_pack()))       # 颜色概率这次才改,也按新的算
    assert not os.path.exists(titles._draw.path)
    assert titles.set_draw_config(dict(good, pack=_pack(enabled=False, value=''))) is None and not titles.pack_draw_enabled(G1)
    assert titles.set_draw_config(dict(good, pack=_pack(daily_limit=None, name=' 礼包 '))) is None
    assert titles.draw_config()['pack'] == _pack(daily_limit=None, name='礼包') and titles.pack_draw_enabled(G1) and not titles.pack_draw_enabled(G2)
    assert titles.set_categories([{'name': '长期', 'orig': '长期'}, {'name': '圣诞节', 'orig': '活动'}]) is None
    assert titles.draw_config()['pack'] == _pack(daily_limit=None, value='圣诞节', name='礼包')
    assert titles.set_draw_config(dict(good, pack=_pack(value='圣诞节', name='圣诞节头衔包'))) is None
    assert titles.set_categories([{'name': '长期', 'orig': '长期'}, {'name': '活动', 'orig': '圣诞节'}]) is None
    assert titles.draw_config()['pack'] == _pack(name='活动头衔包')                                   # 填的就是默认名时一起换
    titles._draw.save(dict(titles._draw.load(), pack={'enabled': 'x', 'daily_limit': 0, 'chance': 200, 'kind': 'mystery', 'value': '圣诞节', 'name': 5}))
    assert titles.draw_config()['pack'] == dict(titles.PACK_DRAW_DEFAULTS)


def test_draw_groups_take_trailing_notes():
    """★ 抽取群每行「空白 + #」之后是该群的注释:群号照常校验,重复的群取第一个非空注释,移除的群注释一起去掉;draw.json 里不成形的注释读取时丢掉。"""
    good = dict(titles.draw_config(), groups=[G1])
    assert '第 2 行' in titles.set_draw_config(dict(good, groups=[f'{G1} #主群', '', 'bad #坏群']))
    assert titles.set_draw_config(dict(good, groups=[f'{G1} #主群', f' {G2}\t#  测试 群 ', G1, f'{G1} #另一个'])) is None
    cfg = titles.draw_config()
    assert cfg['groups'] == [G1, G2] and cfg['group_notes'] == {G1: '主群', G2: '  测试 群'}
    assert titles.draw_enabled(G1) and titles.draw_enabled(G2)
    assert titles.set_draw_config(dict(good, groups=[G2])) is None
    assert titles.draw_config()['group_notes'] == {}
    titles._draw.save(dict(titles._draw.load(), groups=[G1, G2], group_notes={G1: 5, G2: ' ', U1: '不在抽取群'}))
    assert titles.draw_config()['groups'] == [G1, G2] and titles.draw_config()['group_notes'] == {}
    titles._draw.save(dict(titles._draw.load(), group_notes=['x']))
    assert titles.draw_config()['group_notes'] == {}


def test_draw_colors_follow_renames_and_saved_ones_cannot_be_deleted():
    rows = [dict(c, orig=c['name']) for c in titles.colors()]
    assert titles.set_colors([r for r in rows if r['name'] != '红']) is None         # 没保存过抽取配置:默认里的颜色照删
    assert [c['color'] for c in titles.draw_config()['colors']] == ['蓝', '紫', '粉']
    _config(colors=[{'color': '蓝', 'percent': 90}, {'color': '紫', 'percent': 10}])
    rows = [dict(c, orig=c['name']) for c in titles.colors()]
    err = titles.set_colors([r for r in rows if r['name'] != '紫'])
    assert err and '获取配置' in err
    assert titles.set_colors([dict(r, name='天蓝') if r['name'] == '蓝' else r for r in rows]) is None
    assert titles.draw_config()['colors'] == [{'color': '天蓝', 'percent': 90.0}, {'color': '紫', 'percent': 10.0}]


def test_draw_is_enabled_only_for_configured_groups_while_switched_on():
    assert not titles.draw_enabled(G1)                              # 默认没有抽取群
    _config()
    assert titles.draw_enabled(G1) and not titles.draw_enabled(U1) and not titles.draw_enabled('')
    _config(enabled=False)
    assert not titles.draw_enabled(G1)


# ─────────────────────────────────────────────────────────────────────────
# 抽取规则
# ─────────────────────────────────────────────────────────────────────────


def _unit(name, color='蓝', category='长期', members=None, kind='title'):
    return {'kind': kind, 'name': name, 'titles': members or [name], 'color': color, 'category': category}


def test_pick_unit_picks_pool_then_colour_and_spreads_exhausted_colours():
    cfg = dict(titles.draw_config(), repeat=False)
    units = [_unit('L蓝'), _unit('L紫', '紫'), _unit('L粉', '粉'), _unit('L红', '红'), _unit('L绿', '绿'), _unit('E蓝', category='活动')]
    assert titles._pick_unit(units, set(), cfg, _Rng(0.59, 0.0))['name'] == 'E蓝'       # 60% 活动池
    assert titles._pick_unit(units, set(), cfg, _Rng(0.60, 0.0))['name'] == 'L蓝'
    for roll, want in ((0.59, 'L蓝'), (0.60, 'L紫'), (0.89, 'L紫'), (0.90, 'L粉'), (0.97, 'L红')):
        assert titles._pick_unit(units, set(), cfg, _Rng(0.99, roll))['name'] == want, roll
    # 蓝都已获得:紫 / 粉 / 红按 30 : 7 : 3 分;活动池也空了就直接从长期池抽,不再掷池
    owned = {'L蓝', 'E蓝'}
    assert [titles._pick_unit(units, owned, cfg, _Rng(r))['name'] for r in (0.74, 0.75, 0.92, 0.93)] == ['L紫', 'L粉', 'L粉', 'L红']
    assert titles._pick_unit(units, {'L蓝', 'L紫', 'L粉', 'L红', 'E蓝'}, cfg, _Rng(0.0)) is None   # 绿不在配置里,抽不到
    # 可重复模式:已获得的照样能抽到,照常掷池、掷颜色
    assert titles._pick_unit(units, {'L蓝', 'L紫', 'L粉', 'L红', 'E蓝'}, dict(cfg, repeat=True), _Rng(0.99, 0.0))['name'] == 'L蓝'
    assert titles._pick_unit([_unit('L绿', '绿')], set(), dict(cfg, repeat=True), _Rng(0.0)) is None


def test_draw_remaining_counts_down_and_is_none_while_draws_are_off(monkeypatch):
    _setup_library()
    assert titles.draw_remaining(U1) is None                        # 默认没有抽取群
    _config(daily_limit=2, chance=50)
    assert titles.draw_remaining(U1) == 2
    titles.draw(U1, _Rng(0.9))
    assert titles.draw_remaining(U1) == 1 and titles.draw_remaining(U2) == 2
    monkeypatch.setattr(titles, '_today', lambda: '2026-11-28')
    assert titles.draw_remaining(U1) == 2
    _config(enabled=False)
    assert titles.draw_remaining(U1) is None


def test_unlimited_draws_never_run_out_and_leave_the_count_out_of_notices():
    """★ 不限次数:一直能获取,提示、规则与「头衔 我的」都不写剩余次数;照常计次,改回有上限后按今天已获取的算。"""
    _setup_library()
    _config(daily_limit=None, chance=50)
    for _ in range(5):
        res = titles.draw_win(U1, 1, _Rng(0.9))
        assert res[0]['remaining'] is None and titles.draw_notices(res) == '本次胜利未获得头衔'
    hit = titles.draw_win(U1, 2, _Rng(0.0, 0.99, 0.0, 0.9))
    assert titles.draw_notices(hit) == '本次胜利获取 2 次：\n🎉 恭喜您获得头衔：$\\textcolor{#2980B9}{\\text{A}}$\n未获得头衔'
    assert titles.draw_remaining(U1) is None and titles.draw_rules(G1, U1).split('\n')[0] == titles.draw_rules(G1).split('\n')[0] == '每日次数：不限（计分第一名）'
    _config(daily_limit=6)
    assert titles.draw_remaining(U1) == 0 and titles.draw_win(U1, 1, _Rng(0.9)) is None


def test_draw_pack_counts_apart_from_titles_and_needs_an_openable_pack(monkeypatch):
    """★ 头衔包的概率与每日次数单独计算,互不占用;没起名字用默认名;用完、或此刻开不出头衔时不获取也不占次数;次日重算。"""
    _setup_library()
    _config(daily_limit=1, chance=50, pack=_pack(daily_limit=2))
    assert titles.draw_win(U1, 1, _Rng(0.9)) and titles.draw_win(U1, 1, _Rng(0.9)) is None         # 头衔次数用完
    assert titles.draw_pack(U1, _Rng(0.10)) == {'remaining': 1, 'hit': False, 'item': None}          # 10 ≥ 10:没获得
    assert titles.draw_pack(U1, _Rng(0.09)) == {'remaining': 0, 'hit': True, 'item': {'kind': 'category', 'value': '活动', 'name': '活动头衔包'}}
    assert titles.draw_pack(U1, _Rng(0.0)) is None and titles.draw_remaining(U2) == 1 and titles.draw_pack(U2, _Rng(0.9))['remaining'] == 1
    _config(pack=_pack(kind='color', value='紫', name='紫色礼包', daily_limit=None))
    assert titles.draw_pack(U1, _Rng(0.0)) == {'remaining': None, 'hit': True, 'item': {'kind': 'color', 'value': '紫', 'name': '紫色礼包'}}
    monkeypatch.setattr(titles, '_today', lambda: '2026-11-28')
    _config(pack=_pack(daily_limit=2))
    assert titles.draw_pack(U1, _Rng(0.9))['remaining'] == 1
    assert titles.set_library([dict(t, orig=t['name']) for t in titles.library() if t['category'] != '活动']) is None
    assert titles.draw_pack(U1, _Rng()) is None                     # 活动里没有头衔了
    assert titles._draw_counts.load()['packs'] == {U1: 1}


def test_pack_notice_is_one_line_with_the_remaining_count():
    item = {'kind': 'category', 'value': '活动', 'name': '节日礼包'}
    hit = {'remaining': 2, 'hit': True, 'item': item, 'full': False}
    assert titles.pack_notice(hit) == '🎁 恭喜您获得头衔包：「节日礼包」，已放进背包，今日还可获取 2 次'
    assert titles.pack_notice(dict(hit, remaining=None)) == '🎁 恭喜您获得头衔包：「节日礼包」，已放进背包'
    assert titles.pack_notice(dict(hit, full=True, remaining=0)) == '🎁 本次胜利可获得头衔包，但您的背包已放不下，今日获取次数已用完'
    assert titles.pack_notice({'remaining': 1, 'hit': False, 'item': None}) == '本次胜利未获得头衔包，今日还可获取 1 次'


def test_draw_rules_list_chances_colours_and_groups():
    assert titles.draw_rules(G1) == '当前未开启头衔获取'                  # 默认没有抽取群
    _config(groups=[G1, G2], colors=[{'color': '蓝', 'percent': 90}, {'color': '紫', 'percent': 10}])
    assert titles.draw_rules(G1).split('\n') == ['每日上限：3（计分第一名）', titles.PER_WIN_RULE, '获取模式：可重复', '获取概率：2.5%', '活动头衔概率：60%',
                                                 '颜色概率：$\\textcolor{#2980B9}{\\text{蓝}}$ 90%、$\\textcolor{#8E44AD}{\\text{紫}}$ 10%', '开放群聊：2 个（包括本群）']
    assert titles.draw_rules(U1).endswith('开放群聊：2 个（不包括本群）') and titles.draw_rules('').endswith('开放群聊：2 个（私信不能获取）')
    _config(groups=[G1, G2], repeat=False)
    assert titles.draw_rules(G1).split('\n')[2] == '获取模式：不重复'
    _config(groups=[G1, G2], enabled=False)
    assert titles.draw_rules(G1) == '当前未开启头衔获取'


def test_draw_rules_describe_the_pack_before_the_shared_groups():
    """★ 头衔包获取开着时另起一段写头衔包、它自己的剩余次数与概率;头衔获取关着时只写未开启,头衔包一段照常;头衔包此刻开不出头衔时不写。"""
    _setup_library()
    _config(pack=_pack(daily_limit=2, chance=12.5))
    lines = titles.draw_rules(G1, U1).split('\n')
    assert lines[0] == '今日剩余：3 / 3（计分第一名）' and lines[5].startswith('颜色概率：')
    assert lines[6:] == ['', '🎁 头衔包：「活动头衔包」', '今日剩余：2 / 2（计分第一名）', '获取概率：12.5%', '', '开放群聊：1 个（包括本群）']
    titles.draw_pack(U1, _Rng(0.9))
    lines = titles.draw_rules(G1, U1).split('\n')
    assert (lines[0], lines[8]) == ('今日剩余：3 / 3（计分第一名）', '今日剩余：1 / 2（计分第一名）') and titles.draw_rules(G1).split('\n')[8] == '每日上限：2（计分第一名）'
    _config(enabled=False, pack=_pack(daily_limit=None, name='节日礼包'))
    assert titles.draw_rules(G1, U1) == '当前未开启头衔获取\n\n🎁 头衔包：「节日礼包」\n每日次数：不限（计分第一名）\n获取概率：10%\n\n开放群聊：1 个（包括本群）'
    assert titles.set_library([dict(t, orig=t['name']) for t in titles.library() if t['category'] != '活动']) is None
    assert titles.draw_rules(G1, U1) == '当前未开启头衔获取'


def test_draw_rules_name_groups_by_their_notes():
    """★ 抽取群写了注释时列出注释(markdown 字符转义),有群没写补「等 N 个」,都没写只写群数;后面照旧说明本群能不能抽取。"""
    _config(groups=[f'{G1} #主群', f'{G2}  # 测试*群'])
    assert titles.draw_rules(G1).split('\n')[-1] == '开放群聊：主群、测试\\*群（包括本群）'
    _config(groups=[G1, f'{G2} #测试群'])
    assert titles.draw_rules(U1).split('\n')[-1] == '开放群聊：测试群 等 2 个（不包括本群）'
    _config(groups=[G1, G2])
    assert titles.draw_rules('').split('\n')[-1] == '开放群聊：2 个（私信不能获取）'


def test_draw_rules_show_the_players_remaining_draws_today(monkeypatch):
    _setup_library()
    _config(daily_limit=2, chance=50)
    assert titles.draw_rules(G1, U1).split('\n')[:3] == ['今日剩余：2 / 2（计分第一名）', titles.PER_WIN_RULE, '获取模式：可重复']
    titles.draw(U1, _Rng(0.9))
    assert titles.draw_rules(G1, U1).split('\n')[0] == '今日剩余：1 / 2（计分第一名）' and titles.draw_rules('', U2).split('\n')[0] == '今日剩余：2 / 2（计分第一名）'
    titles.draw(U1, _Rng(0.9))
    assert titles.draw_rules(G2, U1).split('\n')[0] == '今日剩余：0 / 2（计分第一名）'
    assert titles.draw_rules(G1).split('\n')[0] == '每日上限：2（计分第一名）'      # 不知道发送者时只写上限
    monkeypatch.setattr(titles, '_today', lambda: '2026-11-28')
    assert titles.draw_rules(G1, U1).split('\n')[0] == '今日剩余：2 / 2（计分第一名）'
    _config(enabled=False)
    assert titles.draw_rules(G1, U1) == '当前未开启头衔获取'


def test_draw_counts_wins_per_day_and_resets_the_next_day(monkeypatch):
    _setup_library()
    _config(daily_limit=2)
    assert titles.draw(U1, _Rng(0.5)) == {'remaining': 1, 'hit': False, 'titles': [], 'dup': False, 'group': None, 'complete': False}
    assert titles.draw(U1, _Rng(0.5))['remaining'] == 0
    assert titles.draw(U1, _Rng(0.0)) is None                       # 用完了:不抽、不提示
    assert titles.draw(U2, _Rng(0.5))['remaining'] == 1             # 按人计
    monkeypatch.setattr(titles, '_today', lambda: '2026-11-28')
    assert titles.draw(U1, _Rng(0.5))['remaining'] == 1


def test_draw_awards_titles_without_duplicates_and_equips_the_first_one():
    _setup_library()
    _config(daily_limit=10, chance=50, repeat=False)
    assert not titles.draw(U1, _Rng(0.5))['hit']                    # 50 ≥ 50:没抽中
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0))                     # 抽中 → 长期池 → 蓝 → 第一个 A
    assert res['hit'] and res['titles'] == [dict(_t('A'), count=1)] and res['group'] is None and not res['dup']
    assert titles.get(U1) == {'titles': [_t('A')], 'equipped': ['A']}
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0))
    assert res['titles'] == [dict(_t('B'), count=1)]                # A 已获得,不再抽到
    assert titles.get(U1)['equipped'] == ['A']


def test_draw_gives_whole_sets_one_series_member_and_reports_completion():
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B', 'C']), _set('浪花', ['E', 'F'], 'series')]) is None
    _config(daily_limit=10, chance=100, repeat=False, colors=[{'color': '蓝', 'percent': 100}])
    titles.set_record(U1, [_t('B')], None)
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0))                     # 长期池里蓝色只剩星月套装(成员不再单独抽)
    assert res['titles'] == [dict(_t('A'), count=1), dict(_t('C'), count=1)] and res['group'] == {'name': '星月', 'kind': 'set', 'owned': 3, 'total': 3, 'count': 1}
    assert titles.get(U1)['equipped'] == []                         # 原本就有头衔,不替他装备
    res = titles.draw(U1, _Rng(0.0, 0.0, picks=[0, 1]))            # 只剩活动池 → 浪花系列 → 随机给 F
    assert res['titles'] == [dict(_t('F', category='活动'), count=1)] and res['group'] == {'name': '浪花', 'kind': 'series', 'owned': 1, 'total': 2, 'count': 0}
    titles.draw(U1, _Rng(0.0, 0.0))
    res = titles.draw(U1, _Rng(0.0))
    assert res['hit'] and res['complete'] and res['titles'] == []   # 蓝色的都已获得(紫色不在配置里)


def test_repeat_mode_draws_owned_titles_again_and_counts_them():
    _setup_library()
    assert titles.set_sets([_set('星月', ['A', 'B']), _set('浪花', ['E', 'F'], 'series')]) is None
    _config(daily_limit=20, chance=100, colors=[{'color': '蓝', 'percent': 100}])
    titles.set_record(U1, [_t('C')], 'C')
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0))                     # 长期池蓝色:C 与星月套装 → 已有的 C 照样抽到
    assert res['titles'] == [dict(_t('C'), count=2)] and res['dup'] and res['group'] is None
    assert titles.draw_notice(res).endswith('（重复）')
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0, picks=[1]))          # 星月套装:先补齐缺的成员,不算重复
    assert res['titles'] == [dict(_t('A'), count=1), dict(_t('B'), count=1)] and not res['dup']
    assert res['group'] == {'name': '星月', 'kind': 'set', 'owned': 2, 'total': 2, 'count': 1}
    res = titles.draw(U1, _Rng(0.0, 0.99, 0.0, picks=[1]))          # 整套都有:每个成员各加一
    assert res['dup'] and res['group']['count'] == 2 and titles.draw_notice(res).endswith('（重复）')
    assert titles.get(U1) == {'titles': [dict(_t('C'), count=2), dict(_t('A'), count=2), dict(_t('B'), count=2)], 'equipped': ['C']}
    res = titles.draw(U1, _Rng(0.0, 0.0, 0.0, picks=[0, 1]))        # 活动池 → 浪花系列 → 从全部成员里给 F
    assert res['titles'] == [dict(_t('F', category='活动'), count=1)] and not res['dup']
    res = titles.draw(U1, _Rng(0.0, 0.0, 0.0, picks=[0, 1]))
    assert res['dup'] and res['group'] == {'name': '浪花', 'kind': 'series', 'owned': 1, 'total': 2, 'count': 0}
    assert titles.draw_notice(res).endswith('（重复，已收集 1 / 2）')
    titles.set_record(U1, [dict(_t('C'), count=titles.COUNT_MAX)], 'C')
    assert titles.draw(U1, _Rng(0.0, 0.99, 0.0))['titles'] == [dict(_t('C'), count=titles.COUNT_MAX)]     # 到上限不再加


def test_draws_per_win_follow_the_player_count_and_ties():
    """★ 3 人及以下 1 次、4~6 人 2 次、7 人及以上 3 次;多人局并列第一各 1 次。"""
    assert [titles.draws_per_win(n, 1) for n in (1, 2, 3, 4, 6, 7, 12)] == [1, 1, 1, 2, 2, 3, 3]
    assert titles.draws_per_win(3, 2) == titles.draws_per_win(5, 2) == titles.draws_per_win(8, 4) == 1


def test_draw_notices_add_the_remaining_count_and_merge_all_misses():
    """一局的获取提示:获得了头衔时逐次列出,再另起一行写今日剩余;一次都没获得时合成一句,不逐次列出。"""
    hit = {'remaining': 1, 'hit': True, 'titles': [dict(_t('A'), count=1)], 'dup': False, 'group': None, 'complete': False}
    miss = dict(hit, hit=False, titles=[])
    a = '🎉 恭喜您获得头衔：$\\textcolor{#2980B9}{\\text{A}}$'
    assert titles.draw_notices([hit]) == f'{a}\n今日还可获取 1 次'
    assert titles.draw_notices([hit, miss]) == f'本次胜利获取 2 次：\n{a}\n未获得头衔\n今日还可获取 1 次'
    assert titles.draw_notices([miss]) == '本次胜利未获得头衔，今日还可获取 1 次'
    assert titles.draw_notices([dict(miss, remaining=0)] * 3) == '本次胜利 3 次均未获得头衔，今日获取次数已用完'


def test_draw_win_takes_one_daily_slot_for_all_its_draws():
    """★ 每日上限按胜利计:一局不论获取几次只占一次。"""
    _setup_library()
    _config(daily_limit=2)
    res = titles.draw_win(U1, 3, _Rng(0.9, 0.9, 0.9))
    assert len(res) == 3 and all(not r['hit'] and r['remaining'] == 1 for r in res)
    assert titles.draw_remaining(U1) == 1
    assert titles.draw_win(U1, 2, _Rng(0.9, 0.9)) and titles.draw_win(U1, 1, _Rng(0.9)) is None


def test_draw_notices_say_what_happened():
    hit = {'remaining': 2, 'hit': True, 'titles': [dict(_t('A'), count=1)], 'dup': False, 'group': None, 'complete': False}
    assert titles.draw_notice(dict(hit, hit=False)) == '本次胜利未获得头衔，今日还可获取 2 次'
    assert titles.draw_notice(dict(hit, hit=False, remaining=0)) == '本次胜利未获得头衔，今日获取次数已用完'
    assert titles.draw_notice(hit) == '🎉 恭喜您获得头衔：$\\textcolor{#2980B9}{\\text{A}}$'
    assert titles.draw_notice(dict(hit, titles=[], complete=True)) == '🎉 本次胜利可获得头衔，但您已集齐全部头衔'
    two = dict(hit, titles=[_t('A'), _t('B')], group={'name': '星月', 'kind': 'set', 'owned': 2, 'total': 2})
    assert titles.draw_notice(two).startswith('🎉 恭喜您获得套装「星月」：') and '、' in titles.draw_notice(two)
    one = dict(hit, group={'name': '浪花', 'kind': 'series', 'owned': 1, 'total': 3})
    assert titles.draw_notice(one).endswith('（已收集 1 / 3）')


# ─────────────────────────────────────────────────────────────────────────
# 结算后的抽取
# ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def sent(monkeypatch):
    """结算广播与抽取提示的发送都换成记录;每个用例一个新 loop,发送锁与已抽对局跟着清掉。"""
    out = []
    monkeypatch.setattr(state, 'event_loop', None)
    monkeypatch.setattr(callbacks, '_send_locks', {})
    monkeypatch.setattr(callbacks.page_logs, 'log_outgoing', lambda *a, **k: None)
    monkeypatch.setattr(callbacks.audit, 'record', lambda *a, **k: out.append(('audit',) + a))

    async def fake_send(target_id, is_uid, msg, extra, *_):
        await asyncio.sleep(0)
        out.append((target_id, msg))

    monkeypatch.setattr(callbacks, '_send_text_quota_managed', fake_send)
    callbacks._pending_draw_keys.clear()
    callbacks._drawn_matches.clear()
    yield out
    callbacks._pending_draw_keys.clear()
    callbacks._drawn_matches.clear()


@pytest.fixture
def engine_db():
    """用例前后删掉引擎库,让 latest_match_winners 照实查 _make_db 建的库。"""
    def _wipe():
        try:
            os.remove(boot.DB_PATH)
        except OSError:
            pass
    _wipe()
    os.makedirs(os.path.dirname(boot.DB_PATH), exist_ok=True)
    yield
    _wipe()


async def _game_over(target_id=G1, is_uid=False, kind='game_over'):
    """一局结算:打标记 → 发结算广播 → 等调度出去的抽取任务跑完(查库与抽取在线程池里,最多等 1 秒)。"""
    callbacks.cb_match_event(target_id, is_uid, kind, '五子棋')
    await callbacks._serialized_text_send(callbacks.helpers.target_key(target_id, is_uid), target_id, is_uid, '游戏结束，公布分数：', None)
    for _ in range(200):
        await asyncio.sleep(0.005)
        if not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]:
            break


async def test_game_over_in_a_draw_group_draws_for_each_winner_after_the_result(monkeypatch, sent):
    _setup_library()
    _config(groups=[G1], daily_limit=1)
    gid = G1
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (7, [U1, U2], 3) if g == gid else (None, [], 0))   # 三人局 U1、U2 并列第一:各获取 1 次
    monkeypatch.setattr(titles, '_rng', _Rng(0.5, 0.0, 0.99, 0.0))   # U1 没抽中;U2 抽中 A
    monkeypatch.setattr(callbacks.titles, 'player_label', lambda uid: uid)
    await _game_over(gid)
    assert sent[0] == (gid, '游戏结束，公布分数：')                     # 先结算,后抽取
    msgs = [e[1] for e in sent[1:] if e[0] == gid]
    assert msgs == [f'<@{U1}>\n本次胜利未获得头衔，今日获取次数已用完', f'<@{U2}>\n🎉 恭喜您获得头衔：$\\textcolor{{#2980B9}}{{\\text{{A}}}}$\n今日获取次数已用完']
    assert ('audit', 'title', '获得头衔', f'{U2}：「A」') in sent
    sent.clear()
    await _game_over(gid)                                           # 同一局不重复抽
    assert sent == [(gid, '游戏结束，公布分数：')]
    callbacks._drawn_matches.clear()
    await _game_over(gid)                                           # 换一局:两人今天都用完了,不抽也不提示
    assert sent[1:] == [(gid, '游戏结束，公布分数：')]


async def test_bigger_games_give_the_winner_more_draws_in_one_notice(monkeypatch, sent):
    """★ 8 人局的唯一第一名获取 3 次,只占一次每日次数;一次都没获得时合成一句提示。"""
    _setup_library()
    _config(groups=[G1], daily_limit=2)
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (9, [U1], 8))
    monkeypatch.setattr(titles, '_rng', _Rng(0.5, 0.5, 0.5))
    await _game_over(G1)
    msgs = [e[1] for e in sent[1:] if e[0] == G1]
    assert msgs == [f'<@{U1}>\n本次胜利 3 次均未获得头衔，今日还可获取 1 次']


async def test_titles_won_in_one_round_are_audited_once(monkeypatch, sent):
    """★ 一局获得多个头衔合记一条审计,同一头衔获得多次写最终数量;提示逐次列出后写今日剩余。"""
    _setup_library()
    _config(groups=[G1], daily_limit=1)
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (9, [U1], 8))
    monkeypatch.setattr(titles, '_rng', _Rng(0.0, 0.99, 0.0, 0.0, 0.99, 0.0, 0.5))   # 获得 A → 再获得 A → 没获得
    monkeypatch.setattr(callbacks.titles, 'player_label', lambda uid: uid)
    await _game_over(G1)
    assert [e for e in sent if e[0] == 'audit'] == [('audit', 'title', '获得头衔', f'{U1}：「A」×2')]
    a = '🎉 恭喜您获得头衔：$\\textcolor{#2980B9}{\\text{A}}$'
    msgs = [e[1] for e in sent[1:] if e[0] == G1]
    assert msgs == [f'<@{U1}>\n本次胜利获取 3 次：\n{a}\n{a}（重复）\n未获得头衔\n今日获取次数已用完']


async def test_points_ride_in_the_same_notice_as_the_title_draw(monkeypatch, sent):
    """★ 开放群聊的第一名同时获得胜点,写在头衔获取提示的最后一行;头衔今日次数用完后只发胜点一条;两样都没有时不提示。"""
    _setup_library()
    _config(groups=[G1], daily_limit=1)
    assert points.set_config({'reset': '00:00', 'values': [1, 2], 'groups': [G1]}) is None
    mids = iter([7, 8, 9])
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (next(mids), [U1], 2))
    monkeypatch.setattr(titles, '_rng', _Rng(0.5))                    # 没获得头衔
    await _game_over(G1)
    assert [e[1] for e in sent[1:] if e[0] == G1] == [f'<@{U1}>\n本次胜利未获得头衔，今日获取次数已用完\n胜点 +1（今日第 1 次），当前 1']
    sent.clear()
    await _game_over(G1)                                              # 头衔次数用完:只发胜点
    assert [e[1] for e in sent[1:] if e[0] == G1] == [f'<@{U1}>\n胜点 +2（今日第 2 次），当前 3']
    sent.clear()
    await _game_over(G1)                                              # 胜点也超出配置:不提示
    assert [e for e in sent[1:] if e[0] == G1] == [] and points.all_points() == {U1: 3}


async def test_packs_ride_between_the_title_draw_and_the_points(monkeypatch, sent):
    """★ 同一条提示依次写头衔、头衔包、胜点;头衔今日次数用完后照常获取头衔包;头衔包每局只获取 1 次,获得的放进背包并记审计。"""
    _setup_library()
    _config(daily_limit=1, pack=_pack())
    assert points.set_config({'reset': '00:00', 'values': [1, 2], 'groups': [G1]}) is None
    mids = iter([7, 8])
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (next(mids), [U1], 8))
    monkeypatch.setattr(callbacks.titles, 'player_label', lambda uid: uid)
    monkeypatch.setattr(titles, '_rng', _Rng(0.5, 0.5, 0.5, 0.05, 0.9))    # 8 人局:头衔 3 次都没获得,头衔包获得;下一局头衔用完,头衔包没获得
    await _game_over(G1)
    assert [e[1] for e in sent[1:] if e[0] == G1] == [f'<@{U1}>\n本次胜利 3 次均未获得头衔，今日获取次数已用完\n🎁 恭喜您获得头衔包：「活动头衔包」，已放进背包，今日还可获取 2 次\n胜点 +1（今日第 1 次），当前 1']
    assert shop.backpack(U1) == [{'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'count': 1}]
    assert [e for e in sent if e[0] == 'audit'] == [('audit', 'title', '获得头衔包', f'{U1}：「活动头衔包」')]
    sent.clear()
    await _game_over(G1)
    assert [e for e in sent[1:]] == [(G1, f'<@{U1}>\n本次胜利未获得头衔包，今日还可获取 1 次\n胜点 +2（今日第 2 次），当前 3')]


async def test_packs_are_drawn_even_when_titles_and_points_are_off(monkeypatch, sent):
    """★ 只开头衔包获取的群:并列第一各获取一次;今日次数用完后不提示。"""
    _setup_library()
    _config(enabled=False, pack=_pack(daily_limit=1, name='节日礼包'))
    mids = iter([7, 8])
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (next(mids), [U1, U2], 4))
    monkeypatch.setattr(titles, '_rng', _Rng(0.0, 0.9))
    await _game_over(G1)
    assert [e[1] for e in sent[1:] if e[0] == G1] == [f'<@{U1}>\n🎁 恭喜您获得头衔包：「节日礼包」，已放进背包，今日获取次数已用完', f'<@{U2}>\n本次胜利未获得头衔包，今日获取次数已用完']
    assert list(shop.all_backpacks()) == [U1] and titles.get(U1) is None
    sent.clear()
    await _game_over(G1)
    assert sent == [(G1, '游戏结束，公布分数：')]


async def test_a_pack_that_does_not_fit_is_told_but_not_audited(monkeypatch, sent):
    """★ 背包放不下获得的头衔包:提示里说明,背包不变,不记审计。"""
    _setup_library()
    _config(enabled=False, pack=_pack())
    bag = [{'kind': 'category', 'value': '活动', 'name': '活动头衔包', 'count': shop.COUNT_MAX}]
    assert shop.set_backpack(U1, bag) is None
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (7, [U1], 2))
    monkeypatch.setattr(titles, '_rng', _Rng(0.0))
    await _game_over(G1)
    assert sent[1:] == [(G1, f'<@{U1}>\n🎁 本次胜利可获得头衔包，但您的背包已放不下，今日还可获取 2 次')] and shop.backpack(U1) == bag


async def test_points_and_title_draws_use_their_own_open_groups(monkeypatch, sent):
    """★ 胜点与头衔获取的开放群聊分开:只是胜点开放群聊的群只发胜点,只是头衔开放群聊的群只获取头衔;并列第一各自计一次。"""
    _setup_library()
    _config(groups=[G2], daily_limit=3)
    assert points.set_config({'reset': '00:00', 'values': [5], 'groups': [G1]}) is None
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (7, [U1, U2], 4))
    await _game_over(G1)
    assert [e[1] for e in sent[1:] if e[0] == G1] == [f'<@{U1}>\n胜点 +5（今日第 1 次），当前 5', f'<@{U2}>\n胜点 +5（今日第 1 次），当前 5']
    sent.clear()
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: (8, [U1], 2))
    monkeypatch.setattr(titles, '_rng', _Rng(0.5))
    await _game_over(G2)
    assert [e[1] for e in sent[1:] if e[0] == G2] == [f'<@{U1}>\n本次胜利未获得头衔，今日还可获取 2 次'] and points.all_points() == {U1: 5, U2: 5}


async def test_points_skip_matches_where_everyone_ties(engine_db, sent):
    """★ 按引擎库里的真实对局判定:全员同分的平局没有第一名,不发胜点;有人分数不同时并列第一照常都发。"""
    assert points.set_config({'reset': '00:00', 'values': [5], 'groups': [G1, G2]}) is None
    fresh = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    _make_db([('五子棋', fresh, G1, [U1, U2, U3]), ('五子棋', fresh, G2, [(U1, 5), (U2, 5), (U3, 1)])])
    await _game_over(G1)
    await _game_over(G2)
    assert [e for e in sent if e[0] == G1] == [(G1, '游戏结束，公布分数：')]
    assert [e[1] for e in sent if e[0] == G2][1:] == [f'<@{U1}>\n胜点 +5（今日第 1 次），当前 5', f'<@{U2}>\n胜点 +5（今日第 1 次），当前 5']
    assert points.all_points() == {U1: 5, U2: 5}


@pytest.mark.parametrize('target_id, is_uid, kind', [
    (G1, False, 'game_over_unrecorded'),        # 不计分的结算
    (G2, False, 'game_over'),                   # 不是抽取群
    (U1, True, 'game_over'),                                         # 私信
])
async def test_no_draw_outside_scored_games_in_draw_groups(monkeypatch, sent, target_id, is_uid, kind):
    _setup_library()
    _config(groups=[G1], pack=_pack())
    calls = []
    monkeypatch.setattr(callbacks.metrics, 'latest_match_winners', lambda g: calls.append(g) or (7, [U1], 2))
    await _game_over(target_id, is_uid, kind)
    assert calls == [] and [e[1] for e in sent] == ['游戏结束，公布分数：']
