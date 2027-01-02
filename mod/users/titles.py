#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""头衔系统 —— 颜色与分类 + 头衔库与限定库 + 每人持有的头衔与装备的头衔(可装备多个)。

数据在 ``data/titles/`` 下:
  · ``colors.json``:``[{"name": 颜色名, "hex": "#RRGGBB"}, ...]``
  · ``categories.json``:``[{"name": 分类名}, ...]``;顺序即排序,文件不存在时用默认预设
  · ``library.json``:``[{"name": 头衔名, "color": 颜色名, "category": 分类名}, ...]``,头衔库
  · ``limited.json``:形状同头衔库,限定库
  · ``titles.json``:``{"<openid>": {"titles": [{"name", "color", "category", "count"?}, ...], "equipped": [头衔名, ...]}}``,``count`` 是重复的数量,为 1 时不写;``equipped`` 按装备先后,旧版本单个头衔名或 null 也识别,引擎重新启动时转成列表
  · ``sets.json``:``[{"name": 名称, "kind": "set" | "series", "titles": [头衔名, ...]}, ...]``,套装 / 系列,成员同色同分类,并且同在头衔库或同在限定库
  · ``draw.json``:获取配置,头衔获取(开关、每日次数、是否可重复、获取概率、活动头衔概率、各颜色概率)、``pack`` 头衔包获取(开关、每日次数、获取概率、哪一种头衔包)与共用的开放群聊及其注释;``draw_counts.json`` 记当天每人已获取头衔与头衔包的次数

名字都唯一并直接按名引用(头衔库、限定库与套装 / 系列之间也不重复):颜色 / 分类改名连同两个库、玩家头衔与获取配置一起换名,还有头衔在用的不能删除;「长期」分类始终都在,数据里没有时补在最前,不能改名和删除;两个库里改名、改颜色分类同步到持有者。
玩家头衔与头衔库同名即库内头衔,与限定库同名即限定头衔,颜色分类都跟随所在的库;限定头衔不会通过胜利直接获得,只在持有者的头衔列表里出现。
排序一律先分类、再颜色,同一个套装 / 系列的成员排在一起;序号按展示顺序(限定在前、库内在后)计。展示时用 KaTeX 行内上色。
套装按整套持有:持有全部成员就算持有这套,套数取成员里最小的数量;系列的成员各自持有。
获取:开放群聊里计分对局的第一名按人数获取,2~3 人 1 次、4~6 人 2 次、7 人及以上 3 次,多人局并列第一各 1 次,全员同分的平局不获取;每人每天前几次计分胜利才获取,一局只算一次。
每次按获取概率决定能否获得头衔,获得时先在活动头衔 / 长期头衔中选、再按颜色概率选稀有度;套装 / 系列整体算一个头衔。
可重复模式下已获得的也会再次获得并加数量,不重复模式只给还没获得的。
头衔包获取:同样的群与第一名每局另获取一次配置的头衔包,开关、概率与每日次数都和头衔获取分开,互不影响。
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time

from core.base.logger import get_logger, PLUGIN
from .. import boot, identity
from ..helpers import sanitize_md_name, split_note, valid_openid
from . import userinfo

log = get_logger(PLUGIN, 'LGTBot')

DEFAULT_COLORS = (
    {'name': '黄', 'hex': '#F1C40F'},
    {'name': '橙', 'hex': '#FF8C00'},
    {'name': '红', 'hex': '#E74C3C'},
    {'name': '粉', 'hex': '#E84393'},
    {'name': '紫', 'hex': '#8E44AD'},
    {'name': '蓝', 'hex': '#2980B9'},
    {'name': '青', 'hex': '#17A2B8'},
    {'name': '绿', 'hex': '#27AE60'},
)
DEFAULT_CATEGORIES = ({'name': '长期'},)
NAME_MAX_LEN = 12
COUNT_MAX = 999
PRESET_NAME_MAX_LEN = 8
_HEX_RE = re.compile(r'^#?([0-9A-Fa-f]{6})$')
# 颜色 / 分类文件损坏、被手改掉时头衔照常保留,按灰色、「未分类」兜底显示,可在面板重新选
UNKNOWN_COLOR = {'name': '未知', 'hex': '#808080'}
UNKNOWN_CATEGORY = '未分类'


class _JsonFile:
    """带缓存的 JSON 文件:按 (mtime, size) 失效,恢复备份 / 手改文件后下次读取即生效;解析失败的文件改名留证,从空续记,免得下次保存把它覆盖掉。"""

    def __init__(self, path: str, kind: type):
        self.path = path
        self._kind = kind
        self._cache: tuple | None = None    # (mtime_ns, size, data)

    def load(self):
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self._cache = None
            return self._kind()
        if self._cache and self._cache[:2] == (st.st_mtime_ns, st.st_size):
            return self._cache[2]
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, self._kind):
                raise ValueError('根节点类型错误')
        except (OSError, ValueError) as e:
            bad = f'{self.path}.corrupt_{int(time.time())}'
            log.warning(f'{os.path.basename(self.path)} 读取失败,已改名为 {os.path.basename(bad)}: {e}')
            try:
                os.replace(self.path, bad)
            except OSError:
                pass
            self._cache = None
            return self._kind()
        self._cache = (st.st_mtime_ns, st.st_size, data)
        return data

    def save(self, data) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        st = os.stat(self.path)
        self._cache = (st.st_mtime_ns, st.st_size, data)


_DIR = os.path.join(boot.DATA_DIR, 'titles')
_players = _JsonFile(os.path.join(_DIR, 'titles.json'), dict)
_colors = _JsonFile(os.path.join(_DIR, 'colors.json'), list)
_categories = _JsonFile(os.path.join(_DIR, 'categories.json'), list)
_library = _JsonFile(os.path.join(_DIR, 'library.json'), list)
_limited = _JsonFile(os.path.join(_DIR, 'limited.json'), list)
_sets =_JsonFile(os.path.join(_DIR, 'sets.json'), list)
_draw = _JsonFile(os.path.join(_DIR, 'draw.json'), dict)
_draw_counts = _JsonFile(os.path.join(_DIR, 'draw_counts.json'), dict)
# 全部文件共用一把锁;锁内只调 *_unlocked,threading.Lock 不可重入
_lock = threading.Lock()

SET_KINDS = {'set': '套装', 'series': '系列'}
# 这个分类的头衔组成长期池,其余分类都是活动池;按名字认,所以不能改名和删除
LONG_CATEGORY = '长期'
DRAW_DEFAULTS = {
    'enabled': True,
    'daily_limit': 3,
    'repeat': True,
    'chance': 2.5,
    'event_chance': 60.0,
    'colors': [{'color': '蓝', 'percent': 60.0}, {'color': '紫', 'percent': 30.0}, {'color': '粉', 'percent': 7.0}, {'color': '红', 'percent': 3.0}],
    'groups': [],
}
# 头衔包获取,存在获取配置的 pack 里;name 留空时用默认名
PACK_DRAW_DEFAULTS = {'enabled': False, 'daily_limit': 3, 'chance': 4.0, 'kind': 'category', 'value': '', 'name': ''}
DRAW_LIMIT_MAX = 100

# 两套预设:字段名 = 头衔里引用它的键;file 存模块属性名,测试替换文件后照样生效
_KINDS = {
    'color': {'label': '颜色', 'file': '_colors', 'defaults': DEFAULT_COLORS, 'hex': True},
    'category': {'label': '分类', 'file': '_categories', 'defaults': DEFAULT_CATEGORIES, 'hex': False},
}


def data_dir() -> str:
    """数据目录(面板展示用)。"""
    return os.path.dirname(_players.path)


def _check_text(text, label: str, max_len: int) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return f'{label}不能为空'
    text = text.strip()
    if len(text) > max_len:
        return f'{label}最多 {max_len} 个字'
    if any(c in '\r\n\t' for c in text):
        return f'{label}不能包含换行或制表符'
    return None


def validate_name(name) -> str | None:
    """头衔名不合法时返回原因,合法返回 None。"""
    return _check_text(name, '头衔名', NAME_MAX_LEN)


def normalize_hex(value) -> str | None:
    """「#RRGGBB」或「RRGGBB」统一成大写的「#RRGGBB」;不合法返回 None。"""
    m = _HEX_RE.match(value.strip()) if isinstance(value, str) else None
    return f'#{m.group(1).upper()}' if m else None


def _count(t: dict) -> int:
    """头衔的数量,没写就是 1。"""
    return t.get('count', 1)


def _counted(item: dict, n: int) -> dict:
    """带上数量的头衔;数量为 1 时不写,和没有数量的旧数据同形。"""
    out = {k: v for k, v in item.items() if k != 'count'}
    return dict(out, count=n) if n > 1 else out


