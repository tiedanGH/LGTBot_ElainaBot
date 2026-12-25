#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""pytest 全局 conftest —— 把 mod/boot.py 替换成 fake stub,绕开 C++ 扩展加载。

真 boot.py 在 import 时就要 chdir / RTLD_GLOBAL 预加载 / import 编译好的 .so,没编译过必挂;
各 mod 都 ``from . import boot``,所以 fake 必须在任何 mod 被 import 之前塞进 ``sys.modules``
—— conftest 顶层先于 collection 执行,正好赶得上。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import types
from unittest.mock import MagicMock

import pytest

# ─────────────────────────────────────────────────────────────────────────
# 1. 把 fake boot 注入 sys.modules
# ─────────────────────────────────────────────────────────────────────────

# 临时插件目录(不污染开发树),供 fake boot 的路径常量用。必须还原真实布局
# ``<root>/plugins/LGTBot_ElainaBot``:backup.py 在 import 期按 PLUGIN_DIR 的祖父目录算 BACKUP_DIR,
# 这样备份才落在 tmp 内。
_TEST_ROOT = tempfile.mkdtemp(prefix='lgtbot_pytest_')
_TEST_PLUGIN_DIR = os.path.join(_TEST_ROOT, 'plugins', 'LGTBot_ElainaBot')
os.makedirs(_TEST_PLUGIN_DIR, exist_ok=True)
_TEST_DATA_DIR = os.path.join(_TEST_PLUGIN_DIR, 'data')
_TEST_BUILD_DIR = os.path.join(_TEST_PLUGIN_DIR, 'build')
os.makedirs(_TEST_DATA_DIR, exist_ok=True)
os.makedirs(_TEST_BUILD_DIR, exist_ok=True)

# 跨重载持久化字典 —— 各模块 import 时就把里面的容器绑成模块级变量,
# 所以它必须**贯穿整个 pytest run**:每个测试只清内容,对象本身不能换。
_persistent: dict = {
    'active_ref': {},
    'ref_waiters': {},
    'dm_borrow_block': {},
    # state 等模块直接取下标的 key,占位避免 KeyError
    'pending_buttons': {},
    'current_game': {},
    'active_matches': {},
    'pending_new_game_name': {},
    'group_push_cache': {},
    'group_full_cache': {},
    'group_push_probe_at': {},
    'mention_rewrites': {},
    'force_interrupt_hints': {},
    'waiting_rooms': {},
    'nickname_review_queue': {},
    'nickname_review_flagged': set(),
    'account_login_fails': {},
    'public_hits': {},
}


def _make_fake_boot() -> types.ModuleType:
    m = types.ModuleType('plugins.LGTBot_ElainaBot.mod.boot')
    # 路径常量 —— 模仿 boot.py 的形状
    m.PLUGIN_DIR = _TEST_PLUGIN_DIR
    m.DATA_DIR = _TEST_DATA_DIR
    m.BUILD_DIR = _TEST_BUILD_DIR
    # prebuilt.py 顶层引用:build/(本地编译)与 build_prebuilt/(下载包)两个候选目录;
    # ENGINE_ROOT 是桥接 .so 所在目录(本地模式即插件根)。
    m.LOCAL_BUILD_DIR = _TEST_BUILD_DIR
    m.ENGINE_ROOT = _TEST_PLUGIN_DIR
    m.PREBUILT_DIR = os.path.join(_TEST_PLUGIN_DIR, 'build_prebuilt')
    m.ENGINE_DIR = os.path.join(_TEST_DATA_DIR, 'engine')
    m.GAME_PATH = os.path.join(_TEST_BUILD_DIR, 'plugins')
    m.DB_PATH = os.path.join(m.ENGINE_DIR, 'lgtbot.db')
    m.IMG_PATH = os.path.join(m.ENGINE_DIR, 'images')
    m.CONF_PATH = os.path.join(m.ENGINE_DIR, 'lgtbot.json')
    os.makedirs(m.ENGINE_DIR, exist_ok=True)
    os.makedirs(m.GAME_PATH, exist_ok=True)
    os.makedirs(m.IMG_PATH, exist_ok=True)
    # C++ 扩展 stub —— 测试不会真调,但代码引用要存在
    m.LGTBot_ElainaBot = MagicMock()
    # 桥接入口逐个显式赋值:MagicMock 自动生成的子属性不在实例 __dict__ 里
    for name in ('on_public_message', 'on_private_message', 'start',
                 'release_bot_if_not_processing_games', 'set_restart_args'):
        setattr(m.LGTBot_ElainaBot, name, MagicMock())
    m.LGTBOT_AVAILABLE = False
    m.IMPORT_ERROR = '(pytest stub)'
    m._get_persistent = lambda: _persistent
    m.is_engine_running = lambda: False
    m.mark_engine_running = lambda x: None
    return m


