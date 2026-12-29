const pendingQuestionWrites = new Map();
const Q_AI_SOURCE = 'AI 智能推荐';
const Q_MANUAL_SOURCE = '手动上传';
const Q_AI_SOURCE_ALIASES = new Set([Q_AI_SOURCE, '智能推荐', '系统推荐']);
const Q_COUNTS = [3, 5, 10];
const Q_SOURCES = ['全部', '手动添加', 'AI 生成'];
const Q_MATERIAL_ACCEPT = '.txt,.md,.csv,.pdf,.docx,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.bmp';
const Q_MATERIAL_EXT_RE = /\.(txt|md|csv|pdf|docx|xlsx|xls|png|jpe?g|webp|bmp)$/i;
const Q_MAX_MATERIAL_BYTES = 20 * 1024 * 1024;
let recommendType = 'generic';
let recommendCount = 5;
let qTab = 0;

function questionTextKey(text) {
  return String(text || '').normalize('NFKC').toLowerCase().replace(/[\p{White_Space}\p{P}\u001c-\u001f\ufeff]/gu, '');
}

function wordType(word) {
  const text = questionTextKey(word.text);
  return [state.brand, state.product].map(questionTextKey).some(key => key && text.includes(key)) ? 'brand' : 'generic';
}

function normalizeSource(raw) {
  return Q_AI_SOURCE_ALIASES.has(String(raw || '').trim()) ? Q_AI_SOURCE : Q_MANUAL_SOURCE;
}

function qSourceIndex(word) {
  return normalizeSource(word.source) === Q_AI_SOURCE ? 2 : 1;
}

function taskQuestionMode() {
  if (!state.words.length) return '';
  return qSourceIndex(state.words[0]) === 2 ? 'ai' : 'manual';
}

function qOptions(items, value) {
  return [...new Set(items.filter(Boolean))].map(item => `<option value="${esc(item)}" ${item === value ? 'selected' : ''}>${esc(item)}</option>`).join('');
}

function qActiveIntents() {
  return [...new Set(state.words.map(w => String(w.intent || '').trim()).filter(Boolean))];
}

function qSelected() {
  return state.words.filter(w => w.checked);
}

function qIcon(ai, size = 30) {
  const path = ai ? 'M10 2Q11 11 20 12Q11 13 10 22Q9 13 0 12Q9 11 10 2M20 0Q20 4 24 5Q20 6 20 10Q19 6 15 5Q19 4 20 0' : 'M12 4H3v17h17v-9M9 15l1-4 9-9 3 3-9 9z';
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${ai ? 'currentColor' : 'none'}" stroke="${ai ? 'none' : 'currentColor'}" stroke-width="1.6" aria-hidden="true"><path d="${path}"/></svg>`;
}

function qStatus() {
  return !state.words.length ? '待添加提问词' : state.confirmed ? '已确认提问词' : '待确认提问词';
}

