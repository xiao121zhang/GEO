let busy = false;
let crawlWebhookDraft = '';
let crawlPhoneDraft = '';
let crawlLastSubmission = null;
let crawlLinksLoading = false;
let crawlFetchingB = false;
let crawlDouyinLinks = [];
let crawlDouyinVideos = [];
let crawlWordFilter = '';
let crawlPollTimer = null;
let crawlPollAttempts = 0;
let crawlPollStartedAt = 0;
let crawlShowAdvanced = false;
let crawlLoadedForTaskId = null;
let crawlStatusInfo = null;

let ruleAnalysisSourceMode = 'crawler';
let ruleAnalysisSubmitting = false;
let ruleAnalysisApplying = false;
let ruleAnalysisRun = null;
let ruleAnalysisPollTimer = null;
let ruleAnalysisHistory = [];
let ruleGroupFilter = '';
let selectedRuleKeys = new Set();

const RULE_ANALYSIS_EXPORT_FILENAME = 'GEO样本分析规则.md';

function _ruleSectionLabel(r) {
  const sec = String(r?.section || '').trim();
  if (sec) return sec;
  const dim = r?.dimension || '';
  const temporal = r?.temporal_scope || '';
  if (dim === 'title' || r?.evidence_scope === 'title') return '标题';
  if (r?.evidence_scope === 'metadata') return '时长';
  if (temporal === 'opening') return '开场';
  if (temporal === 'ending') return '结尾';
  if (dim === 'proof_credibility') return '论证';
  if (dim === 'visual_subtitle') return '画面';
  if (temporal === 'body' || dim === 'script_structure') return '正文';
  return '全局';
}

function _ruleDisplayName(item) {
  const r = item.rule || {};
  const explicit = String(r.rule_name || '').trim();
  if (explicit) return explicit;
  if (item.isDynamic && String(r.feature_name || '').trim()) return String(r.feature_name).trim();
  const raw = String(r.rule || '').trim();
  return raw.length > 14 ? `${raw.slice(0, 14)}…` : raw || '未命名规则';
}

function _buildSelectedRulesMarkdown(selectedItems, run) {
  const lines = [
    '# GEO 样本分析规则',
    '',
    `> 来源：规则分析任务 \`${run?.run_id || '-'}\` · 共选用 ${selectedItems.length} 条可执行创作规则`,
    '',
  ];
  const byGroup = new Map();
  for (const item of selectedItems) {
    const gk = item.groupLabel || '默认分组';
    if (!byGroup.has(gk)) byGroup.set(gk, []);
    byGroup.get(gk).push(item);
  }
  let idx = 0;
  for (const [groupLabel, items] of byGroup.entries()) {
    lines.push(`## 适用分组：${groupLabel}`, '');
    for (const item of items) {
      idx += 1;
      const r = item.rule || {};
      const st = r.stats || {};
      const sec = _ruleSectionLabel(r);
      const name = _ruleDisplayName(item);
      const srcLabel = item.isDynamic ? 'AI发现' : '样本分析';
      lines.push(`### ${idx}. [${sec}] ${name}`);
      lines.push(`- **执行要求**：${String(r.rule || '').trim()}`);
      if (String(r.actionable_suggestion || '').trim()) {
        lines.push(`- **写稿建议**：${String(r.actionable_suggestion).trim()}`);
      }
      if (String(r.shooting_requirement || '').trim()) {
        lines.push(`- **拍摄/剪辑要求**：${String(r.shooting_requirement).trim()}`);
      }
      if (String(r.applicable_condition || '').trim()) {
        lines.push(`- **适用条件**：${String(r.applicable_condition).trim()}`);
      }
      lines.push(`- **来源与支持率**：${srcLabel} · ${st.support_rate_display || '样本核验通过'}`);
      lines.push('');
    }
  }
  return lines.join('\n').trim() + '\n';
}

function collectionWords() {
  const words = state.words || [];
  const checked = words.filter(word => word.checked === true);
  return checked.length ? checked : words;
}

function defaultCrawlWebhookUrl() {
  if (crawlWebhookDraft) return crawlWebhookDraft;
  if (typeof location !== 'undefined' && location.origin && location.origin !== 'null') {
    return `${location.origin}/api/crawler/doubao/callback`;
  }
  return 'http://127.0.0.1:8000/api/crawler/doubao/callback';
}

