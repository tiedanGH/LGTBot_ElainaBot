#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
LGTBot WebUI 入口 —— 注册「LGTBot 机器人」侧边栏页面并组装多标签布局。

骨架与拼装:
  · ``PAGE_KEY = 'lgtbot'``  唯一对用户可见的侧边栏入口
  · 多个 ``_HIDDEN_KEYS`` —— 内部 action 端点(检查更新 / git pull /
    子模块 update / 清理各缓存 / 引擎编译启停),通过 wrap ``web_pages.get_pages``
    从侧边栏列表过滤;前端用 ``fetch(apiUrl(key))`` 触发，响应是单 HTML 片段
    (``<div id="msg">`` / ``<pre id="result">``),JS 用 DOMParser 解析。
  · 顶部标题栏右侧放设置、主题、计划重启与「重启 LGTBot」按钮(整页通用，不属于任一标签);设置弹窗里主管理员管子账号、顶部隐藏哪些标签(存 data/webui.json)与管理日志
  · 面板标签(``_TAB_BAR``):仪表盘(``page_dashboard``)/ 指标面板(``page_metrics``)/
    配置管理(``page_config``)/ 引擎编译(``page_build``)/ 数据备份
    (``page_backup``)/ 消息日志(``page_logs``)/ 操作审计(``page_audit``)/
    用户数据(``page_users``)/ 头衔系统(``page_titles``)/ 胜点商店(``page_points``)/ 定时任务(``page_schedule``);各自的 HTML / JS / 数据生成都委托给对应模块,
    本文件只做组装
  · 子账号(``accounts``):每个面板路由与隐藏动作都在 ``_SUB_ROUTE_TABS`` / ``_actions()`` 里归到一个标签,子账号只能用有权限的标签的;不归任何标签的只有主管理员能用
  · 公开页面(``accounts``):游客免登录只能看 ``accounts.PUBLIC_PAGES`` 里的标签,数据与隐藏动作换成 ``_PUBLIC_DATA`` / ``_PUBLIC_ACTIONS`` 里不带服务器路径的公开版;顶栏多三个链接按钮

HTML / CSS / JS 在 ``templates/main/`` 的 ``main.html`` / ``main.css`` /
``main.js`` / ``settings.*`` 中;模板在 import 时一次性读入并缓存，插件热重载会随之自动重新读盘。

每次 HTTP 请求 ``_render_html()`` 跑一次，把所有标签的 HTML/JS 片段和数据
JSON 都拼进同一份 HTML —— 这样无论用户当前在哪个标签上，刷新都能就地更新。
子账号与公开页面只拼能看的标签,其余标签的数据不取,脚本里的接口路径改到 ``/sub/`` 或 ``/public/`` 入口下。

设计注意点:
  · ``_LazyHtmlDict.get('html')`` 返回 truthy 占位而非真调 provider,避免框架
    ``core.plugin.web_pages.get_page_html`` 的「先 truthy 后取值」双次访问
    把有副作用的 provider 跑两遍
  · ``_ensure_get_pages_filters_hidden`` 一次性 wrap ``web_pages.get_pages``
    把所有 ``_HIDDEN_KEYS`` 从侧边栏列表里隐去，链式 wrap 不与其它插件冲突
  · ``_render_restart`` 内部延迟 import ``dispatcher``,断开循环依赖(本模块
    被 dispatcher 间接 import)
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import os

from aiohttp import web

from core.plugin import web_pages
from .. import boot, state as _plugin_state
from ..messaging import buttons as _buttons
from ..ops import audit
from ..stats import metrics
from . import accounts
from .api import at_all as at_all_api, build as build_api, message as message_api, restart as restart_api
from .pages import (audit as page_audit, backup as page_backup, build as page_build,
                    config as page_config, crash as page_crash, dashboard as page_dashboard,
                    logs as page_logs, metrics as page_metrics, points as page_points, prebuilt as page_prebuilt,
                    review as page_review, schedule as page_schedule, titles as page_titles, users as page_users)


PAGE_KEY = 'lgtbot'
# 重启 / 计划重启的**历史** action key,这里只保留在 _HIDDEN_KEYS 里
RESTART_KEY = '__lgtbot_restart'
PLANNED_RESTART_KEY = '__lgtbot_planned_restart'

# 检查 / 执行更新的**历史** action key,只保留在 _HIDDEN_KEYS 里
_DASH_CHECK_UPDATE_KEY      = '__lgtbot_dash_check_update'
_DASH_DO_UPDATE_KEY         = '__lgtbot_dash_do_update'
_DASH_DO_UPDATE_FORCE_KEY   = '__lgtbot_dash_do_update_force'
_DASH_UPDATE_SUBMODULE_KEY  = '__lgtbot_dash_update_submodule'
_DASH_INIT_REPO_KEY         = '__lgtbot_dash_init_repo'
_DASH_DOWNLOAD_UPDATE_KEY   = '__lgtbot_dash_download_update'
# Dashboard 的各 action 端点(JS 侧 DASH_KEYS 与此一一对应)
_DASH_CLEAR_AVATAR_KEY      = '__lgtbot_dash_clear_avatar'
_DASH_CLEAR_AVATAR_7D_KEY   = '__lgtbot_dash_clear_avatar_7d'
_DASH_CLEAR_GEN_KEY         = '__lgtbot_dash_clear_gen'
_DASH_CLEAR_GEN_7D_KEY      = '__lgtbot_dash_clear_gen_7d'
_DASH_CLEAR_MATCH_ALL_KEY   = '__lgtbot_dash_clear_match_all'
_DASH_CLEAR_MATCH_7D_KEY    = '__lgtbot_dash_clear_match_7d'
_DASH_RELOAD_CONFIG_KEY     = '__lgtbot_dash_reload_config'        # 插件配置热重载
_URGENT_TOGGLE_KEY          = '__lgtbot_urgent_toggle'            # 紧急公告总开关(翻转)
_URGENT_RESET_KEY           = '__lgtbot_urgent_reset'             # 清空紧急公告已通知群记录
_DASH_MATCHES_KEY           = '__lgtbot_dash_matches'             # 进行中对局列表(只读,前端实时轮询)

# 引擎编译标签的 action 端点(JS 侧 BUILD_KEYS 与此一一对应)
_BUILD_FULL_KEY    = '__lgtbot_dash_build_full'
_BUILD_INCR_KEY    = '__lgtbot_dash_build_incr'
_BUILD_BRIDGE_KEY  = '__lgtbot_dash_build_bridge'
_BUILD_LIST_KEY    = '__lgtbot_dash_build_list'
_BUILD_CUSTOM_KEY  = '__lgtbot_dash_build_custom'
_BUILD_NEWTARGET_KEY = '__lgtbot_dash_build_newtarget'
_BUILD_KILL_KEY    = '__lgtbot_dash_build_kill'
_BUILD_CLEAN_KEY   = '__lgtbot_dash_build_clean'
_BUILD_REMOVE_KEY  = '__lgtbot_dash_build_remove'     # 已走 _BUILD_REMOVE_ROUTE,只保留在 _HIDDEN_KEYS 里
_BUILD_LOG_KEY     = '__lgtbot_dash_build_log'
_BUILD_API_TOKEN_KEY = '__lgtbot_build_api_token'

