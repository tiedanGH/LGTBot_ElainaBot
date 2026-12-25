#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""page_dashboard 更新标识测试 —— _get_update_hint 用运行版本现算。

「更新桥接层」git pull 后插件热重载,运行版本已是新版,但启动自检缓存
仍是 pull 前的判定 —— hint 必须现算才会消失。
page_dashboard 顶部 import aiohttp,dev 机常无 → importorskip 守卫。
"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from plugins.LGTBot_ElainaBot.mod import boot


def _pd():
    pytest.importorskip('aiohttp')
    from plugins.LGTBot_ElainaBot.mod.webui.pages import dashboard as page_dashboard
    return page_dashboard


def _seed_cache(remote: str, success: bool = True):
    boot._get_persistent()['startup_update_check'] = {
        'ts': 1.0,
        'bridge': {'success': success, 'has_update': True,   # 缓存判定故意留 True
                   'remote_version': remote, 'local_version': '2.7.0'},
    }


@pytest.fixture(autouse=True)
def _clean_cache():
    boot._get_persistent().pop('startup_update_check', None)
    yield
    boot._get_persistent().pop('startup_update_check', None)


def test_update_hint_recomputes_against_running_version(monkeypatch):
    """缓存说有新版,但运行版本已 ≥ remote(pull + 热重载后)→ 标识消失。"""
    pd = _pd()
    _seed_cache('v2.7.1')
    monkeypatch.setattr(pd, '_get_plugin_meta', lambda: {'version': '2.7.1'})
    assert pd._get_update_hint() == {'has_update': False, 'remote_version': ''}

    # 运行版本仍是旧版(pull 前 / 未热重载)→ 标识照常显示
    monkeypatch.setattr(pd, '_get_plugin_meta', lambda: {'version': '2.7.0'})
    assert pd._get_update_hint() == {'has_update': True, 'remote_version': 'v2.7.1'}


def test_update_hint_empty_without_cache_or_on_failure(monkeypatch):
    pd = _pd()
    monkeypatch.setattr(pd, '_get_plugin_meta', lambda: {'version': '2.7.0'})
    assert pd._get_update_hint() == {'has_update': False, 'remote_version': ''}
    _seed_cache('v9.9.9', success=False)          # 检查失败的缓存不产生标识
    assert pd._get_update_hint() == {'has_update': False, 'remote_version': ''}


# ─────────────────────────────────────────────────────────────────────────
# 进行中的对局:群局展示名的三级降级
# ─────────────────────────────────────────────────────────────────────────

def test_active_matches_group_name_fallback_chain(monkeypatch):
    """★ 群局展示名 **备注名 → 群名称 → openid** 三级降级,并用 ``name_src``
    告诉前端命中了哪一级(备注名要加粗突出,自动取来的群名不加)。"""
    from plugins.LGTBot_ElainaBot.mod import state
    pd = _pd()
    monkeypatch.setattr(pd, '_group_remarks',
                        lambda: {'GR': {'name': '运维备注群'}})
    monkeypatch.setattr(pd.userinfo, 'get_group_names',
                        lambda gids: {'GN': '真实群名'})
    monkeypatch.setattr(pd.userinfo, 'get_name', lambda uid: '铁蛋')
    state.active_matches.clear()
    for i, (tid, is_uid) in enumerate([('GR', False), ('GN', False),
                                       ('GX', False), ('U1', True)]):
        state.active_matches[f'k{i}'] = {'target_id': tid, 'is_uid': is_uid,
                                         'game': '五子棋', 'since': 100 - i}
    try:
        view = {m['id']: m for m in pd._active_matches_view()}
        assert (view['GR']['name'], view['GR']['name_src']) == ('运维备注群', 'remark')
        assert (view['GN']['name'], view['GN']['name_src']) == ('真实群名', 'group')
        assert (view['GX']['name'], view['GX']['name_src']) == ('', '')   # 前端显 openid
        assert (view['U1']['name'], view['U1']['name_src']) == ('铁蛋', 'user')
    finally:
        state.active_matches.clear()


def test_active_matches_skips_group_lookups_for_dm_only(monkeypatch):
    """纯私聊场景不读备注文件、不查群名 —— 省掉无谓的磁盘 IO 与查询;
    有备注名的群也不再查群名(备注优先级更高,查了也用不上)。"""
    from plugins.LGTBot_ElainaBot.mod import state
    pd = _pd()
    calls = {'remarks': 0, 'names': []}

    def _remarks():
        calls['remarks'] += 1
        return {'GR': {'name': '运维备注群'}}
    monkeypatch.setattr(pd, '_group_remarks', _remarks)
    monkeypatch.setattr(pd.userinfo, 'get_group_names',
                        lambda gids: calls['names'].append(list(gids)) or {})
    monkeypatch.setattr(pd.userinfo, 'get_name', lambda uid: '铁蛋')
    state.active_matches.clear()
    state.active_matches['k'] = {'target_id': 'U1', 'is_uid': True,
                                 'game': 'x', 'since': 1}
    try:
        pd._active_matches_view()
        assert calls == {'remarks': 0, 'names': []}          # 纯私聊:两者都不碰

        state.active_matches['g'] = {'target_id': 'GR', 'is_uid': False,
                                     'game': 'x', 'since': 2}
        pd._active_matches_view()
        assert calls['remarks'] == 1
        assert calls['names'] == []                          # 备注已覆盖 → 不查群名
    finally:
        state.active_matches.clear()