function wordsPage() {
  const count = state.words.length;
  const mode = taskQuestionMode();
  const profile = [state.category, state.brand, state.product].filter(Boolean).join('　/　');
  const stepNav = names
    .slice(1, 8)
    .map((name, i) => {
      const stepPage = i + 1;
      const enabled = ENABLED_PAGES.has(stepPage);
      const cls = stepPage === page ? ' class="on"' : enabled ? ' class="enabled"' : '';
      const attrs = enabled && stepPage !== page ? ` role="button" tabindex="0" onclick="go(${stepPage})"` : !enabled ? ' title="功能暂未开放"' : '';
      return `<span${cls}${attrs}><b>${stepPage}</b>${name}</span>`;
    })
    .join('<em></em>');
  return `<div class="qManager${count ? '' : ' empty'}">
    <section id="summary"><div class="row"><h2>${esc(state.name || '新建分析任务')}</h2><span class="tag blue" id="statusTag">${qStatus()}</span><span id="profile">${esc(profile)}</span>
      <button class="link" onclick="qSettings()">编辑信息</button><button class="end link" onclick="qSwitch()">切换任务</button><button onclick="qSettings(true)">＋ 新建任务</button></div><nav>${stepNav}</nav></section>
    <section><div class="row title"><h1>提问词清单 <span class="tag blue" id="numRows">${count}</span></h1>
      <button class="end link" onclick="qExport()">↓ 导出清单</button>
      <button onclick="qManual()" ${mode === 'ai' ? 'disabled title="此任务仅可追加 AI 生成的提问词"' : ''}>${qIcon(false, 18)}手动添加</button>
      <button class="primary" onclick="qGenerate()" ${mode === 'manual' ? 'disabled title="此任务仅可手动追加提问词"' : ''}>✦　AI 智能生成</button></div>
      <div id="start"><h2>当前任务还没有提问词</h2><div class="muted">选择一种方式添加提问词，后续可按同一方式随时补充。</div><div class="choices">
        <button onclick="qManual()">${qIcon(false)}<b>手动添加</b><small>直接输入或批量粘贴提问词，每行一条，单次最多添加 10 条。</small><span>输入提问词　→</span></button>
        <button onclick="qGenerate()">${qIcon(true)}<b>AI 智能生成</b><small>上传或填写产品资料，生成通用或品牌定向提问词，生成后直接加入清单。</small><span>设置生成条件　→</span></button></div></div>
      <div class="row" style="padding:0 20px;border-bottom:1px solid #edf0f5"><div id="tabs"></div></div>
      <div class="tools"><input id="query" type="search" placeholder="搜索提问词" oninput="qRefresh()"><select id="kind" onchange="qRefresh()"><option value="">全部类型</option><option value="generic">通用</option><option value="brand">品牌定向</option></select>
        <select id="intent" onchange="qRefresh()"><option value="">全部意图</option>${qOptions(qActiveIntents())}</select><button class="link" onclick="qReset()">重置</button><small class="end" id="total"></small></div>
      <div class="scroll"><table><thead><tr><th><input id="all" type="checkbox" aria-label="全选筛选结果" onchange="qCheck(qVisible(),this.checked)"></th><th>提问词</th><th>用户意图</th><th>提问词类型</th><th>来源</th><th>操作</th></tr></thead><tbody id="list"></tbody></table></div></section>
    <footer><span id="chosen"></span><button class="link" onclick="qCheck(state.words,false)">取消选择</button><button id="del" class="link danger" onclick="qRemove(qSelected())">批量删除</button><small class="end">选择范围仅保存到当前浏览器</small><button class="primary" id="next" onclick="qReview()">确认提问词，进入视频采集　→</button></footer></div>`;
}

function qReset() {
  qTab = 0;
  for (const id of ['query', 'kind', 'intent']) $(id).value = '';
  qRefresh();
}

function qVisible() {
  const query = $('query').value.toLowerCase();
  const kind = $('kind').value;
  const intent = $('intent').value;
  return state.words.filter(w => (!qTab || qSourceIndex(w) === qTab) && (!kind || wordType(w) === kind) &&
    (!intent || String(w.intent || '').trim() === intent) && w.text.toLowerCase().includes(query));
}

function qRefresh() {
  $('statusTag').textContent = qStatus();
  const intentSelect = $('intent');
  if (intentSelect) {
    const activeIntents = qActiveIntents();
    const prevIntent = activeIntents.includes(intentSelect.value) ? intentSelect.value : '';
    intentSelect.innerHTML = `<option value="">全部意图</option>${qOptions(activeIntents, prevIntent)}`;
    intentSelect.value = prevIntent;
  }
  $('tabs').innerHTML = Q_SOURCES.map((name, i) => `<button class="tab ${qTab === i ? 'active' : ''}" onclick="qTab=${i};qRefresh()">${name}　${state.words.filter(w => !i || qSourceIndex(w) === i).length}</button>`).join('');
  const visible = qVisible();
  const indices = new Map(state.words.map((w, i) => [w, i]));
  $('list').innerHTML = visible.map((w, i) => {
    const index = indices.get(w);
    const ai = qSourceIndex(w) === 2;
    const brand = wordType(w) === 'brand';
    const intentLabel = String(w.intent || '').trim();
    const intentCell = intentLabel ? `<span class="tag">${esc(intentLabel)}</span>` : '<span class="muted">—</span>';
    return `<tr><td><input type="checkbox" aria-label="选择第${i + 1}条" ${w.checked ? 'checked' : ''} onchange="qCheck([state.words[${index}]],this.checked)"></td><td>${esc(w.text)}</td><td>${intentCell}</td><td><span class="tag ${brand ? 'purple' : 'blue'}">${brand ? '品牌定向' : '通用'}</span></td><td style="color:${ai ? '#3769dc' : '#77849b'}">${ai ? '✦ AI 生成' : '手动添加'}</td><td><button class="link" onclick="qEdit(${index})">编辑</button><button class="link muted" onclick="qRemove([state.words[${index}]])">删除</button></td></tr>`;
  }).join('') || '<tr><td colspan="6" style="text-align:center;padding:55px">暂无匹配的提问词，请调整筛选条件或添加提问词</td></tr>';
  const n = visible.filter(w => w.checked).length;
  $('all').checked = n > 0 && n === visible.length;
  $('all').indeterminate = n > 0 && n < visible.length;
  $('total').textContent = `共 ${visible.length} 条`;
  const selected = qSelected().length;
  $('chosen').textContent = `已选 ${selected} 条`;
  $('del').disabled = $('next').disabled = !selected;
}

