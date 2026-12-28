#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""callbacks 模块测试 —— cb_match_event 的 game_over 分支 + 私信直推/丢弃。

被测行为:
  · 结算广播(kind='game_over')在 pending_buttons 挂「📊 查看战绩 +
    🔄 重开一局」,重开按钮 data 为 ``/新游戏 <当前游戏名>``
  · 游戏名从 state.current_game 回查并**取完即清**(对局已随结算释放)
  · current_game 无记录时退化为仅「查看战绩」单按钮
  · kind='game_over_unrecorded'(结算带「游戏结果不记录」)不挂「查看
    战绩」;此时游戏名也未知则整组不挂(pending_buttons 无该 key)
  · 只动本 target 的状态,不串别的群/用户
  · ``_send_text_quota_managed`` 私信无有效引用时的三种模式:白名单外
    丢弃 / DM_PUSH_ALL 全员主动直推 / 白名单命中直推
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest


# conftest.py 已 inject 假 boot,这里安全 import
from plugins.LGTBot_ElainaBot.mod import callbacks, state
from plugins.LGTBot_ElainaBot.mod.messaging import quota


def mark_push_group(gid: str, ok: bool = True) -> None:
    """把某群标记成(不)可主动推送 —— 直接写 helpers 的 TTL 缓存。

    预置一条远期不过期的缓存项,等价于「DB 里该群 allow_proactive_msg 是 ok」。
    """
    import time as _t
    from plugins.LGTBot_ElainaBot.mod import helpers as _h
    _h._push_cache()[gid] = (ok, _t.time() + 3600)


def mark_full_group(gid: str, ok: bool = True) -> None:
    """把某群标记成(不)是全量群 —— 同上,写 helpers 的全量权限缓存。"""
    import time as _t
    from plugins.LGTBot_ElainaBot.mod import helpers as _h
    _h._full_cache()[gid] = (ok, _t.time() + 3600)



@pytest.fixture(autouse=True)
def _clean_active_matches():
    """state.active_matches 逐测清理避免串扰(与 conftest 持久 dict 同源)。"""
    state.active_matches.clear()
    yield
    state.active_matches.clear()


def _active_pairs():
    """把 state.active_matches 摊平成 {(target_id, is_uid)} 便于断言。"""
    return {(r['target_id'], r['is_uid']) for r in state.active_matches.values()}


def _flat_buttons(key: str) -> list[dict]:
    rows = state.pending_buttons.get(key) or []
    return [b for row in rows for b in row]


def test_match_event_game_over_attaches_buttons_and_clears_game():
    state.current_game['g:123'] = '差值投标'

    callbacks.cb_match_event('123', False, 'game_over', '')

    by_data = {b['data']: b for b in _flat_buttons('g:123')}
    # 两个按钮:查看战绩(style=1) + 重开一局(style=4),都是 type=2 回填输入框
    assert by_data['/战绩']['style'] == 1
    assert by_data['/战绩']['type'] == 2
    assert by_data['/新游戏 差值投标']['style'] == 4
    assert by_data['/新游戏 差值投标']['type'] == 2
    # 本插件按钮约定:不带 enter 字段(button_enter_to_send 会把 type=2+enter 转 type=1)
    assert all('enter' not in b for b in by_data.values())
    # 游戏名取完即清
    assert 'g:123' not in state.current_game


def test_match_event_game_over_without_known_game_only_record_button():
    assert 'u:9' not in state.current_game

    callbacks.cb_match_event('9', True, 'game_over', '')

    datas = [b['data'] for b in _flat_buttons('u:9')]
    assert datas == ['/战绩']


def test_match_event_game_over_unrecorded_omits_record_button():
    """「游戏结果不记录」的结算(单机 / 非正式局)—— 本局没进战绩,只挂重开。"""
    state.current_game['g:55'] = '差值投标'

    callbacks.cb_match_event('55', False, 'game_over_unrecorded', '')

    datas = [b['data'] for b in _flat_buttons('g:55')]
    assert datas == ['/新游戏 差值投标']
    assert 'g:55' not in state.current_game


def test_match_event_game_over_unrecorded_without_game_no_buttons():
    """不记录 + 游戏名也未知 —— 两个按钮都凑不齐,整组不挂。"""
    assert 'u:7' not in state.current_game

    callbacks.cb_match_event('7', True, 'game_over_unrecorded', '')

    assert 'u:7' not in state.pending_buttons


def test_match_event_game_over_does_not_touch_other_targets():
    state.current_game['g:1'] = '差值投标'
    state.current_game['g:2'] = '田忌赛马'

    callbacks.cb_match_event('1', False, 'game_over', '')

    assert 'g:1' not in state.current_game
    assert state.current_game.get('g:2') == '田忌赛马'
    assert 'g:2' not in state.pending_buttons


# ─────────────────────────────────────────────────────────────────────────
# 私信主动直推 / 丢弃:_send_text_quota_managed 的模式分支
# (conftest 每测清空 quota._active_ref → 私信必然处于「无有效引用」状态,
#  正好落在 直推 vs 丢弃 的决策点上)
# ─────────────────────────────────────────────────────────────────────────


def _fake_sender():
    sender = MagicMock()
    sender.send_to_user = AsyncMock()
    sender.send_to_group = AsyncMock()
    return sender


def _patch_send_env(monkeypatch, sender, *, push_all, whitelist=frozenset()):
    monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', push_all)
    monkeypatch.setattr(callbacks, 'SANDBOX_DM_USERS', whitelist)
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)


async def test_dm_without_ref_dropped_in_legacy_mode(monkeypatch):
    """白名单外私信 + 无有效 msg_id → 丢弃,不触发任何发送。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False)

    await callbacks._send_text_quota_managed('USER_X', True, 'hello', None)

    sender.send_to_user.assert_not_called()


async def test_dm_without_ref_pushed_in_all_mode(monkeypatch):
    """['all'] 全员直推:同样场景改走主动消息(kwargs 无 msg_id/event_id)。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=True)

    await callbacks._send_text_quota_managed('USER_X', True, 'hello', None)

    sender.send_to_user.assert_awaited_once()
    args, kwargs = sender.send_to_user.call_args
    assert args == ('USER_X', 'hello')
    assert 'msg_id' not in kwargs and 'event_id' not in kwargs


