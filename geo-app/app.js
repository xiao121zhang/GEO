const names = ['工作台', '提问词管理', '视频采集', '规则分析', '脚本生成', '脚本诊断', '视频诊断', '收录归因', '任务历史'];
const ENABLED_PAGES = new Set([1, 4, 5, 6]);
let page = 1;

const fresh = () => ({
  taskId: createTaskId(),
  name: '',
  category: '',
  brand: '',
  product: '',
  words: [],
  manualDraft: '',
  confirmed: false,
  collected: false,
  rules: false,
  customRules: [],
  scripts: [],
  scriptGenerationMeta: null,
  results: [],
  report: false,
  created: new Date().toLocaleString('zh-CN')
});

// 每次刷新页面或进入系统均以全新空白任务启动，不从 localStorage 回填历史任务信息与提问词
let state = fresh();
localStorage.removeItem('geoDemo');

let history;
try {
  history = JSON.parse(localStorage.geoHistory) || [];
} catch (e) {
  history = [];
}

let mode = 'manual';
const pendingQuestionWrites = new Map();
const Q_TYPES = [
  { value: 'generic', label: '通用型' },
  { value: 'brand', label: '品牌定向型' }
];
const Q_INTENTS = ['购买决策', '产品对比', '功能了解', '场景适配', '痛点避坑', '价格预算', '操作指导', '故障解决'];
const Q_AI_SOURCE = 'AI 智能推荐';
const Q_MANUAL_SOURCE = '手动上传';
const Q_AI_SOURCE_ALIASES = new Set([Q_AI_SOURCE, '智能推荐', '系统推荐']);
const Q_COUNTS = [3, 5, 10];
const Q_DEFAULT_COUNT = 5;
let qPage = 1;
let recommendType = Q_TYPES[0].value;
let recommendCount = Q_DEFAULT_COUNT;
let busy = false;
let generating = false;
let scriptHistoryCache = [];
let authToken = localStorage.getItem('geoAuthToken') || '';
let currentUser = null;
try {
  currentUser = JSON.parse(localStorage.getItem('geoAuthUser') || 'null');
} catch (e) {
  currentUser = null;
}
if (!authToken) currentUser = null;
let authMode = 'login';
let authSubmitting = false;
let historyScope = 'all';

function createTaskId() {
  return 'task_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
}
let currentTaskId = state.taskId;
sessionStorage.setItem('geoTaskId', currentTaskId);

function resetWorkspaceDraft() {
  state = fresh();
  currentTaskId = state.taskId;
  sessionStorage.setItem('geoTaskId', currentTaskId);
  localStorage.removeItem('geoDemo');
  page = 1;
  scriptDraft.material = '';
  scriptDraft.request = '';
  scriptDraft.scriptType = '';
  scriptDraft.duration = '60秒';
  scriptDraft.customDuration = '';
  scriptDraft.count = '1';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  scriptDraft.compareMaterial = '';
  scriptDraft.compareMaterialFile = null;
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  scriptHistoryCache = [];
  qPage = 1;
  resetDiagnosisState();
}

function setAuthSession(token, user) {
  authToken = token || '';
  currentUser = user || null;
  if (authToken && currentUser) {
    localStorage.setItem('geoAuthToken', authToken);
    localStorage.setItem('geoAuthUser', JSON.stringify(currentUser));
  } else {
    localStorage.removeItem('geoAuthToken');
    localStorage.removeItem('geoAuthUser');
  }
}

function handleUnauthorized(msg) {
  const hadSession = Boolean(authToken || currentUser);
  setAuthSession('', null);
  resetWorkspaceDraft();
  closeModal();
  render();
  if (hadSession && msg) toast(msg);
}

async function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('X-Task-Id', currentTaskId);
  if (authToken) {
    headers.set('Authorization', 'Bearer ' + authToken);
  }
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401 && !String(url).startsWith('/api/auth')) {
    handleUnauthorized('登录状态已失效，请重新登录');
  }
  return resp;
}
const scriptDraft = {
  material: '',
  request: '',
  scriptType: '',
  duration: '60秒',
  customDuration: '',
  count: '1',
  materialFile: null,
  materialFileParsed: false,
  materialFileParsing: false,
  compareMaterial: '',
  compareMaterialFile: null,
  compareMaterialFileParsed: false,
  compareMaterialFileParsing: false,
  customRuleFiles: [],
  ruleFiles: [],
  manualRules: []
};

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
}[c]));

function save() {
  localStorage.geoHistory = JSON.stringify(history);
}

function toast(s) {
  $('toast').textContent = s;
  $('toast').style.display = 'block';
  setTimeout(() => {
    $('toast').style.display = 'none';
  }, 2500);
}

function icon(name) {
  const paths = {
    dash: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    word: 'M14 18H9l-5 3v-4a3 3 0 0 1-2-3V6a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v7a5 5 0 0 1-5 5h-3 M7 9h10M7 13h6',
    collect: 'M12 3v12m-5-5 5 5 5-5 M4 15v4q0 2 2 2h12q2 0 2-2v-4',
    rules: 'M4 6h4m4 0h8M4 12h9m4 0h3M4 18h4m4 0h8 M8 4h4v4H8zM13 10h4v4h-4zM8 16h4v4H8z',
    edit: 'M12 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-7 M8 16l1-4L19 2l3 3-10 10-4 1z M16 5l3 3',
    doc: 'M5 2h10l5 5v13a2 2 0 0 1-2 2H5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z M14 2v6h6 M8 14l3 3 5-6',
    video: 'M5 5h10q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V7q0-2 2-2zM17 10l5-3v10l-5-3M7 10l5 2-5 2z',
    chart: 'M3 3v17h18M7 16v-5m5 5V6m5 10V9',
    clock: 'M3 10a9 9 0 1 1 1 7M3 5v5h5 M12 7v5l4 2',
    arrow: 'M4 12h16m-6-6 6 6-6 6',
    folder: 'M2 7V5q0-2 2-2h6l3 3h7q2 0 2 2v10q0 2-2 2H4q-2 0-2-2zM3 10h18',
    check: 'M5 12l4 4 10-10',
    copy: 'M9 8h10q2 0 2 2v10q0 2-2 2H9q-2 0-2-2V10q0-2 2-2zM4 16H3V2h13v2',
    upload: 'M12 16V3m-5 5 5-5 5 5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
    refresh: 'M20 10a8.5 8.5 0 1 0 0 5M20 4v6h-6',
    play: 'M6 4l13 8-13 8z'
  };
  return `<svg class="ico" width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${
    paths[name] || ''
  }"/></svg>`;
}

function go(n) {
  if (!ENABLED_PAGES.has(n)) {
    if (page === 1) toast(`${names[n]}功能暂未开放`);
    return;
  }
  if (page === 1) capture();
  page = n;
  render();
  window.scrollTo(0, 0);
}

function steps(completed) {
  return (
    '<div class="track">' +
    names
      .slice(1, 8)
      .map((n, i) => {
        const stepPage = i + 1;
        const enabled = ENABLED_PAGES.has(stepPage);
        const done = completed?.[i];
        const optional = stepPage === 2 && (!completed || (!state.collected && completed[2]));
        const classes = ['stop', page === stepPage && 'on', done && 'done', !enabled && 'disabled'].filter(Boolean).join(' ');
        const action = enabled ? `onclick="go(${stepPage})"` : 'disabled title="功能暂未开放"';
        return `<button type="button" class="${classes}" ${action}><b>${done ? icon('check') : optional && completed ? '–' : stepPage}</b>${n}${optional ? '<small>可选</small>' : ''}</button>`;
      })
      .join('<em></em>') +
    '</div>'
  );
}

function head(title, desc, actionsHtml = '') {
  const rightHtml = actionsHtml ? `<div class="row" style="flex-wrap:wrap">${actionsHtml}</div>` : '';
  return `<div class="row between" style="align-items:flex-end;flex-wrap:wrap;gap:12px"><div><h1>${title}</h1><p class="muted" style="margin:4px 0 0">${desc}</p></div>${rightHtml}</div>${steps()}`;
}

function archive() {
  if (page === 1) capture();
  if (!state.name) {
    toast('请先填写任务名称');
    return;
  }
  const task = page === 1 ? { ...state, scripts: [], customRules: [] } : state;
  let i = history.findIndex(x => x.created === state.created);
  if (i >= 0) history[i] = structuredClone(task);
  else history.unshift(structuredClone(task));
  save();
  if (page === 1) render();
  toast('任务已保存');
}

function newTask() {
  if (page === 1) capture();
  if (state.name) archive();
  state = fresh();
  currentTaskId = state.taskId;
  sessionStorage.setItem('geoTaskId', currentTaskId);
  qPage = 1;
  page = 1;
  render();
  window.scrollTo(0, 0);
  toast('已新建任务');
}

function field(id, label, value = '', ph = '') {
  return `<label for="${id}">${label}</label><input id="${id}" value="${esc(value)}" placeholder="${ph}">`;
}

function requireStep(ok, msg, n) {
  if (!ok) {
    toast(msg);
    go(n);
    return false;
  }
  return true;
}

function modal(title, body) {
  $('dialog').innerHTML = `<div class="overlay" onclick="if(event.target===this)closeModal()"><div class="modal"><div class="row between"><h2>${title}</h2><button onclick="closeModal()">关闭</button></div>${body}</div></div>`;
}

function closeModal() {
  $('dialog').innerHTML = '';
}

const videos = [
  ['选购前一定要了解的三个要点', '家电研究所', '62秒', '1.2万', '问答式标题 · 实测对比'],
  ['普通家庭如何挑选适合自己的产品', '生活实验室', '48秒', '8,620', '场景切入 · 参数解释'],
  ['别只看价格，这些细节更重要', '好物观察', '75秒', '5,310', '清单结构 · 证据展示'],
  ['真实使用体验：优缺点一次讲清', '实用指南', '90秒', '3,450', '真实案例 · 总结建议']
];

const videoStats = [
  ['386', '2,410', '18.6万'],
  ['215', '1,320', '9.8万'],
  ['142', '860', '6.2万'],
  ['98', '620', '3.5万']
];

const rules = [
  ['标题直接回应用户问题', '标题', '82%', '使用明确的对象、需求或问题，减少泛化标题。'],
  ['开头快速给出核心答案', '脚本结构', '75%', '前段直接回应提问词，再展开原因和建议。'],
  ['使用可核实的事实与证据', '论证证据', '68%', '结合产品资料、实测、明确参数或来源。'],
  ['画面与口播内容一致', '视觉表达', '64%', '关键结论配合字幕、实物或演示画面。'],
  ['结尾总结适用人群与建议', '脚本结构', '59%', '明确适用条件，避免不加限制的绝对结论。']
];

function renderAuthPage() {
  const isReg = authMode === 'register';
  return `<div class="auth-wrap"><div class="auth-card"><div class="auth-brand"><b>GEO</b> 视频分析</div><p class="muted small" style="text-align:center;margin:4px 0 18px">短视频 GEO 脚本智能创作与规则管理平台</p><div class="auth-tabs"><button type="button" class="auth-tab${
    !isReg ? ' active' : ''
  }" onclick="switchAuthMode('login')">账号登录</button><button type="button" class="auth-tab${
    isReg ? ' active' : ''
  }" onclick="switchAuthMode('register')">注册新账号</button></div><label for="authUsername">用户名</label><input id="authUsername" autocomplete="username" placeholder="${
    isReg ? '2～32 位中文、字母、数字或下划线' : '请输入用户名'
  }" onkeydown="if(event.key==='Enter')submitAuth()"><label for="authPassword">密码</label><input id="authPassword" type="password" autocomplete="${
    isReg ? 'new-password' : 'current-password'
  }" placeholder="${isReg ? '6～64 位密码' : '请输入密码'}" onkeydown="if(event.key==='Enter')submitAuth()">${
    isReg
      ? '<label for="authConfirm">确认密码</label><input id="authConfirm" type="password" autocomplete="new-password" placeholder="请再次输入密码" onkeydown="if(event.key===\'Enter\')submitAuth()">'
      : ''
  }<p id="authError" class="auth-error"></p><button type="button" id="authSubmitBtn" class="primary auth-submit" onclick="submitAuth()" ${
    authSubmitting ? 'disabled' : ''
  }>${authSubmitting ? '登陆中…' : isReg ? '注册并登录' : '立即登录'}</button></div></div>`;
}

function switchAuthMode(nextMode) {
  authMode = nextMode === 'register' ? 'register' : 'login';
  render();
  setTimeout(() => $('authUsername')?.focus(), 0);
}

async function submitAuth() {
  if (authSubmitting) return;
  const username = ($('authUsername')?.value || '').trim();
  const password = $('authPassword')?.value || '';
  const confirmPassword = $('authConfirm')?.value || '';
  const errEl = $('authError');
  const setErr = msg => {
    if (errEl) errEl.textContent = msg || '';
  };

  if (!username || !password) {
    setErr('请输入用户名和密码');
    return;
  }
  if (authMode === 'register' && password !== confirmPassword) {
    setErr('两次输入的密码不一致');
    return;
  }

  authSubmitting = true;
  setErr('');
  if ($('authSubmitBtn')) {
    $('authSubmitBtn').disabled = true;
    $('authSubmitBtn').textContent = '提交中…';
  }
  try {
    const payload =
      authMode === 'register'
        ? { action: 'register', username, password, confirm_password: confirmPassword }
        : { action: 'login', username, password };
    const resp = await fetch('/api/auth', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `请求失败（HTTP ${resp.status}）`);
    }
    resetWorkspaceDraft();
    setAuthSession(data.token, data.user);
    historyScope = data.user?.role === 'admin' ? 'all' : 'mine';
    toast(authMode === 'register' ? `注册成功，欢迎 ${data.user.username}` : `欢迎回来，${data.user.username}`);
    render();
    await bootstrapFromServer();
  } catch (err) {
    setErr(err.message || '操作失败，请确认后端服务已启动');
  } finally {
    authSubmitting = false;
    if ($('authSubmitBtn')) {
      $('authSubmitBtn').disabled = false;
      $('authSubmitBtn').textContent = authMode === 'register' ? '注册并登录' : '立即登录';
    }
  }
}

async function logoutAccount() {
  try {
    if (authToken) {
      await apiFetch('/api/auth', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'logout' })
      });
    }
  } catch (e) {
    // 静默忽略网络退出异常
  }
  setAuthSession('', null);
  resetWorkspaceDraft();
  closeModal();
  render();
  toast('已退出登录');
}

function renderSidefoot() {
  const el = $('sidefoot');
  if (!el) return;
  if (!currentUser) {
    el.innerHTML = '';
    return;
  }
  const roleLabel = currentUser.role === 'admin' ? '管理员' : '普通用户';
  el.innerHTML = `<div class="side-user-box"><div class="side-user-info" title="当前登录账号"><span class="side-user-name">👤 ${esc(
    currentUser.username
  )}</span><span class="side-user-role">${roleLabel}</span></div><button type="button" class="side-logout-btn" onclick="logoutAccount()">退出登录</button></div>`;
}

