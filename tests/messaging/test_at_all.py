#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""@全体成员:发送前校验(当日次数 / 主动消息额度 / 管理员身份 / 主动推送权限)、发送与记账、定时预约的查询与取消、消息按钮、API 的错误码。

sender 全部替身:bot_state 返回给定的群状态,send_to_group 只记下发出去的内容与其他参数。
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import time
from datetime import datetime

import pytest

from plugins.LGTBot_ElainaBot.mod import callbacks, helpers
from plugins.LGTBot_ElainaBot.mod.messaging import at_all
from plugins.LGTBot_ElainaBot.mod.ops import scheduler
from plugins.LGTBot_ElainaBot.mod.stats import metrics

GID = 'A7C1E5B9D3F2A6C0E4B8D2F6A1C5E9B3'
OTHER_GID = 'F0E1D2C3B4A5F6E7D8C9B0A1F2E3D4C5'


class _Sender:
    """假 sender:``role`` / ``push`` 是 bot_state 里机器人的群身份与主动推送权限。"""

    def __init__(self, role='admin', push=True):
        self.state = {'member_role': role, 'allow_proactive_msg': push}
        self.send_ret = (True, {'id': 'M1'}, {})
        self.sent = []
        self.extra = []
        self.state_calls = 0

    async def get_group_bot_state(self, gid, return_error=False):
        self.state_calls += 1
        return (self.state, None) if self.state is not None else (None, {'code': 11264})

    async def send_to_group(self, gid, content, **kw):
        self.sent.append((gid, content))
        self.extra.append(kw)
        return self.send_ret


@pytest.fixture(autouse=True)
def _clean_metrics():
    shutil.rmtree(metrics.METRICS_DIR, ignore_errors=True)
    at_all._inflight.clear()
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)
    yield
    shutil.rmtree(metrics.METRICS_DIR, ignore_errors=True)
    if os.path.exists(scheduler.SCHEDULE_PATH):
        os.remove(scheduler.SCHEDULE_PATH)


@pytest.fixture
def sender(monkeypatch):
    s = _Sender()
    monkeypatch.setattr(helpers, 'get_sender', lambda appid='': s)
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    return s


async def _refused(gid=GID, content='明晚八点开赛') -> at_all.AtAllError:
    with pytest.raises(at_all.AtAllError) as ei:
        await at_all.send(gid, content)
    return ei.value


# ─────────────────────────────────────────────────────────────────────────
# 发送与记账
# ─────────────────────────────────────────────────────────────────────────

async def test_sends_one_at_everyone_before_the_content(sender):
    """★ 发出去的是一个 @全体成员 标签 + 换行 + 正文;记一次 @全体(累计 / 上次时间 / 该群今日)和一条主动消息。"""
    before = int(time.time())
    res = await at_all.send(GID, '明晚八点开赛')
    assert sender.sent == [(GID, '<qqbot-at-everyone />\n明晚八点开赛')]
    assert res == {'used_today': 1, 'daily_limit': 1}
    snap = metrics.snapshot()
    assert snap['at_all_total'] == 1 and snap['last_at_all_ts'] >= before
    assert metrics.at_all_used(GID) == 1
    assert metrics.active_push_used(GID, False) == 1


async def test_content_cannot_add_mentions_of_its_own(sender):
    """★ 正文里现成的 @ 标签一律拆掉:每次请求只 @ 一次全体,当日次数才对得上。"""
    await at_all.send(GID, '<qqbot-at-everyone /> 再来一次 <QQBOT-AT-USER id="X" />')
    sent = sender.sent[0][1]
    assert sent.count('<qqbot-at-everyone />') == 1 and sent.startswith('<qqbot-at-everyone />\n')
    assert '<qqbot-at-user' not in sent.lower()
    assert '＜qqbot-at-everyone />' in sent              # 文字原样留着,只是不再是标签


