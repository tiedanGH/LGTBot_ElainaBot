#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""identity 测试 —— ID 映射的记录与落盘,以及绑定统一 ID 时收、发、查三处的转换。

事件用主框架真的 ``Event`` 解析真实形状的报文。约定三个机器人:MAIN 是主机器人(统一 ID 就是它的 openid),
BACK 已关联 MAIN,OTHER 没有关联。同一位玩家 ``p`` 在 BACK 的原生 ID 是 ``n(p)``,统一 ID 是 ``u(p)``;群同理 ``ng`` / ``ug``。
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.message.event import Event
from plugins.LGTBot_ElainaBot.mod import boot, callbacks, dispatcher, helpers, identity, state
from plugins.LGTBot_ElainaBot.mod.messaging import buttons, quota, uploader
from plugins.LGTBot_ElainaBot.mod.users import userinfo

MAIN, BACK, OTHER = '102000001', '1905000002', '1903000004'
OK = (True, {'id': 'X'}, {})


def _pad(prefix, x):
    return prefix + str(x).rjust(32 - len(prefix), '0')


def n(x):
    return _pad('nu', x)


def u(x):
    return _pad('uu', x)


def ng(x):
    return _pad('ng', x)


def ug(x):
    return _pad('ug', x)


# ──────── 报文 ────────────────────────────────────────────────────────────

def _event(appid, t, d, sender=None):
    ev = Event.from_websocket(appid, {'id': f'EV{id(d)}', 't': t, 'd': d})
    ev._sender = sender
    return ev


def group_msg(p, g=1, text='/战绩', *, appid=BACK, uni=True, full=False, at=True, native=None, sender=None, **author):
    """群消息;``uni=False`` 时不带任何统一 ID。"""
    d = {'id': f'M{p}', 'content': text, 'group_openid': ng(g),
         'author': {'id': native or n(p), 'member_openid': native or n(p), 'username': f'玩家{p}', **author},
         'mentions': [{'is_you': True}] if at else []}
    if uni:
        d['author']['union_openid'] = u(p)
        d['union_group_openid'] = ug(g)
    return _event(appid, 'GROUP_MESSAGE_CREATE' if full else 'GROUP_AT_MESSAGE_CREATE', d, sender)


def dm(p, text='赛况', *, appid=BACK, uni=True, sender=None):
    author = {'id': n(p), 'user_openid': n(p)}
    if uni:
        author['union_openid'] = u(p)
    return _event(appid, 'C2C_MESSAGE_CREATE', {'id': f'D{p}', 'content': text, 'author': author}, sender)


def moved(p, g=1, **kw):
    """机器人关联的应用换了以后收到的群消息:玩家与群的统一 ID 都是另一套。"""
    ev = group_msg(p, g, **kw)
    ev.raw['d']['author']['union_openid'], ev.raw['d']['union_group_openid'] = _pad('xu', p), _pad('xg', g)
    return ev


def button(p, g=1, data='/加入', *, appid=BACK, sender=None):
    d = {'id': f'I{p}', 'data': {'resolved': {'button_data': data}}}
    d.update({'chat_type': 1, 'group_openid': ng(g), 'group_member_openid': n(p)} if g else {'chat_type': 2, 'user_openid': n(p)})
    return _event(appid, 'INTERACTION_CREATE', d, sender)


# ──────── 环境 ────────────────────────────────────────────────────────────