# ─────────────────────────────────────────────────────────────────────────
# 等待中的房间(仪表盘默认折叠,点按钮展开)
# ─────────────────────────────────────────────────────────────────────────


def test_waiting_rooms_ride_along_with_the_matches_payload(monkeypatch):
    """★ 那个开关是纯展示态,不该为它多开一个端点。"""
    import json
    from plugins.LGTBot_ElainaBot.mod import state
    pd = _pd()
    monkeypatch.setattr(state, 'active_matches',
                        {'g:G1': {'target_id': 'G1', 'is_uid': False,
                                  'game': '登仙路', 'since': 100}})
    monkeypatch.setattr(state, 'waiting_rooms',
                        {'g:G2': {'target_id': 'G2', 'is_uid': False,
                                  'game': '谁是牛头王', 'since': 200}})
    monkeypatch.setattr(pd.userinfo, 'get_group_names', lambda gids: {})
    monkeypatch.setattr(pd, '_group_remarks', lambda: {})

    assert [m['id'] for m in pd._waiting_rooms_view()] == ['G2']
    assert [m['id'] for m in pd._active_matches_view()] == ['G1']

    # 实时轮询端点
    frag = pd.render_matches()
    body = json.loads(frag[frag.index('>') + 1:frag.rindex('<')]
                      .replace('&lt;', '<').replace('&gt;', '>')
                      .replace('&quot;', '"').replace('&#x27;', "'")
                      .replace('&amp;', '&'))
    assert [m['id'] for m in body['matches']] == ['G1']
    assert [m['id'] for m in body['waiting']] == ['G2']

    # 首屏 payload —— 整页刷新走这条,少了它展开按钮第一眼是空的
    first = json.loads(pd.get_data().replace(chr(92) + '/', '/'))
    assert [m['id'] for m in first['waiting']] == ['G2']


def test_submodule_status_without_git_is_empty_either_way(monkeypatch, tmp_path):
    """子模块目录缺 .git 都算未初始化(``empty``),不管里面有没有文件;目录不存在是 ``missing``。"""
    pd = _pd()
    monkeypatch.setattr(boot, 'PLUGIN_DIR', str(tmp_path))
    monkeypatch.setattr(pd, '_head_commit', lambda p: pytest.fail('未 init 时不该读 HEAD'))
    assert pd._get_submodule_info()['status'] == 'missing'
    sub = tmp_path / 'lgtbot'
    sub.mkdir()
    assert pd._get_submodule_info()['status'] == 'empty'
    (sub / 'CMakeLists.txt').write_text('x')
    assert pd._get_submodule_info()['status'] == 'empty'


# ─────────────────────────────────────────────────────────────────────────
# 改动仓库的更新动作互斥(工作线程里跑,见 webui.main._threaded)
# ─────────────────────────────────────────────────────────────────────────

def _fragment_json(text: str) -> dict:
    import html
    import json
    return json.loads(html.unescape(text[text.index('>') + 1:text.rindex('</pre>')]))


@pytest.fixture
def no_update_lock():
    boot._get_persistent().pop(_pd()._UPDATE_LOCK_KEY, None)
    yield
    boot._get_persistent().pop(_pd()._UPDATE_LOCK_KEY, None)


def test_repo_changing_updates_never_overlap(no_update_lock):
    """★ 改动仓库的几个更新同一时间只跑一个,免得两个 git 进程抢 index.lock:后到的立刻回「进行中」;结束后锁放开(出异常也放)。"""
    import threading
    pd = _pd()
    started, release, results = threading.Event(), threading.Event(), []

    @pd._exclusive_update
    def slow():
        started.set()
        release.wait(2)
        return pd._fragment({'success': True})

    t = threading.Thread(target=lambda: results.append(slow()))
    t.start()
    assert started.wait(2)
    busy = _fragment_json(slow())
    assert busy['success'] is False and '进行中' in busy['message']
    release.set()
    t.join(2)
    assert _fragment_json(results[0])['success'] is True

    @pd._exclusive_update
    def boom():
        raise RuntimeError('git 崩了')
    with pytest.raises(RuntimeError):
        boom()
    assert _fragment_json(pd._exclusive_update(lambda: pd._fragment({'success': True}))())['success'] is True


@pytest.fixture
def git_plugin_dir(monkeypatch, tmp_path, no_update_lock):
    """带 .git 的临时插件目录;审计不落盘,更新内容的记录前后清空。"""
    pd = _pd()
    (tmp_path / '.git').mkdir()
    monkeypatch.setattr(pd.boot, 'PLUGIN_DIR', str(tmp_path))
    monkeypatch.setattr(pd.audit, 'record', lambda *a, **k: None)
    pd.state.take_reload_reason()
    yield pd
    pd.state.take_reload_reason()


