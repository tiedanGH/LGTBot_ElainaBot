/* ──── 设置弹窗(右上角齿轮)────
   左侧分页:主管理员是子账号 / 公开页面 / 页面设置 / 管理日志,子账号是账号信息 / 修改密码 / 账号日志与退出登录。
   页面设置只管顶部隐藏哪些标签,存在服务端各设备共用;仪表盘始终显示,修改不记审计 */
const SETTINGS_ROUTE = '__SETTINGS_ROUTE__';
const ACCOUNTS_ROUTE = '__ACCOUNTS_ROUTE__';
const ACCOUNTS_LOGS_ROUTE = '__ACCOUNTS_LOGS_ROUTE__';
const PUBLIC_SETTINGS_ROUTE = '__PUBLIC_SETTINGS_ROUTE__';
const SUB_BASE = '__SUB_BASE__';
let pageHiddenTabs = new Set('__HIDDEN_TABS__'.split(',').filter(Boolean));

const SETTINGS_PAGES = PANEL_VIEW
  ? [['me', '账号信息', '#i-user'], ['password', '修改密码', '#i-key'], ['mylogs', '账号日志', '#i-file-text']]
  : [['accounts', '子账号', '#i-users'], ['public', '公开页面', '#i-globe'], ['tabs', '页面设置', '#i-gear'], ['logs', '管理日志', '#i-file-text']];
/* 管理日志各类型的配色 */
const SETTINGS_KIND_CLASS = {login: 'ok', login_fail: 'err', logout: 'muted', password: 'warn', reset: 'warn', create: 'accent', update: 'accent', delete: 'err', public: 'warn'};

let settingsCurrent = '';
let settingsAcc = null;       /* 主管理员:子账号列表回包 */
let settingsMe = null;        /* 子账号:账号信息回包 */
let settingsPub = null;       /* 主管理员:公开页面回包 */
let settingsEditing = null;   /* 正在编辑的子账号,'' 为新建 */
let settingsCred = null;      /* 刚创建 / 重置的 {name, password, created},只显示这一次 */
let settingsLogTimer = 0;
let settingsLogFeed = null;   /* 管理日志的分批加载 */
let settingsMyFeed = null;    /* 子账号账号日志的分批加载 */

function settingsTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000), p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

function settingsUrl(route, params) {
  const q = new URLSearchParams(params || {}).toString();
  return route + TOKEN_QS + (q ? (TOKEN_QS ? '&' : '?') + q : '');
}