function qCheck(words, checked) {
  for (const w of words) w.checked = checked;
  invalidate();
  qSave();
  qRefresh();
}

function qDrawer(title, html, action, submit) {
  $('qDialog')?.remove();
  const dialog = document.createElement('dialog');
  dialog.id = 'qDialog';
  dialog.className = 'qDrawer';
  dialog.setAttribute('aria-label', title);
  dialog.innerHTML = `<div class="row"><h2>${esc(title)}</h2><button class="link end" aria-label="关闭" onclick="this.closest('dialog').close()">✕</button></div>${html}<p id="qErr" role="alert"></p><div class="row"><button class="end" onclick="this.closest('dialog').close()">取消</button><button id="qOk" class="primary">${action}</button></div>`;
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.oncancel = e => { if (pendingQuestionWrites.has(currentTaskId)) e.preventDefault(); };
  $('qOk').onclick = async () => {
    if (pendingQuestionWrites.has(currentTaskId)) return;
    $('qErr').textContent = '';
    const controls = dialog.querySelectorAll('button,input,textarea,select');
    controls.forEach(el => el.disabled = true);
    try {
      await submit();
    } catch (err) {
      if (dialog.isConnected) $('qErr').textContent = err.message || '操作失败，请稍后重试';
    } finally {
      controls.forEach(el => el.disabled = false);
    }
  };
  dialog.showModal();
}

function qStorageKey() {
  return `geoQuestions:${currentUser.id || currentUser.username}`;
}

function qTasks() {
  return JSON.parse(localStorage.getItem(qStorageKey()) || '{}');
}

function qRestoreQuestions(task) {
  if (!task && !state.words.length) return;
  // 数据库只存正文和类型，保留浏览器里的意图、来源、勾选及新词置顶顺序。
  const saved = new Map((task?.words || []).map(w => [questionTextKey(w.text), w]));
  const retained = [];
  for (const word of state.words) {
    const key = questionTextKey(word.text);
    if (!saved.has(key)) continue;
    retained.push({ ...word, ...saved.get(key) });
    saved.delete(key);
  }
  if (saved.size || retained.length !== state.words.length) state.confirmed = false;
  const source = state.words[0]?.source || Q_AI_SOURCE;
  const added = Array.from(saved.values(), w => ({ ...w, source, checked: false }));
  Object.assign(state, task, { words: [...added, ...retained] });
  qSave();
}

function qSave() {
  try {
    const tasks = qTasks();
    const { taskId, name, category, brand, product, words, confirmed, created, questionMaterial } = state;
    tasks[taskId] = { taskId, name, category, brand, product, words, confirmed, created, questionMaterial };
    localStorage.setItem(qStorageKey(), JSON.stringify(tasks));
    $('headerModeTag').textContent = '自动保存';
  } catch {
    $('headerModeTag').textContent = '本地保存失败，请导出清单';
  }
}

function qDone(msg) {
  $('qDialog')?.close();
  render();
  qSave();
  toast(msg);
}

