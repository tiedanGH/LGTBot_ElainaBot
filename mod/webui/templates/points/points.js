/* ──── 胜点商店 tab ────
 * 上方商店(商品格子、编辑商品弹窗),下方玩家背包(卡片写胜点与背包物品,编辑背包弹窗;可添加还不在列表里的玩家,筛选、勾选后加入批量调整或批量添加),另有胜点配置、批量调整胜点与批量添加物品三个弹窗;改动接口都回完整 payload,整页重绘。
 * escapeHtml / statusHtml / TOKEN_QS / OPENID_RE / dashConfirm / setBtnBusy 由 main.js 提供。 */

const POINTS_LIST_ROUTE = '__POINTS_LIST_ROUTE__';
const POINTS_SEARCH_ROUTE = '__POINTS_SEARCH_ROUTE__';
const POINTS_CONFIG_ROUTE = '__POINTS_CONFIG_ROUTE__';
const POINTS_APPLY_ROUTE = '__POINTS_APPLY_ROUTE__';
const POINTS_PRODUCTS_ROUTE = '__POINTS_PRODUCTS_ROUTE__';
const POINTS_BACKPACK_ROUTE = '__POINTS_BACKPACK_ROUTE__';
const POINTS_GIVE_ROUTE = '__POINTS_GIVE_ROUTE__';
/* 玩家表一次最多画这么多行,其余靠筛选找 */
const POINTS_ROWS_SHOWN = 500;
const POINTS_OPS = {add: '增加', sub: '减少', set: '设为'};

let pointsData = null;
let pointsChecked = new Set();
/* 胜点配置弹窗的草稿 {reset, values, groups, dirty, msg};null 为关闭 */
let pointsConfigEdit = null;
/* 批量调整弹窗:开关、各行 {openid, name, avatar, points, op, value}、统一操作的输入 */
let pointsBatchOpen = false;
let pointsBatch = [];
let pointsFill = {op: 'add', value: ''};
/* 找玩家框列出的候选 */
let pointsSearchResults = [];

function pointsUrl(route, query) {
  return route + TOKEN_QS + (query ? (TOKEN_QS ? '&' : '?') + query : '');
}

