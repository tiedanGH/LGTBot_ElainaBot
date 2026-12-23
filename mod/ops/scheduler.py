#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定时任务 —— 系统任务(每日备份 / 缓存清理 / core 文件清理)、群数据统计订阅与 @全体成员预约的统一调度。

数据在 ``data/schedule.json``:系统任务设置、群订阅、@全体预约、各任务上次执行的结果与近期已结束的预约。

  · 调度循环每 30 秒巡检一次,task 挂在持久 dict:热重载时新模块先取消旧循环再起新的,进程里始终只有一个循环。
  · 每日任务在「今天的执行时刻已过、上次执行(及开关 / 时间的变更)早于这个时刻」时触发;进程重启后当天错过的任务就此补跑,过了零点不补前一天的。
  · 每日备份把最新一份备份的时间也算作上次执行,手动备份过就不再补;群订阅从订阅(或改时间)那一刻算起,今天已过的推送时刻不立刻推。
  · 每个任务单独起 task 并兜住异常,一个失败不拖垮其他任务;同一任务上一次还没结束时不重复触发。
  · @全体预约到点发送;错过发送时刻超过 ``AT_ALL_GRACE_S``(机器人当时不在线)不再补发,记为失败,当天的次数随之释放。
  · 同一天同一推送时刻的群订阅推送合记一条审计,每推完一个群改写一次。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from core.base.logger import get_logger, PLUGIN
from .. import boot, state
from . import audit

log = get_logger(PLUGIN, 'LGTBot')

SCHEDULE_PATH = os.path.join(boot.DATA_DIR, 'schedule.json')

_TICK_S = 30.0
_START_DELAY_S = 60.0          # 加载后等一分钟再巡检,避开启动忙峰
KEEP_DAYS_MAX = 365
AT_ALL_GRACE_S = 600.0         # @全体预约错过发送时刻多久以内仍补发(覆盖短暂重启)
AT_ALL_MAX_AHEAD_DAYS = 7      # @全体最多提前几天预约
HISTORY_MAX = 20               # 保留的已结束预约条数
SUB_DEFAULT_TIME = '23:00'     # 群数据统计订阅的默认推送时间

# 缓存清理可选的缓存种类(webui.pages.dashboard 的缓存键)与面板文案
CACHE_KINDS = {'avatar': '头像', 'gen': '图片', 'match': '赛况'}

# 系统任务:默认设置 + 面板文案;清理放在凌晨备份之前
SYSTEM_JOBS = {
    'backup':        {'label': '每日备份', 'enabled': True, 'time': '06:00'},
    'cache_cleanup': {'label': '缓存清理', 'enabled': True, 'time': '03:00', 'keep_days': 7, 'caches': ['gen', 'match']},
    'core_cleanup':  {'label': 'core 文件清理', 'enabled': True, 'time': '03:30', 'keep_days': 7},
}

_HHMM_RE = re.compile(r'^([01]?\d|2[0-3])[:：]([0-5]\d)$')

# 持久 dict 里的 key:调度循环 / 文件锁 / 正在执行的任务 id / 执行中的 task(留引用防 GC)
_TASK_KEY = 'schedule_task'
_LOCK_KEY = 'schedule_lock'
_RUNNING_KEY = 'schedule_running'
_JOBS_KEY = 'schedule_job_tasks'

# 推送时刻 HH:MM → 最近一批订阅推送合记的审计:{'day', 'id', 'results': [(群, 成败, 说明)]}
_push_audits: dict[str, dict] = {}


def parse_hhmm(text) -> str | None:
    """``H:MM`` / ``HH:MM``(全角冒号也认)→ 规整的 ``HH:MM``;不合法返回 None。"""
    m = _HHMM_RE.match(str(text or '').strip())
    return f'{int(m.group(1)):02d}:{m.group(2)}' if m else None


