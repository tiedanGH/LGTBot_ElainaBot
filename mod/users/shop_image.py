#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「商店」「背包」的图片渲染(PIL)。

商品与物品排成四列图标格子,左上角写序号,当前胜点写在标题右侧的金色徽标里;商店格子是图标、名称与标价。
背包格子顶部居中标不能使用的小胶囊,数量挂在图标右下角、名称上方,图标的可见部分在两者之间上下等距,最下面是名称。
头衔包图标按 ``shop.describe`` 附上的 ``flavor`` 画:分类包是三张散开的卡片(从左到右:长期紫蓝粉、活动蓝粉红、限定黄红橙),颜色包是一张该颜色的卡片。
自定义奖章画成带红飘带的金色花边奖章;自定义与认不出的物品画成灰色圆角方块、中间一个粗问号。图标先在四倍画布上画再缩小,边缘不起锯齿。
字体探测与配色沿用 stats_image,缺依赖时由 ``titles_image.missing_dependency()`` 说明缺什么。
"""

from __future__ import annotations

import math
from io import BytesIO

from core.base.logger import get_logger, PLUGIN
from ..stats import stats_image as si
from . import titles_image as ti

log = get_logger(PLUGIN, 'LGTBot')

PAD, GAP = 40, 20
COLS = 4
CELL_W, CELL_H = 235, 250
ICON = 116
# 背包格子自上而下:状态小胶囊、图标可见部分(最高的三张卡片约 84 像素)、数量、名称;胶囊到图标、图标到数量的间距相同
_BAG_CAP, _BAG_GAP, _BAG_ICON_H, _BAG_COUNT_H = (14, 40), 12, 84, 28
_BAG_COUNT_TOP = _BAG_CAP[1] + 2 * _BAG_GAP + _BAG_ICON_H
_BAG_NAME_Y = _BAG_COUNT_TOP + _BAG_COUNT_H + 30
BAG_CELL_H = _BAG_NAME_Y + 32
EMPTY_H = 150
_SS = 4
# 粗问号的几何,以字高 h 为单位、原点在字的中心,与面板 points.js 的 shopQmark 一致:圆弧钩子、斜向中线的竖笔、圆点
_Q_R, _Q_OY, _Q_A0, _Q_A1 = 0.24, -0.195, 170, 410
_Q_STEM, _Q_W, _Q_DOT = (0.08, 0.14), 0.22, (0.42, 0.115)
_WHITE = (255, 255, 255)
_GOLD = (245, 179, 1)
_UNKNOWN = (156, 163, 175)
# 分类包三张卡片的颜色(前、左后、右后),取头衔颜色的默认值
_BLUE, _PURPLE, _PINK, _RED, _ORANGE, _YELLOW = (41, 128, 185), (142, 68, 173), (232, 67, 147), (231, 76, 60), (255, 140, 0), (241, 196, 15)
_FAN = {
    'long': (_BLUE, _PURPLE, _PINK),
    'event': (_PINK, _BLUE, _RED),
    'limited': (_RED, _YELLOW, _ORANGE),
}
# 奖章的几何,以 100 单位见方,与面板 points.js 的 SHOP_MEDAL 一致:左右两条开叉的飘带,圆章的圆心,一圈 12 瓣花边(先白边后金色:离圆心多远、半径),金底与牌面的半径,五角星的外径与内径
_TAILS = (((192, 57, 43), ((35.5, 49), (52, 54.5), (43.5, 85), (36.5, 77.5), (27, 79.5))), (_RED, ((64.5, 49), (48, 54.5), (56.5, 85), (63.5, 77.5), (73, 79.5))))
_MEDAL_C, _PETALS, _MEDAL_R, _STAR_R = (50, 41), ((_WHITE, 20, 7.7), (_GOLD, 19.2, 5.8)), (20, 15.5), (10.6, 4.5)
_MEDAL_FACE = (232, 156, 0)
_icons: dict = {}


def width() -> int:
    return PAD * 2 + COLS * CELL_W + (COLS - 1) * GAP


def _layer(s: int):
    from PIL import Image
    return Image.new('RGBA', (s, s), (0, 0, 0, 0))


def _qmark_path(cx: float, cy: float, h: float) -> tuple:
    """粗问号中心线上的点(圆弧每度一个,直线段约每像素一个)与圆点 ``(x, y, r)``。"""
    r, oy = _Q_R * h, cy + _Q_OY * h
    pts = [(cx + r * math.cos(math.radians(a)), oy + r * math.sin(math.radians(a))) for a in range(_Q_A0, _Q_A1 + 1)]
    for x1, y1 in ((cx, cy + _Q_STEM[0] * h), (cx, cy + _Q_STEM[1] * h)):
        x0, y0 = pts[-1]
        n = max(1, int(math.hypot(x1 - x0, y1 - y0)))
        pts += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(1, n + 1)]
    return pts, (cx, cy + _Q_DOT[0] * h, _Q_DOT[1] * h)


def _qmark(s: int, cx: float, cy: float, h: float, rot: float, fill) -> object:
    """一个转了角度的粗问号(整张画布大小的图层),``h`` 是字高;不用字体:各环境的中文字体未必有粗体,沿中心线密排圆点画出圆头、无接缝的笔画。"""
    from PIL import Image, ImageDraw
    layer = _layer(s)
    d = ImageDraw.Draw(layer)
    pts, (dx, dy, dr) = _qmark_path(cx, cy, h)
    w = _Q_W * h / 2
    for x, y in pts:
        d.ellipse((x - w, y - w, x + w, y + w), fill=fill)
    d.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=fill)
    return layer.rotate(rot, resample=Image.BICUBIC, center=(cx, cy))


def _card(s: int, u: float, box: tuple, fill, marks: list, angle: float = 0, shadow: bool = False):
    """一张白边圆角卡片(整张画布大小的图层),绕底部中点转 ``angle`` 度(逆时针为正);``marks`` 是 ``[(cx, cy, 字高, 角度, 颜色)]`` 问号,角度为负向右偏。"""
    from PIL import Image, ImageDraw
    layer = _layer(s)
    d = ImageDraw.Draw(layer)
    if shadow:
        d.rounded_rectangle(tuple(v + 3 * u for v in box), radius=int(8 * u), fill=(0, 0, 0, 46))
    d.rounded_rectangle(box, radius=int(8 * u), fill=fill, outline=_WHITE, width=int(3 * u))
    for cx, cy, size, rot, color in marks:
        layer.alpha_composite(_qmark(s, cx, cy, size, rot, color))
    return layer.rotate(angle, resample=Image.BICUBIC, center=(50 * u, 98 * u)) if angle else layer


def _square(s: int, u: float):
    """不能使用的物品:灰色圆角方块,中间一个粗问号。"""
    from PIL import ImageDraw
    layer = _layer(s)
    d = ImageDraw.Draw(layer)
    box = (19 * u, 19 * u, 81 * u, 81 * u)
    d.rounded_rectangle(tuple(v + 3 * u for v in box), radius=int(15 * u), fill=(0, 0, 0, 46))
    d.rounded_rectangle(box, radius=int(15 * u), fill=_UNKNOWN, outline=_WHITE, width=int(3 * u))
    layer.alpha_composite(_qmark(s, 50 * u, 50 * u, 40 * u, 0, _WHITE))
    return layer


def _medal(s: int, u: float):
    """自定义奖章:白边的金色花边圆章,牌面一颗五角星,下面两条开叉的红飘带。"""
    from PIL import ImageDraw
    layer, shade = _layer(s), _layer(s)
    d = ImageDraw.Draw(layer)
    cx, cy = _MEDAL_C

    def disc(on, x: float, y: float, r: float, **kw):
        on.ellipse(((x - r) * u, (y - r) * u, (x + r) * u, (y + r) * u), **kw)

    for color, pts in _TAILS:
        d.polygon([(x * u, y * u) for x, y in pts], fill=color)
    disc(ImageDraw.Draw(shade), cx + 3, cy + 3, 25, fill=(0, 0, 0, 46))
    layer.alpha_composite(shade)
    for color, dist, r in _PETALS:
        for a in range(0, 360, 30):
            disc(d, cx + dist * math.cos(math.radians(a)), cy + dist * math.sin(math.radians(a)), r, fill=color)
    disc(d, cx, cy, _MEDAL_R[0], fill=_GOLD)
    disc(d, cx, cy, _MEDAL_R[1], fill=_MEDAL_FACE, outline=_WHITE, width=int(1.6 * u))
    star = [(_STAR_R[i % 2], math.pi * i / 5) for i in range(10)]
    d.polygon([((cx + r * math.sin(a)) * u, (cy + 0.6 - r * math.cos(a)) * u) for r, a in star], fill=_WHITE)
    return layer


def icon(item: dict, colors: dict, size: int = ICON):
    """物品图标(RGBA):``item`` 带 ``flavor``(见 ``titles.PACK_FLAVORS``)与 ``value``,没有 ``flavor`` 的自定义奖章画奖章、其余画问号方块,``colors`` 是颜色名 → HEX。同样的图标只画一次。"""
    from PIL import Image
    flavor = item.get('flavor') or ('medal' if item.get('kind') == 'medal' else '')
    hexcolor = colors.get(item.get('value') or '', '#808080') if flavor == 'color' else ''
    key = (flavor, hexcolor, size)
    if key in _icons:
        return _icons[key]
    si._find_font()
    s = size * _SS
    u = s / 100
    img = _layer(s)
    if flavor in _FAN:
        front, left, right = _FAN[flavor]
        box = (27 * u, 15 * u, 73 * u, 80 * u)
        img.alpha_composite(_card(s, u, box, left, [(50 * u, 32 * u, 16 * u, 14, ti._on(left))], angle=20))
        img.alpha_composite(_card(s, u, box, right, [(50 * u, 32 * u, 16 * u, -18, ti._on(right))], angle=-20))
        mark = ti._on(front)
        img.alpha_composite(_card(s, u, box, front, [(50 * u, 49 * u, 40 * u, -12, mark), (64 * u, 23 * u, 12 * u, 18, ti._mix(front, mark, 0.6))], shadow=True))
    elif flavor == 'color':
        c = ti._rgb(hexcolor)
        mark = ti._on(c)
        img.alpha_composite(_card(s, u, (27 * u, 14 * u, 73 * u, 82 * u), c, [(49 * u, 49 * u, 40 * u, -12, mark), (64 * u, 23 * u, 12 * u, 18, ti._mix(c, mark, 0.6))], shadow=True))
    else:
        img.alpha_composite(_medal(s, u) if flavor == 'medal' else _square(s, u))
    out = img.resize((size, size), Image.LANCZOS)
    _icons[key] = out
    return out


def _fit_name(d, text: str, max_w: int):
    for size in (28, 25, 22, 19):
        f = si._font(size)
        if si._text_w(d, text, f) <= max_w:
            return text, f
    while len(text) > 1 and si._text_w(d, text + '…', f) > max_w:
        text = text[:-1]
    return text + '…', f


def _index_badge(d, x: int, y: int, index: int) -> None:
    """格子左上角的序号。"""
    f = si._font(20)
    tw = max(si._text_w(d, str(index), f) + 16, 30)
    d.rounded_rectangle((x + 12, y + 12, x + 12 + tw, y + 42), radius=15, fill=si._TAG_BG)
    ti._center(d, x + 12 + tw // 2, y + 27, str(index), f, si._ACCENT, bold=True)


def _cell(img, d, x: int, y: int, c: dict, colors: dict) -> None:
    """商店一格:左上序号、图标、名称与带金币的标价。"""
    si._section(d, (x, y, x + CELL_W, y + CELL_H))
    _index_badge(d, x, y, c['index'])
    ic = icon(c['item'], colors)
    img.paste(ic, (x + (CELL_W - ICON) // 2, y + 26), ic)
    name, nf = _fit_name(d, c['name'], CELL_W - 28)
    ti._center(d, x + CELL_W // 2, y + 26 + ICON + 34, name, nf, si._TEXT, bold=True)
    line, lf, cy = f'{c["price"]} 胜点', si._font(22), y + 26 + ICON + 78
    tw = si._text_w(d, line, lf)
    x0 = x + (CELL_W - tw - 28) // 2
    d.ellipse((x0, cy - 10, x0 + 20, cy + 10), fill=_GOLD)
    d.ellipse((x0 + 5, cy - 5, x0 + 15, cy + 5), outline=ti._mix(_GOLD, (0, 0, 0), 0.25), width=2)
    ti._center(d, x0 + 28 + tw // 2, cy, line, lf, si._ORANGE, bold=True)


def _solid_box(ic) -> tuple:
    """图标实色部分的范围(不算淡阴影与抗锯齿的边),可见部分按它居中。"""
    return ic.getchannel('A').point(lambda a: 255 if a > 80 else 0).getbbox() or (0, 0, ICON, ICON)


def _bag_cell(img, d, x: int, y: int, c: dict, colors: dict) -> None:
    """背包一格:左上序号,顶部居中的状态小胶囊,图标可见部分在胶囊与数量之间上下等距,数量挂在图标框的右下角,最下面是名称。"""
    si._section(d, (x, y, x + CELL_W, y + BAG_CELL_H))
    _index_badge(d, x, y, c['index'])
    if c['tag']:
        f = si._font(18)
        tw = si._text_w(d, c['tag'], f) + 20
        d.rounded_rectangle((x + (CELL_W - tw) // 2, y + _BAG_CAP[0], x + (CELL_W + tw) // 2, y + _BAG_CAP[1]), radius=13, fill=si._BORDER)
        ti._center(d, x + CELL_W // 2, y + sum(_BAG_CAP) // 2, c['tag'], f, si._TEXT_MUTED)
    ic = icon(c['item'], colors)
    _, top, _, bottom = _solid_box(ic)
    x0 = x + (CELL_W - ICON) // 2
    img.paste(ic, (x0, y + _BAG_CAP[1] + _BAG_GAP + (_BAG_ICON_H - top - bottom) // 2), ic)
    if c['count'] > 1:
        f = si._font(20)
        text = f'×{c["count"]}'
        tw, by = si._text_w(d, text, f) + 18, y + _BAG_COUNT_TOP
        # 左端按图标框定位,宽窄不同的图标数量都在同一处;太宽时往左收,不出格子
        bx = min(x0 + ICON - 10, x + CELL_W - 12 - tw)
        d.rounded_rectangle((bx, by, bx + tw, by + _BAG_COUNT_H), radius=_BAG_COUNT_H // 2, fill=si._TEXT)
        ti._center(d, bx + tw // 2, by + _BAG_COUNT_H // 2, text, f, _WHITE, bold=True)
    name, nf = _fit_name(d, c['name'], CELL_W - 28)
    ti._center(d, x + CELL_W // 2, y + _BAG_NAME_Y, name, nf, si._TEXT if c['usable'] else si._TEXT_MUTED, bold=True)


def _render(title: str, badge: str, sub: str, cells: list, colors: dict, footer: str, empty: str, cell_h: int, draw) -> bytes | None:
    """商店与背包共用的整张图,``draw`` 画一格、``cell_h`` 是格子高度。"""
    from PIL import Image, ImageDraw
    if not si._find_font():
        return None
    head_h, footer_h = 124, 80
    rows = -(-len(cells) // COLS)
    total_w = width()
    body_h = rows * cell_h + (rows - 1) * GAP if cells else EMPTY_H
    height = PAD + head_h + GAP + body_h + footer_h
    img = Image.new('RGB', (total_w, height), si._BG)
    d = ImageDraw.Draw(img)
    y = PAD
    si._section(d, (PAD, y, total_w - PAD, y + head_h), top_accent=True)
    title_font = si._font(40)
    si._bold_text(d, (PAD + 28, y + 22), title, title_font, si._ACCENT)
    top, bottom = d.textbbox((PAD + 28, y + 22), title, font=title_font)[1::2]
    ti._badge(d, PAD + 28 + si._text_w(d, title, title_font) + 18, (top + bottom) // 2, badge)
    d.text((PAD + 28, y + 82), sub, font=si._font(22), fill=si._TEXT_MUTED)
    y += head_h + GAP
    if cells:
        for i, c in enumerate(cells):
            r, col = divmod(i, COLS)
            draw(img, d, PAD + col * (CELL_W + GAP), y + r * (cell_h + GAP), c, colors)
    else:
        si._section(d, (PAD, y, total_w - PAD, y + EMPTY_H))
        ti._center(d, total_w // 2, y + EMPTY_H // 2, empty, si._font(34), si._TEXT_MUTED)
    y += body_h
    # 指令提示上下留白相同,底下不再另加边距
    ti._center(d, total_w // 2, y + footer_h // 2, footer, si._font(22), si._TEXT_FAINT)
    buf = BytesIO()
    img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def render_shop(player: str, pts: int, products: list, colors: dict) -> bytes | None:
    """商店图片:标题右侧写当前胜点,标题下写玩家与商品数;商品(带 ``shop.describe`` 的字段)格子写序号、图标、名称与标价。渲染异常返回 None。"""
    cells = [{'index': i, 'item': p, 'name': p['name'], 'price': p['price']} for i, p in enumerate(products, 1)]
    try:
        return _render('商店', f'当前胜点：{pts}', f'{player}共 {len(products)} 件商品', cells, colors,
                       '发送「商店 购买 序号/名称」购买，买到的物品放进背包', '商店里还没有商品', CELL_H, _cell)
    except Exception as e:
        log.warning(f'商店图片渲染失败: {e}')
        return None


def _tag(it: dict) -> str:
    """背包格子顶部的状态小胶囊:能用的不标;头衔包此刻没有可获得的头衔标无法使用,自定义与认不出的标不可使用。"""
    if it.get('usable'):
        return ''
    return '无法使用' if it.get('flavor') else '不可使用'


def render_backpack(player: str, pts: int, today: int, items: list, colors: dict) -> bytes | None:
    """背包图片:标题右侧写当前胜点,标题下写玩家、今日第一次数与物品数;物品(带 ``shop.describe`` 的字段)格子写序号、图标、数量与名称,不能使用的在顶部标小胶囊。渲染异常返回 None。"""
    cells = [{'index': i, 'item': it, 'name': it['name'], 'count': it['count'], 'usable': bool(it.get('usable')), 'tag': _tag(it)} for i, it in enumerate(items, 1)]
    try:
        return _render('背包', f'当前胜点：{pts}', f'{player}今日第一 {today} 次 · 共 {len(items)} 种物品', cells, colors,
                       '发送「背包 使用 序号/名称」使用物品', '背包是空的，发送「商店」查看列表', BAG_CELL_H, _bag_cell)
    except Exception as e:
        log.warning(f'背包图片渲染失败: {e}')
        return None