def test_bridge_update_notes_reload_reason_before_git_changes_files(monkeypatch, git_plugin_dir):
    """★ 更新桥接层与强制更新:git 改动插件文件时面板填的更新内容已经记好(文件一改就可能开始热重载);强制更新的 fetch 不改文件,reset 前才记;没带更新内容时不记。"""
    pd = git_plugin_dir
    seen = []

    def fake_run(cmd, **kw):
        seen.append((next(a for a in ('pull', 'fetch', 'reset') if a in cmd), pd.state.take_reload_reason()))
        return SimpleNamespace(returncode=0, stdout='ok', stderr='')

    monkeypatch.setattr(pd.subprocess, 'run', fake_run)
    assert _fragment_json(pd.render_do_update('修复若干问题'))['success'] is True
    assert _fragment_json(pd.render_do_update())['success'] is True
    assert _fragment_json(pd.render_do_update_force(''))['success'] is True
    assert seen == [('pull', '修复若干问题'), ('pull', '框架功能更新'), ('fetch', '框架功能更新'), ('reset', '')]


# ─────────────────────────────────────────────────────────────────────────
# lgtbot 子模块:线性提交直接拉取,分叉时重置(用真实的 git 仓库跑)
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def subm(monkeypatch, tmp_path, no_update_lock):
    """上游仓库 ``up`` 与插件目录 ``plugin/lgtbot``(停在上游第一个提交的分离 HEAD);审计收进 ``records``。"""
    import shutil
    import subprocess
    if not shutil.which('git'):
        pytest.skip('没有 git')
    pd = _pd()
    for k, v in {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}.items():
        monkeypatch.setenv(k, v)
    up, plugin = tmp_path / 'up', tmp_path / 'plugin'
    sub = plugin / 'lgtbot'

    def git(repo, *args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(repo, name, text):
        (repo / name).write_text(text, encoding='utf-8')
        git(repo, 'add', name)
        git(repo, 'commit', '-qm', text)
        return git(repo, 'rev-parse', 'HEAD')

    up.mkdir()
    plugin.mkdir()
    git(up, 'init', '-q')
    git(up, 'checkout', '-q', '-b', 'master')
    first = commit(up, 'a.txt', 'one')
    git(plugin, 'clone', '-q', str(up), 'lgtbot')
    git(sub, 'checkout', '-q', '--detach')
    monkeypatch.setattr(boot, 'PLUGIN_DIR', str(plugin))
    records = []
    monkeypatch.setattr(pd.audit, 'record', lambda cat, action, detail='', **k: records.append((action, detail, k.get('ok', True), k.get('result', ''))))
    return SimpleNamespace(pd=pd, up=up, sub=sub, git=git, commit=commit, first=first, records=records, head=lambda: git(sub, 'rev-parse', 'HEAD'))


def test_linear_submodule_update_pulls_to_upstream(subm):
    """★ 提交是线性的:在子模块里拉取到上游最新提交(分离 HEAD 也行),不碰没有冲突的本地改动;审计写明前后提交。"""
    new = subm.commit(subm.up, 'a.txt', 'two')
    (subm.sub / 'mine.txt').write_text('keep')
    d = _fragment_json(subm.pd.render_update_submodule())
    assert d['success'] is True and subm.head() == new and (subm.sub / 'mine.txt').read_text() == 'keep'
    assert subm.records == [('更新 lgtbot 子模块', f'{subm.first[:7]} → {new[:7]}', True, '')]


def test_diverged_submodule_is_left_alone_until_reset(subm):
    """★ 提交分叉:更新不动子模块,回包让前端换成重置;重置后对齐上游,本地独有的提交与已跟踪文件的改动丢弃,未跟踪的文件保留。"""
    new = subm.commit(subm.up, 'a.txt', 'two')
    mine = subm.commit(subm.sub, 'b.txt', 'local')
    d = _fragment_json(subm.pd.render_update_submodule())
    assert (d['success'], d['relation'], d['can_reset']) == (False, 'diverged', True) and '分叉' in d['message'] and subm.head() == mine
    (subm.sub / 'a.txt').write_text('dirty')
    (subm.sub / 'mine.txt').write_text('keep')
    d = _fragment_json(subm.pd.render_reset_submodule())
    assert d['success'] is True and subm.head() == new
    assert (subm.sub / 'a.txt').read_text() == 'two' and not (subm.sub / 'b.txt').exists() and (subm.sub / 'mine.txt').read_text() == 'keep'
    assert [(r[0], r[2]) for r in subm.records] == [('更新 lgtbot 子模块', False), ('重置 lgtbot 子模块', True)]


def test_conflicting_local_changes_offer_a_reset(subm):
    """提交是线性的、但未提交的改动与更新冲突:不动工作区,同样让前端给出重置。"""
    subm.commit(subm.up, 'a.txt', 'two')
    (subm.sub / 'a.txt').write_text('dirty')
    d = _fragment_json(subm.pd.render_update_submodule())
    assert (d['success'], d['relation'], d['can_reset']) == (False, 'linear', True)
    assert subm.head() == subm.first and (subm.sub / 'a.txt').read_text() == 'dirty'


def test_unreachable_remote_never_suggests_a_reset(subm):
    """★ 连不上远端:更新只报拉取失败、不给重置(哪怕上次取到过分叉的提交);重置在取到远端之前什么都不改。"""
    subm.commit(subm.up, 'a.txt', 'two')
    mine = subm.commit(subm.sub, 'b.txt', 'local')
    assert _fragment_json(subm.pd.render_update_submodule())['can_reset'] is True
    subm.git(subm.sub, 'remote', 'set-url', 'origin', str(subm.up) + '-gone')
    d = _fragment_json(subm.pd.render_update_submodule())
    assert d['success'] is False and 'can_reset' not in d and '网络' in d['message']
    (subm.sub / 'a.txt').write_text('dirty')
    assert _fragment_json(subm.pd.render_reset_submodule())['success'] is False
    assert subm.head() == mine and (subm.sub / 'a.txt').read_text() == 'dirty'


def test_nested_submodule_failure_counts_as_partial(subm):
    """lgtbot 自身拉到最新、嵌套子模块同步失败:算部分成功,审计同样记「部分」。"""
    (subm.up / '.gitmodules').write_text(f'[submodule "dep"]\n\tpath = dep\n\turl = {subm.up.as_posix()}-gone\n')
    subm.git(subm.up, 'add', '.gitmodules')
    subm.git(subm.up, 'update-index', '--add', '--cacheinfo', f'160000,{subm.first},dep')
    subm.git(subm.up, 'commit', '-qm', 'nested')
    d = _fragment_json(subm.pd.render_update_submodule())
    assert (d['success'], d['partial'], d['can_reset']) == (False, True, True) and subm.head() == subm.git(subm.up, 'rev-parse', 'HEAD')
    assert subm.records[-1][2:] == (False, subm.pd.audit.PARTIAL)


def test_submodule_info_tells_linear_ahead_and_diverged(subm, monkeypatch):
    """★ 检查更新:远端提交在本地时直接比对;不在本地时问 GitHub;本地已包含远端时不算有更新;浅克隆误判的分叉以 GitHub 为准。"""
    pd = subm.pd
    asked, answer, remote = [], [''], [subm.commit(subm.up, 'a.txt', 'two')]
    monkeypatch.setattr(pd, '_query_upstream_commit', lambda *a: (remote[0][:7], remote[0], ''))
    monkeypatch.setattr(pd, '_query_relation', lambda *a: asked.append(a[2:]) or answer[0])
    look = lambda: (lambda i: (i['relation'], i['has_update']))(pd._get_submodule_info(query_remote=True))
    answer[0] = 'linear'
    assert look() == ('linear', True) and asked == [(subm.first, remote[0])]
    subm.git(subm.sub, 'fetch', '-q', 'origin', 'master')
    asked.clear()
    assert look() == ('linear', True) and asked == []
    mine = subm.commit(subm.sub, 'b.txt', 'local')
    answer[0] = ''                                                              # GitHub 查不到时用本地判断
    assert look() == ('diverged', True) and asked == [(mine, remote[0])]
    answer[0] = 'linear'
    assert look() == ('linear', True)
    remote[0] = subm.first
    assert look() == ('ahead', False)
    remote[0] = mine
    assert look() == ('', False)


@pytest.mark.parametrize('reply, expected', [('ahead', 'linear'), ('behind', 'ahead'), ('diverged', 'diverged'), (404, 'diverged'), (403, ''), (OSError('断网'), '')])
def test_github_compare_maps_to_relation(monkeypatch, reply, expected):
    """GitHub 的比较结果换算成关系:上游没有本地提交(404)就是分叉;限流与断网时不下结论。"""
    import io
    import json
    pd = _pd()

    def urlopen(req, timeout):
        if isinstance(reply, int):
            raise pd.urllib.error.HTTPError(req.full_url, reply, 'x', {}, None)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps({'status': reply}).encode())

    monkeypatch.setattr(pd.urllib.request, 'urlopen', urlopen)
    assert pd._query_relation('o', 'r', 'a' * 40, 'b' * 40) == expected