# 数据备份标签的 action 端点(JS 侧 BACKUP_KEYS 与此一一对应)
_BACKUP_CREATE_KEY  = '__lgtbot_backup_create'        # 已走 _BACKUP_CREATE_ROUTE
_BACKUP_LIST_KEY    = '__lgtbot_backup_list'
_CRASH_LIST_KEY     = '__lgtbot_crash_list'       # 崩溃转储列表刷新(只读 fragment)
# 昵称审核标签的无参 action(JS 侧 REVIEW_*_KEY 与此一一对应)
_REVIEW_REFRESH_KEY    = '__lgtbot_review_refresh'
_REVIEW_TOGGLE_KEY     = '__lgtbot_review_toggle'
_REVIEW_SCAN_START_KEY = '__lgtbot_review_scan_start'
_REVIEW_SCAN_PAUSE_KEY = '__lgtbot_review_scan_pause'
_REVIEW_SCAN_RESET_KEY = '__lgtbot_review_scan_reset'
# 指标面板标签的唯一 action 端点(统一刷新:数据统计 + 运行指标 + 游戏数据)
_METRICS_REFRESH_KEY = '__lgtbot_metrics_refresh'
# 预编译部署标签的无参 action 端点(JS 侧 PREBUILT_KEYS 与此一一对应)
_PREBUILT_LIST_KEY            = '__lgtbot_prebuilt_list'        # 已走 _PREBUILT_LIST_ROUTE
_PREBUILT_STATE_KEY           = '__lgtbot_prebuilt_state'       # 下载进度(轮询)
_PREBUILT_CANCEL_KEY          = '__lgtbot_prebuilt_cancel'      # 取消下载 + 清理临时文件
_PREBUILT_SWITCH_LOCAL_KEY    = '__lgtbot_prebuilt_switch_local'    # 切回本地编译
_PREBUILT_SWITCH_PREBUILT_KEY = '__lgtbot_prebuilt_switch_prebuilt'  # 切到预编译
# register_route 的 path,必须以 /api/ext/ 开头(core/plugin/web_pages.py 要求)
_BACKUP_RESTORE_ROUTE  = '/api/ext/lgtbot/backup/restore'
_BACKUP_DELETE_ROUTE   = '/api/ext/lgtbot/backup/delete'
_BACKUP_DOWNLOAD_ROUTE = '/api/ext/lgtbot/backup/download'
# 仪表盘「机器人绑定」换绑端点(要接 ?appid= 参数,同样走 register_route)
_BIND_BOT_ROUTE       = '/api/ext/lgtbot/bind-bot'
_BIND_MATCH_ROUTE     = '/api/ext/lgtbot/bind-bot/match'
# 检查 / 执行更新(走 register_route 在工作线程里跑,见 _threaded;JS 侧 DASH_ROUTES)
_DASH_CHECK_UPDATE_ROUTE     = '/api/ext/lgtbot/update/check'
_DASH_DO_UPDATE_ROUTE        = '/api/ext/lgtbot/update/pull'        # 更新桥接层 (git pull --ff-only origin main)
_DASH_DO_UPDATE_FORCE_ROUTE  = '/api/ext/lgtbot/update/force'       # 强制更新桥接层 (git reset --hard origin/main)
_DASH_UPDATE_SUBMODULE_ROUTE = '/api/ext/lgtbot/update/submodule'   # 更新 (git pull --ff-only) / 初始化 lgtbot 子模块
_DASH_RESET_SUBMODULE_ROUTE  = '/api/ext/lgtbot/update/submodule-reset'   # 重置 lgtbot 子模块 (git reset --hard 到上游)
_DASH_INIT_REPO_ROUTE        = '/api/ext/lgtbot/update/init-repo'   # 市场用户:把插件目录初始化为 git 仓库
_DASH_DOWNLOAD_UPDATE_ROUTE  = '/api/ext/lgtbot/update/download'    # 免 git:下载源码 zip 覆盖更新
# 预编译包远程列表 / 手动备份 / 删除 build/ 目录(同样在工作线程里跑;JS 侧各自的 *_ROUTE)
_PREBUILT_LIST_ROUTE  = '/api/ext/lgtbot/prebuilt/list'
_BACKUP_CREATE_ROUTE  = '/api/ext/lgtbot/backup/create'
_BUILD_REMOVE_ROUTE   = '/api/ext/lgtbot/build/remove'
# 「编译指定目标 / 新游戏目标」先 POST {target} 写参数文件,再触发对应的隐藏动作
_BUILD_TARGET_ROUTE   = '/api/ext/lgtbot/build/target'
# 配置管理「游戏开关」:列表要起子进程读游戏信息,同样在工作线程里跑;保存是带 JSON 体的 POST
_GAMES_LIST_ROUTE     = '/api/ext/lgtbot/games/list'
_GAMES_SAVE_ROUTE     = '/api/ext/lgtbot/games/save'

# 慢动作路由 → 同步实现(返回 <pre id="result"> 片段),由 _threaded 放进工作线程;互斥在各实现内部
_THREADED_ROUTES = (
    (_DASH_CHECK_UPDATE_ROUTE, page_dashboard.render_check_update),
    (_DASH_DO_UPDATE_ROUTE, page_dashboard.render_do_update),
    (_DASH_DO_UPDATE_FORCE_ROUTE, page_dashboard.render_do_update_force),
    (_DASH_UPDATE_SUBMODULE_ROUTE, page_dashboard.render_update_submodule),
    (_DASH_RESET_SUBMODULE_ROUTE, page_dashboard.render_reset_submodule),
    (_DASH_INIT_REPO_ROUTE, page_dashboard.render_init_repo),
    (_DASH_DOWNLOAD_UPDATE_ROUTE, page_dashboard.render_download_update),
    (_PREBUILT_LIST_ROUTE, page_prebuilt.render_list),
    (_BACKUP_CREATE_ROUTE, page_backup.render_create),
    (_BUILD_REMOVE_ROUTE, page_build.render_build_remove),
    (_GAMES_LIST_ROUTE, page_config.render_games_list),
)
# 更新桥接层的三条路由接 ?reason=:这次更新热重载重启引擎时随「即将重启」通知发出的更新内容
_UPDATE_REASON_ROUTES = (_DASH_DO_UPDATE_ROUTE, _DASH_DO_UPDATE_FORCE_ROUTE, _DASH_DOWNLOAD_UPDATE_ROUTE)
# 顶栏「计划重启」切换(要接 ?reason= 维护原因,故走 register_route 而非隐藏 action)
_PLANNED_RESTART_ROUTE = '/api/ext/lgtbot/planned-restart'
# 顶栏「重启 LGTBot」(要接 ?reason= 更新内容,同上,故走 register_route)
_RESTART_PANEL_ROUTE = '/api/ext/lgtbot/panel-restart'
# 更新内容长度上限 —— 与 dispatcher._RESTART_REASON_MAX 同口径
_RESTART_REASON_MAX = 200
# 崩溃转储查看正文 / 下载单个 dump / 删除选中(都接 ?name=,可多个,走 register_route)
_CRASH_VIEW_ROUTE     = '/api/ext/lgtbot/crash/view'
_CRASH_DOWNLOAD_ROUTE = '/api/ext/lgtbot/crash/download'
_CRASH_DELETE_ROUTE   = '/api/ext/lgtbot/crash/delete'
# 游戏子进程 core 文件(落在编译产物目录,见 page_crash._CORE_DIRS)
_CORE_DOWNLOAD_ROUTE  = '/api/ext/lgtbot/crash/core-download'
_CORE_DELETE_ROUTE    = '/api/ext/lgtbot/crash/core-delete'
# 用户数据(?offset=&limit=,首次切到标签时取前 1000 条,深翻页/搜索时一次取剩余全部)
_USERS_PAGE_ROUTE     = '/api/ext/lgtbot/users/page'
# 消息日志自动刷新只取日志缓冲,不重新生成整页
_LOGS_DATA_ROUTE      = '/api/ext/lgtbot/logs/data'
# 操作审计按类别 / 来源 / 结果筛选后分批查询(审计流不设清空 / 删除端点)
_AUDIT_LIST_ROUTE     = '/api/ext/lgtbot/audit/list'
# 昵称审核单条处置(要接 ?key= 与 ?op=,隐藏 action 的 provider 不接参数)
_REVIEW_VERDICT_ROUTE = '/api/ext/lgtbot/review/verdict'
_REVIEW_SETTINGS_ROUTE = '/api/ext/lgtbot/review/settings'
# 带 schema 校验的配置保存(config.yaml / lgtbot.json),POST body 传内容
_CONFIG_SAVE_ROUTE    = '/api/ext/lgtbot/config/save'
# 预编译下载(POST {name,mirror?},后台起 task)/ 镜像测速(POST {customs?})/ 记住下载镜像(POST {mirror})
_PREBUILT_DOWNLOAD_ROUTE    = '/api/ext/lgtbot/prebuilt/download'
_PREBUILT_TESTMIRRORS_ROUTE = '/api/ext/lgtbot/prebuilt/test-mirrors'
_PREBUILT_MIRROR_ROUTE      = '/api/ext/lgtbot/prebuilt/mirror'
_PREBUILT_UPLOAD_ROUTE      = '/api/ext/lgtbot/prebuilt/upload'   # 手动上传包(multipart)
# 编译 API(供框架内其他插件调用):auth=False 免面板登录,handler 自验独立 token
_BUILD_API_COMPILE_ROUTE    = '/api/ext/lgtbot/build/compile'
_BUILD_API_TERMINATE_ROUTE  = '/api/ext/lgtbot/build/terminate'
_BUILD_API_STATUS_ROUTE     = '/api/ext/lgtbot/build/status'
# 重启 / 计划重启 API(同一枚 token;POST 与面板 GET /planned-restart 同路径不同方法)
_RESTART_API_ROUTE          = '/api/ext/lgtbot/restart'
_PLANNED_API_ROUTE          = '/api/ext/lgtbot/planned-restart'
# @全体成员 API(同一枚 token):发送与预约 / 查询预约 / 取消预约
_AT_ALL_API_ROUTE           = '/api/ext/lgtbot/at-all'
_AT_ALL_LIST_API_ROUTE      = '/api/ext/lgtbot/at-all/list'
_AT_ALL_CANCEL_API_ROUTE    = '/api/ext/lgtbot/at-all/cancel'
# 外部消息 API(独立 token,auth=False)+ 面板「消息日志」的 API 管理(GET 读 / POST 改)与模拟发送
_MSG_API_ROUTE          = '/api/ext/lgtbot/message'
_MSG_API_SETTINGS_ROUTE = '/api/ext/lgtbot/message/settings'
_MSG_API_SIMULATE_ROUTE = '/api/ext/lgtbot/message/simulate'
# 头衔系统:列表刷新 / 按 OpenID 查昵称 / 按昵称找玩家(GET)+ 保存 / 删除、颜色 / 分类 / 头衔库 / 套装与系列 / 获取配置保存、批量授予(POST JSON)
_TITLES_LIST_ROUTE       = '/api/ext/lgtbot/titles/list'
_TITLES_LOOKUP_ROUTE     = '/api/ext/lgtbot/titles/lookup'
_TITLES_SEARCH_ROUTE     = '/api/ext/lgtbot/titles/search'
_TITLES_SAVE_ROUTE       = '/api/ext/lgtbot/titles/save'
_TITLES_DELETE_ROUTE     = '/api/ext/lgtbot/titles/delete'
_TITLES_COLORS_ROUTE     = '/api/ext/lgtbot/titles/colors'
_TITLES_CATEGORIES_ROUTE = '/api/ext/lgtbot/titles/categories'
_TITLES_TITLE_ROUTE      = '/api/ext/lgtbot/titles/title'
_TITLES_TITLE_DELETE_ROUTE = '/api/ext/lgtbot/titles/title_delete'
_TITLES_GRANT_ROUTE      = '/api/ext/lgtbot/titles/grant'
_TITLES_SETS_ROUTE       = '/api/ext/lgtbot/titles/sets'
_TITLES_DRAW_ROUTE       = '/api/ext/lgtbot/titles/draw'
_TITLES_LIBRARY_ROUTE    = '/api/ext/lgtbot/titles/library'
# 定时任务:列表刷新(GET)+ 系统任务设置 / 立即执行 / 订阅改时间与退订 / 取消 @全体预约(POST JSON)
_SCHEDULE_LIST_ROUTE   = '/api/ext/lgtbot/schedule/list'
_SCHEDULE_SYSTEM_ROUTE = '/api/ext/lgtbot/schedule/system'
_SCHEDULE_RUN_ROUTE    = '/api/ext/lgtbot/schedule/run'
_SCHEDULE_SUB_ROUTE    = '/api/ext/lgtbot/schedule/subscription'
_SCHEDULE_AT_ALL_ROUTE = '/api/ext/lgtbot/schedule/at_all_cancel'
_SCHEDULE_ROUTES = (
    ('GET', _SCHEDULE_LIST_ROUTE, page_schedule.list_handler),
    ('POST', _SCHEDULE_SYSTEM_ROUTE, page_schedule.system_handler),
    ('POST', _SCHEDULE_RUN_ROUTE, page_schedule.run_handler),
    ('POST', _SCHEDULE_SUB_ROUTE, page_schedule.subscription_handler),
    ('POST', _SCHEDULE_AT_ALL_ROUTE, page_schedule.at_all_cancel_handler),
)
# 胜点商店:刷新、找玩家、保存配置、调整胜点、保存商品、保存背包、批量添加物品
_POINTS_LIST_ROUTE   = '/api/ext/lgtbot/points/list'
_POINTS_SEARCH_ROUTE = '/api/ext/lgtbot/points/search'
_POINTS_CONFIG_ROUTE = '/api/ext/lgtbot/points/config'
_POINTS_APPLY_ROUTE  = '/api/ext/lgtbot/points/apply'
_POINTS_PRODUCTS_ROUTE = '/api/ext/lgtbot/points/products'
_POINTS_BACKPACK_ROUTE = '/api/ext/lgtbot/points/backpack'
_POINTS_GIVE_ROUTE   = '/api/ext/lgtbot/points/give'
_POINTS_ROUTES = (
    ('GET', _POINTS_LIST_ROUTE, page_points.list_handler),
    ('GET', _POINTS_SEARCH_ROUTE, page_points.search_handler),
    ('POST', _POINTS_CONFIG_ROUTE, page_points.config_handler),
    ('POST', _POINTS_APPLY_ROUTE, page_points.apply_handler),
    ('POST', _POINTS_PRODUCTS_ROUTE, page_points.products_handler),
    ('POST', _POINTS_BACKPACK_ROUTE, page_points.backpack_handler),
    ('POST', _POINTS_GIVE_ROUTE, page_points.give_handler),
)
# 设置弹窗(右上角齿轮):保存顶部隐藏的标签;子账号列表与增删改(GET / POST)、管理日志(GET)、公开页面开关(GET / POST)
_SETTINGS_ROUTE = '/api/ext/lgtbot/settings'
_ACCOUNTS_ROUTE      = '/api/ext/lgtbot/accounts'
_ACCOUNTS_LOGS_ROUTE = '/api/ext/lgtbot/accounts/logs'
_PUBLIC_SETTINGS_ROUTE = '/api/ext/lgtbot/accounts/public'
# 子账号的全部请求:登录页与面板、账号自身、隐藏动作与转发到面板路由(免框架登录,凭子账号会话)
_SUB_ROUTE = accounts.SUB_PREFIX + '*'
# 公开页面的全部请求:页面与开放标签的隐藏动作(免登录,按 IP 限流)
_PUBLIC_ROUTE = accounts.PUBLIC_PREFIX + '*'