async def test_second_send_on_the_same_day_is_refused(sender):
    """★ 官方每群每天 1 次:第二次在本地就拒绝,不再打 bot_state,也不发。"""
    await at_all.send(GID, '第一条')
    err = await _refused(content='第二条')
    assert (err.status, err.code) == (429, 'at_all_limit')
    assert len(sender.sent) == 1 and sender.state_calls == 1
    assert metrics.snapshot()['at_all_total'] == 1


async def test_daily_count_resets_the_next_day(sender):
    metrics.record_at_all(GID, ts=time.time() - 86400)        # 昨天用过
    assert metrics.at_all_used(GID) == 0
    await at_all.send(GID, '今天的')
    assert metrics.at_all_used(GID) == 1
    assert metrics.snapshot()['at_all_total'] == 2


async def test_each_group_has_its_own_daily_count(sender):
    await at_all.send(GID, 'A 群')
    await at_all.send(OTHER_GID, 'B 群')
    assert [g for g, _c in sender.sent] == [GID, OTHER_GID]


# ─────────────────────────────────────────────────────────────────────────
# 发送前校验
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('role', ['member', ''])
async def test_non_admin_is_refused(sender, role):
    """★ 机器人不是群管理员:拒绝,不发也不记账。"""
    sender.state['member_role'] = role
    err = await _refused()
    assert (err.status, err.code) == (403, 'not_admin')
    assert sender.sent == [] and metrics.at_all_used(GID) == 0


async def test_group_owner_counts_as_admin(sender):
    sender.state['member_role'] = 'owner'
    await at_all.send(GID, 'x')
    assert len(sender.sent) == 1


async def test_group_without_push_permission_is_refused(sender):
    """不挂在任何对话上,只能走主动消息:群没开主动推送就发不出去。"""
    sender.state['allow_proactive_msg'] = False
    err = await _refused()
    assert (err.status, err.code) == (403, 'no_push_permission')
    assert sender.sent == []


async def test_active_push_limit_is_checked_before_bot_state(sender, monkeypatch):
    """★ 该群今日主动消息已到上限:拒绝,而且不再为此打一次 bot_state;上限设 0 表示不限。"""
    monkeypatch.setattr(metrics, 'active_push_used', lambda tid, is_uid: 1000)
    err = await _refused()
    assert (err.status, err.code) == (429, 'push_limit')
    assert sender.state_calls == 0 and sender.sent == []

    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 0)
    await at_all.send(GID, 'x')
    assert len(sender.sent) == 1


async def test_bot_state_failure_is_refused(sender, monkeypatch):
    """查不到机器人在群里的身份就不发(按非管理员处理太武断,单独报错)。"""
    sender.state = None
    err = await _refused()
    assert (err.status, err.code) == (502, 'bot_state_failed')

    async def boom(gid, return_error=False):
        raise RuntimeError('timeout')
    monkeypatch.setattr(sender, 'get_group_bot_state', boom)
    err = await _refused()
    assert (err.status, err.code) == (502, 'bot_state_failed')
    assert sender.sent == []


async def test_no_bot_is_refused(monkeypatch):
    monkeypatch.setattr(helpers, 'get_sender', lambda appid='': None)
    err = await _refused()
    assert (err.status, err.code) == (503, 'bot_unavailable')


@pytest.mark.parametrize('fail', ['rejected', 'raised'])
async def test_failed_send_does_not_use_up_the_day(sender, monkeypatch, fail):
    """★ QQ 拒绝 / 发送抛异常:报 send_failed,不记账 —— 这一次不占当日次数,修好原因还能再发。"""
    if fail == 'rejected':
        sender.send_ret = (False, {'code': 40054010, 'message': 'x'}, {})
    else:
        async def boom(gid, content, **kw):
            raise RuntimeError('network')
        monkeypatch.setattr(sender, 'send_to_group', boom)
    err = await _refused()
    assert (err.status, err.code) == (502, 'send_failed')
    if fail == 'rejected':
        assert '40054010' in err.message
    assert metrics.at_all_used(GID) == 0 and metrics.snapshot()['at_all_total'] == 0
    assert metrics.active_push_used(GID, False) == 0