def test_uninitialized_submodule_still_goes_through_init(git_plugin_dir, monkeypatch):
    """未初始化时「更新」走 submodule update --init;这时不能重置。"""
    pd = git_plugin_dir
    seen = []
    monkeypatch.setattr(pd, '_git', lambda repo, args, timeout: seen.append(args[:3]) or (0, 'ok', ''))
    assert _fragment_json(pd.render_reset_submodule())['success'] is False and seen == []
    assert _fragment_json(pd.render_update_submodule())['success'] is True and seen == [['submodule', 'update', '--init']]


def test_bridge_update_audit_leads_with_the_version_change(monkeypatch, git_plugin_dir, tmp_path):
    """★ 更新桥接层的审计:详情先写版本号变化再写提交;版本没变、更新失败时只写 git 的输出;强制更新与下载更新同样带版本号变化。"""
    pd, records = git_plugin_dir, []
    monkeypatch.setattr(pd.audit, 'record', lambda cat, action, detail='', **k: records.append((action, detail)))
    main_py = tmp_path / 'main.py'
    write = lambda v: main_py.write_text(f"__plugin_meta__ = {{'name': 'LGTBot 机器人', 'version': '{v}'}}\n", encoding='utf-8')
    new, rc = [''], [0]

    def fake_run(cmd, **kw):
        if ('pull' in cmd or 'reset' in cmd) and rc[0] == 0:
            write(new[0])
        return SimpleNamespace(returncode=rc[0], stdout='' if rc[0] else 'Updating aaaaaaa..bbbbbbb\nFast-forward', stderr='fatal: boom' if rc[0] else '')

    monkeypatch.setattr(pd.subprocess, 'run', fake_run)
    write('1.0.0')
    new[0] = '1.0.2'
    pd.render_do_update()
    pd.render_do_update()
    rc[0] = 1
    pd.render_do_update()
    rc[0], new[0] = 0, '1.1.0'
    pd.render_do_update_force()
    assert records == [('更新桥接层', 'v1.0.0 → v1.0.2，Updating aaaaaaa..bbbbbbb'), ('更新桥接层', 'Updating aaaaaaa..bbbbbbb'), ('更新桥接层', 'fatal: boom'),
                       ('强制更新桥接层', 'v1.0.2 → v1.1.0，已对齐 origin/main，本地未提交修改已丢弃')]
    monkeypatch.setattr(pd, '_bridge_check_payload', lambda: {'success': True, 'has_update': True, 'remote_version': '1.2.0'})
    monkeypatch.setattr(pd.prebuilt, '_download_mirror_order', lambda m: [''])
    monkeypatch.setattr(pd.prebuilt, '_build_mirror_url', lambda mirror, url: 'https://example.test/x.zip')
    monkeypatch.setattr(pd.urllib.request, 'urlopen', lambda req, timeout: __import__('io').BytesIO(b'zip'))
    monkeypatch.setattr(pd, '_apply_source_zip', lambda content: write('1.2.0') and {'files': 3})
    pd.render_download_update()
    assert records[-1] == ('下载更新', 'v1.1.0 → v1.2.0，覆盖 3 个文件')


