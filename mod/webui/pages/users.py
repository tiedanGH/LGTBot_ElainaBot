#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「用户数据」标签 —— 仅保留 Python 逻辑(主框架库查询 + 模板加载)。

HTML / JS 片段在 ``templates/users/``。本侧只:
  · 加载并暴露 ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS``(供 ``webui/main.py`` 拼装)
  · ``page_handler`` —— ``GET /api/ext/lgtbot/users/page?offset=N[&limit=M]``,经 ``userinfo`` 门面在线程池里读**主框架**数据库(data.db users / wakeup.db / group_members / statistics.db)

用户数据不内嵌在面板整页 HTML 里:框架在事件循环里同步生成整页,用户多时合并查询会卡住事件循环。
两段式懒加载:首次切到本标签时取前 1000 条,同时带回真实 ``total``,前端按 total 展示完整页数;翻/跳到 1000 名以后或发起搜索时,**一次**拉取剩余全部
(排序键跨三源无法下推 SQL,服务端每次请求都是全量合并排序,按块反复取只会放大合并次数)。

只展示属于单个用户的独立数据(昵称 / 头像 / 累计消息 / 最后活跃日期);
最后活跃为日粒度(框架无终身精确时间;精确值仅日志留存期内可查,由 ``查询id`` 指令按需提供)。
累计消息只含「与机器人的交互」(私信 + @机器人 的群消息),全量群里没 @ 的不计 ——
口径与成因见 ``userinfo`` 的「消息数口径」段,页面底部注脚已向管理员说明。

前端布局简述(详见模板):查询时间 / 搜索框(同时匹配 name 和 openid)/
分页控件 / 刷新按钮;表格列「序号 / 用户(头像+名称合并)/ OpenID / 消息数 /
最后活跃」;屏幕宽 ≥ 1200px 时切 2 列(左列填满 50 行再去右列),每页 50 行(2 列 100)。
"""

from __future__ import annotations

import asyncio
import os
import time

from aiohttp import web

from ...users import userinfo

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('users/users.html')
TAB_CSS = _load('users/users.css')
TAB_JS = _load('users/users.js')


async def page_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/users/page?offset=N[&limit=M]`` —— 取 ``offset`` 起的 ``limit`` 条,不带 ``limit`` 取剩余全部。

    前端首次切到本标签时取首段,首段之外的翻页 / 搜索时再取一次剩余全部(offset=首段条数)。合并排序在线程池跑,不阻塞事件循环;响应带 ``total`` 供前端校准页数,``total_messages`` 无统计行时为 None(前端显 —)。
    """
    try:
        offset = max(0, int(request.query.get('offset', '0')))
        limit = request.query.get('limit')
        limit = max(0, int(limit)) if limit else None
    except (TypeError, ValueError):
        return web.json_response({'success': False, 'message': 'offset / limit 非法'}, status=400)
    loop = asyncio.get_running_loop()
    users = await loop.run_in_executor(None, lambda: userinfo.list_users(limit=limit, offset=offset))
    total = await loop.run_in_executor(None, userinfo.count_users)
    return web.json_response({
        'success': True,
        'offset': offset,
        'total': total,
        'users': users,
        'query_time': int(time.time()),
    })
