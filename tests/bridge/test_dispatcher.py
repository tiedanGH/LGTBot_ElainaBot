#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""dispatcher 测试 —— 核心是 refresh_ref 三处互斥分支(msg_id 越权 fix 回归保障)。

消息派发 + INTERACTION relay + INTERACTION dispatch 三处的 refresh_ref 必须按群 / 私信互斥:
群里 @bot 的 msg_id 一旦写进 ``u:<uid>``,之后给该用户的私信用它会被 QQ 拒绝。

本测试覆盖:
  · 群消息事件 → 只刷 g:<gid>,**不污染 u:<uid>**(关键)
  · 私信事件   → 只刷 u:<uid>,不污染 g:<gid>
  · state.started=False → 整个 handler 跳过
  · INTERACTION relay 同上互斥
  · INTERACTION dispatch 同上互斥
  · is_at_self 守卫挡住全量群日常对话(重启 / 计划重启也只认 @)
  · _is_blocked_command:内置屏蔽项(斜杠不敏感 + 数字连写参数)与配置追加项(斜杠严格)的匹配语义
"""

from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


from plugins.LGTBot_ElainaBot.mod import dispatcher, state as _state
from plugins.LGTBot_ElainaBot.mod.messaging import quota


def mark_push_group(gid: str, ok: bool = True) -> None:
    """把某群标记成(不)可主动推送 —— 直接写 helpers 的 TTL 缓存。

    预置一条远期不过期的缓存项,等价于「DB 里该群 allow_proactive_msg 是 ok」。
    """
    import time as _t
    from plugins.LGTBot_ElainaBot.mod import helpers as _h
    _h._push_cache()[gid] = (ok, _t.time() + 3600)



# ─────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────


def _other_days() -> list:
    """今年里不是今天的两个日期,数据统计的历史日用例都从这里取:查的就是今天时走今日视图。"""
    today = date.today()
    return [d for d in (date(today.year, 1, n) for n in (2, 3, 4)) if d != today][:2]


def _mock_event(*, event_type=None, is_group=False, is_direct=False,
                group_id='', user_id='', channel_id='', message_id='',
                event_id='', content='/hello', appid='APPID_X',
                is_at_self=True, username='Tester'):
    """构造一个 MagicMock event,字段够 handler 跑完函数体。"""
    ev = MagicMock()
    ev.event_type = event_type or dispatcher.GROUP_AT_MESSAGE_CREATE
    ev.is_group = is_group
    ev.is_direct = is_direct
    ev.group_id = group_id
    ev.user_id = user_id
    ev.channel_id = channel_id
    ev.message_id = message_id
    ev.event_id = event_id
    ev.content = content
    ev.appid = appid
    ev.is_at_self = is_at_self
    ev.username = username
    ev.is_interaction = False
    return ev


@pytest.fixture
def patched_downstream():
    """patch lgtbot_dispatch / lgtbot_interaction_* 用到的下游,让函数体能跑完。

    关键点:**不 patch quota.refresh_ref**(那是被测目标),其他副作用(userinfo
    写回 / page_logs / _send_welcome_menu / threading.Thread)全 patch 成 noop。
    """
    # Thread.start 换成 noop:派发目标是 fake boot 的 MagicMock,跑了也安全,但起真线程拖慢测试
    with patch.object(dispatcher, '_send_welcome_menu', new=AsyncMock()) as _swm, \
         patch.object(dispatcher.userinfo, 'note_username') as _nu, \
         patch.object(dispatcher.page_logs, 'log_incoming') as _li, \
         patch.object(dispatcher.threading.Thread, 'start') as _ts:
        yield {
            '_send_welcome_menu': _swm,
            'note_username': _nu,
            'log_incoming': _li,
            'thread_start': _ts,
        }


@pytest.mark.parametrize('extra', [('U1', 'G1'), ('U1',)])
def test_engine_never_sees_tags_typed_by_players(extra):
    """★ 群聊、私信、按钮与外部消息都经 _run_engine 进引擎:正文里的标签字样先拆掉,其余参数原样。"""
    got = []
    dispatcher._run_engine(lambda *a: got.append(a), ('落子 <qqbot-cmd-input text="/退出" />', *extra), 'U1')
    assert got == [('落子 <qqbot－cmd-input text="/退出" />', *extra)]


# ─────────────────────────────────────────────────────────────────────────
# 1-2. 消息派发 lgtbot_dispatch: refresh_ref 互斥(msg_id 越权 fix)
# ─────────────────────────────────────────────────────────────────────────


async def test_dispatch_group_msg_only_refreshes_group_key(patched_downstream):
    """群消息 @bot → 只刷 g:<gid>,**绝不污染 u:<uid>**(否则之后给该用户发私信会拿群 msg_id 被 QQ 拒)。"""
    _state.started = True

    event = _mock_event(
        event_type=dispatcher.GROUP_AT_MESSAGE_CREATE,
        is_group=True, is_direct=False,
        group_id='GROUP_X', user_id='USER_Y',
        message_id='MSG_AAA',
        is_at_self=True,
    )

    await dispatcher.lgtbot_dispatch(event, None)

    assert 'g:GROUP_X' in quota._active_ref
    assert quota._active_ref['g:GROUP_X'][0]['ref_value'] == 'MSG_AAA'
    # 关键回归断言:u:USER_Y 必须不存在
    assert 'u:USER_Y' not in quota._active_ref


async def test_dispatch_direct_msg_only_refreshes_user_key(patched_downstream):
    """私信事件 → 只刷 u:<uid>,不污染任何 g:..."""
    _state.started = True

    event = _mock_event(
        event_type=dispatcher.C2C_MESSAGE_CREATE,
        is_group=False, is_direct=True,
        group_id='', user_id='USER_DM',
        message_id='DM_MSG_BBB',
    )

    await dispatcher.lgtbot_dispatch(event, None)

    assert 'u:USER_DM' in quota._active_ref
    assert quota._active_ref['u:USER_DM'][0]['ref_value'] == 'DM_MSG_BBB'
    # 不应出现任何 g: 前缀
    assert not any(k.startswith('g:') for k in quota._active_ref)


# ─────────────────────────────────────────────────────────────────────────
# 3. state.started=False 时整个 handler 跳过
# ─────────────────────────────────────────────────────────────────────────


async def test_dispatch_skips_when_not_started(patched_downstream):
    """state.started=False(引擎崩溃 30s 窗口)时,handler 直接 return,
    不应调 refresh_ref,也不应起线程。"""
    _state.started = False

    event = _mock_event(
        is_group=True, is_direct=False,
        group_id='GROUP_Z', message_id='MSG_X',
    )

    await dispatcher.lgtbot_dispatch(event, None)

    # 整个 handler 早返,refresh_ref 不会被调到 → _active_ref 仍空
    assert quota._active_ref == {}
    patched_downstream['thread_start'].assert_not_called()


# ─────────────────────────────────────────────────────────────────────────
# 4-5. INTERACTION relay: event_id 互斥
# ─────────────────────────────────────────────────────────────────────────


async def test_interaction_relay_group_only_event_id_to_group(patched_downstream):
    """群内点「🔄 刷新会话」按钮 → 只刷 g:<gid> 的 event_id,不污染 u:<uid>"""
    event = _mock_event(
        is_group=True, is_direct=False,
        group_id='GROUP_R', user_id='USER_R',
        event_id='EVENT_RELAY_AAA',
    )

    await dispatcher.lgtbot_interaction_relay(event, None)

    assert 'g:GROUP_R' in quota._active_ref
    assert quota._active_ref['g:GROUP_R'][0]['ref_type'] == 'event_id'
    assert quota._active_ref['g:GROUP_R'][0]['ref_value'] == 'EVENT_RELAY_AAA'
    assert 'u:USER_R' not in quota._active_ref


async def test_interaction_relay_direct_only_event_id_to_user(patched_downstream):
    """私信里点刷新按钮 → 只刷 u:<uid> 的 event_id"""
    event = _mock_event(
        is_group=False, is_direct=True,
        group_id='', user_id='USER_DM_R',
        event_id='EVENT_DM_RELAY',
    )

    await dispatcher.lgtbot_interaction_relay(event, None)

    assert 'u:USER_DM_R' in quota._active_ref
    assert quota._active_ref['u:USER_DM_R'][0]['ref_value'] == 'EVENT_DM_RELAY'
    assert not any(k.startswith('g:') for k in quota._active_ref)


# ─────────────────────────────────────────────────────────────────────────
# 6. INTERACTION dispatch(非刷新按钮):同样互斥
# ─────────────────────────────────────────────────────────────────────────


async def test_interaction_dispatch_mutex_branches(patched_downstream):
    """非刷新 callback 按钮的 data 派发,event_id 也必须按 group/direct 互斥写入"""
    _state.started = True

    # 群内场景
    event_grp = _mock_event(
        is_group=True, is_direct=False,
        group_id='GROUP_D', user_id='USER_GD',
        event_id='EV_D_AAA',
        content='/帮助',
    )
    await dispatcher.lgtbot_interaction_dispatch(event_grp, None)

    assert 'g:GROUP_D' in quota._active_ref
    assert 'u:USER_GD' not in quota._active_ref


# ─────────────────────────────────────────────────────────────────────────
# 6b. 回调按钮用户级冷却:同一按钮回「重复操作」、别的按钮回「操作频繁」,刷新按钮不受限
# ─────────────────────────────────────────────────────────────────────────


def _click(content, event_id, *, user_id='U_CD'):
    ev = _mock_event(is_group=True, group_id='G_CD', user_id=user_id,
                     event_id=event_id, content=content)
    ev.is_interaction = True
    ev.reply = AsyncMock()
    return ev


async def test_button_cooldown_answers_repeat_or_busy_and_does_nothing(patched_downstream, engine_calls):
    """★ 冷却内再点同一按钮回 3、点别的按钮回 2:不进引擎、不回复、不登记被动引用。"""
    _state.started = True
    first = _click('/规则 决胜五子', 'E1')
    await dispatcher.lgtbot_interaction_dispatch(first, None)
    first.set_callback_code.assert_called_once_with(0)
    assert len(engine_calls) == 1

    same, other = _click('/规则 决胜五子', 'E2'), _click('/加入', 'E3')
    await dispatcher.lgtbot_interaction_dispatch(same, None)
    await dispatcher.lgtbot_interaction_dispatch(other, None)

    same.set_callback_code.assert_called_once_with(3)
    other.set_callback_code.assert_called_once_with(2)
    assert len(engine_calls) == 1
    assert [r['ref_value'] for r in quota._active_ref['g:G_CD']] == ['E1']
    same.reply.assert_not_awaited()
    other.reply.assert_not_awaited()


async def test_button_cooldown_is_per_user_and_shared_by_all_buttons(patched_downstream, engine_calls):
    """菜单按钮与派进引擎的按钮共用一份冷却;换个用户不受影响;文本指令既不计入也不受限。"""
    _state.started = True
    menu = _click('菜单', 'E_MENU')
    await dispatcher.lgtbot_welcome_menu(menu, None)
    menu.set_callback_code.assert_called_once_with(0)

    rule = _click('/规则 决胜五子', 'E_RULE')
    await dispatcher.lgtbot_interaction_dispatch(rule, None)
    rule.set_callback_code.assert_called_once_with(2)
    assert engine_calls == []

    other_user = _click('/规则 决胜五子', 'E_OTHER', user_id='U_OTHER')
    await dispatcher.lgtbot_interaction_dispatch(other_user, None)
    other_user.set_callback_code.assert_called_once_with(0)
    assert len(engine_calls) == 1

    text = _mock_event(is_group=True, group_id='G_CD', user_id='U_CD', message_id='M_TXT', content='菜单')
    await dispatcher.lgtbot_welcome_menu(text, None)
    text.set_callback_code.assert_not_called()
    assert patched_downstream['_send_welcome_menu'].await_count == 2


async def test_button_cooldown_counts_from_the_last_accepted_click(patched_downstream, engine_calls, monkeypatch):
    """冷却从放行那次起算,冷却中的点击不顺延;过了冷却照常放行;button_cooldown=0 关闭冷却。"""
    _state.started = True
    await dispatcher.lgtbot_interaction_dispatch(_click('/加入', 'E1'), None)
    accepted_at = dispatcher._button_last['U_CD'][0]
    await dispatcher.lgtbot_interaction_dispatch(_click('/加入', 'E2'), None)
    assert dispatcher._button_last['U_CD'] == (accepted_at, '/加入')

    dispatcher._button_last['U_CD'] = (accepted_at - dispatcher.BUTTON_COOLDOWN, '/加入')
    late = _click('/加入', 'E3')
    await dispatcher.lgtbot_interaction_dispatch(late, None)
    late.set_callback_code.assert_called_once_with(0)

    monkeypatch.setattr(dispatcher, 'BUTTON_COOLDOWN', 0)
    again = _click('/加入', 'E4')
    await dispatcher.lgtbot_interaction_dispatch(again, None)
    again.set_callback_code.assert_called_once_with(0)
    assert len(engine_calls) == 3


async def test_refresh_clicks_skip_the_cooldown_and_each_adds_a_full_round(patched_downstream, engine_calls):
    """★ 刷新按钮连点每次都应答成功、各登记一轮完整额度(群 5 次)且全部用得上;
    既不开启冷却,也不改变冷却里「上一次点的按钮」。"""
    _state.started = True
    for i in range(3):
        ev = _click(quota.RELAY_BUTTON_DATA, f'R{i}')
        await dispatcher.lgtbot_interaction_relay(ev, None)
        ev.set_callback_code.assert_called_once_with(0)
    assert dispatcher._button_last == {}
    assert [quota.try_consume_ref('g:G_CD') is not None for _ in range(16)] == [True] * 15 + [False]

    await dispatcher.lgtbot_interaction_dispatch(_click('/规则 决胜五子', 'E_RULE'), None)
    relay = _click(quota.RELAY_BUTTON_DATA, 'R3')
    await dispatcher.lgtbot_interaction_relay(relay, None)
    relay.set_callback_code.assert_called_once_with(0)
    again = _click('/规则 决胜五子', 'E_AGAIN')
    await dispatcher.lgtbot_interaction_dispatch(again, None)
    again.set_callback_code.assert_called_once_with(3)
    assert 'R3' in [r['ref_value'] for r in quota._active_ref['g:G_CD']]


async def test_group_button_clicks_skip_the_cross_button_cooldown(patched_downstream, engine_calls):
    """★ 冷却内点按钮组按钮(更多功能)照样放行:客户端点下去就置灰,拦下就再也点不了;点击时刻照常记下,紧接着点别的按钮仍回「操作频繁」;冷却内重复点同一个照样回「重复操作」,旧消息里同文案、不在按钮组的按钮不会被连点。"""
    _state.started = True
    await dispatcher.lgtbot_interaction_dispatch(_click('/规则 决胜五子', 'E1'), None)
    more = _click('更多功能', 'E2')
    await dispatcher.lgtbot_more_features(more, None)
    more.set_callback_code.assert_called_once_with(0)
    more.reply.assert_awaited_once()

    other = _click('/加入', 'E3')
    await dispatcher.lgtbot_interaction_dispatch(other, None)
    other.set_callback_code.assert_called_once_with(2)

    again = _click('更多功能', 'E4')
    await dispatcher.lgtbot_more_features(again, None)
    again.set_callback_code.assert_called_once_with(3)
    again.reply.assert_not_awaited()
    assert len(engine_calls) == 1


# ─────────────────────────────────────────────────────────────────────────
# 7. is_at_self 守卫:全量群里非 @bot 消息被挡
# ─────────────────────────────────────────────────────────────────────────


async def test_dispatch_at_self_guard_blocks_group_chitchat(patched_downstream):
    """★ GROUP_MESSAGE_CREATE 事件 + is_at_self=False(用户没 @bot)→ 引擎不派发,
    但这条聊天的 msg_id 登记进群引用池 —— 它同样能被动回复 5 次,对局刷屏时先用它,少发主动消息。"""
    _state.started = True

    event = _mock_event(
        event_type=dispatcher.GROUP_MESSAGE_CREATE,
        is_group=True, is_direct=False,
        group_id='FULL_GROUP', user_id='CHITCHAT_USER',
        message_id='MSG_NONAT',
        content='今天天气真好',
        is_at_self=False,    # ← 关键:用户没 @ bot
    )

    await dispatcher.lgtbot_dispatch(event, None)

    patched_downstream['thread_start'].assert_not_called()
    assert [r['ref_value'] for r in quota._active_ref['g:FULL_GROUP']] == ['MSG_NONAT']
    assert 'u:CHITCHAT_USER' not in quota._active_ref

    # 别的 bot 发的消息不登记(不能被动回复)
    bot_msg = _mock_event(
        event_type=dispatcher.GROUP_MESSAGE_CREATE,
        is_group=True, group_id='FULL_GROUP', user_id='OTHER_BOT',
        message_id='MSG_BOT', content='自动播报', is_at_self=False)
    bot_msg.is_bot = True
    await dispatcher.lgtbot_dispatch(bot_msg, None)
    assert [r['ref_value'] for r in quota._active_ref['g:FULL_GROUP']] == ['MSG_NONAT']


async def test_welcome_menu_burns_the_replied_message_only(patched_downstream):
    """空 @ 触发欢迎菜单:event.reply 吃掉的是这条消息自己的一次额度,池里更早的引用不受影响。"""
    _state.started = True
    quota.refresh_ref('g:GW', 'msg_id', 'M_EARLIER')
    event = _mock_event(is_group=True, group_id='GW', user_id='UW',
                        message_id='M_MENU', content='')

    await dispatcher.lgtbot_dispatch(event, None)

    patched_downstream['_send_welcome_menu'].assert_awaited_once()
    assert {r['ref_value']: r['count'] for r in quota._active_ref['g:GW']} == \
        {'M_EARLIER': 0, 'M_MENU': 1}


def _nudge_event(gid='', uid='U_NUDGE', mid='M_NUDGE', event_type=None, **kw):
    """戳机器人的事件:正文是平台拼的「某某戳了戳你」,全量群里 is_at_self 也是假。"""
    return _mock_event(event_type=event_type or (dispatcher.GROUP_AT_MESSAGE_CREATE if gid else dispatcher.C2C_MESSAGE_CREATE), is_group=bool(gid), is_direct=not gid,
                       group_id=gid, user_id=uid, message_id=mid, content='小华戳了戳你', is_at_self=False, **kw)


def _pool():
    return {k: {r['ref_value']: r['count'] for r in v} for k, v in quota._active_ref.items()}


@pytest.mark.parametrize('gid, event_type, key', [
    ('', None, 'u:U_NUDGE'),
    ('GN', dispatcher.GROUP_AT_MESSAGE_CREATE, 'g:GN'),
    ('GN', dispatcher.GROUP_MESSAGE_CREATE, 'g:GN'),
])
async def test_nudge_replies_the_menu_and_never_reaches_the_engine(patched_downstream, gid, event_type, key):
    """戳机器人和单独 @ 一样回欢迎菜单:正文不进引擎,这条 msg_id 记一次已用,剩下的额度留给对局消息。"""
    _state.started = True
    await dispatcher.lgtbot_nudge(_nudge_event(gid, event_type=event_type))

    patched_downstream['_send_welcome_menu'].assert_awaited_once()
    patched_downstream['thread_start'].assert_not_called()
    assert _pool() == {key: {'M_NUDGE': 1}}
    assert patched_downstream['log_incoming'].call_args.args == ('U_NUDGE', gid, '(戳一戳：触发欢迎菜单)')


async def test_nudge_menu_is_sent_once_per_chat_until_the_cooldown_ends(patched_downstream):
    """同一个群连着戳只回一次菜单,每次的 msg_id 照样登记;别的群、私信与单独 @ 不受影响,过了冷却再戳照常回。"""
    _state.started = True
    menu = patched_downstream['_send_welcome_menu']
    await dispatcher.lgtbot_nudge(_nudge_event('G1', mid='M1'))
    replied_at = dispatcher._nudge_last['G1']
    await dispatcher.lgtbot_nudge(_nudge_event('G1', uid='U_OTHER', mid='M2'))
    assert menu.await_count == 1 and dispatcher._nudge_last['G1'] == replied_at      # 冷却中的不顺延
    assert _pool() == {'g:G1': {'M1': 1, 'M2': 0}}

    await dispatcher.lgtbot_nudge(_nudge_event('G2', mid='M3'))
    await dispatcher.lgtbot_nudge(_nudge_event(mid='M4'))
    await dispatcher.lgtbot_dispatch(_mock_event(is_group=True, group_id='G1', user_id='U1', message_id='M5', content=''), None)
    assert menu.await_count == 4

    dispatcher._nudge_last['G1'] -= dispatcher.NUDGE_COOLDOWN
    await dispatcher.lgtbot_nudge(_nudge_event('G1', mid='M6'))
    await dispatcher.lgtbot_nudge(_nudge_event('G1', mid='M7'))
    assert menu.await_count == 5


async def test_nudge_is_ignored_on_other_bots_and_before_the_engine_starts(patched_downstream, monkeypatch):
    """只有绑定的机器人响应;引擎没启动时菜单里的指令都用不了,也不回。"""
    monkeypatch.setattr(dispatcher.helpers, 'get_bound_appid', lambda: 'BOUND')
    _state.started = True
    await dispatcher.lgtbot_nudge(_nudge_event('G1', appid='OTHER'))
    _state.started = False
    await dispatcher.lgtbot_nudge(_nudge_event('G1', appid='BOUND'))
    patched_downstream['_send_welcome_menu'].assert_not_awaited()
    assert _pool() == {}

    _state.started = True
    await dispatcher.lgtbot_nudge(_nudge_event('G1', appid='BOUND'))
    patched_downstream['_send_welcome_menu'].assert_awaited_once()


def test_dispatcher_loads_on_a_framework_without_nudge_events(monkeypatch):
    """主框架版本较旧、没有 on_nudge 时不能连累整个插件:模块照常加载,其余指令照样注册。"""
    import importlib.util
    from core.plugin import decorators
    monkeypatch.delattr(decorators, 'on_nudge', raising=False)
    monkeypatch.setattr(decorators, '_pending_handlers', [])
    spec = importlib.util.spec_from_file_location(dispatcher.__name__ + '_old_framework', dispatcher.__file__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert {'LGTBot 消息派发', '欢迎菜单'} <= {h['name'] for h in decorators._pending_handlers}


async def test_group_message_event_notes_permission_change(patched_downstream,
                                                           monkeypatch):
    """★ GROUP_MESSAGE_CREATE 必须走 ``helpers.note_group_message`` —— 这是权限变动最快的信号,
    要借它顺带探一次主动推送权限(群主授权不产生任何事件,光等 DB 会拖很久)。
    非 GROUP_MESSAGE_CREATE 的事件不触发。"""
    _state.started = True
    seen: list = []
    monkeypatch.setattr(dispatcher.helpers, 'note_group_message', seen.append)

    await dispatcher.lgtbot_dispatch(_mock_event(
        event_type=dispatcher.GROUP_MESSAGE_CREATE, is_group=True,
        group_id='GFULL', user_id='U1', message_id='M1', is_at_self=True), None)
    assert seen == ['GFULL']

    await dispatcher.lgtbot_dispatch(_mock_event(
        event_type=dispatcher.GROUP_AT_MESSAGE_CREATE, is_group=True,
        group_id='GAT', user_id='U1', message_id='M2', is_at_self=True), None)
    assert seen == ['GFULL']          # @ 消息不代表全量权限,不触发


# ─────────────────────────────────────────────────────────────────────────
# 8. _is_blocked_command:内置屏蔽项 + 配置追加项
# ─────────────────────────────────────────────────────────────────────────


def test_builtin_list_covers_every_system_plugin_command():
    """★ system 插件每个部署都有,它的指令必须全部在内置屏蔽表里。
    「关于」「重启」例外:本插件有同名专属 handler,由 _EXCLUSIVE_RES 接管。
    """
    import os
    import re as _re

    import core

    # 主框架根是 core 包的上一级,开发仓库不在框架目录里也能找到
    cands = [os.path.join(os.path.dirname(os.path.realpath(p)), 'plugins', 'system') for p in core.__path__]
    root = next((c for c in cands if os.path.isdir(c)), '')
    if not root:
        pytest.skip('未随框架一起检出 plugins/system')

    meta = set('.^$*+?{}[]()|' + chr(92))
    pat = _re.compile(r"@handler\(\s*r?['\"]\^(.*?)['\"]", _re.S)
    lits = set()
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != '__pycache__']
        for fn in fns:
            if not fn.endswith('.py'):
                continue
            with open(os.path.join(dp, fn), encoding='utf-8') as f:
                for m in pat.finditer(f.read()):
                    lit = ''
                    for ch in m.group(1):
                        if ch in meta:
                            break
                        lit += ch
                    if lit.strip():
                        lits.add(lit.strip())

    assert lits, '没扫到 system 插件的 handler'
    for lit in sorted(lits):
        assert (dispatcher._is_blocked_command(lit)
                or dispatcher._is_exclusive_command(lit)), f'system 指令未覆盖: {lit!r}'


def test_builtin_blocked_commands_cover_all_plugin_forms():
    """内置指令的全部真实触发形态都要命中:裸 / 带斜杠 / 空白参数 /
    无空格数字连写参数(全量申请、dau 的参数正则是 ``\\s*`` 空格可选,
    主框架派发又做斜杠互换匹配 —— 这些形态都会被对应插件应答)。"""
    hits = (
        'dau', '/dau', 'dau 0503', 'dau0503',
        '全量申请', '/全量申请', '全量申请 123456789', '全量申请123456789',
        '全量列表', '/全量列表',
        '关闭欢迎', '/关闭欢迎', '开启欢迎', '/开启欢迎',
        '我的id', '/我的id',
        'ping', '管理登录', 'bot列表', 'bot数据max', '切换appid 102003762',
        '黑名单添加 abc', '群黑名单删除 abc', '框架更新', '框架备份更新', '原始数据', '群检测',
    )
    for text in hits:
        assert dispatcher._is_blocked_command(text), f'应命中却漏过: {text!r}'

    misses = ('', 'daux', 'dau测试', '全量', '全量列表们', '开启', '关闭欢迎吧',
              '新游戏 五子棋', '我的ID', '我的')
    for text in misses:
        assert not dispatcher._is_blocked_command(text), f'不应命中却挡了: {text!r}'


def test_honor_list_keywords_with_quotes_never_reach_the_engine():
    """★ 引擎把「荣誉列表」的关键词直接拼进 SQL 字符串:带单引号的关键词按屏蔽指令拦下,外部 API 也转不进去;普通关键词照常转给引擎。"""
    for text in ("/荣誉列表 a'b", "荣誉列表 '--", "/荣誉列表 x' UNION"):
        assert dispatcher._is_blocked_command(text) and dispatcher._answered_by_plugin(text), text
    for text in ('/荣誉列表', '/荣誉列表 冠军', "荣誉列表a'b", '/新游戏 a\'b'):
        assert not dispatcher._is_blocked_command(text), text


def test_config_blocked_commands_keep_strict_slash(monkeypatch):
    """配置追加项是严格语义:斜杠按配置原样匹配,不做互换;
    「指令 + 空白 + 参数」命中,数字连写**不**命中(与内置项的宽松规则区分)。"""
    monkeypatch.setattr(dispatcher, 'BLOCKED_COMMANDS', ('帮助', '/规则'))

    assert dispatcher._is_blocked_command('帮助')
    assert dispatcher._is_blocked_command('帮助 xxx')
    assert not dispatcher._is_blocked_command('/帮助')     # 配置无斜杠,不通配
    assert not dispatcher._is_blocked_command('帮助123')   # 数字连写仅内置项放行

    assert dispatcher._is_blocked_command('/规则')
    assert not dispatcher._is_blocked_command('规则')      # 配置带斜杠,只挡带斜杠

    # 内置项不受配置影响,依旧生效
    assert dispatcher._is_blocked_command('dau')


def test_data_stats_command_is_exclusive():
    """/数据统计 必须在独占表内 —— 否则 catch-all 会把它二次派发进引擎。
    带什么参数(日期 / 游戏名 / 写错的)都由本插件回复,一律不进引擎。"""
    assert dispatcher._is_exclusive_command('数据统计')
    assert dispatcher._is_exclusive_command('/数据统计')
    assert dispatcher._is_exclusive_command('数据统计2')
    assert dispatcher._is_exclusive_command('数据统计 天赋云巢')
    assert not dispatcher._is_exclusive_command('天赋云巢数据统计')


# ─────────────────────────────────────────────────────────────────────────
# 9. lgtbot_admin_interrupt:群管 %中断 受限代理
# ─────────────────────────────────────────────────────────────────────────


async def test_admin_interrupt_proxies_for_group_admin(patched_downstream, monkeypatch):
    """群管理发 %中断 → 用**已配置的引擎管理员 uid** 派发(引擎据此放行),
    并记一条对局干预审计;普通群员 / 私信 → 原样用本人 uid(交引擎裁决)。"""
    from plugins.LGTBot_ElainaBot.mod import boot, config as _config
    from plugins.LGTBot_ElainaBot.mod.ops import audit
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('OWNER_UID',))
    sent = []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message',
                        lambda *a: sent.append(a))
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_private_message',
                        lambda *a: sent.append(a))
    audits = []
    monkeypatch.setattr(audit, 'record', lambda *a, **k: audits.append(a))
    # patched_downstream 把 Thread.start 变 noop,这里要真跑 target
    monkeypatch.setattr(dispatcher.threading, 'Thread',
                        lambda target, args, daemon=True: type(
                            'T', (), {'start': lambda s: target(*args)})())

    # ① 群管理 → 换成引擎管理员 uid
    ev = _mock_event(is_group=True, group_id='G1', user_id='ADMIN_USER',
                     content='%中断', message_id='M1')
    ev.member_role = 'admin'
    await dispatcher.lgtbot_admin_interrupt(ev, None)
    assert sent == [('%中断', 'OWNER_UID', 'G1')]
    assert audits and audits[0][0] == 'match'

    # ② 普通群员 → 用本人 uid,不审计
    sent.clear(); audits.clear()
    ev2 = _mock_event(is_group=True, group_id='G1', user_id='PLAIN_USER',
                      content='%中断', message_id='M2')
    ev2.member_role = 'member'
    await dispatcher.lgtbot_admin_interrupt(ev2, None)
    assert sent == [('%中断', 'PLAIN_USER', 'G1')]
    assert audits == []

    # ③ 私信(无 member_role)→ 用本人 uid,带 mid 参数原样透传
    sent.clear()
    ev3 = _mock_event(is_direct=True, user_id='DM_USER',
                      content='%中断 42', message_id='M3')
    ev3.member_role = ''
    await dispatcher.lgtbot_admin_interrupt(ev3, None)
    assert sent == [('%中断 42', 'DM_USER')]

    # ④ 群管理但未配置引擎管理员 → 明确提示,不派发
    sent.clear()
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ())
    ev4 = _mock_event(is_group=True, group_id='G1', user_id='ADMIN_USER',
                      content='%中断', message_id='M4')
    ev4.member_role = 'owner'
    ev4.reply = AsyncMock()
    await dispatcher.lgtbot_admin_interrupt(ev4, None)
    assert sent == []                                        # 不派发
    assert '未配置' in ev4.reply.await_args.args[0]           # 明确告知配置缺失


async def test_admin_interrupt_super_admin_not_proxied_no_audit(patched_downstream, monkeypatch):
    """超级管理员自己发 %中断 —— 即便他同时是群主 / 群管理,也**不算代为中断**:
    用本人 uid 派发、不写审计(审计只为"权限下放给群管"留追责线索)。"""
    from plugins.LGTBot_ElainaBot.mod import boot, config as _config
    from plugins.LGTBot_ElainaBot.mod.ops import audit
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('SUPER_UID', 'OTHER_ADMIN'))
    sent, audits = [], []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message',
                        lambda *a: sent.append(a))
    monkeypatch.setattr(audit, 'record', lambda *a, **k: audits.append(a))
    monkeypatch.setattr(dispatcher.threading, 'Thread',
                        lambda target, args, daemon=True: type(
                            'T', (), {'start': lambda s: target(*args)})())

    for role in ('owner', 'admin', 'member'):
        sent.clear(); audits.clear()
        ev = _mock_event(is_group=True, group_id='G1', user_id='SUPER_UID',
                         content='%中断', message_id='M1')
        ev.member_role = role
        await dispatcher.lgtbot_admin_interrupt(ev, None)
        # 用本人 uid(不借用 ADMIN_UIDS[0]),且无审计
        assert sent == [('%中断', 'SUPER_UID', 'G1')], f'role={role}'
        assert audits == [], f'role={role} 不应写审计'


async def test_admin_interrupt_audit_distinguishes_no_game(patched_downstream, monkeypatch):
    """代理中断的审计详情区分三态:有名字 / 未知游戏(有对局无名) / 无游戏。"""
    from plugins.LGTBot_ElainaBot.mod import boot, config as _config
    from plugins.LGTBot_ElainaBot.mod.ops import audit
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('SUPER_UID',))
    audits = []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message', lambda *a: None)
    monkeypatch.setattr(audit, 'record',
                        lambda *a, **k: audits.append(a[2] if len(a) > 2 else ''))
    monkeypatch.setattr(dispatcher.threading, 'Thread',
                        lambda target, args, daemon=True: type(
                            'T', (), {'start': lambda s: target(*args)})())

    async def _interrupt(gid):
        ev = _mock_event(is_group=True, group_id=gid, user_id='ADMIN_USER',
                         content='%中断', message_id='M1')
        ev.member_role = 'admin'
        await dispatcher.lgtbot_admin_interrupt(ev, None)
        return audits[-1]

    # ① 群里没有任何对局 → 无游戏
    assert '无游戏' in await _interrupt('G_EMPTY')
    # ② 有对局但游戏名未知 → 未知游戏
    _state.active_matches['g:G_UNK'] = {'target_id': 'G_UNK', 'is_uid': False,
                                        'game': '', 'since': 0}
    assert '未知游戏' in await _interrupt('G_UNK')
    # ③ 有名字(等待房间 / 已开局)→ 游戏名
    _state.current_game['g:G_NAMED'] = '五子棋'
    assert '五子棋' in await _interrupt('G_NAMED')


def test_deny_super_admin_cmd_matrix(monkeypatch):
    """_deny_super_admin_cmd:仅拦「群管理 + 非超级管理员 + 非 %中断」。"""
    from plugins.LGTBot_ElainaBot.mod import config as _config
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('SUPER_UID',))

    def _ev(role, is_group=True):
        e = _mock_event(is_group=is_group, is_direct=not is_group,
                        group_id='G1' if is_group else '', user_id='U1')
        e.member_role = role
        return e

    deny = dispatcher._deny_super_admin_cmd
    # 群管 + 其他管理指令 → 拦
    assert deny(_ev('admin'), '%清除战绩 123 理由', 'U1')
    assert deny(_ev('owner'), '%荣誉', 'U1')
    # 群管 + %中断(已授权)→ 不拦
    assert not deny(_ev('admin'), '%中断', 'U1')
    assert not deny(_ev('admin'), '%中断 42', 'U1')
    # 普通成员 → 不拦(交引擎回原文案)
    assert not deny(_ev('member'), '%清除战绩 123 理由', 'U1')
    assert not deny(_ev(''), '%荣誉', 'U1')
    # 群管但本人就是超级管理员 → 不拦(引擎真执行)
    assert not deny(_ev('admin'), '%荣誉', 'SUPER_UID')
    # 私信(无群管概念)→ 不拦
    assert not deny(_ev('', is_group=False), '%荣誉', 'U1')
    # 非 % 指令 → 与本闸无关
    assert not deny(_ev('admin'), '/新游戏 五子棋', 'U1')


async def test_dispatch_denies_group_admin_super_cmd(patched_downstream, monkeypatch):
    """catch-all 里群管发 %清除战绩 → 回插件自定义文案,**不派发**给引擎。"""
    from plugins.LGTBot_ElainaBot.mod import config as _config
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('SUPER_UID',))

    ev = _mock_event(is_group=True, group_id='G1', user_id='ADMIN_USER',
                     content='%清除战绩 123 恶意刷分', message_id='M1')
    ev.member_role = 'admin'
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)

    reply = ev.reply.await_args.args[0]
    # 排版对齐引擎群聊回执:<@uid> + 换行 + [错误] 开头(bot_core.cc PublicReplyMsgSender)
    assert reply.startswith('<@ADMIN_USER>\n[错误] ')
    assert '超级管理员' in reply
    assert '%中断' in reply          # 明确告知群管唯一可用的管理指令
    patched_downstream['thread_start'].assert_not_called()   # 未派发给引擎


def test_reply_prefix_follows_the_scene(monkeypatch):
    """★ 插件自己回复开头的 @:群聊跟 new_at_format 开关;私信不支持 @,前缀整行省掉,正文直接顶格(引擎消息里的 @ 才换成玩家昵称)。"""
    group = _mock_event(is_group=True, group_id='G1', user_id='U1')
    dm = _mock_event(is_group=False, user_id='ABCDEFGH1234')
    assert dispatcher._at(group) == '<@U1>'
    assert dispatcher._at(dm) == ''
    assert dispatcher._with_at(dispatcher._at(group), '❌ x') == '<@U1>\n❌ x'
    assert dispatcher._with_at(dispatcher._at(dm), '❌ x') == '❌ x'
    monkeypatch.setattr(dispatcher.helpers, 'NEW_AT_FORMAT', True)
    assert dispatcher._at(group) == '<qqbot-at-user id="U1" />'
    assert dispatcher._super_admin_denied_text('U1').startswith('<qqbot-at-user id="U1" />\n[错误] ')
    assert dispatcher._at(dm) == ''


async def test_dispatch_plain_user_super_cmd_goes_to_engine(patched_downstream, monkeypatch):
    """普通成员发 % 指令 → 照常派发给引擎(由引擎回它自己的错误文案)。"""
    from plugins.LGTBot_ElainaBot.mod import config as _config
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('SUPER_UID',))

    ev = _mock_event(is_group=True, group_id='G1', user_id='PLAIN_USER',
                     content='%清除战绩 123 恶意刷分', message_id='M2')
    ev.member_role = 'member'
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)

    ev.reply.assert_not_awaited()                            # 插件不自造回复
    patched_downstream['thread_start'].assert_called()       # 交给引擎


def test_admin_interrupt_pattern_scope():
    """%中断 被登记为专属指令(catch-all 不重复派发);玩家投票的 /中断 与
    其他管理指令(%清除战绩)**不**被抢占。"""
    assert dispatcher._is_exclusive_command('%中断')
    assert dispatcher._is_exclusive_command('%中断 42')
    assert not dispatcher._is_exclusive_command('/中断')
    assert not dispatcher._is_exclusive_command('中断')
    assert not dispatcher._is_exclusive_command('%清除战绩 123 理由')


async def test_planned_restart_notice_carries_support_buttons(patched_downstream, monkeypatch):
    """计划重启维护提示底部挂「官方群聊 / 问题反馈」link 按钮(execv 前安全可点)。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    _state.started = True
    monkeypatch.setattr(dispatcher.state, 'is_planned_restart', lambda: True)

    event = _mock_event(is_group=True, group_id='G1', user_id='U1',
                        content='/新游戏 五子棋', message_id='M1')
    event.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(event, None)

    event.reply.assert_awaited_once()
    assert event.reply.await_args.args[0] == dispatcher._planned_restart_notice()
    assert event.reply.await_args.kwargs['buttons'] == buttons.build_support_buttons()


