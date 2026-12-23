async function generateShootingSheet() {
  if (diagState.shotBusy) return;
  const hasInput =
    Boolean((diagState.scriptText || '').trim()) ||
    getActiveRuleFiles().length > 0 ||
    (scriptDraft.manualRules || []).length > 0;
  if (!hasInput) {
    toast('请先在「脚本诊断」确认脚本，或点击右上角上传自定义规则文件');
    return;
  }
  const isShotModalOpen = () => $('dialog')?.querySelector('.modal h2')?.textContent === '拍摄执行清单';
  diagState.shotBusy = true;
  render();
  if (isShotModalOpen()) openShootingListModal();
  try {
    const resp = await apiFetch('/api/diagnosis/shooting-sheet', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        script_text: diagState.scriptText || '',
        extra_rules: Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : []
      })
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `生成失败（HTTP ${resp.status}）`);
    }
    diagState.shotItems = Array.isArray(data.items) ? data.items : [];
    diagState.shotChecks = {};
    toast(`已由 AI 生成 ${diagState.shotItems.length} 项拍摄执行清单`);
  } catch (err) {
    toast(err.message || '生成拍摄执行清单失败');
  } finally {
    diagState.shotBusy = false;
    render();
    if (isShotModalOpen()) openShootingListModal();
  }
}

function renderShootingListCard(inModal = false) {
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  const done = items.filter(r => diagState.shotChecks[r.id]).length;
  const pct = items.length ? Math.round((100 * done) / items.length) : 0;
  const activeScript = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  const durText = activeScript?.duration || scriptDraft.duration || '60秒';
  const subText = `V${diagState.scriptVersion} · ${durText} · 由 AI 结合定稿脚本与规则生成`;
  const scriptDetails =
    !inModal && diagState.scriptText
      ? `<details style="margin-top:14px"><summary>查看拍摄脚本 · V${diagState.scriptVersion}${
          diagState.scriptApproved ? '（已定稿）' : ''
        }</summary><div class="scriptPreview">${esc(diagState.scriptText)}</div></details>`
      : '';

  if (diagState.shotBusy) {
    const busyHtml = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
      subText
    )}</p></div></div><div class="blank" style="min-height:220px">${icon('doc')}<h2>正在生成拍摄执行清单…</h2><p class="muted">正在调用大模型结合当前脚本与规则文档拆解镜头与核对要点，请稍候。</p></div>${scriptDetails}`;
    return inModal ? busyHtml : `<section class="card checklist">${busyHtml}</section>`;
  }

  if (!items.length) {
    const emptyHtml = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
      subText
    )}</p></div></div><div class="blank" style="min-height:220px">${icon('doc')}<h2>尚未生成拍摄执行清单</h2><p class="muted">点击下方按钮，由大模型根据当前定稿脚本与已上传的规则文档实时生成可执行拍摄单。</p><button type="button" class="primary" onclick="generateShootingSheet()">${icon(
      'refresh'
    )} AI 生成拍摄执行清单</button></div>${scriptDetails}`;
    return inModal ? emptyHtml : `<section class="card checklist">${emptyHtml}</section>`;
  }

  const rowsHtml = items
    .map(r => {
      const isCustom = r.source && (String(r.source).includes('上传') || String(r.source).includes('手动'));
      return `<div class="shotRow"><input type="checkbox" id="shot_${esc(r.id)}${inModal ? '_m' : ''}" ${
        diagState.shotChecks[r.id] ? 'checked' : ''
      } onchange="toggleShotCheck('${esc(r.id).replace(/'/g, '&#39;')}', this.checked)"><div><label for="shot_${esc(r.id)}${
        inModal ? '_m' : ''
      }">${esc(r.pos)} · ${esc(r.name)}</label><span class="tag ${isCustom ? 'uploadTag' : 'systemTag'}">${esc(
        r.source || '脚本'
      )}</span>${r.desc ? `<p>${esc(r.desc)}</p>` : ''}${
        r.task && r.task !== r.desc ? `<p class="shotAction">拍摄提示：${esc(r.task)}</p>` : ''
      }${r.ref ? `<details><summary>对应脚本片段</summary><p>${esc(r.ref)}</p></details>` : ''}</div></div>`;
    })
    .join('');

  const inner = `<div class="row between panelHead"><div><h2>${icon('doc')} 拍摄执行清单</h2><p class="muted small" style="margin:3px 0 0">${esc(
    subText
  )}</p></div><div class="row"><button type="button" class="link" onclick="generateShootingSheet()">${icon(
    'refresh'
  )} 重新生成</button><button type="button" class="outline" onclick="exportShootingSheet()">${icon(
    'collect'
  )} 下载拍摄单</button></div></div><div class="row between shotProgress"><span id="shotCount${
    inModal ? 'Modal' : ''
  }">已核对 ${done} / ${items.length} 项</span><div class="bar"><i id="shotBar${
    inModal ? 'Modal' : ''
  }" style="width:${pct}%"></i></div></div><div class="shotList">${rowsHtml}</div>${scriptDetails}`;

  return inModal ? inner : `<section class="card checklist">${inner}</section>`;
}

function toggleShotCheck(id, checked) {
  diagState.shotChecks[id] = !!checked;
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  const done = items.filter(r => diagState.shotChecks[r.id]).length;
  const pct = items.length ? Math.round((100 * done) / items.length) : 0;
  ['', 'Modal'].forEach(suffix => {
    if ($('shotCount' + suffix)) $('shotCount' + suffix).textContent = `已核对 ${done} / ${items.length} 项`;
    if ($('shotBar' + suffix)) $('shotBar' + suffix).style.width = pct + '%';
  });
}

function exportShootingSheet() {
  const items = Array.isArray(diagState.shotItems) ? diagState.shotItems : [];
  if (!items.length) {
    toast('请先点击「AI 生成拍摄执行清单」后再导出');
    return;
  }
  const activeScript = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  const durText = activeScript?.duration || scriptDraft.duration || '60秒';
  const lines = [
    '# GEO 拍摄执行单',
    '',
    `版本：V${diagState.scriptVersion} · 计划时长：${durText}`,
    '',
    '## 现场核对清单',
    '',
    ...items.flatMap(r => [
      `- [${diagState.shotChecks[r.id] ? 'x' : ' '}] ${r.pos} · ${r.name}（${r.source || '脚本'}）`,
      ...(r.desc ? [`  - 规则：${r.desc}`] : []),
      ...(r.task ? [`  - 拍摄：${r.task}`] : []),
      ...(r.ref ? [`  - 脚本片段：${r.ref}`] : []),
      ''
    ]),
    ...(diagState.scriptText ? ['## 定稿脚本', '', diagState.scriptText] : [])
  ];
  download(`GEO_拍摄执行单_V${diagState.scriptVersion}.md`, lines.join('\n'));
  toast('已导出拍摄执行单（Markdown）');
}

function openShootingListModal() {
  modal('拍摄执行清单', renderShootingListCard(true));
}