async def test_concurrent_requests_for_one_group(sender, monkeypatch):
    """★ 同一个群的第二个请求在第一个还没记账时进来:直接回 busy,不会两条都发出去;别的群不受影响。"""
    gate = asyncio.Event()
    real_send = sender.send_to_group

    async def slow_send(gid, content, **kw):
        if gid == GID:
            # 限时等:并发没拦住时第二个请求也会停在这里,超时让它报 send_failed,而不是把整个测试挂死
            await asyncio.wait_for(gate.wait(), timeout=2.0)
        return await real_send(gid, content, **kw)
    monkeypatch.setattr(sender, 'send_to_group', slow_send)

    first = asyncio.get_running_loop().create_task(at_all.send(GID, '第一条'))
    await asyncio.sleep(0.01)
    err = await _refused(content='第二条')
    assert (err.status, err.code) == (409, 'busy')
    await at_all.send(OTHER_GID, '别的群')                    # 别的群照常
    gate.set()
    await asyncio.wait_for(first, timeout=2.0)
    assert [c for g, c in sender.sent if g == GID] == ['<qqbot-at-everyone />\n第一条']
    assert GID not in at_all._inflight


def test_untrusted_text_cannot_carry_an_at_everyone():
    """★ 引擎回显的玩家输入、昵称里现成的 @全体 标签会被拆掉,只有 API 能真的 @全体。"""
    assert helpers.neutralize_qq_tags('<qqbot-at-everyone />') == '＜qqbot-at-everyone />'
    assert helpers.neutralize_qq_tags('< QQBOT-at-everyone/>') == '＜ QQBOT-at-everyone/>'
    assert '<qqbot' not in helpers.sanitize_md_name('<qqbot-at-everyone />')
    assert helpers.outbound_text('<qqbot-at-everyone />', True) == '＜qqbot-at-everyone />'


# ─────────────────────────────────────────────────────────────────────────
# API
# ─────────────────────────────────────────────────────────────────────────

def _api():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.api import at_all as at_all_api, build as build_api
    return at_all_api, build_api


class _Req:
    def __init__(self, token=None, body=None, raw_invalid=False, query=None):
        self.headers = {} if token is None else {'Authorization': f'Bearer {token}'}
        self.query = query or {}
        self._body, self._raw_invalid = body, raw_invalid
        self.can_read_body = body is not None or raw_invalid

    async def json(self):
        if self._raw_invalid:
            raise ValueError('bad json')
        return self._body


