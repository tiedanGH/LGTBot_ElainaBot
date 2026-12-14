/* ──── 胜点商店 tab ────
 * 玩家胜点(筛选 / 行内编辑 / 勾选后加入批量调整),获取配置与批量调整两个弹窗;改动接口都回完整 payload,整页重绘。
 * escapeHtml / statusHtml / TOKEN_QS / OPENID_RE / dashConfirm / setBtnBusy 由 main.js 提供。 */

const POINTS_LIST_ROUTE = '__POINTS_LIST_ROUTE__';
const POINTS_SEARCH_ROUTE = '__POINTS_SEARCH_ROUTE__';
const POINTS_CONFIG_ROUTE = '__POINTS_CONFIG_ROUTE__';
const POINTS_APPLY_ROUTE = '__POINTS_APPLY_ROUTE__';
/* 玩家表一次最多画这么多行,其余靠筛选找 */
const POINTS_ROWS_SHOWN = 500;
const POINTS_OPS = {add: '增加', sub: '减少', set: '设为'};

let pointsData = null;
let pointsChecked = new Set();
let pointsEditing = null;
/* 获取配置弹窗的草稿 {reset, values, groups, dirty, msg};null 为关闭 */
let pointsConfigEdit = null;
/* 批量调整弹窗:开关、各行 {openid, name, avatar, points, op, value}、统一操作的输入 */
let pointsBatchOpen = false;
let pointsBatch = [];
let pointsFill = {op: 'add', value: ''};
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

