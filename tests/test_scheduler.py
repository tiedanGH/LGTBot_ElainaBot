#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定时任务调度测试 —— 每日任务的触发与当天补跑、手动备份算作已备份、设置变更不立刻触发、单任务失败隔离、热重载只留一个循环。

时间敏感的判定都直接传 ``now``;执行记录用真实时间写入,所以需要「今天已过」的执行时刻一律设成 00:00。
"""

from __future__ import annotations

import asyncio
import json
import os
import types
from datetime import datetime, timedelta

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, state
from plugins.LGTBot_ElainaBot.mod.ops import backup, scheduler


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """每个用例一份空的 schedule.json,持久 dict 里的调度状态清空;默认没有任何备份。"""
    p = boot._get_persistent()
    for key in (scheduler._RUNNING_KEY, scheduler._JOBS_KEY, scheduler._TASK_KEY):
        p.pop(key, None)
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)
    monkeypatch.setattr(backup, 'latest_backup_ts', lambda: 0.0)
    yield
    task = p.pop(scheduler._TASK_KEY, None)
    if task is not None:
        task.cancel()
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)


def _at(hhmm: str, days: int = 0) -> float:
    """今天(再加 ``days`` 天)``hhmm`` 的时间戳。"""
    h, m = map(int, hhmm.split(':'))
    base = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(days=days)
    return base.timestamp()


def _write(system: dict, runs: dict | None = None) -> None:
    """改系统任务设置;动了开关或时间就带上一个很早的变更时刻(只有改过的开关 / 时间才会存下来),不影响触发判定。"""
    data = scheduler._read()
    for jid, item in system.items():
        data['system'][jid].update(item)
        if 'enabled' in item or 'time' in item:
            data['system'][jid]['updated_at'] = 1.0
    data['runs'] = runs or {}
    with scheduler._lock():
        scheduler._save_unlocked(data)


def test_parse_hhmm_normalizes_and_rejects():
    assert scheduler.parse_hhmm('6:00') == '06:00'
    assert scheduler.parse_hhmm(' 23：30 ') == '23:30'
    for bad in ('24:00', '7:5', '12:60', 'abc', '', None):
        assert scheduler.parse_hhmm(bad) is None, bad


def test_daily_job_fires_after_its_time_and_catches_up_only_the_same_day():
    """★ 到点前不触发;过了时刻且今天还没跑过就触发(重启后补跑同一判定);跑过之后到零点前不再触发,第二天到点再来。"""
    data = scheduler._read()
    due = lambda now: 'backup' in scheduler._due_jobs(data, now)
    assert not due(_at('05:59'))
    assert due(_at('06:01')) and due(_at('23:59'))            # 当天任何时刻启动都补一次
    data['runs']['backup'] = {'ts': _at('06:01'), 'ok': True, 'detail': ''}
    assert not due(_at('23:59'))
    assert not due(_at('05:00', days=1))                      # 过了零点不补前一天的
    assert due(_at('06:00', days=1))


def test_a_manual_backup_after_the_time_counts_as_done(monkeypatch):
    """★ 今天 06:00 之后手动备份过,启动时就不再补一份;只有更早的备份不算。"""
    data = scheduler._read()
    monkeypatch.setattr(backup, 'latest_backup_ts', lambda: _at('07:00'))
    assert 'backup' not in scheduler._due_jobs(data, _at('08:00'))
    monkeypatch.setattr(backup, 'latest_backup_ts', lambda: _at('05:00'))
    assert 'backup' in scheduler._due_jobs(data, _at('08:00'))


def test_enabling_a_job_after_its_time_waits_until_tomorrow(monkeypatch):
    """★ 打开开关 / 改时间时今天的时刻已过 → 不立刻执行(清理类任务立刻删文件会吓人),第二天到点再跑。"""
    monkeypatch.setattr(scheduler, 'time', types.SimpleNamespace(time=lambda: _at('10:00')))
    assert scheduler.update_system('cache_cleanup', enabled=False) is None
    assert scheduler.update_system('cache_cleanup', enabled=True) is None
    data = scheduler._read()
    assert 'cache_cleanup' not in scheduler._due_jobs(data, _at('23:59'))
    assert 'cache_cleanup' in scheduler._due_jobs(data, _at('03:00', days=1))
    assert scheduler.update_system('cache_cleanup', hhmm='12:00') is None    # 改到今天还没到的时刻:今天照常执行
    assert 'cache_cleanup' in scheduler._due_jobs(scheduler._read(), _at('12:00'))


def test_update_system_validates_and_keeps_bad_input_off_disk():
    for args, err in ((('nope',), '未知的系统任务'), (('backup',), None)):
        assert scheduler.update_system(*args) == err
    assert scheduler.update_system('backup', enabled='yes') == '开关格式错误'
    assert scheduler.update_system('backup', hhmm='25:00') == '执行时间应为 HH:MM'
    assert scheduler.update_system('backup', keep_days=3) == '该任务没有保留天数'
    assert scheduler.update_system('core_cleanup', keep_days=0).startswith('保留天数应为')
    assert scheduler.update_system('core_cleanup', keep_days=True).startswith('保留天数应为')
    assert scheduler.update_system('core_cleanup', enabled=True, hhmm='3:05', keep_days=10) is None
    item = scheduler._read()['system']['core_cleanup']
    assert (item['enabled'], item['time'], item['keep_days']) == (True, '03:05', 10)
    assert scheduler.update_system('cache_cleanup', caches=[]) == '至少勾选一类缓存'
    assert scheduler.update_system('cache_cleanup', caches=['gen', 'nope']) == '至少勾选一类缓存'
    assert scheduler.update_system('backup', caches=['gen']) == '该任务没有缓存种类'
    assert scheduler.update_system('cache_cleanup', caches=['match', 'avatar']) is None
    assert scheduler._read()['system']['cache_cleanup']['caches'] == ['avatar', 'match']


def test_defaults_and_settings_only_store_what_was_changed():
    """★ 两个清理任务默认开启、默认只清图片和赛况;存盘只留改过的值,没改过的开关 / 时间跟随默认值(旧文件里按旧默认存下的也是)。"""
    system = scheduler._read()['system']
    assert [system[j]['enabled'] for j in ('backup', 'cache_cleanup', 'core_cleanup')] == [True, True, True]
    assert system['cache_cleanup']['caches'] == ['gen', 'match']
    with open(scheduler.SCHEDULE_PATH, 'w', encoding='utf-8') as f:
        json.dump({'system': {'cache_cleanup': {'enabled': False, 'time': '04:00', 'updated_at': 0, 'keep_days': 7}}}, f)
    item = scheduler._read()['system']['cache_cleanup']
    assert (item['enabled'], item['time'], item['keep_days']) == (True, '03:00', 7)
    assert scheduler.update_system('core_cleanup', keep_days=5) is None
    assert scheduler.update_system('backup', enabled=False) is None
    with open(scheduler.SCHEDULE_PATH, encoding='utf-8') as f:
        stored = json.load(f)['system']
    assert stored['core_cleanup'] == {'keep_days': 5}
    assert stored['backup']['enabled'] is False and stored['backup']['updated_at'] > 0
    assert 'cache_cleanup' not in stored


def test_corrupt_schedule_file_is_set_aside():
    with open(scheduler.SCHEDULE_PATH, 'w', encoding='utf-8') as f:
        f.write('{not json')
    assert scheduler._read()['system']['backup']['time'] == '06:00'
    folder = os.path.dirname(scheduler.SCHEDULE_PATH)
    assert any(n.startswith('schedule.json.corrupt_') for n in os.listdir(folder))
    for n in os.listdir(folder):
        if n.startswith('schedule.json.corrupt_'):
            os.remove(os.path.join(folder, n))


async def _drain():
    tasks = list(boot._get_persistent().get(scheduler._JOBS_KEY, ()))
    if tasks:
        await asyncio.gather(*tasks)


async def test_tick_starts_each_due_job_once_and_records_the_result(monkeypatch):
    """★ 同一任务还在跑时下一轮巡检不重复触发;跑完记下结果,当天不再触发。"""
    gate, calls = asyncio.Event(), []

    async def fake_execute(jid):
        calls.append(jid)
        await gate.wait()
        return True, f'{jid} 完成'

    monkeypatch.setattr(scheduler, '_execute', fake_execute)
    _write({'backup': {'time': '00:00'}, 'cache_cleanup': {'enabled': True, 'time': '00:00'}, 'core_cleanup': {'enabled': False}})
    import time as _time
    now = _time.time()
    assert sorted(scheduler._tick(now)) == ['backup', 'cache_cleanup']
    await asyncio.sleep(0)
    assert scheduler._tick(now) == []                         # 还在跑
    gate.set()
    await _drain()
    runs = scheduler._read()['runs']
    assert runs['backup']['ok'] is True and runs['cache_cleanup']['detail'] == 'cache_cleanup 完成'
    assert scheduler._tick(now) == [] and sorted(calls) == ['backup', 'cache_cleanup']


async def test_one_failing_job_does_not_stop_the_others(monkeypatch):
    async def fake_execute(jid):
        if jid == 'backup':
            raise RuntimeError('磁盘坏了')
        return True, '清理完成'

    monkeypatch.setattr(scheduler, '_execute', fake_execute)
    _write({'backup': {'time': '00:00'}, 'cache_cleanup': {'enabled': True, 'time': '00:00'}, 'core_cleanup': {'enabled': False}})
    import time as _time
    scheduler._tick(_time.time())
    await _drain()
    runs = scheduler._read()['runs']
    assert runs['backup']['ok'] is False and '磁盘坏了' in runs['backup']['detail']
    assert runs['cache_cleanup']['ok'] is True
    assert scheduler._running() == set()


async def test_start_keeps_a_single_loop_across_reloads(monkeypatch):
    """★ 热重载时新模块再调 start:旧循环被取消,持久 dict 里只剩新的那一个;stop 停掉它。"""
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    scheduler.start(delay=3600)
    first = boot._get_persistent()[scheduler._TASK_KEY]
    scheduler.start(delay=3600)
    second = boot._get_persistent()[scheduler._TASK_KEY]
    await asyncio.sleep(0)
    assert first.cancelled() and not second.done()
    scheduler.stop()
    await asyncio.sleep(0)
    assert second.cancelled() and scheduler._TASK_KEY not in boot._get_persistent()


async def test_run_now_starts_a_system_job_unless_it_is_running(monkeypatch):
    gate = asyncio.Event()

    async def fake_execute(jid):
        await gate.wait()
        return True, '手动执行'

    monkeypatch.setattr(scheduler, '_execute', fake_execute)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    assert scheduler.run_now('nope') == '未知的系统任务'
    assert scheduler.run_now('core_cleanup') is None          # 关着的任务也能手动跑
    assert scheduler.run_now('core_cleanup') == '该任务正在执行'
    await asyncio.sleep(0)
    gate.set()
    await _drain()
    assert scheduler._read()['runs']['core_cleanup']['detail'] == '手动执行'


async def test_cleanup_jobs_use_the_kept_days_and_audit(monkeypatch):
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import crash, dashboard
    seen, records = [], []
    monkeypatch.setattr(dashboard, 'cleanup_caches', lambda days, names: seen.append(('cache', days, names)) or (True, '', 3, 2 * 1048576))
    monkeypatch.setattr(crash, 'cleanup_cores', lambda days: seen.append(('core', days)) or (False, '1 个删除失败', 0, 0))
    monkeypatch.setattr(scheduler.audit, 'record', lambda *a, **k: records.append((a, k)))
    _write({'cache_cleanup': {'keep_days': 5, 'caches': ['avatar', 'match']}})
    assert await scheduler._execute('cache_cleanup') == (True, '头像、赛况缓存保留近 5 天，删除 3 项，释放 2.00 MB')
    ok, detail = await scheduler._execute('core_cleanup')
    assert ok is False and detail == 'core 文件保留近 3 天，删除 0 项，释放 0.00 MB；1 个删除失败'
    assert seen == [('cache', 5, ['avatar', 'match']), ('core', 3)]
    assert [(a[0], a[1], k['src']) for a, k in records] == [('cache', '定时清理缓存', '自动'), ('cache', '定时清理游戏 core', '自动')]


def test_next_run_shown_on_the_panel():
    """下次执行:时刻没到就是今天的时刻,已过但还没跑就是现在(下一轮巡检),跑过了是明天。"""
    assert scheduler._next_daily('06:00', 0.0, _at('05:00')) == _at('06:00')
    assert scheduler._next_daily('06:00', 0.0, _at('07:00')) == _at('07:00')
    assert scheduler._next_daily('06:00', _at('06:01'), _at('07:00')) == _at('06:00', days=1)


def test_schedule_file_is_backed_up():
    with open(scheduler.SCHEDULE_PATH, 'w', encoding='utf-8') as f:
        json.dump({}, f)
    assert 'data/schedule.json' in [arc for arc, _p, _k in backup._collect_sources()]
