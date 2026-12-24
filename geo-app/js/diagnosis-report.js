function fmtVideoStamp(sec) {
  const n = Math.max(0, Math.floor(Number(sec) || 0));
  return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
}

function getScriptItemStatus(r) {
  const s = String(r?.status || '').toLowerCase();
  if (s === 'pass' || s === 'issue' || s === 'optional' || s === 'unverifiable') return s;
  return r?.ok ? 'pass' : 'issue';
}

function summarizeDiagCounts(rows) {
  let issues = 0;
  let optionals = 0;
  let unverifiables = 0;
  let passed = 0;
  for (const r of rows) {
    const st = getScriptItemStatus(r);
    if (st === 'issue') issues += 1;
    else if (st === 'optional') optionals += 1;
    else if (st === 'unverifiable') unverifiables += 1;
    else passed += 1;
  }
  return { issues, optionals, unverifiables, passed };
}

function renderDiagAdviceHtml(r, st) {
  if (st === 'pass') return '<span class="pass">符合</span>';
  if (st === 'optional') return `<span class="tag" style="margin-right:6px;">可选优化</span>${esc(r.advice)}`;
  if (st === 'unverifiable') return `<span class="tag" style="margin-right:6px;">无法核实</span>${esc(r.advice)}`;
  return esc(r.advice);
}

function setDiagFilter(isVideo, onlyIssues) {
  if (isVideo) {
    diagState.onlyIssuesVideo = onlyIssues;
  } else {
    diagState.onlyIssuesScript = onlyIssues;
  }
  render();
}

function buildDiagMarkdown(isVideo) {
  const rows = (isVideo ? diagState.videoReview : diagState.scriptReview) || [];
  const clean = t => String(t || '').replaceAll('|', '\\|').replace(/\r?\n/g, ' ');
  const lines = [
    `# GEO ${isVideo ? '视频' : '脚本'}诊断报告`,
    '',
    ...(isVideo ? [`成片：${clean(diagState.videoName)} ｜ 拟发布标题：${clean(diagState.videoTitle)}`, ''] : []),
    ...(isVideo
      ? [
          '| GEO 规则 | 时间段 | 结果 | 问题说明 | 修改建议 |',
          '| --- | --- | --- | --- | --- |',
          ...rows.map(r => {
            const st = getScriptItemStatus(r);
            const statusText =
              st === 'pass' ? '符合' : st === 'optional' ? '可选优化' : st === 'unverifiable' ? '无法核实' : '建议修改';
            const adviceText = st === 'pass' ? '保留' : r.advice;
            return `| ${clean(r.rule)} | ${clean(r.loc)} | ${statusText} | ${clean(r.why || '')} | ${clean(adviceText)} |`;
          })
        ]
      : [
          '| GEO 规则 | 位置 | 结果 | 问题说明 | 修改建议 |',
          '| --- | --- | --- | --- | --- |',
          ...rows.map(r => {
            const st = getScriptItemStatus(r);
            const statusText =
              st === 'pass' ? '符合' : st === 'optional' ? '可选优化' : st === 'unverifiable' ? '无法核实' : '建议修改';
            const adviceText = st === 'pass' ? '保留' : r.advice;
            return `| ${clean(r.rule)} | ${clean(r.loc)} | ${statusText} | ${clean(r.why || '')} | ${clean(adviceText)} |`;
          })
        ])
  ];
  return lines.join('\n');
}
