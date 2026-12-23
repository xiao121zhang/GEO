function openScriptInDiagnosis(idx) {
  const item = state.scripts[idx];
  if (!item) return;
  diagState.scriptIndex = idx;
  diagState.scriptText = item.text || '';
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotChecks = {};
  diagState.videoTitle = '';
  diagState.videoMeta = null;
  diagState.videoReview = null;
  diagState.videoCoverage = null;
  go(5);
}

function selectDiagnosisScript(val) {
  const idx = Number(val);
  const prevIdx = diagState.scriptIndex;
  diagState.scriptIndex = Number.isNaN(idx) ? -1 : idx;
  if (diagState.scriptIndex >= 0 && state.scripts[diagState.scriptIndex]) {
    diagState.scriptText = state.scripts[diagState.scriptIndex].text || '';
  } else if (diagState.scriptIndex === -1 && prevIdx !== null && prevIdx >= 0) {
    diagState.scriptText = '';
  }
  diagState.scriptVersion = 1;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotChecks = {};
  diagState.videoTitle = '';
  render();
}

function onDiagDraftInput(val) {
  if (diagState.scriptApproved) return;
  diagState.scriptText = val;
  diagState.scriptMeta = null;
  diagState.videoMeta = null;
  diagState.videoReview = null;
  diagState.videoCoverage = null;
  if (diagState.scriptIndex >= 0 && state.scripts[diagState.scriptIndex]) {
    state.scripts[diagState.scriptIndex].text = val;
  }
  let clearedReview = false;
  if (diagState.scriptReview) {
    diagState.scriptVersion += 1;
    diagState.scriptReview = null;
    clearedReview = true;
  }
  if ($('diagCountText')) $('diagCountText').textContent = val.trim().length + ' 字';
  if ($('diagVersionTag')) $('diagVersionTag').textContent = `V${diagState.scriptVersion} · 待诊断`;
  if ($('diagApproveBtn')) $('diagApproveBtn').disabled = !val.trim() || diagState.scriptBusy;
  if (clearedReview) {
    if ($('reviewPanel')) $('reviewPanel').innerHTML = renderScriptReviewPanel();
    const runBtn = $('diagRunBtn');
    if (runBtn) {
      runBtn.className = 'primary';
      runBtn.innerHTML = `${icon('refresh')} 开始脚本诊断`;
    }
  }
}

