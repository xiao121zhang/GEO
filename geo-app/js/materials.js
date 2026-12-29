function isCompareFramework(scriptType) {
  return scriptType === 'framework_1' || scriptType === 'framework_4';
}

function appendAccumulatedText(existingText, addedText) {
  const prev = String(existingText || '').trim();
  const next = String(addedText || '').trim();
  if (!next) return prev;
  if (!prev) return next;
  return `${prev}\n\n${next}`;
}

const MATERIAL_SLOTS = {
  main: {
    isCompare: false,
    textKey: 'material',
    fileKey: 'materialFile',
    namesKey: 'materialFileNames',
    parsingKey: 'materialFileParsing',
    parsedKey: 'materialFileParsed',
    textareaId: 'material',
    fileInputId: 'materialFile',
    hintId: 'materialFileHint',
    clearBtnId: 'clearMaterialFileBtn',
    genBusyText: '解析文档中…',
    okToastPrefix: '已解析并保存文档',
    errToast: '文档解析失败，请检查文件格式或后端服务',
    clearToast: '已清空参考资料文件'
  },
  compare: {
    isCompare: true,
    textKey: 'compareMaterial',
    fileKey: 'compareMaterialFile',
    namesKey: 'compareMaterialFileNames',
    parsingKey: 'compareMaterialFileParsing',
    parsedKey: 'compareMaterialFileParsed',
    textareaId: 'compareMaterial',
    fileInputId: 'compareMaterialFile',
    hintId: 'compareMaterialFileHint',
    clearBtnId: 'clearCompareMaterialFileBtn',
    genBusyText: '解析对比文档中…',
    okToastPrefix: '已解析对比产品文档',
    errToast: '对比产品文档解析失败，请检查文件格式或后端服务',
    clearToast: '已清空对比产品参考资料文件'
  }
};

function _getSlotFileNames(slot) {
  const names = scriptDraft[slot.namesKey];
  if (Array.isArray(names) && names.length) return names;
  return scriptDraft[slot.fileKey] ? [scriptDraft[slot.fileKey].name] : [];
}

function _renderSlotFileHintHtml(slot) {
  if (slot.isCompare && matchingCompetitors) {
    return '正在匹配同品类竞品资料与对比维度，请稍候…';
  }
  const prefix = slot.isCompare ? '对比产品' : '';
  const docLabel = slot.isCompare ? '对比产品资料' : '产品资料';
  const names = _getSlotFileNames(slot);
  if (!names.length) {
    return `支持一次选择或拖拽多个 .txt / .md / .csv / .pdf / .docx / .xlsx / .xls / 图片（png/jpg/webp/bmp）${docLabel}`;
  }
  if (scriptDraft[slot.parsingKey]) {
    if (names.length > 1) {
      return `正在解析 ${names.length} 份${docLabel}：<b>${names.map(esc).join('、')}</b>，请稍候…`;
    }
    return /\.(png|jpe?g|webp|bmp)$/i.test(names[0])
      ? `正在使用视觉模型解析${prefix}图片：<b>${esc(names[0])}</b>，请稍候…`
      : `正在解析${prefix}文档：<b>${esc(names[0])}</b>，请稍候…`;
  }
  if (names.length > 1) {
    return `已解析 ${names.length} 份${docLabel}：<b>${names.map(esc).join('、')}</b>（内容已累加至上方文本框，可直接预览或修改）`;
  }
  const onlyName = names[0];
  const lower = onlyName.toLowerCase();
  const parsed = Boolean(scriptDraft[slot.parsedKey]);
  if (/\.(png|jpe?g|webp|bmp)$/.test(lower)) {
    return parsed
      ? `已解析${prefix}图片：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择${prefix}图片附件：<b>${esc(onlyName)}</b>`;
  }
  if (/\.(pdf|docx?|xlsx?)$/.test(lower)) {
    return parsed
      ? `已解析${prefix}文档：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择${prefix}文档附件：<b>${esc(onlyName)}</b>`;
  }
  return `已加载${prefix}文本文件：<b>${esc(onlyName)}</b>`;
}