@pytest.fixture
def token(monkeypatch, tmp_path):
    _at_all_api, build_api = _api()
    monkeypatch.setattr(build_api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    return build_api.get_or_create_api_token()


def _body(resp) -> dict:
    return json.loads(resp.text)


@pytest.mark.parametrize('handler', ['at_all_handler', 'list_handler', 'cancel_handler'])
async def test_api_requires_the_build_api_token(token, handler):
    at_all_api, _b = _api()
    for wrong in (None, 'wrong'):
        resp = await getattr(at_all_api, handler)(_Req(token=wrong, body={'group_openid': GID, 'content': 'x', 'task_id': 'x'}))
        assert resp.status == 401 and _body(resp)['code'] == 'unauthorized'


@pytest.mark.parametrize('body', [
    None,                                          # 非法 JSON(见 raw_invalid)
    {'content': 'x'},
    {'group_openid': GID},
    {'group_openid': '  ', 'content': 'x'},
    {'group_openid': GID, 'content': '   '},
    {'group_openid': 123, 'content': 'x'},
    {'group_openid': GID[:31], 'content': 'x'},
    {'group_openid': GID[:30] + '_x', 'content': 'x'},
])
async def test_api_rejects_bad_requests(token, sender, body):
    at_all_api, _b = _api()
    req = _Req(token=token, raw_invalid=True) if body is None else _Req(token=token, body=body)
    resp = await at_all_api.at_all_handler(req)
    data = _body(resp)
    assert resp.status == 400 and data['code'] == 'bad_request' and data['success'] is False
    assert sender.sent == []


async def test_api_sends_and_reports_today_usage(token, sender):
    """★ 不带 send_at:立即发送,200 + 当日用量。"""
    at_all_api, _b = _api()
    resp = await at_all_api.at_all_handler(_Req(token=token, body={
        'group_openid': f' {GID} ', 'content': ' 明晚八点开赛 '}))
    assert resp.status == 200
    data = _body(resp)
    assert data['success'] is True and data['group_openid'] == GID
    assert (data['used_today'], data['daily_limit']) == (1, 1)
    assert sender.sent == [(GID, '<qqbot-at-everyone />\n明晚八点开赛')] and sender.extra == [{}]


@pytest.mark.parametrize('setup, status, code', [
    (lambda s: s.state.update(member_role='member'), 403, 'not_admin'),
    (lambda s: s.state.update(allow_proactive_msg=False), 403, 'no_push_permission'),
    (lambda s: metrics.record_at_all(GID), 429, 'at_all_limit'),
])
async def test_api_maps_refusals_to_status_and_code(token, sender, setup, status, code):
    """校验没过:HTTP 状态码 + 错误码 + 说明,统一 ``{success: false, error, code}``。"""
    at_all_api, _b = _api()
    setup(sender)
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x'}))
    data = _body(resp)
    assert resp.status == status and data['code'] == code
    assert data['success'] is False and data['error']


def test_copied_token_lists_the_at_all_endpoints(token):
    """「复制 API Token」的端点说明里有 @全体成员 的三个接口,且就是实际注册的路径。"""
    import html
    _a, build_api = _api()
    from plugins.LGTBot_ElainaBot.mod.webui import main as wm
    frag = build_api.render_api_token()
    payload = json.loads(html.unescape(frag[len('<pre id="result">'):-len('</pre>')]))
    ep = payload['endpoints']
    assert ep['at_all'] == wm._AT_ALL_API_ROUTE == '/api/ext/lgtbot/at-all'
    assert (ep['at_all_list'], ep['at_all_cancel']) == (wm._AT_ALL_LIST_API_ROUTE, wm._AT_ALL_CANCEL_API_ROUTE)


# ─────────────────────────────────────────────────────────────────────────
# 定时预约
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def one_day(monkeypatch):
    """所有时间都算同一天:预约时刻与「今天」不会因为测试恰好跑在午夜前后而落到两天。"""
    monkeypatch.setattr(scheduler, 'day_of', lambda ts: '2026-11-29')


async def test_reservation_takes_the_day_even_before_its_time(sender, one_day):
    """★ 当天有预约:之后的立即发送(哪怕在预约时刻之前)和第二条预约都按次数用完拒绝,说明里带上预约时刻。"""
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    assert scheduler.at_all_reserved(GID, '2026-11-29') == [item]
    err = await _refused()
    assert (err.status, err.code) == (429, 'at_all_limit') and '预约' in err.message
    assert datetime.fromtimestamp(item['send_at']).strftime('%H:%M:%S') in err.message      # 预约可以指定到秒,提示里的时刻也写到秒
    with pytest.raises(at_all.AtAllError) as ei:
        await at_all.reserve(GID, '再来一条', time.time() + 7200)
    assert ei.value.code == 'at_all_limit'
    assert sender.sent == []


async def test_reservation_audit_writes_the_send_time_to_the_second(sender, monkeypatch):
    """预约记一条审计,发送时间写到秒:API 可以把预约指定到秒。"""
    audits = []
    monkeypatch.setattr(at_all.audit, 'record', lambda *a, **k: audits.append(a))
    send_at = int(time.time()) + 3600
    await at_all.reserve(GID, '晚上开赛', send_at)
    assert audits == [('schedule', '预约 @全体成员', f'群 {GID}，' + datetime.fromtimestamp(send_at).strftime('%Y-%m-%d %H:%M:%S'))]


async def test_reservation_on_another_day_leaves_today_alone(sender):
    await at_all.reserve(GID, '后天开赛', time.time() + 2 * 86400)
    assert (await at_all.send(GID, '今天的通知'))['used_today'] == 1


async def test_executing_a_reservation_does_not_count_itself(sender, one_day):
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    assert (await at_all.send(GID, '晚上开赛', reservation_id=item['id']))['used_today'] == 1


async def test_reservation_checks_bot_state_up_front(sender, one_day):
    """身份或权限现在就不满足的预约到点也发不出去,当场拒绝,不留预约。"""
    sender.state['member_role'] = 'member'
    with pytest.raises(at_all.AtAllError) as ei:
        await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    assert ei.value.code == 'not_admin'
    assert scheduler.at_all_reserved(GID, '2026-11-29') == []


async def _run_reservation(item) -> None:
    jid = f'at:{item["id"]}'
    scheduler._running().add(jid)
    await scheduler._run(jid)


async def test_due_reservation_is_sent_and_kept_in_history(sender, one_day):
    """★ 到点发出,记次数,移出队列并留一条成功的历史。"""
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    assert f'at:{item["id"]}' in scheduler._due_jobs(scheduler._read(), item['send_at'])
    await _run_reservation(item)
    assert sender.sent == [(GID, '<qqbot-at-everyone />\n晚上开赛')]
    data = scheduler._read()
    assert data['at_all'] == [] and data['history'][0]['ok'] is True and data['history'][0]['id'] == item['id']
    assert metrics.at_all_used(GID) == 1


async def test_reservation_missed_while_offline_is_not_sent(sender, one_day, monkeypatch):
    """★ 机器人不在线错过发送时刻太久:不补发(时间不对的 @全体 比不发更糟),记失败,当天次数随之释放。"""
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 60)
    monkeypatch.setattr(scheduler, 'time', type('T', (), {'time': staticmethod(lambda: item['send_at'] + scheduler.AT_ALL_GRACE_S + 60)}))
    await _run_reservation(item)
    monkeypatch.setattr(scheduler, 'time', time)
    hist = scheduler._read()['history'][0]
    assert hist['ok'] is False and '错过' in hist['detail']
    assert sender.sent == []
    assert (await at_all.send(GID, '改成现在发'))['used_today'] == 1


