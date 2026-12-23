let mode = 'manual';
const pendingQuestionWrites = new Map();
const Q_TYPES = [
  { value: 'generic', label: '通用型' },
  { value: 'brand', label: '品牌定向型' }
];
const Q_INTENTS = ['购买决策', '产品对比', '功能了解', '场景适配', '痛点避坑', '价格预算', '操作指导', '故障解决'];
const Q_AI_SOURCE = 'AI 智能推荐';
const Q_MANUAL_SOURCE = '手动上传';
const Q_AI_SOURCE_ALIASES = new Set([Q_AI_SOURCE, '智能推荐', '系统推荐']);
const Q_COUNTS = [3, 5, 10];
const Q_DEFAULT_COUNT = 5;

let recommendType = Q_TYPES[0].value;
let recommendCount = Q_DEFAULT_COUNT;

function qTypeLabel(type) {
  return (Q_TYPES.find(option => option.value === type) || Q_TYPES[0]).label;
}

function questionTextKey(text) {
  // White_Space 加上 Python isspace() 的额外控制符及 BOM，与后端只用于比较的键保持一致。
  return String(text || '').normalize('NFKC').toLowerCase().replace(/[\p{White_Space}\p{P}\u001c-\u001f\ufeff]/gu, '');
}

function wordType(word) {
  if (Q_TYPES.some(option => option.value === word.type)) return word.type;
  const brand = questionTextKey(state.brand);
  return brand && questionTextKey(word.text).includes(brand) ? 'brand' : 'generic';
}

function normalizeSource(raw) {
  const text = String(raw || '').trim();
  return Q_AI_SOURCE_ALIASES.has(text) ? Q_AI_SOURCE : Q_MANUAL_SOURCE;
}

function taskQuestionMode() {
  if (!state.words.length) return '';
  return state.words.some(w => normalizeSource(w.source) === Q_AI_SOURCE) ? 'ai' : 'manual';
}

function hasCompleteTaskMeta() {
  return Boolean(state.name && state.category && state.brand && state.product);
}

function qPager(pageNo, total, limit) {
  const last = Math.ceil(total / limit);
  if (last <= 1) return '';
  return `<div class="row between qPager"><span>共 ${total} 条 · 第 ${pageNo} / ${last} 页</span><div class="row"><button type="button" ${
    pageNo <= 1 ? 'disabled' : ''
  } onclick="qRefresh(${pageNo - 1})">上一页</button><button type="button" ${
    pageNo >= last ? 'disabled' : ''
  } onclick="qRefresh(${pageNo + 1})">下一页</button></div></div>`;
}

function normalizeIntent(raw) {
  const text = String(raw || '').trim();
  return Q_INTENTS.includes(text) ? text : '';
}

function qRows() {
  const disabled = pendingQuestionWrites.has(currentTaskId) ? 'disabled' : '';
  const rows = state.words.map((w, i) => ({
    w,
    i,
    type: wordType(w),
    intent: normalizeIntent(w.intent),
    source: normalizeSource(w.source)
  }));
  const maxPage = Math.max(1, Math.ceil(rows.length / 5));
  qPage = Math.max(1, Math.min(qPage, maxPage));
  const listHtml = rows
    .slice((qPage - 1) * 5, qPage * 5)
    .map(({ w, i, type, intent, source }) => `<div class="qRecord">
        <div><strong>${esc(w.text)}</strong><small>${esc(source)}</small></div>
        <div class="qIntent">${intent ? `<span class="qIntentTag">${esc(intent)}</span>` : '<span class="muted">—</span>'}</div>
        <span class="qBadge ${type === 'brand' ? 'qBrand' : ''}">${qTypeLabel(type)}</span>
        <div class="qOps"><button type="button" class="link" onclick="editWord(${i})" ${disabled}>编辑</button><button type="button" class="link subtle" onclick="removeWord(${i})" ${disabled}>删除</button></div>
      </div>`)
    .join('');

  return `<div class="qHeader"><span>提问词</span><span>用户意图</span><span>类型</span><span>操作</span></div>
    ${listHtml || '<div class="empty">手动上传或使用 AI 智能推荐后，本次任务的提问词将显示在这里</div>'}
    ${qPager(qPage, rows.length, 5)}`;
}

function qRefresh(n) {
  qPage = n;
  if ($('qRows')) $('qRows').innerHTML = qRows();
}

function hasCurrentAIRecommendation() {
  return taskQuestionMode() === 'ai';
}