function render() {
  document.body.classList.toggle('words-page', page === 1 && !!authToken && !!currentUser);
  if (!authToken || !currentUser) {
    document.body.classList.add('hide-sidebar');
    renderSidefoot();
    $('app').innerHTML = renderAuthPage();
    return;
  }
  if (!ENABLED_PAGES.has(page)) page = 1;
  document.body.classList.remove('hide-sidebar');
  const navIcons = ['dash', 'word', 'collect', 'rules', 'edit', 'doc', 'video', 'chart', 'clock'];
  $('nav').innerHTML = names
    .map((n, i) => {
      const enabled = ENABLED_PAGES.has(i);
      const dividerCls = i === names.length - 1 ? ' nav-divider' : '';
      if (!enabled) {
        return `<button type="button" class="nav nav-disabled${dividerCls}" disabled title="功能暂未开放">${icon(navIcons[i])}<span>${n}</span></button>`;
      }
      return `<button type="button" class="nav${page === i ? ' active' : ''}${dividerCls}" onclick="go(${i})">${icon(navIcons[i])}<span>${n}</span></button>`;
    })
    .join('');
  renderSidefoot();
  $('crumb').textContent = 'GEO 视频分析 / ' + names[page];
  if ($('headerModeTag')) $('headerModeTag').textContent = names[page];

  let h = '';
  if (page === 0) {
    h = dashboard();
  }

  if (page === 1) {
    h = wordsPage();
  }

  if (page === 2) {
    h =
      head('视频采集', '模拟爬虫根据已确认的提问词查询豆包，并采集回答中引用的抖音视频。') +
      `<div class="card"><h2>采集配置</h2><div class="grid two"><div><label>采集来源</label><input value="豆包" disabled></div><div><label>每个提问词采集轮次</label><select id="round"><option>1 轮</option><option>3 轮</option><option>5 轮</option></select></div></div><label>已确认提问词</label><p>${
        state.words.map(w => `<span class="tag" style="margin:3px">${esc(w.text)}</span>`).join('') || '暂无'
      }</p><div class="notice">采集记录应保留提问词、采集时间、豆包回答、引用链接及视频元数据。原型每词展示 4 条模拟记录。</div><div class="actions"><button class="primary" onclick="collect()" ${busy ? 'disabled' : ''}>${
        busy ? '采集中…' : state.collected ? '重新采集' : '启动采集'
      }</button></div><div id="progress"></div></div>${
        state.collected
          ? `<div class="card"><div class="row between"><h2>采集结果</h2><span class="tag green">采集完成 · ${state.words.length * 4} 条</span></div><table><tr><th>关联提问词</th><th>视频标题</th><th>视频链接</th><th>视频时长</th><th>点赞数</th><th>评论数</th><th>收藏数</th><th>粉丝量</th></tr>${state.words
              .flatMap(w =>
                videos.map(
                  (v, i) =>
                    `<tr><td>${esc(w.text)}</td><td><button class="link" onclick="videoDetail(${i})">${v[0]}</button></td><td><button class="link" onclick="videoDetail(${i})" title="模拟链接，不可访问">douyin.com/video/DEMO-${i + 1}</button></td><td>${v[2]}</td><td>${v[3]}</td><td>${videoStats[i][0]}</td><td>${videoStats[i][1]}</td><td>${videoStats[i][2]}</td></tr>`
                )
              )
              .join('')}</table><div class="actions"><button class="primary" onclick="go(3)">进入规则分析</button></div></div>`
          : ''
      }`;
  }

  if (page === 3) {
    h =
      head('规则分析', '利用 LLM 分析已收录视频的标题、脚本结构、论证证据及视觉表达，提炼可复用规则。') +
      `<div class="card"><div class="row between"><div><h2>分析样本</h2><p class="muted">${state.collected ? state.words.length * 4 : 0} 条收录视频 · ${state.words.length} 个提问词</p></div><button class="primary" onclick="analyze()">${
        state.rules ? '重新分析' : '开始规则分析'
      }</button></div><div class="notice">仅分析正样本可得到共性特征，不能证明收录因果关系。以下支持率均为模拟展示，后续需通过对照实验验证。</div></div>${
        state.rules
          ? `<div class="card"><div class="row between"><h2>共性规则库</h2><span class="tag">V1.0 · 模拟结果</span></div>${rules
              .map(
                (r, i) =>
                  `<div class="tile" style="margin:10px 0"><div class="row between"><h3><input type="checkbox" id="rule${i}" checked onchange="selectRules()"> ${r[0]}</h3><span class="tag">${r[1]}</span></div><p>${r[3]}</p><div class="row between"><span class="muted">样本支持率（示例）</span><b>${r[2]}</b></div><div class="bar"><i style="width:${r[2]}"></i></div><button class="link" onclick="ruleDetail(${i})">查看样本依据</button></div>`
              )
              .join('')}<div class="actions"><button class="primary" onclick="selectRules();go(4)">应用所选规则，生成脚本</button></div></div>`
          : ''
      }`;
  }

  if (page === 4) {
    const customRules = getCustomRuleItems();
    const topActions =
      '<button onclick="openScriptHistory()">查看历史脚本</button><button class="primary" onclick="startNewScriptTask()">＋ 新建任务</button>';
    const pageHeader = head('脚本生成', '将自定义规则与参考资料结合，生成短视频脚本。', topActions);
    h =
      pageHeader +
      `<div class="card"><h2>创作配置</h2><label>参考资料 <span style="color:#e5484d">*</span><span class="muted small" style="font-weight:400">（必填，文本或文件至少提供一项）</span></label><textarea id="material" placeholder="粘贴品牌信息、产品参数、真实案例、卖点等（支持直接拖拽文件到此处解析）" oninput="onMaterialTextInput(this.value)" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'material')">${esc(
        scriptDraft.material
      )}</textarea><div class="file-upload-row"><div id="materialDropZone" class="file-drop-zone" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'material')"><input id="materialFile" type="file" accept=".txt,.md,.csv,.pdf,.docx,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.bmp" onchange="readMaterial(this)"><span class="drop-tip">支持点击选择或直接拖拽文件到此处</span></div><button type="button" id="clearMaterialFileBtn" class="btn-clear-file" style="${
        scriptDraft.materialFile ? '' : 'display:none'
      }" onclick="clearMaterialFile()">删除文件</button></div><p id="materialFileHint" class="muted small">${renderMaterialFileHintHtml()}</p><label>创作要求（可选）</label><textarea id="request" placeholder="例如：口语化、突出真实使用场景、不使用夸张表达" oninput="scriptDraft.request=this.value">${esc(
        scriptDraft.request
      )}</textarea><label>脚本类型（可选，再次点击可取消）</label><div id="scriptTypeGroup" class="script-type-group">${SCRIPT_TYPE_OPTIONS.map(
        o =>
          `<button type="button" class="script-type-btn${
            scriptDraft.scriptType === o.value ? ' active' : ''
          }" data-value="${o.value}" data-tooltip="${esc(o.desc)}" onclick="toggleScriptType('${o.value}')">${esc(
            o.label
          )}</button>`
      ).join('')}</div><p id="scriptTypeHint" class="muted small" style="margin-top:6px;${
        getScriptTypeDesc(scriptDraft.scriptType) ? '' : 'display:none'
      }">${esc(getScriptTypeDesc(scriptDraft.scriptType))}</p><div id="compareMaterialWrap" style="margin-top:12px;padding:14px 16px;border:1px solid #d9e6ff;border-radius:10px;background:#f8fbff;${
        isCompareFramework(scriptDraft.scriptType) ? '' : 'display:none'
      }"><label style="margin-top:0">对比产品参考资料 <span style="color:#e5484d">*</span><span class="muted small" style="font-weight:400">（框架一/框架四需额外提供对比产品资料，文本或文件至少提供一项）</span></label><textarea id="compareMaterial" placeholder="粘贴对比产品的品牌信息、核心参数、价格、卖点等（支持直接拖拽文件到此处解析）" oninput="onCompareMaterialTextInput(this.value)" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'compare_material')">${esc(
        scriptDraft.compareMaterial || ''
      )}</textarea><div class="file-upload-row"><div id="compareMaterialDropZone" class="file-drop-zone" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'compare_material')"><input id="compareMaterialFile" type="file" accept=".txt,.md,.csv,.pdf,.docx,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.bmp" onchange="readCompareMaterial(this)"><span class="drop-tip">支持点击选择或直接拖拽对比产品资料文件到此处</span></div><button type="button" id="clearCompareMaterialFileBtn" class="btn-clear-file" style="${
        scriptDraft.compareMaterialFile ? '' : 'display:none'
      }" onclick="clearCompareMaterialFile()">删除文件</button></div><p id="compareMaterialFileHint" class="muted small" style="margin-bottom:0">${renderCompareMaterialFileHintHtml()}</p></div><div class="grid two"><div><label>视频时长</label><select id="duration" onchange="onDurationChange(this.value)">${[
        { value: '60秒', label: '60秒' },
        { value: '90秒', label: '90秒' },
        { value: '120秒', label: '120秒' },
        { value: 'custom', label: '自定义时长' }
      ]
        .map(d => `<option value="${d.value}" ${scriptDraft.duration === d.value ? 'selected' : ''}>${d.label}</option>`)
        .join('')}</select><div id="customDurationWrap" style="margin-top:8px;${
        scriptDraft.duration === 'custom' ? '' : 'display:none'
      }"><input id="customDuration" type="number" min="5" max="1800" step="1" placeholder="输入秒数（如 45、180），字数由模型自动把控" value="${esc(
        scriptDraft.customDuration || ''
      )}" oninput="scriptDraft.customDuration=this.value"></div></div><div><label>生成数量</label><select id="count" onchange="scriptDraft.count=this.value">${['1', '2', '3']
        .map(c => `<option ${String(scriptDraft.count) === c ? 'selected' : ''}>${c}</option>`)
        .join('')}</select></div></div><div class="row between" style="margin-top:16px"><label style="margin:0">应用规则</label><span id="clearCustomRulesWrap">${
        customRules.length ? '<button class="link" onclick="clearCustomRules()">清空自定义规则</button>' : ''
      }</span></div><p id="appliedRulesList">${renderAppliedRulesHtml()}</p><label>手动新增自定义规则（可选）</label><div class="row"><input id="customRuleInput" placeholder="例如：前 3 秒必须抛出消费者痛点" onkeydown="if(event.key==='Enter'){event.preventDefault();addManualCustomRule();}"><button style="white-space:nowrap" onclick="addManualCustomRule()">＋ 添加规则</button></div><label style="margin-top:14px">上传自定义规则文件（可选，将与上述规则合并传入）</label><div id="customRulesDropZone" class="file-drop-zone" style="margin-top:8px" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'rules')"><input id="customRulesFile" type="file" accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.xls" onchange="readCustomRules(this)"><span class="drop-tip">支持点击选择或直接拖拽文件到此处</span></div><p id="customRulesFileHint" class="muted small">${renderCustomRulesFileHintHtml()}</p><div class="actions"><button id="generateBtn" class="primary" onclick="generate()" ${generating ? 'disabled' : ''}>${
        generating ? '生成中…' : '生成脚本'
      }</button></div></div><div id="generatedScriptsArea">${renderGeneratedScriptsHtml()}</div>`;
  }

  if (page === 5) {
    h = renderScriptDiagnosisPage();
  }

  if (page === 6) {
    h = renderVideoDiagnosisPage();
  }

  $('app').innerHTML = h;
  if (page === 6) {
    setupVideoPlayer();
  }
  if (page === 3 && state.selected) {
    rules.forEach((_, i) => {
      if ($('rule' + i)) $('rule' + i).checked = state.selected.includes(i);
    });
  }
}

function qTypeLabel(type) {
  return (Q_TYPES.find(option => option.value === type) || Q_TYPES[0]).label;
}

function questionTextKey(text) {
  // White_Space 加上 Python isspace() 的额外控制符及 BOM，与后端只用于比较的键保持一致。
  return String(text || '').normalize('NFKC').toLowerCase().replace(/[\p{White_Space}\p{P}\u001c-\u001f\ufeff]/gu, '');
}

function wordType(word) {
  if (Q_TYPES.some(option => option.value === word.type)) return word.type;
  const brand = questionTextKey(state.brand);
  return brand && questionTextKey(word.text).includes(brand) ? 'brand' : 'generic';
}

function normalizeSource(raw) {
  const text = String(raw || '').trim();
  return Q_AI_SOURCE_ALIASES.has(text) ? Q_AI_SOURCE : Q_MANUAL_SOURCE;
}

function taskQuestionMode() {
  if (!state.words.length) return '';
  return state.words.some(w => normalizeSource(w.source) === Q_AI_SOURCE) ? 'ai' : 'manual';
}

function hasCompleteTaskMeta() {
  return Boolean(state.name && state.category && state.brand && state.product);
}

function qPager(pageNo, total, limit) {
  const last = Math.ceil(total / limit);
  if (last <= 1) return '';
  return `<div class="row between qPager"><span>共 ${total} 条 · 第 ${pageNo} / ${last} 页</span><div class="row"><button type="button" ${
    pageNo <= 1 ? 'disabled' : ''
  } onclick="qRefresh(${pageNo - 1})">上一页</button><button type="button" ${
    pageNo >= last ? 'disabled' : ''
  } onclick="qRefresh(${pageNo + 1})">下一页</button></div></div>`;
}

function normalizeIntent(raw) {
  const text = String(raw || '').trim();
  return Q_INTENTS.includes(text) ? text : '';
}

function qRows() {
  const disabled = pendingQuestionWrites.has(currentTaskId) ? 'disabled' : '';
  const rows = state.words.map((w, i) => ({
    w,
    i,
    type: wordType(w),
    intent: normalizeIntent(w.intent),
    source: normalizeSource(w.source)
  }));
  const maxPage = Math.max(1, Math.ceil(rows.length / 5));
  qPage = Math.max(1, Math.min(qPage, maxPage));
  const listHtml = rows
    .slice((qPage - 1) * 5, qPage * 5)
    .map(({ w, i, type, intent, source }) => `<div class="qRecord">
        <div><strong>${esc(w.text)}</strong><small>${esc(source)}</small></div>
        <div class="qIntent">${intent ? `<span class="qIntentTag">${esc(intent)}</span>` : '<span class="muted">—</span>'}</div>
        <span class="qBadge ${type === 'brand' ? 'qBrand' : ''}">${qTypeLabel(type)}</span>
        <div class="qOps"><button type="button" class="link" onclick="editWord(${i})" ${disabled}>编辑</button><button type="button" class="link subtle" onclick="removeWord(${i})" ${disabled}>删除</button></div>
      </div>`)
    .join('');

  return `<div class="qHeader"><span>提问词</span><span>用户意图</span><span>类型</span><span>操作</span></div>
    ${listHtml || '<div class="empty">手动上传或使用 AI 智能推荐后，本次任务的提问词将显示在这里</div>'}
    ${qPager(qPage, rows.length, 5)}`;
}

function qRefresh(n) {
  qPage = n;
  if ($('qRows')) $('qRows').innerHTML = qRows();
}

function hasCurrentAIRecommendation() {
  return taskQuestionMode() === 'ai';
}

function qAI() {
  const typeOpts = Q_TYPES.map(
    t => `<option value="${t.value}" ${recommendType === t.value ? 'selected' : ''}>${t.label}</option>`
  ).join('');
  const countOpts = Q_COUNTS.map(
    n => `<option value="${n}" ${recommendCount === n ? 'selected' : ''}>${n} 条</option>`
  ).join('');
  const pendingWrite = pendingQuestionWrites.get(currentTaskId);
  const lockedByManual = taskQuestionMode() === 'manual';
  const disabled = pendingWrite || lockedByManual ? 'disabled' : '';
  const actionLabel = hasCurrentAIRecommendation() ? '重新推荐' : '生成推荐提问词';
  const progressLabel = pendingWrite === 'recommend' ? '智能生成中…' : '清单同步中…';

  return `<div class="qLine row between"><b>推荐设置</b><span class="tag">${Q_AI_SOURCE}</span></div>
    <div class="recommendSettings">
      <label>提问词类型<select id="recommendType" onchange="changeRecommendation()" ${disabled}>${typeOpts}</select></label>
      <label>生成数量上限<select id="recommendCount" onchange="changeRecommendation()" ${disabled}>${countOpts}</select></label>
    </div>
    <div class="qFlow"><span>任务信息</span> → <span>模型推荐</span> → <span>去重筛选</span></div>
    ${
      lockedByManual
        ? '<p class="qModeLock">当前任务已使用手动上传，不支持再使用 AI 智能推荐；如需使用 AI 推荐请点击右上角「＋ 新建任务」。</p>'
        : '<p class="muted">根据任务信息生成指定类型的提问词（通用型不含品牌名与具体产品名称），入库后显示在下方清单；点击「重新推荐」将直接更新当前任务。</p>'
    }
    <button type="button" class="primary qMain" onclick="recommend()" ${disabled}>${pendingWrite ? progressLabel : actionLabel}</button>`;
}

function changeRecommendation() {
  capture();
  if ($('recommendType')) recommendType = $('recommendType').value;
  if ($('recommendCount')) recommendCount = Number($('recommendCount').value) || Q_DEFAULT_COUNT;
  render();
}

function wordsPage() {
  const name = esc(state.name || '新建分析任务');
  const manual = mode === 'manual';
  const pendingWrite = pendingQuestionWrites.get(currentTaskId);
  const lockedMode = taskQuestionMode();
  const manualLocked = lockedMode === 'ai';
  const disabled = pendingWrite ? 'disabled' : '';
  const manualDisabled = pendingWrite || manualLocked ? 'disabled' : '';
  const hasRules = Boolean(state.rules || getActiveRuleFiles().length || getMergedRules().length);
  const reqMark = manual ? '' : ' <em class="req">*</em>';
  const ready = state.confirmed && hasRules;
  const completed = [
    state.confirmed,
    state.collected,
    hasRules,
    ready && state.scripts.length,
    ready && diagState.scriptApproved,
    ready && diagState.videoApproved,
    state.report
  ];
  const count = state.words.length;

  return `<section class="card focus context">
    <div class="row between currentline">
      <div class="row contextual">
        ${icon('folder')}<h1 title="${name}">${name}</h1>
        <span class="tag ${state.report ? 'green' : ''}">${state.confirmed ? stage(state) : '待确认提问词'}</span>
      </div>
      <div class="row quick">
        <button type="button" class="link" onclick="go(8)">切换任务</button>
        <button type="button" onclick="archive()">保存任务</button>
      </div>
    </div>
    ${steps(completed)}
  </section>
  <section class="card formCard qInfo">
    <div class="row between cardTop">
      <div><h2>任务信息</h2></div>
      <button type="button" class="link" onclick="newTask()">＋ 新建任务</button>
    </div>
    <div class="grid taskInputs">
      <div>${field('task', `任务名称${reqMark}`, state.name, '例如：空调节能选购指南')}</div>
      <div>${field('category', `品类${reqMark}`, state.category, '例如：空调')}</div>
      <div>${field('brand', `品牌${reqMark}`, state.brand, '例如：海尔')}</div>
      <div>${field('product', `产品名称${reqMark}`, state.product, '例如：云溪系列空调')}</div>
    </div>
  </section>
  <div class="qStack qLayout">
    <section class="card qAdd">
      <h2>添加提问词</h2>
      <div class="switcher">
        <button type="button" class="${manual ? 'sel' : ''}" aria-pressed="${manual}" onclick="switchMode('manual')">手动上传</button>
        <button type="button" class="${manual ? '' : 'sel'}" aria-pressed="${!manual}" onclick="switchMode('ai')">AI 智能推荐</button>
      </div>
      ${manual ? `
        <div class="row between wrap qLine">
          <b>批量输入</b>
        </div>
        <textarea id="words" aria-label="批量输入提问词" placeholder="每行一个问题，例如：&#10;卧室空调怎么选更省电？&#10;海尔云溪空调适合小户型吗？" oninput="state.manualDraft=this.value" ${manualDisabled}>${esc(state.manualDraft || '')}</textarea>
        ${
          manualLocked
            ? '<p class="qModeLock">当前任务已使用 AI 智能推荐，不支持再手动追加；如需手动输入请点击右上角「＋ 新建任务」。</p>'
            : '<p class="muted">每行输入一个问题，添加时自动去重。</p>'
        }
        <button type="button" class="primary qMain" onclick="addWords()" ${manualDisabled}>${pendingWrite ? '处理中…' : '＋ 添加提问词'}</button>` : qAI()}
    </section>
    <section class="card qList">
      <div class="row between cardTop">
        <h2>提问词清单 <small>${count}</small></h2>
        <span class="tag ${state.confirmed ? 'green' : 'orange'}">${state.confirmed ? '已确认' : '待确认'}</span>
      </div>
      <div id="qRows">${qRows()}</div>
      <div class="actions">
        <button type="button" class="outline" onclick="confirmWords(3)" ${disabled}>${icon('upload')} 使用已有规则</button>
        <button type="button" class="primary" onclick="confirmWords()" ${disabled}>${state.confirmed ? '进入视频采集' : '确认提问词并进入采集'} ${icon('arrow')}</button>
      </div>
    </section>
  </div>`;
}

function capture() {
  if (!$('task')) return;
  state.name = $('task').value.trim();
  const category = $('category').value.trim();
  const brand = $('brand').value.trim();
  const product = $('product').value.trim();
  if (category !== (state.category || '') || brand !== state.brand || product !== state.product) invalidate();
  Object.assign(state, { category, brand, product });
  if ($('words')) state.manualDraft = $('words').value;
}

function switchMode(m) {
  capture();
  mode = m;
  render();
}

function invalidate() {
  state.confirmed = false;
  state.collected = false;
  state.rules = false;
  state.report = false;
  state.selected = null;
}

function collectNewQuestions(words, currentWords) {
  const seen = new Set(currentWords.map(word => questionTextKey(word.text)));
  const added = [];
  let skipped = 0;
  for (const word of words) {
    const text = word.text.trim();
    if (!text) continue;
    const key = questionTextKey(text);
    if (!key || seen.has(key)) {
      skipped += 1;
      continue;
    }
    seen.add(key);
    added.push({
      id: word.id ?? null,
      text,
      source: normalizeSource(word.source),
      type: wordType(word),
      intent: normalizeIntent(word.intent)
    });
  }
  return { added, skipped };
}

function isCurrentQuestionTask(task, taskId) {
  return task === state && taskId === currentTaskId;
}

function questionTaskPayload(task, taskId) {
  return { task_id: taskId, task_name: task.name, category: task.category, brand: task.brand, product: task.product };
}

async function runQuestionWrite(kind, write) {
  const task = state;
  const taskId = currentTaskId;
  // PUT 写入整份清单：同一任务有写入在途时，不用旧清单发起另一次写入。
  if (pendingQuestionWrites.has(taskId)) return false;
  pendingQuestionWrites.set(taskId, kind);
  try {
    if (page === 1) render();
    return await write(task, taskId);
  } finally {
    pendingQuestionWrites.delete(taskId);
    if (page === 1 && isCurrentQuestionTask(task, taskId)) {
      capture();
      render();
    }
  }
}

async function syncTaskQuestionsToServer(words, onSaved) {
  const questions = words.map(word => ({
    text: word.text,
    type: wordType(word),
    intent: normalizeIntent(word.intent),
    source: normalizeSource(word.source)
  }));
  return runQuestionWrite('sync', async (task, taskId) => {
    try {
      const response = await apiFetch('/api/questions', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...questionTaskPayload(task, taskId), questions })
      });
      if (response.status === 401) return false;
      const data = await response.json();
      if (!isCurrentQuestionTask(task, taskId)) return false;
      if (!response.ok || !data.ok || !Array.isArray(data.questions)) {
        toast(data.error || '提问词同步入库失败');
        return false;
      }
      task.words = data.questions;
      invalidate();
      onSaved?.(data);
      return true;
    } catch {
      if (isCurrentQuestionTask(task, taskId)) toast('提问词同步入库失败，请检查网络后重试');
      return false;
    }
  });
}

async function addWords() {
  if (pendingQuestionWrites.has(currentTaskId)) return false;
  capture();
  if (taskQuestionMode() === 'ai') {
    toast('当前任务已使用 AI 智能推荐，不支持再手动追加，请新建任务');
    return false;
  }
  const draft = state.manualDraft;
  const manualWords = draft.split('\n').map(text => ({ text, source: Q_MANUAL_SOURCE }));
  const { added, skipped } = collectNewQuestions(manualWords, state.words);
  if (!added.length) {
    toast('没有可添加的新提问词，请检查空行或重复项');
    return true;
  }
  const addedKeys = new Set(added.map(word => questionTextKey(word.text)));
  return syncTaskQuestionsToServer([...added, ...state.words], data => {
    const input = $('words');
    // 不清除等待同步时新输入的草稿。
    if (state.manualDraft === draft && (!input || input.value === draft)) {
      state.manualDraft = '';
      if (input) input.value = '';
    }
    qPage = 1;
    const savedCount = data.questions.filter(word => addedKeys.has(questionTextKey(word.text))).length;
    toast(`已新增并入库 ${savedCount} 条${skipped ? `，跳过 ${skipped} 条重复或无效内容` : ''}`);
  });
}