async def test_cancelled_reservation_frees_the_day(sender, one_day):
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    assert scheduler.cancel_at_all(item['id'])['id'] == item['id']
    assert scheduler.cancel_at_all(item['id']) is None
    assert (await at_all.send(GID, '改成现在发'))['used_today'] == 1


async def test_api_schedules_with_send_at(token, sender):
    """★ 带 send_at(本地时间字符串或 Unix 秒):200 + scheduled + task_id,当下不发送。"""
    at_all_api, _b = _api()
    when = datetime.fromtimestamp(int(time.time()) + 2 * 86400)
    resp = await at_all_api.at_all_handler(_Req(token=token, body={
        'group_openid': GID, 'content': '后天开赛', 'send_at': when.strftime('%Y-%m-%d %H:%M:%S')}))
    data = _body(resp)
    assert resp.status == 200 and data['scheduled'] is True and data['task_id']
    assert data['send_at'] == when.strftime('%Y-%m-%d %H:%M:%S')
    resp = await at_all_api.at_all_handler(_Req(token=token, body={
        'group_openid': OTHER_GID, 'content': '三天后', 'send_at': int(time.time()) + 3 * 86400}))
    assert resp.status == 200 and _body(resp)['scheduled'] is True
    assert sender.sent == [] and len(scheduler._read()['at_all']) == 2


@pytest.mark.parametrize('send_at', ['明晚八点', True, -1, 'past', 'far'])
async def test_api_rejects_bad_send_at(token, sender, send_at):
    at_all_api, _b = _api()
    value = {'past': int(time.time()) - 60, 'far': int(time.time()) + (scheduler.AT_ALL_MAX_AHEAD_DAYS + 1) * 86400}.get(send_at, send_at)
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x', 'send_at': value}))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_send_at'
    assert scheduler._read()['at_all'] == []