/* 带 body 时 POST JSON;失败抛出服务端给的原因 */
async function settingsFetch(url, body) {
  const opts = {cache: 'no-store'};
  if (body !== undefined) {
    opts.method = 'POST';
    opts.headers = {'Content-Type': 'application/json'};
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(url, opts);
  let d = null;
  try { d = await r.json(); } catch (e) {}
  if (!d) throw new Error('HTTP ' + r.status);
  if (!d.success) throw new Error(d.message || d.error || ('HTTP ' + r.status));
  return d;
}

/* clipboard API 需要 https/localhost 安全上下文;HTTP 面板走 textarea + execCommand 兜底 */
async function settingsCopy(text) {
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

async function settingsCopyBtn(btn, text) {
  const ok = await settingsCopy(text);
  const label = btnLabel(btn);
  setBtnIcon(btn, null, ok ? '已复制' : '复制失败');
  setTimeout(() => setBtnIcon(btn, null, label), 1500);
}

function settingsMsg(id, text, kind) {
  const el = document.getElementById(id);
  if (!el) return;
  el.innerHTML = statusHtml(text, kind);
  el.className = 'settings-msg' + (text ? ' dash-msg-' + kind : '');
}

function settingsBtn(act, icon, label, cls) {
  return '<button type="button" class="dash-btn dash-btn-small' + (cls ? ' ' + cls : '') + '" data-act="' + act + '"><svg class="ui-icon btn-icon"><use href="' + icon + '"/></svg><span class="btn-label">' + label + '</span></button>';
}

function settingsEmpty(text, kind) {
  return '<div class="settings-empty' + (kind ? ' dash-msg-' + kind : '') + '">' + (kind ? statusHtml(text, kind) : escapeHtml(text)) + '</div>';
}

/* 重绘当前页并保住滚动位置 */
function settingsPaint(html) {
  const box = document.getElementById('settings-page');
  const top = box.scrollTop;
  box.innerHTML = html;
  box.scrollTop = top;
}

/* ──── 顶部标签显隐 ──── */
function applyHiddenTabs() {
  document.querySelectorAll('.tabs .tab').forEach(btn => {
    btn.hidden = btn.dataset.tab !== 'dashboard' && pageHiddenTabs.has(btn.dataset.tab);
  });
  /* 正在看的标签被隐藏时回到第一个标签 */
  const active = document.querySelector('.tabs .tab.active');
  if (active && active.hidden) document.querySelector('.tabs .tab:not([hidden])').click();
}

/* 标签名不含「清理」「实时」等角标 */
function tabLabel(btn) {
  return [...btn.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent).join('').trim();
}

/* 标签栏里这个标签的图标 */
function settingsTabIcon(tab) {
  const use = document.querySelector('.tabs .tab[data-tab="' + tab + '"] .tab-icon use');
  return use ? use.getAttribute('href') : '#i-list';
}

/* 权限的配色:最高风险标签红底,高风险标签与重启黄底,只读页面蓝底;d 是带 critical / risky / readonly 的回包 */
function settingsPermClass(d, tab) {
  return d.critical.includes(tab) ? ' crit' : d.risky.includes(tab) ? ' risk' : d.readonly.includes(tab) ? ' safe' : '';
}

/* a 是账号(pages / restart) */
function settingsChips(a, d) {
  const names = Object.fromEntries(d.tabs);
  return a.pages.map(t => '<span class="acc-chip' + settingsPermClass(d, t) + '"><svg class="ui-icon"><use href="' + escapeHtml(settingsTabIcon(t)) + '"/></svg>' +
    escapeHtml(names[t] || t) + '</span>').join('') +
    (a.restart ? '<span class="acc-chip risk"><svg class="ui-icon"><use href="#i-restart"/></svg>重启</span>' : '');
}

/* 分批加载的日志列表:列表滚到底部附近时接着取下一批,按 seq 去重,接着取却没有新记录(超过末页)时到此为止。
   fetchPage(page) 返回 {logs, total, page};load(false) 从第一批重来,apply(d) 直接用已经取到的第一批 */
function settingsFeed(fetchPage, listId, moreId, emptyText) {
  const f = {page: 0, total: 0, seqs: new Set(), loading: false, gen: 0};
  const list = () => document.getElementById(listId);
  f.status = () => {
    const el = document.getElementById(moreId);
    if (!el) return;
    const n = f.seqs.size;
    el.textContent = !f.total ? '' : n < f.total ? (f.loading ? '加载中……' : '已显示 ' + n + ' / ' + f.total + ' 条，继续下滑加载') : '已全部显示，共 ' + f.total + ' 条';
  };
  f.apply = (d, append) => {
    const el = list();
    if (!el) return;
    if (!append) f.seqs = new Set();
    const fresh = (d.logs || []).filter(e => !f.seqs.has(e.seq));
    fresh.forEach(e => f.seqs.add(e.seq));
    f.page = d.page || 1;
    f.total = append && !fresh.length ? f.seqs.size : (d.total || 0);
    if (append) el.insertAdjacentHTML('beforeend', fresh.map(settingsLogRow).join(''));
    else {
      el.innerHTML = fresh.length ? fresh.map(settingsLogRow).join('') : settingsEmpty(emptyText);
      el.scrollTop = 0;
    }
    f.status();
  };
  f.load = async (append) => {
    if (append && (f.loading || f.seqs.size >= f.total)) return null;
    const gen = append ? f.gen : ++f.gen;
    f.loading = true;
    f.status();
    let d;
    try {
      d = await fetchPage(append ? f.page + 1 : 1);
    } catch (err) {
      if (gen === f.gen) {
        f.loading = false;
        if (!append && list()) list().innerHTML = settingsEmpty(err.message, 'err');
        f.status();
      }
      return null;
    }
    if (gen !== f.gen) return null;
    f.loading = false;
    f.apply(d, append);
    f.more();
    return d;
  };
  /* 列表还没填满或已滚到底部附近就接着取 */
  f.more = () => {
    const el = list();
    if (el && !f.loading && f.seqs.size < f.total && el.scrollTop + el.clientHeight >= el.scrollHeight - 200) f.load(true);
  };
  return f;
}

/* ──── 打开 / 切页 ──── */
function settingsOpen() {
  settingsCred = null;
  settingsEditing = null;
  document.getElementById('settings-backdrop').hidden = false;
  settingsShow(settingsCurrent || SETTINGS_PAGES[0][0]);
}

function settingsClose() {
  document.getElementById('settings-backdrop').hidden = true;
  settingsCred = null;
}

function settingsShow(page) {
  settingsCurrent = page;
  document.getElementById('settings-nav').innerHTML = SETTINGS_PAGES.map(([id, label, icon]) =>
    '<button type="button" class="settings-nav-item' + (id === page ? ' active' : '') + '" data-page="' + id + '"><svg class="ui-icon"><use href="' + icon + '"/></svg><span>' + label + '</span></button>').join('') +
    (PANEL_VIEW ? '<button type="button" class="settings-nav-item settings-nav-logout" data-act="logout"><svg class="ui-icon"><use href="#i-logout"/></svg><span>退出登录</span></button>' : '');
  const box = document.getElementById('settings-page');
  box.scrollTop = 0;
  /* 日志页:标题与筛选固定,只有列表滚动 */
  box.classList.toggle('settings-page-split', page === 'logs' || page === 'mylogs');
  if (page === 'accounts') settingsLoadAccounts();
  else if (page === 'public') settingsLoadPublic();
  else if (page === 'tabs') settingsRenderTabs();
  else if (page === 'logs') settingsRenderLogs();
  else settingsLoadMe();
}

/* ──── 主管理员:子账号 ──── */
function settingsLink(name) {
  return location.origin + SUB_BASE + 'panel?u=' + encodeURIComponent(name);
}

async function settingsLoadAccounts() {
  if (!settingsAcc) settingsPaint(settingsEmpty('加载中……'));
  try {
    settingsAcc = await settingsFetch(settingsUrl(ACCOUNTS_ROUTE));
  } catch (err) {
    if (settingsCurrent === 'accounts') settingsPaint(settingsEmpty(err.message, 'err'));
    return;
  }
  if (settingsCurrent === 'accounts') settingsRenderAccounts();
}

function settingsCredHtml() {
  const c = settingsCred, link = settingsLink(c.name);
  const row = (k, v) => '<div class="acc-cred-row"><span class="acc-cred-k">' + k + '</span><code class="acc-cred-v">' + escapeHtml(v) + '</code>' +
    '<button type="button" class="dash-btn dash-btn-small" data-act="copy" data-copy="' + escapeHtml(v) + '"><svg class="ui-icon btn-icon"><use href="#i-clipboard"/></svg><span class="btn-label">复制</span></button></div>';
  return '<div class="acc-cred">' +
    '<div class="acc-cred-head">' + statusIcon('ok') + '<span>' + (c.created ? '已创建子账号 ' : '已重置密码：') + escapeHtml(c.name) + '</span>' +
    '<button type="button" class="settings-close" data-act="cred-close" title="关闭"><svg class="ui-icon"><use href="#i-x"/></svg></button></div>' +
    row('登录链接', link) + row('密码', c.password) +
    '<p class="settings-hint">' + statusIcon('warn') + '密码只显示这一次，请转交给账号所有者</p></div>';
}

function settingsEditor(a) {
  const pages = a ? a.pages : settingsAcc.default_pages;
  const tips = {' crit': ' title="最高风险权限"', ' risk': ' title="高风险权限"', ' safe': ' title="只读页面"', '': ''};
  const picks = settingsAcc.tabs.map(([id, name]) => {
    const cls = settingsPermClass(settingsAcc, id);
    return '<label class="settings-tab' + cls + '"' + tips[cls] + '><input type="checkbox" data-pick="' + escapeHtml(id) + '"' +
      (pages.includes(id) ? ' checked' : '') + '><svg class="ui-icon"><use href="' + escapeHtml(settingsTabIcon(id)) + '"/></svg>' + escapeHtml(name) + '</label>';
  }).join('');
  return '<div class="acc-card acc-editor settings-form" data-name="' + (a ? escapeHtml(a.name) : '') + '">' +
    (a ? '<div class="acc-card-head"><span class="acc-name">' + escapeHtml(a.name) + '</span></div>'
       : '<label class="settings-field"><span>账号</span><input id="acc-new-name" class="settings-input" maxlength="16" autocomplete="off" spellcheck="false" placeholder="2–16 位字母、数字、下划线、连字符或汉字"></label>') +
    '<div class="settings-tabs">' + picks + '</div>' +
    '<label class="settings-tab acc-restart-pick risk" title="高风险权限"><input type="checkbox" data-restart' + (a && a.restart ? ' checked' : '') +
    '><svg class="ui-icon"><use href="#i-restart"/></svg>重启权限：可操作机器人「重启」与「计划重启」</label>' +
    '<div class="settings-page-foot"><span id="acc-msg" class="settings-msg"></span>' + settingsBtn('acc-cancel', '#i-x', '取消') +
    (a ? settingsBtn('acc-save', '#i-save', '保存', 'dash-btn-primary') : settingsBtn('acc-create', '#i-plus', '创建', 'dash-btn-primary')) + '</div></div>';
}

function settingsAccountCard(a) {
  if (settingsEditing === a.name) return settingsEditor(a);
  const last = a.last_seen ? '上次在线 ' + settingsTime(a.last_seen.ts) + (a.last_seen.ip ? ' · ' + escapeHtml(a.last_seen.ip) : '') : '从未登录';
  return '<div class="acc-card" data-name="' + escapeHtml(a.name) + '">' +
    '<div class="acc-card-head"><span class="acc-name">' + escapeHtml(a.name) + '</span>' +
    (a.online ? '<span class="acc-online">在线 ' + escapeHtml(String(a.online)) + '</span>' : '') +
    '<span class="acc-meta" title="上次打开或刷新面板的时间与 IP（含自动登录）">' + last + '</span></div>' +
    '<div class="acc-chips">' + settingsChips(a, settingsAcc) + '</div>' +
    '<div class="acc-actions">' + settingsBtn('acc-copy-link', '#i-clipboard', '复制链接') + settingsBtn('acc-edit', '#i-edit', '编辑权限') +
    settingsBtn('acc-reset', '#i-key', '重置密码', 'dash-btn-warn') + settingsBtn('acc-delete', '#i-trash', '删除', 'dash-btn-danger') + '</div></div>';
}

function settingsRenderAccounts() {
  const list = settingsAcc.accounts, adding = settingsEditing === '';
  settingsPaint('<div class="settings-page-head"><span class="settings-label">子账号<span class="title-count">' + escapeHtml(String(list.length)) + '</span></span>' +
    (adding ? '' : settingsBtn('acc-new', '#i-plus', '新建子账号', 'dash-btn-primary')) + '</div>' +
    (settingsCred ? settingsCredHtml() : '') + (adding ? settingsEditor(null) : '') +
    (list.length ? '<div class="acc-list">' + list.map(settingsAccountCard).join('') + '</div>'
                 : (adding ? '' : settingsEmpty('还没有子账号'))));
  if (adding) document.getElementById('acc-new-name').focus();
}

async function settingsAccountPost(body) {
  settingsAcc = await settingsFetch(settingsUrl(ACCOUNTS_ROUTE), body);
  return settingsAcc;
}

/* 这次新增的红色 / 黄色权限名:新建时是全部勾选的,保存时是原来没有的 */
function settingsRiskyAdded(pages, restart, before) {
  const names = Object.fromEntries(settingsAcc.tabs);
  const added = pages.filter(t => !before.pages.includes(t));
  return [added.filter(t => settingsAcc.critical.includes(t)).map(t => names[t] || t),
          added.filter(t => settingsAcc.risky.includes(t)).map(t => names[t] || t).concat(restart && !before.restart ? ['重启'] : [])];
}

/* 新建与保存权限:新增了红色或黄色权限时先确认;出错时提示写在编辑框底部 */
async function settingsSubmitEditor(btn, op) {
  const form = btn.closest('.acc-editor');
  const pages = [...form.querySelectorAll('input[data-pick]:checked')].map(b => b.dataset.pick);
  const restart = form.querySelector('input[data-restart]').checked;
  const name = op === 'create' ? document.getElementById('acc-new-name').value.trim() : form.dataset.name;
  if (!name) return settingsMsg('acc-msg', '请填写账号', 'err');
  if (!pages.length) return settingsMsg('acc-msg', '请至少选择一个可访问的页面', 'err');
  const before = (op === 'update' && settingsAcc.accounts.find(a => a.name === name)) || {pages: [], restart: false};
  const [crit, risk] = settingsRiskyAdded(pages, restart, before);
  if (crit.length || risk.length) {
    const lines = (crit.length ? '最高风险：' + crit.join('、') + '\n' : '') + (risk.length ? '高风险：' + risk.join('、') + '\n' : '');
    const head = op === 'create' ? '新建的子账号 ' + name + ' 将获得以下权限：' : '将为 ' + name + ' 新增以下权限：';
    const ok = await dashConfirm(head + '\n\n' + lines + '\n这些权限可改动服务器上的程序、配置或数据，请只授予可信的账号。',
                                 {level: crit.length ? 'danger' : 'warn', okText: '确定授予'});
    if (!ok) return;
  }
  setBtnBusy(btn, op === 'create' ? '创建中……' : '保存中……');
  try {
    const d = await settingsAccountPost({op, name, pages, restart});
    settingsEditing = null;
    settingsCred = op === 'create' ? {name, password: d.password, created: true} : null;
    settingsRenderAccounts();
    if (op === 'create') document.getElementById('settings-page').scrollTop = 0;
  } catch (err) {
    clearBtnBusy(btn);
    settingsMsg('acc-msg', err.message, 'err');
  }
}

async function settingsResetPassword(name) {
  const input = await dashPrompt('确定重置 ' + name + ' 的密码？\n\n留空随机生成新密码，也可在下方设置密码。该账号已有的登录会全部退出。', {okText: '重置', level: 'warn'});
  if (input === null) return;
  try {
    const d = await settingsAccountPost({op: 'reset', name, password: input.trim()});
    settingsEditing = null;
    settingsCred = {name, password: d.password, created: false};
    settingsRenderAccounts();
    document.getElementById('settings-page').scrollTop = 0;
  } catch (err) {
    await dashAlert('重置失败：' + err.message, {level: 'danger'});
  }
}

async function settingsDeleteAccount(name) {
  if (!await dashConfirm('删除子账号 ' + name + '？\n\n该账号的登录立即失效，账号日志一并删除。', {level: 'danger', okText: '删除'})) return;
  try {
    await settingsAccountPost({op: 'delete', name});
    if (settingsCred && settingsCred.name === name) settingsCred = null;
    if (settingsEditing === name) settingsEditing = null;
    settingsRenderAccounts();
  } catch (err) {
    await dashAlert('删除失败：' + err.message, {level: 'danger'});
  }
}

/* ──── 主管理员:公开页面 ──── */
async function settingsLoadPublic() {
  if (!settingsPub) settingsPaint(settingsEmpty('加载中……'));
  try {
    settingsPub = await settingsFetch(settingsUrl(PUBLIC_SETTINGS_ROUTE));
  } catch (err) {
    if (settingsCurrent === 'public') settingsPaint(settingsEmpty(err.message, 'err'));
    return;
  }
  if (settingsCurrent === 'public') settingsRenderPublic();
}

function settingsPublicLink() {
  return location.origin + settingsPub.path;
}

function settingsRenderPublic() {
  const d = settingsPub, names = Object.fromEntries(d.tabs);
  const chips = d.pages.map(t => '<span class="acc-chip safe"><svg class="ui-icon"><use href="' + escapeHtml(settingsTabIcon(t)) + '"/></svg>' + escapeHtml(names[t] || t) + '</span>').join('');
  settingsPaint('<div class="settings-label">公开页面</div><p class="settings-hint">开启后，游客打开公开链接即可免登录查看下列页面</p>' +
    '<div class="pub-switch"><input type="checkbox" class="pcfg-switch" id="pub-enabled"' + (d.enabled ? ' checked' : '') + '><label for="pub-enabled">开启公开页面</label>' +
    '<span class="pub-state' + (d.enabled ? '' : ' off') + '">' + (d.enabled ? '已开启' : '未开启') + '</span><span id="pub-msg" class="settings-msg"></span></div>' +
    '<div class="me-grid">' +
    '<span class="me-k">公开链接</span><span class="me-v pub-link"><code class="acc-cred-v">' + escapeHtml(settingsPublicLink()) + '</code>' +
    settingsBtn('pub-copy', '#i-clipboard', '复制链接') + settingsBtn('pub-open', '#i-globe', '打开') + '</span>' +
    '<span class="me-k">开放页面</span><span class="me-v acc-chips">' + chips + '</span>' +
    '<span class="me-k">访问限制</span><span class="me-v">同一 IP 每分钟最多访问 ' + escapeHtml(String(d.limit)) + ' 次，页面数据缓存 ' + escapeHtml(String(d.cache)) + ' 秒</span></div>');
}

/* 开关立即生效;失败时拨回原状 */
async function settingsSetPublic(box) {
  box.disabled = true;
  try {
    settingsPub = await settingsFetch(settingsUrl(PUBLIC_SETTINGS_ROUTE), {enabled: box.checked});
    if (settingsCurrent === 'public') settingsRenderPublic();
  } catch (err) {
    box.checked = !box.checked;
    box.disabled = false;
    settingsMsg('pub-msg', err.message, 'err');
  }
}

/* ──── 主管理员:页面设置 ──── */
function settingsRenderTabs() {
  const items = [...document.querySelectorAll('.tabs .tab')].map(btn => {
    const locked = btn.dataset.tab === 'dashboard';
    const item = document.createElement('label');
    item.className = 'settings-tab' + (locked ? ' locked' : '');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.dataset.tab = btn.dataset.tab;
    box.checked = locked || !pageHiddenTabs.has(btn.dataset.tab);
    box.disabled = locked;
    const icon = btn.querySelector('.tab-icon').cloneNode(true);
    icon.setAttribute('class', 'ui-icon');
    item.append(box, icon, tabLabel(btn));
    return item;
  });
  settingsPaint('<div class="settings-label">顶部标签</div><p class="settings-hint">取消勾选的标签不在顶部显示，仪表盘始终显示</p>' +
    '<div id="settings-tabs" class="settings-tabs"></div>' +
    '<div class="settings-page-foot"><span id="settings-msg" class="settings-msg"></span>' + settingsBtn('tabs-save', '#i-save', '保存', 'dash-btn-primary') + '</div>');
  document.getElementById('settings-tabs').replaceChildren(...items);
}

async function settingsSaveTabs(btn) {
  const hidden = [...document.querySelectorAll('#settings-tabs input:not(:checked)')].map(box => box.dataset.tab);
  setBtnBusy(btn, '保存中……');
  try {
    const d = await settingsFetch(settingsUrl(SETTINGS_ROUTE), {hidden_tabs: hidden});
    pageHiddenTabs = new Set(d.hidden_tabs);
    applyHiddenTabs();
    settingsMsg('settings-msg', '已保存', 'ok');
  } catch (err) {
    settingsMsg('settings-msg', err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

/* ──── 管理日志 ──── */
function settingsLogRow(e) {
  const who = e.account === e.target ? e.account : e.account + ' → ' + e.target;
  return '<div class="mlog-row"><span class="mlog-time">' + settingsTime(e.ts) + '</span>' +
    '<span class="mlog-kind mlog-' + (SETTINGS_KIND_CLASS[e.kind] || 'muted') + '">' + escapeHtml(e.kind_label) + '</span>' +
    '<span class="mlog-who">' + escapeHtml(who) + '</span>' + (e.ip ? '<span class="mlog-ip dash-mono">' + escapeHtml(e.ip) + '</span>' : '') +
    (e.detail ? '<span class="mlog-detail">' + escapeHtml(e.detail) + '</span>' : '') + '</div>';
}

function settingsRenderLogs() {
  settingsPaint('<div class="settings-page-head"><span class="settings-label">管理日志<span id="mlog-count" class="title-count"></span><span id="mlog-days" class="settings-note"></span></span></div>' +
    '<div class="mlog-filters">' +
    '<select id="mlog-account" class="settings-select"><option value="">全部账号</option></select>' +
    '<select id="mlog-kind" class="settings-select"><option value="">全部类型</option></select>' +
    '<span class="settings-search"><svg class="ui-icon"><use href="#i-search"/></svg><input id="mlog-q" class="settings-input" type="search" maxlength="50" placeholder="搜索账号、IP 或说明"></span>' +
    settingsBtn('logs-refresh', '#i-refresh', '刷新') + '</div>' +
    '<div id="mlog-list" class="mlog-list">' + settingsEmpty('加载中……') + '</div><div id="mlog-more" class="mlog-more"></div>');
  settingsLogFeed = settingsFeed(page => settingsFetch(settingsUrl(ACCOUNTS_LOGS_ROUTE, {
    account: document.getElementById('mlog-account').value, kind: document.getElementById('mlog-kind').value,
    q: document.getElementById('mlog-q').value.trim(), page,
  })), 'mlog-list', 'mlog-more', '没有符合条件的记录');
  document.getElementById('mlog-list').addEventListener('scroll', () => settingsLogFeed.more(), {passive: true});
  settingsLoadLogs();
}

function settingsFillSelect(sel, options) {
  const cur = sel.value;
  sel.innerHTML = options.map(([v, label]) => '<option value="' + escapeHtml(v) + '">' + escapeHtml(label) + '</option>').join('');
  sel.value = options.some(o => o[0] === cur) ? cur : '';
}

/* 按当前筛选从第一批重新加载(打开、刷新、换筛选与搜索) */
async function settingsLoadLogs() {
  if (!settingsLogFeed || !document.getElementById('mlog-account')) return;
  const d = await settingsLogFeed.load(false);
  if (!d) return;
  settingsFillSelect(document.getElementById('mlog-account'), [['', '全部账号']].concat(d.accounts.map(n => [n, n])));
  settingsFillSelect(document.getElementById('mlog-kind'), [['', '全部类型']].concat(Object.entries(d.kinds)));
  document.getElementById('mlog-days').textContent = '保留 ' + d.retention_days + ' 天';
  document.getElementById('mlog-count').textContent = d.total;
}

/* ──── 子账号:账号信息 / 修改密码 / 账号日志 ──── */
async function settingsLoadMe() {
  if (!settingsMe) settingsPaint(settingsEmpty('加载中……'));
  try {
    settingsMe = await settingsFetch(SUB_BASE + 'me');
  } catch (err) {
    settingsPaint(settingsEmpty(err.message, 'err'));
    return;
  }
  if (settingsCurrent === 'me') settingsRenderMe();
  else if (settingsCurrent === 'password') settingsRenderPassword();
  else if (settingsCurrent === 'mylogs') settingsRenderMyLogs();
}

function settingsRenderMe() {
  const a = settingsMe.account;
  settingsPaint('<div class="settings-label">账号信息</div><div class="me-grid">' +
    '<span class="me-k">账号</span><span class="me-v">' + escapeHtml(a.name) + '</span>' +
    '<span class="me-k">可用权限</span><span class="me-v acc-chips">' + settingsChips(a, settingsMe) + '</span>' +
    '<span class="me-k">创建时间</span><span class="me-v">' + settingsTime(a.created) + '</span></div>' +
    '<p class="settings-hint">子账号可用权限由主管理员设置</p>');
}

function settingsRenderPassword() {
  const field = (label, id, auto, hint) => '<label class="settings-field"><span>' + label + '</span><input id="' + id + '" class="settings-input" type="password" maxlength="' +
    escapeHtml(String(settingsMe.pw_max)) + '" autocomplete="' + auto + '"' + (hint ? ' placeholder="' + hint + '"' : '') + '></label>';
  settingsPaint('<div class="settings-form settings-pw"><div class="settings-label">修改密码</div><p class="settings-hint">修改后其他设备上的登录会退出</p>' +
    field('当前密码', 'pw-old', 'current-password') + field('新密码', 'pw-new', 'new-password', escapeHtml(settingsMe.pw_min + '–' + settingsMe.pw_max) + ' 位') +
    field('确认新密码', 'pw-new2', 'new-password') +
    '<div class="settings-page-foot settings-foot-left">' + settingsBtn('pw-save', '#i-save', '保存', 'dash-btn-primary') + '<span id="pw-msg" class="settings-msg"></span></div></div>');
}

async function settingsSavePassword(btn) {
  const el = id => document.getElementById(id);
  if (!el('pw-old').value || !el('pw-new').value) return settingsMsg('pw-msg', '请填写当前密码和新密码', 'err');
  if (el('pw-new').value !== el('pw-new2').value) return settingsMsg('pw-msg', '两次输入的新密码不一致', 'err');
  setBtnBusy(btn, '保存中……');
  try {
    await settingsFetch(SUB_BASE + 'password', {old: el('pw-old').value, new: el('pw-new').value});
    ['pw-old', 'pw-new', 'pw-new2'].forEach(id => { el(id).value = ''; });
    settingsMsg('pw-msg', '密码已修改', 'ok');
  } catch (err) {
    settingsMsg('pw-msg', err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

function settingsRenderMyLogs() {
  settingsPaint('<div class="settings-label">账号日志<span class="title-count">' + escapeHtml(String(settingsMe.total)) + '</span></div>' +
    '<p class="settings-hint">本账号的登录、退出与改密码，以及主管理员对本账号的操作</p>' +
    (settingsMe.logs.length ? '<div id="mylog-list" class="mlog-list"></div><div id="mylog-more" class="mlog-more"></div>' : settingsEmpty('暂无记录')));
  if (!settingsMe.logs.length) return;
  settingsMyFeed = settingsFeed(page => settingsFetch(SUB_BASE + 'me?page=' + page), 'mylog-list', 'mylog-more', '暂无记录');
  settingsMyFeed.apply(settingsMe, false);
  document.getElementById('mylog-list').addEventListener('scroll', () => settingsMyFeed.more(), {passive: true});
  settingsMyFeed.more();
}

async function settingsLogout() {
  if (!await dashConfirm('确认退出登录？', {level: 'info', okText: '退出'})) return;
  try { await settingsFetch(SUB_BASE + 'logout', {}); } catch (e) {}
  location.reload();
}

/* ──── 事件 ──── */
function settingsAct(act, el) {
  const card = el.closest('.acc-card');
  const name = card ? card.dataset.name : '';
  if (act === 'settings-close') settingsClose();
  else if (act === 'logout') settingsLogout();
  else if (act === 'tabs-save') settingsSaveTabs(el);
  else if (act === 'logs-refresh') settingsLoadLogs();
  else if (act === 'pw-save') settingsSavePassword(el);
  else if (act === 'copy') settingsCopyBtn(el, el.dataset.copy);
  else if (act === 'acc-copy-link') settingsCopyBtn(el, settingsLink(name));
  else if (act === 'pub-copy') settingsCopyBtn(el, settingsPublicLink());
  else if (act === 'pub-open') window.open(settingsPublicLink(), '_blank', 'noopener');
  else if (act === 'cred-close') { settingsCred = null; settingsRenderAccounts(); }
  else if (act === 'acc-new') { settingsEditing = ''; settingsCred = null; settingsRenderAccounts(); }
  else if (act === 'acc-edit') { settingsEditing = name; settingsRenderAccounts(); }
  else if (act === 'acc-cancel') { settingsEditing = null; settingsRenderAccounts(); }
  else if (act === 'acc-create') settingsSubmitEditor(el, 'create');
  else if (act === 'acc-save') settingsSubmitEditor(el, 'update');
  else if (act === 'acc-reset') settingsResetPassword(name);
  else if (act === 'acc-delete') settingsDeleteAccount(name);
}

document.getElementById('settings-btn').addEventListener('click', settingsOpen);
(function () {
  const backdrop = document.getElementById('settings-backdrop');
  backdrop.addEventListener('mousedown', ev => {
    if (ev.target === backdrop) settingsClose();
  });
  backdrop.addEventListener('click', ev => {
    const nav = ev.target.closest('[data-page]');
    if (nav) return settingsShow(nav.dataset.page);
    const el = ev.target.closest('[data-act]');
    if (el && !el.disabled) settingsAct(el.dataset.act, el);
  });
  /* 输入框里回车 = 点所在表单的主按钮 */
  backdrop.addEventListener('keydown', ev => {
    if (ev.key !== 'Enter' || ev.target.tagName !== 'INPUT' || ev.target.type === 'checkbox') return;
    const form = ev.target.closest('.settings-form');
    const btn = form && form.querySelector('.dash-btn-primary');
    if (btn) {
      ev.preventDefault();
      ev.stopPropagation();
      btn.click();
    }
  });
  backdrop.addEventListener('input', ev => {
    if (ev.target.id !== 'mlog-q') return;
    clearTimeout(settingsLogTimer);
    settingsLogTimer = setTimeout(settingsLoadLogs, 300);
  });
  backdrop.addEventListener('change', ev => {
    if (ev.target.id === 'mlog-account' || ev.target.id === 'mlog-kind') settingsLoadLogs();
    else if (ev.target.id === 'pub-enabled') settingsSetPublic(ev.target);
  });
  /* 公共确认框开着时 Esc 归它处理 */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || backdrop.hidden) return;
    if (!document.getElementById('dash-modal-backdrop').classList.contains('hidden')) return;
    settingsClose();
  });
})();
applyHiddenTabs();
