const names = ['工作台', '提问词管理', '视频采集', '规则分析', '脚本生成', '脚本诊断', '视频诊断', '收录归因', '任务历史'];
const ENABLED_PAGES = new Set([1, 2, 3, 4, 5, 6]);
let page = 1;

const fresh = () => ({
  taskId: createTaskId(),
  name: '',
  category: '',
  brand: '',
  product: '',
  words: [],
  manualDraft: '',
  confirmed: false,
  collected: false,
  rules: false,
  customRules: [],
  scripts: [],
  scriptGenerationMeta: null,
  results: [],
  report: false,
  created: new Date().toLocaleString('zh-CN')
});

let state = fresh();

let history;
try {
  history = JSON.parse(localStorage.geoHistory) || [];
} catch (e) {
  history = [];
}

let qPage = 1;
let generating = false;
let matchingCompetitors = false;
let scriptHistoryCache = [];
let historyScope = 'all';

function createTaskId() {
  return 'task_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
}
let currentTaskId = state.taskId;

const scriptDraft = {
  material: '',
  request: '',
  scriptType: '',
  duration: '60秒',
  customDuration: '',
  count: '1',
  materialFile: null,
  materialFileNames: [],
  materialFileParsed: false,
  materialFileParsing: false,
  compareMaterial: '',
  competitorHint: '',
  compareMaterialFile: null,
  compareMaterialFileNames: [],
  compareMaterialFileParsed: false,
  compareMaterialFileParsing: false,
  customRuleFiles: [],
  ruleFiles: [],
  manualRules: []
};

// ==========================================
// 脚本诊断（page=5）与视频诊断（page=6）模块
// ==========================================
const diagState = {
  scriptIndex: null, // null 表示尚未初始化，-1 表示用户主动选择自由粘贴/独立诊断，>=0 表示关联 state.scripts[i]
  scriptText: '',
  scriptVersion: 1,
  scriptDirty: false,
  scriptApproved: false,
  scriptReview: null, // [{rule, loc, line_start, line_end, ok, status, why, advice}]
  scriptMeta: null,
  scriptModel: '',
  scriptBusy: false,
  onlyIssuesScript: false,
  shotItems: [], // 完全由 LLM 生成的拍摄执行清单项
  shotBusy: false,
  shotChecks: {}, // { [itemId]: boolean } 拍摄执行清单勾选状态
  videoFileObj: null, // 原始视频 File 对象（用于双轨取证上传）
  videoFileUrl: '',
  videoName: '',
  videoSeconds: 0,
  videoTitle: '',
  videoApproved: false,
  videoReview: null, // [{rule, start, loc, ok, status, why, advice}]
  videoMeta: null,
  videoCoverage: null, // {coverage_percent, valid_segments, total_segments, unavailable_intervals, audio_status, audio_notice, incomplete}
  videoModel: '',
  videoBusy: false,
  onlyIssuesVideo: false
};

function resetDiagnosisState() {
  if (diagState.videoFileUrl) {
    URL.revokeObjectURL(diagState.videoFileUrl);
  }
  diagState.scriptIndex = null;
  diagState.scriptText = '';
  diagState.scriptVersion = 1;
  diagState.scriptDirty = false;
  diagState.scriptApproved = false;
  diagState.scriptReview = null;
  diagState.scriptMeta = null;
  diagState.scriptModel = '';
  diagState.scriptBusy = false;
  diagState.onlyIssuesScript = false;
  diagState.shotItems = [];
  diagState.shotBusy = false;
  diagState.shotChecks = {};
  diagState.videoFileObj = null;
  diagState.videoFileUrl = '';
  diagState.videoName = '';
  diagState.videoSeconds = 0;
  diagState.videoTitle = '';
  diagState.videoApproved = false;
  diagState.videoReview = null;
  diagState.videoMeta = null;
  diagState.videoCoverage = null;
  diagState.videoModel = '';
  diagState.videoBusy = false;
  diagState.onlyIssuesVideo = false;
}