def _valid_count(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= COUNT_MAX


def _clean_titles(items) -> list[dict]:
    """头衔列表规整成合法形状:丢掉名字不合法、重名的项,数量不合法的当 1;颜色或分类已不存在的照常保留,读一次不会把它弄丢。"""
    out, seen = [], set()
    for t in items or []:
        if not isinstance(t, dict):
            continue
        name, color, category = t.get('name'), t.get('color'), t.get('category')
        if validate_name(name) or name.strip() in seen or not all(isinstance(v, str) and v for v in (color, category)):
            continue
        seen.add(name.strip())
        out.append(_counted({'name': name.strip(), 'color': color, 'category': category}, t['count'] if _valid_count(t.get('count')) else 1))
    return out


def _sorter(colors: list[dict], categories: list[dict]):
    """排序键:先分类、再颜色,都按预设的顺序,已不存在的排最后;配合稳定排序,同分类同颜色保持原顺序。"""
    ci = {c['name']: i for i, c in enumerate(colors)}
    ki = {c['name']: i for i, c in enumerate(categories)}
    return lambda t: (ki.get(t['category'], len(ki)), ci.get(t['color'], len(ci)))


# ──────── 颜色与分类 ──────────────────────────────────────────────────────

def _presets_unlocked(kind: str) -> list[dict]:
    """读到的预设规整成合法形状(丢掉坏项与重名);一个可用的都没有时退回默认,分类里没有「长期」时补在最前。"""
    cfg = _KINDS[kind]
    out, names = [], set()
    for p in globals()[cfg['file']].load():
        if not isinstance(p, dict):
            continue
        name = p.get('name')
        if _check_text(name, cfg['label'] + '名', PRESET_NAME_MAX_LEN) or name.strip() in names:
            continue
        item = {'name': name.strip()}
        if cfg['hex']:
            item['hex'] = normalize_hex(p.get('hex'))
            if not item['hex']:
                continue
        names.add(item['name'])
        out.append(item)
    out = out or [dict(p) for p in cfg['defaults']]
    if kind == 'category' and all(p['name'] != LONG_CATEGORY for p in out):
        out.insert(0, {'name': LONG_CATEGORY})
    return out


def colors() -> list[dict]:
    """全部颜色(副本),顺序即排序。"""
    with _lock:
        return _presets_unlocked('color')


def categories() -> list[dict]:
    """全部分类(副本),顺序即排序。"""
    with _lock:
        return _presets_unlocked('category')


def color_of(title: dict) -> dict:
    """头衔的颜色 ``{name, hex}``;颜色已不存在时返回灰色的「未知」兜底。"""
    name = title.get('color')
    return next((c for c in colors() if c['name'] == name), UNKNOWN_COLOR)


def _usage_unlocked(field: str) -> dict[str, int]:
    """各颜色 / 分类被多少个头衔引用:头衔库与限定库每项算一个,玩家头衔只算两个库里都没有的(其余跟随所在的库)。"""
    lib = _library_unlocked()
    catalog = lib + _limited_unlocked({t['name'] for t in lib})
    names = {t['name'] for t in catalog}
    usage: dict[str, int] = {}
    for t in catalog:
        usage[t[field]] = usage.get(t[field], 0) + 1
    for raw in _players.load().values():
        for t in (_clean_record(raw) or {}).get('titles', []):
            if t['name'] not in names:
                usage[t[field]] = usage.get(t[field], 0) + 1
    return usage


def _rename_unlocked(field: str, moved: dict[str, str]) -> None:
    """颜色 / 分类改名后把头衔库、限定库与玩家头衔里的旧名换成新名;一次映射,两个互换名字也不会串。"""
    def remap(items):
        return [dict(t, **{field: moved[t[field]]}) if isinstance(t, dict) and isinstance(t.get(field), str) and t[field] in moved else t
                for t in items]

    data, changed = {}, False
    for uid, raw in _players.load().items():
        if isinstance(raw, dict) and isinstance(raw.get('titles'), list):
            ts = remap(raw['titles'])
            if ts != raw['titles']:
                raw, changed = dict(raw, titles=ts), True
        data[uid] = raw
    if changed:
        _players.save(data)
    for f in (_library, _limited):
        items = f.load()
        if remap(items) != items:
            f.save(remap(items))


def _rename_draw_unlocked(kind: str, moved: dict[str, str]) -> None:
    """颜色 / 分类改名后换掉获取配置里的旧名:颜色概率与头衔包。"""
    raw = _draw.load()
    new = dict(raw)
    if kind == 'color' and isinstance(raw.get('colors'), list):
        new['colors'] = [dict(c, color=moved[c['color']]) if isinstance(c, dict) and c.get('color') in moved else c for c in raw['colors']]
    if isinstance(raw.get('pack'), dict):
        new['pack'] = renamed_pack(raw['pack'], kind, moved)
    if new != raw:
        _draw.save(new)


def _set_presets(kind: str, rows) -> str | None:
    cfg = _KINDS[kind]
    label = cfg['label']
    if not isinstance(rows, list) or not rows:
        return f'至少保留一个{label}'
    with _lock:
        current = {p['name'] for p in _presets_unlocked(kind)}
        out, names, renames = [], set(), {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('orig') or '', str):
                return f'{label}格式错误'
            err = _check_text(row.get('name'), label + '名', PRESET_NAME_MAX_LEN)
            if err:
                return err
            item = {'name': row['name'].strip()}
            if cfg['hex']:
                item['hex'] = normalize_hex(row.get('hex'))
                if not item['hex']:
                    return f'颜色「{item["name"]}」需为 #RRGGBB 格式的 HEX'
            if item['name'] in names:
                return f'{label}「{item["name"]}」重复'
            orig = row.get('orig') or ''
            if orig and (orig not in current or orig in renames):
                return f'{label}「{item["name"]}」已被删除或重复，请刷新后再编辑'
            if orig:
                renames[orig] = item['name']
            names.add(item['name'])
            out.append(item)
        if kind == 'category' and (LONG_CATEGORY not in names or any((o == LONG_CATEGORY) != (n == LONG_CATEGORY) for o, n in renames.items())):
            return f'分类「{LONG_CATEGORY}」不能改名或删除'
        # 被删掉的名字若又被新行用上,头衔就挂到新的那项上,不算失去颜色 / 分类
        for name, n in _usage_unlocked(kind).items():
            if name in current and renames.get(name, name) not in names:
                return f'{label}「{name}」还有 {n} 个头衔在用，先给这些头衔换一个再删除'
        if kind == 'color':
            # 只认保存过的获取配置;没保存过时默认配置里删掉的颜色读取时直接去掉
            for c in _draw.load().get('colors') or []:
                name = c.get('color') if isinstance(c, dict) else None
                if name in current and renames.get(name, name) not in names:
                    return f'颜色「{name}」在头衔获取配置里有概率，先在获取配置里移除再删除'
        moved = {o: n for o, n in renames.items() if o != n}
        if moved:
            _rename_unlocked(kind, moved)
            _rename_draw_unlocked(kind, moved)
        globals()[cfg['file']].save(out)
    return None


def set_colors(rows) -> str | None:
    """面板保存:整份覆盖颜色表,行序即排序;行带 ``orig``(原名)是编辑,不带是新增;不合法时返回原因(不写盘)。"""
    return _set_presets('color', rows)


def set_categories(rows) -> str | None:
    """面板保存:整份覆盖分类表,规则同 ``set_colors``;「长期」不能改名和删除,可以调整先后。"""
    return _set_presets('category', rows)


# ──────── 头衔库 ──────────────────────────────────────────────────────────

def _library_unlocked() -> list[dict]:
    return _clean_titles(_library.load())


def _sorted_unlocked(ts: list[dict], sets_: list[dict]) -> list[dict]:
    """先分类再颜色,同分类同颜色保持原来的先后;同一个套装 / 系列的成员挪到一起,放在最靠前的成员的位置。"""
    ts = sorted(ts, key=_sorter(_presets_unlocked('color'), _presets_unlocked('category')))
    group = {t: s['name'] for s in sets_ for t in s['titles']}
    first: dict = {}
    for i, t in enumerate(ts):
        first.setdefault(group.get(t['name'], t['name']), i)
    return sorted(ts, key=lambda t: first[group.get(t['name'], t['name'])])


def library() -> list[dict]:
    """头衔库(副本),先分类再颜色排序,同分类同颜色保持录入顺序,套装 / 系列的成员排在一起。"""
    with _lock:
        return _sorted_unlocked(_library_unlocked(), _sets_unlocked())


def _limited_unlocked(lib_names: set | None = None) -> list[dict]:
    """限定库,与头衔库重名的丢掉;文件还没有时建一份空的。"""
    if not os.path.exists(_limited.path):
        _limited.save([])
        return []
    lib_names = {t['name'] for t in _library_unlocked()} if lib_names is None else lib_names
    return [{'name': t['name'], 'color': t['color'], 'category': t['category']} for t in _clean_titles(_limited.load()) if t['name'] not in lib_names]


def limited() -> list[dict]:
    """限定库(副本),排序同头衔库。"""
    with _lock:
        return _sorted_unlocked(_limited_unlocked(), _sets_unlocked())


def _held_unlocked() -> dict[str, int]:
    """每个头衔有几位玩家持有。"""
    n: dict[str, int] = {}
    for raw in _players.load().values():
        for t in (_clean_record(raw) or {}).get('titles', []):
            n[t['name']] = n.get(t['name'], 0) + 1
    return n


def _sync_players_unlocked(renames: dict[str, str], lib: dict[str, dict]) -> None:
    """头衔库 / 限定库改动同步到玩家:按 renames 换名(装备跟着换),与 ``lib``(两个库合起来)同名的头衔改用库里的颜色分类;换名撞上已有的同名头衔时只留一个。"""
    data, changed = {}, False
    for uid, raw in _players.load().items():
        rec = _clean_record(raw)
        if rec is not None:
            ts, seen = [], set()
            for t in rec['titles']:
                name = renames.get(t['name'], t['name'])
                if name not in seen:
                    seen.add(name)
                    ts.append(_counted(lib[name], _count(t)) if name in lib else dict(t, name=name))
            new = {'titles': ts, 'equipped': list(dict.fromkeys(renames.get(n, n) for n in rec['equipped']))}
            if new != rec:
                raw, changed = new, True
        data[uid] = raw
    if changed:
        _players.save(data)


def _check_style(t: dict, name: str, color_names: set, category_names: set) -> str | None:
    if not isinstance(t.get('color'), str) or t['color'] not in color_names:
        return f'头衔「{name}」的颜色不存在，请重新选择'
    if not isinstance(t.get('category'), str) or t['category'] not in category_names:
        return f'头衔「{name}」的分类不存在，请重新选择'
    return None


def _parse_rows_unlocked(rows, old: dict, other: dict, other_label: str) -> tuple[dict, dict, dict, str | None]:
    """批量编辑提交的行 → ``(留在这个库的, 移到另一个库的, 原名 → 新名, 原因)``;``old`` 是这个库原来的头衔,``other`` 是另一个库的。"""
    color_names = {c['name'] for c in _presets_unlocked('color')}
    category_names = {c['name'] for c in _presets_unlocked('category')}
    stay, move, renames = {}, {}, {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('orig') or '', str) or not isinstance(row.get('move', False), bool):
            return {}, {}, {}, '头衔格式错误'
        err = validate_name(row.get('name'))
        if err:
            return {}, {}, {}, err
        name, orig = row['name'].strip(), row.get('orig') or ''
        err = _check_style(row, name, color_names, category_names)
        if err:
            return {}, {}, {}, err
        if name in stay or name in move:
            return {}, {}, {}, f'头衔「{name}」重复'
        if name in other:
            return {}, {}, {}, f'头衔「{name}」已在{other_label}里'
        if orig and (orig not in old or orig in renames):
            return {}, {}, {}, f'头衔「{name}」已被删除或重复，请刷新后再编辑'
        if orig:
            renames[orig] = name
        (move if row.get('move') else stay)[name] = {'name': name, 'color': row['color'], 'category': row['category']}
    return stay, move, renames, None


def _edited_sets(sets_: list[dict], limited: bool, stay: dict, move: dict, renames: dict) -> tuple[list | None, str | None]:
    """批量编辑(``limited`` 是编辑的哪个库,后三项见 ``_parse_rows_unlocked``)之后的套装 / 系列 → ``(要存的, 原因)``,成员都没改名时要存的为 None。

    成员跟着改名,可以整组一起移到另一个库;只移走一部分、删掉成员、颜色分类改得不一致、头衔与套装 / 系列重名都不放行。
    """
    rows, out = {**stay, **move}, []
    for s in sets_:
        label, members = SET_KINDS[s['kind']], s['titles']
        if s['limited'] == limited:
            gone = next((t for t in members if t not in renames), None)
            if gone:
                return None, f'头衔「{gone}」在{label}「{s["name"]}」里，先把它移出{label}再删除'
            members = [renames[t] for t in members]
            if len({t in move for t in members}) > 1:
                return None, f'{label}「{s["name"]}」的头衔只能一起移动'
            if len({(rows[t]['color'], rows[t]['category']) for t in members}) > 1:
                return None, f'{label}「{s["name"]}」的头衔颜色和分类须一致，先调整{label}再修改'
        if s['name'] in rows:
            return None, f'头衔「{s["name"]}」和{label}重名'
        out.append({'name': s['name'], 'kind': s['kind'], 'titles': members})
    return (out if any(o['titles'] != s['titles'] for o, s in zip(out, sets_)) else None), None


def set_library(rows) -> str | None:
    """面板批量编辑:整份覆盖头衔库,不合法时返回原因(不写盘)。

    行带 ``orig``(原名)是编辑,不带是新增,带 ``move`` 的移入限定库(套装 / 系列须整组一起);不能和限定库的头衔重名。
    改名、改颜色分类同步到持有者,删掉的头衔有人持有时移进限定库;持有者都照常保留。
    """
    if not isinstance(rows, list):
        return '头衔库格式错误'
    with _lock:
        lib_old = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib_old))}
        out, move, renames, err = _parse_rows_unlocked(rows, lib_old, lim, '限定库')
        if err:
            return err
        sets_, err = _edited_sets(_sets_unlocked(lib_old, lim), False, out, move, renames)
        if err:
            return err
        held = _held_unlocked()
        move.update({n: t for n, t in lib_old.items() if n not in renames and held.get(n)})
        _sync_players_unlocked({o: n for o, n in renames.items() if o != n}, {**out, **lim, **move})
        if move:
            _limited.save(list(lim.values()) + list(move.values()))
        _library.save(list(out.values()))
        if sets_ is not None:
            _sets.save(sets_)
    return None


