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
  diagState.scriptDirty = false;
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
