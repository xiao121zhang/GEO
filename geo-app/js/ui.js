const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
}[c]));

function toast(s) {
  $('toast').textContent = s;
  $('toast').style.display = 'block';
  setTimeout(() => {
    $('toast').style.display = 'none';
  }, 2500);
}

function icon(name) {
  const paths = {
    dash: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    word: 'M14 18H9l-5 3v-4a3 3 0 0 1-2-3V6a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v7a5 5 0 0 1-5 5h-3 M7 9h10M7 13h6',
    collect: 'M12 3v12m-5-5 5 5 5-5 M4 15v4q0 2 2 2h12q2 0 2-2v-4',
    rules: 'M4 6h4m4 0h8M4 12h9m4 0h3M4 18h4m4 0h8 M8 4h4v4H8zM13 10h4v4h-4zM8 16h4v4H8z',
    edit: 'M12 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-7 M8 16l1-4L19 2l3 3-10 10-4 1z M16 5l3 3',
    doc: 'M5 2h10l5 5v13a2 2 0 0 1-2 2H5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z M14 2v6h6 M8 14l3 3 5-6',
    video: 'M5 5h10q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V7q0-2 2-2zM17 10l5-3v10l-5-3M7 10l5 2-5 2z',
    chart: 'M3 3v17h18M7 16v-5m5 5V6m5 10V9',
    clock: 'M3 10a9 9 0 1 1 1 7M3 5v5h5 M12 7v5l4 2',
    arrow: 'M4 12h16m-6-6 6 6-6 6',
    folder: 'M2 7V5q0-2 2-2h6l3 3h7q2 0 2 2v10q0 2-2 2H4q-2 0-2-2zM3 10h18',
    check: 'M5 12l4 4 10-10',
    copy: 'M9 8h10q2 0 2 2v10q0 2-2 2H9q-2 0-2-2V10q0-2 2-2zM4 16H3V2h13v2',
    upload: 'M12 16V3m-5 5 5-5 5 5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
    refresh: 'M20 10a8.5 8.5 0 1 0 0 5M20 4v6h-6',
    play: 'M6 4l13 8-13 8z'
  };
  return `<svg class="ico" width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${
    paths[name] || ''
  }"/></svg>`;
}

function steps(completed) {
  return (
    '<div class="track">' +
    names
      .slice(1, 8)
      .map((n, i) => {
        const stepPage = i + 1;
        const enabled = ENABLED_PAGES.has(stepPage);
        const done = completed?.[i];
        const optional = stepPage === 2 && (!completed || (!state.collected && completed[2]));
        const classes = ['stop', page === stepPage && 'on', done && 'done', !enabled && 'disabled'].filter(Boolean).join(' ');
        const action = enabled ? `onclick="go(${stepPage})"` : 'disabled title="功能暂未开放"';
        return `<button type="button" class="${classes}" ${action}><b>${done ? icon('check') : optional && completed ? '–' : stepPage}</b>${n}${optional ? '<small>可选</small>' : ''}</button>`;
      })
      .join('<em></em>') +
    '</div>'
  );
}

function head(title, desc, actionsHtml = '') {
  const rightHtml = actionsHtml ? `<div class="row" style="flex-wrap:wrap">${actionsHtml}</div>` : '';
  return `<div class="row between" style="align-items:flex-end;flex-wrap:wrap;gap:12px"><div><h1>${title}</h1><p class="muted" style="margin:4px 0 0">${desc}</p></div>${rightHtml}</div>${steps()}`;
}

function field(id, label, value = '', ph = '') {
  return `<label for="${id}">${label}</label><input id="${id}" value="${esc(value)}" placeholder="${ph}">`;
}

function modal(title, body) {
  $('dialog').innerHTML = `<div class="overlay" onclick="if(event.target===this)closeModal()"><div class="modal"><div class="row between"><h2>${title}</h2><button onclick="closeModal()">关闭</button></div>${body}</div></div>`;
}

function closeModal() {
  $('dialog').innerHTML = '';
}

function formatHistoryTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN');
}

async function copyText(text) {
  const value = String(text ?? '');
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(value);
  } else {
    const area = document.createElement('textarea');
    area.value = value;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
  toast('已复制');
}

function download(name, t) {
  let a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + t], { type: 'text/plain;charset=utf-8' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