def _replace(items: dict, old: str, item: dict) -> dict:
    """``items`` 里把 ``old`` 原位换成 ``item``(可以改名),保持录入顺序。"""
    return {(item['name'] if k == old else k): (item if k == old else v) for k, v in items.items()}


def save_title(row) -> tuple[dict | None, str | None]:
    """面板新增 / 编辑一个头衔,返回 ``({before, after}, None)``(都是 ``{name, color, category, limited}``,新增时 ``before`` 为 None),不合法时返回 ``(None, 原因)`` 且不写盘。

    ``orig`` 为空是新增,``limited`` 为真放进限定库,编辑时可在两个库之间移动;套装 / 系列的成员不能单独移动,颜色分类也须与其他成员一致。
    改名、改颜色分类同步给持有者与套装 / 系列;名字在头衔库、限定库与套装 / 系列之间都不能重复。
    """
    if not isinstance(row, dict) or not isinstance(row.get('orig') or '', str) or not isinstance(row.get('limited', False), bool):
        return None, '头衔格式错误'
    err = validate_name(row.get('name'))
    if err:
        return None, err
    name, orig, to_limited = row['name'].strip(), row.get('orig') or '', row.get('limited', False)
    with _lock:
        err = _check_style(row, name, {c['name'] for c in _presets_unlocked('color')}, {c['name'] for c in _presets_unlocked('category')})
        if err:
            return None, err
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        sets_ = _sets_unlocked(lib, lim)
        if orig and orig not in lib and orig not in lim:
            return None, '头衔已被删除或改名，请刷新后再编辑'
        if name != orig and (name in lib or name in lim):
            return None, f'头衔「{name}」已存在'
        clash = next((s for s in sets_ if s['name'] == name), None)
        if clash:
            return None, f'头衔「{name}」和{SET_KINDS[clash["kind"]]}重名'
        item = {'name': name, 'color': row['color'], 'category': row['category']}
        owner = next((s for s in sets_ if orig in s['titles']), None) if orig else None
        if owner:
            label = SET_KINDS[owner['kind']]
            if to_limited != owner['limited']:
                return None, f'头衔「{orig}」在{label}「{owner["name"]}」里，只能随{label}一起移动'
            if (item['color'], item['category']) != (owner['color'], owner['category']):
                return None, f'头衔「{orig}」在{label}「{owner["name"]}」里，颜色和分类须与其他成员一致，先调整{label}再修改'
        before = dict(lib.get(orig) or lim[orig], limited=orig in lim) if orig else None
        if orig and (orig in lim) == to_limited:
            # 留在原来的库里:原位替换,保持录入顺序
            lib, lim = (lib, _replace(lim, orig, item)) if to_limited else (_replace(lib, orig, item), lim)
        else:
            lib = {k: v for k, v in lib.items() if k != orig}
            lim = {k: v for k, v in lim.items() if k != orig}
            (lim if to_limited else lib)[name] = item
        if owner and name != orig:
            _sets.save([{'name': s['name'], 'kind': s['kind'], 'titles': [name if t == orig else t for t in s['titles']]} for s in sets_])
        _sync_players_unlocked({orig: name} if orig and orig != name else {}, {**lib, **lim})
        _library.save(list(lib.values()))
        _limited.save(list(lim.values()))
    return {'before': before, 'after': dict(item, limited=to_limited)}, None


def add_titles(rows, limited) -> tuple[list | None, str | None]:
    """面板一次新增多个头衔,全部放进头衔库(``limited`` 为假)或限定库,返回新增的头衔;有一个不合法就都不写,返回 ``(None, 原因)``。

    名字在这批之间、头衔库、限定库与套装 / 系列之间都不能重复;玩家手里已有的同名头衔(两个库里都没有的旧数据)改用新头衔的颜色分类。
    """
    if not isinstance(rows, list) or not rows or not isinstance(limited, bool):
        return None, '头衔格式错误'
    with _lock:
        color_names = {c['name'] for c in _presets_unlocked('color')}
        category_names = {c['name'] for c in _presets_unlocked('category')}
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        sets_ = {s['name']: s for s in _sets_unlocked(lib, lim)}
        out = {}
        for row in rows:
            if not isinstance(row, dict):
                return None, '头衔格式错误'
            err = validate_name(row.get('name'))
            if err:
                return None, err
            name = row['name'].strip()
            err = _check_style(row, name, color_names, category_names)
            if err:
                return None, err
            if name in out:
                return None, f'头衔「{name}」重复'
            if name in lib or name in lim:
                return None, f'头衔「{name}」已存在'
            if name in sets_:
                return None, f'头衔「{name}」和{SET_KINDS[sets_[name]["kind"]]}重名'
            out[name] = {'name': name, 'color': row['color'], 'category': row['category']}
        (lim if limited else lib).update(out)
        _sync_players_unlocked({}, {**lib, **lim})
        (_limited if limited else _library).save(list((lim if limited else lib).values()))
    return list(out.values()), None


def delete_title(name) -> tuple[dict | None, str | None]:
    """面板删除一个头衔:不论在头衔库还是限定库都彻底删除,持有者手里的一起移除,装备着的卸下;套装 / 系列的成员不能删。

    返回 ``({title, held, worn}, None)``(``title`` 带 ``limited``,``held`` / ``worn`` 是持有、装备着的人数),不合法时返回 ``(None, 原因)``。
    """
    if not isinstance(name, str) or not name.strip():
        return None, '头衔格式错误'
    name = name.strip()
    with _lock:
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        file, items = (_library, lib) if name in lib else (_limited, lim)
        if name not in items:
            return None, '头衔已被删除，请刷新后再操作'
        owner = next((s for s in _sets_unlocked(lib, lim) if name in s['titles']), None)
        if owner:
            label = SET_KINDS[owner['kind']]
            return None, f'头衔「{name}」在{label}「{owner["name"]}」里，先把它移出{label}再删除'
        held = _held_unlocked().get(name, 0)
        worn = sum(name in (_clean_record(raw) or {}).get('equipped', []) for raw in _players.load().values())
        if held:
            _drop_from_players_unlocked({name})
        file.save([t for n, t in items.items() if n != name])
    return {'title': dict(items[name], limited=items is lim), 'held': held, 'worn': worn}, None