async def test_reservation_saved_without_a_keyboard_field_is_still_sent(sender, one_day):
    """schedule.json 里没有按钮字段的预约照常发出,不带按钮。"""
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    with open(scheduler.SCHEDULE_PATH, encoding='utf-8') as f:
        data = json.load(f)
    del data['at_all'][0]['keyboard']
    with open(scheduler.SCHEDULE_PATH, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    await _run_reservation(item)
    assert sender.sent == [(GID, '<qqbot-at-everyone />\n晚上开赛')] and sender.extra == [{}]


# ─────────────────────────────────────────────────────────────────────────
# 消息按钮
# ─────────────────────────────────────────────────────────────────────────

KEYBOARD = {'content': {'rows': [{'buttons': [
    {'id': '1', 'render_data': {'label': '报名', 'visited_label': '已报名', 'style': 1}, 'action': {'type': 2, 'permission': {'type': 1}, 'data': '/加入', 'enter': True}},
    {'id': '2', 'render_data': {'label': '赛事说明', 'style': 0}, 'action': {'type': 0, 'permission': {'type': 2}, 'data': 'https://example.com'}},
]}]}}
_ROWS = ('content', 'rows')
_SECOND = _ROWS + (0, 'buttons', 1)


def _changed(path, value) -> dict:
    """``KEYBOARD`` 的一份副本,``path`` 处的值换成 ``value``。"""
    kb = copy.deepcopy(KEYBOARD)
    node = kb
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return kb


async def test_api_sends_the_keyboard_unchanged(token, sender):
    """★ 按钮 JSON 一字不改地放进消息:点击权限等字段不会变成默认值。"""
    at_all_api, _b = _api()
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': '开赛', 'keyboard': copy.deepcopy(KEYBOARD)}))
    assert resp.status == 200
    assert sender.extra == [{'keyboard': KEYBOARD}]


async def test_reserved_keyboard_is_sent_when_due(token, sender, one_day):
    """★ 预约时给的按钮随预约存盘,到点原样发出。"""
    at_all_api, _b = _api()
    resp = await at_all_api.at_all_handler(_Req(token=token, body={
        'group_openid': GID, 'content': '开赛', 'keyboard': copy.deepcopy(KEYBOARD), 'send_at': int(time.time()) + 3600}))
    assert resp.status == 200 and sender.sent == []
    await _run_reservation({'id': _body(resp)['task_id']})
    assert sender.sent == [(GID, '<qqbot-at-everyone />\n开赛')] and sender.extra == [{'keyboard': KEYBOARD}]


@pytest.mark.parametrize('keyboard, error', [
    ([[{'text': '报名', 'data': '/加入'}]], 'keyboard 应为 QQ 官方的完整按钮 JSON'),
    ({}, 'keyboard 应为 QQ 官方的完整按钮 JSON'),
    (KEYBOARD['content'], 'keyboard 应为 QQ 官方的完整按钮 JSON'),
    (_changed(_ROWS, []), 'keyboard 应有 1～5 行按钮'),
    (_changed(_ROWS, KEYBOARD['content']['rows'] * 6), 'keyboard 应有 1～5 行按钮'),
    (_changed(_ROWS + (0,), []), 'keyboard 第 1 行应有 1～5 个按钮'),
    (_changed(_ROWS + (0, 'buttons'), []), 'keyboard 第 1 行应有 1～5 个按钮'),
    (_changed(_ROWS + (0, 'buttons'), KEYBOARD['content']['rows'][0]['buttons'] * 3), 'keyboard 第 1 行应有 1～5 个按钮'),
    (_changed(_SECOND, '赛事说明'), 'keyboard 第 1 行第 2 个按钮的 render_data.label'),
    (_changed(_SECOND + ('render_data', 'label'), ' '), 'keyboard 第 1 行第 2 个按钮的 render_data.label'),
    (_changed(_SECOND + ('action', 'type'), '0'), 'keyboard 第 1 行第 2 个按钮的 action.type'),
    (_changed(_SECOND + ('action', 'type'), True), 'keyboard 第 1 行第 2 个按钮的 action.type'),
    (_changed(_SECOND + ('action', 'data'), ''), 'keyboard 第 1 行第 2 个按钮的 action.data'),
    (_changed(_SECOND + ('action', 'permission'), {}), 'keyboard 第 1 行第 2 个按钮的 action.permission.type'),
    (_changed(_SECOND + ('id',), 'lgt.join'), 'keyboard 第 1 行第 2 个按钮的 id 应为数字字符串'),
    (_changed(_SECOND + ('id',), 2), 'keyboard 第 1 行第 2 个按钮的 id 应为数字字符串'),
    (_changed(_SECOND + ('id',), '1'), 'keyboard 第 1 行第 2 个按钮的 id 不能与其他按钮重复'),
])
async def test_api_rejects_a_broken_keyboard_up_front(token, sender, keyboard, error):
    """★ 按钮 JSON 缺字段或超过上限:立即发送和预约都当场拒绝并指出是哪个按钮的哪个字段,不发送也不留预约。"""
    at_all_api, _b = _api()
    for extra in ({}, {'send_at': int(time.time()) + 86400}):
        resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x', 'keyboard': keyboard, **extra}))
        data = _body(resp)
        assert resp.status == 400 and data['code'] == 'bad_keyboard' and data['error'].startswith(error)
    assert sender.sent == [] and scheduler._read()['at_all'] == []


async def test_api_leaves_other_button_fields_to_qq(token, sender):
    """必填字段齐全、没超上限就放行:不带 id、没见过的类型与字段都原样交给 QQ。"""
    at_all_api, _b = _api()
    button = {'render_data': {'label': '订阅'}, 'action': {'type': 4, 'permission': {'type': 2}, 'subscribe_data': {}}, 'new_field': 1}
    keyboard = {'content': {'rows': [{'buttons': [button] * 5}] * 5, 'style': {'font_size': 'small'}}}
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x', 'keyboard': keyboard}))
    assert resp.status == 200 and sender.extra == [{'keyboard': keyboard}]


# ─────────────────────────────────────────────────────────────────────────
# 查询与取消预约
# ─────────────────────────────────────────────────────────────────────────

def _when(ts) -> str:
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')


async def test_api_lists_pending_and_finished_reservations(token, sender):
    """★ 待发送的按时间先后列出(带按钮 JSON),结束的带成败与原因;带群 openid 时只看这个群。"""
    at_all_api, _b = _api()
    now = time.time()
    first = await at_all.reserve(GID, '第一条', now + 86400)
    other = await at_all.reserve(OTHER_GID, '别的群', now + 3 * 86400)
    second = await at_all.reserve(GID, '第二条', now + 2 * 86400, KEYBOARD)
    await _run_reservation(first)
    pending = [{'task_id': second['id'], 'group_openid': GID, 'content': '第二条', 'send_at': _when(second['send_at']), 'keyboard': KEYBOARD, 'created_at': _when(second['created_at'])},
               {'task_id': other['id'], 'group_openid': OTHER_GID, 'content': '别的群', 'send_at': _when(other['send_at']), 'keyboard': None, 'created_at': _when(other['created_at'])}]
    sent = {'task_id': first['id'], 'group_openid': GID, 'content': '第一条', 'send_at': _when(first['send_at']),
            'finished_at': _when(scheduler._read()['history'][0]['ts']), 'sent': True, 'detail': '已发送（当日 1/1）'}
    resp = await at_all_api.list_handler(_Req(token=token))
    assert resp.status == 200 and _body(resp) == {'success': True, 'reservations': pending, 'history': [sent]}

    sender.state['member_role'] = 'member'
    await _run_reservation(other)
    data = _body(await at_all_api.list_handler(_Req(token=token, query={'group_openid': f' {OTHER_GID} '})))
    assert data['reservations'] == [] and [h['task_id'] for h in data['history']] == [other['id']]
    assert data['history'][0]['sent'] is False and '管理员' in data['history'][0]['detail']
    data = _body(await at_all_api.list_handler(_Req(token=token, query={'group_openid': GID})))
    assert data['reservations'] == pending[:1] and data['history'] == [sent]


async def test_group_without_record_is_refused_with_its_own_code(token, sender, monkeypatch, union_bind):
    """绑定统一 ID、机器人还没见过这个群:不占次数,用单独的错误码说明原因。"""
    from plugins.LGTBot_ElainaBot.mod import identity
    at_all_api, _b = _api()
    monkeypatch.setattr(at_all.helpers, 'get_sender', lambda appid='': identity.outbound('BOT', sender))
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x'}))
    assert resp.status == 404 and _body(resp)['code'] == 'group_unknown'
    assert sender.sent == [] and metrics.at_all_used(GID) == 0


async def test_api_takes_the_group_openid_of_the_bound_bot(token, sender, union_bind):
    """★ 绑定统一 ID 时,群填绑定机器人的 OpenID 也认:次数、预约与查询都按统一 ID 算,同一个群换个写法不能多发一次。"""
    at_all_api, _b = _api()
    native = 'D' * 32
    union_bind(native, GID, group=True)
    resp = await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': native, 'content': 'x'}))
    assert resp.status == 200 and _body(resp)['group_openid'] == GID and metrics.at_all_used(GID) == 1
    assert _body(await at_all_api.at_all_handler(_Req(token=token, body={'group_openid': GID, 'content': 'x'})))['code'] == 'at_all_limit'
    item = await at_all.reserve(GID, '明天', time.time() + 86400)
    data = _body(await at_all_api.list_handler(_Req(token=token, query={'group_openid': native})))
    assert [r['task_id'] for r in data['reservations']] == [item['id']]


async def test_api_list_rejects_a_bad_group_openid(token):
    at_all_api, _b = _api()
    resp = await at_all_api.list_handler(_Req(token=token, query={'group_openid': GID[:31]}))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request'


async def test_api_cancels_a_reservation_once(token, sender, monkeypatch):
    """★ 取消后移出队列并记一条来源为 API 的审计;再取消同一条回 404。"""
    at_all_api, _b = _api()
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 86400)
    audits = []
    monkeypatch.setattr(at_all.audit, 'record', lambda *a, **k: audits.append((*a, k['src'])))
    resp = await at_all_api.cancel_handler(_Req(token=token, body={'task_id': f' {item["id"]} '}))
    when = _when(item['send_at'])
    assert resp.status == 200 and _body(resp) == {'success': True, 'message': '已取消预约', 'task_id': item['id'], 'group_openid': GID, 'send_at': when}
    assert scheduler._read()['at_all'] == [] and audits == [('schedule', '取消 @全体预约', f'群 {GID}，{when}', 'API')]
    resp = await at_all_api.cancel_handler(_Req(token=token, body={'task_id': item['id']}))
    assert resp.status == 404 and _body(resp)['code'] == 'not_found' and len(audits) == 1


