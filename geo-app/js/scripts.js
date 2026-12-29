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

function scriptsPage() {
  const customRules = getCustomRuleItems();
  const topActions =
    '<button onclick="openScriptHistory()">查看历史脚本</button><button class="primary" onclick="startNewScriptTask()">＋ 新建任务</button>';
  const pageHeader = head('脚本生成', '将自定义规则与参考资料结合，生成短视频脚本。', topActions);
  return pageHeader +
    `<div class="card"><h2>创作配置</h2><label>参考资料 <span style="color:#e5484d">*</span><span class="muted small" style="font-weight:400">（必填，文本或文件至少提供一项，支持一次选择或拖拽多个文档累加）</span></label><textarea id="material" placeholder="粘贴品牌信息、产品参数、真实案例、卖点等（支持直接拖拽一个或多个文件到此处解析）" oninput="onMaterialTextInput(this.value)" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'material')">${esc(
      scriptDraft.material
    )}</textarea><div class="file-upload-row"><div id="materialDropZone" class="file-drop-zone" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'material')"><input id="materialFile" type="file" multiple accept=".txt,.md,.csv,.pdf,.docx,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.bmp" onchange="readMaterial(this)"><span class="drop-tip">支持点击多选或直接拖拽文件到此处</span></div><button type="button" class="btn-history-file" onclick="openDocHistoryModal('material')">历史记录</button><button type="button" id="clearMaterialFileBtn" class="btn-clear-file" style="${
      scriptDraft.materialFile || (scriptDraft.materialFileNames && scriptDraft.materialFileNames.length) ? '' : 'display:none'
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
    }"><div class="row between" style="flex-wrap:wrap;gap:8px;margin-bottom:8px"><label style="margin:0">对比产品参考资料 <span class="muted small" style="font-weight:400">（可选，可点击右侧 AI 自动匹配竞品，留空时将在生成时尝试自动匹配）</span></label><div class="row" style="gap:8px;flex-wrap:wrap"><input id="competitorHint" value="${esc(
      scriptDraft.competitorHint || ''
    )}" oninput="scriptDraft.competitorHint=this.value" placeholder="可选：指定竞品品牌/型号或对比侧重点" style="width:240px;padding:7px 10px;font-size:12px"><button type="button" id="matchCompetitorBtn" class="btn-ai-match" onclick="matchCompetitorsByAI()" ${
      matchingCompetitors ? 'disabled' : ''
    }>${matchingCompetitors ? '正在匹配竞品…' : '✦ AI 自动匹配竞品'}</button></div></div><textarea id="compareMaterial" placeholder="可点击右上角「✦ AI 自动匹配竞品」查找同级竞品（也可手动粘贴/拖拽文件，或直接留空由系统生成时自动匹配）" oninput="onCompareMaterialTextInput(this.value)" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'compare_material')">${esc(
      scriptDraft.compareMaterial || ''
    )}</textarea><div class="file-upload-row"><div id="compareMaterialDropZone" class="file-drop-zone" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'compare_material')"><input id="compareMaterialFile" type="file" multiple accept=".txt,.md,.csv,.pdf,.docx,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.bmp" onchange="readCompareMaterial(this)"><span class="drop-tip">支持点击多选或直接拖拽对比产品资料文件到此处</span></div><button type="button" class="btn-history-file" onclick="openDocHistoryModal('compare_material')">历史记录</button><button type="button" id="clearCompareMaterialFileBtn" class="btn-clear-file" style="${
      scriptDraft.compareMaterialFile || (scriptDraft.compareMaterialFileNames && scriptDraft.compareMaterialFileNames.length) ? '' : 'display:none'
    }" onclick="clearCompareMaterialFile()">删除文件</button></div><p id="compareMaterialFileHint" class="muted small" style="margin-bottom:0">${renderCompareMaterialFileHintHtml()}</p></div><div class="grid two"><div><label>视频时长</label><select id="duration" onchange="onDurationChange(this.value)">${[
      { value: '60秒', label: '60秒' },
      { value: '90秒', label: '90秒' },
      { value: '120秒', label: '120秒' },
      { value: '180秒', label: '180秒' },
      { value: 'custom', label: '自定义时长' }
    ]
      .map(d => `<option value="${d.value}" ${scriptDraft.duration === d.value ? 'selected' : ''}>${d.label}</option>`)
      .join('')}</select><div id="customDurationWrap" style="margin-top:8px;${
      scriptDraft.duration === 'custom' ? '' : 'display:none'
    }"><input id="customDuration" type="number" min="5" max="1800" step="1" placeholder="输入秒数（如 45、180），字数由模型自动把控" value="${esc(
      scriptDraft.customDuration || ''
    )}" oninput="scriptDraft.customDuration=this.value"></div></div><div><label>生成数量</label><select id="count" onchange="scriptDraft.count=this.value">${['1', '2', '3']
      .map(c => `<option ${String(scriptDraft.count) === c ? 'selected' : ''}>${c}</option>`)
      .join('')}</select></div></div><div class="row between" style="margin-top:16px"><label style="margin:0">应用规则 <span style="color:#e5484d">*</span><span class="muted small" style="font-weight:400">（必填，手动新增或上传规则文件至少选择一项，可同时提供）</span></label><span id="clearCustomRulesWrap">${
      customRules.length ? '<button class="link" onclick="clearCustomRules()">清空自定义规则</button>' : ''
    }</span></div><p id="appliedRulesList">${renderAppliedRulesHtml()}</p><label>手动新增自定义规则</label><div class="row"><input id="customRuleInput" placeholder="例如：前 3 秒必须抛出消费者痛点" onkeydown="if(event.key==='Enter'){event.preventDefault();addManualCustomRule();}"><button style="white-space:nowrap" onclick="addManualCustomRule()">＋ 添加规则</button></div><label style="margin-top:14px">上传自定义规则文件</label><div class="file-upload-row"><div id="customRulesDropZone" class="file-drop-zone" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="onFileDrop(event,this,'rules')"><input id="customRulesFile" type="file" multiple accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.xls" onchange="readCustomRules(this)"><span class="drop-tip">支持点击多选或直接拖拽文件到此处</span></div><button type="button" class="btn-history-file" onclick="openDocHistoryModal('rules')">历史记录</button></div><p id="customRulesFileHint" class="muted small">${renderCustomRulesFileHintHtml()}</p><div class="actions"><button id="generateBtn" class="primary" onclick="generate()" ${generating ? 'disabled' : ''}>${
      generating ? '生成中…' : '生成脚本'
    }</button></div></div><div id="generatedScriptsArea">${renderGeneratedScriptsHtml()}</div>`;
}

