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

function renderCompareMaterialFileHintHtml() {
  if (matchingCompetitors) {
    return '正在匹配同品类竞品资料与对比维度，请稍候…';
  }
  const names =
    Array.isArray(scriptDraft.compareMaterialFileNames) && scriptDraft.compareMaterialFileNames.length
      ? scriptDraft.compareMaterialFileNames
      : scriptDraft.compareMaterialFile
        ? [scriptDraft.compareMaterialFile.name]
        : [];
  if (!names.length) {
    return '支持一次选择或拖拽多个 .txt / .md / .csv / .pdf / .docx / .xlsx / .xls / 图片（png/jpg/webp/bmp）对比产品资料';
  }
  if (scriptDraft.compareMaterialFileParsing) {
    return names.length > 1
      ? `正在解析 ${names.length} 份对比产品资料：<b>${names.map(esc).join('、')}</b>，请稍候…`
      : /\.(png|jpe?g|webp|bmp)$/i.test(names[0])
        ? `正在使用视觉模型解析对比产品图片：<b>${esc(names[0])}</b>，请稍候…`
        : `正在解析对比产品文档：<b>${esc(names[0])}</b>，请稍候…`;
  }
  if (names.length > 1) {
    return `已解析 ${names.length} 份对比产品资料：<b>${names.map(esc).join('、')}</b>（内容已累加至上方文本框，可直接预览或修改）`;
  }
  const onlyName = names[0];
  const lower = onlyName.toLowerCase();
  const isImage = /\.(png|jpe?g|webp|bmp)$/.test(lower);
  const isRichDoc = /\.(pdf|docx?|xlsx?)$/.test(lower);
  if (isImage) {
    return scriptDraft.compareMaterialFileParsed
      ? `已解析对比产品图片：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择对比产品图片附件：<b>${esc(onlyName)}</b>`;
  }
  return isRichDoc
    ? scriptDraft.compareMaterialFileParsed
      ? `已解析对比产品文档：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择对比产品文档附件：<b>${esc(onlyName)}</b>`
    : `已加载对比产品文本文件：<b>${esc(onlyName)}</b>`;
}

function renderMaterialFileHintHtml() {
  const names =
    Array.isArray(scriptDraft.materialFileNames) && scriptDraft.materialFileNames.length
      ? scriptDraft.materialFileNames
      : scriptDraft.materialFile
        ? [scriptDraft.materialFile.name]
        : [];
  if (!names.length) {
    return '支持一次选择或拖拽多个 .txt / .md / .csv / .pdf / .docx / .xlsx / .xls / 图片（png/jpg/webp/bmp）产品资料';
  }
  if (scriptDraft.materialFileParsing) {
    return names.length > 1
      ? `正在解析 ${names.length} 份产品资料：<b>${names.map(esc).join('、')}</b>，请稍候…`
      : /\.(png|jpe?g|webp|bmp)$/i.test(names[0])
        ? `正在使用视觉模型解析图片：<b>${esc(names[0])}</b>，请稍候…`
        : `正在解析文档：<b>${esc(names[0])}</b>，请稍候…`;
  }
  if (names.length > 1) {
    return `已解析 ${names.length} 份产品资料：<b>${names.map(esc).join('、')}</b>（内容已累加至上方文本框，可直接预览或修改）`;
  }
  const onlyName = names[0];
  const lower = onlyName.toLowerCase();
  const isImage = /\.(png|jpe?g|webp|bmp)$/.test(lower);
  const isRichDoc = /\.(pdf|docx?|xlsx?)$/.test(lower);
  if (isImage) {
    return scriptDraft.materialFileParsed
      ? `已解析图片：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择图片附件：<b>${esc(onlyName)}</b>`;
  }
  return isRichDoc
    ? scriptDraft.materialFileParsed
      ? `已解析文档：<b>${esc(onlyName)}</b>（内容已填充至上方文本框，可直接预览或修改）`
      : `已选择文档附件：<b>${esc(onlyName)}</b>`
    : `已加载文本文件：<b>${esc(onlyName)}</b>`;
}

function updateMaterialFileUI() {
  if ($('materialFileHint')) $('materialFileHint').innerHTML = renderMaterialFileHintHtml();
  const clearBtn = $('clearMaterialFileBtn');
  const hasAny = Boolean(scriptDraft.materialFile || (scriptDraft.materialFileNames && scriptDraft.materialFileNames.length));
  if (clearBtn) clearBtn.style.display = hasAny ? '' : 'none';
  if ($('qOk') && $('materialFile')) $('qOk').textContent = scriptDraft.materialFileParsing ? '解析产品资料中…' : '生成并加入清单　→';
}

