function csvParse(t) {
  let rows = [];
  let r = [];
  let s = '';
  let q = false;
  for (let i = 0; i < t.length; i++) {
    let c = t[i];
    if (c === '"') {
      if (q && t[i + 1] === '"') {
        s += '"';
        i++;
      } else {
        q = !q;
      }
    } else if (c === ',' && !q) {
      r.push(s);
      s = '';
    } else if (c === '\n' && !q) {
      r.push(s.replace(/\r$/, ''));
      rows.push(r);
      r = [];
      s = '';
    } else {
      s += c;
    }
  }
  if (s || r.length) {
    r.push(s.replace(/\r$/, ''));
    rows.push(r);
  }
  return rows;
}

async function importResults(e) {
  if (!e.files[0]) return;
  let rows = csvParse((await e.files[0].text()).replace(/^\ufeff/, ''));
  let h = rows.shift();
  if (!h || !['视频标题', '提问词', '收录状态'].every(k => h.includes(k))) {
    toast('请使用模板中的列名');
    return;
  }
  let count = 0;
  rows.forEach(r => {
    let get = k => r[h.indexOf(k)] || '';
    if (get('视频标题') && get('提问词') && ['已收录', '未收录', '待检测'].includes(get('收录状态'))) {
      state.results.push({
        title: get('视频标题'),
        word: get('提问词'),
        status: get('收录状态'),
        url: get('视频链接'),
        date: get('检测日期'),
        script: get('关联脚本'),
        execution: get('规则执行情况')
      });
      count++;
    }
  });
  state.report = false;
  save();
  render();
  toast('导入 ' + count + ' 条有效记录');
}

function addResult(i = -1) {
  let r = state.results[i] || {};
  modal(
    i < 0 ? '录入检测结果' : '编辑检测结果',
    `${field('rt', '视频标题', r.title)}${field('rw', '提问词', r.word || state.words[0]?.text)}<label>收录状态</label><select id="rs">${[
      '已收录',
      '未收录',
      '待检测'
    ]
      .map(x => `<option ${x === r.status ? 'selected' : ''}>${x}</option>`)
      .join('')}</select>${field('ru', '视频链接', r.url)}${field('rd', '检测日期', r.date || new Date().toISOString().slice(0, 10))}${field(
      'ri',
      '关联脚本编号',
      r.script
    )}${field('re', '规则执行情况', r.execution)}<div class="actions"><button class="primary" onclick="storeResult(${i})">保存</button></div>`
  );
}

function storeResult(i) {
  let r = {
    title: $('rt').value.trim(),
    word: $('rw').value.trim(),
    status: $('rs').value,
    url: $('ru').value,
    date: $('rd').value,
    script: $('ri').value,
    execution: $('re').value
  };
  if (!r.title || !r.word) {
    toast('请填写视频标题和提问词');
    return;
  }
  if (i < 0) state.results.push(r);
  else state.results[i] = r;
  state.report = false;
  save();
  closeModal();
  render();
}

function deleteResult(i) {
  state.results.splice(i, 1);
  state.report = false;
  save();
  render();
}

function attribute() {
  if (!state.results.some(r => r.status !== '待检测')) {
    toast('请先录入有效检测结果');
    return;
  }
  state.report = true;
  save();
  render();
  toast('模拟归因报告已生成');
}

function exportReport() {
  let y = state.results.filter(r => r.status === '已收录').length;
  let n = state.results.filter(r => r.status !== '待检测').length;
  download(
    'GEO归因报告.txt',
    `任务：${state.name}\n已检测：${n}\n已收录：${y}\n收录率：${n ? ((y / n) * 100).toFixed(1) : 0}%\n\n建议：对照分析标题相关性、答案前置、证据充分性与视觉一致性，下一轮采用控制变量测试。\n此报告为模拟结果，不代表真实因果关系。`
  );
}
