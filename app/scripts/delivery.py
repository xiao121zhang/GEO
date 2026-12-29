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


_BROKEN_HEADLINE_TAIL_RE = re.compile(
    r"(?:怎么|值不|好不|能不|是不|有什|有哪|到底|究竟|和|与|跟|或|及|对比|还是)[？?]?$"
)


def is_complete_headline(text: str) -> bool:
    """判断标题长度是否 ≤20 且未在疑问词、连词或半截型号处断句。"""
    c = clean_headline_candidate(text)
    if not (0 < len(c) <= 20):
        return False
    if _BROKEN_HEADLINE_TAIL_RE.search(c):
        return False
    return True


def _safe_trim_prefix(text: str, budget: int) -> str:
    """在不超过 budget 字符的前提下裁剪前缀，绝不把连续英文/数字型号从中间切断，并清理末尾悬空连词或半截疑问词。"""
    if budget <= 0 or not text:
        return ""
    if len(text) <= budget:
        out = text
    else:
        cut = budget
        # 若切点正好落在连续 ASCII 字母/数字内部，回退到该英文/数字词块起始处
        if cut < len(text) and text[cut - 1].isascii() and text[cut - 1].isalnum() and text[cut].isascii() and text[cut].isalnum():
            while cut > 0 and text[cut - 1].isascii() and text[cut - 1].isalnum():
                cut -= 1
        out = text[:cut]
    out = out.rstrip("？?，,、：:；;。！!+-/ ")
    out = re.sub(r"(?:怎么|值不|好不|能不|是不|有什|有哪|和|与|跟|或|对比|还是|的)$", "", out).rstrip("，,、：:；; ")
    return out


def compress_headline_to_20(raw: str) -> str:
    """将超出 20 字的原问或标题做语义保真精简，确保长度严格落在 1～20 字之间，绝不断词残字、绝不抛异常。"""
    text = clean_headline_candidate(raw)
    if not text:
        return "选购避坑实用指南"
    if len(text) <= 20 and not _BROKEN_HEADLINE_TAIL_RE.search(text):
        return text

    is_q = text.endswith(("？", "?")) or bool(re.search(r"吗|怎么|咋|哪|能|值|啥|为什么|为啥|还是", text))
    # 若上游初稿已出现半截疑问词（如“怎么？”“值不？”），先补全语义再精简
    text = re.sub(r"怎么[？?]?$", "怎么选？", text)
    text = re.sub(r"值不[？?]?$", "值得买吗？", text)
    text = re.sub(r"好不[？?]?$", "好用吗？", text)
    s = re.sub(
        r"^(?:请问一下|请问|想问一下|想问问|大家觉得|帮我看看|帮我根据[：:]?|有谁知道|想请教一下|到底|究竟)",
        "",
        text,
    ).strip()
    s = re.sub(r"[？?，,。！!\s]*(?:这个|这篇|上述)?选题写[^\n]*$", "", s).strip()
    if is_q and s and not s.endswith(("？", "?")):
        s += "？"

    for src, dst in (
        ("值不值得购买呢", "值得买吗"),
        ("值不值得入手呢", "值得买吗"),
        ("值不值得买呢", "值得买吗"),
        ("值不值得买", "值得买吗"),
        ("应该怎么选择呢", "怎么选"),
        ("应该怎么选呢", "怎么选"),
        ("应该怎么选", "怎么选"),
        ("该怎么挑选", "怎么选"),
        ("怎么选择", "怎么选"),
        ("怎么挑选", "怎么选"),
        ("有什么需要注意的", "注意啥"),
        ("有哪些避坑要点", "怎么避坑"),
        ("到底好不好用呢", "好用吗"),
        ("好不好用呢", "好用吗"),
        ("有什么区别呢", "有啥区别"),
        ("有什么区别", "有啥区别"),
        ("怎么样呢", "咋样"),
        ("是不是真的", "真的吗"),
    ):
        s = s.replace(src, dst)
    s = re.sub(r"(?:到底|究竟|真的|其实|平时|日常)(?=.{8,})", "", s)
    if is_complete_headline(s):
        return s

    # 超长时优先压缩冗长英文机型后缀与中英双品牌前缀（如 Galaxy S26 Ultra -> S26U、万益蓝SHAPE100 -> 万益蓝、thinkplus灵迅 -> 灵迅）
    s_compact = re.sub(r"\bGalaxy\s*", "", s, flags=re.I)
    s_compact = re.sub(r"\s*Pro\s*Max\b", "PM", s_compact, flags=re.I)
    s_compact = re.sub(r"\s*Ultra\b", "U", s_compact, flags=re.I)
    s_compact = re.sub(r"([\u4e00-\u9fff]{3,})[A-Za-z]{2,}\d+[A-Za-z0-9-]*", r"\1", s_compact)
    s_compact = re.sub(r"^[A-Za-z][A-Za-z0-9-]{2,}\s*(?=[\u4e00-\u9fff]{2,})", "", s_compact)
    s_compact = re.sub(r"\s+", "", s_compact)
    if len(s_compact) > 20:
        s_compact = s_compact.replace("怎么选", "咋选").replace("有啥区别", "差在哪").replace("值得买吗", "能买吗")
    if is_complete_headline(s_compact):
        return s_compact
    if s_compact:
        s = s_compact

    # 按逗号/分号/冒号拆分，优先选取含核心疑问的完整分句
    clauses = [c.strip() for c in re.split(r"[，,；;：:。！!]+", s) if c.strip()]
    if len(clauses) > 1:
        q_clauses = [
            c for c in clauses
            if (c.endswith(("？", "?")) or re.search(r"吗|怎么|咋|哪|能|值|坑|啥|为什么|为啥|还是", c)) and 6 <= len(c) <= 20
        ]
        if q_clauses:
            picked = q_clauses[-1]
            if is_q and not picked.endswith(("？", "?")) and len(picked) <= 19:
                picked = picked.rstrip("，,、。！!") + "？"
            if is_complete_headline(picked):
                return picked
        tail_join = f"{clauses[-2]}，{clauses[-1]}"
        if is_complete_headline(tail_join):
            return tail_join

    # 最终词边界安全收敛：保留完整疑问尾词（如“咋选？”“吗？”），绝不切出“三星S2？”或“怎么？”
    body_no_q = s.rstrip("？?，,、：:；;。！! ")
    for q_tail in ("咋选", "怎么选", "能买吗", "好用吗", "差在哪", "选哪个", "吗", "呢"):
        if body_no_q.endswith(q_tail):
            stem = body_no_q[: -len(q_tail)]
            trimmed_stem = _safe_trim_prefix(stem, 19 - len(q_tail))
            if len(trimmed_stem) >= 4:
                return f"{trimmed_stem}{q_tail}？"

    if is_q:
        core = _safe_trim_prefix(body_no_q, 19)
        return (core + "？") if len(core) >= 4 else "怎么选更合适？"
    core = _safe_trim_prefix(body_no_q, 20)
    return core if len(core) >= 4 else "选购避坑实用指南"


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
    """跨品类通用产品点名匹配：不依赖写死行业后缀，兼容全称、空格分词的品牌+型号，以及长中文名的核心前缀简称。"""
    base = re.sub(r"[（(][^()（）]{1,18}[）)]$", "", name, flags=re.I).strip()
    compact_base = _compact(base)
    if not compact_base:
        return False
    if compact_base in compact_text:
        return True
    tokens = [_compact(t) for t in base.split() if len(_compact(t)) >= 2]
    if len(tokens) >= 2:
        if tokens[0] in compact_text and (tokens[1] in compact_text or (len(tokens[1]) >= 4 and tokens[1][:2] in compact_text)):
            return True
    if len(compact_base) >= 6 and compact_base[:5] in compact_text:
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
    """若原问及模型输出的标题/文案均未产出 ≤20 字的完整无残字标题，返回待大模型轻量浓缩的原句；否则返回空串。"""
    clean_q = clean_headline_candidate(question)
    if is_complete_headline(clean_q):
        return ""
    try:
        title_raw, copy_raw, _, _ = extract_raw_sections(text)
    except ValueError:
        return clean_q if len(clean_q) > 20 else ""
    for cand in (title_raw, copy_raw):
        if is_complete_headline(cand):
            return ""
    return clean_q or clean_headline_candidate(title_raw) or clean_headline_candidate(copy_raw)


