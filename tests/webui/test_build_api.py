#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""编译 API 测试 —— token 生成 / 认证 / 状态码约定 / 同步等待编译结果。

build_api 顶部 import aiohttp,dev 机常无 → importorskip 守卫(同 page_users)。
真正的子进程调度(_start_build / _kill_build / get_build_state)全部
monkeypatch —— 这里只测 API 层的协议:HTTP 状态码 + JSON 形状。
"""

from __future__ import annotations

import json
import os

import pytest

from plugins.LGTBot_ElainaBot.mod import state


def _api():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.api import build as build_api
    return build_api


class _FakeReq:
    """模拟 aiohttp Request:headers / query dict + async json()。"""

    def __init__(self, token=None, body=None, json_error=False):
        self.headers = {}
        if token is not None:
            self.headers['Authorization'] = f'Bearer {token}'
        self.query = {}
        self._body = body
        self._json_error = json_error

    async def json(self):
        if self._json_error or self._body is None:
            raise ValueError('no body')
        return self._body


def _local_mode(monkeypatch, api):
    """预编译检查放行:running/selected 都是 local。"""
    monkeypatch.setattr(api.prebuilt, 'mode_info',
                        lambda: {'running': 'local', 'selected': 'local'})


def _touch_build_env(api):
    """建 build/ 目录 + build.sh(服务可用性检查要求两者都在)。"""
    build_dir = os.path.join(api.boot.PLUGIN_DIR, 'build')
    os.makedirs(build_dir, exist_ok=True)
    sh = os.path.join(api.boot.PLUGIN_DIR, 'build.sh')
    if not os.path.isfile(sh):
        with open(sh, 'w', encoding='utf-8') as f:
            f.write('#!/bin/bash\n')


def _body(resp) -> dict:
    return json.loads(resp.text)


# ─────────────────────────────────────────────────────────────────────────
# token
# ─────────────────────────────────────────────────────────────────────────

def test_token_created_lazily_and_stable(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    t1 = api.get_or_create_api_token()
    assert len(t1) == 64 and os.path.isfile(api.TOKEN_PATH)
    assert api.get_or_create_api_token() == t1          # 二次读取不轮换

    os.remove(api.TOKEN_PATH)                            # 文件删了 → 重新生成
    t2 = api.get_or_create_api_token()
    assert len(t2) == 64 and t2 != t1


def test_token_too_short_regenerated(tmp_path, monkeypatch):
    """损坏 / 过短的 token 文件视同不存在,重新生成(避免弱 token 留存)。"""
    api = _api()
    p = tmp_path / 'api_token'
    p.write_text('short\n', encoding='utf-8')
    monkeypatch.setattr(api, 'TOKEN_PATH', str(p))
    t = api.get_or_create_api_token()
    assert len(t) == 64
    assert p.read_text(encoding='utf-8').strip() == t


# ─────────────────────────────────────────────────────────────────────────
# compile:认证 / 服务可用性 / 参数
# ─────────────────────────────────────────────────────────────────────────

async def test_compile_rejects_missing_or_bad_token(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    resp = await api.compile_handler(_FakeReq(token=None))
    assert resp.status == 401 and _body(resp)['code'] == 'unauthorized'
    resp = await api.compile_handler(_FakeReq(token='wrong'))
    assert resp.status == 401 and _body(resp) == {'success': False, 'error': 'token 缺失或错误', 'code': 'unauthorized'}


async def test_compile_rejects_prebuilt_mode(tmp_path, monkeypatch):
    """引擎在用(或已选择)预编译包 → 503 服务不可用。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    for running, selected in (('prebuilt', 'prebuilt'), ('prebuilt', 'local'),
                              ('local', 'prebuilt')):
        monkeypatch.setattr(api.prebuilt, 'mode_info',
                            lambda r=running, s=selected: {'running': r, 'selected': s})
        resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'x'}))
        assert resp.status == 503 and _body(resp)['code'] == 'prebuilt_mode'
        assert '预编译' in _body(resp)['error']