class FakeLog:
    """按 SQL 查真的 SQLite 内存库,表结构取主框架里用到的列。"""

    def __init__(self, base_dir=''):
        self._base_dir = base_dir
        self.queued = []
        self.con = sqlite3.connect(':memory:', check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(
            'CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT DEFAULT "");'
            'CREATE TABLE members (user_id TEXT PRIMARY KEY);'
            'CREATE TABLE groups_users (group_id TEXT PRIMARY KEY, group_name TEXT DEFAULT "", is_full_access INTEGER DEFAULT 0, allow_proactive_msg INTEGER DEFAULT 0, in_group INTEGER DEFAULT 1);'
            'CREATE TABLE group_members (group_id TEXT, user_id TEXT, last_active TEXT);')

    def query_data(self, sql, params=()):
        return [dict(r) for r in self.con.execute(sql, params).fetchall()]

    def query(self, *a, **k):
        return []

    def db_queue(self, sql, params=()):
        self.queued.append(tuple(params))

    def names(self, rows):
        self.con.executemany('INSERT INTO users VALUES (?,?)', rows)


def _bot(appid, base_dir=''):
    sender = MagicMock()
    sender._appid, sender._bot_name = appid, f'机器人{appid}'
    for name in ('send_to_user', 'send_to_group', 'reply'):
        setattr(sender, name, AsyncMock(return_value=OK))
    sender.get_group_bot_state = AsyncMock(return_value=({'allow_proactive_msg': True, 'member_role': 'admin'}, None))
    return types.SimpleNamespace(sender=sender, log_service=FakeLog(base_dir), robot_qq='1', name=f'机器人{appid}', token_manager=None)


@pytest.fixture
def bots(monkeypatch, tmp_path):
    """三个已加载的机器人,绑定 BACK 的统一 ID。"""
    import sys
    all_bots = {a: _bot(a, str(tmp_path / a)) for a in (MAIN, BACK, OTHER)}
    stub = types.ModuleType('core.bot.manager')
    stub._bot_manager_ref = types.SimpleNamespace(_bots=all_bots, module_manager=None)
    monkeypatch.setitem(sys.modules, 'core.bot.manager', stub)
    monkeypatch.setattr(state, 'bind_bot_appid', BACK)
    monkeypatch.setattr(state, 'bind_id_type', 'union_openid')
    userinfo._NAME_CACHE.clear()
    userinfo._LAST_WRITE_TS.clear()
    userinfo._home.clear()
    return all_bots


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = str(tmp_path / 'identity.db')
    monkeypatch.setattr(identity, 'DB_PATH', path)
    return path


def know(*players, groups=(1,), appid=BACK):
    """让机器人认识这些玩家与群。"""
    for p in players:
        identity.observe(group_msg(p, groups[0], appid=appid))
    for g in groups:
        identity.observe(group_msg(players[0] if players else 'x', g, appid=appid))


def _rows(path, table):
    con = sqlite3.connect(path)
    try:
        return sorted(con.execute(f'SELECT * FROM {table}').fetchall())
    finally:
        con.close()


# ─────────────────────────────────────────────────────────────────────────
# 记录
# ─────────────────────────────────────────────────────────────────────────

def test_messages_teach_both_ids_of_player_and_group():
    identity.observe(group_msg(1, 7))
    identity.observe(dm(2))
    assert identity.known_users(BACK) == {n(1): u(1), n(2): u(2)}
    assert identity.counts(BACK) == (2, 1)
    assert identity.bot_state(BACK) == identity.LINKED
    assert identity.counts(MAIN) == (0, 0) and identity.bot_state(MAIN) == ''


def test_member_join_and_friend_add_teach_too():
    """成员入群与加好友的原生 ID 写在外层;这两种事件不参与机器人状态的判断。"""
    identity.observe(_event(BACK, 'GROUP_MEMBER_ADD', {'member_openid': n(3), 'union_openid': u(3), 'group_openid': ng(2), 'union_group_openid': ug(2)}))
    identity.observe(_event(BACK, 'FRIEND_ADD', {'openid': n(4), 'author': {'union_openid': u(4)}}))
    assert identity.known_users(BACK) == {n(3): u(3), n(4): u(4)}
    assert identity.counts(BACK) == (2, 1) and identity.bot_state(BACK) == ''


def test_main_bot_only_keeps_its_state():
    """★ 主机器人两种 ID 相同:只记状态,不为几千名玩家各存一行。"""
    identity.observe(group_msg(1, appid=MAIN, native=u(1), union_openid=u(1), uni=False))
    assert identity.bot_state(MAIN) == identity.SAME
    assert identity.counts(MAIN) == (0, 0)


def test_known_pairs_are_not_queued_again():
    identity.observe(group_msg(1))
    first = list(identity._s['pending'])
    assert [t for t, _row in first] == ['user_ids', 'group_ids', 'bots']
    for _ in range(3):
        identity.observe(group_msg(1))
    assert identity._s['pending'] == first


def test_new_link_drops_everything_recorded_for_that_bot(db, monkeypatch):
    """★ 同一个人的统一 ID 变了 = 关联的应用换了:这个机器人的旧记录连同还没写盘的全部清掉,从这条消息起重新记;别的机器人不受影响。"""
    warned = []
    monkeypatch.setattr(identity.log, 'warning', warned.append)
    monkeypatch.setattr(state, 'bind_id_type', 'union_openid')
    know(1, 2, 3, groups=(1, 2))
    know(1, appid=OTHER)
    identity.flush()
    know(4)                                             # 还在等写盘
    identity.observe(moved(1))
    assert identity.known_users(BACK) == {n(1): _pad('xu', 1)} and identity.counts(BACK) == (1, 1) and identity.bot_state(BACK) == identity.LINKED
    assert identity.to_native(BACK, u(1)) == '' and identity.to_internal(BACK, n(2)) == '' and identity.to_native(BACK, _pad('xg', 1), True) == ng(1)
    assert identity.link_since(BACK) and len(warned) == 1 and '4 人 2 群' in warned[0]
    identity.observe(moved(2, 2))
    identity.flush()
    assert _rows(db, 'user_ids') == [(OTHER, n(1), u(1)), (BACK, n(1), _pad('xu', 1)), (BACK, n(2), _pad('xu', 2))]
    assert _rows(db, 'group_ids') == [(OTHER, ng(1), ug(1)), (BACK, ng(1), _pad('xg', 1)), (BACK, ng(2), _pad('xg', 2))]
    assert _rows(db, 'links') == [(BACK, identity.link_since(BACK))] and len(warned) == 1


def test_changed_group_alone_is_not_a_new_link(db, monkeypatch):
    """只认人:发送者的统一 ID 没变、或是不认识的人,群的变了只更新这个群,旧的群 ID 不再对得上;实时消息与补录一样。"""
    monkeypatch.setattr(state, 'bind_id_type', 'union_openid')
    know(1, 2, groups=(1, 2))
    ev = group_msg(1)
    ev.raw['d']['union_group_openid'] = _pad('xg', 1)
    identity.observe(ev)
    assert identity.counts(BACK) == (2, 2) and not identity.link_since(BACK)
    assert identity.to_native(BACK, _pad('xg', 1), True) == ng(1) and identity.to_native(BACK, ug(1), True) == ''
    identity.observe(moved(7, 2))
    assert identity.counts(BACK) == (3, 2) and identity.to_native(BACK, _pad('xg', 2), True) == ng(2) and not identity.link_since(BACK)
    ev.raw['d']['union_group_openid'] = _pad('yg', 1)
    identity.backfill(BACK, [D1], MessageLogs({D1: [('receive', group_msg(1)), ('receive', ev)]}).query)
    assert identity.counts(BACK) == (3, 2) and identity.to_native(BACK, _pad('yg', 1), True) == ng(1) and not identity.link_since(BACK)


def test_memory_left_by_an_older_version_is_completed(monkeypatch):
    """热重载后沿用旧版本留下的内存,里面没有更换时刻这两项:补上,原有映射照用。"""
    import importlib.util
    old = {k: v for k, v in identity._s.items() if k not in ('since', 'wipes')}
    monkeypatch.setitem(boot._get_persistent(), 'identity', old)
    spec = importlib.util.spec_from_file_location('plugins.LGTBot_ElainaBot.mod._identity_again', identity.__file__)
    again = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(again)
    assert again._s is old and again.link_since(BACK) == '' and old['wipes'] == {}


def test_buttons_carry_no_union_and_change_nothing():
    identity.observe(group_msg(1))
    before = list(identity._s['pending'])
    for _ in range(9):
        identity.observe(button(1))
        identity.observe(button(5))
    assert identity.bot_state(BACK) == identity.LINKED and identity._s['pending'] == before


@pytest.mark.parametrize('gone', [dict(uni=False), dict(uni=False, native=n(8), union_openid=n(8))])
def test_link_counts_as_lost_only_after_several_messages(gone):
    """★ 偶尔一条不带统一 ID 不算;连续几条不带、或统一 ID 变回机器人自己的 openid,才判关联解除。已记录的映射照常留着。"""
    identity.observe(group_msg(1))
    identity.observe(group_msg(8, **gone))
    assert identity.bot_state(BACK) == identity.LINKED
    for _ in range(identity._LOST_AFTER - 2):
        identity.observe(group_msg(8, **gone))
    assert identity.bot_state(BACK) == identity.LINKED
    identity.observe(group_msg(1))                      # 又带上了,重新计数
    for _ in range(identity._LOST_AFTER - 1):
        identity.observe(group_msg(8, **gone))
    assert identity.bot_state(BACK) == identity.LINKED
    identity.observe(group_msg(8, **gone))
    assert identity.bot_state(BACK) == identity.NONE
    assert identity.known_users(BACK) == {n(1): u(1)}
    identity.observe(group_msg(2))
    assert identity.bot_state(BACK) == identity.LINKED


def test_unlinked_bot_is_known_from_the_first_message():
    identity.observe(group_msg(1, appid=OTHER, uni=False))
    assert identity.bot_state(OTHER) == identity.NONE


def test_other_bots_and_empty_senders_do_not_affect_state():
    identity.observe(group_msg(1))
    for _ in range(9):
        identity.observe(group_msg(2, uni=False, bot=True))
        identity.observe(_event(BACK, 'GROUP_AT_MESSAGE_CREATE', {'id': 'M', 'group_openid': ng(1), 'author': {'member_openid': '', 'union_openid': ''}}))
    assert identity.bot_state(BACK) == identity.LINKED


# ─────────────────────────────────────────────────────────────────────────
# 落盘
# ─────────────────────────────────────────────────────────────────────────

def _forget():
    """模拟进程重启:内存清空,只剩库文件。"""
    for k in ('user_ids', 'group_ids', 'user_rev', 'group_rev', 'bots', 'since', 'wipes'):
        identity._s[k].clear()
    identity._s.update(pending=[], loaded=False)


def test_flush_then_load_after_restart(db):
    know(1, 2, groups=(1, 2))
    identity.flush()
    assert identity._s['pending'] == []
    assert _rows(db, 'user_ids') == [(BACK, n(1), u(1)), (BACK, n(2), u(2))]
    assert _rows(db, 'group_ids') == [(BACK, ng(1), ug(1)), (BACK, ng(2), ug(2))]
    assert _rows(db, 'bots') == [(BACK, 'linked')]
    _forget()
    identity.load()
    assert identity.known_users(BACK) == {n(1): u(1), n(2): u(2)} and identity.counts(BACK) == (2, 2)
    assert identity._s['user_rev'][BACK][u(2)] == n(2) and identity.bot_state(BACK) == 'linked'


def test_load_runs_once_and_memory_wins(db):
    know(1)
    identity.flush()
    _forget()
    identity._learn(False, BACK, n(1), u(9))
    identity.load()
    assert identity.known_users(BACK) == {n(1): u(9)}
    con = sqlite3.connect(db)
    con.execute('INSERT INTO user_ids VALUES (?,?,?)', (BACK, n(5), u(5)))
    con.commit()
    con.close()
    identity.load()                                     # 已经读过,不再碰文件
    assert identity.known_users(BACK) == {n(1): u(9)}


def test_failed_flush_is_retried(db, monkeypatch):
    know(1)
    queued = list(identity._s['pending'])
    monkeypatch.setattr(identity, '_connect', MagicMock(side_effect=sqlite3.OperationalError('database is locked')))
    identity.flush()
    assert identity._s['pending'] == queued
    monkeypatch.undo()
    monkeypatch.setattr(identity, 'DB_PATH', db)
    identity.flush()
    assert identity._s['pending'] == [] and len(_rows(db, 'user_ids')) == 1


def test_failed_flush_still_drops_the_old_link_later(db, monkeypatch):
    """清旧记录那次写盘失败:留到下次,期间又换过关联的,更早的那批不再写回。"""
    know(1, 2)
    identity.flush()
    identity.observe(moved(1))
    monkeypatch.setattr(identity, '_connect', MagicMock(side_effect=sqlite3.OperationalError('database is locked')))
    identity.flush()
    assert list(identity._s['wipes']) == [BACK] and len(_rows(db, 'user_ids')) == 2

    def busy():
        identity._new_link(BACK, '2099-01-01 00:00:00')     # 写盘期间又认出一次更换
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(identity, '_connect', busy)
    identity.flush()
    monkeypatch.undo()
    monkeypatch.setattr(identity, 'DB_PATH', db)
    identity.flush()
    assert _rows(db, 'user_ids') == [] and _rows(db, 'group_ids') == [] and _rows(db, 'links') == [(BACK, '2099-01-01 00:00:00')]
    _forget()
    identity.load()
    assert identity.link_since(BACK) == '2099-01-01 00:00:00'


def test_corrupt_file_is_kept_aside(db):
    with open(db, 'wb') as f:
        f.write(b'not a database, just some bytes that are long enough to be read as a header' * 20)
    identity.load()
    know(1)
    identity.flush()
    assert _rows(db, 'user_ids') == [(BACK, n(1), u(1))]
    assert [f for f in os.listdir(os.path.dirname(db)) if '.corrupt_' in f]


def test_resync_merges_restored_file_with_memory(db):
    """★ 恢复备份:库文件换成旧的,内存里新认识的写回去,旧文件独有的并进内存。"""
    know(1)
    identity.flush()
    old = open(db, 'rb').read()
    _forget()
    os.remove(db)
    know(2)
    identity.flush()
    with open(db, 'wb') as f:
        f.write(old)
    identity.resync()
    assert identity.known_users(BACK) == {n(1): u(1), n(2): u(2)}
    assert [r[1] for r in _rows(db, 'user_ids')] == [n(1), n(2)]


def test_restored_backup_from_before_the_new_link_is_ignored(db):
    """★ 备份早于最近一次更换关联:里面是另一套统一 ID,不并进来,库里也清掉;别的机器人照常合并。"""
    know(1, 2)
    know(1, appid=OTHER)
    identity.flush()
    old = open(db, 'rb').read()
    identity.observe(moved(1))
    identity.flush()
    with open(db, 'wb') as f:
        f.write(old)
    identity.resync()
    assert identity.known_users(BACK) == {n(1): _pad('xu', 1)} and identity.known_users(OTHER) == {n(1): u(1)}
    assert _rows(db, 'user_ids') == [(OTHER, n(1), u(1)), (BACK, n(1), _pad('xu', 1))] and len(_rows(db, 'links')) == 1


async def test_new_pairs_are_written_in_one_batch_after_a_pause(db, monkeypatch):
    monkeypatch.setattr(identity, '_FLUSH_DELAY', 0.05)
    done = []
    real = identity.flush
    monkeypatch.setattr(identity, 'flush', lambda: (real(), done.append(1)))
    for p in range(1, 6):
        identity.observe(group_msg(p))
    assert done == [] and not os.path.exists(db)
    async def _until(times):
        for _ in range(150):
            await asyncio.sleep(0.02)
            if len(done) >= times:
                return
    await _until(1)
    assert done == [1] and len(_rows(db, 'user_ids')) == 5
    identity.observe(group_msg(6))                      # 之后的新映射重新计时、再写一次
    await _until(2)
    assert done == [1, 1] and len(_rows(db, 'user_ids')) == 6


async def test_hook_records_every_bot_and_unregisters(db, monkeypatch):
    """★ 走主框架真的 before_event 管道:没绑定的机器人也记录,事件原样往下传;重复注册不叠加,停止后不再记录并落盘。"""
    from core.module import hook
    monkeypatch.setattr(identity, '_hooked', False)
    hooks = hook.HookManager()
    monkeypatch.setattr(hook, 'get_hook_manager', lambda: hooks)
    await identity.start()
    await identity.start()
    assert len(hooks.list_hooks()['before_event']) == 1
    assert identity._hooked is False                    # 注册了不算,真的收到事件才算钩子可用
    ev = group_msg(1, appid=OTHER, uni=False, union_openid=u(1))
    assert await hooks.pipeline('before_event', ev) is ev
    assert identity._hooked is True
    assert identity.known_users(OTHER) == {n(1): u(1)}
    broken = types.SimpleNamespace(appid=OTHER)         # 记录出错也不能把事件弄丢
    monkeypatch.setattr(identity, 'observe', MagicMock(side_effect=RuntimeError('x')))
    assert await hooks.pipeline('before_event', broken) is broken
    await identity.stop()
    assert not hooks.has('before_event') and len(_rows(db, 'user_ids')) == 1


# ─────────────────────────────────────────────────────────────────────────
# 从消息日志补录
# ─────────────────────────────────────────────────────────────────────────

class MessageLogs:
    """按日期分库的消息日志(真 SQLite),``rows`` 是 {日期: [(方向, 原始报文), ...]},从 10:00 起每条隔一分钟。"""

    def __init__(self, rows):
        self.days, self.asked = {}, []
        for day, items in rows.items():
            con = self.days[day] = sqlite3.connect(':memory:')
            con.row_factory = sqlite3.Row
            con.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp TEXT, direction TEXT, raw_message TEXT)')
            self.add(day, *items)

    def add(self, day, *items):
        at = self.days[day].execute('SELECT COUNT(*) FROM log').fetchone()[0]
        self.days[day].executemany('INSERT INTO log (timestamp, direction, raw_message) VALUES (?,?,?)',
                                   [(f'{day} 10:{at + i:02}:00', d, r if isinstance(r, str) else json.dumps(r.raw)) for i, (d, r) in enumerate(items)])

    def query(self, log_type, sql, params=(), date=None):
        assert log_type == 'message'
        self.asked.append((date, params[0]))
        return [dict(r) for r in self.days[date].execute(sql, params)] if date in self.days else []