async def test_dm_whitelist_member_pushed_others_dropped(monkeypatch):
    """白名单模式:命中的用户直推,未命中的仍丢弃。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False,
                    whitelist=frozenset({'SANDBOX_U'}))

    await callbacks._send_text_quota_managed('SANDBOX_U', True, 'hi', None)
    sender.send_to_user.assert_awaited_once()

    sender.send_to_user.reset_mock()
    await callbacks._send_text_quota_managed('OTHER_U', True, 'hi', None)
    sender.send_to_user.assert_not_called()


async def test_dm_without_ref_borrows_the_players_group_msg_id(monkeypatch):
    """★ 私信没有自己的引用:借玩家本人在群里发的消息的 msg_id 私聊并挂刷新按钮,借走的次数记在群的引用池里。"""
    sender = _fake_sender()
    sender.send_to_user = AsyncMock(return_value=_OK)
    _patch_send_env(monkeypatch, sender, push_all=False)
    quota.refresh_ref('g:G1', 'msg_id', 'GM', 'APP', uid='USER_X')

    await callbacks._send_text_quota_managed('USER_X', True, 'hello', None)

    args, kwargs = sender.send_to_user.call_args
    assert args == ('USER_X', 'hello') and kwargs['msg_id'] == 'GM'
    assert kwargs['buttons'] == [quota.build_refresh_button()]
    assert quota._active_ref['g:G1'][0]['count'] == 1


async def test_dm_uses_its_own_ref_or_direct_push_before_borrowing(monkeypatch):
    """自己的私信引用、全员直推都优先于借群引用,群里的次数不动。"""
    sender = _fake_sender()
    sender.send_to_user = AsyncMock(return_value=_OK)
    _patch_send_env(monkeypatch, sender, push_all=False)
    quota.refresh_ref('g:G1', 'msg_id', 'GM', 'APP', uid='USER_X')
    quota.refresh_ref('u:USER_X', 'msg_id', 'DM', 'APP')
    await callbacks._send_text_quota_managed('USER_X', True, 'a', None)
    assert sender.send_to_user.call_args.kwargs['msg_id'] == 'DM'
    quota.drop_ref('u:USER_X', 'DM')
    _patch_send_env(monkeypatch, sender, push_all=True)
    await callbacks._send_text_quota_managed('USER_X', True, 'b', None)
    assert 'msg_id' not in sender.send_to_user.call_args.kwargs
    assert quota._active_ref['g:G1'][0]['count'] == 0


@pytest.mark.parametrize('code, global_pause', [(40054004, False), (40054013, False), (40034024, True)])
async def test_refused_borrow_is_refunded_and_paused(monkeypatch, code, global_pause):
    """★ 借来的群引用被拒:退回群里的这次;非好友只停这个玩家,越权(机器人还不能借)全局暂停;这条私信不再重试。"""
    sender = _fake_sender()
    sender.send_to_user = AsyncMock(return_value=_err(code))
    _patch_send_env(monkeypatch, sender, push_all=False)
    quota.refresh_ref('g:G1', 'msg_id', 'GM', 'APP', uid='USER_X')
    quota.refresh_ref('g:G1', 'msg_id', 'GM2', 'APP', uid='USER_Y')

    await callbacks._send_text_quota_managed('USER_X', True, 'hello', None)

    assert sender.send_to_user.await_count == 1
    assert [r['count'] for r in quota._active_ref['g:G1']] == [0, 0]
    assert quota.borrow_group_ref('USER_X') is None
    assert (quota.borrow_group_ref('USER_Y') is None) == global_pause


async def test_dead_borrowed_ref_is_dropped_from_the_group_pool(monkeypatch):
    """借来的群引用被 QQ 判失效(过期 / 次数已满)→ 从群的引用池移走,换本人的下一条再借。"""
    sender = _fake_sender()
    sender.send_to_user = AsyncMock(side_effect=[_err(40034005), _OK])
    _patch_send_env(monkeypatch, sender, push_all=False)
    quota.refresh_ref('g:G1', 'msg_id', 'OLD', 'APP', uid='USER_X')
    quota.refresh_ref('g:G1', 'msg_id', 'NEW', 'APP', uid='USER_X')

    await callbacks._send_text_quota_managed('USER_X', True, 'hello', None)

    assert [c.kwargs['msg_id'] for c in sender.send_to_user.await_args_list] == ['OLD', 'NEW']
    assert [r['ref_value'] for r in quota._active_ref['g:G1']] == ['NEW']


# ─────────────────────────────────────────────────────────────────────────
# 配额耗尽指标口径:仅统计「无主动直推资格」目标(全量群 / 沙箱私信不计)
# ─────────────────────────────────────────────────────────────────────────


def _exhaust_ref(key):
    """建一个 TTL 内引用并把被动额度用尽(按场景 4 或 5 条)→ 之后 try_consume
    返回 None、has_valid_ref 仍为 True(即「真耗尽」而非「无上下文」)。"""
    quota.refresh_ref(key, 'msg_id', 'M1', 'APP')
    for _ in range(quota.ref_quota(key)):
        quota.try_consume_ref(key)


async def test_active_push_daily_limit_falls_back_to_refresh(monkeypatch):
    """全量群今日主动消息用满 → 失去直推资格,退回「阻塞等刷新」机制;
    额度未满时照常直推。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.metrics, 'record_quota_exhausted', lambda: None)
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda *a: None)
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    waited = []
    monkeypatch.setattr(callbacks.metrics, 'record_quota_wait_timeout',
                        lambda: waited.append(1))
    # 普通群配额满会阻塞等刷新 → mock 成立即返回 None(等待超时)
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume',
                        AsyncMock(return_value=None))
    mark_push_group('GLIM')
    key = callbacks.helpers.target_key('GLIM', False)

    # ① 额度未满(已用 999 < 1000)→ 直推,不进等待分支
    monkeypatch.setattr(callbacks.metrics, 'active_push_used', lambda t, u: 999)
    _exhaust_ref(key)
    await callbacks._send_text_quota_managed('GLIM', False, 'hi', None)
    sender.send_to_group.assert_awaited_once()
    assert waited == []                       # 没走等待路径

    # ② 额度用满(1000/1000)→ 退回等待刷新;超时后**不强发**(QQ 必拒)
    sender.send_to_group.reset_mock()
    monkeypatch.setattr(callbacks.metrics, 'active_push_used', lambda t, u: 1000)
    _exhaust_ref(key)
    await callbacks._send_text_quota_managed('GLIM', False, 'hi2', None)
    assert waited == [1]                      # 进了等待分支且超时
    sender.send_to_group.assert_not_called()  # 额度已满,不白烧一次调用


def test_active_push_allowed_gate():
    """_active_push_allowed:上限 0 = 不限制;未满 True;达到 / 超过上限 False。"""
    orig = callbacks.ACTIVE_PUSH_DAILY_LIMIT
    used_val = {'n': 0}
    real_used = callbacks.metrics.active_push_used
    callbacks.metrics.active_push_used = lambda t, u: used_val['n']
    try:
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 0          # 不限制
        used_val['n'] = 10 ** 9
        assert callbacks._active_push_allowed('G', False) is True
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = 1000
        used_val['n'] = 999
        assert callbacks._active_push_allowed('G', False) is True
        used_val['n'] = 1000                           # 达到上限即禁止
        assert callbacks._active_push_allowed('G', False) is False
        used_val['n'] = 1001
        assert callbacks._active_push_allowed('G', False) is False
    finally:
        callbacks.ACTIVE_PUSH_DAILY_LIMIT = orig
        callbacks.metrics.active_push_used = real_used


async def test_quota_exhausted_not_counted_for_full_volume_group(monkeypatch):
    """全量群配额耗尽后可无缝转主动消息、无影响 → 不计入配额压力。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    calls = []
    monkeypatch.setattr(callbacks.metrics, 'record_quota_exhausted', lambda: calls.append(1))
    key = callbacks.helpers.target_key('GFULL', False)
    _exhaust_ref(key)
    mark_push_group('GFULL')          # 标记全量群 → is_active_push True

    await callbacks._send_text_quota_managed('GFULL', False, 'hi', None)

    assert calls == []                             # 未计入
    sender.send_to_group.assert_awaited_once()     # 仍走主动消息送达


async def test_quota_exhausted_counted_for_normal_group(monkeypatch):
    """普通群配额耗尽无主动兜底(阻塞等刷新)→ 计入配额压力。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    calls = []
    monkeypatch.setattr(callbacks.metrics, 'record_quota_exhausted', lambda: calls.append(1))
    monkeypatch.setattr(callbacks.metrics, 'record_quota_wait_timeout', lambda: None)
    # 普通群耗尽会阻塞等刷新 → mock 立即返回 None,避免测试挂满超时
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume', AsyncMock(return_value=None))
    key = callbacks.helpers.target_key('GNORM', False)
    _exhaust_ref(key)                              # 不标记可主动推送

    await callbacks._send_text_quota_managed('GNORM', False, 'hi', None)

    assert calls == [1]                            # 计入一次


# ─────────────────────────────────────────────────────────────────────────
# 崩溃中断通知:进行中对局缓存(事件流维护)+ fan-out 去重 + 发送分支
# ─────────────────────────────────────────────────────────────────────────


def test_match_event_game_started_adds_active_targets():
    """真正开局(game_started)→ 记入 active_matches;群局与私聊局都进。"""
    callbacks.cb_match_event('777', False, 'game_started', '')
    callbacks.cb_match_event('U_HOST', True, 'game_started', '')
    assert _active_pairs() == {('777', False), ('U_HOST', True)}


def test_match_event_game_name_snapshotted_from_current_game():
    """game_started 广播本身无 brief → 游戏名从此前 new_game 写入的 current_game 快照。"""
    callbacks.cb_match_event('777', False, 'new_game', '五子棋')  # 建房,写 current_game
    callbacks.cb_match_event('777', False, 'game_started', '')     # 开局,game_name 为空
    rec = state.active_matches['g:777']
    assert rec['game'] == '五子棋'
    assert rec['target_id'] == '777' and rec['is_uid'] is False
    assert isinstance(rec['since'], float)


def test_match_event_waiting_room_not_active():
    """等待房间(new_game)不发 game_started → 不算进行中,不进 active_matches。"""
    callbacks.cb_match_event('888', False, 'new_game', '五子棋')
    assert ('888', False) not in _active_pairs()


def test_match_event_game_over_discards():
    """结束事件 → 从 active_matches 移除本 target(群局)。"""
    callbacks.cb_match_event('888', False, 'game_started', '')
    callbacks.cb_match_event('999', False, 'game_started', '')
    callbacks.cb_match_event('888', False, 'game_over', '')
    assert _active_pairs() == {('999', False)}   # 888 被剔除


def test_match_event_dm_dissolve_discards():
    """私聊局解散(all_left)→ 从 active_matches 移除;pop 对未记录者也幂等安全。"""
    callbacks.cb_match_event('U9', True, 'game_started', '')
    callbacks.cb_match_event('U9', True, 'all_left', '')
    assert ('U9', True) not in _active_pairs()
    callbacks.cb_match_event('never', False, 'terminate', '')   # 不在记录里也不报错


def test_match_event_single_player_name_from_pending():
    """单机局:无 new_game / current_game,game_started 从 pending 命令名取游戏名,
    并写回 current_game 供结算重开按钮。"""
    state.pending_new_game_name['g:sp1'] = '决胜五子'
    callbacks.cb_match_event('sp1', False, 'game_started', '')
    assert state.active_matches['g:sp1']['game'] == '决胜五子'
    assert state.current_game['g:sp1'] == '决胜五子'          # 写回
    assert 'g:sp1' not in state.pending_new_game_name          # 已消费


def test_match_event_multiplayer_prefers_current_game_over_pending():
    """多人局:current_game 已由 new_game 写入,game_started 用它而非 pending;pending 仍清掉。"""
    state.current_game['g:mp1'] = '炼金术士'           # 模拟 new_game 已写入
    state.pending_new_game_name['g:mp1'] = '数字蜂巢'  # 陈旧 pending(如此前失败的命令)
    callbacks.cb_match_event('mp1', False, 'game_started', '')
    assert state.active_matches['g:mp1']['game'] == '炼金术士'
    assert 'g:mp1' not in state.pending_new_game_name


