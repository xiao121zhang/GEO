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
  const files = Array.from(e.files || []).filter(Boolean);
  if (!files.length) return;

  const formData = new FormData();
  files.forEach(f => formData.append('rules_file', f));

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
      if (e && 'value' in e) e.value = '';
      return;
    }
    scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
    files.forEach(f => {
      if (!scriptDraft.customRuleFiles.includes(f.name)) {
        scriptDraft.customRuleFiles.push(f.name);
      }
    });
    refreshAppliedRulesUI();
    if (e && 'value' in e) e.value = '';
    toast(`已加载规则文件：${files.map(f => f.name).join('、')}`);
  } catch (err) {
    if (e && 'value' in e) e.value = '';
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