D1, D2, D3 = '2026-12-24', '2026-12-23', '2026-12-22'


@pytest.fixture(autouse=True)
def _fresh_backfill():
    identity._backfilled.clear()


def test_backfill_learns_from_kept_message_logs(db):
    """★ 主框架没让备用机器人触发本插件时收不到它的事件,也能从留存的日志认出玩家、群与关联状态并落盘。"""
    logs = MessageLogs({
        D1: [('receive', group_msg(1, 1)), ('receive', button(1)), ('send', group_msg(9)), ('receive', 'not json'), ('receive', '')],
        D2: [('receive', dm(2)), ('receive', group_msg(3, 2, bot=True))], D3: []})
    identity.backfill(BACK, [D1, D2, D3], logs.query)
    assert identity.known_users(BACK) == {n(1): u(1), n(2): u(2), n(3): u(3)} and identity.counts(BACK) == (3, 2)
    assert identity.bot_state(BACK) == identity.LINKED and len(_rows(db, 'user_ids')) == 3 and _rows(db, 'bots') == [(BACK, 'linked')]


def test_backfill_reads_only_new_rows_next_time(db):
    logs = MessageLogs({D1: [('receive', group_msg(1)), ('receive', group_msg(2))]})
    identity.backfill(BACK, [D1], logs.query)
    logs.add(D1, ('receive', group_msg(3)))
    identity.backfill(BACK, [D1], logs.query)
    assert logs.asked == [(D1, 0), (D1, 2)] and len(identity.known_users(BACK)) == 3


