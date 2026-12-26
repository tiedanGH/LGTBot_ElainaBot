#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""私信自动建议:消息下方的几条指令,点一下直接作为用户消息发出(QQ 单聊消息的 ``suggest_prompt``)。

点了就发,所以只放不用改参数、误触没有代价的指令原文。只有单聊的文本与 Markdown 消息能带,每条消息最多 3 条,每条最多 20 个汉字。
点击时平台另发一条内容为空的按钮事件,指令处理器匹配不到,不会重复执行。
"""

from __future__ import annotations

from core.base.logger import get_logger, PLUGIN

from . import log_attribution

log = get_logger(PLUGIN, 'LGTBot')

_MAX_LEN = 20

MENU = ('/战绩', '/关于', '/数据统计')      # 欢迎菜单

# 引擎发到私信的消息:先按消息分类(见 callbacks.cb_match_event),再按固定文案。带 / 的是元指令,不带的是对局与房间里的指令
_BY_KIND = {
    'unknown_meta': ('/帮助', '/游戏列表'),             # 没在游戏里,或元指令写错
    'unknown_game_name': ('/游戏列表', '/帮助'),
}
_BY_TEXT = (
    ('进入挂机状态', ('帮助', '赛况')),
    ('您被淘汰了', ('/退出',)),
    ('您已经被淘汰', ('/退出',)),                       # 淘汰后又发了游戏指令
)
_SOLO_OVER = '因为玩家数小于 2'                         # 单机局结算不记录的原因


def for_engine(kind: str, game: str, msg: str) -> tuple:
    """引擎发到私信的这条消息带哪些建议,没有合适的返回空。``game`` 是当前游戏名,可能未知。"""
    if kind == 'new_game':
        return ((f'/规则 {game}',) if game else ()) + ('帮助', '/退出')
    if kind == 'game_over_unrecorded' and _SOLO_OVER in msg:
        return ((f'/新游戏 {game} 单机',) if game else ()) + ('/游戏列表',)
    return _BY_KIND.get(kind) or next((prompts for text, prompts in _BY_TEXT if text in msg), ())


def field(prompts) -> dict:
    """带上建议的发送参数,没有建议时为空。用平台格式传:较旧的主框架不认识这个参数,会原样并进消息体。"""
    items = [{'text': t} for t in prompts if len(t) <= _MAX_LEN]
    return {'suggest_prompt': items} if items else {}


def _refused(data) -> int:
    """平台明确拒收时的错误码;成功或网络异常(-1,可能已经送达)返回 0。"""
    code = (data.get('err_code') or data.get('code')) if isinstance(data, dict) else 0
    return code if isinstance(code, int) and code > 0 else 0


async def reply(event, md: str, prompts, **kwargs) -> None:
    """回复事件,私信里带上自动建议;平台拒收时去掉建议重发一次。"""
    if not str(event.reply_endpoint or '').startswith('/v2/users/'):
        await event.reply(md, **kwargs)
        return
    with log_attribution.mark_outbound():       # 被拒时不让主框架另发报错模板
        code = _refused(await event.reply(md, **field(prompts), **kwargs))
    if code:
        log.warning(f'⚠️ [自动建议] 带建议的消息被拒收（{code}），去掉建议重发')
        await event.reply(md, **kwargs)
