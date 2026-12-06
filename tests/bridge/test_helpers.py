#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""helpers 模块测试 —— markdown 转义 / mention 美化 / bot 绑定解析 / 主动推送资格与权限探测。

框架侧依赖用替身注入,helpers 全部是**函数内延迟 import**,所以替换生效无需重载 helpers:
  · ``core.bot.manager`` 整个模块塞 ``sys.modules`` 桩(同 conftest 处理 boot)
    —— 真模块会连锁 import ``core.message.silk``,后者的 ``X | None`` 注解要
    Python ≥3.10;桩也让 bot 列表完全可控。
  · ``core.base.config.cfg`` 是纯配置对象,直接 monkeypatch 属性。
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
import types

import pytest

from plugins.LGTBot_ElainaBot.mod import helpers, state


# ─────────────────────────────────────────────────────────────────────────
# 框架替身
# ─────────────────────────────────────────────────────────────────────────

class _FakeLogService:
    """``rows`` 直接给 list = 任何查询都返回它;给 dict 时只认 ``'groups_users'`` 这张表,查别的表或没给这个 key 就抛 OperationalError。"""

    def __init__(self, rows=None, raises=False):
        self._rows = [] if rows is None else rows
        self._raises = raises
        self.queries: list = []
        self.params: list = []

    def query_data(self, sql, params=()):
        self.queries.append(sql)
        self.params.append(params)
        if self._raises:
            raise RuntimeError('db boom')
        if not isinstance(self._rows, dict):
            return self._rows
        if 'groups_users' not in sql or 'groups_users' not in self._rows:
            raise sqlite3.OperationalError('no such table')
        return self._rows['groups_users']


class _FakeBot:
    def __init__(self, appid, robot_qq='', rows=None, raises=False):
        self.appid = appid
        self.robot_qq = robot_qq
        self.sender = object()
        self.log_service = _FakeLogService(rows, raises)


def _set_bots(monkeypatch, bots):
    """给 ``core.bot.manager`` 塞桩模块;``bots=None`` = manager 未就绪。

    用 setitem(sys.modules) 而非改真模块属性:真 manager 会连锁 import ``core.message.silk``
    (``X | None`` 注解要 Python ≥3.10)。桩随 monkeypatch 自动还原,不污染其它测试。
    """
    stub = types.ModuleType('core.bot.manager')
    stub._bot_manager_ref = (None if bots is None
                             else types.SimpleNamespace(_bots=bots))
    monkeypatch.setitem(sys.modules, 'core.bot.manager', stub)
    return stub._bot_manager_ref


@pytest.fixture(autouse=True)
def _reset_bind():
    """每个用例还原 bind_bot_appid(模块级可变全局,会串扰)。"""
    old = state.bind_bot_appid
    yield
    state.bind_bot_appid = old


# ─────────────────────────────────────────────────────────────────────────
# markdown 转义
# ─────────────────────────────────────────────────────────────────────────

def test_sanitize_md_name_escapes_all_dangerous_chars():
    """转义集内每个字符都要加反斜杠 —— 昵称带 # / * / [ 会把整条 md 消息排版打乱。"""
    for ch in '#*_`~[]<>|\\':
        assert helpers.sanitize_md_name(f'a{ch}b') == f'a\\{ch}b'


def test_sanitize_md_name_single_pass_no_double_escape():
    """str.translate 单趟替换:输入里的 \\ 自身转成 \\\\,新加的反斜杠不被二次处理。"""
    assert helpers.sanitize_md_name('a\\b') == 'a\\\\b'
    assert helpers.sanitize_md_name('**粗**') == '\\*\\*粗\\*\\*'


def test_sanitize_md_name_leaves_common_chars_alone():
    """( ) ! . - + 在昵称里太常见且不构成语法,不转义。"""
    assert helpers.sanitize_md_name('铁蛋(v2.8)-alpha!') == '铁蛋(v2.8)-alpha!'


def test_sanitize_md_name_empty_passthrough():
    assert helpers.sanitize_md_name('') == ''
    assert helpers.sanitize_md_name(None) is None