function _updateSlotFileUI(slot) {
  const hint = $(slot.hintId);
  if (hint) hint.innerHTML = _renderSlotFileHintHtml(slot);
  const clearBtn = $(slot.clearBtnId);
  const hasAny = Boolean(scriptDraft[slot.fileKey] || _getSlotFileNames(slot).length);
  if (clearBtn) clearBtn.style.display = hasAny ? '' : 'none';
  if (slot.isCompare) {
    const matchBtn = $('matchCompetitorBtn');
    if (matchBtn) {
      matchBtn.disabled = Boolean(matchingCompetitors || scriptDraft[slot.parsingKey]);
      matchBtn.textContent = matchingCompetitors ? '正在匹配竞品…' : '✦ AI 自动匹配竞品';
    }
  } else if ($('qOk') && $(slot.fileInputId)) {
    $('qOk').textContent = scriptDraft[slot.parsingKey] ? '解析产品资料中…' : '生成并加入清单　→';
  }
}

function _onSlotTextInput(slot, val) {
  scriptDraft[slot.textKey] = val;
  if (!val.trim() && (scriptDraft[slot.fileKey] || _getSlotFileNames(slot).length)) {
    scriptDraft[slot.fileKey] = null;
    scriptDraft[slot.namesKey] = [];
    scriptDraft[slot.parsedKey] = false;
    if ($(slot.fileInputId)) $(slot.fileInputId).value = '';
    _updateSlotFileUI(slot);
  }
}

async function _readSlotFiles(slot, e) {
  const files = Array.from(e.files || []).filter(Boolean);
  const uploadTaskId = currentTaskId;
  if (!files.length) {
    _updateSlotFileUI(slot);
    return;
  }
  const textareaEl = $(slot.textareaId);
  const prevText = (textareaEl ? textareaEl.value : scriptDraft[slot.textKey] || '').trim();
  const prevNames = Array.isArray(scriptDraft[slot.namesKey]) ? [...scriptDraft[slot.namesKey]] : [];
  const prevFile = scriptDraft[slot.fileKey];
  const prevParsed = scriptDraft[slot.parsedKey];

  scriptDraft[slot.fileKey] = files[files.length - 1];
  scriptDraft[slot.namesKey] = [...new Set([...prevNames, ...files.map(f => f.name)])];
  scriptDraft[slot.parsingKey] = true;
  _updateSlotFileUI(slot);
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = slot.genBusyText;
  }
  try {
    const formData = new FormData();
    files.forEach(f => formData.append('reference_file', f));
    const resp = await apiFetch('/api/references/parse', { method: 'POST', body: formData });
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== uploadTaskId) return;
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      throw new Error(`${data.error || `解析失败（HTTP ${resp.status}）`}${reqId ? ` [ID: ${reqId}]` : ''}`);
    }
    const parsedText = String(data.text || '').trim();
    scriptDraft[slot.textKey] = appendAccumulatedText(prevText, parsedText);
    scriptDraft[slot.parsedKey] = true;
    if ($(slot.textareaId)) $(slot.textareaId).value = scriptDraft[slot.textKey];
    if (e && 'value' in e) e.value = '';
    const label = files.length > 1 ? `${files.length} 份文档（${files.map(f => f.name).join('、')}）` : files[0].name;
    toast(`${slot.okToastPrefix}：${label}（新增 ${data.char_count || parsedText.length} 字）`);
  } catch (err) {
    if (currentTaskId !== uploadTaskId) return;
    scriptDraft[slot.fileKey] = prevFile;
    scriptDraft[slot.namesKey] = prevNames;
    scriptDraft[slot.parsedKey] = prevParsed;
    if ($(slot.fileInputId)) $(slot.fileInputId).value = '';
    toast(err.message || slot.errToast);
  } finally {
    if (currentTaskId === uploadTaskId) {
      scriptDraft[slot.parsingKey] = false;
      _updateSlotFileUI(slot);
      if ($('generateBtn') && !generating) {
        $('generateBtn').disabled = false;
        $('generateBtn').textContent = '生成脚本';
      }
    }
  }
}

function _clearSlotFile(slot) {
  scriptDraft[slot.fileKey] = null;
  scriptDraft[slot.namesKey] = [];
  scriptDraft[slot.parsedKey] = false;
  scriptDraft[slot.parsingKey] = false;
  if ($(slot.fileInputId)) $(slot.fileInputId).value = '';
  scriptDraft[slot.textKey] = '';
  if ($(slot.textareaId)) $(slot.textareaId).value = '';
  _updateSlotFileUI(slot);
  toast(slot.clearToast);
}

