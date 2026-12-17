#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""audit 模块测试 —— 落库 / 排序 / 保留期清理 / 损坏容错 / 静默失败 / 并发 / 筛选分页。

被测重点:
  · record() 落库即提交,字段类型正确,detail 截 DETAIL_MAX 字符,actor 只在有值时出现
  · get_entries() / query() 新 → 旧,同一秒内按记录先后
  · 超过保留期(一年)的记录在下次写入时清理,条数本身不设上限
  · 库文件损坏 → 改名 .corrupt_* 留证 + 从空续记,不抛
  · 写库失败时 record() 静默(永不影响业务)
  · 中文 / emoji 往返无损;多线程并发不死锁不丢条
  · query() 按类别 / 来源 / 结果 / 操作者筛选:同一排内并集,来源与操作者同属一排,不同排之间交集;分页取得到总条数
"""

from __future__ import annotations

import glob
import os
import shutil
import sqlite3
import threading
import time

import pytest

# conftest.py 已 inject 假 boot,这里安全 import
from plugins.LGTBot_ElainaBot.mod.ops import audit


@pytest.fixture(autouse=True)
def _clean_audit_dir():
    """每个测试前后清空审计目录(含 .corrupt_* 残留)。"""
    shutil.rmtree(audit.AUDIT_DIR, ignore_errors=True)
    yield
    shutil.rmtree(audit.AUDIT_DIR, ignore_errors=True)


def _actions() -> list:
    return [e['action'] for e in audit.get_entries()]


def _seed(rows: list) -> None:
    """直接往库里插 (ts, action) 预置记录,不经 record()(它会按当前时间写)。"""
    con = audit._connect()
    with con:
        con.executemany("INSERT INTO audit (id, ts, cat, action) VALUES (?, ?, 'cache', ?)", [(f'seed{i}', ts, a) for i, (ts, a) in enumerate(rows)])
    con.close()


# ─────────────────────────────────────────────────────────────────────────
# 1-2. 基本落库 + 字段 + 顺序
# ─────────────────────────────────────────────────────────────────────────


def test_record_creates_db_with_expected_fields():
    rid = audit.record('build', '完整编译', '已启动 (PID 42)', ok=True, src=audit.SRC_PANEL)

    assert os.path.isfile(audit.AUDIT_PATH) and len(rid) == 32
    (e,) = audit.get_entries()
    assert isinstance(e['ts'], int)
    assert e == {'id': rid, 'ts': e['ts'], 'cat': 'build', 'action': '完整编译', 'detail': '已启动 (PID 42)', 'ok': True, 'src': '面板'}


def test_optional_fields_appear_only_when_set():
    audit.record('build', '完整编译', pending=True)
    audit.record('backup', '自动备份', result=audit.WARN, src=audit.SRC_AUTO)
    audit.record('config', '保存配置', actor='alice', src='子账号')
    audit.record('cache', '清理缓存', result='bogus')
    e4, e3, e2, e1 = audit.get_entries()
    assert e1['pending'] is True and 'result' not in e1
    assert e2['result'] == audit.WARN and 'pending' not in e2
    assert e3['actor'] == 'alice' and e3['src'] == '子账号'
    assert 'result' not in e4 and 'actor' not in e4                 # 不认识的 result 不记


def test_detail_truncated_to_max_chars():
    rid = audit.record('config', '保存 config.yaml', 'x' * (audit.DETAIL_MAX + 100))
    assert len(audit.get_entries()[0]['detail']) == audit.DETAIL_MAX
    assert audit.finish(rid, True, 'y' * (audit.DETAIL_MAX + 100)) is True
    assert audit.get_entries()[0]['detail'] == 'y' * audit.DETAIL_MAX


def test_entries_newest_first_and_same_second_by_insertion(monkeypatch):
    monkeypatch.setattr(audit.time, 'time', lambda: 1765000000.0)
    for name in ('第一', '第二', '第三'):
        audit.record('cache', name)
    assert _actions() == ['第三', '第二', '第一']


def test_finish_rewrites_result_and_settles_pending():
    rid = audit.record('build', '完整编译', '已启动', pending=True)
    assert audit.finish(rid, False, '编译失败', result=audit.PARTIAL) is True
    (e,) = audit.get_entries()
    assert (e['ok'], e['detail'], e.get('result'), 'pending' in e) == (False, '编译失败', audit.PARTIAL, False)
    assert audit.finish(rid, True, '编译成功') is True and 'result' not in audit.get_entries()[0]
    assert audit.finish('', True, 'x') is False and audit.finish('nope', True, 'x') is False


# ─────────────────────────────────────────────────────────────────────────
# 3. 保留期清理
# ─────────────────────────────────────────────────────────────────────────


def test_retention_window_is_one_year():
    """★ 需求就是「保留一年」—— 其余用例全按 RETENTION_S 相对表达,常量本身被顺手调走时只有这里能发现。"""
    assert audit.RETENTION_DAYS == 365
    assert audit.RETENTION_S == 365 * 86400


def test_records_past_the_retention_window_are_dropped_on_the_next_write(monkeypatch):
    now = int(time.time())
    # 冻结时钟:record() 自己取当前时间,预置和写入之间跨过一秒时,边界那条会多出一秒被清掉
    monkeypatch.setattr(audit.time, 'time', lambda: float(now))
    _seed([(now - audit.RETENTION_S - 1, '一年零一秒前'), (now - audit.RETENTION_S, '正好一年前'), (now - 86400, '昨天')])

    audit.record('cache', '刚刚')

    # 边界那条留下:清理的是「超过」保留期的,不是「到达」
    assert _actions() == ['刚刚', '昨天', '正好一年前']


def test_entry_count_itself_is_not_capped():
    """★ 条数无上限 —— 只要在保留期内,多少条都留着。"""
    now = int(time.time())
    _seed([(now - 3600, f'a{i}') for i in range(2000)])

    audit.record('cache', 'a2000')

    assert audit.file_status()['count'] == 2001 and _actions()[0] == 'a2000'


# ─────────────────────────────────────────────────────────────────────────
# 4. 损坏容错
# ─────────────────────────────────────────────────────────────────────────


def test_corrupt_db_renamed_and_recovers():
    os.makedirs(audit.AUDIT_DIR, exist_ok=True)
    with open(audit.AUDIT_PATH, 'wb') as f:
        f.write(b'not a sqlite database at all' * 100)

    assert audit.get_entries() == []                       # 不抛
    assert len(glob.glob(audit.AUDIT_PATH + '.corrupt_*')) == 1   # 现场留证

    audit.record('backup', '创建备份', 'x.zip')             # 从空续记
    assert _actions() == ['创建备份']


# ─────────────────────────────────────────────────────────────────────────
# 5. record / finish / 查询 永不抛
# ─────────────────────────────────────────────────────────────────────────


def test_record_swallows_db_failure(monkeypatch):
    def _boom(*a, **k):
        raise sqlite3.OperationalError('disk I/O error')
    monkeypatch.setattr(audit.sqlite3, 'connect', _boom)

    assert audit.record('build', '完整编译') == ''          # 不应抛出
    assert audit.finish('x', True, 'y') is False
    assert audit.query() == ([], 0) and audit.get_entries() == [] and audit.list_actors() == []
    assert audit.file_status() == {'count': 0, 'oldest_ts': None, 'size_bytes': 0}

    monkeypatch.undo()
    audit.record('build', '完整编译')                      # 恢复后正常
    assert _actions() == ['完整编译']


# ─────────────────────────────────────────────────────────────────────────
# 6. 中文 / emoji 往返
# ─────────────────────────────────────────────────────────────────────────


def test_unicode_round_trip():
    detail = '🚧 维护模式已启用:新游戏创建已禁用 → 「测试」'
    audit.record('restart', '计划重启模式', detail, src=audit.SRC_CMD)
    got = audit.get_entries()[0]
    assert got['detail'] == detail and got['src'] == '指令'


# ─────────────────────────────────────────────────────────────────────────
# 7. 并发
# ─────────────────────────────────────────────────────────────────────────


def test_concurrent_records_no_deadlock_no_loss():
    threads = [threading.Thread(target=lambda i=i: [audit.record('cache', f't{i}-{j}') for j in range(25)]) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), '并发 record 疑似死锁'
    assert audit.file_status()['count'] == 200


# ─────────────────────────────────────────────────────────────────────────
# 8. 筛选与分页
# ─────────────────────────────────────────────────────────────────────────


def test_query_filters_by_rows_and_pages(monkeypatch):
    """★ 同一排内并集、不同排之间交集;来源与操作者同属一排;结果按面板的显示分成功 / 失败 / 部分 / 警告 / 等待。"""
    clock = iter(range(1765000000, 1765000100))
    monkeypatch.setattr(audit.time, 'time', lambda: float(next(clock)))
    audit.record('build', 'b-ok', src=audit.SRC_PANEL)
    audit.record('build', 'b-err', ok=False, src=audit.SRC_API)
    audit.record('backup', 'k-partial', ok=False, src=audit.SRC_AUTO, result=audit.PARTIAL)
    audit.record('backup', 'k-warn', src=audit.SRC_AUTO, result=audit.WARN)
    audit.record('build', 'b-pending', src=audit.SRC_PANEL, pending=True)
    audit.record('config', 'c-sub', src='子账号', actor='alice')
    audit.record('config', 'c-sub2', ok=False, src='子账号', actor='bob')

    acts = lambda **kw: [e['action'] for e in audit.query(**kw)[0]]
    assert acts(cats=['build']) == ['b-pending', 'b-err', 'b-ok']
    assert acts(cats=['build', 'backup']) == ['b-pending', 'k-warn', 'k-partial', 'b-err', 'b-ok']
    assert acts(srcs=[audit.SRC_AUTO], actors=['alice']) == ['c-sub', 'k-warn', 'k-partial']      # 来源与操作者取并集
    assert acts(results=['ok']) == ['c-sub', 'b-ok']
    assert acts(results=['err']) == ['c-sub2', 'b-err']
    assert acts(results=['partial', 'warn', 'pending']) == ['b-pending', 'k-warn', 'k-partial']
    assert acts(cats=['config'], results=['err']) == ['c-sub2']                                 # 不同排取交集
    assert audit.list_actors() == ['alice', 'bob']

    page1, total = audit.query(limit=3)
    page3, _ = audit.query(offset=6, limit=3)
    assert total == 7 and [e['action'] for e in page1] == ['c-sub2', 'c-sub', 'b-pending'] and [e['action'] for e in page3] == ['b-ok']


# ─────────────────────────────────────────────────────────────────────────
# 9-10. file_status
# ─────────────────────────────────────────────────────────────────────────


def test_file_status_empty():
    assert audit.file_status() == {'count': 0, 'oldest_ts': None, 'size_bytes': os.path.getsize(audit.AUDIT_PATH)}


def test_file_status_matches_db():
    audit.record('config', '换绑机器人', '→ 10001')
    audit.record('config', '换绑机器人', '→ 10002')
    st = audit.file_status()
    assert st['count'] == 2
    assert st['oldest_ts'] == audit.get_entries()[-1]['ts']
    assert st['size_bytes'] == os.path.getsize(audit.AUDIT_PATH) > 0


# ─────────────────────────────────────────────────────────────────────────
# 11. 类别 / 来源常量 —— page_audit 的徽标与筛选按钮全靠它们
# ─────────────────────────────────────────────────────────────────────────


def test_categories_entries_are_emoji_label_pairs():
    """page_audit._payload 直接解包成 (icon, label),形状错了会 ValueError。"""
    for cat, val in audit.CATEGORIES.items():
        assert isinstance(cat, str) and cat
        icon, label = val                      # 解包即校验二元组
        assert icon and label


def test_source_constants_are_distinct():
    """四个来源在面板上各有徽标配色,值重复会让 API / 自动触发的记录混进面板类。"""
    assert len(set(audit.SOURCES)) == 4 and set(audit.SOURCES) == {audit.SRC_PANEL, audit.SRC_CMD, audit.SRC_AUTO, audit.SRC_API}


def test_record_defaults_to_panel_source_and_ok():
    """省略 ok / src 时的默认值 —— 大多数面板端点都靠这个默认。"""
    audit.record('cache', '清理缓存')
    e = audit.get_entries()[0]
    assert e['ok'] is True and e['src'] == audit.SRC_PANEL
