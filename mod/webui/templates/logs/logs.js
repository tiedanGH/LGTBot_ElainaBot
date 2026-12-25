/* 方向(收到 / 发出)与场景(群聊 / 私信)各选各的,空串为不限 */
const logsFilter = {direction: '', kind: ''};
let logsAutoRefresh = true;
let logsCache = [];
/* 自动刷新只取日志缓冲,不重新生成整页 */
const LOGS_DATA_ROUTE = '__LOGS_DATA_ROUTE__';

function logsFmtTime(ts) {
  const d = new Date(ts * 1000);
  return String(d.getHours()).padStart(2, '0') + ':' +
         String(d.getMinutes()).padStart(2, '0') + ':' +
         String(d.getSeconds()).padStart(2, '0');
}

function logsLoadInline() {
  try {
    logsCache = JSON.parse(document.getElementById('log-data').textContent);
    logsRender();
  } catch (e) {
    document.getElementById('log-list').innerHTML =
      '<div class="empty">日志解析失败: ' + escapeHtml(e.message) + '</div>';
  }
}

function logsRender() {
  const filtered = logsCache.filter(l => Object.keys(logsFilter).every(k => !logsFilter[k] || l[k] === logsFilter[k]));
  const list = document.getElementById('log-list');
  const stats = document.getElementById('logs-stats');
  stats.textContent = '共 ' + logsCache.length + ' / 显示 ' + filtered.length +
    '  ·  ' + (logsAutoRefresh ? '自动刷新中' : '已暂停');
  if (!filtered.length) {
    list.innerHTML = '<div class="empty">' + (logsCache.length ? '没有符合条件的日志' : '暂无日志') + '</div>';
    return;
  }
  const rows = filtered.slice().reverse().map(l => {
    const cls = 'log-row ' + (l.direction === 'in' ? 'in' : 'out');
    const dir = '<svg class="ui-icon"><use href="' +
      (l.direction === 'in' ? '#i-arrow-down' : '#i-arrow-up') + '"/></svg>' +
      (l.direction === 'in' ? '收' : '发');
    const kindTag = l.kind === 'group' ? '<span class="chat-tag grp">群聊</span>' : '<span class="chat-tag dm">私信</span>';
    const who = l.gid
      ? kindTag + 'g:' + escapeHtml(l.gid.slice(0, 16))
      : kindTag + 'u:' + escapeHtml((l.uid || '').slice(0, 16));
    const imgMark = l.image ? '<span class="img-mark">[图]</span> ' : '';
    /* 外部消息(消息 API / 面板模拟发送)标出来源 */
    const srcTag = l.src ? '<span class="src-tag">' + escapeHtml(l.src) + '</span>' : '';
    const content = srcTag + imgMark + escapeHtml(l.content || '');
    return '<div class="' + cls + '">' +
      '<div class="time">' + logsFmtTime(l.time) + '</div>' +
      '<div class="dir">' + dir + '</div>' +
      '<div class="who">' + who + '</div>' +
      '<div class="content">' + content + '</div>' +
    '</div>';
  }).join('');
  list.innerHTML = rows;
}

/* 点已选中的取消这一组,点「全部」两组都清空 */
function logsPickFilter(key, value) {
  if (key) logsFilter[key] = logsFilter[key] === value ? '' : value;
  else Object.keys(logsFilter).forEach(k => { logsFilter[k] = ''; });
  document.querySelectorAll('.filters button[data-f]').forEach(b => {
    const k = b.dataset.key;
    b.classList.toggle('active', k ? logsFilter[k] === b.dataset.f : !Object.values(logsFilter).some(Boolean));
  });
  logsRender();
}