def test_download_update_notes_reload_reason_before_overwriting(monkeypatch, git_plugin_dir):
    """★ 免 git 下载更新:下载完、覆盖插件文件之前记下面板填的更新内容。"""
    pd = git_plugin_dir
    seen = []

    class _Resp:
        def __enter__(self):
            seen.append(('download', pd.state.take_reload_reason()))
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'zip'

    def fake_apply(content):
        seen.append(('apply', pd.state.take_reload_reason()))
        return {'files': 3}

    monkeypatch.setattr(pd, '_bridge_check_payload', lambda: {'success': True, 'has_update': True, 'remote_version': '2.18.5'})
    monkeypatch.setattr(pd, '_get_plugin_meta', lambda: {'github': 'https://github.com/o/r'})
    monkeypatch.setattr(pd.prebuilt, '_download_mirror_order', lambda mirror: [''])
    monkeypatch.setattr(pd.prebuilt, '_build_mirror_url', lambda mirror, url: url)
    monkeypatch.setattr(pd.urllib.request, 'urlopen', lambda req, timeout=None: _Resp())
    monkeypatch.setattr(pd, '_apply_source_zip', fake_apply)
    assert _fragment_json(pd.render_download_update('新增玩法'))['success'] is True
    assert seen == [('download', '框架功能更新'), ('apply', '新增玩法')]


def _sized(path, size: int, days_ago: float = 0) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.truncate(size)
    if days_ago:
        _age(path, days_ago)


def _age(path, days_ago: float) -> None:
    t = time.time() - days_ago * 86400
    os.utime(path, (t, t))


def test_cache_clear_with_some_failures_is_audited_as_partial(monkeypatch):
    """清缓存删掉了一些、也有删不掉的记部分成功;一个都没删掉的照常记失败。"""
    pd = _pd()
    seen = []
    monkeypatch.setattr(pd.audit, 'record', lambda *a, **k: seen.append(k))
    pd._audit_clear('清理图片缓存 (全部)', False, 'a.png 删除失败', 3, 0)
    pd._audit_clear('清理图片缓存 (全部)', False, '扫描目录失败', 0, 0)
    assert seen == [{'ok': False, 'result': pd.audit.PARTIAL}, {'ok': False, 'result': ''}]


