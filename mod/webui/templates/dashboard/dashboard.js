/* ──── Dashboard 标签 ────
 * 隐藏 action 端点 key 与 webui/main.py 的 _DASH_*_KEY 常量一一对应,更新类路由与 _DASH_*_ROUTE 一一对应。
 */

const DASH_KEYS = {
  clear_avatar:       '__lgtbot_dash_clear_avatar',
  clear_avatar_7d:    '__lgtbot_dash_clear_avatar_7d',
  clear_gen:          '__lgtbot_dash_clear_gen',
  clear_gen_7d:       '__lgtbot_dash_clear_gen_7d',
  clear_match_all:    '__lgtbot_dash_clear_match_all',
  clear_match_7d:     '__lgtbot_dash_clear_match_7d',
  matches:            '__lgtbot_dash_matches',
};

/* 检查 / 执行更新:服务端在工作线程里跑 git 和下载(不卡 bot 收发),走 register_route 真路由 */
const DASH_ROUTES = {
  check_update:       '/api/ext/lgtbot/update/check',
  do_update:          '/api/ext/lgtbot/update/pull',
  do_update_force:    '/api/ext/lgtbot/update/force',
  update_submodule:   '/api/ext/lgtbot/update/submodule',
  reset_submodule:    '/api/ext/lgtbot/update/submodule-reset',
  init_repo:          '/api/ext/lgtbot/update/init-repo',
  download_update:    '/api/ext/lgtbot/update/download',
};

/* 机器人绑定:换绑(?appid= 与 ?id_type=),以及各机器人的 ID 能对上多少名现有玩家 */
const BIND_BOT_ROUTE = '/api/ext/lgtbot/bind-bot';
const BIND_MATCH_ROUTE = '/api/ext/lgtbot/bind-bot/match';

/* 插件目录的 git 状态 ——
 *   'ok'     = .git 存在,「更新桥接层」按钮走 dashDoUpdate
 *   'no_git' = 市场下载场景,按钮文案切「初始化为 git 仓库」,走 dashInitRepo */
let dashRepoStatus = 'ok';

/* 缓存最近一次拿到的 submodule info —— 给子模块按钮的 confirm 弹窗拼文案与 git 命令 */
let dashLastSubmoduleInfo = {};

/* 子模块按钮当前的动作:init 初始化 / update 拉取 / reset 重置(红色) */
let dashSubmoduleAction = 'update';

function dashSetSubmoduleBtn(action) {
  dashSubmoduleAction = action;
  const btn = document.getElementById('dash-update-submodule');
  btn.classList.toggle('dash-btn-danger', action === 'reset');
  btn.classList.toggle('dash-btn-warn', action !== 'reset');
  setBtnIcon(btn, action === 'reset' ? '#i-rotate-ccw' : '#i-download',
             {init: '初始化子模块', update: '更新子模块', reset: '重置子模块'}[action]);
  btn.style.display = '';
}

/* 桥接层(本插件)自身仓库跳转链接信息 {repo_url, repo_owner, repo_name},首屏 get_data 与「检查更新」结果都会填。 */
let dashBridgeRepo = {};

/* 更新桥接层时填写的更新内容:默认值随 dashboard-data 下发,强制更新沿用同一次填写的内容 */
let dashReloadReasonDefault = '';
let dashUpdateReason = null;

function dashBridgeRepoLink() {
  const r = dashBridgeRepo || {};
  if (!r.repo_url || !r.repo_owner || !r.repo_name) return '';
  return ' · 仓库 <a href="' + escapeHtml(r.repo_url) +
         '" target="_blank" rel="noopener">' +
         escapeHtml(r.repo_owner + '/' + r.repo_name) + '</a>';
}

/* no_git(插件市场安装)时桥接层行的第二行提示 —— 版本检测走 GitHub API 不依赖本地 git,
   git 只影响「更新桥接层」那条路,有新版本时可用「下载更新」替代 */
function dashGitWarnHtml() {
  return '<br><span class="dash-msg-warn dash-bridge-gitwarn">' + statusIcon('warn') + '未检测到 .git/（可能从插件市场安装）：' +
         '可点「初始化为 git 仓库」启用 git 更新；或有新版本时直接「下载更新」覆盖更新。</span>';
}

/* 桥接层刚更新完,按钮从此固定为「刷新控制台」,点了整页重载。 */
let dashBridgeNeedsReload = false;

function dashMarkBridgeUpdated() {
  dashBridgeNeedsReload = true;
  const btn = document.getElementById('dash-do-update');
  if (!btn) return;
  btn.style.display = '';
  btn.disabled = false;
  btn.classList.remove('dash-btn-warn');
  btn.classList.add('dash-btn-primary');
  setBtnIcon(btn, '#i-refresh', '刷新控制台');
}

