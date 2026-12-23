#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「定时任务」标签的接口 —— 系统任务设置的校验与审计、立即执行、订阅改时间与退订、取消 @全体预约;改动类接口都回完整 payload。

page 顶部 import aiohttp,dev 机可能没装 → importorskip。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, state
from plugins.LGTBot_ElainaBot.mod.ops import backup, scheduler


@pytest.fixture
def ps(monkeypatch):
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import dashboard, schedule as page_schedule
    p = boot._get_persistent()
    for key in (scheduler._RUNNING_KEY, scheduler._JOBS_KEY):
        p.pop(key, None)
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)
    records = []
    monkeypatch.setattr(page_schedule.audit, 'record', lambda *a, **k: records.append(a))
    monkeypatch.setattr(dashboard, 'group_names', lambda gids: {g: '测试群' for g in gids if g == 'G1'})
    monkeypatch.setattr(backup, 'latest_backup_ts', lambda: 0.0)
    page_schedule.records = records
    yield page_schedule
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)


class _Req:
    def __init__(self, body=None):
        self._body = body

    async def json(self):
        if self._body is None:
            raise ValueError('bad json')
        return self._body


def _body(resp) -> dict:
    return json.loads(resp.text)


async def test_system_settings_are_validated_saved_and_audited(ps):
    resp = await ps.system_handler(_Req({'job': 'cache_cleanup', 'enabled': True, 'time': '3:30', 'keep_days': 10, 'caches': ['gen', 'avatar']}))
    data = _body(resp)
    assert resp.status == 200 and data['success'] is True
    job = next(j for j in data['system'] if j['id'] == 'cache_cleanup')
    assert (job['enabled'], job['time'], job['keep_days'], job['caches']) == (True, '03:30', 10, ['avatar', 'gen']) and job['next']
    assert ps.records == [('schedule', '修改系统任务', '缓存清理：开启，每天 03:30，清理头像、图片缓存，保留 10 天')]
    resp = await ps.system_handler(_Req({'job': 'cache_cleanup', 'enabled': True, 'time': '03:30', 'keep_days': 10}))
    assert resp.status == 200 and len(ps.records) == 1                 # 没改动不记审计
    for body, err in (({'job': 'nope'}, '未知的系统任务'), ({'job': 'backup', 'time': '25:00'}, '执行时间应为 HH:MM'),
                      ({'job': 'core_cleanup', 'keep_days': 0}, '保留天数应为 1–365 的整数'), (None, '请求体不是 JSON 对象')):
        resp = await ps.system_handler(_Req(body))
        assert resp.status == 400 and _body(resp)['message'] == err


async def test_run_now_starts_the_job_once(ps, monkeypatch):
    gate = asyncio.Event()

    async def fake_execute(jid):
        await gate.wait()
        return True, '完成'

    monkeypatch.setattr(scheduler, '_execute', fake_execute)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    resp = await ps.run_handler(_Req({'job': 'backup'}))
    assert resp.status == 200 and _body(resp)['message'] == '已开始执行「每日备份」'
    resp = await ps.run_handler(_Req({'job': 'backup'}))
    assert resp.status == 400 and _body(resp)['message'] == '该任务正在执行'
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*boot._get_persistent().get(scheduler._JOBS_KEY, ()))
    assert scheduler._read()['runs']['backup']['detail'] == '完成'


async def test_subscription_time_change_and_cancel(ps):
    resp = await ps.subscription_handler(_Req({'gid': 'G1', 'time': '22:00'}))
    assert resp.status == 400 and _body(resp)['message'] == '该群没有订阅，请刷新后再操作'
    scheduler.subscribe('G1', '23:00', 'U1')
    resp = await ps.subscription_handler(_Req({'gid': 'G1', 'time': '25:00'}))
    assert resp.status == 400 and _body(resp)['message'] == '推送时间应为 HH:MM'
    data = _body(await ps.subscription_handler(_Req({'gid': 'G1', 'time': '22:30'})))
    assert data['subscriptions'][0]['time'] == '22:30' and data['group_names'] == {'G1': '测试群'}
    assert scheduler.subscription('G1')['by'] == 'U1'
    data = _body(await ps.subscription_handler(_Req({'gid': 'G1', 'cancel': True})))
    assert data['subscriptions'] == [] and scheduler.subscription('G1') is None
    assert [r[1] for r in ps.records] == ['修改订阅时间', '取消订阅统计']


async def test_cancelling_an_at_all_reservation(ps, monkeypatch):
    audits = []
    monkeypatch.setattr(ps.audit, 'record', lambda *a, **k: audits.append((*a, k['src'])))
    item = scheduler.add_at_all('G1', '晚上开赛', time.time() + 3600, 'API')
    data = _body(await ps.list_handler(_Req({})))
    assert [r['id'] for r in data['at_all']] == [item['id']]
    data = _body(await ps.at_all_cancel_handler(_Req({'id': item['id']})))
    assert data['success'] is True and data['at_all'] == []
    resp = await ps.at_all_cancel_handler(_Req({'id': item['id']}))
    assert resp.status == 400 and _body(resp)['message'] == '预约已发出或已取消，请刷新后再操作'
    assert audits == [('schedule', '取消 @全体预约', '群 G1，' + datetime.fromtimestamp(item['send_at']).strftime('%Y-%m-%d %H:%M:%S'), '面板')]