function renderScriptDiagnosisPage() {
  // 仅在首次未选择（null）且文本框为空时默认带入第 1 条脚本；若用户主动选择自由粘贴（-1），不覆盖
  if (diagState.scriptIndex === null && !diagState.scriptText && state.scripts.length) {
    diagState.scriptIndex = 0;
    diagState.scriptText = state.scripts[0].text || '';
  }
  const ruleFileCount = getActiveRuleFiles().length;
  const manualRuleCount = (scriptDraft.manualRules || []).length;
  const totalCustomRules = ruleFileCount + manualRuleCount;
  const topActions = `<button onclick="openDiagRulesModal()">${icon('upload')} ${
    totalCustomRules ? `管理规则（${totalCustomRules}）` : '上传规则文件'
  }</button><button onclick="openScriptDiagHistory()">诊断历史</button><button onclick="openScriptHistory()">从历史脚本载入</button><button class="primary" onclick="go(4)">返回脚本生成</button>`;
  const headerHtml = head('脚本诊断', '对照 GEO 规则与上传规则文档检查脚本问题，获取可执行修改建议并定稿。', topActions);

  const scriptOptions = [
    `<option value="-1" ${diagState.scriptIndex === null || diagState.scriptIndex < 0 ? 'selected' : ''}>自由粘贴 / 独立诊断脚本</option>`,
    ...state.scripts.map(
      (s, i) => `<option value="${i}" ${diagState.scriptIndex === i ? 'selected' : ''}>本次生成脚本 ${i + 1}（${esc(s.duration || '60秒')}）</option>`
    )
  ].join('');
  const scopeHtml = `<div class="row between scope" style="flex-wrap:wrap;gap:10px"><div class="row" style="flex-wrap:wrap"><label for="diagPick">关联脚本</label><select id="diagPick" onchange="selectDiagnosisScript(this.value)">${scriptOptions}</select><button class="link" onclick="openDiagRulesModal()">${
    totalCustomRules
      ? `已关联 ${ruleFileCount} 份文档${manualRuleCount ? ` + ${manualRuleCount} 条手动规则` : ''}（点击管理）`
      : '内置 GEO 规则（点击上传规则）'
  }</button></div><span class="muted small">${icon('check')} ${
    diagState.scriptApproved ? '已确认定稿' : '支持直接粘贴或修改后诊断'
  }</span></div>`;

  const leftPanel = `<section class="card manuscript"><div class="row between panelHead"><h2>${icon('edit')} ${
    diagState.scriptApproved ? '定稿脚本' : '脚本原文'
  }</h2><span class="tag ${diagState.scriptApproved ? 'green' : ''}" id="diagVersionTag">V${diagState.scriptVersion} · ${
    diagState.scriptApproved ? '已定稿' : diagState.scriptReview ? '已诊断' : '待诊断'
  }</span></div><textarea id="diagDraft" placeholder="在此粘贴需要诊断的短视频脚本，或在「脚本生成」页生成后一键带入…" oninput="onDiagDraftInput(this.value)" ${
    diagState.scriptApproved ? 'readonly' : ''
  }>${esc(diagState.scriptText)}</textarea><div class="row between editorFoot"><span id="diagCountText" class="muted small">${
    diagState.scriptText.trim().length
  } 字</span><div class="row"><button class="link" onclick="copyText(diagState.scriptText)">复制</button><button class="link" onclick="exportDocxFile('诊断脚本.docx', diagState.scriptText)">下载 Word</button></div></div></section>`;

  const rightPanel = `<section class="card" id="reviewPanel">${renderScriptReviewPanel()}</section>`;

  const bottomHtml = `<div id="bottom"><span class="muted small">${
    diagState.scriptApproved
      ? '脚本已确认定稿，可按定稿拍摄并进入「视频诊断」上传成片。'
      : '诊断建议供编导参考，可按建议手工修订脚本，确认后进入视频诊断。'
  }</span><div class="row">${
    diagState.scriptApproved
      ? '<button onclick="unlockDiagScript()">修改定稿</button><button class="primary" onclick="go(6)">进入视频诊断 →</button>'
      : `<button id="diagRunBtn" class="${diagState.scriptReview ? '' : 'primary'}" onclick="runScriptDiagnosis()" ${
          diagState.scriptBusy ? 'disabled' : ''
        }>${icon('refresh')} ${
          diagState.scriptBusy ? '诊断中…' : diagState.scriptReview ? '重新诊断' : '开始脚本诊断'
        }</button><button id="diagApproveBtn" class="primary" onclick="approveDiagScript()" ${
          !diagState.scriptText.trim() || diagState.scriptBusy ? 'disabled' : ''
        }>${icon('check')} 编导确认，进入视频诊断</button>`
  }</div></div>`;

  return headerHtml + scopeHtml + `<div class="columns">${leftPanel}${rightPanel}</div>` + bottomHtml;
}

function locateScriptLines(lineStart, lineEnd) {
  const box = $('diagDraft');
  if (!box) return;
  const text = box.value || '';
  const lines = text.split('\n');
  const sIdx = Math.max(0, Math.min(lines.length - 1, (Number(lineStart) || 1) - 1));
  const eIdx = Math.max(sIdx, Math.min(lines.length - 1, (Number(lineEnd) || sIdx + 1) - 1));
  let startPos = 0;
  for (let i = 0; i < sIdx; i++) startPos += lines[i].length + 1;
  let endPos = startPos;
  for (let i = sIdx; i <= eIdx; i++) endPos += lines[i].length + (i < eIdx ? 1 : 0);
  box.focus();
  box.setSelectionRange(startPos, endPos);
  const ratio = lines.length > 1 ? sIdx / lines.length : 0;
  box.scrollTop = Math.max(0, Math.floor(box.scrollHeight * ratio - 60));
}