async function logsRefresh() {
  if (!logsAutoRefresh) return;
  try {
    const r = await fetch(LOGS_DATA_ROUTE + TOKEN_QS, { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    logsCache = await r.json();
    logsRender();
  } catch (e) {
    console.warn('[logs] refresh failed:', e);
  }
}

/* ──── 外部消息 API:API 管理 + 模拟发送 ──── */
const MSGAPI_ROUTE = '__MSGAPI_ROUTE__';
const MSGAPI_SETTINGS_ROUTE = '__MSGAPI_SETTINGS_ROUTE__';
const MSGAPI_SIMULATE_ROUTE = '__MSGAPI_SIMULATE_ROUTE__';
const LOGS_SIM_MAX = 2000;
let logsApiConf = null;
let logsApiBusy = false;
let logsSimBusy = false;
/* 超级管理员 openid,打开「模拟发送」时读取 */
let logsSimAdmins = [];
/* 显示明文 Token 的用户 openid:新建 / 重新生成后自动显示,关闭弹窗时清空 */
const logsApiShown = new Set();

async function logsApiFetch(route, body) {
  const r = await fetch(route + TOKEN_QS, body === undefined ? {cache: 'no-store'} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => null);
  if (!data) throw new Error('HTTP ' + r.status);
  return data;
}

function logsSetMsg(id, text, level) {
  const el = document.getElementById(id);
  el.textContent = text || '';
  el.className = 'logs-modal-msg' + (level ? ' ' + level : '');
}

/* clipboard API 需要 https/localhost 安全上下文;HTTP 局域网面板走 textarea + execCommand 兜底 */
async function logsCopy(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return true; } catch (e) {}
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.cssText = 'position:fixed;opacity:0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) {}
  ta.remove();
  return ok;
}

function logsApiUrl() {
  return location.origin + MSGAPI_ROUTE;
}

function logsFmtDate(ts) {
  const d = new Date(ts * 1000);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

function logsApiUserHtml(u) {
  const shown = logsApiShown.has(u.openid);
  return '<div class="logs-api-user" data-openid="' + escapeHtml(u.openid) + '">' +
    '<div class="logs-api-user-head">' +
      '<span class="logs-api-user-name' + (u.name ? '' : ' unknown') + '">' + escapeHtml(u.name || '未知昵称') + '</span>' +
      (u.admin ? '<span class="logs-api-admin">超级管理员</span>' : '') +
      (u.note ? '<span class="logs-api-user-note">' + escapeHtml(u.note) + '<button class="logs-api-note-edit" type="button" data-act="api-note" title="修改备注" aria-label="修改备注"><svg class="ui-icon"><use href="#i-edit"/></svg></button></span>' : '') +
      (u.note ? '' : '<button class="logs-api-note-edit" type="button" data-act="api-note"><svg class="ui-icon"><use href="#i-edit"/></svg><span>添加备注</span></button>') +
      (u.created ? '<span class="logs-api-user-date">创建于 ' + escapeHtml(logsFmtDate(u.created)) + '</span>' : '') +
    '</div>' +
    '<code class="logs-api-user-id">' + escapeHtml(u.openid) + '</code>' +
    '<div class="logs-api-line">' +
      '<input type="' + (shown ? 'text' : 'password') + '" class="pcfg-input logs-api-token" readonly autocomplete="off" spellcheck="false" aria-label="Token" value="' + escapeHtml(u.token) + '">' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="api-show"><svg class="ui-icon btn-icon"><use href="#i-eye"/></svg><span class="btn-label">' + (shown ? '隐藏' : '显示') + '</span></button>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="api-copy-token"><svg class="ui-icon btn-icon"><use href="#i-clipboard"/></svg><span class="btn-label">复制</span></button>' +
      '<button class="dash-btn dash-btn-small" type="button" data-act="api-regen"><svg class="ui-icon btn-icon"><use href="#i-refresh"/></svg><span class="btn-label">重新生成</span></button>' +
      '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="api-delete"><svg class="ui-icon btn-icon"><use href="#i-trash"/></svg><span class="btn-label">删除</span></button>' +
    '</div>' +
  '</div>';
}

function logsRenderApi() {
  const c = logsApiConf;
  const ready = !!c && !logsApiBusy;
  const sw = document.getElementById('logs-api-enabled');
  sw.checked = !!(c && c.enabled);
  sw.disabled = !ready;
  const state = document.getElementById('logs-api-state');
  state.textContent = !c ? '' : c.enabled ? '外部程序可以调用' : '已停用，外部调用会返回 403';
  state.classList.toggle('off', !!c && !c.enabled);
  document.getElementById('logs-api-count').textContent = c && c.users.length ? c.users.length + ' 个用户' : '';
  const empty = '<div class="logs-api-empty">还没有用户，新建后把生成的 Token 交给调用方即可</div>';
  document.getElementById('logs-api-users').innerHTML = !c ? '' : c.users.length ? c.users.map(logsApiUserHtml).join('') : empty;
  for (const id of ['logs-api-add-openid', 'logs-api-add-note']) document.getElementById(id).disabled = !c;
  document.getElementById('logs-api-url').textContent = logsApiUrl();
  document.getElementById('logs-api-example').textContent =
    'curl -X POST ' + logsApiUrl() + ' \\\n' +
    '  -H "Authorization: Bearer <token>" \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{"group_openid": "<群 openid>", "content": "/新游戏 五子棋"}\'';
  document.querySelectorAll('#logs-api [data-act]').forEach(b => {
    if (b.dataset.act !== 'api-close' && b.dataset.act !== 'api-copy-url') b.disabled = !ready;
  });
}

async function logsOpenApi() {
  document.getElementById('logs-api-backdrop').hidden = false;
  logsApiConf = null;
  logsRenderApi();
  logsSetMsg('logs-api-msg', '读取中…');
  try {
    const d = await logsApiFetch(MSGAPI_SETTINGS_ROUTE);
    if (!d.success) throw new Error(d.message || d.error || '读取失败');
    logsApiConf = {enabled: d.enabled, users: d.users};
    logsSetMsg('logs-api-msg', '');
  } catch (e) {
    logsSetMsg('logs-api-msg', '读取失败：' + e.message, 'bad');
  }
  logsRenderApi();
}

function logsCloseApi() {
  document.getElementById('logs-api-backdrop').hidden = true;
  logsApiShown.clear();
  logsApiConf = null;
}

/* 返回响应;需要先确认的(新建超级管理员)原样返回,由调用方提示 */
async function logsApiSave(body) {
  logsApiBusy = true;
  logsRenderApi();
  let d = null;
  try {
    d = await logsApiFetch(MSGAPI_SETTINGS_ROUTE, body);
    if (d.confirm) {
      logsSetMsg('logs-api-msg', '');
    } else {
      if (!d.success) throw new Error(d.message || d.error || '保存失败');
      logsApiConf = {enabled: d.enabled, users: d.users};
      logsSetMsg('logs-api-msg', d.message || '已保存', 'ok');
    }
  } catch (e) {
    logsSetMsg('logs-api-msg', e.message, 'bad');
  }
  logsApiBusy = false;
  logsRenderApi();
  return d;
}

async function logsApiCreate() {
  const idEl = document.getElementById('logs-api-add-openid');
  const noteEl = document.getElementById('logs-api-add-note');
  const openid = idEl.value.trim();
  const fail = text => { logsSetMsg('logs-api-msg', text, 'bad'); idEl.focus(); };
  if (!OPENID_RE.test(openid)) return fail('OpenID 应为 32 位字母或数字');
  if (logsApiConf.users.some(u => u.openid === openid)) return fail('该玩家已有 Token，如需更换请重新生成');
  const body = {create: openid, note: noteEl.value.trim()};
  let d = await logsApiSave(body);
  if (d && d.confirm === 'admin') {
    if (!await dashConfirm('该玩家是超级管理员，可执行 % 管理指令，包括清除战绩等破坏性操作。\n\n确定为其新建 Token 吗？', {level: 'warn', okText: '新建'})) return;
    d = await logsApiSave({...body, confirm_admin: true});
  }
  if (!d || !d.success) return;
  idEl.value = '';
  noteEl.value = '';
  logsApiShown.add(openid);
  logsRenderApi();
}

async function logsOnApiClick(ev) {
  const btn = ev.target.closest('[data-act]');
  if (!btn || btn.disabled) return;
  const act = btn.dataset.act;
  if (act === 'api-close') {
    logsCloseApi();
  } else if (act === 'api-copy-url') {
    logsSetMsg('logs-api-msg', await logsCopy(logsApiUrl()) ? '接口地址已复制' : '复制失败，请手动复制', 'ok');
  } else if (!logsApiConf) {
    return;
  } else if (act === 'api-create') {
    await logsApiCreate();
  } else {
    const row = btn.closest('.logs-api-user');
    const user = row && logsApiConf.users.find(u => u.openid === row.dataset.openid);
    if (!user) return;
    const who = '「' + (user.name || user.openid) + '」';
    if (act === 'api-show') {
      if (!logsApiShown.delete(user.openid)) logsApiShown.add(user.openid);
      logsRenderApi();
    } else if (act === 'api-note') {
      const v = await dashPrompt('修改' + who + '的备注（最多 30 字，留空则清除）', {defaultValue: user.note, okText: '保存'});
      if (v !== null) await logsApiSave({update: user.openid, note: v.trim()});
    } else if (act === 'api-copy-token') {
      const ok = await logsCopy(user.token);
      logsSetMsg('logs-api-msg', ok ? 'Token 已复制到剪贴板' : '复制失败，请点「显示」后手动复制', ok ? 'ok' : 'bad');
    } else if (act === 'api-regen') {
      if (!await dashConfirm('确定重新生成' + who + '的 Token 吗？\n\n旧 Token 会立即失效，调用方需要换成新 Token。', {level: 'warn', okText: '重新生成'})) return;
      const d = await logsApiSave({regenerate: user.openid});
      if (d && d.success) logsApiShown.add(user.openid);
      logsRenderApi();
    } else if (act === 'api-delete') {
      if (!await dashConfirm('确定删除用户' + who + '吗？\n\n其 Token 会立即失效。', {level: 'danger', okText: '删除'})) return;
      logsApiShown.delete(user.openid);
      await logsApiSave({delete: user.openid});
    }
  }
}

/* 字数,以及超级管理员 / 管理指令标记 */
function logsSimRefresh() {
  const content = document.getElementById('logs-sim-content').value.trim();
  document.getElementById('logs-sim-count').textContent = content.length ? content.length + ' / ' + LOGS_SIM_MAX : '';
  document.getElementById('logs-sim-cmd').hidden = !content.startsWith('%');
  document.getElementById('logs-sim-admin').hidden = !logsSimAdmins.includes(document.getElementById('logs-sim-uid').value.trim());
}

function logsOpenSim() {
  document.getElementById('logs-sim-backdrop').hidden = false;
  logsSetMsg('logs-sim-msg', '');
  logsSimRefresh();
  logsApiFetch(MSGAPI_SETTINGS_ROUTE).then(d => {
    logsSimAdmins = d.success ? d.admins : [];
    logsSimRefresh();
  }).catch(() => {});
  const uid = document.getElementById('logs-sim-uid');
  setTimeout(() => (uid.value.trim() ? document.getElementById('logs-sim-content') : uid).focus(), 0);
}

function logsCloseSim() {
  document.getElementById('logs-sim-backdrop').hidden = true;
}

async function logsSimSend() {
  if (logsSimBusy) return;
  const uid = document.getElementById('logs-sim-uid').value.trim();
  const gid = document.getElementById('logs-sim-gid').value.trim();
  const box = document.getElementById('logs-sim-content');
  const content = box.value.trim();
  if (!uid) return logsSetMsg('logs-sim-msg', '请填写发送者 openid', 'bad');
  if (!OPENID_RE.test(uid)) return logsSetMsg('logs-sim-msg', '发送者 openid 应为 32 位字母或数字', 'bad');
  if (gid && !OPENID_RE.test(gid)) return logsSetMsg('logs-sim-msg', '群 openid 应为 32 位字母或数字', 'bad');
  if (!content) return logsSetMsg('logs-sim-msg', '请填写消息内容', 'bad');
  logsSimBusy = true;
  const btn = document.querySelector('#logs-sim [data-act="sim-send"]');
  setBtnBusy(btn, '发送中');
  try {
    const d = await logsApiFetch(MSGAPI_SIMULATE_ROUTE, {user_openid: uid, group_openid: gid, content});
    if (!d.success) throw new Error(d.error || d.message || '发送失败');
    logsSetMsg('logs-sim-msg', '已转发给引擎：' + (d.user_name || uid) + ' · ' + (gid ? '群 ' + (d.group_name || gid) : '私信'), 'ok');
    box.value = '';
    logsSimRefresh();
    box.focus();
    logsRefresh();
  } catch (e) {
    logsSetMsg('logs-sim-msg', e.message, 'bad');
  }
  clearBtnBusy(btn);
  logsSimBusy = false;
}

function logsOnSimKey(ev) {
  if (ev.key !== 'Enter' || ev.isComposing) return;
  if (ev.ctrlKey || ev.metaKey) {
    ev.preventDefault();
    logsSimSend();
  } else if (ev.target.id === 'logs-sim-uid' || ev.target.id === 'logs-sim-gid') {
    ev.preventDefault();
    document.getElementById(ev.target.id === 'logs-sim-uid' ? 'logs-sim-gid' : 'logs-sim-content').focus();
  }
}

window.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.filters button[data-f]').forEach(btn => {
    btn.addEventListener('click', () => logsPickFilter(btn.dataset.key, btn.dataset.f));
  });

  document.getElementById('auto-toggle').addEventListener('click', () => {
    logsAutoRefresh = !logsAutoRefresh;
    setBtnIcon(document.getElementById('auto-toggle'),
           logsAutoRefresh ? '#i-pause' : '#i-play', '自动');
    const badge = document.getElementById('live-badge');
    if (badge) badge.style.opacity = logsAutoRefresh ? '1' : '.4';
    logsRender();
  });

  document.getElementById('logs-api-open').addEventListener('click', logsOpenApi);
  document.getElementById('logs-api').addEventListener('click', logsOnApiClick);
  document.getElementById('logs-api-enabled').addEventListener('change', ev => logsApiSave({enabled: ev.target.checked}));
  for (const id of ['logs-api-add-openid', 'logs-api-add-note']) {
    document.getElementById(id).addEventListener('keydown', ev => {
      if (ev.key !== 'Enter' || ev.isComposing) return;
      ev.preventDefault();
      if (logsApiConf && !logsApiBusy) logsApiCreate();
    });
  }
  document.getElementById('logs-sim-open').addEventListener('click', logsOpenSim);
  const sim = document.getElementById('logs-sim');
  sim.addEventListener('click', ev => {
    const btn = ev.target.closest('[data-act]');
    if (!btn || btn.disabled) return;
    if (btn.dataset.act === 'sim-close') logsCloseSim();
    else if (btn.dataset.act === 'sim-send') logsSimSend();
  });
  sim.addEventListener('keydown', logsOnSimKey);
  for (const id of ['logs-sim-uid', 'logs-sim-content']) document.getElementById(id).addEventListener('input', logsSimRefresh);
  for (const [id, close] of [['logs-api-backdrop', logsCloseApi], ['logs-sim-backdrop', logsCloseSim]]) {
    const backdrop = document.getElementById(id);
    backdrop.addEventListener('mousedown', ev => {
      if (ev.target === backdrop) close();
    });
  }
  /* Esc 关闭;公共确认框开着时归它处理。捕获阶段注册:main.js 的冒泡监听会先把确认框关掉,晚了就判断不出来 */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape') return;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden')) return;
    if (!document.getElementById('logs-sim-backdrop').hidden) logsCloseSim();
    else if (!document.getElementById('logs-api-backdrop').hidden) logsCloseApi();
  }, true);
});
