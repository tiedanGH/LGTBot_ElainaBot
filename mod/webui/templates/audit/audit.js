/* ──── 操作审计 tab ────
 * 只读视图:唯一后端交互是按条件分批查询(AUDIT_LIST_ROUTE,刷新、换筛选与下滑加载都走它)。所有渲染字段一律 escapeHtml。
 *
 * 筛选分两排、各维度多选:第一排结果与来源(含各个子账号),第二排分类;同一组内取并集,不同组之间取交集,空集 = 全部。
 * 记录表滚到底部附近时自动接着取下一批;刷新与换筛选从第一批重来;状态不持久化,刷新页面回到全显。
 */

const AUDIT_LIST_ROUTE = '__AUDIT_LIST_ROUTE__';

let auditData = null;              /* 最近一次 payload(这一批记录 / 总条数 / 状态 / 类别 / 来源) */
let auditPage = 1;                 /* 已经取到第几批 */
let auditRows = [];                /* 已加载的记录 */
let auditIds = new Set();          /* 中途有新记录写入时,后一批会和前一批重叠,按 id 去重 */
let auditLoading = false;
let auditSeq = 0;                  /* 只认最后一次查询:连点筛选时先发的请求可能后到 */
/* 选中的筛选值;actor 是子账号名,与来源同在第二排 */
const auditFilter = {cat: new Set(), src: new Set(), actor: new Set(), result: new Set()};
/* 结果筛选的键、显示与图标,图标同表格里的结果列 */
const AUDIT_RESULTS = [['ok', '成功', '#i-check-circle'], ['err', '失败', '#i-x-circle'], ['partial', '部分', '#i-circle-half'], ['warn', '警告', '#i-alert-circle'], ['pending', '等待', '#i-hourglass']];

function auditFmtBytes(n) {
  if (n == null) return '—';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1024 / 1024).toFixed(2) + ' MB';
}

function auditFmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return d.getFullYear() + '-' +
         String(d.getMonth() + 1).padStart(2, '0') + '-' +
         String(d.getDate()).padStart(2, '0') + ' ' +
         String(d.getHours()).padStart(2, '0') + ':' +
         String(d.getMinutes()).padStart(2, '0') + ':' +
         String(d.getSeconds()).padStart(2, '0');
}

/* 相对时间,同 backup tab 的规则(该函数非全局,这里各 tab 自带一份)。 */
function auditFmtRelative(ts) {
  if (!ts) return '—';
  const diff = Math.floor(Date.now() / 1000) - ts;
  if (diff < 90) return '刚刚';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  const d = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date(today.getTime() - 86400000);
  const full = auditFmtTime(ts);
  if (d.toDateString() === today.toDateString()) return `今天 ${full.slice(11)}`;
  if (d.toDateString() === yesterday.toDateString()) return `昨天 ${full.slice(11)}`;
  return full;
}

/* cat 短码 → {icon, label};不在类别表里的显示问号图标与「未知类别」 */
function auditCatInfo(cat) {
  const info = (auditData && auditData.categories) ? auditData.categories[cat] : null;
  return info || { icon: '#i-help', label: '未知类别' };
}

function auditCatHtml(info, cat) {
  return '<svg class="ui-icon btn-icon"><use href="' +
         escapeHtml(info.icon || '#i-help') + '"/></svg>' +
         '<span class="btn-label">' + escapeHtml(info.label || cat) + '</span>';
}

/* 来源 → 徽标 class:面板 / 指令 / 自动 / API 四种触发方各用一色 */
function auditSrcBadgeClass(src) {
  if (src === '指令') return 'dash-badge dash-badge-warn';
  if (src === '自动') return 'dash-badge dash-badge-ok';
  if (src === 'API') return 'dash-badge audit-badge-api';
  return 'dash-badge';
}

/* 子账号写成「子 账号名」,筛选与记录里一样 */
function auditActorHtml(name) {
  return '<b>子</b> ' + escapeHtml(name);
}

function auditSrcHtml(e) {
  if (e.actor) return '<span class="dash-badge audit-badge-sub">' + auditActorHtml(e.actor) + '</span>';
  return '<span class="' + auditSrcBadgeClass(e.src) + '">' + escapeHtml(e.src || '—') + '</span>';
}

/* ──── 渲染:状态卡 ──── */
function auditApplyStatus(data) {
  document.getElementById('audit-path').textContent = data.audit_path || '—';
  const note = document.createElement('span');
  note.className = 'audit-status-note';
  note.textContent = ' · 保留 ' + (data.retention_days || 365) + ' 天';
  document.getElementById('audit-count-label').replaceChildren('记录条数', note);
  document.getElementById('audit-count').textContent = data.count || 0;
  document.getElementById('audit-oldest').textContent =
    data.oldest_ts ? auditFmtRelative(data.oldest_ts) : '（暂无记录）';
  document.getElementById('audit-size').textContent = auditFmtBytes(data.size_bytes || 0);
}

