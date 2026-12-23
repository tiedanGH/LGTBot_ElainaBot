/* ═══ 定时任务标签:系统任务的开关 / 时间 / 保留天数与立即执行,群统计订阅的时间与退订,@全体预约的取消;改动类接口回完整 payload,整页重绘 ═══ */
const SCHED_LIST_ROUTE = '__SCHEDULE_LIST_ROUTE__';
const SCHED_SYSTEM_ROUTE = '__SCHEDULE_SYSTEM_ROUTE__';
const SCHED_RUN_ROUTE = '__SCHEDULE_RUN_ROUTE__';
const SCHED_SUB_ROUTE = '__SCHEDULE_SUB_ROUTE__';
const SCHED_AT_ALL_ROUTE = '__SCHEDULE_AT_ALL_ROUTE__';

let schedData = null;

const SCHED_DESC = {
  backup: '备份引擎数据库：若启动时错过今天备份时间，自动补备',
  cache_cleanup: '勾选的图片缓存只保留近 N 天',
  core_cleanup: '游戏子进程崩溃留下的 core 文件只保留近 N 天',
};

async function schedPost(route, body) {
  const r = await fetch(route + TOKEN_QS, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return r.json();
}

/* epoch 秒 → 今天 / 明天 HH:MM,其余带月日;sec 为真时带秒,用于已发生的时刻与能指定到秒的 @全体成员 预约,其余计划中的不带 */
function schedFmt(ts, sec) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const hm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0') +
             (sec ? ':' + String(d.getSeconds()).padStart(2, '0') : '');
  const today = new Date();
  const tomorrow = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1);
  if (d.toDateString() === today.toDateString()) return '今天 ' + hm;
  if (d.toDateString() === tomorrow.toDateString()) return '明天 ' + hm;
  return String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0') + ' ' + hm;
}

function schedGroup(gid) {
  const name = (schedData.group_names || {})[gid];
  return (name ? '<span class="sched-group">' + escapeHtml(name) + '</span>' : '') + '<span class="sched-gid">' + escapeHtml(gid) + '</span>';
}

/* 上次执行:时刻 + 成败图标 + 说明;执行中单独标出 */
function schedLast(last, running) {
  if (running) return '<span class="sched-state run"><svg class="ui-icon"><use href="#i-hourglass"/></svg>执行中</span>';
  if (!last || !last.ts) return '<span class="sched-state">尚未执行</span>';
  const kind = last.ok === true ? ['ok', 'i-check-circle'] : last.ok === false ? ['err', 'i-alert'] : ['run', 'i-hourglass'];
  return '<span class="sched-state ' + kind[0] + '"><svg class="ui-icon"><use href="#' + kind[1] + '"/></svg>' + escapeHtml(schedFmt(last.ts, true)) + '</span>' +
    (last.detail ? '<span class="sched-detail">' + escapeHtml(last.detail) + '</span>' : '');
}

function schedStatus(last, running, next) {
  return '<div class="sched-status"><div>上次 ' + schedLast(last, running) + '</div><div>下次 <span class="sched-next">' + escapeHtml(next) + '</span></div></div>';
}

function schedSave(act) {
  return '<button class="dash-btn dash-btn-small dash-btn-primary" type="button" data-act="' + act + '" disabled><svg class="ui-icon btn-icon"><use href="#i-save"/></svg><span class="btn-label">保存</span></button>';
}

