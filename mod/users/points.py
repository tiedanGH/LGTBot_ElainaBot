#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玩家胜点 —— 胜点开放群聊里计分对局的第一名按当天第几次第一获得胜点,面板查看与调整。

数据在 ``data/points/``:
  · ``points.json`` 玩家胜点 ``{openid: 胜点}``,为 0 的不留
  · ``config.json`` 胜点配置 ``{reset, values, groups, group_notes}``:``reset`` 每天几点重新计数(HH:MM),``values`` 当天第 N 次第一获得第 N 个数值,超出的不再获得,``groups`` 开放群聊(与头衔获取的开放群聊分开)及其注释
  · ``daily.json`` 当天每人第一的次数 ``{day, counts}``,``day`` 按重置时间换算
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timedelta

from .. import boot, identity
from ..helpers import split_note, valid_openid
from .titles import _JsonFile

CONFIG_DEFAULTS = {'reset': '00:00', 'values': [1, 1, 1, 2, 2, 2, 3, 3, 3, 20], 'groups': [], 'group_notes': {}}
VALUES_MAX = 50
VALUE_MAX = 10000
POINTS_MAX = 100000000
BATCH_MAX = 200
# 面板调整的三种操作
OPS = {'add': '增加', 'sub': '减少', 'set': '设为'}

_DIR = os.path.join(boot.DATA_DIR, 'points')
_points = _JsonFile(os.path.join(_DIR, 'points.json'), dict)
_config = _JsonFile(os.path.join(_DIR, 'config.json'), dict)
_daily = _JsonFile(os.path.join(_DIR, 'daily.json'), dict)
# 全部文件共用一把锁;锁内只调 *_unlocked
_lock = threading.Lock()
_RESET_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')


def data_dir() -> str:
    return _DIR


def _int(v, lo: int, hi: int) -> int | None:
    """lo–hi 之间的整数(不收 bool);不合法返回 None。"""
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        return None
    return v


def _balance(pts: dict, openid: str) -> int:
    v = pts.get(openid)
    return v if _int(v, 1, POINTS_MAX) else 0


# ──────── 配置 ────────────────────────────────────────────────────────────

def _config_unlocked() -> dict:
    """读到的胜点配置规整成合法形状,坏的字段用默认值。"""
    raw = _config.load()
    reset, values, groups, notes = raw.get('reset'), raw.get('values'), raw.get('groups'), raw.get('group_notes')
    ok = isinstance(values, list) and len(values) <= VALUES_MAX and all(_int(v, 0, VALUE_MAX) is not None for v in values)
    groups = list(dict.fromkeys(g for g in groups if valid_openid(g))) if isinstance(groups, list) else []
    notes = notes if isinstance(notes, dict) else {}
    return {'reset': reset if isinstance(reset, str) and _RESET_RE.match(reset) else CONFIG_DEFAULTS['reset'],
            'values': list(values) if ok else list(CONFIG_DEFAULTS['values']),
            'groups': groups,
            'group_notes': {g: notes[g] for g in groups if isinstance(notes.get(g), str) and notes[g].strip()}}


def config() -> dict:
    """胜点配置(副本):``reset`` 每天几点重新计数,``values`` 当天第 N 次第一获得的胜点,``groups`` 开放群聊,``group_notes`` 开放群聊的注释(群 openid → 注释)。"""
    with _lock:
        return _config_unlocked()


def set_config(cfg) -> str | None:
    """面板保存胜点配置,不合法时返回原因(不写盘)。``groups`` 每项是文本框里的一行,行尾「空格 + #」之后是该群的注释。"""
    if not isinstance(cfg, dict):
        return '胜点配置格式错误'
    reset, values, groups = cfg.get('reset'), cfg.get('values'), cfg.get('groups')
    if not isinstance(reset, str) or not _RESET_RE.match(reset):
        return '重置时间应为 HH:MM'
    if not isinstance(values, list):
        return '每日胜点格式错误'
    if len(values) > VALUES_MAX:
        return f'每日胜点最多 {VALUES_MAX} 个'
    bad = next((i for i, v in enumerate(values, 1) if _int(v, 0, VALUE_MAX) is None), 0)
    if bad:
        return f'每日胜点第 {bad} 个应为 0–{VALUE_MAX} 的整数'
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        return '开放群聊格式错误'
    rows = [(identity.accept(g, group=True), note) for g, note in map(split_note, filter(str.strip, groups))]
    bad = next((i for i, (g, _note) in enumerate(rows, 1) if not valid_openid(g)), 0)
    if bad:
        return f'开放群聊第 {bad} 行不是有效的群 OpenID（应为 32 位字母或数字）'
    notes = {}
    for g, note in rows:
        if note:
            notes.setdefault(g, note)
    with _lock:
        _config.save({'reset': reset, 'values': values, 'groups': list(dict.fromkeys(g for g, _note in rows)), 'group_notes': notes})
    return None


# ──────── 胜利获得 ────────────────────────────────────────────────────────

