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
    <div class="row between" style="margin:0 0 8px;flex-wrap:wrap;gap:8px">
      <label style="margin:0">上传自定义规则文件（支持多选 PDF / Word / Excel / MD / TXT / CSV）</label>
      <button type="button" class="btn-history-file" onclick="openDocHistoryModal('diag_rules')">历史记录</button>
    </div>
    <div id="diagRuleDropZone" class="file-drop-zone" style="margin-bottom:8px;cursor:pointer" onclick="$('diagRuleFileInput').click()" ondragover="event.preventDefault();this.classList.add('drag-over')" ondragleave="this.classList.remove('drag-over')" ondrop="event.preventDefault();this.classList.remove('drag-over');uploadDiagRuleFile(event.dataTransfer.files)">
      <input hidden id="diagRuleFileInput" type="file" multiple accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.xls" onchange="uploadDiagRuleFile(this.files);this.value=''">
      <span id="diagRuleUploadTip" class="drop-tip" style="width:100%;text-align:center;padding:10px 0">点击多选或直接拖拽规则文件到此处（上传后自动入库并用于脚本/视频诊断）</span>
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

async function uploadDiagRuleFile(fileOrList) {
  const files =
    fileOrList && typeof fileOrList.length === 'number' && !(fileOrList instanceof File)
      ? Array.from(fileOrList).filter(Boolean)
      : fileOrList
        ? [fileOrList]
        : [];
  if (!files.length) return;
  const label = files.map(f => f.name).join('、');
  const tip = $('diagRuleUploadTip');
  if (tip) tip.textContent = `正在解析文档并提取核心规则：${label}…`;
  const formData = new FormData();
  files.forEach(f => formData.append('rules_file', f));
  try {
    const resp = await apiFetch('/api/rules', { method: 'POST', body: formData });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `上传解析失败（HTTP ${resp.status}）`);
    }
    scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
    files.forEach(f => {
      if (!scriptDraft.customRuleFiles.includes(f.name)) {
        scriptDraft.customRuleFiles.push(f.name);
      }
    });
    render();
    openDiagRulesModal();
    if (data.compile_status === 'failed') {
      toast(data.compile_error || `已加载规则文件（提取失败，已回退原文）：${label}`);
    } else {
      toast(`已上传并提取结构化规则：${label}`);
    }
  } catch (err) {
    if (tip) tip.textContent = '点击多选或直接拖拽规则文件到此处';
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