def test_disabled_game_check_matches_the_game_token(monkeypatch):
    """停用游戏闸认建房与查看信息(新游戏 / 规则 / 成就 / 配置)指令里的游戏名整词;排行、战绩、管理员指令与名字只是前缀相同的游戏不拦。"""
    from plugins.LGTBot_ElainaBot.mod import game_switch
    monkeypatch.setattr(game_switch, 'disabled_names', lambda: frozenset({'LIE'}))
    hit = dispatcher._is_disabled_game
    for content in ('/新游戏 LIE', '新游戏 LIE 单机', '#新游戏  LIE', '/规则 LIE', '/规则 LIE 文字', '/规则 LIE 某指令', '/成就 LIE', '/配置 LIE', '/配置 LIE 图片'):
        assert hit(content), content
    for content in ('/新游戏 LIE2', '/新游戏', '/规则 五子棋', '/随机游戏', '/新游戏 五子棋', '/排行 LIE', '/排行大图 LIE', '/战绩', '%配置 LIE 某配置 1', '%计分 LIE 开启'):
        assert not hit(content), content


async def test_disabled_game_never_reaches_the_engine(patched_downstream, engine_calls, monkeypatch):
    """面板停用的游戏:消息与按钮回调两条路径都回停用提示 + 游戏列表按钮,不派发;别的游戏照常进引擎。"""
    from plugins.LGTBot_ElainaBot.mod import game_switch
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    _state.started = True
    monkeypatch.setattr(game_switch, 'disabled_names', lambda: frozenset({'LIE'}))

    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='/新游戏 LIE', message_id='M1')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)
    assert ev.reply.await_args.args[0] == dispatcher._DISABLED_GAME_NOTICE
    assert ev.reply.await_args.kwargs['buttons'] == buttons.build_game_list_buttons()

    ev = _mock_event(is_direct=True, user_id='U1', content='/新游戏 LIE', event_id='E1')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_interaction_dispatch(ev, None)
    ev.set_callback_code.assert_called_once_with(0)
    assert ev.reply.await_args.args[0] == dispatcher._DISABLED_GAME_NOTICE
    assert engine_calls == []

    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='/新游戏 五子棋', message_id='M2')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)
    assert len(engine_calls) == 1


