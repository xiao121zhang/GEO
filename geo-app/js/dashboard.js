function loadTask(i) {
  state = structuredClone(history[i]);
  save();
  go([1, 2, 3, 4].find(i => !status(i - 1)) || (state.results.length ? 5 : 4));
}

function removeTask(i) {
  if (confirm('删除该历史任务？')) {
    history.splice(i, 1);
    save();
    render();
  }
}

let df = { brand: '', product: '', period: 'all' };

function allTasks() {
  return [...new Map([...history.filter(x => x.name), ...(state.name ? [state] : [])].map(x => [x.created, x])).values()].sort(
    (a, b) => new Date(b.created) - new Date(a.created)
  );
}

function openDash(i, n) {
  let t = allTasks()[i];
  if (!t) return;
  if (t.created !== state.created) {
    if (state.name) archive();
    state = structuredClone(t);
    save();
  }
  go(n || nextStage(t));
}

function dashboard() {
  let all = allTasks();
  let brandSet = [...new Set(all.map(t => t.brand).filter(Boolean))];
  let productSet = [...new Set(all.filter(t => !df.brand || t.brand === df.brand).map(t => t.product).filter(Boolean))];
  let now = new Date();
  let cut = df.period === 'all' ? 0 : now.getTime() - Number(df.period) * 86400000;
  let tasks = all.filter(
    t =>
      (!df.brand || t.brand === df.brand) &&
      (!df.product || t.product === df.product) &&
      (df.period === 'all' || new Date(t.created).getTime() >= cut)
  );
  let records = tasks.flatMap(t => t.results.filter(r => ['已收录', '未收录'].includes(r.status)));
  let yes = records.filter(r => r.status === '已收录').length;
  let rate = records.length ? ((yes / records.length) * 100).toFixed(1) + '%' : '—';
  let idx = t => all.indexOf(t);
  let pending = tasks.filter(t => !t.report);
  let totalScripts = tasks.reduce((a, t) => a + t.scripts.length, 0);
  let totalVideos = tasks.reduce((a, t) => a + (t.collected ? t.words.length * 4 : 0), 0);
  let opt = (a, v) => '<option value="">全部</option>' + a.map(x => `<option value="${esc(x)}" ${x === v ? 'selected' : ''}>${esc(x)}</option>`).join('');

  let wordMap = new Map();
  records.forEach(r => {
    let a = wordMap.get(r.word) || [0, 0];
    a[1]++;
    if (r.status === '已收录') a[0]++;
    wordMap.set(r.word, a);
  });
  let ranks = [...wordMap].sort((a, b) => b[1][0] / b[1][1] - a[1][0] / a[1][1]).slice(0, 5);

  let days = new Map();
  records
    .filter(r => r.date)
    .forEach(r => {
      let a = days.get(r.date) || [0, 0];
      a[1]++;
      if (r.status === '已收录') a[0]++;
      days.set(r.date, a);
    });
  let trend = [...days].sort((a, b) => a[0].localeCompare(b[0])).slice(-6);
  let points = trend.map(([d, a], i) => [trend.length === 1 ? 290 : 55 + (i * 470) / (trend.length - 1), 160 - (a[0] / a[1]) * 120, d, a]);

  let chart = trend.length
    ? `<svg class="chart" viewBox="0 0 560 200" role="img" aria-label="按检测日期统计收录率">${[0, 25, 50, 75, 100]
        .map(
          v =>
            `<line x1="45" x2="540" y1="${160 - v * 1.2}" y2="${160 - v * 1.2}" stroke="#e8edf5" stroke-dasharray="4 4"/><text x="36" y="${
              164 - v * 1.2
            }" text-anchor="end" fill="#8490a3" font-size="11">${v}%</text>`
        )
        .join('')}${
        points.length > 1
          ? `<polygon points="${points[0][0]},160 ${points.map(p => p.slice(0, 2).join(',')).join(' ')} ${
              points[points.length - 1][0]
            },160" fill="#eef4ff"/><polyline points="${points.map(p => p.slice(0, 2).join(',')).join(' ')}" fill="none" stroke="#2867e8" stroke-width="2.5"/>`
          : ''
      }${points
        .map(
          ([x, y, d, a]) =>
            `<circle cx="${x}" cy="${y}" r="4" fill="white" stroke="#2867e8" stroke-width="2"><title>${esc(d)}：${a[0]}/${a[1]}</title></circle><text x="${x}" y="${
              y - 10
            }" text-anchor="middle" fill="#2867e8" font-size="12">${((a[0] / a[1]) * 100).toFixed(0)}%</text><text x="${x}" y="183" text-anchor="middle" fill="#8490a3" font-size="11">${esc(
              d.slice(5)
            )}</text>`
        )
        .join('')}</svg>`
    : '<div class="empty">暂无有效检测数据，上传收录结果后展示趋势。</div>';

  let outcomes = tasks
    .flatMap(t => [
      ...(t.report ? [{ t, n: 5, label: '收录归因报告' }] : []),
      ...(t.scripts.length ? [{ t, n: 4, label: '创作脚本（' + t.scripts.length + ' 条）' }] : []),
      ...(t.rules ? [{ t, n: 3, label: '收录规则报告' }] : [])
    ])
    .slice(0, 4);

  return `<div class="dash mockdash"><div class="row between dashheading"><div><h1>工作台</h1><p class="muted">GEO 视频分析与内容优化</p></div><button class="primary" onclick="newTask()">＋ 新建任务</button></div>
