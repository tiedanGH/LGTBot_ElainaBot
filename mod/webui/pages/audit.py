#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「🛡️ 操作审计」标签 —— 只读展示 ``ops/audit.py`` 的持久化审计记录。

★ 安全准则 ★
  · **纯只读**:唯一接口是按条件分批查询(``list_handler``);
    **不提供清空 / 删除端点**(防自毁审计)。容量控制完全由
    ``audit.RETENTION_DAYS`` 的到期清理负责,无任何可干预入口。
  · 本模块不产生审计记录,只消费;写入方是各状态变更端点的入口层
    (pages 下的 build / dashboard / config / backup /
    dispatcher / webui.main / backup 自动任务)。

Python 侧职责:
  · ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS`` 从 ``templates/audit/`` 加载
  · ``get_data()`` 返回首屏 payload(第一页记录 + 状态 + 类别 / 来源映射)
  · ``list_handler`` —— ``GET /api/ext/lgtbot/audit/list``,按类别 / 来源 / 结果筛选后取一批,刷新、换筛选与下滑加载都走它
"""

from __future__ import annotations

import asyncio
import json
import os
import time

from aiohttp import web

from ...ops import audit
from . import build as page_build

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('audit/audit.html')
TAB_CSS = _load('audit/audit.css')
TAB_JS = _load('audit/audit.js')


def _payload(cats=(), srcs=(), results=(), actors=(), page: int = 1) -> dict:
    """首屏与查询共用的 payload:筛选后第 ``page`` 页的记录(新 → 旧)与筛选后的总条数,另带整库状态与类别、来源、操作者列表。

    ``page`` 超过末页时取末页;categories 把 ``audit.CATEGORIES``(单一真相源)转成 JS 好用的形状。
    """
    # 编译结果在读编译状态时才落定
    page_build.get_build_state()
    size = audit.PAGE_SIZE
    entries, total = audit.query(cats, srcs, results, actors, offset=(max(page, 1) - 1) * size, limit=size)
    last = max(1, -(-total // size))
    if page > last:
        page = last
        entries, total = audit.query(cats, srcs, results, actors, offset=(page - 1) * size, limit=size)
    st = audit.file_status()
    return {
        'entries': entries,
        'total': total,
        'page': max(page, 1),
        'page_size': size,
        'count': st['count'],
        'oldest_ts': st['oldest_ts'],
        'size_bytes': st['size_bytes'],
        'retention_days': audit.RETENTION_DAYS,
        'audit_path': audit.AUDIT_PATH,
        'query_time': int(time.time()),
        'categories': {cat: {'icon': icon, 'label': label}
                       for cat, (icon, label) in audit.CATEGORIES.items()},
        'sources': list(audit.SOURCES),
        'actors': audit.list_actors(),
    }


def get_data() -> str:
    """返回可嵌入 ``<script id="audit-data">`` 的 JSON。"""
    data_json = json.dumps(_payload(), ensure_ascii=False, default=str)
    return data_json.replace('</script>', '<\\/script>')


def _split(request: 'web.Request', key: str) -> list:
    return [v for v in request.query.get(key, '').split(',') if v]


async def list_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/audit/list?cat=&src=&result=&actor=&page=N`` —— 各维度逗号分隔、可多选,空的维度不限;查询在线程池里跑。"""
    try:
        page = max(1, int(request.query.get('page', '1')))
    except (TypeError, ValueError):
        return web.json_response({'success': False, 'message': '页码应为正整数'}, status=400)
    args = (_split(request, 'cat'), _split(request, 'src'), _split(request, 'result'), _split(request, 'actor'), page)
    data = await asyncio.get_running_loop().run_in_executor(None, lambda: _payload(*args))
    return web.json_response({'success': True, **data})
