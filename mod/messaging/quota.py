#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""被动消息引用配额管理（绕过 QQ 单条消息被动回复条数限制）

QQ 协议事实（官方文档「被动消息」表,按场景区分）：
  · 群聊:每个 msg_id 可被回复 **5** 次（msg_seq=1..5），**60 分钟**后过期
  · 单聊:每个 msg_id 可被回复 **4** 次，**60 分钟**后过期
  · 每个 event_id（INTERACTION 等）独立计一轮配额:群聊私信都是 5 次、**5 分钟**过期
  · 在消息上挂 callback 按钮，用户点击 → 新 INTERACTION_CREATE → 新 event_id
    → 又获得一轮新配额，从而绕过单引用条数的硬限制
  · 被动回复不占主动消息频控(单群 20 条/分钟、bot 总量 60 条/分钟)

本模块策略：
  · 每个目标一个**引用池**:TTL 内的 msg_id / event_id 各自计次,发送时先用最快过期的那条。
    新引用不覆盖旧引用剩下的次数;全量群的日常聊天也登记进来(见 dispatcher.lgtbot_dispatch)
  · 倒数第 2 条起自动追加「🔄 刷新」按钮（type=1 callback;按池内剩余次数:剩 1 条 🔄,剩 0 条 ⚠️）
  · 用户点击 → ACK + 立即登记新引用 + 唤醒可能在等待的发送协程
  · 发送时若配额满，最长等待 15s 等待新刷新事件再重试
  · QQ 判某条引用已失效时,发送出口用 ``drop_ref`` 把它移出池子
  · 私信没有可用引用时用 ``borrow_group_ref`` 借玩家本人在群里发的消息的 msg_id(官方:可私聊回复该群消息的发送者,
    需好友关系,有效期与次数按群聊算、与群内回复共用);被拒时 ``release_ref`` 退回、``block_borrow`` 暂停借用