function qAI() {
  const typeOpts = Q_TYPES.map(
    t => `<option value="${t.value}" ${recommendType === t.value ? 'selected' : ''}>${t.label}</option>`
  ).join('');
  const countOpts = Q_COUNTS.map(
    n => `<option value="${n}" ${recommendCount === n ? 'selected' : ''}>${n} 条</option>`
  ).join('');
  const pendingWrite = pendingQuestionWrites.get(currentTaskId);
  const lockedByManual = taskQuestionMode() === 'manual';
  const disabled = pendingWrite || lockedByManual ? 'disabled' : '';
  const actionLabel = hasCurrentAIRecommendation() ? '重新推荐' : '生成推荐提问词';
  const progressLabel = pendingWrite === 'recommend' ? '智能生成中…' : '清单同步中…';

  return `<div class="qLine row between"><b>推荐设置</b><span class="tag">${Q_AI_SOURCE}</span></div>
    <div class="recommendSettings">
      <label>提问词类型<select id="recommendType" onchange="changeRecommendation()" ${disabled}>${typeOpts}</select></label>
      <label>生成数量上限<select id="recommendCount" onchange="changeRecommendation()" ${disabled}>${countOpts}</select></label>
    </div>
    <div class="qFlow"><span>任务信息</span> → <span>模型推荐</span> → <span>去重筛选</span></div>
    ${
      lockedByManual
        ? '<p class="qModeLock">当前任务已使用手动上传，不支持再使用 AI 智能推荐；如需使用 AI 推荐请点击右上角「＋ 新建任务」。</p>'
        : '<p class="muted">根据任务信息生成指定类型的提问词（通用型不含品牌名与具体产品名称），入库后显示在下方清单；点击「重新推荐」将直接更新当前任务。</p>'
    }
    <button type="button" class="primary qMain" onclick="recommend()" ${disabled}>${pendingWrite ? progressLabel : actionLabel}</button>`;
}

function changeRecommendation() {
  capture();
  if ($('recommendType')) recommendType = $('recommendType').value;
  if ($('recommendCount')) recommendCount = Number($('recommendCount').value) || Q_DEFAULT_COUNT;
  render();
}

function wordsPage() {
  const name = esc(state.name || '新建分析任务');
  const manual = mode === 'manual';
  const pendingWrite = pendingQuestionWrites.get(currentTaskId);
  const lockedMode = taskQuestionMode();
  const manualLocked = lockedMode === 'ai';
  const disabled = pendingWrite ? 'disabled' : '';
  const manualDisabled = pendingWrite || manualLocked ? 'disabled' : '';
  const hasRules = Boolean(state.rules || getActiveRuleFiles().length || getMergedRules().length);
  const reqMark = manual ? '' : ' <em class="req">*</em>';
  const ready = state.confirmed && hasRules;
  const completed = [
    state.confirmed,
    state.collected,
    hasRules,
    ready && state.scripts.length,
    ready && diagState.scriptApproved,
    ready && diagState.videoApproved,
    state.report
  ];
  const count = state.words.length;

  return `<section class="card focus context">
    <div class="row between currentline">
      <div class="row contextual">
        ${icon('folder')}<h1 title="${name}">${name}</h1>
        <span class="tag ${state.report ? 'green' : ''}">${state.confirmed ? stage(state) : '待确认提问词'}</span>
      </div>
      <div class="row quick">
        <button type="button" class="link" onclick="go(8)">切换任务</button>
        <button type="button" onclick="archive()">保存任务</button>
      </div>
    </div>
    ${steps(completed)}
  </section>
  <section class="card formCard qInfo">
    <div class="row between cardTop">
      <div><h2>任务信息</h2></div>
      <button type="button" class="link" onclick="newTask()">＋ 新建任务</button>
    </div>
    <div class="grid taskInputs">
      <div>${field('task', `任务名称${reqMark}`, state.name, '例如：空调节能选购指南')}</div>
      <div>${field('category', `品类${reqMark}`, state.category, '例如：空调')}</div>
      <div>${field('brand', `品牌${reqMark}`, state.brand, '例如：海尔')}</div>
      <div>${field('product', `产品名称${reqMark}`, state.product, '例如：云溪系列空调')}</div>
    </div>
  </section>
  <div class="qStack qLayout">
    <section class="card qAdd">
      <h2>添加提问词</h2>
      <div class="switcher">
        <button type="button" class="${manual ? 'sel' : ''}" aria-pressed="${manual}" onclick="switchMode('manual')">手动上传</button>
        <button type="button" class="${manual ? '' : 'sel'}" aria-pressed="${!manual}" onclick="switchMode('ai')">AI 智能推荐</button>
      </div>
      ${manual ? `
        <div class="row between wrap qLine">
          <b>批量输入</b>
        </div>
        <textarea id="words" aria-label="批量输入提问词" placeholder="每行一个问题，例如：&#10;卧室空调怎么选更省电？&#10;海尔云溪空调适合小户型吗？" oninput="state.manualDraft=this.value" ${manualDisabled}>${esc(state.manualDraft || '')}</textarea>
        ${
          manualLocked
            ? '<p class="qModeLock">当前任务已使用 AI 智能推荐，不支持再手动追加；如需手动输入请点击右上角「＋ 新建任务」。</p>'
            : '<p class="muted">每行输入一个问题，添加时自动去重。</p>'
        }
        <button type="button" class="primary qMain" onclick="addWords()" ${manualDisabled}>${pendingWrite ? '处理中…' : '＋ 添加提问词'}</button>` : qAI()}
    </section>
    <section class="card qList">
      <div class="row between cardTop">
        <h2>提问词清单 <small>${count}</small></h2>
        <span class="tag ${state.confirmed ? 'green' : 'orange'}">${state.confirmed ? '已确认' : '待确认'}</span>
      </div>
      <div id="qRows">${qRows()}</div>
      <div class="actions">
        <button type="button" class="outline" onclick="confirmWords(3)" ${disabled}>${icon('upload')} 使用已有规则</button>
        <button type="button" class="primary" onclick="confirmWords()" ${disabled}>${state.confirmed ? '进入视频采集' : '确认提问词并进入采集'} ${icon('arrow')}</button>
      </div>
    </section>
  </div>`;
}