def _drop_from_players_unlocked(names: set) -> None:
    """把这些头衔从玩家手里移除,装备着的卸下;头衔清空的玩家记录一并删除。"""
    data, changed = {}, False
    for uid, raw in _players.load().items():
        rec = _clean_record(raw)
        if rec and any(t['name'] in names for t in rec['titles']):
            changed = True
            ts = [t for t in rec['titles'] if t['name'] not in names]
            if not ts:
                continue                    # 头衔清空等于删除记录
            raw = {'titles': ts, 'equipped': [n for n in rec['equipped'] if n not in names]}
        data[uid] = raw
    if changed:
        _players.save(data)


def set_limited(rows) -> str | None:
    """面板批量编辑:整份覆盖限定库,不合法时返回原因(不写盘)。

    行带 ``orig``(原名)是编辑,不带是新增,带 ``move`` 的移回头衔库(套装 / 系列须整组一起);不能和头衔库的头衔重名。改名、改颜色分类同步给持有者,有人持有的不能删。
    """
    if not isinstance(rows, list):
        return '限定库格式错误'
    with _lock:
        lib = {t['name']: t for t in _library_unlocked()}
        lim_old = {t['name']: t for t in _limited_unlocked(set(lib))}
        out, move, renames, err = _parse_rows_unlocked(rows, lim_old, lib, '头衔库')
        if err:
            return err
        sets_, err = _edited_sets(_sets_unlocked(lib, lim_old), True, out, move, renames)
        if err:
            return err
        held = _held_unlocked()
        gone = next((n for n in lim_old if n not in renames and held.get(n)), None)
        if gone:
            return f'头衔「{gone}」有 {held[gone]} 位玩家持有，不能在批量编辑里删除'
        _sync_players_unlocked({o: n for o, n in renames.items() if o != n}, {**lib, **out, **move})
        if move:
            _library.save(list(lib.values()) + list(move.values()))
        _limited.save(list(out.values()))
        if sets_ is not None:
            _sets.save(sets_)
    return None


# ──────── 套装与系列 ──────────────────────────────────────────────────────

def _sets_unlocked(lib: dict | None = None, lim: dict | None = None) -> list[dict]:
    """读到的套装 / 系列规整成合法形状,颜色分类取第一个成员的,``limited`` 是成员在不在限定库:丢掉坏项与重名的;成员只留没被前面占用、和第一个成员同在一个库的,不足两个的整项丢掉。"""
    lib = {t['name']: t for t in _library_unlocked()} if lib is None else lib
    lim = {t['name']: t for t in _limited_unlocked(set(lib))} if lim is None else lim
    out, names, used = [], set(), set()
    for s in _sets.load():
        if not isinstance(s, dict) or s.get('kind') not in SET_KINDS or validate_name(s.get('name')) or not isinstance(s.get('titles'), list):
            continue
        name = s['name'].strip()
        members = list(dict.fromkeys(t for t in s['titles'] if isinstance(t, str) and (t in lib or t in lim) and t not in used))
        members = [t for t in members if (t in lim) == (members[0] in lim)]
        if name in names or len(members) < 2:
            continue
        names.add(name)
        used.update(members)
        first = lib.get(members[0]) or lim[members[0]]
        out.append({'name': name, 'kind': s['kind'], 'titles': members, 'color': first['color'], 'category': first['category'], 'limited': members[0] in lim})
    return out


def sets() -> list[dict]:
    """全部套装 / 系列(副本):``{name, kind, titles, color, category, limited}``,颜色分类即成员的,``limited`` 为真是成员都在限定库。"""
    with _lock:
        return _sets_unlocked()


def set_sets(rows) -> str | None:
    """面板保存:整份覆盖套装 / 系列,不合法时返回原因(不写盘)。

    行带 ``orig``(原名)是编辑,不带是新增;``limited`` 决定整组放进头衔库还是限定库,不带时编辑的留在原来的库、新增的放进头衔库,不在那个库里的成员一起移过去,持有者照常保留。
    成员至少两个、都在两个库里且同色同分类,一个头衔只属于一个套装 / 系列,名称不能和两个库的头衔重名。
    """
    if not isinstance(rows, list):
        return '套装格式错误'
    with _lock:
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        every = {**lib, **lim}
        old = {s['name']: s for s in _sets_unlocked(lib, lim)}
        out, names, origs, owner, edits, to_limited = [], set(), set(), {}, [], {}
        for row in rows:
            if not isinstance(row, dict) or row.get('kind') not in SET_KINDS or not isinstance(row.get('orig') or '', str) or not isinstance(row.get('titles'), list) or not isinstance(row.get('limited', False), bool):
                return '套装格式错误'
            label = SET_KINDS[row['kind']]
            err = _check_text(row.get('name'), f'{label}名', NAME_MAX_LEN)
            if err:
                return err
            name = row['name'].strip()
            if name in names:
                return f'{label}「{name}」重名'
            if name in every:
                return f'{label}「{name}」和{"限定库" if name in lim else "头衔库"}里的头衔重名'
            orig = row.get('orig') or ''
            if orig and (orig not in old or orig in origs):
                return f'{label}「{name}」已被删除或重复，请刷新后再编辑'
            members = row['titles']
            if not all(isinstance(t, str) and t in every for t in members) or len(set(members)) != len(members):
                return f'{label}「{name}」的头衔须是头衔库或限定库里不重复的头衔'
            if len(members) < 2:
                return f'{label}「{name}」至少要有两个头衔'
            taken = next((t for t in members if t in owner), None)
            if taken:
                return f'头衔「{taken}」同时在「{owner[taken]}」和「{name}」里，一个头衔只能属于一个套装或系列'
            if len({(every[t]['color'], every[t]['category']) for t in members}) > 1:
                return f'{label}「{name}」的头衔颜色和分类须一致'
            owner.update(dict.fromkeys(members, name))
            to_limited.update(dict.fromkeys(members, row.get('limited', orig in old and old[orig]['limited'])))
            names.add(name)
            if orig:
                origs.add(orig)
                if old[orig]['kind'] == row['kind'] == 'set' and old[orig]['titles'] != members:
                    edits.append((old[orig]['titles'], list(members)))
            out.append({'name': name, 'kind': row['kind'], 'titles': list(members)})
        if edits:
            _sync_set_members_unlocked(edits, every)
        _sets.save(out)
        if any(v != (t in lim) for t, v in to_limited.items()):
            _limited.save([t for n, t in lim.items() if to_limited.get(n, True)] + [lib[n] for n, v in to_limited.items() if v and n in lib])
            _library.save([t for n, t in lib.items() if not to_limited.get(n)] + [lim[n] for n, v in to_limited.items() if not v and n in lim])
    return None


def _sync_set_members_unlocked(edits: list, catalog: dict) -> None:
    """套装成员改了:改之前持有整套的玩家,新加的成员按他的套数发给他,移出的成员从他那里拿走(装备着的就卸下)。"""
    data, changed = {}, False
    for uid, raw in _players.load().items():
        rec = _clean_record(raw)
        if rec is not None:
            ts = rec['titles']
            for old, new in edits:
                have = {t['name']: t for t in ts}
                if all(m in have for m in old):
                    n = min(_count(have[m]) for m in old)
                    ts = [t for t in ts if t['name'] in new or t['name'] not in old] + [_counted(catalog[m], n) for m in new if m not in have]
            held = {t['name'] for t in ts}
            new_rec = {'titles': ts, 'equipped': [n for n in rec['equipped'] if n in held]}
            if new_rec != rec:
                raw, changed = new_rec, True
        data[uid] = raw
    if changed:
        _players.save(data)


# ──────── 玩家头衔 ────────────────────────────────────────────────────────

def _clean_record(raw) -> dict | None:
    """把读到的记录规整成 ``{titles, equipped}``,``equipped`` 是装备着的头衔名(按装备先后,旧格式的单个头衔名也认),不在持有的头衔里的丢掉。"""
    if not isinstance(raw, dict):
        return None
    out = _clean_titles(raw.get('titles'))
    held = {t['name'] for t in out}
    eq = raw.get('equipped')
    return {'titles': out, 'equipped': list(dict.fromkeys(n for n in (eq if isinstance(eq, list) else [eq]) if isinstance(n, str) and n in held))}


def migrate_equipped() -> int:
    """把旧格式(单个头衔名或 null)的 ``equipped`` 转成列表,头衔原样不动,返回转了几条;没有旧格式时不写盘。"""
    with _lock:
        data = _players.load()
        fixed = {uid: dict(raw, equipped=_clean_record(raw)['equipped']) for uid, raw in data.items() if isinstance(raw, dict) and not isinstance(raw.get('equipped'), list)}
        if fixed:
            _players.save({**data, **fixed})
    if fixed:
        log.info(f'头衔装备已转为列表: {len(fixed)} 位玩家')
    return len(fixed)


def _display_order_unlocked(titles: list[dict], lib_sorted: list[dict], sets_: list[dict]) -> list[dict]:
    """展示顺序:限定头衔在前(先分类再颜色,套装 / 系列的成员排在一起),库内头衔按头衔库的顺序。"""
    pos = {t['name']: i for i, t in enumerate(lib_sorted)}
    custom = _sorted_unlocked([t for t in titles if t['name'] not in pos], sets_)
    return custom + sorted((t for t in titles if t['name'] in pos), key=lambda t: pos[t['name']])


def get(openid: str) -> dict | None:
    """玩家的头衔记录 ``{titles, equipped}``(副本);没有记录返回 None。"""
    if not openid:
        return None
    with _lock:
        return _clean_record(_players.load().get(openid))


def all_records() -> dict:
    """全部玩家的头衔记录 ``{openid: {titles, equipped}}``(副本),给面板用。"""
    with _lock:
        data = _players.load()
    return {uid: rec for uid, rec in ((u, _clean_record(r)) for u, r in data.items()) if rec}


