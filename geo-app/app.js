const names = ['工作台', '提问词管理', '视频采集', '规则分析', '脚本生成', '收录归因', '任务历史'];
const ENABLED_PAGES = new Set([4]);
let page = 4;

const fresh = () => ({
  name: '',
  brand: '',
  product: '',
  words: [],
  confirmed: false,
  collected: false,
  rules: false,
  customRules: [],
  scripts: [],
  results: [],
  report: false,
  created: new Date().toLocaleString('zh-CN')
});

let state;
try {
  state = JSON.parse(localStorage.geoDemo) || fresh();
} catch (e) {
  state = fresh();
}

let history;
try {
  history = JSON.parse(localStorage.geoHistory) || [];
} catch (e) {
  history = [];
}

if (!localStorage.geoHistoryV3Seeded) {
  const demo = (name, brand, product, created, stage) => ({
    ...fresh(),
    name,
    brand,
    product,
    created,
    words: [
      { text: product + '怎么选？', source: '系统推荐' },
      { text: product + '有哪些值得推荐的产品？', source: '用户输入' }
    ],
    confirmed: true,
    collected: stage >= 2,
    rules: stage >= 3,
    selected: stage >= 3 ? [0, 1, 2] : null,
    scripts: stage >= 4
      ? [{ target: product + '怎么选？', duration: '60秒', text: '【演示脚本】从实际需求出发，比较产品特点，结合真实使用场景说明选购要点。' }]
      : [],
    results: stage >= 5
      ? [
          { title: '演示视频：' + product + '选购指南', word: product + '怎么选？', status: '已收录', date: '2026-11-25', script: '1', execution: '标题回应问题' },
          { title: '演示视频：' + product + '使用体验', word: product + '怎么选？', status: '未收录', date: '2026-11-25', script: '1', execution: '证据不足' }
        ]
      : [],
    report: stage >= 5
  });

  history.push(
    demo('海尔空调 GEO 收录分析（示例）', '海尔', '家用空调', '2026/11/20 10:00:00', 5),
    demo('海尔冰箱 GEO 内容创作（示例）', '海尔', '冰箱', '2026/11/23 14:30:00', 4),
    demo('海尔洗衣机 GEO 规则研究（示例）', '海尔', '洗衣机', '2026/11/25 09:00:00', 3)
  );
  localStorage.geoHistoryV3Seeded = '1';
  localStorage.geoHistory = JSON.stringify(history);
}

// 清理旧原型写死的示例当前任务；核心脚本与自定义规则统一以服务端 data/geo.db 为准，刷新后默认不回填历史脚本
if (state.name === '海尔空调 GEO 内容优化（示例）') {
  state.name = '';
  state.brand = '';
  state.product = '';
}
state.scripts = [];
state.customRules = [];
{
  const { scripts: _s, customRules: _r, ...lightState } = state;
  localStorage.geoDemo = JSON.stringify(lightState);
}

let mode = 'manual';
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
let currentTaskId = sessionStorage.getItem('geoTaskId') || createTaskId();
sessionStorage.setItem('geoTaskId', currentTaskId);

function resetWorkspaceDraft() {
  currentTaskId = createTaskId();
  sessionStorage.setItem('geoTaskId', currentTaskId);
  scriptDraft.material = '';
  scriptDraft.request = '';
  scriptDraft.scriptType = '';
  scriptDraft.duration = '60秒';
  scriptDraft.customDuration = '';
  scriptDraft.count = '1';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  state.customRules = [];
  state.scripts = [];
  scriptHistoryCache = [];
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
  const { scripts: _s, customRules: _r, ...lightState } = state;
  localStorage.geoDemo = JSON.stringify(lightState);
  localStorage.geoHistory = JSON.stringify(history);
}

function toast(s) {
  $('toast').textContent = s;
  $('toast').style.display = 'block';
  setTimeout(() => {
    $('toast').style.display = 'none';
  }, 2500);
}

function go(n) {
  if (!ENABLED_PAGES.has(n)) return;
  if (page === 1) capture();
  page = n;
  render();
}

function status(i) {
  return [state.confirmed, state.collected, state.rules, state.scripts.length > 0, state.report][i];
}