# 子账号可用的面板路由,按所属标签;'restart' 归重启权限。不在这里的(页面设置、子账号与公开页面管理、消息 API 的 Token 与模拟发送)只有主管理员能用
_SUB_ROUTE_TABS = {route: tab for tab, routes in (
    ('dashboard', (_BIND_BOT_ROUTE, _BIND_MATCH_ROUTE, _DASH_CHECK_UPDATE_ROUTE, _DASH_DO_UPDATE_ROUTE, _DASH_DO_UPDATE_FORCE_ROUTE, _DASH_UPDATE_SUBMODULE_ROUTE, _DASH_RESET_SUBMODULE_ROUTE, _DASH_INIT_REPO_ROUTE,
                   _DASH_DOWNLOAD_UPDATE_ROUTE)),
    ('config', (_CONFIG_SAVE_ROUTE, _GAMES_LIST_ROUTE, _GAMES_SAVE_ROUTE)),
    ('prebuilt', (_PREBUILT_LIST_ROUTE, _PREBUILT_DOWNLOAD_ROUTE, _PREBUILT_TESTMIRRORS_ROUTE, _PREBUILT_MIRROR_ROUTE, _PREBUILT_UPLOAD_ROUTE)),
    ('build', (_BUILD_REMOVE_ROUTE, _BUILD_TARGET_ROUTE)),
    ('titles', (_TITLES_LIST_ROUTE, _TITLES_LOOKUP_ROUTE, _TITLES_SEARCH_ROUTE, _TITLES_SAVE_ROUTE, _TITLES_DELETE_ROUTE, _TITLES_COLORS_ROUTE, _TITLES_CATEGORIES_ROUTE,
                _TITLES_TITLE_ROUTE, _TITLES_TITLE_DELETE_ROUTE, _TITLES_GRANT_ROUTE, _TITLES_SETS_ROUTE, _TITLES_DRAW_ROUTE, _TITLES_LIBRARY_ROUTE)),
    ('points', tuple(route for _m, route, _fn in _POINTS_ROUTES)),
    ('schedule', tuple(route for _m, route, _fn in _SCHEDULE_ROUTES)),
    ('backup', (_BACKUP_RESTORE_ROUTE, _BACKUP_DELETE_ROUTE, _BACKUP_DOWNLOAD_ROUTE, _BACKUP_CREATE_ROUTE)),
    ('logs', (_LOGS_DATA_ROUTE,)),
    ('crash', (_CRASH_VIEW_ROUTE, _CRASH_DOWNLOAD_ROUTE, _CRASH_DELETE_ROUTE, _CORE_DOWNLOAD_ROUTE, _CORE_DELETE_ROUTE)),
    ('review', (_REVIEW_VERDICT_ROUTE, _REVIEW_SETTINGS_ROUTE)),
    ('audit', (_AUDIT_LIST_ROUTE,)),
    ('users', (_USERS_PAGE_ROUTE,)),
    ('restart', (_PLANNED_RESTART_ROUTE, _RESTART_PANEL_ROUTE)),
) for route in routes}