async def test_compile_validates_target(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)

    resp = await api.compile_handler(_FakeReq(token=token, json_error=True))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request'      # 无 body / 缺 target
    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'a;rm -rf'}))
    assert resp.status == 400 and _body(resp)['code'] == 'bad_request'      # 非法字符
    assert 'target' in _body(resp)['error']


async def test_compile_conflict_when_already_running(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state',
                        lambda: {'running': True, 'pid': 42, 'cmd_display': 'x'})
    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'numcomb'}))
    assert resp.status == 409 and _body(resp)['code'] == 'build_running'


async def test_compile_reports_missing_build_files(tmp_path, monkeypatch):
    """★ 没有 build.sh → 503 no_build_script;有 build.sh、还没有 build/ → 409 no_build_dir;status 报告同样的状态码与错误码。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    root = tmp_path / 'plugin'
    root.mkdir()
    monkeypatch.setattr(api.boot, 'PLUGIN_DIR', str(root))
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': False})
    for expect in ((503, 'no_build_script'), (409, 'no_build_dir')):
        resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'numcomb'}))
        st = _body(await api.status_handler(_FakeReq(token=token)))
        assert (resp.status, _body(resp)['code']) == expect == (st['compile_status'], st['compile_code'])
        assert st['reason'] == _body(resp)['error']
        (root / 'build.sh').write_text('#!/bin/bash\n', encoding='utf-8')


async def test_compile_start_failure_returns_500(tmp_path, monkeypatch):
    """编译子进程起不来 → 500 start_failed,带上启动失败的说明。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': False})
    monkeypatch.setattr(api.page_build, '_start_build', lambda *a, **k: {'success': False, 'message': '启动编译进程失败'})
    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'numcomb'}))
    assert resp.status == 500 and _body(resp) == {'success': False, 'error': '启动编译进程失败', 'code': 'start_failed'}


async def test_compile_success_returns_elapsed_and_matches(tmp_path, monkeypatch):
    """成功路径:200 + 用时 + 进行中对局数;桥接层 target 原样透传 argv。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api, '_POLL_INTERVAL', 0.0)

    states = iter([
        {'running': False},                                          # 启动前检查
        {'running': True, 'pid': 7, 'cmd_display': 'x'},             # 等待第 1 轮
        {'running': False, 'returncode': 0, 'elapsed_sec': 42},      # 完成
    ])
    started = {}

    def fake_start(argv, display, kind='build', src=''):
        started['argv'], started['src'] = argv, src
        return {'success': True, 'pid': 7}

    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: next(states))
    monkeypatch.setattr(api.page_build, '_start_build', fake_start)
    state.active_matches['m1'] = {'target_id': 'g1', 'is_uid': False}
    state.active_matches['m2'] = {'target_id': 'u2', 'is_uid': True}

    resp = await api.compile_handler(
        _FakeReq(token=token, body={'target': 'LGTBot_ElainaBot'}))
    assert resp.status == 200
    data = _body(resp)
    assert data['success'] is True
    assert data['elapsed_sec'] == 42
    assert data['active_matches'] == 2
    assert started['argv'] == ['bash', 'build.sh', '-i', '-t', 'LGTBot_ElainaBot']
    assert started['src'] == 'API'


async def test_compile_new_param_reruns_cmake_configure(tmp_path, monkeypatch):
    """new=true → 不带 -i(cmake 重新配置发现新目标);缺省 / false 仍走增量。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api, '_POLL_INTERVAL', 0.0)
    started = []

    def fake_start(argv, display, kind='build', src=''):
        started.append((argv, display))
        return {'success': True, 'pid': 7}

    monkeypatch.setattr(api.page_build, '_start_build', fake_start)

    def states():
        yield {'running': False}                                     # 启动前检查
        yield {'running': False, 'returncode': 0, 'elapsed_sec': 90}  # 完成
    it = states()
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: next(it))
    resp = await api.compile_handler(
        _FakeReq(token=token, body={'target': 'newgame', 'new': True}))
    assert resp.status == 200
    assert started[-1] == (['bash', 'build.sh', '-t', 'newgame'],
                           '编译新游戏目标 newgame')      # 无 -i

    it = states()
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: next(it))
    resp = await api.compile_handler(
        _FakeReq(token=token, body={'target': 'oldgame', 'new': False}))
    assert resp.status == 200
    assert started[-1] == (['bash', 'build.sh', '-i', '-t', 'oldgame'],
                           '增量编译目标 oldgame')        # 有 -i