function steps() {
  return (
    '<div class="steps">' +
    names.slice(1, 6).map((n, i) => {
      const stepPage = i + 1;
      const enabled = ENABLED_PAGES.has(stepPage);
      if (!enabled) {
        return `<div class="step disabled" aria-disabled="true" title="功能暂未开放">0${stepPage}　${n}</div>`;
      }
      return `<div class="step ${page === stepPage ? 'on' : ''}" onclick="go(${stepPage})">0${stepPage}　${n}</div>`;
    }).join('') +
    '</div>'
  );
}

function head(title, desc, actionsHtml = '') {
  const rightHtml = actionsHtml ? `<div class="row" style="flex-wrap:wrap">${actionsHtml}</div>` : '';
  return `<div class="row between" style="align-items:flex-end;flex-wrap:wrap;gap:12px"><div><h1>${title}</h1><p class="muted" style="margin:4px 0 0">${desc}</p></div>${rightHtml}</div>${steps()}`;
}

function archive() {
  if (!state.name) {
    toast('请先填写任务名称');
    return;
  }
  let i = history.findIndex(x => x.created === state.created);
  if (i >= 0) history[i] = structuredClone(state);
  else history.unshift(structuredClone(state));
  save();
  toast('任务已保存');
}

function newTask() {
  if (state.name) archive();
  state = fresh();
  save();
  go(1);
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
  if (!authToken || !currentUser) {
    document.body.classList.add('hide-sidebar');
    renderSidefoot();
    $('app').innerHTML = renderAuthPage();
    return;
  }
  if (!ENABLED_PAGES.has(page)) page = 4;
  document.body.classList.remove('hide-sidebar');
  const icons = ['▦', '⌕', '⇩', '▤', '✎', '◈', '◷'];
  $('nav').innerHTML = names
    .map((n, i) => {
      const enabled = ENABLED_PAGES.has(i);
      if (!enabled) {
        return `<button type="button" class="nav nav-disabled" disabled title="功能暂未开放">${icons[i]}　${n}</button>`;
      }
      return `<button type="button" class="nav ${page === i ? 'active' : ''}" onclick="go(${i})">${icons[i]}　${n}</button>`;
    })
    .join('');
  renderSidefoot();
  $('crumb').textContent = 'GEO 视频分析 / ' + names[page];

  let h = '';
  if (page === 0) {
    h = dashboard();
  }

  if (page === 1) {
    h =
      head('提问词管理', '确定目标用户在豆包中可能提出的问题，作为后续采集和分析依据。') +
      `<div class="card"><h2>任务信息</h2><div class="grid"><div>${field('task', '任务名称', state.name, '例如：家电品牌 GEO 收录研究')}</div><div>${field('brand', '品牌', state.brand, '例如：海尔')}</div><div>${field('product', '产品名称', state.product, '例如：家用空调')}</div></div><label>提问词来源</label><div class="row"><button class="${mode === 'manual' ? 'primary' : ''}" onclick="switchMode('manual')">用户自定义</button><button class="${mode === 'ai' ? 'primary' : ''}" onclick="switchMode('ai')">系统智能推荐</button></div>${
        mode === 'manual'
          ? '<label>批量输入提问词（每行一个）</label><textarea id="words" placeholder="例如：家用空调怎么选？"></textarea><div class="actions"><button onclick="addWords()">添加提问词</button></div>'
          : '<label>目标用户与需求方向</label><textarea id="direction" placeholder="例如：首次购买、预算有限、关注节能"></textarea><div class="actions"><button class="primary" onclick="recommend()">生成推荐提问词</button></div>'
      }</div><div class="card"><div class="row between"><h2>待确认提问词（${state.words.length}）</h2><span class="tag ${state.confirmed ? 'green' : ''}">${state.confirmed ? '已确认' : '待确认'}</span></div>${
        state.words.length
          ? `<table><tr><th>提问词</th><th>来源</th><th>操作</th></tr>${state.words
              .map((w, i) => `<tr><td>${esc(w.text)}</td><td>${w.source}</td><td><button class="link" onclick="editWord(${i})">编辑</button>　<button class="link" onclick="removeWord(${i})">删除</button></td></tr>`)
              .join('')}</table>`
          : '<div class="empty">请添加或生成提问词</div>'
      }<div class="actions"><button class="primary" onclick="confirmWords()">确认提问词并进入采集</button></div></div>`;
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
      `<div class="card"><h2>创作配置</h2><label>参考资料 <span style="color:#e5484d">*</span><span class="muted small" style="font-weight:400">（必填，文本或文件至少提供一项）</span></label><textarea id="material" placeholder="粘贴品牌信息、产品参数、真实案例、卖点等" oninput="onMaterialTextInput(this.value)">${esc(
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
      }">${esc(getScriptTypeDesc(scriptDraft.scriptType))}</p><div class="grid two"><div><label>视频时长</label><select id="duration" onchange="onDurationChange(this.value)">${[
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
      }</span></div><p id="appliedRulesList">${renderAppliedRulesHtml()}</p><label>手动新增自定义规则（可选）</label><div class="row"><input id="customRuleInput" placeholder="例如：前 3 秒必须抛出消费者痛点" onkeydown="if(event.key==='Enter'){event.preventDefault();addManualCustomRule();}"><button style="white-space:nowrap" onclick="addManualCustomRule()">＋ 添加规则</button></div><label>上传自定义规则文件（可选，将与上述规则合并传入）</label><div id="customRulesDropZone" class="file-drop-zone" style="margin-top:8px" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'rules')"><input id="customRulesFile" type="file" accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.xls" onchange="readCustomRules(this)"><span class="drop-tip">支持点击选择或直接拖拽文件到此处</span></div><p id="customRulesFileHint" class="muted small">${renderCustomRulesFileHintHtml()}</p><div class="actions"><button id="generateBtn" class="primary" onclick="generate()" ${generating ? 'disabled' : ''}>${
        generating ? '生成中…' : '生成脚本'
      }</button></div></div><div id="generatedScriptsArea">${renderGeneratedScriptsHtml()}</div>`;
  }

  if (page === 5) {
    let yes = state.results.filter(r => r.status === '已收录').length;
    let no = state.results.filter(r => r.status === '未收录').length;
    h =
      head('收录归因', '上传视频发布后的豆包收录结果，结合脚本及规则执行情况进行对比复盘。') +
      `<div class="card"><div class="row between"><h2>导入收录结果</h2><button onclick="download('收录结果模板.csv','视频标题,提问词,收录状态,视频链接,检测日期,关联脚本,规则执行情况\\n示例视频,示例问题,已收录,,2026-11-26,1,标题直接回应问题')">下载 CSV 模板</button></div><div class="notice">支持 CSV 导入或手动录入。收录状态：已收录、未收录、待检测。每行对应一个视频与提问词的检测记录。</div><label>上传检测结果</label><input type="file" accept=".csv" onchange="importResults(this)"><div class="actions"><button onclick="addResult()">＋ 手动录入</button></div></div><div class="card"><div class="row between"><h2>收录结果明细（${state.results.length}）</h2><button class="primary" onclick="attribute()" ${
        state.results.some(r => r.status !== '待检测') ? '' : 'disabled'
      }>开始归因分析</button></div>${
        state.results.length
          ? `<table><tr><th>视频</th><th>提问词</th><th>检测结果</th><th>日期 / 脚本</th><th>操作</th></tr>${state.results
              .map(
                (r, i) =>
                  `<tr><td>${esc(r.title)}<br><span class="muted">${esc(r.url || '')}</span></td><td>${esc(r.word)}</td><td><span class="tag ${
                    r.status === '已收录' ? 'green' : 'orange'
                  }">${esc(r.status)}</span></td><td>${esc(r.date || '—')} / ${esc(r.script || '—')}</td><td><button class="link" onclick="addResult(${i})">编辑</button>　<button class="link" onclick="deleteResult(${i})">删除</button></td></tr>`
              )
              .join('')}</table>`
          : '<div class="empty">暂无收录结果</div>'
      }</div>${
        state.report
          ? `<div class="card"><div class="row between"><h2>归因分析报告</h2><button onclick="exportReport()">导出报告</button></div><div class="grid">${[
              ['已检测', yes + no],
              ['已收录', yes],
              ['收录率', yes + no ? ((yes / (yes + no)) * 100).toFixed(1) + '%' : '—']
            ]
              .map(x => `<div class="tile"><span class="muted">${x[0]}</span><div class="metric">${x[1]}</div></div>`)
              .join('')}</div><h3 style="margin-top:22px">提问词维度表现</h3><table><tr><th>提问词</th><th>已收录 / 已检测</th><th>收录率</th></tr>${[
              ...new Set(state.results.map(r => r.word))
            ]
              .map(w => {
                let a = state.results.filter(r => r.word === w && r.status !== '待检测');
                let b = a.filter(r => r.status === '已收录').length;
                return `<tr><td>${esc(w)}</td><td>${b} / ${a.length}</td><td>${a.length ? ((b / a.length) * 100).toFixed(1) + '%' : '—'}</td></tr>`;
              })
              .join('')}</table><h3 style="margin-top:22px">规则执行与归因建议（模拟分析）</h3><p>结合已收录与未收录样本，优先核查标题与提问词的相关性、答案是否前置、证据是否充分，以及画面与口播是否一致。</p><p>已填写规则执行情况的记录：${
              state.results.filter(r => r.execution).length
            } 条。需要结合实际发布视频、检测时间及对照样本，才能进一步判断影响因素。</p><div class="notice">当前报告为演示性归因，不代表真实 LLM 判断或豆包官方收录机制。建议下一轮固定其他变量，分别测试标题、脚本结构与证据。</div><div class="actions"><button onclick="go(3)">返回规则库复盘</button><button class="primary" onclick="go(4)">进入下一轮脚本优化</button></div></div>`
          : ''
      }`;
  }

  if (page === 6) {
    h = `<div class="row between"><div><h1>任务历史</h1><p class="muted">查看历史分析任务及各阶段成果。标注“示例”的任务为原型演示数据。</p></div><button class="primary" onclick="newTask()">＋ 新建任务</button></div><div class="card">${
      history.length
        ? `<table><tr><th>任务名称</th><th>品牌</th><th>产品名称</th><th>创建时间</th><th>提问词</th><th>进度</th><th>操作</th></tr>${history
            .map(
              (x, i) =>
                `<tr><td>${esc(x.name)}</td><td>${esc(x.brand)}</td><td>${esc(x.product)}</td><td>${esc(x.created)}</td><td>${x.words.length}</td><td><span class="tag">${
                  x.report
                    ? '归因完成'
                    : x.scripts.length
                    ? '脚本生成'
                    : x.rules
                    ? '规则分析'
                    : x.collected
                    ? '采集完成'
                    : x.confirmed
                    ? '提问词确认'
                    : '草稿'
                }</span></td><td><button class="link" onclick="loadTask(${i})">查看 / 继续</button>　<button class="link" onclick="removeTask(${i})">删除</button></td></tr>`
            )
            .join('')}</table>`
        : '<div class="empty">暂无已保存任务</div>'
    }</div>`;
  }

  $('app').innerHTML = h;
  if (page === 3 && state.selected) {
    rules.forEach((_, i) => {
      if ($('rule' + i)) $('rule' + i).checked = state.selected.includes(i);
    });
  }
}