def check_revision_needed(body: str, names: list[str], script_type: str, lo: int, hi: int) -> str:
    """仅在确实漏掉对比产品名称或正文严重残缺（不足下限一半）时触发单次修补，不再因字数常规浮动强制二次整篇重写。"""
    reasons: list[str] = []
    spoken = _compact(body)
    if script_type in ("framework_1", "framework_4") and names:
        missing = [name for name in names if not _mentioned(name, spoken)]
        if missing:
            reasons.append("正文漏掉了以下对比产品，请明确点名并做实质对比：" + "、".join(missing) + "。")
    size = len("".join(body.split()))
    if size < int(lo * 0.50):
        goal = (lo + hi) // 2
        reasons.append(f"当前正文字数仅{size}字严重残缺，请展开具体生活场景与体验补充至约{goal}字（目标{lo}～{hi}字）。")
    return " ".join(reasons)


def finalize_script(
    text: str,
    question: str,
    names: list[str],
    script_type: str = "",
    *,
    shrunk_headline: str = "",
) -> str:
    """输出标准三栏成稿：标题与发布文案逐字一致、≤20字且无断词残字，话题紧排无空格。"""
    title_raw, copy_raw, tags, body = extract_raw_sections(text)
    clean_q = clean_headline_candidate(question)
    clean_shrunk = clean_headline_candidate(shrunk_headline)
    clean_title = clean_headline_candidate(title_raw)
    clean_copy = clean_headline_candidate(copy_raw)

    headline = next(
        (v for v in (clean_q, clean_shrunk, clean_title, clean_copy) if is_complete_headline(v)),
        "",
    )
    if not headline:
        headline = compress_headline_to_20(clean_q or clean_title or clean_copy)

    clean_tags = "".join(tags.split())
    if not clean_tags.startswith("#"):
        clean_tags = "#选购攻略#实用干货#好物测评"

    return f"标题：\n{headline}\n\n发布文案与话题：\n{headline}\n{clean_tags}\n\n脚本正文：\n{body}"