def test_strip_md_escapes_reverses_sanitize():
    """媒体兜底 / WebUI 日志走非 md 路径,必须能把源头转义原样还原。"""
    for raw in ['a#b', '**粗**', 'a\\b', '<@uid>', 'x|y~z`c`', '铁蛋[1]']:
        assert helpers.strip_md_escapes(helpers.sanitize_md_name(raw)) == raw


def test_strip_md_escapes_untouched_when_no_backslash():
    """无反斜杠直接短路返回原对象,不做无谓 regex。"""
    s = '普通昵称'
    assert helpers.strip_md_escapes(s) is s
    assert helpers.strip_md_escapes('') == ''


def test_strip_md_escapes_leaves_foreign_backslash_sequences():
    """只还原转义集内的 \\X;\\n / \\d 这类不是我们加的,保持原样。"""
    assert helpers.strip_md_escapes('a\\nb') == 'a\\nb'
    assert helpers.strip_md_escapes('\\d+') == '\\d+'


# ─────────────────────────────────────────────────────────────────────────
# target_key / humanize_mentions
# ─────────────────────────────────────────────────────────────────────────

def test_target_key_prefixes():
    assert helpers.target_key('G1', False) == 'g:G1'
    assert helpers.target_key('U1', True) == 'u:U1'


def test_humanize_mentions_uses_nickname(monkeypatch):
    monkeypatch.setattr(helpers.userinfo, 'get_name',
                        lambda uid: '铁蛋' if uid == 'U1' else '')
    assert helpers.humanize_mentions('<@U1> 出牌了') == '@铁蛋 出牌了'


def test_humanize_mentions_falls_back_to_truncated_openid(monkeypatch):
    """DB 未命中:长 openid 截 6 位 + 省略号,短的原样(避免 @ 后空荡荡)。"""
    monkeypatch.setattr(helpers.userinfo, 'get_name', lambda uid: '')
    assert helpers.humanize_mentions('<@ABCDEFGHIJ>') == '@ABCDEF…'
    assert helpers.humanize_mentions('<@ABC>') == '@ABC'


def test_humanize_mentions_multiple_and_passthrough(monkeypatch):
    monkeypatch.setattr(helpers.userinfo, 'get_name',
                        lambda uid: {'U1': '甲', 'U2': '乙'}.get(uid, ''))
    assert helpers.humanize_mentions('<@U1> 对 <@U2>') == '@甲 对 @乙'
    # 无 mention / 空串:原样返回,不进 regex
    assert helpers.humanize_mentions('没有提及') == '没有提及'
    assert helpers.humanize_mentions('') == ''


def test_humanize_mentions_does_not_md_escape(monkeypatch):
    """输出只用于纯文本语境(媒体 caption / 日志),昵称里的 md 字符不转义。"""
    monkeypatch.setattr(helpers.userinfo, 'get_name', lambda uid: '**铁蛋**')
    assert helpers.humanize_mentions('<@U1>') == '@**铁蛋**'


# ─────────────────────────────────────────────────────────────────────────
# 出站 @ 改写:群聊跟 new_at_format 开关,私信换成玩家昵称
# ─────────────────────────────────────────────────────────────────────────

def test_group_mentions_follow_the_new_at_format_switch(monkeypatch):
    """★ 开关默认关:群聊保留 <@openid>(主框架还没适配新版 @ 接口);开了才换成官方标签。"""
    assert helpers.NEW_AT_FORMAT is False
    assert helpers.outbound_text('<@U1> 出牌了', True) == '<@U1> 出牌了'
    assert helpers.at_user('U1') == '<@U1>'
    monkeypatch.setattr(helpers, 'NEW_AT_FORMAT', True)
    assert helpers.outbound_text('<@U1> 对 <@U2>', True) == \
        '<qqbot-at-user id="U1" /> 对 <qqbot-at-user id="U2" />'
    assert helpers.at_user('U1') == '<qqbot-at-user id="U1" />'