def _slot(hhmm: str, now: float) -> float:
    """``now`` 当天 ``hhmm`` 这个时刻的时间戳。"""
    h, m = map(int, hhmm.split(':'))
    return datetime.fromtimestamp(now).replace(hour=h, minute=m, second=0, microsecond=0).timestamp()


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _valid_days(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= KEEP_DAYS_MAX


def _valid_caches(v) -> bool:
    return isinstance(v, list) and bool(v) and all(c in CACHE_KINDS for c in v) and len(set(v)) == len(v)


def day_of(ts: float) -> str:
    """时间戳所在的自然日 ``YYYY-MM-DD``(@全体次数按自然日计)。"""
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d')


def _lock() -> threading.Lock:
    return boot._get_persistent().setdefault(_LOCK_KEY, threading.Lock())


def _running() -> set:
    return boot._get_persistent().setdefault(_RUNNING_KEY, set())


# ──────── 数据文件 ────────────────────────────────────────────────────────

def _norm_system(raw) -> dict:
    """存下的设置叠到默认值上,缺的或不合法的项取默认值。"""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for jid, default in SYSTEM_JOBS.items():
        r = raw.get(jid) if isinstance(raw.get(jid), dict) else {}
        item = {'enabled': r['enabled'] if isinstance(r.get('enabled'), bool) else default['enabled'],
                'time': parse_hhmm(r.get('time')) or default['time'],
                'updated_at': _num(r.get('updated_at'))}
        if 'keep_days' in default:
            item['keep_days'] = r['keep_days'] if _valid_days(r.get('keep_days')) else default['keep_days']
        if 'caches' in default:
            item['caches'] = [c for c in CACHE_KINDS if c in r['caches']] if _valid_caches(r.get('caches')) else list(default['caches'])
        out[jid] = item
    return out


def _norm_runs(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {str(k): {'ts': _num(v.get('ts')), 'ok': v.get('ok') if isinstance(v.get('ok'), bool) else None, 'detail': str(v.get('detail') or '')}
            for k, v in raw.items() if isinstance(v, dict)}


def _norm_subs(raw) -> dict:
    out = {}
    for gid, v in (raw if isinstance(raw, dict) else {}).items():
        if isinstance(gid, str) and gid and isinstance(v, dict) and parse_hhmm(v.get('time')):
            out[gid] = {'time': parse_hhmm(v['time']), 'by': str(v.get('by') or ''), 'since': _num(v.get('since'))}
    return out


def _norm_at_all(raw) -> list:
    out = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k] for k in ('id', 'gid', 'content')) and _num(r.get('send_at')):
            out.append({'id': r['id'], 'gid': r['gid'], 'content': r['content'], 'keyboard': r['keyboard'] if isinstance(r.get('keyboard'), dict) else None,
                        'send_at': _num(r['send_at']), 'created_at': _num(r.get('created_at')), 'src': str(r.get('src') or '')})
    return sorted(out, key=lambda r: r['send_at'])


def _norm_history(raw) -> list:
    out = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and isinstance(r.get('gid'), str):
            out.append({'id': str(r.get('id') or ''), 'gid': r['gid'], 'content': str(r.get('content') or ''), 'send_at': _num(r.get('send_at')),
                        'ts': _num(r.get('ts')), 'ok': bool(r.get('ok')), 'detail': str(r.get('detail') or '')})
    return out[:HISTORY_MAX]


def _load_unlocked() -> dict:
    """读 schedule.json 并规整成合法形状;不存在按默认,损坏改名留证后按默认。必须在持有 ``_lock`` 时调用。"""
    try:
        with open(SCHEDULE_PATH, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}
    except Exception as e:
        log.warning(f'[定时任务] schedule.json 解析失败,改名留证后按默认设置: {e}')
        try:
            os.replace(SCHEDULE_PATH, f'{SCHEDULE_PATH}.corrupt_{int(time.time())}')
        except OSError:
            pass
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    return {'system': _norm_system(raw.get('system')), 'subscriptions': _norm_subs(raw.get('subscriptions')),
            'at_all': _norm_at_all(raw.get('at_all')), 'runs': _norm_runs(raw.get('runs')), 'history': _norm_history(raw.get('history'))}


