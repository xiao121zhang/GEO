let busy = false;

const videos = [
  ['选购前一定要了解的三个要点', '家电研究所', '62秒', '1.2万', '问答式标题 · 实测对比'],
  ['普通家庭如何挑选适合自己的产品', '生活实验室', '48秒', '8,620', '场景切入 · 参数解释'],
  ['别只看价格，这些细节更重要', '好物观察', '75秒', '5,310', '清单结构 · 证据展示'],
  ['真实使用体验：优缺点一次讲清', '实用指南', '90秒', '3,450', '真实案例 · 总结建议']
];

const videoStats = [
  ['386', '2,410', '18.6万'],
  ['215', '1,320', '9.8万'],
  ['142', '860', '6.2万'],
  ['98', '620', '3.5万']
];

const rules = [
  ['标题直接回应用户问题', '标题', '82%', '使用明确的对象、需求或问题，减少泛化标题。'],
  ['开头快速给出核心答案', '脚本结构', '75%', '前段直接回应提问词，再展开原因和建议。'],
  ['使用可核实的事实与证据', '论证证据', '68%', '结合产品资料、实测、明确参数或来源。'],
  ['画面与口播内容一致', '视觉表达', '64%', '关键结论配合字幕、实物或演示画面。'],
  ['结尾总结适用人群与建议', '脚本结构', '59%', '明确适用条件，避免不加限制的绝对结论。']
];

function collectionWords() {
  const words = state.words;
  if (words.every(word => !('checked' in word))) return words;
  return words.filter(word => word.checked === true);
}

function collectionPage() {
  const queue = collectionWords();
  return head('视频采集', '模拟爬虫根据已确认的提问词查询豆包，并采集回答中引用的抖音视频。') +
    `<div class="card"><h2>采集配置</h2><div class="grid two"><div><label>采集来源</label><input value="豆包" disabled></div><div><label>每个提问词采集轮次</label><select id="round"><option>1 轮</option><option>3 轮</option><option>5 轮</option></select></div></div><label>待采集队列 · ${queue.length} 个提问词</label><p>${
      queue.map(w => `<span class="tag" style="margin:3px">${esc(w.text)}</span>`).join('') || '请先返回勾选提问词'
    }</p><div class="notice">采集记录应保留提问词、采集时间、豆包回答、引用链接及视频元数据。原型每词展示 4 条模拟记录。</div><div class="actions"><button class="primary" onclick="collect()" ${busy || !queue.length ? 'disabled' : ''}>${
      busy ? '采集中…' : state.collected ? '重新采集' : '启动采集'
    }</button></div><div id="progress"></div></div>${
      state.collected && queue.length
        ? `<div class="card"><div class="row between"><h2>采集结果</h2><span class="tag green">采集完成 · ${queue.length * videos.length} 条</span></div><table><tr><th>关联提问词</th><th>视频标题</th><th>视频链接</th><th>视频时长</th><th>点赞数</th><th>评论数</th><th>收藏数</th><th>粉丝量</th></tr>${queue
            .flatMap(w =>
              videos.map(
                (v, i) =>
                  `<tr><td>${esc(w.text)}</td><td><button class="link" onclick="videoDetail(${i})">${v[0]}</button></td><td><button class="link" onclick="videoDetail(${i})" title="模拟链接，不可访问">douyin.com/video/DEMO-${i + 1}</button></td><td>${v[2]}</td><td>${v[3]}</td><td>${videoStats[i][0]}</td><td>${videoStats[i][1]}</td><td>${videoStats[i][2]}</td></tr>`
              )
            )
            .join('')}</table><div class="actions"><button class="primary" onclick="go(3)">进入规则分析</button></div></div>`
        : ''
    }`;
}