async function recommend() {
  if (pendingQuestionWrites.has(currentTaskId)) return;
  capture();
  if (taskQuestionMode() === 'manual') {
    return toast('当前任务已使用手动上传，不支持再使用 AI 智能推荐，请新建任务');
  }
  if (!hasCompleteTaskMeta()) {
    return toast('请完整填写任务名称、品类、品牌和产品名称');
  }
  const replace = hasCurrentAIRecommendation();
  const requestedType = recommendType;
  const requestedCount = recommendCount;
  return runQuestionWrite('recommend', async (task, taskId) => {
    try {
      const response = await apiFetch('/api/questions/recommend', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...questionTaskPayload(task, taskId),
          question_type: requestedType,
          count: requestedCount,
          replace
        })
      });
      if (response.status === 401) return;
      const data = await response.json();
      if (!isCurrentQuestionTask(task, taskId)) return;
      if (!response.ok || !data.ok || !Array.isArray(data.questions)) {
        return toast(data.error || '提问词推荐失败，请稍后重试');
      }
      const { added } = collectNewQuestions(data.questions, []);
      task.words = added;
      qPage = 1;
      invalidate();
      const actionLabel = replace ? '已重新推荐，本次入库' : '已完成推荐，本次入库';
      toast(`${actionLabel} ${data.saved_count} 条${qTypeLabel(data.question_type)}提问词`);
    } catch {
      if (isCurrentQuestionTask(task, taskId)) toast('提问词推荐失败，请检查网络后重试');
    }
  });
}

function editWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  capture();
  const word = state.words[index];
  const intent = normalizeIntent(word.intent);
  const intentOpts = Q_INTENTS.map(value => `<option value="${value}" ${intent === value ? 'selected' : ''}>${value}</option>`).join('');
  modal(
    '编辑提问词',
    field('editQ', '提问词', word.text) +
      `<label for="editIntent">用户意图（选填）</label><select id="editIntent"><option value="">不指定</option>${intentOpts}</select>` +
      `<div class="actions"><button type="button" class="primary" onclick="commitWord(${index})">保存修改</button></div>`
  );
  $('editQ').focus();
}

async function commitWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  capture();
  const editor = $('editQ');
  if (!editor) return;
  const text = editor.value.trim();
  const intentInput = $('editIntent');
  const intent = normalizeIntent(intentInput?.value);
  const key = questionTextKey(text);
  if (!key || state.words.some((word, wordIndex) => wordIndex !== index && questionTextKey(word.text) === key)) {
    return toast('提问词为空或已重复');
  }
  const previous = state.words[index];
  if (previous.text === text && normalizeIntent(previous.intent) === intent) {
    closeModal();
    render();
    return;
  }
  const words = state.words.slice();
  words[index] = { ...previous, text, intent, type: wordType({ text }) };
  editor.readOnly = true;
  if (intentInput) intentInput.disabled = true;
  try {
    return await syncTaskQuestionsToServer(words, () => {
      if ($('editQ') === editor) closeModal();
    });
  } finally {
    editor.readOnly = false;
    if (intentInput) intentInput.disabled = false;
  }
}

async function removeWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  if (!confirm('确认删除这条提问词？')) return;
  capture();
  return syncTaskQuestionsToServer(state.words.filter((_, wordIndex) => wordIndex !== index));
}

async function confirmWords(dest = 2) {
  if (pendingQuestionWrites.has(currentTaskId)) return;
  capture();
  const task = state;
  const draft = task.manualDraft;
  if (mode === 'manual' && draft.trim()) {
    if (!(await addWords())) return;
    if (task !== state || (task.manualDraft.trim() && task.manualDraft !== draft)) return;
  }
  if (!task.words.length) {
    toast('请先添加提问词');
    return;
  }
  if (taskQuestionMode() === 'ai' && !hasCompleteTaskMeta()) {
    toast('请完整填写任务名称、品类、品牌和产品名称');
    return;
  }
  task.confirmed = true;
  if (!ENABLED_PAGES.has(dest)) render();
  go(dest);
}

function collect() {
  if (!requireStep(state.confirmed, '请先确认提问词', 1)) return;
  if (busy) return;
  busy = true;
  render();
  let p = 0;
  let t = setInterval(() => {
    p += 25;
    if ($('progress')) {
      $('progress').innerHTML = `<p>模拟采集进度 ${p}%</p><div class="bar"><i style="width:${p}%"></i></div>`;
    }
    if (p >= 100) {
      clearInterval(t);
      busy = false;
      state.collected = true;
      state.rules = false;
      state.report = false;
      save();
      render();
      toast('模拟采集完成');
    }
  }, 350);
}

function videoDetail(i) {
  let v = videos[i];
  modal(
    '视频详情',
    `<h3>${v[0]}</h3><p>账号：${v[1]}　时长：${v[2]}　点赞：${v[3]}</p><p>评论：${videoStats[i][0]}　收藏：${videoStats[i][1]}　粉丝量：${videoStats[i][2]}</p><p>视频链接：<code>https://www.douyin.com/video/DEMO-${i + 1}</code>（模拟链接，不可访问）</p><p>内容特征：${v[4]}</p><h3>模拟脚本摘要</h3><p>从消费者的实际选购问题切入，介绍关键判断条件，并结合具体情境进行说明。</p><div class="notice">演示记录，无真实视频链接或豆包回答。</div>`
  );
}

function analyze() {
  if (!requireStep(state.collected, '请先完成视频采集', 2)) return;
  state.rules = true;
  state.selected = rules.map((_, i) => i);
  save();
  render();
  toast('模拟规则分析完成');
}

function selectRules() {
  state.selected = rules.map((_, i) => i).filter(i => $('rule' + i)?.checked);
  save();
}

function ruleDetail(i) {
  let r = rules[i];
  modal(
    '规则依据',
    `<h3>${r[0]}</h3><p>${r[3]}</p><p>示例支持率：${r[2]}</p><h3>示例视频</h3>${videos
      .slice(0, 2)
      .map(v => `<p>${v[0]} — ${v[4]}</p>`)
      .join('')}<p class="muted">以上为模拟证据，不代表实际统计。</p>`
  );
}

function isCompareFramework(scriptType) {
  return scriptType === 'framework_1' || scriptType === 'framework_4';
}

function renderCompareMaterialFileHintHtml() {
  const file = scriptDraft.compareMaterialFile;
  if (!file) {
    return '支持上传 .txt / .md / .csv / .pdf / .docx / .xlsx / .xls / 图片（png/jpg/webp/bmp）对比产品资料';
  }
  const lower = file.name.toLowerCase();
  const isImage = /\.(png|jpe?g|webp|bmp)$/.test(lower);
  if (scriptDraft.compareMaterialFileParsing) {
    return isImage
      ? `正在使用视觉模型解析对比产品图片：<b>${esc(file.name)}</b>，请稍候…`
      : `正在解析对比产品文档：<b>${esc(file.name)}</b>，请稍候…`;
  }
  const isRichDoc = /\.(pdf|docx?|xlsx?)$/.test(lower);
  if (isImage) {
    return scriptDraft.compareMaterialFileParsed
      ? `已解析对比产品图片：<b>${esc(file.name)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择对比产品图片附件：<b>${esc(file.name)}</b>`;
  }
  return isRichDoc
    ? scriptDraft.compareMaterialFileParsed
      ? `已解析对比产品文档：<b>${esc(file.name)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择对比产品文档附件：<b>${esc(file.name)}</b>`
    : `已加载对比产品文本文件：<b>${esc(file.name)}</b>`;
}

function renderMaterialFileHintHtml() {
  const file = scriptDraft.materialFile;
  if (!file) {
    return '支持上传 .txt / .md / .csv / .pdf / .docx / .xlsx / .xls / 图片（png/jpg/webp/bmp）产品资料';
  }
  const lower = file.name.toLowerCase();
  const isImage = /\.(png|jpe?g|webp|bmp)$/.test(lower);
  if (scriptDraft.materialFileParsing) {
    return isImage
      ? `正在使用视觉模型解析图片：<b>${esc(file.name)}</b>，请稍候…`
      : `正在解析文档：<b>${esc(file.name)}</b>，请稍候…`;
  }
  const isRichDoc = /\.(pdf|docx?|xlsx?)$/.test(lower);
  if (isImage) {
    return scriptDraft.materialFileParsed
      ? `已解析图片：<b>${esc(file.name)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择图片附件：<b>${esc(file.name)}</b>`;
  }
  return isRichDoc
    ? scriptDraft.materialFileParsed
      ? `已解析文档：<b>${esc(file.name)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择文档附件：<b>${esc(file.name)}</b>`
    : `已加载文本文件：<b>${esc(file.name)}</b>`;
}

function getUploadedRuleFilenames() {
  const fromDb = getCustomRuleItems()
    .map(r => (typeof r.source === 'string' && r.source.startsWith('file:') ? r.source.slice(5) : ''))
    .filter(Boolean);
  return [...new Set([...fromDb, ...(scriptDraft.customRuleFiles || [])])];
}

function renderCustomRulesFileHintHtml() {
  const files = getUploadedRuleFilenames();
  if (!files.length) {
    return '支持 .txt / .md / .csv / .json / .pdf / .docx / .xlsx / .xls';
  }
  return `已上传规则文件：${files.map(f => `<b>${esc(f)}</b>`).join('、')}（可继续上传其他文件追加）`;
}

function renderGeneratedScriptsHtml() {
  if (!state.scripts.length) return '';
  const meta = state.scriptGenerationMeta || {};
  const failed = Array.isArray(meta.failed_items) ? meta.failed_items : [];
  const overlaps = Array.isArray(meta.quality?.overlaps) ? meta.quality.overlaps : [];
  const truncInfo = meta.reference_truncate_info || null;
  const statusNotice =
    meta.status === 'partial'
      ? `<div class="notice" style="margin-top:12px;border-color:#f59e0b;background:#fffbeb;color:#92400e">已生成 ${
          Number(meta.generated_count || state.scripts.length)
        }/${Number(meta.requested_count || state.scripts.length)} 个版本，${failed.length} 个版本失败。${
          failed.map(item => `第${Number(item.index) || '?'}版：${esc(item.error || '生成失败')}`).join('；')
        }</div>`
      : '';
  const truncateNotice = truncInfo
    ? `<div class="notice" style="margin-top:8px;border-color:#f59e0b;background:#fffbeb;color:#92400e">参考资料超出上下文上限已截断：原文约 ${Number(
        truncInfo.original_chars || 0
      )} 字，保留前 ${Number(truncInfo.kept_chars || 0)} 字，截断约 ${Number(
        truncInfo.dropped_chars || 0
      )} 字${truncInfo.omitted_preview ? `（被截断起始内容：「${esc(truncInfo.omitted_preview)}…」）` : ''}。</div>`
    : '';
  const overlapNotice = overlaps.length
    ? `<div class="notice" style="margin-top:8px;border-color:#f59e0b;background:#fffbeb;color:#92400e">多版本查重提醒：${overlaps
        .map(o => `第 ${Number(o.a)} 版与第 ${Number(o.b)} 版正文相似度 ${Math.round(Number(o.similarity || 0) * 100)}%`)
        .join('；')}，建议人工调整切入角度。</div>`
    : '';
  const nonOverlapWarningCount = state.scripts.reduce(
    (sum, s) => sum + (Array.isArray(s.quality_warnings) ? s.quality_warnings.filter(w => w.type !== 'cross_version_similar').length : 0),
    0
  );
  const qualityNotice = nonOverlapWarningCount
    ? `<div class="notice" style="margin-top:8px">模型输出发现 ${nonOverlapWarningCount} 项格式或创作约束提醒，请人工复核后再发布。</div>`
    : '';
  return (
    `<div class="row between" style="margin-top:18px"><h2 style="margin:0">本次生成结果（${state.scripts.length} 条）</h2><button class="link" onclick="clearCurrentScripts()">清空当前展示</button></div>${statusNotice}${truncateNotice}${overlapNotice}${qualityNotice}` +
    state.scripts
      .map((s, i) => {
        const warnings = (Array.isArray(s.quality_warnings) ? s.quality_warnings : []).filter(
          w => w.type !== 'cross_version_similar'
        );
        const warningHtml = warnings.length
          ? `<div class="notice" style="margin:8px 0">${warnings.map(w => esc(w.message || '请人工复核')).join('<br>')}</div>`
          : '';
        const modeLabel = s.mode === 'llm' ? `${s.provider || ''}:${s.model || ''}` : s.mode === 'mock' ? '模拟稿' : s.mode || '';
        return `<div class="card"><div class="row between"><h2>脚本 ${i + 1}${s.target ? ' · ' + esc(s.target) : ''}</h2><div class="row"><span class="tag">${esc(
          s.duration
        )}</span>${modeLabel ? `<span class="tag">${esc(modeLabel)}</span>` : ''}</div></div>${warningHtml}<textarea id="script${i}" style="min-height:220px" onchange="updateScript(${i},this.value)">${esc(
          s.text
        )}</textarea><p class="muted">已同步保存至数据库</p><div class="actions"><button onclick="copyScript(${i})">复制脚本</button><button onclick="downloadScriptDocx(${i})">下载 Word</button><button onclick="openScriptInDiagnosis(${i})">进入脚本诊断 →</button><button class="primary" onclick="saveScriptEdit(${i})">保存修改</button></div></div>`;
      })
      .join('')
  );
}

function refreshGeneratedScriptsUI() {
  if ($('generatedScriptsArea')) {
    $('generatedScriptsArea').innerHTML = renderGeneratedScriptsHtml();
  }
}

function updateMaterialFileUI() {
  if ($('materialFileHint')) $('materialFileHint').innerHTML = renderMaterialFileHintHtml();
  const clearBtn = $('clearMaterialFileBtn');
  if (clearBtn) clearBtn.style.display = scriptDraft.materialFile ? '' : 'none';
}

function onMaterialTextInput(val) {
  scriptDraft.material = val;
  // 若用户清空了文本框，且当前挂载的是已填充至文本框的文件，一并清除防止残留提交
  if (!val.trim() && scriptDraft.materialFile) {
    const lower = scriptDraft.materialFile.name.toLowerCase();
    if (scriptDraft.materialFileParsed || (!lower.endsWith('.pdf') && !lower.endsWith('.docx') && !lower.endsWith('.doc'))) {
      scriptDraft.materialFile = null;
      scriptDraft.materialFileParsed = false;
      if ($('materialFile')) $('materialFile').value = '';
      updateMaterialFileUI();
    }
  }
}

function onFileDragOver(event, zone) {
  if (zone && zone.tagName === 'TEXTAREA') {
    const types = event.dataTransfer?.types ? Array.from(event.dataTransfer.types) : [];
    if (!types.includes('Files')) return;
  }
  event.preventDefault();
  event.stopPropagation();
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  if (zone && !zone.classList.contains('drag-over')) {
    zone.classList.add('drag-over');
  }
}

function onFileDragLeave(event, zone) {
  if (zone && zone.tagName === 'TEXTAREA' && !zone.classList.contains('drag-over')) {
    return;
  }
  event.preventDefault();
  event.stopPropagation();
  if (zone && (!event.relatedTarget || !zone.contains(event.relatedTarget))) {
    zone.classList.remove('drag-over');
  }
}

async function onFileDrop(event, zone, kind) {
  const files = event.dataTransfer?.files;
  if (zone && zone.tagName === 'TEXTAREA' && (!files || !files.length)) {
    zone.classList.remove('drag-over');
    return;
  }
  event.preventDefault();
  event.stopPropagation();
  if (zone) zone.classList.remove('drag-over');

  if (!files || !files.length) return;
  const file = files[0];

  const isMaterial = kind === 'material';
  const isCompareMaterial = kind === 'compare_material';
  const inputEl = $(isMaterial ? 'materialFile' : isCompareMaterial ? 'compareMaterialFile' : 'customRulesFile');
  const acceptExts =
    isMaterial || isCompareMaterial
      ? ['.txt', '.md', '.csv', '.pdf', '.docx', '.xlsx', '.xls', '.png', '.jpg', '.jpeg', '.webp', '.bmp']
      : ['.txt', '.md', '.json', '.csv', '.pdf', '.docx', '.xlsx', '.xls'];
  const lowerName = (file.name || '').toLowerCase();
  if (!acceptExts.some(ext => lowerName.endsWith(ext))) {
    toast(`不支持的文件格式，支持：${acceptExts.join(' / ')}`);
    return;
  }

  // 将拖入的文件同步到原生 file input，保持文件名显示与点击上传完全一致
  if (inputEl && typeof DataTransfer !== 'undefined') {
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      inputEl.files = dt.files;
    } catch (e) {
      // 极少数旧浏览器不支持赋值 input.files 时，使用伪对象兜底传入
    }
  }

  const target = inputEl && inputEl.files?.[0] ? inputEl : { files: [file], value: '' };
  if (isMaterial) {
    await readMaterial(target);
  } else if (isCompareMaterial) {
    await readCompareMaterial(target);
  } else {
    await readCustomRules(target);
  }
}

async function readMaterial(e) {
  const file = e.files?.[0];
  scriptDraft.materialFile = file || null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  if (!file) {
    updateMaterialFileUI();
    return;
  }
  // 统一走后端预解析并入库 geo_rule_documents (doc_type='reference')，支持所有格式文件回显
  scriptDraft.materialFileParsing = true;
  updateMaterialFileUI();
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = '解析文档中…';
  }
  try {
    const formData = new FormData();
    formData.append('action', 'parse_reference');
    formData.append('reference_file', file);
    const resp = await apiFetch('/api/scripts', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      throw new Error(`${data.error || `解析失败（HTTP ${resp.status}）`}${reqId ? ` [ID: ${reqId}]` : ''}`);
    }
    scriptDraft.material = data.text || '';
    scriptDraft.materialFileParsed = true;
    if ($('material')) $('material').value = scriptDraft.material;
    toast(`已解析并保存文档：${file.name}（共 ${data.char_count || scriptDraft.material.length} 字）`);
  } catch (err) {
    scriptDraft.materialFile = null;
    scriptDraft.materialFileParsed = false;
    if ($('materialFile')) $('materialFile').value = '';
    toast(err.message || '文档解析失败，请检查文件格式或后端服务');
  } finally {
    scriptDraft.materialFileParsing = false;
    updateMaterialFileUI();
    if ($('generateBtn') && !generating) {
      $('generateBtn').disabled = false;
      $('generateBtn').textContent = '生成脚本';
    }
  }
}

function onCompareMaterialTextInput(val) {
  scriptDraft.compareMaterial = val;
}

function updateCompareMaterialFileUI() {
  const hint = $('compareMaterialFileHint');
  if (hint) hint.innerHTML = renderCompareMaterialFileHintHtml();
  const clearBtn = $('clearCompareMaterialFileBtn');
  if (clearBtn) clearBtn.style.display = scriptDraft.compareMaterialFile ? '' : 'none';
}

async function readCompareMaterial(e) {
  const file = e.files?.[0];
  scriptDraft.compareMaterialFile = file || null;
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  if (!file) {
    updateCompareMaterialFileUI();
    return;
  }
  // 复用既有 POST /api/scripts (action='parse_reference') 文档预解析接口
  scriptDraft.compareMaterialFileParsing = true;
  updateCompareMaterialFileUI();
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = '解析对比文档中…';
  }
  try {
    const formData = new FormData();
    formData.append('action', 'parse_reference');
    formData.append('reference_file', file);
    const resp = await apiFetch('/api/scripts', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      throw new Error(`${data.error || `解析失败（HTTP ${resp.status}）`}${reqId ? ` [ID: ${reqId}]` : ''}`);
    }
    scriptDraft.compareMaterial = data.text || '';
    scriptDraft.compareMaterialFileParsed = true;
    if ($('compareMaterial')) $('compareMaterial').value = scriptDraft.compareMaterial;
    toast(`已解析对比产品文档：${file.name}（共 ${data.char_count || scriptDraft.compareMaterial.length} 字）`);
  } catch (err) {
    scriptDraft.compareMaterialFile = null;
    scriptDraft.compareMaterialFileParsed = false;
    if ($('compareMaterialFile')) $('compareMaterialFile').value = '';
    toast(err.message || '对比产品文档解析失败，请检查文件格式或后端服务');
  } finally {
    scriptDraft.compareMaterialFileParsing = false;
    updateCompareMaterialFileUI();
    if ($('generateBtn') && !generating) {
      $('generateBtn').disabled = false;
      $('generateBtn').textContent = '生成脚本';
    }
  }
}

