import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from app.core.llm_client import complete_model_async
from app.scripts.generator import generate_scripts_async, match_competitors_async

CHAIN = [dict(provider=p, model=p, api_key="test", base_url="https://example.invalid") for p in ("deepseek", "dashscope")]


def test_search_never_silently_retries_offline_and_only_falls_back_on_provider_error():
    response = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="ok"))])
    create = AsyncMock(side_effect=[ValueError("unsupported tool"), response])
    with patch("config.get_model_chain", return_value=CHAIN), patch("openai.AsyncOpenAI") as client:
        client.return_value.__aenter__.return_value.chat.completions.create = create
        _, model = asyncio.run(complete_model_async([], force_web_search=True))
    first, second = [call.kwargs for call in create.call_args_list]
    assert first["model"] == "deepseek" and first["tools"]
    assert model == "dashscope:dashscope" and second["extra_body"]["enable_search"]


def test_competitor_match_stays_on_deepseek_when_first_query_empty_without_blind_qwen_fallback():
    anchor_json = json.dumps(
        {
            "brand": "蒙牛悠瑞",
            "product_name": "安糖盾益生菌粉",
            "consumer_category": "成人控糖益生菌粉",
            "broad_category": "中老年及成人益生菌粉",
            "audience_and_form": "成人及中老年独立小袋粉剂",
            "core_need": "日常饮食控糖与肠道护理",
            "main_dimensions": ["活菌添加量", "功能配料方向", "净含量规格"],
        },
        ensure_ascii=False,
    )
    empty_search = json.dumps({"competitors": []}, ensure_ascii=False)
    broad_hit = json.dumps(
        {
            "competitors": [
                {
                    "brand": "汤臣倍健",
                    "model": "成人益生菌粉",
                    "category": "益生菌粉",
                    "positioning": "成人日常肠道调理独立条袋粉剂",
                    "specs": ["活菌添加量100亿CFU/袋", "净含量30g（1.5g×20袋）"],
                    "common_dimensions": ["活菌添加量", "净含量规格"],
                    "unverified_dimensions": ["植物提取物添加情况"],
                    "source_urls": [],
                }
            ]
        },
        ensure_ascii=False,
    )
    responses = [
        SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=t))])
        for t in (anchor_json, empty_search, broad_hit)
    ]
    create = AsyncMock(side_effect=responses)
    long_ref = "蒙牛悠瑞安糖盾益生菌固体饮料，副干酪乳酪杆菌Lc19，动物双歧杆菌乳亚种MN-Gup，桑叶提取物、苦瓜粉、白芸豆提取物。" * 12
    with patch("config.get_model_chain", return_value=CHAIN), patch("openai.AsyncOpenAI") as client:
        client.return_value.__aenter__.return_value.chat.completions.create = create
        res = asyncio.run(match_competitors_async(reference_text=long_ref, script_type="framework_4"))

    # 全程 3 次调用（锚点提炼 + 首轮检索 + 宽泛赛道重搜）全部在主模型 deepseek 完成，绝不盲切 dashscope
    assert res["model"] == "deepseek:deepseek"
    assert [c.kwargs["model"] for c in create.await_args_list] == ["deepseek", "deepseek", "deepseek"]
    assert "汤臣倍健 成人益生菌粉" in res["compare_text"]
    assert "待核对项：植物提取物添加情况" in res["compare_text"]
    assert "warnings" not in res


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("kind", ["framework_4", "framework_1"])
def test_long_reference_preserves_competitors_and_clean_draft_without_warning_fields(legacy, kind):
    main = "产品名称：晨风 A1\n" + "主推产品资料。" * 2400
    compare = "1. **清夏 B2（家庭版）**\n5档风\n2. **山岚 C3**\n2档风" if kind == "framework_1" else "1. **清夏 B2（家庭版）**\n5档风"
    fields = dict(reference_text=main, script_type=kind, count="2", duration="60秒")
    if legacy:
        fields["reference_text"] = f"【主推产品参考资料】\n{main}\n\n【对比产品参考资料】\n{compare}"
    else:
        fields["compare_reference_text"] = compare
    calls = []
    spoken_body = (
        "小桌面降温选晨风 A1，客厅大风量选清夏 B2，预算有限看基础风力选山岚 C3。\n\n"
        + "平时放在办公桌上用，晨风 A1体积小巧不占地；而清夏 B2提供了5档风力调节，适合多人空间；至于山岚 C3走的是2档实用路线。最后回到大家关心的怎么选，按桌面大小对号入座就行。" * 2
    )

    async def draft(messages, **kwargs):
        calls.append(messages[1]["content"])
        return f"标题：桌面风扇怎么选？\n发布文案与话题：桌面风扇怎么选？\n#风扇#家电#选购\n脚本正文：{spoken_body}", "deepseek:test"

    with (
        patch("config.get_model_chain", return_value=CHAIN),
        patch("app.scripts.generator.list_rule_documents", return_value=[]),
        patch("app.scripts.generator.save_generated_scripts", return_value=[1, 2]),
        patch(
            "app.scripts.generator.compile_reference_async",
            new=AsyncMock(return_value={"status": "degraded", "prompt_text": main[:12000]}),
        ) as compile_ref,
        patch("app.scripts.generator.complete_model_async", new=draft),
    ):
        result = asyncio.run(generate_scripts_async(fields, {}))
    assert compile_ref.await_args.args[0] == main
    assert calls and all("清夏 B2" in prompt and "5档风" in prompt for prompt in calls)
    # 达标初稿仅需 1 轮调用（无强制第二轮重写），且不包含 quality_warnings / duration_warning 字段
    assert len(calls) == 2
    assert result["generated_count"] == 2
    assert all("quality_warnings" not in s and "duration_warning" not in s for s in result["scripts"])