@pytest.mark.parametrize('new_at', [False, True])
def test_dm_mentions_become_engine_style_player_names(monkeypatch, new_at):
    """★ 私信不支持 @:不管开关,提及都换成引擎同款 <昵称(前4…后4)>;openid 不超过 8 位时不截。"""
    monkeypatch.setattr(helpers, 'NEW_AT_FORMAT', new_at)
    monkeypatch.setattr(helpers.userinfo, 'get_name',
                        lambda uid: {'ABCDEFGH1234': '铁蛋', 'U1': '甲'}.get(uid, ''))
    assert helpers.outbound_text('<@ABCDEFGH1234> 轮到你了', False) == '<铁蛋(ABCD…1234)> 轮到你了'
    assert helpers.outbound_text('<@U1> 对 <@ABCDEFGH1234>', False) == '<甲(U1)> 对 <铁蛋(ABCD…1234)>'


def test_dm_mention_name_falls_back_to_openid_and_is_md_escaped(monkeypatch):
    """查不到昵称用 openid 顶上(同 cb_get_user_name);昵称按 markdown 语境转义,昵称里现成的 <qqbot-…> 标签拆掉。"""
    monkeypatch.setattr(helpers.userinfo, 'get_name',
                        lambda uid: {'U1': '**铁蛋**', 'U2': '<qqbot-at-everyone />'}.get(uid, ''))
    assert helpers.dm_mentions('<@ABCDEFGH1234>') == '<ABCDEFGH1234(ABCD…1234)>'
    assert helpers.dm_mentions('<@ABCDEFGH>') == '<ABCDEFGH(ABCDEFGH)>'        # 恰好 8 位不截
    assert helpers.dm_mentions('<@U1>') == '<\\*\\*铁蛋\\*\\*(U1)>'
    assert '<qqbot' not in helpers.dm_mentions('<@U2>')
    assert helpers.outbound_text('<qqbot-at-everyone /> <@U1>', False) == '＜qqbot-at-everyone /> <\\*\\*铁蛋\\*\\*(U1)>'
    assert helpers.dm_mentions('没有提及') == '没有提及'


# ─────────────────────────────────────────────────────────────────────────
# bot 绑定解析
# ─────────────────────────────────────────────────────────────────────────

def test_get_bound_appid_prefers_configured_when_loaded(monkeypatch):
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    state.bind_bot_appid = 'B'
    assert helpers.get_bound_appid() == 'B'


def test_get_bound_appid_falls_back_to_first_when_config_offline(monkeypatch):
    """配置的 bot 没加载 → 回退框架第一个(不是返回空,否则整插件失声)。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    state.bind_bot_appid = 'NOT_LOADED'
    assert helpers.get_bound_appid() == 'A'
    state.bind_bot_appid = ''          # 未配置同样回退第一个
    assert helpers.get_bound_appid() == 'A'


def test_get_bound_appid_empty_without_bots(monkeypatch):
    _set_bots(monkeypatch, {})
    assert helpers.get_bound_appid() == ''
    _set_bots(monkeypatch, None)       # manager 未就绪(插件早于框架加载)
    assert helpers.get_bound_appid() == ''


def test_get_bound_bot_and_sender(monkeypatch):
    a, b = _FakeBot('A'), _FakeBot('B')
    _set_bots(monkeypatch, {'A': a, 'B': b})
    state.bind_bot_appid = 'B'
    assert helpers.get_bound_bot() is b
    assert helpers.get_sender() is b.sender
    # 显式 appid 且已加载 → 用它;未加载 → 回退绑定 bot
    assert helpers.get_sender('A') is a.sender
    assert helpers.get_sender('ZZZ') is b.sender


def test_get_bound_bot_and_sender_none_without_bots(monkeypatch):
    _set_bots(monkeypatch, {})
    assert helpers.get_bound_bot() is None
    assert helpers.get_sender() is None


def test_get_bot_uin_resolution(monkeypatch):
    a = _FakeBot('A', robot_qq='10001')
    b = _FakeBot('B', robot_qq='20002')
    _set_bots(monkeypatch, {'A': a, 'B': b})
    state.bind_bot_appid = 'B'
    assert helpers.get_bot_uin() == '20002'        # 回退绑定 bot
    assert helpers.get_bot_uin('A') == '10001'     # 显式 appid
    assert helpers.get_bot_uin('ZZZ') == '20002'   # 未加载 → 绑定 bot
    _set_bots(monkeypatch, {})
    assert helpers.get_bot_uin() == ''             # 无 bot → 空串(调用方降级)


def test_get_bot_uin_empty_when_field_unset(monkeypatch):
    """robot_qq 未配置时返回 ''(而非 None)—— 「邀我进群」链接可留空拼接。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A', robot_qq='')})
    assert helpers.get_bot_uin() == ''