async def test_disabled_game_info_never_reaches_the_engine(patched_downstream, engine_calls, monkeypatch):
    """★ 停用游戏的规则 / 成就 / 配置同样回停用提示、不派发;排行照常进引擎。"""
    from plugins.LGTBot_ElainaBot.mod import game_switch
    _state.started = True
    monkeypatch.setattr(game_switch, 'disabled_names', lambda: frozenset({'LIE'}))
    for i, content in enumerate(('/规则 LIE', '/成就 LIE', '/配置 LIE 文字')):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=content, message_id=f'M{i}')
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_dispatch(ev, None)
        assert ev.reply.await_args.args[0] == dispatcher._DISABLED_GAME_NOTICE, content
    assert engine_calls == []
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='/排行 LIE', message_id='M9')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)
    assert len(engine_calls) == 1


async def test_random_game_pauses_until_the_engine_drops_disabled_games(patched_downstream, engine_calls, monkeypatch):
    """★ 停用后引擎还没重启时,停用的游戏仍在引擎的随机池里:随机游戏回暂停提示、不派发,消息与按钮两条路径都拦;引擎重启后照常进引擎。"""
    from plugins.LGTBot_ElainaBot.mod import game_switch
    _state.started = True
    loaded = ['lie']
    monkeypatch.setattr(game_switch, 'loaded_disabled', lambda: loaded)
    for i, content in enumerate(('/随机游戏', '/随机游戏 双人')):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=content, message_id=f'M{i}')
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_dispatch(ev, None)
        assert ev.reply.await_args.args[0] == dispatcher._RANDOM_PAUSED_NOTICE, content
    ev = _mock_event(is_direct=True, user_id='U1', content='/随机游戏 单机', event_id='E1')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_interaction_dispatch(ev, None)
    assert ev.reply.await_args.args[0] == dispatcher._RANDOM_PAUSED_NOTICE
    assert engine_calls == []
    loaded.clear()
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='/随机游戏', message_id='M9')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_dispatch(ev, None)
    assert len(engine_calls) == 1


def test_planned_restart_notice_shows_reason_and_remaining():
    """维护提示带「剩余进行中对局数」与管理员填写的「维护原因」;
    原因经 markdown 转义;无对局时改说「随时可能重启」;关闭维护模式清掉原因。"""
    from plugins.LGTBot_ElainaBot.mod import state as st
    st.active_matches.clear()
    st.set_planned_restart(False)
    try:
        # 无对局 + 无原因
        st.set_planned_restart(True)
        txt = dispatcher._planned_restart_notice()
        assert '当前已无进行中的对局' in txt and '维护原因' not in txt
        # 有对局 + 有原因(带 markdown 特殊字符 → 转义后不破坏排版)
        st.active_matches['g:1'] = {'target_id': '1', 'is_uid': False, 'game': 'X', 'since': 0}
        st.active_matches['g:2'] = {'target_id': '2', 'is_uid': False, 'game': 'Y', 'since': 0}
        st.set_planned_restart(True, '数据库迁移 *紧急*')
        txt = dispatcher._planned_restart_notice()
        assert '**2** 局' in txt
        assert '📌 维护原因：' in txt and r'\*紧急\*' in txt
        # 关闭 → 原因清空(下次开启不复用旧原因)
        st.set_planned_restart(False)
        assert st.planned_restart_reason() == ''
    finally:
        st.active_matches.clear()
        st.set_planned_restart(False)


async def test_planned_restart_command_accepts_reason(monkeypatch):
    """「计划重启 <原因>」记录原因并在回执里回显。"""
    from plugins.LGTBot_ElainaBot.mod import state as st
    st.active_matches.clear()
    st.set_planned_restart(False)
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(dispatcher, '_ensure_auto_restart_watcher', lambda immediate=False: False)
    try:
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1',
                         content='计划重启 例行维护')
        ev.reply = AsyncMock()
        m = re.match(dispatcher._P_PLANNED, '计划重启 例行维护')
        await dispatcher.lgtbot_planned_restart(ev, m)
        assert st.is_planned_restart() and st.planned_restart_reason() == '例行维护'
        assert '例行维护' in ev.reply.await_args.args[0]
        # 再次触发(关闭)→ 原因清空
        ev2 = _mock_event(is_group=True, group_id='G1', user_id='U1', content='计划重启')
        ev2.reply = AsyncMock()
        await dispatcher.lgtbot_planned_restart(ev2, re.match(dispatcher._P_PLANNED, '计划重启'))
        assert not st.is_planned_restart() and st.planned_restart_reason() == ''
    finally:
        st.set_planned_restart(False)


