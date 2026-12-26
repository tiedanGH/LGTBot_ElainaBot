#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""suggestions 测试:私信里各场景带哪些自动建议、群聊不带;平台拒收时去掉建议重发,消息不能丢也不能重复。

引擎消息从 cb_match_event / cb_send_text_message 一路跑到发送口,正文取自引擎源码。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from plugins.LGTBot_ElainaBot.mod import callbacks, dispatcher, state
from plugins.LGTBot_ElainaBot.mod.messaging import log_attribution, quota, suggestions


def _texts(kwargs) -> list:
    return [i['text'] for i in kwargs.get('suggest_prompt', [])]


# ─────────────────────────────────────────────────────────────────────────
# 欢迎菜单(回复事件)
# ─────────────────────────────────────────────────────────────────────────


class _Event:
    """按给定结果依次应答的事件;``calls`` 记下每次发了什么、当时主框架会不会另发报错模板。"""

    def __init__(self, *results, group=False):
        self.is_group, self.is_direct = group, not group
        self.group_id, self.user_id, self.channel_id, self.appid = 'G1' if group else '', 'U1', '', 'A1'
        self.reply_endpoint = '/v2/groups/G1/messages' if group else '/v2/users/U1/messages'
        self.results, self.calls = list(results), []

    async def reply(self, md, **kwargs):
        template = await log_attribution._skip_failure_template({'code': 1}) is not None
        self.calls.append(SimpleNamespace(md=md, kwargs=kwargs, template=template))
        return self.results.pop(0)


@pytest.fixture
def menu(monkeypatch):
    """跑一遍真的欢迎菜单,返回事件记下的发送。"""
    monkeypatch.setattr(dispatcher, '_resolve_menu_logo', AsyncMock(return_value={'url': 'https://img/logo.png', 'width': 10, 'height': 5}))

    async def run(event):
        await dispatcher._send_welcome_menu(event)
        return event.calls
    return run


async def test_dm_menu_carries_suggestions_next_to_its_buttons(menu):
    calls = await menu(_Event({'id': 'M1'}))
    assert len(calls) == 1 and calls[0].kwargs['buttons']
    assert calls[0].kwargs['suggest_prompt'] == [{'text': '/战绩'}, {'text': '/关于'}, {'text': '/数据统计'}]


async def test_group_menu_has_no_suggestions(menu):
    """自动建议只有单聊能带,群里带上会被主框架当参数错误。"""
    calls = await menu(_Event({'id': 'M1'}, group=True))
    assert len(calls) == 1 and set(calls[0].kwargs) == {'buttons'} and calls[0].template


async def test_refused_suggestions_are_dropped_and_the_menu_is_sent_again(menu):
    """★ 平台拒收时玩家仍要收到菜单:正文与按钮不变,只少了建议,也不会先看到一条报错模板。"""
    first, second = await menu(_Event({'code': 11255, 'err_code': 40034011, 'message': 'invalid request'}, {'id': 'M1'}))
    assert 'suggest_prompt' in first.kwargs and not first.template
    assert (second.md, second.kwargs) == (first.md, {'buttons': first.kwargs['buttons']}) and second.template


@pytest.mark.parametrize('result', [{'id': 'M1'}, {'message': '请求超时', 'code': -1}, None])
async def test_only_an_explicit_refusal_is_sent_again(result):
    """网络异常时消息可能已经送达,重发会变成两条。"""
    event = _Event(result)
    await suggestions.reply(event, '正文', suggestions.MENU)
    assert len(event.calls) == 1


# ─────────────────────────────────────────────────────────────────────────
# 引擎发到私信的消息
# ─────────────────────────────────────────────────────────────────────────

_NOT_IN_GAME = '[错误] 您未参与游戏\n若您想执行元指令，请尝试在请求前加"/"，或通过"/帮助"查看所有支持的元指令'
_NEW_ROOM = '现在玩家可以通过私信我「/加入 3」报名比赛，您也可以通过「帮助」（不带/号）查看所有支持的游戏设置\n\n游戏名称：漫漫长夜\n- 倍率：1\n- 当前用户数：1\n- 当前电脑数：0'
_AFK = '您已经进入挂机状态，若其他玩家已经行动完成，裁判将不再继续等待您，执行任意游戏请求可恢复至原状态'
_SOLO_OVER = '游戏结束，公布分数：\n[0号：<@U1>] 20\n感谢诸位参与！\n\n游戏结果不记录：因为玩家数小于 2'
_ROOM_PROMPTS = ['/规则 漫漫长夜', '帮助', '/退出']