function renderScriptReviewPanel() {
  const rows = diagState.scriptReview;
  if (diagState.scriptBusy) {
    return `<div class="blank">${icon('doc')}<h2>正在诊断脚本…</h2><p class="muted">正在按行号对照 GEO 规则与上传文档逐项诊断，请稍候。</p></div>`;
  }
  if (!rows) {
    return `<div class="blank">${icon('doc')}<h2>脚本待诊断</h2><p class="muted">在左侧确认或粘贴脚本内容后，点击下方「开始脚本诊断」。</p></div>`;
  }
  const { issues, optionals, unverifiables, passed } = summarizeDiagCounts(rows);
  const visible = rows.filter(r => !diagState.onlyIssuesScript || getScriptItemStatus(r) === 'issue');
  const meta = diagState.scriptMeta || {};
  const skipped = Array.isArray(meta.skipped_rules) ? meta.skipped_rules : [];
  const metaNotice =
    meta.save_warning || skipped.length
      ? `<div class="notice" style="margin:8px 0">${meta.save_warning ? `<div>${esc(meta.save_warning)}</div>` : ''}${renderSkippedRulesDetailsHtml(
          skipped
        )}</div>`
      : '';
  const summaryHtml = renderPrioritySummaryHtml(rows, meta.summary || null, false);
  return `${metaNotice}<div class="panelHead row between"><h2>${icon('doc')} GEO 诊断结果</h2><div class="row"><button class="link" onclick="copyText(buildDiagMarkdown(false))">${icon(
    'copy'
  )} 复制 Markdown</button><button class="link" onclick="download('GEO_脚本诊断报告.md', buildDiagMarkdown(false))">${icon(
    'collect'
  )} 导出 .md</button></div></div>${summaryHtml}<div class="row filtersD"><button class="${
    !diagState.onlyIssuesScript ? 'chosen' : ''
  }" onclick="setDiagFilter(false, false)">全部 ${rows.length}</button><button class="${
    diagState.onlyIssuesScript ? 'chosen' : ''
  }" onclick="setDiagFilter(false, true)"><i class="dot warn"></i>建议修改 ${issues}</button>${
    optionals ? `<span class="muted">可选优化 ${optionals}</span>` : ''
  }${unverifiables ? `<span class="muted">无法核实 ${unverifiables}</span>` : ''}<span><i class="dot"></i>符合 ${passed}</span></div><div class="checksWrap"><table class="checks"><thead><tr><th>GEO 规则 / 位置</th><th>问题说明</th><th>修改建议</th></tr></thead><tbody>${visible
    .map(r => {
      const st = getScriptItemStatus(r);
      const dotCls = st === 'issue' ? 'warn' : '';
      const locBtn = r.line_start
        ? `<button type="button" class="link loc" onclick="locateScriptLines(${Number(r.line_start) || 1}, ${
            Number(r.line_end) || Number(r.line_start) || 1
          })">${esc(r.loc)}</button>`
        : `<span class="muted loc">${esc(r.loc)}</span>`;
      const adviceHtml = renderDiagAdviceHtml(r, st);
      return `<tr><td><div class="ruleTitle"><i class="dot ${dotCls}"></i>${renderRuleLevelBadge(r.level)}${esc(
        r.rule
      )}</div>${locBtn}</td><td>${esc(r.why)}</td><td>${adviceHtml}</td></tr>`;
    })
    .join('')}</tbody></table></div>${
    diagState.onlyIssuesScript && !issues ? '<p class="empty">没有待修改项，全部核心与红线规则均已达标！</p>' : ''
  }<div class="footnote">诊断引擎：${esc(diagState.scriptModel || 'GEO 规则引擎')} · 点击位置行号可在左侧高亮原文。</div>`;
}

async function runScriptDiagnosis() {
  if (diagState.scriptBusy) return;
  const text = String(diagState.scriptText || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (!text.trim()) {
    toast('请先在左侧输入或选择待诊断的脚本');
    return;
  }
  diagState.scriptBusy = true;
  render();
  try {
    const resp = await apiFetch('/api/diagnosis/script', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        extra_rules: Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : []
      })
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `诊断失败（HTTP ${resp.status}）`);
    }
    diagState.scriptReview = data.items || [];
    diagState.scriptMeta = {
      status: data.status || 'ok',
      saved: data.saved !== false,
      save_warning: data.save_warning || '',
      checked_rules: Number(data.checked_rules || 0),
      skipped_rules: Array.isArray(data.skipped_rules) ? data.skipped_rules : [],
      summary: data.summary || null
    };
    diagState.scriptModel = data.model || '';
    diagState.onlyIssuesScript = false;
    toast(
      data.status === 'partial' && data.save_warning
        ? data.save_warning
        : `脚本诊断完成（共检查 ${diagState.scriptReview.length} 项）${
            data.skipped_rules?.length ? `，另有 ${data.skipped_rules.length} 条规则将在后续阶段核查` : ''
          }`
    );
  } catch (err) {
    toast(err.message || '脚本诊断失败，请检查后端服务');
  } finally {
    diagState.scriptBusy = false;
    render();
  }
}

function extractScriptTitle(scriptText, linkedScript) {
  const raw = String(scriptText || '');
  const titleMatch = raw.match(/(?:^|\n)\s*标题\s*[：:]\s*([^\n]*)/);
  if (titleMatch) {
    const inline = titleMatch[1].trim();
    if (inline) return inline.slice(0, 60);
    const rest = raw.slice(titleMatch.index + titleMatch[0].length);
    const nextLine = rest
      .split('\n')
      .map(s => s.trim())
      .find(s => s && !/^(?:发布文案与话题|脚本正文)[：:]?$/.test(s) && !s.startsWith('#'));
    if (nextLine) return nextLine.slice(0, 60);
  }
  if (linkedScript && String(linkedScript.target || '').trim()) {
    return String(linkedScript.target).trim().slice(0, 60);
  }
  const firstLine = raw
    .split('\n')
    .map(s => s.trim())
    .find(s => s && !/^(?:标题|发布文案与话题|脚本正文)[：:]?$/.test(s) && !s.startsWith('#'));
  if (!firstLine) return '';
  const sent = firstLine.match(/^[^？?。！!]{4,60}[？?。！!]/);
  return (sent ? sent[0] : firstLine).trim().slice(0, 60);
}

async function approveDiagScript() {
  if (!diagState.scriptText.trim()) return;
  // 若关联了已入库脚本，必须先确认写回成功，再进入视频诊断，避免页面状态与历史记录不一致。
  const linked = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
  if (linked && linked.id !== null && linked.id !== undefined) {
    try {
      const resp = await apiFetch('/api/scripts', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: linked.id, text: diagState.scriptText })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `定稿保存失败（HTTP ${resp.status}）`);
      }
    } catch (e) {
      toast(e.message || '定稿保存失败，请重试；当前草稿尚未确认定稿');
      return;
    }
  }
  diagState.scriptApproved = true;
  // 编导确认进入视频诊断时，自动同步当前脚本标题至拟发布标题
  const syncedTitle = extractScriptTitle(diagState.scriptText, linked);
  if (syncedTitle) {
    diagState.videoTitle = syncedTitle;
  }
  go(6);
  toast('编导已确认脚本定稿，已同步脚本标题至视频诊断');
}

function unlockDiagScript() {
  diagState.scriptApproved = false;
  render();
}