def test_cache_clear_audit_reports_freed_mb(tmp_path, monkeypatch):
    """★ 清缓存的审计带上释放的空间(MB 两位小数,同崩溃转储面板):子目录递归累加,「保留 7 天」只算真正删掉的。"""
    pd = _pd()
    seen = []
    monkeypatch.setattr(pd.audit, 'record',
                        lambda cat, action, detail='', ok=True, **kw: seen.append((action, detail, ok)))
    monkeypatch.setattr(pd, '_cache_dir', lambda name: str(tmp_path / name))

    _sized(tmp_path / 'avatar' / 'a.png', 1048576)
    _sized(tmp_path / 'avatar' / 'sub' / 'b.png', 524288)
    pd.render_clear_avatar()
    assert seen[-1] == ('清理头像缓存 (全部)', '删除 2 项，释放 1.50 MB', True)
    assert os.listdir(tmp_path / 'avatar') == []

    _sized(tmp_path / 'match' / 'old.png', 1048576, days_ago=10)
    _sized(tmp_path / 'match' / 'old_dir' / 'x.png', 262144)
    _age(tmp_path / 'match' / 'old_dir', 10)          # 目录 mtime 在里面建文件时被刷新,建完再改旧
    _sized(tmp_path / 'match' / 'new.png', 2097152)
    pd.render_clear_match_7d()
    assert seen[-1] == ('清理赛况缓存 (保留7天)', '删除 2 项，释放 1.25 MB', True)
    assert os.listdir(tmp_path / 'match') == ['new.png']

    pd.render_clear_gen()                             # 目录不存在也照记
    assert seen[-1] == ('清理图片缓存 (全部)', '删除 0 项，释放 0.00 MB', True)


def test_scheduled_cache_cleanup_keeps_recent_days_in_all_three_caches(tmp_path, monkeypatch):
    """定时清理:头像 / 图片 / 赛况三类缓存一起只保留近 N 天,删除数与释放空间合计。"""
    pd = _pd()
    monkeypatch.setattr(pd, '_cache_dir', lambda name: str(tmp_path / name))
    for name in ('avatar', 'gen', 'match'):
        _sized(tmp_path / name / 'old.png', 1048576, days_ago=4)
        _sized(tmp_path / name / 'new.png', 1048576, days_ago=1)
    assert pd.cleanup_caches(3) == (True, '已保留近 3 天数据', 3, 3 * 1048576)
    assert all(os.listdir(tmp_path / name) == ['new.png'] for name in ('avatar', 'gen', 'match'))


# ─────────────────────────────────────────────────────────────────────────
# 机器人绑定:各机器人的 ID 能对上多少现有玩家、按哪种 ID 换绑
# ─────────────────────────────────────────────────────────────────────────

def _logged(native, uni):
    """补录查询返回的一行。"""
    at = '2026-12-24 10:00:00'
    return {'first_ts': at, 'first_id': 9, 'last_ts': at, 'last_id': 9, 'native': native, 'uni': uni, 'bot': 0, 'gid': None, 'uni_gid': None}


def _bot(users, logs=()):
    return SimpleNamespace(log_service=SimpleNamespace(query_data=lambda sql, params=(): [{'user_id': u} for u in users], query=lambda *a, **k: list(logs)))


@pytest.fixture
def bind(monkeypatch, tmp_path):
    """现有玩家 P0–P9;MAIN 的用户就是他们,BACK 关联了 MAIN 并记过 3 人(其中 1 人没有战绩),OTHER 没有关联,OFF 没加载。换绑只记下参数。"""
    import sqlite3
    from plugins.LGTBot_ElainaBot.mod import identity, state
    pd = _pd()
    db = tmp_path / 'lgtbot.db'
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE user (user_id TEXT)')
    con.executemany('INSERT INTO user VALUES (?)', [(f'P{i}',) for i in range(10)])
    con.commit()
    con.close()
    monkeypatch.setattr(boot, 'DB_PATH', str(db))
    # B3 是主框架按统一 ID 记的一行,不能算成 OpenID 对上了
    real = {k: getattr(pd.helpers, k) for k in ('list_framework_bots', 'get_bot', 'allowed_bots')}
    bots = {'MAIN': _bot([f'P{i}' for i in range(8)] + ['X']), 'BACK': _bot(['B1', 'B2', 'P3']), 'OTHER': _bot(['O1', ''])}
    monkeypatch.setattr(pd.helpers, 'list_framework_bots', lambda: [{'appid': a, 'qq': '', 'name': {'MAIN': '主机', 'BACK': '备用机'}.get(a, '')} for a in (*bots, 'OFF')])
    monkeypatch.setattr(pd.helpers, 'get_bot', bots.get)
    monkeypatch.setattr(pd.helpers, 'get_bound_appid', lambda: state.bind_bot_appid)
    monkeypatch.setattr(pd.helpers, 'allowed_bots', lambda: None)
    monkeypatch.setattr(identity, 'DB_PATH', str(tmp_path / 'identity.db'))
    identity._backfilled.clear()
    for native, uni in (('B1', 'P1'), ('B2', 'P2'), ('B3', 'P3'), ('B4', 'NEW')):
        identity._put(False, 'BACK', native, uni)
    identity._put(True, 'BACK', 'BG', 'PG')
    for appid, st in (('MAIN', 'same'), ('BACK', 'linked'), ('OTHER', 'none')):
        identity._s['bots'][appid] = {'state': st, 'miss': 0}
    monkeypatch.setattr(state, 'bind_bot_appid', 'MAIN')
    monkeypatch.setattr(state, 'bind_id_type', 'openid')
    calls, audits = [], []

    def persist(appid, id_type):
        calls.append((appid, id_type))
        monkeypatch.setattr(state, 'bind_bot_appid', appid)
        monkeypatch.setattr(state, 'bind_id_type', id_type)
        return True, '已绑定'
    monkeypatch.setattr(pd._config, 'persist_bind', persist)
    monkeypatch.setattr(pd.audit, 'record', lambda *a, **k: audits.append((a, k)))
    return SimpleNamespace(pd=pd, calls=calls, audits=audits, bots=bots, real=real)


