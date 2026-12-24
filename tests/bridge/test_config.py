#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""config 测试 —— ``_apply_runtime_tunables`` 的 sandbox_dm_users 双模式下发。

函数尾部的 sandbox_dm_users / menu_game_buttons 应用块整段丢了也不会报错,
只是 ``SANDBOX_DM_USERS`` 恒为空集合。本文件补上这道闸:

  · 白名单模式:列表 → frozenset,DM_PUSH_ALL 关闭
  · ``['all']``(仅此一项)→ 全员直推模式:DM_PUSH_ALL=True + 空白名单
  · ``['all', openid]`` 混入其他项 → 回退普通白名单
  · 非法 / 缺失 → 空集合 + 模式关闭
  · ['all'] → 白名单可干净回退(官方收回权限的还原路径)
  · 回归保障:函数确实写到 callbacks / buttons 模块属性(块被删则必红)
"""

from __future__ import annotations

import os
import time

import pytest
import yaml

# conftest.py 已 inject 假 boot,这里安全 import
from plugins.LGTBot_ElainaBot.mod import callbacks, config, dispatcher, helpers, state
from plugins.LGTBot_ElainaBot.mod.messaging import buttons, quota


def _base_cfg(**overrides) -> dict:
    """``DEFAULT_CONFIG`` 的浅拷贝(list 单独复制)+ 定向覆盖。"""
    cfg = {k: (list(v) if isinstance(v, list) else v)
           for k, v in config.DEFAULT_CONFIG.items()}
    cfg.update(overrides)
    return cfg


@pytest.fixture(autouse=True)
def _reset_tunables(monkeypatch):
    """把 ``_apply_runtime_tunables`` 会覆写的运行时全局预置成默认值 ——
    测试内随意下发,teardown 由 monkeypatch 自动还原,不串到其他测试文件。
    (uploader.SELECTED_BACKEND / URL_CACHE_TTL 由 conftest 的 autouse 复位。)"""
    monkeypatch.setattr(state, 'bind_bot_appid', '')
    monkeypatch.setattr(state, 'bind_id_type', 'openid')
    monkeypatch.setattr(quota, 'REFRESH_WAIT_TIMEOUT', 15.0)
    monkeypatch.setattr(dispatcher, 'BUTTON_COOLDOWN', 3.0)
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ())
    monkeypatch.setattr(callbacks, 'SANDBOX_DM_USERS', frozenset())
    monkeypatch.setattr(callbacks, 'DM_PUSH_ALL', False)
    monkeypatch.setattr(dispatcher, 'BLOCKED_COMMANDS', ())
    monkeypatch.setattr(dispatcher, 'TEXT_AT_AS_MENTION', True)
    monkeypatch.setattr(buttons, 'MENU_GAMES', list(buttons.DEFAULT_MENU_GAMES))
    monkeypatch.setattr(buttons, 'SPONSOR_ENABLED', False)
    monkeypatch.setattr(helpers, 'NEW_AT_FORMAT', False)


def test_sandbox_whitelist_mode():
    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['U1', ' U2 ', '']))
    assert callbacks.SANDBOX_DM_USERS == frozenset({'U1', 'U2'})
    assert callbacks.DM_PUSH_ALL is False


def test_sandbox_all_mode_enables_push_all():
    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['all']))
    assert callbacks.DM_PUSH_ALL is True
    assert callbacks.SANDBOX_DM_USERS == frozenset()


def test_sandbox_all_mixed_with_others_falls_back_to_whitelist():
    """混入其他项时 'all' 只是普通(无效)白名单项,不触发全员模式。"""
    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['all', 'U1']))
    assert callbacks.DM_PUSH_ALL is False
    assert callbacks.SANDBOX_DM_USERS == frozenset({'all', 'U1'})


def test_sandbox_missing_or_invalid_means_empty_and_off():
    cfg = _base_cfg()
    cfg.pop('sandbox_dm_users')
    config._apply_runtime_tunables(cfg)
    assert callbacks.SANDBOX_DM_USERS == frozenset()
    assert callbacks.DM_PUSH_ALL is False

    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users='oops'))
    assert callbacks.SANDBOX_DM_USERS == frozenset()
    assert callbacks.DM_PUSH_ALL is False


def test_all_mode_reverts_cleanly_to_whitelist():
    """「官方收回权限」回退路径:['all'] → 白名单,一次热重载整体还原。"""
    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['all']))
    assert callbacks.DM_PUSH_ALL is True

    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['U9']))
    assert callbacks.DM_PUSH_ALL is False
    assert callbacks.SANDBOX_DM_USERS == frozenset({'U9'})


def test_apply_reaches_function_tail_regression_guard():
    """回归保障:sandbox / menu 两个块真的在函数体内(整段被删时此测必红)。"""
    config._apply_runtime_tunables(_base_cfg(
        sandbox_dm_users=['GUARD_U'],
        menu_game_buttons=['游戏A', '游戏B'],
    ))
    assert callbacks.SANDBOX_DM_USERS == frozenset({'GUARD_U'})
    assert buttons.MENU_GAMES == ['游戏A', '游戏B']


# ─────────────────────────────────────────────────────────────────────────
# 纯数字 ID 字段的 int → str 容错
# ─────────────────────────────────────────────────────────────────────────
# appid 是纯数字,不带引号写进 yaml 会被解析成 int;读取端不收下的话,绑定在重启后静默回退第一个 bot。


def test_bind_bot_appid_unquoted_number_coerced_to_str():
    config._apply_runtime_tunables(_base_cfg(bind_bot_appid=102003762))
    assert state.bind_bot_appid == '102003762'


def test_bind_bot_appid_bool_and_garbage_still_ignored():
    """bool 是 int 子类但显然不是 appid;list 等其他类型同样保持忽略语义。"""
    config._apply_runtime_tunables(_base_cfg(bind_bot_appid=True))
    assert state.bind_bot_appid == ''
    config._apply_runtime_tunables(_base_cfg(bind_bot_appid=['x']))
    assert state.bind_bot_appid == ''


def test_bind_id_type_accepts_only_known_values():
    """★ 填错时保留现值而不是退回默认:按另一种 ID 收发会让原有数据全部对不上。缺字段 / 留空才按默认。"""
    config._apply_runtime_tunables(_base_cfg(bind_id_type='union_openid'))
    assert state.bind_id_type == 'union_openid'
    for bad in ('union', 'UNION_OPENID', True, ['openid']):
        config._apply_runtime_tunables(_base_cfg(bind_id_type=bad))
        assert state.bind_id_type == 'union_openid', bad
    config._apply_runtime_tunables(_base_cfg(bind_id_type=None))
    assert state.bind_id_type == 'openid'


def test_ids_of_the_bound_bot_become_internal_ids(monkeypatch, union_bind):
    """★ 绑定统一 ID 时,管理员 / 通知群 / 直推用户填的是绑定机器人的 OpenID 也认,换成统一 ID 下发;认不出的原样。"""
    union_bind('N1', 'U1')
    union_bind('NG', 'UG', group=True)
    cfg = _base_cfg(bind_id_type='union_openid', admin_uids=['N1', 'U2'], notify_groups=['NG', 'UG', 'G9'], sandbox_dm_users=['N1', 'U1'])
    monkeypatch.setattr(config, '_get_ctx', lambda: None)
    monkeypatch.setattr(config, 'DEFAULT_CONFIG', cfg)
    monkeypatch.setattr(config, 'ADMIN_UIDS', ())
    assert config.load_plugin_config() == 'U1,U2' and config.ADMIN_UIDS == ('U1', 'U2')
    assert callbacks.NOTIFY_GROUPS == ('UG', 'G9')
    assert callbacks.SANDBOX_DM_USERS == frozenset({'U1'})
    config._apply_runtime_tunables(_base_cfg(sandbox_dm_users=['all'], bind_id_type='union_openid'))
    assert callbacks.DM_PUSH_ALL is True


def test_notify_groups_normalized_to_tuple_of_str():
    """多个群:strip + 去空 + 去重保序;裸数字群号(yaml 不带引号)按字符串收下。"""
    config._apply_runtime_tunables(
        _base_cfg(notify_groups=['G1', ' G2 ', '', 'G1', 987654321]))
    assert callbacks.NOTIFY_GROUPS == ('G1', 'G2', '987654321')


def test_notify_groups_non_list_ignored():
    """填成字符串 / 数字等非列表 → 视为未配置(不推送),不崩。"""
    for bad in ('G1', 123, {'a': 1}, True):
        config._apply_runtime_tunables(_base_cfg(notify_groups=bad))
        assert callbacks.NOTIFY_GROUPS == ()


def test_validator_warns_not_errors_on_numeric_id_fields():
    """webui 校验器与运行时同语义:ID 字段的裸数字放行(警告),
    其余 str 字段(image_hosting)填数字仍是错误。"""
    pytest.importorskip('aiohttp')   # page_config 顶层 import;CI 装框架依赖必有
    from plugins.LGTBot_ElainaBot.mod.webui.pages import config as page_config

    errors, warnings = page_config._validate_config_yaml('bind_bot_appid: 102003762')
    assert errors == []
    assert any('bind_bot_appid' in w and '引号' in w for w in warnings)

    errors2, _w2 = page_config._validate_config_yaml('image_hosting: 123')
    assert any('image_hosting' in e for e in errors2)


def test_validator_rejects_unknown_id_type():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import config as page_config
    for text, bad in (('bind_id_type: union', True), ('bind_id_type: 1', True), ('bind_id_type: union_openid', False), ('bind_id_type:', False)):
        assert any('bind_id_type' in e for e in page_config._validate_config_yaml(text)[0]) is bad, text


# ─────────────────────────────────────────────────────────────────────────
# 数值型可调字段:非法值一律「忽略并保留现值」,绝不写坏运行时
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('bad', ['abc', None, [], {}])
def test_refresh_wait_timeout_invalid_keeps_current(bad):
    config._apply_runtime_tunables(_base_cfg(refresh_wait_timeout=bad))
    assert quota.REFRESH_WAIT_TIMEOUT == 15.0


def test_refresh_wait_timeout_applies_positive_and_rejects_non_positive():
    config._apply_runtime_tunables(_base_cfg(refresh_wait_timeout='8'))   # str 数字可解析
    assert quota.REFRESH_WAIT_TIMEOUT == 8.0
    for bad in (0, -1):
        config._apply_runtime_tunables(_base_cfg(refresh_wait_timeout=bad))
        assert quota.REFRESH_WAIT_TIMEOUT == 8.0     # 保留上一次的有效值


def test_active_push_daily_limit_zero_means_unlimited_and_negative_ignored(monkeypatch):
    monkeypatch.setattr(callbacks, 'ACTIVE_PUSH_DAILY_LIMIT', 1000)
    config._apply_runtime_tunables(_base_cfg(active_push_daily_limit=0))
    assert callbacks.ACTIVE_PUSH_DAILY_LIMIT == 0        # 0 = 不限制,是合法值
    config._apply_runtime_tunables(_base_cfg(active_push_daily_limit=-5))
    assert callbacks.ACTIVE_PUSH_DAILY_LIMIT == 0        # 负数忽略
    config._apply_runtime_tunables(_base_cfg(active_push_daily_limit='250'))
    assert callbacks.ACTIVE_PUSH_DAILY_LIMIT == 250
    config._apply_runtime_tunables(_base_cfg(active_push_daily_limit='x'))
    assert callbacks.ACTIVE_PUSH_DAILY_LIMIT == 250      # 非数值保留现值


def test_image_upload_dedup_ttl_negative_clamped_to_zero():
    """负数归 0(关闭去重)而不是忽略 —— 与 timeout / limit 的语义特意不同。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    config._apply_runtime_tunables(_base_cfg(image_upload_dedup_ttl=-3))
    assert uploader.URL_CACHE_TTL == 0.0
    config._apply_runtime_tunables(_base_cfg(image_upload_dedup_ttl=30))
    assert uploader.URL_CACHE_TTL == 30.0
    config._apply_runtime_tunables(_base_cfg(image_upload_dedup_ttl='nope'))
    assert uploader.URL_CACHE_TTL == 30.0                # 非数值保留现值