@pytest.mark.parametrize('body', [None, {}, {'task_id': 5}, {'task_id': ' '}])
async def test_api_cancel_rejects_bad_requests(token, body):
    at_all_api, _b = _api()
    req = _Req(token=token, raw_invalid=True) if body is None else _Req(token=token, body=body)
    resp = await at_all_api.cancel_handler(req)
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request'


async def test_a_reservation_being_sent_cannot_be_cancelled(token, sender, one_day, monkeypatch):
    """★ 消息已经在发就不能回取消成功:回 404,消息照常发出并留下历史。"""
    at_all_api, _b = _api()
    item = await at_all.reserve(GID, '晚上开赛', time.time() + 3600)
    gate = asyncio.Event()
    real_send = sender.send_to_group

    async def slow_send(gid, content, **kw):
        await asyncio.wait_for(gate.wait(), timeout=2.0)
        return await real_send(gid, content, **kw)
    monkeypatch.setattr(sender, 'send_to_group', slow_send)

    sending = asyncio.get_running_loop().create_task(_run_reservation(item))
    await asyncio.sleep(0.01)
    resp = await at_all_api.cancel_handler(_Req(token=token, body={'task_id': item['id']}))
    assert resp.status == 404 and _body(resp)['code'] == 'not_found'
    gate.set()
    await asyncio.wait_for(sending, timeout=2.0)
    assert len(sender.sent) == 1 and [h['ok'] for h in scheduler._read()['history']] == [True]
