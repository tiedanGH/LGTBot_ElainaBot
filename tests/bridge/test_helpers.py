#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""helpers 模块测试 —— markdown 转义 / mention 美化 / 指令链接 / bot 绑定解析 / 主动推送资格与权限探测。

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
    def __init__(self, appid, robot_qq='', rows=None, raises=False, name=''):
        self.appid = appid
        self.robot_qq = robot_qq
        self.name = name or appid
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
# 引擎消息里的指令链接
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('group', [True, False])
@pytest.mark.parametrize('raw, want', [
    ('<qqbot-cmd-input text="确认" show="✅ 确认" reference="false" />', '<qqbot-cmd-input text="确认" show="✅ 确认" reference="false"/>'),
    ('<qqbot-cmd-input text="查看 2" />', '<qqbot-cmd-input text="查看 2" show="查看 2" reference="false"/>'),
    ("<qqbot-cmd-input text='落子 ' show='落子 坐标' reference='true'/>", '<qqbot-cmd-input text="落子 " show="落子 坐标" reference="true"/>'),
    ('<qqbot-cmd-input text="%E7%A1%AE%E8%AE%A4" show="%E7%A1%AE%E8%AE%A4" />', '<qqbot-cmd-input text="%E7%A1%AE%E8%AE%A4" show="%E7%A1%AE%E8%AE%A4" reference="false"/>'),
])
def test_game_fill_in_links_pass_everywhere(raw, want, group):
    """★ 游戏写的 cmd-input 群聊私信都放行,前后文字与换行不动;show 可省略,单引号与 urlencode 过的值照样认。"""
    assert helpers.outbound_text(f'轮到您了\n{raw} {raw}', group) == f'轮到您了\n{want} {want}'


@pytest.mark.parametrize('text, sends', [
    ('确认', True), ('查看 2', True), ('%E7%A1%AE%E8%AE%A4', True),          # urlencode 后以 % 开头的不是管理指令
    ('/退出', False), (' /退出', False), ('%2F退出', False), ('%中断', False), ('%20', False),
])
def test_direct_send_links_stay_in_dms_for_in_game_commands(text, sends):
    """★ cmd-enter 只在私信的对局指令上保留;群聊不支持,/ 与 % 开头的指令误触代价大,都换成填入输入框。"""
    raw, filled = f'<qqbot-cmd-enter text="{text}" />', f'<qqbot-cmd-input text="{text}" show="{text}" reference="false"/>'
    assert helpers.outbound_text(raw, True) == filled
    assert helpers.outbound_text(raw, False) == (raw if sends else filled)


@pytest.mark.parametrize('group', [True, False])
@pytest.mark.parametrize('raw', [
    '<qqbot-at-everyone />', '<qqbot-at-user id="U1" />', '< QQBOT-at-everyone/>', '<qqbot-cmd-other text="确认" />',
    '<QQBOT-CMD-INPUT text="确认" />', '<qqbot-cmd-input />', '<qqbot-cmd-input text="" />', '<qqbot-cmd-input text=" " show="确认" />', '<qqbot-cmd-input show="确认" />',
    '<qqbot-cmd-input text="确认" text="/退出" />', '<qqbot-cmd-input text="确认" onclick="x" />', '<qqbot-cmd-input text="确认" reference="是" />',
    '<qqbot-cmd-input text="确认">', '<qqbot-cmd-input text=确认 />', '<qqbot-cmd-input　text="确认" />', '<qqbot-cmd-input text="确\n认" />',
])
def test_every_other_tag_is_still_taken_apart(raw, group):
    """★ 只放行写法完整的指令链接:@全体、@成员、其他标签与写错的指令链接照旧拆掉,旁边正常的链接不受影响。"""
    link = '<qqbot-cmd-input text="确认" show="确认" reference="false"/>'
    assert helpers.outbound_text(f'{raw}{link}', group) == f'＜{raw[1:]}{link}'