def equipped(openid: str) -> list[dict]:
    """玩家装备着的头衔 ``[{name, color, category}]``,按装备先后;没装备返回空列表。"""
    rec = get(openid)
    if not rec:
        return []
    by_name = {t['name']: t for t in rec['titles']}
    return [by_name[n] for n in rec['equipped']]


def pick_equipped(openid: str, rng=None) -> dict | None:
    """新建 / 加入游戏时播报的头衔:装备着多个时随机挑一个;没装备返回 None。"""
    ts = equipped(openid)
    return (rng or _rng).choice(ts) if ts else None


def board(openid: str) -> dict:
    """头衔图片用的数据:``library`` 头衔库(已排序),``custom`` 玩家的限定头衔与 ``mine`` 持有的头衔(都按展示顺序),``equipped`` 装备着的头衔名,``colors`` 颜色名 → HEX,``categories`` 分类名(按顺序),``sets`` 套装 / 系列。"""
    with _lock:
        color_list, category_list, sets_ = _presets_unlocked('color'), _presets_unlocked('category'), _sets_unlocked()
        lib = _sorted_unlocked(_library_unlocked(), sets_)
        rec = _clean_record(_players.load().get(openid)) or {'titles': [], 'equipped': []}
        mine = _display_order_unlocked(rec['titles'], lib, sets_)
    names = {t['name'] for t in lib}
    return {'library': lib, 'custom': [t for t in mine if t['name'] not in names], 'mine': mine, 'equipped': rec['equipped'],
            'colors': {c['name']: c['hex'] for c in color_list}, 'categories': [c['name'] for c in category_list], 'sets': sets_}


def _mine_unlocked(rec: dict) -> list[dict]:
    """持有的头衔按展示顺序排,序号按这个顺序数。"""
    sets_ = _sets_unlocked()
    return _display_order_unlocked(rec['titles'], _sorted_unlocked(_library_unlocked(), sets_), sets_)


def _find(titles: list[dict], ref: str) -> dict | None:
    """按序号(从 1 起)或头衔名找一个头衔,序号越界再按名字找。"""
    if ref.isdecimal() and len(ref) <= len(str(len(titles))) and 1 <= int(ref) <= len(titles):
        return titles[int(ref) - 1]
    return next((t for t in titles if t['name'] == ref), None)


def _resolve(titles: list[dict], text: str) -> tuple[list[dict] | None, str]:
    """按序号或头衔名找头衔,多个用空格隔开;整串正好是一个序号或头衔名时按一个算(头衔名可以带空格)。

    返回 ``(头衔, '')``,按书写顺序去重;有找不到的返回 ``(None, 'missing' | 'missing_some')``,后者是写了多个。
    """
    one = _find(titles, text)
    if one is not None:
        return [one], ''
    parts = text.split()
    found = [_find(titles, p) for p in parts]
    if len(parts) < 2 or None in found:
        return None, 'missing_some' if len(parts) > 1 else 'missing'
    return list({t['name']: t for t in found}.values()), ''


def equip(openid: str, refs: str) -> tuple[dict | None, str]:
    """按序号(从 1 起,展示顺序)或头衔名装备,可以一次写多个,已装备的保持不动。

    返回 ``({titles, added, before, after}, '')``:``titles`` 写到的头衔,``added`` 其中新装备的,``before`` / ``after`` 前后装备着的头衔名;
    失败返回 ``(None, 'none' 没有头衔 | 'missing' / 'missing_some' 有找不到的)``,不写盘。
    """
    with _lock:
        data = _players.load()
        rec = _clean_record(data.get(openid))
        if not rec or not rec['titles']:
            return None, 'none'
        found, err = _resolve(_mine_unlocked(rec), (refs or '').strip())
        if err:
            return None, err
        before = rec['equipped']
        added = [t for t in found if t['name'] not in before]
        res = {'titles': found, 'added': added, 'before': before, 'after': before + [t['name'] for t in added]}
        if added:
            data = dict(data)
            data[openid] = {'titles': rec['titles'], 'equipped': res['after']}
            _players.save(data)
    return res, ''


def unequip(openid: str, refs: str | None = None) -> tuple[dict | None, str]:
    """卸下按序号或头衔名写到的头衔(写法同 ``equip``),``refs`` 为 None 时全部卸下。

    返回 ``({titles, removed, before, after}, '')``:``titles`` 写到的头衔(全部卸下时是原来装备着的),``removed`` 其中原本装备着的,``before`` / ``after`` 同 ``equip``;
    失败返回 ``(None, 'none' 没有头衔 | 'missing' / 'missing_some' 有找不到的)``,不写盘。
    """
    with _lock:
        data = _players.load()
        rec = _clean_record(data.get(openid))
        if not rec or not rec['titles']:
            return None, 'none'
        if refs is None:
            by_name = {t['name']: t for t in rec['titles']}
            found = [by_name[n] for n in rec['equipped']]
        else:
            found, err = _resolve(_mine_unlocked(rec), refs.strip())
            if err:
                return None, err
        before = rec['equipped']
        gone = {t['name'] for t in found}
        res = {'titles': found, 'removed': [t for t in found if t['name'] in before], 'before': before, 'after': [n for n in before if n not in gone]}
        if res['removed']:
            data = dict(data)
            data[openid] = {'titles': rec['titles'], 'equipped': res['after']}
            _players.save(data)
    return res, ''


def set_record(openid: str, titles, equipped) -> str | None:
    """面板保存:整份覆盖玩家持有的头衔(可带数量)与装备着的头衔(头衔名列表,单个头衔名或 None 也认),不合法时返回原因(不写盘);头衔清空等于删除记录。

    头衔库 / 限定库里有的颜色分类以库里为准,两个库里都没有的按传入的颜色分类记进限定库。
    """
    if not valid_openid(openid):
        return 'OpenID 应为 32 位字母或数字'
    if not isinstance(titles, list):
        return '头衔列表格式错误'
    with _lock:
        color_names = {c['name'] for c in _presets_unlocked('color')}
        category_names = {c['name'] for c in _presets_unlocked('category')}
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        clean, seen, added = [], set(), []
        for t in titles:
            if not isinstance(t, dict):
                return '头衔格式错误'
            err = validate_name(t.get('name'))
            if err:
                return err
            name = t['name'].strip()
            item = dict(lib.get(name) or lim.get(name) or {'name': name, 'color': t.get('color'), 'category': t.get('category')})
            err = _check_style(item, name, color_names, category_names)
            if err:
                return err
            if name in seen:
                return f'头衔「{name}」重复'
            if not _valid_count(t.get('count', 1)):
                return f'头衔「{name}」的数量应为 1–{COUNT_MAX} 的整数'
            seen.add(name)
            if name not in lib and name not in lim:
                added.append(item)
            clean.append(_counted(item, t.get('count', 1)))
        if equipped in (None, ''):
            names = []
        elif isinstance(equipped, str):
            names = [equipped]
        elif isinstance(equipped, list) and all(isinstance(n, str) for n in equipped):
            names = list(dict.fromkeys(equipped))
        else:
            return '当前装备的头衔格式错误'
        if any(n not in seen for n in names):
            return '当前装备的头衔不在玩家持有的头衔里'
        data = dict(_players.load())
        if clean:
            data[openid] = {'titles': clean, 'equipped': names}
        else:
            data.pop(openid, None)
        if added:
            _limited.save(list(lim.values()) + added)
        _players.save(data)
    return None


def grant(openids, picks) -> tuple[dict | None, str | None]:
    """面板批量授予:把选中的头衔与整套套装发给多位玩家,返回 ``({picked, granted, equipped, held}, None)``,不合法时返回 ``(None, 原因)`` 且不写盘。

    ``picks`` 是若干个 ``{name}``(头衔库或限定库里的头衔)或 ``{set: 套装名}``,传单个也行;两个库里都没有的不放行。
    ``picked`` 按选择顺序列出 ``{title, kind, custom}``(限定库的头衔与套装 ``custom`` 为真)。套装展开成成员,与单选的头衔按名去重。
    所选的都已持有的玩家跳过(``held``),缺哪个补哪个;原本没有头衔的玩家装备第一个(``equipped``)。
    """
    if not isinstance(openids, list) or not openids:
        return None, '请至少选择一位玩家'
    if not all(valid_openid(u) for u in openids):
        return None, 'OpenID 应为 32 位字母或数字'
    if isinstance(picks, dict):
        picks = [picks]
    if not isinstance(picks, list) or not picks:
        return None, '请至少选择一个头衔'
    if not all(isinstance(p, dict) for p in picks):
        return None, '头衔格式错误'
    with _lock:
        lib = {t['name']: t for t in _library_unlocked()}
        lim = {t['name']: t for t in _limited_unlocked(set(lib))}
        sets = {s['name']: s for s in _sets_unlocked(lib, lim) if s['kind'] == 'set'}
        picked, items, seen = [], {}, set()
        for p in picks:
            if 'set' in p:
                s = sets.get(p['set'])
                if s is None:
                    return None, '套装不存在，请刷新后再选'
                key, members = ('set', s['name']), [dict(lib.get(t) or lim[t]) for t in s['titles']]
                entry = {'title': {'name': s['name'], 'color': s['color'], 'category': s['category']}, 'kind': 'set', 'custom': s['limited']}
            else:
                name = p.get('name').strip() if isinstance(p.get('name'), str) else ''
                if name not in lib and name not in lim:
                    return None, '头衔不存在，请刷新后再选'
                key, members = ('title', name), [dict(lib.get(name) or lim[name])]
                entry = {'title': members[0], 'kind': 'title', 'custom': name not in lib}
            if key in seen:
                continue
            seen.add(key)
            picked.append(entry)
            for m in members:
                items.setdefault(m['name'], m)
        items = list(items.values())
        out = {'picked': picked, 'granted': [], 'equipped': [], 'held': []}
        data = dict(_players.load())
        for uid in dict.fromkeys(openids):
            rec = _clean_record(data.get(uid)) or {'titles': [], 'equipped': []}
            have = {t['name'] for t in rec['titles']}
            missing = [i for i in items if i['name'] not in have]
            if not missing:
                out['held'].append(uid)
                continue
            first = not rec['titles']
            if first:
                out['equipped'].append(uid)
            data[uid] = {'titles': rec['titles'] + missing, 'equipped': [items[0]['name']] if first else rec['equipped']}
            out['granted'].append(uid)
        if out['granted']:
            _players.save(data)
    return out, None


