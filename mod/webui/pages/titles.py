#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「头衔系统」标签 —— 颜色、分类的新增 / 编辑 / 排序,头衔库与限定库的头衔新增 / 编辑 / 删除与批量编辑,套装与系列,头衔获取配置,全部玩家持有的头衔与当前装备的查看、编辑、装备与删除,头衔批量授予。

Python 侧职责:
  · ``TAB_HTML`` / ``TAB_CSS`` / ``TAB_JS`` 从 ``templates/titles/`` 加载
  · ``get_data()`` 首屏 payload(颜色 + 分类 + 头衔库 + 限定库 + 全部玩家记录,昵称 / 头像经 userinfo 门面查)
  · ``list`` / ``lookup`` / ``search`` / ``save`` / ``delete`` / ``colors`` / ``categories`` / ``title`` / ``title_delete`` / ``grant`` / ``sets`` / ``draw`` 十二条真路由(``*_handler``);改动类接口都回完整 payload,前端整页重绘

数据读写与校验都在 ``users.titles``,颜色 / 分类改名时商店与背包由 ``users.shop`` 跟着换;这里只做请求解析、审计与组装。
"""

from __future__ import annotations

import json
import os
import time

from aiohttp import web

from ... import identity
from ...ops import audit
from ...users import shop, titles, userinfo

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('titles/titles.html')
TAB_CSS = _load('titles/titles.css')
TAB_JS = _load('titles/titles.js')


def _payload() -> dict:
    """首屏与各接口共用的完整 payload;玩家按昵称排序,没有昵称的排在最后。"""
    players = [{'openid': uid, 'name': userinfo.get_name(uid), 'avatar': userinfo.avatar_url(uid),
                'titles': rec['titles'], 'equipped': rec['equipped']}
               for uid, rec in titles.all_records().items()]
    players.sort(key=lambda p: (not p['name'], p['name'], p['openid']))
    return {
        'colors': titles.colors(),
        'categories': titles.categories(),
        'long_category': titles.LONG_CATEGORY,
        'library': titles.library(),
        'limited': titles.limited(),
        'sets': titles.sets(),
        'draw': titles.draw_config(),
        'draw_limit_max': titles.DRAW_LIMIT_MAX,
        'name_max': titles.NAME_MAX_LEN,
        'count_max': titles.COUNT_MAX,
        'preset_name_max': titles.PRESET_NAME_MAX_LEN,
        'players': players,
        'path': titles.data_dir(),
        'query_time': int(time.time()),
    }


def get_data() -> str:
    """返回可嵌入 ``<script id="titles-data">`` 的 JSON。"""
    data_json = json.dumps(_payload(), ensure_ascii=False, default=str)
    return data_json.replace('</script>', '<\\/script>')


def _join(label: str, items: list) -> str:
    return f'{label} ' + '、'.join(items) if items else ''


def _diff(before: dict | None, after: dict | None) -> str:
    """头衔审计详情:新增 / 移除 / 改颜色分类 / 改数量的头衔与装备变化;改名记作移除旧名、新增新名。"""
    b = {t['name']: t for t in (before or {}).get('titles', [])}
    a = {t['name']: t for t in (after or {}).get('titles', [])}
    n = lambda t: t.get('count', 1)
    parts = [_join('新增', [f'「{k}」' + (f' ×{n(a[k])}' if n(a[k]) > 1 else '') for k in a if k not in b]),
             _join('移除', [f'「{k}」' for k in b if k not in a]),
             _join('改样式', [f'「{k}」' for k in a if k in b and (a[k]['color'], a[k]['category']) != (b[k]['color'], b[k]['category'])]),
             _join('改数量', [f'「{k}」 {n(b[k])} → {n(a[k])}' for k in a if k in b and n(a[k]) != n(b[k])])]
    eb, ea = (before or {}).get('equipped') or [], (after or {}).get('equipped') or []
    if eb != ea:
        parts.append(f'装备 {"、".join(eb) or "无"} → {"、".join(ea) or "无"}')
    return '；'.join(p for p in parts if p) or '无变化'


def _preset_label(p: dict) -> str:
    return f'「{p["name"]} {p["hex"]}」' if 'hex' in p else f'「{p["name"]}」'


def _presets_diff(before: list, after: list, origs: list) -> str:
    """颜色 / 分类审计详情:新增 / 删除 / 修改与排序变化;``origs[i]`` 是 ``after[i]`` 原来的名称,新增的为空。"""
    b = {p['name']: p for p in before}
    kept = [(b[o], p) for o, p in zip(origs, after) if o in b]
    parts = [_join('新增', [_preset_label(p) for o, p in zip(origs, after) if o not in b]),
             _join('删除', [_preset_label(p) for n, p in b.items() if n not in origs]),
             _join('修改', [f'{_preset_label(old)} → {_preset_label(p)}' for old, p in kept if old != p])]
    if [old['name'] for old, _ in kept] != [n for n in b if n in origs]:
        parts.append('调整排序')
    return '；'.join(p for p in parts if p) or '无变化'


def _title_label(t: dict) -> str:
    return f'「{t["name"]} · {t["color"]} · {t["category"]}」'


def _library_diff(before: list, rows: list, move_label: str, gone_note) -> str:
    """头衔库 / 限定库批量编辑的审计详情:新增 / 修改 / 移到另一个库 / 删除(``gone_note(名字)`` 给删掉的补一句去向)与同分类同颜色内的先后变化;``rows`` 是已通过校验的请求行。"""
    b = {t['name']: t for t in before}
    pairs = [(r.get('orig') or '', {'name': r['name'].strip(), 'color': r['color'], 'category': r['category']}) for r in rows]
    origs = {o for o, _ in pairs}
    moved = [t for (_, t), r in zip(pairs, rows) if r.get('move')]
    parts = [_join('新增', [_title_label(t) for o, t in pairs if o not in b]),
             _join('修改', [f'{_title_label(b[o])} → {_title_label(t)}' for o, t in pairs if o in b and b[o] != t]),
             _join(move_label, [_title_label(t) for t in moved]),
             _join('删除', [_title_label(t) + gone_note(n) for n, t in b.items() if n not in origs])]
    # 留在库里、样式没变的头衔在各自分组里的原先后,不再递增就是调过排序
    pos = {n: i for i, n in enumerate(b)}
    groups: dict = {}
    for o, t in pairs:
        if o in b and t not in moved and (b[o]['color'], b[o]['category']) == (t['color'], t['category']):
            groups.setdefault((t['category'], t['color']), []).append(pos[o])
    if any(seq != sorted(seq) for seq in groups.values()):
        parts.append('调整排序')
    return '；'.join(p for p in parts if p)


def _set_label(s: dict) -> str:
    return f'{"限定" if s["limited"] else ""}{titles.SET_KINDS[s["kind"]]}「{s["name"]}」（{"、".join(s["titles"])}）'


def _sets_diff(before: list, after: list, origs: list, lim_names: set) -> str:
    """套装 / 系列审计详情:新增 / 删除 / 修改,以及跟着换了库的头衔;``origs[i]`` 是 ``after[i]`` 原来的名称,新增的为空,``lim_names`` 是保存前限定库里的头衔名。"""
    b, pairs = {s['name']: s for s in before}, list(zip(origs, after))
    moved = lambda limited: [_title_label(dict(s, name=t)) for s in after if s['limited'] == limited for t in s['titles'] if (t in lim_names) != limited]
    parts = [_join('新增', [_set_label(s) for o, s in pairs if o not in b]),
             _join('删除', [_set_label(s) for n, s in b.items() if n not in origs]),
             _join('修改', [f'{_set_label(b[o])} → {_set_label(s)}' for o, s in pairs if o in b and b[o] != s]),
             _join('移入限定库', moved(True)), _join('移回头衔库', moved(False))]
    return '；'.join(p for p in parts if p) or '无变化'


def _draw_diff(before: dict, after: dict) -> str:
    """获取配置审计详情:改了的项写「旧 → 新」,头衔包获取的几项带上「头衔包」,开放群聊写新增 / 移除了哪些(带注释),注释改了的群另列。"""
    switch, pct = lambda v: '开启' if v else '关闭', lambda v: f'{v:g}%'
    limit = lambda v: '不限' if v is None else f'{v} 次'
    colors = lambda cs: ' / '.join(f'{c["color"]} {c["percent"]:g}%' for c in cs)
    pack = lambda p: f'「{p["name"] or titles.pack_name(p["kind"], p["value"])}」（{titles.PACK_KINDS[p["kind"]]} {p["value"]}）' if p['value'] else '未选择'
    items = (('enabled', '头衔获取', switch), ('daily_limit', '每日上限', limit), ('repeat', '获取模式', lambda v: '可重复' if v else '不重复'), ('chance', '获取概率', pct),
             ('event_chance', '活动头衔概率', pct), ('colors', '颜色概率', colors))
    parts = [f'{label} {fmt(before[k])} → {fmt(after[k])}' for k, label, fmt in items if before[k] != after[k]]
    b, a = before['pack'], after['pack']
    parts += [f'{label} {fmt(b[k])} → {fmt(a[k])}' for k, label, fmt in (('enabled', '头衔包获取', switch), ('daily_limit', '头衔包每日上限', limit), ('chance', '头衔包获取概率', pct)) if b[k] != a[k]]
    if pack(b) != pack(a):
        parts.append(f'头衔包 {pack(b)} → {pack(a)}')
    note = lambda cfg, g: cfg['group_notes'].get(g, '').strip()
    group = lambda cfg, g: f'{g}（{note(cfg, g)}）' if note(cfg, g) else g
    parts += [_join('新增开放群聊', [group(after, g) for g in after['groups'] if g not in before['groups']]),
              _join('移除开放群聊', [group(before, g) for g in before['groups'] if g not in after['groups']]),
              _join('修改开放群聊注释', [f'{g}（{note(before, g) or "无"} → {note(after, g) or "无"}）' for g in after['groups'] if g in before['groups'] and note(before, g) != note(after, g)])]
    return '；'.join(p for p in parts if p) or '无变化'


async def _json_body(request) -> dict | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _fail(message: str, status: int = 400) -> 'web.Response':
    return web.json_response({'success': False, 'message': message}, status=status)


async def list_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/titles/list`` —— 重新读取全部数据(玩家在群里装备头衔后面板据此刷新)。"""
    return web.json_response({'success': True, **_payload()})


