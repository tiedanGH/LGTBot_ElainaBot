/* ──── 头衔系统 tab ────
 * 读写都走真路由:保存 / 删除 / 刷新都回完整 payload,整块重绘。
 * 颜色与分类、头衔库与限定库的头衔及批量编辑、玩家、批量授予、套装与系列、获取配置各有弹窗,草稿在 titlesPresetEdit / titlesLibEdit / titlesTitleEdit / titlesEditing / titlesGrant / titlesSetEdit / titlesDrawEdit 里,重绘不丢。
 * 筛选同操作审计:titlesFilter.color / .category 各是一个 Set<名字>,空集 = 不限;两者同时生效,作用于头衔库、限定库与玩家(拥有任一符合的头衔)。
 * 与头衔库同名的玩家头衔是库内头衔,与限定库同名的是限定头衔(虚线框,只在持有者的头衔列表里出现);限定头衔要先在限定库里新建才能发给玩家。排序一律先分类再颜色。
 * 套装 / 系列整组在头衔库或限定库,在两个库与玩家卡片里各合成一个胶囊,悬停浮出成员;套装整套增删,系列成员各自持有。重复的头衔写数量。点头衔胶囊打开头衔弹窗,点套装 / 系列胶囊打开套装弹窗。
 */

const TITLES_LIST_ROUTE = '__TITLES_LIST_ROUTE__';
const TITLES_LOOKUP_ROUTE = '__TITLES_LOOKUP_ROUTE__';
const TITLES_SEARCH_ROUTE = '__TITLES_SEARCH_ROUTE__';
const TITLES_SAVE_ROUTE = '__TITLES_SAVE_ROUTE__';
const TITLES_DELETE_ROUTE = '__TITLES_DELETE_ROUTE__';
const TITLES_COLORS_ROUTE = '__TITLES_COLORS_ROUTE__';
const TITLES_CATEGORIES_ROUTE = '__TITLES_CATEGORIES_ROUTE__';
const TITLES_TITLE_ROUTE = '__TITLES_TITLE_ROUTE__';
const TITLES_TITLE_DELETE_ROUTE = '__TITLES_TITLE_DELETE_ROUTE__';
const TITLES_GRANT_ROUTE = '__TITLES_GRANT_ROUTE__';
const TITLES_SETS_ROUTE = '__TITLES_SETS_ROUTE__';
const TITLES_DRAW_ROUTE = '__TITLES_DRAW_ROUTE__';
const TITLES_LIBRARY_ROUTE = '__TITLES_LIBRARY_ROUTE__';
const TITLES_SET_KINDS = {set: '套装', series: '系列'};
const TITLES_HEX_RE = /^#?([0-9A-Fa-f]{6})$/;
/* 颜色 / 分类已不存在的头衔照常保留,灰色、「未分类」兜底(同后端) */
const TITLES_UNKNOWN_COLOR = {name: '未知', hex: '#808080'};
const TITLES_UNKNOWN_CATEGORY = '未分类';
/* 两套预设:field 是头衔里引用它的键,key 是 payload 里的列表 */
const TITLES_PRESETS = {
  color: {label: '颜色', field: 'color', key: 'colors', route: TITLES_COLORS_ROUTE, hex: true},
  category: {label: '分类', field: 'category', key: 'categories', route: TITLES_CATEGORIES_ROUTE, hex: false},
};

let titlesData = null;
const titlesFilter = {color: new Set(), category: new Set()};
let titlesLibOpen = false;
let titlesSearchResults = [];
/* 弹窗里编辑中的玩家:{openid, name, avatar, isNew, rows, eq: 装备着的头衔名 Set(套装行记成员名,按装备先后), sel: 选中的那一行, q: 添加头衔的搜索词, dirty, msg};null = 弹窗关闭。
 * rows 里头衔行是 {name, color, category, lib, count},整套持有的套装是一行 {set, lib, members: [{name, color, category}], counts: {成员: 数量}, count, count0};数量存输入框原文 */
let titlesEditing = null;
/* 颜色 / 分类编辑弹窗:{kind, rows: [{orig, name, hex?}], dirty, msg};orig 是原来的名称,为空的行是新增;行序即排序;null = 弹窗关闭 */
let titlesPresetEdit = null;
/* 头衔库 / 限定库批量编辑弹窗:{limited, rows: [{orig, name, color, category, set, move}], dirty, msg};set 是所在的套装 / 系列,move 是保存时移到另一个库;按分类、颜色分组展示,组内按行序;null = 弹窗关闭 */
let titlesLibEdit = null;
/* 头衔弹窗:{orig, origLimited, rows: [{name, color, category}], limited, dirty, msg};orig 为空是新增(可以多行),编辑时只有一行;null = 弹窗关闭 */
let titlesTitleEdit = null;
/* 批量授予弹窗:{pick: 下拉的值(头衔库 / 限定库的头衔或套装), q: 搜索框, results: 搜索结果, players: 已选玩家, msg};null = 弹窗关闭 */
let titlesGrant = null;
/* 套装 / 系列编辑弹窗:{orig, kind, name, titles: [头衔名], limited, seen, dirty, msg};orig 为空是新建,limited 是保存后所在的库,seen 是选过的头衔名,换到另一个库也留在列表里;null = 弹窗关闭 */
let titlesSetEdit = null;
/* 获取配置弹窗:{enabled, daily_limit, unlimited, chance, repeat, event_chance, colors: [{color, percent}], pack: {enabled, daily_limit, unlimited, chance, kind, value, name}, groups, dirty, msg};数值与群列表存输入框原文,保存时再转;null = 弹窗关闭 */
let titlesDrawEdit = null;
const TITLES_DRAW_TABS = {common: '通用配置', title: '头衔获取', pack: '头衔包获取'};
/* 获取配置弹窗停在哪一栏,再次打开时还在这一栏 */
let titlesDrawTab = 'common';

function titlesColor(name) {
  return ((titlesData && titlesData.colors) || []).find(c => c.name === name) || TITLES_UNKNOWN_COLOR;
}

function titlesCategory(name) {
  return ((titlesData && titlesData.categories) || []).some(c => c.name === name) ? name : TITLES_UNKNOWN_CATEGORY;
}

/* 选中的胶囊用颜色做实底,文字按亮度选深色或白色 */
function titlesOnColor(hex) {
  const n = parseInt(String(hex).slice(1), 16);
  if (isNaN(n)) return '#fff';
  return (0.299 * (n >> 16 & 255) + 0.587 * (n >> 8 & 255) + 0.114 * (n & 255)) > 160 ? '#1f2433' : '#fff';
}

function titlesNormHex(value) {
  const m = TITLES_HEX_RE.exec(String(value || '').trim());
  return m ? '#' + m[1].toUpperCase() : '';
}

function titlesFindPlayer(openid) {
  return ((titlesData && titlesData.players) || []).find(p => p.openid === openid) || null;
}

function titlesWho(p) {
  return p.name || p.openid;
}

/* 排序键:先分类再颜色,都按预设顺序,已不存在的排最后(同后端) */
function titlesSortKey() {
  const ci = new Map(((titlesData && titlesData.colors) || []).map((c, i) => [c.name, i]));
  const ki = new Map(((titlesData && titlesData.categories) || []).map((c, i) => [c.name, i]));
  return t => [ki.has(t.category) ? ki.get(t.category) : ki.size, ci.has(t.color) ? ci.get(t.color) : ci.size];
}

function titlesBySortKey(list) {
  const key = titlesSortKey();
  return list.map((t, i) => [key(t), i, t]).sort((a, b) => a[0][0] - b[0][0] || a[0][1] - b[0][1] || a[1] - b[1]).map(x => x[2]);
}

/* 头衔库的名字 → 位置(后端已排序) */
function titlesLibIndex() {
  const idx = new Map();
  ((titlesData && titlesData.library) || []).forEach((t, i) => idx.set(t.name, i));
  return idx;
}

/* 按 idOf 归成几组,组与组按第一个成员的先后排 */
function titlesGather(list, idOf) {
  const groups = new Map();
  for (const x of list) {
    const id = idOf(x);
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(x);
  }
  return [...groups.values()];
}

/* 展示顺序(同「头衔 我的」与装备序号):限定在前(先分类再颜色,套装 / 系列的成员排在一起),库内按头衔库的顺序 */
function titlesDisplayOrder(list) {
  const idx = titlesLibIndex();
  const groupOf = titlesGroupOf();
  return titlesGather(titlesBySortKey(list.filter(t => !idx.has(t.name))), t => groupOf[t.name] || t).flat()
    .concat(list.filter(t => idx.has(t.name)).sort((a, b) => idx.get(a.name) - idx.get(b.name)));
}

/* 编辑弹窗加行后重排:限定行保持在前,库内行按头衔库的顺序,套装行排在它第一个成员的位置 */
function titlesSortRows(rows) {
  const idx = titlesLibIndex();
  const pos = r => { const n = r.set ? r.members[0].name : r.name; return idx.has(n) ? idx.get(n) : 1e9; };
  const lib = rows.filter(r => r.lib).sort((a, b) => pos(a) - pos(b));
  rows.splice(0, rows.length, ...rows.filter(r => !r.lib), ...lib);
}

/* 颜色、分类两个筛选同时生效;空集 = 不限 */
function titlesMatches(t) {
  return (!titlesFilter.color.size || titlesFilter.color.has(t.color)) && (!titlesFilter.category.size || titlesFilter.category.has(t.category));
}

function titlesFiltering() {
  return titlesFilter.color.size > 0 || titlesFilter.category.size > 0;
}

/* 头衔库或限定库里的头衔 → {t, limited};两个库里都没有返回 null */
function titlesCatalog(name) {
  const lib = ((titlesData && titlesData.library) || []).find(t => t.name === name);
  if (lib) return {t: lib, limited: false};
  const lim = ((titlesData && titlesData.limited) || []).find(t => t.name === name);
  return lim ? {t: lim, limited: true} : null;
}

/* 各颜色 / 分类被多少个头衔引用:头衔库与限定库每项一个 + 两个库里都没有的玩家头衔(同后端),在用的不能删 */
function titlesUsage(field) {
  const usage = {};
  const catalog = ((titlesData && titlesData.library) || []).concat((titlesData && titlesData.limited) || []);
  const names = new Set(catalog.map(t => t.name));
  for (const t of catalog) usage[t[field]] = (usage[t[field]] || 0) + 1;
  for (const p of (titlesData && titlesData.players) || []) {
    for (const t of p.titles) if (!names.has(t.name)) usage[t[field]] = (usage[t[field]] || 0) + 1;
  }
  return usage;
}

/* 头衔名 → 它所在的套装 / 系列 */
function titlesGroupOf() {
  const out = {};
  for (const s of (titlesData && titlesData.sets) || []) for (const t of s.titles) out[t] = s;
  return out;
}

/* 有几位玩家持有这个套装 / 系列:套装要整套都有,系列有一个就算 */
function titlesGroupHolders(g) {
  return ((titlesData && titlesData.players) || []).filter(p => {
    const names = new Set(p.titles.map(t => t.name));
    return g.kind === 'set' ? g.titles.every(n => names.has(n)) : g.titles.some(n => names.has(n));
  }).length;
}

/* 每个头衔有几位玩家持有 */
function titlesHolders() {
  const n = {};
  for (const p of (titlesData && titlesData.players) || []) for (const t of p.titles) n[t.name] = (n[t.name] || 0) + 1;
  return n;
}

/* 颜色下拉只写颜色名,选项文字色与左侧圆点给出颜色(--c 随选中项更新);分类下拉是普通下拉 */
function titlesSelect(kind, cls, sel) {
  const P = TITLES_PRESETS[kind];
  const list = (titlesData && titlesData[P.key]) || [];
  const opts = (list.some(p => p.name === sel) ? '' : '<option value="" selected disabled>' + P.label + '已不存在，请重新选择</option>') +
    list.map(p => '<option value="' + escapeHtml(p.name) + '"' + (P.hex ? ' style="color:' + escapeHtml(p.hex) + '"' : '') + (p.name === sel ? ' selected' : '') + '>' + escapeHtml(p.name) + '</option>').join('');
  return P.hex
    ? '<select class="' + cls + ' titles-level-select" style="--c:' + escapeHtml(titlesColor(sel).hex) + '">' + opts + '</select>'
    : '<select class="' + cls + ' titles-plain-select">' + opts + '</select>';
}

function titlesShowMsg(text, kind) {
  const el = document.getElementById('titles-msg');
  if (!el) return;
  el.innerHTML = statusHtml(text, kind);
  el.className = 'titles-msg dash-msg-' + (kind || 'info');
}

/* 编辑框里的提示就地改,不重绘(重绘会让输入框丢焦点);sel 里有几处提示就改几处 */
function titlesEditMsg(sel, state, text, kind) {
  if (state) state.msg = [text, kind];
  for (const el of document.querySelectorAll(sel + ' .titles-edit-msg')) {
    el.innerHTML = statusHtml(text, kind);
    el.className = 'titles-edit-msg dash-msg-' + kind;
  }
}

/* 有改动的几项 [样式, 文字],编辑状态与保存确认共用;颜色、分类的先后变了另记一项 */
function titlesChangeParts(c) {
  const parts = [['add', '新增', c.added], ['mod', '修改', c.modified], ['move', c.moveLabel, c.moved], ['del', '删除', c.deleted]].filter(x => x[2]).map(x => [x[0], x[1] + ' ' + x[2] + ' 项']);
  if (c.reordered) parts.push(['mod', '调整排序']);
  return parts;
}

/* 编辑状态就地改,不重绘(重绘会让输入框丢焦点);新增、修改、移动、删除各自着色 */
function titlesShowStat(el, c) {
  if (!el) return;
  const node = (cls, text) => {
    const s = document.createElement('span');
    s.className = cls;
    s.textContent = text;
    return s;
  };
  const parts = titlesChangeParts(c).map(([cls, text]) => node(cls, text));
  el.replaceChildren(...(parts.length ? parts.flatMap((s, i) => i ? [node('sep', '·'), s] : [s]) : ['暂无修改']));
}

/* 有改动时保存前列出改了几项再确认,没有改动直接保存 */
async function titlesConfirmChanges(what, c) {
  const stat = titlesChangeParts(c).map(x => x[1]).join('，');
  return !stat || await dashConfirm('确定保存对' + what + '的修改？\n\n变更：' + stat + '。', {level: 'info', okText: '保存'});
}