def _save_unlocked(data: dict) -> None:
    os.makedirs(os.path.dirname(SCHEDULE_PATH), exist_ok=True)
    tmp = SCHEDULE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SCHEDULE_PATH)


def _read() -> dict:
    with _lock():
        return _load_unlocked()


# ──────── 系统任务设置 ────────────────────────────────────────────────────

def update_system(job_id: str, enabled=None, hhmm=None, keep_days=None, caches=None) -> str | None:
    """面板改系统任务设置,不合法时返回原因且不写盘。开关或时间变了记下变更时刻:今天已过的执行时刻不会因此立刻触发。"""
    if job_id not in SYSTEM_JOBS:
        return '未知的系统任务'
    if enabled is not None and not isinstance(enabled, bool):
        return '开关格式错误'
    t = None
    if hhmm is not None:
        t = parse_hhmm(hhmm)
        if t is None:
            return '执行时间应为 HH:MM'
    if keep_days is not None:
        if 'keep_days' not in SYSTEM_JOBS[job_id]:
            return '该任务没有保留天数'
        if not _valid_days(keep_days):
            return f'保留天数应为 1–{KEEP_DAYS_MAX} 的整数'
    if caches is not None:
        if 'caches' not in SYSTEM_JOBS[job_id]:
            return '该任务没有缓存种类'
        if not _valid_caches(caches):
            return '至少勾选一类缓存'
    with _lock():
        data = _load_unlocked()
        item = data['system'][job_id]
        before = (item['enabled'], item['time'])
        if enabled is not None:
            item['enabled'] = enabled
        if t is not None:
            item['time'] = t
        if keep_days is not None:
            item['keep_days'] = keep_days
        if caches is not None:
            item['caches'] = [c for c in CACHE_KINDS if c in caches]
        if (item['enabled'], item['time']) != before:
            item['updated_at'] = time.time()
        _save_unlocked(data)
    return None


# ──────── 群数据统计订阅 ──────────────────────────────────────────────────

def subscribe(gid: str, hhmm: str, by: str = '') -> bool:
    """订阅本群每日数据统计,已订阅时改推送时间;返回是否是新订阅。``hhmm`` 须已规整。"""
    with _lock():
        data = _load_unlocked()
        new = gid not in data['subscriptions']
        data['subscriptions'][gid] = {'time': hhmm, 'by': by, 'since': time.time()}
        _save_unlocked(data)
    return new


def unsubscribe(gid: str) -> bool:
    """取消订阅,返回原来是否订阅着。"""
    with _lock():
        data = _load_unlocked()
        if gid not in data['subscriptions']:
            return False
        del data['subscriptions'][gid]
        data['runs'].pop(f'sub:{gid}', None)
        _save_unlocked(data)
    return True


def subscription(gid: str) -> dict | None:
    return _read()['subscriptions'].get(gid)


# ──────── @全体成员预约 ───────────────────────────────────────────────────

def add_at_all(gid: str, content: str, send_at: float, src: str, keyboard: dict | None = None) -> dict:
    """记一条 @全体预约,返回它(带 ``id``)。次数与时间的校验在 messaging.at_all。"""
    item = {'id': uuid.uuid4().hex[:12], 'gid': gid, 'content': content, 'keyboard': keyboard, 'send_at': float(send_at), 'created_at': time.time(), 'src': src}
    with _lock():
        data = _load_unlocked()
        data['at_all'] = sorted(data['at_all'] + [item], key=lambda r: r['send_at'])
        _save_unlocked(data)
    return dict(item)


def cancel_at_all(rid: str) -> dict | None:
    """取消一条还没发出的预约,返回被取消的那条;找不到或正在发送返回 None。"""
    if f'at:{rid}' in _running():
        return None
    with _lock():
        data = _load_unlocked()
        hit = next((r for r in data['at_all'] if r['id'] == rid), None)
        if hit is not None:
            data['at_all'] = [r for r in data['at_all'] if r['id'] != rid]
            _save_unlocked(data)
    return hit