function renderMaterialFileHintHtml() {
  return _renderSlotFileHintHtml(MATERIAL_SLOTS.main);
}

function renderCompareMaterialFileHintHtml() {
  return _renderSlotFileHintHtml(MATERIAL_SLOTS.compare);
}

function updateMaterialFileUI() {
  _updateSlotFileUI(MATERIAL_SLOTS.main);
}

function updateCompareMaterialFileUI() {
  _updateSlotFileUI(MATERIAL_SLOTS.compare);
}

function onMaterialTextInput(val) {
  _onSlotTextInput(MATERIAL_SLOTS.main, val);
}

function onCompareMaterialTextInput(val) {
  _onSlotTextInput(MATERIAL_SLOTS.compare, val);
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
  const rawFiles = event.dataTransfer?.files;
  if (zone && zone.tagName === 'TEXTAREA' && (!rawFiles || !rawFiles.length)) {
    zone.classList.remove('drag-over');
    return;
  }
  event.preventDefault();
  event.stopPropagation();
  if (zone) zone.classList.remove('drag-over');

  const files = Array.from(rawFiles || []).filter(Boolean);
  if (!files.length) return;

  const isMaterial = kind === 'material';
  const isCompareMaterial = kind === 'compare_material';
  const inputEl = $(isMaterial ? 'materialFile' : isCompareMaterial ? 'compareMaterialFile' : 'customRulesFile');
  const acceptExts =
    isMaterial || isCompareMaterial
      ? ['.txt', '.md', '.csv', '.pdf', '.docx', '.xlsx', '.xls', '.png', '.jpg', '.jpeg', '.webp', '.bmp']
      : ['.txt', '.md', '.json', '.csv', '.pdf', '.docx', '.xlsx', '.xls'];

  for (const file of files) {
    const lowerName = (file.name || '').toLowerCase();
    if (!acceptExts.some(ext => lowerName.endsWith(ext))) {
      toast(`文件「${file.name}」格式不支持，支持：${acceptExts.join(' / ')}`);
      return;
    }
  }

  if (inputEl && typeof DataTransfer !== 'undefined') {
    try {
      const dt = new DataTransfer();
      files.forEach(f => dt.items.add(f));
      inputEl.files = dt.files;
    } catch (e) {}
  }

  const target = inputEl && inputEl.files?.length ? inputEl : { files, value: '' };
  if (isMaterial) {
    await readMaterial(target);
  } else if (isCompareMaterial) {
    await readCompareMaterial(target);
  } else {
    await readCustomRules(target);
  }
}

async function readMaterial(e) {
  return _readSlotFiles(MATERIAL_SLOTS.main, e);
}

async function readCompareMaterial(e) {
  return _readSlotFiles(MATERIAL_SLOTS.compare, e);
}

function clearCompareMaterialFile() {
  _clearSlotFile(MATERIAL_SLOTS.compare);
}

function clearMaterialFile() {
  _clearSlotFile(MATERIAL_SLOTS.main);
}

async function matchCompetitorsByAI() {
  if (matchingCompetitors || generating) return;
  if (scriptDraft.materialFileParsing) {
    toast('主推产品资料正在解析中，请稍候片刻');
    return;
  }
  const referenceText = ($('material')?.value ?? scriptDraft.material ?? '').trim();
  const referenceFile = scriptDraft.materialFileParsed ? null : scriptDraft.materialFile || $('materialFile')?.files?.[0] || null;
  if (!referenceText && !referenceFile) {
    toast('请先在上方填写或上传主推产品参考资料，AI 才能匹配对应竞品');
    if ($('material')) $('material').focus();
    return;
  }
  const scriptType = (scriptDraft.scriptType || 'framework_1').trim() || 'framework_1';
  const requirements = ($('request')?.value || scriptDraft.request || '').trim();
  const competitorHint = ($('competitorHint')?.value ?? scriptDraft.competitorHint ?? '').trim();
  scriptDraft.competitorHint = competitorHint;

  const taskId = currentTaskId;
  matchingCompetitors = true;
  updateCompareMaterialFileUI();
  try {
    let resp;
    if (referenceText || scriptDraft.materialFileParsed) {
      resp = await apiFetch('/api/references/parse', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: 'match_competitors',
          reference_text: referenceText,
          script_type: scriptType,
          requirements,
          competitor_hint: competitorHint
        })
      });
    } else {
      const fd = new FormData();
      fd.append('action', 'match_competitors');
      fd.append('reference_text', referenceText);
      if (referenceFile) fd.append('reference_file', referenceFile);
      fd.append('script_type', scriptType);
      fd.append('requirements', requirements);
      fd.append('competitor_hint', competitorHint);
      resp = await apiFetch('/api/references/parse', {
        method: 'POST',
        body: fd
      });
    }
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== taskId) return;
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `AI 匹配竞品失败（HTTP ${resp.status}）`);
    }
    const matched = String(data.compare_text || '').trim();
    if (!matched) throw new Error('未匹配到竞品资料，请重试或手动输入');
    scriptDraft.compareMaterial = matched;
    if ($('compareMaterial')) $('compareMaterial').value = matched;
    toast('竞品资料已填入，可预览或微调');
  } catch (err) {
    if (currentTaskId !== taskId) return;
    toast(err.message || 'AI 自动匹配竞品失败，请稍后重试或手动输入');
  } finally {
    if (currentTaskId === taskId) {
      matchingCompetitors = false;
      updateCompareMaterialFileUI();
    }
  }
}