function switchMode(m) {
  capture();
  mode = m;
  render();
}

function collectNewQuestions(words, currentWords) {
  const seen = new Set(currentWords.map(word => questionTextKey(word.text)));
  const added = [];
  let skipped = 0;
  for (const word of words) {
    const text = word.text.trim();
    if (!text) continue;
    const key = questionTextKey(text);
    if (!key || seen.has(key)) {
      skipped += 1;
      continue;
    }
    seen.add(key);
    added.push({
      id: word.id ?? null,
      text,
      source: normalizeSource(word.source),
      type: wordType(word),
      intent: normalizeIntent(word.intent)
    });
  }
  return { added, skipped };
}

function isCurrentQuestionTask(task, taskId) {
  return task === state && taskId === currentTaskId;
}

function questionTaskPayload(task, taskId) {
  return { task_id: taskId, task_name: task.name, category: task.category, brand: task.brand, product: task.product };
}

async function runQuestionWrite(kind, write) {
  const task = state;
  const taskId = currentTaskId;
  // PUT 写入整份清单：同一任务有写入在途时，不用旧清单发起另一次写入。
  if (pendingQuestionWrites.has(taskId)) return false;
  pendingQuestionWrites.set(taskId, kind);
  try {
    if (page === 1) render();
    return await write(task, taskId);
  } finally {
    pendingQuestionWrites.delete(taskId);
    if (page === 1 && isCurrentQuestionTask(task, taskId)) {
      capture();
      render();
    }
  }
}

async function syncTaskQuestionsToServer(words, onSaved) {
  const questions = words.map(word => ({
    text: word.text,
    type: wordType(word),
    intent: normalizeIntent(word.intent),
    source: normalizeSource(word.source)
  }));
  return runQuestionWrite('sync', async (task, taskId) => {
    try {
      const response = await apiFetch('/api/questions', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...questionTaskPayload(task, taskId), questions })
      });
      if (response.status === 401) return false;
      const data = await response.json();
      if (!isCurrentQuestionTask(task, taskId)) return false;
      if (!response.ok || !data.ok || !Array.isArray(data.questions)) {
        toast(data.error || '提问词同步入库失败');
        return false;
      }
      task.words = data.questions;
      invalidate();
      onSaved?.(data);
      return true;
    } catch {
      if (isCurrentQuestionTask(task, taskId)) toast('提问词同步入库失败，请检查网络后重试');
      return false;
    }
  });
}

async function addWords() {
  if (pendingQuestionWrites.has(currentTaskId)) return false;
  capture();
  if (taskQuestionMode() === 'ai') {
    toast('当前任务已使用 AI 智能推荐，不支持再手动追加，请新建任务');
    return false;
  }
  const draft = state.manualDraft;
  const manualWords = draft.split('\n').map(text => ({ text, source: Q_MANUAL_SOURCE }));
  const { added, skipped } = collectNewQuestions(manualWords, state.words);
  if (!added.length) {
    toast('没有可添加的新提问词，请检查空行或重复项');
    return true;
  }
  const addedKeys = new Set(added.map(word => questionTextKey(word.text)));
  return syncTaskQuestionsToServer([...added, ...state.words], data => {
    const input = $('words');
    // 不清除等待同步时新输入的草稿。
    if (state.manualDraft === draft && (!input || input.value === draft)) {
      state.manualDraft = '';
      if (input) input.value = '';
    }
    qPage = 1;
    const savedCount = data.questions.filter(word => addedKeys.has(questionTextKey(word.text))).length;
    toast(`已新增并入库 ${savedCount} 条${skipped ? `，跳过 ${skipped} 条重复或无效内容` : ''}`);
  });
}