def test_button_cooldown_zero_turns_off_and_negative_clamped():
    config._apply_runtime_tunables(_base_cfg(button_cooldown='1.5'))
    assert dispatcher.BUTTON_COOLDOWN == 1.5
    config._apply_runtime_tunables(_base_cfg(button_cooldown='x'))
    assert dispatcher.BUTTON_COOLDOWN == 1.5             # 非数值保留现值
    config._apply_runtime_tunables(_base_cfg(button_cooldown=-2))
    assert dispatcher.BUTTON_COOLDOWN == 0.0             # 负数同 0:关闭冷却
    config._apply_runtime_tunables(_base_cfg(button_cooldown=3))
    assert dispatcher.BUTTON_COOLDOWN == 3.0


def test_image_hosting_unknown_backend_disabled_when_list_known(monkeypatch):
    """图床名单能取到时,未知值禁用(空串);取不到名单则保留原值让运行时兜底。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader

    class _H:
        @staticmethod
        def status():
            return {'cos': {}, 'bilibili': {}}

    monkeypatch.setattr(uploader, '_get_hosting', lambda: _H)
    config._apply_runtime_tunables(_base_cfg(image_hosting=' COS '))   # 大小写 / 空格规范化
    assert uploader.SELECTED_BACKEND == 'cos'
    config._apply_runtime_tunables(_base_cfg(image_hosting='nope'))
    assert uploader.SELECTED_BACKEND == ''
    config._apply_runtime_tunables(_base_cfg(image_hosting='any'))     # any 恒合法
    assert uploader.SELECTED_BACKEND == 'any'
    # 模块未加载 → 无从校验,保留配置值(运行时 _do_upload 自行早退)
    monkeypatch.setattr(uploader, '_get_hosting', lambda: None)
    config._apply_runtime_tunables(_base_cfg(image_hosting='未知床'))
    assert uploader.SELECTED_BACKEND == '未知床'
    config._apply_runtime_tunables(_base_cfg(image_hosting=123))       # 非 str 忽略
    assert uploader.SELECTED_BACKEND == ''


# ─────────────────────────────────────────────────────────────────────────
# 列表型可调字段
# ─────────────────────────────────────────────────────────────────────────

def test_blocked_commands_normalized_dedup_preserving_order():
    config._apply_runtime_tunables(
        _base_cfg(blocked_commands=[' /抽卡 ', '/抽卡', '', '签到', 42]))
    assert dispatcher.BLOCKED_COMMANDS == ('/抽卡', '签到', '42')


def test_blocked_commands_invalid_means_builtin_only():
    """非列表 → 空表(仅内置屏蔽项生效),不保留上一次的配置。"""
    config._apply_runtime_tunables(_base_cfg(blocked_commands=['/x']))
    assert dispatcher.BLOCKED_COMMANDS == ('/x',)
    config._apply_runtime_tunables(_base_cfg(blocked_commands='not-a-list'))
    assert dispatcher.BLOCKED_COMMANDS == ()


def test_menu_game_buttons_invalid_falls_back_to_defaults():
    """菜单游戏按钮缺失 / 非法都回退默认 6 个(空菜单会让新用户无从下手)。"""
    config._apply_runtime_tunables(_base_cfg(menu_game_buttons=[' 五子棋 ', '', '大富翁']))
    assert buttons.MENU_GAMES == ['五子棋', '大富翁']
    cfg = _base_cfg()
    cfg.pop('menu_game_buttons')
    config._apply_runtime_tunables(cfg)
    assert buttons.MENU_GAMES == list(buttons.DEFAULT_MENU_GAMES)
    config._apply_runtime_tunables(_base_cfg(menu_game_buttons='五子棋'))
    assert buttons.MENU_GAMES == list(buttons.DEFAULT_MENU_GAMES)


def test_list_fields_drop_trailing_notes_at_runtime():
    """★ 列表项从「空白 + #」起是注释,运行时只认前面的值;行首的 # 前面没有空白,仍是值的一部分(LGTBot 指令以 # 开头)。"""
    config._apply_runtime_tunables(_base_cfg(notify_groups=['G1 #主群', 'G1', 'G2\t# 测试群'], sandbox_dm_users=['all #全员'], blocked_commands=['/抽卡 #刷屏', '#新游戏', 'C# #语言'], menu_game_buttons=['五子棋 # 常用', '大富翁']))
    assert callbacks.NOTIFY_GROUPS == ('G1', 'G2')
    assert callbacks.DM_PUSH_ALL is True and callbacks.SANDBOX_DM_USERS == frozenset()
    assert dispatcher.BLOCKED_COMMANDS == ('/抽卡', '#新游戏', 'C#')
    assert buttons.MENU_GAMES == ['五子棋', '大富翁']


