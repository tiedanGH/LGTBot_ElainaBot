#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""外部消息 API:设置与 token、认证与启用开关、请求校验、转给引擎前的闸门、面板模拟发送与 API 管理的审计。

引擎线程换成立即执行的替身,桥接入口只记下收到的参数。
"""

from __future__ import annotations

import json

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, dispatcher, game_switch, state
from plugins.LGTBot_ElainaBot.mod.messaging import buttons
from plugins.LGTBot_ElainaBot.mod.ops import audit
from plugins.LGTBot_ElainaBot.mod.webui.pages import logs as page_logs

UID = 'A1B2C3D4E5F6A7B8C9D0E1F2A3B4C5D6'
GID = 'C8B1F0A2D3E4F5A6B7C8D9E0F1A2B3C4'


def _api():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.api import message as message_api
    return message_api


class _Req:
    def __init__(self, token=None, body=None, raw_invalid=False, header='Authorization'):
        self.headers = {} if token is None else {header: f'Bearer {token}' if header == 'Authorization' else token}
        self._body, self._raw_invalid = body, raw_invalid
        self.can_read_body = body is not None or raw_invalid

    async def json(self):
        if self._raw_invalid:
            raise ValueError('bad json')
        return self._body


def _body(resp) -> dict:
    return json.loads(resp.text)


@pytest.fixture
def api(monkeypatch, tmp_path):
    """设置文件指向 tmp;引擎已启动,派发线程立即执行;桥接入口与审计只记下参数。"""
    message_api = _api()
    monkeypatch.setattr(message_api, 'SETTINGS_PATH', str(tmp_path / 'message_api.json'))
    monkeypatch.setattr(state, 'started', True)
    sent, audits = [], []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message', lambda *a: sent.append(('public', a, state.engine_request.uid)))
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_private_message', lambda *a: sent.append(('private', a, state.engine_request.uid)))
    monkeypatch.setattr(dispatcher.threading, 'Thread', lambda target, args, daemon=True: type('T', (), {'start': lambda s: target(*args)})())
    monkeypatch.setattr(dispatcher, '_prewarm_push_permission', lambda gid, content: None)
    monkeypatch.setattr(dispatcher.nickname_review, 'enqueue', lambda *a, **k: None)
    monkeypatch.setattr(audit, 'record', lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(message_api.userinfo, 'get_name', lambda uid: '铁蛋' if uid == UID else '')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import dashboard as page_dashboard
    monkeypatch.setattr(page_dashboard, 'group_names', lambda gids: {g: '狼人杀交流群' for g in gids if g == GID})
    page_logs.clear_logs()
    state.set_planned_restart(False)
    message_api.sent, message_api.audits = sent, audits
    yield message_api
    page_logs.clear_logs()
    state.set_planned_restart(False)
    del message_api.sent, message_api.audits


# ─────────────────────────────────────────────────────────────────────────
# 设置
# ─────────────────────────────────────────────────────────────────────────

def test_settings_default_to_enabled_with_a_random_token_created_once(api):
    """★ 首次读取:默认启用,随机生成 64 位 hex token 并落盘;之后读到的是同一枚。"""
    conf = api.settings()
    assert conf['enabled'] is True and len(conf['token']) == 64 and int(conf['token'], 16) >= 0
    with open(api.SETTINGS_PATH, encoding='utf-8') as f:
        assert json.load(f) == conf
    assert api.settings() == conf


def test_settings_keep_stored_values_and_replace_an_unusable_token(api):
    """★ 已存的开关照用;token 不合规时换一枚新的并落盘,开关不变。"""
    with open(api.SETTINGS_PATH, 'w', encoding='utf-8') as f:
        json.dump({'enabled': False, 'token': 'short'}, f)
    conf = api.settings()
    assert conf['enabled'] is False and api.valid_token(conf['token']) and conf['token'] != 'short'
    with open(api.SETTINGS_PATH, encoding='utf-8') as f:
        assert json.load(f) == conf
    custom = 'my-own.token_' + 'x' * 20
    api.update(token=custom)
    assert api.settings() == {'enabled': False, 'token': custom}


# ─────────────────────────────────────────────────────────────────────────
# 外部 API
# ─────────────────────────────────────────────────────────────────────────

async def test_api_requires_its_own_token_and_the_switch(api, monkeypatch, tmp_path):
    """★ token 缺失或错误 401(编译 API 的 token 不通用);两种请求头都认;停用后带对 token 返回 403,带错 token 仍是 401。"""
    from plugins.LGTBot_ElainaBot.mod.webui.api import build as build_api
    monkeypatch.setattr(build_api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.settings()['token']
    body = {'user_openid': UID, 'content': '/帮助'}
    for req in (_Req(body=body), _Req(token='wrong', body=body), _Req(token=build_api.get_or_create_api_token(), body=body)):
        resp = await api.message_handler(req)
        assert resp.status == 401 and _body(resp)['code'] == 'unauthorized'
    assert (await api.message_handler(_Req(token=token, body=body))).status == 200
    assert (await api.message_handler(_Req(token=token, body=body, header='X-API-Token'))).status == 200
    api.update(enabled=False)
    resp = await api.message_handler(_Req(token=token, body=body))
    assert resp.status == 403 and _body(resp) == {'success': False, 'error': '消息 API 未启用', 'code': 'disabled'}
    assert (await api.message_handler(_Req(token='wrong', body=body))).status == 401
    assert len(api.sent) == 2


@pytest.mark.parametrize('body', [
    None, {}, {'content': 'x'}, {'user_openid': '', 'content': 'x'}, {'user_openid': 'A B', 'content': 'x'},
    {'user_openid': '<@x>', 'content': 'x'}, {'user_openid': 'U' * 65, 'content': 'x'}, {'user_openid': UID, 'group_openid': 123, 'content': 'x'},
    {'user_openid': UID, 'group_openid': 'G!', 'content': 'x'}, {'user_openid': UID}, {'user_openid': UID, 'content': '   '},
    {'user_openid': UID, 'content': 'x' * 2001},
])
async def test_api_rejects_malformed_requests(api, body):
    """★ 请求体不是对象、缺字段、openid 含非法字符或超长、内容为空或超过 2000 字 → 400,不转给引擎。"""
    req = _Req(token=api.settings()['token'], body=body, raw_invalid=body is None)
    resp = await api.message_handler(req)
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request' and _body(resp)['error']
    assert api.sent == []


async def test_api_forwards_group_and_private_messages_to_the_engine(api):
    """★ 带群 openid 按群消息、不带按私信转给引擎,发起人记到 engine_request;消息日志标「API」,真实消息不带来源;单机局游戏名照常兜底登记。"""
    token = api.settings()['token']
    resp = await api.message_handler(_Req(token=token, body={'user_openid': f' {UID} ', 'group_openid': GID, 'content': ' /新游戏 五子棋 单机 '}))
    assert resp.status == 200 and _body(resp) == {'success': True, 'message': '已转发给引擎', 'scene': 'group'}
    resp = await api.message_handler(_Req(token=token, body={'user_openid': UID, 'group_openid': '', 'content': '/规则 五子棋'}))
    assert _body(resp)['scene'] == 'private'
    assert api.sent == [('public', ('/新游戏 五子棋 单机', UID, GID), UID), ('private', ('/规则 五子棋', UID), UID)]
    assert state.pending_new_game_name.get(f'g:{GID}') == '五子棋'
    page_logs.log_outgoing(GID, False, '回执')
    logs = json.loads(page_logs.get_data())
    assert [(l['direction'], l['gid'], l['content'], l.get('src')) for l in logs] == [
        ('in', GID, '/新游戏 五子棋 单机', 'API'), ('in', '', '/规则 五子棋', 'API'), ('out', GID, '回执', None)]


async def test_engine_gates_apply_to_external_messages(api, monkeypatch):
    """★ 引擎未运行 503;插件自己回复的指令与屏蔽指令 400;手动计划重启时建房 409;停用的游戏 409。关于、%中断与赞助功能关闭时的赞助支持照常交给引擎。"""
    token = api.settings()['token']

    async def send(content):
        resp = await api.message_handler(_Req(token=token, body={'user_openid': UID, 'group_openid': GID, 'content': content}))
        return resp.status, _body(resp).get('code')

    for content in ('/菜单', '数据统计 今日', '/头衔 我的', '重启', '/计划重启', 'ping', '/dau'):
        assert await send(content) == (400, 'not_engine_command'), content
    monkeypatch.setattr(buttons, 'SPONSOR_ENABLED', True)
    assert await send('/赞助支持') == (400, 'not_engine_command')
    monkeypatch.setattr(buttons, 'SPONSOR_ENABLED', False)
    for content in ('/赞助支持', '/关于', '%中断', '/新游戏 五子棋'):
        assert await send(content) == (200, None), content
    state.set_planned_restart(True, auto=False)
    assert await send('/新游戏 五子棋') == (409, 'maintenance')
    assert await send('/加入') == (200, None)
    state.set_planned_restart(False)
    monkeypatch.setattr(game_switch, 'disabled_names', lambda: {'五子棋'})
    assert await send('/新游戏 五子棋') == (409, 'game_disabled')
    monkeypatch.setattr(state, 'started', False)
    assert await send('/加入') == (503, 'engine_unavailable')
    assert [a[1][0] for a in api.sent] == ['/赞助支持', '/关于', '%中断', '/新游戏 五子棋', '/加入']
    assert api.audits == []


# ─────────────────────────────────────────────────────────────────────────
# 面板:模拟发送 + API 管理
# ─────────────────────────────────────────────────────────────────────────

async def test_simulate_uses_the_api_format_and_is_audited(api):
    """★ 模拟发送与外部 API 同一请求 / 响应格式,不受启用开关影响;成功与被闸门拦下都记审计(带昵称与群名),请求本身不合规不记;消息日志标「模拟」。"""
    api.update(enabled=False)
    resp = await api.simulate_handler(_Req(body={'user_openid': UID, 'group_openid': GID, 'content': '/新游戏  五子棋\n单机'}))
    assert resp.status == 200 and _body(resp) == {'success': True, 'message': '已转发给引擎', 'scene': 'group', 'user_name': '铁蛋', 'group_name': '狼人杀交流群'}
    assert api.audits[-1] == (('message', '模拟发送消息', f'群 狼人杀交流群 ({GID})，玩家 铁蛋 ({UID})：/新游戏 五子棋 单机'), {'src': audit.SRC_PANEL})
    other = 'B' * 32
    resp = await api.simulate_handler(_Req(body={'user_openid': other, 'content': '/菜单'}))
    assert resp.status == 400 and _body(resp)['code'] == 'not_engine_command'
    assert api.audits[-1] == (('message', '模拟发送消息', f'私信，玩家 {other}：/菜单；该指令不由引擎处理（插件指令或已屏蔽的指令）'), {'ok': False, 'src': audit.SRC_PANEL})
    n = len(api.audits)
    resp = await api.simulate_handler(_Req(body={'user_openid': UID, 'content': ''}))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request' and len(api.audits) == n
    long = 'x' * 150
    await api.simulate_handler(_Req(body={'user_openid': UID, 'content': long}))
    assert api.audits[-1][0][2] == f'私信，玩家 铁蛋 ({UID})：' + 'x' * 100 + '…'
    assert [a[1] for a in api.sent] == [('/新游戏  五子棋\n单机', UID, GID), (long, UID)]
    assert [l.get('src') for l in page_logs.get_logs()] == ['模拟', '模拟']


async def test_settings_endpoints_switch_and_replace_the_token(api):
    """★ 面板读取启用状态与 token;开关、随机生成、自定义各记一条审计(不含 token),没变化不记;自定义 token 须合规;换 token 后旧的立即失效。"""
    old = _body(await api.settings_get_handler(_Req()))
    assert old['success'] and old['enabled'] is True and api.valid_token(old['token'])

    body = _body(await api.settings_post_handler(_Req(body={'enabled': False})))
    assert body['success'] and body['enabled'] is False and body['message'] == '消息 API 已停用'
    assert _body(await api.settings_post_handler(_Req(body={'enabled': False})))['success']
    assert [a[0][1] for a in api.audits] == ['停用消息 API']

    regen = _body(await api.settings_post_handler(_Req(body={'regenerate': True})))
    assert regen['success'] and api.valid_token(regen['token']) and regen['token'] != old['token'] and regen['enabled'] is False
    for bad in ('short', 'has space ' + 'x' * 30, 'x' * 129, 123):
        resp = await api.settings_post_handler(_Req(body={'token': bad}))
        assert resp.status == 400 and _body(resp)['message'] == api.TOKEN_HINT
    custom = 'Custom_Token-' + '9' * 30
    assert _body(await api.settings_post_handler(_Req(body={'token': custom})))['token'] == custom
    assert _body(await api.settings_post_handler(_Req(body={'token': custom})))['message'] == '与当前 Token 相同，无需保存'
    assert (await api.settings_post_handler(_Req(body={}))).status == 400
    assert (await api.settings_post_handler(_Req(body={'enabled': 'yes'}))).status == 400
    assert [a[0][1] for a in api.audits] == ['停用消息 API', '重新生成消息 API Token', '修改消息 API Token']
    assert all(a[0][2] == '' and a[1] == {'src': audit.SRC_PANEL} for a in api.audits)

    await api.settings_post_handler(_Req(body={'enabled': True}))
    msg = {'user_openid': UID, 'content': '/帮助'}
    assert (await api.message_handler(_Req(token=custom, body=msg))).status == 200
    for stale in (old['token'], regen['token']):
        assert (await api.message_handler(_Req(token=stale, body=msg))).status == 401