function schedSystemRow(j) {
  const keep = j.keep_days !== null && j.keep_days !== undefined;
  const mode = (on, text) => '<button type="button" class="pcfg-mode-btn' + (j.enabled === on ? ' active' : '') + '" data-act="sys-enable" data-on="' + (on ? 1 : 0) + '">' + text + '</button>';
  return '<div class="sched-row" data-job="' + escapeHtml(j.id) + '">' +
    '<div class="sched-main"><div class="sched-name">' + escapeHtml(j.label) + '</div><div class="sched-desc">' + escapeHtml(SCHED_DESC[j.id] || '') + '</div></div>' +
    '<div class="sched-controls">' +
      '<div class="pcfg-mode" role="group" aria-label="开关">' + mode(true, '开启') + mode(false, '关闭') + '</div>' +
      '<div class="sched-fields"><div class="sched-field-line">' +
        '<label class="sched-field">每天<input type="time" class="pcfg-input sched-time" value="' + escapeHtml(j.time) + '"></label>' +
        (keep ? '<label class="sched-field">保留<input type="number" class="pcfg-input sched-days" min="1" max="' + escapeHtml(schedData.keep_days_max) + '" value="' + escapeHtml(j.keep_days) + '">天</label>' : '') +
      '</div>' +
      (j.caches ? '<div class="sched-checks">' + Object.keys(schedData.cache_kinds).map(k =>
        '<label class="sched-check"><input type="checkbox" data-cache="' + escapeHtml(k) + '"' + (j.caches.includes(k) ? ' checked' : '') + '>' + escapeHtml(schedData.cache_kinds[k]) + '</label>').join('') + '</div>' : '') +
    '</div></div>' +
    schedStatus(j.last, j.running, j.enabled ? schedFmt(j.next) : '已关闭') +
    '<div class="sched-actions">' + schedSave('sys-save') +
      '<button class="dash-btn dash-btn-small" type="button" data-act="sys-run"' + (j.running ? ' disabled' : '') + '><svg class="ui-icon btn-icon"><use href="#i-play"/></svg><span class="btn-label">立即执行</span></button>' +
    '</div></div>';
}

function schedSubRow(s) {
  return '<div class="sched-row sched-sub" data-gid="' + escapeHtml(s.gid) + '">' +
    '<div class="sched-main">' + schedGroup(s.gid) + '</div>' +
    '<div class="sched-controls"><label class="sched-field">每天<input type="time" class="pcfg-input sched-time" value="' + escapeHtml(s.time) + '"></label></div>' +
    schedStatus(s.last, s.running, schedFmt(s.next)) +
    '<div class="sched-actions">' + schedSave('sub-save') +
      '<button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="sub-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消订阅</span></button>' +
    '</div></div>';
}

/* 预约带的按钮:个数,悬停看各按钮的文字 */
function schedButtons(kb) {
  const labels = (((kb || {}).content || {}).rows || []).flatMap(row => row.buttons.map(b => b.render_data.label));
  return labels.length ? ' · <span title="' + escapeHtml(labels.join(' | ')) + '">' + escapeHtml(labels.length) + ' 个按钮</span>' : '';
}

function schedAtRow(r) {
  return '<div class="sched-row sched-at" data-id="' + escapeHtml(r.id) + '">' +
    '<div class="sched-main">' + schedGroup(r.gid) + '<div class="sched-content" title="' + escapeHtml(r.content) + '">' + escapeHtml(r.content) + '</div></div>' +
    '<div class="sched-status"><div>发送 <span class="sched-next">' + escapeHtml(schedFmt(r.send_at, true)) + '</span></div>' +
      '<div>预约于 ' + escapeHtml(schedFmt(r.created_at, true)) + (r.src ? ' · ' + escapeHtml(r.src) : '') + schedButtons(r.keyboard) + '</div></div>' +
    '<div class="sched-actions"><button class="dash-btn dash-btn-small dash-btn-danger" type="button" data-act="at-cancel"><svg class="ui-icon btn-icon"><use href="#i-x"/></svg><span class="btn-label">取消预约</span></button></div>' +
    '</div>';
}

function schedHistRow(h) {
  return '<div class="sched-row sched-hist">' +
    '<div class="sched-main">' + schedGroup(h.gid) + '<div class="sched-content" title="' + escapeHtml(h.content) + '">' + escapeHtml(h.content) + '</div></div>' +
    '<div class="sched-status"><div>预约 ' + escapeHtml(schedFmt(h.send_at, true)) + '</div><div>' + schedLast({ts: h.ts, ok: h.ok, detail: h.detail}, false) + '</div></div>' +
    '</div>';
}

function schedEmpty(text) {
  return '<div class="sched-empty">' + text + '</div>';
}