def test_sponsor_enabled_accepts_only_real_bool():
    """yaml 里 'true' / 1 这类近似值一律非法并保留现值 —— 赞助入口默认关,不能被一个手滑的字符串意外打开。"""
    config._apply_runtime_tunables(_base_cfg(sponsor_enabled=True))
    assert buttons.SPONSOR_ENABLED is True
    config._apply_runtime_tunables(_base_cfg(sponsor_enabled='true'))
    assert buttons.SPONSOR_ENABLED is True          # 非法 → 保留现值(仍是 True)
    config._apply_runtime_tunables(_base_cfg(sponsor_enabled=False))
    assert buttons.SPONSOR_ENABLED is False
    cfg = _base_cfg()
    cfg.pop('sponsor_enabled')                       # 缺失 → 显式关闭
    config._apply_runtime_tunables(cfg)
    assert buttons.SPONSOR_ENABLED is False


# ─────────────────────────────────────────────────────────────────────────
# load_plugin_config —— admin 串解析 + ADMIN_UIDS 下发
# ─────────────────────────────────────────────────────────────────────────

class _FakeCtx:
    """PluginContext 替身:ensure_config 返回给定 dict(或抛异常)。"""

    def __init__(self, cfg=None, raises=False):
        self._cfg = cfg
        self._raises = raises
        self.calls: list = []

    def ensure_config(self, defaults, filename='', comments=None):
        self.calls.append(filename)
        if self._raises:
            raise RuntimeError('ensure boom')
        return self._cfg


def test_load_plugin_config_parses_admins_and_publishes_tuple(monkeypatch):
    ctx = _FakeCtx(_base_cfg(admin_uids=[' U1 ', 'U2  # 小号', '', 42]))
    monkeypatch.setattr(config, '_get_ctx', lambda: ctx)
    assert config.load_plugin_config() == 'U1,U2,42'
    assert config.ADMIN_UIDS == ('U1', 'U2', '42')   # dispatcher 的 %中断 代理要读它
    assert ctx.calls == ['config.yaml']


def test_load_plugin_config_bad_admin_uids_degrade_to_empty(monkeypatch):
    """admin_uids 非列表 → 空(不阻断启动,引擎拿到空 admin 串照常跑)。"""
    monkeypatch.setattr(config, '_get_ctx',
                        lambda: _FakeCtx(_base_cfg(admin_uids='U1')))
    assert config.load_plugin_config() == ''
    assert config.ADMIN_UIDS == ()


def test_load_plugin_config_survives_ctx_failures(monkeypatch):
    """ensure_config 抛异常 / ctx 完全不可用 → 退回 DEFAULT_CONFIG,
    仍要把默认值下发到运行时(不能因为配置读不到就让插件半死不活)。"""
    monkeypatch.setattr(quota, 'REFRESH_WAIT_TIMEOUT', 999.0)
    monkeypatch.setattr(config, '_get_ctx', lambda: _FakeCtx(raises=True))
    assert config.load_plugin_config() == ''
    assert quota.REFRESH_WAIT_TIMEOUT == config.DEFAULT_CONFIG['refresh_wait_timeout']

    monkeypatch.setattr(quota, 'REFRESH_WAIT_TIMEOUT', 999.0)
    monkeypatch.setattr(config, '_get_ctx', lambda: None)
    assert config.load_plugin_config() == ''
    assert quota.REFRESH_WAIT_TIMEOUT == config.DEFAULT_CONFIG['refresh_wait_timeout']