function capture() {
  if ($('task')) state.name = $('task').value.trim();
  if ($('brand')) state.brand = $('brand').value.trim();
  if ($('product')) state.product = $('product').value.trim();
  save();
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
  save();
}

function addWords() {
  capture();
  let a = $('words').value.split(/\n/).map(x => x.trim()).filter(Boolean);
  a.forEach(t => {
    if (!state.words.some(w => w.text === t)) {
      state.words.push({ text: t, source: '用户输入' });
    }
  });
  invalidate();
  render();
}

function recommend() {
  capture();
  if (!state.product) {
    toast('请填写产品名称');
    return;
  }
  let b = state.product;
  let d = $('direction').value.trim();
  [
    `${b}怎么选？`,
    `${b}有哪些值得推荐的产品？`,
    `${b}购买时需要注意什么？`,
    `${b}不同类型有什么区别？`,
    `${b}${d ? '针对' + d : ''}适合哪些用户？`
  ].forEach(t => {
    if (!state.words.some(w => w.text === t)) {
      state.words.push({ text: t, source: '系统推荐' });
    }
  });
  invalidate();
  render();
  toast('已生成模拟提问词');
}

function editWord(i) {
  capture();
  let t = prompt('修改提问词', state.words[i].text);
  if (t && t.trim()) {
    state.words[i].text = t.trim();
    invalidate();
    render();
  }
}

