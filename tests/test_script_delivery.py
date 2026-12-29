import pytest
from app.scripts.delivery import compress_headline_to_20, finalize_script, comparison_names

RAW = "标题：另一种说法\n发布文案与话题：\n原文案 #选 购 #测评 #体验\n脚本正文：\n晨风 A1适合小桌。"


def test_short_question_is_canonical_and_only_tags_lose_spaces():
    text = finalize_script(RAW, "晨风 A1怎么选？", [])
    assert text.count("晨风 A1怎么选？") == 2
    assert "#选购#测评#体验" in text
    assert text.endswith("晨风 A1适合小桌。")


def test_overlong_question_and_title_auto_converge_to_le_20_without_raising():
    overlong_q = "请问一下大家觉得thinkplus灵迅伸缩线充电宝到底能不能给轻薄本稳定快充呢？"
    overlong_raw = RAW.replace("另一种说法", "长" * 24).replace("原文案", "长" * 25)
    out = finalize_script(overlong_raw, overlong_q, [])
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    title_line = lines[lines.index("标题：") + 1]
    copy_line = lines[lines.index("发布文案与话题：") + 1]
    assert 0 < len(title_line) <= 20
    assert title_line == copy_line
    assert len(compress_headline_to_20("帮我根据：thinkplus灵迅伸缩线充电宝能充轻薄本吗？这个选题写文案")) <= 20


def test_markdown_bold_headers_and_missing_hashtags_are_tolerated():
    md_raw = "**标题：** 益生菌怎么挑不踩坑？\n**发布文案与话题：**\n益生菌怎么挑不踩坑？\n**脚本正文：**\n直接看活菌量和菌株号。"
    out = finalize_script(md_raw, "", [])
    assert "标题：\n益生菌怎么挑不踩坑？" in out
    assert "发布文案与话题：\n益生菌怎么挑不踩坑？\n#选购攻略#实用干货#好物测评" in out


def test_comparison_checks_both_sides_and_all_numbered_models():
    ref = "产品名称：晨风 A1，3档\n【对比产品参考资料】\n1. **清夏 B2**\n5档\n2. **山岚 C3**\n2档"
    assert comparison_names(ref, "framework_1") == ["晨风 A1", "清夏 B2", "山岚 C3"]
    assert comparison_names(ref, "framework_3") == []
    with pytest.raises(ValueError, match="竞品"):
        comparison_names("产品名称：晨风 A1\n【对比产品参考资料】\n1. **晨风 A1**", "framework_4")


def test_headline_never_truncates_mid_model_or_mid_verb():
    for raw_title in (
        "iPhone17ProMax和三星S26怎么选？",
        "iPhone17ProMax和三星S26Ultra怎么选？",
        "iPhone 17 Pro Max和三星Galaxy S26 Ultra怎么选？",
        "悠瑞安糖盾和万益蓝SHAPE100怎么选？",
        "悠瑞安糖盾和万益蓝SHAPE100怎么？",
    ):
        h = compress_headline_to_20(raw_title)
        assert 0 < len(h) <= 20, f"{raw_title} -> {h} (len={len(h)})"
        assert not h.endswith("怎么？"), f"出现断词残句: {h}"
        assert not h.endswith("S2？"), f"出现型号硬切: {h}"

    # 即使模型初稿输出了断词残句“怎么？”，finalize_script 也必须拒绝并收敛为完整问句
    broken_draft = "标题：\n悠瑞安糖盾和万益蓝SHAPE100怎么？\n\n发布文案与话题：\n悠瑞安糖盾和万益蓝SHAPE100怎么？\n#益生菌\n\n脚本正文：\n看重日常便携选悠瑞安糖盾。"
    out = finalize_script(broken_draft, "", [], "framework_4")
    title_line = [ln.strip() for ln in out.splitlines() if ln.strip()][1]
    assert 0 < len(title_line) <= 20
    assert not title_line.endswith("怎么？")
    assert "怎么选" in title_line or "咋选" in title_line