function qLoadTask(target = fresh()) {
  resetWorkspaceDraft();
  Object.assign(state, target);
  currentTaskId = target.taskId;
  scriptDraft.material = target.questionMaterial || '';
  qTab = 0;
  recommendType = 'generic';
  recommendCount = 5;
}

function qSwitch() {
  const tasks = Object.values(qTasks());
  if (!tasks.length) return toast('暂无已保存的任务');
  qDrawer('切换任务', `<label for="qTarget">选择已保存的任务</label><select id="qTarget" style="width:100%">${tasks.map((t, i) => `<option value="${i}" ${t.taskId === currentTaskId ? 'selected' : ''}>${esc(t.name)} · ${esc(t.product)}</option>`).join('')}</select>`, '切换', () => {
    const target = tasks[Number($('qTarget').value)];
    if (target.taskId === currentTaskId) return $('qDialog').close();
    qLoadTask(target);
    $('qDialog').close();
    return bootstrapFromServer();
  });
}

function qSettings(freshTask = false) {
  if (!freshTask && !state.name) return toast('请先创建任务');
  const fields = { name: '任务名称', category: '品类', brand: '品牌', product: '产品名称' };
  const form = Object.entries(fields).map(([key, label]) => `<label for="q_${key}">${label} *</label><input style="width:100%" id="q_${key}" maxlength="${['name', 'product'].includes(key) ? 255 : 128}" value="${freshTask ? '' : esc(state[key])}">`).join('');
  qDrawer(freshTask ? '新建任务' : '编辑任务信息', form + '<p>产品资料可在 AI 智能生成时上传或填写。手动添加无需提供资料。</p>', freshTask ? '创建任务' : '保存任务', async () => {
    const meta = Object.fromEntries(Object.keys(fields).map(key => [key, $(`q_${key}`).value.trim()]));
    if (!Object.values(meta).every(questionTextKey)) throw Error('请填写完整信息');
    if (freshTask) qLoadTask();
    const old = state;
    if (state.words.length) {
      state = { ...state, ...meta };
      try { await qSync(state.words); } catch (err) {
        if (currentTaskId === old.taskId) state = old;
        throw err;
      }
    } else Object.assign(state, meta);
    qDone('任务已保存');
  });
}

function qReady(mode) {
  if (![state.name, state.category, state.brand, state.product].every(questionTextKey)) {
    toast('请先创建任务');
    return false;
  }
  const locked = taskQuestionMode();
  return !locked || locked === mode;
}

function qUnique(words) {
  const seen = new Set(state.words.map(w => questionTextKey(w.text)));
  return words.filter(w => {
    const key = questionTextKey(w.text);
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function qParseManual(text) {
  return qUnique(text.split('\n').map(line => {
    const [question, intent] = line.trim().split('\t');
    return { text: (question || '').trim(), intent: String(intent || '').trim().slice(0, 64), source: Q_MANUAL_SOURCE };
  }));
}

async function qRequest(url, method, payload) {
  const task = state;
  const taskId = currentTaskId;
  if (pendingQuestionWrites.has(taskId)) throw Error('请等待当前操作完成');
  pendingQuestionWrites.set(taskId, method);
  try {
    const response = await apiFetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
      task_id: taskId, task_name: task.name, category: task.category, brand: task.brand, product: task.product, ...payload
    }) });
    const data = await response.json();
    if (task !== state || taskId !== currentTaskId) throw Error('任务已切换');
    if (!response.ok || !data.ok || !Array.isArray(data.questions)) throw Error(data.error || '提问词请求失败，请稍后重试');
    return data.questions;
  } finally {
    pendingQuestionWrites.delete(taskId);
  }
}

async function qSync(words) {
  const questions = words.map(w => ({
    text: w.text,
    type: wordType(w),
    intent: String(w.intent || '').trim().slice(0, 64),
    source: normalizeSource(w.source)
  }));
  if (new Set(questions.map(w => w.source)).size > 1) throw Error('同一任务不能混用手动添加和 AI 生成');
  const checked = new Set(words.filter(w => w.checked).map(w => questionTextKey(w.text)));
  const saved = await qRequest('/api/questions', 'PUT', { questions });
  state.words = saved.map(w => ({ ...w, checked: checked.has(questionTextKey(w.text)) }));
  invalidate();
}

