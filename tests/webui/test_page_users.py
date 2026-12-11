#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""page_users 两段式懒加载测试 —— page_handler 按 offset / limit 取首段,不带 limit 取剩余全部。

page_users 顶部 import aiohttp,dev 机常无 → importorskip 守卫(CI 有 aiohttp
时才真跑);userinfo 数据源全部 monkeypatch,不建真库。
"""

from __future__ import annotations

import json

import pytest


def _page_users():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import users as page_users
    return page_users


class _FakeReq:
    """模拟 aiohttp Request:query 就是给定的参数。"""
    def __init__(self, **query):
        self.query = query


@pytest.fixture
def seen(monkeypatch):
    """list_users 换成按 offset 编号的替身,记下最后一次的 limit / offset;总数 1003。"""
    from plugins.LGTBot_ElainaBot.mod.users import userinfo
    calls = {}

    def fake_list(limit=None, offset=0):
        calls['limit'], calls['offset'] = limit, offset
        return [{'openid': f'U{offset + i}'} for i in range(3 if limit is None else min(limit, 3))]
    monkeypatch.setattr(userinfo, 'list_users', fake_list)
    monkeypatch.setattr(userinfo, 'count_users', lambda: 1003)
    return calls


async def test_page_handler_returns_the_head_with_limit(seen):
    """首次切到标签:?offset=0&limit=1000 只取首段,total 为全量。"""
    pu = _page_users()
    data = json.loads((await pu.page_handler(_FakeReq(offset='0', limit='1000'))).text)
    assert data['success'] is True and seen == {'limit': 1000, 'offset': 0}
    assert data['offset'] == 0 and data['total'] == 1003 and [u['openid'] for u in data['users']] == ['U0', 'U1', 'U2']


async def test_page_handler_returns_rest_from_offset(seen):
    """?offset=1000 → 返回 offset 起的剩余全部(limit=None),payload 带 total。"""
    pu = _page_users()
    data = json.loads((await pu.page_handler(_FakeReq(offset='1000'))).text)
    assert data['success'] is True
    assert seen == {'limit': None, 'offset': 1000}      # 不限量:一次取完剩余
    assert data['offset'] == 1000 and data['total'] == 1003
    assert [u['openid'] for u in data['users']] == ['U1000', 'U1001', 'U1002']
    data = json.loads((await pu.page_handler(_FakeReq(offset='-5', limit='-1'))).text)
    assert data['offset'] == 0 and seen == {'limit': 0, 'offset': 0}      # 负数 → 0


async def test_page_handler_rejects_bad_params():
    pu = _page_users()
    for query in ({'offset': 'abc'}, {'offset': '0', 'limit': 'x'}):
        resp = await pu.page_handler(_FakeReq(**query))
        assert getattr(resp, 'status', None) == 400