def test_mention_rewrite_for_proxied_admin_interrupt():
    """%中断 群管代理:引擎回执里的 @引擎管理员 被改写回 @真实操作者。

    一次性(命中即注销,不影响后续消息)+ 限 target + 5s 过期,避免误伤真的
    要 @ 该管理员的消息。"""
    key = 'g:GX'
    callbacks._mention_rewrites.clear()
    try:
        callbacks.register_mention_rewrite(key, 'ENGINE_ADMIN', 'GROUP_ADMIN')
        # 命中:mention 被替换,其余内容不动
        out = callbacks._apply_mention_rewrite(key, '<@ENGINE_ADMIN>\n中断成功')
        assert out == '<@GROUP_ADMIN>\n中断成功'
        # 已注销:同样的后续消息不再被改写(引擎管理员本人若在该群玩游戏不受影响)
        assert callbacks._apply_mention_rewrite(key, '<@ENGINE_ADMIN> 轮到你了') == \
            '<@ENGINE_ADMIN> 轮到你了'
        # 不含目标 mention 的消息不消耗登记(等真正的回执或自然过期)
        callbacks.register_mention_rewrite(key, 'ENGINE_ADMIN', 'GROUP_ADMIN')
        assert callbacks._apply_mention_rewrite(key, '别人的消息') == '别人的消息'
        assert key in callbacks._mention_rewrites
        # 过期后不再改写
        f, t, _exp = callbacks._mention_rewrites[key]
        callbacks._mention_rewrites[key] = (f, t, 0.0)
        assert callbacks._apply_mention_rewrite(key, '<@ENGINE_ADMIN> x') == \
            '<@ENGINE_ADMIN> x'
        # 其他 target 不受影响
        callbacks.register_mention_rewrite('g:OTHER', 'ENGINE_ADMIN', 'GROUP_ADMIN')
        assert callbacks._apply_mention_rewrite(key, '<@ENGINE_ADMIN> y') == \
            '<@ENGINE_ADMIN> y'
        # 自我改写 / 空参数不登记
        callbacks._mention_rewrites.clear()
        callbacks.register_mention_rewrite(key, 'SAME', 'SAME')
        callbacks.register_mention_rewrite(key, '', 'X')
        assert not callbacks._mention_rewrites
    finally:
        callbacks._mention_rewrites.clear()


def test_game_started_attaches_game_help_button():
    """开局广播(game_started)挂「🎮 游戏帮助」—— data='帮助'(不带斜杠,引擎在
    match 上下文解释为当前游戏帮助)、type=1 callback、style=4,与未知游戏指令
    引导里那颗同款。"""
    state.pending_buttons.clear()
    callbacks.cb_match_event('gs1', False, 'game_started', '')
    btns = _flat_buttons('g:gs1')
    assert len(btns) == 1
    b = btns[0]
    assert b['data'] == '帮助' and b['type'] == 1 and b['style'] == 4
    assert 'enter' not in b                                  # 本插件按钮约定
    # 与「未知游戏指令」里的游戏帮助按钮完全一致(同款视觉 / 行为)
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    same = buttons.build_unknown_game_buttons()[0][0]
    assert (b['text'], b['data'], b['type'], b['style']) == \
           (same['text'], same['data'], same['type'], same['style'])


def test_dm_mid_quit_clears_only_the_leaver_by_own_reply():
    """私信局中途强退:退出者先收「退出成功」,靠这句清掉他的进行中对局与游戏名;中途退出广播发在标记离开之前,所有人都收得到,
    不动任何状态 —— 留下的玩家对局还在继续。群聊局一人中途退出同样不动。回归:私信单机 / 私信局中途退出后「进行中的对局」永久卡住。"""
    for uid in ('dm1', 'dm2'):
        state.current_game[f'u:{uid}'] = '狼人杀'
        callbacks.cb_match_event(uid, True, 'game_started', '')
        state.pending_buttons.pop(f'u:{uid}', None)    # 开局广播发送时已取走「游戏帮助」按钮
    callbacks.cb_send_text_message('dm1', True, '退出成功')
    for uid in ('dm1', 'dm2'):
        callbacks.cb_match_event(uid, True, 'mid_quit', '')
    assert 'u:dm1' not in state.active_matches and 'u:dm1' not in state.current_game
    assert 'u:dm2' in state.active_matches and state.current_game['u:dm2'] == '狼人杀'
    assert 'u:dm2' not in state.pending_buttons          # mid_quit 自身不挂按钮
    # 群聊局:一人中途退出,对局继续 → 状态保留
    state.current_game['g:grp9'] = '狼人杀'
    callbacks.cb_match_event('grp9', False, 'game_started', '')
    callbacks.cb_match_event('grp9', False, 'mid_quit', '')
    assert 'g:grp9' in state.active_matches
    assert state.current_game.get('g:grp9') == '狼人杀'


def test_new_game_marks_reply_limit_tip_and_suppresses_dm_warn():
    """新建房间(new_game)即标记「消息回复限制」教学(开局消息发得晚,配额可能已耗尽把提示吞掉);带开局私信的游戏在**要发教学的群**只发教学、私信提示被抑制,
    **主动群 / 全量群**(教学不发)才标私信提示;私信新建不标私信提示;game_started 不标教学。"""
    game = next(iter(callbacks._DM_LIMITED_GAMES))     # 任取一个带开局私信的游戏
    callbacks._pending_dm_warn_keys.clear()
    callbacks._pending_tip_keys.clear()
    state.current_game.clear()
    state.pending_buttons.clear()
    try:
        # 非全量群新建(带开局私信游戏)→ 标教学,私信提示被抑制
        callbacks.cb_match_event('grp1', False, 'new_game', game)
        assert 'g:grp1' in callbacks._pending_tip_keys
        assert 'g:grp1' not in callbacks._pending_dm_warn_keys
        # 可主动推送的群新建同款 → 私信提示打标(教学 consume 时会跳过)
        mark_push_group('grpF')
        callbacks.cb_match_event('grpF', False, 'new_game', game)
        assert 'g:grpF' in callbacks._pending_dm_warn_keys
        # 没开主动推送的全量群同样不发教学 → 私信提示打标
        mark_full_group('grpA')
        callbacks.cb_match_event('grpA', False, 'new_game', game)
        assert 'g:grpA' in callbacks._pending_dm_warn_keys
        # 可推送群新建非私信游戏 → 不标私信提示
        callbacks._pending_dm_warn_keys.clear()
        callbacks.cb_match_event('grpF', False, 'new_game', '五子棋')
        assert 'g:grpF' not in callbacks._pending_dm_warn_keys
        # 私信新建 → 标教学(consume 时按直推私信过滤),不标私信提示
        callbacks.cb_match_event('usr1', True, 'new_game', game)
        assert 'u:usr1' in callbacks._pending_tip_keys
        assert 'u:usr1' not in callbacks._pending_dm_warn_keys
        # game_started 不标教学
        callbacks._pending_tip_keys.clear()
        callbacks.cb_match_event('grp1', False, 'game_started', '')
        assert 'g:grp1' not in callbacks._pending_tip_keys
    finally:
        callbacks._pending_dm_warn_keys.clear()
        callbacks._pending_tip_keys.clear()
        state.current_game.clear()
        state.pending_buttons.clear()


def test_reply_limit_tip_skips_push_and_full_groups(monkeypatch):
    """★「消息回复限制」教学的投递面:

      · 群聊看 ``allow_proactive_msg`` 与 ``is_full_access``(DB 权限位),开了任一个就不发。
      · 私信没有平台侧权限位可查(框架 users 表没有该字段),沿用沙箱名单,
        ``sandbox_dm_users: ["all"]`` 即全员有权限。
    """
    sent: list = []
    monkeypatch.setattr(callbacks, '_schedule_refresh_tip',
                        lambda tid, is_uid, *_: sent.append((tid, is_uid)))

    def _consume(target_id, is_uid):
        key = callbacks.helpers.target_key(target_id, is_uid)
        callbacks._pending_tip_keys.add(key)
        callbacks._consume_pending_tip(key, target_id, is_uid)

    try:
        mark_push_group('gPush')                      # 有主动推送权限
        mark_full_group('gFull')                      # 全量群,没开主动推送
        _consume('gPush', False)
        _consume('gFull', False)
        _consume('gPlain', False)                     # 两个都没开
        assert sent == [('gPlain', False)]

        # 私信:白名单内跳过、白名单外照发
        sent.clear()
        monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', False)
        monkeypatch.setattr(callbacks, 'SANDBOX_DM_USERS', frozenset({'uOK'}))
        _consume('uOK', True)
        _consume('uNo', True)
        assert sent == [('uNo', True)]

        # all 模式:所有私信用户都有权限 → 一条都不发
        sent.clear()
        monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', True)
        _consume('uAnyone', True)
        assert sent == []
    finally:
        callbacks._pending_tip_keys.clear()
        mark_push_group('gPush', False)


def test_active_push_eligibility_requires_push_permission(monkeypatch):
    """配额耗尽后能否转主动消息,同样只认主动推送权限 —— 没权限的群
    仍走「等刷新按钮」路径,不能硬推(QQ 必拒且烧配额)。"""
    assert callbacks.helpers.can_push_group('gNoPush') is False
    mark_push_group('gNoPush')
    try:
        assert callbacks.helpers.can_push_group('gNoPush') is True
    finally:
        mark_push_group('gNoPush', False)


