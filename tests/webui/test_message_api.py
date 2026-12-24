#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""外部消息 API:用户与 token(每枚 token 只绑定一名玩家)、认证与启用开关、请求校验、转给引擎前的闸门、面板模拟发送与 API 管理的审计。

引擎线程换成立即执行的替身,桥接入口只记下收到的参数。
"""

from __future__ import annotations

import json

import pytest

from plugins.LGTBot_ElainaBot.mod import boot, config, dispatcher, game_switch, state
from plugins.LGTBot_ElainaBot.mod.messaging import buttons
from plugins.LGTBot_ElainaBot.mod.ops import audit
from plugins.LGTBot_ElainaBot.mod.webui.pages import logs as page_logs

UID = 'A1B2C3D4E5F6A7B8C9D0E1F2A3B4C5D6'
OTHER = 'B7C6D5E4F3A2B1C0D9E8F7A6B5C4D3E2'
ADMIN = 'F1E2D3C4B5A6F7E8D9C0B1A2F3E4D5C6'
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
    """设置文件指向 tmp;没有超级管理员;引擎已启动,派发线程立即执行;桥接入口与审计只记下参数。"""
    message_api = _api()
    monkeypatch.setattr(message_api, 'SETTINGS_PATH', str(tmp_path / 'message_api.json'))
    monkeypatch.setattr(config, 'ADMIN_UIDS', ())
    monkeypatch.setattr(state, 'started', True)
    sent, audits = [], []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message', lambda *a: sent.append(('public', a, state.engine_request.uid)))
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_private_message', lambda *a: sent.append(('private', a, state.engine_request.uid)))
    monkeypatch.setattr(dispatcher.threading, 'Thread', lambda target, args, daemon=True: type('T', (), {'start': lambda s: target(*args)})())
    monkeypatch.setattr(dispatcher, '_prewarm_push_permission', lambda gid, content: None)
    monkeypatch.setattr(dispatcher.nickname_review, 'enqueue', lambda *a, **k: None)
    monkeypatch.setattr(audit, 'record', lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(message_api.userinfo, 'get_name', lambda uid: {UID: '铁蛋', ADMIN: '管理员小号'}.get(uid, ''))
    from plugins.LGTBot_ElainaBot.mod.webui.pages import dashboard as page_dashboard
    monkeypatch.setattr(page_dashboard, 'group_names', lambda gids: {g: '狼人杀交流群' for g in gids if g == GID})
    page_logs.clear_logs()
    state.set_planned_restart(False)
    message_api.sent, message_api.audits = sent, audits
    yield message_api
    page_logs.clear_logs()
    state.set_planned_restart(False)
    del message_api.sent, message_api.audits


async def _post(api, body) -> 'tuple[int, dict]':
    resp = await api.settings_post_handler(_Req(body=body))
    return resp.status, _body(resp)


async def _create(api, openid, note='', **extra) -> str:
    """新建用户,返回生成的 token。"""
    status, body = await _post(api, {'create': openid, 'note': note, **extra})
    assert status == 200 and body['success'], body
    return next(u['token'] for u in body['users'] if u['openid'] == openid)


async def _send(api, token, body, header='Authorization') -> 'tuple[int, dict]':
    resp = await api.message_handler(_Req(token=token, body=body, header=header))
    return resp.status, _body(resp)


# ─────────────────────────────────────────────────────────────────────────
# 设置
# ─────────────────────────────────────────────────────────────────────────

def test_settings_default_to_enabled_without_users(api):
    """★ 没有设置文件时默认启用、没有用户,读取不落盘。"""
    assert api.settings() == {'enabled': True, 'users': []}
    with pytest.raises(FileNotFoundError):
        open(api.SETTINGS_PATH, encoding='utf-8')


def test_settings_drop_unusable_users(api):
    """★ openid 不是 32 位字母数字、token 不合规、openid 重复的用户都丢弃;备注与创建时间类型不对按空值处理;其他字段忽略。"""
    good = {'openid': UID, 'token': 'a' * 64, 'note': '机器人', 'created': 1765000000}
    with open(api.SETTINGS_PATH, 'w', encoding='utf-8') as f:
        json.dump({'enabled': False, 'token': 'b' * 64, 'users': [
            good, {'openid': UID, 'token': 'c' * 64}, {'openid': UID[:31], 'token': 'd' * 64}, {'openid': OTHER, 'token': 'short'},
            {'openid': ADMIN, 'token': 'e' * 64, 'note': 5, 'created': True}, 'junk']}, f)
    assert api.settings() == {'enabled': False, 'users': [good, {'openid': ADMIN, 'token': 'e' * 64, 'note': '', 'created': 0}]}


# ─────────────────────────────────────────────────────────────────────────
# 面板:API 管理
# ─────────────────────────────────────────────────────────────────────────

async def test_create_user_generates_a_token_for_that_player(api):
    """★ 新建用户随机生成 64 位 hex token 并落盘;备注合并空白;响应带昵称与是否超级管理员;记一条审计(不含 token)。"""
    status, body = await _post(api, {'create': f' {UID} ', 'note': ' 比赛\n报名  机器人 '})
    assert status == 200 and body['success'] and body['message'] == '已新建用户，Token 已生成' and body['enabled'] is True
    [user] = body['users']
    assert user['openid'] == UID and len(user['token']) == 64 and int(user['token'], 16) >= 0
    assert user['note'] == '比赛 报名 机器人' and user['created'] > 0 and user['name'] == '铁蛋' and user['admin'] is False
    with open(api.SETTINGS_PATH, encoding='utf-8') as f:
        assert json.load(f) == {'enabled': True, 'users': [{k: user[k] for k in ('openid', 'token', 'note', 'created')}]}
    assert api.audits == [(('message', '新建消息 API 用户', f'玩家 铁蛋 ({UID})，备注：比赛 报名 机器人'), {'src': audit.SRC_PANEL})]
    token2 = await _create(api, OTHER)
    assert token2 != user['token']
    assert api.audits[-1][0][2] == f'玩家 {OTHER}'
    assert _body(await api.settings_get_handler(_Req()))['users'] == body['users'] + [dict(api.settings()['users'][1], name='', admin=False)]


@pytest.mark.parametrize('body, message', [
    ({'create': UID[:31]}, 'OpenID 应为 32 位字母或数字'),
    ({'create': UID + 'A'}, 'OpenID 应为 32 位字母或数字'),
    ({'create': UID[:31] + '_'}, 'OpenID 应为 32 位字母或数字'),
    ({'create': 123}, 'OpenID 应为 32 位字母或数字'),
    ({'create': OTHER, 'note': 'x' * 31}, '备注最多 30 字'),
    ({'create': UID}, '该玩家已有 Token，如需更换请重新生成'),
])
async def test_create_user_rejects_bad_input(api, body, message):
    """★ openid 不是 32 位字母数字、备注超过 30 字、玩家已有 token → 400,不改设置、不记审计。"""
    await _create(api, UID)
    before, n = api.settings(), len(api.audits)
    assert await _post(api, body) == (400, {'success': False, 'message': message})
    assert api.settings() == before and len(api.audits) == n


async def test_ids_of_the_bound_bot_are_taken_as_internal_ids(api, union_bind):
    """★ 绑定统一 ID 时,面板与调用方给绑定机器人的 OpenID 也认:存下来、转给引擎的都是统一 ID。"""
    native, group = 'E' * 32, 'D' * 32
    union_bind(native, UID)
    union_bind(group, GID, group=True)
    assert (await _post(api, {'create': native}))[0] == 200
    user, = api.settings()['users']
    assert user['openid'] == UID
    assert await _post(api, {'create': UID}) == (400, {'success': False, 'message': '该玩家已有 Token，如需更换请重新生成'})
    assert (await _send(api, user['token'], {'group_openid': group, 'content': '/加入'}))[0] == 200
    resp = await api.simulate_handler(_Req(body={'user_openid': native, 'content': '赛况'}))
    assert resp.status == 200
    assert api.sent == [('public', ('/加入', UID, GID), UID), ('private', ('赛况', UID), UID)]


async def test_admin_users_need_confirmation_and_are_marked(api, monkeypatch):
    """★ 超级管理员要带 confirm_admin 才新建,否则返回 confirm 交面板提示;建成后标记 admin,审计注明超级管理员;其 token 照常执行 % 指令;设置里的 admins 列出全部超级管理员(含没有 token 的)。"""
    monkeypatch.setattr(config, 'ADMIN_UIDS', (ADMIN,))
    assert await _post(api, {'create': ADMIN}) == (200, {'success': False, 'confirm': 'admin', 'message': '该玩家是超级管理员，需确认后才能新建'})
    assert await _post(api, {'create': ADMIN, 'confirm_admin': 'yes'}) == (200, {'success': False, 'confirm': 'admin', 'message': '该玩家是超级管理员，需确认后才能新建'})
    assert api.settings()['users'] == [] and api.audits == []
    assert _body(await api.settings_get_handler(_Req()))['admins'] == [ADMIN]
    token = await _create(api, ADMIN, '管理脚本', confirm_admin=True)
    assert api.audits[-1][0][1:] == ('新建消息 API 用户', f'玩家 管理员小号 ({ADMIN})（超级管理员），备注：管理脚本')
    await _create(api, UID)
    users = _body(await api.settings_get_handler(_Req()))['users']
    assert [(u['openid'], u['admin']) for u in users] == [(ADMIN, True), (UID, False)]
    assert await _send(api, token, {'group_openid': GID, 'content': '%清除战绩'}) == (200, {'success': True, 'message': '已转发给引擎', 'scene': 'group'})
    assert api.sent == [('public', ('%清除战绩', ADMIN, GID), ADMIN)]


async def test_regenerate_and_delete_revoke_the_old_token(api):
    """★ 重新生成后旧 token 立即失效、新 token 可用;删除后 token 失效;不存在的用户 404;各记一条审计。"""
    old = await _create(api, UID)
    await _create(api, OTHER)
    msg = {'content': '/帮助'}
    status, body = await _post(api, {'regenerate': UID})
    new = next(u['token'] for u in body['users'] if u['openid'] == UID)
    assert status == 200 and body['message'] == '已重新生成 Token，旧 Token 已失效' and new != old
    assert (await _send(api, old, msg))[0] == 401 and (await _send(api, new, msg))[0] == 200
    status, body = await _post(api, {'delete': UID})
    assert status == 200 and body['message'] == '已删除用户，其 Token 已失效' and [u['openid'] for u in body['users']] == [OTHER]
    assert (await _send(api, new, msg))[0] == 401
    for bad in ({'regenerate': UID}, {'delete': UID}, {'delete': 123}):
        assert await _post(api, bad) == (404, {'success': False, 'message': '该用户不存在，请刷新后重试'})
    assert [a[0][1:] for a in api.audits[2:]] == [('重新生成消息 API Token', f'玩家 铁蛋 ({UID})'), ('删除消息 API 用户', f'玩家 铁蛋 ({UID})')]


async def test_update_note_keeps_the_token(api):
    """★ 修改备注合并空白、token 不变,改了才记审计;留空清除;超过 30 字 400;不存在的用户 404。"""
    token = await _create(api, UID, '旧备注')
    n = len(api.audits)
    status, body = await _post(api, {'update': UID, 'note': ' 比赛\n报名  机器人 '})
    assert status == 200 and body['message'] == '已保存备注' and body['users'][0]['note'] == '比赛 报名 机器人'
    [user] = api.settings()['users']
    assert user['note'] == '比赛 报名 机器人' and user['token'] == token
    status, body = await _post(api, {'update': UID, 'note': '比赛 报名  机器人'})
    assert status == 200 and body['success'] and body['message'] == '备注未变化'
    status, body = await _post(api, {'update': UID, 'note': ' '})
    assert status == 200 and body['message'] == '已清除备注' and api.settings()['users'][0]['note'] == ''
    assert await _post(api, {'update': UID, 'note': 'x' * 31}) == (400, {'success': False, 'message': '备注最多 30 字'})
    assert await _post(api, {'update': OTHER, 'note': '备注'}) == (404, {'success': False, 'message': '该用户不存在，请刷新后重试'})
    assert api.settings()['users'][0]['note'] == ''
    assert [a[0][1:] for a in api.audits[n:]] == [('修改消息 API 用户备注', f'玩家 铁蛋 ({UID})，备注：比赛 报名 机器人'), ('修改消息 API 用户备注', f'玩家 铁蛋 ({UID})，清除备注')]
    assert (await _send(api, token, {'content': '/帮助'}))[0] == 200


async def test_switch_toggles_the_api_and_audits_only_changes(api):
    """★ 停用后带对 token 返回 403、带错 token 仍是 401;开关没变化不记审计;请求参数无效 400。"""
    token = await _create(api, UID)
    status, body = await _post(api, {'enabled': False})
    assert status == 200 and body['enabled'] is False and body['message'] == '消息 API 已停用'
    assert (await _post(api, {'enabled': False}))[1]['message'] == '消息 API 已停用'
    assert await _send(api, token, {'content': '/帮助'}) == (403, {'success': False, 'error': '消息 API 未启用', 'code': 'disabled'})
    assert (await _send(api, 'wrong', {'content': '/帮助'}))[0] == 401
    assert (await _post(api, {'enabled': True}))[1]['enabled'] is True
    for bad in ({}, {'enabled': 'yes'}, {'token': 'x' * 64}):
        assert await _post(api, bad) == (400, {'success': False, 'message': '请求参数无效'})
    assert (await api.settings_post_handler(_Req(raw_invalid=True))).status == 400
    assert [a[0][1] for a in api.audits] == ['新建消息 API 用户', '停用消息 API', '启用消息 API']
    assert api.sent == []


# ─────────────────────────────────────────────────────────────────────────
# 外部 API
# ─────────────────────────────────────────────────────────────────────────

async def test_api_sends_as_the_player_bound_to_the_token(api, monkeypatch, tmp_path):
    """★ 发送者由 token 决定,请求里的 user_openid 一律忽略;两种请求头都认;token 缺失、错误、编译 API 的 token 都 401。"""
    from plugins.LGTBot_ElainaBot.mod.webui.api import build as build_api
    monkeypatch.setattr(build_api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    mine, other = await _create(api, UID), await _create(api, OTHER)
    assert (await _send(api, mine, {'user_openid': ADMIN, 'group_openid': GID, 'content': '/加入'}))[0] == 200
    assert (await _send(api, other, {'content': '/规则 五子棋'}, header='X-API-Token'))[0] == 200
    assert api.sent == [('public', ('/加入', UID, GID), UID), ('private', ('/规则 五子棋', OTHER), OTHER)]
    for token in (None, '', 'wrong', mine[:-1], build_api.get_or_create_api_token()):
        assert await _send(api, token, {'content': '/加入'}) == (401, {'success': False, 'error': 'token 缺失或错误', 'code': 'unauthorized'})
    assert len(api.sent) == 2


async def test_api_rejects_requests_when_there_are_no_users(api):
    """★ 还没有用户时任何 token 都是 401。"""
    assert (await _send(api, 'a' * 64, {'content': '/加入'}))[0] == 401


@pytest.mark.parametrize('body', [
    None, {}, {'content': '   '}, {'content': 'x' * 2001}, {'group_openid': 123, 'content': 'x'}, {'group_openid': 'G!', 'content': 'x'},
    {'group_openid': GID[:31], 'content': 'x'}, {'group_openid': GID + 'A', 'content': 'x'}, {'group_openid': GID[:31] + '-', 'content': 'x'},
])
async def test_api_rejects_malformed_requests(api, body):
    """★ 请求体不是对象、内容为空或超过 2000 字、群 openid 不是 32 位字母数字 → 400,不转给引擎。"""
    token = await _create(api, UID)
    resp = await api.message_handler(_Req(token=token, body=body, raw_invalid=body is None))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request' and _body(resp)['error']
    assert api.sent == []


async def test_api_forwards_group_and_private_messages_to_the_engine(api):
    """★ 带群 openid 按群消息、不带按私信转给引擎,发起人记到 engine_request;消息日志标「API」,真实消息不带来源;单机局游戏名照常兜底登记。"""
    token = await _create(api, UID)
    assert await _send(api, token, {'group_openid': f' {GID} ', 'content': ' /新游戏 五子棋 单机 '}) == (200, {'success': True, 'message': '已转发给引擎', 'scene': 'group'})
    assert (await _send(api, token, {'group_openid': '', 'content': '/规则 五子棋'}))[1]['scene'] == 'private'
    assert api.sent == [('public', ('/新游戏 五子棋 单机', UID, GID), UID), ('private', ('/规则 五子棋', UID), UID)]
    assert state.pending_new_game_name.get(f'g:{GID}') == '五子棋'
    page_logs.log_outgoing(GID, False, '回执')
    logs = json.loads(page_logs.get_data())
    assert [(l['direction'], l['gid'], l['content'], l.get('src')) for l in logs] == [
        ('in', GID, '/新游戏 五子棋 单机', 'API'), ('in', '', '/规则 五子棋', 'API'), ('out', GID, '回执', None)]


async def test_engine_gates_apply_to_external_messages(api, monkeypatch):
    """★ 引擎未运行 503;插件自己回复的指令与屏蔽指令 400;手动计划重启时建房 409;停用的游戏 409,停用后引擎还没重启时随机游戏 409。关于、%中断与赞助功能关闭时的赞助支持照常交给引擎。"""
    token = await _create(api, UID)
    n = len(api.audits)

    async def send(content):
        status, body = await _send(api, token, {'group_openid': GID, 'content': content})
        return status, body.get('code')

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
    assert await send('/规则 五子棋') == (409, 'game_disabled')
    monkeypatch.setattr(game_switch, 'loaded_disabled', lambda: ['gomoku'])
    assert await send('/随机游戏') == (409, 'random_paused')
    monkeypatch.setattr(state, 'started', False)
    assert await send('/加入') == (503, 'engine_unavailable')
    assert [a[1][0] for a in api.sent] == ['/赞助支持', '/关于', '%中断', '/新游戏 五子棋', '/加入']
    assert len(api.audits) == n


# ─────────────────────────────────────────────────────────────────────────
# 面板:模拟发送
# ─────────────────────────────────────────────────────────────────────────

async def test_simulate_takes_any_player_and_is_audited(api):
    """★ 模拟发送自填发送者,不需要用户与 token,不受启用开关影响;成功与被闸门拦下都记审计(带昵称与群名),请求本身不合规不记;消息日志标「模拟」。"""
    await _post(api, {'enabled': False})
    n = len(api.audits)
    resp = await api.simulate_handler(_Req(body={'user_openid': UID, 'group_openid': GID, 'content': '/新游戏  五子棋\n单机'}))
    assert resp.status == 200 and _body(resp) == {'success': True, 'message': '已转发给引擎', 'scene': 'group', 'user_name': '铁蛋', 'group_name': '狼人杀交流群'}
    assert api.audits[-1] == (('message', '模拟发送消息', f'群 狼人杀交流群 ({GID})，玩家 铁蛋 ({UID})：/新游戏 五子棋 单机'), {'src': audit.SRC_PANEL})
    resp = await api.simulate_handler(_Req(body={'user_openid': OTHER, 'content': '/菜单'}))
    assert resp.status == 400 and _body(resp)['code'] == 'not_engine_command'
    assert api.audits[-1] == (('message', '模拟发送消息', f'私信，玩家 {OTHER}：/菜单；该指令不由引擎处理（插件指令或已屏蔽的指令）'), {'ok': False, 'src': audit.SRC_PANEL})
    long = 'x' * 150
    await api.simulate_handler(_Req(body={'user_openid': UID, 'content': long}))
    assert api.audits[-1][0][2] == f'私信，玩家 铁蛋 ({UID})：' + 'x' * 100 + '…'
    assert [a[1] for a in api.sent] == [('/新游戏  五子棋\n单机', UID, GID), (long, UID)]
    assert [l.get('src') for l in page_logs.get_logs()] == ['模拟', '模拟']
    assert len(api.audits) == n + 3


@pytest.mark.parametrize('body, error', [
    (None, '请求体不是合法 JSON 对象'),
    ({'content': 'x'}, '缺少发送者 openid（user_openid）'),
    ({'user_openid': '  ', 'content': 'x'}, '缺少发送者 openid（user_openid）'),
    ({'user_openid': UID[:31], 'content': 'x'}, 'user_openid 应为 32 位字母或数字'),
    ({'user_openid': UID[:31] + '_', 'content': 'x'}, 'user_openid 应为 32 位字母或数字'),
    ({'user_openid': 123, 'content': 'x'}, '缺少发送者 openid（user_openid）'),
    ({'user_openid': UID, 'group_openid': 'G1', 'content': 'x'}, 'group_openid 应为 32 位字母或数字'),
    ({'user_openid': UID, 'content': ''}, '缺少消息内容（content）'),
])
async def test_simulate_rejects_malformed_requests(api, body, error):
    """★ 发送者缺失或不是 32 位字母数字、群 openid 不合规、内容为空 → 400,不转给引擎、不记审计。"""
    resp = await api.simulate_handler(_Req(body=body, raw_invalid=body is None))
    assert resp.status == 400 and _body(resp) == {'success': False, 'error': error, 'code': 'bad_request'}
    assert api.sent == [] and api.audits == []