function onMaterialTextInput(val) {
  scriptDraft.material = val;
  // 若用户清空了文本框，且当前挂载的是已填充至文本框的文件，一并清除防止残留提交
  if (!val.trim() && (scriptDraft.materialFile || (scriptDraft.materialFileNames && scriptDraft.materialFileNames.length))) {
    scriptDraft.materialFile = null;
    scriptDraft.materialFileNames = [];
    scriptDraft.materialFileParsed = false;
    if ($('materialFile')) $('materialFile').value = '';
    updateMaterialFileUI();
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

  // 将拖入的文件同步到原生 file input，保持文件名显示与点击上传完全一致
  if (inputEl && typeof DataTransfer !== 'undefined') {
    try {
      const dt = new DataTransfer();
      files.forEach(f => dt.items.add(f));
      inputEl.files = dt.files;
    } catch (e) {
      // 极少数旧浏览器不支持赋值 input.files 时，使用伪对象兜底传入
    }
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
  const files = Array.from(e.files || []).filter(Boolean);
  const uploadTaskId = currentTaskId;
  if (!files.length) {
    updateMaterialFileUI();
    return;
  }
  const prevText = ($('material') ? $('material').value : scriptDraft.material || '').trim();
  const prevNames = Array.isArray(scriptDraft.materialFileNames) ? [...scriptDraft.materialFileNames] : [];
  const prevFile = scriptDraft.materialFile;
  const prevParsed = scriptDraft.materialFileParsed;

  scriptDraft.materialFile = files[files.length - 1];
  scriptDraft.materialFileNames = [...new Set([...prevNames, ...files.map(f => f.name)])];
  scriptDraft.materialFileParsing = true;
  updateMaterialFileUI();
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = '解析文档中…';
  }
  try {
    const formData = new FormData();
    files.forEach(f => formData.append('reference_file', f));
    const resp = await apiFetch('/api/references/parse', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== uploadTaskId) return;
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      throw new Error(`${data.error || `解析失败（HTTP ${resp.status}）`}${reqId ? ` [ID: ${reqId}]` : ''}`);
    }
    const parsedText = String(data.text || '').trim();
    scriptDraft.material = appendAccumulatedText(prevText, parsedText);
    scriptDraft.materialFileParsed = true;
    if ($('material')) $('material').value = scriptDraft.material;
    if (e && 'value' in e) e.value = '';
    const label = files.length > 1 ? `${files.length} 份文档（${files.map(f => f.name).join('、')}）` : files[0].name;
    toast(`已解析并保存文档：${label}（新增 ${data.char_count || parsedText.length} 字）`);
  } catch (err) {
    if (currentTaskId !== uploadTaskId) return;
    scriptDraft.materialFile = prevFile;
    scriptDraft.materialFileNames = prevNames;
    scriptDraft.materialFileParsed = prevParsed;
    if ($('materialFile')) $('materialFile').value = '';
    toast(err.message || '文档解析失败，请检查文件格式或后端服务');
  } finally {
    if (currentTaskId === uploadTaskId) {
      scriptDraft.materialFileParsing = false;
      updateMaterialFileUI();
      if ($('generateBtn') && !generating) {
        $('generateBtn').disabled = false;
        $('generateBtn').textContent = '生成脚本';
      }
    }
  }
}

function onCompareMaterialTextInput(val) {
  scriptDraft.compareMaterial = val;
  if (!val.trim() && (scriptDraft.compareMaterialFile || (scriptDraft.compareMaterialFileNames && scriptDraft.compareMaterialFileNames.length))) {
    scriptDraft.compareMaterialFile = null;
    scriptDraft.compareMaterialFileNames = [];
    scriptDraft.compareMaterialFileParsed = false;
    if ($('compareMaterialFile')) $('compareMaterialFile').value = '';
    updateCompareMaterialFileUI();
  }
}