# 所有「不该出现在侧边栏列表」的 key —— filter wrap 据此过滤
_HIDDEN_KEYS = frozenset({
    RESTART_KEY,
    PLANNED_RESTART_KEY,
    _DASH_CHECK_UPDATE_KEY,
    _DASH_DO_UPDATE_KEY,
    _DASH_DO_UPDATE_FORCE_KEY,
    _DASH_UPDATE_SUBMODULE_KEY,
    _DASH_INIT_REPO_KEY,
    _DASH_DOWNLOAD_UPDATE_KEY,
    _DASH_CLEAR_AVATAR_KEY,
    _DASH_CLEAR_AVATAR_7D_KEY,
    _DASH_CLEAR_GEN_KEY,
    _DASH_CLEAR_GEN_7D_KEY,
    _DASH_CLEAR_MATCH_ALL_KEY,
    _DASH_CLEAR_MATCH_7D_KEY,
    _DASH_RELOAD_CONFIG_KEY,
    _URGENT_TOGGLE_KEY,
    _URGENT_RESET_KEY,
    _DASH_MATCHES_KEY,
    _BUILD_FULL_KEY,
    _BUILD_INCR_KEY,
    _BUILD_BRIDGE_KEY,
    _BUILD_LIST_KEY,
    _BUILD_CUSTOM_KEY,
    _BUILD_NEWTARGET_KEY,
    _BUILD_KILL_KEY,
    _BUILD_CLEAN_KEY,
    _BUILD_REMOVE_KEY,
    _BUILD_LOG_KEY,
    _BUILD_API_TOKEN_KEY,
    _BACKUP_CREATE_KEY,
    _BACKUP_LIST_KEY,
    _REVIEW_REFRESH_KEY,
    _REVIEW_TOGGLE_KEY,
    _REVIEW_SCAN_START_KEY,
    _REVIEW_SCAN_PAUSE_KEY,
    _REVIEW_SCAN_RESET_KEY,
    _CRASH_LIST_KEY,
    _METRICS_REFRESH_KEY,
    _PREBUILT_LIST_KEY,
    _PREBUILT_STATE_KEY,
    _PREBUILT_CANCEL_KEY,
    _PREBUILT_SWITCH_LOCAL_KEY,
    _PREBUILT_SWITCH_PREBUILT_KEY,
})

_TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), 'templates')


def _load(name: str) -> str:
    """读取 templates/ 下的纯文本模板。"""
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


# import 时一次性读入,缓存为模块常量。热重载会重新执行 import → 重新读盘。
_MAIN_HTML = _load('main/main.html')
_MAIN_CSS = _load('main/main.css')
_MAIN_JS = _load('main/main.js')
_SETTINGS_CSS = _load('main/settings.css')
_SETTINGS_JS = _load('main/settings.js')
_LOGIN_HTML = _load('main/login.html')
_NOTICE_HTML = _load('main/notice.html')
# 图标 sprite —— 整页只内联一份,各处用 use 元素按 id 引用
_ICON_SPRITE = _load('main/icons.svg')


# ──────── 标签 ──────────────────────────────────────────────────────────

# 标签栏,按显示顺序:(id, 名称, 图标, 角标)
_TAB_BAR = (
    ('dashboard', '仪表盘', 'i-dashboard', '<span class="tab-clean-badge" id="dash-clean-badge">清理</span>'),
    ('metrics', '指标面板', 'i-metrics', ''),
    ('config', '配置管理', 'i-config', ''),
    ('prebuilt', '预编译部署', 'i-prebuilt', ''),
    ('build', '引擎编译', 'i-build', ''),
    ('titles', '头衔系统', 'i-title', ''),
    ('points', '胜点商店', 'i-medal', ''),
    ('schedule', '定时任务', 'i-clock', ''),
    ('backup', '数据备份', 'i-backup', ''),
    ('logs', '消息日志', 'i-logs', '<span class="tab-live-badge" id="live-badge">实时</span>'),
    ('crash', '崩溃转储', 'i-crash', '<span class="tab-clean-badge" id="crash-clean-badge">清理</span>'),
    ('review', '昵称审核', 'i-review', '<span class="tab-alert-badge" id="review-pending-badge"></span>'),
    ('audit', '操作审计', 'i-audit', ''),
    ('users', '用户数据', 'i-users', ''),
)
_TAB_IDS = tuple(t[0] for t in _TAB_BAR)
_TAB_NAMES = tuple((t[0], t[1]) for t in _TAB_BAR)


def _fill(text: str, **values) -> str:
    """把 ``__KEY__`` 占位换成对应的值。"""
    for key, value in values.items():
        text = text.replace(f'__{key}__', value)
    return text


# 各标签的 (样式, 内容, 数据 script 的 id, 数据, 脚本),都是渲染时才调用的函数;样式与脚本按这里的顺序拼接
_TAB_PARTS = {
    'dashboard': (lambda: page_dashboard.TAB_CSS, lambda: page_dashboard.TAB_HTML, 'dashboard-data', lambda: page_dashboard.get_data(), lambda: page_dashboard.TAB_JS),
    'metrics': (lambda: page_metrics.TAB_CSS, lambda: page_metrics.TAB_HTML, 'metrics-data', lambda: page_metrics.get_data(), lambda: page_metrics.TAB_JS),
    'config': (lambda: page_config.TAB_CSS, lambda: page_config.render_tab_html(), 'config-data', lambda: page_config.get_data(), lambda: page_config.render_tab_js()),
    'build': (lambda: page_build.TAB_CSS, lambda: page_build.TAB_HTML, 'build-data', lambda: page_build.get_data(),
              lambda: _fill(page_build.TAB_JS, BUILD_TARGET_ROUTE=_BUILD_TARGET_ROUTE)),
    'logs': (lambda: page_logs.TAB_CSS, lambda: page_logs.TAB_HTML, 'log-data', lambda: page_logs.get_data(),
             lambda: _fill(page_logs.TAB_JS, LOGS_DATA_ROUTE=_LOGS_DATA_ROUTE, MSGAPI_ROUTE=_MSG_API_ROUTE, MSGAPI_SETTINGS_ROUTE=_MSG_API_SETTINGS_ROUTE,
                           MSGAPI_SIMULATE_ROUTE=_MSG_API_SIMULATE_ROUTE)),
    'users': (lambda: page_users.TAB_CSS, lambda: page_users.TAB_HTML, '', None, lambda: page_users.TAB_JS),
    'backup': (lambda: page_backup.TAB_CSS, lambda: page_backup.TAB_HTML, 'backup-data', lambda: page_backup.get_data(), lambda: page_backup.TAB_JS),
    'audit': (lambda: page_audit.TAB_CSS, lambda: page_audit.TAB_HTML, 'audit-data', lambda: page_audit.get_data(),
              lambda: _fill(page_audit.TAB_JS, AUDIT_LIST_ROUTE=_AUDIT_LIST_ROUTE)),
    'review': (lambda: page_review.TAB_CSS, lambda: page_review.TAB_HTML, 'review-data', lambda: page_review.get_data(),
               lambda: _fill(page_review.TAB_JS, REVIEW_REFRESH_KEY=_REVIEW_REFRESH_KEY, REVIEW_TOGGLE_KEY=_REVIEW_TOGGLE_KEY, REVIEW_SCAN_START_KEY=_REVIEW_SCAN_START_KEY,
                             REVIEW_SCAN_PAUSE_KEY=_REVIEW_SCAN_PAUSE_KEY, REVIEW_SCAN_RESET_KEY=_REVIEW_SCAN_RESET_KEY, REVIEW_VERDICT_ROUTE=_REVIEW_VERDICT_ROUTE,
                             REVIEW_SETTINGS_ROUTE=_REVIEW_SETTINGS_ROUTE)),
    'crash': (lambda: page_crash.TAB_CSS, lambda: page_crash.TAB_HTML, 'crash-data', lambda: page_crash.get_data(), lambda: page_crash.TAB_JS),
    'prebuilt': (lambda: page_prebuilt.TAB_CSS, lambda: page_prebuilt.TAB_HTML, 'prebuilt-data', lambda: page_prebuilt.get_data(), lambda: page_prebuilt.TAB_JS),
    'titles': (lambda: page_titles.TAB_CSS, lambda: page_titles.TAB_HTML, 'titles-data', lambda: page_titles.get_data(),
               lambda: _fill(page_titles.TAB_JS, TITLES_LIST_ROUTE=_TITLES_LIST_ROUTE, TITLES_LOOKUP_ROUTE=_TITLES_LOOKUP_ROUTE, TITLES_SEARCH_ROUTE=_TITLES_SEARCH_ROUTE,
                             TITLES_SAVE_ROUTE=_TITLES_SAVE_ROUTE, TITLES_DELETE_ROUTE=_TITLES_DELETE_ROUTE, TITLES_COLORS_ROUTE=_TITLES_COLORS_ROUTE,
                             TITLES_CATEGORIES_ROUTE=_TITLES_CATEGORIES_ROUTE, TITLES_TITLE_ROUTE=_TITLES_TITLE_ROUTE, TITLES_TITLE_DELETE_ROUTE=_TITLES_TITLE_DELETE_ROUTE,
                             TITLES_GRANT_ROUTE=_TITLES_GRANT_ROUTE, TITLES_SETS_ROUTE=_TITLES_SETS_ROUTE, TITLES_DRAW_ROUTE=_TITLES_DRAW_ROUTE,
                             TITLES_LIBRARY_ROUTE=_TITLES_LIBRARY_ROUTE)),
    'points': (lambda: page_points.TAB_CSS, lambda: page_points.TAB_HTML, 'points-data', lambda: page_points.get_data(),
               lambda: _fill(page_points.TAB_JS, POINTS_LIST_ROUTE=_POINTS_LIST_ROUTE, POINTS_SEARCH_ROUTE=_POINTS_SEARCH_ROUTE, POINTS_CONFIG_ROUTE=_POINTS_CONFIG_ROUTE,
                             POINTS_APPLY_ROUTE=_POINTS_APPLY_ROUTE, POINTS_PRODUCTS_ROUTE=_POINTS_PRODUCTS_ROUTE, POINTS_BACKPACK_ROUTE=_POINTS_BACKPACK_ROUTE,
                             POINTS_GIVE_ROUTE=_POINTS_GIVE_ROUTE)),
    'schedule': (lambda: page_schedule.TAB_CSS, lambda: page_schedule.TAB_HTML, 'schedule-data', lambda: page_schedule.get_data(),
                 lambda: _fill(page_schedule.TAB_JS, SCHEDULE_LIST_ROUTE=_SCHEDULE_LIST_ROUTE, SCHEDULE_SYSTEM_ROUTE=_SCHEDULE_SYSTEM_ROUTE,
                               SCHEDULE_RUN_ROUTE=_SCHEDULE_RUN_ROUTE, SCHEDULE_SUB_ROUTE=_SCHEDULE_SUB_ROUTE, SCHEDULE_AT_ALL_ROUTE=_SCHEDULE_AT_ALL_ROUTE)),
}
# 公开页面的数据与隐藏动作:只有开放的标签,换成不带服务器路径的公开版
_PUBLIC_DATA = {'metrics': lambda: page_metrics.get_data(public=True)}
_PUBLIC_ACTIONS = {_METRICS_REFRESH_KEY: lambda: page_metrics.render_refresh(public=True)}