// ==========================================
// 全站通用个人历史文档 / 规则模板选择器（严格按当前账号隔离）
// targetKind: 'material' | 'compare_material' | 'rules' | 'diag_rules'
// ==========================================
let _docHistoryState = {
  targetKind: 'material',
  docType: 'reference',
  items: [],
  selectedIds: new Set(),
  keyword: '',
  busy: false
};

function _getDocHistoryDocType(targetKind) {
  return targetKind === 'rules' || targetKind === 'diag_rules' ? 'rule' : 'reference';
}

function closeDocHistoryModal() {
  const dlg = $('docHistoryDialog');
  if (dlg) {
    try {
      if (dlg.open) dlg.close();
    } catch (e) {}
    dlg.remove();
  }
}

function renderDocHistoryListHtml() {
  const kw = (_docHistoryState.keyword || '').trim().toLowerCase();
  const filtered = _docHistoryState.items.filter(item => {
    if (!kw) return true;
    return (
      String(item.filename || '').toLowerCase().includes(kw) ||
      String(item.preview || '').toLowerCase().includes(kw)
    );
  });
  if (!filtered.length) {
    const emptyMsg = _docHistoryState.items.length
      ? '未找到匹配的历史文档，请更换搜索词'
      : _docHistoryState.docType === 'rule'
        ? '当前账号暂无历史上传的规则文件（上传过一次后将自动保存在此处供后续随时复用）'
        : '当前账号暂无历史上传的参考资料（上传过一次后将自动保存在此处供后续随时复用）';
    return `<div class="empty" style="padding:36px 16px">${esc(emptyMsg)}</div>`;
  }
  return filtered
    .map(item => {
      const checked = _docHistoryState.selectedIds.has(item.id);
      let metaBadge = '';
      if (_docHistoryState.docType === 'rule') {
        const c = item.compiled;
        metaBadge =
          c && (c.status === 'ok' || c.status === 'partial') && c.total
            ? `<span class="tag green">已提取 ${Number(c.total)} 条规则</span>`
            : `<span class="tag">规则模板</span>`;
      } else {
        metaBadge = `<span class="tag">共 ${Number(item.char_count || 0)} 字</span>`;
      }
      const previewHtml =
        _docHistoryState.docType === 'reference' && item.preview
          ? `<div class="muted small" style="margin-top:4px;word-break:break-all">${esc(item.preview)}${
              item.char_count > 80 ? '…' : ''
            }</div>`
          : '';
      return `<div class="doc-history-item">
        <label style="display:flex;align-items:flex-start;gap:10px;margin:0;font-weight:400;flex:1;min-width:0;cursor:pointer">
          <input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleDocHistorySelect(${item.id}, this.checked)" style="margin-top:3px">
          <div style="min-width:0;flex:1">
            <div class="row" style="gap:8px;flex-wrap:wrap">
              <b style="overflow-wrap:anywhere">${esc(item.filename)}</b>
              ${metaBadge}
              <span class="muted small">${esc(formatHistoryTime(item.updated_at))}</span>
            </div>
            ${previewHtml}
          </div>
        </label>
        <div class="row" style="gap:10px;flex:none">
          <button type="button" class="link" onclick="reuseDocHistoryIds([${item.id}])" ${
            _docHistoryState.busy ? 'disabled' : ''
          }>载入</button>
          <button type="button" class="link" style="color:#c93d3d" onclick="deleteDocHistoryItem(${item.id})" ${
            _docHistoryState.busy ? 'disabled' : ''
          }>删除</button>
        </div>
      </div>`;
    })
    .join('');
}

