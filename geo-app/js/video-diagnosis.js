function renderVideoDiagnosisPage() {
  const ruleFileCount = getActiveRuleFiles().length;
  const manualRuleCount = (scriptDraft.manualRules || []).length;
  const totalCustomRules = ruleFileCount + manualRuleCount;
  const topActions = `<button onclick="openDiagRulesModal()">${icon('upload')} ${
    totalCustomRules ? `管理规则（${totalCustomRules}）` : '上传规则文件'
  }</button><button onclick="openVideoDiagHistory()">诊断历史</button><button onclick="openShootingListModal()">${icon('doc')} 查看拍摄清单</button><button onclick="go(5)">查看/编辑脚本</button>`;
  const headerHtml = head('视频诊断', '按拍摄执行清单核对定稿并上传成片，结合拟发布标题、脚本与关键帧画面进行 GEO 诊断。', topActions);

  const scriptDetails = diagState.scriptText
    ? `<details style="margin-top:12px"><summary>对照定稿脚本 · V${diagState.scriptVersion}${
        diagState.scriptApproved ? '（已定稿）' : ''
      }</summary><div class="scriptPreview">${esc(diagState.scriptText)}</div></details>`
    : '';

  if (!diagState.videoFileUrl) {
    const uploadCard = `<section class="card uploadCard"><div class="row between panelHead"><h2>${icon(
      'video'
    )} 上传成片</h2><span class="tag ${diagState.scriptApproved ? 'green' : ''}">${
      diagState.scriptApproved ? `脚本 V${diagState.scriptVersion} 已定稿` : '支持本地成片直接诊断'
    }</span></div><div class="drop" tabindex="0" role="button" onclick="$('videoMovieInput').click()" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="event.preventDefault();this.classList.remove('over');pickDiagnosisVideo(event.dataTransfer.files[0])">${icon(
      'upload'
    )}<h2>将拍摄好的视频拖到这里</h2><p class="muted">支持 MP4、MOV、WebM 格式（≤ 200MB，全片 10 秒分窗 1fps 抽帧 VLM ∥ 音轨 ASR 双轨取证）</p><button class="primary" type="button">选择视频</button></div><input hidden id="videoMovieInput" type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm" onchange="pickDiagnosisVideo(this.files[0]);this.value=''"><p class="muted small">首次诊断自动执行全片抽帧观察与口播转写并缓存，后续修改规则或标题复诊秒级复用证据。</p></section>`;
    return headerHtml + `<div class="production">${renderShootingListCard(false)}${uploadCard}</div>`;
  }

  const leftPanel = `<section class="card film"><div class="row between panelHead"><h2>${icon('video')} 成片预览</h2><span class="tag ${
    diagState.videoApproved ? 'green' : ''
  }">${diagState.videoApproved ? '成片已确认' : '本地视频'}</span></div><input hidden id="videoMovieInput" type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm" onchange="pickDiagnosisVideo(this.files[0]);this.value=''"><div id="screen"><video id="player" controls playsinline preload="metadata"></video></div><div class="row between fileRow"><span title="${esc(
    diagState.videoName
  )}">${esc(diagState.videoName)}</span><span id="videoTimeText">${
    diagState.videoSeconds ? fmtVideoStamp(diagState.videoSeconds) : '读取中…'
  }</span></div><label for="filmTitleInput">拟发布标题 <span class="muted small" style="font-weight:400">（选填，留空则仅诊断成片画面与口播）</span></label><input id="filmTitleInput" value="${esc(
    diagState.videoTitle
  )}" placeholder="选填：输入拟发布标题，留空将自动跳过标题类检查" oninput="onVideoTitleInput(this.value)" ${
    diagState.videoApproved ? 'readonly' : ''
  }>${
    !diagState.videoApproved
      ? `<div class="row" style="margin-top:12px"><button onclick="$('videoMovieInput').click()">${icon(
          'upload'
        )} 重新上传</button><button class="link" onclick="clearDiagnosisVideo()">移除视频</button></div>`
      : ''
  }<div class="row shotLinks" style="flex-wrap:wrap"><button type="button" class="link" onclick="exportShootingSheet()">${icon(
    'collect'
  )} 下载拍摄单</button><button type="button" class="link" onclick="openShootingListModal()">查看拍摄清单</button></div>${scriptDetails}</section>`;

  const rightPanel = `<section class="card" id="videoReviewPanel">${renderVideoReviewPanel()}</section>`;

  const bottomHtml = `<div id="bottom"><span class="muted small">${
    diagState.videoApproved ? '成片已确认，可准备发布。' : '点击诊断结果中的时间段可直接跳转定位到对应画面。'
  }</span><div class="row">${
    diagState.videoApproved
      ? '<button onclick="diagState.videoApproved=false;render()">重新编辑成片</button>'
      : `<button class="${diagState.videoReview ? '' : 'primary'}" onclick="runVideoDiagnosis()" ${
          diagState.videoBusy ? 'disabled' : ''
        }>${icon('refresh')} ${
          diagState.videoBusy ? '抽帧与诊断中…' : diagState.videoReview ? '重新诊断' : '开始视频诊断'
        }</button><button class="primary" onclick="diagState.videoApproved=true;render();toast('成片已确认')" ${
          !diagState.videoReview || diagState.videoBusy ? 'disabled' : ''
        }>${icon('check')} 确认成片</button>`
  }</div></div>`;

  return headerHtml + `<div class="columns">${leftPanel}${rightPanel}</div>` + bottomHtml;
}