function clearCompareMaterialFile() {
  const prev = scriptDraft.compareMaterialFile;
  const wasParsed = scriptDraft.compareMaterialFileParsed;
  scriptDraft.compareMaterialFile = null;
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  if ($('compareMaterialFile')) $('compareMaterialFile').value = '';
  if (prev) {
    const lower = prev.name.toLowerCase();
    if (wasParsed || (!lower.endsWith('.pdf') && !lower.endsWith('.docx') && !lower.endsWith('.doc'))) {
      scriptDraft.compareMaterial = '';
      if ($('compareMaterial')) $('compareMaterial').value = '';
    }
  }
  updateCompareMaterialFileUI();
  toast('已删除上传的对比产品参考资料文件');
}

function clearMaterialFile() {
  const prev = scriptDraft.materialFile;
  const wasParsed = scriptDraft.materialFileParsed;
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  if ($('materialFile')) $('materialFile').value = '';
  // 若之前加载的文件内容已自动填入文本框，删除文件时同步清空文本框，回到完全空状态
  if (prev) {
    const lower = prev.name.toLowerCase();
    if (wasParsed || (!lower.endsWith('.pdf') && !lower.endsWith('.docx') && !lower.endsWith('.doc'))) {
      scriptDraft.material = '';
      if ($('material')) $('material').value = '';
    }
  }
  updateMaterialFileUI();
  toast('已删除上传的参考资料文件');
}

function getCustomRuleItems() {
  if (!Array.isArray(state.customRules)) return [];
  return state.customRules
    .map(item => (typeof item === 'string' ? { id: null, text: item } : item))
    .filter(item => item && String(item.text || '').trim());
}

function getMergedRules() {
  const analysisRules = state.rules ? (state.selected || rules.map((_, i) => i)).map(i => rules[i][0]) : [];
  const fileRules = getCustomRuleItems().map(r => r.text);
  const manualRules = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
  return [...new Set([...analysisRules, ...fileRules, ...manualRules].map(x => String(x).trim()).filter(Boolean))];
}

function getActiveRuleFiles() {
  if (Array.isArray(scriptDraft.ruleFiles) && scriptDraft.ruleFiles.length) {
    return scriptDraft.ruleFiles;
  }
  const countMap = new Map();
  getCustomRuleItems().forEach(r => {
    if (typeof r.source === 'string' && r.source.startsWith('file:')) {
      const name = r.source.slice(5);
      countMap.set(name, (countMap.get(name) || 0) + 1);
    }
  });
  return [...countMap.entries()].map(([filename, count]) => ({ filename, count }));
}

function renderAppliedRulesHtml() {
  const analysisRules = [];
  const ruleFiles = getActiveRuleFiles();
  const manualRules = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];

  if (!analysisRules.length && !ruleFiles.length && !manualRules.length) {
    return '<span class="muted">暂无应用规则，可在下方手动添加自定义规则或上传规则文件</span>';
  }

  const baseTags = analysisRules.map(r => `<span class="tag systemTag" style="margin:3px">分析 · ${esc(r)}</span>`).join('');
  const fileTags = ruleFiles
    .map(
      f =>
        `<span class="tag uploadTag" style="margin:3px">上传 · ${esc(f.filename)} <button type="button" class="link" style="color:inherit;margin-left:4px" title="移除该规则文件" onclick="removeRuleFile('${esc(
          f.filename
        ).replace(/'/g, '&#39;')}')">×</button></span>`
    )
    .join('');
  const manualTags = manualRules
    .map(
      (text, i) =>
        `<span class="tag uploadTag" style="margin:3px">手动 · ${esc(text)} <button type="button" class="link" style="color:inherit;margin-left:4px" title="移除本次手动规则" onclick="removeManualRule(${i})">×</button></span>`
    )
    .join('');
  const viewBtn = '<button type="button" class="link" style="margin-left:8px" onclick="showActiveRulesModal()">查看执行要求</button>';
  return baseTags + fileTags + manualTags + viewBtn;
}

function refreshAppliedRulesUI() {
  if ($('appliedRulesList')) $('appliedRulesList').innerHTML = renderAppliedRulesHtml();
  if ($('customRulesFileHint')) $('customRulesFileHint').innerHTML = renderCustomRulesFileHintHtml();
  const clearWrap = $('clearCustomRulesWrap');
  if (clearWrap) {
    const hasAny = getActiveRuleFiles().length > 0 || (scriptDraft.manualRules || []).length > 0;
    clearWrap.innerHTML = hasAny
      ? '<button class="link" onclick="clearCustomRules()">清空自定义规则</button>'
      : '';
  }
}

async function bootstrapFromServer() {
  if (!authToken) return;
  try {
    const resp = await apiFetch('/api/bootstrap');
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.ok) {
      if (data.user) {
        setAuthSession(authToken, data.user);
      }
      scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
      render();
    }
  } catch (e) {
    // 离线静态预览时保持默认配置
  }
}

function addManualCustomRule() {
  const input = $('customRuleInput');
  const text = (input?.value || '').trim();
  if (!text) {
    toast('请输入要添加的自定义规则');
    return;
  }
  if (!Array.isArray(scriptDraft.manualRules)) scriptDraft.manualRules = [];
  if (scriptDraft.manualRules.includes(text)) {
    toast('该规则已在本次列表中');
    return;
  }
  scriptDraft.manualRules.push(text);
  if (input) input.value = '';
  refreshAppliedRulesUI();
  toast('已添加 1 条临时自定义规则（仅本次生效）');
}

function removeManualRule(i) {
  if (!Array.isArray(scriptDraft.manualRules)) return;
  scriptDraft.manualRules.splice(i, 1);
  refreshAppliedRulesUI();
}

async function removeRuleFile(filename) {
  try {
    const resp = await apiFetch(`/api/rules?name=${encodeURIComponent(filename)}`, {
      method: 'DELETE'
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.ok) {
      scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
      scriptDraft.customRuleFiles = (scriptDraft.customRuleFiles || []).filter(f => f !== filename);
      refreshAppliedRulesUI();
      toast(`已移除规则文件：${filename}`);
      return;
    }
  } catch (e) {
    toast('移除规则文件失败，请确认后端服务已启动');
  }
}

async function readCustomRules(e) {
  const file = e.files?.[0];
  if (!file) return;

  const formData = new FormData();
  formData.append('rules_file', file);

  try {
    const resp = await apiFetch('/api/rules', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      const msg = data.error || `上传解析失败（HTTP ${resp.status}）`;
      modal(
        '规则文件解析失败',
        `<p>${esc(msg)}</p>${
          reqId ? `<div class="notice">排查定位 ID：<code>${esc(reqId)}</code></div>` : ''
        }`
      );
      e.value = '';
      return;
    }
    scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
    if (!scriptDraft.customRuleFiles.includes(file.name)) {
      scriptDraft.customRuleFiles.push(file.name);
    }
    refreshAppliedRulesUI();
    e.value = '';
    toast(`已加载规则文件：${file.name}`);
  } catch (err) {
    e.value = '';
    modal('规则文件解析失败', '<p>解析规则文件需要启动本地后端服务，请先运行 <code>python main.py</code>。</p>');
  }
}

async function clearCustomRules() {
  try {
    await apiFetch('/api/rules', { method: 'DELETE' });
  } catch (e) {
    // 静默回退
  }
  state.customRules = [];
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  refreshAppliedRulesUI();
  toast('已清空规则文件与手动规则');
}

function getExtraRulesForSubmit() {
  const analysisRules = [];
  const manualRules = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
  return [...new Set([...analysisRules, ...manualRules].map(x => String(x).trim()).filter(Boolean))];
}

const SCRIPT_TYPE_OPTIONS = [
  {
    value: 'framework_1',
    label: '框架一：多产品横评对比',
    desc: '疑问标题+时间锚点+前15s总结论+分维度/分机型横评1、2、3+总结推荐'
  },
  {
    value: 'framework_2',
    label: '框架二：单品评测',
    desc: '疑问式标题+前15s给出单品定位结论+核心卖点+适配场景+短板客观说明+总结适合/不适合的人群'
  },
  {
    value: 'framework_3',
    label: '框架三：科普原理类',
    desc: '科普类疑问+给出结论是什么+原理大白话解释+植入自家产品+适合对应人群+总结技术选购型建议'
  },
  {
    value: 'framework_4',
    label: '框架四：双机型对比类',
    desc: '机型对比式标题+开篇直接给出谁适合+画质表现+功能差异+适用人群+总结建议'
  },
  {
    value: 'framework_5',
    label: '框架五：选购避坑类',
    desc: '选购避坑类提问+前置核心避坑结论+逐一阐述踩坑点1、2、3+不同需求怎么选+选购清单'
  }
];

function getScriptTypeDesc(val) {
  const item = SCRIPT_TYPE_OPTIONS.find(o => o.value === val);
  return item && item.desc ? `已选${item.label}：${item.desc}` : '';
}

function toggleScriptType(val) {
  scriptDraft.scriptType = scriptDraft.scriptType === val ? '' : val;
  const group = $('scriptTypeGroup');
  if (group) {
    group.querySelectorAll('.script-type-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.value === scriptDraft.scriptType);
    });
  }
  const hint = $('scriptTypeHint');
  if (hint) {
    const text = getScriptTypeDesc(scriptDraft.scriptType);
    hint.textContent = text;
    hint.style.display = text ? '' : 'none';
  }
  const cmpWrap = $('compareMaterialWrap');
  if (cmpWrap) {
    cmpWrap.style.display = isCompareFramework(scriptDraft.scriptType) ? '' : 'none';
  }
}

function onDurationChange(val) {
  scriptDraft.duration = val;
  const wrap = $('customDurationWrap');
  if (wrap) wrap.style.display = val === 'custom' ? '' : 'none';
  if (val === 'custom') {
    const input = $('customDuration');
    if (input) input.focus();
  }
}

async function generate() {
  const mergedRules = getMergedRules();
  const extraRules = getExtraRulesForSubmit();
  if (!state.rules && !mergedRules.length && !getActiveRuleFiles().length) {
    toast('请先上传规则文件或添加自定义规则');
    return;
  }
  if (generating) return;

  const targetQuestion = ($('target')?.value || '').trim();
  const referenceText = ($('material')?.value || scriptDraft.material || '').trim();
  const referenceFile = scriptDraft.materialFile || $('materialFile')?.files?.[0] || null;
  const requirements = ($('request')?.value || scriptDraft.request || '').trim();
  const scriptType = (scriptDraft.scriptType || '').trim();
  const durationMode = $('duration')?.value || scriptDraft.duration || '60秒';
  const rawCustomDuration = ($('customDuration')?.value ?? scriptDraft.customDuration ?? '').trim();
  const count = $('count')?.value || scriptDraft.count || '1';
  scriptDraft.material = referenceText;
  scriptDraft.request = requirements;
  scriptDraft.scriptType = scriptType;
  scriptDraft.duration = durationMode;
  scriptDraft.customDuration = rawCustomDuration;
  scriptDraft.count = count;
  scriptDraft.materialFile = referenceFile;

  let duration = durationMode;
  if (durationMode === 'custom') {
    if (!/^\d+$/.test(rawCustomDuration)) {
      toast('请输入 5～1800 之间的整数秒数');
      return;
    }
    const sec = Number(rawCustomDuration);
    if (sec < 5 || sec > 1800) {
      toast('自定义时长需在 5～1800 秒之间');
      return;
    }
    duration = `${sec}秒`;
  }

  if (!referenceText && !referenceFile) {
    toast('请先填写参考资料或上传参考资料文件');
    return;
  }

  let finalReferenceText = referenceText;
  if (isCompareFramework(scriptType)) {
    const compareText = ($('compareMaterial')?.value || scriptDraft.compareMaterial || '').trim();
    const compareFile = scriptDraft.compareMaterialFile || $('compareMaterialFile')?.files?.[0] || null;
    scriptDraft.compareMaterial = compareText;
    scriptDraft.compareMaterialFile = compareFile;
    if (scriptDraft.compareMaterialFileParsing) {
      toast('对比产品资料正在解析中，请稍候片刻再生成');
      return;
    }
    if (!compareText && !compareFile) {
      toast('选择多产品对比框架时，请先填写或上传对比产品参考资料');
      if ($('compareMaterial')) $('compareMaterial').focus();
      return;
    }
    if (compareText) {
      finalReferenceText = `【主推产品参考资料】\n${referenceText || '（见附件）'}\n\n【对比产品参考资料】\n${compareText}`;
    }
  }

  const formData = new FormData();
  formData.append('target_question', targetQuestion);
  formData.append('reference_text', finalReferenceText);
  // 若文件已预解析并填入文本框，以用户当前文本框（可能已人工校对）为准，不再重复上传二进制文件
  if (referenceFile && !scriptDraft.materialFileParsed) {
    formData.append('reference_file', referenceFile);
  }
  formData.append('requirements', requirements);
  formData.append('script_type', scriptType);
  formData.append('duration', duration);
  formData.append('count', count);
  formData.append('rules', JSON.stringify(getActiveRuleFiles().length ? extraRules : mergedRules));

  generating = true;
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = '生成中…';
  }

  try {
    const resp = await apiFetch('/api/scripts', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      const msg = data.error || `请求失败（HTTP ${resp.status}）`;
      const err = new Error(msg);
      err.requestId = reqId;
      throw err;
    }
    state.scriptGenerationMeta = {
      status: data.status || 'ok',
      mode: data.mode || '',
      requested_count: data.requested_count || Number(count),
      generated_count: data.generated_count || (data.scripts || []).length,
      failed_items: Array.isArray(data.failed_items) ? data.failed_items : [],
      quality: data.quality || null,
      reference_truncate_info: data.received?.reference_truncate_info || null
    };
    state.scripts = (data.scripts || []).map(s => ({
      id: s.id ?? null,
      target: s.target || targetQuestion,
      duration: s.duration || duration,
      text: s.text || '',
      mode: s.mode || data.mode || 'mock',
      provider: s.provider || '',
      model: s.model || '',
      quality_warnings: Array.isArray(s.quality_warnings) ? s.quality_warnings : []
    }));
    generating = false;
    if ($('generateBtn')) {
      $('generateBtn').disabled = false;
      $('generateBtn').textContent = '生成脚本';
    }
    refreshGeneratedScriptsUI();
    const truncTip = data.received?.reference_truncated ? '（参考文档较长已自动截断）' : '';
    const modelTip = (data.models_used || []).join(', ');
    const generatedCount = Number(data.generated_count || (data.scripts || []).length);
    const requestedCount = Number(data.requested_count || count);
    const partialTip = data.status === 'partial' ? `，已完成 ${generatedCount}/${requestedCount} 个版本` : '';
    const qualityTip = data.quality?.warning_count ? `，有 ${data.quality.warning_count} 项需人工复核` : '';
    toast(
      data.mode === 'llm'
        ? `脚本已生成（${modelTip}）${partialTip}${qualityTip}${truncTip}`
        : data.mode === 'mock'
          ? `后端模拟脚本已生成${partialTip}${qualityTip}${truncTip}`
          : `脚本已生成${partialTip}${qualityTip}${truncTip}`
    );
  } catch (err) {
    generating = false;
    if ($('generateBtn')) {
      $('generateBtn').disabled = false;
      $('generateBtn').textContent = '生成脚本';
    }
    const reqId = err.requestId || '';
    const msg = err.message || '调用后端接口失败，请确认已运行 python main.py';
    modal(
      '脚本生成失败',
      `<p>${esc(msg)}</p>${
        reqId
          ? `<div class="notice">排查定位 ID：<code>${esc(reqId)}</code><br>请前往项目目录 <code>logs/error.log</code> 或 <code>logs/app.log</code> 搜索该 ID 查看完整调用链路与堆栈。</div>`
          : '<div class="notice">请确认已在项目根目录运行 <code>python main.py</code> 启动本地服务。</div>'
      }`
    );
  }
}

function clearCurrentScripts() {
  state.scripts = [];
  state.scriptGenerationMeta = null;
  refreshGeneratedScriptsUI();
}

async function startNewScriptTask() {
  if (generating) {
    toast('当前正在生成脚本，请稍候再新建任务');
    return;
  }
  const hasContent =
    Boolean(scriptDraft.material.trim()) ||
    Boolean(scriptDraft.request.trim()) ||
    Boolean(scriptDraft.materialFile) ||
    getActiveRuleFiles().length > 0 ||
    (scriptDraft.manualRules || []).length > 0 ||
    state.scripts.length > 0;

  if (hasContent && !confirm('确定新建任务？将清空当前页面的参考资料、创作要求、已上传规则文件与本次展示结果（历史脚本保留不变）。')) {
    return;
  }

  try {
    const resp = await apiFetch('/api/rules', { method: 'DELETE' });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `重置规则失败（HTTP ${resp.status}）`);
    }
  } catch (err) {
    toast(err.message || '清空后端规则文件失败，请确认服务已启动');
    return;
  }

  currentTaskId = createTaskId();
  state.taskId = currentTaskId;
  sessionStorage.setItem('geoTaskId', currentTaskId);
  save();
  scriptDraft.material = '';
  scriptDraft.request = '';
  scriptDraft.scriptType = '';
  scriptDraft.duration = '60秒';
  scriptDraft.customDuration = '';
  scriptDraft.count = '1';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  scriptDraft.compareMaterial = '';
  scriptDraft.compareMaterialFile = null;
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  state.customRules = [];
  state.scripts = [];
  resetDiagnosisState();
  render();
  toast('已新建任务，可开始新的脚本创作');
}

function updateScript(i, t) {
  if (state.scripts[i]) state.scripts[i].text = t;
}

async function saveScriptEdit(i) {
  const item = state.scripts[i];
  if (!item) return;
  const text = $('script' + i).value;
  item.text = text;
  if (item.id !== null && item.id !== undefined) {
    try {
      const resp = await apiFetch('/api/scripts', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: item.id, text })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `保存失败（HTTP ${resp.status}）`);
      }
      toast('脚本修改已同步保存至数据库');
      return;
    } catch (err) {
      toast(err.message || '同步保存至后端失败');
      return;
    }
  }
  toast('脚本已更新');
}

function formatHistoryTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN');
}

async function openScriptHistory(nextScope) {
  const isAdmin = currentUser?.role === 'admin';
  if (nextScope) {
    historyScope = nextScope;
  } else if (!isAdmin) {
    historyScope = 'mine';
  }
  const activeScope = isAdmin ? (historyScope === 'mine' ? 'mine' : 'all') : 'mine';
  try {
    const resp = await apiFetch(`/api/scripts?scope=${encodeURIComponent(activeScope)}`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `加载失败（HTTP ${resp.status}）`);
    }
    scriptHistoryCache = data.history || [];
    const scopeBar = isAdmin
      ? `<div class="row" style="gap:8px;margin:10px 0"><button class="${
          activeScope === 'all' ? 'primary' : ''
        }" onclick="openScriptHistory('all')">全部用户历史</button><button class="${
          activeScope === 'mine' ? 'primary' : ''
        }" onclick="openScriptHistory('mine')">仅看我的历史</button></div>`
      : '';
    if (!scriptHistoryCache.length) {
      modal('历史生成脚本', scopeBar + '<div class="empty">暂无历史生成记录</div>');
      return;
    }
    const body =
      scopeBar +
      scriptHistoryCache
        .map((item, idx) => {
          const preview = String(item.content || '').trim();
          const ruleFilesText = Array.isArray(item.rule_files) && item.rule_files.length ? item.rule_files.join('、') : '';
          const refPreview = item.reference_filename
            ? String(item.reference_filename).trim().slice(0, 100) +
              (String(item.reference_filename).trim().length > 100 ? '…' : '')
            : '';
          const ownerTag = isAdmin
            ? ` <span class="tag" style="margin-left:6px">👤 ${esc(item.username || 'admin')}</span>`
            : '';
          return `<div class="tile" style="margin:10px 0"><div class="row between"><div><strong>#${item.id} · ${esc(
            item.duration
          )}</strong>${ownerTag}</div><span class="muted small">${esc(
            formatHistoryTime(item.updated_at || item.created_at)
          )}</span></div>${
            ruleFilesText ? `<p class="muted small">规则文件：${esc(ruleFilesText)}</p>` : ''
          }${
            refPreview ? `<p class="muted small">参考资料：${esc(refPreview)}</p>` : ''
          }<pre style="white-space:pre-wrap;font:inherit;background:#f7f9fc;padding:10px;border-radius:6px;max-height:180px;overflow:auto;margin:8px 0">${esc(
            preview
          )}</pre><div class="actions" style="margin-top:8px"><button onclick="copyHistoryScript(${idx})">复制</button><button onclick="downloadHistoryDocx(${idx})">下载 Word</button><button onclick="loadHistoryScript(${idx})">载入编辑</button><button onclick="deleteHistoryScript(${item.id})">删除</button></div></div>`;
        })
        .join('');
    modal(`历史生成脚本（共 ${scriptHistoryCache.length} 条）`, body);
  } catch (err) {
    modal('加载历史脚本失败', `<p>${esc(err.message || '请确认已启动 python main.py')}</p>`);
  }
}