function refreshDocHistoryDialogUI() {
  const listEl = $('docHistoryListWrap');
  if (listEl) listEl.innerHTML = renderDocHistoryListHtml();
  const count = _docHistoryState.selectedIds.size;
  const confirmBtn = $('docHistoryConfirmBtn');
  if (confirmBtn) {
    confirmBtn.disabled = _docHistoryState.busy || count === 0;
    confirmBtn.textContent = _docHistoryState.busy
      ? '载入中…'
      : count > 0
        ? `载入所选（${count}）`
        : '载入所选';
  }
}

function toggleDocHistorySelect(id, checked) {
  if (checked) _docHistoryState.selectedIds.add(Number(id));
  else _docHistoryState.selectedIds.delete(Number(id));
  refreshDocHistoryDialogUI();
}

function toggleAllDocHistorySelect(checked) {
  const kw = (_docHistoryState.keyword || '').trim().toLowerCase();
  _docHistoryState.items.forEach(item => {
    if (
      !kw ||
      String(item.filename || '').toLowerCase().includes(kw) ||
      String(item.preview || '').toLowerCase().includes(kw)
    ) {
      if (checked) _docHistoryState.selectedIds.add(item.id);
      else _docHistoryState.selectedIds.delete(item.id);
    }
  });
  refreshDocHistoryDialogUI();
}

async function openDocHistoryModal(targetKind) {
  const docType = _getDocHistoryDocType(targetKind);
  _docHistoryState = {
    targetKind,
    docType,
    items: [],
    selectedIds: new Set(),
    keyword: '',
    busy: false
  };
  closeDocHistoryModal();

  const title = docType === 'rule' ? '历史规则模板库' : '历史参考资料库';
  const dlg = document.createElement('dialog');
  dlg.id = 'docHistoryDialog';
  dlg.className = 'doc-history-dialog';
  dlg.setAttribute('aria-label', title);
  dlg.innerHTML = `
    <div class="row between" style="margin-bottom:10px">
      <div>
        <h2 style="margin:0">${esc(title)}</h2>
        <div class="muted small" style="margin-top:3px">仅展示当前登录账号上传过的历史文档，可单选或多选一键复用（免重新上传解析）</div>
      </div>
      <button type="button" onclick="closeDocHistoryModal()">关闭</button>
    </div>
    <div class="row between" style="gap:10px;margin-bottom:8px">
      <input id="docHistorySearch" type="search" placeholder="搜索文件名或摘要…" oninput="_docHistoryState.keyword=this.value;refreshDocHistoryDialogUI()">
      <label class="small muted" style="margin:0;white-space:nowrap;font-weight:400;display:flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" onchange="toggleAllDocHistorySelect(this.checked)">全选
      </label>
    </div>
    <div id="docHistoryListWrap" class="doc-history-list"><div class="empty" style="padding:32px">正在加载历史记录…</div></div>
    <div class="row between">
      <span id="docHistoryErr" class="small" style="color:#c93d3d"></span>
      <div class="row">
        <button type="button" onclick="closeDocHistoryModal()">取消</button>
        <button type="button" id="docHistoryConfirmBtn" class="primary" disabled onclick="reuseDocHistoryIds([..._docHistoryState.selectedIds])">载入所选</button>
      </div>
    </div>
  `;
  dlg.addEventListener('click', ev => {
    if (ev.target === dlg) closeDocHistoryModal();
  });
  dlg.onclose = () => dlg.remove();
  document.body.appendChild(dlg);
  if (typeof dlg.showModal === 'function') dlg.showModal();
  else dlg.setAttribute('open', '');

  try {
    const resp = await apiFetch(`/api/bootstrap?history_doc_type=${encodeURIComponent(docType)}&history_limit=50`, {
      cache: 'no-store'
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `加载历史记录失败（HTTP ${resp.status}）`);
    }
    _docHistoryState.items = Array.isArray(data.document_history) ? data.document_history : [];
    refreshDocHistoryDialogUI();
  } catch (err) {
    if ($('docHistoryListWrap')) {
      $('docHistoryListWrap').innerHTML = `<div class="empty" style="color:#c93d3d">${esc(
        err.message || '加载历史记录失败'
      )}</div>`;
    }
  }
}

