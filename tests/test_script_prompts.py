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
        self.assertIn("图片信息转写引擎", documents.IMAGE_VISION_SYSTEM_PROMPT)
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