# ──────── 页面设置(右上角齿轮) ─────────────────────────────────────────────
# 只是页面显示偏好:存 data/webui.json 各设备共用,修改不记审计

_SETTINGS_PATH = os.path.join(boot.DATA_DIR, 'webui.json')
# 仪表盘不能隐藏
_HIDEABLE_TABS = frozenset(_TAB_IDS) - {'dashboard'}


def _hidden_tabs() -> list:
    """顶部隐藏的标签,按标签栏顺序;文件缺失或损坏时全部显示。"""
    try:
        with open(_SETTINGS_PATH, 'r', encoding='utf-8') as f:
            tabs = json.load(f).get('hidden_tabs')
    except (OSError, ValueError, AttributeError):
        return []
    return [t for t in _TAB_IDS if t in _HIDEABLE_TABS and t in tabs] if isinstance(tabs, list) else []


async def settings_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/settings`` body ``{hidden_tabs: [...]}`` —— 保存顶部隐藏的标签;仪表盘不能隐藏,不记审计。"""
    try:
        body = await request.json()
    except Exception:
        body = None
    tabs = body.get('hidden_tabs') if isinstance(body, dict) else None
    if not isinstance(tabs, list) or not all(isinstance(t, str) and t in _HIDEABLE_TABS for t in tabs):
        return web.json_response({'success': False, 'message': '页面设置格式错误'}, status=400)
    hidden = [t for t in _TAB_IDS if t in tabs]
    try:
        tmp = _SETTINGS_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'hidden_tabs': hidden}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _SETTINGS_PATH)
    except OSError:
        return web.json_response({'success': False, 'message': '页面设置保存失败'}, status=500)
    return web.json_response({'success': True, 'hidden_tabs': hidden})


# 站标在插件根的 _images/ 下
_LOGO_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), '_images', 'lgtbot_icon.png')


def _logo_data_uri() -> str:
    """顶栏站标 —— 读 ``_images/lgtbot_icon.png`` 转 data URI。"""
    try:
        with open(_LOGO_PATH, 'rb') as f:
            return 'data:image/png;base64,' + base64.b64encode(f.read()).decode('ascii')
    except OSError:
        return ''


_LOGO_DATA_URI = _logo_data_uri()


def _favicon() -> str:
    """网页图标用站标:面板经框架「新窗口打开」或子账号入口单独打开时显示在浏览器标签上。读不到站标就不加,空 href 会让浏览器拿页面本身当图标再请求一遍。"""
    return f'<link rel="icon" type="image/png" href="{_LOGO_DATA_URI}">' if _LOGO_DATA_URI else ''


# 主题存在浏览器里:主管理员默认跟随主框架面板;子账号与公开页面用不了主框架,只有浅色 / 深色,默认浅色,另存一个键免得同一浏览器里互相影响
_THEME_KEY, _SUB_THEME_KEY = 'lgtbot-page-theme', 'lgtbot-sub-theme'


def _json_script(value) -> str:
    """嵌进 script 标签的 JSON;转义 ``</`` 防止提前闭合。"""
    return json.dumps(value, ensure_ascii=False).replace('</', '<\\/')


def _public_links() -> str:
    """公开页面与「未开启」提示页上的链接按钮,地址与消息里的「添加好友」和支持按钮组相同。"""
    links = (('i-bot', '添加机器人', _buttons.robot_invite_link()), ('i-logs', '官方群聊', _buttons.BTN_OFFICIAL_GROUP['link']), ('i-build', '问题反馈', _buttons.BTN_FEEDBACK['link']))
    items = ''.join(f'<a class="link-btn" href="{html.escape(url)}" target="_blank" rel="noopener"><svg class="ui-icon"><use href="#{icon}"/></svg>{name}</a>' for icon, name, url in links)
    return f'<div class="link-btns">{items}</div>'


def _render_html(acc: dict | None = None, public: bool = False) -> str:
    """每次访问页面调用，生成最新 HTML(含各标签的内容和数据)。框架在事件循环里同步调用这里,不能放慢查询:用户数据由标签自己经路由在线程池里取。

    ``acc`` 是子账号(``accounts.session`` 的返回)时只拼它有权限的标签,其余标签的数据不取;脚本里的接口路径改到子账号入口下,没有重启权限时藏起两个重启按钮。
    ``public`` 为真时是公开页面:只拼开放的标签,数据用公开版,接口路径改到公开入口下,顶栏藏起设置与重启按钮、加上链接按钮。
    样式不含数据,各标签之间还互相借用(表单、徽标),所以总是全部拼上。
    """
    guest = public or acc is not None
    shown = accounts.PUBLIC_PAGES if public else acc['pages'] if acc else _TAB_IDS
    tabs = [t for t in _TAB_IDS if t in shown]
    first = tabs[0] if tabs else ''
    parts = [(t, p) for t, p in _TAB_PARTS.items() if t in tabs]
    buttons = '\n'.join(f'      <button class="tab{" active" if t == first else ""}" data-tab="{t}"><svg class="ui-icon tab-icon"><use href="#{icon}"/></svg>{name}{badge}</button>'
                        for t, name, icon, badge in _TAB_BAR if t in tabs)
    panes = '\n\n'.join(f'    <div id="tab-{t}" class="tab-pane{" active" if t == first else ""}">\n{_TAB_PARTS[t][1]()}\n    </div>' for t in tabs)
    js = '\n\n'.join([
        _fill(_MAIN_JS, PAGE_KEY=PAGE_KEY, RESTART_ROUTE=_RESTART_PANEL_ROUTE, PLANNED_ON='1' if _plugin_state.is_planned_restart() else '0',
              THEME_KEY=_SUB_THEME_KEY if guest else _THEME_KEY),
        _fill(_SETTINGS_JS, SETTINGS_ROUTE=_SETTINGS_ROUTE, ACCOUNTS_ROUTE=_ACCOUNTS_ROUTE, ACCOUNTS_LOGS_ROUTE=_ACCOUNTS_LOGS_ROUTE, PUBLIC_SETTINGS_ROUTE=_PUBLIC_SETTINGS_ROUTE,
              HIDDEN_TABS='' if guest else ','.join(_hidden_tabs())),
    ] + [p[4]() for _t, p in parts])
    view = None
    if guest:
        base = accounts.PUBLIC_PREFIX if public else accounts.SUB_PREFIX
        # 模板里的接口路径都写成单引号字符串
        js = js.replace("'/api/ext/lgtbot/", "'" + base).replace("'/api/web-pages/'", f"'{base}action/'")
        view = {'public': True} if public else {'name': acc['name'], 'restart': acc['restart']}
    data = _PUBLIC_DATA if public else {}
    # 内容与数据放最后换:里面可能有玩家写的文字,不能再被后面的占位替换动到
    return _fill(_MAIN_HTML, THEME_KEY=_SUB_THEME_KEY if guest else _THEME_KEY, THEME_DEFAULT='light' if guest else 'auto', FAVICON=_favicon(), ICON_SPRITE=_ICON_SPRITE,
                 LOGO_DATA_URI=_LOGO_DATA_URI, MAIN_CSS=_MAIN_CSS, SETTINGS_CSS=_SETTINGS_CSS, TAB_CSS='\n\n'.join(p[0]() for p in _TAB_PARTS.values()),
                 BODY_CLASS='sub-view public-view' if public else 'sub-view' if acc else '', SETTINGS_HIDDEN=' hidden' if public else '',
                 PUBLIC_LINKS=_public_links() if public else '',
                 RESTART_HIDDEN=' hidden' if public or (acc and not acc['restart']) else '',
                 TAB_BUTTONS=buttons, PAGE_JS=_fill(js, SUB_BASE=accounts.SUB_PREFIX), TAB_PANES=panes, PANEL_VIEW=_json_script(view),
                 TAB_DATA='\n'.join(f'  <script id="{p[2]}" type="application/json">{data.get(t, p[3])()}</script>' for t, p in parts if p[2]))


def _render_login() -> str:
    """子账号登录页;链接的 ``?u=`` 预填账号。"""
    return _fill(_LOGIN_HTML, THEME_KEY=_SUB_THEME_KEY, FAVICON=_favicon(), ICON_SPRITE=_ICON_SPRITE, LOGO_DATA_URI=_LOGO_DATA_URI, MAIN_CSS=_MAIN_CSS, SUB_BASE=accounts.SUB_PREFIX)


def _render_notice(text: str, links: bool = False) -> str:
    """公开页面未开启、访问过于频繁时给的提示页;``links`` 带上链接按钮。"""
    return _fill(_NOTICE_HTML, THEME_KEY=_SUB_THEME_KEY, FAVICON=_favicon(), ICON_SPRITE=_ICON_SPRITE, LOGO_DATA_URI=_LOGO_DATA_URI, MAIN_CSS=_MAIN_CSS, TEXT=html.escape(text),
                 PUBLIC_LINKS=_public_links() if links else '')


# ──────── 重启 / 计划重启端点(面板按钮 GET) ───────────────────────────────
# 与 /重启 指令共用 check_and_prepare_restart + schedule_exec_after:有活跃对局则原子拒绝,
# 否则 0.5s 后 os.execv 整进程,确保 C++ 二进制真正被新进程重新 dlopen。

async def _render_restart(reason: str = '') -> str:
    """触发重启 + 返回单个 ``<div id="msg">…</div>``。

    只用做 JS 的回执片段:main.js 的「重启 LGTBot」按钮 fetch 后用 DOMParser 抠
    #msg.textContent 显示成顶部横幅，所以不带任何 HTML 外壳。
    ``data-level`` 决定横幅颜色:拒绝重启为 ``warn``,其余为 ``info``。

    ``reason`` 是面板弹窗里可填的「更新内容」,随重启通知发给还有等待中房间的群。
    """
    # 延迟 import 断开循环依赖(dispatcher 间接 import 本模块)
    from .. import dispatcher
    rooms = dispatcher.snapshot_waiting_rooms()   # ★ 必须在释放引擎之前
    ok, msg = dispatcher.check_and_prepare_restart()
    # record 同步写盘,返回即已持久化 —— 先落审计与重启计数再调度 execv,换进程后记录仍在
    audit.record('restart', '重启 LGTBot',
                 (f'更新内容：{reason}' if reason else '') if ok else msg,
                 ok=ok, src=audit.SRC_PANEL)
    if ok:
        metrics.record_restart()
        await dispatcher._notify_restart_rooms(reason, rooms=rooms)
        dispatcher.schedule_exec_after(0.5)
    return f'<div id="msg" data-level="{"info" if ok else "warn"}">{html.escape(msg)}</div>'


async def restart_panel_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/panel-restart?reason=<更新内容>`` —— 面板重启按钮,响应 ``#msg`` 片段。

    走 ``register_route`` 而非隐藏 action:后者的 provider 不接参数,拿不到 ``?reason=``。
    """
    reason = (request.query.get('reason') or '').strip()[:_RESTART_REASON_MAX]
    return web.Response(text=await _render_restart(reason), content_type='text/html')


