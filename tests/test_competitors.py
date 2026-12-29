import json
import unittest

from app.scripts.competitors import parse_competitors
from app.scripts.prompts import (
    COMPETITOR_ANCHOR_SYSTEM_PROMPT,
    COMPETITOR_MATCH_SYSTEM_PROMPT,
    build_competitor_match_user_prompt,
)

REFERENCE = "品牌：甲牌，型号：A-10，成人日常益生菌粉（固体饮料），每盒20袋，净含量40g"
ITEM = dict(
    brand="乙牌",
    model="B20",
    category="益生菌粉",
    specs=["净含量30g", "活菌添加量500亿CFU"],
    positioning="成人日常肠道调理粉剂",
    common_dimensions=["净含量", "活菌添加量"],
    unverified_dimensions=[],
    source_urls=["https://example.org/products/b20"],
)


def parse(*items, mode="framework_4", ref=REFERENCE, sources=None, anchor=None):
    raw = json.dumps({"competitors": items}, ensure_ascii=False)
    return parse_competitors(f"```json\n{raw}\n```", ref, mode, sources=sources, anchor=anchor)


class CompetitorTests(unittest.TestCase):
    def test_prompt_and_anchor_contracts(self):
        for key in ("consumer_category", "broad_category", "audience_and_form", "严禁包含主推品牌名"):
            self.assertIn(key, COMPETITOR_ANCHOR_SYSTEM_PROMPT)
        for key in ("competitors", "unverified_dimensions", "同受众", "同形态", "待核对"):
            self.assertIn(key, COMPETITOR_MATCH_SYSTEM_PROMPT)
        prompt = build_competitor_match_user_prompt(
            reference_text=REFERENCE,
            anchor={"brand": "甲牌", "product_name": "A-10", "consumer_category": "成人益生菌粉"},
        )
        self.assertIn("主推产品赛道锚点", prompt)
        self.assertIn("成人益生菌粉", prompt)

    def test_no_warnings_field_and_inline_unverified_marking(self):
        result = parse(
            dict(
                ITEM,
                specs=["净含量30g", "价格：待核实"],
                unverified_dimensions=["单袋活菌出厂检测值"],
            )
        )
        self.assertEqual(set(result), {"compare_text", "competitors", "competitor_names"})
        self.assertNotIn("warnings", result)
        self.assertEqual(result["competitor_names"], ["乙牌 B20"])
        self.assertIn("1. **乙牌 B20**", result["compare_text"])
        self.assertIn("净含量30g", result["compare_text"])
        self.assertIn("待核对项：", result["compare_text"])
        self.assertIn("价格", result["compare_text"])
        self.assertIn("单袋活菌出厂检测值", result["compare_text"])

    def test_allows_same_audience_mainstream_health_food_competitors_but_blocks_infant_and_non_substitutes(self):
        # 允许同为成人粉剂的保健食品主流竞品参与客观标签对比
        ok_res = parse(
            dict(ITEM, brand="汤臣倍健", model="益生菌粉", category="益生菌粉（保健食品）", positioning="成人日常食用粉剂")
        )
        self.assertEqual(ok_res["competitor_names"], ["汤臣倍健 益生菌粉"])

        # 排除跨受众（婴幼儿专用）、配件/互补品、主推自身与假品牌名
        filtered = parse(
            dict(ITEM, brand="甲牌", model="a10"),
            dict(ITEM, brand="某品牌", model="X1"),
            dict(ITEM, brand="丙牌", model="宝宝1号", positioning="婴幼儿专用配方粉"),
            dict(ITEM, brand="丁牌", model="摇摇杯", relation="complement"),
            dict(ITEM, brand="万益蓝", model="成人益生菌"),
            mode="framework_1",
        )
        # 即使横评最终仅搜到 1 款有效竞品也不抛 ValueError 拦截，直接交付搜到的信息
        self.assertEqual(filtered["competitor_names"], ["万益蓝 成人益生菌"])

    def test_only_verified_search_results_supply_links_and_sourced_ranked_first(self):
        unsourced = dict(ITEM, model="C30", source_urls=["https://fake.example/c30"])
        sourced = dict(ITEM, model="B20", source_urls=["https://shop.example/b20"])
        sources = [{"url": "https://shop.example/b20#1", "title": "乙牌 B20 成人益生菌粉"}]
        result = parse(unsourced, sourced, mode="framework_1", sources=sources)
        self.assertEqual(result["competitor_names"], ["乙牌 B20", "乙牌 C30"])
        self.assertEqual(result["competitors"][0]["source_urls"], ["https://shop.example/b20"])
        self.assertEqual(result["competitors"][1]["source_urls"], [])
        self.assertNotIn("fake.example", result["compare_text"])

    def test_malformed_or_empty_payload_returns_empty_without_crashing(self):
        for raw in ["", "无结果", "null", "{}", '{"competitors":[null,{}]}', "[]"]:
            res = parse_competitors(raw, REFERENCE, "framework_4")
            self.assertEqual(res["competitors"], [])
            self.assertEqual(res["compare_text"], "")
            self.assertNotIn("warnings", res)