def test_backfill_after_a_new_link_takes_only_later_messages(db):
    """★ 日志里看得出换过关联:旧记录清掉,只收更换之后的;最后一条旧 ID 之后、首次出现新 ID 之前的(4 号)说不清属于哪次,也不要。重启后再补录,旧的不会回来。"""
    know(6)
    logs = MessageLogs({D1: [('receive', group_msg(4, 2)), ('receive', moved(1)), ('receive', moved(5, 3))], D2: [('receive', group_msg(1)), ('receive', group_msg(2))]})
    want = {n(1): _pad('xu', 1), n(5): _pad('xu', 5)}
    identity.backfill(BACK, [D1, D2], logs.query)
    assert identity.known_users(BACK) == want and identity.counts(BACK) == (2, 2) and identity.link_since(BACK) == f'{D1} 10:01:00'
    _forget()
    identity._backfilled.clear()
    identity.load()
    logs.asked.clear()
    identity.backfill(BACK, [D1, D2], logs.query)
    assert identity.known_users(BACK) == want and [d for d, _id in logs.asked] == [D1]


def test_backfill_notices_a_new_link_against_what_is_known(db):
    """只靠补录的机器人:之前补录过的人,在新的日志里换了统一 ID,旧记录全部清掉。"""
    logs = MessageLogs({D1: [('receive', group_msg(1)), ('receive', group_msg(2))]})
    identity.backfill(BACK, [D1], logs.query)
    logs.add(D1, ('receive', moved(3, 2)), ('receive', moved(1)))
    identity.backfill(BACK, [D1], logs.query)
    assert identity.known_users(BACK) == {n(1): _pad('xu', 1)} and identity.link_since(BACK) == f'{D1} 10:03:00'


def test_backfill_when_the_link_was_switched_back_and_forth(db):
    """换过去又换回来:以最后一次为准。"""
    logs = MessageLogs({D1: [('receive', group_msg(1)), ('receive', moved(1)), ('receive', moved(2)), ('receive', group_msg(1)), ('receive', group_msg(3))]})
    identity.backfill(BACK, [D1], logs.query)
    assert identity.known_users(BACK) == {n(1): u(1), n(3): u(3)}


def test_change_noticed_live_during_a_backfill_wins(db):
    """补录读到一半时实时消息先认出更换:更换之前的日志不再写进来。"""
    logs = MessageLogs({D1: [('receive', group_msg(1)), ('receive', group_msg(2))]})

    def query(*a, **k):
        rows = logs.query(*a, **k)
        identity._new_link(BACK, f'{D1} 11:00:00')
        return rows
    identity.backfill(BACK, [D1], query)
    assert identity.counts(BACK) == (0, 0)


def test_backfill_stops_early_for_bots_without_a_link(db):
    """没有关联的机器人只看最近有消息的一天;最近一天还没消息时接着往前看;判断状态不看别的机器人发的消息。"""
    plain = [('receive', group_msg(p, uni=False, appid=OTHER)) for p in (1, 2)]
    logs = MessageLogs({D1: [], D2: plain + [('receive', group_msg(3, appid=OTHER, bot=True))], D3: plain})
    identity.backfill(OTHER, [D1, D2, D3], logs.query)
    assert identity.bot_state(OTHER) == identity.NONE and [d for d, _top in logs.asked] == [D1, D2]
    main = MessageLogs({D1: [('receive', group_msg(1, appid=MAIN, native=u(1), union_openid=u(1), uni=False))], D2: plain})
    identity.backfill(MAIN, [D1, D2], main.query)
    assert identity.bot_state(MAIN) == identity.SAME and len(main.asked) == 1


def test_backfill_does_not_judge_a_link_as_lost(db):
    """日志里的行多半已经实时数过:关联着的机器人补录时不因为漏带统一 ID 再计一次。"""
    identity.observe(group_msg(1))
    for i in range(9):
        identity.backfill(BACK, [f'2026-11-{10 + i}'], MessageLogs({f'2026-11-{10 + i}': [('receive', group_msg(5, uni=False))]}).query)
    assert identity.bot_state(BACK) == identity.LINKED


def test_backfill_looks_back_a_month_at_most(db):
    days = [f'{i:03}' for i in range(90)]
    logs = MessageLogs({})
    identity.backfill(BACK, days, logs.query)
    assert [d for d, _top in logs.asked] == days[:30]


def test_backfill_survives_an_unreadable_log(db):
    identity.backfill(BACK, [D1, D2], lambda *a, **k: None)
    assert identity.counts(BACK) == (0, 0) and identity.bot_state(BACK) == ''


# ─────────────────────────────────────────────────────────────────────────
# 绑定 OpenID:全部原样
# ─────────────────────────────────────────────────────────────────────────