def test_default_config_and_comments_cover_same_fields():
    """每个字段都得有注释与面板字段名 —— 模板里的注释是字段说明,可视化编辑也拿它当说明文字。"""
    assert set(config.DEFAULT_CONFIG) == set(config.CONFIG_COMMENTS) == set(config.CONFIG_LABELS)


def test_image_hosting_defaults_to_any():
    """新装 / 老配置缺字段时默认 ``any``:自动依次尝试全部可用图床,开箱即走
    markdown 内嵌通道。'any' 不在任何图床名单里,必须被校验器与运行时都当作
    合法值放行(而不是当未知图床禁用)。"""
    from plugins.LGTBot_ElainaBot.mod.messaging import uploader
    assert config.DEFAULT_CONFIG['image_hosting'] == 'any'

    class _H:
        @staticmethod
        def status():
            return {'cos': {}}

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(uploader, '_get_hosting', lambda: _H)
        config._apply_runtime_tunables(_base_cfg())
        assert uploader.SELECTED_BACKEND == 'any'
    finally:
        monkeypatch.undo()

    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import config as page_config
    errors, _w = page_config._validate_config_yaml("image_hosting: 'any'")
    assert not any('image_hosting' in e for e in errors)


# ─────────────────────────────────────────────────────────────────────────
# persist_bind —— 行级替换保注释
# ─────────────────────────────────────────────────────────────────────────

def _cfg_path():
    from plugins.LGTBot_ElainaBot.mod import boot
    return os.path.join(boot.DATA_DIR, 'config.yaml')


@pytest.fixture
def _cfg_file():
    """每个用例前后清掉 tmp data/config.yaml。"""
    p = _cfg_path()

    def _wipe():
        try:
            os.remove(p)
        except OSError:
            pass
    _wipe()
    yield p
    _wipe()


def test_persist_bind_replaces_line_and_keeps_comments(_cfg_file):
    """行级替换而非 yaml 全量重写 —— 用户手写注释必须原样活下来。"""
    original = ("# 我手写的注释\n"
                "bind_bot_appid: 'OLD'\n"
                "admin_uids:\n  - U1\n")
    with open(_cfg_file, 'w', encoding='utf-8') as f:
        f.write(original)
    ok, msg = config.persist_bind('  NEW  ', 'union_openid')
    assert ok is True and '统一 ID' in msg
    text = open(_cfg_file, encoding='utf-8').read()
    assert "bind_bot_appid: 'NEW'\n" in text and "bind_id_type: 'union_openid'\n" in text     # 已替换且去空格
    assert 'OLD' not in text
    assert '# 我手写的注释' in text and 'admin_uids:' in text
    assert (state.bind_bot_appid, state.bind_id_type) == ('NEW', 'union_openid')              # 运行时同步生效
    assert config.persist_bind('NEW')[0] and "bind_id_type: 'openid'\n" in open(_cfg_file, encoding='utf-8').read()
    assert state.bind_id_type == 'openid'


def test_persist_bind_reports_scale_or_not_loaded(_cfg_file, monkeypatch):
    """提示里写换绑后的规模;机器人还没加载时说明启动后才开始服务,不显示成 0 个群。"""
    counts = {'users': 9, 'groups': 4, 'friends': 2, 'full': 3, 'push': 1}
    monkeypatch.setattr(helpers, 'bot_counts', lambda appid: counts if appid == 'A1' else dict.fromkeys(counts))
    assert config.persist_bind('A1', 'union_openid') == (True, '已按统一 ID 绑定 A1；群聊 4 个，全量 3 个，可主动推送 1 个')
    assert config.persist_bind('OFF') == (True, '已按 OpenID 绑定 OFF；该机器人尚未加载，启动后开始服务')


def test_persist_bind_appends_with_comment_when_key_absent(_cfg_file):
    """老配置文件没有这个 key → 带注释补进来(而不是静默丢弃),并按代码顺序排到 admin_uids 前面。"""
    with open(_cfg_file, 'w', encoding='utf-8') as f:
        f.write('admin_uids: []')                      # 末尾无换行
    ok, _msg = config.persist_bind('A1')
    assert ok is True
    text = open(_cfg_file, encoding='utf-8').read()
    assert text == (f"# {config.CONFIG_COMMENTS['bind_bot_appid']}\nbind_bot_appid: 'A1'\n"
                    f"# {config.CONFIG_COMMENTS['bind_id_type']}\nbind_id_type: 'openid'\nadmin_uids: []\n")


def test_rebind_invalidates_push_permission_cache(_cfg_file, monkeypatch):
    """★ 主动推送权限是 **per-bot** 的:换绑 / 重载配置后旧 bot 的结论必须作废,
    否则新 bot 会沿用上一个 bot 的推送资格判定(该挂刷新按钮的群不挂,或反之)。"""
    from plugins.LGTBot_ElainaBot.mod import helpers
    helpers._push_cache()['G1'] = (True, 9e9)
    config.persist_bind('NEWBOT')
    assert helpers._push_cache() == {}

    helpers._push_cache()['G1'] = (True, 9e9)
    config._apply_runtime_tunables(_base_cfg(bind_bot_appid='OTHER'))
    assert helpers._push_cache() == {}


@pytest.mark.parametrize('rebind', [lambda: config.persist_bind('B'), lambda: config._apply_runtime_tunables(_base_cfg(bind_bot_appid='B'))])
def test_rebind_drops_the_old_bots_passive_refs(_cfg_file, rebind):
    """★ 面板换绑与改配置后热重载都要丢掉旧 bot 的被动引用,否则换绑后的回复会先走旧 bot;没绑定时不动。"""
    quota.refresh_ref('g:G1', 'msg_id', 'OLD', 'A')
    quota.refresh_ref('g:G1', 'msg_id', 'NEW', 'B')
    config._apply_runtime_tunables(_base_cfg())
    assert len(quota._active_ref['g:G1']) == 2
    rebind()
    assert [r['ref_value'] for r in quota._active_ref['g:G1']] == ['NEW']


def test_persist_bind_creates_file_and_clears_binding(_cfg_file):
    """文件不存在照样落地;空串 = 解除绑定(回到自动第一个)。"""
    ok, _msg = config.persist_bind('')
    assert ok is True
    assert "bind_bot_appid: ''" in open(_cfg_file, encoding='utf-8').read()
    assert state.bind_bot_appid == ''