async def test_compile_failure_returns_500_with_log_tail(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api, '_POLL_INTERVAL', 0.0)

    states = iter([
        {'running': False},
        {'running': False, 'returncode': 2, 'elapsed_sec': 5},
    ])
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: next(states))
    monkeypatch.setattr(api.page_build, '_start_build',
                        lambda *a, **k: {'success': True, 'pid': 7})
    monkeypatch.setattr(api.page_build, '_read_log_tail',
                        lambda n=0: '\x1b[31merror: no rule to make target\x1b[0m\n')

    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'nope'}))
    assert resp.status == 500
    data = _body(resp)
    assert data['code'] == 'build_failed' and data['returncode'] == 2 and data['target'] == 'nope'
    assert '退出码 2' in data['error']
    assert data['log_tail'] == 'error: no rule to make target'   # ANSI 已剥


async def test_compile_timeout_returns_504(tmp_path, monkeypatch):
    """超时:504 且不杀进程(响应里提示可 terminate)。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api, '_WAIT_TIMEOUT', 0.0)     # 立即超时

    states = iter([{'running': False}])                # 仅启动前检查被消费
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: next(states))
    monkeypatch.setattr(api.page_build, '_start_build',
                        lambda *a, **k: {'success': True, 'pid': 7})

    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'slow'}))
    assert resp.status == 504
    assert _body(resp)['code'] == 'build_timeout' and _body(resp)['target'] == 'slow'
    assert 'terminate' in _body(resp)['error']


# ─────────────────────────────────────────────────────────────────────────
# terminate
# ─────────────────────────────────────────────────────────────────────────

async def test_terminate_requires_token(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    resp = await api.terminate_handler(_FakeReq(token=None))
    assert resp.status == 401 and _body(resp)['code'] == 'unauthorized'


async def test_terminate_conflict_when_idle(tmp_path, monkeypatch):
    """无编译可取消:409 失败 + 落 API 失败审计,且不触碰面板编译状态。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': False})
    kills = []
    monkeypatch.setattr(api.page_build, '_kill_build',
                        lambda src='': kills.append(1))
    audits = []
    monkeypatch.setattr(api.audit, 'record', lambda *a, **k: audits.append((a, k)))
    resp = await api.terminate_handler(_FakeReq(token=token))
    assert resp.status == 409
    assert _body(resp) == {'success': False, 'error': '当前没有编译在进行', 'code': 'not_building'}
    assert kills == []                              # 未触碰 kill / 面板状态
    a, kw = audits[0]
    assert a[0] == 'build' and a[1] == '终止编译'
    assert kw.get('ok') is False and kw.get('src') == 'API' 