async function qAdd(words) {
  const added = qUnique(words);
  if (!added.length || added.length > 10) throw Error('请选择或输入 1 至 10 条不重复的提问词');
  await qSync([...added, ...state.words]);
  qTab = 0;
  qDone(`已加入 ${added.length} 条提问词`);
}

function qManual() {
  if (!qReady('manual')) return;
  qDrawer('手动添加提问词', '<label for="qText">提问词</label><textarea id="qText" rows="10" placeholder="输入或粘贴提问词，每行一条"></textarea><small id="stat"></small>', '加入清单', () => qAdd(qParseManual($('qText').value)));
  $('qText').oninput = () => {
    const n = qParseManual($('qText').value).length;
    $('qOk').disabled = !n || n > 10;
    $('stat').textContent = `有效提问词 ${n} / 10，自动跳过空行和重复项`;
    $('qErr').textContent = n > 10 ? `单次最多添加 10 条，请减少 ${n - 10} 条。` : '';
  };
  $('qText').oninput();
}

function qSaveMaterial() {
  if (scriptDraft.materialFileParsing) throw Error('请等待资料解析完成');
  state.questionMaterial = scriptDraft.material = $('material').value.trim();
  qSave();
  $('materialFileHint').textContent = '资料已保存';
}

function qGenerate() {
  if (!qReady('ai')) return;
  qDrawer('✦ AI 智能生成', `<div style="display:grid;grid-template-columns:minmax(0,1fr) 112px;gap:14px"><div><label for="recommendType">提问词类型</label><select id="recommendType" style="width:100%"><option value="generic">通用提问词　·　不含品牌及型号</option><option value="brand">品牌定向提问词　·　包含 ${esc(state.brand)}</option></select></div>
    <div><label for="recommendCount">提问词数量</label><select id="recommendCount" style="width:100%">${Q_COUNTS.map(n => `<option value="${n}">${n} 个</option>`).join('')}</select></div></div>
    <label for="material">产品资料 *</label><small class="qHintLine">上传文件（支持一次选择多篇累加）或直接填写，也可从历史记录载入。</small>
    <div class="file-upload-row" style="margin-top:6px"><label class="upload" style="flex:1;margin:0" ondragenter="onFileDragOver(event,this)" ondragover="onFileDragOver(event,this)" ondragleave="onFileDragLeave(event,this)" ondrop="qDropMaterial(event,this)">↑　上传产品资料（支持多选 PDF / Word / Excel / TXT / 图片）<input hidden type="file" multiple id="materialFile" accept="${Q_MATERIAL_ACCEPT}" onchange="qUpload(this)"></label><button type="button" class="btn-history-file" onclick="openDocHistoryModal('question_material')">历史记录</button></div><small id="materialFileHint" class="qHintLine"></small>
    <textarea id="material" class="qMaterialBox" rows="6" placeholder="上传或填写产品卖点、使用场景、目标人群等">${esc(state.questionMaterial ?? scriptDraft.material)}</textarea><div class="qSaveRow"><button class="link" id="qSaveInfo" onclick="qSaveMaterial()">保存产品资料</button></div>`, '生成并加入清单　→', qGenerateAndSave);
  $('recommendType').value = recommendType;
  $('recommendCount').value = recommendCount;
}

function qDropMaterial(event, zone) {
  event.preventDefault();
  event.stopPropagation();
  zone?.classList.remove('drag-over');
  const files = Array.from(event.dataTransfer?.files || []).filter(Boolean);
  if (!files.length) return;
  qUpload({ files, value: '', isConnected: true });
}