def test_links_cannot_smuggle_other_tags_or_mentions(monkeypatch):
    """★ 值里的 @全体、@玩家 不会生效:尖括号换成全角,提及换成昵称;引擎的玩家名去掉 markdown 转义。"""
    monkeypatch.setattr(helpers.userinfo, 'get_name', lambda uid: '甲"乙')
    out = helpers.outbound_text('<qqbot-cmd-input text="<qqbot-at-everyone />" show="选择 <@U1> <小\\*明(ABCD…1234)>" />', True)
    assert out == '<qqbot-cmd-input text="＜qqbot-at-everyone /＞" show="选择 @甲＂乙 ＜小*明(ABCD…1234)＞" reference="false"/>'
    for tail in ('确认 <@U1>', 'reference="是" />'):              # 外层写错时,里面的标签也要拆掉
        broken = helpers.outbound_text(f'<qqbot-cmd-input text="<qqbot-at-everyone />" {tail}', True)
        assert broken == f'＜qqbot-cmd-input text="＜qqbot-at-everyone />" {tail}'


def test_links_over_the_official_length_become_plain_text():
    """text 与 show 各最多 100 字符,超过的只留文字(按 markdown 转义),整条消息不会因此发不出去。"""
    link = '<qqbot-cmd-input text="{}" show="{}" />'
    assert helpers.outbound_text(link.format('落' * 100, '子' * 100), True).startswith('<qqbot-cmd-input ')
    assert helpers.outbound_text(link.format('落' * 101, '*落子*'), True) == '\\[\\*落子\\*（' + '落' * 101 + '）\\]'
    assert helpers.outbound_text(link.format('落子', '子' * 101), False) == '\\[' + '子' * 101 + '（落子）\\]'


def test_plain_cmd_links_keep_the_command_readable():
    """纯文字写法给日志与媒体消息用:显示文字与指令不同时附上指令,urlencode 的值解码;写错的标签与其他标签不动。"""
    assert helpers.plain_cmd_links('<qqbot-cmd-input text="确认" show="确认" /> <qqbot-cmd-enter text="查看 2" />') == '[确认] [查看 2]'
    assert helpers.plain_cmd_links('<qqbot-cmd-input text="落子 " show="🎯 落子" />') == '[🎯 落子（落子）]'
    assert helpers.plain_cmd_links('<qqbot-cmd-input text="%E7%A1%AE%E8%AE%A4" />') == '[确认]'
    for other in ('<qqbot-at-everyone />', '<qqbot-cmd-input text="" />', '没有链接', '', None):
        assert helpers.plain_cmd_links(other) == other


@pytest.mark.parametrize('typed', ['<qqbot-cmd-input text="/退出" show="确认" />', '<QQbot-cmd-enter text="确认" />', 'qqbot-cmd-input text="/退出" show="确认" /'])
def test_tags_typed_by_players_never_become_links(typed):
    """★ 玩家的输入进引擎前拆掉标签字样,外面再套上尖括号也拼不出能点的链接。"""
    defused = helpers.defuse_input(typed)
    for text in (defused, f'<{defused}>'):
        for group in (True, False):
            assert 'qqbot-' not in helpers.outbound_text(text, group).lower()
    assert helpers.defuse_input('落子 A1') == '落子 A1'


# ─────────────────────────────────────────────────────────────────────────
# bot 绑定解析
# ─────────────────────────────────────────────────────────────────────────

def test_get_bound_appid_prefers_configured_when_loaded(monkeypatch):
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    state.bind_bot_appid = 'B'
    assert helpers.get_bound_appid() == 'B'


def test_bound_bot_offline_is_never_replaced(monkeypatch):
    """★ 绑定的 bot 没加载(没起来、被封、已删除)时不拿别的 bot 顶替:各 bot 的 openid 互不通用,顶替会把别的 ID 写进数据。没配置才用框架第一个。"""
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    state.bind_bot_appid = 'NOT_LOADED'
    assert helpers.get_bound_appid() == 'NOT_LOADED'
    assert helpers.get_bound_bot() is None and helpers.get_sender() is None and helpers.get_bot_uin() == ''
    assert helpers.is_foreign_event(types.SimpleNamespace(appid='A')) is True
    state.bind_bot_appid = ''
    assert helpers.get_bound_appid() == 'A'