function _formatDurationMs(ms) {
  if (!ms || ms <= 0) return '-';
  const totalSec = Math.round(ms / 1000);
  if (totalSec < 60) return `${totalSec}秒`;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}分${String(s).padStart(2, '0')}秒`;
}

function _formatCount(n) {
  if (n === null || n === undefined || n === '') return '-';
  const num = Number(n);
  if (!Number.isFinite(num)) return '-';
  if (num >= 10000) return `${(num / 10000).toFixed(1)}万`;
  return num.toLocaleString('zh-CN');
}

function _subTaskQuestionMap() {
  const map = new Map();
  const list = crawlLastSubmission?.submitted_payload?.task_list || [];
  for (const item of list) {
    if (item.taskId && item.prompt) map.set(item.taskId, item.prompt);
  }
  return map;
}

function _resolveVideoQuestionText(videoRow) {
  if (videoRow.question_text) return videoRow.question_text;
  const subMap = _subTaskQuestionMap();
  if (subMap.has(videoRow.task_id)) return subMap.get(videoRow.task_id);
  const link = crawlDouyinLinks.find(l => l.id === videoRow.link_id || l.task_id === videoRow.task_id);
  if (link?.question_text) return link.question_text;
  if (link && subMap.has(link.task_id)) return subMap.get(link.task_id);
  return videoRow.task_id || '-';
}

function _stopCrawlPoll() {
  if (crawlPollTimer) {
    clearTimeout(crawlPollTimer);
    crawlPollTimer = null;
  }
}

function _nextCrawlPollIntervalMs(elapsedSec) {
  if (elapsedSec < 60) return 3000;
  if (elapsedSec < 180) return 6000;
  return 10000;
}

function _scheduleCrawlPoll() {
  _stopCrawlPoll();
  if (page !== 2) return;
  if (!crawlPollStartedAt) crawlPollStartedAt = Date.now();
  const elapsedSec = Math.floor((Date.now() - crawlPollStartedAt) / 1000);
  if (elapsedSec >= 360) return;

  const delayMs = _nextCrawlPollIntervalMs(elapsedSec);
  crawlPollTimer = setTimeout(async () => {
    crawlPollAttempts += 1;
    await loadDouyinLinks({ silent: true });
    const stage = crawlStatusInfo?.stage || '';
    const hasPending = crawlDouyinLinks.some(l => l.status === 'pending');
    const terminalStages = new Set(['completed', 'partial', 'callback_empty', 'callback_failed', 'timed_out', 'failed']);
    const nowElapsed = Math.floor((Date.now() - crawlPollStartedAt) / 1000);
    const shouldContinue =
      page === 2 &&
      nowElapsed < 360 &&
      !terminalStages.has(stage) &&
      (hasPending || stage === 'waiting_callback' || stage === 'fetching_b' || (crawlLastSubmission?.ok && crawlDouyinVideos.length === 0));

    if (shouldContinue) {
      _scheduleCrawlPoll();
    } else if (stage === 'callback_empty') {
      toast(crawlStatusInfo.message || '豆包检索已完成，但本次回答未引用抖音视频');
    } else if (stage === 'timed_out') {
      toast('采集等待已超 5 分钟，请稍后点击「刷新结果」或重新采集');
    } else if (crawlDouyinVideos.length > 0 && !state.collected) {
      state.collected = true;
      save();
      render();
    }
  }, delayMs);
}

function mountCollectionPage() {
  if (crawlLoadedForTaskId === currentTaskId || crawlLinksLoading) return;
  crawlLoadedForTaskId = currentTaskId;
  loadDouyinLinks({ silent: true });
}

function listWords() {
  const queue = collectionWords();
  modal(
    '已确认提问词',
    queue.length
      ? queue.map((w, i) => `<div style="padding:10px 0;border-bottom:1px solid #edf0f5">${i + 1}.　${esc(w.text)} ${w.intent ? `<span class="tag">${esc(w.intent)}</span>` : ''}</div>`).join('')
      : '<p class="muted">暂无提问词</p>'
  );
}

function collectionPage() {
  const queue = collectionWords();
  const webhookVal = defaultCrawlWebhookUrl();
  const pendingLinks = crawlDouyinLinks.filter(l => l.status === 'pending').length;
  const failedLinks = crawlDouyinLinks.filter(l => l.status === 'failed').length;
  const hasVideos = crawlDouyinVideos.length > 0;
  const done = hasVideos || state.collected;

  const rightBtns = `<div class="row" style="gap:8px;flex-wrap:wrap">
    ${!done ? '<button onclick="go(3)">使用已有规则</button>' : ''}
    <button class="${done ? '' : 'primary'}" onclick="collect()" ${busy || !queue.length ? 'disabled' : ''}>${
      busy ? '提交采集中…' : done ? '重新采集' : '启动采集'
    }</button>
    ${done ? `<button class="primary" onclick="go(3)" ${busy ? 'disabled' : ''}>进入规则分析　→</button>` : ''}
  </div>`;

  const stStage = crawlStatusInfo?.stage || '';
  const stMsg = crawlStatusInfo?.message || '';
  const isWaiting = busy || pendingLinks > 0 || stStage === 'waiting_callback' || stStage === 'fetching_b';
  const isWarnStage = stStage === 'callback_empty' || stStage === 'callback_failed' || stStage === 'timed_out' || stStage === 'failed';

  const progressBanner = isWaiting
    ? `<div id="progress" style="margin-top:14px">
        <div class="row between small muted">
          <span>${esc(
            busy
              ? '正在提交采集任务…'
              : stMsg ||
                  (pendingLinks > 0
                    ? `已筛选出 ${crawlDouyinLinks.length} 条抖音视频链接，正在获取视频数据与素材（剩余 ${pendingLinks} 条）…`
                    : '采集任务已提交，正在等待豆包检索结果返回（预计 2 分钟内）…')
          )}</span>
          <span>已完成 ${crawlDouyinVideos.length} 条</span>
        </div>
        <div class="bar"><i style="width:${
          crawlDouyinLinks.length
            ? Math.max(15, Math.round((crawlDouyinVideos.length / crawlDouyinLinks.length) * 100))
            : Math.min(85, Math.max(15, Math.round(((crawlStatusInfo?.elapsed_sec || 10) / 150) * 80)))
        }%"></i></div>
      </div>`
    : isWarnStage && stMsg
      ? `<div class="note" style="margin-top:12px"><b>采集状态提示：</b>${esc(stMsg)}</div>`
      : '';

  const advancedBox = crawlShowAdvanced
    ? `<div class="grid two" style="margin-top:12px">
        <div>
          <label for="crawlWebhook">回调地址（webhook_url）</label>
          <input id="crawlWebhook" value="${esc(webhookVal)}" oninput="crawlWebhookDraft=this.value.trim()" placeholder="http://你的可达地址/api/crawler/doubao/callback">
        </div>
        <div>
          <label for="crawlPhone">采集账号（loginId，留空则用服务端配置）</label>
          <input id="crawlPhone" value="${esc(crawlPhoneDraft)}" oninput="crawlPhoneDraft=this.value.trim()" placeholder="留空默认使用 .env 的 CRAWLER_DOUBAO_LOGIN_ID">
        </div>
      </div>`
    : '';

  const topCard = `<div class="card">
    <div class="row between" style="flex-wrap:wrap;gap:12px">
      <div>
        <h2>视频采集</h2>
        <p class="muted small">提交提问词后，系统将自动检索豆包引用结果、筛选抖音视频并获取视频素材与互动数据。</p>
      </div>
      ${rightBtns}
    </div>
    <div class="params">
      <span>采集来源 <b>豆包</b></span>
      <span>已确认提问词 <b>${queue.length} 个</b></span>
      <span>已匹配抖音链接 <b>${crawlDouyinLinks.length} 条</b></span>
      <span>已就绪视频 <b>${crawlDouyinVideos.length} 条</b></span>
      <button class="link" onclick="listWords()">查看提问词</button>
      <button class="link" onclick="crawlShowAdvanced=!crawlShowAdvanced;render()">${crawlShowAdvanced ? '收起高级设置' : '高级设置'}</button>
    </div>
    ${advancedBox}
    ${progressBanner}
  </div>`;

  const questionNames = Array.from(new Set(crawlDouyinVideos.map(v => _resolveVideoQuestionText(v))));
  const filteredVideos = crawlDouyinVideos.filter(v => !crawlWordFilter || _resolveVideoQuestionText(v) === crawlWordFilter);

  const resultCard = `<div class="card" id="dataGrid">
    <div class="row between" style="flex-wrap:wrap;gap:10px;margin-bottom:12px">
      <div class="row" style="gap:10px">
        <h2>采集结果 <small class="muted">${filteredVideos.length} 条</small></h2>
        ${failedLinks > 0 ? `<span class="tag orange">失败 ${failedLinks} 条</span>` : ''}
      </div>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <select class="compactSelect" aria-label="按提问词筛选" onchange="crawlWordFilter=this.value;render()">
          <option value="">全部提问词</option>
          ${questionNames.map(q => `<option value="${esc(q)}" ${crawlWordFilter === q ? 'selected' : ''}>${esc(q)}</option>`).join('')}
        </select>
        ${
          pendingLinks > 0 || failedLinks > 0
            ? `<button onclick="fetchDouyinFromB()" ${crawlFetchingB ? 'disabled' : ''}>${crawlFetchingB ? '重试中…' : '重试未完成项'}</button>`
            : ''
        }
        <button onclick="loadDouyinLinks()" ${crawlLinksLoading ? 'disabled' : ''}>${crawlLinksLoading ? '刷新中…' : '刷新结果'}</button>
      </div>
    </div>
    ${
      filteredVideos.length
        ? `<table>
            <thead>
              <tr>
                <th>视频标题 / 链接</th>
                <th>关联提问词</th>
                <th>时长</th>
                <th>点赞</th>
                <th>评论</th>
                <th>收藏</th>
                <th>转发 / 作者</th>
              </tr>
            </thead>
            <tbody>
              ${filteredVideos
                .map((v, idx) => {
                  const linkRow = crawlDouyinLinks.find(l => l.id === v.link_id);
                  const displayUrl = linkRow?.url || v.video_url || '';
                  return `<tr>
                    <td>
                      <button class="link textLink" onclick="videoDetail(${idx})">${esc(v.title || v.aweme_id || '查看视频详情')}</button>
                      <span class="subline">${esc(displayUrl)}</span>
                    </td>
                    <td>${esc(_resolveVideoQuestionText(v))}</td>
                    <td>${_formatDurationMs(v.duration_ms)}</td>
                    <td>${_formatCount(v.like_count)}</td>
                    <td>${_formatCount(v.comment_count)}</td>
                    <td>${_formatCount(v.collect_count)}</td>
                    <td>${_formatCount(v.share_count)}<span class="subline">${esc(v.author_name || '-')}</span></td>
                  </tr>`;
                })
                .join('')}
            </tbody>
          </table>`
        : `<div class="empty">
            <p>${
              crawlDouyinLinks.length
                ? `已筛选出 ${crawlDouyinLinks.length} 条抖音视频链接，正在获取视频数据与素材，请稍候或点击右上角「刷新结果」。`
                : '暂无采集结果，点击上方「启动采集」后，系统将自动采集豆包引用的抖音视频并展示在此。'
            }</p>
          </div>`
    }
  </div>`;

  return head('视频采集', '自动采集豆包回答中引用的抖音视频及互动数据，完成后可直接进入规则分析。') + topCard + resultCard;
}

function videoDetail(idx) {
  const filteredVideos = crawlDouyinVideos.filter(v => !crawlWordFilter || _resolveVideoQuestionText(v) === crawlWordFilter);
  const v = filteredVideos[idx];
  if (!v) return;
  const linkRow = crawlDouyinLinks.find(l => l.id === v.link_id);
  const videoLink = linkRow?.url || v.video_url || '';
  modal(
    '视频详情',
    `<h3>${esc(v.title || v.aweme_id || '抖音视频')}</h3>
    <p class="muted small">作者：<b>${esc(v.author_name || '-')}</b>　·　发布时间：${esc(v.publish_time || '-')}　·　时长：${_formatDurationMs(v.duration_ms)}</p>
    <p>点赞：<b>${_formatCount(v.like_count)}</b>　评论：<b>${_formatCount(v.comment_count)}</b>　收藏：<b>${_formatCount(v.collect_count)}</b>　转发：<b>${_formatCount(v.share_count)}</b></p>
    ${videoLink ? `<p>抖音链接：<a href="${esc(videoLink)}" target="_blank" rel="noopener noreferrer">${esc(videoLink)}</a></p>` : ''}
    <p>视频素材：${v.media_ref ? '<span class="tag green">已就绪</span>' : '<span class="tag orange">未获取</span>'}</p>
    ${v.content ? `<h3>发布文案</h3><p>${esc(v.content)}</p>` : ''}
    ${linkRow?.answer ? `<h3>豆包回答摘要</h3><p class="small muted">${esc(linkRow.answer)}</p>` : ''}`
  );
}

async function collect() {
  if (busy) return;
  const queue = collectionWords();
  if (!queue.length) {
    toast('请先在提问词管理中添加或勾选提问词');
    go(1);
    return;
  }
  const webhookUrl = ($('crawlWebhook')?.value || defaultCrawlWebhookUrl()).trim();
  const phone = ($('crawlPhone')?.value || crawlPhoneDraft || '').trim();
  crawlWebhookDraft = webhookUrl;
  crawlPhoneDraft = phone;

  busy = true;
  crawlPollAttempts = 0;
  crawlPollStartedAt = Date.now();
  crawlStatusInfo = null;
  render();
  try {
    const res = await apiFetch('/api/crawler/doubao/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        phone,
        webhook_url: webhookUrl,
        questions: queue.map(w => w.text),
      }),
    });
    const data = await res.json();
    crawlLastSubmission = data;
    if (res.ok && data.ok) {
      state.confirmed = true;
      save();
      toast(`已提交 ${data.task_count} 条提问词，正在等待豆包检索并自动获取视频数据`);
      _scheduleCrawlPoll();
    } else {
      toast(data.error || `提交失败（HTTP ${data.upstream_status || res.status}）`);
    }
  } catch (err) {
    crawlLastSubmission = { ok: false, error: err.message || '请求异常' };
    toast(err.message || '提交失败，请检查网络连接');
  } finally {
    busy = false;
    render();
  }
}

async function fetchDouyinFromB() {
  if (crawlFetchingB) return;
  crawlFetchingB = true;
  render();
  try {
    const res = await apiFetch('/api/crawler/douyin-links/fetch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ limit: 20, download_video: true, include_failed: true }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      toast(data.error || '重试获取视频数据失败');
      return;
    }
    toast(`重试完成（共 ${data.processed} 条）：成功 ${data.fetched} 条，失败 ${data.failed} 条`);
    await loadDouyinLinks({ silent: true });
  } catch (err) {
    toast(err.message || '重试获取视频数据失败');
  } finally {
    crawlFetchingB = false;
    render();
  }
}

async function loadDouyinLinks(opts = {}) {
  if (crawlLinksLoading) return;
  crawlLinksLoading = true;
  if (!opts.silent) render();
  try {
    const res = await apiFetch('/api/crawler/results?link_status=all&limit=100', { method: 'GET' });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      if (!opts.silent) toast(data.error || '刷新采集结果失败');
      return;
    }
    crawlDouyinLinks = Array.isArray(data.links) ? data.links : [];
    crawlDouyinVideos = Array.isArray(data.videos) ? data.videos : [];
    if (data.status) crawlStatusInfo = data.status;
    if (crawlDouyinVideos.length > 0 && !state.collected) {
      state.collected = true;
      save();
    }
    if (!opts.silent) {
      toast(`已刷新：${crawlDouyinVideos.length} 条已采集视频`);
    }
  } catch (err) {
    if (!opts.silent) toast(err.message || '刷新失败');
  } finally {
    crawlLinksLoading = false;
    render();
  }
}

/* ==================== 规则分析页（对齐原型） ==================== */

function _flattenAnalyzedRules(run) {
  const rows = [];
  if (!run || !Array.isArray(run.groups)) return rows;
  run.groups.forEach((g, gi) => {
    const groupLabel = `${g.question_type === 'brand' ? '品牌定向' : '通用'} × ${g.intent || 'missing_intent'}`;
    (g.common_rules || []).forEach((r, ri) => {
      rows.push({ key: `g${gi}_c${ri}`, groupKey: g.group_key, groupLabel, isDynamic: false, rule: r, group: g });
    });
    (g.dynamic_rules || []).forEach((r, ri) => {
      rows.push({ key: `g${gi}_d${ri}`, groupKey: g.group_key, groupLabel, isDynamic: true, rule: r, group: g });
    });
  });
  return rows;
}

function analysisPage() {
  const queue = collectionWords();
  const run = ruleAnalysisRun;
  const counts = run?.counts || {};
  const isRunning = run && ['pending', 'collecting', 'analyzing', 'summarizing'].includes(run.status);
  const allRules = _flattenAnalyzedRules(run);
  const groupNames = Array.from(new Set(allRules.map(x => x.groupLabel)));
  const visibleRules = allRules.filter(x => !ruleGroupFilter || x.groupLabel === ruleGroupFilter);
  const selectedCount = allRules.filter(x => selectedRuleKeys.has(x.key)).length;

  const introCard = `<div class="card">
    <div class="row between" style="flex-wrap:wrap;gap:12px">
      <div>
        <h2>规则分析</h2>
        <p class="muted small">按提问词类型和自由意图分组，先由多模态模型解析单条视频，再汇总提炼可追溯的共性规则。</p>
      </div>
      <div class="row" style="gap:8px">
        <button onclick="loadRuleAnalysisHistory()">历史分析记录</button>
        <button onclick="go(2)">返回视频采集</button>
      </div>
    </div>
    <div class="originGrid">
      <div>
        <div>
          <b>样本分析</b>
          <span class="subline">${
            crawlDouyinVideos.length
              ? `已采集 ${crawlDouyinVideos.length} 条抖音视频 · ${queue.length} 个提问词`
              : `当前任务 ${queue.length} 个提问词（支持真实采集或模拟样本）`
          }</span>
        </div>
        <div class="row" style="gap:8px;flex-wrap:wrap">
          <select id="ruleSourceMode" class="compactSelect" onchange="ruleAnalysisSourceMode=this.value">
            <option value="crawler" ${ruleAnalysisSourceMode === 'crawler' ? 'selected' : ''}>真实采集（crawler）</option>
            <option value="mock" ${ruleAnalysisSourceMode === 'mock' ? 'selected' : ''}>模拟样本（mock）</option>
          </select>
          <button class="primary" onclick="analyze()" ${ruleAnalysisSubmitting ? 'disabled' : ''}>${
            ruleAnalysisSubmitting ? '提交中…' : isRunning ? '分析中…' : run ? '重新分析' : '开始分析'
          }</button>
        </div>
      </div>
      <div>
        <div>
          <b>最新分析状态</b>
          <span class="subline">${
            run
              ? `任务 ${run.run_id} · 状态 ${run.status} · 完整解析 ${counts.parsed_videos ?? 0}/${counts.total_videos ?? 0} 条 · 产出 ${allRules.length} 条规则`
              : '尚未发起规则分析，点击左侧「开始分析」执行'
          }</span>
        </div>
        ${run ? `<button onclick="pollRuleAnalysisRun('${esc(run.run_id)}')">刷新进度</button>` : ''}
      </div>
    </div>
    ${
      isRunning
        ? `<div style="margin-top:14px"><p class="small muted">后台正在执行阶段：<b>${esc(run.status)}</b>（已解析 ${counts.parsed_videos ?? 0}/${counts.total_videos ?? 0} 条独立视频），页面将自动刷新…</p><div class="bar"><i style="width:${
            counts.total_videos ? Math.max(15, Math.round(((counts.parsed_videos || 0) / counts.total_videos) * 100)) : 20
          }%"></i></div></div>`
        : ''
    }
    ${run?.error_message ? `<div class="notice" style="margin-top:12px">${esc(run.error_message)}</div>` : ''}
  </div>`;

  const groupSummaryHtml =
    run && (run.groups || []).length && !allRules.length && !isRunning
      ? `<div class="card">
          <h2>分组分析摘要</h2>
          ${(run.groups || [])
            .map(
              g => `<div style="padding:10px 0;border-bottom:1px solid #edf0f5">
                <div class="row between">
                  <b>${esc(g.question_type === 'brand' ? '品牌定向' : '通用')} × ${esc(g.intent || 'missing_intent')}</b>
                  <span class="tag">${esc(g.status)} · 相关 ${g.relevant_video_count ?? 0} / 有效 ${g.valid_video_count ?? 0}</span>
                </div>
                <p class="small muted">${esc(g.notice || '本组暂无满足共性门槛的候选规则。')}</p>
              </div>`
            )
            .join('')}
        </div>`
      : '';

  const ruleTableCard = allRules.length
    ? `<div class="card">
        <div class="row between" style="flex-wrap:wrap;gap:10px;margin-bottom:12px">
          <div>
            <h2>GEO 共性规则库 <small class="muted">${visibleRules.length} 条</small></h2>
            <p class="muted small">所有支持率与证据均经后端程序硬校验，不将正样本共性推断为平台收录因果。</p>
          </div>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <select class="compactSelect" onchange="ruleGroupFilter=this.value;render()">
              <option value="">全部分组</option>
              ${groupNames.map(g => `<option value="${esc(g)}" ${ruleGroupFilter === g ? 'selected' : ''}>${esc(g)}</option>`).join('')}
            </select>
            <button onclick="toggleAnalyzedRules(true)">全部选用</button>
            <button onclick="toggleAnalyzedRules(false)">清空选择</button>
          </div>
        </div>
        <table>
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" aria-label="全选规则" ${selectedCount === allRules.length && allRules.length > 0 ? 'checked' : ''} onchange="toggleAnalyzedRules(this.checked)"></th>
              <th style="width:24%">规则名称</th>
              <th>执行要求 / 拍摄要求</th>
              <th style="width:18%">来源与支持率</th>
              <th style="width:84px">样本</th>
            </tr>
          </thead>
          <tbody>
            ${visibleRules
              .map(item => {
                const r = item.rule;
                const st = r.stats || {};
                const checked = selectedRuleKeys.has(item.key);
                const sectionLabel = _ruleSectionLabel(r);
                const displayName = _ruleDisplayName(item);
                const sourceLabel = item.isDynamic ? 'AI发现' : '样本分析';
                const shootingReq = String(r.shooting_requirement || '').trim();
                const writeSug = String(r.actionable_suggestion || '').trim();
                return `<tr>
                  <td><input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleOneAnalyzedRule('${item.key}', this.checked)"></td>
                  <td>
                    <div class="row" style="gap:6px;flex-wrap:wrap;align-items:center">
                      <b>${esc(displayName)}</b>
                      <span class="tag">${esc(sectionLabel)}</span>
                    </div>
                    <span class="subline">${esc(item.groupLabel)}</span>
                  </td>
                  <td>
                    <div>${esc(r.rule || '')}</div>
                    ${writeSug ? `<span class="subline">写稿建议：${esc(writeSug)}</span>` : ''}
                    ${shootingReq ? `<span class="subline">拍摄/剪辑：${esc(shootingReq)}</span>` : ''}
                  </td>
                  <td>
                    <span class="tag">${sourceLabel}</span>
                    <span class="subline">支持率 ${esc(st.support_rate_display || '无')}</span>
                  </td>
                  <td><button class="link" onclick="showRuleEvidenceModal('${item.key}')">查看样本</button></td>
                </tr>`;
              })
              .join('')}
          </tbody>
        </table>
        <div class="row between cardEnd">
          <div>
            <b>已选择 ${selectedCount} / ${allRules.length} 条规则</b>
            <span class="subline">将自动保存为当前任务规则文档 <code>${RULE_ANALYSIS_EXPORT_FILENAME}</code>（同名自动更新）并带入脚本生成</span>
          </div>
          <button class="primary" onclick="applySelectedRulesAndGoToScript()" ${ruleAnalysisApplying ? 'disabled' : ''}>${
            ruleAnalysisApplying ? '正在写入规则库…' : '应用选中规则，进入脚本生成　→'
          }</button>
        </div>
      </div>`
    : !isRunning && !run
      ? `<div class="card empty">
          <h2>还没有可用规则</h2>
          <p class="muted">先在「视频采集」完成抖音视频拉取与 MP4 下载，或直接选择「模拟样本（mock）」点击上方「开始分析」。</p>
        </div>`
      : '';

  const historyHtml = ruleAnalysisHistory.length
    ? `<div class="card">
        <h2>历史规则分析任务</h2>
        <table>
          <tr><th>run_id</th><th>来源</th><th>状态</th><th>解析/总视频</th><th>有效规则数</th><th>创建时间</th><th>操作</th></tr>
          ${ruleAnalysisHistory
            .map(
              h =>
                `<tr><td><code>${esc(h.run_id)}</code></td><td>${esc(h.source)}</td><td><span class="tag">${esc(h.status)}</span></td><td>${h.counts?.parsed_videos ?? 0} / ${h.counts?.total_videos ?? 0}</td><td>${h.counts?.usable_rule_count ?? 0}</td><td>${esc(h.created_at || '')}</td><td><button class="link" onclick="pollRuleAnalysisRun('${esc(h.run_id)}')">查看</button></td></tr>`
            )
            .join('')}
        </table>
      </div>`
    : '';

  return head('规则分析', '可使用已收录视频的共性规则，所有支持率与证据时间码均经后端程序核验。') + introCard + groupSummaryHtml + ruleTableCard + historyHtml;
}

function toggleAnalyzedRules(checked) {
  const allRules = _flattenAnalyzedRules(ruleAnalysisRun);
  selectedRuleKeys = checked ? new Set(allRules.map(x => x.key)) : new Set();
  render();
}

function toggleOneAnalyzedRule(key, checked) {
  if (checked) selectedRuleKeys.add(key);
  else selectedRuleKeys.delete(key);
  render();
}

function showRuleEvidenceModal(key) {
  const item = _flattenAnalyzedRules(ruleAnalysisRun).find(x => x.key === key);
  if (!item) return;
  const r = item.rule;
  const st = r.stats || {};
  const sectionLabel = _ruleSectionLabel(r);
  const displayName = _ruleDisplayName(item);
  const sourceLabel = item.isDynamic ? 'AI发现' : '样本分析';
  const supHtml = (r.support_videos || [])
    .map(sv => {
      const evs = (sv.evidence || [])
        .map(e =>
          e.ref_type === 'title_snapshot'
            ? `[标题] ${esc(e.title || '')}`
            : e.ref_type === 'metadata'
              ? `[时长] ${esc(String(e.duration_sec ?? ''))}秒`
              : `[${esc(e.time_range || e.evidence_id || '')}] ${esc(e.text || '')}`
        )
        .join('<br>');
      return `<div style="padding:8px 0;border-bottom:1px solid #edf0f5"><b>支持 · ${esc((sv.video_ids || []).join(',') || sv.video_key)}</b><div class="small muted">${evs || esc(sv.reason || '')}</div></div>`;
    })
    .join('');
  const ceHtml = (r.counterexamples || [])
    .map(cv => `<div style="padding:8px 0;border-bottom:1px solid #edf0f5"><b>反例 · ${esc((cv.video_ids || []).join(',') || cv.video_key)}</b><div class="small muted">${esc(cv.reason || '')}</div></div>`)
    .join('');
  modal(
    '规则样本依据',
    `<h3>${esc(displayName)} <span class="tag">${esc(sectionLabel)}</span> <span class="tag">${sourceLabel}</span></h3>
    <p class="muted small">${esc(item.groupLabel)} · 支持率 <b>${esc(st.support_rate_display || '无')}</b></p>
    <p><b>执行要求：</b>${esc(r.rule || '')}</p>
    ${r.actionable_suggestion ? `<p><b>写稿建议：</b>${esc(r.actionable_suggestion)}</p>` : ''}
    ${r.shooting_requirement ? `<p><b>拍摄/剪辑要求：</b>${esc(r.shooting_requirement)}</p>` : ''}
    ${r.applicable_condition ? `<p><b>适用条件：</b>${esc(r.applicable_condition)}</p>` : ''}
    <h3 style="margin-top:14px">支持样本（${(r.support_videos || []).length}）</h3>
    ${supHtml || '<p class="muted small">无</p>'}
    ${ceHtml ? `<h3 style="margin-top:14px">反例样本（${(r.counterexamples || []).length}）</h3>${ceHtml}` : ''}`
  );
}

async function applySelectedRulesAndGoToScript() {
  if (ruleAnalysisApplying) return;
  const allRules = _flattenAnalyzedRules(ruleAnalysisRun);
  const selected = allRules.filter(x => selectedRuleKeys.has(x.key));
  if (!selected.length) {
    toast('请先勾选至少 1 条要应用的规则');
    return;
  }

  ruleAnalysisApplying = true;
  render();
  try {
    const mdText = _buildSelectedRulesMarkdown(selected, ruleAnalysisRun);
    const formData = new FormData();
    const blob = new Blob([mdText], { type: 'text/markdown;charset=utf-8' });
    formData.append('rules_file', blob, RULE_ANALYSIS_EXPORT_FILENAME);
    if (typeof currentTaskId !== 'undefined' && currentTaskId) {
      formData.append('task_id', currentTaskId);
    }

    const resp = await apiFetch('/api/rules', {
      method: 'POST',
      body: formData,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      toast(data.error || `保存规则到当前任务失败（HTTP ${resp.status}）`);
      return;
    }
    if (typeof scriptDraft !== 'undefined' && scriptDraft) {
      scriptDraft.ruleFiles = Array.isArray(data.files) ? data.files : [];
      if (!Array.isArray(scriptDraft.customRuleFiles)) scriptDraft.customRuleFiles = [];
      if (!scriptDraft.customRuleFiles.includes(RULE_ANALYSIS_EXPORT_FILENAME)) {
        scriptDraft.customRuleFiles.push(RULE_ANALYSIS_EXPORT_FILENAME);
      }
    }
    state.rules = true;
    save();
    toast(`已将 ${selected.length} 条规则写入 ${RULE_ANALYSIS_EXPORT_FILENAME}，进入脚本生成`);
    go(4);
  } catch (err) {
    toast(err?.message || '写入规则库失败，请确认后端服务已启动');
  } finally {
    ruleAnalysisApplying = false;
    if (page === 3) render();
  }
}

function restoreRuleSelection() {
  if (ruleAnalysisRun?.run_id && ['pending', 'collecting', 'analyzing', 'summarizing'].includes(ruleAnalysisRun.status)) {
    scheduleRuleAnalysisPoll(ruleAnalysisRun.run_id);
  }
}

function scheduleRuleAnalysisPoll(runId) {
  if (ruleAnalysisPollTimer) clearTimeout(ruleAnalysisPollTimer);
  ruleAnalysisPollTimer = setTimeout(() => pollRuleAnalysisRun(runId), 2500);
}

async function pollRuleAnalysisRun(runId) {
  if (!runId) return;
  try {
    const res = await apiFetch(
      `/api/rule-analysis/runs/${encodeURIComponent(runId)}?task_id=${encodeURIComponent(currentTaskId)}`,
      { method: 'GET' }
    );
    const data = await res.json();
    if (!res.ok || !data.ok) {
      toast(data.error || '查询规则分析进度失败');
      return;
    }
    ruleAnalysisRun = data;
    const flat = _flattenAnalyzedRules(data);
    if (flat.length && selectedRuleKeys.size === 0) {
      selectedRuleKeys = new Set(flat.map(x => x.key));
    }
    if (data.status === 'completed' || data.status === 'partial') {
      state.rules = true;
      save();
    }
    render();
    if (['pending', 'collecting', 'analyzing', 'summarizing'].includes(data.status)) {
      scheduleRuleAnalysisPoll(runId);
    }
  } catch (err) {
    toast(err.message || '查询规则分析进度失败');
  }
}

async function loadRuleAnalysisHistory() {
  try {
    const res = await apiFetch(`/api/rule-analysis/runs?task_id=${encodeURIComponent(currentTaskId)}&limit=20`, {
      method: 'GET',
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      toast(data.error || '获取历史记录失败');
      return;
    }
    ruleAnalysisHistory = Array.isArray(data.runs) ? data.runs : [];
    render();
    toast(`已加载 ${ruleAnalysisHistory.length} 条历史记录`);
  } catch (err) {
    toast(err.message || '获取历史记录失败');
  }
}

async function analyze() {
  if (ruleAnalysisSubmitting) return;
  const sourceMode = $('ruleSourceMode')?.value || ruleAnalysisSourceMode || 'crawler';
  ruleAnalysisSourceMode = sourceMode;
  let queue = collectionWords();
  if (!queue.length) {
    if (sourceMode === 'mock') {
      queue = [
        { text: '家用空调怎么选不踩坑', type: 'generic', intent: '选购避坑' },
        { text: '客厅空调一级能效值不值得买', type: 'generic', intent: '选购避坑' },
        { text: '某品牌旗舰空调实际体验怎么样', type: 'brand', intent: '产品测评' },
      ];
      toast('当前任务暂无提问词，已自动使用默认模拟提问词发起规则分析');
    } else {
      toast('请先在提问词管理中添加提问词');
      go(1);
      return;
    }
  }
  ruleAnalysisSubmitting = true;
  selectedRuleKeys = new Set();
  render();
  try {
    const res = await apiFetch('/api/rule-analysis/runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        task_id: currentTaskId,
        source_mode: sourceMode,
        questions: queue.map(w => ({
          text: w.text,
          type: typeof wordType === 'function' ? wordType(w) : w.type || 'generic',
          intent: String(w.intent || '').trim(),
        })),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      toast(data.error || `发起规则分析失败（HTTP ${res.status}）`);
      return;
    }
    ruleAnalysisRun = data;
    toast(`规则分析已提交（${data.run_id}），后台正在解析…`);
    render();
    scheduleRuleAnalysisPoll(data.run_id);
  } catch (err) {
    toast(err.message || '发起规则分析失败');
  } finally {
    ruleAnalysisSubmitting = false;
    render();
  }
}
