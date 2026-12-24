#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""quota 模块测试 —— 配额状态机 / 异步等待 / 多 waiter 唤醒 race。

被测重点:
  · refresh_ref + try_consume_ref 基本路径
  · try_consume_ref 三种 None 原因:无 ref / 过期 / 配额满
  · has_valid_ref **区分配额满 vs 无 ref**:前者 ref 仍有效、值得等刷新,后者私信场景应直接丢弃
  · wait_and_consume 唤醒 + 超时
  · 多 waiter 并发唤醒(per-waiter Event 避免共享 Event 信号丢失)
"""

from __future__ import annotations

import asyncio
import time

import pytest

# 注意:conftest.py 已 inject 假 boot,这里 import 不会触发真 C++ 加载
from plugins.LGTBot_ElainaBot.mod.messaging import quota
from plugins.LGTBot_ElainaBot.mod import state as _state


# ─────────────────────────────────────────────────────────────────────────
# 同步测试:refresh / try_consume / has_valid_ref 配额状态机
# ─────────────────────────────────────────────────────────────────────────


def test_refresh_ref_sets_active_ref():
    """refresh_ref 写入后,try_consume_ref 能拿到完整 4-tuple"""
    quota.refresh_ref('g:group1', 'msg_id', 'MSG_AAA', appid='app1')

    consumed = quota.try_consume_ref('g:group1')
    assert consumed is not None
    ref_type, ref_value, count, appid = consumed
    assert ref_type == 'msg_id'
    assert ref_value == 'MSG_AAA'
    assert count == 1
    assert appid == 'app1'


def test_try_consume_ref_missing_returns_none():
    """从未 refresh 过的 key,try_consume_ref 返回 None"""
    assert quota.try_consume_ref('u:never_seen') is None


def test_try_consume_ref_expired_returns_none_and_reaps():
    """过期 ref 返回 None,且**自动从 _active_ref 字典里清掉**"""
    quota.refresh_ref('g:gx', 'msg_id', 'msg_x')
    quota._active_ref['g:gx'][0]['expires_at'] = time.time() - 1

    assert quota.try_consume_ref('g:gx') is None
    assert 'g:gx' not in quota._active_ref


def test_try_consume_ref_quota_exhausted_returns_none():
    """配额满 (count >= ref_quota) 时返回 None,但 ref 仍在字典里"""
    quota.refresh_ref('g:gy', 'msg_id', 'msg_y')
    for _ in range(quota.ref_quota('g:gy')):
        assert quota.try_consume_ref('g:gy') is not None

    # 再来一次:配额耗尽 → None,但 ref 还在字典(关键,跟过期分支区分)
    assert quota.try_consume_ref('g:gy') is None
    assert 'g:gy' in quota._active_ref
    assert quota._active_ref['g:gy'][0]['count'] == quota.ref_quota('g:gy')


def test_has_valid_ref_distinguishes_full_vs_missing():
    """**关键 msg_id 越权前置区分** —— has_valid_ref 必须能区分:
       · 配额满但 ref 在 TTL 内 → True(值得等刷新)
       · 无 ref / 已过期       → False(无效 msg_id,私信发主动消息必拒,应丢弃)
    """
    # 场景 A:完全没 ref
    assert quota.has_valid_ref('u:nobody') is False

    # 场景 B:有 ref 且配额未满 → True
    quota.refresh_ref('u:alice', 'msg_id', 'msg_a')
    assert quota.has_valid_ref('u:alice') is True

    # 场景 C:配额耗尽但 ref 在 TTL 内 → 仍然 True(单聊配额 4 条)
    for _ in range(quota.ref_quota('u:alice')):
        quota.try_consume_ref('u:alice')
    assert quota.try_consume_ref('u:alice') is None  # 确认配额已满
    assert quota.has_valid_ref('u:alice') is True    # ← 关键:仍 True


def test_has_valid_ref_reaps_expired():
    """has_valid_ref 调用时也清过期 ref,与 try_consume_ref 行为一致"""
    quota.refresh_ref('u:zombie', 'msg_id', 'm')
    quota._active_ref['u:zombie'][0]['expires_at'] = time.time() - 1

    assert quota.has_valid_ref('u:zombie') is False
    assert 'u:zombie' not in quota._active_ref


def test_refresh_ref_with_empty_value_noop():
    """ref_value='' 是非法输入,refresh_ref 直接返回不写入"""
    quota.refresh_ref('g:emptyval', 'msg_id', '')
    assert 'g:emptyval' not in quota._active_ref


def test_build_refresh_button_last_flag():
    """is_last=True 时文案变「⚠️ 最终刷新」+ style=1(主色高亮)"""
    normal = quota.build_refresh_button(is_last=False)
    assert isinstance(normal, list) and len(normal) == 1
    assert '🔄' in normal[0]['text']
    assert normal[0]['style'] == 0
    assert normal[0]['type'] == 1
    assert normal[0]['data'] == quota.RELAY_BUTTON_DATA

    last = quota.build_refresh_button(is_last=True)
    assert '⚠️' in last[0]['text'] and '最终' in last[0]['text']
    assert last[0]['style'] == 1


# ─────────────────────────────────────────────────────────────────────────
# 异步测试:wait_and_consume 唤醒 / 超时 / 多 waiter
# ─────────────────────────────────────────────────────────────────────────


async def test_wait_and_consume_wakes_on_refresh():
    """wait_and_consume 阻塞期间,refresh_ref 应能唤醒并让它拿到新配额。"""
    # refresh_ref 经 state.event_loop 跨线程唤醒 waiter,这里注入当前 running loop
    _state.event_loop = asyncio.get_running_loop()
    quota.refresh_ref('g:gw', 'msg_id', 'old', appid='a1')
    for _ in range(quota.ref_quota('g:gw')):
        quota.try_consume_ref('g:gw')

    async def _refresher():
        await asyncio.sleep(0.05)
        quota.refresh_ref('g:gw', 'msg_id', 'new', appid='a2')

    waiter_task = asyncio.create_task(quota.wait_and_consume('g:gw', timeout=2.0))
    refresher_task = asyncio.create_task(_refresher())

    consumed = await waiter_task
    await refresher_task

    assert consumed is not None
    ref_type, ref_value, count, appid = consumed
    assert ref_value == 'new'      # 新刷新的 value
    assert count == 1              # 全新 ref,从 1 开始
    assert appid == 'a2'


async def test_wait_and_consume_timeout_returns_none():
    """无 refresh 在 timeout 内到达 → 返回 None"""
    _state.event_loop = asyncio.get_running_loop()
    # 没有任何 ref,直接等很短超时
    result = await quota.wait_and_consume('u:lonely', timeout=0.1)
    assert result is None
    # 测完 waiter 字典应该已清干净
    assert 'u:lonely' not in quota._ref_waiters


async def test_multiple_waiters_all_woken():
    """3 个并发 wait_and_consume 同一 key,refresh 后应**全部苏醒**。

    每个 waiter 独立一个 Event:共享 Event 被其中一个 clear() 后,其余 waiter 会死等。
    """
    _state.event_loop = asyncio.get_running_loop()

    async def _refresher():
        await asyncio.sleep(0.05)
        quota.refresh_ref('g:multi', 'msg_id', 'new')

    tasks = [
        asyncio.create_task(quota.wait_and_consume('g:multi', timeout=1.0))
        for _ in range(3)
    ]
    asyncio.create_task(_refresher())

    results = await asyncio.gather(*tasks)
    # 群聊一条 ref 有 5 次配额,3 个 waiter 都抢得到
    assert all(r is not None for r in results), \
        f'expected all 3 waiters woken, got {results}'
    # 三个抢到的 count 应该是 1,2,3 的某种排列(并发顺序不定)
    counts = sorted(r[2] for r in results)
    assert counts == [1, 2, 3]


# ─────────────────────────────────────────────────────────────────────────
# 场景区分:单聊 4 条 / 60 分钟,群聊 5 条 / 60 分钟(官方「被动消息」表)
# ─────────────────────────────────────────────────────────────────────────


def test_scene_constants_group_vs_dm():
    assert quota.ref_quota('g:g1') == 5
    assert quota.ref_quota('u:u1') == 4
    # msg_id 群与单聊都是 60 分钟,各留 60s 余量;event_id 群聊私信都是 5 分钟、5 次
    assert quota.ref_ttl('g:g1') == pytest.approx(3540.0)
    assert quota.ref_ttl('u:u1') == pytest.approx(3540.0)
    assert quota.ref_ttl('g:g1', 'event_id') == quota.ref_ttl('u:u1', 'event_id') == pytest.approx(290.0)
    assert quota.ref_quota('g:g1', 'event_id') == quota.ref_quota('u:u1', 'event_id') == 5
    # 刷新按钮阈值 = 倒数第 2 条:群 4/5,单聊 3/4
    assert quota.refresh_threshold('g:g1') == 4
    assert quota.refresh_threshold('u:u1') == 3


def test_dm_quota_is_four():
    """单聊第 5 次消费必须失败 —— 官方限制每条消息只能被动回复 4 次。"""
    quota.refresh_ref('u:dm4', 'msg_id', 'm')
    counts = []
    for _ in range(4):
        consumed = quota.try_consume_ref('u:dm4')
        assert consumed is not None
        counts.append(consumed[2])
    assert counts == [1, 2, 3, 4]
    assert quota.try_consume_ref('u:dm4') is None      # 第 5 次:超出单聊配额
    assert quota.has_valid_ref('u:dm4') is True        # ref 未过期,值得等刷新


@pytest.mark.parametrize('key', ['g:ev', 'u:ev'])
def test_event_id_expires_after_five_minutes(key):
    """★ 点按钮登记的 event_id 5 分钟后不再拿来用(再用会被拒 40034026),群聊私信一样;同一时刻登记的 msg_id 照样可用。"""
    quota.refresh_ref(key, 'event_id', 'E')
    quota.refresh_ref(key, 'msg_id', 'M')
    for ref in quota._active_ref[key]:
        ref['expires_at'] -= 300                  # 模拟 5 分钟后
    q = quota.ref_quota(key)
    assert [quota.try_consume_ref(key)[1] for _ in range(q)] == ['M'] * q
    assert [r['ref_value'] for r in quota._active_ref[key]] == ['M']


def test_dm_event_id_allows_five_replies():
    """★ 私信点回调按钮得到的 event_id 能回复 5 次(私信 msg_id 只有 4 次),刷新按钮照样在倒数第 2 条起出现。"""
    quota.refresh_ref('u:ev5', 'event_id', 'E')
    used = [c[2] for c in (quota.try_consume_ref('u:ev5') for _ in range(5))]
    assert used == [0, 1, 2, 3, 4] and quota.try_consume_ref('u:ev5') is None


def test_soonest_expiring_ref_is_used_first():
    """★ 后登记的群聊 event_id 比先登记的 msg_id 先过期:先用 event_id 的次数,别让它白白过期。"""
    quota.refresh_ref('g:soon', 'msg_id', 'M')
    quota.refresh_ref('g:soon', 'event_id', 'E')
    got = [c[1] for c in (quota.try_consume_ref('g:soon') for _ in range(10))]
    assert got == ['E'] * 5 + ['M'] * 5


def test_group_ref_stays_valid_for_an_hour():
    """群聊引用按 60 分钟计时:登记 10 分钟后仍可被动回复。"""
    quota.refresh_ref('g:hour', 'msg_id', 'm')
    ref = quota._active_ref['g:hour'][0]
    assert ref['expires_at'] - time.time() == pytest.approx(quota.REF_TTL_GROUP, abs=1.0)
    ref['expires_at'] -= 600                      # 模拟 10 分钟后
    assert quota.try_consume_ref('g:hour') is not None


# ─────────────────────────────────────────────────────────────────────────
# 引用池:多条引用各自计次,新引用不覆盖旧引用剩下的次数
# ─────────────────────────────────────────────────────────────────────────


def _values(key):
    return [quota.try_consume_ref(key) for _ in range(12)]


def test_pool_keeps_the_rest_of_older_refs():
    """★ 新消息进来不作废旧 msg_id 剩下的次数:先用完快过期的 A,再用 B,两条合计 10 次。"""
    quota.refresh_ref('g:pool', 'msg_id', 'A')
    quota.try_consume_ref('g:pool')
    quota.try_consume_ref('g:pool')
    quota.refresh_ref('g:pool', 'msg_id', 'B')
    got = [c[1] if c else None for c in _values('g:pool')]
    assert got == ['A'] * 3 + ['B'] * 5 + [None] * 4


def test_refresh_same_ref_keeps_its_count():
    """同一条消息被多个 handler 各登记一次不能把计数清零,否则会多回复几次被 QQ 拒。"""
    quota.refresh_ref('g:dup', 'msg_id', 'A')
    for _ in range(3):
        quota.try_consume_ref('g:dup')
    quota.refresh_ref('g:dup', 'msg_id', 'A')
    assert len(quota._active_ref['g:dup']) == 1
    assert sum(c is not None for c in _values('g:dup')) == 2


def test_used_counts_down_the_whole_pool():
    """★ 折算的已用条数按整个池子算:两条引用共 10 次,只有剩 1 次时才到刷新阈值 4、用完时到 5。"""
    quota.refresh_ref('g:used', 'msg_id', 'A')
    quota.refresh_ref('g:used', 'msg_id', 'B')
    used = [c[2] for c in _values('g:used') if c]
    assert used == [0, 0, 0, 0, 0, 1, 2, 3, 4, 5]


def test_expired_refs_in_pool_are_skipped_and_reaped():
    quota.refresh_ref('g:mix', 'msg_id', 'OLD')
    quota.refresh_ref('g:mix', 'msg_id', 'NEW')
    quota._active_ref['g:mix'][0]['expires_at'] = time.time() - 1
    assert quota.try_consume_ref('g:mix')[1] == 'NEW'
    assert [r['ref_value'] for r in quota._active_ref['g:mix']] == ['NEW']


def test_drop_ref_moves_on_to_the_next_ref():
    """QQ 判失效的那条移出池子,下一次换别的引用;最后一条也移走后 key 一并清掉。"""
    quota.refresh_ref('g:dead', 'msg_id', 'A')
    quota.refresh_ref('g:dead', 'event_id', 'E')
    quota.drop_ref('g:dead', 'A')
    assert quota.try_consume_ref('g:dead')[:2] == ('event_id', 'E')
    quota.drop_ref('g:dead', 'E')
    assert 'g:dead' not in quota._active_ref
    assert quota.has_valid_ref('g:dead') is False


def test_mark_used_hits_the_named_ref_only():
    """event.reply 吃掉的是被回复那条消息的次数,不是池里最快过期的那条。"""
    quota.refresh_ref('g:mark', 'msg_id', 'A')
    quota.refresh_ref('g:mark', 'msg_id', 'B')
    quota.mark_used('g:mark', 'B')
    assert {r['ref_value']: r['count'] for r in quota._active_ref['g:mark']} == {'A': 0, 'B': 1}
    quota.mark_used('g:mark', 'NOT_THERE')               # 不在池里:什么都不做
    assert sum(r['count'] for r in quota._active_ref['g:mark']) == 1


def test_pool_is_capped_dropping_the_oldest():
    for i in range(quota.REF_POOL_MAX + 3):
        quota.refresh_ref('g:cap', 'msg_id', f'M{i}')
    pool = quota._active_ref['g:cap']
    assert len(pool) == quota.REF_POOL_MAX
    assert pool[0]['ref_value'] == 'M3' and pool[-1]['ref_value'] == f'M{quota.REF_POOL_MAX + 2}'


# ─────────────────────────────────────────────────────────────────────────
# 私信借群引用:玩家本人在群里发的消息的 msg_id 可私聊回复他(需好友关系,与群内回复共用次数)
# ─────────────────────────────────────────────────────────────────────────


def test_borrow_takes_the_players_own_group_msg_id():
    """★ 只借本人发的群消息 msg_id(别人的、event_id 都不借),挑最快过期的那条;借走的次数与群内回复共用。"""
    quota.refresh_ref('g:G1', 'msg_id', 'A', 'APP', uid='U1')
    quota.refresh_ref('g:G1', 'msg_id', 'B', 'APP', uid='U2')
    quota.refresh_ref('g:G1', 'event_id', 'E', 'APP', uid='U1')
    quota.refresh_ref('g:G2', 'msg_id', 'C', 'APP', uid='U1')
    quota._active_ref['g:G2'][0]['expires_at'] += 60
    assert quota.borrow_group_ref('U1') == ('g:G1', 'A', 'APP')
    assert {r['ref_value']: r['count'] for r in quota._active_ref['g:G1']} == {'A': 1, 'B': 0, 'E': 0}
    for _ in range(4):
        quota.borrow_group_ref('U1')
    assert quota.borrow_group_ref('U1')[:2] == ('g:G2', 'C')
    assert quota.borrow_group_ref('NOBODY') is None and quota.borrow_group_ref('') is None


def test_borrow_cooldown_per_player_and_global():
    """★ 借用被拒后暂停:按人只停这个人,私聊机器人(登记私信引用)或冷却到期即恢复;全局暂停对所有人生效。"""
    quota.refresh_ref('g:G1', 'msg_id', 'A', uid='U1')
    quota.refresh_ref('g:G1', 'msg_id', 'B', uid='U2')
    quota.block_borrow('U1')
    assert quota.borrow_group_ref('U1') is None and quota.borrow_group_ref('U2')[1] == 'B'
    quota.refresh_ref('u:U1', 'msg_id', 'DM')
    assert quota.borrow_group_ref('U1')[1] == 'A'
    quota.block_borrow()
    assert quota.borrow_group_ref('U1') is None and quota.borrow_group_ref('U2') is None
    quota._borrow_block['*'] = time.time() - 1
    assert quota.borrow_group_ref('U2')[1] == 'B'


def test_release_ref_gives_the_reply_back():
    quota.refresh_ref('g:G1', 'msg_id', 'A', uid='U1')
    quota.borrow_group_ref('U1')
    quota.release_ref('g:G1', 'A')
    quota.release_ref('g:G1', 'A')
    assert quota._active_ref['g:G1'][0]['count'] == 0


def test_refs_with_or_without_uid_work_on_the_shared_paths():
    """持久 dict 里的引用多了可选的 uid:按旧代码原样的取用 / 计次 / 移除逻辑读写带 uid 的引用照常工作,不带 uid 的旧引用不会被借。"""
    quota._active_ref['g:G1'] = [{'ref_type': 'msg_id', 'ref_value': 'OLD', 'count': 0, 'expires_at': time.time() + 600, 'appid': 'APP'}]
    quota.refresh_ref('g:G1', 'msg_id', 'NEW', 'APP', uid='U1')
    pool = quota._active_ref['g:G1']
    first = next(r for r in pool if r['count'] < quota.ref_quota('g:G1'))      # 旧代码的取用:池子里第一条还有次数的
    first['count'] += 1
    quota.mark_used('g:G1', 'NEW')
    assert quota.borrow_group_ref('U1') == ('g:G1', 'NEW', 'APP') and [(r['ref_value'], r['count']) for r in pool] == [('OLD', 1), ('NEW', 2)]
    quota.drop_ref('g:G1', 'NEW')
    assert quota.borrow_group_ref('U1') is None and quota.has_valid_ref('g:G1')


def test_rebinding_keeps_only_the_new_bots_refs():
    """★ 换绑后同一个群的引用池里可能还留着旧 bot 的消息 ID,新 bot 用不了:全部丢掉,连同旧 bot 的借用冷却;新 bot 自己的引用与已用次数不动。"""
    quota.refresh_ref('g:G1', 'msg_id', 'OLD', 'A', uid='U1')
    quota.refresh_ref('g:G1', 'msg_id', 'NEW', 'B', uid='U1')
    quota.refresh_ref('g:G2', 'msg_id', 'OLD2', 'A')
    quota.mark_used('g:G1', 'NEW')
    quota.block_borrow()
    quota.keep_only_bot('B')
    assert [(r['ref_value'], r['count']) for r in quota._active_ref['g:G1']] == [('NEW', 1)] and 'g:G2' not in quota._active_ref
    assert quota.borrow_group_ref('U1') == ('g:G1', 'NEW', 'B')
    quota.block_borrow()
    quota.keep_only_bot('B')                    # 没有旧 bot 的引用:热重载时照常下发配置,什么都不动
    assert quota.borrow_group_ref('U1') is None and len(quota._active_ref['g:G1']) == 1