function resetWorkspaceDraft() {
  state = fresh();
  currentTaskId = state.taskId;
  sessionStorage.removeItem('geoWorkspace');
  sessionStorage.removeItem('geoTaskId');
  page = 1;
  scriptDraft.material = '';
  scriptDraft.request = '';
  scriptDraft.scriptType = '';
  scriptDraft.duration = '60秒';
  scriptDraft.customDuration = '';
  scriptDraft.count = '1';
  scriptDraft.materialFile = null;
  scriptDraft.materialFileNames = [];
  scriptDraft.materialFileParsed = false;
  scriptDraft.materialFileParsing = false;
  scriptDraft.compareMaterial = '';
  scriptDraft.competitorHint = '';
  scriptDraft.compareMaterialFile = null;
  scriptDraft.compareMaterialFileNames = [];
  scriptDraft.compareMaterialFileParsed = false;
  scriptDraft.compareMaterialFileParsing = false;
  scriptDraft.ruleFiles = [];
  scriptDraft.customRuleFiles = [];
  scriptDraft.manualRules = [];
  scriptHistoryCache = [];
  generating = false;
  matchingCompetitors = false;
  qPage = 1;
  resetDiagnosisState();
}

function saveWorkspaceSession() {
  if (!currentUser || !authToken) return;
  const { material, request, scriptType, duration, customDuration, count, compareMaterial, competitorHint, manualRules } = scriptDraft;
  const { videoFileObj, videoFileUrl, videoBusy, scriptBusy, shotBusy, ...diagnosis } = diagState;
  const { scripts, scriptGenerationMeta, scriptsCleared } = state;
  const session = { userId: currentUser.id, taskId: currentTaskId, page };
  try {
    sessionStorage.setItem('geoWorkspace', JSON.stringify({
      ...session, scripts, scriptGenerationMeta, scriptsCleared, diagnosis,
      draft: { material, request, scriptType, duration, customDuration, count, compareMaterial, competitorHint, manualRules }
    }));
  } catch {
    // 大资料可能超出浏览器配额，至少保留重读数据库所需的定位信息。
    sessionStorage.setItem('geoWorkspace', JSON.stringify(session));
  }
}

function restoreWorkspaceSession() {
  if (!currentUser || !authToken) return;
  try {
    const session = JSON.parse(sessionStorage.getItem('geoWorkspace') || 'null');
    const tasks = qTasks();
    const legacyId = sessionStorage.getItem('geoTaskId');
    if (session && session.userId !== currentUser.id) return;
    const taskId = session?.taskId || tasks[legacyId]?.taskId;
    if (!taskId) return;
    const task = tasks[taskId];
    currentTaskId = taskId;
    Object.assign(state, task, { taskId });
    scriptDraft.material = state.questionMaterial || '';
    if (!session) return;
    if (ENABLED_PAGES.has(session.page)) page = session.page;
    state.scripts = Array.isArray(session.scripts) ? session.scripts : [];
    state.scriptGenerationMeta = session.scriptGenerationMeta || null;
    state.scriptsCleared = session.scriptsCleared;
    Object.assign(scriptDraft, session.draft);
    Object.assign(diagState, session.diagnosis);
  } catch {
    toast('无法读取本地任务，请通过切换任务重新选择');
  }
}

function save() {
  localStorage.geoHistory = JSON.stringify(history);
}

function stage(t) {
  return t.report
    ? '归因完成'
    : t.results.some(r => ['已收录', '未收录'].includes(r.status))
    ? '待归因分析'
    : t.scripts.length
    ? '待上传收录结果'
    : t.rules
    ? '待生成脚本'
    : t.collected
    ? '待规则分析'
    : t.confirmed
    ? '待视频采集'
    : '待确认提问词';
}

function nextStage(t) {
  return !t.confirmed ? 1 : !t.collected ? 2 : !t.rules ? 3 : !t.scripts.length ? 4 : 5;
}