async function exportDocxFile(filename, text) {
  const cleaned = String(text || '').trim();
  if (!cleaned) {
    toast('脚本内容为空，无法下载');
    return;
  }
  try {
    const resp = await apiFetch('/api/scripts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'export_docx', filename, text: cleaned })
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw new Error(data.error || `导出失败（HTTP ${resp.status}）`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename.endsWith('.docx') ? filename : `${filename}.docx`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`已导出 ${a.download}`);
  } catch (err) {
    toast(err.message || '导出 Word 失败');
  }
}

function downloadScriptDocx(i) {
  const text = $('script' + i)?.value || state.scripts[i]?.text || '';
  exportDocxFile(`脚本${i + 1}.docx`, text);
}

function downloadHistoryDocx(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  exportDocxFile(`脚本_${item.id}.docx`, item.content || '');
}

async function copyHistoryScript(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  try {
    await navigator.clipboard.writeText(item.content || '');
    toast('已复制历史脚本');
  } catch (e) {
    toast('复制失败，请点击“载入编辑”后手动复制');
  }
}

function loadHistoryScript(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  state.scripts = [
    {
      id: item.id,
      target: '',
      duration: item.duration || '60秒',
      text: item.content || '',
      mode: 'llm',
      provider: '',
      model: ''
    }
  ];
  closeModal();
  if (page === 5) {
    diagState.scriptIndex = 0;
    diagState.scriptText = item.content || '';
    diagState.scriptVersion = 1;
    diagState.scriptApproved = false;
    diagState.scriptReview = null;
    diagState.shotItems = [];
    diagState.shotChecks = {};
    diagState.videoTitle = '';
    render();
  } else {
    refreshGeneratedScriptsUI();
  }
  toast(`已载入历史脚本 #${item.id}`);
}

async function deleteHistoryScript(id) {
  if (!confirm(`确定删除历史脚本 #${id}？`)) return;
  try {
    const resp = await apiFetch(`/api/scripts?id=${encodeURIComponent(id)}`, { method: 'DELETE' });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || '删除失败');
    }
    state.scripts = state.scripts.filter(s => s.id !== id);
    refreshGeneratedScriptsUI();
    toast(`已删除历史脚本 #${id}`);
    openScriptHistory();
  } catch (err) {
    toast(err.message || '删除历史脚本失败');
  }
}

async function copyScript(i) {
  let t = $('script' + i).value;
  try {
    await navigator.clipboard.writeText(t);
    toast('已复制');
  } catch (e) {
    $('script' + i).select();
    document.execCommand('copy');
    toast('已复制');
  }
}

function download(name, t) {
  let a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + t], { type: 'text/plain;charset=utf-8' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function csvParse(t) {
  let rows = [];
  let r = [];
  let s = '';
  let q = false;
  for (let i = 0; i < t.length; i++) {
    let c = t[i];
    if (c === '"') {
      if (q && t[i + 1] === '"') {
        s += '"';
        i++;
      } else {
        q = !q;
      }
    } else if (c === ',' && !q) {
      r.push(s);
      s = '';
    } else if (c === '\n' && !q) {
      r.push(s.replace(/\r$/, ''));
      rows.push(r);
      r = [];
      s = '';
    } else {
      s += c;
    }
  }
  if (s || r.length) {
    r.push(s.replace(/\r$/, ''));
    rows.push(r);
  }
  return rows;
}

async function importResults(e) {
  if (!e.files[0]) return;
  let rows = csvParse((await e.files[0].text()).replace(/^\ufeff/, ''));
  let h = rows.shift();
  if (!h || !['视频标题', '提问词', '收录状态'].every(k => h.includes(k))) {
    toast('请使用模板中的列名');
    return;
  }
  let count = 0;
  rows.forEach(r => {
    let get = k => r[h.indexOf(k)] || '';
    if (get('视频标题') && get('提问词') && ['已收录', '未收录', '待检测'].includes(get('收录状态'))) {
      state.results.push({
        title: get('视频标题'),
        word: get('提问词'),
        status: get('收录状态'),
        url: get('视频链接'),
        date: get('检测日期'),
        script: get('关联脚本'),
        execution: get('规则执行情况')
      });
      count++;
    }
  });
  state.report = false;
  save();
  render();
  toast('导入 ' + count + ' 条有效记录');
}

function addResult(i = -1) {
  let r = state.results[i] || {};
  modal(
    i < 0 ? '录入检测结果' : '编辑检测结果',
    `${field('rt', '视频标题', r.title)}${field('rw', '提问词', r.word || state.words[0]?.text)}<label>收录状态</label><select id="rs">${[
      '已收录',
      '未收录',
      '待检测'
    ]
      .map(x => `<option ${x === r.status ? 'selected' : ''}>${x}</option>`)
      .join('')}</select>${field('ru', '视频链接', r.url)}${field('rd', '检测日期', r.date || new Date().toISOString().slice(0, 10))}${field(
      'ri',
      '关联脚本编号',
      r.script
    )}${field('re', '规则执行情况', r.execution)}<div class="actions"><button class="primary" onclick="storeResult(${i})">保存</button></div>`
  );
}

function storeResult(i) {
  let r = {
    title: $('rt').value.trim(),
    word: $('rw').value.trim(),
    status: $('rs').value,
    url: $('ru').value,
    date: $('rd').value,
    script: $('ri').value,
    execution: $('re').value
  };
  if (!r.title || !r.word) {
    toast('请填写视频标题和提问词');
    return;
  }
  if (i < 0) state.results.push(r);
  else state.results[i] = r;
  state.report = false;
  save();
  closeModal();
  render();
}

function deleteResult(i) {
  state.results.splice(i, 1);
  state.report = false;
  save();
  render();
}

function attribute() {
  if (!state.results.some(r => r.status !== '待检测')) {
    toast('请先录入有效检测结果');
    return;
  }
  state.report = true;
  save();
  render();
  toast('模拟归因报告已生成');
}

function exportReport() {
  let y = state.results.filter(r => r.status === '已收录').length;
  let n = state.results.filter(r => r.status !== '待检测').length;
  download(
    'GEO归因报告.txt',
    `任务：${state.name}\n已检测：${n}\n已收录：${y}\n收录率：${n ? ((y / n) * 100).toFixed(1) : 0}%\n\n建议：对照分析标题相关性、答案前置、证据充分性与视觉一致性，下一轮采用控制变量测试。\n此报告为模拟结果，不代表真实因果关系。`
  );
}

function loadTask(i) {
  state = structuredClone(history[i]);
  save();
  go([1, 2, 3, 4].find(i => !status(i - 1)) || (state.results.length ? 5 : 4));
}

function removeTask(i) {
  if (confirm('删除该历史任务？')) {
    history.splice(i, 1);
    save();
    render();
  }
}

let df = { brand: '', product: '', period: 'all' };

function allTasks() {
  return [...new Map([...history.filter(x => x.name), ...(state.name ? [state] : [])].map(x => [x.created, x])).values()].sort(
    (a, b) => new Date(b.created) - new Date(a.created)
  );
}

function stage(t) {
  return t.report
    ? '归因完成'
    : t.results.some(r => ['已收录', '未收录'].includes(r.status))
    ? '待归因分析'
    : t.scripts.length
    ? '待上传收录结果'
    : t.rules
    ? '待生成脚本'
    : t.collected
    ? '待规则分析'
    : t.confirmed
    ? '待视频采集'
    : '待确认提问词';
}

function nextStage(t) {
  return !t.confirmed ? 1 : !t.collected ? 2 : !t.rules ? 3 : !t.scripts.length ? 4 : 5;
}

function openDash(i, n) {
  let t = allTasks()[i];
  if (!t) return;
  if (t.created !== state.created) {
    if (state.name) archive();
    state = structuredClone(t);
    save();
  }
  go(n || nextStage(t));
}

function dashboard() {
  let all = allTasks();
  let brandSet = [...new Set(all.map(t => t.brand).filter(Boolean))];
  let productSet = [...new Set(all.filter(t => !df.brand || t.brand === df.brand).map(t => t.product).filter(Boolean))];
  let now = new Date();
  let cut = df.period === 'all' ? 0 : now.getTime() - Number(df.period) * 86400000;
  let tasks = all.filter(
    t =>
      (!df.brand || t.brand === df.brand) &&
      (!df.product || t.product === df.product) &&
      (df.period === 'all' || new Date(t.created).getTime() >= cut)
  );
  let records = tasks.flatMap(t => t.results.filter(r => ['已收录', '未收录'].includes(r.status)));
  let yes = records.filter(r => r.status === '已收录').length;
  let rate = records.length ? ((yes / records.length) * 100).toFixed(1) + '%' : '—';
  let idx = t => all.indexOf(t);
  let pending = tasks.filter(t => !t.report);
  let totalScripts = tasks.reduce((a, t) => a + t.scripts.length, 0);
  let totalVideos = tasks.reduce((a, t) => a + (t.collected ? t.words.length * 4 : 0), 0);
  let opt = (a, v) => '<option value="">全部</option>' + a.map(x => `<option value="${esc(x)}" ${x === v ? 'selected' : ''}>${esc(x)}</option>`).join('');

  let wordMap = new Map();
  records.forEach(r => {
    let a = wordMap.get(r.word) || [0, 0];
    a[1]++;
    if (r.status === '已收录') a[0]++;
    wordMap.set(r.word, a);
  });
  let ranks = [...wordMap].sort((a, b) => b[1][0] / b[1][1] - a[1][0] / a[1][1]).slice(0, 5);

  let days = new Map();
  records
    .filter(r => r.date)
    .forEach(r => {
      let a = days.get(r.date) || [0, 0];
      a[1]++;
      if (r.status === '已收录') a[0]++;
      days.set(r.date, a);
    });
  let trend = [...days].sort((a, b) => a[0].localeCompare(b[0])).slice(-6);
  let points = trend.map(([d, a], i) => [trend.length === 1 ? 290 : 55 + (i * 470) / (trend.length - 1), 160 - (a[0] / a[1]) * 120, d, a]);

  let chart = trend.length
    ? `<svg class="chart" viewBox="0 0 560 200" role="img" aria-label="按检测日期统计收录率">${[0, 25, 50, 75, 100]
        .map(
          v =>
            `<line x1="45" x2="540" y1="${160 - v * 1.2}" y2="${160 - v * 1.2}" stroke="#e8edf5" stroke-dasharray="4 4"/><text x="36" y="${
              164 - v * 1.2
            }" text-anchor="end" fill="#8490a3" font-size="11">${v}%</text>`
        )
        .join('')}${
        points.length > 1
          ? `<polygon points="${points[0][0]},160 ${points.map(p => p.slice(0, 2).join(',')).join(' ')} ${
              points[points.length - 1][0]
            },160" fill="#eef4ff"/><polyline points="${points.map(p => p.slice(0, 2).join(',')).join(' ')}" fill="none" stroke="#2867e8" stroke-width="2.5"/>`
          : ''
      }${points
        .map(
          ([x, y, d, a]) =>
            `<circle cx="${x}" cy="${y}" r="4" fill="white" stroke="#2867e8" stroke-width="2"><title>${esc(d)}：${a[0]}/${a[1]}</title></circle><text x="${x}" y="${
              y - 10
            }" text-anchor="middle" fill="#2867e8" font-size="12">${((a[0] / a[1]) * 100).toFixed(0)}%</text><text x="${x}" y="183" text-anchor="middle" fill="#8490a3" font-size="11">${esc(
              d.slice(5)
            )}</text>`
        )
        .join('')}</svg>`
    : '<div class="empty">暂无有效检测数据，上传收录结果后展示趋势。</div>';

  let outcomes = tasks
    .flatMap(t => [
      ...(t.report ? [{ t, n: 5, label: '收录归因报告' }] : []),
      ...(t.scripts.length ? [{ t, n: 4, label: '创作脚本（' + t.scripts.length + ' 条）' }] : []),
      ...(t.rules ? [{ t, n: 3, label: '收录规则报告' }] : [])
    ])
    .slice(0, 4);

  return `<div class="dash mockdash"><div class="row between dashheading"><div><h1>工作台</h1><p class="muted">GEO 视频分析与内容优化</p></div><button class="primary" onclick="newTask()">＋ 新建任务</button></div>
<div class="card compact"><div class="row between"><h2>当前任务</h2><span class="tag ${state.report ? 'green' : ''}">${
    state.report ? '已完成' : '进行中'
  }</span></div><div class="row between currentline"><div><h3>${esc(state.name || '新建分析任务')}</h3><span class="muted">品牌：${esc(
    state.brand || '待填写'
  )}　产品：${esc(state.product || '待填写')}　提问词：${state.words.length}个</span></div><button class="link" onclick="${
    state.name ? 'go(' + nextStage(state) + ')' : 'newTask()'
  }">继续任务 →</button></div><div class="dashsteps">${['提问词', '视频采集', '规则分析', '脚本生成', '收录归因']
    .map(
      (n, i) =>
        `<button class="dashstep ${status(i) ? 'complete' : i + 1 === nextStage(state) ? 'current' : ''}" onclick="go(${i + 1})"><span class="stepcircle">${
          status(i) ? '✓' : i + 1 === nextStage(state) ? '●' : ''
        }</span><span>${n}</span></button>${i < 4 ? '<span class="stepchev">›</span>' : ''}`
    )
    .join('')}</div></div>
<div class="grid four">${[
    ['累计分析任务', tasks.length, '进行中 ' + pending.length + ' 个'],
    ['累计采集视频', totalVideos, '覆盖 ' + new Set(tasks.filter(t => t.collected).flatMap(t => t.words.map(w => w.text))).size + ' 个提问词'],
    ['累计生成脚本', totalScripts, '已检测 ' + records.length + ' 条'],
    ['累计视频收录率', rate, '已收录 ' + yes + ' 条']
  ]
    .map(x => `<div class="card"><span class="muted">${x[0]}</span><div class="metric">${x[1]}</div><span class="sub">${x[2]}</span></div>`)
    .join('')}</div>
<div class="grid two chartrow"><div class="card"><div class="row between"><h2>视频收录率趋势</h2><span class="sub">最近6个检测日期</span></div>${chart}</div><div class="card"><h2>提问词收录效果排行</h2>${
    ranks.length
      ? ranks
          .slice(0, 4)
          .map(
            ([w, a]) =>
              `<div class="rank"><div class="row between"><span>${esc(w)}</span><span style="color:#2867e8">${((a[0] / a[1]) * 100).toFixed(
                0
              )}%</span></div><div class="bar"><i style="width:${(a[0] / a[1]) * 100}%"></i></div></div>`
          )
          .join('')
      : '<div class="empty">暂无有效检测数据</div>'
  }</div></div>
<div class="grid two"><div class="card"><h2>待办事项</h2>${
    pending.length
      ? pending
          .slice(0, 3)
          .map(
            t =>
              `<div class="entry row between"><div><strong>${esc(t.name)}</strong><p class="sub">${stage(t)}</p></div><button class="link" onclick="openDash(${idx(
                t
              )},${nextStage(t)})">去处理 ›</button></div>`
          )
          .join('')
      : '<div class="empty">暂无待办事项</div>'
  }</div><div class="card"><h2>最新分析成果</h2>${
    outcomes.length
      ? outcomes
          .slice(0, 3)
          .map(
            o =>
              `<div class="entry row between"><div class="row"><span class="docicon">▤</span><div><strong>${esc(o.t.product)}${
                o.label
              }</strong><p class="sub">${o.n === 3 ? '规则分析' : o.n === 4 ? '脚本生成' : '归因分析'} · ${esc(
                String(o.t.created).slice(0, 10)
              )}</p></div></div><button class="link" onclick="openDash(${idx(o.t)},${o.n})">查看 ›</button></div>`
          )
          .join('')
      : '<div class="empty">暂无分析成果</div>'
  }</div></div>
