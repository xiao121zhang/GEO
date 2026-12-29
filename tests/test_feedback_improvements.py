"""针对业务反馈 4 项核心改进（个人历史文档库跨任务复用、多文档累加上传、多产品对比 AI 联网自动找竞品、全站 5 处历史入口）的回归测试。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import config
from app.core import llm_client, storage
from app.core.auth import create_access_token, hash_password
from app.documents import rule_compiler
from app.server import fastapi_app


class TestFeedbackImprovements(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="geo_feedback_test_")
        self.tmp_dir = Path(self._tmp.name)
        self._orig_data_dir = config.DATA_DIR
        self._orig_db_path = config.DB_PATH
        self._orig_store = config.LINGHU_STORE
        config.DATA_DIR = self.tmp_dir
        config.DB_PATH = self.tmp_dir / "feedback.db"
        config.LINGHU_STORE = "sqlite"
        storage._INITIALIZED_TARGETS.clear()
        storage.init_db(force=True)

        self.user_a = storage.create_user("alice_editor", hash_password("pass123456"), "user")
        self.user_b = storage.create_user("bob_editor", hash_password("pass123456"), "user")
        self.token_a = create_access_token(self.user_a)
        self.token_b = create_access_token(self.user_b)
        self.client = TestClient(fastapi_app)

    def tearDown(self) -> None:
        config.DATA_DIR = self._orig_data_dir
        config.DB_PATH = self._orig_db_path
        config.LINGHU_STORE = self._orig_store
        storage._INITIALIZED_TARGETS.clear()
        self._tmp.cleanup()

    def _headers(self, token: str, task_id: str = "task_1") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "X-Task-Id": task_id,
        }

    # ------------------------------------------------------------------
    # 问题 1 & 问题 4：个人历史文档/规则模板跨任务秒级复用 & 严格账号隔离
    # ------------------------------------------------------------------
    def test_document_history_strict_account_isolation_and_zero_compile_reuse(self) -> None:
        # 1. Alice 在 task_1 与 task_2 上传参考资料（同名文件更新后按最新去重）
        r1 = self.client.post(
            "/api/references/parse",
            headers=self._headers(self.token_a, "task_1"),
            files=[("reference_file", ("联想百应AI主机.txt", "旧版主机参数".encode("utf-8"), "text/plain"))],
        )
        self.assertEqual(r1.status_code, 200)

        r2 = self.client.post(
            "/api/references/parse",
            headers=self._headers(self.token_a, "task_2"),
            files=[
                ("reference_file", ("联想百应AI主机.txt", "新版V5主机完整参数与卖点".encode("utf-8"), "text/plain")),
                ("reference_file", ("企业场景案例.md", "财务与IT运维真实案例".encode("utf-8"), "text/markdown")),
            ],
        )
        self.assertEqual(r2.status_code, 200)
        r2_data = r2.json()
        self.assertEqual(r2_data["filenames"], ["联想百应AI主机.txt", "企业场景案例.md"])
        self.assertIn("新版V5主机完整参数与卖点", r2_data["text"])
        self.assertIn("财务与IT运维真实案例", r2_data["text"])

        # 2. Bob 上传自己的资料，不应与 Alice 互通
        rb = self.client.post(
            "/api/references/parse",
            headers=self._headers(self.token_b, "task_b1"),
            files=[("reference_file", ("Bob私有产品.txt", "Bob绝密资料".encode("utf-8"), "text/plain"))],
        )
        self.assertEqual(rb.status_code, 200)

        # 3. Alice 查询历史参考资料（收敛至 GET /api/bootstrap?history_doc_type=reference）
        hist_a = self.client.get(
            "/api/bootstrap?history_doc_type=reference",
            headers=self._headers(self.token_a, "task_3"),
        ).json()
        self.assertTrue(hist_a["ok"])
        names_a = [item["filename"] for item in hist_a["document_history"]]
        self.assertEqual(set(names_a), {"联想百应AI主机.txt", "企业场景案例.md"})
        self.assertNotIn("Bob私有产品.txt", names_a)
        latest_lenovo = next(i for i in hist_a["document_history"] if i["filename"] == "联想百应AI主机.txt")
        self.assertIn("新版V5", latest_lenovo["preview"])

        # 4. Bob 尝试越权复用或删除 Alice 的历史文档 ID -> 必须拒绝
        hijack = self.client.post(
            "/api/rules",
            headers=self._headers(self.token_b, "task_b2"),
            json={"doc_type": "reference", "reuse_ids": [latest_lenovo["id"]]},
        )
        self.assertEqual(hijack.status_code, 400)

        del_hijack = self.client.delete(
            f"/api/rules?scope=history&id={latest_lenovo['id']}&doc_type=reference",
            headers=self._headers(self.token_b, "task_b2"),
        ).json()
        self.assertEqual(del_hijack["deleted"], 0)

        # 5. Alice 上传已编译的规则模板，并在新任务 task_new 中零编译秒级复用
        compiled_blob = {
            "version": 3,
            "status": "ok",
            "model": "mock",
            "rules": [
                {
                    "id": "R01",
                    "name": "前15秒给结论",
                    "level": "core",
                    "stage": "both",
                    "requirement": "开篇前15秒直接给出核心选购结论",
                    "pass_criteria": "前15秒有明确结论",
                    "source_text": "前15秒给结论",
                }
            ],
        }
        with patch("app.api.rules.compile_rules_async", AsyncMock(return_value=compiled_blob)):
            ru = self.client.post(
                "/api/rules",
                headers=self._headers(self.token_a, "task_1"),
                files=[("rules_file", ("豆包视频GEO规则表V1.txt", "规则正文：前15秒给结论".encode("utf-8"), "text/plain"))],
            )
            self.assertEqual(ru.status_code, 200)

        rule_hist = self.client.get(
            "/api/bootstrap?history_doc_type=rule",
            headers=self._headers(self.token_a, "task_new"),
        ).json()
        self.assertEqual(len(rule_hist["document_history"]), 1)
        rule_doc_id = rule_hist["document_history"][0]["id"]
        self.assertEqual(rule_hist["document_history"][0]["compiled"]["total"], 1)

        # 在新任务复用规则模板（收敛至 POST /api/rules JSON）：禁止再次触发 compile_rules_async
        with patch.object(rule_compiler, "compile_rules_async", side_effect=AssertionError("复用历史模板不应重跑LLM编译")):
            reuse_resp = self.client.post(
                "/api/rules",
                headers=self._headers(self.token_a, "task_new"),
                json={"doc_type": "rule", "reuse_ids": [rule_doc_id]},
            ).json()
        self.assertTrue(reuse_resp["ok"])
        self.assertEqual(len(reuse_resp["files"]), 1)
        self.assertEqual(reuse_resp["files"][0]["filename"], "豆包视频GEO规则表V1.txt")
        self.assertEqual(reuse_resp["files"][0]["compiled"]["total"], 1)

        # 6. Alice 删除同名历史文档后，即使旧 task_1 和 task_2 都传过，历史列表中也彻底清除不回弹
        del_ok = self.client.delete(
            f"/api/rules?scope=history&id={latest_lenovo['id']}&doc_type=reference",
            headers=self._headers(self.token_a, "task_3"),
        ).json()
        self.assertGreaterEqual(del_ok["deleted"], 2)
        hist_after = self.client.get(
            "/api/bootstrap?history_doc_type=reference",
            headers=self._headers(self.token_a, "task_3"),
        ).json()
        self.assertEqual([i["filename"] for i in hist_after["document_history"]], ["企业场景案例.md"])

    # ------------------------------------------------------------------
    # 问题 2：多规则文件单次批量上传支持
    # ------------------------------------------------------------------
    def test_multi_rule_files_batch_upload(self) -> None:
        with patch("app.api.rules.compile_rules_async", AsyncMock(return_value={"version": 3, "status": "skipped", "rules": []})):
            resp = self.client.post(
                "/api/rules",
                headers=self._headers(self.token_a, "task_batch_rule"),
                files=[
                    ("rules_file", ("通用红线规则.txt", "不得使用极限词".encode("utf-8"), "text/plain")),
                    ("rules_file", ("3C数码补充规则.md", "参数需注明单位".encode("utf-8"), "text/markdown")),
                ],
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual({f["filename"] for f in body["files"]}, {"通用红线规则.txt", "3C数码补充规则.md"})

    # ------------------------------------------------------------------
    # 问题 3：多产品对比 AI 联网检索竞品 & 留空自动补齐生成
    # ------------------------------------------------------------------
    def test_match_competitors_forces_web_search_and_prefers_deepseek(self) -> None:
        chain = [
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-ds",
                "model": "deepseek-flash",
            },
            {
                "provider": "dashscope",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "api_key": "sk-qw",
                "model": "qwen3.7-max",
            },
        ]
        fake_resp = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(
                        content=json.dumps({'competitors': [
                            dict(brand=brand, model=model, category='充电宝', positioning='可充轻薄本',
                                 specs=['自带伸缩线：支持'], common_dimensions=['自带伸缩线'])
                            for brand, model in [('倍思', '极客充 GR11'), ('Anker', '安克能量舱 165W')]
                        ]})
                    ),
                )
            ], usage={'web_search_requests': 2}
        )
        with (
            patch.object(config, "get_model_chain", return_value=chain),
            patch.object(config, "LLM_WEB_SEARCH_ENABLED", False),
            patch.object(config, "DASHSCOPE_WEB_SEARCH_ENABLED", False),
            patch("openai.AsyncOpenAI") as mock_client,
        ):
            create_mock = AsyncMock(return_value=fake_resp)
            mock_client.return_value.__aenter__.return_value.chat.completions.create = create_mock

            resp = self.client.post(
                "/api/references/parse",
                headers=self._headers(self.token_a, "task_cmp"),
                json={
                    "action": "match_competitors",
                    "reference_text": "thinkplus灵迅自带伸缩线充电宝 140W 20000mAh，可充轻薄本",
                    "script_type": "framework_1",
                    "requirements": "整体大白话 口语化",
                },
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data['model'], 'deepseek:deepseek-flash')
            self.assertTrue(data['search_evidence'])
            self.assertIn('倍思 极客充 GR11', data['compare_text'])
            create_mock.assert_awaited_once()
            called_kwargs = create_mock.await_args.kwargs
            self.assertEqual(called_kwargs['model'], 'deepseek-flash')
            self.assertIn('deepseek_web_search', [tool['type'] for tool in called_kwargs['tools']])

    def test_compare_framework_auto_matches_competitors_when_left_blank(self) -> None:
        with patch(
            "app.scripts.generator.match_competitors_async",
            AsyncMock(
                return_value={
                    "ok": True,
                    "mode": "llm",
                    "model": "dashscope:qwen3.7-max",
                    "script_type": "framework_4",
                    "compare_text": "1. **Anker 安克能量舱 165W**\n- 核心公开参数：25000mAh，自带伸缩线。",
                }
            ),
        ) as mock_match, patch.object(config, "get_model_chain", return_value=[]):
            resp = self.client.post(
                "/api/scripts/generate",
                headers=self._headers(self.token_a, "task_auto_cmp"),
                data={
                    "reference_text": "thinkplus灵迅伸缩线充电宝 140W",
                    "script_type": "framework_4",
                    "auto_match_competitors": "1",
                    "competitor_hint": "对比安克同级充电宝",
                    "duration": "60秒",
                    "count": "1",
                    "rules": json.dumps(["前15秒直接给选购结论"], ensure_ascii=False),
                },
                files={"_multipart": ("", b"")},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        mock_match.assert_awaited_once()
        self.assertIn("Anker 安克能量舱 165W", body["received"]["matched_compare_text"])
        self.assertIn("【对比产品参考资料】", body["scripts"][0]["text"])

    # ------------------------------------------------------------------
    # 前端交互集成校验：多文档文本累加 + 全站 5 处历史按钮 + 对比资料非必填与一键匹配
    # ------------------------------------------------------------------
    def test_frontend_multi_upload_accumulation_and_five_history_entry_points(self) -> None:
        node_script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(process.cwd(), 'geo-app');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const scriptTags = Array.from(
  html.matchAll(/<script\b[^>]*\bsrc="([^"?]+)(?:\?[^"]*)?"/g),
  ([, filename]) => new vm.Script(fs.readFileSync(path.join(root, filename), 'utf8'), { filename })
);

const dom = {
  app: { innerHTML: '', textContent: '' },
  nav: { innerHTML: '' },
  sidefoot: { innerHTML: '' },
  crumb: { textContent: '' },
  headerModeTag: { textContent: '' },
  toast: { textContent: '', style: {} },
  dialog: { innerHTML: '' },
  material: { value: '' },
  materialFile: { value: '', files: [] },
  materialFileHint: { innerHTML: '', textContent: '' },
  clearMaterialFileBtn: { style: {} },
  compareMaterial: { value: '' },
  compareMaterialFile: { value: '', files: [] },
  compareMaterialFileHint: { innerHTML: '' },
  clearCompareMaterialFileBtn: { style: {} },
  competitorHint: { value: '' },
  matchCompetitorBtn: { disabled: false, textContent: '' },
  generateBtn: { disabled: false, textContent: '' },
  recommendType: { value: '' },
  recommendCount: { value: '' },
};

const kv = () => {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: k => m.delete(k),
  };
};

let parseCall = 0;
const context = vm.createContext({
  localStorage: kv(),
  sessionStorage: kv(),
  Headers,
  FormData: class {
    constructor() { this.items = []; }
    append(k, v) { this.items.push([k, v]); }
  },
  structuredClone,
  setTimeout: () => 0,
  confirm: () => true,
  window: { addEventListener() {}, scrollTo() {} },
  document: {
    body: {
      classList: { toggle() {}, add() {}, remove() {} },
      append(el) { this.lastDialog = el; },
      appendChild(el) { this.lastDialog = el; },
    },
    getElementById: id => dom[id] || null,
    createElement: () => ({
      style: {},
      classList: { add() {}, remove() {} },
      setAttribute() {},
      addEventListener() {},
      showModal() { this.open = true; },
      close() { this.open = false; },
      remove() {},
      querySelectorAll: () => [],
    }),
  },
  fetch: async (url, opts) => {
    if (url === '/api/bootstrap') {
      return { status: 200, ok: true, json: async () => ({ ok: true, task_id: context.currentTaskId, files: [], scripts: [] }) };
    }
    if (url === '/api/references/parse') {
      if (typeof opts?.body === 'string' && opts.body.includes('match_competitors')) {
        return {
          status: 200,
          ok: true,
          headers: { get: () => '' },
          json: async () => ({ ok: true, compare_text: '1. **倍思极客充 GR11**\n200W伸缩线充电宝' }),
        };
      }
      parseCall += 1;
      const text = parseCall === 1 ? '第一篇产品核心参数' : '第二篇场景案例补充';
      return {
        status: 200,
        ok: true,
        headers: { get: () => '' },
        json: async () => ({ ok: true, text, char_count: text.length }),
      };
    }
    return { status: 200, ok: true, json: async () => ({ ok: true }) };
  },
});

for (const s of scriptTags.slice(0, -1)) s.runInContext(context);
Object.assign(context, { render() {}, bootstrapFromServer() {} });
scriptTags.at(-1).runInContext(context);
vm.runInContext(`authToken='tok'; currentUser={id:1, username:'alice', role:'user'};`, context);

(async () => {
  // 1. 校验脚本生成页包含 3 处历史记录按钮、multiple 多选属性，以及 AI 自动匹配竞品按钮
  const page4Html = vm.runInContext(`scriptDraft.scriptType='framework_1'; scriptsPage()`, context);
  assert.match(page4Html, /openDocHistoryModal\('material'\)/);
  assert.match(page4Html, /openDocHistoryModal\('compare_material'\)/);
  assert.match(page4Html, /openDocHistoryModal\('rules'\)/);
  assert.match(page4Html, /matchCompetitorsByAI\(\)/);
  assert.equal((page4Html.match(/\bmultiple\b/g) || []).length, 3);

  // 2. 校验诊断规则弹窗包含第 4 处历史记录按钮 + multiple
  vm.runInContext(`openDiagRulesModal()`, context);
  assert.match(dom.dialog.innerHTML, /openDocHistoryModal\('diag_rules'\)/);
  assert.match(dom.dialog.innerHTML, /\bmultiple\b/);

  // 3. 校验提问词 AI 生成抽屉包含第 5 处历史记录按钮 + multiple
  vm.runInContext(`Object.assign(state, {name:'T', category:'3C', brand:'联想', product:'充电宝'});`, context);
  let drawerHtml = '';
  context.qDrawer = (_title, bodyHtml) => { drawerHtml = bodyHtml; };
  vm.runInContext(`qGenerate()`, context);
  assert.match(drawerHtml, /openDocHistoryModal\('question_material'\)/);
  assert.match(drawerHtml, /\bmultiple\b/);

  // 4. 校验上传多篇参考资料时文本框内容累加而不覆盖
  await vm.runInContext(`readMaterial({ files: [{ name: 'doc1.docx' }], value: 'x' })`, context);
  assert.equal(dom.material.value, '第一篇产品核心参数');
  await vm.runInContext(`readMaterial({ files: [{ name: 'doc2.xlsx' }], value: 'y' })`, context);
  assert.equal(dom.material.value, '第一篇产品核心参数\n\n第二篇场景案例补充');
  assert.deepEqual(Array.from(vm.runInContext(`scriptDraft.materialFileNames`, context)), ['doc1.docx', 'doc2.xlsx']);

  // 5. 校验一键 AI 自动匹配竞品回填到 compareMaterial
  await vm.runInContext(`matchCompetitorsByAI()`, context);
  assert.match(dom.compareMaterial.value, /倍思极客充 GR11/);
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            cwd=str(config.ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node 前端集成校验失败:\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}")


if __name__ == "__main__":
    unittest.main()
