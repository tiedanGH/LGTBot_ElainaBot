#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""胜点商店与背包 —— 商店里用胜点买头衔包,买到的与胜利获得的都先放进背包,在背包里使用;胜点在 points,开头衔包在 titles。

数据在 ``data/shop/``:
  · ``products.json`` 商店商品 ``[{kind, value, name, price}]``,行序即商店里的序号
  · ``backpacks.json`` 玩家背包 ``{openid: [{kind, value, name, count}]}``,背包空了不留

``kind``:``category`` 分类头衔包(``value`` 是分类)、``color`` 颜色头衔包(``value`` 是颜色),是哪一种头衔包、能不能使用都按头衔库与限定库实时判断(见 ``titles.pack_state``)。
背包里另有面板发的 ``custom`` 自定义物品与 ``medal`` 自定义奖章,和认不出的物品一样不能使用。面板往背包里放头衔包不用先上架,有可获得的头衔就行。商品下架、改名、改价都不影响已经放进背包的物品;颜色 / 分类改名时商品与背包里的头衔包一起换名。
"""

from __future__ import annotations

import os
import threading

from .. import boot
from ..helpers import valid_openid
from . import points, titles
from .titles import _JsonFile

PACK_KINDS = {'category': '分类头衔包', 'color': '颜色头衔包'}
# 面板发的自定义物品,图案不同,都不能使用
CUSTOM_KINDS = ('custom', 'medal')
NAME_MAX = 12
PRICE_MAX = 1000000
PRODUCTS_MAX = 100
ITEMS_MAX = 100
COUNT_MAX = 99

_DIR = os.path.join(boot.DATA_DIR, 'shop')
_products = _JsonFile(os.path.join(_DIR, 'products.json'), list)
_backpacks = _JsonFile(os.path.join(_DIR, 'backpacks.json'), dict)
# 两个文件共用一把锁;锁内会再拿 points / titles 的锁,那两边从不回头调本模块
_lock = threading.Lock()


def data_dir() -> str:
    return _DIR


def describe(item: dict, state=None) -> dict:
    """物品或商品附上此刻的 ``flavor``(头衔包类型,见 ``titles.PACK_FLAVORS``;自定义与认不出的为空)与 ``usable``(有可获得的头衔才能使用),图片与面板据此画图标、标能否使用。物品很多时 ``state`` 传带缓存的 ``titles.pack_state``。"""
    if item.get('kind') not in PACK_KINDS:
        return dict(item, flavor='', usable=False)
    flavor, ok = (state or titles.pack_state)(item['kind'], item.get('value', ''))
    return dict(item, flavor=flavor, usable=ok)


def _int(v, lo: int, hi: int) -> int | None:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        return None
    return v


def _find(items: list, ref: str):
    """按序号(从 1 起)或名称找一项,序号越界再按名称找。"""
    ref = ref.strip()
    if ref.isdecimal() and 1 <= int(ref) <= len(items):
        return items[int(ref) - 1]
    return next((x for x in items if x['name'] == ref), None)


def _same(a: dict, b: dict) -> bool:
    return (a['kind'], a['value'], a['name']) == (b['kind'], b['value'], b['name'])


# ──────── 商店商品 ────────────────────────────────────────────────────────

def _products_unlocked() -> list[dict]:
    """读到的商品规整成合法形状,丢掉坏项与重名的。"""
    out, names = [], set()
    for p in _products.load():
        if (isinstance(p, dict) and p.get('kind') in PACK_KINDS and isinstance(p.get('value'), str) and not titles._check_text(p.get('name'), '名称', NAME_MAX)
                and _int(p.get('price'), 1, PRICE_MAX) is not None and p['name'].strip() not in names):
            names.add(p['name'].strip())
            out.append({'kind': p['kind'], 'value': p['value'], 'name': p['name'].strip(), 'price': p['price']})
    return out


def products() -> list[dict]:
    """商店商品(副本),行序即序号。"""
    with _lock:
        return _products_unlocked()


def set_products(rows) -> str | None:
    """面板保存:整份覆盖商店商品,行序即序号;名称留空用默认名;分类下一个头衔都没有、或颜色只有限定头衔时不能上架(见 ``titles.pack_ok``)。不合法时返回原因(不写盘)。"""
    if not isinstance(rows, list):
        return '商品格式错误'
    if len(rows) > PRODUCTS_MAX:
        return f'商品最多 {PRODUCTS_MAX} 个'
    out, names = [], set()
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or r.get('kind') not in PACK_KINDS or not isinstance(r.get('value'), str):
            return f'第 {i} 个商品格式错误'
        kind, value = r['kind'], r['value']
        if not titles.pack_ok(kind, value):
            return f'第 {i} 个商品：' + ('这个颜色只有限定头衔或还没有头衔' if kind == 'color' else '这个分类下还没有头衔')
        name = r.get('name') or ''
        if isinstance(name, str) and not name.strip():
            name = titles.pack_name(kind, value)
        err = titles._check_text(name, '商品名称', NAME_MAX)
        if err:
            return f'第 {i} 个商品：{err}'
        name = name.strip()
        if name in names:
            return f'商品「{name}」重复'
        if _int(r.get('price'), 1, PRICE_MAX) is None:
            return f'第 {i} 个商品的价格应为 1–{PRICE_MAX} 的整数'
        names.add(name)
        out.append({'kind': kind, 'value': value, 'name': name, 'price': r['price']})
    with _lock:
        _products.save(out)
    return None


# ──────── 背包 ────────────────────────────────────────────────────────────

def _clean_items(raw) -> list[dict]:
    """背包物品规整:名称合法、数量至少 1,超过上限的按上限算;同一种物品只留第一个;认不出的 kind 原样留着(显示为不能使用)。"""
    out = []
    for it in raw if isinstance(raw, list) else []:
        count = it.get('count', 1) if isinstance(it, dict) else None
        if (isinstance(it, dict) and isinstance(it.get('kind'), str) and not titles._check_text(it.get('name'), '名称', NAME_MAX)
                and isinstance(count, int) and not isinstance(count, bool) and count >= 1):
            item = {'kind': it['kind'], 'value': it['value'] if isinstance(it.get('value'), str) else '', 'name': it['name'].strip(), 'count': min(count, COUNT_MAX)}
            if not any(_same(x, item) for x in out):
                out.append(item)
    return out


def _bag_unlocked(openid: str) -> list[dict]:
    return _clean_items(_backpacks.load().get(openid))


def _save_bag_unlocked(openid: str, items: list) -> None:
    data = dict(_backpacks.load())
    if items:
        data[openid] = items
    else:
        data.pop(openid, None)
    _backpacks.save(data)


def _put(bag: list, item: dict, n: int = 1) -> tuple[dict | None, str]:
    """往 ``bag`` 里放 ``n`` 个物品,同一种的叠加;返回 ``(放进去的那一项, '')``,放不下时返回 ``(None, 'full' 种类已满 | 'stack' 这种超过上限)``。"""
    same = next((x for x in bag if _same(x, item)), None)
    if same is None and len(bag) >= ITEMS_MAX:
        return None, 'full'
    if (same['count'] if same else 0) + n > COUNT_MAX:
        return None, 'stack'
    if same is None:
        bag.append(same := dict(item, count=n))
    else:
        same['count'] += n
    return same, ''


def backpack(openid: str) -> list[dict]:
    """玩家的背包(副本),行序即序号。"""
    with _lock:
        return _bag_unlocked(openid)


def all_backpacks() -> dict:
    """全部玩家的背包 ``{openid: 物品}``(副本),空背包不列。"""
    with _lock:
        out = {uid: _clean_items(raw) for uid, raw in _backpacks.load().items()}
    return {uid: items for uid, items in out.items() if items}


def _parse_items(items) -> tuple[list, str | None]:
    """面板提交的物品规整成 ``{kind, value, name, count}``,可以是头衔包、不能使用的自定义物品与奖章、认不出的物品;不合法时返回原因。"""
    if not isinstance(items, list):
        return [], '背包格式错误'
    if len(items) > ITEMS_MAX:
        return [], f'背包最多放 {ITEMS_MAX} 种物品'
    out = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict) or not isinstance(it.get('kind'), str) or not it['kind'] or not isinstance(it.get('value', ''), str):
            return [], f'第 {i} 个物品格式错误'
        if it['kind'] in PACK_KINDS and not it.get('value'):
            return [], f'第 {i} 个物品格式错误'
        err = titles._check_text(it.get('name'), '物品名称', NAME_MAX)
        if err:
            return [], f'第 {i} 个物品：{err}'
        if _int(it.get('count'), 1, COUNT_MAX) is None:
            return [], f'第 {i} 个物品的数量应为 1–{COUNT_MAX} 的整数'
        item = {'kind': it['kind'], 'value': '' if it['kind'] in CUSTOM_KINDS else it.get('value', ''), 'name': it['name'].strip(), 'count': it['count']}
        if any(_same(x, item) for x in out):
            return [], f'物品「{item["name"]}」重复'
        out.append(item)
    return out, None


def _bad_pack(items: list, held: list) -> str | None:
    """新放入的头衔包要有可获得的头衔,``held`` 里已有的同一种照常放行;分类 / 颜色已不存在的另外提示,免得旧页面把改掉的名字写回来。返回原因。"""
    known = {('category', c['name']) for c in titles.categories()} | {('color', c['name']) for c in titles.colors()}
    kept = {(x['kind'], x['value']) for x in held}
    for i, it in enumerate(items, 1):
        pack = (it['kind'], it['value'])
        if it['kind'] not in PACK_KINDS or pack in kept:
            continue
        if pack not in known:
            return f'第 {i} 个物品的{titles.PACK_KINDS[it["kind"]]}已改名或删除，请刷新后再编辑'
        if not titles.pack_state(*pack)[1]:
            return f'第 {i} 个物品没有可获得的头衔，不能放入背包'
    return None


def set_backpack(openid, items) -> str | None:
    """面板保存一位玩家的背包:整份覆盖,行序即序号;已有的认不出的物品原样保留。不合法时返回原因(不写盘)。"""
    if not valid_openid(openid):
        return 'OpenID 应为 32 位字母或数字'
    out, err = _parse_items(items)
    if err:
        return err
    with _lock:
        err = _bad_pack(out, _bag_unlocked(openid))
        if err:
            return err
        _save_bag_unlocked(openid, out)
    return None


def give(openids, items) -> tuple[dict | None, str | None]:
    """面板批量添加:把同样的物品放进多位玩家的背包,同一种的叠加,原本没有胜点与背包的玩家也可以。

    返回 ``({openids, items}, None)``,玩家已去重、物品已规整;不合法或有一位放不下时返回 ``(None, 原因)``,谁的背包都不写。
    """
    if not isinstance(openids, list) or not openids:
        return None, '请至少选择一位玩家'
    if not all(valid_openid(u) for u in openids):
        return None, 'OpenID 应为 32 位字母或数字'
    openids = list(dict.fromkeys(openids))
    if len(openids) > points.BATCH_MAX:
        return None, f'一次最多选择 {points.BATCH_MAX} 位玩家'
    out, err = _parse_items(items)
    if err or not out:
        return None, err or '请至少加入一个物品'
    with _lock:
        err = _bad_pack(out, [])
        if err:
            return None, err
        data = dict(_backpacks.load())
        for uid in openids:
            bag = _clean_items(data.get(uid))
            for it in out:
                err = _put(bag, it, it['count'])[1]
                if err:
                    why = f'背包已有 {ITEMS_MAX} 种物品，放不下「{it["name"]}」' if err == 'full' else f'「{it["name"]}」加上后超过 {COUNT_MAX} 个'
                    return None, f'{titles.player_label(uid)} 的{why}'
            data[uid] = bag
        _backpacks.save(data)
    return {'openids': openids, 'items': out}, None


# ──────── 跟随改名 ────────────────────────────────────────────────────────

def _renamed_bag(items: list, kind: str, moved: dict[str, str]) -> list[dict]:
    out: list[dict] = []
    for it in items:
        new = dict(titles.renamed_pack(it, kind, moved))
        same = next((x for x in out if _same(x, new)), None)
        if same is None:
            out.append(new)
        else:
            same['count'] = min(same['count'] + new['count'], COUNT_MAX)
    return out


def rename_packs(kind: str, moved: dict[str, str]) -> None:
    """颜色 / 分类改名(``moved``:旧名 → 新名)后,商品与全部背包里的头衔包一起换名。

    商品换完会重名时都保留原来的名称;背包里成了同一种的合并数量,超过上限按上限算。
    """
    with _lock:
        old = _products_unlocked()
        new = [titles.renamed_pack(p, kind, moved) for p in old]
        if len({p['name'] for p in new}) < len(new):
            new = [dict(p, name=o['name']) for p, o in zip(new, old)]
        if new != old:
            _products.save(new)
        data, changed = {}, False
        for uid, raw in _backpacks.load().items():
            items = _clean_items(raw)
            bag = _renamed_bag(items, kind, moved)
            data[uid] = raw if bag == items else bag
            changed = changed or bag != items
        if changed:
            _backpacks.save(data)


# ──────── 购买与使用 ──────────────────────────────────────────────────────

def buy(openid: str, ref: str) -> tuple[dict | None, str]:
    """「商店 购买 序号/名称」:扣胜点、把商品放进背包,返回 ``({product, points, count}, '')``,``points`` 是剩下的胜点,``count`` 是背包里这种物品的数量。

    找不到商品 ``'missing'``;胜点不够 ``'poor'``(结果带 ``product`` 与当前 ``points``);背包已放满 ``ITEMS_MAX`` 种物品 ``'full'``;这种物品已到 ``COUNT_MAX`` 个 ``'stack'``。后三种结果带 ``product``,都不扣胜点。
    """
    with _lock:
        p = _find(_products_unlocked(), ref)
        if p is None:
            return None, 'missing'
        bag = _bag_unlocked(openid)
        item, err = _put(bag, {'kind': p['kind'], 'value': p['value'], 'name': p['name']})
        if err:
            return {'product': p}, err
        left = points.spend(openid, p['price'])
        if left is None:
            return {'product': p, 'points': points.balance(openid)}, 'poor'
        try:
            _save_bag_unlocked(openid, bag)
        except Exception:
            points.refund(openid, p['price'])
            raise
        return {'product': p, 'points': left, 'count': item['count']}, ''


def win_pack(openid: str, rng=None) -> dict | None:
    """一局计分胜利给玩家获取一次头衔包,获得的放进背包;返回同 ``titles.draw_pack``,获得时另带 ``full``(背包放不下,没放进去)。"""
    with _lock:
        res = titles.draw_pack(openid, rng)
        if res and res['hit']:
            bag = _bag_unlocked(openid)
            res['full'] = bool(_put(bag, res['item'])[1])
            if not res['full']:
                _save_bag_unlocked(openid, bag)
        return res


def use(openid: str, ref: str, rng=None) -> tuple[dict | None, str]:
    """「背包 使用 序号/名称」:打开头衔包发一个头衔并扣掉一个,返回 ``({item, result, left}, '')``,``result`` 同 ``titles.open_pack``,``left`` 是剩下几个。

    找不到 ``'missing'``;自定义与认不出的物品 ``'unusable'``;头衔包此刻没有可获得的头衔 ``'empty'``。这几种不扣物品,除 ``'missing'`` 外结果带 ``item``。
    """
    with _lock:
        bag = _bag_unlocked(openid)
        it = _find(bag, ref)
        if it is None:
            return None, 'missing'
        if it['kind'] not in PACK_KINDS:
            return {'item': it}, 'unusable'
        res = titles.open_pack(openid, it['kind'], it['value'], rng)
        if res is None:
            return {'item': it}, 'empty'
        it['count'] -= 1
        left = it['count']
        _save_bag_unlocked(openid, [x for x in bag if x['count']])
        return {'item': it, 'result': res, 'left': left}, ''