def test_is_foreign_event_filters_other_bots(monkeypatch):
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    state.bind_bot_appid = 'B'
    assert helpers.is_foreign_event(types.SimpleNamespace(appid='A')) is True
    assert helpers.is_foreign_event(types.SimpleNamespace(appid='B')) is False


def test_is_foreign_event_never_blocks_when_unresolvable(monkeypatch):
    """解析不出绑定 bot 时一律放行 —— 宁可多处理也不要整插件静默失声。"""
    _set_bots(monkeypatch, {})
    assert helpers.is_foreign_event(types.SimpleNamespace(appid='A')) is False
    # appid 为 None(框架某些事件不带)且有绑定 → 视为外来
    _set_bots(monkeypatch, {'B': _FakeBot('B')})
    assert helpers.is_foreign_event(types.SimpleNamespace(appid=None)) is True


# ─────────────────────────────────────────────────────────────────────────
# 框架 bot 枚举(面板下拉)
# ─────────────────────────────────────────────────────────────────────────

def _set_bot_configs(monkeypatch, configs, raises=False):
    from core.base import config as _core_cfg

    def _get():
        if raises:
            raise RuntimeError('cfg boom')
        return configs
    monkeypatch.setattr(_core_cfg.cfg, 'get_bot_configs', _get, raising=False)


def test_list_framework_bots_counts_two_distinct_permissions(monkeypatch):
    """每项 {appid, qq, full_volume, proactive}。★ 两个数来自 groups_users 的
    **不同权限位**:全量消息(收得到群内全部消息)与主动推送(发得出主动消息)
    由 QQ 后台分别开通,数量通常不等,不能合并成一个数。
    未加载的 bot 也在列表里,只是两项都为 None。"""
    _set_bot_configs(monkeypatch, [
        {'appid': 'A', 'robot_qq': '10001'},
        {'appid': 'B', 'robot_qq': '20002'},
        {'appid': '  ', 'robot_qq': 'x'},        # 空 appid → 丢弃
    ])
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'full_n': 7, 'push_n': 3}]})})
    out = helpers.list_framework_bots()
    assert [b['appid'] for b in out] == ['A', 'B']
    assert out[0] == {'appid': 'A', 'qq': '10001',
                      'full_volume': 7, 'proactive': 3}
    assert out[1]['full_volume'] is None and out[1]['proactive'] is None


def test_group_perm_count_excludes_left_groups(monkeypatch):
    """★ 计数 SQL 必须排除已退群:框架 _handle_group_del 只置 in_group=0,
    is_full_access / allow_proactive_msg 原样残留,不排除会把早退掉的群算进去。"""
    bot = _FakeBot('A', rows={'groups_users': []})
    _set_bots(monkeypatch, {'A': bot})
    helpers._count_group_perms('A')
    sql = bot.log_service.queries[0]
    assert 'in_group' in sql
    assert 'is_full_access' in sql and 'allow_proactive_msg' in sql


def test_list_framework_bots_survives_query_failure(monkeypatch):
    """单个 bot 查询抛错 → 该项 None,不影响其它项,更不能整个列表塌成 []。"""
    _set_bot_configs(monkeypatch, [{'appid': 'A', 'robot_qq': ''}])
    _set_bots(monkeypatch, {'A': _FakeBot('A', raises=True)})
    assert helpers.list_framework_bots() == [
        {'appid': 'A', 'qq': '', 'full_volume': None, 'proactive': None}]
    # 空结果集 → 0(而非 None):表存在但没有任何有权限的群
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': []})})
    assert helpers.list_framework_bots()[0]['full_volume'] == 0
    # SUM 在空表上返回 NULL → 归 0(是「一个都没有」,不是「不知道」;
    # 只有旧表里**根本没有那一列**才算未知,见 legacy 用例)
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'full_n': None, 'push_n': None}]})})
    got = helpers.list_framework_bots()[0]
    assert got['full_volume'] == 0 and got['proactive'] == 0


