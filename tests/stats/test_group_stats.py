#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本群数据统计与订阅推送 —— 只算本群对局的统计口径、「数据统计群」指令、订阅 / 退订指令的权限与时间、订阅的触发、推送通道与审计(同一推送时刻的群合记一条)。

统计查询在 conftest 假 boot 的 tmp ``DB_PATH`` 上建引擎同款 schema(复用 test_metrics 的建库 helper)。
"""

from __future__ import annotations

import os
import shutil
import types
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, callbacks, dispatcher, helpers
from plugins.LGTBot_ElainaBot.mod.messaging import buttons
from plugins.LGTBot_ElainaBot.mod.ops import audit, scheduler
from plugins.LGTBot_ElainaBot.mod.stats import group_report, metrics, stats_image
from plugins.LGTBot_ElainaBot.tests.stats.test_metrics import _make_db

GID = 'G_STATS'


@pytest.fixture(autouse=True)
def _clean():
    def _wipe():
        shutil.rmtree(metrics.METRICS_DIR, ignore_errors=True)
        shutil.rmtree(audit.AUDIT_DIR, ignore_errors=True)
        scheduler._push_audits.clear()
        for path in (boot.DB_PATH, scheduler.SCHEDULE_PATH):
            if os.path.exists(path):
                os.remove(path)
    _wipe()
    os.makedirs(os.path.dirname(boot.DB_PATH), exist_ok=True)
    yield
    _wipe()


# ──────── 统计口径 ────────────────────────────────────────────────────────

def test_group_stats_count_only_this_group():
    """★ 只算本群:今日 / 昨日同时段 / 近 10 日 / 趋势 / 双榜都按 group_id 过滤,今日合并本群的不计分对局。"""
    now = datetime.now()
    yday_same = now - timedelta(days=1)
    yday_start = yday_same.replace(hour=0, minute=0, second=0, microsecond=0)
    if (yday_same - yday_start).total_seconds() < 2:
        pytest.skip('恰在午夜,同时段窗口为空')
    inside = (yday_start + (yday_same - yday_start) / 2).strftime('%Y-%m-%d %H:%M:%S')
    _make_db([
        ('五子棋', 0, GID, ['U1', 'U2']),
        ('五子棋', 0, GID, ['U1', 'U3']),
        ('大富翁', 0, 'G_OTHER', ['U1', 'U4']),       # 别的群
        ('大富翁', 0, None, ['U5']),                  # 私聊局
        ('五子棋', inside, GID, ['U6']),              # 昨日同时段
        ('五子棋', 5, GID, ['U1']),                   # 趋势窗口内
        ('五子棋', 15, GID, ['U7']),                  # 上一个 10 日
    ])
    metrics.record_unranked_match('狼人杀', ['U9'], gid=GID)
    metrics.record_unranked_match('狼人杀', ['U8'], gid='G_OTHER')
    g = metrics.query_group_stats(GID)
    assert g['available'] is True and g['errors'] == []
    assert (g['today_matches'], g['today_players'], g['attendances']) == (3, 4, 5)
    assert (g['yesterday_matches_same_span'], g['yesterday_players_same_span'], g['yesterday_attendances_same_span']) == (1, 1, 1)
    assert g['prev10_matches'] == 1
    assert len(g['trend_10d']) == 10 and (g['trend_10d'][0]['count'], g['trend_10d'][0]['players']) == (2, 3)
    assert g['trend_10d'][5]['count'] == 1
    assert [(t['game_name'], t['count'], t['unranked']) for t in g['top_games_today']] == [('五子棋', 2, False), ('狼人杀', 1, True)]
    assert g['top_players_today'][0]['count'] == 2


def test_group_stats_without_engine_db_is_unavailable():
    g = metrics.query_group_stats(GID)
    assert g['available'] is False and g['errors']


def test_group_mode_image_renders():
    pytest.importorskip('PIL')
    if not stats_image._find_font():
        pytest.skip('无中文字体')
    _make_db([('五子棋', 0, GID, ['U1', 'U2'])])
    g = dict(metrics.query_group_stats(GID), group_mode=True)
    png = stats_image.render_stats_image(g, '截至 23:00', 12)
    assert png and png[:8] == b'\x89PNG\r\n\x1a\n'


async def test_report_falls_back_to_text_without_image_hosting(monkeypatch):
    monkeypatch.setattr(group_report.uploader, 'SELECTED_BACKEND', '')
    _make_db([('五子棋', 0, GID, ['U1', 'U2'])])
    md = await group_report.markdown(GID)
    assert md.startswith('📈 LGT-Bot 本群数据统计') and '今日对局: 1 局' in md and '今日对局人次: 2 人次' in md


# ──────── 订阅推送的通道 ──────────────────────────────────────────────────

def _sender(ok=True):
    s = MagicMock()
    s.send_to_group = AsyncMock(return_value=(ok, {} if ok else {'code': 40054005}, {}))
    return s


@pytest.mark.parametrize('kwargs, active', [({}, True), ({'msg_id': 'M1'}, False)])
async def test_push_sends_report_under_the_header(monkeypatch, kwargs, active):
    """★ 标题在正文上方、隔一空行;主动消息成功才计入当日主动消息额度;被动回复带上引用。"""
    sender, pushes = _sender(), []
    monkeypatch.setattr(group_report, 'markdown', AsyncMock(return_value='MD'))
    monkeypatch.setattr(callbacks, 'push_route', lambda gid: (sender, kwargs))
    monkeypatch.setattr(metrics, 'record_active_push', lambda tid, is_uid: pushes.append(tid))
    ok, detail = await group_report.push(GID)
    assert ok is True and detail == ('已推送（主动消息）' if active else '已推送（被动回复）')
    sender.send_to_group.assert_awaited_once_with(GID, f'{group_report.PUSH_HEADER}\n\nMD', **kwargs)
    assert pushes == ([GID] if active else [])


async def test_push_reports_rejection_and_unavailable_stats(monkeypatch):
    monkeypatch.setattr(group_report, 'markdown', AsyncMock(return_value='MD'))
    monkeypatch.setattr(callbacks, 'push_route', lambda gid: (_sender(ok=False), {}))
    ok, detail = await group_report.push(GID)
    assert ok is False and '40054005' in detail and '主动权限' in detail
    monkeypatch.setattr(group_report, 'markdown', AsyncMock(return_value=None))
    assert await group_report.push(GID) == (False, '数据统计暂不可用')


@pytest.mark.parametrize('push, expected', [
    (AsyncMock(return_value=(True, '已推送（主动消息）')), (True, '已推送（主动消息）')),
    (AsyncMock(return_value=(False, 'API 拒绝了这条消息，错误码 40054005')), (False, 'API 拒绝了这条消息，错误码 40054005')),
    (AsyncMock(side_effect=RuntimeError('boom')), (False, '执行异常：boom')),
])
async def test_subscription_push_is_audited_as_automatic(monkeypatch, push, expected):
    """★ 订阅推送成败都记一条「自动」审计,失败带原因(推送抛异常也记)。"""
    records = []
    monkeypatch.setattr(scheduler.audit, 'record', lambda *a, **k: records.append((a, k)))
    monkeypatch.setattr(group_report, 'push', push)
    scheduler.subscribe(GID, '23:00')
    assert await scheduler._execute(f'sub:{GID}') == expected
    assert records == [(('schedule', '推送统计订阅', f'群 {GID}，{expected[1]}'), {'ok': expected[0], 'result': '', 'src': '自动'})]


async def test_pushes_at_the_same_time_share_one_audit(monkeypatch):
    """★ 同一天同一推送时刻的群合记一条审计,每推完一个改写一次:结果相同的群写在一起,失败的排前面,有成有败记部分成功;别的推送时刻、第二天的同一时刻各记一条。"""
    results = {'G1': (True, '已推送（主动消息）'), 'G2': (False, 'API 拒绝了这条消息，错误码 40054005'), 'G3': (True, '已推送（主动消息）'), 'G4': (True, '已推送（被动回复）')}
    monkeypatch.setattr(group_report, 'push', AsyncMock(side_effect=lambda gid: results[gid]))
    for gid in results:
        scheduler.subscribe(gid, '23:01' if gid == 'G4' else '23:00')
    await scheduler._execute('sub:G1')
    assert [(e['detail'], e['ok']) for e in audit.get_entries()] == [('群 G1，已推送（主动消息）', True)]
    for gid in ('G2', 'G3', 'G4'):
        await scheduler._execute(f'sub:{gid}')
    entries = audit.get_entries()
    assert [(e['cat'], e['action'], e['src']) for e in entries] == [('schedule', '推送统计订阅', '自动')] * 2
    assert [(e['detail'], e['ok']) for e in entries] == [('群 G4，已推送（被动回复）', True), ('群 G2，API 拒绝了这条消息，错误码 40054005；群 G1、G3，已推送（主动消息）', False)]
    assert [e.get('result') for e in entries] == [None, audit.PARTIAL]
    monkeypatch.setattr(scheduler, 'time', types.SimpleNamespace(time=lambda: _at('23:00', days=1)))
    await scheduler._execute('sub:G1')
    assert [(e['detail'], e['ok']) for e in audit.get_entries()] == [('群 G1，已推送（主动消息）', True)] + [(e['detail'], e['ok']) for e in entries]


# ──────── 订阅的触发 ──────────────────────────────────────────────────────

def _at(hhmm: str, days: int = 0) -> float:
    h, m = map(int, hhmm.split(':'))
    return (datetime.now().replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(days=days)).timestamp()


def test_subscription_counts_from_the_moment_it_is_made(monkeypatch):
    """★ 推送时刻还没到就订阅:当天照推;推送时刻过了才订阅:第二天才推,不立刻补一条。"""
    monkeypatch.setattr(scheduler, 'time', types.SimpleNamespace(time=lambda: _at('10:00')))
    assert scheduler.subscribe('G_EARLY', '23:00') is True
    monkeypatch.setattr(scheduler, 'time', types.SimpleNamespace(time=lambda: _at('23:30')))
    assert scheduler.subscribe('G_LATE', '23:00') is True
    assert scheduler.subscribe('G_LATE', '23:00') is False           # 已订阅:只改时间
    data = scheduler._read()
    due = scheduler._due_jobs(data, _at('23:45'))
    assert 'sub:G_EARLY' in due and 'sub:G_LATE' not in due
    assert 'sub:G_LATE' in scheduler._due_jobs(data, _at('23:00', days=1))


async def test_subscription_push_runs_through_the_group_report(monkeypatch):
    seen = []

    async def fake_push(gid):
        seen.append(gid)
        return True, '已推送（主动消息）'

    monkeypatch.setattr(group_report, 'push', fake_push)
    scheduler.subscribe(GID, '23:00')
    jid = f'sub:{GID}'
    scheduler._running().add(jid)
    await scheduler._run(jid)
    assert seen == [GID] and scheduler._read()['runs'][jid]['ok'] is True
    assert scheduler.unsubscribe(GID) is True and scheduler.unsubscribe(GID) is False
    scheduler._running().add(jid)
    await scheduler._run(jid)                                         # 推送前刚退订:不推,也不留记录
    assert seen == [GID] and jid not in scheduler._read()['runs']


# ──────── 指令 ────────────────────────────────────────────────────────────

def _event(*, is_group=True, role='member', uid='U_ADMIN', gid=GID):
    ev = MagicMock()
    ev.is_group, ev.group_id, ev.channel_id, ev.user_id = is_group, gid if is_group else '', '', uid
    ev.member_role, ev.is_interaction, ev.appid = role, False, ''
    ev.reply = AsyncMock()
    return ev


def _match(arg=None):
    m = MagicMock()
    m.group = lambda i: arg
    return m


def _reply(ev) -> str:
    return ev.reply.await_args.args[0]


def test_stats_arg_group_is_its_own_view():
    assert dispatcher._parse_stats_arg('群', datetime.now().date()) == ('group', None, '')


async def test_group_stats_command_replies_with_the_report(monkeypatch):
    monkeypatch.setattr(group_report, 'markdown', AsyncMock(return_value='MD'))
    ev = _event()
    await dispatcher.lgtbot_data_stats(ev, _match('群'))
    assert _reply(ev).endswith('\nMD')
    group_report.markdown.assert_awaited_once_with(GID)
    dm = _event(is_group=False)
    await dispatcher.lgtbot_data_stats(dm, _match('群'))
    assert _reply(dm) == '❌ 请在群聊中使用此指令'


def test_subscription_command_patterns():
    """菜单按钮回填「订阅统计23:00」(不带空格);「取消订阅」也认「取消订阅统计」,两条不会互相吞。"""
    import re
    sub, unsub = re.compile(dispatcher._P_SUBSCRIBE), re.compile(dispatcher._P_UNSUBSCRIBE)
    assert sub.match('订阅统计23:00').group(1) == '23:00' and sub.match('/订阅统计').group(1) is None
    assert unsub.match('取消订阅') and unsub.match('/取消订阅统计')
    assert not sub.match('取消订阅统计') and not unsub.match('取消订阅头衔')


@pytest.mark.parametrize('role, uid, allowed', [('owner', 'U1', True), ('admin', 'U1', True), ('member', 'U1', False), ('member', 'U_SUPER', False)])
async def test_only_group_owner_and_admins_can_subscribe(monkeypatch, role, uid, allowed):
    """插件超级管理员不是群管也不能订阅。"""
    from plugins.LGTBot_ElainaBot.mod import config
    monkeypatch.setattr(config, 'ADMIN_UIDS', ['U_SUPER'])
    monkeypatch.setattr(helpers, 'can_push_group', lambda gid: True)
    ev = _event(role=role, uid=uid)
    await dispatcher.lgtbot_subscribe_stats(ev, _match())
    assert (scheduler.subscription(GID) is not None) is allowed
    assert _reply(ev).split('\n')[1].startswith('✅' if allowed else '⚠️ 仅群主 / 群管理员')


async def test_subscribe_defaults_to_23_and_changes_time(monkeypatch):
    """★ 不带时间默认 23:00;再发一次带时间是改时间;时间写错只给正确用法,不回显原文。"""
    monkeypatch.setattr(helpers, 'can_push_group', lambda gid: True)
    ev = _event(role='admin')
    await dispatcher.lgtbot_subscribe_stats(ev, _match())
    assert scheduler.subscription(GID)['time'] == '23:00' and '每天 23:00 推送' in _reply(ev)
    await dispatcher.lgtbot_subscribe_stats(ev, _match('7：05'))
    assert scheduler.subscription(GID)['time'] == '07:05' and '改为每天 07:05' in _reply(ev)
    await dispatcher.lgtbot_subscribe_stats(ev, _match('明晚'))
    assert _reply(ev).endswith('❌ 时间格式应为 HH:MM，例如：订阅统计 23:00') and '明晚' not in _reply(ev)
    assert scheduler.subscription(GID)['time'] == '07:05'


async def test_groups_without_push_permission_cannot_subscribe(monkeypatch):
    """★ 没开主动推送权限的群不能订阅,回复附「免刷新授权」按钮;已订阅的照样能退订。"""
    monkeypatch.setattr(helpers, 'can_push_group', lambda gid: False)
    ev = _event(role='owner')
    await dispatcher.lgtbot_subscribe_stats(ev, _match())
    assert _reply(ev).endswith('⚠️ 本群未开启主动消息权限，暂时无法订阅统计') and scheduler.subscription(GID) is None
    assert ev.reply.await_args.kwargs['buttons'] == buttons.build_full_volume_apply_button()
    scheduler.subscribe(GID, '23:00')
    await dispatcher.lgtbot_unsubscribe_stats(ev, _match())
    assert scheduler.subscription(GID) is None


async def test_unsubscribe_and_private_chat():
    ev = _event(role='admin')
    await dispatcher.lgtbot_unsubscribe_stats(ev, _match())
    assert _reply(ev).endswith('本群尚未订阅数据统计')
    scheduler.subscribe(GID, '23:00')
    await dispatcher.lgtbot_unsubscribe_stats(ev, _match())
    assert _reply(ev).endswith('✅ 已取消订阅本群数据统计') and scheduler.subscription(GID) is None
    dm = _event(is_group=False, role='admin')
    await dispatcher.lgtbot_subscribe_stats(dm, _match())
    assert _reply(dm) == '❌ 请在群聊中使用此指令'
