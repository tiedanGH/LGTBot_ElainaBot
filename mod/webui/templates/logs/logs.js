let logsFilter = 'all';
let logsAutoRefresh = true;
let logsCache = [];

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
  const filtered = logsCache.filter(l => {
    if (logsFilter === 'all') return true;
    if (logsFilter === 'in') return l.direction === 'in';
    if (logsFilter === 'out') return l.direction === 'out';
    if (logsFilter === 'group') return l.kind === 'group';
    if (logsFilter === 'private') return l.kind === 'private';
    return true;
  });
  const list = document.getElementById('log-list');
  const stats = document.getElementById('logs-stats');
  stats.textContent = '共 ' + logsCache.length + ' / 显示 ' + filtered.length +
    '  ·  ' + (logsAutoRefresh ? '自动刷新中' : '已暂停');
  if (!filtered.length) {
    list.innerHTML = '<div class="empty">暂无日志</div>';
    return;
  }
  const rows = filtered.slice().reverse().map(l => {
    const cls = 'log-row ' + (l.direction === 'in' ? 'in' : 'out');
    const dir = '<svg class="ui-icon"><use href="' +
      (l.direction === 'in' ? '#i-arrow-down' : '#i-arrow-up') + '"/></svg>' +
      (l.direction === 'in' ? '收' : '发');
    const kindTag = '<span class="kind-tag">' + (l.kind === 'group' ? '群' : '私') + '</span>';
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

async function logsRefresh() {
  if (!logsAutoRefresh) return;
  try {
    const r = await fetch(apiUrl(PAGE_KEY), { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const text = await r.text();
    const m = text.match(/<script id="log-data"[^>]*>([\s\S]*?)<\/script>/);
    if (m) {
      logsCache = JSON.parse(m[1]);
      logsRender();
    }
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

function logsRenderApi() {
  const c = logsApiConf;
  const ready = !!c && !logsApiBusy;
  const sw = document.getElementById('logs-api-enabled');
  sw.checked = !!(c && c.enabled);
  sw.disabled = !ready;
  const state = document.getElementById('logs-api-state');
  state.textContent = !c ? '' : c.enabled ? '外部程序可以调用' : '已停用，外部调用会返回 403';
  state.classList.toggle('off', !!c && !c.enabled);
  document.getElementById('logs-api-token').value = c ? c.token : '';
  document.getElementById('logs-api-url').textContent = logsApiUrl();
  document.getElementById('logs-api-example').textContent =
    'curl -X POST ' + logsApiUrl() + ' \\\n' +
    '  -H "Authorization: Bearer <token>" \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{"user_openid": "<玩家 openid>", "group_openid": "<群 openid>", "content": "/新游戏 五子棋"}\'';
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
    logsApiConf = {enabled: d.enabled, token: d.token};
    logsSetMsg('logs-api-msg', '');
  } catch (e) {
    logsSetMsg('logs-api-msg', '读取失败：' + e.message, 'bad');
  }
  logsRenderApi();
}

function logsCloseApi() {
  document.getElementById('logs-api-backdrop').hidden = true;
  document.getElementById('logs-api-token').type = 'password';
  setBtnIcon(document.querySelector('#logs-api [data-act="api-show"]'), null, '显示');
  logsApiConf = null;
}

async function logsApiSave(body) {
  logsApiBusy = true;
  logsRenderApi();
  try {
    const d = await logsApiFetch(MSGAPI_SETTINGS_ROUTE, body);
    if (!d.success) throw new Error(d.message || d.error || '保存失败');
    logsApiConf = {enabled: d.enabled, token: d.token};
    logsSetMsg('logs-api-msg', d.message || '已保存', 'ok');
  } catch (e) {
    logsSetMsg('logs-api-msg', e.message, 'bad');
  }
  logsApiBusy = false;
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
  } else if (act === 'api-show') {
    const input = document.getElementById('logs-api-token');
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    setBtnIcon(btn, null, show ? '隐藏' : '显示');
  } else if (act === 'api-copy-token') {
    const ok = await logsCopy(logsApiConf.token);
    logsSetMsg('logs-api-msg', ok ? 'Token 已复制到剪贴板' : '复制失败，请点「显示」后手动复制', ok ? 'ok' : 'bad');
  } else if (act === 'api-regen') {
    if (!await dashConfirm('确定重新生成 Token 吗？\n\n旧 Token 会立即失效，已接入的调用方需要换成新 Token。', {level: 'warn', okText: '重新生成'})) return;
    await logsApiSave({regenerate: true});
  } else if (act === 'api-custom') {
    const v = await dashPrompt('请输入新的 Token（32～128 位字母、数字或 . _ ~ - 符号）\n\n保存后旧 Token 会立即失效。', {level: 'warn', okText: '保存'});
    if (v === null || !v.trim()) return;
    await logsApiSave({token: v.trim()});
  }
}

function logsSimCount() {
  const n = document.getElementById('logs-sim-content').value.trim().length;
  document.getElementById('logs-sim-count').textContent = n ? n + ' / ' + LOGS_SIM_MAX : '';
}

function logsOpenSim() {
  document.getElementById('logs-sim-backdrop').hidden = false;
  logsSetMsg('logs-sim-msg', '');
  logsSimCount();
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
  if (!content) return logsSetMsg('logs-sim-msg', '请填写消息内容', 'bad');
  logsSimBusy = true;
  const btn = document.querySelector('#logs-sim [data-act="sim-send"]');
  setBtnBusy(btn, '发送中');
  try {
    const d = await logsApiFetch(MSGAPI_SIMULATE_ROUTE, {user_openid: uid, group_openid: gid, content});
    if (!d.success) throw new Error(d.error || d.message || '发送失败');
    logsSetMsg('logs-sim-msg', '已转发给引擎：' + (d.user_name || uid) + ' · ' + (gid ? '群 ' + (d.group_name || gid) : '私信'), 'ok');
    box.value = '';
    logsSimCount();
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
    btn.addEventListener('click', () => {
      logsFilter = btn.dataset.f;
      document.querySelectorAll('.filters button[data-f]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      logsRender();
    });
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
  document.getElementById('logs-sim-open').addEventListener('click', logsOpenSim);
  const sim = document.getElementById('logs-sim');
  sim.addEventListener('click', ev => {
    const btn = ev.target.closest('[data-act]');
    if (!btn || btn.disabled) return;
    if (btn.dataset.act === 'sim-close') logsCloseSim();
    else if (btn.dataset.act === 'sim-send') logsSimSend();
  });
  sim.addEventListener('keydown', logsOnSimKey);
  document.getElementById('logs-sim-content').addEventListener('input', logsSimCount);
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