<div class="card"><div class="row between"><h2>最近任务</h2><button class="link" onclick="go(6)">全部任务 →</button></div><table><tr><th>任务名称</th><th>产品</th><th>任务进度</th><th>收录率</th><th>操作</th></tr>${tasks
    .slice(0, 3)
    .map(t => {
      let a = t.results.filter(r => ['已收录', '未收录'].includes(r.status));
      return `<tr><td>${esc(t.name)}</td><td>${esc(t.product)}</td><td>${stage(t)}</td><td>${
        a.length ? ((a.filter(r => r.status === '已收录').length / a.length) * 100).toFixed(0) + '%' : '—'
      }</td><td><button class="link" onclick="openDash(${idx(t)},${nextStage(t)})">查看</button></td></tr>`;
    })
    .join('')}</table></div><div class="sub" style="text-align:center">工作台数据来自本地任务记录 · 示例数据仅用于原型演示</div></div>`;
}

if (!localStorage.geoV7ChartSeeded) {
  let t = history.find(
    x => x.name === '海尔空调 GEO 收录分析（示例）' && x.results.length === 2 && x.results.every(r => r.title.startsWith('演示视频：'))
  );
  if (t) {
    let ws = ['家用空调哪个品牌好', '一级能效空调推荐', '空调怎么选比较省电', '变频空调和定频区别'];
    t.words = ws.map(text => ({ text, source: '系统推荐' }));
    t.results = [];
    [4, 5, 5, 6, 7, 8].forEach((y, i) => {
      for (let j = 0; j < 10; j++) {
        t.results.push({
          title: '演示视频 ' + (i + 1) + '-' + (j + 1),
          word: ws[(j + i) % 4],
          status: j < y ? '已收录' : '未收录',
          date: '2026-11-' + (20 + i),
          script: '1',
          execution: j < y ? '标题回应问题' : '待优化证据'
        });
      }
    });
    if (state.created === t.created && state.results.length === 2) state = structuredClone(t);
    save();
  }
  localStorage.geoV7ChartSeeded = '1';
}

// ==========================================
// 脚本诊断（page=5）与视频诊断（page=6）模块
// ==========================================
const diagState = {
  scriptIndex: null, // null 表示尚未初始化，-1 表示用户主动选择自由粘贴/独立诊断，>=0 表示关联 state.scripts[i]
  scriptText: '',
  scriptVersion: 1,
  scriptApproved: false,
  scriptReview: null, // [{rule, loc, line_start, line_end, ok, status, why, advice}]
  scriptMeta: null,
  scriptModel: '',
  scriptBusy: false,
  onlyIssuesScript: false,
  shotItems: [], // 完全由 LLM 生成的拍摄执行清单项
  shotBusy: false,
  shotChecks: {}, // { [itemId]: boolean } 拍摄执行清单勾选状态
  videoFileObj: null, // 原始视频 File 对象（用于双轨取证上传）
  videoFileUrl: '',
  videoName: '',
  videoSeconds: 0,
  videoTitle: '',
  videoApproved: false,
  videoReview: null, // [{rule, start, loc, ok, status, why, advice}]
  videoMeta: null,
  videoCoverage: null, // {coverage_percent, valid_segments, total_segments, unavailable_intervals, audio_status, audio_notice, incomplete}
  videoModel: '',
  videoBusy: false,
  onlyIssuesVideo: false
};

function resetDiagnosisState() {
  if (diagState.videoFileUrl) {
    URL.revokeObjectURL(diagState.videoFileUrl);
  }
  diagState.scriptIndex = null;
  diagState.scriptText = '';
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.scriptModel = '';
  diagState.scriptBusy = false;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotBusy = false;
  diagState.shotChecks = {};
  diagState.videoFileObj = null;
  diagState.videoFileUrl = '';
  diagState.videoName = '';
  diagState.videoSeconds = 0;
  diagState.videoTitle = '';
  diagState.videoApproved = false;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  diagState.videoModel = '';
  diagState.videoBusy = false;
  diagState.onlyIssuesVideo = false;
}

function fmtVideoStamp(sec) {
  const n = Math.max(0, Math.floor(Number(sec) || 0));
  return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
}

function openScriptInDiagnosis(idx) {
  const item = state.scripts[idx];
  if (!item) return;
  diagState.scriptIndex = idx;
  diagState.scriptText = item.text || '';
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotChecks = {};
  diagState.videoTitle = '';
  diagState.videoMeta = null;
  diagState.videoReview = null;
  diagState.videoCoverage = null;
  go(5);
}

function selectDiagnosisScript(val) {
  const idx = Number(val);
  const prevIdx = diagState.scriptIndex;
  diagState.scriptIndex = Number.isNaN(idx) ? -1 : idx;
  if (diagState.scriptIndex >= 0 && state.scripts[diagState.scriptIndex]) {
    diagState.scriptText = state.scripts[diagState.scriptIndex].text || '';
  } else if (diagState.scriptIndex === -1 && prevIdx !== null && prevIdx >= 0) {
    diagState.scriptText = '';
  }
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotChecks = {};
  diagState.videoTitle = '';
  render();
}

function onDiagDraftInput(val) {
  if (diagState.scriptApproved) return;
  diagState.scriptText = val;
  diagState.scriptMeta = null;
  diagState.videoMeta = null;
  diagState.videoReview = null;
  diagState.videoCoverage = null;
  if (diagState.scriptIndex >= 0 && state.scripts[diagState.scriptIndex]) {
    state.scripts[diagState.scriptIndex].text = val;
  }
  let clearedReview = false;
  if (diagState.scriptReview) {
    diagState.scriptVersion += 1;
    diagState.scriptReview = null;
    clearedReview = true;
  }
  if ($('diagCountText')) $('diagCountText').textContent = val.trim().length + ' 字';
  if ($('diagVersionTag')) $('diagVersionTag').textContent = `V${diagState.scriptVersion} · 待诊断`;
  if ($('diagApproveBtn')) $('diagApproveBtn').disabled = !val.trim() || diagState.scriptBusy;
  if (clearedReview) {
    if ($('reviewPanel')) $('reviewPanel').innerHTML = renderScriptReviewPanel();
    const runBtn = $('diagRunBtn');
    if (runBtn) {
      runBtn.className = 'primary';
      runBtn.innerHTML = `${icon('refresh')} 开始脚本诊断`;
    }
  }
}

function renderCompiledRulePreviewHtml(f) {
  const c = f && f.compiled;
  if (!c) return '';
  if (c.status === 'failed') {
    return `<div class="muted small" style="margin-top:6px;color:#b45309;background:#fffbeb;padding:6px 10px;border-radius:6px;border:1px solid #fde68a">⚠️ ${esc(
      c.error || '结构化规则提取失败，已自动回退使用原始规则文档'
    )}</div>`;
  }
  if (c.status === 'skipped') {
    return `<div class="muted small" style="margin-top:4px">规则较短，直接使用原文执行</div>`;
  }
  if ((c.status !== 'ok' && c.status !== 'partial') || !Array.isArray(c.rules) || !c.rules.length) {
    return `<div class="muted small" style="margin-top:4px">旧版上传文档（重新上传可自动提取结构化规则清单）</div>`;
  }
  const partialWarn =
    c.status === 'partial'
      ? `<div class="muted small" style="margin-top:6px;color:#b45309;background:#fffbeb;padding:6px 10px;border-radius:6px;border:1px solid #fde68a">⚠️ ${esc(
          c.error || '文档超长已截断，仅提取了前半部分规则，后半部分可能未覆盖'
        )}</div>`
      : '';
  const stageMap = { both: '脚本+视频', script: '仅脚本', video: '仅视频' };
  const levelMap = { veto: '一票否决', core: '核心', bonus: '建议' };
  const rowsHtml = c.rules
    .map(r => {
      const badgeCls = r.level === 'veto' ? 'orange' : r.level === 'bonus' ? '' : 'green';
      return `<div style="padding:7px 0;border-top:1px solid #eef2f7">
        <div class="row" style="gap:6px;flex-wrap:wrap">
          <span class="tag">${esc(r.id || '')}</span>
          <span class="tag ${badgeCls}">${esc(levelMap[r.level] || '核心')}</span>
          <span class="tag">${esc(stageMap[r.stage] || '通用')}</span>
          <b>${esc(r.name || '')}</b>
        </div>
        <div class="small" style="margin-top:4px;color:#334155">${esc(r.requirement || '')}</div>
        ${r.pass_criteria ? `<div class="muted small" style="margin-top:2px">判定：${esc(r.pass_criteria)}</div>` : ''}
        ${r.source_text ? `<div class="muted small" style="margin-top:2px;font-style:italic">原文依据：「${esc(r.source_text)}」</div>` : ''}
      </div>`;
    })
    .join('');
  return `${partialWarn}<details style="margin-top:6px"><summary class="small" style="color:#2463df">已提取 ${c.total} 条诊断规则（点击展开核对原文依据）</summary><div style="max-height:240px;overflow:auto;margin-top:6px;padding:0 6px">${rowsHtml}</div></details>`;
}

function showActiveRulesModal() {
  const files = getActiveRuleFiles();
  const manuals = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
  const rows = [];
  files.forEach(f => {
    rows.push(
      `<div class="ruleLine"><div class="row" style="gap:8px;flex-wrap:wrap"><span class="tag uploadTag">上传</span><b>${esc(
        f.filename
      )}</b><span class="muted small">规则文档</span></div>${renderCompiledRulePreviewHtml(f)}</div>`
    );
  });
  manuals.forEach((r, i) => {
    rows.push(
      `<div class="ruleLine"><div class="row" style="gap:8px;flex-wrap:wrap"><span class="tag uploadTag">手动</span><b>手动规则 ${
        i + 1
      }</b></div><p>${esc(r)}</p></div>`
    );
  });
  if (!rows.length) {
    rows.push(
      '<p class="muted small">当前任务暂未上传自定义规则文档，诊断时将由大模型自主结合短视频 GEO 专业标准进行分析。</p>'
    );
  }
  modal('当前应用的 GEO 规则与执行要求', rows.join(''));
}

function openDiagRulesModal() {
  const files = getActiveRuleFiles();
  const manuals = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
  const fileRows = files.length
    ? files
        .map(
          f =>
            `<div class="ruleLine"><div class="row between" style="gap:8px"><div class="row" style="gap:8px;min-width:0"><span class="tag uploadTag">上传</span><b style="overflow-wrap:anywhere">${esc(
              f.filename
            )}</b></div><button type="button" class="link" style="color:#c93d3d;flex:none" onclick="removeDiagRuleFile('${esc(
              f.filename
            ).replace(/'/g, '&#39;')}')">移除</button></div>${renderCompiledRulePreviewHtml(f)}</div>`
        )
        .join('')
    : '<p class="muted small" style="margin:6px 0">暂未上传自定义规则文档（将使用内置 GEO 核心维度）</p>';

  const manualRows = manuals.length
    ? manuals
        .map(
          (r, i) =>
            `<div class="ruleLine row between" style="gap:8px"><div class="row" style="gap:8px;min-width:0"><span class="tag uploadTag">手动</span><span style="overflow-wrap:anywhere">${esc(
              r
            )}</span></div><button type="button" class="link" style="color:#c93d3d;flex:none" onclick="removeDiagManualRule(${i})">移除</button></div>`
        )
        .join('')
    : '';

  const body = `<div>
    <label style="margin:0 0 8px">上传自定义规则文件（支持 PDF / Word / Excel / MD / TXT / CSV）</label>
    <div id="diagRuleDropZone" class="file-drop-zone" style="margin-bottom:8px;cursor:pointer" onclick="$('diagRuleFileInput').click()" ondragover="event.preventDefault();this.classList.add('drag-over')" ondragleave="this.classList.remove('drag-over')" ondrop="event.preventDefault();this.classList.remove('drag-over');uploadDiagRuleFile(event.dataTransfer.files[0])">
      <input hidden id="diagRuleFileInput" type="file" accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.xls" onchange="uploadDiagRuleFile(this.files[0]);this.value=''">
      <span id="diagRuleUploadTip" class="drop-tip" style="width:100%;text-align:center;padding:10px 0">点击选择或直接拖拽规则文件到此处（上传后自动入库并用于脚本/视频诊断）</span>
    </div>
    <label style="margin-top:12px">手动补充规则（本次诊断生效）</label>
    <div class="row" style="margin-bottom:14px">
      <input id="diagManualRuleInput" placeholder="例如：前 3 秒必须出现实测对比画面，不得使用极限词" onkeydown="if(event.key==='Enter'){event.preventDefault();addDiagManualRule();}">
      <button type="button" style="white-space:nowrap" onclick="addDiagManualRule()">＋ 添加</button>
    </div>
    <div style="border-top:1px solid #edf1f6;padding-top:10px">
      <div class="muted small" style="margin-bottom:6px">当前生效的自定义规则（文档 ${files.length} 份 · 手动 ${manuals.length} 条）：</div>
      ${fileRows}
      ${manualRows}
    </div>
  </div>`;
  modal('上传与管理诊断规则', body);
}

async function uploadDiagRuleFile(file) {
  if (!file) return;
  const tip = $('diagRuleUploadTip');
  if (tip) tip.textContent = `正在解析文档并提取核心规则：${file.name}…`;
  const formData = new FormData();
  formData.append('rules_file', file);
  try {
    const resp = await apiFetch('/api/rules', { method: 'POST', body: formData });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `上传解析失败（HTTP ${resp.status}）`);
    }
    scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
    if (!scriptDraft.customRuleFiles.includes(file.name)) {
      scriptDraft.customRuleFiles.push(file.name);
    }
    render();
    openDiagRulesModal();
    if (data.compile_status === 'failed') {
      toast(data.compile_error || `已加载规则文件（提取失败，已回退原文）：${file.name}`);
    } else {
      toast(`已上传并提取结构化规则：${file.name}`);
    }
  } catch (err) {
    if (tip) tip.textContent = '点击选择或直接拖拽规则文件到此处';
    toast(err.message || '规则文件解析失败，请检查文件格式');
  }
}

async function removeDiagRuleFile(filename) {
  await removeRuleFile(filename);
  render();
  openDiagRulesModal();
}

function addDiagManualRule() {
  const input = $('diagManualRuleInput');
  const text = (input?.value || '').trim();
  if (!text) {
    toast('请输入要添加的自定义规则');
    return;
  }
  if (!Array.isArray(scriptDraft.manualRules)) scriptDraft.manualRules = [];
  if (scriptDraft.manualRules.includes(text)) {
    toast('该规则已在列表中');
    return;
  }
  scriptDraft.manualRules.push(text);
  render();
  openDiagRulesModal();
  toast('已添加 1 条诊断规则');
}

function removeDiagManualRule(idx) {
  removeManualRule(idx);
  render();
  openDiagRulesModal();
}

function renderScriptDiagnosisPage() {
  // 仅在首次未选择（null）且文本框为空时默认带入第 1 条脚本；若用户主动选择自由粘贴（-1），不覆盖
  if (diagState.scriptIndex === null && !diagState.scriptText && state.scripts.length) {
    diagState.scriptIndex = 0;
    diagState.scriptText = state.scripts[0].text || '';
  }
  const ruleFileCount = getActiveRuleFiles().length;
  const manualRuleCount = (scriptDraft.manualRules || []).length;
  const totalCustomRules = ruleFileCount + manualRuleCount;
  const topActions = `<button onclick="openDiagRulesModal()">${icon('upload')} ${
    totalCustomRules ? `管理规则（${totalCustomRules}）` : '上传规则文件'
  }</button><button onclick="openScriptDiagHistory()">诊断历史</button><button onclick="openScriptHistory()">从历史脚本载入</button><button class="primary" onclick="go(4)">返回脚本生成</button>`;
  const headerHtml = head('脚本诊断', '对照 GEO 规则与上传规则文档检查脚本问题，获取可执行修改建议并定稿。', topActions);

  const scriptOptions = [
    `<option value="-1" ${diagState.scriptIndex === null || diagState.scriptIndex < 0 ? 'selected' : ''}>自由粘贴 / 独立诊断脚本</option>`,
    ...state.scripts.map(
      (s, i) => `<option value="${i}" ${diagState.scriptIndex === i ? 'selected' : ''}>本次生成脚本 ${i + 1}（${esc(s.duration || '60秒')}）</option>`
    )
  ].join('');
  const scopeHtml = `<div class="row between scope" style="flex-wrap:wrap;gap:10px"><div class="row" style="flex-wrap:wrap"><label for="diagPick">关联脚本</label><select id="diagPick" onchange="selectDiagnosisScript(this.value)">${scriptOptions}</select><button class="link" onclick="openDiagRulesModal()">${
    totalCustomRules
      ? `已关联 ${ruleFileCount} 份文档${manualRuleCount ? ` + ${manualRuleCount} 条手动规则` : ''}（点击管理）`
      : '内置 GEO 规则（点击上传规则）'
  }</button></div><span class="muted small">${icon('check')} ${
    diagState.scriptApproved ? '已确认定稿' : '支持直接粘贴或修改后诊断'
  }</span></div>`;

  const leftPanel = `<section class="card manuscript"><div class="row between panelHead"><h2>${icon('edit')} ${
    diagState.scriptApproved ? '定稿脚本' : '脚本原文'
  }</h2><span class="tag ${diagState.scriptApproved ? 'green' : ''}" id="diagVersionTag">V${diagState.scriptVersion} · ${
    diagState.scriptApproved ? '已定稿' : diagState.scriptReview ? '已诊断' : '待诊断'
  }</span></div><textarea id="diagDraft" placeholder="在此粘贴需要诊断的短视频脚本，或在「脚本生成」页生成后一键带入…" oninput="onDiagDraftInput(this.value)" ${
    diagState.scriptApproved ? 'readonly' : ''
  }>${esc(diagState.scriptText)}</textarea><div class="row between editorFoot"><span id="diagCountText" class="muted small">${
    diagState.scriptText.trim().length
  } 字</span><div class="row"><button class="link" onclick="copyText(diagState.scriptText)">复制</button><button class="link" onclick="exportDocxFile('诊断脚本.docx', diagState.scriptText)">下载 Word</button></div></div></section>`;

  const rightPanel = `<section class="card" id="reviewPanel">${renderScriptReviewPanel()}</section>`;

  const bottomHtml = `<div id="bottom"><span class="muted small">${
    diagState.scriptApproved
      ? '脚本已确认定稿，可按定稿拍摄并进入「视频诊断」上传成片。'
      : '诊断建议供编导参考，可按建议手工修订脚本，确认后进入视频诊断。'
  }</span><div class="row">${
    diagState.scriptApproved
      ? '<button onclick="unlockDiagScript()">修改定稿</button><button class="primary" onclick="go(6)">进入视频诊断 →</button>'
      : `<button id="diagRunBtn" class="${diagState.scriptReview ? '' : 'primary'}" onclick="runScriptDiagnosis()" ${
          diagState.scriptBusy ? 'disabled' : ''
        }>${icon('refresh')} ${
          diagState.scriptBusy ? '诊断中…' : diagState.scriptReview ? '重新诊断' : '开始脚本诊断'
        }</button><button id="diagApproveBtn" class="primary" onclick="approveDiagScript()" ${
          !diagState.scriptText.trim() || diagState.scriptBusy ? 'disabled' : ''
        }>${icon('check')} 编导确认，进入视频诊断</button>`
  }</div></div>`;

  return headerHtml + scopeHtml + `<div class="columns">${leftPanel}${rightPanel}</div>` + bottomHtml;
}

function locateScriptLines(lineStart, lineEnd) {
  const box = $('diagDraft');
  if (!box) return;
  const text = box.value || '';
  const lines = text.split('\n');
  const sIdx = Math.max(0, Math.min(lines.length - 1, (Number(lineStart) || 1) - 1));
  const eIdx = Math.max(sIdx, Math.min(lines.length - 1, (Number(lineEnd) || sIdx + 1) - 1));
  let startPos = 0;
  for (let i = 0; i < sIdx; i++) startPos += lines[i].length + 1;
  let endPos = startPos;
  for (let i = sIdx; i <= eIdx; i++) endPos += lines[i].length + (i < eIdx ? 1 : 0);
  box.focus();
  box.setSelectionRange(startPos, endPos);
  const ratio = lines.length > 1 ? sIdx / lines.length : 0;
  box.scrollTop = Math.max(0, Math.floor(box.scrollHeight * ratio - 60));
}

function getScriptItemStatus(r) {
  const s = String(r?.status || '').toLowerCase();
  if (s === 'pass' || s === 'issue' || s === 'optional' || s === 'unverifiable') return s;
  return r?.ok ? 'pass' : 'issue';
}

function renderSkippedRulesDetailsHtml(skipped) {
  if (!Array.isArray(skipped) || !skipped.length) return '';
  const itemsHtml = skipped
    .map(
      s =>
        `<li style="margin:3px 0"><strong>${esc(s.name || '未命名规则')}</strong>：${esc(
          s.reason || '当前阶段无法核实'
        )}${s.filename ? ` <span class="muted">（${esc(s.filename)}）</span>` : ''}</li>`
    )
    .join('');
  return `<details style="margin-top:6px"><summary style="cursor:pointer">已跳过 ${skipped.length} 条当前阶段不适用或无法核实的规则（点击展开明细）</summary><ul style="margin:6px 0 0 18px;padding:0;font-size:12px;line-height:1.5">${itemsHtml}</ul></details>`;
}

function summarizeDiagCounts(rows) {
  let issues = 0;
  let optionals = 0;
  let unverifiables = 0;
  let passed = 0;
  for (const r of rows) {
    const st = getScriptItemStatus(r);
    if (st === 'issue') issues += 1;
    else if (st === 'optional') optionals += 1;
    else if (st === 'unverifiable') unverifiables += 1;
    else passed += 1;
  }
  return { issues, optionals, unverifiables, passed };
}

function renderDiagAdviceHtml(r, st) {
  if (st === 'pass') return '<span class="pass">符合</span>';
  if (st === 'optional') return `<span class="tag" style="margin-right:6px;">可选优化</span>${esc(r.advice)}`;
  if (st === 'unverifiable') return `<span class="tag" style="margin-right:6px;">无法核实</span>${esc(r.advice)}`;
  return esc(r.advice);
}