async def _bind_call(b, **query):
    import json
    resp = await b.pd.bind_bot_handler(SimpleNamespace(query=query))
    return resp.status, json.loads(resp.text)


async def test_bind_match_counts_existing_players_per_id(bind):
    """★ 换绑前看的数字:OpenID 比主框架见过的用户,统一 ID 比记录下来的映射;没加载的读不到 OpenID。"""
    import json
    resp = await bind.pd.bind_match_handler(None)
    view = lambda st, users=0, groups=0: {'id_state': st, 'known_users': users, 'known_groups': groups}
    assert json.loads(resp.text) == {'success': True, 'players': 10, 'bots': {
        'MAIN': {'openid': 8, 'union': 0, **view('same')}, 'BACK': {'openid': 0, 'union': 3, **view('linked', 4, 1)},
        'OTHER': {'openid': 0, 'union': 0, **view('none')}, 'OFF': {'openid': None, 'union': 0, **view('')}}}


async def test_bind_match_fills_in_from_message_logs_first(bind):
    """★ 打开面板就从消息日志补录:本插件从没收到过事件的机器人也看得到关联状态与匹配人数,可以直接换绑。"""
    import json
    native, uni = 'N' * 32, 'P' * 32
    bind.bots['BACK2'] = _bot([], [_logged(native, uni)])
    bind.bots['MAIN'].log_service.query = lambda *a, **k: pytest.fail('主机器人的两种 ID 相同,不用读它的日志')
    bind.pd.helpers.list_framework_bots = lambda: [{'appid': a, 'qq': '', 'name': ''} for a in ('MAIN', 'BACK2')]
    body = json.loads((await bind.pd.bind_match_handler(None)).text)
    assert body['success'] and body['bots']['BACK2'] == {'openid': 0, 'union': 0, 'id_state': 'linked', 'known_users': 1, 'known_groups': 0}
    assert (await _bind_call(bind, appid='BACK2', id_type='union_openid'))[1]['success'] is True


async def test_bind_match_without_any_matches_yet(bind, monkeypatch):
    """全新部署还没有战绩库:现有玩家为 0,面板据此不提示数据对不上。"""
    import json
    monkeypatch.setattr(boot, 'DB_PATH', '/nonexistent/lgtbot.db')
    assert json.loads((await bind.pd.bind_match_handler(None)).text)['players'] == 0


def test_panel_data_lists_union_state_and_known_ids(bind):
    rows = {b['appid']: (b['id_state'], b['known_users'], b['known_groups']) for b in bind.pd._bots_view()}
    assert rows == {'MAIN': ('same', 0, 0), 'BACK': ('linked', 4, 1), 'OTHER': ('none', 0, 0), 'OFF': ('', 0, 0)}


@pytest.mark.parametrize('query, word', [
    ({}, 'appid'), ({'appid': 'NOPE'}, 'appid'), ({'appid': 'BACK', 'id_type': 'union'}, 'id_type'),
    ({'appid': 'MAIN', 'id_type': 'union_openid'}, '相同'), ({'appid': 'OTHER', 'id_type': 'union_openid'}, '关联'), ({'appid': 'OFF', 'id_type': 'union_openid'}, '没有收到过'),
])
async def test_bind_refuses_bad_target(bind, query, word):
    """★ 统一 ID 只给已关联主机器人的 bot:其余状态绑上去只会认不出任何人。"""
    status, body = await _bind_call(bind, **query)
    assert status == 400 and word in body['message'] and bind.calls == [] and bind.audits == []


async def test_bind_to_a_bot_the_framework_does_not_allow(bind, monkeypatch):
    """主框架没勾选的机器人发不来任何事件,绑过去插件就停了:拦下并说明去哪里勾选。"""
    monkeypatch.setattr(bind.pd.helpers, 'allowed_bots', lambda: {'MAIN'})
    status, body = await _bind_call(bind, appid='BACK', id_type='union_openid')
    assert status == 400 and '插件模块' in body['message'] and bind.calls == []
    assert (await _bind_call(bind, appid='MAIN'))[0] == 200