@pytest.fixture
async def engine(monkeypatch):
    """引擎发一条消息:先分类(没有分类的传空串),再发文本,等发送任务跑完。返回 ``(目标, 正文, 参数)`` 列表,``results`` 可指定平台应答。"""
    out = SimpleNamespace(sent=[], results=[])

    class Sender:
        async def send_to_user(self, uid, md, **kwargs):
            out.sent.append((uid, md, kwargs))
            return out.results.pop(0) if out.results else (True, {'id': 'M'}, {})

        send_to_group = send_to_user
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': Sender())
    monkeypatch.setattr(callbacks.page_logs, 'log_outgoing', lambda *a, **k: None)
    monkeypatch.setattr(callbacks, '_send_locks', {})
    monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', False)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    for table in (callbacks._pending_suggest, callbacks._pending_tip_keys, state.waiting_rooms):
        table.clear()
    quota.refresh_ref('u:U1', 'msg_id', 'MSG_1')
    quota.refresh_ref('g:G1', 'msg_id', 'MSG_2')

    async def say(msg, kind='', game='', target='U1'):
        before, is_uid = len(out.sent), target[0] == 'U'
        if kind:
            callbacks.cb_match_event(target, is_uid, kind, game)
        callbacks.cb_send_text_message(target, is_uid, msg)
        for _ in range(30):
            await asyncio.sleep(0)
        return out.sent[before:]
    out.say = say
    yield out
    callbacks._pending_tip_keys.clear()
    state.waiting_rooms.clear()


@pytest.mark.parametrize('kind, game, msg, want', [
    ('unknown_meta', '', _NOT_IN_GAME, ['/帮助', '/游戏列表']),
    ('unknown_meta', '', '[错误] 未预料的元指令，您可以通过「/帮助」查看所有支持的元指令', ['/帮助', '/游戏列表']),
    ('unknown_game_name', '', '[错误] 创建失败：未知的游戏名，请通过「/游戏列表」查看游戏名称', ['/游戏列表', '/帮助']),
    ('', '', _AFK, ['帮助', '赛况']),
    ('', '', '您已进入挂机状态，等待时间将缩减至 30 秒，执行游戏指令可恢复至原状态', ['帮助', '赛况']),
    ('', '', '很遗憾，您被淘汰了，可以通过「/退出」以退出游戏', ['/退出']),
    ('', '', '[错误] 您已经被淘汰，无法执行游戏请求', ['/退出']),
    ('game_over_unrecorded', '漫漫长夜', _SOLO_OVER, ['/新游戏 漫漫长夜 单机', '/游戏列表']),
    ('game_over_unrecorded', '', _SOLO_OVER, ['/游戏列表']),
    # 不在计划里的消息都不带
    ('', '', '挂机状态已取消', []),
    ('', '', '您还未选择，要抓紧了，机会不等人', []),            # 玩家正要行动,建议会挡住操作
    ('', '', '您的手牌是 红桃A', []),
    ('unknown_game', '', '[错误] 未预料的游戏指令，您可以通过「帮助」（不带/号）查看所有支持的游戏指令', []),
    ('game_over_unrecorded', '漫漫长夜', _SOLO_OVER.replace('玩家数小于 2', '该游戏为非正式游戏'), []),
    ('game_over', '漫漫长夜', '游戏结束，公布分数：\n感谢诸位参与！\n\n游戏结果写入数据库成功：', []),
])
async def test_engine_dm_suggestions_by_scene(engine, kind, game, msg, want):
    (uid, _md, kwargs), = await engine.say(msg, kind, game)
    assert uid == 'U1' and _texts(kwargs) == want