async function qUpload(input) {
  const files = Array.from(input.files || []).filter(Boolean);
  if (!files.length) return;
  if (files.some(f => f.size > Q_MAX_MATERIAL_BYTES || !Q_MATERIAL_EXT_RE.test(f.name))) {
    input.value = '';
    $('qErr').textContent = '请检查文件格式及大小（支持 PDF/Word/Excel/TXT/CSV/MD/图片，单文件限 20 MB）';
    return;
  }
  const controls = [input, $('material'), $('qOk'), $('qSaveInfo')];
  controls.forEach(el => { if (el) el.disabled = true; });
  $('qErr').textContent = '';
  scriptDraft.materialFileParsed = false;
  await readMaterial(input);
  if (!input.isConnected) return;
  controls.forEach(el => { if (el) el.disabled = false; });
  if (!scriptDraft.materialFileParsed) $('qErr').textContent = $('toast').textContent || '资料解析失败';
  else {
    $('material').value = scriptDraft.material;
    $('materialFileHint').textContent = `已读取 ${files.map(f => f.name).join('、')}`;
  }
}

async function qGenerateAndSave() {
  if (!qReady('ai')) return;
  if (!$('material').value.trim()) throw Error('请上传或填写产品资料');
  qSaveMaterial();
  recommendType = $('recommendType').value;
  recommendCount = Number($('recommendCount').value);
  const button = $('qOk');
  button.textContent = '生成中…';
  let items;
  try {
    items = await qRequest('/api/questions/recommend', 'POST', {
      question_type: recommendType, count: recommendCount, replace: false,
      reference_text: state.questionMaterial, history_questions: state.words.map(w => w.text)
    });
  } finally {
    button.textContent = '生成并加入清单　→';
  }
  const added = qUnique(items).map(w => ({ ...w, source: Q_AI_SOURCE, checked: false }));
  if (!added.length) throw Error('没有新的提问词，请调整生成条件后重试');
  state.words = [...added, ...state.words];
  invalidate();
  qTab = 0;
  qDone(`已生成并加入 ${added.length} 条提问词`);
  $('numRows')?.closest('section').scrollIntoView({ block: 'nearest' });
}

function qEdit(index) {
  const word = state.words[index];
  const intent = String(word.intent || '').trim();
  const suggestions = qActiveIntents().map(item => `<option value="${esc(item)}"></option>`).join('');
  qDrawer('编辑提问词', `<label for="qText">提问词</label><textarea id="qText" class="qEditBox">${esc(word.text)}</textarea><label for="qIntent">用户意图（选填）</label><input id="qIntent" list="qIntentList" style="width:100%" maxlength="64" value="${esc(intent)}" placeholder="输入或选择用户意图"><datalist id="qIntentList">${suggestions}</datalist>`, '保存', async () => {
    const text = $('qText').value.trim();
    const key = questionTextKey(text);
    if (!key || state.words.some(w => w !== word && questionTextKey(w.text) === key)) throw Error('提问词为空或已存在');
    const words = [...state.words];
    words[index] = { ...word, text, intent: $('qIntent').value.trim().slice(0, 64) };
    await qSync(words);
    qDone('修改已保存');
  });
}

function qRemove(words) {
  if (!words.length) return;
  qDrawer('删除提问词', `<p>确定删除所选的 ${words.length} 条提问词？此操作无法撤销。</p>`, '确认删除', async () => {
    const removed = new Set(words);
    await qSync(state.words.filter(w => !removed.has(w)));
    qDone('已删除');
  });
}

function qReview() {
  const selected = qSelected();
  if (!selected.length) return;
  qDrawer('确认视频采集范围', `<p>采集来源　<b>豆包</b>　·　已选 ${selected.length} 条（含筛选外的选中项）</p><div class="box">${selected.map(w => `<div class="item">${esc(w.text)}</div>`).join('')}</div>`, '查看采集队列', () => {
    state.confirmed = true;
    qSave();
    qRefresh();
    qDrawer('视频采集 · 待采集队列', `<div class="box">${selected.map(w => `<div class="item"><span class="tag blue">待采集</span>　${esc(w.text)}</div>`).join('')}</div>`, '返回清单', () => $('qDialog').close());
  });
}

async function qExport() {
  const rows = state.words.map(w => [w.text, String(w.intent || '').trim(), wordType(w) === 'brand' ? '品牌定向' : '通用', Q_SOURCES[qSourceIndex(w)]]);
  try {
    const response = await apiFetch('/api/questions/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ rows }) });
    if (!response.ok) throw Error('导出失败，请稍后重试');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(await response.blob());
    link.download = '提问词清单.xlsx';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (err) { toast(err.message); }
}
