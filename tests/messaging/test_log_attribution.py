#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""log_attribution 的发送失败计数补丁 —— 挂点必须在框架层的回归。

引擎复用时 C++ 仍调用**旧 callbacks 模块**的回调(CLAUDE.md §5),挂在 callbacks 里的计数走不到,
所以计数挂在新旧模块都经过的 ``MessageSender._send_push`` 类级补丁上,由 ``mark_outbound`` 的
ContextVar 决定是否计数。这里测纯函数 ``_note_push_result`` 与 ContextVar 门控语义,
以及用框架真实的 MessageSender 验证 ``send_failed`` 钩子与 push 日志归类。
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from plugins.LGTBot_ElainaBot.mod.messaging import log_attribution
from plugins.LGTBot_ElainaBot.mod.stats import metrics


def _capture(monkeypatch):
    seen = []
    monkeypatch.setattr(metrics, 'record_send_failure', lambda code: seen.append(code))
    assert sys.modules.get('plugins.LGTBot_ElainaBot.mod.stats.metrics') is metrics
    return seen


def test_note_push_result_records_only_definite_failure(monkeypatch):
    seen = _capture(monkeypatch)
    log_attribution._note_push_result((False, {'message': 'x', 'code': 40034102}, {}))
    log_attribution._note_push_result((False, {'err_code': 22009}, {}))
    log_attribution._note_push_result((False, {'code': 11255, 'err_code': 40034105}, {}))
    log_attribution._note_push_result((False, 'not-a-dict', {}))          # 无错误体 → code None
    assert seen == [40034102, 22009, 40034105, None]


def test_note_push_result_ignores_success_and_mocks(monkeypatch):
    seen = _capture(monkeypatch)
    log_attribution._note_push_result((True, {'id': 'M1'}, {}))     # 成功
    log_attribution._note_push_result(MagicMock())                  # mock 形状不猜
    log_attribution._note_push_result(None)                         # 异常形状不抛
    log_attribution._note_push_result((1, {}, {}))                  # truthy 非 bool 不计
    assert seen == []


def test_mark_outbound_gates_ctxvar():
    """mark_outbound 内 ContextVar 为 True(补丁据此只计本插件出站),退出复位。"""
    cv = log_attribution._get_ctxvar()
    assert cv.get() is False
    with log_attribution.mark_outbound():
        assert cv.get() is True
    assert cv.get() is False


async def test_refused_pushes_do_not_trigger_the_error_template(monkeypatch):
    """★ 主动消息被拒:本插件的不再多发一条框架报错模板,返回值不变;其他插件的照旧发;重复注册只留一个,别的插件仍能收到失败事件。"""
    sender_mod = pytest.importorskip('core.message.sender')
    from core.message import _sender_log
    from core.module.hook import get_hook_manager
    posts, heard, hooks = [], [], get_hook_manager()
    error = {'code': 11255, 'err_code': 40034006, 'message': 'x'}

    async def refuse(self, endpoint, payload, **_kw):
        posts.append(endpoint)
        return False, error

    async def other_plugin(data):
        heard.append(data['code'])
        return data

    cfg = SimpleNamespace(get_bot_setting=lambda appid, key, default=None: default, get=lambda *a, **k: None)
    monkeypatch.setattr(sender_mod.MessageSender, 'post_json', refuse)
    monkeypatch.setattr(sender_mod, 'cfg', cfg)
    monkeypatch.setattr(_sender_log, 'cfg', cfg)
    monkeypatch.setattr(_sender_log, 'tpl', SimpleNamespace(get_raw=lambda *a: 'tpl', render_error=lambda **k: ('报错模板', None)))
    sender = sender_mod.MessageSender(SimpleNamespace(appid='1', api_base=''))
    hooks.register('send_failed', other_plugin, owner='other')
    try:
        log_attribution.register_failure_hook()
        log_attribution.register_failure_hook()
        assert len(hooks._hooks['send_failed']) == 2
        with log_attribution.mark_outbound():
            ok, data, _payload = await sender.send_to_group('G', '开局')
        assert (ok, data) == (False, error) and len(posts) == 1 and len(heard) == 1
        await sender.send_to_group('G', '别的插件')
        assert len(posts) == 3 and len(heard) == 2
    finally:
        hooks.unregister_owner('other')
        hooks.unregister_owner(log_attribution._HOOK_OWNER)


@pytest.mark.parametrize('store_raw', [True, False])
async def test_push_log_only_gains_the_plugin_name(monkeypatch, store_raw):
    """★ 本插件的主动消息写进框架日志时只多一个插件名,引用编号、平台应答与「记录原始响应」开关都照框架的来;其他插件的完全不变;重复安装只包一层。"""
    sender_mod = pytest.importorskip('core.message.sender')
    from core.message import _sender_log
    cls, kept = sender_mod.MessageSender, []
    cfg = SimpleNamespace(get_bot_setting=lambda appid, key, default=None: default, get=lambda *a, **k: store_raw if 'logging.record_raw_message' in a else None)

    async def accept(self, endpoint, payload, **_kw):
        return True, {'id': 'M1', 'ext_info': {'ref_idx': 'REFIDX_1'}}

    monkeypatch.setattr(sender_mod, 'cfg', cfg)
    monkeypatch.setattr(_sender_log, 'cfg', cfg)
    monkeypatch.setattr(cls, 'post_json', accept)
    for name in ('_emit_log', '_send_push'):        # 类级补丁常驻进程,测完还原
        monkeypatch.setattr(cls, name, getattr(cls, name))
    for flag in (log_attribution._EMIT_LOG_FLAG, log_attribution._SEND_PUSH_FLAG):
        monkeypatch.setattr(cls, flag, False, raising=False)
    monkeypatch.setattr(log_attribution, 'register_failure_hook', lambda: None)
    sender = cls(SimpleNamespace(appid='1', api_base=''))
    sender._log_service = SimpleNamespace(add_sync=lambda kind, row: kept.append((kind, row)))

    async def push(send, *args):
        await send(*args, '开局')
        kind, row = kept.pop()
        raw = json.loads(row['raw_message']) if row['raw_message'] else {}
        raw.pop('msg_seq', None)        # 每条随机
        return kind, {**row, 'raw_message': raw}

    targets = ((sender.send_to_group, 'G'), (sender.send_to_user, 'U'))
    plain = [await push(*t) for t in targets]
    assert [(r['reference_id'], bool(r['context']), bool(r['raw_message'])) for _k, r in plain] == [('REFIDX_1', store_raw, store_raw)] * 2
    log_attribution.install_once()
    once = cls._emit_log
    log_attribution.install_once()
    assert cls._emit_log is once
    assert [await push(*t) for t in targets] == plain
    with log_attribution.mark_outbound():
        ours = [await push(*t) for t in targets]
    assert ours == [(k, {**r, 'plugin_name': 'LGTBot 消息派发'}) for k, r in plain]