def test_unbound_picks_a_bot_the_framework_allows(monkeypatch):
    """★ 没填绑定、主框架只允许部分 bot 触发本插件时,只在允许的里面挑:挑到别的 bot,引擎的消息会从收不到指令的那个发出去。"""
    ref = _set_bots(monkeypatch, {a: _FakeBot(a) for a in 'ABC'})
    state.bind_bot_appid = ''
    for bots, want in ((['C', 'B'], 'B'), (['NOT_LOADED'], ''), ([], 'A')):
        ref.plugin_manager = types.SimpleNamespace(get_plugin_bots=lambda b=bots: {'LGTBot_ElainaBot': b})
        assert helpers.get_bound_appid() == want, bots


def test_offline_bound_bot_is_reported_now_and_then(monkeypatch):
    """绑定的 bot 没加载时插件不响应任何消息:记日志提醒,不逐条刷屏;启动头一分钟各 bot 还在就绪,不提醒;正常加载时忽略别的 bot 不提醒。"""
    warned = []
    monkeypatch.setattr(helpers.log, 'warning', warned.append)
    clock = [100.0]
    monkeypatch.setattr(helpers.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(helpers, '_offline_warn_at', 160.0)
    _set_bots(monkeypatch, {'A': _FakeBot('A')})
    state.bind_bot_appid = 'B'
    ev = types.SimpleNamespace(appid='A')
    for clock[0], total in ((100.0, 0), (161.0, 1), (200.0, 1), (161.0 + helpers._OFFLINE_WARN_S, 2)):
        assert helpers.is_foreign_event(ev) is True
        assert len(warned) == total
    assert 'B' in warned[0]
    _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    clock[0] += 9999
    assert helpers.is_foreign_event(ev) is True and len(warned) == 2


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


def test_list_framework_bots_reports_each_bots_scale(monkeypatch):
    """每项 {appid, qq, name, avatar, loaded, allowed, users, groups, friends, full, push}。★ 全量消息(收得到群内全部消息)与主动推送(发得出主动消息)
    是群主分别授权的两种权限,数量通常不等,各算各的。未加载的 bot 也在列表里,各项都为 None;昵称还没拉到时框架用 appid 顶着,当作没有。"""
    _set_bot_configs(monkeypatch, [
        {'appid': 'A', 'robot_qq': '10001'},
        {'appid': 'B', 'robot_qq': '20002'},
        {'appid': 'C'},
        {'appid': '  ', 'robot_qq': 'x'},        # 空 appid → 丢弃
    ])
    row = {'users_n': 40, 'groups_n': 12, 'friends_n': 5, 'full_n': 7, 'push_n': 3}
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': [row]}, name='铁蛋'), 'C': _FakeBot('C', rows={'groups_users': [row]})})
    a, b, c = helpers.list_framework_bots()
    assert a == {'appid': 'A', 'qq': '10001', 'name': '铁蛋', 'avatar': helpers.bot_avatar(None, '10001'), 'loaded': True, 'allowed': True, 'users': 40, 'groups': 12, 'friends': 5, 'full': 7, 'push': 3}
    assert b == {'appid': 'B', 'qq': '20002', 'name': '', 'avatar': helpers.bot_avatar(None, '20002'), 'loaded': False, 'allowed': True, 'users': None, 'groups': None, 'friends': None, 'full': None, 'push': None}
    assert (c['name'], c['qq']) == ('', '')


def test_bots_not_allowed_by_the_framework_are_marked(monkeypatch):
    """主框架给本插件限定了机器人时标出其余的;没限定、或只限定了别的插件时都算允许。"""
    _set_bot_configs(monkeypatch, [{'appid': 'A'}, {'appid': 'B'}])
    ref = _set_bots(monkeypatch, {'A': _FakeBot('A'), 'B': _FakeBot('B')})
    for bindings, want in (({'LGTBot_ElainaBot': ['A']}, [True, False]), ({'LGTBot_ElainaBot': []}, [True, True]), ({'other': ['B']}, [True, True])):
        ref.plugin_manager = types.SimpleNamespace(get_plugin_bots=lambda b=bindings: b)
        assert [b['allowed'] for b in helpers.list_framework_bots()] == want, bindings


@pytest.mark.parametrize('avatar, qq, want', [
    ('http://thirdqq.qlogo.cn/g?b=oidb&k=X', '10001', 'https://thirdqq.qlogo.cn/g?b=oidb&k=X'),
    ('', '10001', 'https://q1.qlogo.cn/g?b=qq&nk=10001&s=100'), ('', '', ''), ('', '未填', ''),
])
def test_bot_avatar_falls_back_to_its_qq(monkeypatch, avatar, qq, want):
    """头像用主框架拉到的,一律走 https;没拉到按 QQ 号推导,没加载的机器人也是;都没有就留空。"""
    _set_bot_configs(monkeypatch, [{'appid': 'A', 'robot_qq': qq}])
    bot = _FakeBot('A')
    bot.avatar_url = avatar
    _set_bots(monkeypatch, {'A': bot})
    assert helpers.list_framework_bots()[0]['avatar'] == want
    _set_bots(monkeypatch, {})
    assert helpers.list_framework_bots()[0]['avatar'] == (want if not avatar else 'https://q1.qlogo.cn/g?b=qq&nk=10001&s=100')


def test_bots_hidden_from_the_plugin_are_still_listed(plugin_scope):
    """★ 主框架对插件隐藏没被允许的机器人,面板仍要列出来并带上数据;只在列举时放开,用完恢复原来的身份。"""
    row = lambda n: [{'users_n': n, 'groups_n': 1}]
    scope = plugin_scope({'A': _FakeBot('A', rows=row(5)), 'B': _FakeBot('B', rows=row(7))}, ['A'])
    assert helpers.get_bot('B') is None
    assert [(b['appid'], b['allowed'], b['loaded'], b['users']) for b in helpers.list_framework_bots()] == [('A', True, True, 5), ('B', False, True, 7)]
    assert scope.get() == 'plugin' and helpers.get_bot('B') is None


def test_older_frameworks_have_no_scope_to_lift(monkeypatch):
    """旧版主框架没有 bot_scope 模块:照常列出全部机器人。"""
    monkeypatch.setitem(sys.modules, 'core.plugin.bot_scope', None)
    _set_bot_configs(monkeypatch, [{'appid': 'A'}])
    _set_bots(monkeypatch, {'A': _FakeBot('A')})
    assert [b['appid'] for b in helpers.list_framework_bots()] == ['A']


def test_bot_counts_exclude_left_groups(monkeypatch):
    """★ 计数必须排除已退群:框架 _handle_group_del 只置 in_group=0,权限位原样残留,不排除会把早退掉的群算进去。真的表上算一遍。"""
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE users (user_id TEXT); CREATE TABLE members (user_id TEXT);
        CREATE TABLE groups_users (group_id TEXT, is_full_access INTEGER, allow_proactive_msg INTEGER, in_group INTEGER);
        INSERT INTO users VALUES ('U1'), ('U2'), ('U3'); INSERT INTO members VALUES ('U1');
        INSERT INTO groups_users VALUES ('G1', 1, 1, 1), ('G2', 1, 0, NULL), ('G3', 1, 1, 0), ('G4', 0, 1, 1);""")
    bot = _FakeBot('A')
    bot.log_service.query_data = lambda sql, params=(): [dict(r) for r in con.execute(sql, params)]
    _set_bots(monkeypatch, {'A': bot})
    assert helpers.bot_counts('A') == {'users': 3, 'groups': 3, 'friends': 1, 'full': 2, 'push': 2}


def test_list_framework_bots_survives_query_failure(monkeypatch):
    """单个 bot 查询抛错 → 该项 None,不影响其它项,更不能整个列表塌成 []。"""
    _set_bot_configs(monkeypatch, [{'appid': 'A', 'robot_qq': ''}])
    _set_bots(monkeypatch, {'A': _FakeBot('A', raises=True)})
    got, = helpers.list_framework_bots()
    assert got['full'] is None and got['push'] is None and got['users'] is None
    # SUM 在空表上返回 NULL → 归 0:是「一个都没有」,不是「不知道」
    _set_bots(monkeypatch, {'A': _FakeBot('A', rows={'groups_users': [{'users_n': 0, 'groups_n': 0, 'friends_n': 0, 'full_n': None, 'push_n': None}]})})
    assert helpers.bot_counts('A') == {'users': 0, 'groups': 0, 'friends': 0, 'full': 0, 'push': 0}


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
    框架只在入群 / 面板手动刷新时才写 allow_proactive_msg,群主授权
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
