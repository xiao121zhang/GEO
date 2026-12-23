function fmtVideoStamp(sec) {
  const n = Math.max(0, Math.floor(Number(sec) || 0));
  return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
}

function getScriptItemStatus(r) {
  const s = String(r?.status || '').toLowerCase();
  if (s === 'pass' || s === 'issue' || s === 'optional' || s === 'unverifiable') return s;
  return r?.ok ? 'pass' : 'issue';
}

function renderSkippedRulesDetailsHtml(skipped) {
  if (!Array.isArray(skipped) || !skipped.length) return '';
  const itemsHtml = skipped
    .map(
      s =>
        `<li style="margin:3px 0"><strong>${esc(s.name || '未命名规则')}</strong>：${esc(
          s.reason || '当前阶段无法核实'
        )}${s.filename ? ` <span class="muted">（${esc(s.filename)}）</span>` : ''}</li>`
    )
    .join('');
  return `<details style="margin-top:6px"><summary style="cursor:pointer">已跳过 ${skipped.length} 条当前阶段不适用或无法核实的规则（点击展开明细）</summary><ul style="margin:6px 0 0 18px;padding:0;font-size:12px;line-height:1.5">${itemsHtml}</ul></details>`;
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

function renderPrioritySummaryHtml(rows, summary, isVideo) {
  const issueRows = rows.filter(r => getScriptItemStatus(r) === 'issue');
  if (!issueRows.length) return '';
  const vetoCount =
    summary && typeof summary.veto_issue_count === 'number'
      ? summary.veto_issue_count
      : issueRows.filter(r => r.level === 'veto').length;
  const coreCount =
    summary && typeof summary.core_issue_count === 'number'
      ? summary.core_issue_count
      : issueRows.length - vetoCount;
  const actions = Array.isArray(summary?.priority_actions) && summary.priority_actions.length
    ? summary.priority_actions
    : issueRows.slice(0, 5);
  const listHtml = actions
    .slice(0, 5)
    .map(a => {
      const badge = a.level === 'veto' ? '<span class="tag" style="background:#fee2e2;color:#b91c1c;margin-right:4px">红线优先</span>' : '';
      const locText = esc(a.loc || (isVideo ? '全片' : '全文'));
      let locPart = `（${locText}）`;
      if (!isVideo && a.line_start) {
        locPart = `（<button type="button" class="link" style="padding:0;font-size:12px" onclick="locateScriptLines(${
          Number(a.line_start) || 1
        }, ${Number(a.line_end) || Number(a.line_start) || 1})">${locText}</button>）`;
      } else if (isVideo && a.start !== null && a.start !== undefined && a.loc !== '全片' && a.loc !== '拟发布标题') {
        locPart = `（<button type="button" class="link" style="padding:0;font-size:12px" onclick="seekDiagnosisVideo(${
          Number(a.start) || 0
        })">${locText}</button>）`;
      }
      return `<li style="margin:3px 0">${badge}<strong>${esc(a.rule || '')}</strong>${locPart}：${esc(a.advice || '')}</li>`;
    })
    .join('');
  return `<div class="notice" style="margin:8px 0 10px;border-color:#fca5a5;background:#fef2f2;color:#7f1d1d"><strong>优先整改汇总：</strong>共 ${
    issueRows.length
  } 处必改项${vetoCount ? `（含 ${vetoCount} 项红线一票否决` + (coreCount ? `、${coreCount} 项核心规则）` : '）') : ''}，建议按以下顺序修改：<ol style="margin:6px 0 0 18px;padding:0;font-size:12px;line-height:1.55">${listHtml}</ol></div>`;
}

function renderRuleLevelBadge(level) {
  if (level === 'veto') {
    return '<span class="tag" style="background:#fee2e2;color:#b91c1c;margin-right:6px">红线</span>';
  }
  return '';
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