def at_all_reserved(gid: str, day: str, exclude: str = '') -> list[dict]:
    """群 ``gid`` 在 ``day`` 的 @全体预约(按时间排序);``exclude`` 是正在执行的那一条。"""
    return [r for r in _read()['at_all'] if r['gid'] == gid and r['id'] != exclude and day_of(r['send_at']) == day]


def _finish_at_all(rid: str, ok: bool, detail: str) -> None:
    """预约发完(或没发成)就移出队列,留一条历史给面板看。"""
    with _lock():
        data = _load_unlocked()
        hit = next((r for r in data['at_all'] if r['id'] == rid), None)
        if hit is None:
            return
        data['at_all'] = [r for r in data['at_all'] if r['id'] != rid]
        data['history'] = ([{**hit, 'ts': time.time(), 'ok': ok, 'detail': detail[:200]}] + data['history'])[:HISTORY_MAX]
        _save_unlocked(data)


async def _send_at_all(rid: str) -> tuple[bool, str]:
    hit = next((r for r in _read()['at_all'] if r['id'] == rid), None)
    if hit is None:
        return False, '预约已取消'
    if time.time() - hit['send_at'] > AT_ALL_GRACE_S:
        ok, detail = False, '错过发送时间（机器人不在线），未补发'
    else:
        from ..messaging import at_all
        try:
            res = await at_all.send(hit['gid'], hit['content'], reservation_id=rid, keyboard=hit['keyboard'])
            ok, detail = True, f'已发送（当日 {res["used_today"]}/{res["daily_limit"]}）'
        except at_all.AtAllError as e:
            ok, detail = False, e.message
    audit.record('schedule', '定时 @全体成员', f'群 {hit["gid"]}' + ('' if ok else f'：{detail}'), ok=ok, src=audit.SRC_AUTO)
    return ok, detail


# ──────── 触发判定 ────────────────────────────────────────────────────────

def _due_daily(hhmm: str, done: float, now: float) -> bool:
    """今天的执行时刻已过,且上次执行早于它。"""
    slot = _slot(hhmm, now)
    return now >= slot and done < slot


def _due_jobs(data: dict, now: float) -> list[str]:
    out = []
    for jid, item in data['system'].items():
        if not item['enabled']:
            continue
        done = max(data['runs'].get(jid, {}).get('ts', 0.0), item['updated_at'])
        if _due_daily(item['time'], done, now) and not (jid == 'backup' and _backed_up_since(_slot(item['time'], now))):
            out.append(jid)
    for gid, sub in data['subscriptions'].items():
        jid = f'sub:{gid}'
        if _due_daily(sub['time'], max(data['runs'].get(jid, {}).get('ts', 0.0), sub['since']), now):
            out.append(jid)
    out += [f'at:{r["id"]}' for r in data['at_all'] if now >= r['send_at']]
    return out


def _next_daily(hhmm: str, done: float, now: float) -> float:
    """面板显示的下次执行时刻:今天的时刻还没到就是它,已过但还没执行就是现在(下一轮巡检),否则是明天。"""
    slot = _slot(hhmm, now)
    if now < slot:
        return slot
    if done < slot:
        return now
    return (datetime.fromtimestamp(slot) + timedelta(days=1)).timestamp()