async function pointsPost(route, body) {
  const r = await fetch(pointsUrl(route), {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return r.json();
}

function pointsShowMsg(id, text, kind) {
  const el = document.getElementById(id);
  if (!el) return;
  el.innerHTML = statusHtml(text, kind);
  el.className = 'points-msg dash-msg-' + (kind || 'info');
}

/* 确认弹窗里的玩家:昵称（OpenID） */
function pointsLabel(p) {
  return (p.name || '昵称未知') + '（' + p.openid + '）';
}

/* 确认弹窗里每位玩家一行,最多列 15 行 */
function pointsLines(lines) {
  return lines.slice(0, 15).join('\n') + (lines.length > 15 ? '\n……共 ' + lines.length + ' 位玩家' : '');
}

/* pop 为真时只写昵称,点昵称浮出 OpenID(玩家卡片);否则 OpenID 写在昵称下方 */
function pointsWho(p, pop) {
  return '<div class="points-who">' +
    (p.avatar ? '<img class="points-avatar" src="' + escapeHtml(p.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="points-avatar"></div>') +
    '<div class="points-who-text"><span class="points-name' + (p.name ? '' : ' unknown') + (pop ? ' points-name-pop" title="点击查看 OpenID' : '') + '">' + escapeHtml(p.name || '昵称未知') + '</span>' +
    (pop ? '' : '<span class="points-openid" title="' + escapeHtml(p.openid) + '">' + escapeHtml(p.openid) + '</span>') + '</div></div>';
}

/* OpenID 气泡贴着点击位置浮在上方,不锁整页 */
function pointsPopOpenid(ev, openid) {
  const el = document.getElementById('points-pop');
  el.textContent = openid || '';
  el.hidden = false;
  const left = Math.min(Math.max(8, ev.clientX - el.offsetWidth / 2), window.innerWidth - el.offsetWidth - 8);
  const above = ev.clientY - el.offsetHeight - 10;
  el.style.left = left + 'px';
  el.style.top = (above >= 8 ? above : ev.clientY + 16) + 'px';
}

function pointsModalHead(title, closeAct) {
  return '<div class="points-modal-head"><span class="points-modal-heading">' + title + '</span>' +
    '<button class="points-modal-close" type="button" data-act="' + closeAct + '" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>';
}

function pointsApplyData(d) {
  pointsData = d;
  const current = new Map(d.players.map(p => [p.openid, p.points]));
  pointsChecked = new Set([...pointsChecked].filter(id => current.has(id)));
  /* 批量行里的「当前」跟着最新数据走,没有胜点的就是 0 */
  pointsBatch.forEach(r => { r.points = current.get(r.openid) || 0; });
  pointsRenderSummary();
  shopRenderProducts();
  pointsRenderPlayers();
  if (pointsBatchOpen) pointsRenderBatch();
  shopRenderEdit();
  bagRenderEdit();
  bagRenderGive();
}

/* 拉最新数据整页重绘,成功返回 true */
async function pointsRefresh(btn) {
  if (btn) setBtnBusy(btn, '刷新中……');
  try {
    const r = await fetch(pointsUrl(POINTS_LIST_ROUTE), {cache: 'no-store'});
    const data = await r.json();
    if (data.success) pointsApplyData(data);
    else pointsShowMsg('points-msg', data.message || '刷新失败', 'err');
    return !!data.success;
  } catch (err) {
    pointsShowMsg('points-msg', '刷新失败：' + err.message, 'err');
    return false;
  } finally {
    if (btn) clearBtnBusy(btn);
  }
}

/* 单个编辑与批量调整共用:成功后先跑 onOk 清掉本地草稿,再用回来的 payload 重绘;结果写在 msgId */
async function pointsSubmit(rows, btn, msgId, onOk) {
  setBtnBusy(btn, '保存中……');
  try {
    const data = await pointsPost(POINTS_APPLY_ROUTE, {rows});
    if (!data.success) {
      pointsShowMsg(msgId, data.message || '保存失败', 'err');
      return;
    }
    if (onOk) onOk();
    pointsApplyData(data);
    pointsShowMsg('points-msg', data.message, 'ok');
  } catch (err) {
    pointsShowMsg(msgId, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* 标题栏右侧的配置摘要 */
function pointsRenderSummary() {
  const c = pointsData.config;
  const on = c.values.some(v => v > 0);
  document.getElementById('points-config-summary').textContent =
    (on ? '前 ' + c.values.length + ' 次第一 · 每天 ' + c.reset + ' 重置' : '不发放胜点') + ' · ' + c.groups.length + ' 个群';
}

// ──── 玩家胜点 ────

/* 上面一行勾选、昵称、胜点与编辑,背包里有物品时下面一行行排物品;不能使用的物品虚线框 */
function pointsPlayerCard(p) {
  const id = escapeHtml(p.openid);
  const checked = pointsChecked.has(p.openid);
  const stat = '<div class="points-stat"><div><span class="points-stat-label">胜点</span><span class="points-val">' + escapeHtml(String(p.points)) + '</span></div>' +
    '<div class="points-today">今日第一 ' + escapeHtml(String(p.today || 0)) + ' 次</div></div>';
  const items = p.items || [];
  return '<div class="points-card' + (checked ? ' checked' : '') + '" data-openid="' + id + '"><div class="points-card-head">' +
    '<input class="points-card-check" type="checkbox" data-act="check" data-id="' + id + '"' + (checked ? ' checked' : '') + '>' + pointsWho(p, true) + stat +
    '<button class="dash-btn dash-btn-small" type="button" data-act="bag-edit" data-id="' + id + '"><svg class="ui-icon btn-icon"><use href="#i-edit"/></svg><span class="btn-label">编辑</span></button></div>' +
    (items.length ? '<div class="bag-chips">' + items.map(bagChip).join('') + '</div>' : '') + '</div>';
}

function pointsShownPlayers() {
  const q = (document.getElementById('points-filter').value || '').trim().toLowerCase();
  return pointsData.players.filter(p => !q || (p.name || '').toLowerCase().includes(q) || p.openid.toLowerCase().includes(q) || (p.items || []).some(it => it.name.toLowerCase().includes(q)));
}

function pointsRenderPlayers() {
  const all = pointsData.players;
  const list = pointsShownPlayers();
  const shown = list.slice(0, POINTS_ROWS_SHOWN);
  document.getElementById('points-player-count').textContent = String(all.length);
  const box = document.getElementById('points-players');
  box.innerHTML = shown.length
    ? '<div class="points-grid">' + shown.map(pointsPlayerCard).join('') + '</div>' +
      (list.length > shown.length ? '<div class="points-more">共 ' + list.length + ' 位玩家，只显示前 ' + shown.length + ' 位，其余请筛选查找</div>' : '')
    : '<div class="points-empty">' + (all.length ? '没有匹配的玩家' : '还没有玩家有胜点或背包物品') + '</div>';
  const checkAll = document.querySelector('#tab-points [data-act="check-all"]');
  checkAll.disabled = !shown.length;
  checkAll.checked = shown.length > 0 && shown.every(p => pointsChecked.has(p.openid));
  for (const [act, label] of [['batch-checked', '加入批量调整'], ['give-checked', '加入批量添加']]) {
    const btn = document.querySelector('#tab-points [data-act="' + act + '"]');
    btn.disabled = !pointsChecked.size;
    setBtnIcon(btn, '#i-plus', pointsChecked.size ? label + '（' + pointsChecked.size + '）' : label);
  }
}

// ──── 找玩家:输入 OpenID 直接选中,昵称先列出候选 ────

/* 添加玩家、批量调整、批量添加三处共用,键是 data-finder:提示写在 msg(选中后写在 after),pick 选中一位,full 是人数已满的提示,有 chosen 的可以连续点选、再点取消 */
const POINTS_FINDERS = {
  player: {msg: 'points-msg', after: 'bag-edit-msg', pick: bagOpenPlayer},
  batch: {msg: 'points-batch-msg', pick: u => pointsBatchAddAndShow([u]), full: () => pointsBatch.length >= pointsData.batch_max ? '已达上限，' + pointsLimitMsg('调整') : ''},
  give: {msg: 'bag-give-msg', pick: bagGivePick, full: () => bagGive.players.length >= pointsData.batch_max ? '已达上限，' + pointsLimitMsg('选择') : '', chosen: u => bagGive.players.some(p => p.openid === u.openid)},
};

function pointsFinderHtml(key) {
  return '<div class="points-add-wrap" data-finder="' + key + '">' +
    '<input class="points-input" type="text" placeholder="玩家昵称或 OpenID" autocomplete="off">' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="find"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">添加</span></button>' +
    '<div class="points-add-results" hidden></div></div>';
}

/* 收起候选;没有展开着的返回 false */
function pointsHideResults() {
  const box = document.querySelector('.points-add-results:not([hidden])');
  if (!box) return false;
  box.hidden = true;
  box.innerHTML = '';
  return true;
}

/* 把 fixed 定位的候选贴到输入框下沿 */
function pointsPlaceResults() {
  const box = document.querySelector('.points-add-results:not([hidden])');
  if (!box) return;
  const r = box.parentElement.getBoundingClientRect();
  box.style.left = r.left + 'px';
  box.style.top = (r.bottom + 4) + 'px';
  box.style.width = r.width + 'px';
  box.style.maxHeight = Math.max(120, Math.min(300, window.innerHeight - r.bottom - 16)) + 'px';
}

function pointsRenderResults(wrap) {
  const f = POINTS_FINDERS[wrap.dataset.finder];
  const box = wrap.querySelector('.points-add-results');
  box.innerHTML = pointsSearchResults.map((u, i) =>
    '<button type="button" class="points-add-result' + (f.chosen && f.chosen(u) ? ' chosen' : '') + '" data-idx="' + i + '">' + pointsWho(u) +
    '<span class="points-who-pts">' + (f.chosen && f.chosen(u) ? '已选' : u.exists ? '胜点 ' + escapeHtml(String(u.points)) : '新玩家') + '</span></button>').join('');
  box.hidden = false;
  pointsPlaceResults();
}

async function pointsFind(wrap) {
  const f = POINTS_FINDERS[wrap.dataset.finder];
  const input = wrap.querySelector('input');
  const btn = wrap.querySelector('[data-act="find"]');
  const value = input.value.trim();
  if (btn.disabled) return;
  pointsHideResults();
  const full = f.full ? f.full() : '';
  if (full || !value) {
    pointsShowMsg(f.msg, full || '请输入玩家昵称或 OpenID', full ? 'warn' : 'err');
    return;
  }
  const byId = OPENID_RE.test(value);
  setBtnBusy(btn, '查询中……');
  try {
    const r = await fetch(pointsUrl(POINTS_SEARCH_ROUTE, (byId ? 'openid=' : 'q=') + encodeURIComponent(value)), {cache: 'no-store'});
    const d = await r.json();
    /* 查询时弹窗已关掉 */
    if (!wrap.isConnected) return;
    if (!d.success) {
      pointsShowMsg(f.msg, d.message || '查询失败', 'err');
    } else if (!d.results.length) {
      pointsShowMsg(f.msg, '没有找到昵称匹配的玩家', 'err');
    } else {
      pointsShowMsg(f.msg, '');
      pointsSearchResults = d.results;
      if (!byId) {
        pointsRenderResults(wrap);
        return;
      }
      const u = d.results[0];
      input.value = '';
      if (!f.chosen || !f.chosen(u)) await f.pick(u);
      if (!u.name && !u.exists) pointsShowMsg(f.after || f.msg, '用户数据库里不存在此 OpenID，请确认是否正确', 'warn');
    }
  } catch (err) {
    pointsShowMsg(f.msg, '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function pointsOnFinderClick(ev) {
  const wrap = ev.target.closest('.points-add-wrap');
  if (!wrap) return;
  const item = ev.target.closest('.points-add-result');
  if (!item) {
    if (ev.target.closest('[data-act="find"]')) await pointsFind(wrap);
    return;
  }
  const f = POINTS_FINDERS[wrap.dataset.finder];
  const u = pointsSearchResults[+item.dataset.idx];
  if (f.chosen) {
    f.pick(u);
    pointsRenderResults(wrap);
  } else {
    pointsHideResults();
    wrap.querySelector('input').value = '';
    await f.pick(u);
  }
}

// ──── 胜点配置弹窗 ────

/* 每日胜点:空格、逗号、顿号都算分隔;有不是非负整数的返回 null */
function pointsParseValues(text) {
  const parts = String(text || '').split(/[\s,，、]+/).filter(Boolean);
  return parts.every(s => /^\d+$/.test(s)) ? parts.map(Number) : null;
}

function pointsConfigGroups(e) {
  return e.groups.split('\n').map(s => s.trim()).filter(Boolean);
}

function pointsOpenConfig() {
  const c = pointsData.config;
  pointsConfigEdit = {
    reset: c.reset, values: c.values.join(' '),
    groups: c.groups.map(g => c.group_notes[g] ? g + ' #' + c.group_notes[g] : g).join('\n'), dirty: false,
  };
  pointsRenderConfig();
}

async function pointsCloseConfig() {
  if (pointsConfigEdit && pointsConfigEdit.dirty &&
      !await dashConfirm('胜点配置还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  pointsConfigEdit = null;
  pointsRenderConfig();
}

function pointsRenderConfig() {
  const backdrop = document.getElementById('points-config-backdrop');
  const box = document.getElementById('points-config');
  const e = pointsConfigEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const field = (label, hint, control, head) => '<div class="pcfg-field"><div class="pcfg-head"><span class="pcfg-label"><span class="pcfg-label-text">' + label + '</span></span>' +
    (head || '') + '</div>' + control + '<p class="pcfg-hint">' + hint + '</p></div>';
  box.innerHTML = pointsModalHead('胜点配置', 'config-cancel') +
    '<div class="points-modal-body"><div class="pcfg-form points-config-form">' +
      field('重置时间', '每天这个时间重新计算第几次第一',
        '<input class="pcfg-input points-reset" type="time" data-key="reset" value="' + escapeHtml(e.reset) + '">') +
      field('每日胜点', '数值用空格隔开，当天第 N 次第一获得第 N 个数值，最多 ' + escapeHtml(String(pointsData.values_max)) + ' 个',
        '<input class="pcfg-input dash-mono" type="text" data-key="values" autocomplete="off" value="' + escapeHtml(e.values) + '">') +
      field('开放群聊', '每行一个群 OpenID，行尾可用「空格 + #」添加注释。这些群里计分对局的第一名获得胜点（包括并列）；留空则所有群都不发放',
        '<textarea class="pcfg-input" rows="5" data-key="groups" spellcheck="false" placeholder="每行一个群 OpenID">' + escapeHtml(e.groups) + '</textarea>',
        '<span class="pcfg-count points-config-groups-count">' + pointsConfigGroups(e).length + ' 个群</span>') +
    '</div></div>' +
    '<div class="points-modal-foot">' +
      '<span id="points-config-msg" class="points-msg"></span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="config-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="config-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>';
}

/* 输入只改草稿与群数,不重绘(重绘会让输入框丢焦点) */
function pointsOnConfigInput(ev) {
  const key = ev.target.dataset.key;
  if (!key || !pointsConfigEdit) return;
  pointsConfigEdit[key] = ev.target.value;
  pointsConfigEdit.dirty = true;
  if (key === 'groups') document.querySelector('#points-config .points-config-groups-count').textContent = pointsConfigGroups(pointsConfigEdit).length + ' 个群';
}

async function pointsSaveConfig(btn) {
  const e = pointsConfigEdit;
  const values = pointsParseValues(e.values);
  if (!e.reset) {
    pointsShowMsg('points-config-msg', '请填写重置时间', 'err');
    return;
  }
  if (values === null) {
    pointsShowMsg('points-config-msg', '每日胜点只能填写整数，用空格隔开', 'err');
    return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await pointsPost(POINTS_CONFIG_ROUTE, {reset: e.reset, values, groups: pointsConfigGroups(e)});
    if (!data.success) {
      pointsShowMsg('points-config-msg', data.message || '保存失败', 'err');
      return;
    }
    pointsConfigEdit = null;
    pointsRenderConfig();
    pointsApplyData(data);
    pointsShowMsg('points-msg', data.message, 'ok');
  } catch (err) {
    pointsShowMsg('points-config-msg', '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

function pointsOnConfigClick(ev) {
  const el = ev.target.closest('[data-act]');
  if (!el || el.disabled) return;
  if (el.dataset.act === 'config-cancel') pointsCloseConfig();
  else if (el.dataset.act === 'config-save') pointsSaveConfig(el);
}

// ──── 批量调整弹窗 ────

function pointsLimitMsg(verb) {
  return '一次最多' + verb + ' ' + pointsData.batch_max + ' 位玩家';
}

/* 往批量调整 / 批量添加里加玩家,已在里面的跳过,extra 是每行另带的字段;返回超出一次上限、没能加入的玩家 */
function pointsJoin(list, players, extra) {
  const rest = [];
  for (const p of players) {
    if (list.some(r => r.openid === p.openid)) continue;
    if (list.length >= pointsData.batch_max) rest.push(p);
    else list.push(Object.assign({openid: p.openid, name: p.name || '', avatar: p.avatar || ''}, extra ? extra(p) : {}));
  }
  return rest;
}

function pointsBatchAdd(players) {
  return pointsJoin(pointsBatch, players, p => ({points: p.points || 0, op: 'add', value: ''}));
}

function pointsBatchAddAndShow(players) {
  const rest = pointsBatchAdd(players);
  pointsRenderBatch();
  if (rest.length) pointsShowMsg('points-batch-msg', pointsLimitMsg('调整'), 'warn');
}

/* 这一行调整后的胜点;数值没填或不是非负整数时返回 null */
function pointsBatchAfter(r) {
  if (!/^\d+$/.test(String(r.value).trim())) return null;
  const v = Number(r.value);
  return r.op === 'add' ? r.points + v : r.op === 'sub' ? r.points - v : v;
}

function pointsAfterHtml(r) {
  const after = pointsBatchAfter(r);
  if (after === null) return '<span class="points-after">—</span>';
  const cls = after < 0 ? 'bad' : after > r.points ? 'up' : after < r.points ? 'down' : '';
  return '<span class="points-after ' + cls + '">' + escapeHtml(String(after)) + '</span>';
}

function pointsOpsSelect(cur, attrs) {
  return '<select class="pcfg-input points-op" ' + attrs + '>' +
    Object.entries(POINTS_OPS).map(([k, label]) => '<option value="' + k + '"' + (cur === k ? ' selected' : '') + '>' + label + '</option>').join('') + '</select>';
}

function pointsOpenBatch() {
  pointsBatchOpen = true;
  pointsRenderBatch();
}

async function pointsCloseBatch() {
  if (pointsBatch.length && !await dashConfirm('批量调整还没有执行，确定放弃？', {level: 'warn', okText: '放弃'})) return;
  pointsBatchOpen = false;
  pointsBatch = [];
  pointsFill = {op: 'add', value: ''};
  pointsRenderBatch();
}

function pointsRenderBatch() {
  const backdrop = document.getElementById('points-batch-backdrop');
  const box = document.getElementById('points-batch');
  backdrop.hidden = !pointsBatchOpen;
  if (!pointsBatchOpen) {
    box.innerHTML = '';
    return;
  }
  const rows = pointsBatch.length
    ? '<div class="points-table-wrap"><table class="points-table"><thead><tr><th>玩家</th><th class="points-num">当前</th><th>操作</th><th>数值</th><th class="points-num">调整后</th><th class="points-ops"></th></tr></thead><tbody>' +
      pointsBatch.map((r, i) => '<tr data-idx="' + i + '">' +
        '<td>' + pointsWho(r) + '</td>' +
        '<td class="points-num">' + escapeHtml(String(r.points)) + '</td>' +
        '<td>' + pointsOpsSelect(r.op, 'data-field="op"') + '</td>' +
        '<td><input class="pcfg-input points-value" type="number" min="0" step="1" data-field="value" value="' + escapeHtml(String(r.value)) + '"></td>' +
        '<td class="points-num" data-after>' + pointsAfterHtml(r) + '</td>' +
        '<td class="points-ops"><button class="dash-btn dash-btn-small" type="button" data-act="batch-remove"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">移除</span></button></td>' +
      '</tr>').join('') + '</tbody></table></div>'
    : '<div class="points-empty">还没有加入玩家</div>';
  box.innerHTML = pointsModalHead('批量调整胜点' + (pointsBatch.length ? '（' + pointsBatch.length + '）' : ''), 'batch-cancel') +
    '<div class="points-modal-body">' +
      '<p class="points-hint">为多位玩家分别增加、减少或设定胜点：在玩家列表勾选后加入，或按昵称 / OpenID 添加；执行前会再确认一次。</p>' +
      '<div class="points-toolbar">' + pointsFinderHtml('batch') +
      '<span class="points-fill">统一操作' + pointsOpsSelect(pointsFill.op, 'data-fill="op"') +
        '<input class="pcfg-input points-value" type="number" min="0" step="1" data-fill="value" value="' + escapeHtml(pointsFill.value) + '">' +
        '<button class="dash-btn dash-btn-small" type="button" data-act="batch-fill"><span class="btn-label">应用全部</span></button></span>' +
      '</div>' +
      rows +
    '</div>' +
    '<div class="points-modal-foot">' +
      '<span id="points-batch-msg" class="points-msg"></span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="batch-clear"' + (pointsBatch.length ? '' : ' disabled') + '><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">清空</span></button>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="batch-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="batch-apply"' + (pointsBatch.length ? '' : ' disabled') + '><svg class="ui-icon btn-icon"><use href="#i-check"/></svg><span class="btn-label">执行调整</span></button>' +
    '</div>';
}

/* 改操作或数值时只更新这一行的「调整后」与统一操作的草稿,不重绘(重绘会让输入框丢焦点) */
function pointsOnBatchInput(ev) {
  const fill = ev.target.dataset.fill;
  if (fill) {
    pointsFill[fill] = ev.target.value;
    return;
  }
  const field = ev.target.dataset.field;
  const tr = ev.target.closest('tr[data-idx]');
  const r = tr && pointsBatch[+tr.dataset.idx];
  if (!field || !r) return;
  r[field] = ev.target.value;
  tr.querySelector('[data-after]').innerHTML = pointsAfterHtml(r);
}

async function pointsBatchApply(btn) {
  const rows = [];
  for (let i = 0; i < pointsBatch.length; i++) {
    const r = pointsBatch[i];
    const after = pointsBatchAfter(r);
    if (after === null) {
      pointsShowMsg('points-batch-msg', '第 ' + (i + 1) + ' 行的数值应为不小于 0 的整数', 'err');
      return;
    }
    if (after < 0) {
      pointsShowMsg('points-batch-msg', '第 ' + (i + 1) + ' 行减少后胜点为负数', 'err');
      return;
    }
    rows.push({openid: r.openid, op: r.op, value: Number(r.value)});
  }
  const lines = pointsBatch.map(r => pointsLabel(r) + '：' + r.points + ' → ' + pointsBatchAfter(r));
  if (!await dashConfirm('确认执行批量调整？\n\n' + pointsLines(lines), {level: 'warn', okText: '执行'})) return;
  await pointsSubmit(rows, btn, 'points-batch-msg', () => {
    pointsBatch = [];
    pointsBatchOpen = false;
    pointsFill = {op: 'add', value: ''};
    pointsRenderBatch();
  });
}

async function pointsOnBatchClick(ev) {
  const el = ev.target.closest('[data-act]');
  if (!el || el.disabled) return;
  const act = el.dataset.act;
  if (act === 'batch-cancel') {
    await pointsCloseBatch();
  } else if (act === 'batch-remove') {
    pointsBatch.splice(+el.closest('tr[data-idx]').dataset.idx, 1);
    pointsRenderBatch();
  } else if (act === 'batch-fill') {
    pointsBatch.forEach(r => { r.op = pointsFill.op; r.value = pointsFill.value; });
    pointsRenderBatch();
  } else if (act === 'batch-clear') {
    pointsBatch = [];
    pointsRenderBatch();
  } else if (act === 'batch-apply') {
    await pointsBatchApply(el);
  }
}

// ──── 商品图标:几何与机器人图片里的一致(users/shop_image.py) ────

/* 头衔包的分类,键见 shopGroup;只有限定头衔的分类是限定头衔包 */
const SHOP_GROUPS = {category: '分类头衔包', color: '颜色头衔包', limited: '限定头衔包'};
/* 面板发的自定义物品,图案不同,都不能使用 */
const SHOP_CUSTOMS = {medal: '奖章', custom: '物品'};
/* 放入物品时的分类,比商品多一类 */
const BAG_GROUPS = Object.assign({}, SHOP_GROUPS, {custom: '自定义物品'});
/* 头衔包此刻的类型(后端 shop.describe 附上的 flavor),随头衔库与限定库实时变化 */
const SHOP_FLAVORS = {long: '长期头衔包', event: '活动头衔包', limited: '限定头衔包', color: '颜色头衔包'};
/* 分类包三张卡片的颜色:前、左后、右后,取头衔颜色的默认值(从左到右:长期紫蓝粉、活动蓝粉红、限定黄红橙) */
const SHOP_FAN = {
  long: ['#2980B9', '#8E44AD', '#E84393'],
  event: ['#E84393', '#2980B9', '#E74C3C'],
  limited: ['#E74C3C', '#F1C40F', '#FF8C00'],
};

function shopRgb(hex) {
  const m = /^#?([0-9a-fA-F]{6})$/.exec(String(hex || ''));
  const n = m ? parseInt(m[1], 16) : 0x808080;
  return [n >> 16 & 255, n >> 8 & 255, n & 255];
}

function shopMix(hex, to, k) {
  const a = shopRgb(hex), b = shopRgb(to);
  return '#' + a.map((v, i) => Math.round(v + (b[i] - v) * k).toString(16).padStart(2, '0')).join('');
}

function shopLuma(hex) {
  const c = shopRgb(hex);
  return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2];
}

/* 卡片上问号的颜色:亮底用深色,暗底用白色 */
function shopOn(hex) {
  return shopLuma(hex) > 160 ? '#1F2433' : '#FFFFFF';
}

/* 草稿行的类型:颜色包恒为 color,分类包查后端给的 packs,查不到沿用原来的 */
function shopFlavor(r) {
  if (r.kind === 'color') return 'color';
  if (r.kind !== 'category') return '';
  const p = pointsData.packs.find(x => x.kind === r.kind && x.value === r.value);
  return p ? p.flavor : r.flavor || 'event';
}

/* 头衔包属于哪个分类 */
function shopGroup(r) {
  return shopFlavor(r) === 'limited' ? 'limited' : r.kind;
}

/* 这个分类下能上架的头衔包 */
function shopPacks(group) {
  return pointsData.packs.filter(p => shopGroup(p) === group);
}

/* 分类下拉框的选项,list 列出分类下的东西,一个都没有的置灰 */
function shopGroupOptions(groups, cur, list) {
  return Object.entries(groups).map(([k, label]) => {
    const none = !list(k).length;
    return '<option value="' + k + '"' + (k === cur ? ' selected' : '') + (none ? ' disabled' : '') + '>' + label + (none ? '（暂无）' : '') + '</option>';
  }).join('');
}

/* 粗问号,h 是字高,几何与机器人图片一致(shop_image._qmark_path):圆弧钩子、斜向中线的竖笔、圆点;角度同 PIL(逆时针为正,负的向右偏),SVG 里取反 */
function shopQmark(cx, cy, h, rot, fill) {
  const r = 0.24 * h, oy = cy - 0.195 * h;
  const at = a => (cx + r * Math.cos(a * Math.PI / 180)).toFixed(2) + ' ' + (oy + r * Math.sin(a * Math.PI / 180)).toFixed(2);
  return '<g transform="rotate(' + (-rot) + ' ' + cx + ' ' + cy + ')">' +
    '<path d="M' + at(170) + ' A' + r.toFixed(2) + ' ' + r.toFixed(2) + ' 0 1 1 ' + at(410) + ' L' + cx + ' ' + (cy + 0.08 * h).toFixed(2) + ' L' + cx + ' ' + (cy + 0.14 * h).toFixed(2) +
    '" fill="none" stroke="' + fill + '" stroke-width="' + (0.22 * h).toFixed(2) + '" stroke-linecap="round" stroke-linejoin="round"/>' +
    '<circle cx="' + cx + '" cy="' + (cy + 0.42 * h).toFixed(2) + '" r="' + (0.115 * h).toFixed(2) + '" fill="' + fill + '"/></g>';
}

/* 一张白边圆角卡片,绕底部中点转 angle 度(逆时针为正,同 PIL) */
function shopCard(x, y, w, h, fill, marks, angle, shadow) {
  let s = '<g' + (angle ? ' transform="rotate(' + (-angle) + ' 50 98)"' : '') + '>';
  if (shadow) s += '<rect x="' + (x + 3) + '" y="' + (y + 3) + '" width="' + w + '" height="' + h + '" rx="8" fill="#000000" fill-opacity="0.18"/>';
  s += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="8" fill="' + fill + '" stroke="#FFFFFF" stroke-width="3"/>';
  return s + marks.map(m => shopQmark(...m)).join('') + '</g>';
}

/* 自定义奖章:白边的金色花边圆章,牌面一颗五角星,下面两条开叉的红飘带;几何与机器人图片一致(shop_image._medal) */
const SHOP_MEDAL = (() => {
  const at = (r, deg, cy) => (50 + r * Math.cos(deg * Math.PI / 180)).toFixed(2) + ' ' + (cy + r * Math.sin(deg * Math.PI / 180)).toFixed(2);
  /* 花边:12 段半径 r 的圆弧首尾相接,圆心都离中心 d */
  const petals = (d, r) => {
    const t = Math.PI / 12, joint = d * Math.cos(t) + Math.sqrt(r * r - (d * Math.sin(t)) ** 2);
    return 'M' + at(joint, -15, 41) + Array.from({length: 12}, (_, i) => 'A' + r + ' ' + r + ' 0 0 1 ' + at(joint, 30 * i + 15, 41)).join('') + 'Z';
  };
  const star = 'M' + Array.from({length: 10}, (_, i) => at(i % 2 ? 4.5 : 10.6, 36 * i - 90, 41.6)).join('L') + 'Z';
  return '<path d="M35.5 49L52 54.5L43.5 85L36.5 77.5L27 79.5Z" fill="#C0392B"/><path d="M64.5 49L48 54.5L56.5 85L63.5 77.5L73 79.5Z" fill="#E74C3C"/>' +
    '<circle cx="53" cy="44" r="25" fill="#000000" fill-opacity="0.18"/><path d="' + petals(20, 7.7) + '" fill="#FFFFFF"/><path d="' + petals(19.2, 5.8) + '" fill="#F5B301"/>' +
    '<circle cx="50" cy="41" r="14.7" fill="#E89C00" stroke="#FFFFFF" stroke-width="1.6"/><path d="' + star + '" fill="#FFFFFF"/>';
})();

/* 分类包三张散开的卡片,颜色包一张该颜色的卡片,自定义奖章画奖章,自定义与认不出的物品画灰色问号方块;颜色先规整成 #rrggbb,数据里的颜色不原样拼进 SVG */
function shopIconSvg(item, size) {
  const flavor = item.flavor !== undefined ? item.flavor : shopFlavor(item);
  let s = '<svg class="shop-icon" viewBox="0 0 100 100" width="' + size + '" height="' + size + '" aria-hidden="true">';
  if (SHOP_FAN[flavor]) {
    const [front, left, right] = SHOP_FAN[flavor];
    const mark = shopOn(front);
    s += shopCard(27, 15, 46, 65, left, [[50, 32, 16, 14, shopOn(left)]], 20) +
      shopCard(27, 15, 46, 65, right, [[50, 32, 16, -18, shopOn(right)]], -20) +
      shopCard(27, 15, 46, 65, front, [[50, 49, 40, -12, mark], [64, 23, 12, 18, shopMix(front, mark, 0.6)]], 0, true);
  } else if (flavor === 'color') {
    const c = shopMix(((pointsData && pointsData.colors) || {})[item.value] || '#808080', '#000000', 0);
    const mark = shopOn(c);
    s += shopCard(27, 14, 46, 68, c, [[49, 49, 40, -12, mark], [64, 23, 12, 18, shopMix(c, mark, 0.6)]], 0, true);
  } else if (item.kind === 'medal') {
    s += SHOP_MEDAL;
  } else {
    s += '<rect x="22" y="22" width="62" height="62" rx="15" fill="#000000" fill-opacity="0.18"/>' +
      '<rect x="19" y="19" width="62" height="62" rx="15" fill="#9CA3AF" stroke="#FFFFFF" stroke-width="3"/>' + shopQmark(50, 50, 40, 0, '#FFFFFF');
  }
  return s + '</svg>';
}

/* 物品此刻的类型名;头衔包没有可获得的头衔时是「无法使用」,自定义与认不出的是「不可使用」 */
function shopStateLabel(it) {
  if (it.usable) return SHOP_FLAVORS[it.flavor] || '';
  return it.flavor ? '无法使用' : '不可使用';
}

// ──── 商店:商品格子 ────

function shopRenderProducts() {
  const list = pointsData.products || [];
  document.getElementById('shop-product-count').textContent = String(list.length);
  document.getElementById('shop-products').innerHTML = list.length
    ? '<div class="shop-grid">' + list.map((p, i) => '<div class="shop-tile' + (p.usable ? '' : ' unusable') + '"><span class="shop-index">' + (i + 1) + '</span>' + shopIconSvg(p, 64) +
      '<div class="shop-name">' + escapeHtml(p.name) + '</div><div class="shop-price">' + escapeHtml(String(p.price)) + ' 胜点</div>' +
      '<div class="shop-scope">' + escapeHtml(SHOP_FLAVORS[p.flavor] || '') + ' · ' + escapeHtml(p.value) + (p.usable ? '' : ' · <span class="shop-off">无法使用</span>') + '</div></div>').join('') + '</div>'
    : '<div class="points-empty">商店里还没有商品，点「编辑商品」上架头衔包</div>';
}

// ──── 编辑商品弹窗:上架、修改、下架,拖动排序 ────

/* 商品草稿 {rows: [{kind, value, name, price}], dirty, msg};名称空着保存时用默认名;价格存输入框原文;null 为关闭 */
let shopEdit = null;

function shopDefaultName(r) {
  return r.value ? (r.kind === 'color' ? r.value + '色头衔包' : r.value + '头衔包') : '';
}

function shopOpenEdit() {
  shopEdit = {rows: (pointsData.products || []).map(p => ({kind: p.kind, value: p.value, name: p.name, price: String(p.price), flavor: p.flavor})), dirty: false, msg: null};
  shopRenderEdit();
}

async function shopCloseEdit() {
  if (shopEdit && shopEdit.dirty && !await dashConfirm('商品还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  shopEdit = null;
  shopRenderEdit();
}

/* 只列同一分类下能上架的;已上架但已经选不了的保留在最前,保存时由后端拦下 */
function shopValueSelect(r) {
  const opts = shopPacks(shopGroup(r)).map(p => p.value);
  if (!opts.includes(r.value)) opts.unshift(r.value);
  return '<select class="pcfg-input shop-edit-value" data-field="value">' +
    opts.map(v => '<option value="' + escapeHtml(v) + '"' + (v === r.value ? ' selected' : '') + '>' + escapeHtml(v) + '</option>').join('') + '</select>';
}

function shopRenderEdit() {
  const backdrop = document.getElementById('shop-edit-backdrop');
  const box = document.getElementById('shop-edit');
  const e = shopEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const max = pointsData.shop_max || {};
  const rows = e.rows.map((r, i) => '<div class="sort-row shop-edit-row" data-row="' + i + '">' + sortGrip() + shopIconSvg({kind: r.kind, value: r.value, flavor: shopFlavor(r)}, 30) +
    '<select class="pcfg-input shop-edit-kind" data-field="group">' + shopGroupOptions(SHOP_GROUPS, shopGroup(r), shopPacks) + '</select>' + shopValueSelect(r) +
    '<input class="pcfg-input shop-edit-name" type="text" data-field="name" maxlength="' + escapeHtml(String(max.name || 12)) + '" placeholder="' + escapeHtml(shopDefaultName(r)) + '" value="' + escapeHtml(r.name) + '" autocomplete="off">' +
    '<span class="shop-edit-price"><input class="pcfg-input" type="number" min="1" step="1" data-field="price" value="' + escapeHtml(r.price) + '"><span>胜点</span></span>' +
    '<button class="dash-btn dash-btn-small shop-row-del" type="button" data-act="shop-del" title="下架"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg></button></div>').join('');
  const full = e.rows.length >= (max.products || 100);
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box, pointsModalHead('编辑商品', 'shop-cancel') +
    '<div class="points-modal-body">' +
      '<p class="points-hint">拖动左侧把手排序，序号即购买时的序号。只有限定头衔的分类归为限定头衔包，只有限定头衔的颜色不能上架</p>' +
      (rows ? '<div class="sort-list">' + rows + '</div>' : '<div class="points-empty">还没有商品</div>') +
      '<div><button class="dash-btn dash-btn-small" type="button" data-act="shop-add"' + (!pointsData.packs.length ? ' disabled title="头衔库里还没有头衔"' : full ? ' disabled title="商品已达上限"' : '') + '>' +
        '<svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">上架商品</span></button></div>' +
    '</div>' +
    '<div class="points-modal-foot">' +
      '<span id="shop-edit-msg" class="points-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="shop-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="shop-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.points-modal-body');
}

function shopEditMsg(text, kind) {
  shopEdit.msg = [text, kind];
  pointsShowMsg('shop-edit-msg', text, kind);
}

async function shopSaveEdit(btn) {
  const e = shopEdit;
  const rows = [];
  for (const [i, r] of e.rows.entries()) {
    if (!/^\d+$/.test(r.price.trim()) || Number(r.price) < 1) {
      shopEditMsg('第 ' + (i + 1) + ' 个商品的价格应为正整数', 'err');
      return;
    }
    rows.push({kind: r.kind, value: r.value, name: r.name.trim(), price: Number(r.price)});
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await pointsPost(POINTS_PRODUCTS_ROUTE, {products: rows});
    if (!data.success) {
      shopEditMsg(data.message || '保存失败', 'err');
      return;
    }
    shopEdit = null;
    pointsApplyData(data);
    pointsShowMsg('shop-msg', data.message, 'ok');
  } catch (err) {
    shopEditMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function shopOnEditClick(ev) {
  const el = ev.target.closest('[data-act]');
  const e = shopEdit;
  if (!el || el.disabled || !e) return;
  if (el.dataset.act === 'shop-add') {
    const p = Object.keys(SHOP_GROUPS).flatMap(shopPacks)[0];
    e.rows.push({kind: p.kind, value: p.value, name: '', price: '10', flavor: p.flavor});
    e.dirty = true;
    shopRenderEdit();
  } else if (el.dataset.act === 'shop-del') {
    e.rows.splice(+el.closest('.sort-row').dataset.row, 1);
    e.dirty = true;
    shopRenderEdit();
  } else if (el.dataset.act === 'shop-cancel') {
    await shopCloseEdit();
  } else if (el.dataset.act === 'shop-save') {
    await shopSaveEdit(el);
  }
}

/* 名称与价格只改草稿;换了分类或范围就重绘,名称还是原来的默认名时跟着换成新的默认名 */
function shopOnEditInput(ev) {
  const e = shopEdit;
  const t = ev.target;
  const row = t.closest('.sort-row');
  if (!e || !row || !t.dataset.field) return;
  const r = e.rows[+row.dataset.row];
  e.dirty = true;
  if (t.dataset.field === 'name' || t.dataset.field === 'price') {
    r[t.dataset.field] = t.value;
    return;
  }
  if (ev.type !== 'change') return;
  const oldDefault = shopDefaultName(r);
  if (t.dataset.field === 'group') {
    const p = shopPacks(t.value)[0];
    Object.assign(r, {kind: p.kind, value: p.value, flavor: p.flavor});
  } else {
    r.value = t.value;
  }
  if (r.name.trim() === oldDefault) r.name = '';
  shopRenderEdit();
}

// ──── 编辑背包弹窗:胜点、物品数量与排序,按分类放入头衔包与自定义物品 ────

/* 背包草稿 {openid, name, avatar, today, isNew, points, items: [{kind, value, name, count}], group, pick, custom, addCount, dirty, msg};数值存输入框原文,isNew 是还不在列表里的玩家;null 为关闭 */
let bagEdit = null;

function bagChip(it) {
  return '<span class="bag-chip' + (it.usable ? '' : ' unusable') + '" title="' + escapeHtml(shopStateLabel(it)) + '">' + shopIconSvg(it, 18) +
    '<span class="bag-chip-name">' + escapeHtml(it.name) + '</span>' + (it.count > 1 ? '<span class="bag-chip-n">×' + escapeHtml(String(it.count)) + '</span>' : '') + '</span>';
}

/* 放入物品一栏的草稿:默认选第一个有东西的分类,pick 是物品在 bagPicks 里的序号 */
function bagAddDraft() {
  return {group: Object.keys(BAG_GROUPS).find(g => bagPicks(g).length), pick: '0', custom: '', addCount: '1'};
}

/* 这个分类下可以放入的物品:有可获得头衔的头衔包都列,不用上架;商店里另起了名字的排在同一种后面 */
function bagPicks(group) {
  if (group === 'custom') return Object.entries(SHOP_CUSTOMS).map(([kind, label]) => ({kind, value: '', flavor: '', usable: false, label: label + '（不可使用）'}));
  const out = [];
  for (const p of shopPacks(group).filter(p => p.usable)) {
    out.push(Object.assign({label: p.name}, p));
    for (const x of pointsData.products) {
      if (x.kind === p.kind && x.value === p.value && x.name !== p.name) out.push(Object.assign({label: x.name + '（' + x.value + '）'}, x));
    }
  }
  return out;
}

/* 换分类时从第一个物品选起 */
function bagChoose(e, field, value) {
  e[field] = value;
  if (field === 'group') e.pick = '0';
}

/* 一行物品:图标、名称(自定义的可改)、类型、数量与移除;grip 为真时行首带排序把手 */
function bagItemRow(it, i, grip) {
  return '<div class="sort-row bag-edit-row" data-row="' + i + '">' + (grip ? sortGrip() : '') + shopIconSvg(it, 30) +
    (SHOP_CUSTOMS[it.kind]
      ? '<input class="pcfg-input bag-edit-name" type="text" data-field="name" maxlength="' + escapeHtml(String(pointsData.shop_max.name)) + '" value="' + escapeHtml(it.name) + '" autocomplete="off">'
      : '<span class="bag-edit-name">' + escapeHtml(it.name) + '</span>') +
    '<span class="bag-edit-kind">' + escapeHtml(shopStateLabel(it)) + '</span>' +
    '<span class="bag-edit-count">×<input class="pcfg-input" type="number" min="1" step="1" data-field="count" value="' + escapeHtml(it.count) + '"></span>' +
    '<button class="dash-btn dash-btn-small shop-row-del" type="button" data-act="bag-del" title="移除"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg></button></div>';
}

/* 放入物品一栏:先选分类再选物品,自定义物品另填名称,最后填数量 */
function bagAddBar(e, label) {
  const picks = bagPicks(e.group);
  const custom = e.group === 'custom' ? SHOP_CUSTOMS[picks[+e.pick].kind] : '';
  return '<div class="bag-add"><select class="pcfg-input bag-add-group" data-field="group" aria-label="物品分类">' + shopGroupOptions(BAG_GROUPS, e.group, bagPicks) + '</select>' +
    '<select class="pcfg-input bag-add-pick" data-field="pick" aria-label="物品">' + picks.map((p, i) => '<option value="' + i + '"' + (e.pick === String(i) ? ' selected' : '') + '>' + escapeHtml(p.label) + '</option>').join('') + '</select>' +
    (custom ? '<input class="pcfg-input bag-add-name" type="text" data-field="custom" maxlength="' + escapeHtml(String(pointsData.shop_max.name)) + '" placeholder="' + custom + '名称" value="' + escapeHtml(e.custom) + '" autocomplete="off">' : '') +
    '<span class="bag-edit-count">×<input class="pcfg-input" type="number" min="1" step="1" data-field="addCount" value="' + escapeHtml(e.addCount) + '"></span>' +
    '<button class="dash-btn dash-btn-small" type="button" data-act="bag-add"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">' + label + '</span></button></div>';
}

/* 放进草稿:同一种物品(类型、范围、名称都一样)加数量,否则排到最后;放不了时返回原因 */
function bagAddItem(e) {
  const max = pointsData.shop_max;
  const n = e.addCount.trim();
  if (!/^\d+$/.test(n) || Number(n) < 1) return '数量应为正整数';
  const p = bagPicks(e.group)[+e.pick];
  if (!p) return '请重新选择要放入的物品';
  const custom = SHOP_CUSTOMS[p.kind];
  if (custom && !e.custom.trim()) return '请填写' + custom + '名称';
  const item = {kind: p.kind, value: p.value, name: custom ? e.custom.trim() : p.name, flavor: p.flavor, usable: p.usable};
  const same = e.items.find(it => it.kind === item.kind && it.value === item.value && it.name === item.name);
  if (!same && e.items.length >= max.items) return '背包最多放 ' + max.items + ' 种物品';
  if ((same ? Number(same.count) || 0 : 0) + Number(n) > max.count) return '每种物品最多 ' + max.count + ' 个';
  if (same) same.count = String((Number(same.count) || 0) + Number(n));
  else e.items.push(Object.assign(item, {count: n}));
  e.custom = '';
  return '';
}

/* 草稿里的物品整理成提交的格式;有一项不合法时返回原因 */
function bagCollect(items) {
  const max = pointsData.shop_max.count;
  const out = [];
  for (const [i, it] of items.entries()) {
    if (!/^\d+$/.test(it.count.trim()) || Number(it.count) < 1 || Number(it.count) > max) return '第 ' + (i + 1) + ' 个物品的数量应为 1–' + max + ' 的整数';
    if (!it.name.trim()) return '第 ' + (i + 1) + ' 个物品还没有名称';
    out.push({kind: it.kind, value: it.value || '', name: it.name.trim(), count: Number(it.count)});
  }
  return out;
}

function bagOpenEdit(p, isNew) {
  bagEdit = Object.assign({openid: p.openid, name: p.name, avatar: p.avatar, today: p.today, isNew: !!isNew, points: String(p.points),
                           items: p.items.map(it => Object.assign({}, it, {count: String(it.count)})), dirty: false, msg: null}, bagAddDraft());
  bagRenderEdit();
}

/* 添加玩家:已有胜点或背包物品的先刷新再打开,免得拿旧数据盖掉;其余从 0 胜点、空背包开始 */
async function bagOpenPlayer(u) {
  if (u.exists && !await pointsRefresh()) return;
  const p = pointsData.players.find(x => x.openid === u.openid);
  bagOpenEdit(p || Object.assign({}, u, {points: 0, items: []}), !p);
}

async function bagCloseEdit() {
  if (bagEdit && bagEdit.dirty && !await dashConfirm('背包还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
  bagEdit = null;
  bagRenderEdit();
}

function bagRenderEdit() {
  const backdrop = document.getElementById('bag-edit-backdrop');
  const box = document.getElementById('bag-edit');
  const e = bagEdit;
  backdrop.hidden = !e;
  if (!e) {
    box.innerHTML = '';
    return;
  }
  const rows = e.items.map((it, i) => bagItemRow(it, i, true)).join('');
  const msg = e.msg || ['', 'info'];
  renderKeepScroll(box, pointsModalHead('编辑背包', 'bag-cancel') +
    '<div class="points-modal-body">' +
      '<div class="bag-edit-who">' + pointsWho(e) + '<span class="bag-edit-points">胜点<input class="pcfg-input points-value" type="number" min="0" step="1" data-field="points" value="' + escapeHtml(e.points) + '"></span>' +
        '<span class="points-today">今日第一 ' + escapeHtml(String(e.today || 0)) + ' 次</span></div>' +
      '<p class="points-hint">拖动左侧把手排序，序号即使用时的序号；头衔包不用上架，有可获得的头衔就能放入，自定义物品与奖章不能使用</p>' +
      (rows ? '<div class="sort-list">' + rows + '</div>' : '<div class="points-empty">背包是空的</div>') +
      bagAddBar(e, '放入背包') +
    '</div>' +
    '<div class="points-modal-foot">' +
      '<span id="bag-edit-msg" class="points-msg dash-msg-' + msg[1] + '">' + statusHtml(msg[0], msg[1]) + '</span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="bag-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="bag-save"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
    '</div>', '.points-modal-body');
}

function bagEditMsg(text, kind) {
  bagEdit.msg = [text, kind];
  pointsShowMsg('bag-edit-msg', text, kind);
}

async function bagSaveEdit(btn) {
  const e = bagEdit;
  if (!/^\d+$/.test(e.points.trim())) {
    bagEditMsg('胜点应为不小于 0 的整数', 'err');
    return;
  }
  const items = bagCollect(e.items);
  if (typeof items === 'string') {
    bagEditMsg(items, 'err');
    return;
  }
  if (e.isNew && !items.length && !Number(e.points)) {
    bagEditMsg('请放入物品或填写胜点', 'err');
    return;
  }
  setBtnBusy(btn, '保存中……');
  try {
    const data = await pointsPost(POINTS_BACKPACK_ROUTE, {openid: e.openid, points: Number(e.points), items});
    if (!data.success) {
      bagEditMsg(data.message || '保存失败', 'err');
      return;
    }
    bagEdit = null;
    pointsApplyData(data);
    pointsShowMsg('points-msg', data.message, 'ok');
  } catch (err) {
    bagEditMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function bagOnEditClick(ev) {
  const el = ev.target.closest('[data-act]');
  const e = bagEdit;
  if (!el || el.disabled || !e) return;
  if (el.dataset.act === 'bag-add') {
    const err = bagAddItem(e);
    if (err) {
      bagEditMsg(err, 'err');
      return;
    }
    e.dirty = true;
    e.msg = null;
    bagRenderEdit();
  } else if (el.dataset.act === 'bag-del') {
    e.items.splice(+el.closest('.sort-row').dataset.row, 1);
    e.dirty = true;
    bagRenderEdit();
  } else if (el.dataset.act === 'bag-cancel') {
    await bagCloseEdit();
  } else if (el.dataset.act === 'bag-save') {
    await bagSaveEdit(el);
  }
}

/* 输入只改草稿;换了要放入的分类或物品才重绘 */
function bagOnEditInput(ev) {
  const e = bagEdit;
  const t = ev.target;
  const f = t.dataset.field;
  if (!e || !f) return;
  const row = t.closest('.sort-row');
  if (row) {
    e.items[+row.dataset.row][f] = t.value;
    e.dirty = true;
  } else if (f === 'group' || f === 'pick') {
    if (ev.type === 'change') {
      bagChoose(e, f, t.value);
      bagRenderEdit();
    }
  } else {
    e[f] = t.value;
    if (f === 'points') e.dirty = true;
  }
}

// ──── 批量添加弹窗:同样的物品放进多位玩家的背包 ────

/* 批量添加草稿 {players: [{openid, name, avatar}], items: [{kind, value, name, count}], group, pick, custom, addCount};null 为关闭 */
let bagGive = null;

function bagOpenGive() {
  bagGive = Object.assign({players: [], items: []}, bagAddDraft());
  bagRenderGive();
}

async function bagCloseGive() {
  if (bagGive && (bagGive.players.length || bagGive.items.length) &&
      !await dashConfirm('批量添加还没有执行，确定放弃？', {level: 'warn', okText: '放弃'})) return;
  bagGive = null;
  bagRenderGive();
}

/* 物品与玩家两块各自重绘,另一块的输入框不丢焦点 */
function bagRenderGive() {
  const backdrop = document.getElementById('bag-give-backdrop');
  const box = document.getElementById('bag-give');
  backdrop.hidden = !bagGive;
  if (!bagGive) {
    box.innerHTML = '';
    return;
  }
  box.innerHTML = pointsModalHead('批量添加物品', 'give-cancel') +
    '<div class="points-modal-body">' +
      '<p class="points-hint">把同样的物品放进每位所选玩家的背包，同一种叠加数量；还不在列表里的玩家也可以添加，胜点为 0</p>' +
      '<div class="bag-give-sec"><div class="bag-give-label">物品</div><div class="bag-give-items"></div></div>' +
      '<div class="bag-give-sec"><div class="bag-give-label">玩家<span class="bag-give-count"></span></div>' +
        '<div class="points-toolbar">' + pointsFinderHtml('give') + '</div><div class="bag-give-players"></div></div>' +
    '</div>' +
    '<div class="points-modal-foot">' +
      '<span id="bag-give-msg" class="points-msg"></span>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="give-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="give-apply"><svg class="ui-icon btn-icon"><use href="#i-check"/></svg><span class="btn-label">执行添加</span></button>' +
    '</div>';
  bagRenderGiveItems();
  bagRenderGivePlayers();
}

function bagRenderGiveItems() {
  const g = bagGive;
  document.querySelector('#bag-give .bag-give-items').innerHTML =
    (g.items.length ? '<div class="sort-list">' + g.items.map((it, i) => bagItemRow(it, i)).join('') + '</div>' : '') + bagAddBar(g, '加入物品');
}

/* 每位所选玩家的状态:还不在列表里的是 new,背包放不下要添加的物品的是 full(同后端:种类与每种数量的上限) */
function bagGiveStates() {
  const max = pointsData.shop_max;
  const bags = new Map(pointsData.players.map(p => [p.openid, p.items]));
  return bagGive.players.map(p => {
    const bag = bags.get(p.openid);
    if (!bag) return 'new';
    const held = bagGive.items.map(it => bag.find(x => x.kind === it.kind && x.value === it.value && x.name === it.name.trim()));
    const over = bagGive.items.some((it, i) => (held[i] ? held[i].count : 0) + (Number(it.count) || 0) > max.count);
    return over || bag.length + held.filter(x => !x).length > max.items ? 'full' : '';
  });
}

/* 所选玩家排成胶囊,标出新玩家与放不下的 */
function bagRenderGivePlayers() {
  const g = bagGive;
  const states = bagGiveStates();
  const tags = {new: '新玩家', full: '放不下'};
  document.querySelector('#bag-give .bag-give-players').innerHTML = g.players.length
    ? g.players.map((p, i) => '<span class="bag-give-player ' + states[i] + '" title="' + escapeHtml(p.openid) + '">' +
        (p.avatar ? '<img class="points-avatar" src="' + escapeHtml(p.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<span class="points-avatar"></span>') +
        '<span class="points-name' + (p.name ? '' : ' unknown') + '">' + escapeHtml(p.name || '昵称未知') + '</span>' +
        (states[i] ? '<span class="bag-give-tag">' + tags[states[i]] + '</span>' : '') +
        '<button type="button" class="bag-give-remove" data-act="give-remove" data-idx="' + i + '" title="移除"><svg class="ui-icon"><use href="#i-x"/></svg></button></span>').join('')
    : '<p class="points-hint">还没有选择玩家：在玩家列表勾选后加入，或按昵称 / OpenID 添加，昵称搜到的可以连续点选</p>';
  const n = states.filter(s => s === 'full').length;
  document.querySelector('#bag-give .bag-give-count').textContent = g.players.length ? '已选 ' + g.players.length + ' 人' + (n ? '，其中 ' + n + ' 人放不下' : '') : '';
}

/* 候选里点一下选中,再点一次取消 */
function bagGivePick(u) {
  const i = bagGive.players.findIndex(p => p.openid === u.openid);
  if (i >= 0) bagGive.players.splice(i, 1);
  else if (pointsJoin(bagGive.players, [u]).length) pointsShowMsg('bag-give-msg', pointsLimitMsg('选择'), 'warn');
  bagRenderGivePlayers();
}

async function bagGiveApply(btn) {
  const g = bagGive;
  const items = bagCollect(g.items);
  const n = bagGiveStates().filter(s => s === 'full').length;
  const err = typeof items === 'string' ? items : !items.length ? '还没有加入物品，请先点「加入物品」' : !g.players.length ? '请至少选择一位玩家' : n ? '有 ' + n + ' 人的背包放不下，请移除他们或减少数量' : '';
  if (err) {
    pointsShowMsg('bag-give-msg', err, 'err');
    return;
  }
  const what = items.map(it => '「' + it.name + '」×' + it.count).join('、');
  if (!await dashConfirm('确认把以下物品放进 ' + g.players.length + ' 位玩家的背包？\n\n' + what + '\n\n' + pointsLines(g.players.map(pointsLabel)), {level: 'warn', okText: '添加'})) return;
  setBtnBusy(btn, '添加中……');
  try {
    const data = await pointsPost(POINTS_GIVE_ROUTE, {openids: g.players.map(p => p.openid), items});
    if (!data.success) {
      pointsShowMsg('bag-give-msg', data.message || '添加失败', 'err');
      return;
    }
    bagGive = null;
    pointsApplyData(data);
    pointsShowMsg('points-msg', data.message, 'ok');
  } catch (e) {
    pointsShowMsg('bag-give-msg', '请求失败：' + e.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function bagOnGiveClick(ev) {
  const el = ev.target.closest('[data-act]');
  const g = bagGive;
  if (!el || el.disabled || !g) return;
  const act = el.dataset.act;
  if (act === 'bag-add') {
    const err = bagAddItem(g);
    pointsShowMsg('bag-give-msg', err, 'err');
    if (err) return;
    bagRenderGiveItems();
    bagRenderGivePlayers();
  } else if (act === 'bag-del') {
    g.items.splice(+el.closest('.sort-row').dataset.row, 1);
    bagRenderGiveItems();
    bagRenderGivePlayers();
  } else if (act === 'give-remove') {
    g.players.splice(+el.dataset.idx, 1);
    bagRenderGivePlayers();
  } else if (act === 'give-cancel') {
    await bagCloseGive();
  } else if (act === 'give-apply') {
    await bagGiveApply(el);
  }
}

/* 改物品的数量或名称后重算谁放不下;换了要加入的分类或物品才重绘物品一栏 */
function bagOnGiveInput(ev) {
  const g = bagGive;
  const f = ev.target.dataset.field;
  if (!g || !f) return;
  const row = ev.target.closest('.sort-row');
  if (row) {
    g.items[+row.dataset.row][f] = ev.target.value;
    bagRenderGivePlayers();
  } else if (f === 'group' || f === 'pick') {
    if (ev.type === 'change') {
      bagChoose(g, f, ev.target.value);
      bagRenderGiveItems();
    }
  } else {
    g[f] = ev.target.value;
  }
}

// ──── 玩家列表的事件 ────

async function pointsOnListClick(ev) {
  const who = ev.target.closest('.points-name-pop');
  if (who) {
    pointsPopOpenid(ev, who.closest('.points-card').dataset.openid);
    return;
  }
  const el = ev.target.closest('[data-act]');
  if (!el || el.disabled) return;
  const act = el.dataset.act;
  if (act === 'refresh') {
    pointsShowMsg('points-msg', '');
    await pointsRefresh(el);
  } else if (act === 'check') {
    if (el.checked) pointsChecked.add(el.dataset.id);
    else pointsChecked.delete(el.dataset.id);
    pointsRenderPlayers();
  } else if (act === 'check-all') {
    pointsShownPlayers().slice(0, POINTS_ROWS_SHOWN).forEach(p => (el.checked ? pointsChecked.add(p.openid) : pointsChecked.delete(p.openid)));
    pointsRenderPlayers();
  } else if (act === 'bag-edit') {
    const p = pointsData.players.find(x => x.openid === el.dataset.id);
    if (p) bagOpenEdit(p);
  } else if (act === 'batch-checked' || act === 'give-checked') {
    const picked = pointsData.players.filter(p => pointsChecked.has(p.openid));
    const give = act === 'give-checked';
    if (give) bagOpenGive();
    else pointsBatchOpen = true;
    const rest = give ? pointsJoin(bagGive.players, picked) : pointsBatchAdd(picked);
    /* 超出上限没能加入的继续勾着,执行完这一批再加入 */
    pointsChecked = new Set(rest.map(p => p.openid));
    pointsRenderPlayers();
    if (give) bagRenderGivePlayers();
    else pointsRenderBatch();
    if (rest.length) pointsShowMsg(give ? 'bag-give-msg' : 'points-batch-msg', pointsLimitMsg(give ? '选择' : '调整') + '，' + rest.length + ' 位未加入，仍在列表中勾选', 'warn');
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const box = document.querySelector('.points');
  if (!box) return;
  try {
    pointsApplyData(JSON.parse(document.getElementById('points-data').textContent));
  } catch (e) {
    console.warn('[points] load failed:', e);
    return;
  }
  document.getElementById('points-bag-section').addEventListener('click', pointsOnListClick);
  box.addEventListener('click', pointsOnFinderClick);
  box.addEventListener('keydown', ev => {
    const wrap = ev.key === 'Enter' && ev.target.tagName === 'INPUT' ? ev.target.closest('.points-add-wrap') : null;
    if (!wrap) return;
    ev.preventDefault();
    pointsFind(wrap);
  });
  /* 捕获阶段注册,别处 stopPropagation 也挡不住收起;点昵称或气泡本身不收,方便选中复制;点找玩家框以外的地方收起候选 */
  const pop = document.getElementById('points-pop');
  document.addEventListener('click', ev => {
    if (!ev.target.closest('.points-name-pop, #points-pop')) pop.hidden = true;
    if (!ev.target.closest('.points-add-wrap')) pointsHideResults();
  }, true);
  /* 滚动事件不冒泡,在捕获阶段接住页面与弹窗里的滚动;候选自己滚动时不用重新定位 */
  window.addEventListener('scroll', ev => {
    pop.hidden = true;
    if (!(ev.target instanceof Element && ev.target.classList.contains('points-add-results'))) pointsPlaceResults();
  }, true);
  window.addEventListener('resize', pointsPlaceResults);
  document.getElementById('points-filter').addEventListener('input', pointsRenderPlayers);
  document.getElementById('shop-edit-open').addEventListener('click', shopOpenEdit);
  const shopBox = document.getElementById('shop-edit');
  shopBox.addEventListener('click', shopOnEditClick);
  shopBox.addEventListener('input', shopOnEditInput);
  shopBox.addEventListener('change', shopOnEditInput);
  sortableRows(shopBox, '.points-modal-body', order => {
    shopEdit.rows = order.map(i => shopEdit.rows[i]);
    shopEdit.dirty = true;
    shopRenderEdit();
  });
  const bagBox = document.getElementById('bag-edit');
  bagBox.addEventListener('click', bagOnEditClick);
  bagBox.addEventListener('input', bagOnEditInput);
  bagBox.addEventListener('change', bagOnEditInput);
  sortableRows(bagBox, '.points-modal-body', order => {
    bagEdit.items = order.map(i => bagEdit.items[i]);
    bagEdit.dirty = true;
    bagRenderEdit();
  });
  document.getElementById('points-config-open').addEventListener('click', pointsOpenConfig);
  document.getElementById('points-batch-open').addEventListener('click', pointsOpenBatch);
  document.getElementById('bag-give-open').addEventListener('click', bagOpenGive);

  const config = document.getElementById('points-config');
  config.addEventListener('click', pointsOnConfigClick);
  config.addEventListener('input', pointsOnConfigInput);
  const batch = document.getElementById('points-batch');
  batch.addEventListener('click', pointsOnBatchClick);
  batch.addEventListener('input', pointsOnBatchInput);
  batch.addEventListener('change', pointsOnBatchInput);
  const give = document.getElementById('bag-give');
  give.addEventListener('click', bagOnGiveClick);
  give.addEventListener('input', bagOnGiveInput);
  give.addEventListener('change', bagOnGiveInput);
  for (const [id, close] of [['points-config-backdrop', pointsCloseConfig], ['points-batch-backdrop', pointsCloseBatch], ['shop-edit-backdrop', shopCloseEdit], ['bag-edit-backdrop', bagCloseEdit], ['bag-give-backdrop', bagCloseGive]]) {
    const backdrop = document.getElementById(id);
    backdrop.addEventListener('mousedown', ev => {
      if (ev.target === backdrop) close();
    });
  }
  /* Esc 先收起候选,再关弹窗;公共确认框开着时归它处理。捕获阶段注册:main.js 的冒泡监听会先把确认框关掉,晚了就判断不出来 */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape') return;
    pop.hidden = true;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden') || pointsHideResults()) return;
    if (shopEdit) shopCloseEdit();
    else if (bagEdit) bagCloseEdit();
    else if (bagGive) bagCloseGive();
    else if (pointsConfigEdit) pointsCloseConfig();
    else if (pointsBatchOpen) pointsCloseBatch();
  }, true);
});