def delete(openid: str) -> bool:
    """删除玩家的头衔记录;本来就没有返回 False。"""
    with _lock:
        data = _players.load()
        if openid not in data:
            return False
        data = dict(data)
        del data[openid]
        _players.save(data)
    return True


# ──────── 头衔获取 ────────────────────────────────────────────────────────

_rng = random.SystemRandom()


def _today() -> str:
    """每日次数按本地日期算,零点换新的一天。"""
    return time.strftime('%Y-%m-%d')


def _percent(v) -> float | None:
    """0–100 的百分比(不收 bool);不合法返回 None。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100:
        return None
    return float(v)


def _limit_ok(v) -> bool:
    """每日次数上限:None 是不限,否则为 1–DRAW_LIMIT_MAX 的整数。"""
    return v is None or (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= DRAW_LIMIT_MAX)


def _chance_ok(v) -> bool:
    return (_percent(v) or 0) > 0


def _draw_colors(items, color_names: set) -> list[dict]:
    """颜色概率规整:只留现有的、概率为正的颜色,重复的取第一个。"""
    out, seen = [], set()
    for c in items if isinstance(items, list) else []:
        if isinstance(c, dict) and c.get('color') in color_names and c['color'] not in seen and (_percent(c.get('percent')) or 0) > 0:
            seen.add(c['color'])
            out.append({'color': c['color'], 'percent': float(c['percent'])})
    return out


def _draw_config_unlocked() -> dict:
    """读到的获取配置规整成合法形状:坏的字段用默认值;颜色概率一个可用的都没有时用默认的(其中已删除的颜色去掉)。"""
    raw = _draw.load()
    color_names = {c['name'] for c in _presets_unlocked('color')}
    groups, notes, event = raw.get('groups'), raw.get('group_notes'), _percent(raw.get('event_chance'))
    groups = list(dict.fromkeys(g for g in groups if valid_openid(g))) if isinstance(groups, list) else []
    notes = notes if isinstance(notes, dict) else {}
    # 没有开关的旧配置用次数上限或概率为 0 表示关闭
    off = 'enabled' not in raw and (raw.get('daily_limit') == 0 or raw.get('chance') == 0)
    return {
        **_draw_rate(dict(raw, enabled=False) if off else raw, DRAW_DEFAULTS),
        'repeat': raw['repeat'] if isinstance(raw.get('repeat'), bool) else DRAW_DEFAULTS['repeat'],
        'event_chance': DRAW_DEFAULTS['event_chance'] if event is None else event,
        'colors': _draw_colors(raw.get('colors'), color_names) or _draw_colors(DRAW_DEFAULTS['colors'], color_names),
        'pack': _pack_draw(raw.get('pack')),
        'groups': groups,
        'group_notes': {g: notes[g] for g in groups if isinstance(notes.get(g), str) and notes[g].strip()},
    }


def _draw_rate(raw: dict, defaults: dict) -> dict:
    """头衔获取与头衔包获取都有的三项:开关、每日次数上限(None 是不限)与获取概率,坏的用默认值。"""
    limit = raw.get('daily_limit', defaults['daily_limit'])
    return {'enabled': raw['enabled'] if isinstance(raw.get('enabled'), bool) else defaults['enabled'],
            'daily_limit': limit if _limit_ok(limit) else defaults['daily_limit'],
            'chance': float(raw['chance']) if _chance_ok(raw.get('chance')) else defaults['chance']}


def _pack_draw(raw) -> dict:
    """头衔包获取的配置规整成合法形状;选的分类或颜色已经不存在时照常保留,只是开不出头衔。"""
    raw = raw if isinstance(raw, dict) else {}
    scope = {k: raw[k] if isinstance(raw.get(k), str) else PACK_DRAW_DEFAULTS[k] for k in ('kind', 'value', 'name')}
    if scope['kind'] not in PACK_KINDS:
        scope.update(kind=PACK_DRAW_DEFAULTS['kind'], value='')
    if _check_text(scope['name'], '', NAME_MAX_LEN):
        scope['name'] = ''
    return {**_draw_rate(raw, PACK_DRAW_DEFAULTS), **scope}


def draw_config() -> dict:
    """获取配置(副本)。

    头衔获取:``enabled`` 开关、``daily_limit`` 每日次数上限(None 是不限)、``repeat`` 是否可重复、``chance`` 获取概率、``event_chance`` 活动头衔概率、``colors`` 各颜色概率(%)。
    头衔包获取在 ``pack`` 里:``enabled``、``daily_limit``、``chance`` 同上,``kind`` / ``value`` 是哪一种头衔包,``name`` 是名称(空为默认名)。
    两者共用 ``groups`` 开放群聊、``group_notes`` 开放群聊的注释(群 openid → 注释)。
    """
    with _lock:
        return _draw_config_unlocked()


def set_draw_config(cfg) -> str | None:
    """面板保存获取配置,不合法时返回原因(不写盘);各颜色概率之和须为 100%,开启头衔包获取时选的头衔包要开得出头衔。``groups`` 每项是文本框里的一行,行尾「空格 + #」之后是该群的注释。"""
    if not isinstance(cfg, dict) or not isinstance(cfg.get('pack'), dict):
        return '获取配置格式错误，请刷新页面后重试'
    pack = cfg['pack']
    for part, label in ((cfg, '头衔'), (pack, '头衔包')):
        if not isinstance(part.get('enabled'), bool):
            return f'{label}获取开关格式错误'
        if not _limit_ok(part.get('daily_limit', 0)):
            return f'{label}每日获取次数上限应为 1–{DRAW_LIMIT_MAX} 的整数'
        if not _chance_ok(part.get('chance')):
            return f'{label}获取概率应为大于 0、不超过 100 的百分比'
    if not isinstance(cfg.get('repeat'), bool):
        return '获取模式格式错误'
    if _percent(cfg.get('event_chance')) is None:
        return '活动头衔概率应为 0–100 的百分比'
    if not all(isinstance(pack.get(k), str) for k in ('kind', 'value', 'name')) or pack['kind'] not in PACK_KINDS:
        return '头衔包格式错误'
    err = _check_text(pack['name'], '头衔包名称', NAME_MAX_LEN) if pack['name'].strip() else None
    if err:
        return err
    colors, groups = cfg.get('colors'), cfg.get('groups')
    if not isinstance(colors, list) or not colors:
        return '至少要给一个颜色配置概率'
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        return '开放群聊格式错误'
    rows = [(identity.accept(g, group=True), note) for g, note in map(split_note, filter(str.strip, groups))]
    bad = next((i for i, (g, _note) in enumerate(rows, 1) if not valid_openid(g)), 0)
    if bad:
        return f'开放群聊第 {bad} 行不是有效的群 OpenID（应为 32 位字母或数字）'
    groups, notes = list(dict.fromkeys(g for g, _note in rows)), {}
    for g, note in rows:
        if note:
            notes.setdefault(g, note)
    with _lock:
        color_names = {c['name'] for c in _presets_unlocked('color')}
        seen = set()
        for c in colors:
            if not isinstance(c, dict) or c.get('color') not in color_names:
                return '颜色概率里有不存在的颜色，请重新选择'
            if c['color'] in seen:
                return f'颜色「{c["color"]}」重复'
            if (_percent(c.get('percent')) or 0) <= 0:
                return f'颜色「{c["color"]}」的概率应为大于 0 的百分比'
            seen.add(c['color'])
        total = sum(float(c['percent']) for c in colors)
        if abs(total - 100) > 1e-6:
            return f'各颜色概率之和须为 100%，当前为 {round(total, 4):g}%'
        new = {'enabled': cfg['enabled'], 'daily_limit': cfg['daily_limit'], 'repeat': cfg['repeat'], 'chance': float(cfg['chance']), 'event_chance': float(cfg['event_chance']), 'colors': _draw_colors(colors, color_names),
               'pack': {'enabled': pack['enabled'], 'daily_limit': pack['daily_limit'], 'chance': float(pack['chance']), 'kind': pack['kind'], 'value': pack['value'], 'name': pack['name'].strip()},
               'groups': groups, 'group_notes': notes}
        if pack['enabled'] and not pack['value']:
            return '开启头衔包获取前请选择头衔包'
        if pack['enabled'] and not _pack_draw_ok(new):
            return '所选头衔包没有可获得的头衔，请更换头衔包或调整颜色概率'
        _draw.save(new)
    return None


def _pack_draw_ok(cfg: dict) -> bool:
    """配置的头衔包此刻开不开得出头衔(调用方持锁)。"""
    _flavor, units, _catalog, pack_cfg = _pack_unlocked(cfg['pack']['kind'], cfg['pack']['value'], cfg)
    return _pack_usable(units, pack_cfg)


def draw_enabled(gid: str) -> bool:
    """这个群的计分胜利能不能获得头衔:头衔获取开着且是开放群聊。"""
    cfg = draw_config()
    return cfg['enabled'] and gid in cfg['groups']


def pack_draw_enabled(gid: str) -> bool:
    """这个群的计分胜利能不能获得头衔包:头衔包获取开着且是开放群聊。"""
    cfg = draw_config()
    return cfg['pack']['enabled'] and gid in cfg['groups']


def _draw_day_unlocked(today: str) -> dict:
    """今天每人已获取的次数 ``{counts: 头衔, packs: 头衔包}``,记录不是今天的就是空的。"""
    raw = _draw_counts.load()
    return {k: dict(raw[k]) if raw.get('date') == today and isinstance(raw.get(k), dict) else {} for k in ('counts', 'packs')}


