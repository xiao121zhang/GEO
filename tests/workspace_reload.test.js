const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '../geo-app');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const scripts = [...html.matchAll(/<script defer src="([^"]+)"/g)].map(([, src]) =>
  new vm.Script(fs.readFileSync(path.join(root, src), 'utf8'), { filename: src }));

function storage() {
  const values = new Map();
  return { getItem: k => values.get(k) ?? null, setItem: (k, v) => values.set(k, String(v)), removeItem: k => values.delete(k) };
}

function tab() {
  const localStorage = storage(), sessionStorage = storage();
  const requests = [];
  async function load(data = {}, id = 1) {
    const user = { id, username: `user${id}` };
    localStorage.setItem('geoAuthUser', JSON.stringify(user));
    localStorage.setItem('geoAuthToken', `token${id}`);
    const nodes = {}, events = {};
    const context = vm.createContext({ localStorage, sessionStorage, Headers, URL, setTimeout() {}, confirm: () => true,
      window: { scrollTo() {}, addEventListener: (name, fn) => events[name] = fn },
      document: { body: { classList: { toggle() {}, remove() {}, add() {} } },
        getElementById: key => nodes[key] ??= { value: '', style: {}, remove() {}, close() {} } },
      fetch: async (url, opts) => {
        const task_id = opts.headers.get('X-Task-Id');
        requests.push([url, task_id, opts.method || 'GET']);
        return { ok: true, json: async () => ({ ok: true, user, task_id, ...data }) };
      }
    });
    for (const script of scripts) script.runInContext(context);
    await new Promise(resolve => setImmediate(resolve));
    return { run: code => vm.runInContext(code, context), hide: () => events.pagehide?.(), nodes };
  }
  return { load, requests, sessionStorage, localStorage };
}

test('reload uses the active task, reconciles saved questions and keeps local selections', async () => {
  const { load, requests } = tab();
  const first = await load();
  const id = first.run(`qLoadTask(); state.name='任务'; $('material').value='资料'; qSaveMaterial();
    state.words=[{text:'续航', source:Q_AI_SOURCE, intent:'功能咨询', checked:true}, {text:'已删除'}]; qSave(); currentTaskId`);
  first.hide();
  const next = await load({ question_task: { name: '已更新', words: [{text:'续航'}, {text:'新增'}] } });
  assert.deepEqual(requests.at(-1), ['/api/bootstrap', id, 'GET']);
  assert.equal(next.run('state.taskId'), id);
  assert.equal(next.run('state.name'), '已更新');
  assert.equal(next.run('state.words.map(w => w.text).join()'), '新增,续航');
  assert.equal(next.run('qSelected()[0].intent'), '功能咨询');
  assert.equal(next.run('taskQuestionMode()'), 'ai');
  assert.equal(next.run('scriptDraft.material'), '资料');
  next.hide();
  const other = await load({}, 2);
  assert.notEqual(other.run('currentTaskId'), id);
  assert.equal(other.run('state.words.length'), 0);
});

test('reload restores scripts and draft, excludes file handles, respects clear and new task', async () => {
  const { load } = tab();
  const first = await load();
  const id = first.run(`go(4); scriptDraft.material='参考资料'; scriptDraft.materialFile={name:'file'};
    state.scripts=[{id:2,text:'旧稿',model:'test'}]; currentTaskId`);
  first.hide();
  const data = { scripts: [{id:2,text:'已保存的修改',duration:'60秒'}] };
  const next = await load(data);
  assert.equal(next.run('page'), 4);
  assert.equal(next.run('currentTaskId'), id);
  assert.match(next.nodes.app.innerHTML, /已保存的修改/);
  assert.equal(next.run('scriptDraft.material'), '参考资料');
  assert.equal(next.run('scriptDraft.materialFile'), null);
  next.run('clearCurrentScripts()');
  next.hide();
  const cleared = await load(data);
  assert.equal(cleared.run('state.scripts.length'), 0);
  await cleared.run('startNewScriptTask()');
  cleared.hide();
  const fresh = await load({scripts: []});
  assert.notEqual(fresh.run('currentTaskId'), id);
  assert.equal(fresh.run('scriptDraft.material'), '');
});