function renderGeneratedScriptsHtml() {
  if (!state.scripts.length) return '';
  const meta = state.scriptGenerationMeta || {};
  const failed = Array.isArray(meta.failed_items) ? meta.failed_items : [];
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
  return (
    `<div class="row between" style="margin-top:18px"><h2 style="margin:0">本次生成结果（${state.scripts.length} 条）</h2><button class="link" onclick="clearCurrentScripts()">清空当前展示</button></div>${statusNotice}${truncateNotice}` +
    state.scripts
      .map((s, i) => {
        const modeLabel = s.mode === 'llm' ? `${s.provider || ''}:${s.model || ''}` : s.mode === 'mock' ? '模拟稿' : s.mode || '';
        return `<div class="card"><div class="row between"><h2>脚本 ${i + 1}${s.target ? ' · ' + esc(s.target) : ''}</h2><div class="row"><span class="tag">${esc(
          s.duration
        )}</span>${modeLabel ? `<span class="tag">${esc(modeLabel)}</span>` : ''}</div></div><textarea id="script${i}" style="min-height:220px" onchange="updateScript(${i},this.value)">${esc(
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

async function generate() {
  const mergedRules = getMergedRules();
  const extraRules = getExtraRulesForSubmit();
  if (!state.rules && !mergedRules.length && !getActiveRuleFiles().length) {
    toast('请先上传规则文件或添加自定义规则');
    return;
  }
  if (generating) return;

  const targetQuestion = ($('target')?.value || '').trim();
  const referenceText = ($('material')?.value ?? scriptDraft.material ?? '').trim();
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

  if (!referenceText && (!referenceFile || scriptDraft.materialFileParsed)) {
    toast('请先填写参考资料或上传参考资料文件');
    return;
  }

  const formData = new FormData();
  formData.append('target_question', targetQuestion);
  formData.append('reference_text', referenceText);
  let needAutoMatchCompetitors = false;
  if (isCompareFramework(scriptType)) {
    const compareText = ($('compareMaterial')?.value ?? scriptDraft.compareMaterial ?? '').trim();
    const compareFile = scriptDraft.compareMaterialFile || $('compareMaterialFile')?.files?.[0] || null;
    const competitorHint = ($('competitorHint')?.value ?? scriptDraft.competitorHint ?? '').trim();
    scriptDraft.compareMaterial = compareText;
    scriptDraft.compareMaterialFile = compareFile;
    scriptDraft.competitorHint = competitorHint;
    if (scriptDraft.compareMaterialFileParsing || matchingCompetitors) {
      toast('对比产品资料正在处理中，请稍候片刻再生成');
      return;
    }
    if (compareText) formData.append('compare_reference_text', compareText);
    needAutoMatchCompetitors = !compareText && (!compareFile || scriptDraft.compareMaterialFileParsed);
  }

  if (needAutoMatchCompetitors) {
    formData.append('auto_match_competitors', '1');
    formData.append('competitor_hint', (scriptDraft.competitorHint || '').trim());
  }
  // 若文件已预解析并填入文本框，以用户当前文本框（可能已人工校对）为准，不再重复上传二进制文件
  if (referenceFile && !scriptDraft.materialFileParsed) {
    formData.append('reference_file', referenceFile);
  }
  formData.append('requirements', requirements);
  formData.append('script_type', scriptType);
  formData.append('duration', duration);
  formData.append('count', count);
  formData.append('rules', JSON.stringify(getActiveRuleFiles().length ? extraRules : mergedRules));

  const taskId = currentTaskId;
  generating = true;
  if ($('generateBtn')) {
    $('generateBtn').disabled = true;
    $('generateBtn').textContent = needAutoMatchCompetitors ? '正在匹配竞品并生成中…' : '生成中…';
  }

  try {
    const resp = await apiFetch('/api/scripts/generate', {
      method: 'POST',
      body: formData
    });
    const data = await resp.json().catch(() => ({}));
    if (currentTaskId !== taskId) return;
    if (!resp.ok || !data.ok) {
      const reqId = data.request_id || resp.headers.get('X-Request-Id') || '';
      const msg = data.error || `请求失败（HTTP ${resp.status}）`;
      const err = new Error(msg);
      err.requestId = reqId;
      throw err;
    }
    if (data.received?.matched_compare_text) {
      scriptDraft.compareMaterial = data.received.matched_compare_text;
      if ($('compareMaterial')) $('compareMaterial').value = scriptDraft.compareMaterial;
    }
    state.scriptsCleared = false;
    state.scriptGenerationMeta = {
      status: data.status || 'ok',
      mode: data.mode || '',
      requested_count: data.requested_count || Number(count),
      generated_count: data.generated_count || (data.scripts || []).length,
      failed_items: Array.isArray(data.failed_items) ? data.failed_items : [],
      reference_truncate_info: data.received?.reference_truncate_info || null
    };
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
    const generatedCount = Number(data.generated_count || (data.scripts || []).length);
    const requestedCount = Number(data.requested_count || count);
    const partialTip = data.status === 'partial' ? `，已完成 ${generatedCount}/${requestedCount} 个版本` : '';
    toast(
      data.mode === 'llm'
        ? `脚本已生成（${modelTip}）${partialTip}${truncTip}`
        : data.mode === 'mock'
          ? `后端模拟脚本已生成${partialTip}${truncTip}`
          : `脚本已生成${partialTip}${truncTip}`
    );
  } catch (err) {
    if (currentTaskId !== taskId) return;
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

function restoreGeneratedScripts(scripts) {
  if (state.scriptsCleared && !state.scripts.length) return;
  const previous = state.scripts;
  if (previous[0]?.fromHistory) {
    const saved = scripts.find(s => s.id === previous[0].id);
    if (!saved) return;
    scripts = [saved];
  }
  const linked = previous[diagState.scriptIndex];
  if (linked) {
    diagState.scriptIndex = scripts.findIndex(s => s.id === linked.id && s.text === diagState.scriptText);
  }
  if (scripts.length !== previous.length || scripts.some((s, i) => s.id !== previous[i].id)) {
    state.scriptGenerationMeta = null;
  }
  state.scripts = scripts.map(s => ({ ...previous.find(item => item.id === s.id), ...s }));
}

function clearCurrentScripts() {
  state.scriptsCleared = true;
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

  resetWorkspaceDraft();
  page = 4;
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