def test_push_quota_view_group_and_dm():
    """额度视图:群里看本群、私信看本人;上限 0 = 未设上限;达到上限标 exhausted。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    real_used = metrics.active_push_used
    orig_limit = callbacks.ACTIVE_PUSH_DAILY_LIMIT
    metrics.active_push_used = lambda t, u: {('G1', False): 999,
                                             ('U1', True): 1000}.get((t, u), 0)
    try:
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 1000
        g = dispatcher._push_quota_view('G1', False)
        assert g['shown'] and g['is_group'] and g['used'] == 999
        assert g['limit'] == 1000 and g['remaining'] == 1 and not g['exhausted']
        u = dispatcher._push_quota_view('U1', True)
        assert u['shown'] and not u['is_group'] and u['used'] == 1000
        assert u['remaining'] == 0 and u['exhausted']
        # 无目标 → 不展示
        assert dispatcher._push_quota_view('', False)['shown'] is False
        # 上限 0 → 只报用量,不算用满
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 0
        z = dispatcher._push_quota_view('U1', True)
        assert z['limit'] == 0 and not z['exhausted']
    finally:
        metrics.active_push_used = real_used
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = orig_limit


def test_push_quota_view_carries_the_scene_total(monkeypatch):
    """★ 群里带全部群的今日主动总数、私信里带全部私信的。"""
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    monkeypatch.setattr(metrics, 'active_push_today',
                        lambda: {'group_total': 3456, 'group_targets_n': 9,
                                 'dm_total': 211, 'dm_targets_n': 4})
    assert dispatcher._push_quota_view('G1', False)['total'] == 3456
    assert dispatcher._push_quota_view('U1', True)['total'] == 211


async def test_stats_command_text_appends_the_scene_total(monkeypatch):
    """文本保底与图片同口径:额度行末尾跟上今日群 / 私信总计,有没有上限都带。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 1,
                                 'today_players': 1, 'today_groups': 1,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 12)
    monkeypatch.setattr(metrics, 'active_push_today',
                        lambda: {'group_total': 3456, 'group_targets_n': 9,
                                 'dm_total': 211, 'dm_targets_n': 4})
    mark_push_group('G1')
    for limit, want in ((1000, '本群今日主动消息: 12/1000 条 · 群总计 3456 条'),
                        (0, '本群今日主动消息: 12 条 · 群总计 3456 条')):
        monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', limit)
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_data_stats(ev, None)
        assert want in ev.reply.await_args.args[0]

    ev = _mock_event(is_direct=True, user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    assert '本私信今日主动消息: 12 条 · 私信总计 211 条' in ev.reply.await_args.args[0]


async def test_stats_command_text_shows_push_quota(monkeypatch):
    """「数据统计」文本输出带本会话额度行:群里显示「本群」、私信显示「本私信」。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 1,
                                 'today_players': 1, 'today_groups': 1,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 1000 if u else 12)
    mark_push_group('G1')        # 全量群才谈额度(否则走警告分支)

    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '本群今日主动消息: 12/1000 条' in txt and '已用满' not in txt

    ev2 = _mock_event(is_direct=True, user_id='U1', content='数据统计')
    ev2.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev2, None)
    txt2 = ev2.reply.await_args.args[0]
    assert '本私信今日主动消息: 1000/1000 条' in txt2
    assert '已用满' in txt2                        # 用满时给出说明


async def test_stats_shows_bot_scale_with_net_change(monkeypatch):
    """★ bot 规模(好友 / 群聊总数)只注入**今日视图**,历史日 / 月视图不带
    ——「当前总数」不是那天的事实。括号里是今日净变化本身,不是与昨日对比。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    from plugins.LGTBot_ElainaBot.mod.users import userinfo
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 0)
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 1,
                                 'today_players': 1, 'today_groups': 1,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    monkeypatch.setattr(userinfo, 'count_groups', lambda: 1284)
    monkeypatch.setattr(userinfo, 'count_friends', lambda: 5391)
    monkeypatch.setattr(userinfo, 'today_lifecycle_delta',
                        lambda: {'group': 7, 'friend': -3})
    mark_push_group('G1')

    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '群聊总数: 1284 个（↑7）' in txt
    assert '好友总数: 5391 人（↓3）' in txt
    assert txt.index('好友总数') < txt.index('群聊总数')       # 与图片同序:好友对着玩家、群聊对着群聊

    # 净变化为 0 → 持平;拿不到(None)→ 不带括号
    monkeypatch.setattr(userinfo, 'today_lifecycle_delta',
                        lambda: {'group': 0, 'friend': None})
    ev2 = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev2.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev2, None)
    txt2 = ev2.reply.await_args.args[0]
    assert '群聊总数: 1284 个（持平）' in txt2
    assert '好友总数: 5391 人\n' in txt2 or txt2.rstrip().endswith('好友总数: 5391 人')

    # 历史日视图不带这两项
    import re as _re
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: {'available': True, 'date': ds, 'day_matches': 3,
                                    'day_players': 2, 'day_groups': 1,
                                    'day_attendances': 5,
                                    'top_games_day': [], 'top_players_day': []})
    cmd = f'数据统计{_other_days()[0]:%m%d}'
    ev3 = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev3.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev3, _re.match(dispatcher._P_STATS, cmd))
    assert '群聊总数' not in ev3.reply.await_args.args[0]


async def test_stats_date_command_views_history(monkeypatch):
    """数据统计MMDD:历史日走 query_game_stats_for_date,无涨跌 / 无主动消息,
    文本含「当日对局人次」;该日无对局与非法日期分别报错。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    seen = {}

    def fake_for_date(ds):
        seen['date'] = ds
        return {'available': True, 'date': ds, 'day_matches': 12,
                'day_players': 5, 'day_groups': 3, 'day_attendances': 31,
                'top_games_day': [{'game_name': '决胜五子', 'count': 4}],
                'top_players_day': [{'display': '铁蛋', 'count': 3}]}

    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date', fake_for_date)
    day, empty = _other_days()
    cmd = f'数据统计{day:%m%d}'
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, cmd))
    txt = ev.reply.await_args.args[0]
    assert seen['date'] == day.isoformat()
    assert f'({day.isoformat()})' in txt and '当日对局: 12 局' in txt
    assert '当日对局人次: 31 人次' in txt
    assert '↑' not in txt and '↓' not in txt          # 无涨跌
    assert '主动消息' not in txt                        # 无额度行

    # 该日无对局 → 报错
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: {'available': True, 'day_matches': 0})
    cmd = f'数据统计{empty:%m%d}'
    ev2 = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev2.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev2, _re.match(dispatcher._P_STATS, cmd))
    txt2 = ev2.reply.await_args.args[0]
    assert txt2.startswith('<@U1>\n') and '无统计数据' in txt2

    # 非法日期 → 报错
    ev3 = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计0231')
    ev3.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev3, _re.match(dispatcher._P_STATS, '数据统计0231'))
    txt3 = ev3.reply.await_args.args[0]
    assert txt3.startswith('<@U1>\n') and '日期无效' in txt3


async def test_stats_month_command_views_month(monkeypatch):
    """数据统计MM:两位数字按月(默认今年)走 query_game_stats_for_month,
    文本含「当月对局人次」;当月无对局与非法月份分别报错。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    seen = {}

    def fake_for_month(y, m):
        seen['ym'] = (y, m)
        return {'available': True, 'month': f'{y:04d}-{m:02d}',
                'month_matches': 42, 'month_players': 9, 'month_groups': 4,
                'month_attendances': 130,
                'top_games_month': [{'game_name': '决胜五子', 'count': 11}],
                'top_players_month': [{'display': '铁蛋', 'count': 8}]}

    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_month', fake_for_month)
    today = __import__('datetime').date.today()
    mon, empty_mon = [f'{n:02d}' for n in (8, 7, 6) if n != today.month][:2]
    m = _re.match(dispatcher._P_STATS, f'数据统计{mon}')
    assert m and m.group(1) == mon
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=f'数据统计{mon}')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, m)
    txt = ev.reply.await_args.args[0]
    year = today.year
    assert seen['ym'] == (year, int(mon))
    assert f'({year}-{mon})' in txt and '当月对局: 42 局' in txt
    assert '当月对局人次: 130 人次' in txt
    assert '↑' not in txt and '↓' not in txt          # 无涨跌
    assert '主动消息' not in txt                        # 无额度行

    # 当月无对局 → 报错
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_month',
                        lambda y, m: {'available': True, 'month_matches': 0})
    ev2 = _mock_event(is_group=True, group_id='G1', user_id='U1', content=f'数据统计{empty_mon}')
    ev2.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev2, _re.match(dispatcher._P_STATS, f'数据统计{empty_mon}'))
    txt2 = ev2.reply.await_args.args[0]
    assert txt2.startswith('<@U1>\n') and '无统计数据' in txt2

    # 非法月份 → 报错
    ev3 = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计13')
    ev3.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev3, _re.match(dispatcher._P_STATS, '数据统计13'))
    txt3 = ev3.reply.await_args.args[0]
    assert txt3.startswith('<@U1>\n') and '月份无效' in txt3


# 年份用例一律相对 _MIN_STATS_YEAR 取:下界是部署方可调的策略,写死年份一调常量就红一片。
# 假"今天"取下界的次年,下界与下界+1 两个年份都在可查范围内。
_MIN_Y = dispatcher._MIN_STATS_YEAR
_FAKE_TODAY = __import__('datetime').date(_MIN_Y + 1, 8, 20)
_D = __import__('datetime').date


@pytest.mark.parametrize('arg,expected', [
    ('',                       ('today', None)),
    ('日',                      ('today', None)),
    ('月',                      ('this_month', None)),
    ('年',                      ('this_year', None)),
    ('总',                      ('total', None)),
    ('07',                     ('month', (_MIN_Y + 1, 7))),        # MM → 今年
    ('08',                     ('this_month', None)),              # 查的就是本月 → 同「数据统计月」
    ('0803',                   ('date', _D(_MIN_Y + 1, 8, 3))),    # MMDD → 今年
    (f'{_MIN_Y + 1}',          ('this_year', None)),               # YYYY 就是今年 → 同「数据统计年」
    (f'{_MIN_Y}',              ('year', _MIN_Y)),                  # YYYY 下界
    (f'{_MIN_Y}05',            ('month', (_MIN_Y, 5))),            # YYYYMM
    (f'{_MIN_Y}08',            ('month', (_MIN_Y, 8))),            # 去年的同一个月不算本月
    (f'{_MIN_Y + 1}08',        ('this_month', None)),
    (f'{_MIN_Y}0803',          ('date', _D(_MIN_Y, 8, 3))),        # YYYYMMDD
    (f'{_MIN_Y + 1}0803',      ('date', _D(_MIN_Y + 1, 8, 3))),
    ('0820',                   ('today', None)),   # 就是今天 → 等价无参数(仍带涨跌)
    (f'{_MIN_Y + 1}0820',      ('today', None)),   # 带年份的今天,同上
    ('天赋云巢',                ('game', '天赋云巢')),   # 不是纯数字 → 游戏名(原文交给查询去匹配)
    ('总计',                    ('game', '总计')),
    (f'{_MIN_Y}-08-03',        ('game', f'{_MIN_Y}-08-03')),   # 带分隔符的日期也落到这里,由报错附上日期用法
    ('一二三四五六七八九十',      ('game', '一二三四五六七八九十')),   # 10 个字还按游戏名查
    ('一二三四五六七八九十一',    ('ignore', None)),                  # 再长就整条不响应
    ('天赋 云巢 这个游戏好玩吗',   ('ignore', None)),                  # 中间的空格也算字数
])
def test_parse_stats_arg_table(arg, expected):
    """★ 参数解析表(纯函数,不碰事件 / 不碰库):每种形态各自落到哪个视图。

    「不带年份默认今年」与「带年份按给的年查」是同一张表里的相邻两行,最容易被改歪成"8 位也用今年"。
    """
    kind, payload, err = dispatcher._parse_stats_arg(arg, _FAKE_TODAY)
    assert err == '', err
    assert (kind, payload) == expected


@pytest.mark.parametrize('arg,frag', [
    ('13',                     '月份无效'),   # MM 越界
    ('00',                     '月份无效'),
    ('0231',                   '日期无效'),   # MMDD:2 月 31 日
    ('1899',                   '参数无效'),   # 4 位:既非 MMDD 前缀,也非可查年份
    (f'{_MIN_Y + 2}',          '参数无效'),   # 4 位:未来年份
    (f'{_MIN_Y - 1}08',        '年份无效'),   # 6 位:年份早于下界
    (f'{_MIN_Y}13',            '月份无效'),   # 6 位:月份越界
    (f'{_MIN_Y}00',            '月份无效'),
    (f'{_MIN_Y}0231',          '日期无效'),   # 8 位:非法日期
    (f'{_MIN_Y - 1}0803',      '年份无效'),   # 8 位:年份早于下界
    (f'{_MIN_Y + 2}0101',      '年份无效'),   # 8 位:未来年份
    ('1',                      '日期格式无效'),   # 位数不对的纯数字
    ('123',                    '日期格式无效'),
    ('1234567',                '日期格式无效'),
])
def test_parse_stats_arg_errors(arg, frag):
    """★ 非法参数一律在解析阶段拦下(不查库),措辞点明是年 / 月 / 日哪一段错"""
    kind, payload, err = dispatcher._parse_stats_arg(arg, _FAKE_TODAY)
    assert kind == 'error' and payload is None
    assert frag in err, err
    assert arg not in err, err


@pytest.mark.parametrize('a, b', [
    ('13', '14'),
    ('0231', '0230'),
    ('1899', '1900'),
    (f'{_MIN_Y - 1}08', f'{_MIN_Y - 3}05'),          # 6 位:年份越界
    (f'{_MIN_Y}13', f'{_MIN_Y + 1}00'),              # 6 位:月份越界
    (f'{_MIN_Y}0231', f'{_MIN_Y + 1}0431'),          # 8 位:非法日期
    (f'{_MIN_Y - 1}0803', f'{_MIN_Y - 2}0101'),      # 8 位:年份越界
    ('1', '123'),
])
def test_parse_stats_arg_errors_do_not_depend_on_the_input(a, b):
    """★ 同一类错误不管输入什么,报错一字不差 —— 文案里只要带出输入的任何一段(哪怕只是年份),两条就不一样。"""
    assert dispatcher._parse_stats_arg(a, _FAKE_TODAY)[2] == \
        dispatcher._parse_stats_arg(b, _FAKE_TODAY)[2]


def test_parse_stats_arg_wrong_length_digits_show_the_date_usage():
    """位数对不上任何日期格式时说不清错在哪一段,直接给完整的日期用法。"""
    _kind, _payload, err = dispatcher._parse_stats_arg('123', _FAKE_TODAY)
    assert err.endswith(dispatcher._STATS_DATE_USAGE)


