#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「定时任务」标签 —— 系统任务(每日备份 / 缓存清理 / core 文件清理)的开关、时间、保留天数与立即执行,群统计订阅的推送时间与退订,@全体预约的取消与最近结果。

Python 侧职责:
  · ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS`` 从 ``templates/schedule/`` 加载
  · ``get_data()`` 首屏 payload(``scheduler.snapshot()`` + 群展示名)
  · ``list`` / ``system`` / ``run`` / ``subscription`` / ``at_all_cancel`` 五条真路由(``*_handler``);改动类接口都回完整 payload,前端整页重绘

数据与调度都在 ``ops.scheduler``,这里只做请求解析、审计与组装。
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from aiohttp import web

from ...ops import audit, scheduler
from . import dashboard as page_dashboard

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('schedule/schedule.html')
TAB_CSS = _load('schedule/schedule.css')
TAB_JS = _load('schedule/schedule.js')


def _payload() -> dict:
    snap = scheduler.snapshot()
    gids = [s['gid'] for s in snap['subscriptions']] + [r['gid'] for r in snap['at_all'] + snap['history']]
    return {**snap, 'group_names': page_dashboard.group_names(gids)}


def get_data() -> str:
    """返回可嵌入 ``<script id="schedule-data">`` 的 JSON。"""
    data_json = json.dumps(_payload(), ensure_ascii=False, default=str)
    return data_json.replace('</script>', '<\\/script>')


async def _json_body(request) -> dict | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


def _ok(message: str) -> 'web.Response':
    return web.json_response({'success': True, 'message': message, **_payload()})


def _label(job_id: str) -> str:
    return scheduler.SYSTEM_JOBS[job_id]['label']


async def list_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/schedule/list`` —— 刷新整页数据。"""
    return web.json_response({'success': True, **_payload()})


async def system_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/schedule/system`` body ``{job, enabled, time, keep_days?, caches?}`` —— 保存一个系统任务的设置;内容没变不记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    job = body.get('job')
    if job not in scheduler.SYSTEM_JOBS:
        return _fail('未知的系统任务')
    before = scheduler._read()['system'][job]
    err = scheduler.update_system(job, enabled=body.get('enabled'), hhmm=body.get('time'), keep_days=body.get('keep_days'), caches=body.get('caches'))
    if err:
        return _fail(err)
    after = scheduler._read()['system'][job]
    keys = ('enabled', 'time', 'keep_days', 'caches')
    if {k: before.get(k) for k in keys} != {k: after.get(k) for k in keys}:
        parts = ['开启' if after['enabled'] else '关闭', f'每天 {after["time"]}']
        if after.get('caches'):
            parts.append('清理' + '、'.join(scheduler.CACHE_KINDS[c] for c in after['caches']) + '缓存')
        if after.get('keep_days'):
            parts.append(f'保留 {after["keep_days"]} 天')
        audit.record('schedule', '修改系统任务', f'{_label(job)}：' + '，'.join(parts))
    return _ok('已保存')


async def run_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/schedule/run`` body ``{job}`` —— 立即执行一个系统任务(不管开关),结果稍后刷新可见。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    job = body.get('job')
    err = scheduler.run_now(job) if isinstance(job, str) else '未知的系统任务'
    if err:
        return _fail(err)
    audit.record('schedule', '立即执行', _label(job))
    return _ok(f'已开始执行「{_label(job)}」')


async def subscription_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/schedule/subscription`` body ``{gid, time}`` 改推送时间,``{gid, cancel: true}`` 退订。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    gid = body.get('gid')
    if not isinstance(gid, str) or scheduler.subscription(gid) is None:
        return _fail('该群没有订阅，请刷新后再操作')
    if body.get('cancel') is True:
        scheduler.unsubscribe(gid)
        audit.record('schedule', '取消订阅统计', f'群 {gid}')
        return _ok('已取消订阅')
    hhmm = scheduler.parse_hhmm(body.get('time'))
    if hhmm is None:
        return _fail('推送时间应为 HH:MM')
    if scheduler.subscription(gid)['time'] != hhmm:
        scheduler.subscribe(gid, hhmm, scheduler.subscription(gid)['by'])
        audit.record('schedule', '修改订阅时间', f'群 {gid}，每天 {hhmm}')
    return _ok('已保存')


async def at_all_cancel_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/schedule/at_all_cancel`` body ``{id}`` —— 取消一条还没发出的 @全体预约,当天的次数随之释放。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    rid = body.get('id')
    hit = scheduler.cancel_at_all(rid) if isinstance(rid, str) else None
    if hit is None:
        return _fail('预约已发出或已取消，请刷新后再操作')
    when = datetime.fromtimestamp(hit['send_at']).strftime('%Y-%m-%d %H:%M')
    audit.record('schedule', '取消 @全体预约', f'群 {hit["gid"]}，{when}')
    return _ok('已取消预约')
