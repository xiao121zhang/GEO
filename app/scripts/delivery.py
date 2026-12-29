"""新生成稿的交付标准化：标题≤20字无损收敛、标题与发布文案同步、话题去空格与对比产品点名检查（绝不因标题超长抛 400）。"""

import re


def _compact(value: str) -> str:
    return "".join(str(value or "").split()).casefold()


def clean_headline_candidate(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.splitlines()[0].strip()
    text = re.sub(r"^[*#\s]*(?:标题|发布文案(?:与话题)?)[：:]\s*", "", text)
    # 剥离误混入同一行的 #话题
    text = re.split(r"\s*#[^\s#]+", text, maxsplit=1)[0].strip()
    text = text.strip("*_\"'“”‘’「」『』《》【】 ")
    # 去除中文字符之间的多余空格，保留英文/型号内部单空格
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def compress_headline_to_20(raw: str) -> str:
    """将超出 20 字的原问或标题做语义保真精简，确保长度严格落在 1～20 字之间且绝不抛异常。"""
    text = clean_headline_candidate(raw)
    if not text:
        return "选购避坑实用指南"
    if len(text) <= 20:
        return text

    is_q = text.endswith(("？", "?")) or bool(re.search(r"吗|怎么|咋|哪|能|值|啥|为什么|为啥", text))
    s = re.sub(
        r"^(?:请问一下|请问|想问一下|想问问|大家觉得|帮我看看|帮我根据[：:]?|有谁知道|想请教一下|到底|究竟)",
        "",
        text,
    ).strip()
    for src, dst in (
        ("值不值得购买呢", "值得买吗"),
        ("值不值得入手呢", "值得买吗"),
        ("值不值得买呢", "值得买吗"),
        ("应该怎么选择呢", "怎么选"),
        ("应该怎么选呢", "怎么选"),
        ("该怎么挑选", "怎么选"),
        ("有什么需要注意的", "注意啥"),
        ("有哪些避坑要点", "怎么避坑"),
        ("到底好不好用呢", "好用吗"),
        ("好不好用呢", "好用吗"),
        ("怎么样呢", "咋样"),
        ("是不是真的", "真的吗"),
    ):
        s = s.replace(src, dst)
    s = re.sub(r"(?:到底|究竟|真的|其实|平时|日常)(?=.{8,})", "", s)
    if 0 < len(s) <= 20:
        return s

    # 按逗号/分号/冒号拆分，优先选取含核心疑问的分句
    clauses = [c.strip() for c in re.split(r"[，,；;：:。！!]+", s) if c.strip()]
    if len(clauses) > 1:
        q_clauses = [
            c for c in clauses
            if (c.endswith(("？", "?")) or re.search(r"吗|怎么|咋|哪|能|值|坑|啥|为什么|为啥", c)) and 6 <= len(c) <= 20
        ]
        if q_clauses:
            picked = q_clauses[-1]
            if is_q and not picked.endswith(("？", "?")):
                if len(picked) <= 19:
                    picked = picked.rstrip("，,、。！!") + "？"
            return picked[:20]
        # 尝试拼接最后两个短分句
        tail_join = f"{clauses[-2]}，{clauses[-1]}"
        if 6 <= len(tail_join) <= 20:
            return tail_join

    if is_q:
        core = s.rstrip("？?，,、：:；;。！! ")[:19].rstrip("，,、：:；;。！! ")
        return (core + "？") if core else "怎么选更合适？"
    return s[:20].rstrip("，,、：:；; ")


def comparison_names(reference: str, script_type: str) -> list[str]:
    if script_type not in ("framework_1", "framework_4"):
        return []
    names = {}
    for match in re.finditer(
        r"(?m)^[ \t]*(?:\d+[.、)]\s*\*\*([^*\n]+)\*\*|(?:产品名称|产品全称|型号)[：:]([^，,。；;\n]+))",
        reference or "",
    ):
        for name in re.split(r"\s+/\s+|、", match[1] or match[2]):
            cleaned = name.strip()
            if cleaned:
                names[_compact(cleaned)] = cleaned
    if "【对比产品参考资料】" in (reference or "") and len(names) == 1:
        main, comparison = reference.split("【对比产品参考资料】", 1)
        if comparison_names(main, script_type) and comparison_names(comparison, script_type):
            raise ValueError("竞品与主推产品重复，请重新匹配或调整竞品资料")
    return list(names.values())


def _mentioned(name: str, compact_text: str) -> bool:
    base = re.sub(r"[（(][^()（）]{1,18}[）)]$", "", name, flags=re.I).strip()
    if not base:
        return False
    if _compact(base) in compact_text:
        return True
    # 兼容口播中使用“品牌 + 核心产品短名”（去掉固体饮料/移动电源等尾部品类后缀）
    short = re.sub(r"(?:复合)?(?:益生菌)?(?:固体饮料|粉剂|营养粉|移动电源|充电宝)$", "", base).strip()
    if len(_compact(short)) >= 3 and _compact(short) in compact_text:
        return True
    tokens = [t.strip() for t in base.split() if len(_compact(t)) >= 2]
    if len(tokens) >= 2 and all(_compact(t) in compact_text for t in tokens[:2]):
        return True
    return False


def extract_raw_sections(text: str) -> tuple[str, str, str, str]:
    """宽容提取（标题, 发布文案, #话题串, 脚本正文），兼容加粗栏目名与多行话题。"""
    cleaned = re.sub(r"(?m)^[ \t]*[*#]+[ \t]*(标题|发布文案与话题|脚本正文)[：:][*]*", r"\1：", (text or "").strip())
    parts = re.fullmatch(
        r"\s*标题[：:]\s*(.*?)\s*发布文案与话题[：:]\s*(.*?)\s*脚本正文[：:]\s*(.+)",
        cleaned,
        re.S,
    )
    if not parts:
        body_only = re.search(r"脚本正文[：:]\s*(.+)", cleaned, re.S)
        if not body_only or not body_only.group(1).strip():
            raise ValueError("请完整输出标题、发布文案与话题、脚本正文三个栏目")
        header_chunk = cleaned[: body_only.start()]
        t_match = re.search(r"标题[：:]\s*([^\n]+)", header_chunk)
        title_raw = t_match.group(1).strip() if t_match else ""
        h_idx = header_chunk.find("#")
        tags = "".join(header_chunk[h_idx:].split()) if h_idx != -1 else ""
        return title_raw, title_raw, tags, body_only.group(1).strip()

    title_raw, copy_and_tags, body_raw = parts.groups()
    body = body_raw.strip()
    if not body:
        raise ValueError("脚本正文不能为空")

    hash_idx = copy_and_tags.find("#")
    if hash_idx != -1:
        copy_part = copy_and_tags[:hash_idx].strip()
        tags = "".join(copy_and_tags[hash_idx:].split())
    else:
        copy_part = copy_and_tags.strip()
        tags = ""
    copy_lines = [ln.strip() for ln in copy_part.splitlines() if ln.strip()]
    copy_raw = copy_lines[0] if copy_lines else ""
    return title_raw.strip(), copy_raw.strip(), tags, body


def needs_llm_headline_shrink(text: str, question: str) -> str:
    """若原问及模型输出的标题/文案全部超过 20 字，返回待大模型轻量浓缩的原句；否则返回空串。"""
    clean_q = clean_headline_candidate(question)
    if 0 < len(clean_q) <= 20:
        return ""
    try:
        title_raw, copy_raw, _, _ = extract_raw_sections(text)
    except ValueError:
        return clean_q if len(clean_q) > 20 else ""
    for cand in (title_raw, copy_raw):
        c = clean_headline_candidate(cand)
        if 0 < len(c) <= 20:
            return ""
    return clean_q or clean_headline_candidate(title_raw) or clean_headline_candidate(copy_raw)


def check_revision_needed(body: str, names: list[str], script_type: str, lo: int, hi: int) -> str:
    """仅在确实漏掉对比产品名称或字数严重偏离目标区间时返回单次修补提示，避免无意义强制二次重写。"""
    reasons: list[str] = []
    spoken = _compact(body)
    if script_type in ("framework_1", "framework_4") and names:
        missing = [name for name in names if not _mentioned(name, spoken)]
        if missing:
            reasons.append("正文漏掉了以下对比产品，请明确点名并做实质对比：" + "、".join(missing) + "。")
    size = len("".join(body.split()))
    if size < int(lo * 0.78):
        goal = (lo + hi) // 2
        reasons.append(f"当前正文字数仅{size}字明显偏短，请展开具体生活场景与细节补充至约{goal}字（目标{lo}～{hi}字）。")
    elif size > int(hi * 1.28):
        goal = (lo + hi) // 2
        reasons.append(f"当前正文字数达{size}字明显超长，请删去冗余铺垫精简至约{goal}字（目标{lo}～{hi}字）。")
    return " ".join(reasons)


def finalize_script(
    text: str,
    question: str,
    names: list[str],
    script_type: str = "",
    *,
    shrunk_headline: str = "",
) -> str:
    """输出标准三栏成稿：标题与发布文案逐字一致且≤20字，话题紧排无空格，不产出 warnings 字段。"""
    title_raw, copy_raw, tags, body = extract_raw_sections(text)
    clean_q = clean_headline_candidate(question)
    clean_shrunk = clean_headline_candidate(shrunk_headline)
    clean_title = clean_headline_candidate(title_raw)
    clean_copy = clean_headline_candidate(copy_raw)

    headline = next(
        (v for v in (clean_q, clean_shrunk, clean_title, clean_copy) if 0 < len(v) <= 20),
        "",
    )
    if not headline:
        headline = compress_headline_to_20(clean_q or clean_title or clean_copy)

    clean_tags = "".join(tags.split())
    if not clean_tags.startswith("#"):
        clean_tags = "#选购攻略#实用干货#好物测评"

    return f"标题：\n{headline}\n\n发布文案与话题：\n{headline}\n{clean_tags}\n\n脚本正文：\n{body}"
