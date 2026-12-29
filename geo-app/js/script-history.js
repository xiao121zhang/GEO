async function openScriptHistory(nextScope) {
  const isAdmin = currentUser?.role === 'admin';
  if (nextScope) {
    historyScope = nextScope;
  } else if (!isAdmin) {
    historyScope = 'mine';
  }
  const activeScope = isAdmin ? (historyScope === 'mine' ? 'mine' : 'all') : 'mine';
  try {
    const resp = await apiFetch(`/api/scripts?scope=${encodeURIComponent(activeScope)}`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `加载失败（HTTP ${resp.status}）`);
    }
    scriptHistoryCache = data.history || [];
    const scopeBar = isAdmin
      ? `<div class="row" style="gap:8px;margin:10px 0"><button class="${
          activeScope === 'all' ? 'primary' : ''
        }" onclick="openScriptHistory('all')">全部用户历史</button><button class="${
          activeScope === 'mine' ? 'primary' : ''
        }" onclick="openScriptHistory('mine')">仅看我的历史</button></div>`
      : '';
    if (!scriptHistoryCache.length) {
      modal('历史生成脚本', scopeBar + '<div class="empty">暂无历史生成记录</div>');
      return;
    }
    const body =
      scopeBar +
      scriptHistoryCache
        .map((item, idx) => {
          const preview = String(item.content || '').trim();
          const ruleFilesText = Array.isArray(item.rule_files) && item.rule_files.length ? item.rule_files.join('、') : '';
          const refPreview = item.reference_filename
            ? String(item.reference_filename).trim().slice(0, 100) +
              (String(item.reference_filename).trim().length > 100 ? '…' : '')
            : '';
          const ownerTag = isAdmin
            ? ` <span class="tag" style="margin-left:6px">👤 ${esc(item.username || 'admin')}</span>`
            : '';
          return `<div class="tile" style="margin:10px 0"><div class="row between"><div><strong>#${item.id} · ${esc(
            item.duration
          )}</strong>${ownerTag}</div><span class="muted small">${esc(
            formatHistoryTime(item.updated_at || item.created_at)
          )}</span></div>${
            ruleFilesText ? `<p class="muted small">规则文件：${esc(ruleFilesText)}</p>` : ''
          }${
            refPreview ? `<p class="muted small">参考资料：${esc(refPreview)}</p>` : ''
          }<pre style="white-space:pre-wrap;font:inherit;background:#f7f9fc;padding:10px;border-radius:6px;max-height:180px;overflow:auto;margin:8px 0">${esc(
            preview
          )}</pre><div class="actions" style="margin-top:8px"><button onclick="copyHistoryScript(${idx})">复制</button><button onclick="downloadHistoryDocx(${idx})">下载 Word</button><button onclick="loadHistoryScript(${idx})">载入编辑</button><button onclick="deleteHistoryScript(${item.id})">删除</button></div></div>`;
        })
        .join('');
    modal(`历史生成脚本（共 ${scriptHistoryCache.length} 条）`, body);
  } catch (err) {
    modal('加载历史脚本失败', `<p>${esc(err.message || '请确认已启动 python main.py')}</p>`);
  }
}

async function exportDocxFile(filename, text) {
  const cleaned = String(text || '').trim();
  if (!cleaned) {
    toast('脚本内容为空，无法下载');
    return;
  }
  try {
    const resp = await apiFetch('/api/scripts/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename, text: cleaned })
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw new Error(data.error || `导出失败（HTTP ${resp.status}）`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename.endsWith('.docx') ? filename : `${filename}.docx`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`已导出 ${a.download}`);
  } catch (err) {
    toast(err.message || '导出 Word 失败');
  }
}

function downloadScriptDocx(i) {
  const text = $('script' + i)?.value || state.scripts[i]?.text || '';
  exportDocxFile(`脚本${i + 1}.docx`, text);
}

function downloadHistoryDocx(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  exportDocxFile(`脚本_${item.id}.docx`, item.content || '');
}

async function copyHistoryScript(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  try {
    await navigator.clipboard.writeText(item.content || '');
    toast('已复制历史脚本');
  } catch (e) {
    toast('复制失败，请点击“载入编辑”后手动复制');
  }
}

function loadHistoryScript(idx) {
  const item = scriptHistoryCache[idx];
  if (!item) return;
  state.scripts = [
    {
      id: item.id,
      fromHistory: true,
      target: '',
      duration: item.duration || '60秒',
      text: item.content || '',
      mode: 'llm',
      provider: '',
      model: ''
    }
  ];
  closeModal();
  if (page === 5) {
    diagState.scriptIndex = 0;
    diagState.scriptText = item.content || '';
    diagState.scriptVersion = 1;
    diagState.scriptDirty = false;
    diagState.scriptApproved = false;
    diagState.scriptReview = null;
    diagState.shotItems = [];
    diagState.shotChecks = {};
    diagState.videoTitle = '';
    render();
  } else {
    refreshGeneratedScriptsUI();
  }
  toast(`已载入历史脚本 #${item.id}`);
}

async function deleteHistoryScript(id) {
  if (!confirm(`确定删除历史脚本 #${id}？`)) return;
  try {
    const resp = await apiFetch(`/api/scripts?id=${encodeURIComponent(id)}`, { method: 'DELETE' });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || '删除失败');
    }
    state.scripts = state.scripts.filter(s => s.id !== id);
    refreshGeneratedScriptsUI();
    toast(`已删除历史脚本 #${id}`);
    openScriptHistory();
  } catch (err) {
    toast(err.message || '删除历史脚本失败');
  }
}