function pointsWho(p) {
  return '<div class="points-who">' +
    (p.avatar ? '<img class="points-avatar" src="' + escapeHtml(p.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="points-avatar"></div>') +
    '<div class="points-who-text"><span class="points-name' + (p.name ? '' : ' unknown') + '">' + escapeHtml(p.name || '昵称未知') + '</span>' +
    '<span class="points-openid" title="' + escapeHtml(p.openid) + '">' + escapeHtml(p.openid) + '</span></div></div>';
}

function pointsModalHead(title, closeAct) {
  return '<div class="points-modal-head"><span class="points-modal-heading">' + title + '</span>' +
    '<button class="points-modal-close" type="button" data-act="' + closeAct + '" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>';
}

function pointsApplyData(d) {
  pointsData = d;
  const current = new Map(d.players.map(p => [p.openid, p.points]));
  pointsChecked = new Set([...pointsChecked].filter(id => current.has(id)));
  if (pointsEditing && !current.has(pointsEditing)) pointsEditing = null;
  /* 批量行里的「当前」跟着最新数据走,没有胜点的就是 0 */
  pointsBatch.forEach(r => { r.points = current.get(r.openid) || 0; });
  pointsRenderSummary();
  pointsRenderPlayers();
  if (pointsBatchOpen) pointsRenderBatch();
}

async function pointsRefresh(btn) {
  if (btn) setBtnBusy(btn, '刷新中……');
  try {
    const r = await fetch(pointsUrl(POINTS_LIST_ROUTE), {cache: 'no-store'});
    const data = await r.json();
    if (data.success) pointsApplyData(data);
    else pointsShowMsg('points-msg', data.message || '刷新失败', 'err');
  } catch (err) {
    pointsShowMsg('points-msg', '刷新失败：' + err.message, 'err');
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

/* 编辑时输入框与保存 / 取消另起一行,不挤占昵称 */
function pointsPlayerCard(p) {
  const id = escapeHtml(p.openid);
  const editing = pointsEditing === p.openid;
  const checked = pointsChecked.has(p.openid);
  const stat = '<div class="points-stat"><div><span class="points-stat-label">胜点</span><span class="points-val">' + escapeHtml(String(p.points)) + '</span></div>' +
    '<div class="points-today">今日第一 ' + escapeHtml(String(p.today || 0)) + ' 次</div></div>';
  const tail = editing
    ? '<div class="points-card-edit"><input class="pcfg-input points-value" type="number" min="0" step="1" data-edit="' + id + '" value="' + escapeHtml(String(p.points)) + '">' +
      '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="edit-save" data-id="' + id + '"><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="edit-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消</span></button></div>'
    : '<button class="dash-btn dash-btn-small" type="button" data-act="edit" data-id="' + id + '"><svg class="ui-icon btn-icon"><use href="#i-edit"/></svg><span class="btn-label">编辑</span></button>';
  return '<div class="points-card' + (checked ? ' checked' : '') + (editing ? ' editing' : '') + '">' +
    '<input class="points-card-check" type="checkbox" data-act="check" data-id="' + id + '"' + (checked ? ' checked' : '') + '>' +
    pointsWho(p) + stat + tail + '</div>';
}

function pointsShownPlayers() {
  const q = (document.getElementById('points-filter').value || '').trim().toLowerCase();
  return pointsData.players.filter(p => !q || (p.name || '').toLowerCase().includes(q) || p.openid.toLowerCase().includes(q));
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
    : '<div class="points-empty">' + (all.length ? '没有匹配的玩家' : '还没有玩家获得胜点') + '</div>';
  const checkAll = document.querySelector('#tab-points [data-act="check-all"]');
  checkAll.disabled = !shown.length;
  checkAll.checked = shown.length > 0 && shown.every(p => pointsChecked.has(p.openid));
  const btn = document.querySelector('#tab-points [data-act="batch-checked"]');
  btn.disabled = !pointsChecked.size;
  setBtnIcon(btn, '#i-plus', pointsChecked.size ? '加入批量调整（' + pointsChecked.size + '）' : '加入批量调整');
}

async function pointsEditSave(openid, btn) {
  const p = pointsData.players.find(x => x.openid === openid);
  const input = [...document.querySelectorAll('#points-players [data-edit]')].find(el => el.dataset.edit === openid);
  const raw = input ? input.value.trim() : '';
  if (!p || !/^\d+$/.test(raw)) {
    pointsShowMsg('points-msg', '胜点应为不小于 0 的整数', 'err');
    return;
  }
  const value = Number(raw);
  if (value === p.points) {
    pointsEditing = null;
    pointsRenderPlayers();
    return;
  }
  if (!await dashConfirm('确认修改胜点？\n\n' + pointsLabel(p) + '：' + p.points + ' → ' + value, {level: 'warn', okText: '修改'})) return;
  await pointsSubmit([{openid, op: 'set', value}], btn, 'points-msg', () => { pointsEditing = null; });
}

// ──── 获取配置弹窗 ────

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
      !await dashConfirm('获取配置还没有保存，确定放弃修改？', {level: 'warn', okText: '放弃修改'})) return;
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
  box.innerHTML = pointsModalHead('胜点获取配置', 'config-cancel') +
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

function pointsBatchLimitMsg() {
  return '一次最多调整 ' + pointsData.batch_max + ' 位玩家';
}

/* 加入批量调整,已在里面的跳过;返回超出一次上限、没能加入的玩家 */
function pointsBatchAdd(players) {
  const rest = [];
  for (const p of players) {
    if (pointsBatch.some(r => r.openid === p.openid)) continue;
    if (pointsBatch.length >= pointsData.batch_max) rest.push(p);
    else pointsBatch.push({openid: p.openid, name: p.name || '', avatar: p.avatar || '', points: p.points || 0, op: 'add', value: ''});
  }
  return rest;
}

function pointsBatchAddAndShow(players) {
  const rest = pointsBatchAdd(players);
  pointsRenderBatch();
  if (rest.length) pointsShowMsg('points-batch-msg', pointsBatchLimitMsg(), 'warn');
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
  pointsSearchResults = [];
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
      '<div class="points-toolbar"><div class="points-add-wrap">' +
        '<input id="points-add-q" class="points-input" type="text" placeholder="玩家昵称或 OpenID" autocomplete="off">' +
        '<button class="dash-btn dash-btn-small" type="button" data-act="batch-add"><svg class="ui-icon btn-icon"><use href="#i-plus"/></svg><span class="btn-label">添加</span></button>' +
        '<div id="points-add-results" class="points-add-results" hidden></div>' +
      '</div>' +
      '<span class="points-fill">统一操作' + pointsOpsSelect(pointsFill.op, 'data-fill="op"') +
        '<input class="pcfg-input points-value" type="number" min="0" step="1" data-fill="value" value="' + escapeHtml(pointsFill.value) + '">' +
        '<button class="dash-btn dash-btn-small" type="button" data-act="batch-fill"><span class="btn-label">应用到全部</span></button></span>' +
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

function pointsHideResults() {
  const box = document.getElementById('points-add-results');
  if (!box) return;
  box.hidden = true;
  box.innerHTML = '';
}

/* 把 fixed 定位的候选贴到添加框下沿 */
function pointsPlaceResults() {
  const box = document.getElementById('points-add-results');
  const wrap = document.querySelector('#points-batch .points-add-wrap');
  if (!box || box.hidden || !wrap) return;
  const r = wrap.getBoundingClientRect();
  box.style.left = r.left + 'px';
  box.style.top = (r.bottom + 4) + 'px';
  box.style.width = r.width + 'px';
  box.style.maxHeight = Math.max(120, Math.min(300, window.innerHeight - r.bottom - 16)) + 'px';
}

/* 添加玩家:OpenID 直接加入,昵称先列出候选 */
async function pointsBatchSearch(btn) {
  const input = document.getElementById('points-add-q');
  const value = (input.value || '').trim();
  pointsHideResults();
  if (pointsBatch.length >= pointsData.batch_max) {
    pointsShowMsg('points-batch-msg', '已达上限，' + pointsBatchLimitMsg(), 'warn');
    return;
  }
  if (!value) {
    pointsShowMsg('points-batch-msg', '请输入玩家昵称或 OpenID', 'err');
    return;
  }
  const byId = OPENID_RE.test(value);
  setBtnBusy(btn, '查询中……');
  try {
    const r = await fetch(pointsUrl(POINTS_SEARCH_ROUTE, (byId ? 'openid=' : 'q=') + encodeURIComponent(value)), {cache: 'no-store'});
    const d = await r.json();
    if (!d.success) {
      pointsShowMsg('points-batch-msg', d.message || '查询失败', 'err');
    } else if (!d.results.length) {
      pointsShowMsg('points-batch-msg', '没有找到昵称匹配的玩家', 'err');
    } else if (byId) {
      pointsBatchAddAndShow(d.results);
    } else {
      pointsShowMsg('points-batch-msg', '');
      pointsSearchResults = d.results;
      const box = document.getElementById('points-add-results');
      box.innerHTML = pointsSearchResults.map((u, i) =>
        '<button type="button" class="points-add-result" data-idx="' + i + '">' + pointsWho(u) +
        '<span class="points-who-pts">胜点 ' + escapeHtml(String(u.points || 0)) + '</span></button>').join('');
      box.hidden = false;
      pointsPlaceResults();
    }
  } catch (err) {
    pointsShowMsg('points-batch-msg', '请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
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
  const shown = lines.slice(0, 15).join('\n') + (lines.length > 15 ? '\n……共 ' + lines.length + ' 位玩家' : '');
  if (!await dashConfirm('确认执行批量调整？\n\n' + shown, {level: 'warn', okText: '执行'})) return;
  await pointsSubmit(rows, btn, 'points-batch-msg', () => {
    pointsBatch = [];
    pointsBatchOpen = false;
    pointsFill = {op: 'add', value: ''};
    pointsRenderBatch();
  });
}

async function pointsOnBatchClick(ev) {
  const result = ev.target.closest('.points-add-result');
  if (result) {
    const u = pointsSearchResults[+result.dataset.idx];
    pointsBatchAddAndShow(u ? [u] : []);
    return;
  }
  if (!ev.target.closest('.points-add-wrap')) pointsHideResults();
  const el = ev.target.closest('[data-act]');
  if (!el || el.disabled) return;
  const act = el.dataset.act;
  if (act === 'batch-cancel') {
    await pointsCloseBatch();
  } else if (act === 'batch-add') {
    await pointsBatchSearch(el);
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

// ──── 玩家列表的事件 ────

async function pointsOnListClick(ev) {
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
  } else if (act === 'edit') {
    pointsEditing = el.dataset.id;
    pointsRenderPlayers();
    const input = [...document.querySelectorAll('#points-players [data-edit]')].find(i => i.dataset.edit === pointsEditing);
    if (input) input.focus();
  } else if (act === 'edit-cancel') {
    pointsEditing = null;
    pointsRenderPlayers();
  } else if (act === 'edit-save') {
    await pointsEditSave(el.dataset.id, el);
  } else if (act === 'batch-checked') {
    const picked = pointsData.players.filter(p => pointsChecked.has(p.openid));
    pointsBatchOpen = true;
    const rest = pointsBatchAdd(picked);
    /* 超出上限没能加入的继续勾着,执行完这一批再加入 */
    pointsChecked = new Set(rest.map(p => p.openid));
    pointsRenderPlayers();
    pointsRenderBatch();
    if (rest.length) pointsShowMsg('points-batch-msg', pointsBatchLimitMsg() + '，' + rest.length + ' 位未加入，仍在列表中勾选', 'warn');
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
  box.querySelector('.dash-section').addEventListener('click', pointsOnListClick);
  document.getElementById('points-filter').addEventListener('input', pointsRenderPlayers);
  document.getElementById('points-players').addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && ev.target.dataset.edit) {
      ev.preventDefault();
      /* 确认框是同步弹出的,不拦住冒泡会被同一个回车直接确认 */
      ev.stopPropagation();
      const save = document.querySelector('#points-players [data-act="edit-save"]');
      if (save) pointsEditSave(ev.target.dataset.edit, save);
    }
  });
  document.getElementById('points-config-open').addEventListener('click', pointsOpenConfig);
  document.getElementById('points-batch-open').addEventListener('click', pointsOpenBatch);

  const config = document.getElementById('points-config');
  config.addEventListener('click', pointsOnConfigClick);
  config.addEventListener('input', pointsOnConfigInput);
  const batch = document.getElementById('points-batch');
  batch.addEventListener('click', pointsOnBatchClick);
  batch.addEventListener('input', pointsOnBatchInput);
  batch.addEventListener('change', pointsOnBatchInput);
  batch.addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && ev.target.id === 'points-add-q') {
      ev.preventDefault();
      pointsBatchSearch(batch.querySelector('[data-act="batch-add"]'));
    }
  });
  /* 滚动事件不冒泡,在捕获阶段接住弹窗里的滚动 */
  batch.addEventListener('scroll', ev => { if (ev.target !== document.getElementById('points-add-results')) pointsPlaceResults(); }, true);
  window.addEventListener('resize', pointsPlaceResults);
  for (const [id, close] of [['points-config-backdrop', pointsCloseConfig], ['points-batch-backdrop', pointsCloseBatch]]) {
    const backdrop = document.getElementById(id);
    backdrop.addEventListener('mousedown', ev => {
      if (ev.target === backdrop) close();
    });
  }
  /* Esc 先收起候选,再关弹窗;公共确认框开着时归它处理。捕获阶段注册:main.js 的冒泡监听会先把确认框关掉,晚了就判断不出来 */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || (!pointsConfigEdit && !pointsBatchOpen)) return;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden')) return;
    const results = document.getElementById('points-add-results');
    if (results && !results.hidden) pointsHideResults();
    else if (pointsConfigEdit) pointsCloseConfig();
    else pointsCloseBatch();
  }, true);
});