sys.modules['plugins.LGTBot_ElainaBot.mod.boot'] = _make_fake_boot()


# ─────────────────────────────────────────────────────────────────────────
# 2. fixtures —— 每个测试前后状态清理
# ─────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clean_runtime_state():
    """每个测试前清空 quota / uploader 模块的全局可变状态,避免串扰。

    quota 的 _active_ref / _ref_waiters 就是 _persistent 里的 dict,清 _persistent 即同时清掉。
    """
    _persistent['active_ref'].clear()
    _persistent['ref_waiters'].clear()
    _persistent['dm_borrow_block'].clear()
    _persistent['pending_buttons'].clear()
    _persistent['current_game'].clear()
    _persistent['active_matches'].clear()
    _persistent['pending_new_game_name'].clear()
    _persistent['group_push_cache'].clear()
    _persistent['group_full_cache'].clear()
    _persistent['group_push_probe_at'].clear()
    _persistent['mention_rewrites'].clear()
    _persistent['force_interrupt_hints'].clear()
    _persistent['waiting_rooms'].clear()
    _persistent['nickname_review_queue'].clear()
    _persistent['nickname_review_flagged'].clear()
    _persistent['account_login_fails'].clear()
    _persistent['public_hits'].clear()
    _identity = sys.modules.get('plugins.LGTBot_ElainaBot.mod.identity')
    if _identity is not None:
        for _k in ('user_ids', 'group_ids', 'user_rev', 'group_rev', 'bots', 'since', 'wipes'):
            _identity._s[_k].clear()
        _identity._s.update(pending=[], loaded=False, scheduled=False)
    # 按钮与戳一戳的冷却记录是 dispatcher 的模块级 dict,不在 _persistent 里;清理来防止假用户会串进后面的用例
    _dispatcher = sys.modules.get('plugins.LGTBot_ElainaBot.mod.dispatcher')
    if _dispatcher is not None:
        _dispatcher._button_last.clear()
        _dispatcher._nudge_last.clear()

    try:
        from plugins.LGTBot_ElainaBot.mod.messaging import uploader
        uploader._inflight.clear()
        uploader._url_cache_v2.clear()
        if hasattr(uploader, '_url_cache'):
            uploader._url_cache.clear()
        # 恢复默认 TTL,防上个测试改过没还原
        uploader.URL_CACHE_TTL = 60.0
        uploader.SELECTED_BACKEND = ''
    except ImportError:
        pass

    yield

    _persistent['active_ref'].clear()
    _persistent['ref_waiters'].clear()
    _persistent['dm_borrow_block'].clear()


@pytest.fixture
def union_bind(monkeypatch):
    """绑定 BOT 的统一 ID;返回登记一对映射的函数 ``learn(原生 ID, 统一 ID, group=False)``。"""
    from plugins.LGTBot_ElainaBot.mod import helpers, identity, state
    monkeypatch.setattr(helpers, 'get_bound_appid', lambda: 'BOT')
    monkeypatch.setattr(state, 'bind_id_type', 'union_openid')
    return lambda native, uni, group=False: identity._put(group, 'BOT', native, uni)


@pytest.fixture
def event_loop():
    """pytest-asyncio 默认 fixture override —— 每个测试一个新 loop,异步 case 之间不串 loop 状态。"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def plugin_scope(monkeypatch):
    """像主框架那样处在插件身份里:``plugin_scope(全部机器人, 允许的)`` 之后,机器人表、bot.yaml 里都只看得到允许的,去掉身份才看得到全部。"""
    import contextlib
    import contextvars
    from core.base import config as core_cfg
    scope = contextvars.ContextVar('plugin_scope', default='plugin')

    @contextlib.contextmanager
    def use_plugin_scope(value):
        token = scope.set(value)
        try:
            yield
        finally:
            scope.reset(token)

    def limit(bots: dict, allowed: list):
        class Manager:
            plugin_manager = types.SimpleNamespace(get_plugin_bots=lambda: {'LGTBot_ElainaBot': list(allowed)})
            _bots = property(lambda self: {a: b for a, b in bots.items() if scope.get() is None or a in allowed})
        stub = types.ModuleType('core.bot.manager')
        stub._bot_manager_ref = Manager()
        monkeypatch.setitem(sys.modules, 'core.bot.manager', stub)
        monkeypatch.setitem(sys.modules, 'core.plugin.bot_scope', types.SimpleNamespace(use_plugin_scope=use_plugin_scope))
        monkeypatch.setattr(core_cfg.cfg, 'get_bot_configs', lambda: [{'appid': a} for a in stub._bot_manager_ref._bots], raising=False)
        return scope
    return limit