@pytest.mark.parametrize('cmd,group', [
    ('数据统计', None),
    ('数据统计总', '总'),
    ('数据统计08', '08'),
    ('数据统计0803', '0803'),
    ('数据统计2026', '2026'),
    ('数据统计202608', '202608'),
    ('数据统计20260803', '20260803'),
    ('/数据统计 20260803', '20260803'),
    ('数据统计天赋云巢', '天赋云巢'),
    ('/数据统计 E卡', 'E卡'),
    ('数据统计  天赋 云巢  ', '天赋 云巢'),      # 首尾空白不进参数,中间的留给游戏名匹配去忽略
    ('数据统计123', '123'),                     # 位数不对也收下,由解析报错
    ('数据统计总计', '总计'),
])
def test_stats_pattern_captures_every_form(cmd, group):
    import re as _re
    m = _re.search(dispatcher._P_STATS, cmd, _re.DOTALL)    # 框架同款匹配方式
    assert m is not None, cmd
    assert m.group(1) == group


@pytest.mark.parametrize('cmd', ['数据统计 天赋\n云巢', '查看数据统计', '数据 统计'])
def test_stats_pattern_rejects_other_shapes(cmd):
    """多行内容、不以「数据统计」开头的消息不进本 handler。"""
    import re as _re
    assert _re.search(dispatcher._P_STATS, cmd, _re.DOTALL) is None, cmd


async def test_stats_with_year_queries_that_year(monkeypatch):
    """★ 带年份的历史查询:8 位查那一年的那一天、6 位查那一年的那个月,
    **不是**今年。不带年份的 4 / 2 位仍按今年。

    这里把可查下界压到 5 年前:``_MIN_STATS_YEAR`` 恰好等于今年时,
    "给的年"与"今年"就是同一个数,这条断言会退化成恒真。
    """
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(dispatcher, '_MIN_STATS_YEAR',
                        __import__('datetime').date.today().year - 5)
    seen = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: seen.append(('date', ds)) or {
                            'available': True, 'day_matches': 1, 'day_players': 1,
                            'day_groups': 1, 'day_attendances': 1,
                            'top_games_day': [], 'top_players_day': []})
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_month',
                        lambda y, m: seen.append(('month', y, m)) or {
                            'available': True, 'month_matches': 1, 'month_players': 1,
                            'month_groups': 1, 'month_attendances': 1,
                            'top_games_month': [], 'top_players_month': []})
    this_year = __import__('datetime').date.today().year

    async def _run(cmd):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, cmd))
        return ev.reply.await_args.args[0]

    txt = await _run('数据统计20250803')
    assert seen == [('date', '2025-08-03')]
    assert '(2025-08-03)' in txt and '当日对局' in txt
    seen.clear()
    await _run('数据统计202505')
    assert seen == [('month', 2025, 5)]
    seen.clear()
    # 不带年份 → 仍按今年
    day = _other_days()[0]
    await _run(f'数据统计{day:%m%d}')
    assert seen == [('date', day.isoformat())]
    seen.clear()
    mon = 5 if __import__('datetime').date.today().month != 5 else 6
    await _run(f'数据统计{mon:02d}')
    assert seen == [('month', this_year, mon)]


async def test_stats_year_command_views_year(monkeypatch):
    """数据统计YYYY:走 query_game_stats_for_year,文案「当年」,无涨跌 / 无额度。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    seen = {}

    def fake_for_year(y):
        seen['year'] = y
        return {'available': True, 'year': f'{y:04d}',
                'year_matches': 900, 'year_players': 120, 'year_groups': 45,
                'year_attendances': 3100,
                'top_games_year': [{'game_name': '决胜五子', 'count': 210}],
                'top_players_year': [{'display': '铁蛋', 'count': 88}]}

    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_year', fake_for_year)
    year = __import__('datetime').date.today().year - 1
    monkeypatch.setattr(dispatcher, '_MIN_STATS_YEAR', year)
    cmd = f'数据统计{year}'
    m = _re.match(dispatcher._P_STATS, cmd)
    assert m and m.group(1) == str(year)
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, m)
    txt = ev.reply.await_args.args[0]
    assert seen['year'] == year
    assert f'({year})' in txt and '当年对局: 900 局' in txt
    assert '当年对局人次: 3100 人次' in txt
    assert '↑' not in txt and '↓' not in txt          # 无涨跌
    assert '主动消息' not in txt                        # 无额度行
    assert '群聊总数' not in txt                        # 顶部总数行只给今日 / 累计


async def test_stats_year_does_not_collide_with_mmdd(monkeypatch):
    """★ 4 位参数的路由:前两位是合法月份 → MMDD,否则按年份(年份 20xx 的前两位恒为 20,两个取值域天然不相交)。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    routed = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: routed.append(('date', ds)) or {'available': True, 'day_matches': 0})
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_year',
                        lambda y: routed.append(('year', y)) or {'available': True, 'year_matches': 0})
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_year_to_date',
                        lambda now: routed.append(('this_year', now.year)) or {'available': True, 'year_matches': 0})
    year = __import__('datetime').date.today().year

    async def _run(cmd):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, cmd))
        return ev.reply.await_args.args[0]

    day = _other_days()[0]
    await _run(f'数据统计{day:%m%d}')
    assert routed == [('date', day.isoformat())]
    routed.clear()
    await _run(f'数据统计{year}')
    assert routed == [('this_year', year)]

    # 既不是合法 MMDD 前缀、也不是可查年份 → 参数无效,一次库都不查
    routed.clear()
    txt = await _run('数据统计1899')
    assert routed == [] and '参数无效' in txt
    txt = await _run(f'数据统计{year + 1}')                # 未来年份同样挡掉
    assert routed == [] and '参数无效' in txt


async def test_stats_total_command_views_all_history(monkeypatch):
    """数据统计总:累计口径 + **带**好友 / 群聊总数(无增减角标)。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    from plugins.LGTBot_ElainaBot.mod.users import userinfo
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    called = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_total',
                        lambda: called.append(1) or {
                            'available': True,
                            'total_matches': 12345, 'total_players': 678,
                            'total_groups': 90, 'total_attendances': 45678,
                            'top_games_total': [{'game_name': '决胜五子', 'count': 3000}],
                            'top_players_total': [{'display': '铁蛋', 'count': 500}]})
    monkeypatch.setattr(userinfo, 'count_groups', lambda: 1284)
    monkeypatch.setattr(userinfo, 'count_friends', lambda: 5391)
    # 今日净变化即便查得到也不该出现在累计视图里
    monkeypatch.setattr(userinfo, 'today_lifecycle_delta',
                        lambda: {'group': 7, 'friend': -3})

    cmd = '数据统计总'
    m = _re.match(dispatcher._P_STATS, cmd)
    assert m and m.group(1) == '总'
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, m)
    txt = ev.reply.await_args.args[0]
    assert called == [1]
    assert '(全部历史)' in txt
    assert '累计对局: 12345 局' in txt and '累计对局人次: 45678 人次' in txt
    assert '累计玩家: 678 人' in txt and '累计群聊: 90 个' in txt
    assert '好友总数: 5391 人' in txt and '群聊总数: 1284 个' in txt
    assert txt.index('好友总数') < txt.index('群聊总数')
    assert '↑' not in txt and '↓' not in txt and '持平' not in txt   # 无增减标识
    assert '主动消息' not in txt


async def test_stats_total_image_carries_scale_row_without_delta(monkeypatch):
    """★ 图片侧同一口径:累计视图注入 bot_groups / bot_friends,但 delta 留空 ——
    有 delta 就会画出角标,而"今日净变化"在累计视图里没有意义(用户要求)。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    from plugins.LGTBot_ElainaBot.mod.users import userinfo
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'cos')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_total',
                        lambda: {'available': True, 'total_matches': 5,
                                 'total_players': 4, 'total_groups': 3,
                                 'total_attendances': 9,
                                 'top_games_total': [], 'top_players_total': []})
    monkeypatch.setattr(userinfo, 'count_groups', lambda: 1284)
    monkeypatch.setattr(userinfo, 'count_friends', lambda: 5391)
    # 今日净变化给**真数字**:否则误注入 delta 的写法也会因为拿不到 bot 恰好是 None,断言测不出来
    monkeypatch.setattr(userinfo, 'today_lifecycle_delta',
                        lambda: {'group': 7, 'friend': -3})
    seen = {}
    monkeypatch.setattr(dispatcher.stats_image, 'render_stats_image',
                        lambda g, sub, elapsed_ms=None: seen.update(g=g, sub=sub) or None)
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计总')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, '数据统计总'))
    g = seen['g']
    assert g['total_mode'] is True and g['date_mode'] is True
    assert g['bot_groups'] == 1284 and g['bot_friends'] == 5391
    assert g.get('bot_groups_delta') is None and g.get('bot_friends_delta') is None
    assert not g.get('trend_10d') and 'push_quota' not in g
    assert g['rank_limit'] == 10
    assert '累计' in seen['sub']


_THIS_YEAR = __import__('datetime').date.today().year


@pytest.mark.parametrize('cmd,flag', [
    (f'数据统计{_other_days()[0]:%m%d}', None),
    ('数据统计08', 'month_mode'),
    ('数据统计月', 'month_mode'),
    (f'数据统计{_THIS_YEAR}', 'year_mode'),
    ('数据统计年', 'year_mode'),
])
async def test_period_views_other_than_total_have_no_scale_row(monkeypatch, cmd, flag):
    """★ 顶部好友 / 群聊总数只给**今日**与**累计**两个视图(用户要求):
    按日 / 按月 / 按年(含本月 / 今年)都不注入 bot_groups —— 「当前总数」不是那一期的事实。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'cos')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: {'available': True, 'day_matches': 2,
                                    'day_players': 1, 'day_groups': 1,
                                    'day_attendances': 3,
                                    'top_games_day': [], 'top_players_day': []})
    month = {'available': True, 'month_matches': 2, 'month_players': 1, 'month_groups': 1,
             'month_attendances': 3, 'top_games_month': [], 'top_players_month': []}
    year = {'available': True, 'year_matches': 2, 'year_players': 1, 'year_groups': 1,
            'year_attendances': 3, 'top_games_year': [], 'top_players_year': []}
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_month', lambda y, m: month)
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_month_to_date', lambda now: month)
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_year', lambda y: year)
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_year_to_date', lambda now: year)
    seen = {}
    monkeypatch.setattr(dispatcher.stats_image, 'render_stats_image',
                        lambda g, sub, elapsed_ms=None: seen.update(g=g) or None)
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, cmd))
    g = seen['g']
    assert 'bot_groups' not in g and 'bot_friends' not in g
    assert g.get('total_mode') is None
    if flag:
        assert g[flag] is True
    else:
        assert g.get('month_mode') is None and g.get('year_mode') is None


async def test_stats_date_command_today_falls_back_to_normal(monkeypatch):
    """输入今天的 MMDD → 等价无参数:走今日视图(带涨跌),不调历史查询。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 0)
    mark_push_group('G1')
    called = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: called.append(ds))
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 3,
                                 'today_players': 2, 'today_groups': 1,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    mmdd = __import__('datetime').date.today().strftime('%m%d')
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1',
                     content=f'数据统计{mmdd}')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, f'数据统计{mmdd}'))
    assert called == []                                # 未走历史分支
    assert '今日对局' in ev.reply.await_args.args[0]


def _to_date_stats(prefix: str, **over) -> dict:
    """metrics.query_game_stats_month_to_date / year_to_date 的一份结果(本期 + 上期同期)。"""
    d = {'available': True, f'{prefix}_matches': 42, f'{prefix}_players': 9, f'{prefix}_groups': 4,
         f'{prefix}_attendances': 130, f'prev_{prefix}_matches': 37, f'prev_{prefix}_players': 11,
         f'prev_{prefix}_groups': 4, f'prev_{prefix}_attendances': 100,
         f'top_games_{prefix}': [{'game_name': '决胜五子', 'count': 11}],
         f'top_players_{prefix}': [{'display': '铁蛋', 'count': 8}]}
    d.update(over)
    return d


async def _run_stats(monkeypatch, cmd: str):
    """以文本通道跑一条「数据统计…」,返回回复文本(没有回复时为 None)。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.search(dispatcher._P_STATS, cmd, _re.DOTALL))
    return ev.reply.await_args.args[0] if ev.reply.await_args else None


@pytest.mark.parametrize('cmd, func, prefix, period', [
    ('数据统计月', 'query_game_stats_month_to_date', 'month', '本月'),
    ('数据统计年', 'query_game_stats_year_to_date', 'year', '今年'),
])
async def test_stats_to_date_text_compares_with_the_same_span(monkeypatch, cmd, func, prefix, period):
    """★ 本月 / 今年:四项都带对比上期同期的增减后缀;上期一局都没有(0)照样比,查失败(None)才不带。"""
    seen = []
    monkeypatch.setattr(dispatcher.metrics, func, lambda now: seen.append(now) or _to_date_stats(prefix))
    txt = await _run_stats(monkeypatch, cmd)
    assert len(seen) == 1
    until = seen[0].strftime('%m-%d %H:%M')
    assert f'({period} 截至{until})' in txt
    for frag in (f'{period}对局: 42 局（↑5）', '活跃玩家: 9 人（↓2）', '活跃群聊: 4 个（持平）',
                 f'{period}对局人次: 130 人次（↑30）'):
        assert frag in txt, frag
    assert '主动消息' not in txt and '群聊总数' not in txt

    zero = {f'prev_{prefix}_{k}': 0 for k in ('matches', 'players', 'groups', 'attendances')}
    monkeypatch.setattr(dispatcher.metrics, func, lambda now: _to_date_stats(prefix, **zero))
    txt = await _run_stats(monkeypatch, cmd)
    assert f'{period}对局: 42 局（↑42）' in txt and f'{period}对局人次: 130 人次（↑130）' in txt

    failed = {f'prev_{prefix}_players': None}
    monkeypatch.setattr(dispatcher.metrics, func, lambda now: _to_date_stats(prefix, **failed))
    txt = await _run_stats(monkeypatch, cmd)
    assert '活跃玩家: 9 人\n' in txt and f'{period}对局: 42 局（↑5）' in txt


@pytest.mark.parametrize('cmd, func, prefix', [
    ('数据统计月', 'query_game_stats_month_to_date', 'month'),
    ('数据统计年', 'query_game_stats_year_to_date', 'year'),
])
async def test_stats_to_date_views_still_reply_without_matches(monkeypatch, cmd, func, prefix):
    """★ 本月 / 今年还没过完:一局都没有也照常出统计(全 0 + 对比),不像历史月份那样报「无统计数据」。"""
    empty = {f'{prefix}_{k}': 0 for k in ('matches', 'players', 'groups', 'attendances')}
    monkeypatch.setattr(dispatcher.metrics, func,
                        lambda now: _to_date_stats(prefix, **empty, **{f'top_games_{prefix}': [],
                                                                       f'top_players_{prefix}': []}))
    txt = await _run_stats(monkeypatch, cmd)
    assert '无统计数据' not in txt
    assert '对局: 0 局（↓37）' in txt


async def test_stats_current_month_and_year_switch_to_the_to_date_views(monkeypatch):
    """★ 「数据统计MM / YYYYMM / YYYY」查的就是本月 / 今年时换成「数据统计月 / 年」:带对比,标题也跟着换。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    routed = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_month',
                        lambda y, m: routed.append('month') or _to_date_stats('month'))
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_month_to_date',
                        lambda now: routed.append('this_month') or _to_date_stats('month'))
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_year',
                        lambda y: routed.append('year') or _to_date_stats('year'))
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_year_to_date',
                        lambda now: routed.append('this_year') or _to_date_stats('year'))
    today = __import__('datetime').date.today()
    for cmd, want in ((f'数据统计{today:%m}', 'this_month'), (f'数据统计{today:%Y%m}', 'this_month'),
                      (f'数据统计{today:%Y}', 'this_year')):
        routed.clear()
        txt = await _run_stats(monkeypatch, cmd)
        assert routed == [want], cmd
        assert ('本月 截至' if want == 'this_month' else '今年 截至') in txt
        assert '（↑5）' in txt

    # 图片通道:顶栏标题换成本月 / 今年,对比基准交给渲染
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'cos')
    seen = {}
    monkeypatch.setattr(dispatcher.stats_image, 'render_stats_image',
                        lambda g, sub, elapsed_ms=None: seen.update(g=g, sub=sub) or None)
    import re as _re
    for cmd, title, flag in ((f'数据统计{today:%m}', '本月统计 · 截至 ', 'month_mode'),
                             ('数据统计年', '今年统计 · 截至 ', 'year_mode')):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_data_stats(ev, _re.search(dispatcher._P_STATS, cmd, _re.DOTALL))
        g = seen['g']
        assert seen['sub'].startswith(title), seen['sub']
        assert g[flag] is True and g['to_date'] is True and g['date_mode'] is True
        assert (g['prev_matches'], g['prev_players'], g['prev_groups'], g['prev_attendances']) == \
            (37, 11, 4, 100)