function analysisPage() {
  const count = collectionWords().length;
  return head('规则分析', '利用 LLM 分析已收录视频的标题、脚本结构、论证证据及视觉表达，提炼可复用规则。') +
    `<div class="card"><div class="row between"><div><h2>分析样本</h2><p class="muted">${state.collected ? count * videos.length : 0} 条收录视频 · ${count} 个提问词</p></div><button class="primary" onclick="analyze()">${
      state.rules ? '重新分析' : '开始规则分析'
    }</button></div><div class="notice">仅分析正样本可得到共性特征，不能证明收录因果关系。以下支持率均为模拟展示，后续需通过对照实验验证。</div></div>${
      state.rules
        ? `<div class="card"><div class="row between"><h2>共性规则库</h2><span class="tag">V1.0 · 模拟结果</span></div>${rules
            .map(
              (r, i) =>
                `<div class="tile" style="margin:10px 0"><div class="row between"><h3><input type="checkbox" id="rule${i}" checked onchange="selectRules()"> ${r[0]}</h3><span class="tag">${r[1]}</span></div><p>${r[3]}</p><div class="row between"><span class="muted">样本支持率（示例）</span><b>${r[2]}</b></div><div class="bar"><i style="width:${r[2]}"></i></div><button class="link" onclick="ruleDetail(${i})">查看样本依据</button></div>`
            )
            .join('')}<div class="actions"><button class="primary" onclick="selectRules();go(4)">应用所选规则，生成脚本</button></div></div>`
        : ''
    }`;
}

function restoreRuleSelection() {
  if (!state.selected) return;
  rules.forEach((_, i) => {
    if ($('rule' + i)) $('rule' + i).checked = state.selected.includes(i);
  });
}

function collect() {
  if (!requireStep(state.confirmed, '请先确认提问词', 1)) return;
  if (busy) return;
  const task = state;
  const queue = collectionWords().map(word => word.text);
  if (!requireStep(queue.length, '请先勾选提问词', 1)) return;
  busy = true;
  render();
  let p = 0;
  let t = setInterval(() => {
    p += 25;
    if ($('progress')) {
      $('progress').innerHTML = `<p>模拟采集进度 ${p}%</p><div class="bar"><i style="width:${p}%"></i></div>`;
    }
    if (p >= 100) {
      clearInterval(t);
      busy = false;
      const current = collectionWords();
      if (state !== task || !state.confirmed || current.length !== queue.length || current.some((word, i) => word.text !== queue[i])) {
        render();
        return;
      }
      state.collected = true;
      state.rules = false;
      state.report = false;
      save();
      render();
      toast('模拟采集完成');
    }
  }, 350);
}

function videoDetail(i) {
  let v = videos[i];
  modal(
    '视频详情',
    `<h3>${v[0]}</h3><p>账号：${v[1]}　时长：${v[2]}　点赞：${v[3]}</p><p>评论：${videoStats[i][0]}　收藏：${videoStats[i][1]}　粉丝量：${videoStats[i][2]}</p><p>视频链接：<code>https://www.douyin.com/video/DEMO-${i + 1}</code>（模拟链接，不可访问）</p><p>内容特征：${v[4]}</p><h3>模拟脚本摘要</h3><p>从消费者的实际选购问题切入，介绍关键判断条件，并结合具体情境进行说明。</p><div class="notice">演示记录，无真实视频链接或豆包回答。</div>`
  );
}

function analyze() {
  if (!requireStep(state.collected, '请先完成视频采集', 2)) return;
  state.rules = true;
  state.selected = rules.map((_, i) => i);
  save();
  render();
  toast('模拟规则分析完成');
}

function selectRules() {
  state.selected = rules.map((_, i) => i).filter(i => $('rule' + i)?.checked);
  save();
}

function ruleDetail(i) {
  let r = rules[i];
  modal(
    '规则依据',
    `<h3>${r[0]}</h3><p>${r[3]}</p><p>示例支持率：${r[2]}</p><h3>示例视频</h3>${videos
      .slice(0, 2)
      .map(v => `<p>${v[0]} — ${v[4]}</p>`)
      .join('')}<p class="muted">以上为模拟证据，不代表实际统计。</p>`
  );
}