def _used(day: dict, key: str, openid: str) -> int:
    n = day[key].get(openid)
    return n if isinstance(n, int) else 0


def _left(day: dict, key: str, openid: str, limit: int | None) -> int | None:
    """玩家今天还剩几次,不限次数时为 None。"""
    return None if limit is None else max(limit - _used(day, key, openid), 0)


def _take_unlocked(key: str, openid: str, limit: int | None) -> tuple[bool, int | None]:
    """占掉玩家今天的一次(``key`` 是 counts 头衔 / packs 头衔包),返回 ``(还有没有次数, 占掉后剩几次)``,不限次数时剩余为 None。"""
    today = _today()
    day = _draw_day_unlocked(today)
    if _left(day, key, openid, limit) == 0:
        return False, 0
    day[key][openid] = _used(day, key, openid) + 1
    _draw_counts.save({'date': today, **day})
    return True, _left(day, key, openid, limit)


def draw_remaining(openid: str) -> int | None:
    """玩家今日还可获取几次头衔;没开启、没有开放群聊或不限次数时返回 None。"""
    with _lock:
        cfg = _draw_config_unlocked()
        if not cfg['enabled'] or not cfg['groups']:
            return None
        return _left(_draw_day_unlocked(_today()), 'counts', openid, cfg['daily_limit'])


def _draw_units(ts: list[dict], sets_: list[dict]) -> list[dict]:
    """``ts`` 里的抽取单位:不在套装 / 系列里的头衔各算一个,成员在 ``ts`` 里的每个套装 / 系列整体算一个。"""
    names = {t['name'] for t in ts}
    sets_ = [s for s in sets_ if s['titles'][0] in names]
    in_set = {t for s in sets_ for t in s['titles']}
    return [{'kind': 'title', 'name': t['name'], 'titles': [t['name']], 'color': t['color'], 'category': t['category']} for t in ts if t['name'] not in in_set] + sets_


def _pick_unit(units: list[dict], owned: set, cfg: dict, rng) -> dict | None:
    """抽中后选出一个抽取单位;没有能抽的返回 None。

    配置外的颜色不参与;不重复模式下还有没获得的头衔才算能抽。两个池都能抽时按活动头衔概率选池,只剩一个就直接用它;
    再在池里能抽的颜色之间按配置的概率选,池里没有可抽的颜色,它的概率按比例分给其余颜色。
    """
    weight = {c['color']: c['percent'] for c in cfg['colors']}
    left = [u for u in units if u['color'] in weight and (cfg['repeat'] or any(t not in owned for t in u['titles']))]
    event = [u for u in left if u['category'] != LONG_CATEGORY]
    long_ = [u for u in left if u['category'] == LONG_CATEGORY]
    pool = (event if rng.random() * 100 < cfg['event_chance'] else long_) if event and long_ else event or long_
    if not pool:
        return None
    colors = [c['color'] for c in cfg['colors'] if any(u['color'] == c['color'] for u in pool)]
    r = rng.random() * sum(weight[c] for c in colors)
    for color in colors:
        r -= weight[color]
        if r < 0:
            break
    return rng.choice([u for u in pool if u['color'] == color])


def draw_win(openid: str, times: int = 1, rng=None) -> list | None:
    """一局计分胜利给玩家获取 ``times`` 次头衔,只占今日次数一次;今日次数已用完返回 None(不获取、不提示)。

    返回各次的结果 ``{remaining, hit, titles, dup, group, complete}``:``remaining`` 今日剩余次数(不限次数时为 None),``hit`` 是否获得,``titles`` 获得的头衔(带获得后的数量),
    ``dup`` 获得的是不是已有的,``group`` 来自套装 / 系列时为 ``{name, kind, owned, total, count}``,``complete`` 不重复模式下该获得了但都已获得。
    套装给出缺的成员,整套都有时(只在可重复模式)每个成员各加一;系列随机给一个成员,不重复模式只在没获得的里挑;玩家原本没有头衔时顺带装备。
    """
    rng = rng or _rng
    with _lock:
        cfg = _draw_config_unlocked()
        ok, left = _take_unlocked('counts', openid, cfg['daily_limit'])
        return [_draw_once_unlocked(openid, cfg, rng, left) for _ in range(max(times, 1))] if ok else None


def draw(openid: str, rng=None) -> dict | None:
    """计分胜利后给玩家获取一次头衔,结果同 ``draw_win`` 的一次;今日次数已用完返回 None。"""
    res = draw_win(openid, 1, rng)
    return res[0] if res else None


def _draw_once_unlocked(openid: str, cfg: dict, rng, remaining: int | None) -> dict:
    """获取一次(调用方持锁、已占好今日次数),``remaining`` 是这一局之后的今日剩余次数。"""
    if rng.random() * 100 >= cfg['chance']:
        return {'remaining': remaining, 'hit': False, 'titles': [], 'dup': False, 'group': None, 'complete': False}
    return dict(_grant_unlocked(openid, cfg, rng), remaining=remaining)


def draw_pack(openid: str, rng=None) -> dict | None:
    """一局计分胜利给玩家获取一次头衔包,每日次数与头衔获取分开计;今日次数已用完、头衔包此刻开不出头衔时返回 None(不获取、不提示)。

    返回 ``{remaining, hit, item}``:``remaining`` 今日剩余次数(不限次数时为 None),``item`` 是获得的头衔包 ``{kind, value, name}``,放进背包由调用方做。
    """
    rng = rng or _rng
    with _lock:
        cfg = _draw_config_unlocked()
        pack = cfg['pack']
        if not _pack_draw_ok(cfg):
            return None
        ok, left = _take_unlocked('packs', openid, pack['daily_limit'])
    if not ok:
        return None
    hit = rng.random() * 100 < pack['chance']
    return {'remaining': left, 'hit': hit, 'item': {'kind': pack['kind'], 'value': pack['value'], 'name': pack['name'] or pack_name(pack['kind'], pack['value'])} if hit else None}


PACK_KINDS = {'category': '分类', 'color': '颜色'}
# 头衔包此刻的类型,随头衔库与限定库实时变化
PACK_FLAVORS = {'long': '长期头衔包', 'event': '活动头衔包', 'limited': '限定头衔包', 'color': '颜色头衔包'}


def pack_name(kind: str, value: str) -> str:
    """头衔包没起名字时的默认名:分类包「长期头衔包」,颜色包「红色头衔包」。"""
    return f'{value}色头衔包' if kind == 'color' else f'{value}头衔包'


def renamed_pack(pack: dict, kind: str, moved: dict[str, str]) -> dict:
    """颜色 / 分类改名(``moved``:旧名 → 新名)后的头衔包:换成新名,用默认名的连名称一起换;不相关的原样返回。"""
    old = pack.get('value')
    if pack.get('kind') != kind or old not in moved:
        return pack
    out = dict(pack, value=moved[old])
    if pack.get('name') == pack_name(kind, old):
        out['name'] = pack_name(kind, moved[old])
    return out


def _pack_unlocked(kind: str, value: str, cfg: dict | None = None) -> tuple:
    """头衔包此刻的 ``(类型, 能开出的抽取单位, 头衔表, 获取配置)``(调用方持锁),``cfg`` 不给时用保存着的获取配置。

    颜色包与分类里有库内头衔的分类包只开头衔库里的:颜色包按活动头衔概率选池,分类包按颜色概率选;长期分类是 long,其余分类是 event。
    分类里只有限定头衔时是 limited,在该分类的限定头衔里均匀随机,套装 / 系列同样整体算一个;范围里一个头衔都没有时单位为空。
    """
    cfg = cfg or _draw_config_unlocked()
    lib = _library_unlocked()
    by_name = {t['name']: t for t in lib}
    lim = {t['name']: t for t in _limited_unlocked(set(by_name))}
    sets_ = _sets_unlocked(by_name, lim)
    units = _draw_units(lib, sets_)
    if kind == 'color':
        return 'color', [u for u in units if u['color'] == value], by_name, dict(cfg, colors=[{'color': value, 'percent': 100}])
    flavor = 'long' if value == LONG_CATEGORY else 'event'
    units = [u for u in units if u['category'] == value]
    if units:
        return flavor, units, by_name, cfg
    units = _draw_units([t for t in lim.values() if t['category'] == value], sets_)
    if not units:
        return flavor, [], by_name, cfg
    # 每种颜色按它有几个抽取单位加权,颜色里再随机一个,合起来每个单位机会相等
    weight: dict = {}
    for u in units:
        weight[u['color']] = weight.get(u['color'], 0) + 1
    return 'limited', units, lim, dict(cfg, colors=[{'color': c, 'percent': n} for c, n in weight.items()])


def _pack_usable(units: list, cfg: dict) -> bool:
    """配置外的颜色不参与,剩下还有单位才开得出。"""
    weighted = {c['color'] for c in cfg['colors']}
    return any(u['color'] in weighted for u in units)


def pack_ok(kind: str, value: str) -> bool:
    """能不能上架这种头衔包:颜色包要头衔库里有这个颜色的头衔(只有限定头衔不算),分类包要这个分类下有头衔(只有限定头衔时是限定包)。"""
    if kind not in PACK_KINDS:
        return False
    with _lock:
        return bool(_pack_unlocked(kind, value)[1])


def pack_state(kind: str, value: str) -> tuple[str, bool]:
    """头衔包此刻的类型(``PACK_FLAVORS`` 的键)与能不能开出头衔。"""
    with _lock:
        flavor, units, _catalog, cfg = _pack_unlocked(kind, value)
    return flavor, _pack_usable(units, cfg)