def test_openid_binding_changes_nothing(bots, monkeypatch):
    monkeypatch.setattr(state, 'bind_id_type', 'openid')
    know(1)
    ev = group_msg(1)
    assert identity.localize(ev) is ev and identity.is_unresolved(ev) is False
    assert helpers.get_sender() is bots[BACK].sender
    assert identity.unwrap(bots[BACK].sender, 'X', True) == (bots[BACK].sender, 'X')
    for fn in (identity.to_internal, identity.to_native):
        assert fn(BACK, n(1)) == n(1) and fn(BACK, 'never-seen', group=True) == 'never-seen'
    assert identity.accept(n(1)) == n(1)
    text = f'<@{u(1)}> <@{n(1)}>'
    assert identity.native_mentions(BACK, text) is text


def test_main_bot_under_union_binding_changes_nothing(bots, monkeypatch):
    """★ 按统一 ID 绑定主机器人:两种 ID 相同,按钮事件里只有 openid 也认得出人。"""
    monkeypatch.setattr(state, 'bind_bot_appid', MAIN)
    identity.observe(group_msg(1, appid=MAIN, native=u(1), union_openid=u(1), uni=False))
    ev = identity.localize(button(77, appid=MAIN))
    assert (ev.user_id, ev.group_id, ev.unresolved) == (n(77), ng(1), False)
    assert helpers.get_sender() is bots[MAIN].sender
    assert userinfo.avatar_url(n(77)) == f'https://q.qlogo.cn/qqapp/{MAIN}/{n(77)}/100'


# ─────────────────────────────────────────────────────────────────────────
# 收:事件
# ─────────────────────────────────────────────────────────────────────────

def test_event_view_shows_internal_ids_and_passes_the_rest(bots):
    ev = group_msg(1, 3, '/战绩')
    identity.observe(ev)
    v = identity.localize(ev)
    assert (v.user_id, v.group_id, v.unresolved) == (u(1), ug(3), False)
    assert (v.native_user_id, v.native_group_id) == (n(1), ng(3))
    assert v.content == '/战绩' and v.is_group is True and v.username == '玩家1' and v.message_id == 'M1'
    assert identity.localize(v) is v
    assert (ev.user_id, ev.group_id) == (n(1), ng(3))   # 原事件不动,主框架与其他插件照旧


def test_event_view_when_framework_swaps_user_ids(bots):
    """★ 机器人开了主框架的 identity.use_union_id_for_group:event.user_id 已是统一 ID、按钮仍是原生 ID,两种都认得出同一个人。"""
    ev = group_msg(1)
    ev.user_id, ev.union_openid = u(1), n(1)
    identity.observe(ev)
    assert identity.localize(ev).user_id == u(1)
    assert identity.localize(button(1)).user_id == u(1)


def test_localize_records_by_itself_without_the_hook(bots, monkeypatch):
    monkeypatch.setattr(identity, '_hooked', False)
    assert identity.localize(group_msg(1)).user_id == u(1)
    monkeypatch.setattr(identity, '_hooked', True)      # 钩子在时不重复记,漏带统一 ID 的条数才数得准
    assert identity.localize(group_msg(2)).unresolved is True


@pytest.mark.parametrize('ev, uid, gid', [(button(5, 1), '', ug(1)), (button(1, 9), u(1), ''), (button(5, 0), '', '')])
def test_unknown_player_or_group_is_unresolved_not_guessed(bots, ev, uid, gid):
    """★ 认不出的 ID 绝不拿原生 ID 顶替。"""
    know(1)
    v = identity.localize(ev)
    assert (v.user_id, v.group_id, v.unresolved) == (uid, gid, True)


def test_channel_sender_uses_the_union_in_the_message(bots):
    d = {'id': 'M', 'content': 'x', 'channel_id': 'C1', 'guild_id': 'G1', 'author': {'id': '123456789', 'union_openid': u(1)}}
    v = identity.localize(_event(BACK, 'DIRECT_MESSAGE_CREATE', d))
    assert v.user_id == u(1) and v.unresolved is False
    assert identity.counts(BACK) == (0, 0)


# ─────────────────────────────────────────────────────────────────────────
# 发:目标与 @
# ─────────────────────────────────────────────────────────────────────────

async def test_outbound_converts_target_and_mentions(bots):
    know(1, 2, groups=(1,))
    sender, raw = helpers.get_sender(), bots[BACK].sender
    await sender.send_to_group(ug(1), f'<@{u(1)}> 加入了游戏', buttons=['b'], msg_id='M')
    raw.send_to_group.assert_awaited_once_with(ng(1), f'<@{n(1)}> 加入了游戏', buttons=['b'], msg_id='M')
    await sender.send_to_user(u(2), '私信')
    raw.send_to_user.assert_awaited_once_with(n(2), '私信')
    await sender.get_group_bot_state(ug(1), return_error=True)
    raw.get_group_bot_state.assert_awaited_once_with(ng(1), return_error=True)
    assert sender._bot_name == raw._bot_name            # 其余属性取自原来的 sender
    assert helpers.get_sender() is sender               # 同一个包装:图片重发据此判断不必重传


async def test_target_may_already_be_the_bots_own_id(bots):
    """换绑前按这个机器人的 OpenID 配置的通知群、直推用户:还没重新加载配置也能直接发。"""
    know(1)
    await helpers.get_sender().send_to_group(ng(1), 'x')
    bots[BACK].sender.send_to_group.assert_awaited_once_with(ng(1), 'x')
    assert identity.to_native(BACK, n(1)) == n(1) and identity.to_native(BACK, ng(1)) == ''      # 群与玩家分开认


async def test_unknown_target_is_not_sent(bots):
    know(1)
    for call in (helpers.get_sender().send_to_user(u(9), 'x'), helpers.get_sender().send_to_group(ug(9), 'x')):
        with pytest.raises(identity.UnknownTarget):
            await call
    bots[BACK].sender.send_to_user.assert_not_called()
    bots[BACK].sender.send_to_group.assert_not_called()


def test_mentions_in_every_spelling(bots):
    know(1)
    bots[BACK].log_service.names([(u(9), '**老王**')])
    f = identity.native_mentions
    assert f(BACK, f'<qqbot-at-user id="{u(1)}" /> 好') == f'<qqbot-at-user id="{n(1)}" /> 好'
    assert f(BACK, f'<@{n(1)}>') == f'<@{n(1)}>'                    # 本来就是原生 ID
    assert f(BACK, f'<@{u(9)}> 在') == '@\\*\\*老王\\*\\* 在'          # 没有记录 → @昵称,按 markdown 转义
    assert f(BACK, f'<@{u(8)}>') == '@uu0000…'                      # 连昵称也没有 → 截短的 ID
    assert f(BACK, f'\\<@{u(1)}\\>') == f'\\<@{u(1)}\\>'                # 昵称里的假 @ 已转义,不动
    assert f(BACK, helpers.AT_EVERYONE) == helpers.AT_EVERYONE
    assert f(BACK, None) is None