def test_single_player_game_over_restart_button_has_name():
    """单机局结算(game_over_unrecorded):重开按钮 data 为「/新游戏 <名>」(名字来自 pending)。"""
    state.pending_new_game_name['u:spuser'] = '天赋云巢'
    callbacks.cb_match_event('spuser', True, 'game_started', '')
    callbacks.cb_match_event('spuser', True, 'game_over_unrecorded', '')
    flat = [b for row in (state.pending_buttons.get('u:spuser') or []) for b in row]
    assert any(b.get('data') == '/新游戏 天赋云巢' for b in flat)


def test_collateral_targets_excludes_crash_source():
    active = {('g1', False), ('g2', False), ('u1', True)}
    assert callbacks._collateral_targets(active, 'g1', False) == {('g2', False), ('u1', True)}
    assert callbacks._collateral_targets(active, 'u1', True) == {('g1', False), ('g2', False)}
    # 崩溃源不在进行中列表(如崩溃在等待房间)→ 原样全发
    assert callbacks._collateral_targets(active, 'gX', False) == active
    # 快照独立:改原集合不影响已返回结果
    snap = callbacks._collateral_targets(active, 'g1', False)
    active.clear()
    assert snap == {('g2', False), ('u1', True)}


async def test_collateral_notice_active_when_no_ref(monkeypatch):
    """无有效引用 → 立即主动消息(空 kwargs,不等 15s)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    await callbacks._send_collateral_notice('GROUP_X', False)
    sender.send_to_group.assert_awaited_once()
    args, kwargs = sender.send_to_group.call_args
    assert args[0] == 'GROUP_X'
    assert 'msg_id' not in kwargs and 'event_id' not in kwargs


async def test_collateral_notice_passive_when_ref(monkeypatch):
    """有未超额引用 → 被动(带 msg_id)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    key = callbacks.helpers.target_key('GROUP_P', False)
    quota.refresh_ref(key, 'msg_id', 'MID123', 'appid1')
    await callbacks._send_collateral_notice('GROUP_P', False)
    _args, kwargs = sender.send_to_group.call_args
    assert kwargs.get('msg_id') == 'MID123'


async def test_collateral_notice_dm_uses_send_to_user(monkeypatch):
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    await callbacks._send_collateral_notice('USER_X', True)
    sender.send_to_user.assert_awaited_once()
    sender.send_to_group.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────
# 图文混排:排版还原(桥接层占位符 \x01IMG<i>\x01)
# ─────────────────────────────────────────────────────────────────────────

_PNG_1x1 = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
            + (1).to_bytes(4, 'big') + (1).to_bytes(4, 'big'))


def _img(i: int) -> str:
    return f'\x01IMG{i}\x01'


def test_split_layout_keeps_engine_order():
    """占位符在文字前 → 图片段排在文字段前面(引擎的「图片换行文字」排版)。"""
    segs = callbacks._split_layout(f'{_img(0)}\n对局结束', 1)
    assert segs == [('image', 0), ('text', '\n对局结束')]


def test_split_layout_supports_text_image_text():
    segs = callbacks._split_layout(f'开局\n{_img(0)}\n轮到你了', 1)
    assert segs == [('text', '开局\n'), ('image', 0), ('text', '\n轮到你了')]


def test_split_layout_without_placeholder_falls_back_to_text_first():
    """无占位符 → 文字在前、图片依次在后。"""
    assert callbacks._split_layout('说明文字', 2) == [
        ('text', '说明文字'), ('image', 0), ('image', 1)]


def test_split_layout_appends_images_missing_from_layout():
    """占位符没提到的图片补在末尾 —— 任何情况下不丢图。"""
    segs = callbacks._split_layout(f'{_img(1)}尾巴', 3)
    assert segs == [('image', 1), ('text', '尾巴'), ('image', 0), ('image', 2)]


def test_build_layout_markdown_interleaves():
    segs = [('text', '\n第一段\n'), ('image', 0), ('text', '\n第二段')]
    md = callbacks._build_layout_markdown(segs, {0: 'http://x/a.png'}, {0: (100, 50)})
    assert md == '第一段\n\n![image #100px #50px](http://x/a.png)\n\n第二段'


async def test_mixed_send_single_markdown_in_engine_order(monkeypatch):
    """全部上传成功 → 一条 markdown,图片位置照引擎排版(图在文字之前)。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False)
    monkeypatch.setattr(callbacks.uploader, 'upload_image',
                        AsyncMock(return_value='http://bed/a.png'))
    mark_push_group('GMIX')
    try:
        segs = [('image', 0), ('text', '\n游戏结束')]
        await callbacks._send_mixed_message('GMIX', False, segs,
                                            {0: (_PNG_1x1, 'a.png')}, '\n游戏结束', None)
    finally:
        mark_push_group('GMIX', False)

    sender.send_to_group.assert_awaited_once()
    md = sender.send_to_group.call_args[0][1]
    assert md.index('![image') < md.index('游戏结束')


async def test_mixed_send_merges_multiple_images_into_one_message(monkeypatch):
    """多图不拆条:一条 markdown 内联全部图片(顺带省配额)。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False)
    urls = iter(['http://bed/1.png', 'http://bed/2.png'])
    monkeypatch.setattr(callbacks.uploader, 'upload_image',
                        AsyncMock(side_effect=lambda *a, **k: next(urls)))
    mark_push_group('GMULTI')
    try:
        segs = [('image', 0), ('text', '中间'), ('image', 1)]
        await callbacks._send_mixed_message(
            'GMULTI', False, segs,
            {0: (_PNG_1x1, '1.png'), 1: (_PNG_1x1, '2.png')}, '中间', None)
    finally:
        mark_push_group('GMULTI', False)

    sender.send_to_group.assert_awaited_once()
    md = sender.send_to_group.call_args[0][1]
    assert md.index('1.png') < md.index('中间') < md.index('2.png')


async def test_mixed_send_falls_back_to_media_and_returns_buttons(monkeypatch):
    """图床失败 → 媒体兜底(排版压平),按钮还给 pending_buttons 等下条文本。"""
    monkeypatch.setattr(callbacks.uploader, 'upload_image', AsyncMock(return_value=None))
    calls = []

    async def _fake_media(target_id, is_uid, data, raw_content, filename, *, pre_url=None):
        calls.append((raw_content, pre_url))

    monkeypatch.setattr(callbacks, '_send_image_quota_managed', _fake_media)
    btns = [[{'label': 'x', 'data': '/x'}]]
    state.pending_buttons.pop('g:GFALL', None)
    try:
        segs = [('image', 0), ('text', '文案')]
        await callbacks._send_mixed_message('GFALL', False, segs,
                                            {0: (_PNG_1x1, 'a.png')}, '文案', btns)
        # 首图带全部文字;pre_url='' 表示已知上传失败,不再重传
        assert calls == [('文案', '')]
        assert state.pending_buttons.get('g:GFALL') == btns
    finally:
        state.pending_buttons.pop('g:GFALL', None)


async def test_mixed_send_text_only_when_no_image_readable(monkeypatch):
    """图片一张都没读出来 → 退化成纯文本,文案不跟着丢。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False)
    mark_push_group('GTXT')
    try:
        await callbacks._send_mixed_message('GTXT', False, [('text', '只剩文字')],
                                            {}, '只剩文字', None)
    finally:
        mark_push_group('GTXT', False)
    sender.send_to_group.assert_awaited_once()
    assert sender.send_to_group.call_args[0][1] == '只剩文字'


def test_mention_rewrite_registry_lives_in_persistent_dict():
    """@ 改写登记表必须挂持久 dict —— 登记方(新 dispatcher)与消费方(可能是
    引擎复用时的旧 callbacks)只有经 boot._get_persistent() 才能看到同一份。"""
    from plugins.LGTBot_ElainaBot.mod import boot
    shared = boot._get_persistent()['mention_rewrites']
    assert callbacks._mention_rewrites is shared      # 同一对象,非拷贝

    callbacks.register_mention_rewrite('g:GX', 'ADMIN_UID', 'OP_UID')
    assert 'g:GX' in shared                           # 写入即对"另一模块"可见
    out = callbacks._apply_mention_rewrite('g:GX', '<@ADMIN_UID> 中断成功')
    assert out == '<@OP_UID> 中断成功'
    assert 'g:GX' not in shared                       # 一次性:命中即注销


# ─────────────────────────────────────────────────────────────────────────
# 通知群广播(崩溃报告 / 熔断告警 / 自动重启说明共用)
# ─────────────────────────────────────────────────────────────────────────

async def test_broadcast_notify_reaches_every_group(monkeypatch):
    """★ 配了多个通知群 → 每个群都收到同一条消息,返回成功条数。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('G1', 'G2', 'G3'))
    ok = await callbacks.broadcast_notify('# 告警', '测试通知')
    assert ok == 3
    sent = {c.args[0]: c.args[1] for c in sender.send_to_group.await_args_list}
    assert sent == {'G1': '# 告警', 'G2': '# 告警', 'G3': '# 告警'}


