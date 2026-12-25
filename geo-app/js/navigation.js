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

// 页面由入口统一注册，导航和重绘不依赖具体业务模块。
const pageViews = new Map();

function capture() {
  if (!$('task')) return;
  state.name = $('task').value.trim();
  const category = $('category').value.trim();
  const brand = $('brand').value.trim();
  const product = $('product').value.trim();
  if (category !== (state.category || '') || brand !== state.brand || product !== state.product) invalidate();
  Object.assign(state, { category, brand, product });
  if ($('words')) state.manualDraft = $('words').value;
  if ($('material')) scriptDraft.material = $('material').value;
}

function invalidate() {
  state.confirmed = false;
  state.collected = false;
  state.rules = false;
  state.report = false;
  state.selected = null;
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

function requireStep(ok, msg, n) {
  if (!ok) {
    toast(msg);
    go(n);
    return false;
  }
  return true;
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
  scriptDraft.material = '';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  resetDiagnosisState();
  qPage = 1;
  page = 1;
  render();
  if (typeof window !== 'undefined') window.scrollTo(0, 0);
  toast('已新建任务');
}

function render() {
  const signedIn = Boolean(authToken && currentUser);
  document.body.classList.toggle('words-page', page === 1 && signedIn);
  if (!signedIn) {
    $('qDialog')?.remove();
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
  if ($('headerModeTag')) $('headerModeTag').textContent = page === 1 ? '自动保存' : names[page];

  const view = pageViews.get(page);
  $('app').innerHTML = view ? view.html() : '';
  view?.mounted?.();
}