async def test_reply_goes_through_the_original_event(bots):
    """★ 回复由原事件按原生 ID 发出,正文里的 @ 换成原生 ID。"""
    know(1)
    raw = bots[BACK].sender
    v = identity.localize(group_msg(1, sender=raw))
    await v.reply(dispatcher._with_at(dispatcher._at(v), '好'), buttons=['b'])
    (ev, text), kwargs = raw.reply.await_args
    assert ev.reply_endpoint == f'/v2/groups/{ng(1)}/messages' and text == f'<@{n(1)}>\n好' and kwargs == {'buttons': ['b']}


def test_sender_of_a_ref_from_another_bot_uses_that_bots_ids(bots):
    """★ 被动引用要用收到它的机器人回复:换绑后手里还剩主机器人的引用时,按主机器人的 ID(就是内部 ID)发。"""
    identity.observe(group_msg(1, appid=MAIN, native=u(1), union_openid=u(1), uni=False))
    assert helpers.get_sender(MAIN) is bots[MAIN].sender
    assert helpers.get_sender('not-loaded').sender is bots[BACK].sender


# ─────────────────────────────────────────────────────────────────────────
# 整条链路:消息 / 按钮 → 引擎 → 发送
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def engine(bots, monkeypatch):
    """记下派进引擎的调用(派发线程改成同步执行)。"""
    sent = []
    monkeypatch.setattr(state, 'started', True)
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_public_message', lambda *a: sent.append(a))
    monkeypatch.setattr(boot.LGTBot_ElainaBot, 'on_private_message', lambda *a: sent.append(a))
    monkeypatch.setattr(dispatcher.threading, 'Thread', lambda target, args, daemon=True: types.SimpleNamespace(start=lambda: target(*args)))
    monkeypatch.setattr(identity, '_hooked', False)
    return sent


async def test_group_message_reaches_engine_with_union_ids(engine, bots):
    ev = group_msg(1, 3, '/加入', sender=bots[BACK].sender)
    await dispatcher.lgtbot_dispatch(ev, None)
    assert engine == [('/加入', u(1), ug(3))]
    ref, = quota._active_ref[f'g:{ug(3)}']
    assert (ref['ref_value'], ref['appid'], ref['uid']) == ('M1', BACK, u(1))
    # 引擎回一条群广播、一条私信:发到原生 ID
    await callbacks._send_text_quota_managed(ug(3), False, f'玩家 <@{u(1)}> 加入了游戏', None)
    await callbacks._send_text_quota_managed(u(1), True, '你的手牌', None)
    raw = bots[BACK].sender
    assert raw.send_to_group.await_args.args == (ng(3), f'玩家 <@{n(1)}> 加入了游戏') and raw.send_to_group.await_args.kwargs['msg_id'] == 'M1'
    assert raw.send_to_user.await_args.args == (n(1), '你的手牌')    # 借用本人群消息的引用


@pytest.mark.parametrize('appid', [MAIN, BACK, OTHER])
async def test_new_player_button_under_openid_binding_goes_straight_to_engine(engine, bots, monkeypatch, appid):
    """★ 按 OpenID 绑定时,从没发过消息的新玩家点按钮照常进引擎、登记按钮的引用,不会被要求先发消息 —— 主机器人、关联了的、没关联的都一样。"""
    monkeypatch.setattr(state, 'bind_id_type', 'openid')
    monkeypatch.setattr(state, 'bind_bot_appid', appid)
    dispatcher._button_last.clear()
    raw = bots[appid].sender
    await dispatcher.lgtbot_interaction_dispatch(button(5, 1, '/加入', appid=appid, sender=raw), None)
    await dispatcher.lgtbot_interaction_dispatch(button(6, 0, '/帮助', appid=appid, sender=raw), None)
    assert engine == [('/加入', n(5), ng(1)), ('/帮助', n(6))]
    raw.reply.assert_not_called()
    assert [r['ref_type'] for r in quota._active_ref[f'g:{ng(1)}']] == ['event_id'] and f'u:{n(6)}' in quota._active_ref


async def test_private_message_and_button_reach_engine_with_union_ids(engine, bots):
    raw = bots[BACK].sender
    await dispatcher.lgtbot_dispatch(dm(1, '赛况', sender=raw), None)
    await dispatcher.lgtbot_dispatch(group_msg(1, 3, '/加入', sender=raw), None)
    engine.clear()
    dispatcher._button_last.clear()
    await dispatcher.lgtbot_interaction_dispatch(button(1, 3, '/退出', sender=raw), None)
    assert engine == [('/退出', u(1), ug(3))]
    assert [r['ref_type'] for r in quota._active_ref[f'g:{ug(3)}']] == ['msg_id', 'event_id']
    assert list(dispatcher._button_last) == [u(1)]


async def test_refresh_button_renews_the_right_pool(engine, bots):
    know(1, groups=(3,))
    await dispatcher.lgtbot_interaction_relay(button(1, 3, quota.RELAY_BUTTON_DATA), None)
    assert [r['ref_type'] for r in quota._active_ref[f'g:{ug(3)}']] == ['event_id']
    assert not any(ng(3) in k for k in quota._active_ref)


@pytest.mark.parametrize('handler, data', [
    (dispatcher.lgtbot_interaction_dispatch, '/加入'), (dispatcher.lgtbot_title, '头衔 我的'), (dispatcher.lgtbot_shop, '商店 购买 1'), (dispatcher.lgtbot_backpack, '背包'),
])
async def test_button_of_unknown_player_asks_for_a_message_first(engine, bots, handler, data):
    """★ 没发过消息的人点按钮:不进引擎、不读写任何按 ID 存的数据,回提示 @ 出点按钮的人、让对方先发一条消息;之后即可正常使用。"""
    raw = bots[BACK].sender
    know(1)
    dispatcher._button_last.clear()
    await handler(button(5, data=data, sender=raw), None)
    assert engine == [] and quota._active_ref == {}
    assert raw.reply.await_args.args[1] == f'<@{n(5)}>\n{dispatcher._UNRESOLVED_BUTTON_NOTICE}' and not raw.reply.await_args.kwargs['buttons']
    assert '<qqbot-cmd-input' in dispatcher._UNRESOLVED_BUTTON_NOTICE
    # 认不出的人同样受按钮冷却限制
    raw.reply.reset_mock()
    await handler(button(5, data=data, sender=raw), None)
    raw.reply.assert_not_called()
    await dispatcher.lgtbot_dispatch(group_msg(5, text='你好', sender=raw), None)
    dispatcher._button_last.clear()
    engine.clear()
    await dispatcher.lgtbot_interaction_dispatch(button(5, data='/加入', sender=raw), None)
    assert engine == [('/加入', u(5), ug(1))]