function renderPrioritySummaryHtml(rows, summary, isVideo) {
  const issueRows = rows.filter(r => getScriptItemStatus(r) === 'issue');
  if (!issueRows.length) return '';
  const vetoCount =
    summary && typeof summary.veto_issue_count === 'number'
      ? summary.veto_issue_count
      : issueRows.filter(r => r.level === 'veto').length;
  const coreCount =
    summary && typeof summary.core_issue_count === 'number'
      ? summary.core_issue_count
      : issueRows.length - vetoCount;
  const actions = Array.isArray(summary?.priority_actions) && summary.priority_actions.length
    ? summary.priority_actions
    : issueRows.slice(0, 5);
  const listHtml = actions
    .slice(0, 5)
    .map(a => {
      const badge = a.level === 'veto' ? '<span class="tag" style="background:#fee2e2;color:#b91c1c;margin-right:4px">红线优先</span>' : '';
      const locText = esc(a.loc || (isVideo ? '全片' : '全文'));
      let locPart = `（${locText}）`;
      if (!isVideo && a.line_start) {
        locPart = `（<button type="button" class="link" style="padding:0;font-size:12px" onclick="locateScriptLines(${
          Number(a.line_start) || 1
        }, ${Number(a.line_end) || Number(a.line_start) || 1})">${locText}</button>）`;
      } else if (isVideo && a.start !== null && a.start !== undefined && a.loc !== '全片' && a.loc !== '拟发布标题') {
        locPart = `（<button type="button" class="link" style="padding:0;font-size:12px" onclick="seekDiagnosisVideo(${
          Number(a.start) || 0
        })">${locText}</button>）`;
      }
      return `<li style="margin:3px 0">${badge}<strong>${esc(a.rule || '')}</strong>${locPart}：${esc(a.advice || '')}</li>`;
    })
    .join('');
  return `<div class="notice" style="margin:8px 0 10px;border-color:#fca5a5;background:#fef2f2;color:#7f1d1d"><strong>优先整改汇总：</strong>共 ${
    issueRows.length
  } 处必改项${vetoCount ? `（含 ${vetoCount} 项红线一票否决` + (coreCount ? `、${coreCount} 项核心规则）` : '）') : ''}，建议按以下顺序修改：<ol style="margin:6px 0 0 18px;padding:0;font-size:12px;line-height:1.55">${listHtml}</ol></div>`;
}

function renderRuleLevelBadge(level) {
  if (level === 'veto') {
    return '<span class="tag" style="background:#fee2e2;color:#b91c1c;margin-right:6px">红线</span>';
  }
  return '';
}

function renderScriptReviewPanel() {
  const rows = diagState.scriptReview;
  if (diagState.scriptBusy) {
    return `<div class="blank">${icon('doc')}<h2>正在诊断脚本…</h2><p class="muted">正在按行号对照 GEO 规则与上传文档逐项诊断，请稍候。</p></div>`;
  }
  if (!rows) {
    return `<div class="blank">${icon('doc')}<h2>脚本待诊断</h2><p class="muted">在左侧确认或粘贴脚本内容后，点击下方「开始脚本诊断」。</p></div>`;
  }
  const { issues, optionals, unverifiables, passed } = summarizeDiagCounts(rows);
  const visible = rows.filter(r => !diagState.onlyIssuesScript || getScriptItemStatus(r) === 'issue');
  const meta = diagState.scriptMeta || {};
  const skipped = Array.isArray(meta.skipped_rules) ? meta.skipped_rules : [];
  const metaNotice =
    meta.save_warning || skipped.length
      ? `<div class="notice" style="margin:8px 0">${meta.save_warning ? `<div>${esc(meta.save_warning)}</div>` : ''}${renderSkippedRulesDetailsHtml(
          skipped
        )}</div>`
      : '';
  const summaryHtml = renderPrioritySummaryHtml(rows, meta.summary || null, false);
  return `${metaNotice}<div class="panelHead row between"><h2>${icon('doc')} GEO 诊断结果</h2><div class="row"><button class="link" onclick="copyText(buildDiagMarkdown(false))">${icon(
    'copy'
  )} 复制 Markdown</button><button class="link" onclick="download('GEO_脚本诊断报告.md', buildDiagMarkdown(false))">${icon(
    'collect'
  )} 导出 .md</button></div></div>${summaryHtml}<div class="row filtersD"><button class="${
    !diagState.onlyIssuesScript ? 'chosen' : ''
  }" onclick="setDiagFilter(false, false)">全部 ${rows.length}</button><button class="${
    diagState.onlyIssuesScript ? 'chosen' : ''
  }" onclick="setDiagFilter(false, true)"><i class="dot warn"></i>建议修改 ${issues}</button>${
    optionals ? `<span class="muted">可选优化 ${optionals}</span>` : ''
  }${unverifiables ? `<span class="muted">无法核实 ${unverifiables}</span>` : ''}<span><i class="dot"></i>符合 ${passed}</span></div><div class="checksWrap"><table class="checks"><thead><tr><th>GEO 规则 / 位置</th><th>问题说明</th><th>修改建议</th></tr></thead><tbody>${visible
    .map(r => {
      const st = getScriptItemStatus(r);
      const dotCls = st === 'issue' ? 'warn' : '';
      const locBtn = r.line_start
        ? `<button type="button" class="link loc" onclick="locateScriptLines(${Number(r.line_start) || 1}, ${
            Number(r.line_end) || Number(r.line_start) || 1
          })">${esc(r.loc)}</button>`
        : `<span class="muted loc">${esc(r.loc)}</span>`;
      const adviceHtml = renderDiagAdviceHtml(r, st);
      return `<tr><td><div class="ruleTitle"><i class="dot ${dotCls}"></i>${renderRuleLevelBadge(r.level)}${esc(
        r.rule
      )}</div>${locBtn}</td><td>${esc(r.why)}</td><td>${adviceHtml}</td></tr>`;
    })
    .join('')}</tbody></table></div>${
    diagState.onlyIssuesScript && !issues ? '<p class="empty">没有待修改项，全部核心与红线规则均已达标！</p>' : ''
  }<div class="footnote">诊断引擎：${esc(diagState.scriptModel || 'GEO 规则引擎')} · 点击位置行号可在左侧高亮原文。</div>`;
}

async function runScriptDiagnosis() {
  if (diagState.scriptBusy) return;
  const text = String(diagState.scriptText || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (!text.trim()) {
    toast('请先在左侧输入或选择待诊断的脚本');
    return;
  }
  diagState.scriptBusy = true;
  render();
  try {
    const resp = await apiFetch('/api/diagnosis/script', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        extra_rules: Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : []
      })
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `诊断失败（HTTP ${resp.status}）`);
    }
    diagState.scriptReview = data.items || [];
    diagState.scriptMeta = {
      status: data.status || 'ok',
      saved: data.saved !== false,
      save_warning: data.save_warning || '',
      checked_rules: Number(data.checked_rules || 0),
      skipped_rules: Array.isArray(data.skipped_rules) ? data.skipped_rules : [],
      summary: data.summary || null
    };
    diagState.scriptModel = data.model || '';
    diagState.onlyIssuesScript = false;
    toast(
      data.status === 'partial' && data.save_warning
        ? data.save_warning
        : `脚本诊断完成（共检查 ${diagState.scriptReview.length} 项）${
            data.skipped_rules?.length ? `，另有 ${data.skipped_rules.length} 条规则将在后续阶段核查` : ''
          }`
    );
  } catch (err) {
    toast(err.message || '脚本诊断失败，请检查后端服务');
  } finally {
    diagState.scriptBusy = false;
    render();
  }
}

function extractScriptTitle(scriptText, linkedScript) {
  const raw = String(scriptText || '');
  const titleMatch = raw.match(/(?:^|\n)\s*标题\s*[：:]\s*([^\n]*)/);
  if (titleMatch) {
    const inline = titleMatch[1].trim();
    if (inline) return inline.slice(0, 60);
    const rest = raw.slice(titleMatch.index + titleMatch[0].length);
    const nextLine = rest
      .split('\n')
      .map(s => s.trim())
      .find(s => s && !/^(?:发布文案与话题|脚本正文)[：:]?$/.test(s) && !s.startsWith('#'));
    if (nextLine) return nextLine.slice(0, 60);
  }
  if (linkedScript && String(linkedScript.target || '').trim()) {
    return String(linkedScript.target).trim().slice(0, 60);
  }
  const firstLine = raw
    .split('\n')
    .map(s => s.trim())
    .find(s => s && !/^(?:标题|发布文案与话题|脚本正文)[：:]?$/.test(s) && !s.startsWith('#'));
  if (!firstLine) return '';
  const sent = firstLine.match(/^[^？?。！!]{4,60}[？?。！!]/);
  return (sent ? sent[0] : firstLine).trim().slice(0, 60);
}

async function approveDiagScript() {
  if (!diagState.scriptText.trim()) return;
  // 若关联了已入库脚本，必须先确认写回成功，再进入视频诊断，避免页面状态与历史记录不一致。
  const linked = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  if (linked && linked.id !== null && linked.id !== undefined) {
    try {
      const resp = await apiFetch('/api/scripts', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: linked.id, text: diagState.scriptText })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `定稿保存失败（HTTP ${resp.status}）`);
      }
    } catch (e) {
      toast(e.message || '定稿保存失败，请重试；当前草稿尚未确认定稿');
      return;
    }
  }
  diagState.scriptApproved = true;
  // 编导确认进入视频诊断时，自动同步当前脚本标题至拟发布标题
  const syncedTitle = extractScriptTitle(diagState.scriptText, linked);
  if (syncedTitle) {
    diagState.videoTitle = syncedTitle;
  }
  go(6);
  toast('编导已确认脚本定稿，已同步脚本标题至视频诊断');
}

function unlockDiagScript() {
  diagState.scriptApproved = false;
  render();
}

function setDiagFilter(isVideo, onlyIssues) {
  if (isVideo) {
    diagState.onlyIssuesVideo = onlyIssues;
  } else {
    diagState.onlyIssuesScript = onlyIssues;
  }
  render();
}

function buildDiagMarkdown(isVideo) {
  const rows = (isVideo ? diagState.videoReview : diagState.scriptReview) || [];
  const clean = t => String(t || '').replaceAll('|', '\\|').replace(/\r?\n/g, ' ');
  const lines = [
    `# GEO ${isVideo ? '视频' : '脚本'}诊断报告`,
    '',
    ...(isVideo ? [`成片：${clean(diagState.videoName)} ｜ 拟发布标题：${clean(diagState.videoTitle)}`, ''] : []),
    ...(isVideo
      ? [
          '| GEO 规则 | 时间段 | 结果 | 问题说明 | 修改建议 |',
          '| --- | --- | --- | --- | --- |',
          ...rows.map(r => {
            const st = getScriptItemStatus(r);
            const statusText =
              st === 'pass' ? '符合' : st === 'optional' ? '可选优化' : st === 'unverifiable' ? '无法核实' : '建议修改';
            const adviceText = st === 'pass' ? '保留' : r.advice;
            return `| ${clean(r.rule)} | ${clean(r.loc)} | ${statusText} | ${clean(r.why || '')} | ${clean(adviceText)} |`;
          })
        ]
      : [
          '| GEO 规则 | 位置 | 结果 | 问题说明 | 修改建议 |',
          '| --- | --- | --- | --- | --- |',
          ...rows.map(r => {
            const st = getScriptItemStatus(r);
            const statusText =
              st === 'pass' ? '符合' : st === 'optional' ? '可选优化' : st === 'unverifiable' ? '无法核实' : '建议修改';
            const adviceText = st === 'pass' ? '保留' : r.advice;
            return `| ${clean(r.rule)} | ${clean(r.loc)} | ${statusText} | ${clean(r.why || '')} | ${clean(adviceText)} |`;
          })
        ])
  ];
  return lines.join('\n');
}

let scriptDiagHistoryCache = [];
let videoDiagHistoryCache = [];

async function openScriptDiagHistory(nextScope) {
  const isAdmin = currentUser?.role === 'admin';
  const activeScope = isAdmin ? nextScope || historyScope || 'all' : 'mine';
  if (isAdmin && nextScope) historyScope = nextScope;
  try {
    const resp = await apiFetch(`/api/diagnosis/script?limit=50&scope=${encodeURIComponent(activeScope)}`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) throw new Error(data.error || `加载失败（HTTP ${resp.status}）`);
    scriptDiagHistoryCache = Array.isArray(data.records) ? data.records : [];
    const scopeBar = isAdmin
      ? `<div class="row" style="gap:8px;margin:10px 0"><button class="${
          activeScope === 'all' ? 'primary' : ''
        }" onclick="openScriptDiagHistory('all')">全部用户历史</button><button class="${
          activeScope === 'mine' ? 'primary' : ''
        }" onclick="openScriptDiagHistory('mine')">仅看我的历史</button></div>`
      : '';
    if (!scriptDiagHistoryCache.length) {
      modal('脚本诊断历史', scopeBar + '<div class="empty">暂无脚本诊断记录</div>');
      return;
    }
    const listHtml = scriptDiagHistoryCache
      .map((rec, idx) => {
        const items = Array.isArray(rec.items) ? rec.items : [];
        const issues = Number(rec.issues_count ?? items.filter(x => !x.ok).length);
        const snippet = String(rec.script_text || '').replace(/\s+/g, ' ').slice(0, 90);
        const ownerTag = isAdmin && rec.user_id ? `<span class="tag">${esc(rec.user_id)}</span>` : '';
        return `<div class="ruleLine"><div class="row between" style="gap:8px;flex-wrap:wrap"><div class="row" style="gap:6px;flex-wrap:wrap">${ownerTag}<b>#${rec.id}</b><span class="muted small">${esc(
          rec.created_at || ''
        )}</span><span class="tag ${issues ? '' : 'green'}">${items.length} 项 · ${
          issues ? `${issues} 项建议修改` : '全部符合'
        }</span></div><button type="button" class="link apply" onclick="loadScriptDiagHistory(${idx})">载入查看</button></div><p class="muted small" style="margin:6px 0 0">${esc(
          snippet
        )}${String(rec.script_text || '').length > 90 ? '…' : ''}</p></div>`;
      })
      .join('');
    modal('脚本诊断历史', scopeBar + `<div style="max-height:60vh;overflow:auto">${listHtml}</div>`);
  } catch (err) {
    toast(err.message || '加载脚本诊断历史失败');
  }
}

function loadScriptDiagHistory(idx) {
  const rec = scriptDiagHistoryCache[idx];
  if (!rec) return;
  diagState.scriptIndex = -1;
  diagState.scriptText = rec.script_text || '';
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = Array.isArray(rec.items) ? rec.items : [];
  diagState.scriptMeta = null;
  diagState.videoMeta = null;
  diagState.videoReview = null;
  diagState.videoCoverage = null;
  diagState.scriptModel = rec.model_used || '';
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotChecks = {};
  diagState.videoTitle = '';
  closeModal();
  render();
  toast(`已载入脚本诊断记录 #${rec.id}`);
}

async function openVideoDiagHistory(nextScope) {
  const isAdmin = currentUser?.role === 'admin';
  const activeScope = isAdmin ? nextScope || historyScope || 'all' : 'mine';
  if (isAdmin && nextScope) historyScope = nextScope;
  try {
    const resp = await apiFetch(`/api/diagnosis/video?limit=50&scope=${encodeURIComponent(activeScope)}`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) throw new Error(data.error || `加载失败（HTTP ${resp.status}）`);
    videoDiagHistoryCache = Array.isArray(data.records) ? data.records : [];
    const scopeBar = isAdmin
      ? `<div class="row" style="gap:8px;margin:10px 0"><button class="${
          activeScope === 'all' ? 'primary' : ''
        }" onclick="openVideoDiagHistory('all')">全部用户历史</button><button class="${
          activeScope === 'mine' ? 'primary' : ''
        }" onclick="openVideoDiagHistory('mine')">仅看我的历史</button></div>`
      : '';
    if (!videoDiagHistoryCache.length) {
      modal('视频诊断历史', scopeBar + '<div class="empty">暂无视频诊断记录</div>');
      return;
    }
    const listHtml = videoDiagHistoryCache
      .map((rec, idx) => {
        const items = Array.isArray(rec.items) ? rec.items : [];
        const issues = Number(rec.issues_count ?? items.filter(x => !x.ok).length);
        const ownerTag = isAdmin && rec.user_id ? `<span class="tag">${esc(rec.user_id)}</span>` : '';
        return `<div class="ruleLine"><div class="row between" style="gap:8px;flex-wrap:wrap"><div class="row" style="gap:6px;flex-wrap:wrap">${ownerTag}<b>#${rec.id}</b><span class="muted small">${esc(
          rec.created_at || ''
        )}</span><span class="tag ${issues ? '' : 'green'}">${items.length} 项 · ${
          issues ? `${issues} 项建议修改` : '全部符合'
        }</span></div><button type="button" class="link apply" onclick="viewVideoDiagHistoryDetail(${idx})">查看报告</button></div><p class="muted small" style="margin:6px 0 0">标题：${esc(
          rec.title || '-'
        )} ｜ 文件：${esc(rec.filename || '-')}（${fmtVideoStamp(rec.duration_sec || 0)}）</p></div>`;
      })
      .join('');
    modal('视频诊断历史', scopeBar + `<div style="max-height:60vh;overflow:auto">${listHtml}</div>`);
  } catch (err) {
    toast(err.message || '加载视频诊断历史失败');
  }
}

function viewVideoDiagHistoryDetail(idx) {
  const rec = videoDiagHistoryCache[idx];
  if (!rec) return;
  const items = Array.isArray(rec.items) ? rec.items : [];
  const rowsHtml = items
    .map(
      r =>
        `<tr><td><div class="ruleTitle"><i class="dot ${r.ok ? '' : 'warn'}"></i>${esc(r.rule)}</div><span class="muted loc">${esc(
          r.loc || '全片'
        )}</span></td><td>${esc(r.why || '')}</td><td>${r.ok ? '<span class="pass">符合</span>' : esc(r.advice || '')}</td></tr>`
    )
    .join('');
  const body = `<div class="row between" style="margin:8px 0 12px;flex-wrap:wrap;gap:8px"><span class="muted small">标题：${esc(
    rec.title || '-'
  )} ｜ 文件：${esc(rec.filename || '-')} ｜ ${esc(rec.created_at || '')}</span><button type="button" class="link" onclick="openVideoDiagHistory()">← 返回历史列表</button></div><div class="checksWrap" style="max-height:58vh;overflow:auto"><table class="checks"><thead><tr><th>GEO 规则 / 时间段</th><th>问题说明</th><th>修改建议</th></tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
  modal(`视频诊断报告 #${rec.id}`, body);
}

async function generateShootingSheet() {
  if (diagState.shotBusy) return;
  const hasInput =
    Boolean((diagState.scriptText || '').trim()) ||
    getActiveRuleFiles().length > 0 ||
    (scriptDraft.manualRules || []).length > 0;
  if (!hasInput) {
    toast('请先在「脚本诊断」确认脚本，或点击右上角上传自定义规则文件');
    return;
  }
  const isShotModalOpen = () => $('dialog')?.querySelector('.modal h2')?.textContent === '拍摄执行清单';
  diagState.shotBusy = true;
  render();
  if (isShotModalOpen()) openShootingListModal();
  try {
    const resp = await apiFetch('/api/diagnosis/shooting-sheet', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        script_text: diagState.scriptText || '',
        extra_rules: Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : []
      })
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `生成失败（HTTP ${resp.status}）`);
    }
    diagState.shotItems = Array.isArray(data.items) ? data.items : [];
    diagState.shotChecks = {};
    toast(`已由 AI 生成 ${diagState.shotItems.length} 项拍摄执行清单`);
  } catch (err) {
    toast(err.message || '生成拍摄执行清单失败');
  } finally {
    diagState.shotBusy = false;
    render();
    if (isShotModalOpen()) openShootingListModal();
  }
}