function renderVideoReviewPanel() {
  const rows = diagState.videoReview;
  if (diagState.videoBusy) {
    return `<div class="blank">${icon('video')}<h2>正在执行双轨取证与终审…</h2><p class="muted">正在并行执行分窗抽帧（视觉 VLM）与 15 秒分段口播转写（ASR），首次分析约需 20～45 秒，二次复诊将直接命中缓存。</p></div>`;
  }
  if (!rows) {
    return `<div class="blank">${icon('video')}<h2>成片待诊断</h2><p class="muted">填写拟发布标题后，点击下方「开始视频诊断」启动全片抽帧 + 口播转写双轨 GEO 诊断。</p></div>`;
  }
  const { issues, optionals, unverifiables, passed } = summarizeDiagCounts(rows);
  const visible = rows.filter(r => !diagState.onlyIssuesVideo || getScriptItemStatus(r) === 'issue');

  const cov = diagState.videoCoverage;
  const videoMeta = diagState.videoMeta || {};
  const skipped = Array.isArray(videoMeta.skipped_rules) ? videoMeta.skipped_rules : [];
  let covWarnHtml = '';
  if (videoMeta.save_warning || skipped.length) {
    covWarnHtml += `<div class="notice" style="margin:8px 0">${
      videoMeta.save_warning ? `<div>${esc(videoMeta.save_warning)}</div>` : ''
    }${renderSkippedRulesDetailsHtml(skipped)}</div>`;
  }
  if (cov && cov.incomplete) {
    const parts = [];
    if (Array.isArray(cov.unavailable_intervals) && cov.unavailable_intervals.length) {
      parts.push(`画面取证 ${cov.valid_segments}/${cov.total_segments} 段（覆盖率 ${cov.coverage_percent}%），存在未观测区间`);
    }
    if (cov.audio_status === 'unavailable' || cov.audio_status === 'incomplete') {
      parts.push(cov.audio_notice || '音频转写不完整或不可用');
    }
    covWarnHtml += `<div style="margin:8px 0 10px;padding:8px 12px;border:1px solid #f59e0b;border-radius:8px;background:#fffbeb;color:#92400e;font-size:12px;line-height:1.6;"><strong>⚠️ 部分取证不完整：</strong>${esc(
      parts.join('；') || '部分画面或音频取证失败，相关规则不会被视为已验证。'
    )}</div>`;
  }

  const sampling = cov?.sampling;
  const samplingHtml = sampling
    ? `<div class="muted small" style="margin:6px 0 10px">取证范围：按 ${Number(sampling.window_seconds) || 10} 秒窗口、约 ${Number(sampling.fps) || 1} fps 抽样；覆盖率按有效窗口统计，不等同于逐帧核验。</div>`
    : '';
  const summaryHtml = renderPrioritySummaryHtml(rows, videoMeta.summary || null, true);
  return `${samplingHtml}<div class="panelHead row between"><h2>${icon('doc')} GEO 视频诊断结果</h2><div class="row"><button class="link" onclick="copyText(buildDiagMarkdown(true))">${icon(
    'copy'
  )} 复制 Markdown</button><button class="link" onclick="download('GEO_视频诊断报告.md', buildDiagMarkdown(true))">${icon(
    'collect'
  )} 导出 .md</button></div></div>${covWarnHtml}${summaryHtml}<div class="row filtersD"><button class="${
    !diagState.onlyIssuesVideo ? 'chosen' : ''
  }" onclick="setDiagFilter(true, false)">全部 ${rows.length}</button><button class="${
    diagState.onlyIssuesVideo ? 'chosen' : ''
  }" onclick="setDiagFilter(true, true)"><i class="dot warn"></i>建议修改 ${issues}</button>${
    optionals ? `<span class="muted">可选优化 ${optionals}</span>` : ''
  }${unverifiables ? `<span class="muted">无法核实 ${unverifiables}</span>` : ''}<span><i class="dot"></i>符合 ${passed}</span></div><div class="checksWrap"><table class="checks"><thead><tr><th>GEO 规则 / 时间段</th><th>问题说明与证据依据</th><th>修改建议</th></tr></thead><tbody>${visible
    .map(r => {
      const st = getScriptItemStatus(r);
      const dotCls = st === 'issue' ? 'warn' : '';
      const nonSeekable = r.start === null || r.start === undefined || r.loc === '全片' || r.loc === '拟发布标题';
      const locHtml = nonSeekable
        ? `<span class="muted loc">${esc(r.loc)}</span>`
        : `<button class="link loc" onclick="seekDiagnosisVideo(${Number(r.start) || 0})">${icon('play')}${esc(
            r.loc
          )}</button>`;
      const adviceHtml = renderDiagAdviceHtml(r, st);
      const evidenceList = Array.isArray(r.evidence) ? r.evidence : [];
      const evidenceHtml = evidenceList.length
        ? `<details style="margin-top:6px;font-size:12px;color:#4b5563"><summary style="cursor:pointer;color:#6b7280">查看取证依据（${evidenceList.length} 条）</summary><ul style="margin:4px 0 0 16px;padding:0;line-height:1.5">${evidenceList
            .map(
              e =>
                `<li><span class="muted">[${esc(e.timecode || '')} · ${esc(
                  e.channel_label || e.channel || '证据'
                )}]</span> ${esc(e.text || '')}</li>`
            )
            .join('')}</ul></details>`
        : '';
      return `<tr><td><div class="ruleTitle"><i class="dot ${dotCls}"></i>${renderRuleLevelBadge(r.level)}${esc(
        r.rule
      )}</div>${locHtml}</td><td>${esc(r.why)}${evidenceHtml}</td><td>${adviceHtml}</td></tr>`;
    })
    .join('')}</tbody></table></div>${
    diagState.onlyIssuesVideo && !issues ? '<p class="empty">没有待修改项，核心与红线规则均已达标！</p>' : ''
  }<div class="footnote">终审引擎：${esc(diagState.videoModel || 'GEO 双轨引擎')} · 点击时间段可定位画面。</div>`;
}