async def test_unknown_clicker_is_mentioned_by_the_bots_own_id(engine, bots, monkeypatch):
    """@ 用机器人自己的 ID,没有记录也 @ 得到:新旧两种写法、群也认不出时、玩家认得出而群认不出时都一样;私信不 @;不需要身份的指令同样 @ 出点按钮的人。"""
    raw, notice = bots[BACK].sender, dispatcher._UNRESOLVED_BUTTON_NOTICE
    know(1)

    async def click(p, g):
        dispatcher._button_last.clear()
        await dispatcher.lgtbot_interaction_dispatch(button(p, g, sender=raw), None)
        return raw.reply.await_args.args[1]
    assert await click(5, 9) == f'<@{n(5)}>\n{notice}'
    assert await click(1, 9) == f'<@{n(1)}>\n{notice}'
    assert await click(5, 0) == notice
    v = identity.localize(button(5, sender=raw))
    await v.reply(dispatcher._with_at(dispatcher._at(v), '好'))
    assert raw.reply.await_args.args[1] == f'<@{n(5)}>\n好'
    monkeypatch.setattr(helpers, 'NEW_AT_FORMAT', True)
    assert await click(5, 9) == f'<qqbot-at-user id="{n(5)}" />\n{notice}'
    assert engine == []


async def test_message_without_union_is_held_back(engine, bots):
    """关联失效后:认识的人照常;新来的消息认不出,拦下并提示联系管理员;全量群里没叫机器人的只拦不回。"""
    raw = bots[BACK].sender
    know(1)
    await dispatcher.lgtbot_dispatch(group_msg(1, text='/战绩', uni=False, sender=raw), None)
    assert engine == [('/战绩', u(1), ug(1))]
    engine.clear()
    await dispatcher.lgtbot_dispatch(group_msg(6, text='/战绩', uni=False, sender=raw), None)
    assert engine == [] and raw.reply.await_args.args[1] == dispatcher._UNRESOLVED_NOTICE
    assert raw.reply.await_args.kwargs['buttons'] == buttons.build_support_buttons()
    raw.reply.reset_mock()
    await dispatcher.lgtbot_dispatch(group_msg(6, text='吃了吗', uni=False, full=True, at=False, sender=raw), None)
    await dispatcher.lgtbot_title(group_msg(6, text='头衔 列表', uni=False, full=True, at=False, sender=raw), None)
    raw.reply.assert_not_called()
    assert engine == []


async def test_subscription_needs_a_known_group(engine, bots):
    raw = bots[BACK].sender
    for handler in (dispatcher.lgtbot_subscribe_stats, dispatcher.lgtbot_unsubscribe_stats):
        raw.reply.reset_mock()
        await handler(group_msg(6, 9, '订阅统计', uni=False, member_role='owner', sender=raw), None)
        assert raw.reply.await_args.args[1] == dispatcher._UNRESOLVED_NOTICE


async def test_events_of_other_bots_stay_ignored(engine, bots):
    await dispatcher.lgtbot_dispatch(group_msg(1, appid=MAIN, sender=bots[MAIN].sender), None)
    assert engine == [] and quota._active_ref == {}


async def test_image_fallback_uploads_to_native_target_once(engine, bots, monkeypatch):
    """★ 图床不可用走媒体消息:上传路径用原生 ID、交给主框架的是它自己的 sender;换引用重发时不重复上传。"""
    know(1)
    uploads = []

    async def _upload(sender, data, kind, endpoint):
        uploads.append((sender, endpoint))
        return 'FILE'
    import core.message.media as media
    monkeypatch.setattr(media, 'upload_media_bytes', _upload)
    raw = bots[BACK].sender
    raw.send_to_group = AsyncMock(side_effect=[(False, {'err_code': 40034005}, {}), OK])
    quota.refresh_ref(f'g:{ug(1)}', 'msg_id', 'OLD', BACK)
    quota.refresh_ref(f'g:{ug(1)}', 'msg_id', 'NEW', BACK)
    await callbacks._send_image_quota_managed(ug(1), False, b'png', '', 'a.png', pre_url='')
    assert uploads == [(raw, f'/v2/groups/{ng(1)}/files')]
    assert [c.args[0] for c in raw.send_to_group.await_args_list] == [ng(1), ng(1)]
    assert raw.send_to_group.await_args.kwargs['media'] == {'file_info': 'FILE'}


async def test_message_to_unknown_target_is_dropped_quietly(bots, monkeypatch):
    """发给还没有记录的玩家(定时推送、游戏私信等):记日志丢弃,不抛给调用方。"""
    know(1)
    monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', True)
    await callbacks._send_text_quota_managed(u(9), True, 'x', None)
    bots[BACK].sender.send_to_user.assert_not_called()


async def test_hosting_upload_scope_is_native(bots, monkeypatch):
    """qq_file 图床按目标上传:目标换成原生 ID;没有记录的不传目标,由图床模块自己回退。"""
    know(1)
    got = []

    async def upload_qq_file(data, target_id=None, target_type=None):
        got.append((target_id, target_type))
        return 'https://x/y.png'
    hosting = types.SimpleNamespace(upload_qq_file=upload_qq_file)
    for target, is_uid in ((ug(1), False), (u(1), True), (u(9), True)):
        assert await uploader._call_backend(hosting, 'qq_file', b'x', 'a.png', '', target, is_uid) == 'https://x/y.png'
    assert got == [(ng(1), 'group'), (n(1), 'user'), (None, None)]


# ─────────────────────────────────────────────────────────────────────────
# 查:主框架的库
# ─────────────────────────────────────────────────────────────────────────

async def test_group_permission_looks_up_the_native_group(bots, monkeypatch):
    know(1, groups=(1, 2))
    bots[BACK].log_service.con.execute('INSERT INTO groups_users (group_id, allow_proactive_msg, is_full_access) VALUES (?,1,1)', (ng(1),))
    assert helpers.can_push_group(ug(1)) is True and helpers.is_full_group(ug(1)) is True
    assert helpers.can_push_group(ug(2)) is False
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    helpers._probe_marks().clear()
    helpers.refresh_group_push_permission(ug(2))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if bots[BACK].sender.get_group_bot_state.await_count:
            break
    assert bots[BACK].sender.get_group_bot_state.await_args.args == (ng(2),)
    await asyncio.sleep(0.01)
    assert helpers.can_push_group(ug(2)) is True        # 结论按内部 ID 缓存


def _unload_main(bots, tmp_path, users=(), groups=()):
    """主机器人不再加载,只剩磁盘上的 data.db。"""
    del bots[MAIN]
    os.makedirs(tmp_path / MAIN)
    con = sqlite3.connect(tmp_path / MAIN / 'data.db')
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT)')
    con.execute('CREATE TABLE groups_users (group_id TEXT PRIMARY KEY, group_name TEXT)')
    con.executemany('INSERT INTO users VALUES (?,?)', users)
    con.executemany('INSERT INTO groups_users VALUES (?,?)', groups)
    con.commit()
    con.close()


def test_names_fall_back_to_the_main_bot(bots, tmp_path):
    """★ 换绑后还没和备用机器人说过话的玩家与群:昵称、群名、头像取自主机器人的记录(主机器人已从框架移除也行),不在它的目录里留文件。"""
    know(1, 2)
    bots[BACK].log_service.names([(n(1), '小明')])
    bots[BACK].log_service.con.execute('INSERT INTO groups_users (group_id, group_name) VALUES (?,?)', (ng(1), '棋牌群'))
    _unload_main(bots, tmp_path, [(u(1), '小明旧名'), (u(7), '老玩家')], [(ug(1), '旧群名'), (ug(8), '老群')])
    assert userinfo.home_appid() == MAIN
    assert [userinfo.get_name(x) for x in (u(1), u(7), u(99))] == ['小明', '老玩家', '']
    assert userinfo.get_group_names([ug(1), ug(8), ug(99)]) == {ug(1): '棋牌群', ug(8): '老群'}
    assert userinfo.avatar_url(u(1)) == f'https://q.qlogo.cn/qqapp/{BACK}/{n(1)}/100'
    assert userinfo.avatar_url(u(7)) == f'https://q.qlogo.cn/qqapp/{MAIN}/{u(7)}/100'
    assert os.listdir(tmp_path / MAIN) == ['data.db']