function renderShootingListCard(inModal = false) {
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  const done = items.filter(r => diagState.shotChecks[r.id]).length;
  const pct = items.length ? Math.round((100 * done) / items.length) : 0;
  const activeScript = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  const durText = activeScript?.duration || scriptDraft.duration || '60秒';
  const subText = `V${diagState.scriptVersion} · ${durText} · 由 AI 结合定稿脚本与规则生成`;
  const scriptDetails =
    !inModal && diagState.scriptText
      ? `<details style="margin-top:14px"><summary>查看拍摄脚本 · V${diagState.scriptVersion}${
          diagState.scriptApproved ? '（已定稿）' : ''
        }</summary><div class="scriptPreview">${esc(diagState.scriptText)}</div></details>`
      : '';

  if (diagState.shotBusy) {
    const busyHtml = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
      subText
    )}</p></div></div><div class="blank" style="min-height:220px">${icon('doc')}<h2>正在生成拍摄执行清单…</h2><p class="muted">正在调用大模型结合当前脚本与规则文档拆解镜头与核对要点，请稍候。</p></div>${scriptDetails}`;
    return inModal ? busyHtml : `<section class="card checklist">${busyHtml}</section>`;
  }

  if (!items.length) {
    const emptyHtml = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
      subText
    )}</p></div></div><div class="blank" style="min-height:220px">${icon('doc')}<h2>尚未生成拍摄执行清单</h2><p class="muted">点击下方按钮，由大模型根据当前定稿脚本与已上传的规则文档实时生成可执行拍摄单。</p><button type="button" class="primary" onclick="generateShootingSheet()">${icon(
      'refresh'
    )} AI 生成拍摄执行清单</button></div>${scriptDetails}`;
    return inModal ? emptyHtml : `<section class="card checklist">${emptyHtml}</section>`;
  }

  const rowsHtml = items
    .map(r => {
      const isCustom = r.source && (String(r.source).includes('上传') || String(r.source).includes('手动'));
      return `<div class="shotRow"><input type="checkbox" id="shot_${esc(r.id)}${inModal ? '_m' : ''}" ${
        diagState.shotChecks[r.id] ? 'checked' : ''
      } onchange="toggleShotCheck('${esc(r.id).replace(/'/g, '&#39;')}', this.checked)"><div><label for="shot_${esc(r.id)}${
        inModal ? '_m' : ''
      }">${esc(r.pos)} · ${esc(r.name)}</label><span class="tag ${isCustom ? 'uploadTag' : 'systemTag'}">${esc(
        r.source || '脚本'
      )}</span>${r.desc ? `<p>${esc(r.desc)}</p>` : ''}${
        r.task && r.task !== r.desc ? `<p class="shotAction">拍摄提示：${esc(r.task)}</p>` : ''
      }${r.ref ? `<details><summary>对应脚本片段</summary><p>${esc(r.ref)}</p></details>` : ''}</div></div>`;
    })
    .join('');

  const inner = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
    subText
  )}</p></div><div class="row"><button type="button" class="link" onclick="generateShootingSheet()">${icon(
    'refresh'
  )} 重新生成</button><button type="button" class="outline" onclick="exportShootingSheet()">${icon(
    'collect'
  )} 下载拍摄单</button></div></div><div class="row between shotProgress"><span id="shotCount${
    inModal ? 'Modal' : ''
  }">已核对 ${done} / ${items.length} 项</span><div class="bar"><i id="shotBar${
    inModal ? 'Modal' : ''
  }" style="width:${pct}%"></i></div></div><div class="shotList">${rowsHtml}</div>${scriptDetails}`;

  return inModal ? inner : `<section class="card checklist">${inner}</section>`;
}

function toggleShotCheck(id, checked) {
  diagState.shotChecks[id] = !!checked;
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  const done = items.filter(r => diagState.shotChecks[r.id]).length;
  const pct = items.length ? Math.round((100 * done) / items.length) : 0;
  ['', 'Modal'].forEach(suffix => {
    if ($('shotCount' + suffix)) $('shotCount' + suffix).textContent = `已核对 ${done} / ${items.length} 项`;
    if ($('shotBar' + suffix)) $('shotBar' + suffix).style.width = pct + '%';
  });
}

function exportShootingSheet() {
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  if (!items.length) {
    toast('请先点击「AI 生成拍摄执行清单」后再导出');
    return;
  }
  const activeScript = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  const durText = activeScript?.duration || scriptDraft.duration || '60秒';
  const lines = [
    '# GEO 拍摄执行单',
    '',
    `版本：V${diagState.scriptVersion} · 计划时长：${durText}`,
    '',
    '## 现场核对清单',
    '',
    ...items.flatMap(r => [
      `- [${diagState.shotChecks[r.id] ? 'x' : ' '}] ${r.pos} · ${r.name}（${r.source || '脚本'}）`,
      ...(r.desc ? [`  - 规则：${r.desc}`] : []),
      ...(r.task ? [`  - 拍摄：${r.task}`] : []),
      ...(r.ref ? [`  - 脚本片段：${r.ref}`] : []),
      ''
    ]),
    ...(diagState.scriptText ? ['## 定稿脚本', '', diagState.scriptText] : [])
  ];
  download(`GEO_拍摄执行单_V${diagState.scriptVersion}.md`, lines.join('\n'));
  toast('已导出拍摄执行单（Markdown）');
}

function openShootingListModal() {
  modal('拍摄执行清单', renderShootingListCard(true));
}

function renderVideoDiagnosisPage() {
  const ruleFileCount = getActiveRuleFiles().length;
  const manualRuleCount = (scriptDraft.manualRules || []).length;
  const totalCustomRules = ruleFileCount + manualRuleCount;
  const topActions = `<button onclick="openDiagRulesModal()">${icon('upload')} ${
    totalCustomRules ? `管理规则（${totalCustomRules}）` : '上传规则文件'
  }</button><button onclick="openVideoDiagHistory()">诊断历史</button><button onclick="openShootingListModal()">${icon('doc')} 查看拍摄清单</button><button onclick="go(5)">查看/编辑脚本</button>`;
  const headerHtml = head('视频诊断', '按拍摄执行清单核对定稿并上传成片，结合拟发布标题、脚本与关键帧画面进行 GEO 诊断。', topActions);

  const scriptDetails = diagState.scriptText
    ? `<details style="margin-top:12px"><summary>对照定稿脚本 · V${diagState.scriptVersion}${
        diagState.scriptApproved ? '（已定稿）' : ''
      }</summary><div class="scriptPreview">${esc(diagState.scriptText)}</div></details>`
    : '';

  if (!diagState.videoFileUrl) {
    const uploadCard = `<section class="card uploadCard"><div class="row between panelHead"><h2>${icon(
      'video'
    )} 上传成片</h2><span class="tag ${diagState.scriptApproved ? 'green' : ''}">${
      diagState.scriptApproved ? `脚本 V${diagState.scriptVersion} 已定稿` : '支持本地成片直接诊断'
    }</span></div><div class="drop" tabindex="0" role="button" onclick="$('videoMovieInput').click()" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="event.preventDefault();this.classList.remove('over');pickDiagnosisVideo(event.dataTransfer.files[0])">${icon(
      'upload'
    )}<h2>将拍摄好的视频拖到这里</h2><p class="muted">支持 MP4、MOV、WebM 格式（≤ 200MB，全片 10 秒分窗 1fps 抽帧 VLM ∥ 音轨 ASR 双轨取证）</p><button class="primary" type="button">选择视频</button></div><input hidden id="videoMovieInput" type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm" onchange="pickDiagnosisVideo(this.files[0]);this.value=''"><p class="muted small">首次诊断自动执行全片抽帧观察与口播转写并缓存，后续修改规则或标题复诊秒级复用证据。</p></section>`;
    return headerHtml + `<div class="production">${renderShootingListCard(false)}${uploadCard}</div>`;
  }

  const leftPanel = `<section class="card film"><div class="row between panelHead"><h2>${icon('video')} 成片预览</h2><span class="tag ${
    diagState.videoApproved ? 'green' : ''
  }">${diagState.videoApproved ? '成片已确认' : '本地视频'}</span></div><input hidden id="videoMovieInput" type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm" onchange="pickDiagnosisVideo(this.files[0]);this.value=''"><div id="screen"><video id="player" controls playsinline preload="metadata"></video></div><div class="row between fileRow"><span title="${esc(
    diagState.videoName
  )}">${esc(diagState.videoName)}</span><span id="videoTimeText">${
    diagState.videoSeconds ? fmtVideoStamp(diagState.videoSeconds) : '读取中…'
  }</span></div><label for="filmTitleInput">拟发布标题 <span class="muted small" style="font-weight:400">（选填，留空则仅诊断成片画面与口播）</span></label><input id="filmTitleInput" value="${esc(
    diagState.videoTitle
  )}" placeholder="选填：输入拟发布标题，留空将自动跳过标题类检查" oninput="onVideoTitleInput(this.value)" ${
    diagState.videoApproved ? 'readonly' : ''
  }>${
    !diagState.videoApproved
      ? `<div class="row" style="margin-top:12px"><button onclick="$('videoMovieInput').click()">${icon(
          'upload'
        )} 重新上传</button><button class="link" onclick="clearDiagnosisVideo()">移除视频</button></div>`
      : ''
  }<div class="row shotLinks" style="flex-wrap:wrap"><button type="button" class="link" onclick="exportShootingSheet()">${icon(
    'collect'
  )} 下载拍摄单</button><button type="button" class="link" onclick="openShootingListModal()">查看拍摄清单</button></div>${scriptDetails}</section>`;

  const rightPanel = `<section class="card" id="videoReviewPanel">${renderVideoReviewPanel()}</section>`;

  const bottomHtml = `<div id="bottom"><span class="muted small">${
    diagState.videoApproved ? '成片已确认，可准备发布。' : '点击诊断结果中的时间段可直接跳转定位到对应画面。'
  }</span><div class="row">${
    diagState.videoApproved
      ? '<button onclick="diagState.videoApproved=false;render()">重新编辑成片</button>'
      : `<button class="${diagState.videoReview ? '' : 'primary'}" onclick="runVideoDiagnosis()" ${
          diagState.videoBusy ? 'disabled' : ''
        }>${icon('refresh')} ${
          diagState.videoBusy ? '抽帧与诊断中…' : diagState.videoReview ? '重新诊断' : '开始视频诊断'
        }</button><button class="primary" onclick="diagState.videoApproved=true;render();toast('成片已确认')" ${
          !diagState.videoReview || diagState.videoBusy ? 'disabled' : ''
        }>${icon('check')} 确认成片</button>`
  }</div></div>`;

  return headerHtml + `<div class="columns">${leftPanel}${rightPanel}</div>` + bottomHtml;
}

function renderVideoReviewPanel() {
  const rows = diagState.videoReview;
  if (diagState.videoBusy) {
    return `<div class="blank">${icon('video')}<h2>正在执行双轨取证与终审…</h2><p class="muted">正在并行执行分窗抽帧（视觉 VLM）与 15 秒分段口播转写（ASR），首次分析约需 20～45 秒，二次复诊将直接命中缓存。</p></div>`;
  }
  if (!rows) {
    return `<div class="blank">${icon('video')}<h2>成片待诊断</h2><p class="muted">填写拟发布标题后，点击下方「开始视频诊断」启动全片抽帧 + 口播转写双轨 GEO 诊断。</p></div>`;
  }
  const { issues, optionals, unverifiables, passed } = summarizeDiagCounts(rows);
  const visible = rows.filter(r => !diagState.onlyIssuesVideo || getScriptItemStatus(r) === 'issue');

  const cov = diagState.videoCoverage;
  const videoMeta = diagState.videoMeta || {};
  const skipped = Array.isArray(videoMeta.skipped_rules) ? videoMeta.skipped_rules : [];
  let covWarnHtml = '';
  if (videoMeta.save_warning || skipped.length) {
    covWarnHtml += `<div class="notice" style="margin:8px 0">${
      videoMeta.save_warning ? `<div>${esc(videoMeta.save_warning)}</div>` : ''
    }${renderSkippedRulesDetailsHtml(skipped)}</div>`;
  }
  if (cov && cov.incomplete) {
    const parts = [];
    if (Array.isArray(cov.unavailable_intervals) && cov.unavailable_intervals.length) {
      parts.push(`画面取证 ${cov.valid_segments}/${cov.total_segments} 段（覆盖率 ${cov.coverage_percent}%），存在未观测区间`);
    }
    if (cov.audio_status === 'unavailable' || cov.audio_status === 'incomplete') {
      parts.push(cov.audio_notice || '音频转写不完整或不可用');
    }
    covWarnHtml += `<div style="margin:8px 0 10px;padding:8px 12px;border:1px solid #f59e0b;border-radius:8px;background:#fffbeb;color:#92400e;font-size:12px;line-height:1.6;"><strong>⚠️ 部分取证不完整：</strong>${esc(
      parts.join('；') || '部分画面或音频取证失败，相关规则不会被视为已验证。'
    )}</div>`;
  }

  const sampling = cov?.sampling;
  const samplingHtml = sampling
    ? `<div class="muted small" style="margin:6px 0 10px">取证范围：按 ${Number(sampling.window_seconds) || 10} 秒窗口、约 ${Number(sampling.fps) || 1} fps 抽样；覆盖率按有效窗口统计，不等同于逐帧核验。</div>`
    : '';
  const summaryHtml = renderPrioritySummaryHtml(rows, videoMeta.summary || null, true);
  return `${samplingHtml}<div class="panelHead row between"><h2>${icon('doc')} GEO 视频诊断结果</h2><div class="row"><button class="link" onclick="copyText(buildDiagMarkdown(true))">${icon(
    'copy'
  )} 复制 Markdown</button><button class="link" onclick="download('GEO_视频诊断报告.md', buildDiagMarkdown(true))">${icon(
    'collect'
  )} 导出 .md</button></div></div>${covWarnHtml}${summaryHtml}<div class="row filtersD"><button class="${
    !diagState.onlyIssuesVideo ? 'chosen' : ''
  }" onclick="setDiagFilter(true, false)">全部 ${rows.length}</button><button class="${
    diagState.onlyIssuesVideo ? 'chosen' : ''
  }" onclick="setDiagFilter(true, true)"><i class="dot warn"></i>建议修改 ${issues}</button>${
    optionals ? `<span class="muted">可选优化 ${optionals}</span>` : ''
  }${unverifiables ? `<span class="muted">无法核实 ${unverifiables}</span>` : ''}<span><i class="dot"></i>符合 ${passed}</span></div><div class="checksWrap"><table class="checks"><thead><tr><th>GEO 规则 / 时间段</th><th>问题说明与证据依据</th><th>修改建议</th></tr></thead><tbody>${visible
    .map(r => {
      const st = getScriptItemStatus(r);
      const dotCls = st === 'issue' ? 'warn' : '';
      const nonSeekable = r.start === null || r.start === undefined || r.loc === '全片' || r.loc === '拟发布标题';
      const locHtml = nonSeekable
        ? `<span class="muted loc">${esc(r.loc)}</span>`
        : `<button class="link loc" onclick="seekDiagnosisVideo(${Number(r.start) || 0})">${icon('play')}${esc(
            r.loc
          )}</button>`;
      const adviceHtml = renderDiagAdviceHtml(r, st);
      const evidenceList = Array.isArray(r.evidence) ? r.evidence : [];
      const evidenceHtml = evidenceList.length
        ? `<details style="margin-top:6px;font-size:12px;color:#4b5563"><summary style="cursor:pointer;color:#6b7280">查看取证依据（${evidenceList.length} 条）</summary><ul style="margin:4px 0 0 16px;padding:0;line-height:1.5">${evidenceList
            .map(
              e =>
                `<li><span class="muted">[${esc(e.timecode || '')} · ${esc(
                  e.channel_label || e.channel || '证据'
                )}]</span> ${esc(e.text || '')}</li>`
            )
            .join('')}</ul></details>`
        : '';
      return `<tr><td><div class="ruleTitle"><i class="dot ${dotCls}"></i>${renderRuleLevelBadge(r.level)}${esc(
        r.rule
      )}</div>${locHtml}</td><td>${esc(r.why)}${evidenceHtml}</td><td>${adviceHtml}</td></tr>`;
    })
    .join('')}</tbody></table></div>${
    diagState.onlyIssuesVideo && !issues ? '<p class="empty">没有待修改项，核心与红线规则均已达标！</p>' : ''
  }<div class="footnote">终审引擎：${esc(diagState.videoModel || 'GEO 双轨引擎')} · 点击时间段可定位画面。</div>`;
}

function pickDiagnosisVideo(file) {
  if (!file) return;
  if (!/\.(mp4|mov|webm)$/i.test(file.name) || !file.size) {
    toast('请选择有效的 MP4、MOV 或 WebM 视频文件');
    return;
  }
  if (file.size > 200 * 1024 * 1024) {
    toast('视频文件超过 200MB 限制，请压缩后再上传');
    return;
  }
  if (diagState.videoFileUrl) URL.revokeObjectURL(diagState.videoFileUrl);
  diagState.videoFileObj = file;
  diagState.videoFileUrl = URL.createObjectURL(file);
  diagState.videoName = file.name;
  diagState.videoSeconds = 0;
  diagState.videoApproved = false;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  // 保留已从脚本同步或用户手填的拟发布标题；仅为空时按「脚本标题 → 有意义的中文文件名」自动补齐
  if (!String(diagState.videoTitle || '').trim()) {
    const linked = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
    const syncedTitle = extractScriptTitle(diagState.scriptText, linked);
    if (syncedTitle) {
      diagState.videoTitle = syncedTitle;
    } else {
      const stem = file.name.replace(/\.[^.]+$/, '').trim();
      const isHashOrCam =
        /^[0-9a-f_-]{12,}$/i.test(stem) ||
        /^(IMG|VID|MOV|CLIP|VIDEO|WX_CAMERA|EXPORT|OUTPUT|FINAL|SCREEN)[_\-\s0-9]*$/i.test(stem);
      if (stem && !isHashOrCam && /[\u4e00-\u9fff]/.test(stem)) {
        diagState.videoTitle = stem;
      }
    }
  }
  render();
}

function clearDiagnosisVideo() {
  if (diagState.videoFileUrl) URL.revokeObjectURL(diagState.videoFileUrl);
  diagState.videoFileObj = null;
  diagState.videoFileUrl = '';
  diagState.videoName = '';
  diagState.videoTitle = '';
  diagState.videoSeconds = 0;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  diagState.videoApproved = false;
  render();
}

function onVideoTitleInput(val) {
  diagState.videoTitle = val;
}

function setupVideoPlayer() {
  const el = $('player');
  if (!el || !diagState.videoFileUrl) return;
  el.onloadedmetadata = () => {
    if (Number.isFinite(el.duration) && el.duration > 0) {
      diagState.videoSeconds = el.duration;
      if ($('videoTimeText')) $('videoTimeText').textContent = fmtVideoStamp(el.duration);
    }
  };
  el.src = diagState.videoFileUrl;
}

function seekDiagnosisVideo(sec) {
  const el = $('player');
  if (!el) return;
  el.pause();
  el.currentTime = Math.max(0, Number(sec) || 0);
  el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

async function runVideoDiagnosis() {
  if (diagState.videoBusy) return;
  if (!diagState.videoFileObj) {
    toast('请先选择需要诊断的本地视频文件');
    return;
  }
  const title = (diagState.videoTitle || '').trim();
  diagState.videoBusy = true;
  if ($('videoReviewPanel')) $('videoReviewPanel').innerHTML = renderVideoReviewPanel();
  document.querySelectorAll('#bottom button').forEach(btn => {
    btn.disabled = true;
  });
  try {
    const manualRules = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
    const videoEl = $('player');
    const realDur =
      videoEl && Number.isFinite(videoEl.duration) && videoEl.duration > 0
        ? videoEl.duration
        : diagState.videoSeconds || 60;
    const fd = new FormData();
    fd.append('video_file', diagState.videoFileObj, diagState.videoName || diagState.videoFileObj.name);
    fd.append('title', title);
    fd.append('duration', String(realDur));
    fd.append('script_text', diagState.scriptText || '');
    fd.append('extra_rules', JSON.stringify(manualRules));
    const resp = await apiFetch('/api/diagnosis/video', { method: 'POST', body: fd });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `视频诊断失败（HTTP ${resp.status}）`);
    }
    diagState.videoReview = data.items || [];
    diagState.videoMeta = {
      status: data.status || 'ok',
      saved: data.saved !== false,
      save_warning: data.save_warning || '',
      checked_rules: Number(data.checked_rules || 0),
      skipped_rules: Array.isArray(data.skipped_rules) ? data.skipped_rules : [],
      summary: data.summary || null
    };
    diagState.videoCoverage = data.coverage || null;
    diagState.videoModel = data.model || '';
    diagState.onlyIssuesVideo = false;
    if (data.save_warning) {
      toast(data.save_warning);
    } else if (data.coverage && data.coverage.incomplete) {
      toast(`视频诊断完成（存在部分取证缺失，请留意顶部提示）`);
    } else {
      toast(`视频诊断完成（共检查 ${diagState.videoReview.length} 项）`);
    }
  } catch (err) {
    toast(err.message || '视频诊断失败，请检查后端服务');
  } finally {
    diagState.videoBusy = false;
    render();
  }
}

render();
bootstrapFromServer();
