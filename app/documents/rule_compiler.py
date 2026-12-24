"""规则文档结构化编译模块（Rule Compilation）：
将上传的 PDF/Word/Excel/Markdown 规则文档经 LLM 一次性提取为原子规则清单，
附带原文依据（source_text）、保真度校验、R001 唯一编号、磁盘缓存与超时降级。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, NamedTuple

import config
from app.core.llm_client import request_audit_json
from app.core.call_log import call_batch
from app.core.runtime import atomic_write_text, log_ref

logger = logging.getLogger(__name__)

RULE_COMPILER_VERSION = 6
RULE_COMPILE_TIMEOUT_SEC = 45.0
MIN_COMPILE_CHARS = 180
MAX_SINGLE_CHUNK_CHARS = 15000
MAX_TOTAL_COMPILE_CHARS = 80000

VALID_LEVELS = ("veto", "core", "bonus")
VALID_STAGES = ("both", "script", "video")

_ADVISORY_RE = re.compile(r"建议|推荐|优先|鼓励|酌情|可选|尽量|可以")
_MANDATORY_RE = re.compile(r"必须|严禁|不得|禁止|强制|一票否决|否则不符合|务必|须通过|须在")
_ZERO_WEIGHT_PITFALL_RE = re.compile(r"不优化$|无效避坑项|0\s*权重|不为收录优化|不用为了收录优化")
_OPS_RULE_RE = re.compile(
    r"账号资质|企业蓝\s*V|更新频率|垂直匹配度|历史内容质量|内容发布时间|跨平台.*一致|合集.*聚类|评论区回复|发布描述文案"
)
_VIDEO_ONLY_STAGE_RE = re.compile(
    r"结构呈现形式|非纯口播|数字卡片|大字卡片|高亮弹窗|画面信息强化"
)
_SCRIPT_UNCONTROLLABLE_RE = re.compile(
    r"原创门槛|原创度|跨平台(?:信息)?一致|账号垂直|账号资质|企业蓝V|历史内容质量|内容发布时间|账号更新频率|评论区|评论信息补充|SRT字幕|字幕基准度|合集/?主题聚类"
)
_SCRIPT_TARGET_OVERLAP_RE = re.compile(r"关键词精准度|关键词与用户(?:真实)?提问.*重合度|提问词变体")
_VIDEO_OUT_OF_SCOPE_RE = re.compile(
    r"原创门槛|原创度|跨平台(?:信息)?一致|账号垂直|账号资质|企业蓝V|历史内容质量"
    r"|内容发布时间|账号更新频率|评论区|评论信息补充|合集/?主题聚类|描述结构完整度|描述文案"
)
_VIDEO_TITLE_ONLY_RE = re.compile(r"标题|疑问式标题")


class StageRulesBundle(NamedTuple):
    payload: list[dict[str, str]]
    required_ids: list[str]
    bonus_ids: list[str]
    skipped_rules: list[dict[str, str]]
_NUM_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*(?:%|％|秒|s|分钟|小时|天|个月|年|个|条|次|倍|亿|万|W|w|kW|dB|Hz|mAh|GB|TB|mm|cm|L|升|级|CFU|cfu|g|kg|克|千克|mg|袋|盒|瓶|ml|mL|元|字|分)"
)
_TABLE_OR_LIST_RULE_LINE_RE = re.compile(r"^(?:\|[^|\n]+\|[^|\n]+\||\d+[、.．]\s*\S|[-*•]\s*\S|#{3,4}\s+\S|\*\*[^*\n]{2,20}\*\*[：:])")
_NOISE_CANDIDATE_RE = re.compile(r"权重核算|待办|修订记录|changelog|universal_rules|维度\s*\||变量名称\s*\||序号\s*\|")
_CRITICAL_RULE_KEYWORDS = ("合规", "信源", "结论前置", "大字卡片", "字幕")

RULE_COMPILE_SYSTEM_PROMPT = (
    "你是一位资深的规则文档编译专家。你的任务是将用户上传的 GEO 规则文档（可能混杂背景介绍、权重公式、"
    "历史修订记录、待办备注、案例话术）编译为干净、准确、可直接执行的原子规则清单 JSON。\n"
    "【核心提取原则（必须严格遵守）】\n"
    "1. 只提取脚本与视频成片可直接核查的生效执行规则，彻底剔除以下内容（不要输出）：\n"
    "   - 背景说明、算分权重公式、历史修订日志、待办冲突备注、示例话术；\n"
    "   - 所有「0 权重无效避坑项 / 不优化项」（如封面不优化、背景音乐不优化、主播颜值不优化、AI数字人不优化、视频时长不优化、播放量不优化等）；\n"
    "   - 所有账号/发布/运营侧规则（如企业蓝V/账号资质、账号更新频率、账号垂直匹配度、历史内容质量、发布时间、跨平台一致性、合集/主题聚类、评论区回复、发布描述文案、账号原创度百分比等单条脚本/视频无法观测的项）。\n"
    "1.5 同类/同义规则必须合并去重：凡是描述同一核查维度的「门槛条款」与「评分/进阶条款」、或前文主规则与后文《实操检查清单》中的重复项"
    "（例如「最低信源门槛」与「独立第三方信源数量」、「关键词精准度」与「关键词变体覆盖」、「标题句式匹配度」与「疑问式标题优先」、「结论前置性」与「前15秒结论句检查」、「画面信息强化」与「关键数据大字卡片」），"
    "**必须合并为 1 条信息最完整的原子规则**（在 requirement 与 pass_criteria 中同时写清最低门槛与理想/满分标准，level 取较高等级），严禁拆成多条类同规则重复输出。\n"
    "2. 忠于原文语气，严禁擅自升级规则强度：若原文写「建议 / 优先 / 鼓励 / 可」，提取后的 requirement 与 pass_criteria "
    "必须保留建议性语气，严禁擅自改写成「必须 / 严禁 / 不得 / 否则不符合」，也严禁将建议项标为 level='veto'。\n"
    "3. 保真关键硬指标：原文中的所有数字门槛（如前15秒、≥2个信源、3个月内、数值配比等）、单位、否定词（不得/严禁/不能）"
    "和必须声明的合规原话必须完整保留，不得过度概括丢失。\n"
    "4. 混合规则拆分：若一条规则同时包含「脚本文本/口播」要求和「成片画面/字幕呈现」要求，必须拆分为两条独立的原子规则，"
    "分别标记 stage='script'（或 'both'）与 stage='video'。\n"
    "5. 准确标记 stage（适用阶段，仅允许以下 3 种）：\n"
    "   - 'both'：脚本与视频成片都可直接核查的内容规则（如合规红线、开头前15秒给结论、数据化程度、第三方信源、结构化信息门槛、标题要求等）；\n"
    "   - 'script'：仅在脚本阶段核查的规则；\n"
    "   - 'video'：仅在视频成片画面/字幕/音画阶段核查的规则（如大字卡片、高亮弹窗、字幕高亮/同步、镜头展示，以及要求「对比表格 / 数字卡片 / 画面分点 / 非纯口播」的视觉呈现类规则如「结构呈现形式」）。\n"
    "6. 准确标记 level（优先级）：'veto'（明确为一票否决或合规红线）、'core'（核心必检规则）、'bonus'（加分项/建议优化项）。\n"
    "7. 原文锚定：每条规则必须填 source_text，原样摘录输入文档中对应的核心原句（15～120字），不得编造。\n"
    "【严格输出 JSON 格式】\n"
    "只返回一个合法 JSON 对象：\n"
    "{\n"
    '  "rules": [\n'
    "    {\n"
    '      "name": "简洁规则名称",\n'
    '      "level": "veto | core | bonus",\n'
    '      "stage": "both | script | video",\n'
    '      "requirement": "完整具体的执行要求（保留全部数字门槛、单位与否定词，语气与原文一致）",\n'
    '      "pass_criteria": "一句话明确合格与不合格的判定边界",\n'
    '      "source_text": "原样摘录自输入文档的对应原文片段"\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "格式要求：rules 为非空数组；JSON 字符串内引号请用中文「」或“”，避免未转义英文双引号。"
)


def _rule_cache_dir() -> Path:
    d = config.DATA_DIR / "rule_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[\s|*_`>#\-—–，。；：、,.!！?？（）()「」“”\"'【】\[\]]+", "", str(text or "")).lower()


def _validate_compiled_rules(obj: dict[str, Any], raw_markdown: str) -> list[str]:
    """除 JSON 结构校验外，增加原文锚定、防建议擅自变强制、数字/否定词保真校验。"""
    issues: list[str] = []
    rules = obj.get("rules")
    if not isinstance(rules, list) or not rules:
        return ["rules 必须为非空数组"]

    norm_doc = _normalize_for_match(raw_markdown)
    escalation_errors: list[str] = []
    negation_errors: list[str] = []
    numeric_errors: list[str] = []

    # 完整性检测：1) 统计非噪音规则条目行，提取比例明显偏低时拦截；2) 高信号核心词防单条漏提
    candidate_lines = [
        ln.strip()
        for ln in raw_markdown.splitlines()
        if _TABLE_OR_LIST_RULE_LINE_RE.match(ln.strip())
        and not re.match(r"^\|[\s\-:|]+\|$", ln.strip())
        and not _NOISE_CANDIDATE_RE.search(ln.strip())
        and not _ZERO_WEIGHT_PITFALL_RE.search(ln.strip())
    ]
    # 上限封顶为 12：防止文档含重复检查清单/多行子条目时误把正常去重后的 15~24 条干净规则判成漏提
    min_expected = min(12, max(2, int(len(candidate_lines) * 0.4)))
    if len(candidate_lines) >= 4 and len(rules) < min_expected:
        issues.append(
            f"原文档包含约 {len(candidate_lines)} 条候选规则，但仅提取出 {len(rules)} 条（低于阈值 {min_expected} 条），疑似遗漏规则，请补全全部生效规则"
        )

    combined_extracted = " ".join(
        f"{r.get('name', '')} {r.get('requirement', '')} {r.get('source_text', '')}"
        for r in rules
        if isinstance(r, dict)
    )
    missing_kw = [
        kw
        for kw in _CRITICAL_RULE_KEYWORDS
        if any(kw in ln for ln in candidate_lines) and kw not in combined_extracted
    ]
    if missing_kw:
        issues.append(f"原文档规则条目中包含关键主题 {', '.join(missing_kw)}，但提取结果未覆盖，请补全对应规则")

    for idx, r in enumerate(rules):
        if not isinstance(r, dict):
            issues.append(f"rules[{idx}] 必须是对象")
            continue
        name = str(r.get("name") or "").strip()
        level = str(r.get("level") or "").strip().lower()
        stage = str(r.get("stage") or "").strip().lower()
        req = str(r.get("requirement") or "").strip()
        crit = str(r.get("pass_criteria") or "").strip()
        src = str(r.get("source_text") or "").strip()

        if not name:
            issues.append(f"rules[{idx}].name 不能为空")
        if level not in VALID_LEVELS:
            issues.append(f"rules[{idx}].level 必须是 veto/core/bonus 之一")
        if stage not in VALID_STAGES:
            issues.append(f"rules[{idx}].stage 必须是 both/script/video 之一")
        if not req:
            issues.append(f"rules[{idx}].requirement 不能为空")
        if not crit:
            issues.append(f"rules[{idx}].pass_criteria 不能为空")
        if not src:
            issues.append(f"rules[{idx}].source_text 不能为空，必须摘录原文片段")
            continue

        # 1. 防“弱规则强硬化”：原文仅含建议词且不含强制词时，禁止升格为 veto 或在 requirement/pass_criteria 中改写成强制词
        if _ADVISORY_RE.search(src) and not _MANDATORY_RE.search(src):
            if level == "veto" or _MANDATORY_RE.search(req) or _MANDATORY_RE.search(crit):
                escalation_errors.append(
                    f"rules[{idx}]({name}) 原文为建议性语气「{src[:40]}」，不得在 level/requirement/pass_criteria 中擅自升级为强制要求"
                )

        # 2. 否定红线保真：原文含强否定词（严禁/不得/禁止）时，requirement 不能漏掉否定约束
        if re.search(r"严禁|不得|禁止", src) and not re.search(r"严禁|不得|禁止|不能|不可|勿|无|不", req + crit):
            negation_errors.append(f"rules[{idx}]({name}) 原文含否定红线，requirement 漏掉了否定约束")

        # 3. 数字与单位门槛保真：source_text 中的带单位数值门槛必须在 requirement/pass_criteria 中保留
        src_nums = [re.sub(r"\s+", "", m).replace("％", "%").lower() for m in _NUM_UNIT_RE.findall(src)]
        if src_nums:
            target_norm = re.sub(r"\s+", "", (req + " " + crit)).replace("％", "%").lower()
            missing_nums = []
            for token in dict.fromkeys(src_nums):
                num_only = re.match(r"^\d+(?:\.\d+)?", token).group(0)
                if token not in target_norm and num_only not in target_norm:
                    missing_nums.append(token)
            if missing_nums:
                numeric_errors.append(
                    f"rules[{idx}]({name}) 丢失或改写了原文数字门槛 {', '.join(missing_nums)}"
                )

        # 4. 轻量原文锚定检查（仅当原文片段足够长且完全不沾边时提示）
        norm_src = _normalize_for_match(src)
        if len(norm_src) >= 12 and norm_doc and norm_src[:10] not in norm_doc and norm_src[-10:] not in norm_doc:
            # 允许跨单元格拼接导致的小差异：抽查中间 8 字符片段
            mid = norm_src[len(norm_src) // 3 : len(norm_src) // 3 + 8]
            if mid and mid not in norm_doc:
                issues.append(f"rules[{idx}]({name}) 的 source_text 疑似非原文摘录，请直接原样摘录原文")

    issues.extend(escalation_errors[:4])
    issues.extend(negation_errors[:4])
    issues.extend(numeric_errors[:4])
    return issues


def _normalize_compiled_rules(raw_rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """标准化并由程序自动分配 R001、R002... 唯一规则编号；剔除 0 权重无效项与运营侧项，并合并同义重复项。"""
    normalized: list[dict[str, Any]] = []
    seen_name_idx: dict[tuple[str, str], int] = {}
    for r in raw_rules:
        name = str(r.get("name") or "").strip()
        req = str(r.get("requirement") or "").strip()
        crit = str(r.get("pass_criteria") or "").strip()
        src = str(r.get("source_text") or "").strip()
        stage = str(r.get("stage") or "both").strip().lower()
        # 过滤 0 权重无效避坑/不优化说明项，以及账号/发布/运营侧项
        if stage == "ops" or _ZERO_WEIGHT_PITFALL_RE.search(name) or _ZERO_WEIGHT_PITFALL_RE.search(req):
            continue
        if _OPS_RULE_RE.search(name):
            continue
        if stage not in VALID_STAGES:
            stage = "both"
        stage = _resolve_effective_stage(stage, name, req)
        level = str(r.get("level") or "core").strip().lower()
        if level not in VALID_LEVELS:
            level = "core"
        # 确定性兜底：若原文仅建议性且无强制词，绝不允许标成 veto
        if level == "veto" and src and _ADVISORY_RE.search(src) and not _MANDATORY_RE.search(src):
            level = "bonus"

        # 同阶段同名归一化去重（保留较高等级并合并要求）
        dedup_key = (stage, _normalize_for_match(name))
        if dedup_key[1] and dedup_key in seen_name_idx:
            existing = normalized[seen_name_idx[dedup_key]]
            if _LEVEL_ORDER.get(level, 1) < _LEVEL_ORDER.get(existing["level"], 1):
                existing["level"] = level
            if req and req not in existing["requirement"]:
                existing["requirement"] = f"{existing['requirement']}；{req}".strip("；")
            if crit and crit not in existing["pass_criteria"]:
                existing["pass_criteria"] = f"{existing['pass_criteria']}；{crit}".strip("；")
            continue

        idx = len(normalized) + 1
        seen_name_idx[dedup_key] = len(normalized)
        normalized.append(
            {
                "id": f"R{idx:03d}",
                "name": name or f"规则 {idx}",
                "level": level,
                "stage": stage,
                "requirement": req,
                "pass_criteria": crit,
                "source_text": src,
            }
        )
    return normalized


def _split_rule_chunks(text: str, max_chunk_chars: int = MAX_SINGLE_CHUNK_CHARS) -> list[str]:
    """按段落/章节边界将超长规则文档切分为不超过 max_chunk_chars 的分块，避免后半部分规则被截断丢弃。"""
    if len(text) <= max_chunk_chars:
        return [text]
    paragraphs = re.split(r"\n{2,}", text)
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for para in paragraphs:
        p = para.strip()
        if not p:
            continue
        if len(p) > max_chunk_chars:
            # 单段超长时按行切分
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_len = [], 0
            line_buf: list[str] = []
            line_len = 0
            for ln in p.splitlines():
                if line_len + len(ln) + 1 > max_chunk_chars and line_buf:
                    chunks.append("\n".join(line_buf))
                    line_buf, line_len = [], 0
                line_buf.append(ln)
                line_len += len(ln) + 1
            if line_buf:
                chunks.append("\n".join(line_buf))
            continue
        if buf_len + len(p) + 2 > max_chunk_chars and buf:
            chunks.append("\n\n".join(buf))
            buf, buf_len = [], 0
        buf.append(p)
        buf_len += len(p) + 2
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks or [text[:max_chunk_chars]]


def _merge_chunk_rules(chunks_rules: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """合并多分块提取出的规则并去重，重新顺序分配全局 R001..Rnnn 编号。"""
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for batch in chunks_rules:
        for r in batch:
            sig = (_normalize_for_match(r.get("name", "")), _normalize_for_match(r.get("source_text", ""))[:36])
            if sig in seen:
                continue
            seen.add(sig)
            merged.append(r)
    return _normalize_compiled_rules(merged)


async def compile_rules_async(
    markdown_text: str,
    *,
    filename: str = "",
    source_truncated: bool = False,
    timeout_sec: float = RULE_COMPILE_TIMEOUT_SEC,
) -> dict[str, Any]:
    """将解析后的规则文档编译为结构化规则对象（支持超长文档自动分块并发提取合并）。"""
    raw = (markdown_text or "").strip()
    file_id = log_ref(filename)
    logger.info("规则编译开始: file_id=%s chars=%d truncated=%s", file_id, len(raw), source_truncated)
    if len(raw) < MIN_COMPILE_CHARS:
        logger.info("规则编译完成: file_id=%s status=skipped", file_id)
        return {
            "version": RULE_COMPILER_VERSION,
            "status": "skipped",
            "truncated": bool(source_truncated),
            "model": "",
            "error": "规则文本较短，直接使用原文",
            "rules": [],
        }

    is_truncated = bool(source_truncated) or len(raw) > MAX_TOTAL_COMPILE_CHARS
    compile_text = raw[:MAX_TOTAL_COMPILE_CHARS]

    # 1. 磁盘编译缓存（包含编译器版本 + 首选模型标识 + 截断标记 + 原文，切模型不串缓存）
    text_chain = config.get_model_chain("text")
    primary_model = f"{text_chain[0]['provider']}:{text_chain[0]['model']}" if text_chain else "none"
    cache_hash = hashlib.sha256(
        f"v{RULE_COMPILER_VERSION}|{primary_model}|trunc={int(is_truncated)}\n{RULE_COMPILE_SYSTEM_PROMPT}\n{compile_text}".encode("utf-8")
    ).hexdigest()[:24]
    cache_file = _rule_cache_dir() / f"compiled-{cache_hash}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                cached.get("version") == RULE_COMPILER_VERSION
                and cached.get("status") in ("ok", "partial")
                and cached.get("rules")
            ):
                logger.info(
                    "规则编译命中缓存: file=%s model=%s cache_key=%s rules=%d",
                    file_id,
                    cached.get("model", ""),
                    cache_hash,
                    len(cached["rules"]),
                )
                return cached
        except Exception:
            logger.exception("规则缓存读取失败，将重新编译: file_id=%s", file_id)

    started = time.perf_counter()
    chunks = _split_rule_chunks(compile_text, MAX_SINGLE_CHUNK_CHARS)
    chunk_sem = asyncio.Semaphore(3)

    async def _compile_chunk(idx: int, chunk_text: str) -> tuple[list[dict[str, Any]], str]:
        label = f"{filename or '未命名规则'}（第 {idx + 1}/{len(chunks)} 段）" if len(chunks) > 1 else (filename or "未命名规则")
        user_payload = f"【规则文档：{label}】\n\n{chunk_text}"
        async with chunk_sem:
            compiled_obj, model_used = await request_audit_json(
                [
                    {"role": "system", "content": RULE_COMPILE_SYSTEM_PROMPT},
                    {"role": "user", "content": user_payload},
                ],
                validate=lambda obj: _validate_compiled_rules(obj, chunk_text),
                task_type="text",
                long_context=True,
                max_repair_rounds=2,
                trace_name=f"rule_compile_c{idx + 1}",
            )
        return _normalize_compiled_rules(compiled_obj.get("rules") or []), model_used

    try:
        total_timeout = timeout_sec * (1.8 if len(chunks) > 1 else 1.0)
        with call_batch("rule_compile", size=len(chunks), model=primary_model):
            chunk_results = await asyncio.wait_for(
                asyncio.gather(*(_compile_chunk(i, ch) for i, ch in enumerate(chunks))),
                timeout=total_timeout,
            )
        rules = _merge_chunk_rules([r for r, _ in chunk_results])
        model_used = chunk_results[0][1] if chunk_results else ""
        if not rules:
            raise ValueError("未提取到有效规则")
        result = {
            "version": RULE_COMPILER_VERSION,
            "status": "partial" if is_truncated else "ok",
            "model": model_used,
            "error": f"文档超过 {MAX_TOTAL_COMPILE_CHARS} 字上限已截断，仅提取了前半部分规则" if is_truncated else "",
            "rules": rules,
        }
        used_models = {m for _, m in chunk_results if m}
        fallback_models = {f"{c['provider']}:{c['model']}" for c in text_chain[1:]}
        # 仅当未发生熔断降级（产出模型不在备选降级模型集中）时写入主模型磁盘缓存，避免降级结果永久污染主键
        if not (used_models & fallback_models):
            try:
                atomic_write_text(cache_file, json.dumps(result, ensure_ascii=False))
            except Exception:
                logger.exception("规则缓存写入失败: file_id=%s", file_id)
        else:
            logger.info(
                "规则编译使用降级模型，跳过主模型磁盘缓存写入: file=%s primary=%s used=%s",
                file_id,
                primary_model,
                ",".join(sorted(used_models)),
            )
        logger.info(
            "规则编译完成 (%dms): file=%s chunks=%d status=%s model=%s total=%d (veto=%d core=%d bonus=%d)",
            int((time.perf_counter() - started) * 1000),
            file_id,
            len(chunks),
            result["status"],
            model_used,
            len(rules),
            sum(1 for x in rules if x["level"] == "veto"),
            sum(1 for x in rules if x["level"] == "core"),
            sum(1 for x in rules if x["level"] == "bonus"),
        )
        return result
    except asyncio.TimeoutError:
        err_msg = f"规则提取超时（>{int(timeout_sec)}s），已自动回退使用原始规则文档"
        logger.exception("规则编译超时: file_id=%s chunks=%d timeout=%.1fs", file_id, len(chunks), total_timeout)
        logger.info("规则编译完成: file_id=%s status=failed fallback=raw", file_id)
        return {
            "version": RULE_COMPILER_VERSION,
            "status": "failed",
            "model": "",
            "error": err_msg,
            "rules": [],
        }
    except Exception as exc:
        err_msg = f"规则提取失败（{type(exc).__name__}），已自动回退使用原始规则文档"
        logger.exception("规则编译失败: file_id=%s chunks=%d", file_id, len(chunks))
        logger.info("规则编译完成: file_id=%s status=failed fallback=raw", file_id)
        return {
            "version": RULE_COMPILER_VERSION,
            "status": "failed",
            "model": "",
            "error": err_msg,
            "rules": [],
        }


_STAGE_LABEL = {"both": "脚本+视频", "script": "仅脚本", "video": "仅视频"}
_STAGE_LABEL_INV = {v: k for k, v in _STAGE_LABEL.items()}
_LEVEL_ORDER = {"veto": 0, "core": 1, "bonus": 2}
_LEVEL_LABEL = {"veto": "一票否决", "core": "核心规则", "bonus": "建议/加分"}
_LEVEL_LABEL_INV = {v: k for k, v in _LEVEL_LABEL.items()}
STRUCTURED_RULES_STORAGE_VERSION = 2

_LIST_RULE_FULL_RE = re.compile(
    r"^\s*(R\d{3})\s*[：:]\s*\[([^\]]+)\]\s*\[([^\]]+)\]\s*([^：:]+?)[：:]\s*(.+?)(?:（判定[：:](.*)）)?\s*$"
)
_LIST_RULE_STAGED_RE = re.compile(
    r"^\s*(R\d{3})\s*[：:]\s*\[([^\]]+)\]\s*([^：:\n]{1,40})[：:]\s*(.+)$"
)
_LIST_RULE_NAMED_RE = re.compile(r"^\s*(R\d{3})\s*[：:]\s*([^：:\n]{1,40})[：:]\s*(.+)$")
_LIST_RULE_SIMPLE_RE = re.compile(r"^\s*(R\d{3})\s*[：:]\s*(.+)$")


def serialize_structured_rules_for_db(blob: dict[str, Any] | list[str] | None) -> str | None:
    """保留编译规则的完整结构，兼容旧版纯文本列表读取。

    旧版只保存规则编号、阶段、名称和要求，重新读取后无法区分 veto/core/bonus，
    也会丢失判定依据和原文来源。新格式保存完整规则对象；传入旧版字符串列表时
    仍原样保存，确保历史接口和人工规则不被破坏。
    """
    if isinstance(blob, list):
        items = [str(x).strip() for x in blob if str(x).strip()]
        return json.dumps(items, ensure_ascii=False, indent=2) if items else None
    if not isinstance(blob, dict):
        return None
    if blob.get("status") not in ("ok", "partial"):
        return None
    rules = blob.get("rules")
    if not isinstance(rules, list) or not rules:
        return None

    normalized: list[dict[str, Any]] = []
    for idx, raw_rule in enumerate(rules, start=1):
        if not isinstance(raw_rule, dict):
            continue
        stage = str(raw_rule.get("stage") or "both").strip().lower()
        level = str(raw_rule.get("level") or "core").strip().lower()
        if stage not in {"both", "script", "video", "ops"}:
            stage = "both"
        if level not in _LEVEL_LABEL:
            level = "core"
        normalized.append(
            {
                "id": str(raw_rule.get("id") or f"R{idx:03d}").strip(),
                "name": str(raw_rule.get("name") or f"规则 {idx}").strip(),
                "level": level,
                "stage": stage,
                "requirement": str(raw_rule.get("requirement") or "").strip(),
                "pass_criteria": str(raw_rule.get("pass_criteria") or "").strip(),
                "source_text": str(raw_rule.get("source_text") or "").strip(),
            }
        )
    if not normalized:
        return None
    payload = {
        "storage_version": STRUCTURED_RULES_STORAGE_VERSION,
        "version": blob.get("version", RULE_COMPILER_VERSION),
        "status": blob.get("status"),
        "model": str(blob.get("model") or ""),
        "error": str(blob.get("error") or ""),
        "truncated": bool(blob.get("truncated")),
        "rules": normalized,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _parse_rule_list_items(items: list[Any]) -> dict[str, Any] | None:
    parsed_rules: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(items, start=1):
        if isinstance(raw_item, dict):
            parsed_rules.append(raw_item)
            continue
        s = str(raw_item or "").strip()
        if not s:
            continue
        m = _LIST_RULE_FULL_RE.match(s)
        if m:
            rid, lvl_cn, stg_cn, name, req, crit = m.groups()
            parsed_rules.append(
                {
                    "id": rid.strip(),
                    "name": name.strip(),
                    "level": _LEVEL_LABEL_INV.get(lvl_cn.strip(), "core"),
                    "stage": _STAGE_LABEL_INV.get(stg_cn.strip(), "both"),
                    "requirement": req.strip(),
                    "pass_criteria": (crit or "").strip(),
                    "source_text": "",
                }
            )
            continue
        m_staged = _LIST_RULE_STAGED_RE.match(s)
        if m_staged:
            rid, stg_cn, name, req = m_staged.groups()
            parsed_rules.append(
                {
                    "id": rid.strip(),
                    "name": name.strip(),
                    "level": "core",
                    "stage": _STAGE_LABEL_INV.get(stg_cn.strip(), "both"),
                    "requirement": req.strip(),
                    "pass_criteria": "",
                    "source_text": "",
                }
            )
            continue
        m_named = _LIST_RULE_NAMED_RE.match(s)
        if m_named:
            rid, name, req = m_named.groups()
            parsed_rules.append(
                {
                    "id": rid.strip(),
                    "name": name.strip(),
                    "level": "core",
                    "stage": "both",
                    "requirement": req.strip(),
                    "pass_criteria": "",
                    "source_text": "",
                }
            )
            continue
        m2 = _LIST_RULE_SIMPLE_RE.match(s)
        if m2:
            rid, body = m2.groups()
            parsed_rules.append(
                {
                    "id": rid.strip(),
                    "name": f"规则 {rid.strip()}",
                    "level": "core",
                    "stage": "both",
                    "requirement": body.strip(),
                    "pass_criteria": "",
                    "source_text": "",
                }
            )
            continue
        parsed_rules.append(
            {
                "id": f"R{idx:03d}",
                "name": f"规则 {idx}",
                "level": "core",
                "stage": "both",
                "requirement": s,
                "pass_criteria": "",
                "source_text": "",
            }
        )
    if not parsed_rules:
        return None
    return {
        "version": RULE_COMPILER_VERSION,
        "status": "ok",
        "error": "",
        "rules": parsed_rules,
    }


def parse_structured_rules_blob(raw_val: Any) -> dict[str, Any] | None:
    """安全反序列化数据库中的 structured_rules_json 字段（同时兼容新版列表格式与旧版对象格式）。"""
    if isinstance(raw_val, dict):
        return raw_val
    if isinstance(raw_val, list):
        return _parse_rule_list_items(raw_val)
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return _parse_rule_list_items(parsed)
        except json.JSONDecodeError:
            return None
    return None


def summarize_compiled_rules(blob: dict[str, Any] | None) -> dict[str, Any]:
    """生成前端展示用的轻量编译状态摘要（仅保留脚本/视频规则，不含运营侧与冗余截断标记）。"""
    if not isinstance(blob, dict):
        return {
            "version": 0,
            "status": "legacy",
            "error": "",
            "total": 0,
            "rules": [],
        }
    raw_rules = blob.get("rules") if isinstance(blob.get("rules"), list) else []
    rules = [r for r in raw_rules if isinstance(r, dict) and str(r.get("stage") or "both").lower() != "ops"]
    return {
        "version": int(blob.get("version") or 0),
        "status": str(blob.get("status") or "legacy"),
        "error": str(blob.get("error") or ""),
        "total": len(rules),
        "rules": rules,
    }


def _resolve_effective_stage(stage: str, name: str = "", requirement: str = "") -> str:
    """确定性阶段纠偏：要求对比表格/数字卡片/非纯口播等画面呈现形式的规则强制归入 video 阶段。"""
    rs = (stage or "both").strip().lower()
    if rs in ("both", "script") and _VIDEO_ONLY_STAGE_RE.search(f"{name} {requirement}"):
        return "video"
    return rs


def _stage_matches(rule_stage: str, target_stage: str, *, name: str = "", requirement: str = "") -> bool:
    rs = _resolve_effective_stage(rule_stage, name, requirement)
    ts = (target_stage or "both").lower()
    if rs == "ops":
        return False
    if ts == "shooting":
        return rs in ("script", "video", "both")
    if ts == "script":
        return rs in ("script", "both")
    if ts == "video":
        return rs in ("video", "both")
    return True


def format_rules_for_stage(
    rule_docs: list[dict[str, Any]],
    *,
    stage: str,
    fallback_cleaner: Any = None,
    skip_script_unverifiable: bool = False,
    skip_video_out_of_scope: bool = False,
    skip_video_title_rules: bool = False,
) -> StageRulesBundle:
    """按目标阶段（script / video / shooting）单次遍历将规则文档转换为精简规则文本。

    多份规则文件自动按请求级全局递增编号（R001, R002...）防止跨文件 ID 冲突。
    在结构化对象层一次完成阶段筛选、单篇不可核验项过滤、编号、bonus_ids 收集与 skipped_rules 记录。
    降级语义（严格区分）：
    - status in ('ok', 'partial')：仅输出匹配当前 stage 的精简规则文本；若当前 stage 无适用规则，直接跳过该文档，绝不回退原文！
    - status in ('failed', 'skipped', None/'legacy')：回退使用 fallback_cleaner(markdown_text) 或原文。

    返回 `StageRulesBundle(payload, required_ids, bonus_ids, skipped_rules)`。
    """
    payload: list[dict[str, str]] = []
    required_ids: list[str] = []
    bonus_ids: list[str] = []
    skipped_rules: list[dict[str, str]] = []
    ts = (stage or "both").lower()
    global_seq = 0

    for doc in rule_docs or []:
        fname = str(doc.get("filename") or "规则文档")
        raw_md = str(doc.get("markdown_text") or "").strip()
        blob = parse_structured_rules_blob(doc.get("structured_rules") or doc.get("structured_rules_json"))

        if blob and blob.get("status") in ("ok", "partial") and isinstance(blob.get("rules"), list):
            matched: list[dict[str, Any]] = []
            for r in blob["rules"]:
                if not isinstance(r, dict):
                    continue
                r_name = str(r.get("name") or "").strip() or "未命名规则"
                r_req = str(r.get("requirement") or "").strip()
                raw_stage = str(r.get("stage") or "both").strip().lower()
                eff_stage = _resolve_effective_stage(raw_stage, r_name, r_req)

                if not _stage_matches(raw_stage, ts, name=r_name, requirement=r_req):
                    if eff_stage == "ops":
                        reason = "账号/运营维度，非本阶段核查范围"
                    elif ts == "script" and eff_stage == "video":
                        reason = "仅视频成片阶段核查（画面/字幕呈现类）"
                    elif ts == "video" and eff_stage == "script":
                        reason = "仅脚本阶段核查"
                    else:
                        reason = f"不适用于当前阶段（{eff_stage}）"
                    skipped_rules.append({"name": r_name, "reason": reason, "filename": fname})
                    continue

                if ts == "script" and skip_script_unverifiable:
                    check_text = f"{r_name}：{r_req}"
                    if _SCRIPT_UNCONTROLLABLE_RE.search(check_text):
                        skipped_rules.append(
                            {
                                "name": r_name,
                                "reason": "账号、发布或外部查重维度，单篇脚本文本无法核验",
                                "filename": fname,
                            }
                        )
                        continue
                    if _SCRIPT_TARGET_OVERLAP_RE.search(check_text):
                        skipped_rules.append(
                            {
                                "name": r_name,
                                "reason": "脚本诊断未提供目标提问词，无法核验提问词重合度",
                                "filename": fname,
                            }
                        )
                        continue

                if ts == "video":
                    check_text = f"{r_name}：{r_req}"
                    if skip_video_out_of_scope and _VIDEO_OUT_OF_SCOPE_RE.search(check_text):
                        skipped_rules.append(
                            {
                                "name": r_name,
                                "reason": "账号、发布或运营侧维度，无法从成片证据观测",
                                "filename": fname,
                            }
                        )
                        continue
                    if skip_video_title_rules and _VIDEO_TITLE_ONLY_RE.search(r_name):
                        skipped_rules.append(
                            {
                                "name": r_name,
                                "reason": "未提供有效拟发布标题，已跳过标题类检查",
                                "filename": fname,
                            }
                        )
                        continue

                matched.append(r)

            if not matched:
                continue
            matched.sort(key=lambda r: (_LEVEL_ORDER.get(str(r.get("level") or "core"), 1), str(r.get("id") or "")))
            blocks: list[str] = []
            for r in matched:
                global_seq += 1
                rid = f"R{global_seq:03d}"
                lvl_key = str(r.get("level") or "core")
                if lvl_key in ("veto", "core"):
                    required_ids.append(rid)
                elif lvl_key == "bonus":
                    bonus_ids.append(rid)
                lvl = _LEVEL_LABEL.get(lvl_key, "核心规则")
                name = str(r.get("name") or "").strip()
                req = str(r.get("requirement") or "").strip()
                crit = str(r.get("pass_criteria") or "").strip()
                # 每条规则独立成段、「规则」与「判定」分行展示，不传 source_text 省 Token
                block = f"[{rid}][{lvl}] {name}：{req}"
                if crit:
                    block += f"\n判定：{crit}"
                blocks.append(block)
            payload.append({"filename": fname, "content": "\n\n".join(blocks)})
            continue

        # 编译失败 / 短文本跳过 / 老文档未编译：回退原文清洗链路
        if raw_md:
            cleaned = fallback_cleaner(raw_md) if callable(fallback_cleaner) else raw_md[:MAX_SINGLE_CHUNK_CHARS]
            if cleaned.strip():
                payload.append({"filename": fname, "content": cleaned})

    logger.debug("规则筛选汇总: stage=%s docs=%d used=%d skipped_rules=%d", ts, len(rule_docs or []), len(payload), len(skipped_rules))
    return StageRulesBundle(payload, required_ids, bonus_ids, skipped_rules)