function removeWord(i) {
  capture();
  state.words.splice(i, 1);
  invalidate();
  render();
}

function confirmWords() {
  capture();
  if (!state.name || !state.brand || !state.product || !state.words.length) {
    toast('请填写任务名称、品牌、产品名称并添加提问词');
    return;
  }
  state.confirmed = true;
  save();
  go(2);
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
  return (
    `<div class="row between" style="margin-top:18px"><h2 style="margin:0">本次生成结果（${state.scripts.length} 条）</h2><button class="link" onclick="clearCurrentScripts()">清空当前展示</button></div>` +
    state.scripts
      .map(
        (s, i) =>
          `<div class="card"><div class="row between"><h2>脚本 ${i + 1}${s.target ? ' · ' + esc(s.target) : ''}</h2><div class="row"><span class="tag">${esc(
            s.duration
          )}</span></div></div><textarea id="script${i}" style="min-height:220px" onchange="updateScript(${i},this.value)">${esc(
            s.text
          )}</textarea><p class="muted">已同步保存至 MySQL 数据库</p><div class="actions"><button onclick="copyScript(${i})">复制脚本</button><button onclick="downloadScriptDocx(${i})">下载 Word</button><button class="primary" onclick="saveScriptEdit(${i})">保存修改</button></div></div>`
      )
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
  event.preventDefault();
  event.stopPropagation();
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  if (zone && !zone.classList.contains('drag-over')) {
    zone.classList.add('drag-over');
  }
}

function onFileDragLeave(event, zone) {
  event.preventDefault();
  event.stopPropagation();
  if (zone && (!event.relatedTarget || !zone.contains(event.relatedTarget))) {
    zone.classList.remove('drag-over');
  }
}

async function onFileDrop(event, zone, kind) {
  event.preventDefault();
  event.stopPropagation();
  if (zone) zone.classList.remove('drag-over');

  const files = event.dataTransfer?.files;
  if (!files || !files.length) return;
  const file = files[0];

  const isMaterial = kind === 'material';
  const inputEl = $(isMaterial ? 'materialFile' : 'customRulesFile');
  const acceptExts = isMaterial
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

  const baseTags = analysisRules.map(r => `<span class="tag" style="margin:3px">${esc(r)}</span>`).join('');
  const fileTags = ruleFiles
    .map(
      f =>
        `<span class="tag" style="margin:3px">📄 ${esc(f.filename)} <button class="link" style="color:inherit;margin-left:4px" title="移除该规则文件" onclick="removeRuleFile('${esc(
          f.filename
        ).replace(/'/g, '&#39;')}')">×</button></span>`
    )
    .join('');
  const manualTags = manualRules
    .map(
      (text, i) =>
        `<span class="tag green" style="margin:3px">${esc(text)} <button class="link" style="color:inherit;margin-left:4px" title="移除本次手动规则" onclick="removeManualRule(${i})">×</button></span>`
    )
    .join('');
  return baseTags + fileTags + manualTags;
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

  const formData = new FormData();
  formData.append('target_question', targetQuestion);
  formData.append('reference_text', referenceText);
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
    state.scripts = (data.scripts || []).map(s => ({
      id: s.id ?? null,
      target: s.target || targetQuestion,
      duration: s.duration || duration,
      text: s.text || '',
      mode: s.mode || data.mode || 'mock',
      provider: s.provider || '',
      model: s.model || ''
    }));
    generating = false;
    if ($('generateBtn')) {
      $('generateBtn').disabled = false;
      $('generateBtn').textContent = '生成脚本';
    }
    refreshGeneratedScriptsUI();
    const truncTip = data.received?.reference_truncated ? '（参考文档较长已自动截断）' : '';
    const modelTip = (data.models_used || []).join(', ');
    toast(
      data.mode === 'llm'
        ? `脚本已生成（${modelTip}）${truncTip}`
        : `后端模拟脚本已生成${truncTip}`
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
  sessionStorage.setItem('geoTaskId', currentTaskId);
  scriptDraft.material = '';
  scriptDraft.request = '';
  scriptDraft.scriptType = '';
  scriptDraft.duration = '60秒';
  scriptDraft.customDuration = '';
  scriptDraft.count = '1';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  state.customRules = [];
  state.scripts = [];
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
  refreshGeneratedScriptsUI();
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

render();
bootstrapFromServer();