async def test_broadcast_notify_routes_each_group(monkeypatch):
    """★ 逐群选通道:有主动推送权限发主动消息;没有就用还剩的被动引用;都没有仍按主动尽力一试。只有主动消息计入每日额度。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    pushes = []
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda tid, is_uid: pushes.append((tid, is_uid)))
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('GPUSH', 'GREF', 'GNONE'))
    mark_push_group('GPUSH')
    mark_push_group('GREF', False)
    mark_push_group('GNONE', False)
    quota.refresh_ref(callbacks.helpers.target_key('GREF', False), 'msg_id', 'M1', 'APP')

    assert await callbacks.broadcast_notify('# 告警', '测试通知') == 3

    sent = {c.args[0]: c.kwargs for c in sender.send_to_group.await_args_list}
    assert sent == {'GPUSH': {}, 'GREF': {'msg_id': 'M1'}, 'GNONE': {}}
    assert sorted(pushes) == [('GNONE', False), ('GPUSH', False)]


async def test_broadcast_notify_one_failure_does_not_block_others(monkeypatch):
    """★ 一个群失败(最常见:没开主动推送权限、也没有被动额度,被 QQ 拒)不能连累其他群 ——
    这几条恰恰是最不能漏的消息。异常吞掉,只反映在返回的成功条数上。"""
    sender = _fake_sender()

    async def _send(gid, md, **kw):
        if gid == 'G2':
            raise RuntimeError('QQ rejected: no push permission')
        return (True, {}, {})

    sender.send_to_group = AsyncMock(side_effect=_send)
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('G1', 'G2', 'G3'))
    ok = await callbacks.broadcast_notify('# 告警', '测试通知')
    assert ok == 2
    assert {c.args[0] for c in sender.send_to_group.await_args_list} == {'G1', 'G2', 'G3'}


async def test_broadcast_notify_skips_when_unconfigured(monkeypatch):
    """未配置通知群 → 连 sender 都不取(0 条),静默跳过。"""
    called = []
    monkeypatch.setattr(callbacks.helpers, 'get_sender',
                        lambda appid='': called.append(1))
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ())
    assert await callbacks.broadcast_notify('x', '测试通知') == 0
    assert called == []


async def test_crash_notification_fans_out_to_every_group(monkeypatch):
    """崩溃报告走同一条广播 —— 多个群都收到,且正文不含用户原文(风控约束)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('GA', 'GB'))
    await callbacks._try_send_crash_notification(
        'SIGSEGV', 'U1', 'G9', False, 42)
    sent = {c.args[0]: c.args[1] for c in sender.send_to_group.await_args_list}
    assert set(sent) == {'GA', 'GB'}
    md = sent['GA']
    assert 'SIGSEGV' in md and '群聊 G9' in md and '42 字符' in md
    assert sent['GA'] == sent['GB']


async def test_crash_loop_alert_fans_out_to_every_group(monkeypatch):
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('GA', 'GB'))
    await callbacks._alert_crash_loop_tripped(5)
    sent = {c.args[0]: c.args[1] for c in sender.send_to_group.await_args_list}
    assert set(sent) == {'GA', 'GB'}
    assert '熔断' in sent['GA'] and '5 次' in sent['GA']


# ─────────────────────────────────────────────────────────────────────────
# 群管中断投票 → 「强制中断游戏」按钮
# ─────────────────────────────────────────────────────────────────────────
# 引擎对 /中断 会连发两条(上游 match.cc::UserInterrupt):
#   ① reply()     「确定中断成功」
#   ② Boardcast() 「有玩家确定中断比赛，目前 N 人尚未确定中断，所有玩家可通过…」
# 按钮只挂第 ②,且只在**群管**发起时挂。

_VOTE_MSG = ('有玩家确定中断比赛，目前 6 人尚未确定中断，'
             '所有玩家可通过「/中断」命令确定中断比赛，或「/中断 取消」命令取消中断比赛')


def _hint(key: str, ttl: float = 60.0) -> None:
    """模拟 dispatcher 端记下「群管刚发过 /中断」。"""
    import time as _t
    callbacks.state.force_interrupt_hints[key] = _t.time() + ttl


def test_force_interrupt_button_only_on_the_vote_broadcast():
    """★ 只认第 ② 条广播:第 ① 条「确定中断成功」不挂,标记留给下一条。"""
    _hint('g:G1')
    assert callbacks._force_interrupt_buttons_for('g:G1', '确定中断成功') is None
    assert 'g:G1' in callbacks.state.force_interrupt_hints      # 标记还在
    btns = callbacks._force_interrupt_buttons_for('g:G1', _VOTE_MSG)
    assert btns == [[callbacks.buttons.BTN_FORCE_INTERRUPT]]


def test_force_interrupt_button_absent_without_admin_hint():
    """★ 普通玩家发 /中断 → dispatcher 不打标记 → 广播上不挂任何按钮。"""
    assert callbacks._force_interrupt_buttons_for('g:G1', _VOTE_MSG) is None


def test_force_interrupt_hint_is_one_shot():
    """命中即注销 —— 同群里后续别人的中断投票不会蹭到按钮。"""
    _hint('g:G1')
    assert callbacks._force_interrupt_buttons_for('g:G1', _VOTE_MSG)
    assert callbacks._force_interrupt_buttons_for('g:G1', _VOTE_MSG) is None
    assert 'g:G1' not in callbacks.state.force_interrupt_hints


def test_force_interrupt_hint_expires():
    """全员已确定(引擎直接中断、没有那条广播)时标记会过期,不悬挂。"""
    _hint('g:G1', ttl=-1)                     # 已过期
    assert callbacks._force_interrupt_buttons_for('g:G1', _VOTE_MSG) is None
    assert 'g:G1' not in callbacks.state.force_interrupt_hints


def test_force_interrupt_button_shape():
    """按钮契约:data=%中断 / style=3 / 仅管理员可点。"""
    b = callbacks.buttons.BTN_FORCE_INTERRUPT
    assert b['data'] == '%中断'
    assert b['style'] == 3
    assert b.get('admin') is True             # 框架 keyboard.py → permission type=1
    assert '强制中断' in b['text']


async def test_force_interrupt_does_not_steal_engine_buttons(monkeypatch):
    """★ 已有 cb_match_event 排好的按钮组时不抢位 —— 那组按钮是对局动作,更重要。"""
    sent = await _capture_send(monkeypatch, hint=True, msg=_VOTE_MSG,
                               pending=[[{'text': '既有按钮'}]])
    assert sent['btns'] == [[{'text': '既有按钮'}]]
    assert 'g:G1' in callbacks.state.force_interrupt_hints    # 标记没被消费


async def test_force_interrupt_button_reaches_the_send_task(monkeypatch):
    """端到端:cb_send_text_message 真的把按钮交给发送任务。"""
    sent = await _capture_send(monkeypatch, hint=True, msg=_VOTE_MSG)
    assert sent['btns'] == [[callbacks.buttons.BTN_FORCE_INTERRUPT]]


async def test_force_interrupt_absent_end_to_end_for_plain_user(monkeypatch):
    """端到端反面:没有群管标记时,同一条广播不带任何按钮。"""
    sent = await _capture_send(monkeypatch, hint=False, msg=_VOTE_MSG)
    assert sent['btns'] is None


async def _capture_send(monkeypatch, *, hint: bool, msg: str, pending=None) -> dict:
    """跑一次 cb_send_text_message,截获交给发送任务的按钮组。

    cb_send_text_message 是 fire-and-forget(投递到 state.event_loop),所以要把
    当前测试的 loop 挂上去,再让出一次调度让投递的任务真正跑到。
    """
    import asyncio as _a
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.state, 'event_loop', _a.get_running_loop())
    sent: dict = {}

    async def _fake_send(key, tid, is_uid, m, btns, *_):
        sent['btns'] = btns

    monkeypatch.setattr(callbacks, '_serialized_text_send', _fake_send)
    if hint:
        _hint('g:G1')
    if pending is not None:
        callbacks.state.pending_buttons['g:G1'] = pending
    callbacks.cb_send_text_message('G1', False, msg)
    for _ in range(5):                    # 等 run_coroutine_threadsafe 排到
        await _a.sleep(0)
        if 'btns' in sent:
            break
    assert 'btns' in sent, '发送任务没有被调度'
    return sent


# ─────────────────────────────────────────────────────────────────────────
# 引用**按时间过期**:非全量群直接丢弃,不等刷新、不强发
# ─────────────────────────────────────────────────────────────────────────
# 官方只认 TTL 内的 msg_id / event_id:时间过了的引用等刷新也续不上(还会占着 per-target Lock 15s
# 把后续消息一起拖住),主动消息又会被 QQ 拒。

def _expire_ref(key: str) -> None:
    """建一个引用后把它的过期时间推到过去 —— 次数一条没用,纯粹是时间到了。"""
    import time as _t
    quota.refresh_ref(key, 'msg_id', 'M_OLD', 'APP')
    quota._active_ref[key][0]['expires_at'] = _t.time() - 1


async def test_group_drops_when_ref_expired_by_time(monkeypatch):
    """★ 非全量群 + 引用已超时 → 直接丢弃:不发送、不进等待分支。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    waited = []
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume',
                        AsyncMock(side_effect=lambda *a: waited.append(1)))
    key = callbacks.helpers.target_key('GCOLD', False)
    _expire_ref(key)

    await callbacks._send_text_quota_managed('GCOLD', False, '游戏已解散', None)

    sender.send_to_group.assert_not_called()
    assert waited == [], '不该再阻塞等刷新'


async def test_group_still_waits_when_quota_exhausted_in_ttl(monkeypatch):
    """★ 对照:TTL 内、只是 5 条用完 → 照常等刷新。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.metrics, 'record_quota_exhausted', lambda: None)
    monkeypatch.setattr(callbacks.metrics, 'record_quota_wait_timeout', lambda: None)
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda *a: None)
    waited = []
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume',
                        AsyncMock(side_effect=lambda *a: waited.append(1)))
    key = callbacks.helpers.target_key('GBUSY', False)
    _exhaust_ref(key)

    await callbacks._send_text_quota_managed('GBUSY', False, 'hi', None)

    assert waited == [1]


