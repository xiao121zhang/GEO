const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../geo-app/js/questions.js'), 'utf8');

function setup() {
  const requests = [];
  const elements = { query: { value: '' }, kind: { value: '' }, intent: { value: '' } };
  const ctx = vm.createContext({
    currentTaskId: 't', state: { words: [], brand: '联想', product: 'Y70' },
    $: id => elements[id], invalidate() {},
    apiFetch: async (url, opts) => {
      const payload = JSON.parse(opts.body);
      requests.push(payload);
      const questions = url === '/api/questions/recommend' ? [{ text: '原问题' }, { text: '新问题' }, { text: '另一条' }] : payload.questions;
      return { ok: true, json: async () => ({ ok: true, questions }) };
    }
  });
  vm.runInContext(source, ctx);
  ctx.qDone = () => {};
  return { ctx, requests, elements };
}

test('手动输入去重，单次限十条，允许继续追加，禁止混用，不写死意图枚举', async () => {
  const { ctx, requests } = setup();
  assert.equal(ctx.Q_INTENTS, undefined);
  const lines = Array.from({ length: 11 }, (_, i) => `问题${i}`);
  await assert.rejects(ctx.qAdd(ctx.qParseManual(lines.join('\n'))), /10/);
  await ctx.qAdd(ctx.qParseManual(lines.slice(0, 10).join('\n')));
  await ctx.qAdd(ctx.qParseManual('问题 0？\n\n问题10\t售后保障\n问题10'));
  assert.equal(ctx.state.words.length, 11);
  assert.equal(ctx.state.words[0].intent, '售后保障');
  assert.equal(ctx.state.words[1].intent, '');
  assert.deepEqual(Array.from(ctx.qActiveIntents()), ['售后保障']);
  await assert.rejects(ctx.qAdd([{ text: 'AI', source: 'AI 智能推荐' }]), /混用/);
  assert.equal(requests.length, 2);
});

test('未创建任务时两个入口仅提示，不打开抽屉或请求接口', () => {
  const { ctx, requests } = setup();
  const messages = [];
  ctx.toast = text => messages.push(text);
  ctx.qDrawer = () => assert.fail('不应打开抽屉');
  ctx.qManual();
  ctx.qGenerate();
  assert.deepEqual(messages, ['请先创建任务', '请先创建任务']);
  assert.equal(requests.length, 0);
});

test('AI 一次请求直接追加全部新词，保留筛选外勾选', async () => {
  const { ctx, requests, elements } = setup();
  ctx.state.words = [{ text: '原问题', source: 'AI 智能推荐', checked: true }];
  Object.assign(elements, { material: { value: '资料' }, recommendCount: { value: '5' }, recommendType: { value: 'generic' }, qOk: {} });
  ctx.qSaveMaterial = () => { ctx.state.questionMaterial = '资料'; };
  Object.assign(ctx.state, { name: '选购', category: '手机' });
  ctx.qDrawer = () => assert.fail('不应打开预览');
  await ctx.qGenerateAndSave();
  assert.deepEqual(requests[0].history_questions, ['原问题']);
  assert.equal(requests.length, 1);
  assert.equal('preview' in requests[0], false);
  assert.equal(requests[0].replace, false);
  assert.deepEqual(Array.from(ctx.state.words, w => w.text), ['新问题', '另一条', '原问题']);
  elements.query.value = '新';
  assert.equal(ctx.qVisible().length, 1);
  assert.equal(ctx.qSelected()[0].text, '原问题');
  await assert.rejects(ctx.qAdd(ctx.qParseManual('手动')), /混用/);
});