async def test_stats_plain_window_views_draw_no_delta(monkeypatch):
    """★ 历史日 / 月 / 年只给本期:交给渲染的对比基准全是 None,图片上一个涨跌胶囊都不画。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', 'cos')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_for_date',
                        lambda ds: {'available': True, 'day_matches': 2, 'day_players': 1,
                                    'day_groups': 1, 'day_attendances': 3,
                                    'top_games_day': [], 'top_players_day': []})
    seen = {}
    monkeypatch.setattr(dispatcher.stats_image, 'render_stats_image',
                        lambda g, sub, elapsed_ms=None: seen.update(g=g) or None)
    cmd = f'数据统计{_other_days()[0]:%m%d}'
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.match(dispatcher._P_STATS, cmd))
    g = seen['g']
    assert all(g[f'prev_{k}'] is None for k in ('matches', 'players', 'groups', 'attendances'))
    assert g.get('to_date') is None


async def test_stats_day_is_the_today_view(monkeypatch):
    """「数据统计日」同不带参数:今日视图(带涨跌 / 额度 / 趋势)。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 0)
    called = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: called.append(1) or {'available': True, 'today_matches': 3,
                                                     'today_players': 2, 'today_groups': 1,
                                                     'yesterday_matches_same_span': 1,
                                                     'top_games_today': [], 'top_players_today': [],
                                                     'trend_10d': []})
    txt = await _run_stats(monkeypatch, '数据统计日')
    assert called == [1]
    assert '今日对局: 3 局（↑2）' in txt


@pytest.mark.parametrize('cmd, func', [
    ('数据统计', 'query_game_stats'),
    ('数据统计月', 'query_game_stats_month_to_date'),
    ('数据统计年', 'query_game_stats_year_to_date'),
    ('数据统计总', 'query_game_stats_total'),
])
async def test_stats_queries_run_off_the_event_loop(monkeypatch, cmd, func):
    """★ 查库放进线程池:要扫整张 user_with_match,在事件循环里同步跑会卡住整个机器人。"""
    import threading
    loop_thread = threading.current_thread()
    ran_on = []
    result = {'available': True, 'today_matches': 1, 'today_players': 1, 'today_groups': 1,
              'top_games_today': [], 'top_players_today': [], 'trend_10d': [],
              **_to_date_stats('month'), **_to_date_stats('year'),
              'total_matches': 1, 'total_players': 1, 'total_groups': 1, 'total_attendances': 1}
    monkeypatch.setattr(dispatcher.metrics, func,
                        lambda *a: ran_on.append(threading.current_thread()) or result)
    await _run_stats(monkeypatch, cmd)
    assert len(ran_on) == 1 and ran_on[0] is not loop_thread


async def test_stats_command_text_shows_same_span_delta(monkeypatch):
    """今日对局 / 活跃玩家带「较昨日同时段」增减后缀;缺对比数据不显示。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 0)
    mark_push_group('G1')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 23,
                                 'today_players': 8, 'today_groups': 1,
                                 'yesterday_matches_same_span': 18,
                                 'yesterday_players_same_span': 11,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '今日对局: 23 局（↑5）' in txt
    assert '活跃玩家: 8 人（↓3）' in txt

    # 旧库 / 查询失败 → 无对比数据,后缀整体消失
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 23,
                                 'today_players': 8, 'today_groups': 1,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    ev2 = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev2.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev2, None)
    txt2 = ev2.reply.await_args.args[0]
    assert '今日对局: 23 局' in txt2 and '（↑' not in txt2 and '（↓' not in txt2


async def test_stats_text_fallback_has_no_unranked_tag(monkeypatch):
    """★ 「不计分」标签只画在图片里。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')      # 走文本通道
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 0)
    mark_push_group('G1')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 3,
                                 'today_players': 2, 'today_groups': 1,
                                 'top_games_today': [
                                     {'game_name': '斗地主', 'count': 2,
                                      'unranked': True},
                                     {'game_name': '五子棋', 'count': 1,
                                      'unranked': False}],
                                 'top_players_today': [], 'trend_10d': []})
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '斗地主 (2局)' in txt and '五子棋 (1局)' in txt
    assert '不计分' not in txt


def test_push_quota_view_near_limit_threshold():
    """额度用量达 85% 阈值 → near_limit(黄色警告);未到不告警;用满只标
    exhausted(红)不再标 near_limit,避免两种状态同时成立。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    real_used = metrics.active_push_used
    orig_limit = callbacks.ACTIVE_PUSH_DAILY_LIMIT
    used_val = {'n': 0}
    metrics.active_push_used = lambda t, u: used_val['n']
    mark_push_group('GW')
    try:
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 1000
        used_val['n'] = 849                      # 84.9% → 未到阈值
        v = dispatcher._push_quota_view('GW', False)
        assert not v['near_limit'] and not v['exhausted']
        used_val['n'] = 850                      # 恰好 85% → 告警
        v = dispatcher._push_quota_view('GW', False)
        assert v['near_limit'] and not v['exhausted'] and v['remaining'] == 150
        used_val['n'] = 1000                     # 用满 → 只红,不再黄
        v = dispatcher._push_quota_view('GW', False)
        assert v['exhausted'] and not v['near_limit']
        # 未设上限(0)不告警
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 0
        used_val['n'] = 10 ** 6
        v = dispatcher._push_quota_view('GW', False)
        assert not v['near_limit'] and not v['exhausted']
    finally:
        metrics.active_push_used = real_used
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = orig_limit


async def test_stats_command_text_warns_near_limit(monkeypatch):
    """接近上限时文本行转 ⚠️ 并给出剩余条数。"""
    from plugins.LGTBot_ElainaBot.mod import callbacks
    from plugins.LGTBot_ElainaBot.mod.stats import metrics
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 0,
                                 'today_players': 0, 'today_groups': 0,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(metrics, 'active_push_used', lambda t, u: 900)
    mark_push_group('GWARN')
    ev = _mock_event(is_group=True, group_id='GWARN', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '⚠️' in txt and '900/1000' in txt and '即将用尽，剩余 100 条' in txt


def test_push_quota_view_no_permission_for_non_full_group():
    """非全量群:no_permission=True(该群无主动推送权限,额度数字无意义);
    全量群与私信都不是警告态。"""
    mark_push_group('GNOPERM', False)
    mark_push_group('GFULLOK')
    v = dispatcher._push_quota_view('GNOPERM', False)
    assert v['shown'] and v['no_permission'] is True
    assert dispatcher._push_quota_view('GFULLOK', False)['no_permission'] is False
    # 私信不适用群权限判定(能否直推由 sandbox_dm_users 决定)
    assert dispatcher._push_quota_view('U1', True)['no_permission'] is False


async def test_stats_command_warns_when_group_lacks_full_volume(monkeypatch):
    """非全量群执行「数据统计」→ 黄色警告 + 「全量申请」授权指引,不显示额度数字。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 0,
                                 'today_players': 0, 'today_groups': 0,
                                 'top_games_today': [], 'top_players_today': [],
                                 'trend_10d': []})
    mark_push_group('GNF', False)
    ev = _mock_event(is_group=True, group_id='GNF', user_id='U1', content='数据统计')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, None)
    txt = ev.reply.await_args.args[0]
    assert '⚠️' in txt and '未开启全量消息权限' in txt
    assert '全量申请' in txt
    assert '今日主动消息:' not in txt          # 不展示额度数字


# ──────── 数据统计<游戏名> ────────────────────────────────────────────────

def _game_detail(**over) -> dict:
    """metrics.query_game_detail 的一份查到了的结果。"""
    d = {'available': True, 'errors': [], 'found': True, 'suggestions': [],
         'game_name': '天赋云巢', 'game_count': 45, 'rank': 2, 'week_rank': 3, 'week_game_count': 20,
         'matches': 635, 'attendances': 2706, 'avg_players': 4.26,
         'min_players': 2, 'max_players': 8, 'groups': 16, 'group_matches': 120,
         'group_players': 23, 'last_time': '2026-08-08 15:52:10',
         'week_matches': 110, 'prev_week_matches': 115,
         'players': 105, 'week_players': 52, 'prev_week_players': 50,
         'trend_weeks': [],
         'top_players': [{'display': '铁蛋', 'count': 317, 'me': False},
                         {'display': '<@U9>', 'count': 174, 'me': False}],
         'top_power': [{'display': '铁蛋', 'rate': 78.3, 'count': 11, 'me': False}],
         'power_min': 10,
         'me': {'display': '我', 'matches': 36, 'rate': 52.0, 'rank': 21, 'power_rank': 37}}
    d.update(over)
    return d