async def test_push_group_still_active_pushes_when_ref_expired(monkeypatch):
    """★ 有主动推送权限的群不受影响:引用过期照常走主动消息(不带 msg_id)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda *a: None)
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    monkeypatch.setattr(callbacks.metrics, 'active_push_used', lambda t, u: 0)
    mark_push_group('GFULL')
    _expire_ref(callbacks.helpers.target_key('GFULL', False))

    await callbacks._send_text_quota_managed('GFULL', False, '游戏已解散', None)

    sender.send_to_group.assert_awaited_once()
    _args, kwargs = sender.send_to_group.call_args
    assert 'msg_id' not in kwargs and 'event_id' not in kwargs


async def test_image_path_drops_on_expired_ref_too(monkeypatch):
    """图片走的是另一个函数,同一条规则要一起生效(否则赛况图仍会卡 15s)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    waited = []
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume',
                        AsyncMock(side_effect=lambda *a: waited.append(1)))
    monkeypatch.setattr(callbacks.uploader, 'SELECTED_BACKEND', '')
    _expire_ref(callbacks.helpers.target_key('GCOLD2', False))

    await callbacks._send_image_quota_managed(
        'GCOLD2', False, b'\x89PNG', '赛况', 'x.png')

    sender.send_to_group.assert_not_called()
    assert waited == []


# ─────────────────────────────────────────────────────────────────────────
# 发送结果处理:主动消息频控(40034100)退避重发 / 被动引用失效换下一条
# ─────────────────────────────────────────────────────────────────────────

_OK = (True, {'id': 'SENT'}, {})


def _err(code):
    return (False, {'code': code, 'message': 'x'}, {})


@pytest.fixture
def push_env(monkeypatch):
    """可主动推送的群 GPUSH + 记录指标 / 退避等待的桩;wait_and_consume 默认立即超时(不真等)。"""
    seen = {'active': [], 'rate': [], 'waits': []}
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda t, u: seen['active'].append(t))
    monkeypatch.setattr(callbacks.metrics, 'record_rate_limit',
                        lambda dropped: seen['rate'].append(dropped))
    monkeypatch.setattr(callbacks.metrics, 'active_push_used', lambda t, u: 0)
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)

    async def _wait(key, timeout):
        seen['waits'].append(timeout)
        return None

    monkeypatch.setattr(callbacks.quota, 'wait_and_consume', _wait)
    mark_push_group('GPUSH')
    return seen


def test_send_result_reads_only_an_explicit_failure():
    assert callbacks._send_result((False, {'code': 11255, 'err_code': '40034100'}, {})) == (False, 40034100)
    assert callbacks._send_result(_err(40034100)) == (False, 40034100)
    assert callbacks._send_result((False, {'err_code': '40034128'}, {})) == (False, 40034128)
    assert callbacks._send_result((False, 'boom', {})) == (False, None)
    assert callbacks._send_result(_OK) == (True, None)
    assert callbacks._send_result(None) == (True, None)          # 框架老版本 / mock:不猜
    assert callbacks._send_result(MagicMock()) == (True, None)


async def test_rate_limited_push_backs_off_until_delivered(monkeypatch, push_env):
    """★ 主动消息撞 40034100 不丢:按退避表等待后重发,送达后才计主动消息用量。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(side_effect=[_err(40034100), _err(40034100), _OK])
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)

    await callbacks._send_text_quota_managed('GPUSH', False, '第 21 条', None)

    assert sender.send_to_group.await_count == 3
    waits, backoff = push_env['waits'], callbacks._RATE_LIMIT_BACKOFF
    assert len(waits) == 2 and all(b <= w <= b * 1.2 for w, b in zip(waits, backoff))
    assert push_env['active'] == ['GPUSH']           # 只计真正送达的那一次
    assert push_env['rate'] == [False]               # 补发成功


async def test_rate_limited_push_dropped_after_the_last_backoff(monkeypatch, push_env):
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(return_value=_err(40034100))
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)

    await callbacks._send_text_quota_managed('GPUSH', False, 'hi', None)

    backoff = callbacks._RATE_LIMIT_BACKOFF
    assert sender.send_to_group.await_count == 1 + len(backoff)
    assert len(push_env['waits']) == len(backoff)
    assert sum(backoff) > 60                         # 至少等满一个完整的 60 秒窗口
    assert push_env['active'] == [] and push_env['rate'] == [True]


async def test_rate_limit_wait_switches_to_a_fresh_passive_ref(monkeypatch, push_env):
    """★ 退避期间有人说话 / 点按钮 → 立刻用新引用被动发出,不必等主动消息名额。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(side_effect=[_err(40034100), _OK])
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.quota, 'wait_and_consume',
                        AsyncMock(return_value=('msg_id', 'M_FRESH', 1, 'APP')))

    await callbacks._send_text_quota_managed('GPUSH', False, 'hi', None)

    assert 'msg_id' not in sender.send_to_group.await_args_list[0].kwargs
    assert sender.send_to_group.await_args_list[1].kwargs['msg_id'] == 'M_FRESH'
    assert push_env['active'] == []                  # 最后走的是被动,不占主动额度
    assert push_env['rate'] == [False]


async def test_forced_send_without_push_permission_is_not_retried(monkeypatch, push_env):
    """没有主动推送资格的超时强发撞上频控不重试 —— 再等也没有名额可等。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(return_value=_err(40034100))
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(callbacks.metrics, 'record_quota_exhausted', lambda: None)
    monkeypatch.setattr(callbacks.metrics, 'record_quota_wait_timeout', lambda: None)
    _exhaust_ref(callbacks.helpers.target_key('GNOPUSH', False))

    await callbacks._send_text_quota_managed('GNOPUSH', False, 'hi', None)

    assert sender.send_to_group.await_count == 1
    assert push_env['rate'] == []


async def test_dead_passive_ref_is_dropped_and_the_next_one_used(monkeypatch):
    """★ 引用被 QQ 判失效 → 移出池子换下一条重发。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(side_effect=[_err(40034128), _OK])
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    key = callbacks.helpers.target_key('GDEAD', False)
    quota.refresh_ref(key, 'msg_id', 'M_A', 'APP')
    quota.refresh_ref(key, 'msg_id', 'M_B', 'APP')

    await callbacks._send_text_quota_managed('GDEAD', False, 'hi', None)

    calls = sender.send_to_group.await_args_list
    assert [c.kwargs['msg_id'] for c in calls] == ['M_A', 'M_B']
    assert [r['ref_value'] for r in quota._active_ref[key]] == ['M_B']


async def test_dead_ref_falls_back_to_active_push(monkeypatch, push_env):
    """可推送的群:池里唯一的引用失效后,与次数用完一样改走主动消息。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(side_effect=[_err(40034005), _OK])
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    quota.refresh_ref(callbacks.helpers.target_key('GPUSH', False), 'msg_id', 'M_OLD', 'APP')

    await callbacks._send_text_quota_managed('GPUSH', False, 'hi', None)

    calls = sender.send_to_group.await_args_list
    assert calls[0].kwargs['msg_id'] == 'M_OLD' and 'msg_id' not in calls[1].kwargs
    assert push_env['active'] == ['GPUSH']


@pytest.mark.parametrize('with_ref', [False, True])
async def test_other_send_errors_are_not_retried(monkeypatch, push_env, with_ref):
    """其他错误(如内容违规)只发一次,由框架记错误日志。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(return_value=_err(40034006))
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    if with_ref:
        quota.refresh_ref(callbacks.helpers.target_key('GPUSH', False), 'msg_id', 'M', 'APP')

    await callbacks._send_text_quota_managed('GPUSH', False, 'hi', None)

    assert sender.send_to_group.await_count == 1
    assert push_env['active'] == [] and push_env['waits'] == []


@pytest.mark.parametrize('hosted', [True, False])
async def test_image_retry_reuses_the_upload(monkeypatch, push_env, hosted):
    """图片重发不重复上传:图床 URL / 媒体 file_info 第一次拿到后复用。"""
    sender = _fake_sender()
    sender.send_to_group = AsyncMock(side_effect=[_err(40034100), _OK])
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    upload = AsyncMock(return_value='http://bed/x.png' if hosted else None)
    monkeypatch.setattr(callbacks.uploader, 'upload_image', upload)
    media = AsyncMock(return_value={'file_info': 'FI'})
    import core.message.media as _media
    monkeypatch.setattr(_media, 'upload_media_bytes', media)

    await callbacks._send_image_quota_managed('GPUSH', False, _PNG_1x1, '赛况', 'x.png')

    assert sender.send_to_group.await_count == 2
    assert upload.await_count == 1
    assert media.await_count == (0 if hosted else 1)
    assert push_env['rate'] == [False]


@pytest.mark.parametrize('is_uid, caption', [
    (False, '@小*明 出牌了'),
    (True, '<小*明(ABCD…1234)> 出牌了'),
])
async def test_media_caption_names_mentions_by_scene(monkeypatch, is_uid, caption):
    """媒体兜底的 content 是纯文本:群聊提及换成 @昵称,私信换成引擎同款玩家昵称;昵称里不留 md 转义。"""
    sender = _fake_sender()
    sender.send_to_user = AsyncMock(return_value=_OK)
    sender.send_to_group = AsyncMock(return_value=_OK)
    monkeypatch.setattr(callbacks.helpers.userinfo, 'get_name', lambda uid: '小*明')
    import core.message.media as _media
    monkeypatch.setattr(_media, 'upload_media_bytes', AsyncMock(return_value={'file_info': 'FI'}))

    ok, _code = await callbacks._send_media_fallback(
        sender, 'T1', is_uid, {}, '<@ABCDEFGH1234> 出牌了', _PNG_1x1, {'media': None})

    send = sender.send_to_user if is_uid else sender.send_to_group
    assert ok and send.await_args.args[1] == caption