def test_persist_bind_reports_failure_without_touching_state(monkeypatch, _cfg_file):
    """写盘失败 → (False, 原因),且**不能**把 state 改成没落盘的值
    (否则面板显示已绑定、重启后又变回去)。"""
    monkeypatch.setattr(state, 'bind_bot_appid', 'KEEP')

    def _boom(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr('builtins.open', _boom)
    ok, msg = config.persist_bind('NEW', 'union_openid')
    assert ok is False and 'config.yaml' in msg
    assert (state.bind_bot_appid, state.bind_id_type) == ('KEEP', 'openid')


# ─────────────────────────────────────────────────────────────────────────
# text_at_as_mention
# ─────────────────────────────────────────────────────────────────────────


def test_text_at_as_mention_defaults_on():
    """★ 该开关默认打开 —— 默认值散在三处,任何一处改成 False 都会让老配置文件的用户悄悄失去这个行为。"""
    assert config.DEFAULT_CONFIG['text_at_as_mention'] is True
    config._apply_runtime_tunables(_base_cfg())
    assert dispatcher.TEXT_AT_AS_MENTION is True
    # 老配置文件里根本没有这个 key
    cfg = _base_cfg()
    del cfg['text_at_as_mention']
    config._apply_runtime_tunables(cfg)
    assert dispatcher.TEXT_AT_AS_MENTION is True


def test_text_at_as_mention_switches_off_and_rejects_non_bool():
    config._apply_runtime_tunables(_base_cfg(text_at_as_mention=False))
    assert dispatcher.TEXT_AT_AS_MENTION is False
    # 'true' / 1 这类近似值按非法忽略,保留现值(不静默翻转)
    config._apply_runtime_tunables(_base_cfg(text_at_as_mention='true'))
    assert dispatcher.TEXT_AT_AS_MENTION is False


# ─────────────────────────────────────────────────────────────────────────
# new_at_format(临时开关)
# ─────────────────────────────────────────────────────────────────────────


def test_new_at_format_defaults_off():
    """★ 默认关闭:主框架还没适配新版 @ 接口,老配置文件里没有这个 key 也按关闭处理。"""
    assert config.DEFAULT_CONFIG['new_at_format'] is False
    config._apply_runtime_tunables(_base_cfg())
    assert helpers.NEW_AT_FORMAT is False
    cfg = _base_cfg()
    del cfg['new_at_format']
    config._apply_runtime_tunables(cfg)
    assert helpers.NEW_AT_FORMAT is False


def test_new_at_format_switches_on_and_rejects_non_bool():
    config._apply_runtime_tunables(_base_cfg(new_at_format=True))
    assert helpers.NEW_AT_FORMAT is True
    # 0 / 'true' 这类近似值按非法忽略,保留现值
    config._apply_runtime_tunables(_base_cfg(new_at_format=0))
    assert helpers.NEW_AT_FORMAT is True
    config._apply_runtime_tunables(_base_cfg(new_at_format=False))
    assert helpers.NEW_AT_FORMAT is False


def test_reload_config_reports_the_new_at_format_toggle(monkeypatch):
    """「热重载配置」的变化列表里有这个开关:切换后面板不会提示运行时参数无变化。"""
    import html
    import json
    pc = _pc()
    monkeypatch.setattr(pc.audit, 'record', lambda *a, **k: None)

    def _load():
        helpers.NEW_AT_FORMAT = True
        return ''
    monkeypatch.setattr(config, 'load_plugin_config', _load)
    frag = pc.render_reload_config()
    payload = json.loads(html.unescape(frag[len('<pre id="result">'):-len('</pre>')]))
    assert {'field': 'new_at_format', 'before': False, 'after': True} in payload['changes']


def test_reload_config_refuses_a_broken_file_and_keeps_runtime(_cfg_file, monkeypatch):
    """★ 「热重载配置」遇到读不出键值映射的 config.yaml 直接拒绝:不按默认配置下发,运行时保持现状,审计记一条失败。"""
    import html
    import json
    pc = _pc()
    recorded, loads = [], []
    monkeypatch.setattr(pc.audit, 'record', lambda *a, **k: recorded.append((a, k)))
    monkeypatch.setattr(config, 'load_plugin_config', lambda: loads.append(1) or '')
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('G9',))
    with open(_cfg_file, 'w', encoding='utf-8') as f:
        f.write('notify_groups: [G1,\n')
    frag = pc.render_reload_config()
    payload = json.loads(html.unescape(frag[len('<pre id="result">'):-len('</pre>')]))
    assert payload['success'] is False and 'YAML 语法错误' in payload['message'] and '未热重载' in payload['message']
    assert loads == [] and callbacks.NOTIFY_GROUPS == ('G9',)
    assert recorded[-1][0][1] == '热重载插件配置' and recorded[-1][1] == {'ok': False}


# ─────────────────────────────────────────────────────────────────────────
# 配置保存端点:七个编辑器统一走 /api/ext/lgtbot/config/save
# ─────────────────────────────────────────────────────────────────────────


def _pc():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import config as page_config
    return page_config


class _FakeSaveReq:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _resp_body(resp) -> dict:
    import json as _json
    return _json.loads(resp.text)


async def test_plain_text_target_writes_the_file(tmp_path, monkeypatch):
    """纯文案 target 无可校验,但要真的落盘并记一条审计。"""
    pc = _pc()
    target_file = tmp_path / 'update_notice.txt'
    monkeypatch.setitem(pc._SAVE_TARGETS, 'update_notice', (str(target_file), pc._validate_plain_text))
    recorded = []
    monkeypatch.setattr(pc.audit, 'record', lambda *a, **k: recorded.append((a, k)))
    resp = await pc.save_config_handler(
        _FakeSaveReq({'target': 'update_notice', 'content': '# 公告正文\n第二行'}))

    assert _resp_body(resp)['success'] is True
    assert target_file.read_text(encoding='utf-8') == '# 公告正文\n第二行'
    assert recorded and recorded[0][0][1] == '保存 update_notice.txt'


async def test_unknown_target_is_rejected():
    """路径只认服务端登记的 target,客户端不能塞任意文件名。"""
    pc = _pc()
    resp = await pc.save_config_handler(
        _FakeSaveReq({'target': '../../etc/passwd', 'content': 'x'}))
    assert resp.status == 400
    assert _resp_body(resp)['success'] is False


async def test_save_creates_missing_parent_dir(tmp_path, monkeypatch):
    """sponsors.txt 这类文件可能从未写过,父目录缺失也要能建出来。"""
    pc = _pc()
    target_file = tmp_path / 'nested' / 'sponsors.txt'
    monkeypatch.setitem(pc._SAVE_TARGETS, 'sponsors', (str(target_file), pc._validate_plain_text))
    monkeypatch.setattr(pc.audit, 'record', lambda *a, **k: None)
    resp = await pc.save_config_handler(
        _FakeSaveReq({'target': 'sponsors', 'content': '感谢名单'}))

    assert _resp_body(resp)['success'] is True
    assert target_file.read_text(encoding='utf-8') == '感谢名单'