def _day(reset: str, now: datetime | None = None) -> str:
    """按重置时间换算的「当天」:重置时间之前算前一天。"""
    h, m = map(int, reset.split(':'))
    return ((now or datetime.now()) - timedelta(hours=h, minutes=m)).strftime('%Y-%m-%d')


def _counts_unlocked(day: str) -> dict:
    """当天每人第一的次数(记录不是当天的就是空的)。"""
    raw = _daily.load()
    counts = raw.get('counts') if raw.get('day') == day else None
    return {k: v for k, v in counts.items() if _int(v, 1, 1 << 31)} if isinstance(counts, dict) else {}


def enabled(gid: str) -> bool:
    """这个群的计分第一名能不能获得胜点:是胜点开放群聊,且配置里有大于 0 的胜点。"""
    cfg = config()
    return bool(gid) and gid in cfg['groups'] and any(cfg['values'])


def award_win(openid: str, now: datetime | None = None) -> dict | None:
    """计分第一名记一次,返回 ``{nth, gained, points}``(当天第几次、这次获得、获得后的胜点);当天第几次超出配置或对应的胜点为 0 时只计次,返回 None。"""
    with _lock:
        cfg = _config_unlocked()
        day = _day(cfg['reset'], now)
        counts = _counts_unlocked(day)
        nth = counts.get(openid, 0) + 1
        counts[openid] = nth
        _daily.save({'day': day, 'counts': counts})
        gained = cfg['values'][nth - 1] if nth <= len(cfg['values']) else 0
        if not gained:
            return None
        pts = dict(_points.load())
        total = min(_balance(pts, openid) + gained, POINTS_MAX)
        pts[openid] = total
        _points.save(pts)
    return {'nth': nth, 'gained': gained, 'points': total}


def win_notice(award: dict) -> str:
    """获得胜点的提示,接在头衔获取提示后面;没有头衔获取时单独成条。"""
    return f'胜点 +{award["gained"]}（今日第 {award["nth"]} 次），当前 {award["points"]}'


# ──────── 查看与面板调整 ──────────────────────────────────────────────────

def all_points() -> dict:
    """全部玩家的胜点 ``{openid: 胜点}``(副本)。"""
    with _lock:
        pts = _points.load()
        return {k: _balance(pts, k) for k in pts if _balance(pts, k)}


def today_counts(now: datetime | None = None) -> dict:
    """当天每人第一的次数 ``{openid: 次数}``(副本)。"""
    with _lock:
        return _counts_unlocked(_day(_config_unlocked()['reset'], now))


def balance(openid: str) -> int:
    with _lock:
        return _balance(_points.load(), openid)


def _save_balance_unlocked(openid: str, value: int) -> None:
    raw = _points.load()
    pts = {k: _balance(raw, k) for k in raw}
    pts[openid] = value
    _points.save({k: v for k, v in pts.items() if v})


def spend(openid: str, amount: int) -> int | None:
    """商店购买扣胜点:够扣时扣掉并返回剩下的胜点,不够或数额不合法返回 None、不改。"""
    if _int(amount, 0, POINTS_MAX) is None:
        return None
    with _lock:
        left = _balance(_points.load(), openid) - amount
        if left < 0:
            return None
        _save_balance_unlocked(openid, left)
    return left


def refund(openid: str, amount: int) -> None:
    """退回 ``spend`` 扣掉的胜点(买到的东西没能放进背包时)。"""
    with _lock:
        _save_balance_unlocked(openid, min(_balance(_points.load(), openid) + amount, POINTS_MAX))


def apply_changes(rows) -> tuple[list, str | None]:
    """面板调整胜点:``rows`` 每项 ``{openid, op, value}``,``op`` 见 ``OPS``;全部校验通过才一起写盘。

    同一玩家写了多行时按顺序叠加,减到负数时报错、不写盘。返回有变化的玩家 ``[{openid, before, after}]``。
    """
    if not isinstance(rows, list) or not rows:
        return [], '没有要调整的玩家'
    if len(rows) > BATCH_MAX:
        return [], f'一次最多调整 {BATCH_MAX} 行'
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or not valid_openid(r.get('openid')):
            return [], f'第 {i} 行的 OpenID 应为 32 位字母或数字'
        if r.get('op') not in OPS:
            return [], f'第 {i} 行的操作格式错误'
        if _int(r.get('value'), 0, POINTS_MAX) is None:
            return [], f'第 {i} 行的数值应为 0–{POINTS_MAX} 的整数'
    with _lock:
        pts = dict(_points.load())
        before = {}
        for i, r in enumerate(rows, 1):
            uid, op, v = r['openid'], r['op'], r['value']
            old = _balance(pts, uid)
            new = old + v if op == 'add' else old - v if op == 'sub' else v
            if new < 0:
                return [], f'第 {i} 行减少后胜点为负数'
            before.setdefault(uid, old)
            pts[uid] = min(new, POINTS_MAX)
        changed = [{'openid': uid, 'before': b, 'after': _balance(pts, uid)} for uid, b in before.items() if _balance(pts, uid) != b]
        if changed:
            _points.save({k: _balance(pts, k) for k in pts if _balance(pts, k)})
    return changed, None