async def test_engine_messages_to_a_group_never_carry_suggestions(engine):
    for kind, msg in (('unknown_meta', _NOT_IN_GAME), ('new_game', _NEW_ROOM), ('', _AFK), ('game_over_unrecorded', _SOLO_OVER)):
        for _gid, _md, kwargs in await engine.say(msg, kind, '漫漫长夜', target='G1'):
            assert 'suggest_prompt' not in kwargs


async def test_new_dm_room_and_the_notices_after_it_share_the_suggestions(engine, monkeypatch):
    """建房公告后紧跟着回复限制与头衔播报,建议都带上,免得被新消息顶掉;别人加入时的播报不带。"""
    monkeypatch.setattr(state, 'engine_request', SimpleNamespace(uid='U1'))
    monkeypatch.setattr(callbacks.titles, 'pick_equipped', lambda uid: {'name': '萌新', 'color': '蓝'})
    monkeypatch.setattr(callbacks.titles, 'join_notice', lambda title, player: '【萌新】加入游戏')
    sent = await engine.say(_NEW_ROOM, 'new_game', '漫漫长夜')
    assert [m.split('\n')[0][:12] for _u, m, _k in sent] == ['现在玩家可以通过私信我「', '## ⚠️ 私信回复限制'[:12], '【萌新】加入游戏']
    assert [_texts(k) for _u, _m, k in sent] == [_ROOM_PROMPTS] * 3

    quota.refresh_ref('u:U1', 'msg_id', 'MSG_3')
    joined = await engine.say('玩家 <@U2> 加入了游戏\n\n游戏名称：漫漫长夜', 'join_leave', '漫漫长夜')
    assert len(joined) == 2 and not any(_texts(k) for _u, _m, k in joined)


async def test_solo_game_picked_at_random_can_be_replayed_by_name(engine):
    """「/随机游戏 单机」选中的游戏只写在回执里,结算时照样给得出「/新游戏 X 单机」。"""
    await engine.say('随机游戏：漫漫长夜')
    await engine.say('游戏开始，您可以使用「帮助」命令（不带/号），查看可执行命令', 'game_started')
    (_u, _m, kwargs), = await engine.say(_SOLO_OVER, 'game_over_unrecorded')
    assert _texts(kwargs) == ['/新游戏 漫漫长夜 单机', '/游戏列表']
    assert [b['data'] for row in kwargs['buttons'] for b in row if b['type'] == 2] == ['/新游戏 漫漫长夜']


async def test_a_mark_is_used_by_the_next_message_only(engine):
    """分类标记只对紧随其后的那条有效,文本与图文消息都会取走,不会留给后面的消息。"""
    await engine.say(_NOT_IN_GAME, 'unknown_meta')
    (_u, _m, kwargs), = await engine.say('您的手牌是 红桃A')
    assert _texts(kwargs) == []

    callbacks.cb_match_event('U1', True, 'unknown_meta', '')
    callbacks.cb_send_image_message('U1', True, [], '图片没读出来')
    for _ in range(30):
        await asyncio.sleep(0)
    (_u, _m, kwargs), = await engine.say('您的手牌是 红桃A')
    assert _texts(kwargs) == []


@pytest.mark.parametrize('code, sends', [
    (40034011, 2),          # 建议不被接受:去掉建议,用同一条引用再发
    (40034128, 1),          # 回复次数用尽、频控、网络异常与建议无关,照原来的办法处理
    (40034100, 1),
    (-1, 1),
])
async def test_refused_dm_is_sent_again_without_suggestions(engine, code, sends):
    engine.results = [(False, {'code': code}, {})]
    sent = await engine.say(_AFK)
    assert len(sent) == sends and _texts(sent[0][2]) == ['帮助', '赛况']
    if sends == 2:
        assert sent[1] == ('U1', sent[0][1], {k: v for k, v in sent[0][2].items() if k != 'suggest_prompt'})


async def test_overlong_suggestion_is_left_out(engine):
    """游戏名长到指令超过 20 字时只去掉那一条,否则整条消息会被拒。"""
    (_u, _m, kwargs), = [s for s in await engine.say(_SOLO_OVER, 'game_over_unrecorded', '名字特别特别特别特别长的游戏')]
    assert _texts(kwargs) == ['/游戏列表']
