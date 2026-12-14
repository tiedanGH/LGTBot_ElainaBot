#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「胜点」面板接口测试 —— 首屏数据、找玩家、保存配置、调整胜点四条路由与审计。

aiohttp 是 webui 的顶层 import,dev 机可能没装 → importorskip 守卫(同 test_webui_pages)。
"""

from __future__ import annotations

import json

import pytest

from plugins.LGTBot_ElainaBot.mod.users import points, titles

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
    for attr, name, kind in (('_draw', 'draw.json', dict), ('_colors', 'colors.json', list)):
        monkeypatch.setattr(titles, attr, titles._JsonFile(str(tmp_path / name), kind))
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
    """★ 获取配置:不合法不写、不记;有变化记一条审计,开放群聊写新增 / 移除(带注释)与注释的修改;没有变化不记。"""
    resp = await pp.config_handler(_Req({'reset': '25:00', 'values': [1], 'groups': []}))
    assert resp.status == 400 and '重置时间' in _body(resp)['message'] and audits == []
    body = _body(await pp.config_handler(_Req({'reset': '04:00', 'values': [1, 2, 3], 'groups': [f'{G1} #比赛群']})))
    assert body['success'] and body['config'] == {'reset': '04:00', 'values': [1, 2, 3], 'groups': [G1], 'group_notes': {G1: '比赛群'}} and body['message'] == '获取配置已保存'
    assert audits == [('points', '编辑胜点配置', f'重置时间 00:00 → 04:00；每日胜点 1 1 1 2 2 2 3 3 3 20 → 1 2 3；新增开放群聊 {G1}（比赛群）')]
    assert _body(await pp.config_handler(_Req({'reset': '04:00', 'values': [1, 2, 3], 'groups': [f'{G1} #比赛群']})))['message'] == '获取配置没有变化' and len(audits) == 1
    await pp.config_handler(_Req({'reset': '04:00', 'values': [], 'groups': [f'{G1} #活动群']}))
    assert audits[-1][2] == f'每日胜点 1 2 3 → 无；修改开放群聊注释 {G1}（比赛群 → 活动群）'
    await pp.config_handler(_Req({'reset': '04:00', 'values': [], 'groups': []}))
    assert audits[-1][2] == f'移除开放群聊 {G1}（活动群）'


async def test_search_by_name_or_openid_carries_points(pp):
    points.apply_changes([{'openid': U1, 'op': 'set', 'value': 9}])
    assert _body(await pp.search_handler(_Req(q='铁')))['results'] == [{'openid': U1, 'name': '铁蛋', 'avatar': '', 'points': 9}]
    assert _body(await pp.search_handler(_Req(openid=U2)))['results'] == [{'openid': U2, 'name': '', 'avatar': '', 'points': 0}]
    for query, msg in (({'openid': 'bad'}, 'OpenID'), ({}, '昵称或 OpenID'), ({'q': 'x' * 33}, '32')):
        resp = await pp.search_handler(_Req(**query))
        assert resp.status == 400 and msg in _body(resp)['message']


async def test_bad_bodies_are_rejected(pp):
    for handler in (pp.config_handler, pp.apply_handler):
        resp = await handler(_Req(ValueError('x')))
        assert resp.status == 400 and 'JSON' in _body(resp)['message']


def test_payload_sorts_players_and_counts_today(pp):
    """首屏数据:玩家按胜点从高到低,带今日第一的次数,另带获取配置。"""
    points.award_win(U1)
    points.award_win(U2)
    points.award_win(U2)
    data = json.loads(pp.get_data())
    assert data['config'] == points.config()
    assert [(p['openid'], p['points'], p['today']) for p in data['players']] == [(U2, 2, 2), (U1, 1, 1)]