async function reuseDocHistoryIds(ids) {
  if (_docHistoryState.busy || !Array.isArray(ids) || !ids.length) return;
  _docHistoryState.busy = true;
  if ($('docHistoryErr')) $('docHistoryErr').textContent = '';
  refreshDocHistoryDialogUI();

  const { targetKind, docType } = _docHistoryState;
  const taskId = currentTaskId;
  try {
    const resp = await apiFetch('/api/rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ doc_type: docType, reuse_ids: ids, task_id: taskId })
    });
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== taskId) return;
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `载入历史文档失败（HTTP ${resp.status}）`);
    }
    const reused = Array.isArray(data.reused) ? data.reused : [];
    const names = reused.map(r => r.filename).filter(Boolean);
    const mergedText = reused
      .map(r => String(r.text || '').trim())
      .filter(Boolean)
      .join('\n\n');

    if (targetKind === 'material') {
      const prev = ($('material') ? $('material').value : scriptDraft.material || '').trim();
      scriptDraft.material = appendAccumulatedText(prev, mergedText);
      scriptDraft.materialFileNames = [...new Set([...(scriptDraft.materialFileNames || []), ...names])];
      scriptDraft.materialFileParsed = true;
      if ($('material')) $('material').value = scriptDraft.material;
      updateMaterialFileUI();
    } else if (targetKind === 'compare_material') {
      const prev = ($('compareMaterial') ? $('compareMaterial').value : scriptDraft.compareMaterial || '').trim();
      scriptDraft.compareMaterial = appendAccumulatedText(prev, mergedText);
      scriptDraft.compareMaterialFileNames = [...new Set([...(scriptDraft.compareMaterialFileNames || []), ...names])];
      scriptDraft.compareMaterialFileParsed = true;
      if ($('compareMaterial')) $('compareMaterial').value = scriptDraft.compareMaterial;
      updateCompareMaterialFileUI();
    } else if (targetKind === 'rules') {
      scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
      names.forEach(n => {
        if (!scriptDraft.customRuleFiles.includes(n)) scriptDraft.customRuleFiles.push(n);
      });
      refreshAppliedRulesUI();
    } else if (targetKind === 'diag_rules') {
      scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
      names.forEach(n => {
        if (!scriptDraft.customRuleFiles.includes(n)) scriptDraft.customRuleFiles.push(n);
      });
      render();
      openDiagRulesModal();
    }

    closeDocHistoryModal();
    toast(`已从历史记录载入 ${reused.length} 份文档：${names.join('、')}`);
  } catch (err) {
    if ($('docHistoryErr')) $('docHistoryErr').textContent = err.message || '载入失败，请稍后重试';
  } finally {
    _docHistoryState.busy = false;
    refreshDocHistoryDialogUI();
  }
}

async function deleteDocHistoryItem(id) {
  if (_docHistoryState.busy) return;
  const item = _docHistoryState.items.find(x => x.id === Number(id));
  if (!item) return;
  if (!confirm(`确定从历史记录库中删除「${item.filename}」吗？`)) return;

  _docHistoryState.busy = true;
  refreshDocHistoryDialogUI();
  try {
    const resp = await apiFetch(
      `/api/rules?scope=history&id=${encodeURIComponent(id)}&doc_type=${encodeURIComponent(_docHistoryState.docType)}`,
      { method: 'DELETE' }
    );
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || '删除历史记录失败');
    }
    _docHistoryState.items = _docHistoryState.items.filter(x => x.id !== Number(id));
    _docHistoryState.selectedIds.delete(Number(id));
    if (_docHistoryState.docType === 'rule' && Array.isArray(data.files)) {
      scriptDraft.ruleFiles = data.files;
      scriptDraft.customRuleFiles = (scriptDraft.customRuleFiles || []).filter(n => n !== item.filename);
      refreshAppliedRulesUI();
    }
    toast(`已删除历史记录：${item.filename}`);
  } catch (err) {
    if ($('docHistoryErr')) $('docHistoryErr').textContent = err.message || '删除失败';
  } finally {
    _docHistoryState.busy = false;
    refreshDocHistoryDialogUI();
  }
}