async function recommend() {
  if (pendingQuestionWrites.has(currentTaskId)) return;
  capture();
  if (taskQuestionMode() === 'manual') {
    return toast('当前任务已使用手动上传，不支持再使用 AI 智能推荐，请新建任务');
  }
  if (!hasCompleteTaskMeta()) {
    return toast('请完整填写任务名称、品类、品牌和产品名称');
  }
  const replace = hasCurrentAIRecommendation();
  const requestedType = recommendType;
  const requestedCount = recommendCount;
  return runQuestionWrite('recommend', async (task, taskId) => {
    try {
      const response = await apiFetch('/api/questions/recommend', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...questionTaskPayload(task, taskId),
          question_type: requestedType,
          count: requestedCount,
          replace
        })
      });
      if (response.status === 401) return;
      const data = await response.json();
      if (!isCurrentQuestionTask(task, taskId)) return;
      if (!response.ok || !data.ok || !Array.isArray(data.questions)) {
        return toast(data.error || '提问词推荐失败，请稍后重试');
      }
      const manualWords = task.words.filter(word => normalizeSource(word.source) === Q_MANUAL_SOURCE);
      const manualKeys = new Set(manualWords.map(word => questionTextKey(word.text)));
      const { added } = collectNewQuestions(data.questions, manualWords);
      task.words = [...added.filter(word => !manualKeys.has(questionTextKey(word.text))), ...manualWords];
      qPage = 1;
      invalidate();
      const actionLabel = replace ? '已重新推荐，本次入库' : '已完成推荐，本次入库';
      toast(`${actionLabel} ${data.saved_count} 条${qTypeLabel(data.question_type)}提问词`);
    } catch {
      if (isCurrentQuestionTask(task, taskId)) toast('提问词推荐失败，请检查网络后重试');
    }
  });
}

function editWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  capture();
  const word = state.words[index];
  const intent = normalizeIntent(word.intent);
  const intentOpts = Q_INTENTS.map(value => `<option value="${value}" ${intent === value ? 'selected' : ''}>${value}</option>`).join('');
  modal(
    '编辑提问词',
    field('editQ', '提问词', word.text) +
      `<label for="editIntent">用户意图（选填）</label><select id="editIntent"><option value="">不指定</option>${intentOpts}</select>` +
      `<div class="actions"><button type="button" class="primary" onclick="commitWord(${index})">保存修改</button></div>`
  );
  $('editQ').focus();
}

async function commitWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  capture();
  const editor = $('editQ');
  if (!editor) return;
  const text = editor.value.trim();
  const intentInput = $('editIntent');
  const intent = normalizeIntent(intentInput?.value);
  const key = questionTextKey(text);
  if (!key || state.words.some((word, wordIndex) => wordIndex !== index && questionTextKey(word.text) === key)) {
    return toast('提问词为空或已重复');
  }
  const previous = state.words[index];
  if (previous.text === text && normalizeIntent(previous.intent) === intent) {
    closeModal();
    render();
    return;
  }
  const words = state.words.slice();
  words[index] = { ...previous, text, intent, type: wordType({ text }) };
  editor.readOnly = true;
  if (intentInput) intentInput.disabled = true;
  try {
    return await syncTaskQuestionsToServer(words, () => {
      if ($('editQ') === editor) closeModal();
    });
  } finally {
    editor.readOnly = false;
    if (intentInput) intentInput.disabled = false;
  }
}

async function removeWord(index) {
  if (pendingQuestionWrites.has(currentTaskId) || !state.words[index]) return;
  if (!confirm('确认删除这条提问词？')) return;
  capture();
  return syncTaskQuestionsToServer(state.words.filter((_, wordIndex) => wordIndex !== index));
}

async function confirmWords(dest = 2) {
  if (pendingQuestionWrites.has(currentTaskId)) return;
  capture();
  const task = state;
  const draft = task.manualDraft;
  if (mode === 'manual' && draft.trim()) {
    if (!(await addWords())) return;
    if (task !== state || (task.manualDraft.trim() && task.manualDraft !== draft)) return;
  }
  if (!task.words.length) {
    toast('请先添加提问词');
    return;
  }
  if (taskQuestionMode() === 'ai' && !hasCompleteTaskMeta()) {
    toast('请完整填写任务名称、品类、品牌和产品名称');
    return;
  }
  task.confirmed = true;
  if (!ENABLED_PAGES.has(dest)) render();
  go(dest);
}