def test_list_framework_bots_empty_on_config_failure(monkeypatch):
    _set_bot_configs(monkeypatch, None, raises=True)
    assert helpers.list_framework_bots() == []
    _set_bot_configs(monkeypatch, None)          # get_bot_configs 返回 None
    assert helpers.list_framework_bots() == []


# ─────────────────────────────────────────────────────────────────────────
# 全量群集合
# ─────────────────────────────────────────────────────────────────────────

def test_can_push_group_queries_by_group_and_caches(monkeypatch):
    """★ 主动推送资格**按群点查 + TTL 缓存**,不全表扫描预载:框架 query_data 是同步的,扫描耗时随总群数涨,期间事件循环整个卡住。"""
    bot = _FakeBot('A', rows={'groups_users': [{'allow_proactive_msg': 1}]})
    _set_bots(monkeypatch, {'A': bot})
    assert helpers.can_push_group('GP') is True
    assert len(bot.log_service.queries) == 1
    sql = bot.log_service.queries[0]
    assert 'group_id = ?' in sql and 'allow_proactive_msg' in sql   # 走主键点查
    # 再问同一个群 → 命中缓存,不再打 DB
    assert helpers.can_push_group('GP') is True
    assert len(bot.log_service.queries) == 1


def test_can_push_group_false_paths(monkeypatch):
    """权限位为 0 / 查不到该群 / 空 gid,一律 False —— 宁可多挂刷新按钮,
    也不要往没权限的群硬推(QQ 必拒且烧配额)。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'allow_proactive_msg': 0}]})})
    assert helpers.can_push_group('G0') is False
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': []})})
    assert helpers.can_push_group('GX') is False       # DB 里没有该群
    assert helpers.can_push_group('') is False


def test_can_push_group_unknown_state_uses_short_ttl(monkeypatch):
    """★ bot 未就绪时**不能**把「未知」当「无权限」钉死 —— 冷启动(框架先 load
    插件、后启 BotRegistry)必然撞上这一刻,长 TTL 会让整个进程都推不出消息。
    短 TTL 到期后重查即自愈。"""
    monkeypatch.setattr(helpers, '_PUSH_MISS_TTL', 0.05)
    _set_bots(monkeypatch, {})                       # bot 尚未就绪
    assert helpers.can_push_group('GP') is False
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'allow_proactive_msg': 1}]})})
    assert helpers.can_push_group('GP') is False     # 短 TTL 未到,仍用缓存
    time.sleep(0.06)
    assert helpers.can_push_group('GP') is True      # 过期重查 → 自愈


def test_can_push_group_unknown_group_uses_short_ttl(monkeypatch):
    """★ DB 里查不到该群同样用短 TTL:``allow_proactive_msg`` 只在 bot 入群 /
    面板刷新群资料时才落库,权限刚授予的群此刻还没有行 —— 长 TTL 会让它白等
    一个刷新周期。"""
    monkeypatch.setattr(helpers, '_PUSH_MISS_TTL', 0.05)
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': []})})
    assert helpers.can_push_group('GNEW') is False
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'allow_proactive_msg': 1}]})})
    assert helpers.can_push_group('GNEW') is False    # 短 TTL 内仍走缓存
    time.sleep(0.06)
    assert helpers.can_push_group('GNEW') is True     # 过期重查即生效


# ─────────────────────────────────────────────────────────────────────────
# 权限时效:主动拉 bot_state
# ─────────────────────────────────────────────────────────────────────────

class _ProbeSender:
    def __init__(self):
        self.calls: list = []

    async def get_group_bot_state(self, gid, return_error=False):
        self.calls.append(gid)
        return (None, None)


def _bot_with_sender(sender, rows):
    b = _FakeBot('A', rows=rows)
    b.sender = sender
    return b


async def test_negative_result_triggers_bot_state_probe(monkeypatch):
    """★ 授权后不必干等:DB 说「无权限」时主动拉一次 bot_state ——
    框架只在入群 / 面板手动刷新时才写 allow_proactive_msg,群主在 QQ 后台授权
    **不产生任何事件**,DB 里那个 0 会一直躺着。拉完打掉缓存,下次判定读到新值。"""
    sender = _ProbeSender()
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 0}]})})
    assert helpers.can_push_group('GP') is False
    await asyncio.sleep(0)                       # 让 fire-and-forget 的探测跑完
    await asyncio.sleep(0)
    assert sender.calls == ['GP']
    assert 'GP' not in helpers._push_cache()     # 探测完成后缓存已失效


async def test_negative_result_cached_only_briefly(monkeypatch):
    """★ 否定结论只缓存短 TTL:DB 里的 0 常常只是「授权了但没人刷新过」,用长 TTL 会让刚授权的群白等 5 分钟。肯定结论才用长 TTL。"""
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        _ProbeSender(), {'groups_users': [{'allow_proactive_msg': 0}]})})
    helpers.can_push_group('GNO')
    exp_no = helpers._push_cache().get('GNO', (None, 0))[1] - time.time()
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        _ProbeSender(), {'groups_users': [{'allow_proactive_msg': 1}]})})
    helpers.can_push_group('GYES')
    exp_yes = helpers._push_cache().get('GYES', (None, 0))[1] - time.time()
    assert exp_no <= helpers._PUSH_MISS_TTL + 1
    assert exp_yes > helpers._PUSH_MISS_TTL + 1        # 肯定结论明显更久


async def test_positive_result_does_not_probe(monkeypatch):
    """已确认有权限的群不再打接口(群资料接口有频控,省着用)。"""
    sender = _ProbeSender()
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 1}]})})
    assert helpers.can_push_group('GP') is True
    await asyncio.sleep(0)
    assert sender.calls == []


async def test_probe_is_throttled_per_group(monkeypatch):
    """节流:同一个群 60s 内只拉一次,别把接口打爆。"""
    sender = _ProbeSender()
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(sender, {'groups_users': []})})
    for _ in range(5):
        helpers.refresh_group_push_permission('GP')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == ['GP']
    # 节流窗口过后可再拉
    monkeypatch.setattr(helpers, '_PUSH_PROBE_INTERVAL', 0.0)
    helpers.refresh_group_push_permission('GP')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == ['GP', 'GP']


async def test_group_message_event_probes_push_permission(monkeypatch):
    """★ GROUP_MESSAGE_CREATE 是权限变动最快的信号:顺带探一次推送权限。已确知可推送的群跳过探测。"""
    sender = _ProbeSender()
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(sender, {'groups_users': []})})
    helpers.note_group_message('GNEW')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == ['GNEW']

    helpers._push_cache()['GOK'] = (True, time.time() + 999)
    helpers.note_group_message('GOK')
    await asyncio.sleep(0)
    assert sender.calls == ['GNEW']              # 已确知可推送 → 不探

    helpers.note_group_message('')               # 空 gid 不炸也不探
    assert sender.calls == ['GNEW']


def test_probe_noop_without_loop_or_bot(monkeypatch):
    """无事件循环 / 无 bot 时静默跳过(C++ 线程也会走到这里,绝不能抛)。"""
    monkeypatch.setattr(state, 'event_loop', None)
    _set_bots(monkeypatch, {'A': _bot_with_sender(_ProbeSender(), {'groups_users': []})})
    helpers.refresh_group_push_permission('GP')   # 不抛即通过
    _set_bots(monkeypatch, {})
    helpers.refresh_group_push_permission('GP2')


def test_invalidate_push_cache_on_rebind(monkeypatch):
    """权限是 per-bot 的,换绑后旧结论必须全部作废。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'allow_proactive_msg': 1}]})})
    assert helpers.can_push_group('GP') is True
    _set_bots(monkeypatch, {'B': _FakeBot('B', rows={
        'groups_users': [{'allow_proactive_msg': 0}]})})
    assert helpers.can_push_group('GP') is True      # 仍是旧 bot 的缓存
    helpers.invalidate_push_cache()
    assert helpers.can_push_group('GP') is False