async def lookup_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/titles/lookup?openid=`` —— 添加玩家前按 OpenID 查昵称与头像。"""
    openid = str(request.query.get('openid') or '').strip()
    if not titles.valid_openid(openid):
        return _fail('OpenID 应为 32 位字母或数字')
    openid = identity.accept(openid)
    return web.json_response({'success': True, 'openid': openid, 'name': userinfo.get_name(openid),
                              'avatar': userinfo.avatar_url(openid), 'exists': titles.get(openid) is not None})


async def search_handler(request) -> 'web.Response':
    """``GET /api/ext/lgtbot/titles/search?q=`` —— 按昵称片段找玩家(最多 20 个),``exists`` 表示已有头衔记录。"""
    q = str(request.query.get('q') or '').strip()
    if not q:
        return _fail('请输入要搜索的昵称')
    if len(q) > 32:
        return _fail('昵称关键词最多 32 个字')
    records = titles.all_records()
    return web.json_response({'success': True, 'results': [dict(u, exists=u['openid'] in records) for u in userinfo.search_users(q, 20)]})


async def save_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/save`` body ``{openid, titles: [{name, count?}], equipped: [头衔名]}``。

    整份覆盖该玩家持有的头衔与装备着的头衔,头衔清空等于删除记录;颜色分类跟随头衔库 / 限定库,头衔须在两个库里(玩家原本就有的除外),限定头衔要先在限定库里新建
    校验不过时原样回 ``titles.set_record`` 的原因,不写盘;内容没变不记审计。
    """
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    openid = str(body.get('openid') or '').strip()
    before = titles.get(openid)
    known = {t['name'] for t in titles.library() + titles.limited() + (before or {}).get('titles', [])}
    if isinstance(body.get('titles'), list):
        bad = next((t['name'].strip() for t in body['titles'] if isinstance(t, dict) and isinstance(t.get('name'), str) and t['name'].strip() not in known), None)
        if bad:
            return _fail(f'头衔「{bad}」不在头衔库或限定库里，请刷新后再保存')
    err = titles.set_record(openid, body.get('titles'), body.get('equipped'))
    if err:
        return _fail(err)
    after = titles.get(openid)
    if after != before:
        audit.record('title', '编辑头衔', f'{titles.player_label(openid)}：{_diff(before, after)}')
    return web.json_response({'success': True, 'message': '已保存' if after else '头衔已清空，玩家记录已删除', **_payload()})