def snapshot() -> dict:
    """面板「定时任务」标签的数据:系统任务(含上次结果与下次执行)、群订阅、待发的 @全体预约与最近结束的预约。"""
    from . import backup
    now = time.time()
    data = _read()
    running = _running()
    system = []
    for jid, item in data['system'].items():
        last = data['runs'].get(jid)
        done = max((last or {}).get('ts', 0.0), item['updated_at'], backup.latest_backup_ts() if jid == 'backup' else 0.0)
        system.append({'id': jid, 'label': SYSTEM_JOBS[jid]['label'], 'enabled': item['enabled'], 'time': item['time'],
                       'keep_days': item.get('keep_days'), 'caches': item.get('caches'), 'running': jid in running, 'last': last,
                       'next': _next_daily(item['time'], done, now) if item['enabled'] else None})
    subs = []
    for gid, sub in sorted(data['subscriptions'].items(), key=lambda kv: kv[1]['time']):
        last = data['runs'].get(f'sub:{gid}')
        subs.append({'gid': gid, 'time': sub['time'], 'since': sub['since'], 'running': f'sub:{gid}' in running, 'last': last,
                     'next': _next_daily(sub['time'], max((last or {}).get('ts', 0.0), sub['since']), now)})
    return {'system': system, 'subscriptions': subs, 'at_all': data['at_all'], 'history': data['history'], 'now': now,
            'keep_days_max': KEEP_DAYS_MAX, 'cache_kinds': CACHE_KINDS, 'at_all_grace_min': int(AT_ALL_GRACE_S // 60)}


def _backed_up_since(ts: float) -> bool:
    from . import backup
    return backup.latest_backup_ts() >= ts


# ──────── 执行 ────────────────────────────────────────────────────────────

def _mark_started(jid: str) -> None:
    """开跑就记下时刻:即使结果没能写盘,下一轮巡检也不会再次触发。"""
    with _lock():
        data = _load_unlocked()
        if jid.startswith('sub:') and jid[4:] not in data['subscriptions']:
            return
        data['runs'][jid] = {'ts': time.time(), 'ok': None, 'detail': '执行中'}
        _save_unlocked(data)


def _record_run(jid: str, ok: bool, detail: str) -> None:
    with _lock():
        data = _load_unlocked()
        if jid.startswith('sub:') and jid[4:] not in data['subscriptions']:
            return                      # 推送期间被退订
        data['runs'][jid] = {'ts': time.time(), 'ok': ok, 'detail': detail[:200]}
        _save_unlocked(data)


async def _cleanup(jid: str, item: dict) -> tuple[bool, str]:
    """缓存 / core 文件清理放进工作线程(要递归扫目录),记审计。"""
    days = item['keep_days']
    if jid == 'cache_cleanup':
        from ..webui.pages import dashboard as page
        ok, msg, n, freed = await asyncio.to_thread(page.cleanup_caches, days, item['caches'])
        action, scope = '定时清理缓存', '、'.join(CACHE_KINDS[c] for c in item['caches']) + '缓存'
    else:
        from ..webui.pages import crash as page
        ok, msg, n, freed = await asyncio.to_thread(page.cleanup_cores, days)
        action, scope = '定时清理游戏 core', 'core 文件'
    detail = f'{scope}保留近 {days} 天，删除 {n} 项，释放 {audit.fmt_mb(freed)}' + ('' if ok else f'；{msg}')
    audit.record('cache', action, detail, src=audit.SRC_AUTO, **audit.outcome(n, 0 if ok else 1))
    return ok, detail


def _push_detail(results: list) -> str:
    """合记审计的说明:结果相同的群写在一起,失败的排前面。"""
    groups: dict[str, list] = {}
    for gid, ok, detail in sorted(results, key=lambda r: r[1]):
        groups.setdefault(detail, []).append(gid)
    return '；'.join(f'群 {"、".join(gids)}，{detail}' for detail, gids in groups.items())


def _audit_push(day: str, hhmm: str, gid: str, ok: bool, detail: str) -> None:
    """第一个推完的群新记一条审计,同一天同一推送时刻之后推完的群改写这一条;全部推送成功记成功,全部失败记失败,有成有败记部分成功。"""
    batch = _push_audits.get(hhmm)
    if batch is None or batch['day'] != day:
        batch = _push_audits[hhmm] = {'day': day, 'id': '', 'results': []}
    batch['results'].append((gid, ok, detail))
    done = sum(1 for r in batch['results'] if r[1])
    res, text = audit.outcome(done, len(batch['results']) - done), _push_detail(batch['results'])
    if not batch['id'] or not audit.finish(batch['id'], detail=text, **res):
        batch['id'] = audit.record('schedule', '推送统计订阅', text, src=audit.SRC_AUTO, **res)


async def _push_subscription(gid: str, hhmm: str) -> tuple[bool, str]:
    """群统计订阅推送,成败都记审计(失败带原因)。"""
    from ..stats import group_report
    day = day_of(time.time())           # 开推时取日期:跨零点才推完的仍并进当天那条
    try:
        ok, detail = await group_report.push(gid)
    except Exception as e:
        log.warning(f'[定时任务] 群 {gid} 订阅推送异常: {e}')
        ok, detail = False, f'执行异常：{e}'
    _audit_push(day, hhmm, gid, ok, detail)
    return ok, detail


async def _execute(jid: str) -> tuple[bool, str]:
    if jid == 'backup':
        from . import backup
        return await backup.run_auto_backup()
    if jid in ('cache_cleanup', 'core_cleanup'):
        return await _cleanup(jid, _read()['system'][jid])
    if jid.startswith('sub:'):
        sub = subscription(jid[4:])
        if sub is None:
            return False, '已退订'
        return await _push_subscription(jid[4:], sub['time'])
    if jid.startswith('at:'):
        return await _send_at_all(jid[3:])
    return False, '未知任务'


async def _run(jid: str) -> None:
    """执行一个任务并记结果;异常只记成失败,不往外抛。调用前 ``jid`` 已放进 running。@全体预约结束后移出队列,不记每日执行。"""
    once = jid.startswith('at:')
    try:
        if not once:
            _mark_started(jid)
        ok, detail = await _execute(jid)
    except Exception as e:
        log.warning(f'[定时任务] {jid} 执行异常: {e}')
        ok, detail = False, f'执行异常：{e}'
    try:
        (_finish_at_all if once else _record_run)(jid[3:] if once else jid, ok, detail)
    except Exception as e:
        log.warning(f'[定时任务] {jid} 记录结果失败: {e}')
    finally:
        _running().discard(jid)


def _spawn(jid: str) -> None:
    """在事件循环里起任务;调用方已把 ``jid`` 放进 running。"""
    task = asyncio.get_running_loop().create_task(_run(jid))
    tasks = boot._get_persistent().setdefault(_JOBS_KEY, set())
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _tick(now: float | None = None) -> list[str]:
    """巡检一次,起所有到点且没在跑的任务,返回这次起的任务 id。"""
    now = time.time() if now is None else now
    running = _running()
    started = []
    for jid in _due_jobs(_read(), now):
        if jid in running:
            continue
        running.add(jid)
        _spawn(jid)
        started.append(jid)
    return started


def run_now(job_id: str) -> str | None:
    """面板「立即执行」系统任务;返回原因表示没有执行。可从工作线程调用。"""
    if job_id not in SYSTEM_JOBS:
        return '未知的系统任务'
    loop = state.event_loop
    if loop is None or loop.is_closed():
        return '机器人尚未就绪'
    running = _running()
    if job_id in running:
        return '该任务正在执行'
    running.add(job_id)
    loop.call_soon_threadsafe(_spawn, job_id)
    return None


async def _loop(delay: float) -> None:
    await asyncio.sleep(delay)
    while True:
        try:
            _tick()
        except Exception as e:
            log.warning(f'[定时任务] 巡检异常: {e}')
        await asyncio.sleep(_TICK_S)


def start(delay: float = _START_DELAY_S) -> None:
    """@on_load 调用:取消上一个模块留下的循环再起新的,热重载后跑的始终是新代码。"""
    loop = state.event_loop
    if loop is None or loop.is_closed():
        log.debug('[定时任务] state.event_loop 未就绪,不启动调度')
        return
    p = boot._get_persistent()
    old = p.get(_TASK_KEY)
    if old is not None and not old.done():
        old.cancel()
    p[_TASK_KEY] = loop.create_task(_loop(delay))


def stop() -> None:
    """@on_unload 调用:停掉调度循环;正在执行的任务照常跑完。"""
    task = boot._get_persistent().pop(_TASK_KEY, None)
    if task is not None and not task.done():
        task.cancel()