场景由 key 前缀判定（``helpers.target_key``:群 'g:' / 单聊 'u:'），配额与
TTL 都经 ``ref_quota`` / ``ref_ttl`` 按场景取值,event_id 不分场景。
"""

from __future__ import annotations
import asyncio
import time
import threading

from core.base.logger import get_logger, PLUGIN
from .. import state, boot

log = get_logger(PLUGIN, 'LGTBot')

# ──────── 常量配置 ────────────────────────────────────────────────────────
# TTL 各留余量(群与单聊都是 60min-60s):QQ 从消息发出计时,我们从收到计时。
REF_QUOTA_GROUP = 5
REF_QUOTA_DM = 4
REF_TTL_GROUP = 3540.0
REF_TTL_DM = 3540.0
# event_id(按钮回调)群聊私信都是 5 分钟过期、可回复 5 次:过期会被拒(40034026)
REF_TTL_EVENT = 290.0
REF_QUOTA_EVENT = 5
REFRESH_WAIT_TIMEOUT = 15.0      # 配额耗尽时等待刷新的最长秒数（可在 config.yaml 覆盖）
REF_POOL_MAX = 32                # 单个目标同时保留的引用数;32 条 × 5 次
DM_BORROW_COOLDOWN = 3600.0      # 借群引用私聊被拒后暂停的秒数:非好友按人,本 bot 还不能借(越权)按全局
RELAY_BUTTON_DATA = '__lgt_relay__'


def is_dm_key(key: str) -> bool:
    """key 是否单聊场景('u:<uid>';其余按群聊规则)。"""
    return str(key).startswith('u:')


def ref_quota(key: str, ref_type: str = 'msg_id') -> int:
    """每条引用可被动回复的条数:msg_id 群 5 / 单聊 4,event_id 都是 5。"""
    if ref_type == 'event_id':
        return REF_QUOTA_EVENT
    return REF_QUOTA_DM if is_dm_key(key) else REF_QUOTA_GROUP


def ref_ttl(key: str, ref_type: str = 'msg_id') -> float:
    """引用的有效期秒数:msg_id ~60min,event_id ~5min(群聊私信一样)。"""
    if ref_type == 'event_id':
        return REF_TTL_EVENT
    return REF_TTL_DM if is_dm_key(key) else REF_TTL_GROUP


def refresh_threshold(key: str) -> int:
    """第 N 条起追加刷新按钮 = 倒数第 2 条(群 4/5 条,单聊 3/4 条)。"""
    return ref_quota(key) - 1

# ──────── 内部状态 ────────────────────────────────────────────────────────
# key = 'g:<gid>' / 'u:<uid>'
# value = [ref, ...] 按登记先后排列(event_id 有效期短,不一定是过期先后),
#         ref = {'ref_type': 'msg_id'|'event_id', 'ref_value', 'count', 'expires_at', 'appid'[, 'uid']}
#         群聊 msg_id 带 'uid'(发送者),私信借用时按它找本人的消息
#
# 取自 boot._get_persistent():旧 callback 与新 dispatcher 操作同一份字典,热重载不丢配额状态。
_p = boot._get_persistent()
_active_ref: dict[str, list[dict]] = _p['active_ref']
_ref_lock = threading.Lock()
# 借用冷却:uid → 到期时刻,'*' 为全局
_borrow_block: dict[str, float] = _p.setdefault('dm_borrow_block', {})


def _live_pool(key: str, now: float) -> list[dict]:
    """取 key 的引用池并剔除过期项,池空时连 key 一起删。调用方须持有 ``_ref_lock``。"""
    live = [r for r in _active_ref.get(key) or () if now <= r['expires_at']]
    if live:
        _active_ref[key] = live
    else:
        _active_ref.pop(key, None)
    return live

# 等待器：每个等待中的协程持有独立 asyncio.Event —— 共享一个时 ev.clear() 会擦掉刚到达的信号,导致死等。
_ref_waiters: dict[str, list[asyncio.Event]] = _p['ref_waiters']


# ──────── 对外接口 ────────────────────────────────────────────────────────

def refresh_ref(key: str, ref_type: str, ref_value: str, appid: str = '', uid: str = ''):
    """把一条新引用登记进某 target 的引用池（用户消息或按钮点击时调用）

    用户消息 → msg_id；INTERACTION → event_id。池满时挤掉最早登记的那条。``uid`` 是群消息的发送者,私信借用时用。
    私信里登记引用说明对方已是好友,顺带解除他的借用冷却。
    登记会唤醒该 key 下所有正在 wait_and_consume 中阻塞的协程。
    """
    if not ref_value:
        return
    with _ref_lock:
        now = time.time()
        pool = _live_pool(key, now)
        # 同一条消息可能被多个 handler 各登记一次;重置计数会让它多回复几次 → 被拒
        if any(r['ref_value'] == ref_value for r in pool):
            return
        ref = {
            'ref_type': ref_type,
            'ref_value': ref_value,
            'count': 0,
            'expires_at': now + ref_ttl(key, ref_type),
            'appid': appid,
        }
        if uid:
            ref['uid'] = uid
        pool.append(ref)
        del pool[:-REF_POOL_MAX]
        _active_ref[key] = pool
        if is_dm_key(key):
            _borrow_block.pop(key[2:], None)

    # 唤醒所有等待器（asyncio.Event 跨线程 set 必须走 call_soon_threadsafe）
    waiters = list(_ref_waiters.get(key, ()))
    if not waiters:
        return
    loop = state.event_loop
    if loop is None or loop.is_closed():
        return
    for ev in waiters:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass


def try_consume_ref(key: str):
    """尝试取一次配额:池里**最快过期**、还有次数的那条引用计一次(先把快作废的额度用掉)。

    成功返回 ``(ref_type, ref_value, used, appid)``。``used`` 按「只有一条 msg_id」的口径折算:
    ``ref_quota(key) - 池内剩余次数``(下限 0,剩余按各引用自己的上限算)。池里只剩 1 次时为 4(群)/ 3(私信),用完时为 5 / 4,
    调用方据此在倒数第 2 条起挂刷新按钮。
    失败(无引用 / 全部过期 / 次数全部用完)返回 ``None``。
    """
    with _ref_lock:
        pool = _live_pool(key, time.time())
        open_refs = [r for r in pool if r['count'] < ref_quota(key, r['ref_type'])]
        if not open_refs:
            return None
        ref = min(open_refs, key=lambda r: r['expires_at'])
        ref['count'] += 1
        q = ref_quota(key)
        left = sum(max(0, ref_quota(key, r['ref_type']) - r['count']) for r in pool)
        return (ref['ref_type'], ref['ref_value'], max(0, q - left), ref.get('appid', ''))


def has_valid_ref(key: str) -> bool:
    """是否存在**未过期**的引用(不管配额是否已用完)。

    用来区分 ``try_consume_ref`` 返回 ``None`` 的两种原因:
      · ``True``  —— 池里有 TTL 内的引用,只是次数全部用完(配额满),值得等用户刷新
      · ``False`` —— 无引用 / 全部过期(QQ 只认 TTL 内的 msg_id / event_id)。等刷新没有可续命的对象,
                    没有主动推送资格的目标发主动消息又必被拒 → 调用方应直接丢弃

    顺带清掉已过期的 ref(与 ``try_consume_ref`` 的过期处理一致)。
    """
    with _ref_lock:
        return bool(_live_pool(key, time.time()))


def drop_ref(key: str, ref_value: str) -> None:
    """QQ 已不认这条引用(过期 / 越权 / 次数被其他入口用掉)→ 移出池子,下次发送换下一条。"""
    with _ref_lock:
        pool = _live_pool(key, time.time())
        pool[:] = [r for r in pool if r['ref_value'] != ref_value]
        if not pool:
            _active_ref.pop(key, None)


def keep_only_bot(appid: str) -> None:
    """换绑后只留 bot ``appid`` 收到的引用:旧 bot 的引用新 bot 用不了,拿去回复会被拒、丢消息。借用冷却记的是旧 bot 的好友关系,有引用被丢时一并清空。"""
    with _ref_lock:
        stale = False
        for key, refs in list(_active_ref.items()):
            pool = [r for r in refs if (r.get('appid') or appid) == appid]
            stale = stale or len(pool) < len(refs)
            if pool:
                _active_ref[key] = pool
            else:
                del _active_ref[key]
        if stale:
            _borrow_block.clear()


def borrow_group_ref(uid: str):
    """私信 ``uid`` 没有可用引用时,借他本人 60 分钟内在群里发的消息的 msg_id:挑最快过期、还有次数的那条计一次(与群内回复共用)。

    返回 ``(群 key, msg_id, appid)``;没有可借的、或借用正在冷却时返回 None。
    """
    if not uid:
        return None
    with _ref_lock:
        now = time.time()
        if max(_borrow_block.get(uid, 0.0), _borrow_block.get('*', 0.0)) > now:
            return None
        best = None
        for key in [k for k in _active_ref if not is_dm_key(k)]:
            q = ref_quota(key)
            for ref in _live_pool(key, now):
                if ref['ref_type'] == 'msg_id' and ref.get('uid') == uid and ref['count'] < q and (best is None or ref['expires_at'] < best[1]['expires_at']):
                    best = (key, ref)
        if best is None:
            return None
        key, ref = best
        ref['count'] += 1
        return key, ref['ref_value'], ref.get('appid', '')


def release_ref(key: str, ref_value: str) -> None:
    """借出去的引用被 QQ 拒收、这次回复没算 → 退回一次。"""
    with _ref_lock:
        for ref in _live_pool(key, time.time()):
            if ref['ref_value'] == ref_value:
                ref['count'] = max(0, ref['count'] - 1)
                return


def block_borrow(uid: str = '') -> None:
    """借用被拒后暂停 ``DM_BORROW_COOLDOWN`` 秒:给 ``uid`` 只停这个人(非好友),不给则全局暂停(本 bot 还不能借)。"""
    with _ref_lock:
        now = time.time()
        for k in [k for k, until in _borrow_block.items() if until <= now]:
            del _borrow_block[k]
        _borrow_block[uid or '*'] = now + DM_BORROW_COOLDOWN


def mark_used(key: str, ref_value: str) -> None:
    """记一次**绕过本模块**的被动回复(``event.reply``)—— QQ 按引用计总数,不区分发送入口。"""
    with _ref_lock:
        for ref in _live_pool(key, time.time()):
            if ref['ref_value'] == ref_value:
                ref['count'] = min(ref['count'] + 1, ref_quota(key, ref['ref_type']))
                return


async def wait_and_consume(key: str, timeout: float = REFRESH_WAIT_TIMEOUT):
    """配额满时调用：阻塞等待 ≤ timeout 秒新引用到达，再取一次配额。

    采用「双重检查 + 私有 Event」模式避免信号丢失：
      1. 注册私有 Event 到 _ref_waiters 列表（每个等待者独立 Event）
      2. 注册后再 try_consume_ref 一次（覆盖"注册前一刻刚刚刷新"的窗口）
      3. 没拿到再真正 await Event；refresh_ref 会同时 set 所有等待者
    """
    ev = asyncio.Event()
    _ref_waiters.setdefault(key, []).append(ev)

    try:
        consumed = try_consume_ref(key)
        if consumed is not None:
            return consumed

        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return try_consume_ref(key)
    finally:
        lst = _ref_waiters.get(key)
        if lst is not None:
            try:
                lst.remove(ev)
            except ValueError:
                pass
            if not lst:
                _ref_waiters.pop(key, None)


def build_refresh_button(is_last: bool = False) -> list:
    """返回单按钮一行的'刷新'回调按钮（type=1，纯 callback，不回填、不发消息）

    Args:
        is_last: 是否是配额内最后一条（count == ref_quota(key)）。True 时按钮文字改为「最终刷新」配 ⚠️ 高亮，提示玩家"再不点就没机会发了"
    """
    text = '⚠️ 最终刷新' if is_last else '🔄 刷新会话'
    style = 1 if is_last else 0   # 最终按钮用主色提高视觉权重
    return [{
        'text': text,
        'data': RELAY_BUTTON_DATA,
        'type': 1,
        'style': style,
    }]
