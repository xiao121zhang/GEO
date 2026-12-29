'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function harness(scriptType, ...replies) {
  const fields = { compareMaterial: { value: '' }, matchCompetitorBtn: {}, generateBtn: {} };
  const requests = [], notices = [], modals = [];
  const ctx = vm.createContext({
    FormData, state: { scripts: [] }, currentTaskId: 1, generating: false, matchingCompetitors: false,
    scriptDraft: { scriptType, material: '主推机型', duration: '60秒', customDuration: '135' },
    $: id => fields[id], esc: s => String(s ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'), head: () => '',
    getMergedRules: () => ['规则'], getExtraRulesForSubmit: () => [], getActiveRuleFiles: () => [],
    getCustomRuleItems: () => [], renderAppliedRulesHtml: () => '', renderCustomRulesFileHintHtml: () => '',
    toast: msg => notices.push(msg), modal: (title, body) => { modals.push(title); notices.push(title + body); },
    apiFetch: async (url, { body }) => {
      requests.push({ url, body });
      const data = replies.shift();
      return { ok: data.ok, json: async () => data };
    }
  });
  for (const file of ['materials.js', 'scripts.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../geo-app/js', file), 'utf8'), ctx, { filename: file });
  }
  fields.generatedScriptsArea = {};
  return { ctx, fields, requests, notices, modals };
}

test('默认时长保持 60 秒，同时提供 180 秒快捷选项，切回自定义仍能提交原秒数', async () => {
  const { ctx, requests } = harness('framework_2', { ok: true }, { ok: true });
  const initialSelect = ctx.scriptsPage().match(/<select id="duration"[^>]*>(.*?)<\/select>/)[1];
  assert.match(initialSelect, /<option value="60秒" selected>60秒<\/option>/);
  ctx.onDurationChange('180秒');
  const select = ctx.scriptsPage().match(/<select id="duration"[^>]*>(.*?)<\/select>/)[1];
  assert.match(select, /<option value="180秒" selected>180秒<\/option>/);
  assert.match(select, /value="custom"/);
  await ctx.generate();
  ctx.onDurationChange('custom');
  await ctx.generate();
  assert.deepEqual(requests.map(r => r.body.get('duration')), ['180秒', '135秒']);
});

for (const type of ['framework_1', 'framework_4']) {
  test(`${type} 无竞品文件或文本时自动匹配并回填`, async () => {
    const { ctx, fields, requests } = harness(type, { ok: true, received: { matched_compare_text: '竞品 A' } });
    await ctx.generate();
    assert.equal(requests[0].body.get('auto_match_competitors'), '1');
    assert.equal(fields.compareMaterial.value, '竞品 A');
  });
}

test('双机型可预览匹配结果（不弹 warning 弹窗），编辑后直接生成，不重复匹配', async () => {
  const { ctx, fields, requests, modals, notices } = harness('framework_4', { ok: true, compare_text: '竞品 A' }, { ok: true });
  await ctx.matchCompetitorsByAI();
  assert.equal(JSON.parse(requests[0].body).action, 'match_competitors');
  assert.equal(fields.compareMaterial.value, '竞品 A');
  assert.equal(modals.length, 0);
  assert.match(notices[0], /竞品资料已填入/);
  fields.compareMaterial.value = '竞品 B';
  ctx.onCompareMaterialTextInput(fields.compareMaterial.value);
  await ctx.generate();
  assert.equal(requests[1].body.has('auto_match_competitors'), false);
  assert.equal(requests[1].body.get('reference_text'), '主推机型');
  assert.equal(requests[1].body.get('compare_reference_text'), '竞品 B');
});

test('已解析文件以当前校对文本为准，清空竞品后恢复自动匹配', async () => {
  const { ctx, fields, requests } = harness('framework_1', { ok: true }, { ok: true });
  Object.assign(ctx.scriptDraft, { materialFile: {}, materialFileParsed: true, compareMaterialFile: {}, compareMaterialFileParsed: true });
  fields.material = { value: '校对主推' };
  fields.compareMaterial.value = '校对竞品';
  await ctx.generate();
  assert.equal(requests[0].body.get('reference_text'), '校对主推');
  assert.equal(requests[0].body.get('compare_reference_text'), '校对竞品');
  assert.equal(requests[0].body.has('reference_file'), false);
  fields.compareMaterial.value = '';
  await ctx.generate();
  assert.equal(requests[1].body.get('auto_match_competitors'), '1');
});

test('生成结果卡片保持干净，不渲染额外的 warning 横幅', async () => {
  const { ctx, fields } = harness('framework_2', { ok: true, scripts: [{ text: '第一版正文' }, { text: '第二版正文' }] });
  await ctx.generate();
  assert.doesNotMatch(fields.generatedScriptsArea.innerHTML, /class="notice"/);
  assert.match(fields.generatedScriptsArea.innerHTML, /第一版正文/);
  assert.match(fields.generatedScriptsArea.innerHTML, /第二版正文/);
});

test('匹配及直接生成失败显示接口原因并允许重试', async () => {
  const failure = { ok: false, error: '竞品检索超时', request_id: 'test' };
  const { ctx, fields, notices } = harness('framework_4', failure, failure);
  await ctx.matchCompetitorsByAI();
  assert.match(notices[0], /竞品检索超时/);
  assert.equal(fields.matchCompetitorBtn.disabled, false);
  await ctx.generate();
  assert.match(notices[1], /脚本生成失败.*竞品检索超时/);
  assert.equal(fields.generateBtn.disabled, false);
});

test('匹配返回空内容时提示失败，不覆盖已有竞品', async () => {
  const { ctx, fields, notices } = harness('framework_4', { ok: true, compare_text: '  ' });
  fields.compareMaterial.value = '原竞品';
  ctx.onCompareMaterialTextInput('原竞品');
  await ctx.matchCompetitorsByAI();
  assert.match(notices[0], /失败|未匹配/);
  assert.equal(fields.compareMaterial.value, '原竞品');
});