/* ──── 渲染:筛选 chips ────
 * 每枚 chip 带 data-dim(cat / src / actor / result)与 data-value;「全部」的 data-value 为空,清空它所在那一排。 */
function auditChip(dim, value, inner, active) {
  return '<button class="audit-chip' + (active ? ' active' : '') + '" type="button" data-dim="' + dim + '" data-value="' + escapeHtml(value) + '"' +
         (dim === 'cat' ? ' data-cat="' + escapeHtml(value) + '"' : dim === 'result' ? ' data-result="' + escapeHtml(value) + '"' : ' data-src="' + escapeHtml(value) + '"') + '>' + inner + '</button>';
}

function auditRenderChips() {
  const cats = (auditData && auditData.categories) || {};
  const f = auditFilter;
  document.getElementById('audit-filter-chips').innerHTML = auditChip('cat', '', '全部', f.cat.size === 0) +
    Object.entries(cats).map(([cat, info]) => auditChip('cat', cat, auditCatHtml(info, cat), f.cat.has(cat))).join('');
  const srcs = (auditData && auditData.sources) || [];
  const actors = (auditData && auditData.actors) || [];
  document.getElementById('audit-src-chips').innerHTML = auditChip('src', '', '全部', f.src.size === 0 && f.actor.size === 0) +
    srcs.map(s => auditChip('src', s, escapeHtml(s), f.src.has(s))).join('') +
    actors.map(a => auditChip('actor', a, auditActorHtml(a), f.actor.has(a))).join('');
  document.getElementById('audit-result-chips').innerHTML = auditChip('result', '', '全部', f.result.size === 0) +
    AUDIT_RESULTS.map(([k, label, icon]) => auditChip('result', k, '<svg class="ui-icon btn-icon"><use href="' + icon + '"/></svg><span class="btn-label">' + label + '</span>', f.result.has(k))).join('');
}

/* 点 chip:「全部」清空所在那一排,其余切换选中;换了筛选回到第一页重新查询 */
function auditOnChipClick(ev) {
  const chip = ev.target.closest('.audit-chip');
  if (!chip) return;
  const dim = chip.dataset.dim, value = chip.dataset.value;
  if (!value) {
    auditFilter[dim].clear();
    if (dim === 'src') auditFilter.actor.clear();
  } else if (auditFilter[dim].has(value)) {
    auditFilter[dim].delete(value);
  } else {
    auditFilter[dim].add(value);
  }
  auditRenderChips();
  auditLoad(1);
}

/* 结果:等待 / 部分 / 警告 / 成功 / 失败,各配一个图标;部分与警告悬停写全称 */
function auditResultHtml(e) {
  const [icon, kind, text, tip] = e.pending ? ['#i-hourglass', 'pending', '等待', '等待结果']
    : e.result === 'partial' ? ['#i-circle-half', 'partial', '部分', '部分成功']
    : e.result === 'warn' ? ['#i-alert-circle', 'warn', '警告', '成功，但有警告']
    : e.ok ? ['#i-check-circle', 'ok', '成功', ''] : ['#i-x-circle', 'err', '失败', ''];
  return '<span class="audit-result audit-result-' + kind + '"' + (tip ? ' title="' + tip + '"' : '') + '>' +
         '<svg class="ui-icon btn-icon"><use href="' + icon + '"/></svg>' + text + '</span>';
}

function auditFiltering() {
  return Object.values(auditFilter).some(s => s.size > 0);
}

/* ──── 渲染:记录表 ──── */
function auditRowHtml(e) {
  const cat = auditCatInfo(e.cat);
  const fullTime = escapeHtml(auditFmtTime(e.ts));
  const detail = e.detail || '';
  return `<tr>
      <td class="audit-col-time" title="${fullTime}">${escapeHtml(auditFmtRelative(e.ts))}</td>
      <td class="audit-col-cat"><span class="audit-cat" data-cat="${escapeHtml(e.cat || '')}">${auditCatHtml(cat, e.cat)}</span></td>
      <td class="audit-col-action" title="${escapeHtml(e.action || '')}">${escapeHtml(e.action || '')}</td>
      <td class="audit-col-detail">${detail
        ? '<span class="audit-detail-text" title="' + escapeHtml(detail) + '">' + escapeHtml(detail) + '</span>'
        : '<span class="audit-detail-text">—</span>'}</td>
      <td class="audit-col-src">${auditSrcHtml(e)}</td>
      <td class="audit-col-result">${auditResultHtml(e)}</td>
    </tr>`;
}

/* fresh 是这一批新增的行;append 为假时整表重画 */
function auditRenderRows(fresh, append) {
  const tbody = document.getElementById('audit-table-body');
  if (!auditRows.length) {
    const text = !auditFiltering()
      ? '暂无审计记录 —— 面板或指令触发的状态变更操作会自动记录在这里'
      : '所选条件下暂无记录（点各排的「全部」恢复全部显示）';
    tbody.innerHTML = '<tr class="audit-empty"><td colspan="6">' + escapeHtml(text) + '</td></tr>';
    return;
  }
  const html = fresh.map(auditRowHtml).join('');
  if (append) tbody.insertAdjacentHTML('beforeend', html);
  else tbody.innerHTML = html;
}