async function titlesPost(route, body) {
  const r = await fetch(route + TOKEN_QS, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return r.json();
}

/* 改了颜色、分类、头衔、套装或获取配置后,胜点商店的商品、背包与可选的头衔包跟着变 */
function titlesRefreshShop() {
  if (typeof pointsRefresh === 'function') pointsRefresh();
}

function titlesCount(n) {
  return n > 1 ? '<span class="titles-count">×' + escapeHtml(n) + '</span>' : '';
}

/* 胶囊只展示(按颜色上色,小字写分类,重复的写数量);装备头衔走编辑弹窗或玩家指令,避免误触 */
function titlesChip(t, opts) {
  const o = opts || {};
  return '<span class="titles-chip' + (o.equipped ? ' equipped' : '') + (o.custom ? ' custom' : '') + (o.click ? ' clickable' : '') + (o.selected ? ' selected' : '') + '" style="--c:' + escapeHtml(titlesColor(t.color).hex) + '"' +
    (o.click ? ' data-title="' + escapeHtml(t.name) + '"' : '') + (o.row !== undefined ? ' data-row="' + o.row + '"' : '') +
    (o.custom ? ' title="限定头衔，只在持有者的头衔列表里出现，不会通过胜利获得"' : '') + '>' +
    (o.equipped ? '<svg class="ui-icon titles-chip-icon"><use href="#i-check"/></svg>' : '') +
    escapeHtml(t.name) + '<span class="titles-rarity">' + escapeHtml(titlesCategory(t.category) + (o.extra ? ' · ' + o.extra : '')) + '</span>' + titlesCount(o.count) + '</span>';
}

/* 套装 / 系列合成的胶囊:小字写分类与类型,叠一层描边表示是一组,在限定库里的用虚线;悬停浮出成员(data-holder 是玩家视图,系列只列他已有的) */
function titlesGroupChip(g, opts) {
  const o = opts || {};
  return '<span class="titles-chip titles-group-chip' + (o.equipped ? ' equipped' : '') + (g.limited ? ' custom' : '') + (o.click ? ' clickable' : '') + (o.selected ? ' selected' : '') + '" data-set="' + escapeHtml(g.name) + '"' +
    (o.holder ? ' data-holder="' + escapeHtml(o.holder) + '"' : '') + (o.row !== undefined ? ' data-row="' + o.row + '"' : '') + ' style="--c:' + escapeHtml(titlesColor(g.color).hex) + '">' +
    (o.equipped ? '<svg class="ui-icon titles-chip-icon"><use href="#i-check"/></svg>' : '') + escapeHtml(g.name) +
    '<span class="titles-rarity">' + escapeHtml(titlesCategory(g.category) + ' · ' + TITLES_SET_KINDS[g.kind] + (o.size ? ' ' + o.size : '') + (o.extra ? ' · ' + o.extra : '')) + '</span>' +
    titlesCount(o.count) + '</span>';
}

/* 玩家持有的头衔整理成展示项(按展示顺序):整套都有的套装合成一项(套数取成员里最少的),系列合成一项带收集进度,其余各自一项;只有部分成员的套装,成员各自一项并写上缺几个 */
function titlesPlayerEntries(p) {
  const held = new Map(p.titles.map(t => [t.name, t]));
  const groupOf = titlesGroupOf();
  const out = [], done = new Set();
  for (const t of titlesDisplayOrder(p.titles)) {
    const g = groupOf[t.name];
    const have = g ? g.titles.filter(n => held.has(n)) : [];
    if (!g || (g.kind === 'set' && have.length < g.titles.length)) {
      out.push({t, count: t.count || 1, equipped: p.equipped.includes(t.name), extra: g ? g.name + ' 缺 ' + (g.titles.length - have.length) + ' 个' : ''});
    } else if (!done.has(g.name)) {
      done.add(g.name);
      out.push({group: g, have, count: g.kind === 'set' ? Math.min(...have.map(n => held.get(n).count || 1)) : 0, equipped: have.some(n => p.equipped.includes(n))});
    }
  }
  return out;
}

/* 玩家卡片上的胶囊:点头衔打开头衔弹窗,点套装 / 系列打开套装弹窗 */
function titlesEntryChip(e, p, idx) {
  if (!e.group) return titlesChip(e.t, {equipped: e.equipped, custom: !idx.has(e.t.name), count: e.count, extra: e.extra, click: true});
  const g = e.group;
  return titlesGroupChip(g, {equipped: e.equipped, holder: p.openid, count: e.count, click: true, size: g.kind === 'series' ? e.have.length + ' / ' + g.titles.length : ''});
}

/* 悬停浮窗:只列成员胶囊;玩家视图带装备标记与数量,系列只列他已有的。贴着胶囊居中浮在上方,放不下就放下方 */
function titlesShowSetPop(chip) {
  const el = document.getElementById('titles-set-pop');
  const g = ((titlesData && titlesData.sets) || []).find(s => s.name === chip.dataset.set);
  if (!el || !g) return;
  const p = chip.dataset.holder ? titlesFindPlayer(chip.dataset.holder) : null;
  const held = p ? new Map(p.titles.map(t => [t.name, t])) : null;
  el.innerHTML = g.titles.filter(n => !held || held.has(n)).map(n => held
    ? titlesChip(held.get(n), {equipped: p.equipped.includes(n), custom: g.limited, count: held.get(n).count || 1})
    : titlesChip(titlesCatalog(n).t, {custom: g.limited})).join('');
  el.hidden = false;
  const r = chip.getBoundingClientRect();
  const above = r.top - el.offsetHeight - 6;
  el.style.left = Math.min(Math.max(8, r.left + r.width / 2 - el.offsetWidth / 2), window.innerWidth - el.offsetWidth - 8) + 'px';
  el.style.top = (above >= 8 ? above : r.bottom + 6) + 'px';
}

/* ──── 颜色 / 分类:筛选胶囊与编辑框 ──── */

function titlesRenderPresetChips(kind) {
  const P = TITLES_PRESETS[kind];
  /* 数字是头衔库与限定库加起来的头衔数 */
  const all = (titlesData.library || []).concat(titlesData.limited || []);
  const count = {};
  for (const t of all) count[t[P.field]] = (count[t[P.field]] || 0) + 1;
  const n = c => '<span class="titles-chip-n">' + c + '</span>';
  const f = titlesFilter[kind];
  const chips = ['<button type="button" class="titles-level-chip all' + (f.size ? '' : ' active') + '" data-value="" title="头衔库与限定库的头衔数">全部' + n(all.length) + '</button>'];
  for (const p of titlesData[P.key]) {
    const style = P.hex ? ' style="--c:' + escapeHtml(p.hex) + ';--on-c:' + titlesOnColor(p.hex) + '"' : '';
    chips.push('<button type="button" class="titles-level-chip' + (P.hex ? '' : ' plain') + (f.has(p.name) ? ' active' : '') + '" data-value="' + escapeHtml(p.name) + '"' + style +
      ' title="筛选该' + P.label + '的头衔与拥有它的玩家；数字是头衔库与限定库的头衔数">' + escapeHtml(p.name) + n(count[p.name] || 0) + '</button>');
  }
  document.getElementById('titles-' + kind + '-chips').innerHTML = chips.join('');
}

/* ──── 颜色 / 分类编辑弹窗:拖动行首把手排序 ──── */

function titlesOpenPresetEditor(kind) {
  const P = TITLES_PRESETS[kind];
  titlesPresetEdit = {kind, rows: titlesData[P.key].map(p => P.hex ? {orig: p.name, name: p.name, hex: p.hex} : {orig: p.name, name: p.name}), dirty: false, msg: null};
  titlesRenderPresetEditor();
}

/* 末尾加一行并聚焦名称 */
function titlesAddPresetRow() {
  const e = titlesPresetEdit;
  e.rows.push(TITLES_PRESETS[e.kind].hex ? {orig: '', name: '', hex: ''} : {orig: '', name: ''});
  e.dirty = true;
  titlesRenderPresetEditor();
  const names = document.querySelectorAll('#titles-preset .titles-level-name');
  if (names.length) names[names.length - 1].focus();
}

async function titlesClosePresetEditor() {
  const e = titlesPresetEdit;
  if (e && e.dirty && !await dashConfirm('正在编辑的' + TITLES_PRESETS[e.kind].label + '还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesPresetEdit = null;
  titlesRenderPresetEditor();
}

function titlesRenderPresetEditor() {
  const backdrop = document.getElementById('titles-preset-backdrop');
  const box = document.getElementById('titles-preset');
  const e = titlesPresetEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const P = TITLES_PRESETS[e.kind];
  const usage = titlesUsage(P.field);
  const rows = e.rows.map((r, i) => {
    const hex = P.hex ? titlesNormHex(r.hex) : '';
    const used = r.orig ? (usage[r.orig] || 0) : 0;
    const fixed = e.kind === 'category' && r.orig === titlesData.long_category;
    const lock = fixed ? ' disabled title="「' + escapeHtml(r.orig) + '」不能删除"'
                      : used ? ' disabled title="被 ' + used + ' 个头衔使用，先给这些头衔换一个' + P.label + '"'
                      : e.rows.length <= 1 ? ' disabled title="至少保留一个' + P.label + '"' : ' title="删除"';
    return '<div class="sort-row titles-level-row" data-row="' + i + '">' + sortGrip() +
      (P.hex ? '<input type="color" class="titles-level-pick" value="' + (hex || '#808080').toLowerCase() + '" title="选择颜色">' : '') +
      '<input type="text" class="titles-level-name" maxlength="' + escapeHtml(titlesData.preset_name_max) + '" placeholder="' + P.label + '名称" autocomplete="off" spellcheck="false"' +
        ' value="' + escapeHtml(r.name) + '"' + (hex ? ' style="color:' + hex + '"' : '') + (fixed ? ' disabled title="「' + escapeHtml(r.orig) + '」不能改名"' : '') + '>' +
      (P.hex ? '<input type="text" class="titles-level-hexinput" maxlength="7" placeholder="#RRGGBB" autocomplete="off" spellcheck="false" value="' + escapeHtml(r.hex) + '">' : '') +
      '<span class="titles-level-usage">' + (r.orig ? (used ? used + ' 个头衔' : '未使用') : '新增') + '</span>' +
      '<button class="dash-btn dash-btn-small titles-row-del" type="button" data-act="preset-del"' + lock + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg></button>' +
    '</div>';
  }).join('');
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box,
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">编辑' + P.label + '</span>' +
      '<button class="titles-modal-close" type="button" data-act="preset-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<p class="titles-hint">拖动左侧把手排序；在用的' + P.label + '不能删除，改名同步到头衔、玩家与头衔包</p>' +
      '<div class="sort-list">' + rows + '</div>' +
      '<div><button class="dash-btn dash-btn-small" type="button" data-act="preset-add"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">新增' + P.label + '</span></button></div>' +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-stat"></span>' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="preset-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="preset-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.titles-modal-body');
  titlesUpdatePresetStat();
}

/* 草稿对比已保存的颜色 / 分类:没有原名的是新增,名字或 HEX 变了的是修改,原名不在草稿里的是删除;留下的几项先后变了是调整排序 */
function titlesPresetChanges(e) {
  const P = TITLES_PRESETS[e.kind];
  const saved = titlesData[P.key] || [];
  const byName = new Map(saved.map(p => [p.name, p]));
  const kept = e.rows.filter(r => byName.has(r.orig));
  const keptNames = new Set(kept.map(r => r.orig));
  const order = saved.filter(p => keptNames.has(p.name));
  const changed = r => r.name.trim() !== r.orig || (P.hex && titlesNormHex(r.hex) !== byName.get(r.orig).hex);
  return {added: e.rows.filter(r => !r.orig).length, modified: kept.filter(changed).length, deleted: saved.length - keptNames.size, reordered: kept.some((r, i) => r.orig !== order[i].name)};
}

function titlesUpdatePresetStat() {
  const e = titlesPresetEdit;
  if (e) titlesShowStat(document.querySelector('#titles-preset .titles-edit-stat'), titlesPresetChanges(e));
}

async function titlesSavePreset(btn) {
  const e = titlesPresetEdit;
  const P = TITLES_PRESETS[e.kind];
  const rows = e.rows.map(r => P.hex ? {orig: r.orig, name: r.name.trim(), hex: titlesNormHex(r.hex)} : {orig: r.orig, name: r.name.trim()});
  if (rows.some(r => !r.name)) {
    titlesEditMsg('#titles-preset', e, '还有' + P.label + '缺少名称', 'err');
    return;
  }
  if (P.hex && rows.some(r => !r.hex)) {
    titlesEditMsg('#titles-preset', e, '颜色需为 #RRGGBB 格式的 HEX', 'err');
    return;
  }
  if (!await titlesConfirmChanges(P.label, titlesPresetChanges(e))) return;
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(P.route, {[P.key]: rows});
    if (data.success) {
      titlesPresetEdit = null;
      titlesApplyData(data);
      titlesShowMsg(data.message, 'ok');
      titlesRefreshShop();
    } else {
      titlesEditMsg('#titles-preset', e, data.message || '保存失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-preset', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnPresetClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesPresetEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'preset-add':
      titlesAddPresetRow();
      break;
    case 'preset-del':
      e.rows.splice(+btn.closest('.sort-row').dataset.row, 1);
      e.dirty = true;
      titlesRenderPresetEditor();
      break;
    case 'preset-cancel':
      await titlesClosePresetEditor();
      break;
    case 'preset-save':
      await titlesSavePreset(btn);
      break;
  }
}

/* 名称 / HEX / 取色器三处输入互相同步,不重绘 */
function titlesOnPresetInput(ev) {
  const e = titlesPresetEdit;
  const t = ev.target;
  const row = t.closest('.sort-row');
  if (!e || !row) return;
  const r = e.rows[+row.dataset.row];
  if (t.classList.contains('titles-level-name')) {
    r.name = t.value;
  } else if (t.classList.contains('titles-level-hexinput')) {
    r.hex = t.value;
    const hex = titlesNormHex(r.hex);
    if (hex) row.querySelector('.titles-level-pick').value = hex.toLowerCase();
    row.querySelector('.titles-level-name').style.color = hex;
  } else if (t.classList.contains('titles-level-pick')) {
    r.hex = t.value.toUpperCase();
    row.querySelector('.titles-level-hexinput').value = r.hex;
    row.querySelector('.titles-level-name').style.color = r.hex;
  } else {
    return;
  }
  e.dirty = true;
  titlesUpdatePresetStat();
}

/* ──── 头衔库 / 限定库批量编辑:按分类、颜色分组,组内拖动排序,可移到另一个库;有人持有的只能移不能删;套装 / 系列的成员并成一块,一起排序、一起移,颜色分类不能单独改,也不能删 ──── */

function titlesLibGroup(r) {
  return r.category + '\n' + r.color;
}

/* 展示顺序(同后端):按分类、颜色分组,组内按行序,套装 / 系列的成员并成一块放在最靠前的成员的位置;返回各块的行号 */
function titlesLibEditBlocks(e) {
  const key = titlesSortKey();
  const order = e.rows.map((r, i) => [key(r), i]).sort((a, b) => a[0][0] - b[0][0] || a[0][1] - b[0][1] || a[1] - b[1]).map(x => x[1]);
  return titlesGather(order, i => e.rows[i].set || i);
}

function titlesLibEditSaved(e) {
  return (e.limited ? titlesData.limited : titlesData.library) || [];
}

function titlesOpenLibEdit(limited) {
  const groupOf = titlesGroupOf();
  titlesLibEdit = {limited, rows: titlesLibEditSaved({limited}).map(t => ({orig: t.name, name: t.name, color: t.color, category: t.category, set: groupOf[t.name] || null, move: false})), dirty: false, msg: null};
  titlesRenderLibEdit();
}

async function titlesCloseLibEdit() {
  if (titlesLibEdit && titlesLibEdit.dirty && !await dashConfirm('批量编辑还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesLibEdit = null;
  titlesRenderLibEdit();
}

function titlesMoveLabel(limited) {
  return limited ? '移回头衔库' : '移入限定库';
}

/* 一个头衔的输入框、下拉与按钮 */
function titlesLibEditCells(r, held, limited) {
  const g = r.set;
  const label = g ? TITLES_SET_KINDS[g.kind] : '';
  const lock = g ? ' disabled title="' + label + '「' + escapeHtml(g.name) + '」的成员，颜色和分类须与其他成员一致"' : '';
  const sel = (kind, cls, v) => titlesSelect(kind, cls, v).replace('<select', '<select' + lock);
  const act = titlesMoveLabel(limited);
  return '<input type="text" class="titles-libedit-name' + (limited ? ' custom' : '') + '" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="头衔名" autocomplete="off" spellcheck="false"' +
      ' value="' + escapeHtml(r.name) + '" style="color:' + escapeHtml(titlesColor(r.color).hex) + '">' +
    sel('color', 'titles-libedit-color', r.color) + sel('category', 'titles-libedit-category', r.category) +
    '<span class="titles-libedit-meta">' + (g ? '<span class="titles-libedit-set" title="' + label + '">' + escapeHtml(g.name) + '</span>' : '') + (held ? '<span>' + held + ' 人</span>' : '') + '</span>' +
    '<button class="dash-btn dash-btn-small titles-libedit-move' + (r.move ? ' dash-btn-primary' : '') + '" type="button" data-act="lib-move"' +
      ' title="' + (r.move ? '取消' : '') + (g ? '整个' + label : '') + act + '">' + (limited ? '头衔库' : '限定库') + '</button>' +
    '<button class="dash-btn dash-btn-small titles-row-del" type="button" data-act="lib-del"' +
      (g ? ' disabled title="先把它移出' + label + '再删除"' : held ? ' disabled title="' + held + ' 位玩家持有，不能删除，可以' + act + '"' : ' title="删除"') + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg></button>';
}

/* 单个头衔一行;套装 / 系列的成员并成一块,共用一个大把手 */
function titlesLibEditBlock(block, e, holders) {
  const r = e.rows[block[0]];
  const cells = i => titlesLibEditCells(e.rows[i], holders[e.rows[i].orig] || 0, e.limited);
  return '<div class="sort-row titles-libedit-' + (r.set ? 'block' : 'row') + (r.move ? ' moving' : '') + '" data-row="' + block.join(',') + '">' + sortGrip() +
    (r.set ? '<div class="titles-libedit-members">' + block.map(i => '<div class="titles-libedit-row" data-row="' + i + '">' + cells(i) + '</div>').join('') + '</div>' : cells(block[0])) + '</div>';
}

function titlesRenderLibEdit() {
  const backdrop = document.getElementById('titles-libedit-backdrop');
  const box = document.getElementById('titles-libedit');
  const e = titlesLibEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const holders = titlesHolders();
  const size = {};
  for (const r of e.rows) size[titlesLibGroup(r)] = (size[titlesLibGroup(r)] || 0) + 1;
  const parts = [];
  let cur = null;
  for (const block of titlesLibEditBlocks(e)) {
    const r = e.rows[block[0]];
    const g = titlesLibGroup(r);
    if (g !== cur) {
      if (cur !== null) parts.push('</div></div>');
      cur = g;
      const c = titlesColor(r.color);
      parts.push('<div class="titles-libedit-group"><div class="titles-libedit-head"><span class="titles-libedit-dot" style="--c:' + escapeHtml(c.hex) + '"></span>' +
        escapeHtml(titlesCategory(r.category)) + ' · ' + escapeHtml(c.name) + '<span class="titles-libedit-n">' + size[g] + '</span></div><div class="sort-list">');
    }
    parts.push(titlesLibEditBlock(block, e, holders));
  }
  if (cur !== null) parts.push('</div></div>');
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box,
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">批量编辑' + (e.limited ? '限定库' : '头衔库') + '<span class="title-count">' + e.rows.length + '</span></span>' +
      '<button class="titles-modal-close" type="button" data-act="lib-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<p class="titles-hint">按分类、颜色分组，拖动左侧把手在组内排序；改颜色或分类后移到对应分组末尾</p>' +
      (parts.length ? parts.join('') : '<div class="titles-hint">' + (e.limited ? '限定库' : '头衔库') + '是空的</div>') +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-stat"></span>' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="lib-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="lib-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.titles-modal-body');
  titlesUpdateLibEditStat();
}

/* 草稿对比已保存的头衔库 / 限定库:名字或颜色分类变了的是修改,不在草稿里的是删除;留在库里、样式没变的头衔在各自分组里的原先后不再递增是调整排序(同后端审计) */
function titlesLibEditChanges(e) {
  const saved = titlesLibEditSaved(e);
  const byName = new Map(saved.map(t => [t.name, t]));
  const pos = new Map(saved.map((t, i) => [t.name, i]));
  const same = r => byName.get(r.orig).color === r.color && byName.get(r.orig).category === r.category;
  const kept = e.rows.filter(r => byName.has(r.orig));
  const seqs = {};
  for (const i of titlesLibEditBlocks(e).flat()) {
    const r = e.rows[i];
    if (byName.has(r.orig) && same(r) && !r.move) (seqs[titlesLibGroup(r)] = seqs[titlesLibGroup(r)] || []).push(pos.get(r.orig));
  }
  return {
    added: 0, modified: kept.filter(r => r.name.trim() !== r.orig || !same(r)).length, deleted: saved.length - kept.length,
    moved: e.rows.filter(r => r.move).length, moveLabel: titlesMoveLabel(e.limited),
    reordered: Object.values(seqs).some(s => s.some((v, k) => k && v < s[k - 1])),
  };
}

function titlesUpdateLibEditStat() {
  const e = titlesLibEdit;
  if (e) titlesShowStat(document.querySelector('#titles-libedit .titles-edit-stat'), titlesLibEditChanges(e));
}

async function titlesSaveLibEdit(btn) {
  const e = titlesLibEdit;
  const rows = titlesLibEditBlocks(e).flat().map(i => e.rows[i]).map(r => ({orig: r.orig, name: r.name.trim(), color: r.color, category: r.category, move: r.move}));
  if (rows.some(r => !r.name)) {
    titlesEditMsg('#titles-libedit', e, '还有头衔缺少名称', 'err');
    return;
  }
  const seen = new Set();
  const dup = rows.find(r => seen.has(r.name) || !seen.add(r.name));
  if (dup) {
    titlesEditMsg('#titles-libedit', e, '头衔「' + dup.name + '」重复', 'err');
    return;
  }
  if (!await titlesConfirmChanges(e.limited ? '限定库' : '头衔库', titlesLibEditChanges(e))) return;
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_LIBRARY_ROUTE, {limited: e.limited, titles: rows});
    if (data.success) {
      titlesLibEdit = null;
      titlesApplyData(data);
      titlesShowMsg(data.message, 'ok');
      titlesRefreshShop();
    } else {
      titlesEditMsg('#titles-libedit', e, data.message || '保存失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-libedit', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnLibEditClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesLibEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'lib-del':
      e.rows.splice(+btn.closest('.titles-libedit-row').dataset.row, 1);
      e.dirty = true;
      titlesRenderLibEdit();
      break;
    case 'lib-move': {
      /* 套装 / 系列里点任何一个成员,整组跟着选中或取消 */
      const r = e.rows[+btn.closest('.titles-libedit-row').dataset.row];
      const on = !r.move;
      for (const x of r.set ? e.rows.filter(x => x.set === r.set) : [r]) x.move = on;
      e.dirty = true;
      titlesRenderLibEdit();
      break;
    }
    case 'lib-cancel':
      await titlesCloseLibEdit();
      break;
    case 'lib-save':
      await titlesSaveLibEdit(btn);
      break;
  }
}

/* 改名只更新草稿与编辑状态,不重绘 */
function titlesOnLibEditInput(ev) {
  const e = titlesLibEdit;
  const row = ev.target.closest('.titles-libedit-row');
  if (!e || !row || !ev.target.classList.contains('titles-libedit-name')) return;
  e.rows[+row.dataset.row].name = ev.target.value;
  e.dirty = true;
  titlesUpdateLibEditStat();
}

/* 换了颜色或分类就挪到新分组末尾 */
function titlesOnLibEditChange(ev) {
  const e = titlesLibEdit;
  const t = ev.target;
  const row = t.closest('.titles-libedit-row');
  if (!e || !row) return;
  const i = +row.dataset.row;
  const r = e.rows[i];
  if (t.classList.contains('titles-libedit-color')) r.color = t.value;
  else if (t.classList.contains('titles-libedit-category')) r.category = t.value;
  else return;
  e.rows.splice(i, 1);
  e.rows.push(r);
  e.dirty = true;
  titlesRenderLibEdit();
}

function titlesOnChipClick(kind, ev) {
  const chip = ev.target.closest('.titles-level-chip');
  if (!chip) return;
  const f = titlesFilter[kind];
  const v = chip.dataset.value;
  if (!v) f.clear();
  else if (f.has(v)) f.delete(v);
  else f.add(v);
  titlesRenderPresetChips(kind);
  titlesRenderLibrary();
  titlesRender();
}

/* ──── 头衔库与限定库:默认折叠的胶囊列表,限定库接在头衔库下面;点头衔打开头衔弹窗,点套装 / 系列打开套装弹窗 ──── */

function titlesRenderLibrary() {
  const lib = titlesData.library || [];
  const lim = titlesData.limited || [];
  document.getElementById('titles-lib-count').textContent = lib.length;
  document.getElementById('titles-limited-count').textContent = lim.length;
  const toggle = document.getElementById('titles-lib-toggle');
  toggle.setAttribute('aria-expanded', titlesLibOpen ? 'true' : 'false');
  toggle.classList.toggle('open', titlesLibOpen);
  const body = document.getElementById('titles-lib-body');
  body.hidden = !titlesLibOpen;
  if (body.hidden) {
    body.innerHTML = '';
    return;
  }
  /* 套装 / 系列合成一个胶囊放在第一个成员的位置;限定库不另起标题,虚线隔开 */
  const holders = titlesHolders();
  const groupOf = titlesGroupOf();
  const chips = (list, custom) => titlesGather(list.filter(titlesMatches), t => groupOf[t.name] || t).map(([t]) => {
    const g = groupOf[t.name];
    return g ? titlesGroupChip(g, {click: true, size: g.titles.length + ' 个', extra: titlesGroupHolders(g) + ' 人'})
             : titlesChip(t, {extra: (holders[t.name] || 0) + ' 人', custom, click: true});
  }).join('');
  const limited = chips(lim, true);
  body.innerHTML = '<div class="titles-lib-chips">' + (chips(lib, false)
      || '<div class="titles-hint">' + (lib.length ? '所选颜色 / 分类下头衔库里没有头衔' : '头衔库是空的，点右侧「新增头衔」添加') + '</div>') + '</div>' +
    (limited ? '<div class="titles-lib-chips titles-limited-chips">' + limited + '</div>' : '');
}

/* 头衔弹窗:name 为空是新增(limited 决定默认放进哪个库,可以一次填多行) */
function titlesOpenTitle(name, limited) {
  const c = name ? titlesCatalog(name) : null;
  if (c) {
    titlesTitleEdit = {orig: c.t.name, origLimited: c.limited, rows: [{name: c.t.name, color: c.t.color, category: c.t.category}], limited: c.limited, dirty: false, msg: null};
  } else {
    /* 新增的默认用正在筛选的颜色、分类 */
    const pick = (kind, list) => (list.find(p => titlesFilter[kind].has(p.name)) || list[0] || {}).name || '';
    const row = {name: name || '', color: pick('color', titlesData.colors) || TITLES_UNKNOWN_COLOR.name, category: pick('category', titlesData.categories)};
    titlesTitleEdit = {orig: '', origLimited: false, rows: [row], limited: !!limited, dirty: false, msg: null};
  }
  titlesRenderTitle();
  const input = document.querySelector('#titles-title .titles-title-name');
  if (input) input.focus();
}

async function titlesCloseTitle() {
  if (titlesTitleEdit && titlesTitleEdit.dirty &&
      !await dashConfirm('正在编辑的头衔还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesTitleEdit = null;
  titlesRenderTitle();
}

/* 头衔弹窗与套装弹窗最上方的一行:所在的库(沿用配置管理的切换按钮)与说明,noun 是「头衔 / 套装 / 系列」;off 是不能换到另一个库的原因 */
function titlesKindRow(act, limited, noun, off) {
  const btn = (v, text) => '<button type="button" class="pcfg-mode-btn' + (limited === v ? ' active' : '') + '" data-act="' + act + '" data-limited="' + (v ? 1 : 0) + '"' +
    (off && limited !== v ? ' disabled title="' + off + '"' : '') + '>' + text + '</button>';
  return '<div class="titles-kindrow"><div class="pcfg-mode" role="group" aria-label="所在的库">' + btn(false, '头衔库') + btn(true, '限定库') + '</div>' +
    '<span class="titles-hint">' + (limited ? '限定' + noun + '只在持有者的头衔列表里出现，不会通过胜利获得。' : '头衔库的' + noun + '可通过胜利获得，所有人都能在列表里看到。') + '</span></div>';
}

/* 上方是所在的库,下面是名称、颜色、分类;新增时可以多加几行一起保存。套装 / 系列的成员不能单独换库、不能删除 */
function titlesRenderTitle() {
  const backdrop = document.getElementById('titles-title-backdrop');
  const box = document.getElementById('titles-title');
  const e = titlesTitleEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const owner = e.orig ? titlesGroupOf()[e.orig] : null;
  const held = e.orig ? (titlesHolders()[e.orig] || 0) : 0;
  const label = owner ? TITLES_SET_KINDS[owner.kind] : '';
  const rows = e.rows.map((r, i) => '<div class="titles-grant-row titles-title-row" data-row="' + i + '">' +
    '<input type="text" class="titles-title-name' + (e.limited ? ' custom' : '') + '" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="头衔名" autocomplete="off" spellcheck="false"' +
      ' value="' + escapeHtml(r.name) + '" style="color:' + escapeHtml(titlesColor(r.color).hex) + '">' +
    titlesSelect('color', 'titles-title-color', r.color) + titlesSelect('category', 'titles-title-category', r.category) +
    (e.rows.length > 1 ? '<button class="dash-btn dash-btn-small" type="button" data-act="title-row-del" title="移除这一行"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg></button>' : '') +
  '</div>').join('');
  const notes = [];
  if (owner) notes.push('在' + label + '「' + escapeHtml(owner.name) + '」里：颜色和分类须与其他成员一致，不能单独换库，也不能删除。');
  if (held) notes.push(held + ' 位玩家持有，保存后同步给他们。');
  const msg = e.msg || ['', 'info'];
  box.innerHTML =
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">' + (e.orig ? '编辑头衔' : e.limited ? '新增限定头衔' : '新增头衔') + '</span>' +
      '<button class="titles-modal-close" type="button" data-act="title-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      titlesKindRow('title-kind', e.limited, '头衔', owner ? label + '的成员只能随' + label + '一起移动' : '') +
      '<div class="titles-title-rows">' + rows + '</div>' +
      (e.orig ? '' : '<div><button class="dash-btn dash-btn-small" type="button" data-act="title-row-add" title="在头衔名里按回车也能再加一行"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">再加一个</span></button></div>') +
      (notes.length ? '<p class="titles-hint">' + notes.join('<br>') + '</p>' : '') +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      (e.orig ? '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="title-del"' + (owner ? ' disabled title="先把它移出' + label + '再删除"' : '') + '>' +
        '<svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">删除</span></button>' : '') +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="title-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="title-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
}

/* 新增时在第 i 行后面加一行,颜色分类沿用这一行的,焦点移到新行 */
function titlesAddTitleRow(i) {
  const e = titlesTitleEdit;
  const from = e.rows[i];
  e.rows.splice(i + 1, 0, {name: '', color: from.color, category: from.category});
  e.dirty = true;
  titlesRenderTitle();
  const inputs = document.querySelectorAll('#titles-title .titles-title-name');
  if (inputs[i + 1]) inputs[i + 1].focus();
}

/* 编辑:保存这一个(可以改名、换库);新增:没填名字的行跳过,其余一次加进所选的库 */
async function titlesSaveTitle(btn) {
  const e = titlesTitleEdit;
  const rows = e.rows.map(r => ({name: r.name.trim(), color: r.color, category: r.category})).filter(r => r.name || e.orig);
  if (!rows.length || rows.some(r => !r.name)) {
    titlesEditMsg('#titles-title', e, '请填写头衔名', 'err');
    return;
  }
  if (rows.some(r => !r.color || !r.category)) {
    titlesEditMsg('#titles-title', e, '请选择颜色和分类', 'err');
    return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const body = e.orig ? Object.assign({orig: e.orig, limited: e.limited}, rows[0]) : {limited: e.limited, titles: rows};
    const data = await titlesPost(TITLES_TITLE_ROUTE, body);
    if (data.success) {
      titlesTitleEdit = null;
      titlesApplyData(data);
      titlesShowMsg(e.orig ? '头衔「' + rows[0].name + '」' + data.message : rows.length > 1 ? '已新增 ' + rows.length + ' 个头衔到' + (e.limited ? '限定库' : '头衔库') : '头衔「' + rows[0].name + '」已新增', 'ok');
      titlesRefreshShop();
    } else {
      titlesEditMsg('#titles-title', e, data.message || '保存失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-title', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* 不论在哪个库都彻底删除,持有者手里的一起移除;有人持有用红色弹窗,没有用橙色。玩家随时会获得或装备头衔,人数按点删除时取回的最新数据算 */
async function titlesDeleteTitle(btn) {
  const e = titlesTitleEdit;
  setBtnBusy(btn, '处理中……');
  try {
    const now = await (await fetch(TITLES_LIST_ROUTE + TOKEN_QS, {cache: 'no-store'})).json();
    if (!now.success) {
      titlesEditMsg('#titles-title', e, now.message || '删除失败', 'err');
      return;
    }
    const held = now.players.filter(p => p.titles.some(t => t.name === e.orig)).length;
    const worn = now.players.filter(p => p.equipped.includes(e.orig)).length;
    const tip = !held ? '' : '\n\n有 ' + held + ' 位玩家持有' + (worn ? '，其中 ' + worn + ' 位装备着，删除后从他们的头衔里移除并卸下。' : '，删除后从他们的头衔里移除。');
    if (!await dashConfirm('确定彻底删除' + (e.origLimited ? '限定头衔' : '头衔') + '「' + e.orig + '」？' + tip, {level: held ? 'danger' : 'warn', okText: '删除'})) return;
    const data = await titlesPost(TITLES_TITLE_DELETE_ROUTE, {name: e.orig});
    if (data.success) {
      titlesTitleEdit = null;
      titlesApplyData(data);
      titlesShowMsg('头衔「' + e.orig + '」' + data.message, 'ok');
      titlesRefreshShop();
    } else {
      titlesEditMsg('#titles-title', e, data.message || '删除失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-title', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnTitleClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesTitleEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'title-kind':
      e.limited = btn.dataset.limited === '1';
      e.dirty = true;
      titlesRenderTitle();
      break;
    case 'title-row-add':
      titlesAddTitleRow(e.rows.length - 1);
      break;
    case 'title-row-del':
      e.rows.splice(+btn.closest('.titles-title-row').dataset.row, 1);
      e.dirty = true;
      titlesRenderTitle();
      break;
    case 'title-del':
      await titlesDeleteTitle(btn);
      break;
    case 'title-cancel':
      await titlesCloseTitle();
      break;
    case 'title-save':
      await titlesSaveTitle(btn);
      break;
  }
}

function titlesOnTitleInput(ev) {
  const e = titlesTitleEdit;
  const row = ev.target.closest('.titles-title-row');
  if (!e || !row || !ev.target.classList.contains('titles-title-name')) return;
  e.rows[+row.dataset.row].name = ev.target.value;
  e.dirty = true;
}

function titlesOnTitleChange(ev) {
  const e = titlesTitleEdit;
  const t = ev.target;
  const row = t.closest('.titles-title-row');
  if (!e || !row) return;
  const r = e.rows[+row.dataset.row];
  if (t.classList.contains('titles-title-color')) {
    r.color = t.value;
    const hex = titlesColor(r.color).hex;
    t.style.setProperty('--c', hex);
    row.querySelector('.titles-title-name').style.color = hex;
  } else if (t.classList.contains('titles-title-category')) {
    r.category = t.value;
  } else {
    return;
  }
  e.dirty = true;
}

/* 新增时在头衔名里按回车再加一行 */
function titlesOnTitleKey(ev) {
  const e = titlesTitleEdit;
  const row = ev.target.closest('.titles-title-row');
  if (!e || e.orig || ev.key !== 'Enter' || !row || !ev.target.classList.contains('titles-title-name')) return;
  ev.preventDefault();
  titlesAddTitleRow(+row.dataset.row);
}

/* ──── 玩家列表 ──── */

/* 卡片只写昵称,点昵称浮出 OpenID;弹窗表头 OpenID 写在昵称下方 */
function titlesHead(p, ops, note, showId) {
  const avatar = p.avatar
    ? '<img class="titles-avatar" src="' + escapeHtml(p.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">'
    : '<div class="titles-avatar"></div>';
  const name = p.name ? escapeHtml(p.name) : '<span class="titles-noname">昵称未知</span>';
  return '<div class="titles-card-head">' + avatar +
    '<div class="titles-who">' +
    (showId ? '<div class="titles-name">' + name + '</div><div class="titles-openid dash-mono one-line">' + escapeHtml(p.openid) + '</div>'
            : '<div class="titles-name"><span class="titles-name-pop" title="点击查看 OpenID">' + name + '</span></div>') +
    (note ? '<div class="titles-head-note">' + note + '</div>' : '') + '</div>' + (ops || '') + '</div>';
}

/* OpenID 气泡贴着点击位置浮在上方,不锁整页 */
function titlesPopOpenid(ev, openid) {
  const el = document.getElementById('titles-pop');
  if (!el) return;
  el.textContent = openid || '';
  el.hidden = false;
  const left = Math.min(Math.max(8, ev.clientX - el.offsetWidth / 2), window.innerWidth - el.offsetWidth - 8);
  const above = ev.clientY - el.offsetHeight - 10;
  el.style.left = left + 'px';
  el.style.top = (above >= 8 ? above : ev.clientY + 16) + 'px';
}

function titlesCard(p) {
  /* 没装备头衔时编辑按钮橙色高亮:新建 / 加入房间时不会播报 */
  const edit = p.equipped.length ? '<button class="dash-btn dash-btn-small"'
                          : '<button class="dash-btn dash-btn-small dash-btn-warn" title="未装备头衔，新建 / 加入房间时不播报"';
  const ops = '<div class="titles-ops">' +
    edit + ' type="button" data-act="edit"><svg class="ui-icon btn-icon"><use href="#i-edit"/></svg><span class="btn-label">编辑</span></button>' +
    '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="delete"><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">删除</span></button>' +
    '</div>';
  const idx = titlesLibIndex();
  const chips = titlesPlayerEntries(p).map(e => titlesEntryChip(e, p, idx)).join('');
  return '<div class="titles-card" data-openid="' + escapeHtml(p.openid) + '">' + titlesHead(p, ops) +
    '<div class="titles-chips">' + chips + '</div></div>';
}

function titlesRender() {
  const list = document.getElementById('titles-list');
  if (!list || !titlesData) return;
  const q = (document.getElementById('titles-search').value || '').trim().toLowerCase();
  const players = titlesData.players || [];
  const groupOf = titlesGroupOf();
  const hit = t => t.name.toLowerCase().includes(q) || (!!groupOf[t.name] && groupOf[t.name].name.toLowerCase().includes(q));
  const shown = players.filter(p => (!q || (p.name || '').toLowerCase().includes(q) || p.openid.toLowerCase().includes(q) || p.titles.some(hit)) &&
                                    (!titlesFiltering() || p.titles.some(titlesMatches)));
  list.innerHTML = shown.length ? shown.map(titlesCard).join('') : '<div class="titles-empty">' +
    (players.length ? '没有匹配的玩家' : '还没有玩家拥有头衔 —— 在上方输入玩家昵称或 OpenID 后点「添加玩家」') + '</div>';
}

function titlesApplyData(d) {
  titlesData = d;
  /* 重绘后浮窗挂着的胶囊已不在了 */
  document.getElementById('titles-set-pop').hidden = true;
  /* 被删掉或改了名的颜色 / 分类不再参与筛选 */
  for (const kind of Object.keys(TITLES_PRESETS)) {
    const names = new Set(d[TITLES_PRESETS[kind].key].map(p => p.name));
    for (const v of [...titlesFilter[kind]]) if (!names.has(v)) titlesFilter[kind].delete(v);
  }
  /* 两个库改过后,弹窗里的头衔行重新认一遍在哪个库、颜色分类;套装行只认在哪个库,按打开时的成员保存 */
  if (titlesEditing) {
    for (const r of titlesEditing.rows) {
      const c = titlesCatalog(r.set ? r.members[0].name : r.name);
      r.lib = !!c && !c.limited;
      if (c && !r.set) Object.assign(r, {color: c.t.color, category: c.t.category});
    }
    titlesSortRows(titlesEditing.rows);
  }
  document.getElementById('titles-path').textContent = d.path || '—';
  document.getElementById('titles-count').textContent = (d.players || []).length;
  document.getElementById('titles-name-max').textContent = d.name_max;
  for (const kind of Object.keys(TITLES_PRESETS)) titlesRenderPresetChips(kind);
  titlesRenderPresetEditor();
  titlesRenderLibrary();
  titlesRenderLibEdit();
  titlesRenderDrawSummary();
  titlesRender();
  titlesRenderModal();
  titlesRenderGrant();
  titlesRenderSet();
  titlesRenderTitle();
  titlesRenderDraw();
}

/* ──── 玩家编辑弹窗:头衔排成胶囊,点一下在上方出装备 / 数量 / 删除;搜索框按关键词添加头衔库与限定库的头衔;都要保存后才生效 ──── */

/* 草稿里的数量(输入框原文)能用时才写在胶囊上 */
function titlesDraftCount(r) {
  const n = /^\d+$/.test(String(r.count).trim()) ? Number(r.count) : 0;
  return n > 1 ? n : 0;
}

/* 编辑弹窗里的胶囊:整套持有的套装合成一个,其余头衔各一个;装备着的打勾(套装装备着任一成员就打勾),选中的描边 */
function titlesRowChip(r, i, e) {
  if (r.set) {
    const g = (titlesData.sets || []).find(s => s.name === r.set) || {name: r.set, kind: 'set', titles: r.members.map(m => m.name), color: r.members[0].color, category: r.members[0].category};
    return titlesGroupChip(g, {equipped: r.members.some(m => e.eq.has(m.name)), selected: e.sel === r, row: i, count: titlesDraftCount(r)});
  }
  return titlesChip(r, {equipped: e.eq.has(r.name), selected: e.sel === r, row: i, custom: !r.lib, count: titlesDraftCount(r)});
}

/* 选中胶囊后上方的操作栏:装备(套装逐个成员,可以装备多个)、数量(套装是套数)、删除;再点一下已装备的就是取消装备 */
function titlesRowBar(r, e) {
  const eqBtn = (label, on, value) => '<button class="dash-btn dash-btn-small' + (on ? ' dash-btn-primary' : '') + '" type="button" data-act="row-eq" data-eq="' + value + '"' +
    (on ? ' title="再点一下取消装备"' : '') + '><svg class="ui-icon btn-icon"><use href="#i-check"/></svg><span class="btn-label">' + label + '</span></button>';
  const eq = r.set
    ? r.members.map((m, j) => eqBtn((e.eq.has(m.name) ? '已装备 ' : '装备 ') + escapeHtml(m.name), e.eq.has(m.name), j)).join('')
    : eqBtn(e.eq.has(r.name) ? '已装备' : '装备', e.eq.has(r.name), -1);
  return '<div class="titles-edit-bar">' +
    '<span class="titles-edit-bar-name" style="color:' + escapeHtml(titlesColor(r.set ? r.members[0].color : r.color).hex) + '">' + escapeHtml(r.set || r.name) + '</span>' + eq +
    '<label class="titles-edit-count">' + (r.set ? '套数' : '数量') + ' ×<input type="number" class="titles-edit-num" min="1" max="' + escapeHtml(titlesData.count_max) + '" step="1" value="' + escapeHtml(r.count) + '"></label>' +
    '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="row-del"><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">' + (r.set ? '删除套装' : '删除') + '</span></button>' +
  '</div>';
}

function titlesRenderModal() {
  const backdrop = document.getElementById('titles-modal-backdrop');
  const modal = document.getElementById('titles-modal');
  const e = titlesEditing;
  backdrop.hidden = !e;
  if (!e) {
    modal.innerHTML = '';
    return;
  }
  if (!e.rows.includes(e.sel)) e.sel = null;
  /* 信息栏按已保存的数据显示,编辑中的草稿不算 */
  const saved = e.isNew ? null : titlesFindPlayer(e.openid);
  const lib = titlesLibIndex();
  const eqTitles = saved ? saved.equipped.map(n => saved.titles.find(t => t.name === n)).filter(Boolean) : [];
  const info = saved
    ? '<span class="titles-info-label">当前装备</span>' + (eqTitles.length ? eqTitles.map(t => titlesChip(t, {equipped: true, custom: !lib.has(t.name)})).join('') : '<span class="titles-hint">未装备</span>') +
      '<span class="titles-info-label">持有</span><span>' + saved.titles.length + ' 个</span>'
    : '<span class="titles-hint">新玩家：添加头衔并保存后出现在玩家列表里</span>';
  const close = '<button class="titles-modal-close" type="button" data-act="cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button>';
  const note = e.isNew && !e.name ? '用户数据库里不存在此 OpenID，请确认是否正确' : '';
  const msg = e.msg || ['', 'info'];
  modal.innerHTML =
    '<div class="titles-modal-head">' + titlesHead(e, close, note, true) + '</div>' +
    '<div class="titles-modal-body">' +
      '<div class="titles-modal-info">' + info + '</div>' +
      (e.sel ? titlesRowBar(e.sel, e) : '<div class="titles-edit-bar titles-edit-bar-hint">' + (e.rows.length ? '点击头衔可以装备、修改数量或删除，保存后生效' : '还没有头衔，在下方搜索头衔库或限定库添加') + '</div>') +
      '<div class="titles-edit-chips"></div>' +
      '<div class="titles-edit-add">' +
        '<span class="titles-search-wrap"><svg class="ui-icon btn-icon"><use href="#i-search"/></svg><input type="text" class="titles-edit-q" placeholder="搜索头衔名添加，限定头衔需先在限定库新建" autocomplete="off" spellcheck="false" value="' + escapeHtml(e.q) + '"></span>' +
        '<div class="titles-edit-results" hidden></div>' +
      '</div>' +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
  titlesRenderEditChips();
  titlesRenderAddResults();
}

/* 只重绘胶囊那一块:改数量时操作栏里的输入框不丢焦点 */
function titlesRenderEditChips() {
  const e = titlesEditing;
  const box = document.querySelector('#titles-modal .titles-edit-chips');
  if (e && box) box.innerHTML = e.rows.map((r, i) => titlesRowChip(r, i, e)).join('');
}

/* 头衔搜索候选:头衔库在前、限定库在后,套装整套一项(成员不单列),名字或所在套装 / 系列的名字含关键词;skip(类型, 名称) 为真的不列 */
function titlesSearchOptions(query, skip) {
  const q = query.trim().toLowerCase();
  const has = s => !q || s.toLowerCase().includes(q);
  const groupOf = titlesGroupOf();
  const out = [], seen = new Set();
  const add = (t, limited) => {
    const g = groupOf[t.name];
    if (g && g.kind === 'set') {
      if (!seen.has(g.name) && !skip('set', g.name) && (has(g.name) || g.titles.some(has))) out.push({set: g, limited});
      seen.add(g.name);
    } else if (!skip('title', t.name) && (has(t.name) || (g && has(g.name)))) {
      out.push({title: t, group: g || null, limited});
    }
  };
  for (const t of titlesData.library || []) add(t, false);
  for (const t of titlesData.limited || []) add(t, true);
  return out;
}

/* 玩家编辑的候选:还没持有的头衔与套装 */
function titlesAddOptions(e) {
  const owned = new Set(e.rows.filter(r => !r.set).map(r => r.name));
  const sets = new Set(e.rows.filter(r => r.set).map(r => r.set));
  return titlesSearchOptions(e.q, (kind, name) => kind === 'set' ? sets.has(name) : owned.has(name));
}

/* 候选 / 已选的头衔胶囊:套装标「套装 N 个」,限定标「限定」,系列成员标系列名 */
function titlesOptionChip(o, attrs, cls, tail) {
  const t = o.set || o.title;
  const tag = [o.limited ? '限定' : '', o.set ? '套装 ' + o.set.titles.length + ' 个' : o.group ? o.group.name : ''].filter(Boolean).join(' · ');
  return '<button type="button" class="titles-chip clickable titles-edit-result' + (o.limited ? ' custom' : '') + (o.set ? ' titles-group-chip' : '') + (cls || '') + '" ' + attrs +
    (o.set ? ' data-set="' + escapeHtml(o.set.name) + '"' : '') + ' style="--c:' + escapeHtml(titlesColor(t.color).hex) + '">' + escapeHtml(t.name) +
    '<span class="titles-rarity">' + escapeHtml(titlesCategory(t.category) + (tag ? ' · ' + tag : '')) + '</span>' + (tail || '') + '</button>';
}

/* 搜索结果浮在搜索框下方,输入框有焦点时才显示 */
function titlesRenderAddResults() {
  const e = titlesEditing;
  const box = document.querySelector('#titles-modal .titles-edit-results');
  if (!e || !box) return;
  e.options = e.searching ? titlesAddOptions(e) : [];
  box.hidden = !e.searching;
  box.innerHTML = e.options.length ? e.options.map((o, i) => titlesOptionChip(o, 'data-act="row-pick" data-idx="' + i + '"')).join('') : '<div class="titles-hint">' + (e.q.trim() ? '没有匹配的头衔；限定头衔需先在限定库新建' : '头衔库和限定库里的头衔都已拥有') + '</div>';
}

/* 整套持有的套装合成一行(套数取成员里最少的,各成员原来的数量另存),其余头衔各一行 */
function titlesStartEdit(p, isNew) {
  const idx = titlesLibIndex();
  const groupOf = titlesGroupOf();
  const held = new Map((p.titles || []).map(t => [t.name, t]));
  const rows = [], done = new Set();
  for (const t of titlesDisplayOrder(p.titles || [])) {
    const g = groupOf[t.name];
    if (g && g.kind === 'set' && g.titles.every(n => held.has(n))) {
      if (done.has(g.name)) continue;
      done.add(g.name);
      const counts = Object.fromEntries(g.titles.map(n => [n, held.get(n).count || 1]));
      const n = String(Math.min(...Object.values(counts)));
      rows.push({set: g.name, lib: !g.limited, members: g.titles.map(m => ({name: m, color: held.get(m).color, category: held.get(m).category})), counts, count: n, count0: n});
    } else {
      rows.push({name: t.name, color: t.color, category: t.category, lib: idx.has(t.name), count: String(t.count || 1)});
    }
  }
  titlesEditing = {
    openid: p.openid, name: p.name || '', avatar: p.avatar || '', isNew: !!isNew,
    rows, eq: new Set(p.equipped || []), sel: null, q: '', searching: false, options: [],
    dirty: false, msg: null,
  };
  titlesRenderModal();
  if (!rows.length) {
    const input = document.querySelector('#titles-modal .titles-edit-q');
    if (input) input.focus();
  }
}

async function titlesCloseEditor() {
  if (titlesEditing && titlesEditing.dirty &&
      !await dashConfirm('正在编辑的头衔还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesEditing = null;
  titlesRenderModal();
}

async function titlesSave(btn) {
  const e = titlesEditing;
  const max = titlesData.count_max;
  const num = v => /^\d+$/.test(String(v).trim()) ? Number(v) : NaN;
  if (e.rows.some(r => !(num(r.count) >= 1 && num(r.count) <= max))) {
    titlesEditMsg('#titles-modal', e, '数量应为 1–' + max + ' 的整数', 'err');
    return;
  }
  /* 只传名字与数量,颜色分类跟随头衔库 / 限定库;套装行展开成成员,套数没改过时各成员保留原来的数量,改过就都设成新的套数 */
  const rows = e.rows.flatMap(r => r.set
    ? r.members.map(m => ({name: m.name, count: String(r.count).trim() === r.count0 ? r.counts[m.name] : num(r.count)}))
    : [{name: r.name, count: num(r.count)}]);
  if (!rows.length) {
    if (e.isNew) {
      titlesEditMsg('#titles-modal', e, '至少添加一个头衔', 'err');
      return;
    }
    if (!await dashConfirm('头衔清空后会删除 ' + titlesWho(e) + ' 的头衔记录，确定保存？', {level: 'warn', okText: '保存'})) return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_SAVE_ROUTE, {openid: e.openid, titles: rows, equipped: [...e.eq].filter(n => rows.some(r => r.name === n))});
    if (data.success) {
      titlesEditing = null;
      titlesApplyData(data);
      titlesShowMsg(titlesWho(e) + '：' + data.message, 'ok');
    } else {
      titlesEditMsg('#titles-modal', e, data.message || '保存失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-modal', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* 加一行后重排;头衔从无到有时默认装备这一个(套装装备第一个成员) */
function titlesAddRow(row) {
  const e = titlesEditing;
  e.rows.push(row);
  titlesSortRows(e.rows);
  if (!e.eq.size && e.rows.length === 1) e.eq.add(row.set ? row.members[0].name : row.name);
  e.dirty = true;
}

/* 加一整套:已单独持有的成员并进这一行并保留各自的数量,装备着的照旧装备 */
function titlesAddSet(s) {
  const e = titlesEditing;
  const counts = {};
  e.rows = e.rows.filter(r => {
    if (r.set || !s.titles.includes(r.name)) return true;
    counts[r.name] = Math.max(1, parseInt(r.count, 10) || 1);
    return false;
  });
  for (const m of s.titles) counts[m] = counts[m] || 1;
  const n = String(Math.min(...Object.values(counts)));
  titlesAddRow({set: s.name, lib: !s.limited, members: s.titles.map(m => ({name: m, color: s.color, category: s.category})), counts, count: n, count0: n});
}

/* 选中搜索结果:加进草稿,清空搜索词,焦点留在搜索框里方便接着加 */
function titlesPickAdd(o) {
  const e = titlesEditing;
  if (o.set) titlesAddSet(o.set);
  else titlesAddRow({name: o.title.name, color: o.title.color, category: o.title.category, lib: !o.limited, count: '1'});
  e.q = '';
  e.msg = null;
  titlesRenderModal();
  const input = document.querySelector('#titles-modal .titles-edit-q');
  if (input) input.focus();
}

async function titlesOnModalClick(ev) {
  const e = titlesEditing;
  if (!e) return;
  const chip = ev.target.closest('.titles-edit-chips .titles-chip[data-row]');
  if (chip) {
    const r = e.rows[+chip.dataset.row];
    e.sel = e.sel === r ? null : r;
    titlesRenderModal();
    return;
  }
  const btn = ev.target.closest('[data-act]');
  if (!btn || btn.disabled) return;
  switch (btn.dataset.act) {
    case 'row-pick': {
      const o = e.options[+btn.dataset.idx];
      if (o) titlesPickAdd(o);
      break;
    }
    case 'row-eq': {
      const r = e.sel;
      const name = r.set ? r.members[+btn.dataset.eq].name : r.name;
      if (e.eq.has(name)) e.eq.delete(name);
      else e.eq.add(name);
      e.dirty = true;
      titlesRenderModal();
      break;
    }
    case 'row-del': {
      const r = e.sel;
      e.rows.splice(e.rows.indexOf(r), 1);
      for (const n of r.set ? r.members.map(m => m.name) : [r.name]) e.eq.delete(n);
      e.sel = null;
      e.dirty = true;
      titlesRenderModal();
      break;
    }
    case 'cancel':
      await titlesCloseEditor();
      break;
    case 'save':
      await titlesSave(btn);
      break;
  }
}

function titlesOnModalInput(ev) {
  const e = titlesEditing;
  const t = ev.target;
  if (!e) return;
  if (t.classList.contains('titles-edit-num') && e.sel) {
    e.sel.count = t.value;
    e.dirty = true;
    titlesRenderEditChips();
  } else if (t.classList.contains('titles-edit-q')) {
    e.q = t.value;
    e.searching = true;
    titlesRenderAddResults();
  }
}

/* 搜索框拿到焦点就列出候选;回车加第一个 */
function titlesOnModalFocus(ev) {
  const e = titlesEditing;
  if (!e || !ev.target.classList.contains('titles-edit-q')) return;
  e.searching = true;
  titlesRenderAddResults();
}

function titlesOnModalKey(ev) {
  const e = titlesEditing;
  if (!e || ev.key !== 'Enter' || !ev.target.classList.contains('titles-edit-q')) return;
  ev.preventDefault();
  if (e.options.length) titlesPickAdd(e.options[0]);
}

/* 点搜索框与结果以外的地方收起结果 */
function titlesHideAddResults() {
  const e = titlesEditing;
  if (!e || !e.searching) return;
  e.searching = false;
  titlesRenderAddResults();
}

/* ──── 列表上的操作:打开编辑 / 删除 / 添加玩家(OpenID 或昵称) / 刷新 ──── */

async function titlesRefresh() {
  const btn = document.getElementById('titles-refresh');
  titlesShowMsg('');
  setBtnBusy(btn, '刷新中……');
  try {
    const r = await fetch(TITLES_LIST_ROUTE + TOKEN_QS, {cache: 'no-store'});
    const data = await r.json();
    if (data.success) titlesApplyData(data);
    else titlesShowMsg('刷新失败', 'err');
  } catch (err) {
    titlesShowMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

function titlesHideResults() {
  const box = document.getElementById('titles-add-results');
  box.hidden = true;
  box.innerHTML = '';
  titlesSearchResults = [];
}

/* 已有记录(可能是面板打开后才加的)先拉最新数据,再打开它的编辑弹窗,免得新建覆盖掉 */
async function titlesOpenPlayer(openid, name, avatar, exists) {
  document.getElementById('titles-add-openid').value = '';
  titlesShowMsg('');
  if (exists && !titlesFindPlayer(openid)) await titlesRefresh();
  const exist = titlesFindPlayer(openid);
  titlesStartEdit(exist || {openid, name, avatar, titles: [], equipped: []}, !exist);
}

function titlesRenderResults() {
  const box = document.getElementById('titles-add-results');
  box.innerHTML = titlesSearchResults.map((u, i) =>
    '<button type="button" class="titles-add-result" data-idx="' + i + '">' +
      (u.avatar ? '<img class="titles-avatar" src="' + escapeHtml(u.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="titles-avatar"></div>') +
      '<span class="titles-who"><span class="titles-name">' + escapeHtml(u.name || '昵称未知') + '</span><span class="titles-openid dash-mono">' + escapeHtml(u.openid) + '</span></span>' +
      (u.exists ? '<span class="titles-tag-exists">已有头衔</span>' : '') +
    '</button>').join('');
  box.hidden = false;
}

async function titlesAdd() {
  const value = (document.getElementById('titles-add-openid').value || '').trim();
  titlesHideResults();
  if (!value) {
    titlesShowMsg('请输入玩家昵称或 OpenID', 'err');
    return;
  }
  const btn = document.getElementById('titles-add');
  setBtnBusy(btn, '查询中……');
  try {
    if (OPENID_RE.test(value)) {
      const r = await fetch(TITLES_LOOKUP_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') + 'openid=' + encodeURIComponent(value));
      const d = await r.json();
      if (!d.success) titlesShowMsg(d.message || '查询失败', 'err');
      else await titlesOpenPlayer(d.openid, d.name, d.avatar, d.exists);
      return;
    }
    const r = await fetch(TITLES_SEARCH_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') + 'q=' + encodeURIComponent(value));
    const d = await r.json();
    if (!d.success) {
      titlesShowMsg(d.message || '搜索失败', 'err');
    } else if (!d.results.length) {
      titlesShowMsg('没有找到昵称匹配的玩家', 'err');
    } else {
      titlesShowMsg('');
      titlesSearchResults = d.results;
      titlesRenderResults();
    }
  } catch (err) {
    titlesShowMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnResultClick(ev) {
  const item = ev.target.closest('.titles-add-result');
  if (!item) return;
  const u = titlesSearchResults[+item.dataset.idx];
  titlesHideResults();
  if (u) await titlesOpenPlayer(u.openid, u.name, u.avatar, u.exists);
}

async function titlesDelete(openid, btn) {
  const p = titlesFindPlayer(openid);
  if (!p) return;
  const ok = await dashConfirm('确定删除 ' + titlesWho(p) + ' 的头衔记录？\n\n共 ' + p.titles.length + ' 个头衔，删除后玩家将失去全部头衔。',
                               {level: 'danger', okText: '删除'});
  if (!ok) return;
  setBtnBusy(btn, '删除中……');
  try {
    const data = await titlesPost(TITLES_DELETE_ROUTE, {openid});
    if (data.success) {
      titlesApplyData(data);
      titlesShowMsg('已删除 ' + titlesWho(p) + ' 的头衔记录', 'ok');
    } else {
      titlesShowMsg(data.message || '删除失败', 'err');
    }
  } catch (err) {
    titlesShowMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* 头衔库与玩家卡片上点胶囊:头衔打开头衔弹窗,套装 / 系列打开套装弹窗 */
function titlesOpenChip(chip) {
  document.getElementById('titles-set-pop').hidden = true;
  if (chip.dataset.set) titlesOpenSet('', chip.dataset.set);
  else titlesOpenTitle(chip.dataset.title, false);
}

async function titlesOnListClick(ev) {
  const who = ev.target.closest('.titles-name-pop');
  if (who) {
    titlesPopOpenid(ev, who.closest('.titles-card').dataset.openid);
    return;
  }
  const chip = ev.target.closest('.titles-chip.clickable');
  if (chip) {
    titlesOpenChip(chip);
    return;
  }
  const btn = ev.target.closest('[data-act]');
  if (!btn || btn.disabled) return;
  const openid = btn.closest('.titles-card').dataset.openid;
  switch (btn.dataset.act) {
    case 'edit':
      titlesStartEdit(titlesFindPlayer(openid));
      break;
    case 'delete':
      await titlesDelete(openid, btn);
      break;
  }
}

/* ──── 批量授予弹窗:搜索头衔库 / 限定库,多选头衔或整套套装;连续搜索、选中多位玩家 ──── */

function titlesOpenGrant() {
  titlesHideResults();
  titlesShowMsg('');
  titlesGrant = {picks: [], tq: '', tsearching: false, toptions: [], q: '', results: [], players: [], msg: null};
  titlesRenderGrant();
  const first = document.querySelector('#titles-grant .titles-grant-tq');
  if (first) first.focus();
}

async function titlesCloseGrant() {
  if (titlesGrant && (titlesGrant.picks.length || titlesGrant.players.length) &&
      !await dashConfirm('已选的头衔与玩家还没有授予，确定关闭？', {level: 'warn', okText: '关闭'})) return;
  titlesGrant = null;
  titlesRenderGrant();
}

function titlesGrantKey(o) {
  return o.set ? 'set:' + o.set.name : 'title:' + o.title.name;
}

/* 所选涉及的全部头衔名(套装展开成员):玩家都持有才算已持有 */
function titlesGrantNames() {
  return new Set(titlesGrant.picks.flatMap(o => o.set ? o.set.titles : [o.title.name]));
}

function titlesRenderGrant() {
  const backdrop = document.getElementById('titles-grant-backdrop');
  const box = document.getElementById('titles-grant');
  const g = titlesGrant;
  backdrop.hidden = !g;
  if (!g) {
    box.innerHTML = '';
    return;
  }
  const msg = g.msg || ['', 'info'];
  box.innerHTML =
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">批量授予头衔</span>' +
      '<button class="titles-modal-close" type="button" data-act="grant-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<div class="titles-grant-sec">' +
        '<div class="titles-grant-label">头衔<span class="titles-grant-count titles-grant-tcount"></span></div>' +
        '<div class="titles-grant-picks"></div>' +
        '<div class="titles-grant-tsearch">' +
          '<span class="titles-search-wrap"><svg class="ui-icon btn-icon"><use href="#i-search"/></svg><input type="text" class="titles-grant-tq" placeholder="搜索头衔名，点选可多选；限定头衔需先在限定库新建" autocomplete="off" spellcheck="false" value="' + escapeHtml(g.tq) + '"></span>' +
          '<div class="titles-edit-results titles-grant-tresults" hidden></div>' +
        '</div>' +
      '</div>' +
      '<div class="titles-grant-sec">' +
        '<div class="titles-grant-label">玩家<span class="titles-grant-count titles-grant-pcount"></span></div>' +
        '<div class="titles-grant-row">' +
          '<input type="text" class="titles-grant-q" placeholder="输入昵称或 OpenID 搜索玩家" autocomplete="off" spellcheck="false" value="' + escapeHtml(g.q) + '">' +
          '<button class="dash-btn dash-btn-small" type="button" data-act="grant-search"><svg class="ui-icon btn-icon"><use href="#i-search"/></svg><span class="btn-label">搜索</span></button>' +
        '</div>' +
        '<div class="titles-grant-results"></div>' +
        '<div class="titles-grant-players"></div>' +
      '</div>' +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="grant-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="grant-save"><svg class="ui-icon btn-icon"><use href="#i-check"/></svg><span class="btn-label">授予</span></button>' +
    '</div>';
  titlesRenderGrantPicks();
  titlesRenderGrantOptions();
  titlesRenderGrantPlayers();
}

/* 已选的头衔排成胶囊,点一下移除 */
function titlesRenderGrantPicks() {
  const g = titlesGrant;
  const box = document.getElementById('titles-grant');
  if (!g || !box.firstChild) return;
  box.querySelector('.titles-grant-picks').innerHTML = g.picks.length
    ? g.picks.map((o, i) => titlesOptionChip(o, 'data-act="grant-title-remove" data-idx="' + i + '" title="点击移除"', ' titles-grant-pick', '<svg class="ui-icon"><use href="#i-x"/></svg>')).join('')
    : '<div class="titles-hint">还没有选择头衔：在下方搜索头衔库或限定库，可以连续点选多个</div>';
  box.querySelector('.titles-grant-tcount').textContent = g.picks.length ? '已选 ' + g.picks.length + ' 个' : '';
}

/* 搜索候选浮在搜索框下方,输入框有焦点时才显示;已选的描边,再点一下取消 */
function titlesRenderGrantOptions() {
  const g = titlesGrant;
  const box = document.querySelector('#titles-grant .titles-grant-tresults');
  if (!g || !box) return;
  g.toptions = g.tsearching ? titlesSearchOptions(g.tq, () => false) : [];
  box.hidden = !g.tsearching;
  const chosen = new Set(g.picks.map(titlesGrantKey));
  box.innerHTML = g.toptions.length
    ? g.toptions.map((o, i) => titlesOptionChip(o, 'data-act="grant-title-pick" data-idx="' + i + '"', chosen.has(titlesGrantKey(o)) ? ' selected' : '')).join('')
    : '<div class="titles-hint">' + (g.tq.trim() ? '没有匹配的头衔；限定头衔需先在限定库新建' : '头衔库和限定库里还没有头衔') + '</div>';
}

function titlesGrantTogglePick(o) {
  const g = titlesGrant;
  const key = titlesGrantKey(o);
  const i = g.picks.findIndex(p => titlesGrantKey(p) === key);
  if (i >= 0) g.picks.splice(i, 1);
  else g.picks.push(o);
  titlesEditMsg('#titles-grant', g, '', 'info');
  titlesRenderGrantPicks();
  titlesRenderGrantOptions();
  titlesRenderGrantPlayers();
}

/* 点搜索框与候选以外的地方收起候选 */
function titlesHideGrantOptions() {
  const g = titlesGrant;
  if (!g || !g.tsearching) return;
  g.tsearching = false;
  titlesRenderGrantOptions();
}

/* 搜索结果点一下选中 / 取消;已选的玩家排在下方,所选头衔都已持有的标出来(授予时跳过) */
function titlesRenderGrantPlayers() {
  const g = titlesGrant;
  const box = document.getElementById('titles-grant');
  if (!g || !box.firstChild) return;
  const names = titlesGrantNames();
  const holds = openid => {
    const have = new Set(((titlesFindPlayer(openid) || {}).titles || []).map(x => x.name));
    return names.size > 0 && [...names].every(n => have.has(n));
  };
  const chosen = new Set(g.players.map(p => p.openid));
  const avatar = u => u.avatar ? '<img class="titles-avatar" src="' + escapeHtml(u.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="titles-avatar"></div>';
  const name = u => u.name ? escapeHtml(u.name) : '<span class="titles-noname">昵称未知</span>';
  box.querySelector('.titles-grant-results').innerHTML = g.results.map((u, i) =>
    '<button type="button" class="titles-add-result' + (chosen.has(u.openid) ? ' chosen' : '') + '" data-act="grant-pick" data-idx="' + i + '">' + avatar(u) +
      '<span class="titles-who"><span class="titles-name">' + name(u) + '</span><span class="titles-openid dash-mono">' + escapeHtml(u.openid) + '</span></span>' +
      (chosen.has(u.openid) ? '<span class="titles-tag-exists">已选</span>' : '') +
    '</button>').join('');
  box.querySelector('.titles-grant-players').innerHTML = g.players.length
    ? g.players.map((p, i) => '<span class="titles-grant-player' + (holds(p.openid) ? ' held' : '') + '" title="' + escapeHtml(p.openid) + '">' + avatar(p) +
        '<span class="titles-grant-who">' + name(p) + '</span>' + (holds(p.openid) ? '<span class="titles-grant-held">已持有</span>' : '') +
        '<button type="button" class="titles-grant-remove" data-act="grant-remove" data-idx="' + i + '" title="移除"><svg class="ui-icon"><use href="#i-x"/></svg></button></span>').join('')
    : '<div class="titles-hint">还没有选择玩家：搜索昵称或输入 OpenID，可以连续搜索、选择多位玩家</div>';
  const held = g.players.filter(p => holds(p.openid)).length;
  box.querySelector('.titles-grant-pcount').textContent = g.players.length ? '已选 ' + g.players.length + ' 人' + (held ? '，其中 ' + held + ' 人已持有' : '') : '';
}

function titlesGrantAdd(u) {
  const g = titlesGrant;
  if (!g.players.some(p => p.openid === u.openid)) g.players.push({openid: u.openid, name: u.name || '', avatar: u.avatar || ''});
}

/* 同「添加玩家」:32 位 OpenID 直接加入已选,其余按昵称搜索后在结果里点选 */
async function titlesGrantSearch(btn) {
  const g = titlesGrant;
  const value = g.q.trim();
  if (!value) {
    titlesEditMsg('#titles-grant', g, '请输入玩家昵称或 OpenID', 'err');
    return;
  }
  setBtnBusy(btn, '搜索中……');
  try {
    const qs = TOKEN_QS + (TOKEN_QS ? '&' : '?');
    const byId = OPENID_RE.test(value);
    const r = await fetch(byId ? TITLES_LOOKUP_ROUTE + qs + 'openid=' + encodeURIComponent(value) : TITLES_SEARCH_ROUTE + qs + 'q=' + encodeURIComponent(value));
    const d = await r.json();
    if (titlesGrant !== g) return;
    if (!d.success) {
      titlesEditMsg('#titles-grant', g, d.message || '搜索失败', 'err');
    } else if (byId) {
      titlesGrantAdd(d);
      g.q = '';
      document.querySelector('#titles-grant .titles-grant-q').value = '';
      titlesEditMsg('#titles-grant', g, d.name ? '' : '用户数据库里不存在此 OpenID，请确认是否正确', d.name ? 'info' : 'warn');
      titlesRenderGrantPlayers();
    } else if (!d.results.length) {
      titlesEditMsg('#titles-grant', g, '没有找到昵称匹配的玩家', 'err');
    } else {
      g.results = d.results;
      titlesEditMsg('#titles-grant', g, '', 'info');
      titlesRenderGrantPlayers();
    }
  } catch (err) {
    titlesEditMsg('#titles-grant', g, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesGrantSave(btn) {
  const g = titlesGrant;
  if (!g.picks.length) {
    titlesEditMsg('#titles-grant', g, '请先选择头衔或套装', 'err');
    return;
  }
  if (!g.players.length) {
    titlesEditMsg('#titles-grant', g, '请至少选择一位玩家', 'err');
    return;
  }
  setBtnBusy(btn, '授予中……');
  try {
    const data = await titlesPost(TITLES_GRANT_ROUTE, {openids: g.players.map(p => p.openid), titles: g.picks.map(o => o.set ? {set: o.set.name} : {name: o.title.name})});
    if (data.success) {
      titlesGrant = null;
      titlesApplyData(data);
      titlesShowMsg(data.message, data.granted ? 'ok' : 'info');
    } else {
      titlesEditMsg('#titles-grant', g, data.message || '授予失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-grant', g, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnGrantClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const g = titlesGrant;
  if (!btn || btn.disabled || !g) return;
  switch (btn.dataset.act) {
    case 'grant-search':
      await titlesGrantSearch(btn);
      break;
    case 'grant-pick': {
      const u = g.results[+btn.dataset.idx];
      const i = g.players.findIndex(p => p.openid === u.openid);
      if (i >= 0) g.players.splice(i, 1);
      else titlesGrantAdd(u);
      titlesRenderGrantPlayers();
      break;
    }
    case 'grant-remove':
      g.players.splice(+btn.dataset.idx, 1);
      titlesRenderGrantPlayers();
      break;
    case 'grant-title-pick': {
      const o = g.toptions[+btn.dataset.idx];
      if (o) titlesGrantTogglePick(o);
      const input = document.querySelector('#titles-grant .titles-grant-tq');
      if (input) input.focus();
      break;
    }
    case 'grant-title-remove':
      g.picks.splice(+btn.dataset.idx, 1);
      titlesRenderGrantPicks();
      titlesRenderGrantOptions();
      titlesRenderGrantPlayers();
      break;
    case 'grant-cancel':
      await titlesCloseGrant();
      break;
    case 'grant-save':
      await titlesGrantSave(btn);
      break;
  }
}

function titlesOnGrantInput(ev) {
  const g = titlesGrant;
  const t = ev.target;
  if (!g) return;
  if (t.classList.contains('titles-grant-q')) {
    g.q = t.value;
  } else if (t.classList.contains('titles-grant-tq')) {
    g.tq = t.value;
    g.tsearching = true;
    titlesRenderGrantOptions();
  }
}

/* 头衔搜索框拿到焦点就列出候选 */
function titlesOnGrantFocus(ev) {
  const g = titlesGrant;
  if (!g || !ev.target.classList.contains('titles-grant-tq')) return;
  g.tsearching = true;
  titlesRenderGrantOptions();
}

/* 玩家搜索框回车搜索;头衔搜索框回车选中第一个还没选的候选 */
function titlesOnGrantKey(ev) {
  const g = titlesGrant;
  if (!g || ev.key !== 'Enter') return;
  if (ev.target.classList.contains('titles-grant-q')) {
    titlesGrantSearch(document.querySelector('#titles-grant [data-act="grant-search"]'));
  } else if (ev.target.classList.contains('titles-grant-tq')) {
    ev.preventDefault();
    const chosen = new Set(g.picks.map(titlesGrantKey));
    const o = g.toptions.find(x => !chosen.has(titlesGrantKey(x)));
    if (o) titlesGrantTogglePick(o);
  }
}

/* ──── 套装与系列:头衔库里点胶囊编辑,头衔库右侧按钮新建;整组放在头衔库或限定库,成员从所选的库里挑同色同分类的,一个头衔只属于一个套装 / 系列 ──── */

function titlesOpenSet(kind, orig) {
  const s = orig ? (titlesData.sets || []).find(x => x.name === orig) : null;
  titlesSetEdit = s ? {orig: s.name, kind: s.kind, name: s.name, titles: s.titles.slice(), limited: s.limited, seen: new Set(s.titles), dirty: false, msg: null}
                    : {orig: '', kind, name: '', titles: [], limited: false, seen: new Set(), dirty: false, msg: null};
  titlesRenderSet();
  const input = document.querySelector('#titles-set .titles-set-input');
  if (input) input.focus();
}

async function titlesCloseSet() {
  if (titlesSetEdit && titlesSetEdit.dirty &&
      !await dashConfirm('正在编辑的' + TITLES_SET_KINDS[titlesSetEdit.kind] + '还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesSetEdit = null;
  titlesRenderSet();
}

/* 上方选整组放进哪个库;下面按分类分组列出这个库的头衔(不同颜色同在一组)与选过的另一个库的头衔(保存时一起移过来),点选成员:已在别的套装 / 系列里的、与已选头衔不同色或不同分类的变灰不能选 */
function titlesRenderSet() {
  const backdrop = document.getElementById('titles-set-backdrop');
  const box = document.getElementById('titles-set');
  const e = titlesSetEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const label = TITLES_SET_KINDS[e.kind];
  const owner = {};
  for (const s of titlesData.sets || []) if (s.name !== e.orig) for (const t of s.titles) owner[t] = s.name;
  const all = titlesBySortKey((titlesData.library || []).concat(titlesData.limited || []));
  const lim = new Set((titlesData.limited || []).map(t => t.name));
  const away = name => lim.has(name) !== e.limited;
  const first = all.find(t => e.titles.includes(t.name));
  const moving = e.titles.filter(away).length;
  const picks = titlesGather(all.filter(t => !away(t.name) || e.seen.has(t.name)), t => t.category).map(ts => '<div class="titles-pick-group"><div class="titles-pick-label">' + escapeHtml(titlesCategory(ts[0].category)) + '</div><div class="titles-pick-list">' +
    ts.map(t => {
      const on = e.titles.includes(t.name);
      const why = owner[t.name] ? '已在「' + owner[t.name] + '」里' : (!on && first && (t.color !== first.color || t.category !== first.category)) ? '须与已选的头衔同色同分类' : '';
      return '<button type="button" class="titles-pick' + (on ? ' on' : '') + (lim.has(t.name) ? ' custom' : '') + '" data-act="set-pick" data-name="' + escapeHtml(t.name) + '" style="--c:' + escapeHtml(titlesColor(t.color).hex) + '"' +
        (why ? ' disabled title="' + escapeHtml(why) + '"' : '') + '>' + (on ? '<svg class="ui-icon titles-chip-icon"><use href="#i-check"/></svg>' : '') + escapeHtml(t.name) + '</button>';
    }).join('') + '</div></div>').join('');
  const kind = (k, text) => '<label class="titles-eq"><input type="radio" name="titles-set-kind" value="' + k + '"' + (e.kind === k ? ' checked' : '') + '><span>' + text + '</span></label>';
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box,
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">' + (e.orig ? '编辑' : e.limited ? '创建限定' : '创建') + label + '</span>' +
      '<button class="titles-modal-close" type="button" data-act="set-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      titlesKindRow('set-lib', e.limited, label) +
      '<div class="titles-grant-row">' +
        '<input type="text" class="titles-set-input" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="' + label + '名称" autocomplete="off" spellcheck="false" value="' + escapeHtml(e.name) + '">' +
        kind('set', '套装') + kind('series', '系列') +
      '</div>' +
      '<p class="titles-hint">套装整套获得和增删，系列头衔各自获得。已选 <b>' + e.titles.length + '</b> 个，至少两个' + (moving ? '；保存后 <b>' + moving + '</b> 个' + titlesMoveLabel(!e.limited) : '') + '。</p>' +
      (picks || '<div class="titles-hint">' + (e.limited ? '限定库是空的，先新增限定头衔' : '头衔库是空的，先在头衔库里新增头衔') + '</div>') +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      (e.orig ? '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="set-del"><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">删除</span></button>' : '') +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="set-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="set-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.titles-modal-body');
}

/* 整份提交:编辑的那项原位替换,新建的接在最后,删除的去掉,其余的不带 limited、留在原来的库;成员按头衔库、限定库的顺序存 */
async function titlesPostSets(rows, btn, busy, okMsg) {
  const e = titlesSetEdit;
  setBtnBusy(btn, busy);
  try {
    const data = await titlesPost(TITLES_SETS_ROUTE, {sets: rows});
    if (data.success) {
      titlesSetEdit = null;
      titlesApplyData(data);
      titlesShowMsg(okMsg, 'ok');
      titlesRefreshShop();
    } else {
      titlesEditMsg('#titles-set', e, data.message || '保存失败', 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-set', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

function titlesSetRows(except) {
  return (titlesData.sets || []).filter(s => s.name !== except).map(s => ({orig: s.name, name: s.name, kind: s.kind, titles: s.titles}));
}

/* 改了套装成员时,持有整套的玩家会跟着同步(后端处理),保存前先说明 */
async function titlesSaveSet(btn) {
  const e = titlesSetEdit;
  const name = e.name.trim();
  if (!name) {
    titlesEditMsg('#titles-set', e, '请填写名称', 'err');
    return;
  }
  if (e.titles.length < 2) {
    titlesEditMsg('#titles-set', e, '至少选择两个头衔', 'err');
    return;
  }
  const idx = new Map((titlesData.library || []).concat(titlesData.limited || []).map((t, i) => [t.name, i]));
  const row = {orig: e.orig, name, kind: e.kind, titles: e.titles.slice().sort((a, b) => idx.get(a) - idx.get(b)), limited: e.limited};
  const old = e.orig ? (titlesData.sets || []).find(s => s.name === e.orig) : null;
  if (old && old.kind === 'set' && e.kind === 'set' && (old.titles.length !== row.titles.length || old.titles.some(t => !row.titles.includes(t)))) {
    const n = titlesGroupHolders(old);
    if (n && !await dashConfirm('有 ' + n + ' 位玩家持有整套「' + old.name + '」，修改成员会同步给他们：新加的头衔按各自的套数发放，移出的头衔从他们那里收回（装备的会卸下）。\n\n确定保存？', {level: 'warn', okText: '保存'})) return;
  }
  const rows = e.orig ? (titlesData.sets || []).map(s => s.name === e.orig ? row : {orig: s.name, name: s.name, kind: s.kind, titles: s.titles}) : titlesSetRows('').concat([row]);
  await titlesPostSets(rows, btn, '保存中……', TITLES_SET_KINDS[e.kind] + '「' + name + '」已保存');
}

async function titlesDeleteSet(btn) {
  const s = (titlesData.sets || []).find(x => x.name === titlesSetEdit.orig);
  if (!s) return;
  const label = TITLES_SET_KINDS[s.kind];
  if (!await dashConfirm('确定删除' + label + '「' + s.name + '」？\n\n' + (s.limited ? '限定库' : '头衔库') + '里的头衔和玩家已持有的头衔都会保留，不再算作一个' + label + '。', {level: 'danger', okText: '删除'})) return;
  await titlesPostSets(titlesSetRows(s.name), btn, '删除中……', label + '「' + s.name + '」已删除');
}

async function titlesOnSetClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesSetEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'set-pick': {
      const name = btn.dataset.name;
      const i = e.titles.indexOf(name);
      if (i >= 0) e.titles.splice(i, 1);
      else e.titles.push(name);
      e.seen.add(name);
      e.dirty = true;
      titlesRenderSet();
      break;
    }
    case 'set-lib':
      e.limited = btn.dataset.limited === '1';
      e.dirty = true;
      titlesRenderSet();
      break;
    case 'set-del':
      await titlesDeleteSet(btn);
      break;
    case 'set-cancel':
      await titlesCloseSet();
      break;
    case 'set-save':
      await titlesSaveSet(btn);
      break;
  }
}

function titlesOnSetInput(ev) {
  const e = titlesSetEdit;
  if (!e || !ev.target.classList.contains('titles-set-input')) return;
  e.name = ev.target.value;
  e.dirty = true;
}

function titlesOnSetChange(ev) {
  const e = titlesSetEdit;
  if (!e || ev.target.name !== 'titles-set-kind') return;
  e.kind = ev.target.value;
  e.dirty = true;
  titlesRenderSet();
}

/* ──── 获取配置:标题旁常驻摘要 + 编辑弹窗(通用配置 / 头衔获取 / 头衔包获取三栏,一起保存) ──── */

/* 去掉小数末尾多余的 0:2.50 → 2.5 */
function titlesNum(v) {
  return String(+(+v).toFixed(4));
}

function titlesRenderDrawSummary() {
  const d = titlesData.draw;
  const item = (cls, text) => '<span class="titles-draw-sum ' + cls + '">' + escapeHtml(text) + '</span>';
  const part = (label, p, tail) => item(p.enabled ? 'on' : 'off', label + ' ' + (p.enabled ? titlesNum(p.chance) + '% · ' + (p.daily_limit === null ? '不限次数' : '每日 ' + p.daily_limit + ' 次') + tail : '已关闭'));
  document.getElementById('titles-draw-summary').innerHTML =
    part('头衔', d, d.repeat ? ' · 可重复' : ' · 不重复') + part('头衔包', d.pack, '') + item('', d.groups.length + ' 个群');
}

function titlesOpenDraw() {
  const d = titlesData.draw;
  /* 不限次数时次数框里留 3,取消不限后接着用 */
  const rate = p => ({enabled: p.enabled, daily_limit: String(p.daily_limit === null ? 3 : p.daily_limit), unlimited: p.daily_limit === null, chance: titlesNum(p.chance)});
  titlesDrawEdit = Object.assign(rate(d), {
    repeat: d.repeat, event_chance: titlesNum(d.event_chance), colors: d.colors.map(c => ({color: c.color, percent: titlesNum(c.percent)})),
    pack: Object.assign(rate(d.pack), {kind: d.pack.kind, value: d.pack.value, name: d.pack.name}),
    groups: d.groups.map(g => d.group_notes[g] ? g + ' #' + d.group_notes[g] : g).join('\n'), dirty: false, msg: null,
  });
  titlesRenderDraw();
}

async function titlesCloseDraw() {
  if (titlesDrawEdit && titlesDrawEdit.dirty &&
      !await dashConfirm('获取配置还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesDrawEdit = null;
  titlesRenderDraw();
}

function titlesDrawTotal(e) {
  return e.colors.reduce((s, c) => s + (Number(c.percent) || 0), 0);
}

function titlesDrawGroups(e) {
  return e.groups.split('\n').map(s => s.trim()).filter(Boolean);
}

/* 头衔包的默认名(同后端) */
function titlesPackName(kind, value) {
  return value ? value + (kind === 'color' ? '色头衔包' : '头衔包') : '';
}

/* 可选的头衔包,分组同商店:头衔库里有头衔的分类、颜色,以及只有限定头衔的分类,空的组不显示;已选的不在其中时让人重新选 */
function titlesPackSelect(p) {
  const lib = titlesData.library || [];
  const lim = titlesData.limited || [];
  const cats = (titlesData.categories || []).map(c => c.name);
  const inLib = n => lib.some(t => t.category === n);
  const groups = [
    ['分类头衔包', 'category', cats.filter(inLib)],
    ['颜色头衔包', 'color', (titlesData.colors || []).map(c => c.name).filter(n => lib.some(t => t.color === n))],
    ['限定头衔包', 'category', cats.filter(n => !inLib(n) && lim.some(t => t.category === n))],
  ].filter(([, , names]) => names.length);
  const known = groups.some(([, kind, names]) => kind === p.kind && names.includes(p.value));
  return '<select class="titles-plain-select titles-draw-pack" aria-label="头衔包">' +
    (known ? '' : '<option value="" selected disabled>' + (p.value ? '「' + escapeHtml(p.value) + '」没有头衔，请重新选择' : '请选择头衔包') + '</option>') +
    groups.map(([label, kind, names]) => '<optgroup label="' + label + '">' + names.map(n => '<option value="' + escapeHtml(kind + ':' + n) + '"' + (p.kind === kind && p.value === n ? ' selected' : '') + '>' +
      escapeHtml(titlesPackName(kind, n)) + '</option>').join('') + '</optgroup>').join('') + '</select>';
}

/* 选的头衔包按草稿里的颜色概率开不开得出头衔(同后端) */
function titlesPackUsable(e) {
  const p = e.pack;
  const lib = (titlesData.library || []).filter(t => t[p.kind] === p.value);
  if (p.kind === 'color') return lib.length > 0;
  return lib.length ? lib.some(t => e.colors.some(c => c.color === t.color)) : (titlesData.limited || []).some(t => t.category === p.value);
}

/* 栏目上的状态与群数、颜色合计、头衔包提示就地改,不重绘(重绘会让输入框丢焦点) */
function titlesUpdateDrawStat() {
  const e = titlesDrawEdit;
  const box = document.getElementById('titles-draw');
  const total = box.querySelector('.titles-draw-total');
  if (!e || !total) return;
  const t = titlesDrawTotal(e);
  total.textContent = '合计 ' + titlesNum(t) + '%';
  total.classList.toggle('bad', Math.abs(t - 100) > 1e-6);
  box.querySelector('[data-tab="common"] .titles-draw-badge').textContent = titlesDrawGroups(e).length + ' 个群';
  for (const [tab, p] of [['title', e], ['pack', e.pack]]) {
    const badge = box.querySelector('[data-tab="' + tab + '"] .titles-draw-badge');
    badge.textContent = p.enabled ? '已开启' : '已关闭';
    badge.classList.toggle('on', p.enabled);
  }
  box.querySelector('.titles-draw-pack-name').placeholder = titlesPackName(e.pack.kind, e.pack.value) || '头衔包名称';
  box.querySelector('.titles-draw-pack-msg').innerHTML = e.pack.value && !titlesPackUsable(e) ? statusHtml('按当前颜色概率没有可获得的头衔', 'warn') : '';
}

/* 换到另一栏时回到顶部;重绘时停在原来的位置 */
function titlesShowDrawTab(tab) {
  const box = document.getElementById('titles-draw');
  if (tab !== titlesDrawTab) box.querySelector('.titles-modal-body').scrollTop = 0;
  titlesDrawTab = tab;
  for (const b of box.querySelectorAll('.titles-draw-tab')) {
    b.classList.toggle('active', b.dataset.tab === tab);
    b.setAttribute('aria-selected', String(b.dataset.tab === tab));
  }
  for (const p of box.querySelectorAll('.titles-draw-pane')) p.classList.toggle('off', p.dataset.pane !== tab);
}

function titlesRenderDraw() {
  const backdrop = document.getElementById('titles-draw-backdrop');
  const box = document.getElementById('titles-draw');
  const e = titlesDrawEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const field = (label, hint, control, opts) => '<div class="pcfg-field' + (opts && opts.wide ? ' titles-draw-wide' : '') + '"><div class="pcfg-head"><span class="pcfg-label"><span class="pcfg-label-text">' + label + '</span></span>' +
    (opts && opts.head ? opts.head : '') + '</div>' + control + '<p class="pcfg-hint">' + hint + '</p></div>';
  /* scope:title 是头衔获取,pack 是头衔包获取,输入时据此找到草稿里的那一份 */
  const num = (scope, key, step, min, max, unit) => {
    const p = scope === 'pack' ? e.pack : e;
    return '<span class="titles-draw-numwrap"><input type="number" class="pcfg-input titles-draw-num" data-scope="' + scope + '" data-key="' + key + '" min="' + min + '" max="' + escapeHtml(String(max)) + '" step="' + step + '" value="' + escapeHtml(p[key]) + '"' +
      (key === 'daily_limit' && p.unlimited ? ' disabled' : '') + '><span class="titles-draw-unit">' + unit + '</span></span>';
  };
  const check = (scope, key, cls, attrs) => '<input type="checkbox" class="' + cls + '" data-scope="' + scope + '" data-key="' + key + '"' + ((scope === 'pack' ? e.pack : e)[key] ? ' checked' : '') + (attrs || '') + '>';
  const enable = (scope, label, hint) => field('启用' + label, hint, '', {wide: true, head: check(scope, 'enabled', 'pcfg-switch titles-draw-check', ' aria-label="启用' + label + '"')});
  const limit = (scope, hint) => field('每日获取次数上限', hint, '<div class="titles-draw-limit">' + num(scope, 'daily_limit', 1, 1, titlesData.draw_limit_max, '次') +
    '<label class="titles-eq">' + check(scope, 'unlimited', 'titles-draw-check') + '不限次数</label></div>');
  const tab = id => '<button type="button" class="titles-draw-tab" role="tab" data-act="draw-tab" data-tab="' + id + '"><span>' + TITLES_DRAW_TABS[id] + '</span><span class="titles-draw-badge"></span></button>';
  const pane = (id, html) => '<div class="pcfg-form titles-draw-pane" role="tabpanel" data-pane="' + id + '">' + html + '</div>';
  const rows = e.colors.map((c, i) => '<div class="titles-draw-color" data-row="' + i + '">' + titlesSelect('color', 'titles-draw-pick', c.color) +
    '<span class="titles-draw-numwrap"><input type="number" class="pcfg-input titles-draw-pct" min="0" max="100" step="0.1" value="' + escapeHtml(c.percent) + '"><span class="titles-draw-unit">%</span></span>' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="draw-color-del"' + (e.colors.length <= 1 ? ' disabled title="至少保留一个颜色"' : '') + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">删除</span></button></div>').join('');
  const free = (titlesData.colors || []).some(c => !e.colors.some(x => x.color === c.name));
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box,
    '<div class="titles-modal-head titles-draw-head"><div class="titles-grant-head"><span class="titles-grant-heading">获取配置</span>' +
      '<button class="titles-modal-close" type="button" data-act="draw-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
      '<div class="titles-draw-tabs" role="tablist">' + Object.keys(TITLES_DRAW_TABS).map(tab).join('') + '</div></div>' +
    '<div class="titles-modal-body"><div class="titles-draw-panes">' +
      pane('common',
        field('开放群聊', '头衔获取与头衔包获取共用。每行一个群 OpenID，行尾可用「空格 + #」添加注释；留空则所有群都不开放',
          '<textarea class="pcfg-input titles-draw-groups" rows="8" spellcheck="false" placeholder="每行一个群 OpenID">' + escapeHtml(e.groups) + '</textarea>', {wide: true})) +
      pane('title',
        enable('title', '头衔获取', '开启后，开放群聊里计分对局的第一名（包括并列）按概率获得头衔') +
        limit('title', '每人每天前几次计分胜利可以获取，按人数获取 1～3 次') +
        field('是否可重复', '开启后已获得的头衔累计数量；关闭后只获得还没有的头衔',
          '<div class="pcfg-mode titles-draw-mode" role="group" aria-label="是否可重复">' +
            '<button type="button" class="pcfg-mode-btn' + (e.repeat ? ' active' : '') + '" data-act="draw-repeat" data-repeat="1">可重复</button>' +
            '<button type="button" class="pcfg-mode-btn' + (e.repeat ? '' : ' active') + '" data-act="draw-repeat" data-repeat="0">不重复</button>' +
          '</div>') +
        field('头衔获取概率', '每次获取得到头衔的概率', num('title', 'chance', 0.1, 0, 100, '%')) +
        field('活动头衔概率', '获得头衔时从非长期分类中选取的概率，限定头衔不参与', num('title', 'event_chance', 1, 0, 100, '%')) +
        field('颜色概率', '获得头衔时按颜色决定稀有度；不重复模式全部都已获得的颜色概率按比例分给其他颜色。合计须为 100%',
          '<div class="titles-draw-colors">' + rows + '</div>', {wide: true, head: '<span class="titles-draw-total"></span>' +
            '<button class="dash-btn dash-btn-small titles-draw-color-add" type="button" data-act="draw-color-add"' + (free ? '' : ' disabled title="颜色都已列出"') + '><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">新增颜色</span></button>'})) +
      pane('pack',
        enable('pack', '头衔包获取', '开启后，开放群聊里计分对局的第一名（包括并列）每局额外获取 1 次，头衔获取次数用完后仍可参与') +
        field('头衔包', '获得后放进玩家背包，使用时开出头衔；名称留空用默认名，限定头衔包只开出该分类的限定头衔',
          '<div class="titles-draw-packrow">' + titlesPackSelect(e.pack) +
            '<input type="text" class="pcfg-input titles-draw-pack-name" maxlength="' + escapeHtml(String(titlesData.name_max)) + '" value="' + escapeHtml(e.pack.name) + '" autocomplete="off" aria-label="头衔包名称"></div>',
          {wide: true, head: '<span class="titles-draw-pack-msg dash-msg-warn"></span>'}) +
        limit('pack', '每人每天前几次计分胜利可以获取，与头衔获取分开计算') +
        field('头衔包获取概率', '每次获取得到头衔包的概率', num('pack', 'chance', 0.1, 0, 100, '%'))) +
    '</div></div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="draw-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="draw-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.titles-modal-body');
  titlesShowDrawTab(titlesDrawTab);
  titlesUpdateDrawStat();
}

async function titlesSaveDraw(btn) {
  const e = titlesDrawEdit;
  const num = v => String(v).trim() === '' ? NaN : Number(v);
  const rate = p => ({enabled: p.enabled, daily_limit: p.unlimited ? null : num(p.daily_limit), chance: num(p.chance)});
  const body = Object.assign(rate(e), {
    repeat: e.repeat, event_chance: num(e.event_chance), colors: e.colors.map(c => ({color: c.color, percent: num(c.percent)})),
    pack: Object.assign(rate(e.pack), {kind: e.pack.kind, value: e.pack.value, name: e.pack.name.trim()}), groups: titlesDrawGroups(e),
  });
  /* 出错的那一栏切到前面 */
  const fail = (tab, text) => {
    titlesShowDrawTab(tab);
    titlesEditMsg('#titles-draw', e, text, 'err');
  };
  const blank = list => list.some(v => v !== null && !Number.isFinite(v));
  if (blank([body.daily_limit, body.chance, body.event_chance].concat(body.colors.map(c => c.percent)))) {
    fail('title', '头衔获取还有没填的数值');
    return;
  }
  if (Math.abs(titlesDrawTotal(e) - 100) > 1e-6) {
    fail('title', '各颜色概率之和须为 100%，当前为 ' + titlesNum(titlesDrawTotal(e)) + '%');
    return;
  }
  if (blank([body.pack.daily_limit, body.pack.chance])) {
    fail('pack', '头衔包获取还有没填的数值');
    return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_DRAW_ROUTE, body);
    if (data.success) {
      titlesDrawEdit = null;
      titlesApplyData(data);
      titlesShowMsg(data.message, 'ok');
      titlesRefreshShop();
    } else {
      /* 原因里写了是哪一项,据此切到它所在的那一栏 */
      const text = data.message || '保存失败';
      const hit = [['头衔包', 'pack'], ['开放群聊', 'common'], ['头衔', 'title'], ['颜色', 'title']].find(x => text.includes(x[0]));
      fail(hit ? hit[1] : titlesDrawTab, text);
    }
  } catch (err) {
    titlesEditMsg('#titles-draw', e, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnDrawClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesDrawEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'draw-tab':
      titlesShowDrawTab(btn.dataset.tab);
      break;
    case 'draw-color-add': {
      const free = (titlesData.colors || []).find(c => !e.colors.some(x => x.color === c.name));
      if (free) e.colors.push({color: free.name, percent: ''});
      e.dirty = true;
      titlesRenderDraw();
      break;
    }
    case 'draw-color-del':
      e.colors.splice(+btn.closest('.titles-draw-color').dataset.row, 1);
      e.dirty = true;
      titlesRenderDraw();
      break;
    case 'draw-repeat':
      e.repeat = btn.dataset.repeat === '1';
      e.dirty = true;
      for (const b of btn.parentNode.children) b.classList.toggle('active', b === btn);
      break;
    case 'draw-cancel':
      await titlesCloseDraw();
      break;
    case 'draw-save':
      await titlesSaveDraw(btn);
      break;
  }
}

function titlesOnDrawInput(ev) {
  const e = titlesDrawEdit;
  const t = ev.target;
  if (!e) return;
  if (t.classList.contains('titles-draw-num')) (t.dataset.scope === 'pack' ? e.pack : e)[t.dataset.key] = t.value;
  else if (t.classList.contains('titles-draw-pct')) e.colors[+t.closest('.titles-draw-color').dataset.row].percent = t.value;
  else if (t.classList.contains('titles-draw-groups')) e.groups = t.value;
  else if (t.classList.contains('titles-draw-pack-name')) e.pack.name = t.value;
  else return;
  e.dirty = true;
  titlesUpdateDrawStat();
}

function titlesOnDrawChange(ev) {
  const e = titlesDrawEdit;
  const t = ev.target;
  if (!e) return;
  if (t.classList.contains('titles-draw-pick')) {
    e.colors[+t.closest('.titles-draw-color').dataset.row].color = t.value;
    t.style.setProperty('--c', titlesColor(t.value).hex);
  } else if (t.classList.contains('titles-draw-check')) {
    (t.dataset.scope === 'pack' ? e.pack : e)[t.dataset.key] = t.checked;
    if (t.dataset.key === 'unlimited') t.closest('.titles-draw-limit').querySelector('.titles-draw-num').disabled = t.checked;
  } else if (t.classList.contains('titles-draw-pack')) {
    const at = t.value.indexOf(':');
    Object.assign(e.pack, {kind: t.value.slice(0, at), value: t.value.slice(at + 1)});
  } else {
    return;
  }
  e.dirty = true;
  titlesUpdateDrawStat();
}

function titlesLoadInline() {
  try {
    titlesApplyData(JSON.parse(document.getElementById('titles-data').textContent));
  } catch (e) {
    console.warn('[titles] load failed:', e);
  }
}

window.addEventListener('DOMContentLoaded', () => {
  titlesLoadInline();
  const list = document.getElementById('titles-list');
  if (!list) return;
  list.addEventListener('click', titlesOnListClick);
  const modal = document.getElementById('titles-modal');
  modal.addEventListener('click', titlesOnModalClick);
  modal.addEventListener('input', titlesOnModalInput);
  modal.addEventListener('focusin', titlesOnModalFocus);
  modal.addEventListener('keydown', titlesOnModalKey);
  /* 点搜索框与结果以外的地方收起结果:按下时收起会让弹窗变矮、按钮移位,这一下就点不中;捕获阶段先收起,按钮照常响应 */
  modal.addEventListener('click', ev => {
    if (!ev.target.closest('.titles-edit-add')) titlesHideAddResults();
  }, true);
  const backdrop = document.getElementById('titles-modal-backdrop');
  /* 点弹窗外的遮罩 = 关闭(有未保存的修改先确认) */
  backdrop.addEventListener('mousedown', ev => {
    if (ev.target === backdrop) titlesCloseEditor();
  });
  const grant = document.getElementById('titles-grant');
  grant.addEventListener('click', titlesOnGrantClick);
  grant.addEventListener('input', titlesOnGrantInput);
  grant.addEventListener('focusin', titlesOnGrantFocus);
  grant.addEventListener('keydown', titlesOnGrantKey);
  grant.addEventListener('click', ev => {
    if (!ev.target.closest('.titles-grant-tsearch')) titlesHideGrantOptions();
  }, true);
  const grantBackdrop = document.getElementById('titles-grant-backdrop');
  grantBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === grantBackdrop) titlesCloseGrant();
  });
  document.getElementById('titles-grant-open').addEventListener('click', titlesOpenGrant);
  const title = document.getElementById('titles-title');
  title.addEventListener('click', titlesOnTitleClick);
  title.addEventListener('input', titlesOnTitleInput);
  title.addEventListener('change', titlesOnTitleChange);
  title.addEventListener('keydown', titlesOnTitleKey);
  const titleBackdrop = document.getElementById('titles-title-backdrop');
  titleBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === titleBackdrop) titlesCloseTitle();
  });
  const set = document.getElementById('titles-set');
  set.addEventListener('click', titlesOnSetClick);
  set.addEventListener('input', titlesOnSetInput);
  set.addEventListener('change', titlesOnSetChange);
  const setBackdrop = document.getElementById('titles-set-backdrop');
  setBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === setBackdrop) titlesCloseSet();
  });
  document.getElementById('titles-set-add').addEventListener('click', () => titlesOpenSet('set', ''));
  document.getElementById('titles-series-add').addEventListener('click', () => titlesOpenSet('series', ''));
  const draw = document.getElementById('titles-draw');
  draw.addEventListener('click', titlesOnDrawClick);
  draw.addEventListener('input', titlesOnDrawInput);
  draw.addEventListener('change', titlesOnDrawChange);
  const drawBackdrop = document.getElementById('titles-draw-backdrop');
  drawBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === drawBackdrop) titlesCloseDraw();
  });
  document.getElementById('titles-draw-open').addEventListener('click', titlesOpenDraw);
  /* Esc 关闭;公共确认框开着时归它处理。捕获阶段注册:main.js 的冒泡监听会先把确认框关掉,晚了就判断不出来 */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape') return;
    document.getElementById('titles-pop').hidden = true;
    document.getElementById('titles-set-pop').hidden = true;
    if (!document.getElementById('titles-add-results').hidden) titlesHideResults();
    if (!titlesEditing && !titlesGrant && !titlesSetEdit && !titlesDrawEdit && !titlesTitleEdit && !titlesPresetEdit && !titlesLibEdit) return;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden')) return;
    if (titlesEditing && titlesEditing.searching) titlesHideAddResults();
    else if (titlesPresetEdit) titlesClosePresetEditor();
    else if (titlesLibEdit) titlesCloseLibEdit();
    else if (titlesDrawEdit) titlesCloseDraw();
    else if (titlesTitleEdit) titlesCloseTitle();
    else if (titlesSetEdit) titlesCloseSet();
    else if (titlesGrant && titlesGrant.tsearching) titlesHideGrantOptions();
    else if (titlesGrant) titlesCloseGrant();
    else titlesCloseEditor();
  }, true);
  const preset = document.getElementById('titles-preset');
  preset.addEventListener('click', titlesOnPresetClick);
  preset.addEventListener('input', titlesOnPresetInput);
  sortableRows(preset, '.titles-modal-body', order => {
    titlesPresetEdit.rows = order.map(i => titlesPresetEdit.rows[i]);
    titlesPresetEdit.dirty = true;
    titlesRenderPresetEditor();
  });
  const presetBackdrop = document.getElementById('titles-preset-backdrop');
  presetBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === presetBackdrop) titlesClosePresetEditor();
  });
  const libEdit = document.getElementById('titles-libedit');
  libEdit.addEventListener('click', titlesOnLibEditClick);
  libEdit.addEventListener('input', titlesOnLibEditInput);
  libEdit.addEventListener('change', titlesOnLibEditChange);
  sortableRows(libEdit, '.titles-modal-body', order => {
    titlesLibEdit.rows = order.map(i => titlesLibEdit.rows[i]);
    titlesLibEdit.dirty = true;
    titlesRenderLibEdit();
  });
  const libEditBackdrop = document.getElementById('titles-libedit-backdrop');
  libEditBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === libEditBackdrop) titlesCloseLibEdit();
  });
  document.getElementById('titles-lib-batch').addEventListener('click', () => titlesOpenLibEdit(false));
  document.getElementById('titles-limited-batch').addEventListener('click', () => titlesOpenLibEdit(true));
  for (const kind of Object.keys(TITLES_PRESETS)) {
    document.getElementById('titles-' + kind + '-chips').addEventListener('click', ev => titlesOnChipClick(kind, ev));
    document.getElementById('titles-' + kind + '-edit').addEventListener('click', () => titlesOpenPresetEditor(kind));
  }
  document.getElementById('titles-lib-toggle').addEventListener('click', () => {
    titlesLibOpen = !titlesLibOpen;
    titlesRenderLibrary();
  });
  document.getElementById('titles-lib-body').addEventListener('click', ev => {
    const chip = ev.target.closest('.titles-chip.clickable');
    if (chip) titlesOpenChip(chip);
  });
  document.getElementById('titles-lib-add').addEventListener('click', () => titlesOpenTitle('', false));
  document.getElementById('titles-limited-add').addEventListener('click', () => titlesOpenTitle('', true));
  document.getElementById('titles-search').addEventListener('input', titlesRender);
  document.getElementById('titles-refresh').addEventListener('click', titlesRefresh);
  document.getElementById('titles-add').addEventListener('click', titlesAdd);
  const addInput = document.getElementById('titles-add-openid');
  addInput.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') titlesAdd();
  });
  addInput.addEventListener('input', titlesHideResults);
  document.getElementById('titles-add-results').addEventListener('click', titlesOnResultClick);
  /* 点搜索结果以外的地方收起结果 */
  document.addEventListener('mousedown', ev => {
    if (!ev.target.closest('.titles-add-wrap')) titlesHideResults();
  });
  /* 捕获阶段注册,别处 stopPropagation 也挡不住收起;点昵称或气泡本身不收,方便选中复制 */
  const pop = document.getElementById('titles-pop');
  document.addEventListener('click', ev => {
    if (!ev.target.closest('.titles-name-pop, #titles-pop')) pop.hidden = true;
  }, true);
  window.addEventListener('scroll', () => { pop.hidden = true; }, true);
  /* 套装 / 系列胶囊悬停浮出成员,移开就收;触屏点一下也会触发 mouseover */
  const setPop = document.getElementById('titles-set-pop');
  document.addEventListener('mouseover', ev => {
    const chip = ev.target.closest('.titles-group-chip');
    if (chip) titlesShowSetPop(chip);
    else setPop.hidden = true;
  });
  window.addEventListener('scroll', () => { setPop.hidden = true; }, true);
});