test('legacy saved task can be restored, logout and a new task do not revive it', async () => {
  const { load, sessionStorage, localStorage } = tab();
  sessionStorage.setItem('geoTaskId', 'old');
  localStorage.setItem('geoQuestions:1', JSON.stringify({old: {taskId:'old', name:'原任务', words:[{text:'问题',source:'手动上传'}]}}));
  const old = await load({question_task:{name:'原任务', words:[{text:'问题'}]}});
  assert.equal(old.run('currentTaskId'), 'old');
  assert.equal(old.run('taskQuestionMode()'), 'manual');
  old.hide();
  await old.run('logoutAccount()');
  old.hide();
  const fresh = await load();
  assert.notEqual(fresh.run('currentTaskId'), 'old');
  assert.equal(fresh.run('state.words.length'), 0);
  assert.equal(fresh.run('qTasks().old.name'), '原任务');
});

test('reload preserves script diagnosis and the shooting checklist without generating again', async () => {
  const { load, requests } = tab();
  const first = await load();
  first.run(`go(5); diagState.scriptText='诊断原稿'; diagState.scriptReview=[];
    diagState.shotItems=[{id:'intro'}]; diagState.shotChecks.intro=true;`);
  first.hide();
  const next = await load();
  assert.equal(next.run('page'), 5);
  assert.match(next.nodes.app.innerHTML, /诊断原稿/);
  assert.equal(next.run('diagState.scriptReview.length'), 0);
  assert.equal(next.run('diagState.shotChecks[diagState.shotItems[0].id]'), true);
  assert.ok(requests.every(([url,, method]) => url === '/api/bootstrap' && method === 'GET'));
});

test('reload displays completed video report without restoring blob URLs or busy states', async () => {
  const { load } = tab();
  const first = await load();
  first.run(`go(6); diagState.videoReview=[]; diagState.videoName='sample.mp4';
    diagState.videoFileUrl='blob:old'; diagState.shotBusy=true;`);
  first.hide();
  const next = await load();
  assert.equal(next.run('page'), 6);
  assert.equal(next.run('diagState.videoFileUrl'), '');
  assert.equal(next.run('diagState.shotBusy'), false);
  assert.match(next.nodes.app.innerHTML, /GEO 视频诊断结果/);
});

test('editing script after diagnosis preserves existing review until re-diagnosis', async () => {
  const { load } = tab();
  const pageTab = await load({
    items: [{ rule: '新规则', loc: '第1行', line_start: 1, line_end: 1, ok: true, status: 'pass', why: '已达标', advice: '' }],
    model: 'deepseek-flash'
  });
  pageTab.run(`
    go(5);
    diagState.scriptText = '初版脚本内容';
    diagState.scriptReview = [{ rule: '标题长度', loc: '第1行', line_start: 1, line_end: 1, ok: false, status: 'issue', why: '偏长', advice: '缩短至20字以内' }];
    diagState.scriptVersion = 1;
    diagState.scriptDirty = false;
    render();
    onDiagDraftInput('修改后的脚本内容1');
    onDiagDraftInput('修改后的脚本内容2');
  `);
  assert.equal(pageTab.run('diagState.scriptReview.length'), 1);
  assert.equal(pageTab.run('diagState.scriptReview[0].rule'), '标题长度');
  assert.equal(pageTab.run('diagState.scriptDirty'), true);
  assert.equal(pageTab.run('diagState.scriptVersion'), 2);
  assert.match(pageTab.nodes.reviewPanel.innerHTML, /标题长度/);
  assert.match(pageTab.nodes.reviewPanel.innerHTML, /保留上一版诊断结果/);
  assert.match(pageTab.nodes.diagRunBtn.innerHTML, /重新诊断/);

  await pageTab.run('runScriptDiagnosis()');
  assert.equal(pageTab.run('diagState.scriptDirty'), false);
  assert.equal(pageTab.run('diagState.scriptReview[0].rule'), '新规则');
  assert.match(pageTab.nodes.app.innerHTML, /V2 · 已诊断/);
});