async def delete_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/delete`` body ``{openid}`` —— 删除玩家的整条头衔记录。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    openid = str(body.get('openid') or '').strip()
    rec = titles.get(openid)
    if rec is None or not titles.delete(openid):
        return _fail('记录不存在', 404)
    audit.record('title', '删除头衔记录', f'{titles.player_label(openid)}：共 {len(rec["titles"])} 个头衔')
    return web.json_response({'success': True, 'message': '已删除', **_payload()})


async def _presets_handler(request, key: str, kind: str, label: str, read, write) -> 'web.Response':
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    rows = body.get(key)
    before = read()
    err = write(rows)
    if err:
        return _fail(err)
    shop.rename_packs(kind, {r['orig']: r['name'].strip() for r in rows if r.get('orig')})
    after = read()
    if after != before:
        audit.record('title', f'编辑头衔{label}', _presets_diff(before, after, [r.get('orig') or '' for r in rows]))
    return web.json_response({'success': True, 'message': f'{label}已保存', **_payload()})


async def colors_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/colors`` body ``{colors: [{orig?, name, hex}]}`` —— 按行序整份覆盖颜色表,不带 orig 的行是新增,改名的连同商店与背包里的头衔包一起换;内容没变不记审计。"""
    return await _presets_handler(request, 'colors', 'color', '颜色', titles.colors, titles.set_colors)


async def categories_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/categories`` body ``{categories: [{orig?, name}]}`` —— 同颜色表,「长期」不能改名和删除。"""
    return await _presets_handler(request, 'categories', 'category', '分类', titles.categories, titles.set_categories)