function dashFmtBytes(n) {
  if (n == null) return '—';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(2) + ' MB';
  return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

/* 版本号统一加 v 前缀(已带 v/V 则不重复加):__plugin_meta__ 的 version 不带 v,GitHub tag 带 v。 */
function dashFmtVersion(v) {
  if (!v) return '—';
  return /^v/i.test(v) ? v : 'v' + v;
}

/* ──── 进行中的对局 ──── */
/* 开局至今的时长文案(客户端按 since epoch 秒粗算)。 */
function dashFmtSince(ts) {
  if (!ts) return '';
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (secs < 60) return secs + ' 秒';
  if (secs < 3600) return Math.floor(secs / 60) + ' 分钟';
  if (secs < 86400) return Math.floor(secs / 3600) + ' 小时';
  return Math.floor(secs / 86400) + ' 天';
}

/* 等待中的房间默认不显示:需要时点标题栏右侧那个按钮展开。 */
let dashWaitingShown = false;
let dashLastRooms = {matches: [], waiting: []};

/* 已开局显示时钟 + 已进行时长,等待中显示沙漏 + 未开始。 */
function dashRoomRow(m, waiting) {
  const isUid = !!m.is_uid;
  const idText = escapeHtml(String(m.id || ''));
  /* 展示名三级降级:昵称(私信)/ 备注名 → 群名称 → openid(灰字 mono)。 */
  const loc = m.name
    ? (m.name_src === 'remark'
        ? '<b class="dash-match-remark">' + escapeHtml(m.name) + '</b>'
        : escapeHtml(m.name))
    : '<span class="dash-mono dash-match-id">' + idText + '</span>';
  const game = m.game ? escapeHtml(m.game) : '未知游戏';
  const since = dashFmtSince(m.since);
  const tail = waiting
    ? '<span class="dash-match-since" title="已建房，等待开局">' +
        '<svg class="ui-icon"><use href="#i-hourglass"/></svg>未开始</span>'
    : (since ? '<span class="dash-match-since" title="已进行时长">' +
                 '<svg class="ui-icon"><use href="#i-clock"/></svg>' + since + '</span>' : '');
  return '<div class="dash-match-row' + (waiting ? ' waiting' : '') + '">' +
    '<span class="chat-tag ' + (isUid ? 'dm' : 'grp') + '">' +
      (isUid ? '私信' : '群聊') + '</span>' +
    '<span class="dash-match-game" title="游戏">' + game + '</span>' +
    '<span class="dash-match-loc" title="' + (isUid ? '用户' : '群') + '">' + loc + '</span>' +
    tail +
    '</div>';
}

function dashRenderMatches(data) {
  const wrap = document.getElementById('dash-matches-list');
  const countEl = document.getElementById('dash-matches-count');
  if (!wrap) return;
  dashLastRooms = {matches: data.matches || [], waiting: data.waiting || []};
  const matches = dashLastRooms.matches;
  const waiting = dashLastRooms.waiting;
  if (countEl) countEl.textContent = matches.length;
  dashApplyWaitingToggle(waiting.length);

  const rows = matches.map(m => dashRoomRow(m, false));
  if (dashWaitingShown) rows.push(...waiting.map(m => dashRoomRow(m, true)));
  wrap.innerHTML = rows.length ? rows.join('')
    : '<div class="dash-matches-empty">' +
      (dashWaitingShown ? '当前没有进行中和等待中的房间' : '当前没有进行中的对局') + '</div>';
}

/* 按钮文案带上房间数 —— 没展开时这是唯一能看出「有没有人在等」的线索。 */
function dashApplyWaitingToggle(count) {
  const btn = document.getElementById('dash-waiting-toggle');
  if (!btn) return;
  const n = count ? ' (' + count + ')' : '';
  setBtnIcon(btn, '#i-hourglass',
             (dashWaitingShown ? '隐藏等待房间' : '显示等待房间') + n);
  btn.classList.toggle('active', dashWaitingShown);
}

/* 进行中对局实时刷新 —— 由 main.js 的 setInterval 每几秒调一次。 */
async function dashMatchesRefresh() {
  try {
    const data = await dashCallAction(DASH_KEYS.matches);
    dashRenderMatches(data);
  } catch (e) {
    /* 静默:偶发网络抖动不干扰,下个周期自愈 */
  }
}

/* ──── 机器人绑定 ──── */
function dashSetBotCollapsed(collapsed) {
  const body = document.getElementById('dash-bot-body');
  const caret = document.getElementById('dash-bot-caret');
  const section = document.getElementById('dash-bot-section');
  if (body) body.classList.toggle('collapsed', collapsed);
  if (caret) caret.textContent = collapsed ? '▸' : '▾';
  if (section) section.classList.toggle('is-collapsed', collapsed);
  if (!collapsed) dashLoadBotMatch();
}

/* 绑定状态只认 config.yaml 里存下的 bind_bot_appid(bind_configured):没存就是未绑定,哪怕只有一个 bot、
   运行时正暂用着它,也要点「绑定」写进配置。绑定的机器人正常加载 → 首屏折叠,绑定成功后再折叠一次;其他刷新不动折叠态。 */
let dashBotInited = false;
let dashBotData = null;
/* 各机器人的 ID 能对上多少名现有玩家(见 bind_match),展开时才读;没读到为 null */
let dashBotMatch = null;

const DASH_ID_LABEL = {openid: 'OpenID', union_openid: '统一 ID'};
/* 规模数字:键、图标、名字、说明;全量消息与主动推送是群主分别开通的两种权限,数量通常不等 */
const DASH_BOT_COUNTS = [
  ['users', 'i-user', '用户', '与机器人互动过的用户数'],
  ['groups', 'i-users', '群聊', '机器人所在的群数'],
  ['friends', 'i-heart', '好友', '添加过机器人好友的人数'],
  ['full', 'i-globe', '全量', '群主授权接收全部消息的群数'],
  ['push', 'i-megaphone', '主动', '群主授权发送主动消息的群数'],
];

function dashBotCountsHtml(bot) {
  return DASH_BOT_COUNTS.map(([key, icon, name, title]) =>
    '<span class="dash-bot-vol vol-' + key + '" title="' + title + '"><svg class="ui-icon"><use href="#' + icon + '"/></svg>' +
    name + ' ' + escapeHtml(String(bot[key] == null ? '—' : bot[key])) + '</span>').join('');
}

function dashBotNameHtml(bot) {
  return (bot.name ? '<b class="dash-bot-name">' + escapeHtml(bot.name) + '</b>' : '') +
    '<span class="dash-mono">' + escapeHtml(bot.appid) + '</span>' +
    '<span class="dash-bot-qq">' + escapeHtml(bot.qq ? 'QQ：' + bot.qq : 'QQ 未配置') + '</span>';
}

const DASH_BOT_DENIED = '该机器人未被允许触发本插件，请先在主框架「插件模块」里勾选它';

/* 卡片顶部:头像、昵称、appid 与 QQ,没被允许触发本插件的在右上角挂标签;头像加载不出来时露出底下的图标 */
function dashBotHeadHtml(bot) {
  return '<div class="dash-bot-head">' +
    '<span class="dash-bot-avatar"><svg class="ui-icon"><use href="#i-bot"/></svg>' +
      (bot.avatar ? '<img src="' + escapeHtml(bot.avatar) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '') + '</span>' +
    '<div class="dash-bot-who"><b class="dash-bot-name">' + escapeHtml(bot.name || bot.appid) + '</b>' +
      '<span class="dash-bot-sub">' + (bot.name ? '<span class="dash-mono">' + escapeHtml(bot.appid) + '</span>' : '') +
      '<span>' + escapeHtml(bot.qq ? 'QQ：' + bot.qq : 'QQ 未配置') + '</span></span></div>' +
    (bot.allowed ? '' : '<span class="dash-badge" title="' + DASH_BOT_DENIED + '">未允许触发</span>') + '</div>';
}

/* 曾经关联过、现在消息里不再带有效的统一 ID */
function dashBotUnionLost(bot) {
  return bot.id_state === 'none' && bot.known_users > 0;
}

/* 折叠时紧跟标题的绑定摘要;bot 为空 = 未绑定,不渲染。 */
function dashRenderBotSummary(bot, idType) {
  const el = document.getElementById('dash-bot-summary');
  if (!el) return;
  if (!bot) { el.innerHTML = ''; return; }
  const lost = idType === 'union_openid' && dashBotUnionLost(bot);
  el.innerHTML =
    '<span class="dash-badge dash-badge-ok">已绑定 ' + DASH_ID_LABEL[idType] + '</span>' +
    (lost ? '<span class="dash-badge dash-badge-err">关联已失效</span>' : '') +
    '<span class="dash-bot-idline">' + dashBotNameHtml(bot) + '</span>' +
    '<span class="dash-bot-permline">' + dashBotCountsHtml(bot) + '</span>';
}

/* 某个机器人的某种 ID 能对上的现有玩家数;还没读到、或没有现有玩家时返回 null */
function dashBotMatched(bot, idType) {
  const m = dashBotMatch && dashBotMatch.players ? dashBotMatch.bots[bot.appid] : null;
  return m ? m[idType === 'openid' ? 'openid' : 'union'] : null;
}

/* 一种 ID 一行:说明、匹配数、绑定按钮。why 非空时按钮不可用,原因写在按钮的提示里 */
function dashBotIdRow(bot, idType, bound) {
  let text = '', why = '';
  if (idType === 'union_openid' && bot.id_state !== 'linked') {
    const lost = dashBotUnionLost(bot);
    text = lost ? '关联已失效' : ({same: '与 OpenID 相同', none: '未关联主机器人'}[bot.id_state] || '尚未收到消息');
    why = lost ? '消息里不再带有效的统一 ID，请检查 QQ 管理端的关联设置'
      : ({same: '统一 ID 与 OpenID 相同，按 OpenID 绑定即可', none: '消息里没有统一 ID，请先在 QQ 管理端关联主机器人'}[bot.id_state] ||
         '还没有收到过该机器人的消息，无法确认是否已关联主机器人');
    text = '<span' + (lost ? ' class="dash-msg-err"' : '') + ' title="' + why + '">' + text + '</span>';
  } else {
    if (idType === 'union_openid') text = '<span title="已记录统一 ID 的玩家数与群数">已记录 ' + escapeHtml(String(bot.known_users)) + ' 人 ' + escapeHtml(String(bot.known_groups)) + ' 群</span>';
    else if (!bot.loaded) text = '<span class="dash-msg-warn">机器人未加载</span>';
    const n = dashBotMatched(bot, idType);
    if (n != null) {
      text += '<span class="' + (n ? 'dash-msg-ok' : 'dash-msg-warn') + '" title="现有 ' + escapeHtml(String(dashBotMatch.players)) + ' 名玩家里能对上的人数">匹配 ' + escapeHtml(String(n)) + ' 人</span>';
    }
  }
  if (!bot.allowed) why = DASH_BOT_DENIED;
  return '<div class="dash-bot-idrow">' +
    '<span class="dash-bot-idname">' + DASH_ID_LABEL[idType] + '</span>' +
    '<span class="dash-bot-idtext">' + text + '</span>' +
    (bound ? '<span class="dash-badge dash-badge-ok">当前绑定</span>'
      : '<button class="dash-btn dash-btn-small" data-bind-appid="' + escapeHtml(bot.appid) + '" data-id-type="' + idType + '"' +
        (why ? ' disabled title="' + why + '"' : '') + '>绑定</button>') +
    '</div>';
}

function dashRenderBots(data) {
  const wrap = document.getElementById('dash-bot-list');
  if (!wrap) return;
  dashBotData = data;
  const bots = data.bots || [];
  const configured = data.bind_configured || '';
  const idType = data.bind_id_type || 'openid';
  const bound = configured ? (bots.find(b => b.appid === configured) || {appid: configured}) : null;
  dashRenderBotSummary(bound, idType);
  /* 标题旁的提示,折叠与展开都显示 */
  const hint = document.getElementById('dash-bot-hint');
  if (hint) {
    const why = !bound ? '未绑定机器人' : !bound.loaded ? '绑定的机器人未加载，暂不响应消息' : bound.allowed ? '' : '绑定的机器人未被允许触发本插件，暂不响应消息';
    hint.style.display = why ? '' : 'none';
    hint.className = 'dash-badge ' + (bound ? 'dash-badge-err' : 'dash-badge-warn');
    hint.textContent = why;
  }
  if (!dashBotInited) {
    dashBotInited = true;
    dashSetBotCollapsed(!!(bound && bound.loaded && bound.allowed));
  }
  if (!bots.length) {
    wrap.innerHTML = '<span class="dash-msg-warn">未在主框架配置中发现任何机器人</span>';
    return;
  }
  wrap.innerHTML = bots.map(b => {
    const isBound = b.appid === configured;
    return '<div class="dash-bot-row' + (isBound ? ' bound' : '') + '">' +
      dashBotHeadHtml(b) +
      '<div class="dash-bot-line">' + dashBotCountsHtml(b) + '</div>' +
      '<div class="dash-bot-ids">' + ['openid', 'union_openid'].map(t => dashBotIdRow(b, t, isBound && t === idType)).join('') + '</div>' +
      '</div>';
  }).join('');
  wrap.querySelectorAll('.dash-bot-avatar img').forEach(img => img.addEventListener('error', () => img.remove()));
  wrap.querySelectorAll('[data-bind-appid]').forEach(btn => {
    btn.addEventListener('click', () => dashBindBot(btn.dataset.bindAppid, btn.dataset.idType));
  });
}

async function dashLoadBotMatch() {
  try {
    const r = await fetch(BIND_MATCH_ROUTE + TOKEN_QS, { cache: 'no-store' });
    const data = await r.json();
    if (!data.success) return;
    dashBotMatch = data;
    if (!dashBotData) return;
    /* 读取时会从消息日志补录统一 ID,状态与人数以这次的为准 */
    (dashBotData.bots || []).forEach(b => {
      const m = data.bots[b.appid];
      if (m) Object.assign(b, {id_state: m.id_state, known_users: m.known_users, known_groups: m.known_groups});
    });
    dashRenderBots(dashBotData);
  } catch (e) {
    /* 读不到就不显示匹配数,不影响绑定 */
  }
}

/* 弹窗里的机器人:昵称（appid） */
function dashBotLabel(appid) {
  const bot = ((dashBotData && dashBotData.bots) || []).find(b => b.appid === appid);
  return bot && bot.name ? bot.name + '（' + appid + '）' : appid;
}

async function dashBindBot(appid, idType) {
  const n = dashBotMatched({appid}, idType);
  const lines = ['确认按' + (idType === 'openid' ? ' OpenID ' : '统一 ID ') + '绑定机器人 ' + dashBotLabel(appid) + '？', '',
                 '绑定后仅处理该 bot 的消息，其他 bot 的事件将被静默忽略。'];
  if (n) lines.push('现有 ' + dashBotMatch.players + ' 名玩家中已能对上 ' + n + ' 名，原有数据可继续使用。');
  if (n === 0) lines.push('现有 ' + dashBotMatch.players + ' 名玩家全部对不上：原有战绩、头衔、胜点将无法使用，新数据会另外记录！');
  if (!await dashConfirm(lines.join('\n'), {level: n === 0 ? 'danger' : 'warn'})) return;
  /* 换到另一个机器人时再确认一次;同一个机器人只换 ID,没有谁停止服务 */
  const current = dashBotData && dashBotData.bind_current;
  if (current && current !== appid && !await dashConfirm(
    '再次确认：原机器人将停止服务，完全迁移至新机器人。\n\n' +
    '原机器人：' + dashBotLabel(current) + '\n新机器人：' + dashBotLabel(appid) + '\n\n' +
    '原机器人收到的消息不再处理，之后的回复、推送与通知全部由新机器人发送。',
    {level: 'danger', okText: '换绑'})) return;
  const show = (text, kind) => {
    const el = document.getElementById('dash-bot-msg');
    if (!el) return;
    el.innerHTML = statusHtml(text, kind);
    el.className = 'dash-bot-msg dash-msg-' + kind;
  };
  try {
    const url = BIND_BOT_ROUTE + TOKEN_QS + (TOKEN_QS ? '&' : '?') +
                'appid=' + encodeURIComponent(appid) + '&id_type=' + idType;
    const r = await fetch(url, { cache: 'no-store' });
    const data = await r.json();
    show(data.message || '', data.success ? (data.warning ? 'caution' : 'ok') : 'err');
    if (data.success) {
      if (!data.warning) dashSetBotCollapsed(true);
      dashRefreshAll();
    }
  } catch (e) {
    show('请求失败：' + e.message, 'err');
  }
}

/* ──── 新版本徽章(启动自检 / 手动检查共用) ──── */
function dashRenderUpdateHint(hint) {
  const el = document.getElementById('dash-update-hint');
  if (!el) return;
  if (hint && hint.has_update) {
    el.innerHTML = statusHtml('有新版本', 'new');
    el.style.display = '';
  } else {
    el.style.display = 'none';
  }
}

/* ──── 极简 markdown 渲染(Release 正文用) ────
   支持:标题 #~####(降级渲染)、**加粗**、`行内代码`、``` 代码块、
   [文字](http 链接)、- / * 无序列表、--- 分隔线;其余按行输出。
   先 escapeHtml 再做替换,正文里的任何 HTML 都不会被执行。 */
function dashMdToHtml(md) {
  const lines = escapeHtml(md || '').split(/\r?\n/);
  const out = [];
  let inCode = false, inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (const raw of lines) {
    if (/^\s*```/.test(raw)) {
      closeList();
      out.push(inCode ? '</code></pre>' : '<pre><code>');
      inCode = !inCode;
      continue;
    }
    if (inCode) { out.push(raw + '\n'); continue; }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(raw)) { closeList(); out.push('<hr>'); continue; }
    const line = raw
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
               '<a href="$2" target="_blank" rel="noopener">$1</a>');
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      closeList();
      const lv = Math.min(h[1].length + 1, 6);
      out.push('<h' + lv + '>' + h[2] + '</h' + lv + '>');
      continue;
    }
    const li = line.match(/^\s*[-*+]\s+(.*)$/);
    if (li) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push('<li>' + li[1] + '</li>');
      continue;
    }
    closeList();
    if (line.trim() === '') continue;
    out.push('<div>' + line + '</div>');
  }
  if (inCode) out.push('</code></pre>');
  closeList();
  return out.join('');
}

/* ──── Release 折叠卡(检查更新后出现,默认折叠) ────
 * data.release = {releases: [...]}:后端已筛成「比本地新的全部版本」(新→旧);
 * 已是最新时退化为只含最新一个。跨多个版本升级会渲染多张卡片,各自独立展开。 */
function dashReleaseCard(r, latestLabel) {
  const dateStr = r.published_at ? r.published_at.slice(0, 10) : '';
  const title = (r.name || r.tag_name || '') + (dateStr ? '（' + dateStr + '）' : '');
  const link = r.html_url
    ? '<a class="dash-release-link" href="' + escapeHtml(r.html_url) +
      '" target="_blank" rel="noopener">↗ 在 GitHub 查看</a>'
    : '';
  /* 单个时带「最新 Release：」前缀;多个时每卡按版本自述 */
  const prefix = latestLabel ? '最新 Release：' : '';
  return '<details class="dash-release">' +
      '<summary><svg class="ui-icon"><use href="#i-file-text"/></svg>' +
        prefix + escapeHtml(title) + '</summary>' +
      '<div class="dash-release-body">' + dashMdToHtml(r.body || '（无正文）') + link + '</div>' +
    '</details>';
}

function dashRenderRelease(rel) {
  const box = document.getElementById('dash-release-notes');
  if (!box) return;
  const list = (rel && Array.isArray(rel.releases)) ? rel.releases : [];
  if (!list.length) { box.innerHTML = ''; return; }
  const single = list.length === 1;
  box.innerHTML = list.map(r => dashReleaseCard(r, single)).join('');
}

/* ──── 运行环境自检(数据来自 prebuilt.self_check,随 dashboard-data 下发) ──── */
function dashRenderCheckItems(id, items, isCompile) {
  const box = document.getElementById(id);
  if (!box) return;
  if (!items || !items.length) { box.innerHTML = '<div class="dash-check-empty">无</div>'; return; }
  box.innerHTML = items.map(it => {
    /* 编译依赖缺失但可用预编译规避 → 灰点 +「预编译无需」标,不算错误(红); 运行时 warn 项缺失 → 橙点,计警告不计严重异常 */
    let dotCls, skipTag = '';
    if (it.ok) dotCls = 'dot-ok';
    else if (isCompile) { dotCls = 'dot-skip'; skipTag = '<span class="dash-check-skip">预编译无需</span>'; }
    else if (it.warn) dotCls = 'dot-warn';
    else dotCls = 'dot-bad';
    return '<div class="dash-check-item"><span class="dash-check-dot ' + dotCls + '"></span>' +
      '<span class="dash-check-name">' + escapeHtml(it.name || '') + '</span>' + skipTag +
      '<span class="dash-check-detail">' + escapeHtml(it.detail || '') + '</span></div>';
  }).join('');
}
function dashSetSelfcheckCollapsed(collapsed) {
  const body = document.getElementById('dash-selfcheck-body');
  const caret = document.getElementById('dash-selfcheck-caret');
  const section = document.getElementById('dash-selfcheck-section');
  if (body) body.classList.toggle('collapsed', collapsed);
  if (caret) caret.textContent = collapsed ? '▸' : '▾';
  if (section) section.classList.toggle('is-collapsed', collapsed);
}

/* 折叠态只在首屏自动决定一次(全绿才折叠);之后任何刷新只更新检查项与红橙计数,
   不改变折叠态 —— 此后折叠与否只由用户点标题控制。 */
let dashSelfcheckInited = false;

function dashRenderSelfCheck(sc) {
  if (!sc) return;
  dashRenderCheckItems('dash-runtime-list', sc.runtime, false);
  dashRenderCheckItems('dash-compile-list', sc.compile, true);
  /* 严重异常 = 运行时硬依赖缺失;warn 项缺失只计警告;编译依赖缺失两者都不计 */
  const critical = (sc.runtime || []).filter(it => !it.ok && !it.warn).length;
  const warns    = (sc.runtime || []).filter(it => !it.ok && it.warn).length;
  const badge = document.getElementById('dash-selfcheck-badge');
  const warnBadge = document.getElementById('dash-selfcheck-badge-warn');
  if (badge) {
    if (critical > 0) {
      badge.innerHTML = statusHtml(critical + ' 项异常', 'err');
      badge.className = 'dash-selfcheck-badge bad';
    } else if (warns > 0) {
      badge.textContent = '';                          // 有警告 → 不显示「环境正常」
      badge.className = 'dash-selfcheck-badge';
    } else {
      badge.innerHTML = statusHtml('环境正常', 'ok');
      badge.className = 'dash-selfcheck-badge ok';
    }
  }
  if (warnBadge) warnBadge.innerHTML = warns > 0 ? statusHtml(warns + ' 项警告', 'warn') : '';
  if (!dashSelfcheckInited) {
    dashSetSelfcheckCollapsed(critical === 0 && warns === 0);
    dashSelfcheckInited = true;
  }
}

function dashApplyData(data) {
  dashRenderMatches(data);

  dashRenderSelfCheck(data.self_check);

  dashRenderBots(data);

  /* 启动自检的新版本 */
  dashRenderUpdateHint(data.update_hint || null);
  dashReloadReasonDefault = data.reload_reason || '';

  /* 版本号 + 引擎状态 */
  document.getElementById('dash-current-version').textContent = data.version || '—';
  const statusEl = document.getElementById('dash-engine-status');
  if (data.engine_running) {
    statusEl.textContent = '运行中';
    statusEl.className = 'dash-badge dash-badge-ok';
  } else {
    statusEl.textContent = '引擎未运行';
    statusEl.className = 'dash-badge dash-badge-err';
  }
  /* 引擎未运行 → 亮出「预编译部署」跳转按钮(免编译快速部署引导) */
  const jumpBtn = document.getElementById('dash-prebuilt-jump');
  if (jumpBtn) jumpBtn.style.display = data.engine_running ? 'none' : '';

  /* 子模块初始状态(get_data 只填本地 commit,远端留给检查更新按钮)*/
  if (data.submodule) {
    dashRepoStatus = data.submodule.repo_status || 'ok';
    dashRenderSubmoduleStatus(data.submodule);
  }
  /* 桥接层仓库链接(首屏 / 刷新都渲染,同子模块的本地态渲染)*/
  if (data.bridge) dashBridgeRepo = data.bridge;
  const bDetail = document.getElementById('dash-bridge-detail');
  const bBtn = document.getElementById('dash-do-update');
  if (dashRepoStatus === 'no_git') {
    /* no_git:右侧按钮切「初始化」;「下载更新」等检查出新版本后由 dashRenderBridgeStatus 显示 */
    bDetail.innerHTML = '点击「检查更新」查看版本' + dashBridgeRepoLink() + dashGitWarnHtml();
    setBtnIcon(bBtn, '#i-inbox', '初始化为 git 仓库');
    bBtn.style.display = '';
  } else {
    /* 检查更新后由 dashRenderBridgeStatus 覆盖成版本对比 */
    bDetail.innerHTML = '点击「检查更新」查看版本' + dashBridgeRepoLink();
  }

  /* 缓存尺寸 */
  const cache = data.cache || {};
  let cacheTotal = 0;
  ['avatar', 'gen', 'match'].forEach(k => {
    const c = cache[k] || {};
    cacheTotal += c.bytes || 0;
    document.getElementById('dash-cache-' + k + '-size').textContent = dashFmtBytes(c.bytes || 0);
    const countEl = document.getElementById('dash-cache-' + k + '-count');
    countEl.textContent = c.exists ? '(' + (c.count || 0) + ' 文件)' : '(目录不存在)';
  });
  /* 三类图片缓存合计超阈值 → 本标签亮「清理」 */
  setTabCleanBadge('dash-clean-badge', cacheTotal);
}

function dashLoadInline() {
  try {
    const data = JSON.parse(document.getElementById('dashboard-data').textContent);
    dashApplyData(data);
  } catch (e) {
    console.warn('[dashboard] load failed:', e);
  }
}

/* 整页刷新 → 抠出新的 dashboard-data JSON,只刷新本标签的状态(用户的标签切换 / 编辑器脏标记都不会被破坏)。
 * ``quiet=true``(默认)吞掉异常只打 console —— 程序化调用方都是「顺带刷新」,
 * 不该因刷新失败覆盖掉自己的成功提示;按钮调用传 false 以便给出失败反馈。 */
async function dashRefreshAll(quiet = true) {
  try {
    const r = await fetch(apiUrl(PAGE_KEY), { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const text = await r.text();
    const m = text.match(/<script id="dashboard-data"[^>]*>([\s\S]*?)<\/script>/);
    if (!m) throw new Error('响应不含 dashboard-data');
    dashApplyData(JSON.parse(m[1]));
  } catch (e) {
    console.warn('[dashboard] refresh failed:', e);
    if (!quiet) throw e;
  }
}

/* 调隐藏 action 端点 / 更新类路由,从 <pre id="result"> 抠出 JSON */
async function dashCallAction(key) {
  return dashFetchFragment(apiUrl(key));
}

/* reason 不为 null 时带上 ?reason=(更新桥接层的三条路由) */
async function dashCallRoute(route, reason) {
  const qs = reason == null ? '' : (TOKEN_QS ? '&' : '?') + 'reason=' + encodeURIComponent(reason);
  return dashFetchFragment(route + TOKEN_QS + qs);
}

async function dashFetchFragment(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  const text = await r.text();
  const doc = new DOMParser().parseFromString(text, 'text/html');
  const el = doc.getElementById('result');
  if (!el) throw new Error('响应不含 #result');
  return JSON.parse(el.textContent);
}

/* ──── 检查更新 —— 同时拉桥接层 tags 和子模块上游 commit ──── */
async function dashCheckUpdate() {
  const btn = document.getElementById('dash-check-update');
  const resEl = document.getElementById('dash-update-result');
  btn.disabled = true;
  setBtnIcon(btn, '#i-hourglass', '检查中……');
  resEl.innerHTML = '';
  /* 隐藏所有更新按钮,等结果回来再按需重显(「刷新控制台」除外) */
  if (!dashBridgeNeedsReload) {
    document.getElementById('dash-do-update').style.display = 'none';
  }
  /* 子模块按钮在 missing / empty 时首屏就已显示「初始化子模块」;这里也先隐藏,由 dashRenderSubmoduleStatus 按新结果重新决定 */
  document.getElementById('dash-update-submodule').style.display = 'none';
  try {
    const data = await dashCallRoute(DASH_ROUTES.check_update);
    // 检查更新结果里也带 repo_status (submodule info 自带);同步给桥接层渲染
    if (data.submodule) {
      dashRepoStatus = data.submodule.repo_status || 'ok';
    }
    dashRenderBridgeStatus(data.bridge || {});
    dashRenderSubmoduleStatus(data.submodule || {});
    dashRenderRelease(data.release || null);
    const b = data.bridge || {};
    dashRenderUpdateHint({
      has_update: !!(b.success && b.has_update),
      remote_version: b.remote_version || '',
    });
  } catch (e) {
    resEl.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + escapeHtml(e.message) + '</span>';
  } finally {
    btn.disabled = false;
    setBtnIcon(btn, '#i-search', '检查更新');
  }
}

/* ──── 桥接层(本插件)的检测结果渲染 ──── */
function dashRenderBridgeStatus(bridge) {
  const detail = document.getElementById('dash-bridge-detail');
  const btn = document.getElementById('dash-do-update');
  const dlBtn = document.getElementById('dash-do-download');

  /* 检查更新结果里带仓库链接字段,存起来供本行各分支拼接(同 get_data) */
  if (bridge && (bridge.repo_url || bridge.repo_owner)) dashBridgeRepo = bridge;
  const repoLink = dashBridgeRepoLink();

  /* no_git(插件市场安装):版本检测走 GitHub API;右侧按钮保持「初始化」,有新版本再追加「下载更新」 */
  const noGit = dashRepoStatus === 'no_git';
  const gitWarn = noGit ? dashGitWarnHtml() : '';
  if (dlBtn) dlBtn.style.display = 'none';
  /* 更新完成后按钮已固定成「刷新控制台」:版本行照常刷新,但它的显隐与文案一概不再由这里决定。 */
  const showBtn = (show) => {
    if (!dashBridgeNeedsReload) btn.style.display = show ? '' : 'none';
  };
  if (!dashBridgeNeedsReload) {
    setBtnIcon(btn, noGit ? '#i-inbox' : '#i-download',
               noGit ? '初始化为 git 仓库' : '更新桥接层');
  }

  if (!bridge || !bridge.success) {
    detail.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') +
      escapeHtml(bridge && bridge.error ? bridge.error : '检查失败') + '</span>' + repoLink + gitWarn;
    showBtn(noGit);                            // no_git 时保留初始化按钮
    return;
  }
  const local = dashFmtVersion(bridge.local_version);
  const remote = dashFmtVersion(bridge.remote_version);
  if (bridge.has_update) {
    detail.innerHTML = '<span class="dash-msg-warn">' + statusIcon('new') + '本地 <b>' +
      escapeHtml(local) + '</b> → 远端 <b>' + escapeHtml(remote) + '</b></span>' + repoLink + gitWarn;
    /* 有更新:git 仓库走「更新桥接层」;no_git 走「下载更新」(初始化按钮并存) */
    showBtn(true);
    if (noGit && dlBtn) dlBtn.style.display = '';
  } else {
    detail.innerHTML = '<span class="dash-msg-ok">' + statusIcon('ok') + '已是最新版本 (' + escapeHtml(remote) + ')</span>' + repoLink + gitWarn;
    showBtn(noGit);                            // 最新:无下载按钮;no_git 仍可初始化
  }
}

/* ──── 子模块的检测结果渲染 ────
 * 同时把 sub 缓存到 dashLastSubmoduleInfo 给 confirm 弹窗用。
 */
function dashRenderSubmoduleStatus(sub) {
  dashLastSubmoduleInfo = sub || {};
  const detail = document.getElementById('dash-submodule-detail');
  const btn = document.getElementById('dash-update-submodule');
  const pathEl = document.getElementById('dash-submodule-path');
  if (sub.path) pathEl.textContent = sub.path;

  /* 未初始化 */
  if (sub.status === 'missing' || sub.status === 'empty') {
    let link = '';
    if (sub.upstream_url) {
      link = ' · 上游 <a href="' + escapeHtml(sub.upstream_url) +
             '" target="_blank" rel="noopener">' +
             escapeHtml((sub.upstream_owner || '') + '/' + (sub.upstream_repo || '')) +
             '</a>';
    }
    /* 用预编译包时子模块压根不参与构建 —— 这不是故障 */
    if (sub.prebuilt) {
      detail.innerHTML = '<span class="dash-msg-ok">' + statusIcon('ok') + '已使用预编译部署，无需初始化子模块</span>' + link;
      btn.style.display = 'none';
      return;
    }
    const reason = sub.status === 'missing' ? '文件夹不存在' : '文件夹为空或缺少 .git';
    detail.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + '子模块未初始化 (' + reason + ')</span>' + link;
    dashSetSubmoduleBtn('init');
    return;
  }

  /* status=ok */
  const local = sub.local_commit || '—';
  const upstreamLink = sub.upstream_url
    ? ' · 上游 <a href="' + escapeHtml(sub.upstream_url) +
      '" target="_blank" rel="noopener">' +
      escapeHtml((sub.upstream_owner || '') + '/' + (sub.upstream_repo || '')) +
      '</a>'
    : '';

  /* 远端没查(初始页 get_data 不查) */
  if (!sub.remote_commit && !sub.error) {
    detail.innerHTML = '本地 <b class="dash-mono">' + escapeHtml(local) +
      '</b> · 点击「检查更新」查看远端' + upstreamLink;
    btn.style.display = 'none';
    return;
  }

  /* 远端查询失败 */
  if (sub.error) {
    detail.innerHTML = '本地 <b class="dash-mono">' + escapeHtml(local) +
      '</b> · <span class="dash-msg-err">' + statusIcon('err') + '远端查询失败：' +
      escapeHtml(sub.error) + '</span>' + upstreamLink;
    btn.style.display = 'none';
    return;
  }

  /* 远端查询成功:对比 */
  const remote = sub.remote_commit || '—';
  if (sub.has_update) {
    /* 分叉时没法直接拉取,按钮换成红色的「重置子模块」 */
    const diverged = sub.relation === 'diverged';
    detail.innerHTML = '<span class="dash-msg-warn">' + statusIcon(diverged ? 'warn' : 'new') + '本地 <b class="dash-mono">' +
      escapeHtml(local) + '</b> → 远端 <b class="dash-mono">' +
      escapeHtml(remote) + '</b>' + (diverged ? '，提交已分叉，无法直接拉取' : '') + '</span>' + upstreamLink;
    dashSetSubmoduleBtn(diverged ? 'reset' : 'update');
  } else if (sub.relation === 'ahead') {
    detail.innerHTML = '<span class="dash-msg-ok">' + statusIcon('ok') + '本地 ' + escapeHtml(local) +
      ' 已包含远端 ' + escapeHtml(remote) + '，无需更新</span>' + upstreamLink;
    btn.style.display = 'none';
  } else {
    detail.innerHTML = '<span class="dash-msg-ok">' + statusIcon('ok') + '已是最新 (本地 ' +
      escapeHtml(local) + ' = 远端 ' + escapeHtml(remote) + ')</span>' + upstreamLink;
    btn.style.display = 'none';
  }
}

/* 后端逐步执行的 git 命令:(命令, 返回码, stdout, stderr) 列表 */
function dashStagesHtml(stages) {
  if (!Array.isArray(stages) || !stages.length) return '';
  return '<ul class="dash-pluginconf-changes">' + stages.map(([label, rc, stdout, stderr]) => {
    const out = [stdout, stderr].filter(Boolean).join('\n');
    return '<li><code class="dash-mono">' + escapeHtml(label || '') + '</code> (rc=' + escapeHtml(String(rc)) + ')' +
      (out ? '<pre class="dash-pre">' + escapeHtml(out) + '</pre>' : '') + '</li>';
  }).join('') + '</ul>';
}

/* ──── 更新桥接层(git pull --ff-only origin main) ──── */
async function dashDoUpdate() {
  const cmd = 'git pull --ff-only origin main';
  const input = await dashPrompt(
    '确认更新桥接层？\n\n将在插件目录下执行命令：\n  ' + cmd +
    '\n\n更新后可能需要重启 LGTBot 或重启主进程才能加载新版本。\n\n' +
    '更新内容（热重载重启引擎时随重启提示发送）：',
    {defaultValue: dashReloadReasonDefault, level: 'warn'}
  );
  if (input === null) return;
  dashUpdateReason = input.trim();
  const btn = document.getElementById('dash-do-update');
  const resEl = document.getElementById('dash-update-result');
  btn.disabled = true;
  setBtnIcon(btn, '#i-hourglass', '更新中……');
  try {
    const data = await dashCallRoute(DASH_ROUTES.do_update, dashUpdateReason);
    let html = '<div class="dash-msg-info">执行命令：<code class="dash-mono">' +
               escapeHtml(cmd) + '</code></div>';
    if (data.success) {
      html += '<div class="dash-msg-ok">' + statusIcon('ok') + escapeHtml(data.message) + '</div>';
    } else {
      html += '<div class="dash-msg-err">' + statusIcon('err') + escapeHtml(data.message || '更新失败') + '</div>';
    }
    if (data.success) dashMarkBridgeUpdated();
    if (data.stdout) html += '<pre class="dash-pre">stdout:\n' + escapeHtml(data.stdout) + '</pre>';
    if (data.stderr) html += '<pre class="dash-pre">stderr:\n' + escapeHtml(data.stderr) + '</pre>';
    /* 失败时附加「强制更新」按钮 —— 工作区脏 / 本地与远端分叉无法 ff 时的兜底 */
    if (!data.success) {
      html += '<div class="dash-update-force-row" style="margin-top:10px">' +
              '<button id="dash-do-update-force" class="dash-btn dash-btn-warn">' +
              '<svg class="ui-icon btn-icon"><use href="#i-crash"/></svg>' +
              '<span class="btn-label">强制更新 (丢弃本地修改)</span>' +
              '</button>' +
              '<span class="dash-msg-warn" style="margin-left:8px;font-size:12px">' +
              '会执行 git reset --hard origin/main，本地未提交的代码改动将丢失' +
              '</span></div>';
    }
    resEl.innerHTML = html;
    /* 强制更新按钮每次失败都会重新注入,只能渲染后现绑事件 */
    const forceBtn = document.getElementById('dash-do-update-force');
    if (forceBtn) forceBtn.addEventListener('click', dashDoUpdateForce);
  } catch (e) {
    resEl.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + escapeHtml(e.message) + '</span>';
  } finally {
    if (!dashBridgeNeedsReload) {
      btn.disabled = false;
      setBtnIcon(btn, '#i-download', '更新桥接层');
    }
  }
}

/* ──── 强制更新桥接层(丢弃本地修改) ────
 * 普通 git pull 失败的兜底,会覆盖已 tracked 的文件;data/、build/、lgtbot/ 因 .gitignore 排除不受影响。
 * 双 confirm,避免误触丢失代码改动。 */
async function dashDoUpdateForce() {
  const cmd = 'git fetch origin && git reset --hard origin/main';
  const ok1 = await dashConfirm(
    '⚠️ 确认强制更新桥接层？\n\n将执行：\n  ' + cmd +
    '\n\n会**丢弃所有未提交的本地修改** (已 tracked 文件)。\n' +
    'data/、build/、lgtbot/ 等运行时目录因被 .gitignore 排除不受影响。',
    {level: 'warn'}
  );
  if (!ok1) return;
  const ok2 = await dashConfirm(
    '再次确认：已 tracked 文件的本地改动将永久丢失，无法恢复。\n\n' +
    '若不确定，请先手动 git stash 备份你的改动后再执行。',
    {level: 'danger'}
  );
  if (!ok2) return;

  const forceBtn = document.getElementById('dash-do-update-force');
  const resEl = document.getElementById('dash-update-result');
  if (forceBtn) {
    forceBtn.disabled = true;
    setBtnIcon(forceBtn, '#i-hourglass', '强制更新中……');
  }
  try {
    const data = await dashCallRoute(DASH_ROUTES.do_update_force, dashUpdateReason);
    let html = '<div class="dash-msg-info">执行命令：<code class="dash-mono">' +
               escapeHtml(cmd) + '</code></div>';
    if (data.success) {
      html += '<div class="dash-msg-ok">' + statusIcon('ok') + escapeHtml(data.message) + '</div>';
    } else {
      html += '<div class="dash-msg-err">' + statusIcon('err') + escapeHtml(data.message || '强制更新失败') + '</div>';
    }
    html += dashStagesHtml(data.stages);
    resEl.innerHTML = html;
    if (data.success) dashMarkBridgeUpdated();
  } catch (e) {
    resEl.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + escapeHtml(e.message) + '</span>';
  } finally {
    if (forceBtn) {
      forceBtn.disabled = false;
      setBtnIcon(forceBtn, '#i-crash', '强制更新 (丢弃本地修改)');
    }
  }
}

/* ──── 把插件目录初始化为 git 仓库(市场用户专用) ──── */
async function dashInitRepo() {
  const ok = await dashConfirm(
    '把当前插件目录初始化为 git 仓库?\n\n' +
    '将在插件目录下依次执行:\n' +
    '  · git init -b main\n' +
    '  · git remote add origin <插件 GitHub URL>\n' +
    '  · git fetch origin --tags --depth 50\n' +
    '  · git reset --mixed v<当前版本> (失败则 fallback origin/main)\n\n' +
    '只动 index，不动工作区文件 —— data/、build/、lgtbot/ 全部保留。\n\n' +
    '需要本机已安装 git 客户端。',
    {level: 'danger'}
  );
  if (!ok) return;
  const btn = document.getElementById('dash-do-update');
  const resEl = document.getElementById('dash-update-result');
  btn.disabled = true;
  setBtnIcon(btn, '#i-hourglass', '初始化中……');
  resEl.innerHTML = '';
  try {
    const data = await dashCallRoute(DASH_ROUTES.init_repo);
    const parts = [];
    if (data.success) {
      parts.push('<div class="dash-msg-ok">' + statusIcon('ok') + escapeHtml(data.message) + '</div>');
      if (data.fallback_to_main) {
        parts.push('<div class="dash-msg-caution">' + statusIcon('caution') + '当前版本 tag 在远端不存在，' +
                   '已 fallback 到 origin/main</div>');
      }
    } else {
      parts.push('<div class="dash-msg-err">' + statusIcon('err') +
                 escapeHtml(data.message || '初始化失败') + '</div>');
      /* 本机没有 git 环境 → 引导走免 git 路径,不让用户卡死在装 git 上 */
      if (data.git_missing) {
        parts.push('<div class="dash-msg-warn">' + statusIcon('tip') + '没有 git 也可更新：' +
                   '点「检查更新」，有新版本时会出现「下载更新」按钮，' +
                   '可直接下载覆盖更新；或从插件市场重新安装最新版。</div>');
      }
    }
    parts.push(dashStagesHtml(data.stages));
    resEl.innerHTML = parts.join('');
    /* 成功 → 整页刷新,dashRepoStatus 会回到 'ok',按钮自动切回「检查更新」流程 */
    if (data.success) dashRefreshAll();
  } catch (e) {
    resEl.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + escapeHtml(e.message) + '</span>';
  } finally {
    btn.disabled = false;
    /* 按当前状态决定文案: 成功 → 走 'ok' 文案;失败 → 保持 no_git 文案让用户重试 */
    const noGit = dashRepoStatus === 'no_git';
    setBtnIcon(btn, noGit ? '#i-inbox' : '#i-download',
               noGit ? '初始化为 git 仓库' : '更新桥接层');
  }
}

/* 桥接层行按钮的分发器: 按状态决定调哪个 handler。 */
async function dashBridgeButtonClick() {
  if (dashBridgeNeedsReload) return location.reload();
  if (dashRepoStatus === 'no_git') return dashInitRepo();
  return dashDoUpdate();
}

/* ──── 免 git 下载更新(no_git + 有新版本时出现)────
   下载最新 release 源码 zip 直接覆盖插件目录 —— 同插件市场的安装方式。
   服务端会重新校验「确有更新」,并保护 data/build/build_prebuilt/lgtbot/.git。 */
async function dashDoDownloadUpdate() {
  const input = await dashPrompt(
    '确认下载最新版并覆盖更新？\n\n' +
    '将从 GitHub 下载最新 release 源码包，直接覆盖当前插件目录（无需 git）。\n' +
    '配置、编译产物、子模块均不受影响，不删除任何本地文件。\n\n' +
    '完成后需重启 LGTBot 或整个进程生效。\n\n' +
    '更新内容（热重载重启引擎时随重启提示发送）：',
    {defaultValue: dashReloadReasonDefault, level: 'warn'}
  );
  if (input === null) return;
  const dlBtn = document.getElementById('dash-do-download');
  const resEl = document.getElementById('dash-update-result');
  if (dlBtn) { dlBtn.disabled = true; setBtnIcon(dlBtn, '#i-download', '下载中……'); }
  try {
    const data = await dashCallRoute(DASH_ROUTES.download_update, input.trim());
    resEl.innerHTML = data.success
      ? '<div class="dash-msg-ok">' + statusIcon('ok') + escapeHtml(data.message || '更新完成') + '</div>'
      : '<div class="dash-msg-err">' + statusIcon('err') + escapeHtml(data.message || '更新失败') + '</div>';
    if (data.success) dashRefreshAll();
  } catch (e) {
    resEl.innerHTML = '<div class="dash-msg-err">' + statusIcon('err') + '请求失败：' + escapeHtml(e.message) + '</div>';
  } finally {
    if (dlBtn) { dlBtn.disabled = false; setBtnIcon(dlBtn, '#i-download', '下载更新'); }
  }
}

/* ──── 初始化 / 更新 / 重置 lgtbot 子模块 ──── */
async function dashConfirmSubmodule(action, path, branch) {
  if (action === 'update') {
    return dashConfirm('确认更新子模块「' + path + '」？\n\n将在子模块目录下执行命令：\n  git pull --ff-only origin ' + branch +
      '\n\n只快进到远端最新提交，不会丢弃本地改动。更新后需要重新编译引擎。', {level: 'warn', okText: '更新'});
  }
  if (action === 'reset') {
    return dashConfirm('⚠️ 确认重置子模块「' + path + '」？\n\n将在子模块目录下执行命令：\n  git fetch origin ' + branch + ' && git reset --hard FETCH_HEAD' +
      '\n\n以下内容会永久丢失，无法恢复：\n· 本地独有、没有推送到远端的提交\n· 已跟踪文件的全部本地修改（包括嵌套子模块）' +
      '\n\n未跟踪的文件会保留。需要留存改动时，请先自行备份。', {level: 'danger', okText: '重置'});
  }
  return await dashConfirm('确认初始化子模块「' + path + '」？\n\n将在插件目录下执行命令：\n  git submodule update --init --recursive --force ' + path +
      '\n\n首次初始化会克隆完整的 lgtbot 仓库 (含 60+ 游戏插件)，通常需要 30 秒至几分钟。', {level: 'warn'}) &&
    await dashConfirm('再次确认：初始化子模块「' + path + '」?\n\n将从远端克隆完整 lgtbot 仓库 (含 60+ 游戏插件) 到本地。\n' +
      '若网络中断，需手动删除半残的 lgtbot/ 目录后重试。', {level: 'danger'});
}

async function dashDoUpdateSubmodule() {
  const action = dashSubmoduleAction;
  const sub = dashLastSubmoduleInfo || {};
  if (!await dashConfirmSubmodule(action, sub.path || 'lgtbot', sub.branch || 'master')) return;

  const btn = document.getElementById('dash-update-submodule');
  const resEl = document.getElementById('dash-update-result');
  let next = action;
  btn.disabled = true;
  setBtnIcon(btn, '#i-hourglass', {init: '初始化中……', update: '更新中……', reset: '重置中……'}[action]);
  try {
    const data = await dashCallRoute(action === 'reset' ? DASH_ROUTES.reset_submodule : DASH_ROUTES.update_submodule);
    const kind = data.success ? 'ok' : data.partial ? 'partial' : 'err';
    resEl.innerHTML = '<div class="dash-msg-' + kind + '">' + statusHtml(data.message || '操作失败', kind) + '</div>' + dashStagesHtml(data.stages);
    /* 拉取时才发现分叉或冲突:按钮换成「重置子模块」 */
    if (data.can_reset) next = 'reset';
    /* 成功后刷新整页 —— 本地 commit / 子模块 status 会跟着变 */
    if (data.success) dashRefreshAll();
  } catch (e) {
    resEl.innerHTML = '<span class="dash-msg-err">' + statusIcon('err') + escapeHtml(e.message) + '</span>';
  } finally {
    btn.disabled = false;
    dashSetSubmoduleBtn(next);
  }
}

/* ──── 缓存清理 ──── */
/* DASH_CLEAR_PROMPTS:每个 which → confirm 文案数组。
 * 安全准则:所有缓存清理一律走双次确认(第一次 warn 展示范围 + 影响,第二次 danger 强调不可逆),
 * 没有任何自动清理 / 定时清理 / 后台调度。
 */
const DASH_CLEAR_PROMPTS = {
  avatar: [
    '清理「头像缓存」(engine/images/avatar)？\n\n所有用户头像图片将被删除，引擎下次需要时会自动重新下载。',
    '再次确认：删除头像缓存，无法恢复？',
  ],
  avatar_7d: [
    '仅保留最近 7 天的「头像缓存」，删除其它文件？',
    '再次确认：删除 7 天前的头像缓存，无法恢复？',
  ],
  gen: [
    '清理「图片缓存」(engine/images/gen)？\n\n所有已发送过的渲染图片缓存将被删除，不影响已发出的消息。',
    '再次确认：删除全部图片缓存，无法恢复？',
  ],
  gen_7d: [
    '仅保留最近 7 天的「图片缓存」，删除其它文件？',
    '再次确认：删除 7 天前的图片缓存，无法恢复？',
  ],
  match_all: [
    '清理「赛况缓存」全部 (engine/images/matches)？\n\n保存在 matches 的对局的记录将被删除，不会影响玩家战绩数据库。',
    '再次确认：删除全部赛况图，无法恢复？',
  ],
  match_7d: [
    '仅保留最近 7 天的「赛况缓存」，删除其它子目录？',
    '再次确认：删除 7 天前的赛况图，无法恢复？',
  ],
};

const DASH_CLEAR_KEYS = {
  avatar:    DASH_KEYS.clear_avatar,
  avatar_7d: DASH_KEYS.clear_avatar_7d,
  gen:       DASH_KEYS.clear_gen,
  gen_7d:    DASH_KEYS.clear_gen_7d,
  match_all: DASH_KEYS.clear_match_all,
  match_7d:  DASH_KEYS.clear_match_7d,
};

async function dashClearCache(which) {
  const prompts = DASH_CLEAR_PROMPTS[which];
  if (!prompts) return;
  /* 依次弹出每条 prompt,任一取消即中断;多条时最后一条用 danger */
  for (let i = 0; i < prompts.length; i++) {
    const isLast = (i === prompts.length - 1);
    const level = (isLast && prompts.length > 1) ? 'danger' : 'warn';
    const ok = await dashConfirm(prompts[i], {level});
    if (!ok) return;
  }

  const msgEl = document.getElementById('dash-cache-msg');
  msgEl.innerHTML = statusHtml('清理中……', 'busy');
  msgEl.className = 'dash-cache-msg dash-msg-info';
  try {
    const data = await dashCallAction(DASH_CLEAR_KEYS[which]);
    if (data.success) {
      msgEl.innerHTML = statusHtml((data.message || '清理完成') + ' (删除 ' + (data.removed || 0) + ' 项)', 'ok');
      msgEl.className = 'dash-cache-msg dash-msg-ok';
      dashRefreshAll();
    } else {
      /* 删掉了一些、也有删不掉的算部分成功(同审计) */
      const kind = data.removed ? 'partial' : 'err';
      msgEl.innerHTML = statusHtml((data.message || '清理失败') + (data.removed ? ' (删除 ' + data.removed + ' 项)' : ''), kind);
      msgEl.className = 'dash-cache-msg dash-msg-' + kind;
    }
  } catch (e) {
    msgEl.innerHTML = statusHtml(e.message, 'err');
    msgEl.className = 'dash-cache-msg dash-msg-err';
  }
}

/* 「刷新」—— 重新统计三个缓存目录的文件数与大小。
   整页 payload 里的 cache 统计每次都是实时 os.walk,直接复用 dashRefreshAll。 */
async function dashRefreshCache() {
  const btn = document.getElementById('dash-cache-refresh');
  const msgEl = document.getElementById('dash-cache-msg');
  setBtnBusy(btn, '统计中……');
  try {
    await dashRefreshAll(false);   // 失败要抛出,好在消息行给反馈
    /* 刷新清掉上一次清理留下的结果行 */
    msgEl.textContent = '';
    msgEl.className = 'dash-cache-msg';
  } catch (e) {
    msgEl.innerHTML = statusHtml(e.message, 'err');
    msgEl.className = 'dash-cache-msg dash-msg-err';
  } finally {
    clearBtnBusy(btn);
  }
}

window.addEventListener('DOMContentLoaded', () => {
  dashLoadInline();

  document.getElementById('dash-check-update').addEventListener('click', dashCheckUpdate);
  document.getElementById('dash-do-update').addEventListener('click', dashBridgeButtonClick);
  /* 免 git 下载更新(no_git + 有新版本时显示) */
  const dlBtn = document.getElementById('dash-do-download');
  if (dlBtn) dlBtn.addEventListener('click', dashDoDownloadUpdate);
  document.getElementById('dash-update-submodule').addEventListener('click', dashDoUpdateSubmodule);

  /* 缓存清理按钮(委托) */
  document.querySelectorAll('[data-clear]').forEach(btn => {
    btn.addEventListener('click', () => dashClearCache(btn.dataset.clear));
  });
  const cacheRefreshBtn = document.getElementById('dash-cache-refresh');
  if (cacheRefreshBtn) cacheRefreshBtn.addEventListener('click', dashRefreshCache);

  /* 引擎未运行时的「预编译部署」跳转 → 切到该标签 */
  const jumpBtn = document.getElementById('dash-prebuilt-jump');
  if (jumpBtn) jumpBtn.addEventListener('click', () => {
    const t = document.querySelector('.tabs .tab[data-tab="prebuilt"]');
    if (t) t.click();
  });
  /* 机器人绑定标题点击 → 展开 / 折叠 */
  const botToggle = document.getElementById('dash-bot-toggle');
  if (botToggle) botToggle.addEventListener('click', () => {
    const body = document.getElementById('dash-bot-body');
    dashSetBotCollapsed(!(body && body.classList.contains('collapsed')));
  });
  /* 标题点击 → 展开 / 折叠(折叠态此后完全由用户控制) */
  const scToggle = document.getElementById('dash-selfcheck-toggle');
  if (scToggle) scToggle.addEventListener('click', () => {
    const body = document.getElementById('dash-selfcheck-body');
    dashSetSelfcheckCollapsed(!(body && body.classList.contains('collapsed')));
  });
  const waitBtn = document.getElementById('dash-waiting-toggle');
  if (waitBtn) waitBtn.addEventListener('click', () => {
    dashWaitingShown = !dashWaitingShown;
    dashRenderMatches(dashLastRooms);   // 用上一次的数据就地重画,不等下一轮轮询
  });
  /* 运行环境「重新检测」→ 只重新拉 dashboard-data 刷新检查项与计数,不改变折叠态 */
  const scBtn = document.getElementById('dash-selfcheck-refresh');
  if (scBtn) scBtn.addEventListener('click', dashRefreshAll);
});