function pickDiagnosisVideo(file) {
  if (!file) return;
  if (!/\.(mp4|mov|webm)$/i.test(file.name) || !file.size) {
    toast('请选择有效的 MP4、MOV 或 WebM 视频文件');
    return;
  }
  if (file.size > 200 * 1024 * 1024) {
    toast('视频文件超过 200MB 限制，请压缩后再上传');
    return;
  }
  if (diagState.videoFileUrl) URL.revokeObjectURL(diagState.videoFileUrl);
  diagState.videoFileObj = file;
  diagState.videoFileUrl = URL.createObjectURL(file);
  diagState.videoName = file.name;
  diagState.videoSeconds = 0;
  diagState.videoApproved = false;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  // 保留已从脚本同步或用户手填的拟发布标题；仅为空时按「脚本标题 → 有意义的中文文件名」自动补齐
  if (!String(diagState.videoTitle || '').trim()) {
    const linked = diagState.scriptIndex >= 0 ? state.scripts[diagState.scriptIndex] : null;
    const syncedTitle = extractScriptTitle(diagState.scriptText, linked);
    if (syncedTitle) {
      diagState.videoTitle = syncedTitle;
    } else {
      const stem = file.name.replace(/\.[^.]+$/, '').trim();
      const isHashOrCam =
        /^[0-9a-f_-]{12,}$/i.test(stem) ||
        /^(IMG|VID|MOV|CLIP|VIDEO|WX_CAMERA|EXPORT|OUTPUT|FINAL|SCREEN)[_\-\s0-9]*$/i.test(stem);
      if (stem && !isHashOrCam && /[\u4e00-\u9fff]/.test(stem)) {
        diagState.videoTitle = stem;
      }
    }
  }
  render();
}