/* ──── 渲染:表格下方的加载状态 ──── */
function auditTotal() {
  return (auditData && auditData.total) || 0;
}

function auditRenderMore() {
  const more = document.getElementById('audit-more');
  const total = auditTotal();
  more.textContent = !total ? '' : auditRows.length < total
    ? (auditLoading ? '加载中……' : '已显示 ' + auditRows.length + ' / ' + total + ' 条，继续下滑加载')
    : '已全部显示，共 ' + total + ' 条';
}

/* 底部提示进入视野(含下方 300px)且还有没取的记录时接着取下一批 */
function auditMaybeMore() {
  const more = document.getElementById('audit-more');
  const scroller = more.closest('.page-content');
  if (auditLoading || !more.offsetParent || !scroller || auditRows.length >= auditTotal()) return;
  if (more.getBoundingClientRect().top < scroller.getBoundingClientRect().bottom + 300) auditLoad(auditPage + 1, true);
}

function auditApplyData(data, append) {
  if (!append) {
    auditRows = [];
    auditIds = new Set();
  }
  const fresh = (data.entries || []).filter(e => !auditIds.has(e.id));
  /* 接着取却没有新记录(超过末页时服务端给的是末页):到此为止,不再自动加载 */
  if (append && !fresh.length) data = Object.assign({}, data, {total: auditRows.length});
  auditData = data;
  auditPage = data.page || 1;
  fresh.forEach(e => auditIds.add(e.id));
  auditRows = auditRows.concat(fresh);
  auditApplyStatus(data);
  if (!append) auditRenderChips();
  auditRenderRows(fresh, append);
  auditRenderMore();
}

function auditLoadInline() {
  try {
    auditApplyData(JSON.parse(document.getElementById('audit-data').textContent));
  } catch (e) {
    console.warn('[audit] load failed:', e);
  }
}

/* 查询失败的提示:文字前放失败图标;空文字即清空 */
function auditShowMsg(text, kind) {
  const el = document.getElementById('audit-action-msg');
  if (!el) return;
  el.innerHTML = statusHtml(text, kind);
  el.className = 'audit-action-msg dash-msg-' + (kind || 'info');
}

/* ──── 按当前筛选取第 page 批:append 为真时接在已加载的后面(下滑加载),否则从头重画(刷新、换筛选) ──── */
async function auditLoad(page, append) {
  const seq = ++auditSeq;
  let ok = false;
  auditLoading = true;
  const btn = document.getElementById('audit-refresh-btn');
  if (append) auditRenderMore();
  else if (btn) { btn.disabled = true; setBtnIcon(btn, '#i-hourglass'); }
  const qs = new URLSearchParams({page: String(page)});
  for (const [dim, set] of Object.entries(auditFilter)) {
    if (set.size) qs.set(dim, [...set].join(','));
  }
  try {
    const r = await fetch(AUDIT_LIST_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') + qs.toString(), {cache: 'no-store'});
    const data = await r.json();
    if (seq !== auditSeq) return;
    if (data.success) {
      auditLoading = false;
      auditApplyData(data, append);
      auditShowMsg('');
      ok = true;
    } else {
      auditShowMsg(data.message || '查询失败', 'err');
    }
  } catch (e) {
    if (seq === auditSeq) auditShowMsg('请求失败：' + e.message, 'err');
  } finally {
    if (seq === auditSeq) {
      auditLoading = false;
      auditRenderMore();
      if (!append && btn) { btn.disabled = false; setBtnIcon(btn, '#i-refresh'); }
    }
  }
  /* 屏幕高、一批填不满时接着取;失败后不自动重试,等下次滚动 */
  if (ok && seq === auditSeq) auditMaybeMore();
}

window.addEventListener('DOMContentLoaded', () => {
  if (!document.querySelector('.audit')) return;
  auditLoadInline();
  document.getElementById('audit-refresh-btn').addEventListener('click', () => auditLoad(1));
  for (const id of ['audit-filter-chips', 'audit-src-chips', 'audit-result-chips']) {
    document.getElementById(id).addEventListener('click', auditOnChipClick);
  }
  /* 面板的滚动区是 .page-content;切到本标签时也查一次,防止底部提示早就在视野里 */
  const scroller = document.querySelector('.page-content');
  if (scroller) scroller.addEventListener('scroll', auditMaybeMore, {passive: true});
  const tab = document.querySelector('.tabs .tab[data-tab="audit"]');
  if (tab) tab.addEventListener('click', () => setTimeout(auditMaybeMore, 0));
  /* 详情点击展开 / 收起 */
  document.getElementById('audit-table-body').addEventListener('click', ev => {
    const el = ev.target.closest('.audit-detail-text');
    if (el) el.classList.toggle('expanded');
  });
});