def _where(t: dict) -> str:
    return '限定库' if t['limited'] else '头衔库'


async def library_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/library`` body ``{limited, titles: [{orig?, name, color, category, move?}]}`` —— 批量编辑头衔库(``limited`` 为假)或限定库:按行序整份覆盖,同分类同颜色的先后即排序,``move`` 为真的移到另一个库;改名与改样式同步给持有者;头衔库删掉的有人持有时移进限定库,限定库有人持有的不能删;内容没变不记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    limited, rows = body.get('limited'), body.get('titles')
    if not isinstance(limited, bool):
        return _fail('头衔库格式错误')
    where = '限定库' if limited else '头衔库'
    held = {t['name'] for rec in titles.all_records().values() for t in rec['titles']}
    before = titles.limited() if limited else titles.library()
    err = (titles.set_limited if limited else titles.set_library)(rows)
    if err:
        return _fail(err)
    detail = _library_diff(before, rows, '移回头衔库' if limited else '移入限定库', lambda n: '（有人持有，已移到限定库）' if n in held else '')
    if detail:
        audit.record('title', f'编辑{where}', detail)
    return web.json_response({'success': True, 'message': f'{where}已保存', **_payload()})


async def title_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/title`` body ``{orig, limited, name, color, category}`` 或 ``{limited, titles: [{name, color, category}]}`` —— 新增 / 编辑一个头衔(``orig`` 为空是新增),或一次新增多个;``limited`` 决定放进头衔库还是限定库,编辑时可在两个库之间移动;改动同步给持有者,内容没变不记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    if 'titles' in body:
        added, err = titles.add_titles(body.get('titles'), body.get('limited'))
        if err:
            return _fail(err)
        audit.record('title', f'编辑{"限定库" if body["limited"] else "头衔库"}', _join('新增', [_title_label(t) for t in added]))
        return web.json_response({'success': True, 'message': f'已新增 {len(added)} 个', 'added': len(added), **_payload()})
    res, err = titles.save_title(body)
    if err:
        return _fail(err)
    b, a = res['before'], res['after']
    if b is None:
        audit.record('title', f'编辑{_where(a)}', f'新增 {_title_label(a)}')
    elif b != a:
        moved = f'从{_where(b)}移到{_where(a)}' if b['limited'] != a['limited'] else ''
        if _title_label(b) == _title_label(a):
            detail = f'{_title_label(a)} {moved}'
        else:
            detail = f'修改 {_title_label(b)} → {_title_label(a)}' + (f'，{moved}' if moved else '')
        audit.record('title', f'编辑{_where(a)}', detail)
    return web.json_response({'success': True, 'message': '已新增' if b is None else '已保存', **_payload()})


