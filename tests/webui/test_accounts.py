#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""面板子账号与公开页面测试 —— 账号与密码、登录会话与封禁、管理日志,``/sub/`` 入口逐接口的权限与审计归属,公开页面的开关、限流与缓存,子账号视图的渲染与路由覆盖。

aiohttp 是 webui 的顶层 import,dev 机可能没装 → importorskip 守卫(同 test_webui_pages)。
"""

from __future__ import annotations

import html
import json
import re

import pytest

from plugins.LGTBot_ElainaBot.mod.ops import audit


def _mods():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui import accounts, main as wm
    return accounts, wm


@pytest.fixture
def acc(tmp_path, monkeypatch):
    """账号、会话用临时 JSON,管理日志用临时库,标签按面板实际的标签栏;登录失败记录由 conftest 每个用例清空。"""
    accounts, wm = _mods()
    for attr, name in (('_accounts', 'accounts.json'), ('_sessions', 'sessions.json')):
        monkeypatch.setattr(accounts, attr, accounts._JsonFile(str(tmp_path / name), dict))
    monkeypatch.setattr(accounts, '_LOG_PATH', str(tmp_path / 'logs.db'))
    monkeypatch.setitem(accounts._wiring, 'tabs', wm._TAB_NAMES)
    monkeypatch.setattr(accounts, '_ip', lambda request: request.remote)
    return accounts


def _rows(acc, *args, **kw):
    return acc.logs(*args, **kw)[0]


@pytest.fixture
def routes(acc, monkeypatch):
    """干净的 web_pages 注册表上跑一遍 register(),子账号入口拿到真实的路由 / 动作对照。"""
    from core.plugin import web_pages
    base = web_pages.get_pages
    while getattr(base, '_lgtbot_wrapped', False):
        base = base._lgtbot_inner
    monkeypatch.setattr(web_pages, '_registry', {}, raising=False)
    monkeypatch.setattr(web_pages, '_routes', {}, raising=False)
    monkeypatch.setattr(web_pages, 'get_pages', base, raising=False)
    _accounts, wm = _mods()
    wm.register()
    yield web_pages
    wm.unregister()


class _Req:
    """只带 dispatch 用到的字段的请求替身。"""

    def __init__(self, path, method='GET', token='', query=None, body=None, origin=None, remote='1.2.3.4'):
        self.path, self.method, self.remote, self.host, self.secure = path, method, remote, 'panel.test', False
        self.query = query or {}
        self._body = body
        self.cookies = {}
        self.headers = {'Origin': origin} if origin else {}
        self._token = token

    def with_cookie(self, accounts):
        if self._token:
            self.cookies[accounts.COOKIE] = self._token
        return self

    async def json(self):
        if self._body is None:
            raise ValueError('no body')
        return self._body


async def _hit(accounts, rest, token='', **kw):
    return await accounts.sub_handler(_Req(accounts.SUB_PREFIX + rest, token=token, **kw).with_cookie(accounts))


def _body(resp):
    return json.loads(resp.text)


# ─────────────────────────────────────────────────────────────────────────
# 账号与密码
# ─────────────────────────────────────────────────────────────────────────

def test_password_hash_is_salted_and_verifies(acc):
    """同一密码两次摘要不同(加盐),核对只认原密码;存的摘要坏掉时一律不通过。"""
    a, b = acc.hash_password('secret-pw'), acc.hash_password('secret-pw')
    assert a != b and 'secret-pw' not in a
    assert acc.check_password('secret-pw', a) and acc.check_password('secret-pw', b)
    assert not acc.check_password('secret-px', a)
    for broken in ('', 'pbkdf2_sha256$1$zz$00', 'nonsense', None):
        assert not acc.check_password('secret-pw', broken)


def test_create_defaults_to_three_read_only_pages(acc):
    """★ 不给页面时默认指标面板、操作审计、用户数据(按标签栏顺序);密码随机生成,只存摘要;主管理员名下记一条创建日志,写明权限。"""
    password, err = acc.create('alice', ip='9.9.9.9')
    assert err == '' and len(password) >= 12
    stored = acc._accounts.load()['alice']
    assert stored['pages'] == ['metrics', 'audit', 'users'] and stored['restart'] is False
    assert password not in json.dumps(stored) and acc.check_password(password, stored['pw'])
    [entry] = _rows(acc)
    assert (entry['account'], entry['target'], entry['kind'], entry['ip']) == (acc.ADMIN, 'alice', 'create', '9.9.9.9')
    assert entry['detail'] == '指标面板、操作审计、用户数据'


@pytest.mark.parametrize('name', ['a', 'with space', 'x' * 17, '主管理员', 'bad/slash', '', None, 123])
def test_create_rejects_bad_names(acc, name):
    password, err = acc.create(name)
    assert password == '' and err and acc._accounts.load() == {}


def test_create_orders_pages_and_needs_at_least_one(acc):
    """页面按标签栏顺序规整、未知的丢掉;一个都不剩或格式不对时拒绝;重名拒绝。"""
    assert acc.create('bob', ['users', 'nope', 'config'], True)[1] == ''
    assert acc._accounts.load()['bob']['pages'] == ['config', 'users'] and acc._accounts.load()['bob']['restart'] is True
    for pages in ([], ['nope'], 'users', [1]):
        assert acc.create('carol', pages)[1]
    assert acc.create('bob')[1] == '账号已存在'


# ─────────────────────────────────────────────────────────────────────────
# 登录、会话与封禁
# ─────────────────────────────────────────────────────────────────────────

def test_login_session_and_logout(acc):
    """★ 登录成功给令牌,会话文件只存令牌的摘要;退出后令牌作废;登录 / 退出各记一条带 IP 的日志。"""
    password, _ = acc.create('alice')
    assert acc.login('alice', 'wrong-password', '1.1.1.1') == ('', 'wrong')
    token, err = acc.login(' alice ', password, '1.1.1.1')
    assert err == '' and token
    assert acc.session(token) == {'name': 'alice', 'pages': ['metrics', 'audit', 'users'], 'restart': False, 'created': acc._accounts.load()['alice']['created']}
    assert token not in json.dumps(acc._sessions.load())
    acc.logout(token, '1.1.1.2')
    assert acc.session(token) is None
    kinds = [(e['kind'], e['ip'], e['detail']) for e in _rows(acc, 'alice')]
    assert kinds == [('logout', '1.1.1.2', ''), ('login', '1.1.1.1', ''), ('login_fail', '1.1.1.1', '密码错误'), ('create', '', '指标面板、操作审计、用户数据')]


def test_unknown_account_and_bad_types_fail_without_logging(acc):
    acc.create('alice')
    before = acc.logs()[1]
    assert acc.login('ghost', 'whatever-pw', '1.1.1.1') == ('', 'wrong')
    assert acc.login(None, None, '1.1.1.1') == ('', 'wrong')
    assert acc.logs()[1] == before
    assert acc.session('') is None and acc.session('not-a-token') is None


def test_five_failures_ban_the_ip_for_twelve_hours(acc, monkeypatch):
    """★ 同一 IP 一天内输错 5 次就封 12 小时,封禁期间密码对了也进不去;别的 IP 不受影响;封禁过了能登录,成功后清零。"""
    password, _ = acc.create('alice')
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    for _ in range(4):
        assert acc.login('alice', 'nope-nope', '6.6.6.6')[1] == 'wrong'
    assert acc.login('alice', password, '6.6.6.6')[0]                  # 第 5 次之前成功 → 清零
    for _ in range(5):
        assert acc.login('alice', 'nope-nope', '6.6.6.6')[1] == 'wrong'
    assert acc.login('alice', password, '6.6.6.6') == ('', 'banned')
    assert acc.login('alice', password, '7.7.7.7')[0]
    now[0] += acc.BAN_S + 1
    assert acc.login('alice', password, '6.6.6.6')[0]
    assert '6.6.6.6' not in acc._FAILS


def test_old_failures_age_out_of_the_window(acc, monkeypatch):
    """一天之前的失败不算数:隔天再错 4 次仍未封。"""
    password, _ = acc.create('alice')
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    for _ in range(4):
        acc.login('alice', 'nope-nope', '6.6.6.6')
    now[0] += acc.FAIL_WINDOW + 1
    for _ in range(4):
        assert acc.login('alice', 'nope-nope', '6.6.6.6')[1] == 'wrong'
    assert acc.login('alice', password, '6.6.6.6')[0]


def test_session_slides_with_use_and_ends_after_thirty_days(acc, monkeypatch):
    """★ 会话 7 天没访问就失效;有访问就顺延 7 天,但从登录起满 30 天必须重新登录;顺延最多每小时写一次盘。"""
    password, _ = acc.create('alice')
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    day = 86400
    token = acc.login('alice', password, '1.1.1.1')[0]
    expires = lambda: next(iter(acc._sessions.load().values()))['expires']
    assert expires() == now[0] + 7 * day
    now[0] += 1800
    assert acc.session(token) and expires() == 1_000_000 + 7 * day              # 一小时内不重写
    for _ in range(3):                                                           # 每 6 天来一次,每次顺延 7 天
        now[0] += 6 * day
        assert acc.session(token) and expires() == int(now[0]) + 7 * day
    now[0] += 6 * day                                                            # 第 24 天:顺延到登录满 30 天为止
    assert acc.session(token) and expires() == 1_000_000 + 30 * day
    now[0] = 1_000_000 + 30 * day + 1
    assert acc.session(token) is None
    other = acc.login('alice', password, '1.1.1.1')[0]
    now[0] += 7 * day + 1                                                        # 7 天没有访问
    assert acc.session(other) is None


def test_last_seen_tracks_logins_and_panel_visits(acc, monkeypatch):
    """★ 上次在线记密码登录与自动登录的时刻与 IP,同一 IP 一分钟内不重写;管理日志只记密码登录(「登录成功」);还没记过的老账号取最近一次登录。"""
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    password, _ = acc.create('alice')
    acc.login('alice', password, '1.1.1.1')
    assert acc.list_accounts()[0]['last_seen'] == {'ts': 1_000_000, 'ip': '1.1.1.1'}
    now[0] += 30
    acc.mark_seen('alice', '1.1.1.1')
    assert acc.list_accounts()[0]['last_seen']['ts'] == 1_000_000
    acc.mark_seen('alice', '2.2.2.2')
    assert acc.list_accounts()[0]['last_seen'] == {'ts': 1_000_030, 'ip': '2.2.2.2'}
    now[0] += 3600
    acc.mark_seen('alice', '2.2.2.2')
    assert acc.list_accounts()[0]['last_seen']['ts'] == 1_003_630
    logins = _rows(acc, 'alice', 'login')
    assert len(logins) == 1 and logins[0]['kind_label'] == '登录成功'
    accs = dict(acc._accounts.load())
    accs['alice'] = {k: v for k, v in accs['alice'].items() if k not in ('seen', 'seen_ip')}
    acc._accounts.save(accs)
    assert acc.list_accounts()[0]['last_seen'] == {'ts': 1_000_000, 'ip': '1.1.1.1'}
    acc.mark_seen('ghost', '9.9.9.9')
    assert 'ghost' not in acc._accounts.load()


def test_sessions_per_account_are_capped(acc):
    password, _ = acc.create('alice')
    tokens = [acc.login('alice', password, '1.1.1.1')[0] for _ in range(acc.MAX_SESSIONS + 2)]
    alive = [t for t in tokens if acc.session(t)]
    assert len(alive) == acc.MAX_SESSIONS and alive == tokens[2:]


def test_password_change_keeps_this_session_only(acc):
    """★ 改密码要核对当前密码;改完当前会话继续有效,其他设备的会话作废,新密码能登录、旧的不行。"""
    password, _ = acc.create('alice')
    here, there = acc.login('alice', password, '1.1.1.1')[0], acc.login('alice', password, '2.2.2.2')[0]
    assert acc.change_password('alice', 'wrong-old', 'brand-new-pw', keep=here) == '当前密码不正确'
    assert acc.change_password('alice', password, 'short', keep=here).startswith('新密码长度')
    assert acc.change_password('alice', password, 'brand-new-pw', '1.1.1.1', keep=here) == ''
    assert acc.session(here) and acc.session(there) is None
    assert acc.login('alice', password, '3.3.3.3')[1] == 'wrong' and acc.login('alice', 'brand-new-pw', '3.3.3.3')[0]
    assert _rows(acc, 'alice', 'password')[0]['ip'] == '1.1.1.1'


def test_admin_reset_update_and_delete(acc):
    """★ 重置密码(随机或主管理员填写)后旧会话全部作废;改权限立即生效、写明改后的权限(重启也算),没变化不记日志;删除后会话作废,它自己的日志随之删除,主管理员那边留着删除记录。"""
    password, _ = acc.create('alice')
    token = acc.login('alice', password, '1.1.1.1')[0]
    assert acc.update('alice', ['users', 'logs'], True) == ''
    assert acc.session(token)['pages'] == ['logs', 'users'] and acc.session(token)['restart'] is True
    assert _rows(acc, kind='update')[0]['detail'] == '消息日志、用户数据、重启'
    n = acc.logs()[1]
    assert acc.update('alice', ['logs', 'users'], True) == '' and acc.logs()[1] == n
    assert acc.update('alice', [], True) and acc.update('ghost', ['users'], False) == '账号不存在'
    new, err = acc.reset('alice')
    assert err == '' and new != password and acc.session(token) is None
    assert acc.login('alice', new, '1.1.1.1')[0]
    assert acc.reset('alice', 'short')[1].startswith('密码长度')
    assert acc.reset('alice', 'chosen-by-admin') == ('chosen-by-admin', '')
    assert [e['detail'] for e in _rows(acc, kind='reset')] == ['指定新密码', '随机生成新密码']
    token = acc.login('alice', 'chosen-by-admin', '1.1.1.1')[0]
    assert acc.delete('alice') == '' and acc.session(token) is None
    rows = _rows(acc)
    assert not any(e['account'] == 'alice' for e in rows) and rows[0]['kind'] == 'delete'
    assert acc.delete('alice') == '账号不存在'


def test_logs_keep_a_year_and_page_newest_first(acc, monkeypatch):
    """★ 管理日志保留一年:写入新记录时删掉一年前的;按页取,新的在前,总条数单独给。"""
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    for i in range(3):
        acc._log('alice', 'login', f'10.1.0.{i}')
    now[0] += acc.RETENTION_DAYS * 86400 + 1
    for i in range(60):
        acc._log('alice', 'login', f'10.0.0.{i}')
    page1, total = acc.logs('alice', offset=0)
    page2, _ = acc.logs('alice', offset=acc.PAGE_SIZE)
    assert total == 60 and len(page1) == acc.PAGE_SIZE and len(page2) == 10
    assert page1[0]['ip'] == '10.0.0.59' and page2[-1]['ip'] == '10.0.0.0'


def test_own_logs_hide_ips_and_reasons(acc, monkeypatch):
    """★ 子账号自己的日志都不带 IP;登录、登录失败、改密码、重置不带说明,创建与改权限只列当时持有的权限;同名账号删掉重建后,旧账号的记录不出现。"""
    now = [1000]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    acc.create('bob', ip='8.8.8.8')
    acc.delete('bob', ip='8.8.8.8')
    now[0] = 2000
    password, _ = acc.create('bob', ['users'], ip='8.8.8.8')
    acc.login('bob', 'nope-nope', '5.5.5.5')
    token = acc.login('bob', password, '5.5.5.5')[0]
    acc.update('bob', ['users', 'audit'], True, ip='8.8.8.8')
    acc.change_password('bob', password, 'another-pass', '5.5.5.5', keep=token)
    acc.reset('bob', ip='8.8.8.8')
    rows, total = acc.own_logs('bob', acc._accounts.load()['bob']['created'])
    assert total == 6 and {r['ip'] for r in rows} == {''}
    assert [(r['kind'], r['detail']) for r in rows] == [('reset', ''), ('password', ''), ('update', '操作审计、用户数据、重启'), ('login', ''),
                                                        ('login_fail', ''), ('create', '用户数据')]


def test_removed_permissions_drop_out_of_own_logs(acc):
    """日志里认不出的权限(已不存在的标签或权限)不再列出,其余照常。"""
    acc.create('bob', ['users'])
    acc._log(acc.ADMIN, 'update', '', '', 'bob', ['users', 'password', 'restart'])
    assert acc.own_logs('bob')[0][0]['detail'] == '用户数据、重启'


def test_log_filters_and_search(acc):
    acc.create('alice', ip='1.0.0.1')
    acc.create('bob', ip='1.0.0.2')
    acc._log('bob', 'login_fail', '2.2.2.2', '密码错误')
    assert {e['target'] for e in _rows(acc, 'bob')} == {'bob'}
    assert [e['kind'] for e in _rows(acc, kind='create')] == ['create', 'create']
    assert [e['account'] for e in _rows(acc, q='2.2.2')] == ['bob']
    assert [e['target'] for e in _rows(acc, q='ALICE')] == ['alice']
    assert [e['kind'] for e in _rows(acc, q='失败')] == ['login_fail']
    assert acc.logs(q='%')[1] == 0 and acc.logs(q='_')[1] == 0
    assert acc.log_accounts() == [acc.ADMIN, 'alice', 'bob']


def test_ip_follows_the_framework_forwarded_setting(monkeypatch):
    """★ 来访 IP 跟主框架登录同一规则:配置开了 trust_forwarded_headers(反向代理)取 X-Forwarded-For 第一段,否则取直连地址。"""
    accounts, _wm = _mods()
    fw_auth = pytest.importorskip('web.auth')

    class _Transport:
        def get_extra_info(self, name):
            return ('10.0.0.9', 5000)

    class _R:
        headers = {'X-Forwarded-For': '203.0.113.7, 10.0.0.1'}
        transport = _Transport()
        remote = '10.0.0.9'

    monkeypatch.setattr(fw_auth, '_trust_forwarded', lambda: True)
    assert accounts._ip(_R()) == '203.0.113.7'
    monkeypatch.setattr(fw_auth, '_trust_forwarded', lambda: False)
    assert accounts._ip(_R()) == '10.0.0.9'


# ─────────────────────────────────────────────────────────────────────────
# /sub/ 入口
# ─────────────────────────────────────────────────────────────────────────

def _login(acc, pages=None, restart=False, name='alice'):
    password, _ = acc.create(name, pages, restart)
    return acc.login(name, password, '1.2.3.4')[0]


async def test_login_endpoint_sets_a_strict_cookie(acc, routes):
    """★ 登录成功下发 HttpOnly + SameSite=Strict 的会话 Cookie,只在子账号入口下生效;失败给统一的错误;跨站登录直接拒绝。"""
    password, _ = acc.create('alice')
    resp = await _hit(acc, 'login', method='POST', body={'name': 'alice', 'password': 'nope-nope'})
    assert resp.status == 401 and _body(resp)['message'] == '账号或密码错误'
    resp = await _hit(acc, 'login', method='POST', body={'name': 'alice', 'password': password}, origin='https://evil.test')
    assert resp.status == 403
    resp = await _hit(acc, 'login', method='POST', body={'name': 'alice', 'password': password})
    morsel = resp.cookies[acc.COOKIE]
    assert resp.status == 200 and acc.session(morsel.value)['name'] == 'alice'
    assert morsel['httponly'] and morsel['samesite'] == 'Strict' and morsel['path'] == acc.SUB_PREFIX


async def test_login_endpoint_reports_the_ban(acc, routes):
    acc.create('alice')
    for _ in range(acc.MAX_FAILS):
        await _hit(acc, 'login', method='POST', body={'name': 'alice', 'password': 'nope-nope'})
    resp = await _hit(acc, 'login', method='POST', body={'name': 'alice', 'password': 'nope-nope'})
    assert resp.status == 429


async def test_panel_shows_login_until_signed_in_as_the_linked_account(acc, routes):
    """没登录 / 链接指定了别的账号 → 登录页;登录后是只含自己标签的面板。"""
    token = _login(acc)
    page = (await _hit(acc, 'panel', query={'u': 'alice'})).text
    assert 'id="login-form"' in page and '__SUB_BASE__' not in page
    page = (await _hit(acc, 'panel', token=token, query={'u': 'alice'})).text
    assert 'id="panel-view"' in page and 'data-tab="audit"' in page and 'data-tab="config"' not in page
    assert 'id="login-form"' in (await _hit(acc, 'panel', token=token, query={'u': 'bob'})).text
    resp = await _hit(acc, '', token=token)
    assert resp.headers['Cache-Control'] == 'no-store' and 'id="panel-view"' in resp.text


async def test_opening_the_panel_counts_as_online(acc, routes, monkeypatch):
    """带着有效会话打开 / 刷新面板就记上次在线;接口请求与只拿到登录页的不算。"""
    now = [1_000_000.0]
    monkeypatch.setattr(acc, '_now', lambda: now[0])
    token = _login(acc)
    now[0] += 120
    await _hit(acc, 'me', token=token, remote='5.6.7.8')
    assert acc.list_accounts()[0]['last_seen'] == {'ts': 1_000_000, 'ip': '1.2.3.4'}
    await _hit(acc, 'panel', token=token, query={'u': 'bob'}, remote='5.6.7.8')
    assert acc.list_accounts()[0]['last_seen']['ip'] == '1.2.3.4'
    await _hit(acc, 'panel', token=token, remote='5.6.7.8')
    assert acc.list_accounts()[0]['last_seen'] == {'ts': 1_000_120, 'ip': '5.6.7.8'}


async def test_requests_without_a_session_get_401(acc, routes):
    for rest in ('me', 'audit/list', 'action/__lgtbot_metrics_refresh', 'logout'):
        assert (await _hit(acc, rest)).status == 401
    assert (await _hit(acc, 'audit/list', token='forged')).status == 401


async def test_routes_follow_tab_permissions(acc, routes, monkeypatch):
    """★ 有权限的标签的路由原样转发(操作者设成子账号);没权限 403;页面设置、子账号管理、消息 API 的 Token 与模拟发送、免登录的外部 API 一律 404。"""
    _a, wm = _mods()
    seen = []

    def stub(name):
        async def handler(request):
            seen.append((name, audit.ACTOR.get()))
            from aiohttp import web
            return web.json_response({'success': True})
        return handler

    for key in (('GET', wm._AUDIT_LIST_ROUTE), ('GET', wm._BACKUP_DELETE_ROUTE), ('GET', wm._RESTART_PANEL_ROUTE)):
        routes._routes[key]['handler'] = stub(key[1])
    token = _login(acc)
    assert (await _hit(acc, 'audit/list', token=token)).status == 200
    assert seen == [(wm._AUDIT_LIST_ROUTE, 'alice')] and audit.ACTOR.get() == ''
    assert (await _hit(acc, 'backup/delete', token=token)).status == 403
    assert (await _hit(acc, 'panel-restart', token=token)).status == 403
    for method, rest in (('POST', 'settings'), ('GET', 'accounts'), ('GET', 'message/settings'), ('POST', 'message/simulate'), ('POST', 'restart'),
                         ('POST', 'planned-restart'), ('POST', 'message'), ('GET', 'nope'), ('GET', 'sub/audit/list')):
        assert (await _hit(acc, rest, token=token, method=method)).status == 404, rest
    token = _login(acc, ['backup'], restart=True, name='bob')
    assert (await _hit(acc, 'backup/delete', token=token)).status == 200
    assert (await _hit(acc, 'panel-restart', token=token)).status == 200
    assert (await _hit(acc, 'audit/list', token=token)).status == 403


async def test_actions_follow_tab_permissions(acc, routes, monkeypatch):
    """隐藏动作同样按标签:有权限的执行 provider,没权限 403;编译 API 的 Token 只给主管理员(它也能调重启 API)。"""
    _a, wm = _mods()
    calls = []
    monkeypatch.setitem(acc._wiring['actions'], wm._METRICS_REFRESH_KEY, lambda: calls.append(audit.ACTOR.get()) or '<pre id="result">{}</pre>')
    token = _login(acc)
    resp = await _hit(acc, f'action/{wm._METRICS_REFRESH_KEY}', token=token)
    assert resp.status == 200 and resp.text == '<pre id="result">{}</pre>' and calls == ['alice']
    assert (await _hit(acc, f'action/{wm._DASH_MATCHES_KEY}', token=token)).status == 403
    assert (await _hit(acc, f'action/{wm._BUILD_API_TOKEN_KEY}', token=token)).status == 404
    assert (await _hit(acc, 'action/__nope', token=token)).status == 404


async def test_permission_changes_apply_to_the_next_request(acc, routes):
    """主管理员改了权限,子账号下一次请求就按新权限判。"""
    _a, wm = _mods()
    token = _login(acc)
    assert (await _hit(acc, f'action/{wm._DASH_MATCHES_KEY}', token=token)).status == 403
    acc.update('alice', ['dashboard'], False)
    assert (await _hit(acc, f'action/{wm._DASH_MATCHES_KEY}', token=token)).status == 200


async def test_cross_site_writes_are_rejected(acc, routes):
    token = _login(acc)
    resp = await _hit(acc, 'password', token=token, method='POST', body={'old': 'x', 'new': 'y'}, origin='https://evil.test')
    assert resp.status == 403
    resp = await _hit(acc, 'password', token=token, method='POST', body={'old': 'x', 'new': 'yyyyyyyy'}, origin='http://panel.test')
    assert resp.status == 400 and _body(resp)['message'] == '当前密码不正确'


async def test_sub_panel_actions_are_audited_as_the_sub_account(acc, routes, tmp_path, monkeypatch):
    """★ 子账号的面板操作记成「子账号」来源并写明是哪个子账号;同样的操作由主管理员做仍是「面板」。"""
    _a, wm = _mods()
    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path / 'audit'))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit' / 'audit.db'))

    async def handler(request):
        from aiohttp import web
        audit.record('titles', '保存头衔', src=audit.SRC_PANEL)
        return web.json_response({'success': True})

    routes._routes[('POST', wm._TITLES_SAVE_ROUTE)]['handler'] = handler
    token = _login(acc, ['titles'])
    assert (await _hit(acc, 'titles/save', token=token, method='POST')).status == 200
    await handler(None)
    rows = audit.get_entries()
    assert [(e['src'], e.get('actor', '')) for e in rows] == [(audit.SRC_PANEL, ''), (audit.SRC_SUB, 'alice')]
    assert audit.list_actors() == ['alice']


async def test_me_password_and_logout_endpoints(acc, routes):
    """账号信息只给自己的(日志不带 IP);改密码后旧会话外的登录失效;退出后会话作废、Cookie 清掉。"""
    password, _ = acc.create('alice', ip='8.8.8.8')
    token = acc.login('alice', password, '1.2.3.4')[0]
    other = acc.login('alice', password, '4.4.4.4')[0]
    d = _body(await _hit(acc, 'me', token=token))
    assert d['account']['name'] == 'alice' and 'pw' not in d['account'] and (d['critical'], d['risky'], d['readonly']) == (list(acc.CRITICAL_PAGES), list(acc.RISKY_PAGES), list(acc.READONLY_PAGES))
    assert d['total'] == 3 and {e['ip'] for e in d['logs']} == {''} and d['page'] == 1
    resp = await _hit(acc, 'password', token=token, method='POST', body={'old': password, 'new': 'another-pass'})
    assert resp.status == 200 and acc.session(token) and acc.session(other) is None
    resp = await _hit(acc, 'logout', token=token, method='POST')
    assert resp.status == 200 and acc.session(token) is None and resp.cookies[acc.COOKIE].value == ''


async def test_admin_handlers_manage_accounts(acc, routes):
    """主管理员接口:新建回包带一次性密码与高风险标签;未知操作与缺账号 400;日志接口给筛选项、总条数与保留天数,页码不对按第一页。"""
    _a, wm = _mods()
    handler = routes._routes[('POST', wm._ACCOUNTS_ROUTE)]['handler']
    d = _body(await handler(_Req(wm._ACCOUNTS_ROUTE, 'POST', body={'op': 'create', 'name': 'alice', 'pages': ['users'], 'restart': True})))
    assert d['success'] and acc.check_password(d['password'], acc._accounts.load()['alice']['pw'])
    assert [a['name'] for a in d['accounts']] == ['alice'] and d['accounts'][0]['pages'] == ['users'] and 'pw' not in d['accounts'][0]
    assert (await handler(_Req(wm._ACCOUNTS_ROUTE, 'POST', body={'op': 'drop', 'name': 'alice'}))).status == 400
    assert (await handler(_Req(wm._ACCOUNTS_ROUTE, 'POST', body={'op': 'delete'}))).status == 400
    d = _body(await handler(_Req(wm._ACCOUNTS_ROUTE, 'POST', body={'op': 'reset', 'name': 'alice', 'password': ' set-by-admin '})))
    assert d['password'] == 'set-by-admin'
    logs = _body(await routes._routes[('GET', wm._ACCOUNTS_LOGS_ROUTE)]['handler'](_Req(wm._ACCOUNTS_LOGS_ROUTE, query={'kind': 'reset', 'page': 'x'})))
    assert [e['kind'] for e in logs['logs']] == ['reset'] and logs['accounts'] == [acc.ADMIN, 'alice'] and logs['kinds']['reset'] == '重置密码'
    assert (logs['total'], logs['page'], logs['retention_days']) == (1, 1, acc.RETENTION_DAYS) and (d['critical'], d['risky'], d['readonly']) == (list(acc.CRITICAL_PAGES), list(acc.RISKY_PAGES), list(acc.READONLY_PAGES))


# ─────────────────────────────────────────────────────────────────────────
# 公开页面
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def pub(acc, routes, tmp_path, monkeypatch):
    """公开页面开关用临时 JSON,缓存每个用例清空。"""
    monkeypatch.setattr(acc, '_public', acc._JsonFile(str(tmp_path / 'public.json'), dict))
    acc._public_cache.clear()
    return acc


async def _visit(acc, rest, remote='5.5.5.5'):
    return await acc.public_handler(_Req(acc.PUBLIC_PREFIX + rest, remote=remote))


def _fragment(resp):
    return json.loads(html.unescape(re.search(r'<pre id="result">(.*)</pre>', resp.text, re.S).group(1)))


async def test_public_page_is_off_until_enabled(pub):
    """★ 公开页面默认关闭,链接给「未开启」提示页;开启后只拼指标面板,没有设置与重启按钮,接口改到公开入口,运行指标不带服务器路径;开关各记一条管理日志,重复开关不记。"""
    resp = await _visit(pub, 'panel')
    assert resp.status == 404 and '公开页面未开启' in resp.text and 'id="panel-view"' not in resp.text
    pub.set_public(True, '9.9.9.9')
    pub.set_public(True, '9.9.9.9')
    page = (await _visit(pub, 'panel')).text
    assert re.findall(r'<button class="tab[^"]*" data-tab="(\w+)"', page) == ['metrics'] and 'class="sub-view public-view"' in page
    assert json.loads(re.search(r'<script id="panel-view" type="application/json">(.*?)</script>', page).group(1)) == {'public': True}
    assert re.search(r'<button id="settings-btn"[^>]*\shidden>', page) and len(re.findall(r'<button id="(?:planned-)?restart-btn"[^>]*\shidden>', page)) == 2
    assert f"'{pub.PUBLIC_PREFIX}action/'" in page and "'/api/web-pages/'" not in page and "'/api/ext/lgtbot/accounts'" not in page
    data = json.loads(re.search(r'<script id="metrics-data" type="application/json">(.*?)</script>', page).group(1))
    assert data['runtime']['metrics_path'] == '' and (await _visit(pub, '')).status == 200
    pub.set_public(False)
    assert (await _visit(pub, 'panel')).status == 404
    assert [(e['detail'], e['ip']) for e in _rows(pub, kind='public')] == [('关闭', ''), ('开启', '9.9.9.9')]


def _links(page):
    return [(html.unescape(url), name) for url, name in re.findall(r'<a class="link-btn" href="([^"]*)"[^>]*><svg.*?</svg>(.*?)</a>', page)]


async def test_link_buttons_only_on_the_public_page_and_its_closed_notice(pub, monkeypatch):
    """★ 公开页面与「未开启」提示页带添加机器人(绑定机器人的邀请链接)、官方群聊、问题反馈三个链接;访问过于频繁的提示页、主管理员、子账号与登录页都没有。"""
    from plugins.LGTBot_ElainaBot.mod import helpers
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    _a, wm = _mods()
    monkeypatch.setattr(helpers, 'get_bound_appid', lambda: '102')
    monkeypatch.setattr(helpers, 'get_bot_uin', lambda appid='': '3889' if appid == '102' else '')
    (group, feedback), = buttons.build_support_buttons()
    expected = [('https://qun.qq.com/qunpro/robot/qunshare?robot_uin=3889&robot_appid=102&biz_type=0', '添加机器人'), (group['link'], '官方群聊'), (feedback['link'], '问题反馈')]
    assert buttons.build_dm_warning_buttons()[0][0]['link'] == expected[0][0]
    assert _links((await _visit(pub, 'panel')).text) == expected
    pub.set_public(True)
    assert _links((await _visit(pub, 'panel')).text) == expected
    pub._PUBLIC_HITS['5.5.5.5'] = [pub._now()] * pub.PUBLIC_MAX
    busy = await _visit(pub, 'panel')
    assert busy.status == 429 and not _links(busy.text)
    for page in (wm._render_html(), wm._render_html({'name': 'alice', 'pages': ['metrics'], 'restart': True}), wm._render_login()):
        assert not _links(page) and '__PUBLIC_LINKS__' not in page


async def test_public_requests_are_rate_limited_per_ip(pub, monkeypatch):
    """★ 同一 IP 一分钟最多 20 次请求,超出给 429:页面是提示页,刷新动作是带原因的片段;别的 IP 不受影响;过一分钟恢复。"""
    _a, wm = _mods()
    now = [1_000_000.0]
    monkeypatch.setattr(pub, '_now', lambda: now[0])
    pub.set_public(True)
    for _ in range(pub.PUBLIC_MAX):
        assert (await _visit(pub, 'panel')).status == 200
    resp = await _visit(pub, 'panel')
    assert resp.status == 429 and '访问过于频繁，请稍后再试' in resp.text
    resp = await _visit(pub, f'action/{wm._METRICS_REFRESH_KEY}')
    assert resp.status == 429 and _fragment(resp)['message'] == '访问过于频繁，请稍后再试'
    assert (await _visit(pub, 'panel', remote='6.6.6.6')).status == 200
    now[0] += pub.PUBLIC_WINDOW
    assert (await _visit(pub, 'panel')).status == 200


async def test_public_serves_open_tab_actions_from_a_shared_cache(pub, routes, monkeypatch):
    """★ 公开入口只给开放标签的隐藏动作(公开版,不带服务器路径),别的动作与面板路由 404,也不接写请求;结果缓存一分钟,不同访客共用一份。"""
    _a, wm = _mods()
    now = [1_000_000.0]
    monkeypatch.setattr(pub, '_now', lambda: now[0])
    pub.set_public(True)
    d = _fragment(await _visit(pub, f'action/{wm._METRICS_REFRESH_KEY}'))
    assert d['success'] and d['runtime']['metrics_path'] == ''
    calls = []
    monkeypatch.setitem(pub._wiring['public_actions'], wm._METRICS_REFRESH_KEY, lambda: calls.append(1) or '<pre id="result">{}</pre>')
    pub._public_cache.clear()
    for ip in ('1.1.1.1', '2.2.2.2'):
        assert (await _visit(pub, f'action/{wm._METRICS_REFRESH_KEY}', remote=ip)).text == '<pre id="result">{}</pre>'
    assert len(calls) == 1
    now[0] += pub.PUBLIC_CACHE_S
    await _visit(pub, f'action/{wm._METRICS_REFRESH_KEY}')
    assert len(calls) == 2
    for rest in (f'action/{wm._DASH_MATCHES_KEY}', 'action/__nope', 'audit/list', 'accounts/public', 'sub/panel'):
        assert (await _visit(pub, rest)).status == 404, rest
    assert routes.match_route('POST', pub.PUBLIC_PREFIX + 'panel') is None and routes.match_route('GET', pub.PUBLIC_PREFIX + 'panel')['handler'] is pub.public_handler


async def test_admin_switches_the_public_page(pub, routes):
    """主管理员接口给开关状态、链接与访问限制,POST 开关并记管理日志;格式不对 400;子账号经自己的入口碰不到这个接口。"""
    _a, wm = _mods()
    handler = routes._routes[('GET', wm._PUBLIC_SETTINGS_ROUTE)]['handler']
    d = _body(await handler(_Req(wm._PUBLIC_SETTINGS_ROUTE)))
    assert (d['enabled'], d['path'], d['pages'], d['limit'], d['cache']) == (False, pub.PUBLIC_PREFIX + 'panel', ['metrics'], pub.PUBLIC_MAX, pub.PUBLIC_CACHE_S)
    handler = routes._routes[('POST', wm._PUBLIC_SETTINGS_ROUTE)]['handler']
    d = _body(await handler(_Req(wm._PUBLIC_SETTINGS_ROUTE, 'POST', body={'enabled': True}, remote='7.7.7.7')))
    assert d['enabled'] is True and pub.public_enabled() and _rows(pub, kind='public')[0]['ip'] == '7.7.7.7'
    assert (await handler(_Req(wm._PUBLIC_SETTINGS_ROUTE, 'POST', body={'enabled': 'no'}))).status == 400
    token = _login(pub, ['metrics', 'logs', 'audit', 'users', 'dashboard', 'config'])
    assert (await _hit(pub, 'accounts/public', token=token, method='POST', body={'enabled': False})).status == 404
    assert pub.public_enabled()


# ─────────────────────────────────────────────────────────────────────────
# 子账号视图渲染与路由覆盖
# ─────────────────────────────────────────────────────────────────────────

def test_sub_view_renders_only_allowed_tabs(acc, monkeypatch):
    """★ 子账号面板只有有权限的标签,第一个设为当前;没权限的标签不取数据,样式照样全拼;脚本里的接口与隐藏动作改到子账号入口,不会叠出两层;没有重启权限时两个重启按钮隐藏;主题另存、默认浅色。"""
    _a, wm = _mods()
    monkeypatch.setattr(wm.page_config, 'get_data', lambda: pytest.fail('渲染了没有权限的标签的数据'))
    html = wm._render_html({'name': 'alice', 'pages': ['metrics', 'audit', 'users'], 'restart': False, 'created': 0})
    assert re.findall(r'<button class="tab[^"]*" data-tab="(\w+)"', html) == ['metrics', 'audit', 'users']
    assert '<button class="tab active" data-tab="metrics">' in html and '<div id="tab-metrics" class="tab-pane active">' in html
    assert 'id="config-data"' not in html and 'id="metrics-data"' in html
    assert f"'{accounts_prefix()}audit/list'" in html and "'/api/ext/lgtbot/audit/list'" not in html
    assert f"'{accounts_prefix()}action/'" in html and "'/api/web-pages/'" not in html and '/sub/sub/' not in html
    assert len(re.findall(r'<button id="(?:planned-)?restart-btn"[^>]*\shidden>', html)) == 2
    view = json.loads(re.search(r'<script id="panel-view" type="application/json">(.*?)</script>', html).group(1))
    assert view == {'name': 'alice', 'restart': False} and 'class="sub-view"' in html and not re.search(r'<button id="settings-btn"[^>]*\shidden>', html)
    assert wm.page_dashboard.TAB_CSS in html and wm.page_config.TAB_CSS in html                # 样式不含数据,各标签互相借用,全部拼上
    assert "localStorage.getItem('lgtbot-sub-theme') || 'light'" in html
    html = wm._render_html({'name': 'bob', 'pages': ['users'], 'restart': True, 'created': 0})
    assert not re.search(r'<button id="(?:planned-)?restart-btn"[^>]*\shidden>', html)


def accounts_prefix():
    accounts, _wm = _mods()
    return accounts.SUB_PREFIX


def test_admin_view_keeps_every_tab_and_original_routes():
    _a, wm = _mods()
    html = wm._render_html()
    assert tuple(re.findall(r'<button class="tab[^"]*" data-tab="(\w+)"', html)) == wm._TAB_IDS
    assert "'/api/ext/lgtbot/audit/list'" in html and '/api/ext/lgtbot/sub/audit' not in html
    assert '<script id="panel-view" type="application/json">null</script>' in html
    assert "localStorage.getItem('lgtbot-page-theme') || 'auto'" in html
    assert not re.search(r'<button id="(?:planned-)?restart-btn"[^>]*\shidden>', html)


def test_player_text_in_tab_data_is_not_replaced(acc, monkeypatch):
    """★ 数据最后才填:玩家写进数据的占位符字样原样保留,不会被换成脚本或别的内容。"""
    _a, wm = _mods()
    monkeypatch.setattr(wm.page_audit, 'get_data', lambda: json.dumps({'note': '__PAGE_JS__ __TAB_PANES__ __SUB_BASE__'}))
    html = wm._render_html()
    data = re.search(r'<script id="audit-data" type="application/json">(.*?)</script>', html).group(1)
    assert json.loads(data) == {'note': '__PAGE_JS__ __TAB_PANES__ __SUB_BASE__'}


def test_every_panel_route_and_action_belongs_to_a_tab_or_the_admin(routes):
    """★ 新加的面板路由 / 隐藏动作必须归到某个标签(或明确只给主管理员),否则子账号用不了也没人发现;对照里的标签都真实存在;公开页面的隐藏动作都属于开放的标签。"""
    accounts, wm = _mods()
    admin_routes = {wm._SETTINGS_ROUTE, wm._ACCOUNTS_ROUTE, wm._ACCOUNTS_LOGS_ROUTE, wm._PUBLIC_SETTINGS_ROUTE, wm._MSG_API_SETTINGS_ROUTE, wm._MSG_API_SIMULATE_ROUTE}
    panel = {path for (method, path), info in routes._routes.items() if info['auth']}
    assert panel - admin_routes == set(wm._SUB_ROUTE_TABS)
    keys = set(routes._registry) - {wm.PAGE_KEY}
    assert keys - {wm._BUILD_API_TOKEN_KEY} == set(accounts._wiring['action_tabs'])
    tabs = set(wm._TAB_IDS) | {'restart'}
    assert set(wm._SUB_ROUTE_TABS.values()) <= tabs and set(accounts._wiring['action_tabs'].values()) <= tabs
    assert {accounts._wiring['action_tabs'][k] for k in accounts._wiring['public_actions']} <= set(accounts.PUBLIC_PAGES)
