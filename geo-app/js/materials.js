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

function updateMaterialFileUI() {
  if ($('materialFileHint')) $('materialFileHint').innerHTML = renderMaterialFileHintHtml();
  const clearBtn = $('clearMaterialFileBtn');
  if (clearBtn) clearBtn.style.display = scriptDraft.materialFile ? '' : 'none';
  if ($('qOk') && $('materialFile')) $('qOk').textContent = scriptDraft.materialFileParsing ? '解析产品资料中…' : '生成并加入清单　→';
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
  const uploadTaskId = currentTaskId;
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
    formData.append('reference_file', file);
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
    scriptDraft.material = data.text || '';
    scriptDraft.materialFileParsed = true;
    if ($('material')) $('material').value = scriptDraft.material;
    toast(`已解析并保存文档：${file.name}（共 ${data.char_count || scriptDraft.material.length} 字）`);
  } catch (err) {
    if (currentTaskId !== uploadTaskId) return;
    scriptDraft.materialFile = null;
    scriptDraft.materialFileParsed = false;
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
    formData.append('reference_file', file);
    const resp = await apiFetch('/api/references/parse', {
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
