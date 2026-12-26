#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""webui 各 page 的**数据组装 + action 端点**测试(page_audit / page_metrics /
page_logs)+ webui/main.py 的注册与惰性 HTML 契约。

  1. fragment 协议 —— action 端点统一返回 ``<pre id="result">JSON</pre>``,
     前端按这个形状解析;返回体一旦漏了 success / 少个字段,页面只会空白,没有任何报错。
  2. ``get_data()`` 的 ``</script>`` 转义 —— 数据里出现该串会当场截断外层
     ``<script>`` 标签,整个面板 JS 崩掉(日志正文完全是用户可控内容)。
  3. register / unregister 对称性 —— 新增端点忘了登记进 ``_HIDDEN_KEYS`` 会
     漏进侧边栏;忘了 unregister_route 会在插件卸载后留下野路由。
  4. 页面设置 —— 隐藏标签的保存校验、读回与容错,仪表盘不能隐藏,修改不记审计。

aiohttp 是 webui 的顶层 import,dev 机可能没装 → importorskip 守卫(同 test_build_api)。
"""

from __future__ import annotations

import json
import re

import pytest

from plugins.LGTBot_ElainaBot.mod.ops import audit


def _pages():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import (audit as page_audit, logs as page_logs,
                                                          metrics as page_metrics)
    return page_audit, page_metrics, page_logs


def _fragment_payload(html: str) -> dict:
    """按前端的方式解析 ``<pre id="result">…</pre>`` fragment。"""
    m = re.fullmatch(r'<pre id="result">(.*)</pre>', html, re.S)
    assert m, f'不是合法 fragment: {html[:120]!r}'
    import html as _html
    return json.loads(_html.unescape(m.group(1)))


# ─────────────────────────────────────────────────────────────────────────
# page_audit —— 只读展示层
# ─────────────────────────────────────────────────────────────────────────

def test_audit_payload_mirrors_module_state(tmp_path, monkeypatch):
    """payload 的计数 / 条目 / 类别都取自 audit 模块单一真相源。"""
    page_audit, _m, _l = _pages()
    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit.db'))
    audit.record('build', '增量编译', '目标 X', src=audit.SRC_API)
    audit.record('restart', '重启 LGTBot', '', ok=False, src=audit.SRC_CMD)

    p = page_audit._payload()
    assert p['count'] == 2 and p['total'] == 2 and p['page'] == 1 and p['page_size'] == audit.PAGE_SIZE
    assert p['sources'] == list(audit.SOURCES) and p['actors'] == []
    assert p['retention_days'] == audit.RETENTION_DAYS
    assert p['size_bytes'] > 0 and p['oldest_ts'] is not None
    # 新 → 旧
    assert [e['action'] for e in p['entries']] == ['重启 LGTBot', '增量编译']
    assert p['entries'][0]['ok'] is False and p['entries'][0]['src'] == audit.SRC_CMD
    # 类别映射随 payload 下发,前端据此渲染徽标 —— 必须覆盖 CATEGORIES 全量
    assert set(p['categories']) == set(audit.CATEGORIES)
    assert p['categories']['build'] == {'icon': audit.CATEGORIES['build'][0],
                                       'label': audit.CATEGORIES['build'][1]}


def test_audit_payload_settles_a_finished_build_first(tmp_path, monkeypatch):
    """★ 编译结果在读编译状态时才落定 —— 审计页刷新先读一次,刚跑完的编译不会一直停在「等待中」。"""
    page_audit, _m, _l = _pages()
    from plugins.LGTBot_ElainaBot.mod.webui.pages import build as page_build
    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit.db'))
    rid = audit.record('build', '完整编译', '已启动 (PID 7)', pending=True)
    monkeypatch.setattr(page_build, 'get_build_state',
                        lambda: audit.finish(rid, True, '编译成功 (PID 7)'))
    (e,) = page_audit._payload()['entries']
    assert 'pending' not in e and e['detail'] == '编译成功 (PID 7)'


class _Query:
    def __init__(self, **query):
        self.query = query


async def test_audit_list_handler_filters_and_pages(tmp_path, monkeypatch):
    """★ 查询接口:各维度逗号分隔多选,换页取对应的一页,页码超过末页取末页,页码不是正整数回 400;空库也是合法 payload。"""
    page_audit, _m, _l = _pages()
    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit.db'))
    monkeypatch.setattr(audit, 'PAGE_SIZE', 2)
    body = json.loads((await page_audit.list_handler(_Query())).text)
    assert body['success'] is True and body['entries'] == [] and body['total'] == 0 and body['page'] == 1
    clock = iter(range(1765000000, 1765000100))
    monkeypatch.setattr(audit.time, 'time', lambda: float(next(clock)))
    for i in range(5):
        audit.record('build' if i % 2 else 'backup', f'a{i}', ok=bool(i % 3), src=audit.SRC_API if i < 2 else audit.SRC_AUTO)
    body = json.loads((await page_audit.list_handler(_Query(page='2'))).text)
    assert [e['action'] for e in body['entries']] == ['a2', 'a1'] and body['total'] == 5 and body['count'] == 5
    body = json.loads((await page_audit.list_handler(_Query(cat='build,backup', src='API', result='ok,err', page='9'))).text)
    assert [e['action'] for e in body['entries']] == ['a1', 'a0'] and body['total'] == 2 and body['page'] == 1
    assert (await page_audit.list_handler(_Query(page='abc'))).status == 400


def test_audit_get_data_escapes_script_close(tmp_path, monkeypatch):
    """审计 detail 是人工输入(如计划重启原因),可能含 </script>。"""
    page_audit, _m, _l = _pages()
    monkeypatch.setattr(audit, 'AUDIT_DIR', str(tmp_path))
    monkeypatch.setattr(audit, 'AUDIT_PATH', str(tmp_path / 'audit.db'))
    audit.record('config', '保存配置', '维护 </script><script>alert(1)</script>')
    data = page_audit.get_data()
    assert '</script>' not in data
    assert json.loads(data.replace('<\\/script>', '</script>'))['count'] == 1


# ─────────────────────────────────────────────────────────────────────────
# page_metrics —— 三区数据组装
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def _metrics_env(monkeypatch):
    """把 page_metrics 依赖的数据源全部替换成可控替身。"""
    _a, page_metrics, _l = _pages()
    monkeypatch.setattr(page_metrics.metrics, 'query_game_stats',
                        lambda **_: {'available': True, 'errors': [],
                                     'lgtbot_users': 50, 'lgtbot_matches': 120,
                                     'lgtbot_match_attendances': 300,
                                     'lgtbot_achievements': 7})
    monkeypatch.setattr(page_metrics.metrics, 'snapshot',
                        lambda: {'upload_total': 1000, 'upload_fail': 1,
                                 'restart_total': 3})
    monkeypatch.setattr(page_metrics.metrics, 'active_push_today',
                        lambda: {'group': 5, 'user': 2})
    monkeypatch.setattr(page_metrics.userinfo, 'count_users', lambda: 200)
    monkeypatch.setattr(page_metrics.uploader, 'hosting_availability',
                        lambda: {'cos': 'ok'})
    return page_metrics


def test_metrics_payload_computes_conversion_and_upload_rate(_metrics_env):
    """两个服务端算好的派生值:玩家转化率(2 位)、上传成功率(4 位)。"""
    p = _metrics_env._payload()
    assert p['stats']['player_conversion'] == 25.0          # 50 / 200
    assert p['runtime']['upload_rate'] == 99.9              # (1000-1)/1000
    assert p['runtime']['restart_total'] == 3               # snapshot 原样并入
    assert p['runtime']['hosting'] == {'cos': 'ok'}
    assert p['game']['available'] is True
    assert p['active_push'] == {'group': 5, 'user': 2}
    assert isinstance(p['query_time'], int)


def test_metrics_payload_none_instead_of_zero_division(monkeypatch, _metrics_env):
    """分母为 0 / 分子缺失 → None(前端显「—」),绝不能抛 ZeroDivisionError 把整个面板首屏打挂。"""
    monkeypatch.setattr(_metrics_env.userinfo, 'count_users', lambda: 0)
    monkeypatch.setattr(_metrics_env.metrics, 'snapshot',
                        lambda: {'upload_total': 0, 'upload_fail': 0})
    p = _metrics_env._payload()
    assert p['stats']['player_conversion'] is None
    assert p['runtime']['upload_rate'] is None

    monkeypatch.setattr(_metrics_env.metrics, 'query_game_stats',
                        lambda **_: {'available': False, 'errors': ['db 不存在']})
    p2 = _metrics_env._payload()
    assert p2['stats']['lgtbot_users'] is None
    assert p2['stats']['player_conversion'] is None
    assert p2['game']['errors'] == ['db 不存在']            # 错误照实下发


def test_metrics_render_refresh_returns_full_payload(_metrics_env):
    """刷新端点 = success + 完整 payload(三个区一次取齐,前端只发一次请求)。"""
    body = _fragment_payload(_metrics_env.render_refresh())
    assert body['success'] is True
    assert {'stats', 'runtime', 'game', 'active_push', 'query_time'} <= set(body)
    assert body['stats']['users_total'] == 200


def test_metrics_get_data_is_valid_embeddable_json(_metrics_env):
    data = _metrics_env.get_data()
    assert '</script>' not in data
    assert json.loads(data)['stats']['lgtbot_matches'] == 120


def test_metrics_panel_asks_for_the_ten_day_stats(monkeypatch, _metrics_env):
    """★ 今日卡的近 10 日小字行只在 ten_day=True 时有数 —— 漏传的话小字全部静默回退说明文案。"""
    seen = {}
    monkeypatch.setattr(_metrics_env.metrics, 'query_game_stats',
                        lambda **kw: seen.update(kw) or {'available': True, 'errors': []})
    _metrics_env._payload()
    assert seen == {'ten_day': True}


# ─────────────────────────────────────────────────────────────────────────
# page_logs —— 环形缓冲(数据层)
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def _logs(monkeypatch):
    _a, _m, page_logs = _pages()
    page_logs.clear_logs()
    yield page_logs
    page_logs.clear_logs()


def test_log_incoming_and_outgoing_shape(_logs):
    """群 / 私聊的 kind 判定来自不同字段:入站看 gid 有无,出站看 is_uid。"""
    _logs.log_incoming('U1', 'G1', '开始游戏')
    _logs.log_incoming('U1', '', '私聊内容')
    _logs.log_outgoing('G1', False, '群回复')
    _logs.log_outgoing('U1', True, '私信回复', image=True)
    got = _logs.get_logs()
    assert [(e['direction'], e['kind'], e['uid'], e['gid'], e['image']) for e in got] == [
        ('in',  'group',   'U1', 'G1', False),
        ('in',  'private', 'U1', '',   False),
        ('out', 'group',   '',   'G1', False),
        ('out', 'private', 'U1', '',   True),
    ]
    assert all(isinstance(e['time'], float) for e in got)


def test_log_none_content_normalized(_logs):
    """content / uid / gid 为 None 时归一成空串 —— JSON 里 null 会让前端筛选与高亮逻辑走进未定义分支。"""
    _logs.log_incoming(None, None, None)
    _logs.log_outgoing('U1', True, None)
    assert all(e['content'] == '' for e in _logs.get_logs())
    assert _logs.get_logs()[0]['uid'] == '' and _logs.get_logs()[0]['gid'] == ''


def test_log_ring_buffer_drops_oldest(_logs):
    """deque(maxlen) 上限:超出后丢最旧,内存不会无限涨。"""
    for i in range(_logs._MAX_LOGS + 20):
        _logs.log_incoming('U1', 'G1', f'msg{i}')
    got = _logs.get_logs()
    assert len(got) == _logs._MAX_LOGS
    assert got[0]['content'] == 'msg20' and got[-1]['content'] == \
        f'msg{_logs._MAX_LOGS + 19}'


def test_log_buffer_lives_in_persistent_dict(_logs):
    """★ 跨热重载:deque 必须挂在 boot._get_persistent() 上 —— 旧 callbacks 写的日志要能被新注册的页面读到。"""
    from plugins.LGTBot_ElainaBot.mod import boot
    assert _logs._logs is boot._get_persistent()['logs_deque']
    _logs.log_incoming('U1', 'G1', 'via module')
    assert boot._get_persistent()['logs_deque'][-1]['content'] == 'via module'


def test_log_get_data_escapes_script_close(_logs):
    """消息正文完全是用户可控内容,``</script>`` 必须转义。"""
    _logs.log_incoming('U1', 'G1', 'pwn </script><script>alert(1)</script>')
    data = _logs.get_data()
    assert '</script>' not in data and '<\\/script>' in data
    restored = json.loads(data.replace('<\\/script>', '</script>'))
    assert restored[0]['content'] == 'pwn </script><script>alert(1)</script>'


def test_log_clear_empties_buffer(_logs):
    _logs.log_incoming('U1', 'G1', 'x')
    _logs.clear_logs()
    assert _logs.get_logs() == [] and json.loads(_logs.get_data()) == []


# ─────────────────────────────────────────────────────────────────────────
# page_config —— 「配置管理」的版式契约
# ─────────────────────────────────────────────────────────────────────────

def _page_config():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import config as page_config
    return page_config


@pytest.mark.parametrize('sponsor_on', [True, False])
def test_config_html_div_balance_survives_section_strip(monkeypatch, sponsor_on):
    """★ 分栏包了一层 div,``<div>`` / ``</div>`` 必须始终配平 —— 两态都要。

    若 SPONSOR 标记一头在分栏内、一头在分栏外,服务端整段切除会顺手吃掉 grid 的收尾 ``</div>``,版式无声乱掉。
    """
    pc = _page_config()
    from plugins.LGTBot_ElainaBot.mod.messaging import buttons
    monkeypatch.setattr(buttons, 'SPONSOR_ENABLED', sponsor_on)
    html = pc.render_tab_html()
    assert html.count('<div') == html.count('</div>'), (
        html.count('<div'), html.count('</div>'))
    assert html.count('<section') == html.count('</section>')
    # 分栏容器本身在两态下都完好
    assert html.count('<div class="cfg-grid">') == 1


# ─────────────────────────────────────────────────────────────────────────
# webui/main.py —— 注册契约
# ─────────────────────────────────────────────────────────────────────────

def _main():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui import main as webui_main
    return webui_main


@pytest.fixture
def _clean_registry(monkeypatch):
    """给 web_pages 换上干净的 _registry / _routes + **未包装**的 get_pages。

    ``register()`` 装的过滤 wrap 故意不解,会跨测试残留;这里退回链条最内层,用例与执行顺序无关。
    """
    pytest.importorskip('aiohttp')
    from core.plugin import web_pages
    base = web_pages.get_pages
    while getattr(base, '_lgtbot_wrapped', False):
        base = base._lgtbot_inner
    monkeypatch.setattr(web_pages, '_registry', {}, raising=False)
    monkeypatch.setattr(web_pages, '_routes', {}, raising=False)
    monkeypatch.setattr(web_pages, 'get_pages', base, raising=False)
    return web_pages


def test_register_then_unregister_leaves_nothing_behind(_clean_registry):
    """★ 对称性回归:注册的**每个** page key 与路由都要能被 unregister 清干净。
    新增端点忘了同步 unregister,插件卸载后会留野路由(旧 handler 持有已卸载模块的引用)。"""
    wm = _main()
    wm.register()
    assert _clean_registry._registry and _clean_registry._routes
    wm.unregister()
    assert _clean_registry._registry == {}
    assert _clean_registry._routes == {}


def test_all_action_keys_are_hidden_from_sidebar(_clean_registry):
    """除主页外,注册的每个 key 都必须在 _HIDDEN_KEYS 里 —— 否则会以空白页形态出现在框架侧边栏。"""
    wm = _main()
    wm.register()
    keys = set(_clean_registry._registry)
    assert wm.PAGE_KEY in keys
    assert (keys - {wm.PAGE_KEY}) <= set(wm._HIDDEN_KEYS)
    # 反向:过滤 wrap 之后侧边栏只剩主页
    visible = [p['key'] for p in _clean_registry.get_pages()]
    assert visible == [wm.PAGE_KEY]


def test_lazy_html_dict_defers_provider_until_getitem():
    """★ 双取值防护:框架 get_page_html 先 ``.get('html')`` 做 truthy 检查再 ``[...]`` 取值。
    provider 有副作用(重启端点会释放 C++ 引擎),跑两遍会对已释放的 g_bot_core 二次 deref,所以 .get 只返回占位。"""
    wm = _main()
    calls = []
    d = wm._LazyHtmlDict({'key': 'k', 'label': 'L'}, lambda: calls.append(1) or '<b>x</b>')
    assert d.get('html') is True and calls == []      # 检查阶段不触发
    assert d['html'] == '<b>x</b>' and len(calls) == 1
    assert d['html'] == '<b>x</b>' and len(calls) == 2  # 每次真取值各生成一次
    # 其他键保持普通 dict 语义
    assert d.get('label') == 'L' and d['key'] == 'k'
    assert d.get('missing', 'dft') == 'dft'


def test_get_pages_wrap_is_idempotent_and_chains(_clean_registry):
    """幂等(不重复包)+ 链式(保留 _lgtbot_inner,兼容其他插件的后续 wrap)。"""
    wm = _main()
    original = _clean_registry.get_pages
    wm._ensure_get_pages_filters_hidden()
    wrapped = _clean_registry.get_pages
    assert wrapped is not original
    assert wrapped._lgtbot_wrapped is True and wrapped._lgtbot_inner is original
    wm._ensure_get_pages_filters_hidden()             # 第二次:不再套娃
    assert _clean_registry.get_pages is wrapped


def test_hidden_action_entry_shape(_clean_registry):
    """隐藏端点的基础字段:label 为空 + source 归属本插件,框架据此归类。"""
    wm = _main()
    wm._register_hidden_action('__test_key', lambda: '<pre id="result">{}</pre>')
    entry = _clean_registry._registry['__test_key']
    assert entry['source'] == 'plugin' and entry['source_name'] == 'LGTBot_ElainaBot'
    assert entry.get('label') == '' and entry['key'] == '__test_key'
    assert entry['html'] == '<pre id="result">{}</pre>'


def test_build_and_restart_apis_registered_without_panel_auth(_clean_registry):
    """编译 / 重启 / @全体成员 / 外部消息 API 必须 auth=False(面板登录态不适用,handler 内验 token),子账号入口同样免框架登录(handler 验子账号会话),公开页面入口免登录(handler 只给开放标签并限流);
    面板自身的路由必须 auth=True —— 两者搞反等于把面板操作暴露给未认证请求。"""
    wm = _main()
    wm.register()
    routes = {(m, p): info for (m, p), info in _clean_registry._routes.items()}
    open_paths = {p for (m, p), info in routes.items() if not info.get('auth', True)}
    assert open_paths == {
        '/api/ext/lgtbot/build/compile',
        '/api/ext/lgtbot/build/terminate',
        '/api/ext/lgtbot/build/status',
        '/api/ext/lgtbot/restart',
        '/api/ext/lgtbot/planned-restart',
        '/api/ext/lgtbot/at-all',
        '/api/ext/lgtbot/at-all/list',
        '/api/ext/lgtbot/at-all/cancel',
        '/api/ext/lgtbot/message',
        '/api/ext/lgtbot/sub/*',
        '/api/ext/lgtbot/public/*',
    }
    # 面板侧带参路由一律要登录态
    assert routes[('GET', '/api/ext/lgtbot/backup/restore')]['auth'] is True
    assert routes[('POST', '/api/ext/lgtbot/config/save')]['auth'] is True
    assert routes[('POST', '/api/ext/lgtbot/accounts/public')]['auth'] is True
    # 消息 API 的设置会返回 token,模拟发送能冒用玩家身份
    for key in (('GET', '/api/ext/lgtbot/message/settings'), ('POST', '/api/ext/lgtbot/message/settings'), ('POST', '/api/ext/lgtbot/message/simulate')):
        assert routes[key]['auth'] is True


# ─────────────────────────────────────────────────────────────────────────
# 面板重启:可选「更新内容」+ 等待中房间通知
# ─────────────────────────────────────────────────────────────────────────

async def test_panel_restart_passes_reason_and_notifies_rooms(monkeypatch):
    """★ 面板重启走带 ?reason= 的真路由(隐藏 action 的 provider 接不了参数),
    并把更新内容原样交给房间通知;面板不在任何群里 → 不排除任何群。"""
    wm = _main()
    from plugins.LGTBot_ElainaBot.mod import dispatcher
    from plugins.LGTBot_ElainaBot.mod import state as _st
    _st.waiting_rooms['g:GWAIT'] = {'target_id': 'GWAIT', 'is_uid': False,
                                    'game': 'X', 'since': 0}

    def fake_check():
        _st.waiting_rooms.clear()        # 释放引擎会解散等待中房间(真实副作用)
        return True, '🔁 正在重启'

    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart', fake_check)
    monkeypatch.setattr(dispatcher, 'schedule_exec_after', lambda *a, **k: None)
    monkeypatch.setattr(wm.metrics, 'record_restart', lambda: None)
    monkeypatch.setattr(wm.audit, 'record', lambda *a, **k: None)
    seen = {}

    async def fake_notify(reason='', *, skip_keys=frozenset(), rooms=None):
        seen.update(reason=reason, skip=set(skip_keys), rooms=rooms)
        return 0

    monkeypatch.setattr(dispatcher, '_notify_restart_rooms', fake_notify)
    frag = await wm._render_restart('新版本上线')
    assert '正在重启' in frag and 'data-level="info"' in frag
    assert seen['reason'] == '新版本上线' and seen['skip'] == set()
    # ★ 快照在释放引擎之前取到了那个房间
    assert [r['target_id'] for r in seen['rooms']] == ['GWAIT']


async def test_panel_restart_rejected_does_not_notify(monkeypatch):
    """有进行中对局被拒 → 不通知、不调度 exec。"""
    wm = _main()
    from plugins.LGTBot_ElainaBot.mod import dispatcher
    monkeypatch.setattr(dispatcher, 'check_and_prepare_restart',
                        lambda: (False, '⚠️ 有对局'))
    monkeypatch.setattr(wm.audit, 'record', lambda *a, **k: None)
    called = []
    monkeypatch.setattr(dispatcher, 'schedule_exec_after',
                        lambda *a, **k: called.append('exec'))
    monkeypatch.setattr(dispatcher, '_notify_restart_rooms',
                        lambda *a, **k: called.append('notify'))
    frag = await wm._render_restart('x')
    assert called == [] and 'data-level="warn"' in frag


def test_panel_restart_route_registered(_clean_registry):
    """面板重启按钮走 register_route,注册 / 注销都要跟上(漏了按钮直接 404)。"""
    wm = _main()
    wm.register()
    assert ('GET', wm._RESTART_PANEL_ROUTE) in _clean_registry._routes
    wm.unregister()
    assert ('GET', wm._RESTART_PANEL_ROUTE) not in _clean_registry._routes


def test_main_js_uses_the_restart_route():
    """模板占位与常量对得上 —— 拼错的话按钮会 fetch 到字面量 __RESTART_ROUTE__。"""
    wm = _main()
    html = wm._render_html()
    assert '__RESTART_ROUTE__' not in html
    assert wm._RESTART_PANEL_ROUTE in html


def test_panel_html_does_not_query_the_user_list(monkeypatch):
    """★ 整页 HTML 由框架在事件循环里同步生成:用户列表要合并主框架几个库,用户多时会卡住事件循环,只能由「用户数据」标签经路由在线程池里取。"""
    wm = _main()
    from plugins.LGTBot_ElainaBot.mod.users import userinfo
    monkeypatch.setattr(userinfo, 'list_users', lambda *a, **k: pytest.fail('整页渲染查了用户列表'))
    assert '__USER_DATA__' not in wm._render_html()


async def test_logs_auto_refresh_route_returns_only_the_log_buffer(_clean_registry, _logs):
    """消息日志自动刷新走 _LOGS_DATA_ROUTE,只回日志缓冲(不重新生成整页);路由要注册上,logs.js 里的占位要换成真路径。"""
    wm = _main()
    wm.register()
    assert ('GET', wm._LOGS_DATA_ROUTE) in _clean_registry._routes
    html = wm._render_html()
    assert '__LOGS_DATA_ROUTE__' not in html and wm._LOGS_DATA_ROUTE in html
    _logs.log_incoming('U1', 'G1', 'pwn </script>')
    resp = await wm.logs_data_handler(None)
    assert resp.content_type == 'application/json'
    assert [e['content'] for e in json.loads(resp.text)] == ['pwn </script>']
    wm.unregister()


async def test_panel_restart_handler_forwards_query_reason(monkeypatch):
    """★ handler 要把 ``?reason=`` 交下去 —— 丢了的话面板输入框填了也白填。"""
    wm = _main()
    seen = {}

    async def fake_render(reason=''):
        seen['reason'] = reason
        return '<div id="msg">ok</div>'

    monkeypatch.setattr(wm, '_render_restart', fake_render)

    class _Req:
        query = {'reason': '  修复图床  '}

    resp = await wm.restart_panel_handler(_Req())
    assert seen['reason'] == '修复图床'          # strip 过
    assert 'ok' in resp.text


async def test_panel_restart_handler_truncates_long_reason(monkeypatch):
    """超长更新内容截断,别把推送撑爆(与指令 / API 同一上限)。"""
    wm = _main()
    seen = {}

    async def fake_render(reason=''):
        seen['reason'] = reason
        return '<div id="msg">ok</div>'

    monkeypatch.setattr(wm, '_render_restart', fake_render)

    class _Req:
        query = {'reason': 'x' * 500}

    await wm.restart_panel_handler(_Req())
    assert len(seen['reason']) == wm._RESTART_REASON_MAX


# ─────────────────────────────────────────────────────────────────────────
# 站标
# ─────────────────────────────────────────────────────────────────────────


def test_title_carries_the_inlined_site_logo():
    """★ 站标走 data URI:面板 HTML 由框架路由吐出,页面里的相对路径落不到插件目录;面板与子账号登录页都拿它当网页图标。"""
    wm = _main()
    html = wm._render_html()
    assert re.search(r'class="topbar-logo" src="data:image/png;base64,[A-Za-z0-9+/=]+"', html)
    assert '__LOGO_DATA_URI__' not in html          # 占位符必须被替换掉
    icon = f'<link rel="icon" type="image/png" href="{wm._LOGO_DATA_URI}">'
    assert wm._LOGO_DATA_URI.startswith('data:image/png;base64,') and icon in html and icon in wm._render_login()


def test_missing_logo_file_does_not_break_the_page(tmp_path, monkeypatch):
    """★ 读不到图就是一张破图,页面其余部分照常 —— 面板不该因为少一张装饰图
    整个打不开(站标在 import 期读盘,抛出去就是插件加载失败)。"""
    wm = _main()
    monkeypatch.setattr(wm, '_LOGO_PATH', str(tmp_path / 'nope.png'))
    assert wm._logo_data_uri() == ''
    monkeypatch.setattr(wm, '_LOGO_DATA_URI', '')
    html = wm._render_html()
    assert '<img class="topbar-logo" src="" alt="">LGTBot 机器人' in html
    assert '<div class="tabs">' in html
    # 不留空 href 的网页图标,否则浏览器会拿页面本身当图标再请求一遍
    assert 'rel="icon"' not in html and 'rel="icon"' not in wm._render_login() and '__FAVICON__' not in html


# ─────────────────────────────────────────────────────────────────────────
# page_review —— 昵称审核标签
# ─────────────────────────────────────────────────────────────────────────

def _page_review():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import review as page_review
    return page_review


def test_review_js_placeholders_are_all_substituted():
    """模板占位与常量对得上 —— 拼错的话按钮会 fetch 到字面量 __REVIEW_*__。"""
    wm = _main()
    html = wm._render_html()
    assert '__REVIEW_' not in html
    for const in (wm._REVIEW_REFRESH_KEY, wm._REVIEW_TOGGLE_KEY,
                  wm._REVIEW_SCAN_START_KEY, wm._REVIEW_SCAN_PAUSE_KEY,
                  wm._REVIEW_SCAN_RESET_KEY, wm._REVIEW_VERDICT_ROUTE):
        assert const in html, const


def test_review_actions_are_hidden_and_route_is_symmetric(_clean_registry):
    """五个无参 action 都要进 _HIDDEN_KEYS(否则漏进侧边栏);带参端点走真路由,
    注册 / 注销必须对称(漏了 unregister 会在插件卸载后留下野路由)。"""
    wm = _main()
    for key in (wm._REVIEW_REFRESH_KEY, wm._REVIEW_TOGGLE_KEY,
                wm._REVIEW_SCAN_START_KEY, wm._REVIEW_SCAN_PAUSE_KEY,
                wm._REVIEW_SCAN_RESET_KEY):
        assert key in wm._HIDDEN_KEYS, key
    wm.register()
    assert ('GET', wm._REVIEW_VERDICT_ROUTE) in _clean_registry._routes
    wm.unregister()
    assert ('GET', wm._REVIEW_VERDICT_ROUTE) not in _clean_registry._routes


def test_review_toggle_refuses_to_enable_without_the_llm(monkeypatch):
    """★ 中央 LLM 不可用时不许开启 —— 开一个只会报错的功能没有意义。
    关闭方向永远放行:关掉一个坏掉的功能不该被任何前置条件挡住。"""
    pr = _page_review()
    from plugins.LGTBot_ElainaBot.mod.users import nickname_review as nr
    monkeypatch.setattr(nr, 'ENABLED', False)
    monkeypatch.setattr(nr, 'llm_status',
                        lambda: {'available': False, 'message': '没有可用接口'})
    saved = []
    monkeypatch.setattr(nr, 'save_settings',
                        lambda **kw: saved.append(kw) or (True, ''))
    body = _fragment_payload(pr.render_toggle())
    assert body['success'] is False and '没有可用接口' in body['message']
    assert saved == []                           # 连设置都不该落盘

    # 已开启 + LLM 掉线 → 允许关闭
    monkeypatch.setattr(nr, 'ENABLED', True)
    monkeypatch.setattr(pr.audit, 'record', lambda *a, **k: None)
    body = _fragment_payload(pr.render_toggle())
    assert body['success'] is True
    assert saved == [{'enabled': False}]


def test_review_payload_reports_the_three_states(monkeypatch):
    """未启用 / 已启用 / 已启用但 LLM 掉线 —— 前端据 enabled + llm_available 两个字段区分,payload 必须两个都给。"""
    pr = _page_review()
    from plugins.LGTBot_ElainaBot.mod.users import nickname_review as nr
    monkeypatch.setattr(nr, 'llm_status', lambda: {'available': False, 'message': 'x'})
    monkeypatch.setattr(nr, 'ENABLED', True)
    p = pr._payload()
    assert p['enabled'] is True and p['llm_available'] is False and p['llm_message'] == 'x'
    assert {'stats', 'scan', 'entries', 'fail_closed'} <= set(p)
    assert 'completed' in p['scan']


async def test_review_verdict_handler_validates_and_dispatches(monkeypatch):
    """带参端点:非法 op / 缺 key → 400,记录不存在 → 404。"""
    pr = _page_review()
    from plugins.LGTBot_ElainaBot.mod.users import nickname_review as nr
    monkeypatch.setattr(pr.audit, 'record', lambda *a, **k: None)

    class _Req:
        def __init__(self, **q):
            self.query = q

    assert (await pr.verdict_handler(_Req(op='acquit'))).status == 400
    assert (await pr.verdict_handler(_Req(key='k', op='drop'))).status == 400
    monkeypatch.setattr(nr, 'get_verdict', lambda k: None)
    assert (await pr.verdict_handler(_Req(key='k', op='acquit'))).status == 404

    monkeypatch.setattr(nr, 'get_verdict',
                        lambda k: {'sample': 's', 'flagged': True,
                                   'source': 'llm', 'handled': False, 'ts': 0})
    calls = []
    monkeypatch.setattr(nr, 'acquit', lambda k: calls.append(('acquit', k)) or True)
    monkeypatch.setattr(nr, 'set_handled',
                        lambda k, v: calls.append(('handled', k, v)) or True)
    monkeypatch.setattr(nr, 'pending_count', lambda: 0)
    monkeypatch.setattr(nr, 'revoke', lambda k: calls.append(('revoke', k)) or True)
    monkeypatch.setattr(nr, 'condemn', lambda k: calls.append(('condemn', k)) or True)
    for op in ('acquit', 'handled', 'reopen', 'revoke', 'condemn'):
        assert (await pr.verdict_handler(_Req(key='k', op=op))).status == 200
    assert calls == [('acquit', 'k'), ('handled', 'k', True), ('handled', 'k', False),
                     ('revoke', 'k'), ('condemn', 'k')]


def test_titles_tab_is_wired_with_its_routes(_clean_registry):
    """十三条路由都接上了 —— 占位符漏换,按钮就会 fetch 到字面量路径;路由注册 / 注销要成对。"""
    wm = _main()
    html = wm._render_html()
    assert '__TITLES_' not in html
    routes = (('GET', wm._TITLES_LIST_ROUTE), ('GET', wm._TITLES_LOOKUP_ROUTE), ('GET', wm._TITLES_SEARCH_ROUTE),
              ('POST', wm._TITLES_SAVE_ROUTE), ('POST', wm._TITLES_DELETE_ROUTE), ('POST', wm._TITLES_COLORS_ROUTE),
              ('POST', wm._TITLES_CATEGORIES_ROUTE), ('POST', wm._TITLES_TITLE_ROUTE), ('POST', wm._TITLES_TITLE_DELETE_ROUTE), ('POST', wm._TITLES_GRANT_ROUTE),
              ('POST', wm._TITLES_SETS_ROUTE), ('POST', wm._TITLES_DRAW_ROUTE), ('POST', wm._TITLES_LIBRARY_ROUTE))
    for _method, route in routes:
        assert f"'{route}'" in html
    wm.register()
    for key in routes:
        assert _clean_registry._routes[key]['auth'] is True
    wm.unregister()
    assert not any(key in _clean_registry._routes for key in routes)


def test_schedule_tab_is_wired_with_its_routes(_clean_registry):
    """五条路由都接上了 —— 占位符漏换,按钮就会 fetch 到字面量路径;路由注册 / 注销要成对,都要登录态。"""
    wm = _main()
    html = wm._render_html()
    assert '__SCHEDULE_' not in html
    for _method, route, _fn in wm._SCHEDULE_ROUTES:
        assert f"'{route}'" in html
    wm.register()
    for method, route, _fn in wm._SCHEDULE_ROUTES:
        assert _clean_registry._routes[(method, route)]['auth'] is True
    wm.unregister()
    assert not any((m, r) in _clean_registry._routes for m, r, _f in wm._SCHEDULE_ROUTES)


async def test_review_settings_handler_saves_only_selections(monkeypatch):
    """★ 面板只保存「选了哪个接口 / 哪个模型」;接口地址与 API Key 归中央模块。"""
    pr = _page_review()
    from plugins.LGTBot_ElainaBot.mod.users import nickname_review as nr
    monkeypatch.setattr(pr.audit, 'record', lambda *a, **k: None)
    saved = []
    monkeypatch.setattr(nr, 'save_settings',
                        lambda **kw: saved.append(kw) or (True, ''))

    class _Req:
        def __init__(self, **q):
            self.query = q

    assert (await pr.settings_handler(_Req())).status == 400
    # 必须带上另一个合法项:只传坏 batch_size 的话,会先撞上「没有要保存的项」
    assert (await pr.settings_handler(_Req(model='m', batch_size='abc'))).status == 400
    r = await pr.settings_handler(
        _Req(provider_id='p1', model='m1', batch_size='999', fail_closed='1'))
    assert r.status == 200
    assert saved == [{'provider_id': 'p1', 'model': 'm1',
                      'batch_size': 100, 'fail_closed': True}]


def test_review_payload_carries_provider_options(monkeypatch):
    """两个下拉的选项来自中央的公开配置,payload 得把它带下去。"""
    pr = _page_review()
    from plugins.LGTBot_ElainaBot.mod.users import nickname_review as nr
    monkeypatch.setattr(nr, 'public_config', lambda: {'providers': [
        {'id': 'p1', 'name': 'P1', 'enabled': True, 'models': ['m1', 'm2'],
         'model_priority': [], 'disabled_models': ['m2']},
        {'id': 'p2', 'name': 'P2', 'enabled': False, 'models': ['m9']},
    ]})
    p = pr._payload()
    assert p['providers'] == [{'id': 'p1', 'name': 'P1', 'models': ['m1']}]
    assert {'provider_id', 'model', 'batch_size', 'fail_closed', 'enabled'} <= set(p)
    assert 'entries' in p and 'allowed' in p


def _compile_css_math(expr: str):
    """把只含 + - * /、数字、W 与 clamp / max / min 的表达式编成 f(W),认不出的写法直接报错。"""
    import ast
    import operator
    ops = {ast.Add: operator.add, ast.Sub: operator.sub,
           ast.Mult: operator.mul, ast.Div: operator.truediv}
    funcs = {'clamp': lambda lo, v, hi: max(lo, min(v, hi)), 'max': max, 'min': min}

    def build(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return lambda W, c=n.value: c
        if isinstance(n, ast.Name) and n.id == 'W':
            return lambda W: W
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            op, left, right = ops[type(n.op)], build(n.left), build(n.right)
            return lambda W: op(left(W), right(W))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            inner = build(n.operand)
            return lambda W: -inner(W)
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id in funcs and not n.keywords):
            fn, args = funcs[n.func.id], [build(a) for a in n.args]
            return lambda W: fn(*(a(W) for a in args))
        raise ValueError(f'CSS 表达式里有认不出的写法: {ast.dump(n)}')
    return build(ast.parse(expr, mode='eval').body)


def _tab_template(wm, tab: str, ext: str) -> str:
    import os
    with open(os.path.join(os.path.dirname(wm.__file__), 'templates', tab,
                           tab + '.' + ext), encoding='utf-8') as f:
        return f.read()


def _fold_columns(cards: int, card_min: int, card_gap: str):
    """把 main.css 里 .fold-grid 的列宽公式翻成 Python:返回 (容器宽 → 实际列数, gap)。"""
    import math
    css = _tab_template(_main(), 'main', 'css')
    body = css[css.index('.fold-grid {') + len('.fold-grid {'):]
    decl = {}
    for part in body[:body.index('}')].split(';'):
        name, sep, value = part.partition(':')
        if sep:
            decl[name.strip()] = value.strip()
    decl.update({'--cards': str(cards), '--card-min': f'{card_min}px', '--card-gap': card_gap})
    head, tail = 'repeat(auto-fit, minmax(', ', 1fr))'
    grid = decl['grid-template-columns']
    assert grid.startswith(head) and grid.endswith(tail), grid

    def compile_(expr: str):
        while 'var(' in expr:
            expr = re.sub(r'var\((--[\w-]+)\)', lambda m: f'({decl[m.group(1)]})', expr)
        return _compile_css_math(re.sub(r'(\d+(?:\.\d+)?|\.\d+)px', r'\1', expr.replace('100%', 'W').replace('calc(', '(')))
    track = compile_(grid[len(head):-len(tail)])
    gap = compile_(decl['--gap'])(0)

    def columns(width: float) -> int:
        t = math.ceil(track(width) * 64) / 64
        return max(1, int((width + gap) // (t + gap)))
    return columns, gap


@pytest.mark.parametrize('cards, card_min', [
    (6, 180), (5, 180), (4, 180),   # 指标面板状态卡 / 数据备份 / 昵称审核
    (5, 220),                       # 崩溃转储
    (4, 300),                       # 指标面板 4 张小表
])
def test_fold_grid_goes_straight_from_one_row_to_two(cards, card_min):
    """★ 放得下就一行,放不下直接对半折(6→3+3、5→3+2、4→2+2),再窄才继续减列;电脑与窄屏两种卡片间距都成立。"""
    steps = [cards] + list(range((cards + 1) // 2, 0, -1))      # 6 → [6, 3, 2, 1]
    gaps = re.findall(r'--card-gap: (\d+px);', _tab_template(_main(), 'main', 'css'))
    assert gaps
    for card_gap in gaps:
        columns, gap = _fold_columns(cards, card_min, card_gap)
        for i in range(1200, 7200):
            w = i / 4
            want = next(c for c in steps if c * (card_min + gap) - gap <= w or c == 1)
            assert columns(w) == want, (cards, card_min, card_gap, w)


def test_slow_actions_are_threaded_routes_not_hidden_actions(_clean_registry):
    """★ 慢动作(检查 / 执行更新、预编译列表、手动备份、删 build/)走 register_route 的异步 handler,工作线程里跑;
    隐藏 action 的 provider 在事件循环里同步执行。"""
    wm = _main()
    wm.register()
    for route, _fn in wm._THREADED_ROUTES:
        assert _clean_registry._routes[('GET', route)]['auth'] is True
    for key in (wm._DASH_CHECK_UPDATE_KEY, wm._DASH_DO_UPDATE_KEY, wm._DASH_DO_UPDATE_FORCE_KEY,
                wm._DASH_UPDATE_SUBMODULE_KEY, wm._DASH_INIT_REPO_KEY, wm._DASH_DOWNLOAD_UPDATE_KEY,
                wm._PREBUILT_LIST_KEY, wm._BACKUP_CREATE_KEY, wm._BUILD_REMOVE_KEY):
        assert key not in _clean_registry._registry


async def test_update_routes_pass_the_reload_reason(_clean_registry, monkeypatch):
    """★ 更新桥接层的三条路由把 ?reason= 去空白、截断后交给更新动作,没带参数时不传;其他慢动作路由不接这个参数。"""
    from types import SimpleNamespace
    wm = _main()
    calls = []

    def make(route):
        def fn(*args):
            calls.append((route, args))
            return '<pre id="result">{}</pre>'
        return fn

    monkeypatch.setattr(wm, '_THREADED_ROUTES', tuple((r, make(r)) for r, _fn in wm._THREADED_ROUTES))
    wm.register()

    async def hit(route, query):
        await _clean_registry._routes[('GET', route)]['handler'](SimpleNamespace(query=query))

    await hit(wm._DASH_DO_UPDATE_ROUTE, {'reason': '  修复若干问题 '})
    await hit(wm._DASH_DOWNLOAD_UPDATE_ROUTE, {'reason': 'x' * 300})
    await hit(wm._DASH_DO_UPDATE_FORCE_ROUTE, {})
    await hit(wm._BACKUP_CREATE_ROUTE, {'reason': 'x'})
    assert calls == [(wm._DASH_DO_UPDATE_ROUTE, ('修复若干问题',)), (wm._DASH_DOWNLOAD_UPDATE_ROUTE, ('x' * 200,)), (wm._DASH_DO_UPDATE_FORCE_ROUTE, ()), (wm._BACKUP_CREATE_ROUTE, ())]


async def test_threaded_route_keeps_the_event_loop_running():
    """★ 慢动作跑多久,bot 的收发就照常跑多久:动作在工作线程里执行,期间事件循环继续调度别的协程。"""
    import asyncio
    import threading
    import time
    wm = _main()
    seen = {}

    def slow():
        seen['thread'] = threading.current_thread()
        time.sleep(0.4)
        return '<pre id="result">{}</pre>'

    ticks = []

    async def bot_traffic():
        while True:
            ticks.append(1)
            await asyncio.sleep(0.02)

    traffic = asyncio.ensure_future(bot_traffic())
    resp = await wm._threaded(slow)(None)
    traffic.cancel()
    assert resp.text == '<pre id="result">{}</pre>' and resp.content_type == 'text/html'
    assert seen['thread'] is not threading.main_thread()
    assert len(ticks) >= 10                     # 0.4s 里每 20ms 一次,卡住的话只会有 1 次


class _JsonReq:
    """只带 JSON 请求体的请求替身;传异常时模拟请求体不是 JSON。"""

    def __init__(self, body):
        self._body = body

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


async def test_page_settings_hide_tabs_without_audit(_clean_registry, tmp_path, monkeypatch):
    """★ 页面设置:隐藏的标签按标签栏顺序去重保存,页面据此隐藏;仪表盘、未知标签与格式不对的请求被拒;修改不记审计,路由要登录态。"""
    wm = _main()
    path = tmp_path / 'webui.json'
    monkeypatch.setattr(wm, '_SETTINGS_PATH', str(path))
    records = []
    monkeypatch.setattr(audit, 'record', lambda *a, **k: records.append(a))
    html = wm._render_html()
    assert '__SETTINGS_ROUTE__' not in html and '__HIDDEN_TABS__' not in html and f"'{wm._SETTINGS_ROUTE}'" in html
    resp = await wm.settings_handler(_JsonReq({'hidden_tabs': ['users', 'prebuilt', 'prebuilt']}))
    assert resp.status == 200 and json.loads(resp.text) == {'success': True, 'hidden_tabs': ['prebuilt', 'users']}
    assert json.loads(path.read_text(encoding='utf-8')) == {'hidden_tabs': ['prebuilt', 'users']}
    assert "'prebuilt,users'.split(',')" in wm._render_html()
    for body in ({'hidden_tabs': ['dashboard']}, {'hidden_tabs': ['nope']}, {'hidden_tabs': 'prebuilt'}, ['prebuilt'], ValueError('not json')):
        resp = await wm.settings_handler(_JsonReq(body))
        assert resp.status == 400 and json.loads(resp.text)['success'] is False
    assert wm._hidden_tabs() == ['prebuilt', 'users'] and records == []
    wm.register()
    assert _clean_registry._routes[('POST', wm._SETTINGS_ROUTE)]['auth'] is True
    wm.unregister()
    assert ('POST', wm._SETTINGS_ROUTE) not in _clean_registry._routes


def test_page_settings_ignore_broken_file_and_unknown_tabs(tmp_path, monkeypatch):
    """★ 设置文件缺失、损坏或形状不对时全部显示;文件里的仪表盘与未知标签不生效,其余按标签栏顺序。"""
    wm = _main()
    path = tmp_path / 'webui.json'
    monkeypatch.setattr(wm, '_SETTINGS_PATH', str(path))
    assert wm._hidden_tabs() == []
    for text in ('{oops', '[1, 2]', '{"hidden_tabs": "users"}'):
        path.write_text(text, encoding='utf-8')
        assert wm._hidden_tabs() == []
    path.write_text(json.dumps({'hidden_tabs': ['users', 'dashboard', 'nope', 'metrics']}), encoding='utf-8')
    assert wm._hidden_tabs() == ['metrics', 'users']