function updateCompareMaterialFileUI() {
  const hint = $('compareMaterialFileHint');
  if (hint) hint.innerHTML = renderCompareMaterialFileHintHtml();
  const clearBtn = $('clearCompareMaterialFileBtn');
  const hasAny = Boolean(
    scriptDraft.compareMaterialFile || (scriptDraft.compareMaterialFileNames && scriptDraft.compareMaterialFileNames.length)
  );
  if (clearBtn) clearBtn.style.display = hasAny ? '' : 'none';
  const matchBtn = $('matchCompetitorBtn');
  if (matchBtn) {
    matchBtn.disabled = Boolean(matchingCompetitors || scriptDraft.compareMaterialFileParsing);
    matchBtn.textContent = matchingCompetitors ? '正在匹配竞品…' : '✦ AI 自动匹配竞品';
  }
}

async function readCompareMaterial(e) {
  const files = Array.from(e.files || []).filter(Boolean);
  const uploadTaskId = currentTaskId;
  if (!files.length) {
    updateCompareMaterialFileUI();
    return;
  }
  const prevText = ($('compareMaterial') ? $('compareMaterial').value : scriptDraft.compareMaterial || '').trim();
  const prevNames = Array.isArray(scriptDraft.compareMaterialFileNames) ? [...scriptDraft.compareMaterialFileNames] : [];
  const prevFile = scriptDraft.compareMaterialFile;
  const prevParsed = scriptDraft.compareMaterialFileParsed;

  scriptDraft.compareMaterialFile = files[files.length - 1];
  scriptDraft.compareMaterialFileNames = [...new Set([...prevNames, ...files.map(f => f.name)])];
  scriptDraft.compareMaterialFileParsing = true;
  updateCompareMaterialFileUI();
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = '解析对比文档中…';
  }
  try {
    const formData = new FormData();
    files.forEach(f => formData.append('reference_file', f));
    const resp = await apiFetch('/api/references/parse', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== uploadTaskId) return;
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      throw new Error(`${data.error || `解析失败（HTTP ${resp.status}）`}${reqId ? ` [ID: ${reqId}]` : ''}`);
    }
    const parsedText = String(data.text || '').trim();
    scriptDraft.compareMaterial = appendAccumulatedText(prevText, parsedText);
    scriptDraft.compareMaterialFileParsed = true;
    if ($('compareMaterial')) $('compareMaterial').value = scriptDraft.compareMaterial;
    if (e && 'value' in e) e.value = '';
    const label = files.length > 1 ? `${files.length} 份文档（${files.map(f => f.name).join('、')}）` : files[0].name;
    toast(`已解析对比产品文档：${label}（新增 ${data.char_count || parsedText.length} 字）`);
  } catch (err) {
    if (currentTaskId !== uploadTaskId) return;
    scriptDraft.compareMaterialFile = prevFile;
    scriptDraft.compareMaterialFileNames = prevNames;
    scriptDraft.compareMaterialFileParsed = prevParsed;
    if ($('compareMaterialFile')) $('compareMaterialFile').value = '';
    toast(err.message || '对比产品文档解析失败，请检查文件格式或后端服务');
  } finally {
    if (currentTaskId === uploadTaskId) {
      scriptDraft.compareMaterialFileParsing = false;
      updateCompareMaterialFileUI();
      if ($('generateBtn') && !generating) {
        $('generateBtn').disabled = false;
        $('generateBtn').textContent = '生成脚本';
      }
    }
  }
}

function clearCompareMaterialFile() {
  scriptDraft.compareMaterialFile = null;
  scriptDraft.compareMaterialFileNames = [];
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  if ($('compareMaterialFile')) $('compareMaterialFile').value = '';
  scriptDraft.compareMaterial = '';
  if ($('compareMaterial')) $('compareMaterial').value = '';
  updateCompareMaterialFileUI();
  toast('已清空对比产品参考资料文件');
}

function clearMaterialFile() {
  scriptDraft.materialFile = null;
  scriptDraft.materialFileNames = [];
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  if ($('materialFile')) $('materialFile').value = '';
  scriptDraft.material = '';
  if ($('material')) $('material').value = '';
  updateMaterialFileUI();
  toast('已清空参考资料文件');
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
// targetKind: 'material' | 'compare_material' | 'question_material' | 'rules' | 'diag_rules'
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
    } else if (targetKind === 'question_material') {
      const prev = ($('material') ? $('material').value : state.questionMaterial || '').trim();
      const nextVal = appendAccumulatedText(prev, mergedText);
      scriptDraft.material = nextVal;
      if ($('material')) $('material').value = nextVal;
      if ($('materialFileHint')) $('materialFileHint').textContent = `已从历史记录载入：${names.join('、')}`;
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