function schedRender() {
  const d = schedData;
  document.getElementById('sched-system').innerHTML = d.system.map(schedSystemRow).join('');
  document.getElementById('sched-subs').innerHTML = d.subscriptions.length ? d.subscriptions.map(schedSubRow).join('') : schedEmpty('还没有群订阅');
  document.getElementById('sched-at-all').innerHTML = d.at_all.length ? d.at_all.map(schedAtRow).join('') : schedEmpty('没有待发送的预约');
  document.getElementById('sched-history').innerHTML = d.history.length ? d.history.map(schedHistRow).join('') : schedEmpty('暂无');
  document.getElementById('sched-sub-count').textContent = d.subscriptions.length;
  document.getElementById('sched-at-count').textContent = d.at_all.length;
  document.getElementById('sched-grace').textContent = d.at_all_grace_min;
  /* 数据备份页的「自动备份」卡跟着这里的设置走,不必刷新整页 */
  const backup = d.system.find(j => j.id === 'backup');
  const card = document.getElementById('backup-auto-interval');
  if (backup && card) card.textContent = backup.enabled ? '每天 ' + backup.time : '已关闭';
}

function schedMsg(text, kind) {
  const el = document.getElementById('sched-msg');
  el.innerHTML = statusHtml(text, kind);
  el.className = 'sched-msg dash-msg-' + (kind || 'info');
}

async function schedCall(btn, route, body) {
  setBtnBusy(btn, '处理中…');
  try {
    const res = await schedPost(route, body);
    if (res.success) {
      schedData = res;
      schedRender();
      schedMsg(res.message, 'ok');
    } else {
      schedMsg(res.message || '操作失败', 'err');
    }
  } catch (err) {
    schedMsg('请求失败：' + err.message, 'err');
  } finally {
    clearBtnBusy(btn);
  }
}

async function schedRefresh(btn) {
  if (btn) setBtnBusy(btn, '刷新中…');
  try {
    const res = await (await fetch(SCHED_LIST_ROUTE + TOKEN_QS, {cache: 'no-store'})).json();
    if (res.success) {
      schedData = res;
      schedRender();
    }
  } catch (err) {
    schedMsg('刷新失败：' + err.message, 'err');
  } finally {
    if (btn) clearBtnBusy(btn);
  }
}

/* 行里改了设置才能点保存 */
function schedDirty(row) {
  const save = row && row.querySelector('[data-act$="-save"]');
  if (save) save.disabled = false;
}

async function schedOnClick(ev) {
  const btn = ev.target.closest('[data-act]');
  if (!btn || btn.disabled) return;
  const row = btn.closest('.sched-row');
  const act = btn.dataset.act;
  if (act === 'refresh') {
    schedMsg('');
    await schedRefresh(btn);
  } else if (act === 'sys-enable') {
    row.querySelectorAll('[data-act="sys-enable"]').forEach(b => b.classList.toggle('active', b === btn));
    schedDirty(row);
  } else if (act === 'sys-save') {
    const days = row.querySelector('.sched-days');
    const body = {job: row.dataset.job, enabled: row.querySelector('[data-act="sys-enable"][data-on="1"]').classList.contains('active'),
                  time: row.querySelector('.sched-time').value};
    if (days) body.keep_days = Number(days.value);
    const checks = row.querySelectorAll('[data-cache]');
    if (checks.length) body.caches = [...checks].filter(c => c.checked).map(c => c.dataset.cache);
    await schedCall(btn, SCHED_SYSTEM_ROUTE, body);
  } else if (act === 'sys-run') {
    if (!await dashConfirm('立即执行「' + row.querySelector('.sched-name').textContent + '」？', {okText: '执行'})) return;
    await schedCall(btn, SCHED_RUN_ROUTE, {job: row.dataset.job});
    setTimeout(() => schedRefresh(), 3000);
  } else if (act === 'sub-save') {
    await schedCall(btn, SCHED_SUB_ROUTE, {gid: row.dataset.gid, time: row.querySelector('.sched-time').value});
  } else if (act === 'sub-cancel') {
    if (!await dashConfirm('取消该群的数据统计订阅？', {level: 'warn', okText: '取消订阅'})) return;
    await schedCall(btn, SCHED_SUB_ROUTE, {gid: row.dataset.gid, cancel: true});
  } else if (act === 'at-cancel') {
    if (!await dashConfirm('取消这条 @全体成员 预约？该群当天的次数随之释放。', {level: 'warn', okText: '取消预约'})) return;
    await schedCall(btn, SCHED_AT_ALL_ROUTE, {id: row.dataset.id});
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const box = document.querySelector('.schedule');
  if (!box) return;
  schedData = JSON.parse(document.getElementById('schedule-data').textContent);
  schedRender();
  box.addEventListener('click', schedOnClick);
  box.addEventListener('input', ev => schedDirty(ev.target.closest('.sched-row')));
});
