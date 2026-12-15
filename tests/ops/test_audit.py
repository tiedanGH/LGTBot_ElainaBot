#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""audit 模块测试 —— 落盘 / 排序 / 保留期清理 / 损坏容错 / 静默失败 / 并发。

被测重点:
  · record() 原子落盘,字段类型正确,detail 截 DETAIL_MAX 字符
  · 文件内正序存储,get_entries() 新 → 旧
  · 超过保留期的记录在下次写入时清理,条数本身不设上限
  · 损坏文件(非法 JSON / 根非 list)→ 改名 .corrupt_* 留证 + 从空续记,不抛
  · 写盘失败时 record() 静默(永不影响业务)
  · 中文 / emoji 往返无损;多线程并发不死锁不丢条
"""

from __future__ import annotations

import json
import glob
import os
import shutil
import threading
import time

import pytest

# conftest.py 已 inject 假 boot,这里安全 import
from plugins.LGTBot_ElainaBot.mod.ops import audit


@pytest.fixture(autouse=True)
def _clean_audit_dir():
    """每个测试前后清空审计目录(含 .corrupt_* / .tmp 残留)。"""
    shutil.rmtree(audit.AUDIT_DIR, ignore_errors=True)
    yield
    shutil.rmtree(audit.AUDIT_DIR, ignore_errors=True)


def _read_file() -> list:
    with open(audit.AUDIT_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)


# ─────────────────────────────────────────────────────────────────────────
# 1-2. 基本落盘 + 字段 + 顺序
# ─────────────────────────────────────────────────────────────────────────


def test_record_creates_valid_file_with_expected_fields():
    audit.record('build', '完整编译', '已启动 (PID 42)', ok=True, src=audit.SRC_PANEL)

    assert os.path.isfile(audit.AUDIT_PATH)
    entries = _read_file()
    assert isinstance(entries, list) and len(entries) == 1
    e = entries[0]
    assert isinstance(e['ts'], int)
    assert e['cat'] == 'build'
    assert e['action'] == '完整编译'
    assert e['detail'] == '已启动 (PID 42)'
    assert e['ok'] is True
    assert e['src'] == '面板'
    # 成功路径不留 .tmp 残留
    assert not os.path.exists(audit.AUDIT_PATH + '.tmp')


def test_detail_truncated_to_max_chars():
    rid = audit.record('config', '保存 config.yaml', 'x' * (audit.DETAIL_MAX + 100))
    assert len(_read_file()[0]['detail']) == audit.DETAIL_MAX
    assert audit.finish(rid, True, 'y' * (audit.DETAIL_MAX + 100)) is True
    assert _read_file()[0]['detail'] == 'y' * audit.DETAIL_MAX


def test_file_stores_oldest_first_and_get_entries_newest_first():
    for name in ('第一', '第二', '第三'):
        audit.record('cache', name)
    assert [e['action'] for e in _read_file()] == ['第一', '第二', '第三']
    assert [e['action'] for e in audit.get_entries()] == ['第三', '第二', '第一']


# ─────────────────────────────────────────────────────────────────────────
# 3. 保留期清理
# ─────────────────────────────────────────────────────────────────────────


def test_retention_window_is_one_month():
    """★ 需求就是「保留一个月」—— 其余用例全按 RETENTION_S 相对表达,常量本身被顺手调走时只有这里能发现。"""
    assert audit.RETENTION_DAYS == 30
    assert audit.RETENTION_S == 30 * 86400


def _seed(entries: list) -> None:
    """直接预置文件(逐条 record 会做 N 次全量重写,没必要)。"""
    os.makedirs(audit.AUDIT_DIR, exist_ok=True)
    with open(audit.AUDIT_PATH, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False)


def _entry(ts: int, action: str) -> dict:
    return {'ts': ts, 'cat': 'cache', 'action': action, 'detail': '',
            'ok': True, 'src': '面板'}


def test_records_past_the_retention_window_are_dropped_on_the_next_write(monkeypatch):
    now = int(time.time())
    # 冻结时钟:record() 自己取当前时间,预置和写入之间跨过一秒时,边界那条会多出一秒被清掉
    monkeypatch.setattr(audit.time, 'time', lambda: float(now))
    _seed([_entry(now - audit.RETENTION_S - 1, '一个月零一秒前'),
           _entry(now - audit.RETENTION_S, '正好一个月前'),
           _entry(now - 86400, '昨天')])

    audit.record('cache', '刚刚')

    # 边界那条留下:清理的是「超过」保留期的,不是「到达」
    assert [e['action'] for e in _read_file()] == ['正好一个月前', '昨天', '刚刚']


def test_entry_count_itself_is_not_capped():
    """★ 条数无上限 —— 只要在保留期内,多少条都留着。"""
    now = int(time.time())
    _seed([_entry(now - 3600, f'a{i}') for i in range(2000)])

    audit.record('cache', 'a2000')

    entries = _read_file()
    assert len(entries) == 2001
    assert entries[0]['action'] == 'a0' and entries[-1]['action'] == 'a2000'


def test_entries_without_a_usable_timestamp_are_never_dropped():
    """★ 审计流宁可留一条日期不明的记录 —— 时间解析不出来就删掉,等于给了「把 ts 写坏就能抹掉记录」这条自毁路径。"""
    now = int(time.time())
    _seed([{'cat': 'cache', 'action': '没有 ts', 'detail': '', 'ok': True, 'src': '面板'},
           _entry('不是数字', 'ts 是字符串'),
           _entry(now - audit.RETENTION_S - 1, '真的过期了')])

    audit.record('cache', '刚刚')

    assert [e['action'] for e in _read_file()] == ['没有 ts', 'ts 是字符串', '刚刚']


# ─────────────────────────────────────────────────────────────────────────
# 4-5. 损坏容错
# ─────────────────────────────────────────────────────────────────────────


def test_corrupt_json_renamed_and_recovers():
    os.makedirs(audit.AUDIT_DIR, exist_ok=True)
    with open(audit.AUDIT_PATH, 'w', encoding='utf-8') as f:
        f.write('{ not valid json !!!')

    assert audit.get_entries() == []                       # 不抛
    corrupts = glob.glob(audit.AUDIT_PATH + '.corrupt_*')
    assert len(corrupts) == 1                              # 现场留证
    assert not os.path.exists(audit.AUDIT_PATH)            # 原文件已移走

    audit.record('backup', '创建备份', 'x.zip')             # 从空续记
    assert [e['action'] for e in _read_file()] == ['创建备份']


def test_valid_json_but_dict_root_treated_as_corrupt():
    os.makedirs(audit.AUDIT_DIR, exist_ok=True)
    with open(audit.AUDIT_PATH, 'w', encoding='utf-8') as f:
        json.dump({'not': 'a list'}, f)

    assert audit.get_entries() == []
    assert glob.glob(audit.AUDIT_PATH + '.corrupt_*')


# ─────────────────────────────────────────────────────────────────────────
# 6. record 永不抛
# ─────────────────────────────────────────────────────────────────────────


def test_record_swallows_write_failure(monkeypatch):
    def _boom(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(audit.os, 'replace', _boom)

    audit.record('build', '完整编译')          # 不应抛出
    assert not os.path.exists(audit.AUDIT_PATH)

    monkeypatch.undo()
    audit.record('build', '完整编译')          # 恢复后正常
    assert len(_read_file()) == 1


# ─────────────────────────────────────────────────────────────────────────
# 7. 中文 / emoji 往返
# ─────────────────────────────────────────────────────────────────────────


def test_unicode_round_trip():
    detail = '🚧 维护模式已启用:新游戏创建已禁用 → 「测试」'
    audit.record('restart', '计划重启模式', detail, src=audit.SRC_CMD)
    got = audit.get_entries()[0]
    assert got['detail'] == detail
    assert got['src'] == '指令'
    # 落盘为非转义 UTF-8(ensure_ascii=False)
    with open(audit.AUDIT_PATH, 'r', encoding='utf-8') as f:
        assert '维护模式' in f.read()


# ─────────────────────────────────────────────────────────────────────────
# 8. 并发
# ─────────────────────────────────────────────────────────────────────────


def test_concurrent_records_no_deadlock_no_loss():
    threads = [
        threading.Thread(target=lambda i=i: [audit.record('cache', f't{i}-{j}')
                                             for j in range(25)])
        for i in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), '并发 record 疑似死锁'
    assert len(_read_file()) == 200


# ─────────────────────────────────────────────────────────────────────────
# 9-10. file_status
# ─────────────────────────────────────────────────────────────────────────


def test_file_status_empty():
    assert audit.file_status() == {'count': 0, 'oldest_ts': None, 'size_bytes': 0}


def test_file_status_matches_file():
    audit.record('config', '换绑机器人', '→ 10001')
    audit.record('config', '换绑机器人', '→ 10002')
    st = audit.file_status()
    entries = _read_file()
    assert st['count'] == 2
    assert st['oldest_ts'] == entries[0]['ts']
    assert st['size_bytes'] == os.path.getsize(audit.AUDIT_PATH)


# ─────────────────────────────────────────────────────────────────────────
# 11. 类别 / 来源常量 —— page_audit 的徽标与筛选按钮全靠它们
# ─────────────────────────────────────────────────────────────────────────


def test_categories_entries_are_emoji_label_pairs():
    """page_audit._payload 直接解包成 (emoji, label),形状错了会 ValueError。"""
    for cat, val in audit.CATEGORIES.items():
        assert isinstance(cat, str) and cat
        emoji, label = val                     # 解包即校验二元组
        assert emoji and label


def test_source_constants_are_distinct():
    """四个来源在面板上各有徽标配色,值重复会让 API / 自动触发的记录混进面板类。"""
    srcs = [audit.SRC_PANEL, audit.SRC_CMD, audit.SRC_AUTO, audit.SRC_API]
    assert len(set(srcs)) == 4 and all(isinstance(s, str) and s for s in srcs)


def test_record_defaults_to_panel_source_and_ok():
    """省略 ok / src 时的默认值 —— 大多数面板端点都靠这个默认。"""
    audit.record('cache', '清理缓存')
    e = _read_file()[-1]
    assert e['ok'] is True and e['src'] == audit.SRC_PANEL and e['detail'] == ''


# ─────────────────────────────────────────────────────────────────────────
# 等待中的记录:record(pending=True) → finish(id, …)
# ─────────────────────────────────────────────────────────────────────────


def test_pending_record_is_rewritten_in_place_by_finish():
    """★ 结果要过一阵才知道的操作:先记「等待中」,finish 按 id 改写**同一条**(时间不动、不新增),别的记录不受影响。"""
    audit.record('cache', '清理缓存')
    rid = audit.record('build', '完整编译', '已启动 (PID 42)', pending=True)
    assert rid
    before = _read_file()
    assert before[-1]['pending'] is True and 'pending' not in before[0]
    assert audit.finish(rid, False, '编译失败 (PID 42，退出码 2)') is True
    after = _read_file()
    assert len(after) == 2 and after[0] == before[0]
    e = after[-1]
    assert 'pending' not in e and e['ok'] is False
    assert e['detail'] == '编译失败 (PID 42，退出码 2)' and e['ts'] == before[-1]['ts']


def test_partial_and_warn_results_are_kept_and_outcome_maps_counts():
    """★ 成功 / 失败之外的两种结果:有成有败记部分成功(ok 为假),做成了带警告记警告(ok 为真);别的值不记,finish 能改写或清掉结果。"""
    assert audit.outcome(3, 0) == {'ok': True, 'result': ''}
    assert audit.outcome(0, 2) == {'ok': False, 'result': ''}
    assert audit.outcome(2, 1) == {'ok': False, 'result': audit.PARTIAL}
    audit.record('schedule', '推送统计订阅', 'x', **audit.outcome(2, 1))
    audit.record('config', '保存 config.yaml', 'y', result=audit.WARN)
    audit.record('config', '保存 config.yaml', 'z', result='bogus')
    partial, warn, bogus = _read_file()[-3:]
    assert (partial['ok'], partial['result']) == (False, 'partial') and (warn['ok'], warn['result']) == (True, 'warn') and 'result' not in bogus
    rid = audit.record('schedule', '推送统计订阅', 'a', **audit.outcome(1, 1))
    assert audit.finish(rid, detail='b', **audit.outcome(2, 0)) and 'result' not in _read_file()[-1]
    assert audit.finish(rid, detail='c', **audit.outcome(2, 1)) and _read_file()[-1]['result'] == 'partial'


def test_finish_with_unknown_or_empty_id_changes_nothing():
    rid = audit.record('build', '完整编译', '已启动 (PID 42)', pending=True)
    snapshot = _read_file()
    assert audit.finish('', True, 'x') is False
    assert audit.finish('not-an-id', True, 'x') is False
    assert _read_file() == snapshot
    assert audit.finish(rid, True, '编译成功 (PID 42)') is True


def test_finish_swallows_write_failure(monkeypatch):
    rid = audit.record('build', '完整编译', '已启动 (PID 42)', pending=True)

    def _boom(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(audit.os, 'replace', _boom)
    assert audit.finish(rid, True, '编译成功 (PID 42)') is False      # 不应抛出
    assert _read_file()[-1]['pending'] is True