# ─────────────────────────────────────────────────────────────────────────
# config.yaml 的渲染与字段顺序:字段永远按 DEFAULT_CONFIG 的顺序排
# ─────────────────────────────────────────────────────────────────────────

def test_render_follows_code_order_and_round_trips():
    """★ 渲染按 DEFAULT_CONFIG 顺序、带注释,解析回来与原值一致;本插件不读取的字段排在最后。"""
    cfg = dict(reversed(list(config.DEFAULT_CONFIG.items())))
    cfg.update(bind_bot_appid='1905305499', blocked_commands=['/帮助', "it's", 'a: b', '多\n行'],
               legacy_field={'x': [1, 2]})
    text = config.render_config_yaml(cfg)
    data = yaml.safe_load(text)
    assert list(data) == [*config.DEFAULT_CONFIG, 'legacy_field']
    assert data == cfg
    assert f"bind_bot_appid: '1905305499'  # {config.CONFIG_COMMENTS['bind_bot_appid']}\n" in text
    assert f"# {config.CONFIG_COMMENTS['blocked_commands']}\nblocked_commands:\n  - /帮助\n" in text
    assert f"# {config.CONFIG_COMMENTS['notify_groups']}\nnotify_groups: []\n" in text


def test_order_moves_whole_blocks_and_keeps_comments():
    """★ 乱序文本按代码顺序整块挪动:手写注释跟着字段走,行内注释与原写法不变,不读取的字段排最后;已有序的原样返回。"""
    src = ("bind_bot_appid: '1'  # 绑定\n"
           "sponsor_enabled: false  # 赞助\n"
           "legacy: 1\n"
           "# 我的管理员\n"
           "admin_uids:\n  - U1\n"
           "button_cooldown: 3.0  # 冷却")
    out = config.order_config_yaml(src)
    assert out == ("bind_bot_appid: '1'  # 绑定\n"
                   "button_cooldown: 3.0  # 冷却\n"
                   "# 我的管理员\n"
                   "admin_uids:\n  - U1\n"
                   "sponsor_enabled: false  # 赞助\n"
                   "legacy: 1\n")
    assert config.order_config_yaml(out) == out


def test_order_falls_back_to_rendering_when_blocks_cannot_be_cut():
    """带引号的字段名切不准块,整块挪动后顺序仍不对 → 按代码顺序重新渲染,值与列表项的行尾注释不变。"""
    src = '"button_cooldown": 1\nbind_bot_appid: a\nsponsor_enabled: true\nadmin_uids:\n  - U1  # 铁蛋\n'
    out = config.order_config_yaml(src)
    assert list(yaml.safe_load(out)) == ['bind_bot_appid', 'button_cooldown', 'admin_uids', 'sponsor_enabled']
    assert yaml.safe_load(out) == yaml.safe_load(src)
    assert 'admin_uids:\n  - U1 # 铁蛋\n' in out


def test_list_notes_follow_items_and_render_back():
    """★ 列表项的行尾注释按项对应(引号里的 # 是值的一部分,流式列表没有注释);带着注释渲染回去,值与注释都不变。"""
    src = "admin_uids:\n  - A1  # 铁蛋\n  - 'B2 #引号里' # 小号\n  - C3\nnotify_groups: [G1, G2]  # 流式\nbind_bot_appid: ''  # 绑定\n"
    notes = config.list_notes(src)
    assert notes == {'admin_uids': [' 铁蛋', ' 小号', ''], 'notify_groups': ['', '']}
    text = config.render_config_yaml(yaml.safe_load(src), notes)
    assert "admin_uids:\n  - A1 # 铁蛋\n  - 'B2 #引号里' # 小号\n  - C3\n" in text
    assert yaml.safe_load(text)['admin_uids'] == ['A1', 'B2 #引号里', 'C3'] and config.list_notes(text)['admin_uids'] == notes['admin_uids']
    assert config.list_notes('a: [1,\n') == {} and config.list_notes('- A1  # x\n') == {}


def test_list_notes_scan_long_trailing_whitespace_linearly():
    """值后面跟超长空白也是线性扫描:空白后面没有 # 不算注释,有 # 才取出注释。"""
    t = time.perf_counter()
    notes = config.list_notes('admin_uids:\n  - A1' + ' ' * 20000 + '\n  - B2' + ' ' * 20000 + '# 小号\n')
    assert notes == {'admin_uids': ['', ' 小号']} and time.perf_counter() - t < 1


def test_top_key_split_is_linear_and_strips_trailing_spaces():
    """超长、不带冒号的顶格行切块不会让正则回溯卡住;字段名去掉冒号前的空白,冒号后不跟空白的行不算字段。"""
    t = time.perf_counter()
    head, blocks, _ = config._config_blocks('9' + ' ' * 100000 + '\n')
    assert time.perf_counter() - t < 1 and blocks == [] and head.startswith('9 ')
    _, blocks, _ = config._config_blocks('button_cooldown \t: 3.0\nkey:value\n')
    assert blocks == [('button_cooldown', 'button_cooldown \t: 3.0\nkey:value\n')]


@pytest.mark.parametrize('text', ['a: [1,\n', '- just\n- a list\n', '', 'plain'])
def test_order_leaves_unparsable_or_non_mapping_text_alone(text):
    assert config.order_config_yaml(text) == text


class _RewritingCtx:
    """ensure_config 替身,照框架的写法:读不出来当空配置,发现缺字段就按值整份重写(注释全丢),返回完整配置。"""

    def ensure_config(self, defaults, filename='', comments=None):
        try:
            with open(_cfg_path(), encoding='utf-8') as f:
                cfg = yaml.safe_load(f) or {}
        except Exception:
            cfg = {}
        if any(k not in cfg for k in defaults):
            cfg = {**cfg, **{k: v for k, v in defaults.items() if k not in cfg}}
            with open(_cfg_path(), 'w', encoding='utf-8') as f:
                f.write(yaml.safe_dump(cfg, allow_unicode=True))
        return cfg


