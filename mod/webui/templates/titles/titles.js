/* ──── 头衔系统 tab ────
 * 读写都走真路由:保存 / 删除 / 刷新都回完整 payload,整块重绘。
 * 颜色、分类、头衔库在顶部编辑框里改,玩家在独立弹窗里查看与编辑,批量授予、套装与系列、抽取配置各有弹窗;草稿在 titlesPresetEdit / titlesLibEdit / titlesEditing / titlesGrant / titlesSetEdit / titlesDrawEdit 里,重绘不丢。
 * 筛选同操作审计:titlesFilter.color / .category 各是一个 Set<名字>,空集 = 不限;两者同时生效,作用于头衔库(含编辑中的)与玩家(拥有任一符合的头衔)。
 * 与头衔库同名的玩家头衔是库内头衔,其余是限定头衔(不进头衔库,只在玩家本人的头衔列表里出现)。排序一律先分类再颜色。
 * 套装 / 系列在头衔库与玩家卡片里各合成一个胶囊,悬停浮出成员;套装整套增删,系列成员各自持有。重复的头衔写数量。
 */

const TITLES_LIST_ROUTE = '__TITLES_LIST_ROUTE__';
const TITLES_LOOKUP_ROUTE = '__TITLES_LOOKUP_ROUTE__';
const TITLES_SEARCH_ROUTE = '__TITLES_SEARCH_ROUTE__';
const TITLES_SAVE_ROUTE = '__TITLES_SAVE_ROUTE__';
const TITLES_DELETE_ROUTE = '__TITLES_DELETE_ROUTE__';
const TITLES_COLORS_ROUTE = '__TITLES_COLORS_ROUTE__';
const TITLES_CATEGORIES_ROUTE = '__TITLES_CATEGORIES_ROUTE__';
const TITLES_LIBRARY_ROUTE = '__TITLES_LIBRARY_ROUTE__';
const TITLES_GRANT_ROUTE = '__TITLES_GRANT_ROUTE__';
const TITLES_SETS_ROUTE = '__TITLES_SETS_ROUTE__';
const TITLES_DRAW_ROUTE = '__TITLES_DRAW_ROUTE__';
const TITLES_SET_KINDS = {set: '套装', series: '系列'};
const TITLES_OPENID_RE = /^[0-9A-Za-z]{32}$/;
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
/* 弹窗里编辑中的玩家:{openid, name, avatar, isNew, rows, eq: 装备的那一行(null 不装备), eqName: 装备的套装成员, dirty, msg};null = 弹窗关闭。
 * rows 里头衔行是 {name, color, category, lib, count},整套持有的套装是一行 {set, members: [{name, color, category}], counts: {成员: 数量}, count, count0};数量存输入框原文 */
let titlesEditing = null;
/* 编辑中的颜色 / 分类表:{rows: [{orig, name, hex?}], dirty, msg};orig 是原来的名称,为空的行是新增;行序即排序 */
const titlesPresetEdit = {color: null, category: null};
/* 编辑中的头衔库:{rows: [{orig, name, color, category}], dirty, msg, shown};orig 为空的行是新增,shown 是筛选时显示的行(null = 全显示) */
let titlesLibEdit = null;
/* 批量授予弹窗:{mode: 'lib' | 'custom', pick: 头衔库下拉的值(头衔或套装), name / color / category: 限定头衔, q: 搜索框, results: 搜索结果, players: 已选玩家, msg};null = 弹窗关闭 */
let titlesGrant = null;
/* 套装 / 系列编辑弹窗:{orig, kind, name, titles: [头衔名], dirty, msg};orig 为空是新建;null = 弹窗关闭 */
let titlesSetEdit = null;
/* 抽取配置弹窗:{daily_limit, repeat, chance, event_chance, colors: [{color, percent}], groups, dirty, msg};数值与群列表存输入框原文,保存时再转;null = 弹窗关闭 */
let titlesDrawEdit = null;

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

/* 展示顺序(同「头衔 我的」与装备序号):限定在前(先分类再颜色),库内按头衔库的顺序 */
function titlesDisplayOrder(list) {
  const idx = titlesLibIndex();
  return titlesBySortKey(list.filter(t => !idx.has(t.name))).concat(list.filter(t => idx.has(t.name)).sort((a, b) => idx.get(a.name) - idx.get(b.name)));
}

/* 编辑弹窗加行后重排:限定行保持在前,库内行按头衔库的顺序,套装行排在它第一个成员的位置 */
function titlesSortRows(rows) {
  const idx = titlesLibIndex();
  const pos = r => { const n = r.set ? r.members[0].name : r.name; return idx.has(n) ? idx.get(n) : 1e9; };
  const lib = rows.filter(r => r.set || r.lib).sort((a, b) => pos(a) - pos(b));
  rows.splice(0, rows.length, ...rows.filter(r => !r.set && !r.lib), ...lib);
}

/* 颜色、分类两个筛选同时生效;空集 = 不限 */
function titlesMatches(t) {
  return (!titlesFilter.color.size || titlesFilter.color.has(t.color)) && (!titlesFilter.category.size || titlesFilter.category.has(t.category));
}

function titlesFiltering() {
  return titlesFilter.color.size > 0 || titlesFilter.category.size > 0;
}