def packs() -> list[dict]:
    """能上架的全部头衔包(见 ``pack_ok``)``{kind, value, name, flavor, usable}``,先分类后颜色、按预设顺序;``name`` 是默认名,后两项同 ``pack_state``。"""
    out = []
    with _lock:
        for kind in PACK_KINDS:
            for p in _presets_unlocked(kind):
                flavor, units, _catalog, cfg = _pack_unlocked(kind, p['name'])
                if units:
                    out.append({'kind': kind, 'value': p['name'], 'name': pack_name(kind, p['name']), 'flavor': flavor, 'usable': _pack_usable(units, cfg)})
    return out


def open_pack(openid: str, kind: str, value: str, rng=None) -> dict | None:
    """打开头衔包发一个头衔,范围与类型见 ``_pack_unlocked``:只有限定包开得出限定头衔;可不可重复随获取配置。

    返回同 ``draw_win`` 的一次结果(没有 ``remaining``,``hit`` 恒为真,另带 ``flavor``);不重复模式下范围内都已获得时照样开,按可重复发一个;范围里没有可获得的头衔时返回 None。
    """
    rng = rng or _rng
    with _lock:
        flavor, units, catalog, cfg = _pack_unlocked(kind, value)
        if not _pack_usable(units, cfg):
            return None
        res = _grant_unlocked(openid, cfg, rng, units, catalog)
        if res['complete']:
            res = _grant_unlocked(openid, dict(cfg, repeat=True), rng, units, catalog)
        return dict(res, flavor=flavor)


def _grant_unlocked(openid: str, cfg: dict, rng, units: list | None = None, by_name: dict | None = None) -> dict:
    """按获取配置选一个抽取单位发给玩家(调用方持锁);``units`` / ``by_name`` 不给时是整个头衔库,头衔包给它的范围。选不到时 ``complete`` 为真、什么也不发。"""
    res = {'hit': True, 'titles': [], 'dup': False, 'group': None, 'complete': False}
    if units is None:
        lib = _library_unlocked()
        by_name = {t['name']: t for t in lib}
        units = _draw_units(lib, _sets_unlocked(by_name))
    data = dict(_players.load())
    rec = _clean_record(data.get(openid)) or {'titles': [], 'equipped': []}
    counts = {t['name']: _count(t) for t in rec['titles']}
    unit = _pick_unit(units, set(counts), cfg, rng)
    if unit is None:
        res['complete'] = True
        return res
    members = unit['titles']
    if unit['kind'] == 'series':
        got = [rng.choice(members if cfg['repeat'] else [t for t in members if t not in counts])]
    else:
        got = [t for t in members if t not in counts] or members
    res['dup'] = all(t in counts for t in got)
    had = dict(counts)
    for t in got:
        counts[t] = min(counts.get(t, 0) + 1, COUNT_MAX)
    res['titles'] = [dict(by_name[t], count=counts[t]) for t in got]
    if unit['kind'] != 'title':
        res['group'] = {'name': unit['name'], 'kind': unit['kind'], 'owned': sum(1 for t in members if t in counts), 'total': len(members), 'count': min(counts.get(t, 0) for t in members)}
    data[openid] = {'titles': [_counted(t, counts[t['name']]) for t in rec['titles']] + [_counted(by_name[t], 1) for t in got if t not in had],
                    'equipped': rec['equipped'] if rec['titles'] else [got[0]]}
    _players.save(data)
    return res


# ──────── 展示 ────────────────────────────────────────────────────────────

def render(title: dict) -> str:
    """KaTeX 行内上色的头衔名,色值可以直接放进公式。"""
    return f'$\\textcolor{{{color_of(title)["hex"]}}}{{\\text{{{title["name"]}}}}}$'


def join_notice(title: dict, player: str) -> str:
    """新建 / 加入游戏时的头衔播报:「【头衔名】」加粗并上色,``player`` 是已转义的玩家名;公式后留空格,玩家名以数字开头时公式也能闭合。"""
    return f'$\\textcolor{{{color_of(title)["hex"]}}}{{\\textbf{{【{title["name"]}】}}}}$ {player} 加入游戏'


def draws_per_win(players: int, winners: int) -> int:
    """一局胜利获取几次:3 人及以下 1 次,4~6 人 2 次,7 人及以上 3 次;多人局(3 人及以上)并列第一时各 1 次。"""
    if players >= 3 and winners > 1:
        return 1
    return 3 if players >= 7 else 2 if players >= 4 else 1


def _left_text(left: int | None) -> list[str]:
    """提示里的今日剩余次数,不限次数时不写。"""
    return [] if left is None else [f'今日还可获取 {left} 次' if left else '今日获取次数已用完']


def draw_notice(res: dict) -> str:
    """获取提示正文(@ 玩家那一行由调用方加):没获得写今日剩余次数;获得写获得的头衔,已有的标重复,来自套装 / 系列时带上名称,系列另写收集进度。"""
    if not res['hit']:
        return '，'.join(['本次胜利未获得头衔'] + _left_text(res['remaining']))
    if res['complete']:
        return '🎉 本次胜利可获得头衔，但您已集齐全部头衔'
    names = '、'.join(render(t) for t in res['titles'])
    g, dup = res['group'], res['dup']
    if not g:
        return f'🎉 恭喜您获得头衔：{names}' + ('（重复）' if dup else '')
    if g['kind'] == 'set':
        return f'🎉 恭喜您获得套装「{g["name"]}」：{names}' + ('（重复）' if dup else '')
    return f'🎉 恭喜您获得系列「{g["name"]}」的头衔：{names}（' + ('重复，' if dup else '') + f'已收集 {g["owned"]} / {g["total"]}）'


def draw_notices(results: list) -> str:
    """一局胜利的获取提示(@ 玩家那一行由调用方加):获得了头衔时逐次列出(只获取一次就只有那一行),再另起一行写今日剩余次数;一次都没获得时合成一句。"""
    rest = _left_text(results[-1]['remaining'])
    if not any(r['hit'] for r in results):
        return '，'.join(['本次胜利未获得头衔' if len(results) == 1 else f'本次胜利 {len(results)} 次均未获得头衔'] + rest)
    lines = [draw_notice(r) if r['hit'] else '未获得头衔' for r in results]
    head = [f'本次胜利获取 {len(results)} 次：'] if len(results) > 1 else []
    return '\n'.join(head + lines + rest)


def pack_notice(res: dict) -> str:
    """头衔包的获取提示,写成一行,接在头衔获取提示后面:获得的头衔包或没获得,再写今日剩余次数;``full`` 是背包放不下、没放进去。"""
    if not res['hit']:
        text = '本次胜利未获得头衔包'
    elif res['full']:
        text = '🎁 本次胜利可获得头衔包，但您的背包已放不下'
    else:
        text = f'🎁 恭喜您获得头衔包：「{res["item"]["name"]}」，已放进背包'
    return '，'.join([text] + _left_text(res['remaining']))


# 「头衔 获取」里写的每局次数,与 draws_per_win 一致
PER_WIN_RULE = '每局次数：2-3人 1 次，4-6人 2 次，7人及以上 3 次（多人局并列第一各 1 次，全员平局不获取）'


_DRAW_OFF = '当前未开启头衔获取'


def draw_rules(gid: str, openid: str = '') -> str:
    """「头衔 获取」的正文:玩家 ``openid`` 今日剩余次数 / 每日上限(不知道发送者时只写上限)、每局次数、获取模式、获取概率、活动头衔概率、各颜色概率(颜色名 KaTeX 上色)。
    头衔包获取开着时另起一段写哪一种头衔包、次数与获取概率;最后是共用的开放群聊(写了注释的列出注释,有群没写时补「等 N 个」,都没写只写群数),后面说明包不包括本群(``gid`` 为空是私信,不能获取)。都没开启时只写一句。
    """
    with _lock:
        cfg = _draw_config_unlocked()
        hexes = {c['name']: c['hex'] for c in _presets_unlocked('color')}
        day = _draw_day_unlocked(_today()) if openid else {}
        pack = cfg['pack'] if cfg['pack']['enabled'] and _pack_draw_ok(cfg) else None
    if not cfg['groups'] or not (cfg['enabled'] or pack):
        return _DRAW_OFF

    def times(key: str, limit: int | None) -> str:
        if limit is None:
            return '每日次数：不限'
        return f'今日剩余：{_left(day, key, openid, limit)} / {limit}' if openid else f'每日上限：{limit}'

    # 公式后留空格:紧跟数字时公式也能闭合
    shades = '、'.join(f'$\\textcolor{{{hexes.get(c["color"], UNKNOWN_COLOR["hex"])}}}{{\\text{{{c["color"]}}}}}$ {c["percent"]:g}%' for c in cfg['colors'])
    mode = '获取模式：' + ('可重复' if cfg['repeat'] else '不重复')
    count, notes = len(cfg['groups']), [cfg['group_notes'][g].strip() for g in cfg['groups'] if g in cfg['group_notes']]
    groups = ('、'.join(sanitize_md_name(n) for n in notes) + (f' 等 {count} 个' if len(notes) < count else '')) if notes else f'{count} 个'
    group = f'开放群聊：{groups}' + (('（包括本群）' if gid in cfg['groups'] else '（不包括本群）') if gid else '（私信不能获取）')
    lines = [f'{times("counts", cfg["daily_limit"])}（计分第一名）', PER_WIN_RULE, mode, f'获取概率：{cfg["chance"]:g}%', f'活动头衔概率：{cfg["event_chance"]:g}%', f'颜色概率：{shades}'] if cfg['enabled'] else [_DRAW_OFF]
    if pack:
        lines += ['', f'🎁 头衔包：「{pack["name"] or pack_name(pack["kind"], pack["value"])}」', f'{times("packs", pack["daily_limit"])}（计分第一名）', f'获取概率：{pack["chance"]:g}%', '']
    return '\n'.join(lines + [group])


def player_label(openid: str) -> str:
    """审计详情里的玩家:有昵称写「昵称 (OpenID)」,没有只写 OpenID。"""
    name = userinfo.get_name(openid)
    return f'{name} ({openid})' if name else openid
