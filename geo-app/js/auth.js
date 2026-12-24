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
    const endpoint = authMode === 'register' ? '/api/auth/register' : '/api/auth/login';
    const payload =
      authMode === 'register'
        ? { username, password, confirm_password: confirmPassword }
        : { username, password };
    const resp = await fetch(endpoint, {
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
      await apiFetch('/api/auth/logout', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({})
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
