#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玩家胜点 —— 配置校验、按重置时间换算的「当天」、计分第一名按当天第几次获得、开放群聊、面板调整。"""

from __future__ import annotations

from datetime import datetime

import pytest

from plugins.LGTBot_ElainaBot.mod.users import points, titles

U1 = '0123456789ABCDEF0123456789ABCDEF'
U2 = 'FEDCBA9876543210FEDCBA9876543210'
G1 = 'A1B2C3D4E5F60718293A4B5C6D7E8F90'


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    """每个用例一份独立的胜点文件与头衔获取配置。"""
    for attr, name, kind in (('_points', 'points.json', dict), ('_config', 'config.json', dict), ('_daily', 'daily.json', dict)):
        monkeypatch.setattr(points, attr, titles._JsonFile(str(tmp_path / name), kind))
    for attr, name, kind in (('_draw', 'draw.json', dict), ('_colors', 'colors.json', list)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))


def _cfg(values, reset='00:00', groups=()):
    assert points.set_config({'reset': reset, 'values': list(values), 'groups': list(groups)}) is None


def _at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m)


def test_config_defaults_and_validation():
    """★ 默认 0 点重置、前 10 次依次 1 1 1 2 2 2 3 3 3 20、没有开放群聊;不合法的不写盘,留空表示不发放。"""
    assert points.config() == {'reset': '00:00', 'values': [1, 1, 1, 2, 2, 2, 3, 3, 3, 20], 'groups': [], 'group_notes': {}}
    ok = {'reset': '04:00', 'values': [], 'groups': []}
    for bad, msg in ((dict(ok, reset='24:00'), '重置时间'), (dict(ok, reset='4:00'), '重置时间'), (dict(ok, values=[1, -1]), '第 2 个'), (dict(ok, values=[True]), '第 1 个'),
                     (dict(ok, values=[1] * 51), '最多'), (dict(ok, values='1 2'), '格式'), (dict(ok, groups='x'), '开放群聊格式'), (dict(ok, groups=[G1, 'bad']), '第 2 行'), ('x', '格式')):
        err = points.set_config(bad)
        assert err and msg in err, (bad, err)
    assert points.config()['reset'] == '00:00'
    assert points.set_config({'reset': '04:30', 'values': [], 'groups': [f'{G1} #比赛群 ', '', G1]}) is None
    assert points.config() == {'reset': '04:30', 'values': [], 'groups': [G1], 'group_notes': {G1: '比赛群'}}      # 空行跳过、重复的只留一个、行尾注释另存


def test_award_follows_the_nth_first_place_of_the_day():
    """★ 当天第 N 次第一获得第 N 个数值,超出的只计次不获得,数值为 0 的那次也不获得;每人各算各的。"""
    _cfg([1, 0, 3])
    got = [points.award_win(U1, _at(10)) for _ in range(4)]
    assert got == [{'nth': 1, 'gained': 1, 'points': 1}, None, {'nth': 3, 'gained': 3, 'points': 4}, None]
    assert points.today_counts(_at(10)) == {U1: 4} and points.all_points() == {U1: 4}
    assert points.award_win(U2, _at(10)) == {'nth': 1, 'gained': 1, 'points': 1}


def test_day_rolls_over_at_the_reset_time():
    """★ 重置时间之前算前一天:04:00 重置时 03:59 的第一还算前一天的次数,04:00 起重新计数。"""
    _cfg([1, 2, 3], reset='04:00')
    assert points.award_win(U1, _at(23, day=13))['nth'] == 1
    assert points.award_win(U1, _at(3, 59))['nth'] == 2
    assert points.award_win(U1, _at(4, 0)) == {'nth': 1, 'gained': 1, 'points': 4}
    assert points.today_counts(_at(5)) == {U1: 1}


def test_open_groups_are_saved_by_internal_id(union_bind):
    """绑定统一 ID 时,开放群聊填绑定机器人的群 OpenID 也认,换成统一 ID 保存,注释跟着走。"""
    union_bind('D' * 32, G1, group=True)
    _cfg([1], groups=['D' * 32 + ' #比赛群', G1])
    assert points.config()['groups'] == [G1] and points.config()['group_notes'] == {G1: '比赛群'}
    assert points.enabled(G1) is True


def test_enabled_only_in_its_own_open_groups_with_some_points():
    """★ 只有胜点的开放群聊能获得,头衔获取的开放群聊不算;配置的胜点全为 0 或留空时哪里都不发。"""
    assert titles.set_draw_config(dict(titles.draw_config(), groups=[G1])) is None
    assert not points.enabled(G1)
    _cfg([1], groups=[G1])
    assert points.enabled(G1) and not points.enabled('')
    _cfg([0, 0], groups=[G1])
    assert not points.enabled(G1)


def test_win_notice_text():
    assert points.win_notice({'nth': 3, 'gained': 2, 'points': 15}) == '胜点 +2（今日第 3 次），当前 15'


def test_apply_changes_adds_subtracts_and_sets_in_order():
    """★ 面板调整:增加 / 减少 / 设为按行顺序叠加,同一玩家多行累计;返回有变化的玩家调整前后,减到 0 的不再保留,设成原值的不算变化。"""
    changed, err = points.apply_changes([{'openid': U1, 'op': 'add', 'value': 10}, {'openid': U2, 'op': 'set', 'value': 7}, {'openid': U1, 'op': 'sub', 'value': 3}])
    assert err is None and changed == [{'openid': U1, 'before': 0, 'after': 7}, {'openid': U2, 'before': 0, 'after': 7}]
    assert points.all_points() == {U1: 7, U2: 7}
    changed, err = points.apply_changes([{'openid': U2, 'op': 'sub', 'value': 7}, {'openid': U1, 'op': 'set', 'value': 7}])
    assert err is None and changed == [{'openid': U2, 'before': 7, 'after': 0}]
    assert points.all_points() == {U1: 7}


def test_apply_changes_validates_everything_before_writing():
    """★ 有一行不合法就整批不写:OpenID、操作、数值、减到负数、超过一次的行数上限。"""
    assert points.apply_changes([{'openid': U1, 'op': 'add', 'value': 5}])[1] is None
    cases = (([], '没有'), ('x', '没有'), ([{'openid': 'bad', 'op': 'add', 'value': 1}], 'OpenID'), ([{'openid': U1, 'op': 'mul', 'value': 1}], '操作'),
             ([{'openid': U1, 'op': 'add', 'value': -1}], '数值'), ([{'openid': U1, 'op': 'add', 'value': 1.5}], '数值'),
             ([{'openid': U2, 'op': 'add', 'value': 1}, {'openid': U1, 'op': 'sub', 'value': 6}], '第 2 行减少后胜点为负数'),
             ([{'openid': U1, 'op': 'add', 'value': 1}] * (points.BATCH_MAX + 1), '最多'))
    for rows, msg in cases:
        changed, err = points.apply_changes(rows)
        assert changed == [] and err and msg in err, err
    assert points.all_points() == {U1: 5}


def test_bad_values_in_files_fall_back_safely():
    """手改坏的配置用默认值;胜点不是正整数的玩家不算持有。"""
    points._config.save({'reset': '99:99', 'values': ['a'], 'groups': 'x', 'group_notes': []})
    assert points.config() == points.CONFIG_DEFAULTS
    points._points.save({U1: 5, U2: -3, G1: True})
    assert points.all_points() == {U1: 5}