async def test_terminate_kills_running_build(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    monkeypatch.setattr(api.page_build, 'get_build_state',
                        lambda: {'running': True, 'pid': 7, 'cmd_display': 'x'})
    seen = {}

    def fake_kill(src=''):
        seen['src'] = src
        return {'success': True, 'message': '已终止编译进程 (PID 7)'}

    monkeypatch.setattr(api.page_build, '_kill_build', fake_kill)
    resp = await api.terminate_handler(_FakeReq(token=token))
    assert resp.status == 200
    assert _body(resp)['success'] is True
    assert seen['src'] == 'API'


async def test_terminate_failure_returns_500(tmp_path, monkeypatch):
    """有编译但 kill 失败 → 500 terminate_failed。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': True, 'pid': 7, 'cmd_display': 'x'})
    monkeypatch.setattr(api.page_build, '_kill_build', lambda src='': {'success': False, 'message': '终止失败：进程不存在'})
    resp = await api.terminate_handler(_FakeReq(token=token))
    assert resp.status == 500 and _body(resp) == {'success': False, 'error': '终止失败：进程不存在', 'code': 'terminate_failed'}


# ─────────────────────────────────────────────────────────────────────────
# status:只读探测
# ─────────────────────────────────────────────────────────────────────────

async def test_status_rejects_bad_token(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    resp = await api.status_handler(_FakeReq(token=None))
    assert resp.status == 401 and _body(resp)['code'] == 'unauthorized'
    resp = await api.status_handler(_FakeReq(token='wrong'))
    assert resp.status == 401


async def test_status_reports_available_when_idle(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state',
                        lambda: {'running': False, 'finished': True,
                                 'returncode': 0, 'elapsed_sec': 42,
                                 'cmd_display': '增量编译目标 x', 'kind': 'build',
                                 'started_iso': '2026-09-09T10:00:00'})
    state.active_matches.clear()
    state.active_matches['m1'] = {'target_id': 'g1', 'is_uid': False}

    resp = await api.status_handler(_FakeReq(token=token))
    assert resp.status == 200
    data = _body(resp)
    assert data['available'] is True
    assert data['reason'] is None
    assert data['compile_status'] == 200 and data['compile_code'] is None
    assert data['building'] is False
    assert data['build']['returncode'] == 0 and data['build']['elapsed_sec'] == 42
    assert data['active_matches'] == 1


async def test_status_unavailable_while_building(tmp_path, monkeypatch):
    """正在编译 → available=false + 原因 + compile 此刻会返回的 409。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state',
                        lambda: {'running': True, 'pid': 7,
                                 'cmd_display': '增量编译目标 numcomb',
                                 'kind': 'build', 'started_iso': '2026-09-09T10:00:00'})

    resp = await api.status_handler(_FakeReq(token=token))
    assert resp.status == 200                       # 探测本身成功
    data = _body(resp)
    assert data['available'] is False
    assert data['compile_status'] == 409 and data['compile_code'] == 'build_running'
    assert '已有编译在进行' in data['reason']
    assert data['building'] is True
    assert data['build']['cmd_display'] == '增量编译目标 numcomb'


async def test_status_unavailable_in_prebuilt_mode(tmp_path, monkeypatch):
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _touch_build_env(api)
    monkeypatch.setattr(api.prebuilt, 'mode_info',
                        lambda: {'running': 'prebuilt', 'selected': 'prebuilt'})
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': False})

    data = _body(await api.status_handler(_FakeReq(token=token)))
    assert data['available'] is False
    assert data['compile_status'] == 503 and data['compile_code'] == 'prebuilt_mode'
    assert '预编译' in data['reason']
    assert data['mode']['running'] == 'prebuilt'


async def test_status_and_compile_share_one_verdict(tmp_path, monkeypatch):
    """★ status 说不可用,compile 就必须以同一个状态码拒绝 —— 两处判定同源。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state',
                        lambda: {'running': True, 'pid': 7, 'cmd_display': 'x'})

    st = _body(await api.status_handler(_FakeReq(token=token)))
    resp = await api.compile_handler(_FakeReq(token=token, body={'target': 'numcomb'}))
    assert st['available'] is False
    assert st['compile_status'] == resp.status and st['compile_code'] == _body(resp)['code']
    assert st['reason'] == _body(resp)['error']


async def test_status_does_not_touch_the_build(tmp_path, monkeypatch):
    """★ 只读:不起编译、不 kill、不落审计。"""
    api = _api()
    monkeypatch.setattr(api, 'TOKEN_PATH', str(tmp_path / 'api_token'))
    token = api.get_or_create_api_token()
    _local_mode(monkeypatch, api)
    _touch_build_env(api)
    monkeypatch.setattr(api.page_build, 'get_build_state', lambda: {'running': False})
    calls = []
    monkeypatch.setattr(api.page_build, '_start_build',
                        lambda *a, **k: calls.append('start'))
    monkeypatch.setattr(api.page_build, '_kill_build',
                        lambda *a, **k: calls.append('kill'))
    monkeypatch.setattr(api.audit, 'record', lambda *a, **k: calls.append('audit'))

    await api.status_handler(_FakeReq(token=token))
    assert calls == []