def test_main_bot_is_looked_up_again_after_a_new_link(bots, tmp_path):
    """换过关联后主机器人可能是另一个,不沿用之前找到的。"""
    know(1)
    _unload_main(bots, tmp_path, [(u(1), '小明')])
    assert userinfo.home_appid() == MAIN
    identity.observe(moved(1))
    assert userinfo.home_appid() == ''


def test_main_bot_not_allowed_by_the_framework_is_left_alone(bots, tmp_path, monkeypatch):
    """主框架限定了本插件能用的机器人时,不绕过它去读没勾选的主机器人。"""
    know(1)
    _unload_main(bots, tmp_path, [(u(1), '小明')])
    monkeypatch.setattr(helpers, 'allowed_bots', lambda: {BACK})
    assert userinfo.home_appid() == '' and userinfo.get_name(u(1)) == ''
    userinfo._home.clear()
    monkeypatch.setattr(helpers, 'allowed_bots', lambda: {BACK, MAIN})
    assert userinfo.home_appid() == MAIN


def test_main_bot_file_in_use_is_read_through_its_wal(bots, tmp_path):
    """主机器人的库正被写着(旁边有 -wal):刚写进去、还没合并回主文件的昵称也读得到。"""
    know(1)
    _unload_main(bots, tmp_path, [(u(1), '小明')])
    con = sqlite3.connect(tmp_path / MAIN / 'data.db')
    con.execute("INSERT INTO users VALUES (?, '新人')", (u(7),))
    con.commit()
    try:
        assert os.path.isfile(tmp_path / MAIN / 'data.db-wal') and userinfo.get_name(u(7)) == '新人'
    finally:
        con.close()


def test_home_prefers_the_main_bot_over_another_linked_bot(bots, tmp_path):
    """另一个关联了的机器人若由主框架按统一 ID 记库也能对上,仍以两种 ID 相同的主机器人为准。"""
    know(1, 2)
    for a in (MAIN, OTHER):
        os.makedirs(tmp_path / a)
        open(tmp_path / a / 'data.db', 'w').close()
    bots[OTHER].log_service.names([(u(1), 'x'), (u(2), 'y')])
    bots[MAIN].log_service.names([(u(1), 'x')])
    identity.observe(group_msg(1, appid=MAIN, native=u(1), union_openid=u(1), uni=False))
    assert userinfo.home_appid() == MAIN


def test_home_lookup_waits_for_the_first_known_player(bots, tmp_path):
    """还没有任何映射时先不下结论,认识第一个玩家后马上就能找到;确实没有的,隔一阵才再找一遍。"""
    _unload_main(bots, tmp_path, [(u(1), '小明')])
    assert userinfo.home_appid() == ''
    know(1)
    assert userinfo.home_appid() == MAIN
    userinfo._home.clear()
    os.rename(tmp_path / MAIN / 'data.db', tmp_path / MAIN / 'x.db')
    assert userinfo.home_appid() == ''
    os.rename(tmp_path / MAIN / 'x.db', tmp_path / MAIN / 'data.db')
    assert userinfo.home_appid() == ''


def test_search_merges_both_bots_by_internal_id(bots, tmp_path):
    know(1, 2)
    # n(5) 认不出内部 ID,不列;u(2) 是主框架按统一 ID 记的一行
    bots[BACK].log_service.names([(n(1), '小明'), (n(5), '小明五'), (u(2), '小红红')])
    _unload_main(bots, tmp_path, [(u(1), '小明旧'), (u(7), '小'), (u(8), '小明明明')])
    assert [(r['openid'], r['name']) for r in userinfo.search_users('小')] == [(u(7), '小'), (u(1), '小明'), (u(2), '小红红'), (u(8), '小明明明')]
    assert [r['openid'] for r in userinfo.search_users('小', 2)] == [u(7), u(1)]


def test_user_list_merges_rows_kept_under_either_id(bots, monkeypatch):
    """★ 主框架按统一 ID 记过一段时间的机器人:同一个人的两行合成一行,消息数相加;认不出的照原生 ID 列出。"""
    know(1)
    bots[BACK].log_service.names([(n(1), ''), (u(1), '小明'), (n(6), '路人')])
    bots[BACK].log_service.con.executemany('INSERT INTO group_members VALUES (?,?,?)', [(ng(1), n(1), '2026-12-01'), (ng(1), u(1), '2026-12-03')])
    bots[BACK].log_service.con.execute('INSERT INTO groups_users (group_id) VALUES (?)', (ng(1),))
    monkeypatch.setattr(userinfo, '_stats_rows', lambda bot, sql, params=(): [
        {'userid': n(1), 'total_messages': 2, 'private_messages': 1, 'daily_messages': '{}'}, {'userid': u(1), 'total_messages': 5, 'private_messages': 0, 'daily_messages': '{}'}])
    a, b = userinfo.list_users()
    assert (a['openid'], a['name'], a['total_messages'], a['private_messages'], a['last_active_date']) == (u(1), '小明', 7, 1, '2026-12-03')
    assert a['avatar'].split('/')[-2] == n(1)
    assert (b['openid'], b['total_messages'], b['avatar'].split('/')[-2]) == (n(6), None, n(6))


def test_query_by_either_id(bots, tmp_path):
    know(1)
    bots[BACK].log_service.names([(n(1), '小明')])
    _unload_main(bots, tmp_path, [(u(1), '旧'), (u(7), '老玩家')])
    for typed in (n(1), u(1)):
        got = userinfo.get_user(typed)
        assert (got['openid'], got['name']) == (u(1), '小明')
    assert userinfo.get_user(u(7))['name'] == '老玩家'
    assert userinfo.get_user(u(99)) is None


@pytest.mark.parametrize('swapped', [False, True])
def test_new_nickname_is_written_to_the_row_the_framework_uses(bots, monkeypatch, swapped):
    from core.base.config import cfg
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: swapped if key == 'identity.use_union_id_for_group' else default, raising=False)
    know(1)
    userinfo.note_username(u(1), '新名字')
    assert bots[BACK].log_service.queued == [(u(1) if swapped else n(1), '新名字')]
    assert userinfo.get_name(u(1)) == '新名字'


def test_accept_takes_either_id(bots):
    """启动时配置先加载、机器人还没就绪,按配置里的 appid 换。"""
    know(1, groups=(1,))
    bots.clear()
    assert identity.accept(n(1)) == identity.accept(u(1)) == u(1)
    assert identity.accept(ng(1), group=True) == ug(1)
    assert identity.accept('someone-else') == 'someone-else'