# ─────────────────────────────────────────────────────────────────────────
# 游戏文字里的指令链接
# ─────────────────────────────────────────────────────────────────────────

_LINKS = '请行动：<qqbot-cmd-enter text="确认" /> <qqbot-cmd-input text="查看 2" show="📖 查看" /> <qqbot-at-everyone />'


@pytest.mark.parametrize('is_uid, sent', [
    (False, '请行动：<qqbot-cmd-input text="确认" show="确认" reference="false"/> <qqbot-cmd-input text="查看 2" show="📖 查看" reference="false"/> ＜qqbot-at-everyone />'),
    (True, '请行动：<qqbot-cmd-enter text="确认" /> <qqbot-cmd-input text="查看 2" show="📖 查看" reference="false"/> ＜qqbot-at-everyone />'),
])
async def test_game_links_reach_qq_and_the_log_shows_plain_text(monkeypatch, is_uid, sent):
    """★ 引擎发来的指令链接照样发给 QQ,群聊里直接发送换成填入输入框,@全体 仍被拆掉;面板消息日志里是纯文字。"""
    sender = _fake_sender()
    sender.send_to_user = sender.send_to_group = AsyncMock(return_value=_OK)
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    monkeypatch.setattr(callbacks, '_send_locks', {})
    logged = []
    monkeypatch.setattr(callbacks.page_logs, 'log_outgoing', lambda target, uid, content, **k: logged.append(content))
    quota.refresh_ref(callbacks.helpers.target_key('T1', is_uid), 'msg_id', 'M1')

    callbacks.cb_send_text_message('T1', is_uid, _LINKS)
    for _ in range(30):
        await asyncio.sleep(0)

    assert [c.args[1] for c in sender.send_to_user.await_args_list] == [sent]
    assert logged == ['请行动：[确认] [📖 查看（查看 2）] <qqbot-at-everyone />']


@pytest.mark.parametrize('is_uid', [False, True])
async def test_media_caption_turns_links_into_text(monkeypatch, is_uid):
    """媒体消息不解析标签:指令链接换成文字,其他标签照旧拆掉。"""
    sender = _fake_sender()
    sender.send_to_user = sender.send_to_group = AsyncMock(return_value=_OK)
    import core.message.media as _media
    monkeypatch.setattr(_media, 'upload_media_bytes', AsyncMock(return_value={'file_info': 'FI'}))

    ok, _code = await callbacks._send_media_fallback(sender, 'T1', is_uid, {}, _LINKS, _PNG_1x1, {'media': None})

    assert ok and sender.send_to_user.await_args.args[1] == '请行动：[确认] [📖 查看（查看 2）] ＜qqbot-at-everyone />'


# ─────────────────────────────────────────────────────────────────────────
# 等待中房间 + 重启通知
# ─────────────────────────────────────────────────────────────────────────

def test_waiting_room_lifecycle():
    """建房进 waiting_rooms、开局挪去 active_matches、解散两边都清。"""
    callbacks.cb_match_event('G1', False, 'new_game', '决胜五子')
    assert 'g:G1' in state.waiting_rooms
    assert state.waiting_rooms['g:G1']['game'] == '决胜五子'
    assert 'g:G1' not in state.active_matches      # 还没开局

    callbacks.cb_match_event('G1', False, 'game_started', '')
    assert 'g:G1' not in state.waiting_rooms       # 开局 = 不再等待
    assert 'g:G1' in state.active_matches

    callbacks.cb_match_event('G1', False, 'game_over', '')
    assert 'g:G1' not in state.active_matches
    assert 'g:G1' not in state.waiting_rooms


def test_waiting_room_cleared_on_dissolve():
    """全员退出 / 解散:房间没开局也要从 waiting_rooms 里消失。"""
    for kind in ('all_left', 'terminate'):
        callbacks.cb_match_event('G9', False, 'new_game', '大富翁')
        assert 'g:G9' in state.waiting_rooms
        callbacks.cb_match_event('G9', False, kind, '')
        assert 'g:G9' not in state.waiting_rooms, kind


def test_dm_lobby_leaver_is_dropped_by_own_reply():
    """私信等待中房间:退出者先被移出玩家表,退出广播只发给留下的人;最后一人走后的解散广播谁也收不到 —— 都靠发给本人的「退出成功」清掉他的记录。"""
    for uid in ('dm1', 'dm2'):
        callbacks.cb_match_event(uid, True, 'join_leave', '狼人杀')
    callbacks.cb_send_text_message('dm1', True, '退出成功')
    callbacks.cb_match_event('dm2', True, 'join_leave', '狼人杀')      # 留下的人收到「玩家 dm1 退出了游戏」
    assert 'u:dm1' not in state.waiting_rooms and 'u:dm2' in state.waiting_rooms
    callbacks.cb_send_text_message('dm2', True, '退出成功')            # 最后一人
    assert 'u:dm2' not in state.waiting_rooms


def test_leave_reply_only_clears_the_dm_leaver():
    """只认私信里的「退出成功」:群里这句回复不动群房间(别人还在),退出失败的提示不算;在私信里退出群房间时他没有私信记录,群房间照旧。"""
    callbacks.cb_match_event('G1', False, 'new_game', '狼人杀')
    callbacks.cb_match_event('dm3', True, 'new_game', '五子棋')
    callbacks.cb_send_text_message('G1', False, '退出成功')
    callbacks.cb_send_text_message('dm3', True, '[错误] 退出失败：您未处于游戏中或已经离开')
    callbacks.cb_send_text_message('dm9', True, '退出成功')
    assert {'g:G1', 'u:dm3'} <= set(state.waiting_rooms)


def test_waiting_room_join_keeps_since_and_fills_game():
    """加入 / 退出广播不重置建房时刻;建房时没拿到 brief 的话由它补游戏名。"""
    callbacks.cb_match_event('G2', False, 'new_game', '')
    since = state.waiting_rooms['g:G2']['since']
    callbacks.cb_match_event('G2', False, 'join_leave', '狼人杀')
    assert state.waiting_rooms['g:G2']['since'] == since
    assert state.waiting_rooms['g:G2']['game'] == '狼人杀'


async def test_restart_notice_group_route(monkeypatch):
    """★ 群:有主动推送权限发主动消息;没有就用还剩的被动引用;两样都没有才丢弃。只有主动消息计入每日额度。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    pushes = []
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda tid, is_uid: pushes.append((tid, is_uid)))
    for gid in ('GPUSH', 'GREF', 'GNONE'):
        callbacks.cb_match_event(gid, False, 'new_game', 'X')
    mark_push_group('GPUSH')
    mark_push_group('GREF', False)
    mark_push_group('GNONE', False)
    quota.refresh_ref(callbacks.helpers.target_key('GREF', False), 'msg_id', 'M1', 'APP')

    ok = await callbacks.notify_restart_rooms('修了个 bug')

    assert ok == 2
    sent = {c.args[0]: c for c in sender.send_to_group.await_args_list}
    assert set(sent) == {'GPUSH', 'GREF'}
    assert sent['GPUSH'].kwargs == {} and sent['GREF'].kwargs == {'msg_id': 'M1'}
    assert '即将重启' in sent['GPUSH'].args[1] and '修了个 bug' in sent['GPUSH'].args[1]
    assert pushes == [('GPUSH', False)]


async def test_restart_notice_skips_keys_and_started_games(monkeypatch):
    """skip_keys(如刚收过自动重启通知的通知群)与**已开局**的群都不发。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    callbacks.cb_match_event('GSKIP', False, 'new_game', 'X')
    callbacks.cb_match_event('GWAIT', False, 'new_game', 'X')
    callbacks.cb_match_event('GPLAY', False, 'new_game', 'X')
    callbacks.cb_match_event('GPLAY', False, 'game_started', '')   # 已开局 → 不在等待表
    for g in ('GSKIP', 'GWAIT', 'GPLAY'):
        mark_push_group(g)

    await callbacks.notify_restart_rooms('', skip_keys={'g:GSKIP'})

    assert {c.args[0] for c in sender.send_to_group.await_args_list} == {'GWAIT'}