function clearDiagnosisVideo() {
  if (diagState.videoFileUrl) URL.revokeObjectURL(diagState.videoFileUrl);
  diagState.videoFileObj = null;
  diagState.videoFileUrl = '';
  diagState.videoName = '';
  diagState.videoTitle = '';
  diagState.videoSeconds = 0;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  diagState.videoApproved = false;
  render();
}

function onVideoTitleInput(val) {
  diagState.videoTitle = val;
}

function setupVideoPlayer() {
  const el = $('player');
  if (!el || !diagState.videoFileUrl) return;
  el.onloadedmetadata = () => {
    if (Number.isFinite(el.duration) && el.duration > 0) {
      diagState.videoSeconds = el.duration;
      if ($('videoTimeText')) $('videoTimeText').textContent = fmtVideoStamp(el.duration);
    }
  };
  el.src = diagState.videoFileUrl;
}

function seekDiagnosisVideo(sec) {
  const el = $('player');
  if (!el) return;
  el.pause();
  el.currentTime = Math.max(0, Number(sec) || 0);
  el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

async function runVideoDiagnosis() {
  if (diagState.videoBusy) return;
  if (!diagState.videoFileObj) {
    toast('请先选择需要诊断的本地视频文件');
    return;
  }
  const title = (diagState.videoTitle || '').trim();
  diagState.videoBusy = true;
  if ($('videoReviewPanel')) $('videoReviewPanel').innerHTML = renderVideoReviewPanel();
  document.querySelectorAll('#bottom button').forEach(btn => {
    btn.disabled = true;
  });
  try {
    const manualRules = Array.isArray(scriptDraft.manualRules) ? scriptDraft.manualRules : [];
    const videoEl = $('player');
    const realDur =
      videoEl && Number.isFinite(videoEl.duration) && videoEl.duration > 0
        ? videoEl.duration
        : diagState.videoSeconds || 60;
    const fd = new FormData();
    fd.append('video_file', diagState.videoFileObj, diagState.videoName || diagState.videoFileObj.name);
    fd.append('title', title);
    fd.append('duration', String(realDur));
    fd.append('script_text', diagState.scriptText || '');
    fd.append('extra_rules', JSON.stringify(manualRules));
    const resp = await apiFetch('/api/diagnosis/video', { method: 'POST', body: fd });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `视频诊断失败（HTTP ${resp.status}）`);
    }
    diagState.videoReview = data.items || [];
    diagState.videoMeta = {
      status: data.status || 'ok',
      saved: data.saved !== false,
      save_warning: data.save_warning || '',
      checked_rules: Number(data.checked_rules || 0),
      skipped_rules: Array.isArray(data.skipped_rules) ? data.skipped_rules : [],
      summary: data.summary || null
    };
    diagState.videoCoverage = data.coverage || null;
    diagState.videoModel = data.model || '';
    diagState.onlyIssuesVideo = false;
    if (data.save_warning) {
      toast(data.save_warning);
    } else if (data.coverage && data.coverage.incomplete) {
      toast(`视频诊断完成（存在部分取证缺失，请留意顶部提示）`);
    } else {
      toast(`视频诊断完成（共检查 ${diagState.videoReview.length} 项）`);
    }
  } catch (err) {
    toast(err.message || '视频诊断失败，请检查后端服务');
  } finally {
    diagState.videoBusy = false;
    render();
  }
}