def test_load_fills_missing_fields_first_and_keeps_every_comment(_cfg_file, monkeypatch):
    """★ 缺字段时加载先把它们带注释补上、按代码顺序整理,赶在 ensure_config 整份重写之前:手写注释与列表项的行尾注释都不丢;齐全且有序时不动文件。"""
    src = ("bind_bot_appid: ''  # 绑定\n"
           "sponsor_enabled: false\n"
           "# 手写说明\n"
           "admin_uids:\n  - U1  # 铁蛋\n  - U2\n")
    with open(_cfg_file, 'w', encoding='utf-8') as f:
        f.write(src)
    monkeypatch.setattr(config, '_get_ctx', lambda: _RewritingCtx())
    assert config.load_plugin_config() == 'U1,U2'
    text = open(_cfg_file, encoding='utf-8').read()
    assert list(yaml.safe_load(text)) == list(config.DEFAULT_CONFIG)
    assert text.startswith("bind_bot_appid: ''  # 绑定\n")
    assert "# 手写说明\nadmin_uids:\n  - U1  # 铁蛋\n  - U2\n" in text and "sponsor_enabled: false\n" in text
    assert f"button_cooldown: 3.0  # {config.CONFIG_COMMENTS['button_cooldown']}\n" in text
    writes = []
    monkeypatch.setattr(config, '_write_atomic', lambda *a: writes.append(a))
    config.load_plugin_config()
    assert writes == [] and open(_cfg_file, encoding='utf-8').read() == text


@pytest.mark.parametrize('raw, reason', [
    ('# 手写\nadmin_uids: [U1,\n'.encode(), '第 3 行有 YAML 语法错误'),
    (b'- U1\n- U2\n', '根节点不是键值映射'),
    (b'0\n', '根节点不是键值映射'),
    ('admin_uids:\n  - U1  # 铁蛋\n'.encode('gbk'), '不是 UTF-8 编码'),
])
def test_load_leaves_a_broken_config_file_untouched(_cfg_file, monkeypatch, raw, reason):
    """★ config.yaml 读不出键值映射时不交给 ensure_config(它会当成空配置、用默认值整份覆盖):文件一个字节都不动,本次按默认配置下发。"""
    with open(_cfg_file, 'wb') as f:
        f.write(raw)
    monkeypatch.setattr(config, '_get_ctx', lambda: _RewritingCtx())
    monkeypatch.setattr(callbacks, 'NOTIFY_GROUPS', ('G9',))
    assert config.config_file_error().startswith(reason)
    assert config.load_plugin_config() == ''
    assert open(_cfg_file, 'rb').read() == raw
    assert callbacks.NOTIFY_GROUPS == () and config.ADMIN_UIDS == ()


def test_config_file_error_passes_missing_empty_and_normal_files(_cfg_file):
    """不存在、为空、只有注释的文件交给 ensure_config 生成模板,正常文件照常加载,都不算坏。"""
    assert config.config_file_error() == ''
    for text in ('', '# 只有注释\n', 'admin_uids:\n  - U1  # 铁蛋\n'):
        with open(_cfg_file, 'w', encoding='utf-8') as f:
            f.write(text)
        assert config.config_file_error() == ''


# ─────────────────────────────────────────────────────────────────────────
# 插件配置的可视化编辑:字段表、表单值与 config.yaml 保存的三种形态
# ─────────────────────────────────────────────────────────────────────────

def test_form_fields_follow_code_order_with_kinds(monkeypatch):
    """字段表就是 DEFAULT_CONFIG 的顺序,带面板字段名与说明;拿得到图床名单时图床给下拉选项。"""
    pc = _pc()
    monkeypatch.setattr(pc, '_valid_backends', lambda: {'nature', 'cos'})
    fields = pc._config_form('')['fields']
    assert [f['key'] for f in fields] == list(config.DEFAULT_CONFIG)
    kinds = {f['key']: f['kind'] for f in fields}
    assert kinds['text_at_as_mention'] == 'bool' and kinds['menu_game_buttons'] == 'list'
    assert kinds['active_push_daily_limit'] == 'int' and kinds['button_cooldown'] == 'float'
    assert kinds['bind_bot_appid'] == 'str'
    id_type = next(f for f in fields if f['key'] == 'bind_id_type')
    assert id_type['kind'] == 'select' and id_type['options'] == ['openid', 'union_openid']
    hosting = next(f for f in fields if f['key'] == 'image_hosting')
    assert hosting['kind'] == 'select' and hosting['options'] == ['any', 'cos', 'nature', '']
    assert all(f['label'] == config.CONFIG_LABELS[f['key']] and f['hint'] for f in fields)
    monkeypatch.setattr(pc, '_valid_backends', lambda: set())
    assert next(f for f in pc._config_form('')['fields'] if f['key'] == 'image_hosting')['kind'] == 'str'


def test_form_values_fill_defaults_and_list_extra_fields():
    pc = _pc()
    form = pc._config_form('button_cooldown: 5\nimage_hosting:\nold_field: 1\n')
    assert form['errors'] == [] and form['extra'] == ['old_field']
    assert form['values']['button_cooldown'] == 5
    assert form['values']['image_hosting'] == config.DEFAULT_CONFIG['image_hosting']   # 裸 key = 未配置
    assert form['values']['menu_game_buttons'] == config.DEFAULT_CONFIG['menu_game_buttons']


def test_form_unavailable_when_source_is_broken_or_unreadable():
    """源文件校验不过 / 读不到时不给表单值,前端停在源文件模式 —— 免得按默认值把整份配置覆盖掉。"""
    pc = _pc()
    for text, err in (('a: [1,\n', ''), ('sponsor_enabled: 1\n', ''), ('', 'Permission denied')):
        form = pc._config_form(text, err)
        assert form['values'] is None and form['errors'] and form['fields']


def test_validator_checks_integer_fields_too():
    pc = _pc()
    assert any('active_push_daily_limit' in e for e in pc._validate_config_yaml('active_push_daily_limit: x\n')[0])
    assert pc._validate_config_yaml('active_push_daily_limit: 0\n')[0] == []


def test_validator_reads_sandbox_entries_without_notes():
    """校验器与运行时同口径:写进值里的注释去掉再判断,只有 all 一项时不提示混用。"""
    pc = _pc()
    assert not any('sandbox_dm_users' in w for w in pc._validate_config_yaml("sandbox_dm_users:\n  - 'all #全员'\n")[1])
    assert any('sandbox_dm_users' in w for w in pc._validate_config_yaml("sandbox_dm_users:\n  - all\n  - 'U1 #小号'\n")[1])


@pytest.fixture
def yaml_target(tmp_path, monkeypatch):
    """config.yaml 的保存路径指到 tmp,审计记下来;返回 (page_config, 文件路径, 审计记录)。"""
    pc = _pc()
    path = tmp_path / 'config.yaml'
    monkeypatch.setattr(pc, '_CONFIG_YAML_PATH', str(path))
    recorded = []
    monkeypatch.setattr(pc.audit, 'record', lambda *a, **k: recorded.append((a, k)))
    return pc, path, recorded