/* 各颜色 / 分类被多少个头衔引用:头衔库每项一个 + 玩家的限定头衔(同后端),在用的不能删 */
function titlesUsage(field) {
  const usage = {};
  const idx = titlesLibIndex();
  for (const t of (titlesData && titlesData.library) || []) usage[t[field]] = (usage[t[field]] || 0) + 1;
  for (const p of (titlesData && titlesData.players) || []) {
    for (const t of p.titles) if (!idx.has(t.name)) usage[t[field]] = (usage[t[field]] || 0) + 1;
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

/* 头衔库下拉的选项(按头衔库顺序):套装整套一项,排在第一个成员的位置,其余头衔各一项;值是 JSON [类型, 名称],skip(类型, 名称) 为真的不列 */
function titlesPickOptions(skip, sel) {
  const groupOf = titlesGroupOf();
  const out = [], seen = new Set();
  for (const t of (titlesData && titlesData.library) || []) {
    const g = groupOf[t.name];
    const set = g && g.kind === 'set' ? g : null;
    if (set && seen.has(set.name)) continue;
    if (set) seen.add(set.name);
    const kind = set ? 'set' : 'title';
    const name = set ? set.name : t.name;
    if (skip(kind, name)) continue;
    const v = JSON.stringify([kind, name]);
    const text = set ? name + ' · 套装 ' + set.titles.length + ' 个 · ' + titlesCategory(set.category) : name + ' · ' + titlesCategory(t.category) + (g ? ' · ' + g.name : '');
    out.push('<option value="' + escapeHtml(v) + '" style="color:' + escapeHtml(titlesColor(t.color).hex) + '"' + (v === sel ? ' selected' : '') + '>' + escapeHtml(text) + '</option>');
  }
  return out;
}

/* 下拉选中的值 → {set, color} 或 {title, color};没选或已不存在返回 null */
function titlesPickItem(value) {
  let v = null;
  try {
    v = JSON.parse(value || 'null');
  } catch (err) {
    return null;
  }
  if (!Array.isArray(v)) return null;
  if (v[0] === 'set') {
    const s = ((titlesData && titlesData.sets) || []).find(x => x.kind === 'set' && x.name === v[1]);
    return s ? {set: s, color: s.color} : null;
  }
  const t = ((titlesData && titlesData.library) || []).find(x => x.name === v[1]);
  return t ? {title: t, color: t.color} : null;
}

function titlesShowMsg(text, kind) {
  const el = document.getElementById('titles-msg');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'titles-msg dash-msg-' + (kind || 'info');
}

/* 编辑框里的提示就地改,不重绘(重绘会让输入框丢焦点);sel 里有几处提示就改几处 */
function titlesEditMsg(sel, state, text, kind) {
  if (state) state.msg = [text, kind];
  for (const el of document.querySelectorAll(sel + ' .titles-edit-msg')) {
    el.textContent = text;
    el.className = 'titles-edit-msg dash-msg-' + kind;
  }
}

/* 有改动的几项 [样式, 文字],编辑状态与保存确认共用;颜色、分类的先后变了另记一项 */
function titlesChangeParts(c) {
  const parts = [['add', '新增', c.added], ['mod', '修改', c.modified], ['del', '删除', c.deleted]].filter(x => x[2]).map(x => [x[0], x[1] + ' ' + x[2] + ' 项']);
  if (c.reordered) parts.push(['mod', '调整排序']);
  return parts;
}

/* 编辑状态就地改,不重绘(重绘会让输入框丢焦点);新增、修改、删除各自着色 */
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
async function titlesConfirmChanges(what, c, note, level) {
  const stat = titlesChangeParts(c).map(x => x[1]).join('，');
  return !stat || await dashConfirm('确定保存对' + what + '的修改？\n\n变更：' + stat + '。' + (note || ''), {level: level || 'info', okText: '保存'});
}

async function titlesPost(route, body) {
  const r = await fetch(route + TOKEN_QS, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return r.json();
}

function titlesCount(n) {
  return n > 1 ? '<span class="titles-count">×' + escapeHtml(n) + '</span>' : '';
}

/* 胶囊只展示(按颜色上色,小字写分类,重复的写数量);装备头衔走编辑弹窗或玩家指令,避免误触 */
function titlesChip(t, opts) {
  const o = opts || {};
  return '<span class="titles-chip' + (o.equipped ? ' equipped' : '') + (o.custom ? ' custom' : '') + '" style="--c:' + escapeHtml(titlesColor(t.color).hex) + '"' +
    (o.custom ? ' title="限定头衔，不进头衔库，只在玩家本人的头衔列表里出现"' : '') + '>' +
    (o.equipped ? '<svg class="ui-icon titles-chip-icon"><use href="#i-check"/></svg>' : '') +
    escapeHtml(t.name) + '<span class="titles-rarity">' + escapeHtml(titlesCategory(t.category) + (o.extra ? ' · ' + o.extra : '')) + '</span>' + titlesCount(o.count) + '</span>';
}

/* 套装 / 系列合成的胶囊:小字写分类与类型,叠一层描边表示是一组;悬停浮出成员(data-holder 是玩家视图,系列只列他已有的) */
function titlesGroupChip(g, opts) {
  const o = opts || {};
  return '<span class="titles-chip titles-group-chip' + (o.equipped ? ' equipped' : '') + (o.click ? ' clickable' : '') + '" data-set="' + escapeHtml(g.name) + '"' +
    (o.holder ? ' data-holder="' + escapeHtml(o.holder) + '"' : '') + ' style="--c:' + escapeHtml(titlesColor(g.color).hex) + '">' +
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
      out.push({t, count: t.count || 1, equipped: t.name === p.equipped, extra: g ? g.name + ' 缺 ' + (g.titles.length - have.length) + ' 个' : ''});
    } else if (!done.has(g.name)) {
      done.add(g.name);
      out.push({group: g, have, count: g.kind === 'set' ? Math.min(...have.map(n => held.get(n).count || 1)) : 0, equipped: have.includes(p.equipped)});
    }
  }
  return out;
}

function titlesEntryChip(e, p, idx) {
  if (!e.group) return titlesChip(e.t, {equipped: e.equipped, custom: !idx.has(e.t.name), count: e.count, extra: e.extra});
  const g = e.group;
  return titlesGroupChip(g, {equipped: e.equipped, holder: p.openid, count: e.count, size: g.kind === 'series' ? e.have.length + ' / ' + g.titles.length : ''});
}

/* 悬停浮窗:只列成员胶囊;玩家视图带装备标记与数量,系列只列他已有的。贴着胶囊居中浮在上方,放不下就放下方 */
function titlesShowSetPop(chip) {
  const el = document.getElementById('titles-set-pop');
  const g = ((titlesData && titlesData.sets) || []).find(s => s.name === chip.dataset.set);
  if (!el || !g) return;
  const p = chip.dataset.holder ? titlesFindPlayer(chip.dataset.holder) : null;
  const held = p ? new Map(p.titles.map(t => [t.name, t])) : null;
  const lib = new Map(((titlesData && titlesData.library) || []).map(t => [t.name, t]));
  el.innerHTML = g.titles.filter(n => held ? held.has(n) : lib.has(n)).map(n => held
    ? titlesChip(held.get(n), {equipped: n === p.equipped, count: held.get(n).count || 1})
    : titlesChip(lib.get(n))).join('');
  el.hidden = false;
  const r = chip.getBoundingClientRect();
  const above = r.top - el.offsetHeight - 6;
  el.style.left = Math.min(Math.max(8, r.left + r.width / 2 - el.offsetWidth / 2), window.innerWidth - el.offsetWidth - 8) + 'px';
  el.style.top = (above >= 8 ? above : r.bottom + 6) + 'px';
}

/* ──── 颜色 / 分类:筛选胶囊与编辑框 ──── */

function titlesRenderPresetChips(kind) {
  const P = TITLES_PRESETS[kind];
  const lib = titlesData.library || [];
  const count = {};
  for (const t of lib) count[t[P.field]] = (count[t[P.field]] || 0) + 1;
  const n = c => '<span class="titles-chip-n">' + c + '</span>';
  const f = titlesFilter[kind];
  const chips = ['<button type="button" class="titles-level-chip all' + (f.size ? '' : ' active') + '" data-value="" title="头衔库里的头衔数">全部' + n(lib.length) + '</button>'];
  for (const p of titlesData[P.key]) {
    const style = P.hex ? ' style="--c:' + escapeHtml(p.hex) + ';--on-c:' + titlesOnColor(p.hex) + '"' : '';
    chips.push('<button type="button" class="titles-level-chip' + (P.hex ? '' : ' plain') + (f.has(p.name) ? ' active' : '') + '" data-value="' + escapeHtml(p.name) + '"' + style +
      ' title="筛选该' + P.label + '的头衔与拥有它的玩家；数字是头衔库里的头衔数">' + escapeHtml(p.name) + n(count[p.name] || 0) + '</button>');
  }
  document.getElementById('titles-' + kind + '-chips').innerHTML = chips.join('');
}

function titlesRenderPresetEditor(kind) {
  const P = TITLES_PRESETS[kind];
  const box = document.getElementById('titles-' + kind + '-editor');
  const e = titlesPresetEdit[kind];
  box.hidden = !e;
  document.getElementById('titles-' + kind + '-bar').hidden = !!e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const usage = titlesUsage(P.field);
  const last = e.rows.length - 1;
  const rows = e.rows.map((r, i) => {
    const hex = P.hex ? titlesNormHex(r.hex) : '';
    const used = r.orig ? (usage[r.orig] || 0) : 0;
    const lock = used ? ' disabled title="被 ' + used + ' 个头衔使用，先给这些头衔换一个' + P.label + '"'
                      : (e.rows.length <= 1 ? ' disabled title="至少保留一个' + P.label + '"' : '');
    return '<div class="titles-level-row" data-row="' + i + '">' +
      (P.hex ? '<input type="color" class="titles-level-pick" value="' + (hex || '#808080').toLowerCase() + '" title="选择颜色">' : '') +
      '<input type="text" class="titles-level-name" maxlength="' + escapeHtml(titlesData.preset_name_max) + '" placeholder="' + P.label + '名称" autocomplete="off" spellcheck="false"' +
        ' value="' + escapeHtml(r.name) + '"' + (hex ? ' style="color:' + hex + '"' : '') + '>' +
      (P.hex ? '<input type="text" class="titles-level-hexinput" maxlength="7" placeholder="#RRGGBB" autocomplete="off" spellcheck="false" value="' + escapeHtml(r.hex) + '">' : '') +
      '<span class="titles-level-usage">' + (r.orig ? (used ? used + ' 个头衔' : '未使用') : '新增') + '</span>' +
      '<button class="dash-btn dash-btn-small titles-level-move" type="button" data-act="preset-up" title="上移"' + (i ? '' : ' disabled') + '><svg class="ui-icon btn-icon"><use href="#i-arrow-up"/></svg></button>' +
      '<button class="dash-btn dash-btn-small titles-level-move" type="button" data-act="preset-down" title="下移"' + (i < last ? '' : ' disabled') + '><svg class="ui-icon btn-icon"><use href="#i-arrow-down"/></svg></button>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="preset-del"' + lock + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">删除</span></button>' +
    '</div>';
  }).join('');
  const msg = e.msg || ['', 'info'];
  box.innerHTML = '<div class="titles-level-rows">' + rows + '</div>' +
    '<div class="titles-edit-actions">' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="preset-add"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">新增' + P.label + '</span></button>' +
      '<span class="titles-edit-stat"></span>' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + escapeHtml(msg[0]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="preset-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="preset-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
  titlesUpdatePresetStat(kind);
}

/* 草稿对比已保存的颜色 / 分类:没有原名的是新增,名字或 HEX 变了的是修改,原名不在草稿里的是删除;留下的几项先后变了是调整排序 */
function titlesPresetChanges(kind, e) {
  const P = TITLES_PRESETS[kind];
  const saved = titlesData[P.key] || [];
  const byName = new Map(saved.map(p => [p.name, p]));
  const kept = e.rows.filter(r => byName.has(r.orig));
  const keptNames = new Set(kept.map(r => r.orig));
  const order = saved.filter(p => keptNames.has(p.name));
  const changed = r => r.name.trim() !== r.orig || (P.hex && titlesNormHex(r.hex) !== byName.get(r.orig).hex);
  return {added: e.rows.filter(r => !r.orig).length, modified: kept.filter(changed).length, deleted: saved.length - keptNames.size, reordered: kept.some((r, i) => r.orig !== order[i].name)};
}

function titlesUpdatePresetStat(kind) {
  const e = titlesPresetEdit[kind];
  if (e) titlesShowStat(document.querySelector('#titles-' + kind + '-editor .titles-edit-stat'), titlesPresetChanges(kind, e));
}

function titlesOpenPresetEditor(kind, addRow) {
  const P = TITLES_PRESETS[kind];
  if (!titlesPresetEdit[kind]) {
    titlesPresetEdit[kind] = {rows: titlesData[P.key].map(p => P.hex ? {orig: p.name, name: p.name, hex: p.hex} : {orig: p.name, name: p.name}), dirty: false, msg: null};
  }
  if (addRow) {
    titlesPresetEdit[kind].rows.push(P.hex ? {orig: '', name: '', hex: ''} : {orig: '', name: ''});
    titlesPresetEdit[kind].dirty = true;
  }
  titlesRenderPresetEditor(kind);
  if (addRow) {
    const names = document.querySelectorAll('#titles-' + kind + '-editor .titles-level-name');
    if (names.length) names[names.length - 1].focus();
  }
}

async function titlesSavePreset(kind, btn) {
  const P = TITLES_PRESETS[kind];
  const sel = '#titles-' + kind + '-editor';
  const e = titlesPresetEdit[kind];
  const rows = e.rows.map(r => P.hex ? {orig: r.orig, name: r.name.trim(), hex: titlesNormHex(r.hex)} : {orig: r.orig, name: r.name.trim()});
  if (rows.some(r => !r.name)) {
    titlesEditMsg(sel, e, '❌ 还有' + P.label + '缺少名称', 'err');
    return;
  }
  if (P.hex && rows.some(r => !r.hex)) {
    titlesEditMsg(sel, e, '❌ 颜色需为 #RRGGBB 格式的 HEX', 'err');
    return;
  }
  if (!await titlesConfirmChanges(P.label, titlesPresetChanges(kind, e))) return;
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(P.route, {[P.key]: rows});
    if (data.success) {
      titlesPresetEdit[kind] = null;
      titlesApplyData(data);
      titlesShowMsg('✅ ' + data.message, 'ok');
    } else {
      titlesEditMsg(sel, e, '❌ ' + (data.message || '保存失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg(sel, e, '❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnPresetClick(kind, ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesPresetEdit[kind];
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'preset-add':
      titlesOpenPresetEditor(kind, true);
      break;
    case 'preset-del':
      e.rows.splice(+btn.closest('.titles-level-row').dataset.row, 1);
      e.dirty = true;
      titlesRenderPresetEditor(kind);
      break;
    case 'preset-up':
    case 'preset-down': {
      const i = +btn.closest('.titles-level-row').dataset.row;
      const j = btn.dataset.act === 'preset-up' ? i - 1 : i + 1;
      [e.rows[i], e.rows[j]] = [e.rows[j], e.rows[i]];
      e.dirty = true;
      titlesRenderPresetEditor(kind);
      break;
    }
    case 'preset-cancel':
      titlesPresetEdit[kind] = null;
      titlesRenderPresetEditor(kind);
      break;
    case 'preset-save':
      await titlesSavePreset(kind, btn);
      break;
  }
}

/* 名称 / HEX / 取色器三处输入互相同步,不重绘 */
function titlesOnPresetInput(kind, ev) {
  const e = titlesPresetEdit[kind];
  const t = ev.target;
  const row = t.closest('.titles-level-row');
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
  titlesUpdatePresetStat(kind);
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
  if (titlesLibEdit) {
    titlesLibPickShown();
    titlesRenderLibEditor();
  }
  titlesRender();
}

/* ──── 头衔库:默认折叠的列表 + 编辑框 ──── */

function titlesRenderLibrary() {
  const lib = titlesData.library || [];
  document.getElementById('titles-lib-count').textContent = lib.length;
  const toggle = document.getElementById('titles-lib-toggle');
  toggle.setAttribute('aria-expanded', titlesLibOpen ? 'true' : 'false');
  toggle.classList.toggle('open', titlesLibOpen);
  const body = document.getElementById('titles-lib-body');
  body.hidden = !titlesLibOpen || !!titlesLibEdit;
  if (body.hidden) {
    body.innerHTML = '';
    return;
  }
  /* 套装 / 系列合成一个胶囊放在第一个成员的位置,点它编辑 */
  const holders = titlesHolders();
  const groupOf = titlesGroupOf();
  const chips = [], done = new Set();
  for (const t of lib.filter(titlesMatches)) {
    const g = groupOf[t.name];
    if (!g) {
      chips.push(titlesChip(t, {extra: (holders[t.name] || 0) + ' 人'}));
    } else if (!done.has(g.name)) {
      done.add(g.name);
      chips.push(titlesGroupChip(g, {click: true, size: g.titles.length + ' 个', extra: titlesGroupHolders(g) + ' 人'}));
    }
  }
  body.innerHTML = chips.length ? chips.join('')
    : '<div class="titles-hint">' + (lib.length ? '所选颜色 / 分类下还没有头衔，「限定」头衔仅属于玩家' : '头衔库是空的，点右侧「新增头衔」添加') + '</div>';
}

/* 草稿对比已保存的头衔库:没有原名的是新增,名字或颜色分类变了的是修改,原名不在草稿里的是删除(held 是其中有玩家持有的) */
function titlesLibChanges(e) {
  const lib = new Map(((titlesData && titlesData.library) || []).map(t => [t.name, t]));
  const holders = titlesHolders();
  const kept = new Set(e.rows.map(r => r.orig).filter(Boolean));
  const gone = [...lib.keys()].filter(n => !kept.has(n));
  const changed = r => { const t = lib.get(r.orig); return !t || r.orig !== r.name.trim() || t.color !== r.color || t.category !== r.category; };
  return {added: e.rows.filter(r => !r.orig).length, modified: e.rows.filter(r => r.orig && changed(r)).length, deleted: gone.length, held: gone.filter(n => holders[n]).length};
}

function titlesUpdateLibStat() {
  if (titlesLibEdit) titlesShowStat(document.querySelector('#titles-lib-editor .titles-edit-stat'), titlesLibChanges(titlesLibEdit));
}

/* 编辑中按上方筛选只显示符合的行:点筛选时按各行当时的颜色分类重新圈定,之后改了颜色分类的行留在原地;新增和没填名字的行一直显示,保存报错时不会藏在筛选外 */
function titlesLibPickShown() {
  const e = titlesLibEdit;
  if (e) e.shown = titlesFiltering() ? new Set(e.rows.filter(r => !r.orig || !r.name.trim() || titlesMatches(r))) : null;
}

/* 列表很长,编辑中头衔库标题栏右侧换成取消 / 保存,与底部那组一样;提示两处同步 */
function titlesRenderLibEditor() {
  const box = document.getElementById('titles-lib-editor');
  const e = titlesLibEdit;
  box.hidden = !e;
  document.getElementById('titles-lib-actions').hidden = !!e;
  document.getElementById('titles-lib-top-actions').hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const holders = titlesHolders();
  const rows = e.rows.map((r, i) => {
    if (e.shown && !e.shown.has(r)) return '';
    const held = r.orig ? (holders[r.orig] || 0) : 0;
    return '<div class="titles-level-row titles-lib-row" data-row="' + i + '">' +
      '<input type="text" class="titles-lib-name" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="头衔名" autocomplete="off" spellcheck="false"' +
        ' value="' + escapeHtml(r.name) + '" style="color:' + escapeHtml(titlesColor(r.color).hex) + '">' +
      titlesSelect('color', 'titles-lib-color', r.color) + titlesSelect('category', 'titles-lib-category', r.category) +
      '<span class="titles-level-usage">' + (r.orig ? (held ? held + ' 人持有' : '无人持有') : '新增') + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="lib-del"' + (held ? ' title="删除后持有者照常保留，变成他们的限定头衔"' : '') + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">删除</span></button>' +
    '</div>';
  }).join('');
  const msg = e.msg || ['', 'info'];
  const empty = e.rows.length ? '所选颜色 / 分类下没有头衔，可点下方「新增头衔」' : '头衔库是空的，点下方「新增头衔」';
  box.innerHTML = '<div class="titles-level-rows">' + (rows || '<div class="titles-hint">' + empty + '</div>') + '</div>' +
    '<div class="titles-edit-actions">' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="lib-add"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">新增头衔</span></button>' +
      '<span class="titles-edit-stat"></span>' +
      '<span class="titles-edit-msg"></span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="lib-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="lib-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
  titlesEditMsg('.titles-lib', null, msg[0], msg[1]);
  titlesUpdateLibStat();
}

function titlesOpenLibEditor(addRow) {
  if (!titlesLibEdit) {
    titlesLibEdit = {rows: (titlesData.library || []).map(t => ({orig: t.name, name: t.name, color: t.color, category: t.category})), dirty: false, msg: null, shown: null};
    titlesLibPickShown();
  }
  if (addRow) {
    /* 新增的行默认用正在筛选的颜色、分类 */
    const pick = (kind, list) => (list.find(p => titlesFilter[kind].has(p.name)) || list[0] || {}).name || '';
    const row = {orig: '', name: '', color: pick('color', titlesData.colors) || TITLES_UNKNOWN_COLOR.name, category: pick('category', titlesData.categories)};
    titlesLibEdit.rows.push(row);
    if (titlesLibEdit.shown) titlesLibEdit.shown.add(row);
    titlesLibEdit.dirty = true;
  }
  titlesLibOpen = true;
  titlesRenderLibrary();
  titlesRenderLibEditor();
  if (addRow) {
    const names = document.querySelectorAll('#titles-lib-editor .titles-lib-name');
    if (names.length) names[names.length - 1].focus();
  }
}

async function titlesSaveLibrary(btn) {
  const e = titlesLibEdit;
  const rows = e.rows.map(r => ({orig: r.orig, name: r.name.trim(), color: r.color, category: r.category}));
  if (rows.some(r => !r.name)) {
    titlesEditMsg('.titles-lib', e, '❌ 还有头衔没填名字', 'err');
    return;
  }
  if (rows.some(r => !r.color || !r.category)) {
    titlesEditMsg('.titles-lib', e, '❌ 还有头衔没选颜色或分类', 'err');
    return;
  }
  const c = titlesLibChanges(e);
  const note = c.held ? '\n其中删除头衔有 ' + c.held + ' 个已有玩家持有，删除后仍会保留玩家头衔，变成「限定」头衔。' : '';
  if (!await titlesConfirmChanges('头衔库', c, note, c.held ? 'warn' : 'info')) return;
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_LIBRARY_ROUTE, {library: rows});
    if (data.success) {
      titlesLibEdit = null;
      titlesApplyData(data);
      titlesShowMsg('✅ ' + data.message, 'ok');
    } else {
      titlesEditMsg('.titles-lib', e, '❌ ' + (data.message || '保存失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg('.titles-lib', e, '❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnLibClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesLibEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'lib-add':
      titlesOpenLibEditor(true);
      break;
    case 'lib-del':
      e.rows.splice(+btn.closest('.titles-level-row').dataset.row, 1);
      e.dirty = true;
      titlesRenderLibEditor();
      break;
    case 'lib-cancel':
      titlesLibEdit = null;
      titlesRenderLibEditor();
      titlesRenderLibrary();
      break;
    case 'lib-save':
      await titlesSaveLibrary(btn);
      break;
  }
}

function titlesOnLibInput(ev) {
  const e = titlesLibEdit;
  const row = ev.target.closest('.titles-level-row');
  if (!e || !row || !ev.target.classList.contains('titles-lib-name')) return;
  e.rows[+row.dataset.row].name = ev.target.value;
  e.dirty = true;
  titlesUpdateLibStat();
}

function titlesOnLibChange(ev) {
  const e = titlesLibEdit;
  const t = ev.target;
  const row = t.closest('.titles-level-row');
  if (!e || !row) return;
  const r = e.rows[+row.dataset.row];
  if (t.classList.contains('titles-lib-color')) {
    r.color = t.value;
    const hex = titlesColor(r.color).hex;
    row.querySelector('.titles-lib-name').style.color = hex;
    t.style.setProperty('--c', hex);
  } else if (t.classList.contains('titles-lib-category')) {
    r.category = t.value;
  } else {
    return;
  }
  e.dirty = true;
  titlesUpdateLibStat();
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
  const edit = p.equipped ? '<button class="dash-btn dash-btn-small"'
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
  /* 头衔库改过后,弹窗里的头衔行重新认一遍是不是库内头衔;套装行按打开时的成员保存 */
  if (titlesEditing) {
    const lib = new Map((d.library || []).map(t => [t.name, t]));
    for (const r of titlesEditing.rows) {
      if (r.set) continue;
      const t = lib.get(r.name.trim());
      r.lib = !!t;
      if (t) Object.assign(r, {color: t.color, category: t.category});
    }
    titlesSortRows(titlesEditing.rows);
  }
  document.getElementById('titles-path').textContent = d.path || '—';
  document.getElementById('titles-count').textContent = (d.players || []).length;
  document.getElementById('titles-name-max').textContent = d.name_max;
  for (const kind of Object.keys(TITLES_PRESETS)) {
    titlesRenderPresetChips(kind);
    titlesRenderPresetEditor(kind);
  }
  titlesRenderLibrary();
  titlesRenderLibEditor();
  titlesRenderDrawSummary();
  titlesRender();
  titlesRenderModal();
  titlesRenderGrant();
  titlesRenderSet();
  titlesRenderDraw();
}

/* ──── 玩家编辑弹窗 ──── */

function titlesRenderModal() {
  const backdrop = document.getElementById('titles-modal-backdrop');
  const modal = document.getElementById('titles-modal');
  const e = titlesEditing;
  backdrop.hidden = !e;
  if (!e) {
    modal.innerHTML = '';
    return;
  }
  /* 库内头衔的名字、颜色、分类跟随头衔库,只能移除、改数量或装备;限定头衔都可改;套装整套移除、改套数,装备时在成员里选一个 */
  const count = r => '<label class="titles-edit-count" title="' + (r.set ? '套数' : '数量') + '">×<input type="number" class="titles-edit-num" min="1" max="' + escapeHtml(titlesData.count_max) + '" step="1" value="' + escapeHtml(r.count) + '"></label>';
  const del = title => '<button class="dash-btn dash-btn-small" type="button" data-act="row-del" title="' + title + '"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">移除</span></button>';
  const radio = (value, on, label) => '<label class="titles-eq" title="装备这个头衔"><input type="radio" name="titles-eq" value="' + value + '"' + (on ? ' checked' : '') + '><span>' + label + '</span></label>';
  const rows = e.rows.map((r, i) => {
    const c = titlesColor(r.set ? r.members[0].color : r.color);
    const hex = escapeHtml(c.hex);
    const head = '<div class="titles-edit-row' + (r.set ? ' titles-edit-set' : '') + '" data-row="' + i + '"><span class="titles-edit-idx">' + (i + 1) + '</span>';
    if (r.set) {
      return head + '<span class="titles-edit-kind">套装</span><span class="titles-edit-static" style="color:' + hex + '">' + escapeHtml(r.set) + '</span>' +
        '<span class="titles-edit-lvl" style="--c:' + hex + '">' + escapeHtml(c.name + ' · ' + titlesCategory(r.members[0].category) + ' · ' + r.members.length + ' 个') + '</span>' +
        count(r) + del('移除整个套装') +
        '<div class="titles-edit-members" style="--c:' + hex + '">' + r.members.map((m, j) => radio(i + ':' + j, e.eq === r && e.eqName === m.name, escapeHtml(m.name))).join('') + '</div></div>';
    }
    const body = r.lib
      ? '<span class="titles-edit-static" style="color:' + hex + '">' + escapeHtml(r.name) + '</span>' +
        '<span class="titles-edit-lvl" style="--c:' + hex + '">' + escapeHtml(c.name + ' · ' + titlesCategory(r.category)) + '</span>'
      : '<input class="titles-edit-name" type="text" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="限定头衔名" autocomplete="off" spellcheck="false"' +
          ' value="' + escapeHtml(r.name) + '" style="color:' + hex + '">' +
        titlesSelect('color', 'titles-edit-color', r.color) + titlesSelect('category', 'titles-edit-category', r.category);
    const tag = r.lib ? '' : '<span class="titles-tag-custom" title="不进头衔库，只在玩家本人的头衔列表里出现">限定</span>';
    return head + radio(i, e.eq === r, '装备') + body + count(r) + tag + del('移除这个头衔') + '</div>';
  }).join('');
  const owned = new Set(e.rows.filter(r => !r.set).map(r => r.name.trim()));
  const sets = new Set(e.rows.filter(r => r.set).map(r => r.set));
  const avail = titlesPickOptions((kind, name) => kind === 'set' ? sets.has(name) : owned.has(name), '');
  const picks = avail.length
    ? '<option value="">从头衔库选择…</option>' + avail.join('')
    : '<option value="">' + ((titlesData.library || []).length ? '头衔库里的头衔都已拥有' : '头衔库是空的') + '</option>';
  const quick = '<div class="titles-quick-add">' +
    '<select class="titles-quick-pick titles-level-select"' + (avail.length ? '' : ' disabled') + '>' + picks + '</select>' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="lib-pick"' + (avail.length ? '' : ' disabled') + '><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">添加</span></button>' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="row-add"><svg class="ui-icon btn-icon"><use href="#i-edit"/></svg><span class="btn-label">新增限定头衔</span></button>' +
  '</div>';
  /* 信息栏按已保存的数据显示,编辑中的草稿不算 */
  const saved = e.isNew ? null : titlesFindPlayer(e.openid);
  const eqTitle = saved && saved.titles.find(t => t.name === saved.equipped);
  const info = saved
    ? '<span class="titles-info-label">当前装备</span>' + (eqTitle ? titlesChip(eqTitle, {equipped: true, custom: !titlesLibIndex().has(eqTitle.name)}) : '<span class="titles-hint">未装备</span>') +
      '<span class="titles-info-label">持有</span><span>' + saved.titles.length + ' 个</span>'
    : '<span class="titles-hint">新玩家：添加头衔并保存后出现在玩家列表里</span>';
  const close = '<button class="titles-modal-close" type="button" data-act="cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button>';
  const note = e.isNew && !e.name ? '用户数据库里不存在此 OpenID，请确认是否正确' : '';
  const msg = e.msg || ['', 'info'];
  modal.innerHTML =
    '<div class="titles-modal-head">' + titlesHead(e, close, note, true) + '</div>' +
    '<div class="titles-modal-body">' +
      '<div class="titles-modal-info">' + info + '</div>' +
      '<div class="titles-edit-rows">' + (rows || '<div class="titles-hint">还没有头衔，可从头衔库添加，或添加限定头衔</div>') + '</div>' +
      (e.rows.length ? '<label class="titles-eq titles-eq-none"><input type="radio" name="titles-eq" value="-1"' + (e.eq ? '' : ' checked') + '><span>不装备头衔</span></label>' : '') +
      quick +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + escapeHtml(msg[0]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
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
      rows.push({set: g.name, members: g.titles.map(m => ({name: m, color: held.get(m).color, category: held.get(m).category})), counts, count: n, count0: n});
    } else {
      rows.push({name: t.name, color: t.color, category: t.category, lib: idx.has(t.name), count: String(t.count || 1)});
    }
  }
  const eq = rows.find(r => r.set ? r.members.some(m => m.name === p.equipped) : r.name === p.equipped) || null;
  titlesEditing = {
    openid: p.openid, name: p.name || '', avatar: p.avatar || '', isNew: !!isNew,
    rows, eq, eqName: eq && eq.set ? p.equipped : null,
    dirty: false, msg: null,
  };
  titlesRenderModal();
  const first = document.querySelector('#titles-modal .titles-quick-pick:not([disabled])') || document.querySelector('#titles-modal [data-act=row-add]');
  if (first) first.focus();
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
  if (e.rows.some(r => !r.set && !r.name.trim())) {
    titlesEditMsg('#titles-modal', e, '❌ 还有头衔没填名字', 'err');
    return;
  }
  if (e.rows.some(r => !(num(r.count) >= 1 && num(r.count) <= max))) {
    titlesEditMsg('#titles-modal', e, '❌ 数量应为 1–' + max + ' 的整数', 'err');
    return;
  }
  /* 套装行展开成成员:套数没改过时各成员保留原来的数量,改过就都设成新的套数 */
  const rows = e.rows.flatMap(r => r.set
    ? r.members.map(m => ({name: m.name, color: m.color, category: m.category, count: String(r.count).trim() === r.count0 ? r.counts[m.name] : num(r.count)}))
    : [{name: r.name.trim(), color: r.color, category: r.category, count: num(r.count)}]);
  if (!rows.length) {
    if (e.isNew) {
      titlesEditMsg('#titles-modal', e, '❌ 至少添加一个头衔', 'err');
      return;
    }
    if (!await dashConfirm('头衔清空后会删除 ' + titlesWho(e) + ' 的头衔记录，确定保存？', {level: 'warn', okText: '保存'})) return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_SAVE_ROUTE, {openid: e.openid, titles: rows, equipped: e.eq ? (e.eq.set ? e.eqName : e.eq.name.trim()) : null});
    if (data.success) {
      titlesEditing = null;
      titlesApplyData(data);
      titlesShowMsg('✅ ' + titlesWho(e) + '：' + data.message, 'ok');
    } else {
      titlesEditMsg('#titles-modal', e, '❌ ' + (data.message || '保存失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-modal', e, '❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* 加一行后重排并重绘;头衔从无到有时默认装备这一个(套装装备第一个成员) */
function titlesAddRow(row) {
  const e = titlesEditing;
  e.rows.push(row);
  titlesSortRows(e.rows);
  if (!e.eq && e.rows.length === 1) {
    e.eq = row;
    e.eqName = row.set ? row.members[0].name : null;
  }
  e.dirty = true;
  titlesRenderModal();
}

/* 加一整套:已单独持有的成员并进这一行并保留各自的数量,装备着其中一个的改为装备套装里的它 */
function titlesAddSet(s) {
  const e = titlesEditing;
  const lib = new Map((titlesData.library || []).map(t => [t.name, t]));
  const counts = {};
  e.rows = e.rows.filter(r => {
    if (r.set || !s.titles.includes(r.name.trim())) return true;
    counts[r.name.trim()] = Math.max(1, parseInt(r.count, 10) || 1);
    if (e.eq === r) e.eqName = r.name.trim();
    return false;
  });
  for (const m of s.titles) counts[m] = counts[m] || 1;
  const n = String(Math.min(...Object.values(counts)));
  const row = {set: s.name, members: s.titles.map(m => ({name: m, color: lib.get(m).color, category: lib.get(m).category})), counts, count: n, count0: n};
  if (e.eq && !e.rows.includes(e.eq)) e.eq = row;
  titlesAddRow(row);
}

async function titlesOnModalClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesEditing;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
    case 'lib-pick': {
      const it = titlesPickItem(document.querySelector('#titles-modal .titles-quick-pick').value);
      if (!it) {
        titlesEditMsg('#titles-modal', e, '❌ 请先从头衔库选择一个头衔或套装', 'err');
        return;
      }
      if (it.set) titlesAddSet(it.set);
      else titlesAddRow({name: it.title.name, color: it.title.color, category: it.title.category, lib: true, count: '1'});
      break;
    }
    case 'row-add': {
      const row = {name: '', color: (titlesData.colors[0] || TITLES_UNKNOWN_COLOR).name, category: (titlesData.categories[0] || {}).name || '', lib: false, count: '1'};
      titlesAddRow(row);
      const input = document.querySelector('#titles-modal [data-row="' + e.rows.indexOf(row) + '"] .titles-edit-name');
      if (input) input.focus();
      break;
    }
    case 'row-del': {
      const r = e.rows.splice(+btn.closest('.titles-edit-row').dataset.row, 1)[0];
      if (e.eq === r) {
        e.eq = null;
        e.eqName = null;
      }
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
  const row = t.closest('.titles-edit-row');
  if (!e || !row) return;
  const r = e.rows[+row.dataset.row];
  if (t.classList.contains('titles-edit-name')) r.name = t.value;
  else if (t.classList.contains('titles-edit-num')) r.count = t.value;
  else return;
  e.dirty = true;
}

function titlesOnModalChange(ev) {
  const e = titlesEditing;
  const t = ev.target;
  if (!e) return;
  const row = t.closest('.titles-edit-row');
  if (t.classList.contains('titles-edit-color')) {
    const r = e.rows[+row.dataset.row];
    r.color = t.value;
    const hex = titlesColor(r.color).hex;
    row.querySelector('.titles-edit-name').style.color = hex;
    t.style.setProperty('--c', hex);
    e.dirty = true;
  } else if (t.classList.contains('titles-edit-category')) {
    e.rows[+row.dataset.row].category = t.value;
    e.dirty = true;
  } else if (t.classList.contains('titles-quick-pick')) {
    const it = titlesPickItem(t.value);
    t.style.setProperty('--c', it ? titlesColor(it.color).hex : '');
  } else if (t.name === 'titles-eq') {
    /* 头衔行的值是行号,套装成员是「行号:成员序号」,不装备是 -1 */
    const [i, j] = t.value.split(':').map(Number);
    e.eq = i >= 0 ? e.rows[i] : null;
    e.eqName = e.eq && e.eq.set ? e.eq.members[j].name : null;
    e.dirty = true;
  }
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
    else titlesShowMsg('❌ 刷新失败', 'err');
  } catch (err) {
    titlesShowMsg('❌ 请求失败：' + err.message, 'err');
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
  titlesStartEdit(exist || {openid, name, avatar, titles: [], equipped: null}, !exist);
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
    titlesShowMsg('❌ 请输入玩家昵称或 OpenID', 'err');
    return;
  }
  const btn = document.getElementById('titles-add');
  setBtnBusy(btn, '查询中……');
  try {
    if (TITLES_OPENID_RE.test(value)) {
      const r = await fetch(TITLES_LOOKUP_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') + 'openid=' + encodeURIComponent(value));
      const d = await r.json();
      if (!d.success) titlesShowMsg('❌ ' + (d.message || '查询失败'), 'err');
      else await titlesOpenPlayer(d.openid, d.name, d.avatar, d.exists);
      return;
    }
    const r = await fetch(TITLES_SEARCH_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') + 'q=' + encodeURIComponent(value));
    const d = await r.json();
    if (!d.success) {
      titlesShowMsg('❌ ' + (d.message || '搜索失败'), 'err');
    } else if (!d.results.length) {
      titlesShowMsg('❌ 没有找到昵称匹配的玩家', 'err');
    } else {
      titlesShowMsg('');
      titlesSearchResults = d.results;
      titlesRenderResults();
    }
  } catch (err) {
    titlesShowMsg('❌ 请求失败：' + err.message, 'err');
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
      titlesShowMsg('✅ 已删除 ' + titlesWho(p) + ' 的头衔记录', 'ok');
    } else {
      titlesShowMsg('❌ ' + (data.message || '删除失败'), 'err');
    }
  } catch (err) {
    titlesShowMsg('❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnListClick(ev) {
  const who = ev.target.closest('.titles-name-pop');
  if (who) {
    titlesPopOpenid(ev, who.closest('.titles-card').dataset.openid);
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

/* ──── 批量授予弹窗:头衔库或现填限定头衔,连续搜索、选中多位玩家 ──── */

function titlesOpenGrant() {
  titlesHideResults();
  titlesShowMsg('');
  const lib = titlesData.library || [];
  titlesGrant = {
    mode: lib.length ? 'lib' : 'custom', pick: '',
    name: '', color: (titlesData.colors[0] || TITLES_UNKNOWN_COLOR).name, category: (titlesData.categories[0] || {}).name || '',
    q: '', results: [], players: [], msg: null,
  };
  titlesRenderGrant();
  const first = document.querySelector('#titles-grant .titles-grant-pick, #titles-grant .titles-grant-name');
  if (first) first.focus();
}

async function titlesCloseGrant() {
  if (titlesGrant && titlesGrant.players.length &&
      !await dashConfirm('已选的玩家还没有授予头衔，确定关闭？', {level: 'warn', okText: '关闭'})) return;
  titlesGrant = null;
  titlesRenderGrant();
}

/* 要授予的:头衔库里选中的头衔或套装,或现填的限定头衔;返回 {title: 提交的 title, names: 涉及的头衔名},还没选好返回 null */
function titlesGrantTitle() {
  const g = titlesGrant;
  if (g.mode === 'lib') {
    const it = titlesPickItem(g.pick);
    if (!it) return null;
    return it.set ? {title: {set: it.set.name}, names: it.set.titles} : {title: it.title, names: [it.title.name]};
  }
  const name = g.name.trim();
  return name ? {title: {name, color: g.color, category: g.category}, names: [name]} : null;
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
  const lib = titlesData.library || [];
  const mode = (m, label, off) => '<label class="titles-eq"><input type="radio" name="titles-grant-mode" value="' + m + '"' + (g.mode === m ? ' checked' : '') + (off ? ' disabled' : '') + '><span>' + label + '</span></label>';
  const picked = titlesPickItem(g.pick);
  const what = g.mode === 'lib'
    ? '<select class="titles-grant-pick titles-level-select" style="--c:' + escapeHtml(picked ? titlesColor(picked.color).hex : '') + '">' +
        '<option value="">从头衔库选择…</option>' + titlesPickOptions(() => false, g.pick).join('') +
      '</select>'
    : '<input type="text" class="titles-grant-name" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="限定头衔名" autocomplete="off" spellcheck="false"' +
        ' value="' + escapeHtml(g.name) + '" style="color:' + escapeHtml(titlesColor(g.color).hex) + '">' +
      titlesSelect('color', 'titles-grant-color', g.color) + titlesSelect('category', 'titles-grant-category', g.category);
  const msg = g.msg || ['', 'info'];
  box.innerHTML =
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">批量授予头衔</span>' +
      '<button class="titles-modal-close" type="button" data-act="grant-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<div class="titles-grant-sec">' +
        '<div class="titles-grant-label">头衔' + mode('lib', '头衔库', !lib.length) + mode('custom', '限定头衔') + '</div>' +
        '<div class="titles-grant-row">' + what + '</div>' +
      '</div>' +
      '<div class="titles-grant-sec">' +
        '<div class="titles-grant-label">玩家<span class="titles-grant-count"></span></div>' +
        '<div class="titles-grant-row">' +
          '<input type="text" class="titles-grant-q" placeholder="输入昵称或 OpenID 搜索玩家" autocomplete="off" spellcheck="false" value="' + escapeHtml(g.q) + '">' +
          '<button class="dash-btn dash-btn-small" type="button" data-act="grant-search"><svg class="ui-icon btn-icon"><use href="#i-search"/></svg><span class="btn-label">搜索</span></button>' +
        '</div>' +
        '<div class="titles-grant-results"></div>' +
        '<div class="titles-grant-players"></div>' +
      '</div>' +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + escapeHtml(msg[0]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="grant-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="grant-save"><svg class="ui-icon btn-icon"><use href="#i-check"/></svg><span class="btn-label">授予</span></button>' +
    '</div>';
  titlesRenderGrantPlayers();
}

/* 搜索结果点一下选中 / 取消;已选的玩家排在下方,已持有所选头衔(套装是整套都有)的标出来(授予时跳过) */
function titlesRenderGrantPlayers() {
  const g = titlesGrant;
  const box = document.getElementById('titles-grant');
  if (!g || !box.firstChild) return;
  const t = titlesGrantTitle();
  const holds = openid => {
    const have = new Set(((titlesFindPlayer(openid) || {}).titles || []).map(x => x.name));
    return !!t && t.names.every(n => have.has(n));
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
  box.querySelector('.titles-grant-count').textContent = g.players.length ? '已选 ' + g.players.length + ' 人' + (held ? '，其中 ' + held + ' 人已持有' : '') : '';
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
    titlesEditMsg('#titles-grant', g, '❌ 请输入玩家昵称或 OpenID', 'err');
    return;
  }
  setBtnBusy(btn, '搜索中……');
  try {
    const qs = TOKEN_QS + (TOKEN_QS ? '&' : '?');
    const byId = TITLES_OPENID_RE.test(value);
    const r = await fetch(byId ? TITLES_LOOKUP_ROUTE + qs + 'openid=' + encodeURIComponent(value) : TITLES_SEARCH_ROUTE + qs + 'q=' + encodeURIComponent(value));
    const d = await r.json();
    if (titlesGrant !== g) return;
    if (!d.success) {
      titlesEditMsg('#titles-grant', g, '❌ ' + (d.message || '搜索失败'), 'err');
    } else if (byId) {
      titlesGrantAdd(d);
      g.q = '';
      document.querySelector('#titles-grant .titles-grant-q').value = '';
      titlesEditMsg('#titles-grant', g, d.name ? '' : '⚠️ 用户数据库里不存在此 OpenID，请确认是否正确', d.name ? 'info' : 'warn');
      titlesRenderGrantPlayers();
    } else if (!d.results.length) {
      titlesEditMsg('#titles-grant', g, '❌ 没有找到昵称匹配的玩家', 'err');
    } else {
      g.results = d.results;
      titlesEditMsg('#titles-grant', g, '', 'info');
      titlesRenderGrantPlayers();
    }
  } catch (err) {
    titlesEditMsg('#titles-grant', g, '❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesGrantSave(btn) {
  const g = titlesGrant;
  const t = titlesGrantTitle();
  if (!t) {
    titlesEditMsg('#titles-grant', g, g.mode === 'lib' ? '❌ 请先从头衔库选择一个头衔或套装' : '❌ 请填写限定头衔名', 'err');
    return;
  }
  if (!g.players.length) {
    titlesEditMsg('#titles-grant', g, '❌ 请至少选择一位玩家', 'err');
    return;
  }
  setBtnBusy(btn, '授予中……');
  try {
    const data = await titlesPost(TITLES_GRANT_ROUTE, {openids: g.players.map(p => p.openid), title: t.title});
    if (data.success) {
      titlesGrant = null;
      titlesApplyData(data);
      titlesShowMsg((data.granted ? '✅ ' : '') + data.message, data.granted ? 'ok' : 'info');
    } else {
      titlesEditMsg('#titles-grant', g, '❌ ' + (data.message || '授予失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-grant', g, '❌ 请求失败：' + err.message, 'err');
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
  } else if (t.classList.contains('titles-grant-name')) {
    g.name = t.value;
    titlesRenderGrantPlayers();
  }
}

function titlesOnGrantChange(ev) {
  const g = titlesGrant;
  const t = ev.target;
  if (!g) return;
  if (t.name === 'titles-grant-mode') {
    g.mode = t.value;
    titlesRenderGrant();
  } else if (t.classList.contains('titles-grant-pick')) {
    g.pick = t.value;
    const it = titlesPickItem(t.value);
    t.style.setProperty('--c', it ? titlesColor(it.color).hex : '');
    titlesRenderGrantPlayers();
  } else if (t.classList.contains('titles-grant-color')) {
    g.color = t.value;
    const hex = titlesColor(g.color).hex;
    t.style.setProperty('--c', hex);
    document.querySelector('#titles-grant .titles-grant-name').style.color = hex;
  } else if (t.classList.contains('titles-grant-category')) {
    g.category = t.value;
  }
}

/* ──── 套装与系列:头衔库里点胶囊编辑,头衔库右侧按钮新建(成员从头衔库里挑同色同分类的,一个头衔只属于一个套装 / 系列) ──── */

function titlesOpenSet(kind, orig) {
  const s = orig ? (titlesData.sets || []).find(x => x.name === orig) : null;
  titlesSetEdit = s ? {orig: s.name, kind: s.kind, name: s.name, titles: s.titles.slice(), dirty: false, msg: null}
                    : {orig: '', kind, name: '', titles: [], dirty: false, msg: null};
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

/* 头衔库按分类分组列出(不同颜色同在一组),点选成员:已在别的套装 / 系列里的、与已选头衔不同色或不同分类的变灰不能选 */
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
  const lib = titlesData.library || [];
  const owner = {};
  for (const s of titlesData.sets || []) if (s.name !== e.orig) for (const t of s.titles) owner[t] = s.name;
  const first = lib.find(t => e.titles.includes(t.name));
  const groups = new Map();
  for (const t of lib) {
    if (!groups.has(t.category)) groups.set(t.category, []);
    groups.get(t.category).push(t);
  }
  const picks = [...groups.values()].map(ts => '<div class="titles-pick-group"><div class="titles-pick-label">' + escapeHtml(titlesCategory(ts[0].category)) + '</div><div class="titles-pick-list">' +
    ts.map(t => {
      const on = e.titles.includes(t.name);
      const why = owner[t.name] ? '已在「' + owner[t.name] + '」里' : (!on && first && (t.color !== first.color || t.category !== first.category)) ? '须与已选的头衔同色同分类' : '';
      return '<button type="button" class="titles-pick' + (on ? ' on' : '') + '" data-act="set-pick" data-name="' + escapeHtml(t.name) + '" style="--c:' + escapeHtml(titlesColor(t.color).hex) + '"' +
        (why ? ' disabled title="' + escapeHtml(why) + '"' : '') + '>' + (on ? '<svg class="ui-icon titles-chip-icon"><use href="#i-check"/></svg>' : '') + escapeHtml(t.name) + '</button>';
    }).join('') + '</div></div>').join('');
  const kind = (k, text) => '<label class="titles-eq"><input type="radio" name="titles-set-kind" value="' + k + '"' + (e.kind === k ? ' checked' : '') + '><span>' + text + '</span></label>';
  const msg = e.msg || ['', 'info'];
  box.innerHTML =
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">' + (e.orig ? '编辑' : '新建') + label + '</span>' +
      '<button class="titles-modal-close" type="button" data-act="set-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<div class="titles-grant-row">' +
        '<input type="text" class="titles-set-input" maxlength="' + escapeHtml(titlesData.name_max) + '" placeholder="' + label + '名称" autocomplete="off" spellcheck="false" value="' + escapeHtml(e.name) + '">' +
        kind('set', '套装') + kind('series', '系列') +
      '</div>' +
      '<p class="titles-hint">套装整套获得、整套增删，系列的头衔各自获得；抽取时整套算一个头衔，系列抽中后随机获得其中一个。已选 <b>' + e.titles.length + '</b> 个，至少两个。</p>' +
      (lib.length ? picks : '<div class="titles-hint">头衔库是空的，先在头衔库里新增头衔</div>') +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      (e.orig ? '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="set-del"><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">删除</span></button>' : '') +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + escapeHtml(msg[0]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="set-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="set-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
}

/* 整份提交:编辑的那项原位替换,新建的接在最后,删除的去掉;成员按头衔库顺序存 */
async function titlesPostSets(rows, btn, busy, okMsg) {
  const e = titlesSetEdit;
  setBtnBusy(btn, busy);
  try {
    const data = await titlesPost(TITLES_SETS_ROUTE, {sets: rows});
    if (data.success) {
      titlesSetEdit = null;
      titlesApplyData(data);
      titlesShowMsg('✅ ' + okMsg, 'ok');
    } else {
      titlesEditMsg('#titles-set', e, '❌ ' + (data.message || '保存失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-set', e, '❌ 请求失败：' + err.message, 'err');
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
    titlesEditMsg('#titles-set', e, '❌ 请填写名称', 'err');
    return;
  }
  if (e.titles.length < 2) {
    titlesEditMsg('#titles-set', e, '❌ 至少选择两个头衔', 'err');
    return;
  }
  const idx = titlesLibIndex();
  const row = {orig: e.orig, name, kind: e.kind, titles: e.titles.slice().sort((a, b) => idx.get(a) - idx.get(b))};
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
  if (!await dashConfirm('确定删除' + label + '「' + s.name + '」？\n\n头衔库里的头衔和玩家已持有的头衔都会保留，不再算作一个' + label + '。', {level: 'danger', okText: '删除'})) return;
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
      e.dirty = true;
      titlesRenderSet();
      break;
    }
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

/* ──── 头衔抽取配置:标题旁常驻摘要 + 编辑弹窗 ──── */

/* 去掉小数末尾多余的 0:2.50 → 2.5 */
function titlesNum(v) {
  return String(+(+v).toFixed(4));
}

function titlesRenderDrawSummary() {
  const d = titlesData.draw;
  document.getElementById('titles-draw-summary').textContent = '抽取 ' + titlesNum(d.chance) + '% · 每日 ' + d.daily_limit + ' 次 · ' + (d.repeat ? '可重复' : '不重复') + ' · ' + d.groups.length + ' 个群';
}

function titlesOpenDraw() {
  const d = titlesData.draw;
  titlesDrawEdit = {
    daily_limit: String(d.daily_limit), repeat: d.repeat, chance: titlesNum(d.chance), event_chance: titlesNum(d.event_chance),
    colors: d.colors.map(c => ({color: c.color, percent: titlesNum(c.percent)})), groups: d.groups.join('\n'), dirty: false, msg: null,
  };
  titlesRenderDraw();
}

async function titlesCloseDraw() {
  if (titlesDrawEdit && titlesDrawEdit.dirty &&
      !await dashConfirm('抽取配置还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  titlesDrawEdit = null;
  titlesRenderDraw();
}

function titlesDrawTotal(e) {
  return e.colors.reduce((s, c) => s + (Number(c.percent) || 0), 0);
}

function titlesDrawGroups(e) {
  return e.groups.split('\n').map(s => s.trim()).filter(Boolean);
}

/* 合计与群数就地改,不重绘(重绘会让输入框丢焦点) */
function titlesUpdateDrawStat() {
  const e = titlesDrawEdit;
  const total = document.querySelector('#titles-draw .titles-draw-total');
  if (!e || !total) return;
  const t = titlesDrawTotal(e);
  total.textContent = '合计 ' + titlesNum(t) + '%';
  total.classList.toggle('bad', Math.abs(t - 100) > 1e-6);
  document.querySelector('#titles-draw .titles-draw-groups-count').textContent = titlesDrawGroups(e).length + ' 个群';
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
  const num = (key, step, max, unit) => '<span class="titles-draw-numwrap"><input type="number" class="pcfg-input titles-draw-num" data-key="' + key + '" min="0" max="' + max + '" step="' + step + '" value="' + escapeHtml(e[key]) + '">' +
    (unit ? '<span class="titles-draw-unit">' + unit + '</span>' : '') + '</span>';
  const rows = e.colors.map((c, i) => '<div class="titles-draw-color" data-row="' + i + '">' + titlesSelect('color', 'titles-draw-pick', c.color) +
    '<span class="titles-draw-numwrap"><input type="number" class="pcfg-input titles-draw-pct" min="0" max="100" step="0.1" value="' + escapeHtml(c.percent) + '"><span class="titles-draw-unit">%</span></span>' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="draw-color-del"' + (e.colors.length <= 1 ? ' disabled title="至少保留一个颜色"' : '') + '><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">删除</span></button></div>').join('');
  const free = (titlesData.colors || []).some(c => !e.colors.some(x => x.color === c.name));
  const msg = e.msg || ['', 'info'];
  box.innerHTML =
    '<div class="titles-modal-head titles-grant-head"><span class="titles-grant-heading">头衔抽取配置</span>' +
      '<button class="titles-modal-close" type="button" data-act="draw-cancel" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    '<div class="titles-modal-body">' +
      '<div class="pcfg-form">' +
        field('每日抽取次数上限', '每天前几次计分胜利抽取头衔；设为 0 关闭抽取', num('daily_limit', 1, titlesData.draw_limit_max, '次')) +
        field('是否可重复', '开启后已获得的头衔累计数量；关闭后抽取不重复',
          '<div class="pcfg-mode titles-draw-mode" role="group" aria-label="是否可重复">' +
            '<button type="button" class="pcfg-mode-btn' + (e.repeat ? ' active' : '') + '" data-act="draw-repeat" data-repeat="1">可重复</button>' +
            '<button type="button" class="pcfg-mode-btn' + (e.repeat ? '' : ' active') + '" data-act="draw-repeat" data-repeat="0">不重复</button>' +
          '</div>') +
        field('头衔抽取概率', '每次计分胜利抽中头衔的概率；设为 0 关闭抽取', num('chance', 0.1, 100, '%')) +
        field('活动池概率', '抽中后从非长期池抽取的概率，限定头衔不参与', num('event_chance', 1, 100, '%')) +
        field('颜色概率', '抽中后按颜色决定稀有度；不重复模式全部都已获得的颜色概率按比例分给其他颜色。合计须为 100%',
          '<div class="titles-draw-colors">' + rows + '</div>' +
          '<div class="titles-draw-colors-foot"><button class="dash-btn dash-btn-small" type="button" data-act="draw-color-add"' + (free ? '' : ' disabled title="颜色都已列出"') + '><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">新增颜色</span></button>' +
          '<span class="titles-draw-total"></span></div>', {wide: true}) +
        field('抽取群聊', '每行一个群 OpenID。只有这些群里计分对局的第一名才抽取（包括并列）；留空则所有群都不抽取',
          '<textarea class="pcfg-input titles-draw-groups" rows="4" spellcheck="false" placeholder="每行一个群 OpenID">' + escapeHtml(e.groups) + '</textarea>',
          {wide: true, head: '<span class="pcfg-count titles-draw-groups-count"></span>'}) +
      '</div>' +
    '</div>' +
    '<div class="titles-modal-foot titles-edit-actions">' +
      '<span class="titles-edit-msg dash-msg-' + msg[1] + '">' + escapeHtml(msg[0]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="draw-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="draw-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
  titlesUpdateDrawStat();
}

async function titlesSaveDraw(btn) {
  const e = titlesDrawEdit;
  const num = v => String(v).trim() === '' ? NaN : Number(v);
  const body = {
    daily_limit: num(e.daily_limit), repeat: e.repeat, chance: num(e.chance), event_chance: num(e.event_chance),
    colors: e.colors.map(c => ({color: c.color, percent: num(c.percent)})), groups: titlesDrawGroups(e),
  };
  if ([body.daily_limit, body.chance, body.event_chance].concat(body.colors.map(c => c.percent)).some(v => !Number.isFinite(v))) {
    titlesEditMsg('#titles-draw', e, '❌ 还有没填的数值', 'err');
    return;
  }
  if (Math.abs(titlesDrawTotal(e) - 100) > 1e-6) {
    titlesEditMsg('#titles-draw', e, '❌ 各颜色概率之和须为 100%，当前为 ' + titlesNum(titlesDrawTotal(e)) + '%', 'err');
    return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await titlesPost(TITLES_DRAW_ROUTE, body);
    if (data.success) {
      titlesDrawEdit = null;
      titlesApplyData(data);
      titlesShowMsg('✅ ' + data.message, 'ok');
    } else {
      titlesEditMsg('#titles-draw', e, '❌ ' + (data.message || '保存失败'), 'err');
    }
  } catch (err) {
    titlesEditMsg('#titles-draw', e, '❌ 请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function titlesOnDrawClick(ev) {
  const btn = ev.target.closest('[data-act]');
  const e = titlesDrawEdit;
  if (!btn || btn.disabled || !e) return;
  switch (btn.dataset.act) {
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
  if (t.classList.contains('titles-draw-num')) e[t.dataset.key] = t.value;
  else if (t.classList.contains('titles-draw-pct')) e.colors[+t.closest('.titles-draw-color').dataset.row].percent = t.value;
  else if (t.classList.contains('titles-draw-groups')) e.groups = t.value;
  else return;
  e.dirty = true;
  titlesUpdateDrawStat();
}

function titlesOnDrawChange(ev) {
  const e = titlesDrawEdit;
  const t = ev.target;
  if (!e || !t.classList.contains('titles-draw-pick')) return;
  e.colors[+t.closest('.titles-draw-color').dataset.row].color = t.value;
  t.style.setProperty('--c', titlesColor(t.value).hex);
  e.dirty = true;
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
  modal.addEventListener('change', titlesOnModalChange);
  const backdrop = document.getElementById('titles-modal-backdrop');
  /* 点弹窗外的遮罩 = 关闭(有未保存的修改先确认) */
  backdrop.addEventListener('mousedown', ev => {
    if (ev.target === backdrop) titlesCloseEditor();
  });
  const grant = document.getElementById('titles-grant');
  grant.addEventListener('click', titlesOnGrantClick);
  grant.addEventListener('input', titlesOnGrantInput);
  grant.addEventListener('change', titlesOnGrantChange);
  grant.addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && ev.target.classList.contains('titles-grant-q')) titlesGrantSearch(grant.querySelector('[data-act="grant-search"]'));
  });
  const grantBackdrop = document.getElementById('titles-grant-backdrop');
  grantBackdrop.addEventListener('mousedown', ev => {
    if (ev.target === grantBackdrop) titlesCloseGrant();
  });
  document.getElementById('titles-grant-open').addEventListener('click', titlesOpenGrant);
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
    if (!titlesEditing && !titlesGrant && !titlesSetEdit && !titlesDrawEdit) return;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden')) return;
    if (titlesDrawEdit) titlesCloseDraw();
    else if (titlesSetEdit) titlesCloseSet();
    else if (titlesGrant) titlesCloseGrant();
    else titlesCloseEditor();
  }, true);
  for (const kind of Object.keys(TITLES_PRESETS)) {
    const box = document.getElementById('titles-' + kind + '-editor');
    box.addEventListener('click', ev => titlesOnPresetClick(kind, ev));
    box.addEventListener('input', ev => titlesOnPresetInput(kind, ev));
    document.getElementById('titles-' + kind + '-chips').addEventListener('click', ev => titlesOnChipClick(kind, ev));
    document.getElementById('titles-' + kind + '-add').addEventListener('click', () => titlesOpenPresetEditor(kind, true));
    document.getElementById('titles-' + kind + '-edit').addEventListener('click', () => titlesOpenPresetEditor(kind, false));
  }
  const libBox = document.getElementById('titles-lib-editor');
  libBox.addEventListener('click', titlesOnLibClick);
  document.getElementById('titles-lib-top-actions').addEventListener('click', titlesOnLibClick);
  libBox.addEventListener('input', titlesOnLibInput);
  libBox.addEventListener('change', titlesOnLibChange);
  document.getElementById('titles-lib-toggle').addEventListener('click', () => {
    titlesLibOpen = !titlesLibOpen;
    titlesRenderLibrary();
  });
  document.getElementById('titles-lib-body').addEventListener('click', ev => {
    const chip = ev.target.closest('.titles-group-chip');
    if (!chip) return;
    document.getElementById('titles-set-pop').hidden = true;
    titlesOpenSet('', chip.dataset.set);
  });
  document.getElementById('titles-lib-add').addEventListener('click', () => titlesOpenLibEditor(true));
  document.getElementById('titles-lib-edit').addEventListener('click', () => titlesOpenLibEditor(false));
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