async def _run_game_stats(monkeypatch, cmd, result, *, is_group=True):
    """以文本通道跑一条「数据统计<游戏名>」,返回 (回复参数, 查询收到的参数)。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    seen = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_detail',
                        lambda q, uid, gid: seen.append((q, uid, gid)) or result)
    # 频道私信也带 channel_id:私信与否看 is_group,不看有没有群号
    ev = (_mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd) if is_group
          else _mock_event(is_direct=True, user_id='U1', channel_id='DMC', content=cmd))
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.search(dispatcher._P_STATS, cmd, _re.DOTALL))
    ev.reply.assert_awaited_once()
    return ev.reply.await_args, seen


def test_dm_game_stats_texts_start_with_the_body():
    """私信的 @ 前缀为空:游戏统计的报错与文本保底都从正文开始,不留空行。"""
    assert dispatcher._game_not_found_md('', ['五子棋']).startswith('❌ 游戏不存在或暂无计分对局\n💡 ')
    assert dispatcher._game_stats_text('', _game_detail(), 12).startswith('🎮 《天赋云巢》游戏统计')


async def test_game_stats_text_fallback(monkeypatch):
    """★ 文本保底:总览各项 + 双榜 TOP3 + 我的名次;近 7 日的涨跌对比上一个 7 日。"""
    call, seen = await _run_game_stats(monkeypatch, '数据统计 天赋云巢', _game_detail())
    assert seen == [('天赋云巢', 'U1', 'G1')]
    txt = call.args[0]
    assert txt.startswith('<@U1>\n🎮 《天赋云巢》游戏统计')
    for frag in ('累计对局: 635 局（2706 人次）', '累计玩家: 105 人（本群 23 人）',
                 '近7日对局: 110 局（↓5）', '近7日玩家: 52 人（↑2）',
                 '平均人数: 4.26 人（2–8 人）', '游戏群聊: 16 个（本群 120 局）',
                 '近7日热度: 第 3 / 20（总排名 第 2 / 45）', '最后一局: 2026-08-08 15:52',
                 '👑 局数排行:\n  1、铁蛋 (317局)',
                 '🏅 实力排行（≥10局）:\n  1、铁蛋 (78.30% · 11局)',
                 '我的: 36 局（第 21 名）· 实力 52.00%（第 37 名）'):
        assert frag in txt, frag
    assert '<@U9>' not in txt and '\\<@U9\\>' in txt      # 昵称按 markdown 转义
    assert re.fullmatch(r'🕒 查询耗时: \d+ms', txt.split('\n')[-1])

    # 没满门槛:实力没有名次
    call, _seen = await _run_game_stats(
        monkeypatch, '数据统计 天赋云巢',
        _game_detail(me={'display': '我', 'matches': 3, 'rate': 66.7, 'rank': 90, 'power_rank': None}))
    assert '我的: 3 局（第 90 名）· 实力 66.70%（未满 10 局）' in call.args[0]


async def test_game_stats_dm_queries_without_a_group(monkeypatch):
    """私信:不带群去查(没有本群局数 / 本群人数)。近 7 日没有对局时近7日热度写明无对局。"""
    call, seen = await _run_game_stats(monkeypatch, '数据统计天赋云巢',
                                       _game_detail(group_matches=None, group_players=None, me=None,
                                                    week_rank=None),
                                       is_group=False)
    assert seen == [('天赋云巢', 'U1', '')]
    txt = call.args[0]
    assert '累计玩家: 105 人\n' in txt and '游戏群聊: 16 个\n' in txt and '我的:' not in txt
    assert '近7日热度: 无对局（总排名 第 2 / 45）' in txt


async def test_game_stats_not_found_shows_suggestions_and_date_usage(monkeypatch):
    """★ 对不上游戏名:报错 + 候选 + 日期查询用法(也可能是日期写错了),候选各挂一颗直查按钮。"""
    call, _seen = await _run_game_stats(
        monkeypatch, '数据统计 天赋云朝',
        {'available': True, 'found': False, 'suggestions': ['天赋云巢']})
    txt = call.args[0]
    assert txt.startswith('<@U1>\n❌ 游戏不存在或暂无计分对局\n💡 你要找的可能是：天赋云巢\n')
    assert txt.endswith(dispatcher._STATS_DATE_USAGE)
    assert call.kwargs['buttons'][-1] == [dispatcher.buttons.BTN_GAME_LIST]


@pytest.mark.parametrize('arg, frags', [
    ('天赋云朝[x](a)', ('天赋云朝', '[x]', '(a)')),
    ('云朝<@all>', ('云朝', '@all')),
])
async def test_game_stats_not_found_never_echoes_the_input(monkeypatch, arg, frags):
    """★ 官方 bot 不能以任何形式回显用户消息:报错里一个字都不复述,候选只来自库里的游戏名。"""
    call, _seen = await _run_game_stats(
        monkeypatch, f'数据统计 {arg}',
        {'available': True, 'found': False, 'suggestions': []})
    txt = call.args[0]
    for frag in frags:
        assert frag not in txt, frag
    assert '💡' not in txt
    assert call.kwargs['buttons'] == [[dispatcher.buttons.BTN_GAME_LIST]]


@pytest.mark.parametrize('cmd', [
    '数据统计一二三四五六七八九十一',
    '数据统计 天赋云巢到底是怎么玩的啊',
    '/数据统计 天赋云朝<@everyone>[x](http://a)',
])
async def test_game_stats_over_ten_chars_gets_no_response(monkeypatch, cmd):
    """★ 参数超过 10 个字不会是游戏名:不查库、不回复,也不转发引擎(仍算本插件专属指令,派发器跳过)。"""
    import re as _re
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    seen = []
    monkeypatch.setattr(dispatcher.metrics, 'query_game_detail',
                        lambda *a, **k: seen.append(a) or {'available': True, 'found': False})
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_data_stats(ev, _re.search(dispatcher._P_STATS, cmd, _re.DOTALL))
    assert seen == []
    ev.reply.assert_not_awaited()
    assert dispatcher._is_exclusive_command(cmd)


@pytest.mark.parametrize('n, sizes', [
    (1, [1]), (2, [2]), (3, [3]), (4, [2, 2]), (5, [2, 3]), (6, [2, 2, 2]),
    (7, [2, 2, 3]), (8, [2, 2, 2, 2]), (9, [2, 2, 2, 3]), (10, [2, 2, 3, 3]),
    (11, [2, 3, 3, 3]), (12, [3, 3, 3, 3]),
])
def test_game_suggest_button_rows(n, sizes):
    """★ 候选按钮优先 2 个一排,多出来的从最后一排往前补成 3 个;末排固定是「游戏列表」。"""
    rows = dispatcher.buttons.build_game_suggest_buttons([f'游戏{i}' for i in range(n)])
    assert [len(r) for r in rows[:-1]] == sizes
    assert rows[-1] == [dispatcher.buttons.BTN_GAME_LIST]


def test_game_suggest_buttons_style_emoji_and_cap():
    """回调按钮 + style 1;只有一个候选时带 emoji,多个时省掉;超过 12 个截掉,键盘不超过 5 排。"""
    b = dispatcher.buttons
    one = b.build_game_suggest_buttons(['天赋云巢'])[0][0]
    assert one == {'text': '📈 天赋云巢', 'data': '数据统计 天赋云巢', 'type': 1, 'style': 1, 'group_id': 'stats_pick'}
    many = b.build_game_suggest_buttons(['五子棋', '困兽棋'])[0]
    assert [x['text'] for x in many] == ['五子棋', '困兽棋']
    assert all(x['type'] == 1 and x['style'] == 1 for x in many)
    rows = b.build_game_suggest_buttons([f'游戏{i}' for i in range(15)])
    assert len(rows) == 5
    assert [x['text'] for r in rows[:-1] for x in r] == [f'游戏{i}' for i in range(12)]
    assert b.build_game_suggest_buttons([]) == [[b.BTN_GAME_LIST]]


async def test_game_stats_unavailable(monkeypatch):
    call, _seen = await _run_game_stats(monkeypatch, '数据统计 五子棋',
                                        {'available': False, 'found': False})
    assert '数据统计暂不可用' in call.args[0]


async def test_stats_text_fallbacks_escape_nicknames(monkeypatch):
    """★ 今日视图与窗口视图的文本保底按 markdown 发送,玩家参与榜里的昵称同样要转义。"""
    import re as _re
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(uploader, 'SELECTED_BACKEND', '')
    nick = [{'display': '<@U9>**粗**', 'count': 3}]
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats',
                        lambda: {'available': True, 'today_matches': 1, 'today_players': 1,
                                 'today_groups': 1, 'top_games_today': [],
                                 'top_players_today': nick, 'trend_10d': []})
    monkeypatch.setattr(dispatcher.metrics, 'query_game_stats_total',
                        lambda: {'available': True, 'total_matches': 5, 'total_players': 4,
                                 'total_groups': 3, 'total_attendances': 9,
                                 'top_games_total': [], 'top_players_total': nick})
    for cmd in ('数据统计', '数据统计总'):
        ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content=cmd)
        ev.reply = AsyncMock()
        await dispatcher.lgtbot_data_stats(ev, _re.search(dispatcher._P_STATS, cmd, _re.DOTALL))
        txt = ev.reply.await_args.args[0]
        assert '1、\\<@U9\\>\\*\\*粗\\*\\* (3局)' in txt, cmd
        assert '<@U9>' not in txt, cmd
        assert _re.fullmatch(r'🕒 查询耗时: \d+ms', txt.split('\n')[-1]), cmd


def test_match_list_is_exclusive_command():
    """「赛事列表」登记在专属指令表 → catch-all 不派发给引擎(否则普通玩家
    能通过 catch-all 拿到全部公开 + 私密赛事)。带 / 与不带 / 两种输入都要挡。"""
    assert dispatcher._is_exclusive_command('赛事列表')
    assert dispatcher._is_exclusive_command('/赛事列表')
    # 前缀相同但不是本指令的文本不受影响
    assert not dispatcher._is_exclusive_command('赛事列表2')
    assert not dispatcher._is_exclusive_command('/赛事')


async def test_match_list_relays_to_engine_with_quota_ref(patched_downstream):
    """主人触发(owner_only 由框架前置放行)→ 补齐引用配额并把 /赛事列表 透传引擎。

    block=True 抢在 catch-all 前,catch-all 的 refresh_ref 不会跑,本 handler
    必须自己登记 msg_id,否则引擎生成的列表没有可用引用会被丢弃。
    """
    _state.started = True
    event = _mock_event(is_group=True, group_id='GML', user_id='UML',
                        content='赛事列表', message_id='M_ML')

    await dispatcher.lgtbot_match_list(event, None)

    # 配额引用已登记到群 key(不污染 u:<uid>)
    assert quota._active_ref['g:GML'][0]['ref_value'] == 'M_ML'
    assert 'u:UML' not in quota._active_ref
    # 已起线程把指令派进引擎(patched_downstream 把 Thread.start 换成 noop mock)
    assert patched_downstream['thread_start'].called


async def test_match_list_replies_when_engine_not_ready(patched_downstream):
    """引擎未就绪 → 回提示,不派发。"""
    _state.started = False
    event = _mock_event(is_group=True, group_id='G1', user_id='U1',
                        content='赛事列表', message_id='M1')
    event.reply = AsyncMock()
    await dispatcher.lgtbot_match_list(event, None)
    event.reply.assert_awaited_once()
    assert '引擎尚未就绪' in event.reply.await_args.args[0]


async def test_welcome_menu_full_volume_cmd_line(monkeypatch):
    """欢迎菜单:非全量群追加「全量申请」内联指令行;全量群 / 私信不追加。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    monkeypatch.setattr(dispatcher, '_resolve_menu_logo', AsyncMock(return_value=None))

    async def _menu_md(ev):
        ev.reply = AsyncMock()
        await dispatcher._send_welcome_menu(ev)
        return ev.reply.await_args.args[0]

    # 非全量群 → 追加
    md = await _menu_md(_mock_event(is_group=True, group_id='GNORM', user_id='U1'))
    assert buttons.MENU_FULL_VOLUME_CMD_MD.strip() in md
    assert 'qqbot-cmd-input text="全量申请"' in md
    # 全量群 → 不追加
    mark_push_group('GFULL')
    md = await _menu_md(_mock_event(is_group=True, group_id='GFULL', user_id='U1'))
    assert '全量申请' not in md
    # 私信 → 不追加
    md = await _menu_md(_mock_event(is_direct=True, user_id='U1'))
    assert '全量申请' not in md


def test_capture_pending_game_name_group_and_dm():
    """「/新游戏 X …」记 pending 游戏名(第一个 token,群 / 私聊各自 key);
    裸「/新游戏」与「/随机游戏」不记。"""
    _state.pending_new_game_name.clear()
    ev_g = _mock_event(is_group=True, group_id='G1')
    dispatcher._capture_pending_game_name('/新游戏 决胜五子 单机', ev_g, 'G1', 'U1')
    assert _state.pending_new_game_name.get('g:G1') == '决胜五子'   # 只取第一个 token

    ev_d = _mock_event(is_direct=True, user_id='U1')
    dispatcher._capture_pending_game_name('/新游戏 炼金术士', ev_d, '', 'U1')
    assert _state.pending_new_game_name.get('u:U1') == '炼金术士'

    _state.pending_new_game_name.clear()
    dispatcher._capture_pending_game_name('/新游戏', ev_g, 'G1', 'U1')      # 裸命令无名
    dispatcher._capture_pending_game_name('/随机游戏', ev_g, 'G1', 'U1')    # 随机游戏无名
    assert _state.pending_new_game_name == {}


# ─────────────────────────────────────────────────────────────────────────
# 群管 /中断 → 预约「强制中断游戏」按钮
# ─────────────────────────────────────────────────────────────────────────

def _mark(content, *, role='', is_group=True, gid='G1'):
    """跑一次 _mark_force_interrupt_hint,返回**是否打上了任何标记**。

    私信场景刻意仍传一个非空 gid(频道私信带 channel_id,dispatcher 传进来的 gid 就是它)
    只判断"gid 有没有值"的闸会放行私信,断言必须能看出来。
    """
    from plugins.LGTBot_ElainaBot.mod import state as _st
    _st.force_interrupt_hints.clear()
    ev = _mock_event(is_group=is_group, is_direct=not is_group,
                     group_id=gid if is_group else '', user_id='U1',
                     content=content)
    ev.channel_id = '' if is_group else gid
    ev.member_role = role
    dispatcher._mark_force_interrupt_hint(ev, content, gid)
    return bool(_st.force_interrupt_hints)


@pytest.mark.parametrize('role', ['owner', 'admin'])
def test_interrupt_hint_marked_for_group_admins(role):
    """群主 / 群管理员发 /中断 → 打标记(随后那条投票广播会挂强制中断按钮)。"""
    assert _mark('/中断', role=role) is True


@pytest.mark.parametrize('role', ['', 'member', 'MEMBER', None])
def test_interrupt_hint_not_marked_for_plain_members(role):
    """★ 普通玩家发 /中断 → 不打标记 → 广播上不会出现任何按钮(需求即口径)。"""
    assert _mark('/中断', role=role or '') is False


@pytest.mark.parametrize('content', ['/中断', '中断', '#中断'])
def test_interrupt_hint_accepts_command_variants(content):
    """带不带 / # 前缀都是同一条投票指令。"""
    assert _mark(content, role='admin') is True


@pytest.mark.parametrize('content', [
    '/中断 取消',      # 反向操作:取消中断,不该给强制中断的近路
    '%中断',           # 群管强制中断本身(有专属 handler,不走这里)
    '/中断游戏',       # 不是这条指令
    '/新游戏 中断',
])
def test_interrupt_hint_ignores_other_commands(content):
    assert _mark(content, role='owner') is False


def test_interrupt_hint_group_only():
    """私信没有群管概念,也没有「强制中断」这条授权路径。"""
    assert _mark('/中断', role='owner', is_group=False) is False


# ─────────────────────────────────────────────────────────────────────────
# 重启:可选更新内容 + 等待中房间通知的四条路径
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('cmd,want', [
    ('重启', ''),
    ('重启 修复了图床', '修复了图床'),
    ('重启   前后空格  ', '前后空格'),
])
def test_restart_pattern_captures_optional_reason(cmd, want):
    import re as _re
    m = _re.match(dispatcher._P_RESTART, cmd)
    assert m is not None, cmd
    assert ((m.group(1) or '').strip()) == want


async def test_restart_command_notifies_rooms_except_origin(monkeypatch):
    """★ 指令重启:带上更新内容通知等待中房间,**排除发起群**(回执就在眼前)。

    释放引擎会把等待中房间全部解散(上游 Terminate 后回调清表),房间必须在 ``check_and_prepare_restart``
    之**前**快照,否则通知拿到的永远是空表。
    """
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    _state.waiting_rooms['g:GWAIT'] = {'target_id': 'GWAIT', 'is_uid': False,
                                      'game': 'X', 'since': 0}

    def fake_check():
        _state.waiting_rooms.clear()          # ← 释放引擎的真实副作用
        return True, '🔁 正在重启'

    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart', fake_check)
    monkeypatch.setattr(dispatcher, 'schedule_exec_after', lambda *a, **k: None)
    monkeypatch.setattr(dispatcher.metrics, 'record_restart', lambda: None)
    seen = {}

    async def fake_notify(reason='', *, skip_keys=frozenset(), rooms=None):
        seen.update(reason=reason, skip=set(skip_keys), rooms=rooms)
        return 0

    monkeypatch.setattr(dispatcher, '_notify_restart_rooms', fake_notify)
    import re as _re
    ev = _mock_event(is_group=True, group_id='GORIGIN', user_id='U1', content='重启 新版本')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_restart(ev, _re.match(dispatcher._P_RESTART, '重启 新版本'))

    assert seen['reason'] == '新版本'
    assert seen['skip'] == {'g:GORIGIN'}      # 发起群不再重复收
    # ★ 快照在释放引擎之前取到了那个房间
    assert [r['target_id'] for r in seen['rooms']] == ['GWAIT']


async def test_restart_command_from_dm_skips_nothing(monkeypatch):
    """私信里发起重启:没有「发起群」可排除,全部等待中房间照常通知。"""
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart',
                        lambda: (True, 'ok'))
    monkeypatch.setattr(dispatcher, 'schedule_exec_after', lambda *a, **k: None)
    monkeypatch.setattr(dispatcher.metrics, 'record_restart', lambda: None)
    seen = {}

    async def fake_notify(reason='', *, skip_keys=frozenset(), rooms=None):
        seen['skip'] = set(skip_keys)
        return 0

    monkeypatch.setattr(dispatcher, '_notify_restart_rooms', fake_notify)
    import re as _re
    ev = _mock_event(is_direct=True, user_id='U1', content='重启')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_restart(ev, _re.match(dispatcher._P_RESTART, '重启'))
    assert seen['skip'] == set()


async def test_restart_commands_in_full_groups_need_a_mention(monkeypatch, _bot_named):
    """★ 全量群里主人随口说「重启」「计划重启」不触发:没叫机器人当闲聊(消息照常登记进引用池),@ 了才执行。"""
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    calls = []
    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart', lambda: calls.append('restart') or (False, '有对局'))
    monkeypatch.setattr(dispatcher, 'set_planned_mode', lambda *a: calls.append('planned') or (False, '已取消'))
    cases = ((dispatcher.lgtbot_restart, dispatcher._P_RESTART, '重启'), (dispatcher.lgtbot_planned_restart, dispatcher._P_PLANNED, '计划重启'))
    for handler, pattern, text in cases:
        ev = _text_at_event(text)
        ev.reply = AsyncMock()
        await handler(ev, re.match(pattern, text))
        ev.reply.assert_not_awaited()
    assert calls == []
    assert [r['ref_value'] for r in quota._active_ref['g:FULL_GROUP']] == ['M_TEXTAT']
    for handler, pattern, text in cases:
        ev = _text_at_event(text)
        ev.is_at_self = True
        ev.reply = AsyncMock()
        await handler(ev, re.match(pattern, text))
        ev.reply.assert_awaited_once()
    ev = _text_at_event('@LGTBot 重启')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_restart(ev, re.match(dispatcher._P_RESTART, '重启'))       # 框架剥掉开头的文字 @ 再匹配
    assert calls == ['restart', 'planned', 'restart']