def test_push_cache_prunes_expired_entries(monkeypatch):
    """缓存条目数由活跃群数决定;逼近上限时先清过期项,不会无限涨。"""
    monkeypatch.setattr(helpers, '_PUSH_CACHE_MAX', 4)
    monkeypatch.setattr(helpers, '_PUSH_TTL', 0.05)
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={
        'groups_users': [{'allow_proactive_msg': 1}]})})
    for i in range(4):
        helpers.can_push_group(f'G{i}')
    assert len(helpers._push_cache()) == 4
    time.sleep(0.06)                                  # 全部过期
    helpers.can_push_group('GNEW')
    assert len(helpers._push_cache()) == 1            # 过期项被清掉,只剩新的


def test_is_full_group_reads_db_and_caches(monkeypatch):
    """全量权限按 is_full_access 判:有 → 长 TTL;没有 / 查不到 / bot 未就绪 → False 且只缓存短 TTL。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': [{'is_full_access': 1}]})})
    assert helpers.is_full_group('GF') is True
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': [{'is_full_access': 0}]})})
    assert helpers.is_full_group('GN') is False
    assert helpers.is_full_group('GF') is True            # 仍走缓存
    assert helpers._full_cache()['GF'][1] - time.time() > helpers._PUSH_MISS_TTL + 1
    assert helpers._full_cache()['GN'][1] - time.time() <= helpers._PUSH_MISS_TTL + 1
    _set_bots(monkeypatch, None)
    assert helpers.is_full_group('GX') is False
    assert helpers.is_full_group('') is False


def test_group_message_marks_full_group_without_db(monkeypatch):
    """★ 收到 GROUP_MESSAGE_CREATE 即记为全量群,不等 DB;换绑清缓存时一并作废。"""
    monkeypatch.setattr(state, 'event_loop', None)
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': []})})
    assert helpers.is_full_group('GMSG') is False
    helpers.note_group_message('GMSG')
    assert helpers.is_full_group('GMSG') is True
    helpers.invalidate_push_cache()
    assert helpers.is_full_group('GMSG') is False


def test_mentioned_ids_extracts_in_order_without_duplicates():
    """结算广播里电脑玩家渲染成纯文本,不带 <@…>,所以抽出来的天然只有真人。"""
    text = ('游戏结束，公布分数：\n[0号：<@U1>] 3\n[1号：<@U2>] -3\n'
            '[2号：机器人0号] 0\n[3号：<@U1>] 1')
    assert helpers.mentioned_ids(text) == ['U1', 'U2']
    assert helpers.mentioned_ids('没有提及') == []
    assert helpers.mentioned_ids('') == []


class _AnsweringProbeSender:
    """按预设答案回 bot_state 的桩(区别于 _ProbeSender 的空回答)。"""

    def __init__(self, allow_proactive, full_access=False):
        self.calls: list = []
        self._data = {'allow_proactive_msg': 1 if allow_proactive else 0,
                      'recv_msg_setting': 'all' if full_access else 'at'}

    async def get_group_bot_state(self, gid, return_error=False):
        self.calls.append(gid)
        return (self._data, None)


async def test_probe_result_lands_in_cache_without_a_db_round_trip(monkeypatch):
    """★ 探测拿到的就是 QQ 的原话,直接落缓存。"""
    sender = _AnsweringProbeSender(allow_proactive=True)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    # DB 仍是旧值 0 —— 缓存必须靠探测结果翻正,而不是靠重读 DB
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 0}]})})

    assert helpers.can_push_group('GNEW') is False      # 首次:读到旧值
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == ['GNEW']
    ok, exp = helpers._push_cache()['GNEW']
    assert ok is True                                   # 探测已把结论翻正
    assert exp - time.time() > helpers._PUSH_MISS_TTL + 1   # 肯定结论走长 TTL
    assert helpers.can_push_group('GNEW') is True       # 不重启即生效


async def test_probe_negative_answer_keeps_the_short_ttl(monkeypatch):
    """探测也说没权限 → 仍按短 TTL 缓存,不把「否」钉死 5 分钟。"""
    sender = _AnsweringProbeSender(allow_proactive=False)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 0}]})})

    helpers.can_push_group('GSTILL')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    ok, exp = helpers._push_cache()['GSTILL']
    assert ok is False
    assert exp - time.time() <= helpers._PUSH_MISS_TTL + 1


async def test_probe_skips_groups_already_known_pushable(monkeypatch):
    """★ 闸门在 refresh_group_push_permission 内,每个调用点都受益。"""
    sender = _AnsweringProbeSender(allow_proactive=True)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 1}]})})

    assert helpers.can_push_group('GOK') is True        # 缓存成 True
    helpers.refresh_group_push_permission('GOK')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == []


async def test_discovering_a_group_is_not_announced(monkeypatch, caplog):
    """★ 首次见到某个群只是「发现」,不是「变化」,不该播报。"""
    import logging
    sender = _AnsweringProbeSender(allow_proactive=True)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 1}]})})
    helpers._push_cache().pop('GFRESH', None)

    with caplog.at_level(logging.INFO):
        await helpers._do_probe(sender, 'GFRESH')
    assert helpers._push_cache()['GFRESH'][0] is True
    assert '已开通主动消息权限' not in caplog.text


async def test_real_grant_is_announced_once(monkeypatch, caplog):
    """★ 确知没权限 → 现在有了,这才是值得播报的那一次;再探不重复播报。"""
    import logging
    sender = _AnsweringProbeSender(allow_proactive=True)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 0}]})})
    helpers._push_cache()['GGRANT'] = (False, time.time() + 30)

    with caplog.at_level(logging.INFO):
        await helpers._do_probe(sender, 'GGRANT')
        assert caplog.text.count('已开通主动消息权限') == 1
        await helpers._do_probe(sender, 'GGRANT')          # 再探一次
        assert caplog.text.count('已开通主动消息权限') == 1  # 不重复


async def test_confirmed_group_is_rechecked_rarely(monkeypatch):
    """★ note_group_message 挂在每条群消息上。"""
    sender = _AnsweringProbeSender(allow_proactive=True)
    monkeypatch.setattr(state, 'event_loop', asyncio.get_running_loop())
    _set_bots(monkeypatch, {'A': _bot_with_sender(
        sender, {'groups_users': [{'allow_proactive_msg': 1}]})})

    now = time.time()
    helpers._push_cache()['GOLD'] = (True, now - 1)        # 结论已过期
    helpers._probe_marks()['GOLD'] = now - 120             # 120s 前探过一次

    helpers.refresh_group_push_permission('GOLD')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == []          # 距上次不足 30 分钟,不复核

    helpers._probe_marks()['GOLD'] = now - helpers._PUSH_PROBE_OK_INTERVAL - 1
    helpers.refresh_group_push_permission('GOLD')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sender.calls == ['GOLD']    # 过了复核窗口才放行一次


# ─────────────────────────────────────────────────────────────────────────
# 「每行一项」配置的行尾注释
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('line, want', [
    ('  A1B2  ', ('A1B2', '')),
    ('A1B2 #铁蛋', ('A1B2', '铁蛋')),
    ('A1B2\t  # 铁蛋 的群  ', ('A1B2', ' 铁蛋 的群')),
    ('C#  #语言 #2', ('C#', '语言 #2')),
    ('#开头', ('#开头', '')),
    ('A1B2 #  ', ('A1B2', '')),
    ('', ('', '')),
])
def test_split_note_starts_at_the_first_hash_after_whitespace(line, want):
    """★ 第一个前面有空白的 # 起是注释:值去掉首尾空白,注释保留 # 后的原样内容、只去行尾空白;行首与紧贴前文的 # 算值;join_note 拼回去再拆结果不变。"""
    assert helpers.split_note(line) == want
    assert helpers.split_note(helpers.join_note(*want)) == want