async def logs_data_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/logs/data`` —— 消息日志自动刷新,只返回日志缓冲的 JSON。"""
    return web.Response(text=page_logs.get_data(), content_type='application/json')


def _toggle_planned_restart_fragment(reason: str = '', auto: bool = False) -> str:
    """切换「计划重启」维护模式(与命令 /计划重启 同一核心 set_planned_mode)。

    ``reason`` 为管理员在面板输入的维护原因,``auto`` 为弹窗勾选的「自动重启」
    (均仅开启时生效)。返回 ``#msg``(提示文案)+ ``#state``(1/0 新状态),
    main.js 据此更新顶栏按钮的文案与高亮。
    """
    from .. import dispatcher
    on, msg = dispatcher.set_planned_mode(
        not _plugin_state.is_planned_restart(), reason, auto)
    audit.record('restart', '计划重启模式',
                 ('已开启维护模式' + (f'（原因：{reason}）' if reason else '')
                  + (' + 自动重启' if auto and on else ''))
                 if on else '已取消维护模式', src=audit.SRC_PANEL)
    return (f'<div id="msg">{html.escape(msg)}</div>'
            f'<div id="state">{1 if on else 0}</div>')


async def planned_restart_handler(request: 'web.Request') -> 'web.Response':
    """``GET /api/ext/lgtbot/planned-restart?reason=<原因>&auto=1`` —— 切换维护模式,响应 ``#msg`` + ``#state`` 片段。

    走 ``register_route`` 而非隐藏 action:后者的 provider 不接参数,拿不到 ``?reason=``。
    """
    reason = (request.query.get('reason') or '').strip()[:200]   # 截断防超长文案
    auto = (request.query.get('auto') or '') in ('1', 'true')
    return web.Response(text=_toggle_planned_restart_fragment(reason, auto),
                        content_type='text/html')


# ──────── LazyHtmlDict ──────────────────────────────────────────────────

class _LazyHtmlDict(dict):
    """字典子类:访问 'html' key 时调用 provider 动态生成;其他键正常字典行为。

    框架 ``get_page_html`` 内部对 'html' 字段先做 truthy 检查再取值,两次都直调 provider
    会让有副作用的 action 执行两遍(释放 C++ 引擎这类操作会 double-free)。
    本类 ``.get('html')`` 只返回 truthy 占位，真正生成留给 ``__getitem__``。
    """

    def __init__(self, base: dict, html_provider):
        super().__init__(base)
        self._provider = html_provider

    def get(self, key, default=None):
        if key == 'html':
            return True
        return super().get(key, default)

    def __getitem__(self, key):
        if key == 'html':
            return self._provider()
        return super().__getitem__(key)


# ──────── 侧边栏过滤 wrap ────────────────────────────────────────────────

def _ensure_get_pages_filters_hidden():
    """把 ``web_pages.get_pages`` 包一层，从侧边栏列表里过滤掉所有 ``_HIDDEN_KEYS``。

    幂等(``_lgtbot_wrapped`` 标记防重复包);链式(``_lgtbot_inner`` 保留对原
    函数的引用，与其它插件后续的 wrap 兼容)。
    """
    cur = web_pages.get_pages
    if getattr(cur, '_lgtbot_wrapped', False):
        return
    inner = cur

    def filtered():
        return [p for p in inner() if p.get('key') not in _HIDDEN_KEYS]

    filtered._lgtbot_wrapped = True
    filtered._lgtbot_inner = inner
    web_pages.get_pages = filtered


# ──────── 注册 / 注销 ────────────────────────────────────────────────────

def _register_hidden_action(key: str, provider):
    """注册一个隐藏的 action 端点(不出现在侧边栏，只供 JS fetch 触发)。"""
    base = {
        'key': key,
        'label': '',
        'source': 'plugin',
        'source_name': 'LGTBot_ElainaBot',
        'html': '',
        'html_file': '',
        'icon': '',
    }
    web_pages._registry[key] = _LazyHtmlDict(base, provider)


def _threaded(fn, with_reason: bool = False):
    """把同步的慢动作包成 register_route 用的异步 handler:工作线程里执行,响应仍是 ``<pre id="result">`` 片段。

    隐藏 action 的 provider 由框架在事件循环里同步调用,git / 网络 / 打包 / 删目录这类慢动作会让整个 bot 的收发卡到结束。
    ``with_reason`` 为真且请求带 ``?reason=`` 时,把截断后的更新内容传给 ``fn``。
    """
    async def handler(request):
        args = ()
        if with_reason and 'reason' in request.query:
            args = (request.query['reason'].strip()[:_RESTART_REASON_MAX],)
        return web.Response(text=await asyncio.to_thread(fn, *args), content_type='text/html')
    return handler


def _actions() -> tuple:
    """隐藏动作:(key, provider, 所属标签);标签为 None 的只有主管理员能用。注册时现取 provider。"""
    return (
        # 仪表盘:清理缓存 + 进行中对局列表(只读,前端每几秒实时轮询)
        (_DASH_CLEAR_AVATAR_KEY, page_dashboard.render_clear_avatar, 'dashboard'),
        (_DASH_CLEAR_AVATAR_7D_KEY, page_dashboard.render_clear_avatar_7d, 'dashboard'),
        (_DASH_CLEAR_GEN_KEY, page_dashboard.render_clear_gen, 'dashboard'),
        (_DASH_CLEAR_GEN_7D_KEY, page_dashboard.render_clear_gen_7d, 'dashboard'),
        (_DASH_CLEAR_MATCH_ALL_KEY, page_dashboard.render_clear_match_all, 'dashboard'),
        (_DASH_CLEAR_MATCH_7D_KEY, page_dashboard.render_clear_match_7d, 'dashboard'),
        (_DASH_MATCHES_KEY, page_dashboard.render_matches, 'dashboard'),
        # 配置管理:插件配置热重载(key 沿用 dash 前缀,与 JS 侧一致)+ 紧急公告的开关翻转 / 清空已通知群
        (_DASH_RELOAD_CONFIG_KEY, page_config.render_reload_config, 'config'),
        (_URGENT_TOGGLE_KEY, page_config.render_urgent_toggle, 'config'),
        (_URGENT_RESET_KEY, page_config.render_urgent_reset, 'config'),
        # 引擎编译;编译 API 的 Token 也能调重启 API,只给主管理员
        (_BUILD_FULL_KEY, page_build.render_build_full, 'build'),
        (_BUILD_INCR_KEY, page_build.render_build_incr, 'build'),
        (_BUILD_BRIDGE_KEY, page_build.render_build_bridge, 'build'),
        (_BUILD_LIST_KEY, page_build.render_build_list, 'build'),
        (_BUILD_CUSTOM_KEY, page_build.render_build_custom, 'build'),
        (_BUILD_NEWTARGET_KEY, page_build.render_build_new_target, 'build'),
        (_BUILD_KILL_KEY, page_build.render_build_kill, 'build'),
        (_BUILD_CLEAN_KEY, page_build.render_build_clean, 'build'),
        (_BUILD_LOG_KEY, page_build.render_build_log, 'build'),
        (_BUILD_API_TOKEN_KEY, build_api.render_api_token, None),
        # 数据备份列表(恢复 / 删除 / 下载要接 ?name=,走真路由)
        (_BACKUP_LIST_KEY, page_backup.render_list, 'backup'),
        # 昵称审核:总开关 + 批量扫描控制(单条处置走带 ?key= 的真路由)
        (_REVIEW_REFRESH_KEY, page_review.render_refresh, 'review'),
        (_REVIEW_TOGGLE_KEY, page_review.render_toggle, 'review'),
        (_REVIEW_SCAN_START_KEY, page_review.render_scan_start, 'review'),
        (_REVIEW_SCAN_PAUSE_KEY, page_review.render_scan_pause, 'review'),
        (_REVIEW_SCAN_RESET_KEY, page_review.render_scan_reset, 'review'),
        # 崩溃转储列表刷新(查看正文 / 下载走带 ?name= 的真路由)
        (_CRASH_LIST_KEY, page_crash.render_list, 'crash'),
        # 指标面板统一刷新:数据统计 + 运行指标 + 游戏数据
        (_METRICS_REFRESH_KEY, page_metrics.render_refresh, 'metrics'),
        # 预编译部署:进度轮询 / 取消下载 / 本地·预编译切换
        (_PREBUILT_STATE_KEY, page_prebuilt.render_state, 'prebuilt'),
        (_PREBUILT_CANCEL_KEY, page_prebuilt.render_cancel, 'prebuilt'),
        (_PREBUILT_SWITCH_LOCAL_KEY, page_prebuilt.render_switch_local, 'prebuilt'),
        (_PREBUILT_SWITCH_PREBUILT_KEY, page_prebuilt.render_switch_prebuilt, 'prebuilt'),
    )


def register():
    """在 ``web_pages._registry`` 中注册主页与所有 action 端点,并挂上带参的真路由。

    可见的只有 ``lgtbot``(「LGTBot 机器人」侧边栏入口);其余 action key 被 filter wrap
    屏蔽，不出现在侧边栏列表，各自用途见文件顶部的常量注释。
    """
    # 主页(可见)
    log_base = {
        'key': PAGE_KEY,
        'label': 'LGTBot 机器人',
        'source': 'plugin',
        'source_name': 'LGTBot_ElainaBot',
        'html': '',          # 占位,会被 _LazyHtmlDict 覆盖
        'html_file': '',
        'icon': '',
    }
    web_pages._registry[PAGE_KEY] = _LazyHtmlDict(log_base, _render_html)

    acts = _actions()
    for key, provider, _tab in acts:
        _register_hidden_action(key, provider)

    web_pages.register_route('GET', _BACKUP_RESTORE_ROUTE, page_backup.restore_handler, auth=True)
    web_pages.register_route('GET', _BACKUP_DELETE_ROUTE, page_backup.delete_handler, auth=True)
    web_pages.register_route('GET', _BACKUP_DOWNLOAD_ROUTE, page_backup.download_handler, auth=True)
    web_pages.register_route('GET', _BIND_BOT_ROUTE, page_dashboard.bind_bot_handler, auth=True)
    web_pages.register_route('GET', _BIND_MATCH_ROUTE, page_dashboard.bind_match_handler, auth=True)
    web_pages.register_route('POST', _BUILD_TARGET_ROUTE, page_build.target_handler, auth=True)
    for route, fn in _THREADED_ROUTES:
        web_pages.register_route('GET', route, _threaded(fn, route in _UPDATE_REASON_ROUTES), auth=True)
    web_pages.register_route('GET', _PLANNED_RESTART_ROUTE, planned_restart_handler, auth=True)
    web_pages.register_route('GET', _RESTART_PANEL_ROUTE, restart_panel_handler, auth=True)
    web_pages.register_route('GET', _CRASH_VIEW_ROUTE, page_crash.view_handler, auth=True)
    web_pages.register_route('GET', _CRASH_DOWNLOAD_ROUTE, page_crash.download_handler, auth=True)
    web_pages.register_route('GET', _CRASH_DELETE_ROUTE, page_crash.delete_handler, auth=True)
    web_pages.register_route('GET', _CORE_DOWNLOAD_ROUTE, page_crash.core_download_handler, auth=True)
    web_pages.register_route('GET', _CORE_DELETE_ROUTE, page_crash.core_delete_handler, auth=True)
    web_pages.register_route('GET', _USERS_PAGE_ROUTE, page_users.page_handler, auth=True)
    web_pages.register_route('GET', _LOGS_DATA_ROUTE, logs_data_handler, auth=True)
    web_pages.register_route('GET', _AUDIT_LIST_ROUTE, page_audit.list_handler, auth=True)
    web_pages.register_route('GET', _REVIEW_VERDICT_ROUTE, page_review.verdict_handler, auth=True)
    web_pages.register_route('GET', _REVIEW_SETTINGS_ROUTE, page_review.settings_handler, auth=True)
    web_pages.register_route('POST', _CONFIG_SAVE_ROUTE, page_config.save_config_handler, auth=True)
    web_pages.register_route('POST', _GAMES_SAVE_ROUTE, page_config.games_save_handler, auth=True)
    # 预编译:下载 / 镜像测速 / 记住下载镜像(均 POST)
    web_pages.register_route('POST', _PREBUILT_DOWNLOAD_ROUTE, page_prebuilt.download_handler, auth=True)
    web_pages.register_route('POST', _PREBUILT_TESTMIRRORS_ROUTE, page_prebuilt.test_mirrors_handler, auth=True)
    web_pages.register_route('POST', _PREBUILT_MIRROR_ROUTE, page_prebuilt.mirror_select_handler, auth=True)
    web_pages.register_route('POST', _PREBUILT_UPLOAD_ROUTE, page_prebuilt.upload_handler, auth=True)
    # 编译 API:auth=False 跳过面板登录校验 —— handler 内部验独立 token(data/build/api_token),供框架内其他插件程序化调用
    web_pages.register_route('POST', _BUILD_API_COMPILE_ROUTE, build_api.compile_handler, auth=False)
    web_pages.register_route('POST', _BUILD_API_TERMINATE_ROUTE, build_api.terminate_handler, auth=False)
    web_pages.register_route('GET', _BUILD_API_STATUS_ROUTE, build_api.status_handler, auth=False)
    # 重启 / 计划重启 API(同 token 体系;计划重启支持 enable/auto/reason 请求体)
    web_pages.register_route('POST', _RESTART_API_ROUTE, restart_api.restart_handler, auth=False)
    web_pages.register_route('POST', _PLANNED_API_ROUTE, restart_api.planned_restart_handler, auth=False)
    web_pages.register_route('POST', _AT_ALL_API_ROUTE, at_all_api.at_all_handler, auth=False)
    web_pages.register_route('GET', _AT_ALL_LIST_API_ROUTE, at_all_api.list_handler, auth=False)
    web_pages.register_route('POST', _AT_ALL_CANCEL_API_ROUTE, at_all_api.cancel_handler, auth=False)
    # 外部消息 API:auth=False,handler 自验独立 token(data/message_api.json)
    web_pages.register_route('POST', _MSG_API_ROUTE, message_api.message_handler, auth=False)
    web_pages.register_route('GET', _MSG_API_SETTINGS_ROUTE, message_api.settings_get_handler, auth=True)
    web_pages.register_route('POST', _MSG_API_SETTINGS_ROUTE, message_api.settings_post_handler, auth=True)
    web_pages.register_route('POST', _MSG_API_SIMULATE_ROUTE, message_api.simulate_handler, auth=True)
    web_pages.register_route('GET', _TITLES_LIST_ROUTE, page_titles.list_handler, auth=True)
    web_pages.register_route('GET', _TITLES_LOOKUP_ROUTE, page_titles.lookup_handler, auth=True)
    web_pages.register_route('GET', _TITLES_SEARCH_ROUTE, page_titles.search_handler, auth=True)
    web_pages.register_route('POST', _TITLES_SAVE_ROUTE, page_titles.save_handler, auth=True)
    web_pages.register_route('POST', _TITLES_DELETE_ROUTE, page_titles.delete_handler, auth=True)
    web_pages.register_route('POST', _TITLES_COLORS_ROUTE, page_titles.colors_handler, auth=True)
    web_pages.register_route('POST', _TITLES_CATEGORIES_ROUTE, page_titles.categories_handler, auth=True)
    web_pages.register_route('POST', _TITLES_TITLE_ROUTE, page_titles.title_handler, auth=True)
    web_pages.register_route('POST', _TITLES_TITLE_DELETE_ROUTE, page_titles.title_delete_handler, auth=True)
    web_pages.register_route('POST', _TITLES_GRANT_ROUTE, page_titles.grant_handler, auth=True)
    web_pages.register_route('POST', _TITLES_SETS_ROUTE, page_titles.sets_handler, auth=True)
    web_pages.register_route('POST', _TITLES_DRAW_ROUTE, page_titles.draw_handler, auth=True)
    web_pages.register_route('POST', _TITLES_LIBRARY_ROUTE, page_titles.library_handler, auth=True)
    for method, route, fn in _SCHEDULE_ROUTES + _POINTS_ROUTES:
        web_pages.register_route(method, route, fn, auth=True)
    web_pages.register_route('POST', _SETTINGS_ROUTE, settings_handler, auth=True)
    web_pages.register_route('GET', _ACCOUNTS_ROUTE, accounts.admin_list_handler, auth=True)
    web_pages.register_route('POST', _ACCOUNTS_ROUTE, accounts.admin_post_handler, auth=True)
    web_pages.register_route('GET', _ACCOUNTS_LOGS_ROUTE, accounts.admin_logs_handler, auth=True)
    web_pages.register_route('GET', _PUBLIC_SETTINGS_ROUTE, accounts.admin_public_handler, auth=True)
    web_pages.register_route('POST', _PUBLIC_SETTINGS_ROUTE, accounts.admin_public_handler, auth=True)
    # 子账号入口免框架登录:handler 自验子账号会话,再按标签权限分发
    web_pages.register_route('*', _SUB_ROUTE, accounts.sub_handler, auth=False)
    # 公开页面免登录、只读:只注册 GET,handler 只给开放标签的页面与隐藏动作并按 IP 限流
    web_pages.register_route('GET', _PUBLIC_ROUTE, accounts.public_handler, auth=False)
    accounts.setup(render=_render_html, login=_render_login, public=lambda: _render_html(public=True), notice=_render_notice, route_tabs=_SUB_ROUTE_TABS,
                   action_tabs={k: t for k, _p, t in acts if t}, actions={k: p for k, p, t in acts if t}, public_actions=_PUBLIC_ACTIONS, tabs=_TAB_NAMES)

    _ensure_get_pages_filters_hidden()


def unregister():
    web_pages.unregister_page(PAGE_KEY)
    for k in _HIDDEN_KEYS:
        web_pages.unregister_page(k)
    web_pages.unregister_route('GET', _BACKUP_RESTORE_ROUTE)
    web_pages.unregister_route('GET', _BACKUP_DELETE_ROUTE)
    web_pages.unregister_route('GET', _BACKUP_DOWNLOAD_ROUTE)
    web_pages.unregister_route('GET', _BIND_BOT_ROUTE)
    web_pages.unregister_route('GET', _BIND_MATCH_ROUTE)
    web_pages.unregister_route('POST', _BUILD_TARGET_ROUTE)
    for route, _fn in _THREADED_ROUTES:
        web_pages.unregister_route('GET', route)
    web_pages.unregister_route('GET', _PLANNED_RESTART_ROUTE)
    web_pages.unregister_route('GET', _RESTART_PANEL_ROUTE)
    web_pages.unregister_route('GET', _CRASH_VIEW_ROUTE)
    web_pages.unregister_route('GET', _CRASH_DOWNLOAD_ROUTE)
    web_pages.unregister_route('GET', _CRASH_DELETE_ROUTE)
    web_pages.unregister_route('GET', _CORE_DOWNLOAD_ROUTE)
    web_pages.unregister_route('GET', _CORE_DELETE_ROUTE)
    web_pages.unregister_route('GET', _USERS_PAGE_ROUTE)
    web_pages.unregister_route('GET', _LOGS_DATA_ROUTE)
    web_pages.unregister_route('GET', _AUDIT_LIST_ROUTE)
    web_pages.unregister_route('GET', _REVIEW_VERDICT_ROUTE)
    web_pages.unregister_route('GET', _REVIEW_SETTINGS_ROUTE)
    web_pages.unregister_route('POST', _CONFIG_SAVE_ROUTE)
    web_pages.unregister_route('POST', _GAMES_SAVE_ROUTE)
    web_pages.unregister_route('POST', _PREBUILT_DOWNLOAD_ROUTE)
    web_pages.unregister_route('POST', _PREBUILT_TESTMIRRORS_ROUTE)
    web_pages.unregister_route('POST', _PREBUILT_MIRROR_ROUTE)
    web_pages.unregister_route('POST', _PREBUILT_UPLOAD_ROUTE)
    web_pages.unregister_route('POST', _BUILD_API_COMPILE_ROUTE)
    web_pages.unregister_route('POST', _BUILD_API_TERMINATE_ROUTE)
    web_pages.unregister_route('GET', _BUILD_API_STATUS_ROUTE)
    web_pages.unregister_route('POST', _RESTART_API_ROUTE)
    web_pages.unregister_route('POST', _PLANNED_API_ROUTE)
    web_pages.unregister_route('POST', _AT_ALL_API_ROUTE)
    web_pages.unregister_route('GET', _AT_ALL_LIST_API_ROUTE)
    web_pages.unregister_route('POST', _AT_ALL_CANCEL_API_ROUTE)
    web_pages.unregister_route('POST', _MSG_API_ROUTE)
    web_pages.unregister_route('GET', _MSG_API_SETTINGS_ROUTE)
    web_pages.unregister_route('POST', _MSG_API_SETTINGS_ROUTE)
    web_pages.unregister_route('POST', _MSG_API_SIMULATE_ROUTE)
    web_pages.unregister_route('GET', _TITLES_LIST_ROUTE)
    web_pages.unregister_route('GET', _TITLES_LOOKUP_ROUTE)
    web_pages.unregister_route('GET', _TITLES_SEARCH_ROUTE)
    web_pages.unregister_route('POST', _TITLES_SAVE_ROUTE)
    web_pages.unregister_route('POST', _TITLES_DELETE_ROUTE)
    web_pages.unregister_route('POST', _TITLES_COLORS_ROUTE)
    web_pages.unregister_route('POST', _TITLES_CATEGORIES_ROUTE)
    web_pages.unregister_route('POST', _TITLES_TITLE_ROUTE)
    web_pages.unregister_route('POST', _TITLES_TITLE_DELETE_ROUTE)
    web_pages.unregister_route('POST', _TITLES_GRANT_ROUTE)
    web_pages.unregister_route('POST', _TITLES_SETS_ROUTE)
    web_pages.unregister_route('POST', _TITLES_DRAW_ROUTE)
    web_pages.unregister_route('POST', _TITLES_LIBRARY_ROUTE)
    for method, route, _fn in _SCHEDULE_ROUTES + _POINTS_ROUTES:
        web_pages.unregister_route(method, route)
    web_pages.unregister_route('POST', _SETTINGS_ROUTE)
    web_pages.unregister_route('GET', _ACCOUNTS_ROUTE)
    web_pages.unregister_route('POST', _ACCOUNTS_ROUTE)
    web_pages.unregister_route('GET', _ACCOUNTS_LOGS_ROUTE)
    web_pages.unregister_route('GET', _PUBLIC_SETTINGS_ROUTE)
    web_pages.unregister_route('POST', _PUBLIC_SETTINGS_ROUTE)
    web_pages.unregister_route('*', _SUB_ROUTE)
    web_pages.unregister_route('GET', _PUBLIC_ROUTE)