async def test_reload_release_notifies_cleared_rooms_with_fixed_reason(monkeypatch):
    """★ 热重载换引擎:先快照等待中房间再释放;释放成功才推「即将重启」,更新内容固定为「框架功能更新」,并清空等待中 / 进行中两张表(没收到解散广播的残留不跨引擎留下);
    有进行中的对局释放不了就复用旧引擎、不推也不清。"""
    seen, marks = [], []

    async def fake_notify(reason='', *, skip_keys=frozenset(), rooms=None):
        seen.append((reason, [r['key'] for r in rooms]))
        return 0

    monkeypatch.setattr(dispatcher, '_notify_restart_rooms', fake_notify)
    monkeypatch.setattr(dispatcher.boot, 'mark_engine_running', marks.append)
    monkeypatch.setattr(_state, 'started', True)
    _state.waiting_rooms['u:U1'] = {'target_id': 'U1', 'is_uid': True, 'game': 'X', 'since': 0}
    _state.waiting_rooms['u:LEFT'] = {'target_id': 'LEFT', 'is_uid': True, 'game': 'X', 'since': 0}
    _state.active_matches['u:OLD'] = {'target_id': 'OLD', 'is_uid': True, 'game': 'X', 'since': 0}
    engine = dispatcher.boot.LGTBot_ElainaBot

    monkeypatch.setattr(engine, 'release_bot_if_not_processing_games', lambda: False)
    assert await dispatcher.release_engine_for_reload() is False
    assert seen == [] and marks == [] and _state.started is True
    assert 'u:LEFT' in _state.waiting_rooms and 'u:OLD' in _state.active_matches

    def release_ok():
        _state.waiting_rooms.pop('u:U1')      # ← 释放引擎时解散广播清掉的房间;u:LEFT 是收不到广播的残留
        return True

    monkeypatch.setattr(engine, 'release_bot_if_not_processing_games', release_ok)
    assert await dispatcher.release_engine_for_reload() is True
    assert seen == [('框架功能更新', ['u:U1', 'u:LEFT'])] and marks == [False] and _state.started is False
    assert _state.waiting_rooms == {} and _state.active_matches == {}


@pytest.fixture
def _no_reload_reason():
    _state.take_reload_reason()
    yield
    _state.take_reload_reason()


async def test_reload_notice_uses_reason_filled_in_bridge_update(monkeypatch, _no_reload_reason):
    """★ 面板更新桥接层时填写的更新内容只给这次热重载换引擎:释放成功才取出,用过即清;有进行中的对局释放不了时留给之后的换引擎;留空则通知不带更新内容;过期作废。"""
    seen = []

    async def fake_notify(reason='', *, skip_keys=frozenset(), rooms=None):
        seen.append(reason)
        return 0

    monkeypatch.setattr(dispatcher, '_notify_restart_rooms', fake_notify)
    monkeypatch.setattr(dispatcher.boot, 'mark_engine_running', lambda v: None)
    monkeypatch.setattr(_state, 'started', True)
    released = {'ok': False}
    monkeypatch.setattr(dispatcher.boot.LGTBot_ElainaBot, 'release_bot_if_not_processing_games', lambda: released['ok'])

    _state.set_reload_reason('  修复若干问题 ')
    assert await dispatcher.release_engine_for_reload() is False
    released['ok'] = True
    assert await dispatcher.release_engine_for_reload() is True
    assert await dispatcher.release_engine_for_reload() is True
    _state.set_reload_reason('')
    assert await dispatcher.release_engine_for_reload() is True
    monkeypatch.setattr(_state, '_RELOAD_REASON_TTL', -1.0)
    _state.set_reload_reason('过期的内容')
    assert await dispatcher.release_engine_for_reload() is True
    assert seen == ['修复若干问题', '框架功能更新', '', '框架功能更新']


async def test_restart_command_rejected_sends_nothing(monkeypatch):
    """有进行中对局被拒 → 不通知任何房间(压根没重启)。"""
    monkeypatch.setattr(dispatcher.helpers, 'is_foreign_event', lambda e: False)
    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart',
                        lambda: (False, '⚠️ 有对局'))
    called = []
    monkeypatch.setattr(dispatcher, '_notify_restart_rooms',
                        lambda *a, **k: called.append(1))
    import re as _re
    ev = _mock_event(is_group=True, group_id='G1', user_id='U1', content='重启')
    ev.reply = AsyncMock()
    await dispatcher.lgtbot_restart(ev, _re.match(dispatcher._P_RESTART, '重启'))
    assert called == []


# ─────────────────────────────────────────────────────────────────────────
# text_at_as_mention:复制粘贴出来的「@机器人名称」文本前缀
# ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def _bot_named(monkeypatch):
    """让 helpers.get_sender 返回一个带 _bot_name 的桩;返回可改名的容器。"""
    box = {'name': 'LGTBot'}
    monkeypatch.setattr(dispatcher.helpers, 'get_sender',
                        lambda appid='': SimpleNamespace(_bot_name=box['name']))
    return box


def test_text_at_as_mention_module_default_is_on():
    """★ 配置加载整个失败时兜底的就是这个模块默认值。"""
    assert dispatcher.TEXT_AT_AS_MENTION is True


def _text_at_event(content):
    return _mock_event(
        event_type=dispatcher.GROUP_MESSAGE_CREATE,
        is_group=True, group_id='FULL_GROUP', user_id='U1',
        message_id='M_TEXTAT', content=content,
        is_at_self=False,          # 文本 @ 不带 mentions,框架判定为没 @
    )


async def test_text_at_prefix_counts_as_mention(patched_downstream, _bot_named,
                                                monkeypatch):
    """★ 开关打开时,「@机器人名称 指令」要剥掉前缀后照常进引擎 ——
    复制粘贴出来的 @ 是纯文本,QQ 不给 mentions,不特判就整条被当日常对话丢掉。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    _state.started = True

    await dispatcher.lgtbot_dispatch(_text_at_event('@LGTBot /新游戏 决胜五子'), None)

    patched_downstream['log_incoming'].assert_called_once()
    assert patched_downstream['log_incoming'].call_args[0][2] == '/新游戏 决胜五子'
    patched_downstream['thread_start'].assert_called_once()


async def test_text_at_prefix_ignored_when_switch_off(patched_downstream,
                                                      _bot_named, monkeypatch):
    """★ 开关关闭 = 只认真实 @,文本前缀原样按日常对话挡掉。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', False)
    _state.started = True

    await dispatcher.lgtbot_dispatch(_text_at_event('@LGTBot /新游戏 决胜五子'), None)

    patched_downstream['thread_start'].assert_not_called()


async def test_text_at_only_strips_the_bots_own_name(patched_downstream,
                                                     _bot_named, monkeypatch):
    """@ 的是别人 → 与本 bot 无关,照旧挡掉,不能被前缀匹配误放行。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    _state.started = True

    await dispatcher.lgtbot_dispatch(_text_at_event('@隔壁机器人 /新游戏'), None)

    patched_downstream['thread_start'].assert_not_called()


async def test_text_at_falls_back_to_blocking_without_a_bot_name(
        patched_downstream, _bot_named, monkeypatch):
    """★ 名字还没拉到(启动早期)时不能瞎猜 —— 退化成只认真实 @,
    否则空名字会让 '@' 开头的任意消息都被当成 @ 机器人。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    _bot_named['name'] = ''
    _state.started = True

    await dispatcher.lgtbot_dispatch(_text_at_event('@ 随便说点什么'), None)

    patched_downstream['thread_start'].assert_not_called()


async def test_real_at_is_untouched_by_the_switch(patched_downstream,
                                                  _bot_named, monkeypatch):
    """真实 @(is_at_self=True)与开关无关,内容一个字都不该被动。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', False)
    _state.started = True

    event = _mock_event(
        event_type=dispatcher.GROUP_MESSAGE_CREATE,
        is_group=True, group_id='FULL_GROUP', user_id='U1',
        message_id='M_REALAT', content='/新游戏 决胜五子', is_at_self=True)
    await dispatcher.lgtbot_dispatch(event, None)

    assert patched_downstream['log_incoming'].call_args[0][2] == '/新游戏 决胜五子'


def _full_group_interrupt(content, *, is_at_self=False, message_id='M_INT'):
    ev = _text_at_event(content)
    ev.is_at_self, ev.message_id, ev.member_role = is_at_self, message_id, 'member'
    ev.reply = AsyncMock()
    return ev


async def test_admin_interrupt_in_full_volume_group_needs_a_mention(patched_downstream, engine_calls,
                                                                     _bot_named, monkeypatch):
    """★ 全量群里的 %中断 与普通指令一样只认 @ 机器人:没 @ 不转发引擎(msg_id 照常登记进引用池)。"""
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    _state.started = True

    await dispatcher.lgtbot_admin_interrupt(_full_group_interrupt('%中断'), None)
    assert engine_calls == []
    assert [r['ref_value'] for r in quota._active_ref['g:FULL_GROUP']] == ['M_INT']

    await dispatcher.lgtbot_admin_interrupt(_full_group_interrupt('%中断', is_at_self=True), None)
    await dispatcher.lgtbot_admin_interrupt(_full_group_interrupt('@LGTBot %中断 42'), None)
    assert engine_calls == [('%中断', 'U1', 'FULL_GROUP'), ('%中断 42', 'U1', 'FULL_GROUP')]


@pytest.mark.parametrize('content, text_at_on', [
    ('@LGTBot %中断', False),            # 文字 @ 开关关闭:只认真实 @
    ('@隔壁机器人 %中断', True),          # @ 的是别人
])
async def test_admin_interrupt_ignores_text_at_that_is_not_for_this_bot(
        patched_downstream, engine_calls, _bot_named, monkeypatch, content, text_at_on):
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', text_at_on)
    _state.started = True
    ev = _full_group_interrupt(content)
    await dispatcher.lgtbot_admin_interrupt(ev, None)
    assert engine_calls == []
    ev.reply.assert_not_awaited()


def test_admin_interrupt_handler_sees_non_at_and_text_at_messages():
    """★ 注册时要 ignore_at_check,正则也得认「@机器人名称 %中断」—— 否则文字 @ 的 %中断 落进 catch-all。"""
    from core.plugin.decorators import _pending_handlers
    h = next(h for h in _pending_handlers if h['func'] is dispatcher.lgtbot_admin_interrupt)
    assert h['ignore_at_check'] is True
    assert h['compiled'].search('@LGTBot %中断') and h['compiled'].search('%中断 42')
    assert not h['compiled'].search('%清除战绩 1 理由')


# ─────────────────────────────────────────────────────────────────────────
# 开局前预热主动消息权限
# ─────────────────────────────────────────────────────────────────────────


def test_new_game_prewarms_group_push_permission(monkeypatch):
    """★ 非全量群收不到 GROUP_MESSAGE_CREATE,note_group_message 那条快速通道对它们不生效。"""
    seen = []
    monkeypatch.setattr(dispatcher.helpers, 'refresh_group_push_permission', lambda gid: seen.append(gid))

    dispatcher._prewarm_push_permission('G1', '/新游戏 决胜五子')
    dispatcher._prewarm_push_permission('G2', '随机游戏')
    dispatcher._prewarm_push_permission('G3', '加入')
    assert seen == ['G1', 'G2', 'G3']

    seen.clear()
    dispatcher._prewarm_push_permission('G9', '今天天气真好')   # 不是开局指令
    dispatcher._prewarm_push_permission('', '/新游戏 决胜五子')  # 私信没有群号
    assert seen == []


async def test_dispatch_hooks_the_push_permission_prewarm(patched_downstream, monkeypatch):
    """★ 光有 helper 不够:派发链路上真的调了才有用。"""
    seen = []
    monkeypatch.setattr(dispatcher.helpers, 'refresh_group_push_permission',
                        lambda gid: seen.append(gid))
    _state.started = True

    await dispatcher.lgtbot_dispatch(_mock_event(
        event_type=dispatcher.GROUP_AT_MESSAGE_CREATE, is_group=True,
        group_id='GNEWGAME', user_id='U1', message_id='M1',
        content='/新游戏 决胜五子'), None)

    assert seen == ['GNEWGAME']


# ─────────────────────────────────────────────────────────────────────────
# 身份异常:发送者 id 为空的事件绝不进引擎
# ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def engine_calls(monkeypatch):
    """记下真正派进引擎的调用(派发线程改成同步执行 target)。"""
    from plugins.LGTBot_ElainaBot.mod import boot
    sent = []
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message', lambda *a: sent.append(a))
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_private_message', lambda *a: sent.append(a))
    monkeypatch.setattr(dispatcher.threading, 'Thread',
                        lambda target, args, daemon=True: type(
                            'T', (), {'start': lambda s: target(*args)})())
    return sent


def _anon(user_id='', **kw):
    ev = _mock_event(user_id=user_id, **kw)
    ev.reply = AsyncMock()
    return ev


@pytest.mark.parametrize('user_id', ['', '   '])
async def test_anonymous_group_message_never_reaches_engine(patched_downstream, engine_calls, user_id):
    """★ 群里身份为空的 @ 消息:不进引擎、不登记被动引用、不写回昵称,回一条提示并挂官方群 / 问题反馈按钮。"""
    _state.started = True
    ev = _anon(user_id, is_group=True, group_id='G_ANON', message_id='M_ANON', content='/新游戏 决胜五子')

    await dispatcher.lgtbot_dispatch(ev, None)

    assert engine_calls == []
    assert quota._active_ref == {}
    patched_downstream['note_username'].assert_not_called()
    ev.reply.assert_awaited_once_with(dispatcher._ANONYMOUS_NOTICE,
                                      buttons=dispatcher.buttons.build_support_buttons())


async def test_anonymous_dm_is_dropped_without_reply(patched_downstream, engine_calls):
    """私信里身份为空:没有可回复的对象,只拦不回。"""
    _state.started = True
    ev = _anon(event_type=dispatcher.C2C_MESSAGE_CREATE, is_direct=True,
               message_id='M_DM', content='/新游戏 决胜五子')

    await dispatcher.lgtbot_dispatch(ev, None)

    assert engine_calls == []
    ev.reply.assert_not_awaited()


async def test_anonymous_button_click_never_reaches_engine(patched_downstream, engine_calls):
    _state.started = True
    ev = _anon(is_group=True, group_id='G_ANON', event_id='E_ANON', content='/加入')

    await dispatcher.lgtbot_interaction_dispatch(ev, None)

    ev.set_callback_code.assert_called_once_with(0)
    assert engine_calls == [] and quota._active_ref == {}
    ev.reply.assert_awaited_once()


async def test_anonymous_admin_interrupt_cannot_borrow_the_engine_admin(patched_downstream, engine_calls, monkeypatch):
    """★ 身份为空时 member_role 同样不可信:标着群管理也不能换成引擎管理员身份去中断对局。"""
    from plugins.LGTBot_ElainaBot.mod import config as _config
    _state.started = True
    monkeypatch.setattr(_config, 'ADMIN_UIDS', ('OWNER_UID',))
    ev = _anon(is_group=True, group_id='G_ANON', message_id='M_ANON', content='%中断')
    ev.member_role = 'admin'

    await dispatcher.lgtbot_admin_interrupt(ev, None)

    assert engine_calls == []
    ev.reply.assert_awaited_once()


async def test_anonymous_match_list_never_reaches_engine(patched_downstream, engine_calls):
    _state.started = True
    ev = _anon(is_group=True, group_id='G_ANON', message_id='M_ANON', content='赛事列表')

    await dispatcher.lgtbot_match_list(ev, None)

    assert engine_calls == []