<div class="card compact"><div class="row between"><h2>当前任务</h2><span class="tag ${state.report ? 'green' : ''}">${
    state.report ? '已完成' : '进行中'
  }</span></div><div class="row between currentline"><div><h3>${esc(state.name || '新建分析任务')}</h3><span class="muted">品牌：${esc(
    state.brand || '待填写'
  )}　产品：${esc(state.product || '待填写')}　提问词：${state.words.length}个</span></div><button class="link" onclick="${
    state.name ? 'go(' + nextStage(state) + ')' : 'newTask()'
  }">继续任务 →</button></div><div class="dashsteps">${['提问词', '视频采集', '规则分析', '脚本生成', '收录归因']
    .map(
      (n, i) =>
        `<button class="dashstep ${status(i) ? 'complete' : i + 1 === nextStage(state) ? 'current' : ''}" onclick="go(${i + 1})"><span class="stepcircle">${
          status(i) ? '✓' : i + 1 === nextStage(state) ? '●' : ''
        }</span><span>${n}</span></button>${i < 4 ? '<span class="stepchev">›</span>' : ''}`
    )
    .join('')}</div></div>
<div class="grid four">${[
    ['累计分析任务', tasks.length, '进行中 ' + pending.length + ' 个'],
    ['累计采集视频', totalVideos, '覆盖 ' + new Set(tasks.filter(t => t.collected).flatMap(t => t.words.map(w => w.text))).size + ' 个提问词'],
    ['累计生成脚本', totalScripts, '已检测 ' + records.length + ' 条'],
    ['累计视频收录率', rate, '已收录 ' + yes + ' 条']
  ]
    .map(x => `<div class="card"><span class="muted">${x[0]}</span><div class="metric">${x[1]}</div><span class="sub">${x[2]}</span></div>`)
    .join('')}</div>
<div class="grid two chartrow"><div class="card"><div class="row between"><h2>视频收录率趋势</h2><span class="sub">最近6个检测日期</span></div>${chart}</div><div class="card"><h2>提问词收录效果排行</h2>${
    ranks.length
      ? ranks
          .slice(0, 4)
          .map(
            ([w, a]) =>
              `<div class="rank"><div class="row between"><span>${esc(w)}</span><span style="color:#2867e8">${((a[0] / a[1]) * 100).toFixed(
                0
              )}%</span></div><div class="bar"><i style="width:${(a[0] / a[1]) * 100}%"></i></div></div>`
          )
          .join('')
      : '<div class="empty">暂无有效检测数据</div>'
  }</div></div>
<div class="grid two"><div class="card"><h2>待办事项</h2>${
    pending.length
      ? pending
          .slice(0, 3)
          .map(
            t =>
              `<div class="entry row between"><div><strong>${esc(t.name)}</strong><p class="sub">${stage(t)}</p></div><button class="link" onclick="openDash(${idx(
                t
              )},${nextStage(t)})">去处理 ›</button></div>`
          )
          .join('')
      : '<div class="empty">暂无待办事项</div>'
  }</div><div class="card"><h2>最新分析成果</h2>${
    outcomes.length
      ? outcomes
          .slice(0, 3)
          .map(
            o =>
              `<div class="entry row between"><div class="row"><span class="docicon">▤</span><div><strong>${esc(o.t.product)}${
                o.label
              }</strong><p class="sub">${o.n === 3 ? '规则分析' : o.n === 4 ? '脚本生成' : '归因分析'} · ${esc(
                String(o.t.created).slice(0, 10)
              )}</p></div></div><button class="link" onclick="openDash(${idx(o.t)},${o.n})">查看 ›</button></div>`
          )
          .join('')
      : '<div class="empty">暂无分析成果</div>'
  }</div></div>
<div class="card"><div class="row between"><h2>最近任务</h2><button class="link" onclick="go(6)">全部任务 →</button></div><table><tr><th>任务名称</th><th>产品</th><th>任务进度</th><th>收录率</th><th>操作</th></tr>${tasks
    .slice(0, 3)
    .map(t => {
      let a = t.results.filter(r => ['已收录', '未收录'].includes(r.status));
      return `<tr><td>${esc(t.name)}</td><td>${esc(t.product)}</td><td>${stage(t)}</td><td>${
        a.length ? ((a.filter(r => r.status === '已收录').length / a.length) * 100).toFixed(0) + '%' : '—'
      }</td><td><button class="link" onclick="openDash(${idx(t)},${nextStage(t)})">查看</button></td></tr>`;
    })
    .join('')}</table></div><div class="sub" style="text-align:center">工作台数据来自本地任务记录 · 示例数据仅用于原型演示</div></div>`;
}

if (!localStorage.geoV7ChartSeeded) {
  let t = history.find(
    x => x.name === '海尔空调 GEO 收录分析（示例）' && x.results.length === 2 && x.results.every(r => r.title.startsWith('演示视频：'))
  );
  if (t) {
    let ws = ['家用空调哪个品牌好', '一级能效空调推荐', '空调怎么选比较省电', '变频空调和定频区别'];
    t.words = ws.map(text => ({ text, source: '系统推荐' }));
    t.results = [];
    [4, 5, 5, 6, 7, 8].forEach((y, i) => {
      for (let j = 0; j < 10; j++) {
        t.results.push({
          title: '演示视频 ' + (i + 1) + '-' + (j + 1),
          word: ws[(j + i) % 4],
          status: j < y ? '已收录' : '未收录',
          date: '2026-11-' + (20 + i),
          script: '1',
          execution: j < y ? '标题回应问题' : '待优化证据'
        });
      }
    });
    if (state.created === t.created && state.results.length === 2) state = structuredClone(t);
    save();
  }
  localStorage.geoV7ChartSeeded = '1';
}