_OUT_OF_ORDER = ("# 手写注释\n"
                 "sponsor_enabled: false\n"
                 "old_field: G0\n"
                 "bind_bot_appid: 'B1'\n")


async def test_visual_save_renders_code_order_and_keeps_extra_fields(yaml_target):
    """★ 可视化保存:按代码顺序渲染整份文件,不读取的字段留在末尾;数值按字段类型写回(20 → 20.0)。"""
    pc, path, recorded = yaml_target
    path.write_text(_OUT_OF_ORDER, encoding='utf-8')
    values = dict(pc._config_form(_OUT_OF_ORDER)['values'],
                  refresh_wait_timeout=20, active_push_daily_limit=50.0, sponsor_enabled=True)
    body = _resp_body(await pc.save_config_handler(_FakeSaveReq({'target': 'config_yaml', 'values': values})))
    text = path.read_text(encoding='utf-8')
    data = yaml.safe_load(text)
    assert body['success'] is True and body['content'] == text and body['reordered'] is False
    assert list(data) == [*config.DEFAULT_CONFIG, 'old_field']
    assert data['old_field'] == 'G0' and data['sponsor_enabled'] is True and data['bind_bot_appid'] == 'B1'
    assert 'refresh_wait_timeout: 20.0  #' in text and 'active_push_daily_limit: 50  #' in text
    assert body['form']['values']['sponsor_enabled'] is True
    assert recorded[-1][0][1] == '保存 config.yaml' and recorded[-1][0][2].startswith('可视化')
    assert '条警告' in recorded[-1][0][2] and recorded[-1][1] == {'result': pc.audit.WARN}      # old_field 是未知字段:保存成功但带警告


async def test_visual_edit_carries_list_item_notes(yaml_target):
    """★ 列表项的行尾注释在可视化编辑里是文本框那一行的一部分:表单带着注释显示,保存时拆回 yaml 的行尾注释、值里不含注释;不读取的列表字段注释照留,再换算回文本前后一致。"""
    pc, path, _ = yaml_target
    src = "admin_uids:\n  - A1  # 铁蛋\n  - B2\nnotify_groups:\n  - 'G1'  #主群\nold_list:\n  - X  # 旧\n"
    path.write_text(src, encoding='utf-8')
    form = pc._config_form(src)
    assert form['values']['admin_uids'] == ['A1 # 铁蛋', 'B2'] and form['values']['notify_groups'] == ['G1 #主群']
    values = dict(form['values'], admin_uids=['A1 # 铁蛋', ' B2   #  小号 ', '  '], blocked_commands=['#新游戏 # 关闭开局'])
    body = _resp_body(await pc.save_config_handler(_FakeSaveReq({'target': 'config_yaml', 'values': values})))
    text = path.read_text(encoding='utf-8')
    assert body['success'] is True
    assert "admin_uids:\n  - A1 # 铁蛋\n  - B2 #  小号\n" in text and "notify_groups:\n  - G1 #主群\n" in text
    assert "blocked_commands:\n  - '#新游戏' # 关闭开局\n" in text and text.endswith("old_list:\n  - X # 旧\n")
    data = yaml.safe_load(text)
    assert (data['admin_uids'], data['notify_groups'], data['blocked_commands'], data['old_list']) == (['A1', 'B2'], ['G1'], ['#新游戏'], ['X'])
    assert body['form']['values']['admin_uids'] == ['A1 # 铁蛋', 'B2 #  小号']
    again = _resp_body(await pc.save_config_handler(_FakeSaveReq({'target': 'config_yaml', 'values': body['form']['values'], 'dry_run': True})))
    assert again['content'] == text


@pytest.mark.parametrize('change, error', [
    ({'text_at_as_mention': 'yes'}, 'text_at_as_mention'),
    ({'menu_game_buttons': 'LIE'}, 'menu_game_buttons'),
    ({'button_cooldown': True}, 'button_cooldown'),
    ({'refresh_wait_timeout': 0}, 'refresh_wait_timeout'),
])
async def test_visual_save_rejects_bad_values_without_writing(yaml_target, change, error):
    pc, path, _ = yaml_target
    path.write_text(_OUT_OF_ORDER, encoding='utf-8')
    values = dict(pc._config_form(_OUT_OF_ORDER)['values'], **change)
    body = _resp_body(await pc.save_config_handler(_FakeSaveReq({'target': 'config_yaml', 'values': values})))
    assert body['success'] is False and any(error in e for e in body['errors'])
    assert path.read_text(encoding='utf-8') == _OUT_OF_ORDER


async def test_source_save_puts_fields_in_code_order(yaml_target):
    """★ 源文件保存:校验通过后按代码顺序整块挪动再落盘,注释跟着字段走,回带整理后的文本与 reordered 标记。"""
    pc, path, recorded = yaml_target
    body = _resp_body(await pc.save_config_handler(_FakeSaveReq({'target': 'config_yaml', 'content': _OUT_OF_ORDER})))
    text = path.read_text(encoding='utf-8')
    assert body['success'] is True and body['reordered'] is True and body['content'] == text
    assert text == "bind_bot_appid: 'B1'\n# 手写注释\nsponsor_enabled: false\nold_field: G0\n"
    assert '已整理字段顺序' in recorded[-1][0][2]


async def test_dry_run_converts_between_modes_without_writing(yaml_target):
    """★ dry_run 只换算不落盘:表单值 → 文本(切到源文件),文本 → 表单值(切回可视化),坏文本不给表单值。"""
    pc, path, recorded = yaml_target
    path.write_text(_OUT_OF_ORDER, encoding='utf-8')
    values = dict(pc._config_form(_OUT_OF_ORDER)['values'], button_cooldown=7)
    to_text = _resp_body(await pc.save_config_handler(
        _FakeSaveReq({'target': 'config_yaml', 'values': values, 'dry_run': True})))
    assert yaml.safe_load(to_text['content'])['button_cooldown'] == 7.0
    to_form = _resp_body(await pc.save_config_handler(
        _FakeSaveReq({'target': 'config_yaml', 'content': 'button_cooldown: 9\n', 'dry_run': True})))
    assert to_form['success'] is True and to_form['form']['values']['button_cooldown'] == 9
    broken = _resp_body(await pc.save_config_handler(
        _FakeSaveReq({'target': 'config_yaml', 'content': 'a: [1,\n', 'dry_run': True})))
    assert broken['success'] is False and broken['form'] is None
    assert path.read_text(encoding='utf-8') == _OUT_OF_ORDER and recorded == []


# ─────────────────────────────────────────────────────────────────────────
# 旧字段 crash_notify_group 自动迁移到 notify_groups
# ─────────────────────────────────────────────────────────────────────────