async def test_denied_bots_still_show_what_they_would_match(bind, monkeypatch, plugin_scope):
    """★ 没被允许触发本插件的机器人照样从日志补录、算出两种 ID 的匹配人数,只是不能换绑过去;算完恢复插件身份。"""
    import json
    helpers = bind.pd.helpers
    for name, fn in bind.real.items():
        monkeypatch.setattr(helpers, name, fn)
    logs = [_logged('N' * 32, 'P' * 32)]
    bots = {'MAIN': bind.bots['MAIN'], 'BACK': bind.bots['BACK'], 'BACK2': _bot(['P5', 'P6'], logs)}
    scope = plugin_scope(bots, ['MAIN'])
    got = json.loads((await bind.pd.bind_match_handler(None)).text)['bots']
    assert {a: (m['openid'], m['union'], m['id_state'], m['known_users']) for a, m in got.items()} == {'MAIN': (8, 0, 'same', 0), 'BACK': (0, 3, 'linked', 4), 'BACK2': (2, 0, 'linked', 1)}
    assert scope.get() == 'plugin' and helpers.get_bot('BACK') is None
    status, body = await _bind_call(bind, appid='BACK', id_type='union_openid')
    assert status == 400 and '插件模块' in body['message'] and bind.calls == []


async def test_bind_by_either_id(bind):
    """审计写明换绑前后的机器人与 ID 类型,拿不到昵称的只写 appid。"""
    assert (await _bind_call(bind, appid='BACK', id_type='union_openid'))[1] == {'success': True, 'warning': False, 'message': '已绑定'}
    await _bind_call(bind, appid='OTHER')
    assert bind.calls == [('BACK', 'union_openid'), ('OTHER', 'openid')]
    assert [a[:3] for a, _k in bind.audits] == [('config', '换绑机器人', '主机 MAIN（OpenID） → 备用机 BACK（统一 ID）'), ('config', '换绑机器人', '备用机 BACK（统一 ID） → OTHER（OpenID）')]


@pytest.mark.parametrize('current, before', [('MAIN', '未绑定（自动使用 主机 MAIN）'), ('AUTO', '未绑定（自动使用 AUTO）'), ('', '未绑定')])
async def test_first_binding_is_audited_with_the_bot_used_so_far(bind, monkeypatch, current, before):
    """没绑定过时写自动用着的那个;写盘失败的那次也记下从什么换到什么。"""
    from plugins.LGTBot_ElainaBot.mod import state
    monkeypatch.setattr(state, 'bind_bot_appid', '')
    monkeypatch.setattr(bind.pd.helpers, 'get_bound_appid', lambda: current)
    monkeypatch.setattr(bind.pd._config, 'persist_bind', lambda *a: (False, '写入失败'))
    assert (await _bind_call(bind, appid='OTHER'))[1]['success'] is False
    assert bind.audits == [(('config', '换绑机器人', f'{before} → OTHER（OpenID）; 写入失败'), {'ok': False, 'result': ''})]


def test_panel_data_tells_which_bot_is_serving(bind, monkeypatch):
    """二次确认要写明哪个机器人停止服务:没绑定时给出自动用着的那个,与「有没有绑定」分开。"""
    import json
    from plugins.LGTBot_ElainaBot.mod import state
    monkeypatch.setattr(state, 'bind_bot_appid', '')
    monkeypatch.setattr(bind.pd.helpers, 'get_bound_appid', lambda: 'AUTO')
    data = json.loads(bind.pd.get_data().replace('<\\/', '</'))
    assert (data['bind_configured'], data['bind_current']) == ('', 'AUTO')


async def test_bind_warns_when_the_engine_still_calls_old_code(bind, monkeypatch):
    """★ 热重载后沿用旧引擎:引擎发消息走的还是旧模块里的绑定,提示要重启引擎,审计记警告。"""
    from plugins.LGTBot_ElainaBot.mod import state
    monkeypatch.setattr(state, 'engine_reused', True)
    _status, body = await _bind_call(bind, appid='BACK', id_type='union_openid')
    assert body['success'] and body['warning'] is True and '重启引擎' in body['message']
    assert bind.audits[0][1]['result'] == bind.pd.audit.WARN


def test_group_remark_found_under_either_bots_openid(monkeypatch, union_bind):
    """群备注由主框架按各机器人的群 OpenID 记:绑定统一 ID 时,绑定机器人名下的优先,主机器人名下的也认。"""
    pd = _pd()
    union_bind('N1', 'P1', group=True)
    union_bind('N2', 'P2', group=True)
    monkeypatch.setattr(pd, '_group_remarks', lambda: {'N1': {'name': '新备注'}, 'P1': {'name': '旧备注'}, 'P2': '老群'})
    monkeypatch.setattr(pd.userinfo, 'get_group_names', lambda gids: {})
    assert pd.group_names(['P1', 'P2', 'P3']) == {'P1': '新备注', 'P2': '老群'}
