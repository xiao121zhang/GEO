import unittest

from app.prompts import diagnosis, documents, json_repair, questions, rule_analysis, scripts
from app.scripts import prompts


def build(kind, question):
    return scripts.build_script_user_prompt(
        target_question=question, merged_reference="甲 A、乙 B、丙 C", requirements="",
        duration="180秒", rules_list=[], index=1, total=2, script_type=kind,
    )


class ScriptPromptTests(unittest.TestCase):
    def test_centralized_prompt_modules_and_compat_alias(self):
        self.assertIs(prompts, scripts)
        self.assertIn("购买决策", questions.QUESTION_INTENTS)
        q_prompt = questions.build_question_user_prompt(
            {"brand": "美的", "product": "空气净化器", "category": "小家电"},
            "通用型",
            3,
        )
        self.assertIn("空气净化器", q_prompt)
        self.assertIn("JSON", rule_analysis.SINGLE_VIDEO_FEATURE_SYSTEM_PROMPT)
        self.assertIn("JSON", rule_analysis.GROUP_RULE_SUMMARY_SYSTEM_PROMPT)
        self.assertIn("rule_id", diagnosis.SCRIPT_DIAG_SYSTEM_PROMPT)
        self.assertIn("JSON", diagnosis.SHOOTING_SHEET_SYSTEM_PROMPT)
        self.assertIn("JSON", diagnosis.FRAME_OBSERVATION_SYSTEM_PROMPT)
        self.assertIn("JSON", diagnosis.VIDEO_FINAL_REVIEW_SYSTEM_PROMPT)
        self.assertIn("图像转写引擎", documents.IMAGE_VISION_SYSTEM_PROMPT)
        self.assertIn("PDF", documents.PDF_VISION_SYSTEM_PROMPT)
        self.assertIn("JSON", documents.REFERENCE_COMPILE_SYSTEM_PROMPT)
        self.assertIn("JSON", documents.RULE_COMPILE_SYSTEM_PROMPT)
        self.assertIn("JSON", json_repair.JSON_SYNTAX_REPAIR_PROMPT)

    def test_output_contract(self):
        system = scripts.SCRIPT_SYSTEM_PROMPT
        for term in ("标题与发布文案完全相同", "20字以内", "原样照录", "大白话", "新手小白",
                     "禁止夸大", "自吹自擂", "关联词", "品牌型号简称", "回扣原问"):
            self.assertIn(term, system)
        for question in ("小卧室空调怎么选？", "家里有老人和孩子，卧室空调怎么选才能避免冷风直吹？"):
            text = build("", question)
            self.assertIn(question, text)
            self.assertIn("540～720 字", text)
            self.assertIn("发布文案与话题：\n<标题原文>\n<#话题1#话题2#话题3>", text)
            self.assertNotIn("<脚本框架", text)

    def test_frameworks(self):
        cases = {
            "framework_1": ("首句直接回答原问", "所有竞品", "回扣开头的标题"),
            "framework_2": ("实际体验", "不自吹自擂"),
            "framework_3": ("原理", "至少3次", "关联词"),
            "framework_4": ("结论前置", "模棱两可", "共同点"),
            "framework_5": ("踩坑点1、2、3", "总结"),
        }
        self.assertEqual(set(prompts.SCRIPT_FRAMEWORKS), set(cases))
        for kind, terms in cases.items():
            with self.subTest(kind=kind):
                text = build(kind, "夜里开空调会吵吗？")
                for term in terms:
                    self.assertIn(term, text)

    def test_competitor_format_and_count(self):
        self.assertIn("1. **品牌 型号**", prompts.COMPETITOR_MATCH_SYSTEM_PROMPT)
        for kind, count in [("framework_4", "1 款"), ("framework_1", "2～3 款")]:
            text = prompts.build_competitor_match_user_prompt(reference_text="甲 A", script_type=kind)
            self.assertIn(count, text)

    def test_document_prompt_contracts_and_downstream_compat(self):
        from unittest.mock import patch
        from app.documents import pdf_parser, rule_compiler

        # 1. PDF level=3 传入局部放大图时，必须命中融合去重提示并透传 doc_type
        hint_l1 = documents.build_pdf_page_vision_hint(2, 1, doc_type="rule", crop_count=0)
        self.assertIn("条款编号", hint_l1)
        self.assertNotIn("局部放大图", hint_l1)

        hint_l3 = documents.build_pdf_page_vision_hint(2, 3, doc_type="product", crop_count=4)
        self.assertIn("4 张局部放大图", hint_l3)
        self.assertIn("产品名称", hint_l3)

        captured_hint = {}
        def _fake_vision_chat(_cfg, _sys, user_content):
            captured_hint["text"] = user_content[0]["text"]
            return "这是一段清晰的 PDF 转写测试正文内容，包含核心参数 500mg/粒。"

        with patch.object(pdf_parser, "call_sync_vision_chat", side_effect=_fake_vision_chat):
            pdf_parser._call_vision_model(
                {"model": "test-vl"},
                ["img_full", "crop1", "crop2", "crop3", "crop4"],
                page_num=3,
                level=3,
                doc_type="rule",
            )
        self.assertIn("4 张局部放大图", captured_hint["text"])
        self.assertIn("条款编号", captured_hint["text"])

        # 2. PDF 空白/过渡页输出 [无有效信息] 时，不应触发 3 级重试
        calls = []
        with (
            patch.object(pdf_parser, "_render_page_images", return_value=["img_full"]),
            patch.object(pdf_parser, "_call_vision_model", side_effect=lambda *a, **kw: (calls.append(a[3]), "[无有效信息]")[1]),
        ):
            text, lvl = pdf_parser._transcribe_page_with_vision(None, 0, {"model": "test-vl"})
        self.assertEqual(text, "")
        self.assertEqual(lvl, 1)
        self.assertEqual(calls, [1])

        # 3. 规则编译多切片模式下，纯背景/运营/避坑切片允许返回 {"rules": []}
        bg_chunk = "【版本修订记录】\n本次更新仅记录背景介绍与算分权重说明，无可执行核查条款。"
        self.assertEqual(rule_compiler._validate_compiled_rules({"rules": []}, bg_chunk, allow_empty=True), [])
        # 单切片默认仍拦截空数组
        self.assertTrue(rule_compiler._validate_compiled_rules({"rules": []}, bg_chunk))