async def title_delete_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/title_delete`` body ``{name}`` —— 彻底删除一个头衔(不论在哪个库):持有者手里的一起移除,装备着的卸下;记入审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    res, err = titles.delete_title(body.get('name'))
    if err:
        return _fail(err)
    t, held, worn = res['title'], res['held'], res['worn']
    tail = f'，已从 {held} 位玩家那里移除' + (f'（{worn} 位装备着，已卸下）' if worn else '') if held else ''
    audit.record('title', f'编辑{_where(t)}', f'删除 {_title_label(t)}{tail}')
    return web.json_response({'success': True, 'message': '已删除' + tail, **_payload()})


async def sets_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/sets`` body ``{sets: [{orig?, name, kind, titles, limited?}]}`` —— 整份覆盖套装 / 系列,不带 orig 的行是新增;``limited`` 决定整组放进头衔库还是限定库,不带时留在原来的库;内容没变不记审计。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    rows = body.get('sets')
    before, lim_names = titles.sets(), {t['name'] for t in titles.limited()}
    err = titles.set_sets(rows)
    if err:
        return _fail(err)
    diff = _sets_diff(before, titles.sets(), [r.get('orig') or '' for r in rows], lim_names)
    if diff != '无变化':
        audit.record('title', '编辑套装与系列', diff)
    return web.json_response({'success': True, 'message': '套装与系列已保存', **_payload()})


async def draw_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/draw`` body ``{enabled, daily_limit, repeat, chance, event_chance, colors: [{color, percent}], pack: {enabled, daily_limit, chance, kind, value, name}, groups}``
    保存头衔获取与头衔包获取配置,``daily_limit`` 为 null 是不限,``groups`` 每项一行、可带行尾注释;改动记入审计的配置变更。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    before = titles.draw_config()
    err = titles.set_draw_config(body)
    if err:
        return _fail(err)
    diff = _draw_diff(before, titles.draw_config())
    if diff != '无变化':
        audit.record('config', '编辑头衔获取配置', diff)
    return web.json_response({'success': True, 'message': '获取配置已保存', **_payload()})


async def grant_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/titles/grant`` body ``{openids: [...], titles: [{name} | {set: 套装名}, ...]}``
    把头衔库 / 限定库里选中的头衔与整套套装批量授予多位玩家;所选的都已持有的跳过,原本没有头衔的装备第一个。"""
    body = await _json_body(request)
    if body is None:
        return _fail('请求体不是 JSON 对象')
    res, err = titles.grant(body.get('openids'), body.get('titles', body.get('title')))
    if err:
        return _fail(err)
    granted, equipped, held = res['granted'], res['equipped'], res['held']
    if granted:
        kinds = [('限定' if p['custom'] else '') + ('套装' if p['kind'] == 'set' else '') for p in res['picked']]
        labels = '、'.join(_title_label(p['title']) + (f'（{k}）' if k else '') for p, k in zip(res['picked'], kinds))
        detail = f'{labels}，共 {len(granted)} 人：' + '、'.join(titles.player_label(u) for u in granted)
        if equipped:
            detail += f'；其中 {len(equipped)} 人没有头衔，已自动装备'
        if held:
            detail += f'；{len(held)} 人已持有，跳过'
        audit.record('title', '批量授予头衔', detail)
        message = f'已授予 {len(granted)} 位玩家' + (f'，其中 {len(equipped)} 人没有头衔，已自动装备' if equipped else '') + (f'；{len(held)} 位已持有，已跳过' if held else '')
    else:
        message = '所选玩家都已持有所选头衔'
    return web.json_response({'success': True, 'message': message, 'granted': len(granted), **_payload()})