async def test_restart_notice_without_reason_has_no_update_block(monkeypatch):
    """没填更新内容 → 不出现「更新内容」段(不留空标题)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    callbacks.cb_match_event('GA', False, 'new_game', 'X')
    mark_push_group('GA')
    await callbacks.notify_restart_rooms('')
    md = sender.send_to_group.await_args.args[1]
    assert '更新内容' not in md
    assert '即将重启' in md
    assert '计划重启' not in md and '维护' not in md    # 需求:不提计划重启


async def test_restart_notice_no_rooms_is_noop(monkeypatch):
    called = []
    monkeypatch.setattr(callbacks.helpers, 'get_sender',
                        lambda appid='': called.append(1))
    assert await callbacks.notify_restart_rooms('x') == 0
    assert called == []


@pytest.mark.parametrize('setup, kwargs', [
    (lambda: None, {}),                                   # 压根没有等待中房间
    (lambda: (callbacks.cb_match_event('GS', False, 'new_game', 'X'),
              mark_push_group('GS')), {'skip_keys': {'g:GS'}}),   # 全被跳过
    (lambda: (callbacks.cb_match_event('GN', False, 'new_game', 'X'),
              mark_push_group('GN', False)), {}),         # 有房间但没推送权限
])
async def test_restart_notice_logs_even_when_nothing_sent(monkeypatch, setup, kwargs):
    """★ 「一条都没发」也必须留下日志,否则分不清是没房间、被跳过,还是没推送权限。"""
    lines = []
    monkeypatch.setattr(callbacks.log, 'info', lambda m, *a, **k: lines.append(m))
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': None)
    setup()

    assert await callbacks.notify_restart_rooms('x', **kwargs) == 0

    hit = [m for m in lines if '重启通知' in m]
    assert hit, f'没有留下任何重启通知日志: {lines}'
    assert '等待中房间' in hit[0] and '可送达 0 个' in hit[0]


async def test_restart_notice_escapes_reason(monkeypatch):
    """更新内容是管理员可控文本,仍按 markdown 语境转义(同维护提示)。"""
    sender = _fake_sender()
    monkeypatch.setattr(callbacks.helpers, 'get_sender', lambda appid='': sender)
    callbacks.cb_match_event('GE', False, 'new_game', 'X')
    mark_push_group('GE')
    await callbacks.notify_restart_rooms('*紧急*')
    assert r'\*紧急\*' in sender.send_to_group.await_args.args[1]


async def test_restart_notice_reaches_dm_room_players(monkeypatch):
    """★ 私信房间里每位已报名的玩家各收一条:还有被动引用就引用回复,用完了只对有主动私信资格的玩家直推,其余丢弃;只有直推计入主动消息额度。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=False, whitelist=frozenset({'U_SANDBOX'}))
    pushes = []
    monkeypatch.setattr(callbacks.metrics, 'record_active_push', lambda tid, is_uid: pushes.append((tid, is_uid)))
    for uid in ('U_REF', 'U_SANDBOX', 'U_NONE'):
        callbacks.cb_match_event(uid, True, 'join_leave', '狼人杀')
    quota.refresh_ref(callbacks.helpers.target_key('U_REF', True), 'msg_id', 'M1', 'APP')

    assert await callbacks.notify_restart_rooms('框架功能更新') == 2

    sent = {c.args[0]: c for c in sender.send_to_user.await_args_list}
    assert set(sent) == {'U_REF', 'U_SANDBOX'}
    assert sent['U_REF'].kwargs == {'msg_id': 'M1'} and sent['U_SANDBOX'].kwargs == {}
    md = sent['U_SANDBOX'].args[1]
    assert '您有**尚未开始**的房间' in md and '框架功能更新' in md and '本群' not in md
    assert pushes == [('U_SANDBOX', True)]
    sender.send_to_group.assert_not_called()


async def test_restart_notice_dm_push_skips_players_out_of_daily_quota(monkeypatch):
    """全员直推模式下没有被动引用的私信玩家照常直推,今日主动消息额度用满的不发。"""
    sender = _fake_sender()
    _patch_send_env(monkeypatch, sender, push_all=True)
    monkeypatch.setattr(callbacks, '_active_push_allowed', lambda tid, is_uid: tid != 'U_FULL')
    for uid in ('U_OK', 'U_FULL'):
        callbacks.cb_match_event(uid, True, 'new_game', '狼人杀')

    assert await callbacks.notify_restart_rooms('') == 1
    assert [c.args[0] for c in sender.send_to_user.await_args_list] == ['U_OK']


# ─────────────────────────────────────────────────────────────────────────
# 不计分对局的补记 —— 引擎不写库,靠结算正文补账
# ─────────────────────────────────────────────────────────────────────────

_SETTLE_UNRANKED = ('游戏结束，公布分数：\n'
                    '[0号：<@U1>] 3\n[1号：<@U2>] -3\n[2号：机器人0号] 0\n'
                    '感谢诸位参与！\n\n游戏结果不记录：因为该游戏为非正式游戏')
_SETTLE_SOLO = ('游戏结束，公布分数：\n[0号：<@U1>] 3\n'
                '感谢诸位参与！\n\n游戏结果不记录：因为玩家数小于 2')


@pytest.fixture
def _recorded(monkeypatch):
    """截住 metrics.record_unranked_match,只看调了什么。"""
    calls = []
    monkeypatch.setattr(callbacks.metrics, 'record_unranked_match',
                        lambda *a, **k: calls.append(a))
    callbacks._pending_unranked.clear()
    yield calls
    callbacks._pending_unranked.clear()


def test_unranked_settlement_is_recorded_with_game_players_and_group(_recorded):
    """★ 游戏名只有 cb_match_event 拿得到(它自己把 current_game 清了),原因与
    参与者只有正文里有 —— 两边合起来才凑得出一条账。电脑玩家不带 @,天然不入。"""
    state.current_game['g:88'] = '决胜二十一点'
    callbacks.cb_match_event('88', False, 'game_over_unrecorded', '')
    callbacks.cb_send_text_message('88', False, _SETTLE_UNRANKED)

    assert _recorded == [('决胜二十一点', ['U1', 'U2'], '88')]


def test_unranked_private_match_records_empty_group(_recorded):
    state.current_game['u:9'] = '大富翁'
    callbacks.cb_match_event('9', True, 'game_over_unrecorded', '')
    callbacks.cb_send_text_message('9', True, _SETTLE_UNRANKED)

    assert _recorded == [('大富翁', ['U1', 'U2'], '')]


def test_solo_and_recorded_settlements_are_not_counted(_recorded):
    """★ 「不记录」还有单机局与未连库两种原因,它们不是不计分,不能混进来。"""
    state.current_game['g:1'] = '大富翁'
    callbacks.cb_match_event('1', False, 'game_over_unrecorded', '')
    callbacks.cb_send_text_message('1', False, _SETTLE_SOLO)

    state.current_game['g:2'] = '大富翁'
    callbacks.cb_match_event('2', False, 'game_over', '')
    assert 'g:2' not in callbacks._pending_unranked      # 计分局压根不寄存
    callbacks.cb_send_text_message('2', False, '游戏结束，公布分数：\n[0号：<@U1>] 3')

    assert _recorded == []


def test_unranked_stash_does_not_leak_into_the_next_message(_recorded):
    """★ 寄存项只对紧随其后的那条结算文本有效 —— 不无条件 pop 的话,下一条普通广播会被当成这一局的结算。"""
    state.current_game['g:5'] = '大富翁'
    callbacks.cb_match_event('5', False, 'game_over_unrecorded', '')
    callbacks.cb_send_text_message('5', False, '这不是结算广播')
    callbacks.cb_send_text_message('5', False, _SETTLE_UNRANKED)

    assert _recorded == []
    assert 'g:5' not in callbacks._pending_unranked


def test_unranked_without_known_game_still_counts_the_match(_recorded):
    """游戏名未知也要记:这一局确实发生了,只是上不了游戏榜。"""
    callbacks.cb_match_event('6', False, 'game_over_unrecorded', '')
    callbacks.cb_send_text_message('6', False, _SETTLE_UNRANKED)

    assert _recorded == [('', ['U1', 'U2'], '6')]


# ─────────────────────────────────────────────────────────────────────────
# 引擎崩溃自启:审计
# ─────────────────────────────────────────────────────────────────────────

def test_engine_crash_restart_is_audited(tmp_path, monkeypatch):
    """★ 崩溃自启必须在 execv 之前落审计 —— 工作线程 return 时可能在
    tcache_thread_shutdown 撞出 SIGABRT,C++ 侧当场 execv,晚一步就永远写不进去。"""
    from plugins.LGTBot_ElainaBot.mod.ops import audit

    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit.db'))
    monkeypatch.setattr(callbacks, '_crash_handled', False)
    monkeypatch.setattr(state, 'event_loop', None)      # 走「无 loop → 直接 execv」分支

    execv_called = []
    monkeypatch.setattr(callbacks.os, 'execv',
                        lambda *a: execv_called.append(a))

    callbacks.cb_lgtbot_crashed('U1', 'G1', False, '触发崩溃的原文', 11)

    assert execv_called, '崩溃路径应当走到 execv'
    entries = audit.get_entries()
    assert len(entries) == 1
    e = entries[0]
    assert e['cat'] == 'restart' and e['action'] == '引擎崩溃自动重启'
    assert e['src'] == audit.SRC_AUTO and e['ok'] is True
    assert 'SIGSEGV' in e['detail']
    # 用户原文只进本地 log,不能随审计进面板
    assert '触发崩溃的原文' not in e['detail']


# ─────────────────────────────────────────────────────────────────────────
# 引擎拿到的昵称拼不出 HTML 标签
# ─────────────────────────────────────────────────────────────────────────

def test_engine_names_cannot_form_html_tags(monkeypatch):
    """★ 引擎把昵称原样拼进对局图片的 HTML(浏览器内核渲染),markdown 反斜杠拦不住标签:尖括号换成全角。"""
    monkeypatch.setattr(callbacks.userinfo, 'display_name', lambda uid: '<img src=//x.cn/a.png>坏')
    out = callbacks.cb_get_user_name('U1')
    assert '<' not in out and '>' not in out and out == '＜img src=//x.cn/a.png＞坏'
