"""参考资料创作素材提纯与合规脱敏模块（Reference Compiler v8）：
面向全品类短视频脚本创作，对用户上传的长参考资料做去噪保真提炼：
- 条件化确定性脱敏：对非监测器械类文档先剔除明显的个人疾病指标前后变化行；
- 面向创作的素材包：充分保留核心卖点、工艺细节、完整参数、使用体感与痛点场景，不把素材压成干瘪的审核报告；
- 精准冲突界定：区分「互斥矛盾」与「可同时成立（如下限标注与实测具体值）」，字段级分流不误杀整条事实；
- 精简背书：丢弃无关背景文献，仅保留可直接安全引用的权威背书；
- 带 SHA-256 磁盘缓存、Singleflight 并发去重与后台异步预热。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import config
from app.core.llm_client import request_audit_json
from app.core.runtime import atomic_write_text
from app.documents.reference_integrity import (
    conflicting_quantity_claims,
    extract_quantities,
    extract_sku_labels,
    omit_quantity_claims,
    sanitize_quantity_relations,
    validate_quantity_relations,
)

logger = logging.getLogger(__name__)

REFERENCE_COMPILER_VERSION = 8
REFERENCE_COMPILE_TIMEOUT_SEC = 28.0
MIN_REFERENCE_COMPILE_CHARS = 350
SCRIPT_GEN_REFERENCE_COMPILE_CHARS = 2500
MAX_REFERENCE_COMPILE_CHARS = 24000

_RESTRICTED_LINE_RE = re.compile(
    r"(?:血糖|血脂|甘油三酯|胆固醇|尿酸|血压|体重|体脂率?)[^\n]{0,24}(?:下降|降至|降到|降了|降低|减少|从\s*\d)"
    r"|mmol/L|mg/dL|食用前[^\n]{0,16}食用后",
    re.IGNORECASE,
)
_MEASUREMENT_DEVICE_HINT_RE = re.compile(r"体脂秤|血压计|血糖仪|智能手表|智能手环|监测仪|医疗器械|器械注册证|心电图")
_INLINE_CONFLICT_LEAK_RE = re.compile(r"部分页面表述为|另一页(?:写|标注)|不同页面.*?(?:不一致|冲突)")
_IRRELEVANT_SOURCE_RE = re.compile(r"与本品无直接关联|与本产品无直接关联|无直接关联")

# 进程级参考资料提纯 Singleflight 去重表（预热任务与生成请求共享同一次 LLM 提纯）
_REF_COMPILE_INFLIGHT: dict[str, asyncio.Task[dict[str, Any]]] = {}

REFERENCE_COMPILE_SYSTEM_PROMPT = (
    "你是一位资深的短视频编导与产品素材整理专家。你的任务是将用户上传的原始产品资料（可能含重复页面、目录装饰语、无关背景文献与高危违规案例）"
    "整理成一份**去噪保真、信息饱满、可直接用于写短视频脚本的《产品创作素材包》JSON**。\n"
    "【核心原则：服务创作，不要写成干瘪的法务审核报告】\n"
    "1. **充分保留创作干货（不刻意压缩字数）**：完整提取产品的核心卖点、差异化亮点、研发/工艺背景、全部无冲突的量化参数与配料/配置细节、"
    "包装标注、真实使用方式/便携性/口感或操作体验，以及具体的目标人群痛点场景；若资料包含多款产品（如主推产品与对比产品），须分别完整保留各自参数与差异。\n"
    "2. **精准界定「真冲突」vs「可同时成立」**：\n"
    "   - 只有两处表述**互相排斥、不可能同时成立**时才写入 `conflicts`（例如同一款产品同一规格在不同页面标注了互斥的规格数量或参数值）；\n"
    "   - **严禁把可同时成立的数据误判为冲突**！例如：包装标注的保底下限（「≥X」）与内页实测或具体添加值（「Y」，且 Y≥X 完全成立）、"
    "整装总量与单份量、不同系列/SKU 规格，均属于正常共存事实，必须直接保留在 `product_facts` 中。\n"
    "3. **字段级分流，绝不因局部小争议丢弃整条核心卖点**：\n"
    "   - 真正互斥的规格数值**只写入 `conflicts`，严禁写进 `product_facts`**（也不要在 `product_facts` 中用括号写「部分页面表述为…」）；\n"
    "   - 若某条事实含多个要素、仅其中一个局部名称存在口径差异，则在 `product_facts` 中保留无争议主体并对差异词做中性概括，"
    "同时把命名差异记入 `conflicts`。\n"
    "4. **第三方背书做减法（只留对写稿有直接价值的）**：\n"
    "   - **直接丢弃**与本产品无直接关联的背景科普论文、无关期刊文章或无法引用的杂项文献；\n"
    "   - `third_party_sources` 仅保留 **0～4 条与本品直接相关的权威背书**（如市场地位认证、核心专利/期刊、权威机构实测），每条用一句短话写明安全引用口径。\n"
    "5. **隔离高危受限宣传**：凡涉及非医疗品类的「个人疾病指标前后变化案例」「疾病治疗功效断言」「与药物类比」，以及各品类通用的「极限词」「无依据单方面竞品倍数拉踩」，"
    "**严禁把具体违规案例或数值写入任何素材字段**，仅在 `restricted_claims` 中用极简短词组列出禁区类别（不超过 5 项）。\n"
    "6. **数字与单位严格有据**：严禁混淆质量/容量单位与包装数量单位；包装份数只引用原文明确标注的数量，不得自行凭空推算。"
    "核对总量与单份量×份数的换算关系，存在算术矛盾或无法核对的数值只记录在 `conflicts` 中，不得进入定位、卖点、产品事实或使用体验。\n"
    "【严格输出 JSON 格式】\n"
    "只返回一个合法 JSON 对象：\n"
    "{\n"
    '  "product_name": "产品全称（多款产品用「 / 」分隔）",\n'
    '  "category": "产品品类（如 普通食品 / 3C数码 / 家电 / 美妆护肤 等）",\n'
    '  "positioning": "一句话清晰定位与边界",\n'
    '  "core_selling_points": ["核心卖点与差异化亮点（保留工艺、研发背景与消费者易懂的使用价值，可写 4～10 条）"],\n'
    '  "product_facts": [\n'
    '    {"fact": "完整无冲突的客观事实、规格、配料/配置、包装标注或研发事实（保留单位与计量口径）", "source": "出处页码或章节（无则写资料原文）"}\n'
    "  ],\n"
    '  "third_party_sources": [\n'
    '    {"name": "与本品直接相关的权威背书名称", "safe_usage": "一句话安全引用口径（如仅作原料/技术背景，不等同成品实际效果）"}\n'
    "  ],\n"
    '  "user_experience": ["有出处的包装形态、使用方式、便携性、口感/体感或实操场景细节"],\n'
    '  "suitable_for": ["具体适用人群与典型痛点场景"],\n'
    '  "not_suitable_for": ["不适用人群、使用禁忌或客观短板"],\n'
    '  "conflicts": ["仅真正互斥的规格/名称冲突，无则空数组"],\n'
    '  "restricted_claims": ["极简禁区短标签（如 个人健康指标前后对比案例），无则空数组"]\n'
    "}\n"
    "格式要求：JSON 字符串内引号请用中文「」或“”，避免未转义英文双引号。"
)


def _ref_cache_dir() -> Path:
    d = config.DATA_DIR / "reference_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _isolate_disputed_claims(obj: dict[str, Any], source_text: str) -> dict[str, Any]:
    """只清理创作字段。保留原始 conflicts 供复核，不修改调用者的素材。"""
    conflicts = obj.get("conflicts") or []
    disputed = _disputed_quantities(conflicts, source_text)
    if not disputed:
        return obj
    scopes = [extract_sku_labels(c) for c in conflicts if extract_quantities(c)]

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            if not disputed.intersection(extract_quantities(value)):
                return value
            # 仅在明确属于其他款型且有原文直接佐证时，才保留同值的独立事实。
            labels = extract_sku_labels(value)
            if (len(labels) == 1 and all(scope and scope.isdisjoint(labels) for scope in scopes)
                    and value.strip() in source_text):
                return value
            # 先处理相互依赖的错误算式，不能只去掉其中一个数、把余项当作独立证据。
            value, _ = sanitize_quantity_relations(value)
            return omit_quantity_claims(value, disputed)
        if isinstance(value, dict):
            return {key: clean(text) for key, text in value.items()}
        return value

    result = obj.copy()
    for field, value in obj.items():
        if field == "conflicts":
            continue
        if not isinstance(value, list):
            result[field] = clean(value)
            continue
        kept = []
        for item in value:
            filtered = clean(item)
            if isinstance(filtered, dict):
                if field == "product_facts" and not re.search(r"\w", str(filtered.get("fact") or "")):
                    continue
                if field == "third_party_sources" and not (
                    filtered.get("name") and (filtered.get("safe_usage") or filtered.get("scope"))
                ):
                    continue
            if filtered and (not isinstance(filtered, str) or re.search(r"\w", filtered)):
                kept.append(filtered)
        result[field] = kept
    return result


def _validate_compiled_reference(
    obj: dict[str, Any],
    *,
    source_text: str = "",
    skip_disputed_check: bool = False,
) -> list[str]:
    issues: list[str] = []
    if not isinstance(obj, dict):
        return ["返回结果必须是 JSON 对象"]
    if not str(obj.get("product_name") or "").strip():
        issues.append("product_name 不能为空")
    if not str(obj.get("category") or "").strip():
        issues.append("category 不能为空")
    facts = obj.get("product_facts")
    if not isinstance(facts, list) or not facts:
        issues.append("product_facts 必须为非空数组")
    else:
        cat = str(obj.get("category") or "")
        is_food = any(k in cat for k in ("食品", "膳食", "营养", "保健", "奶粉", "饮料", "饮品"))
        for idx, f in enumerate(facts):
            ftext = str(f.get("fact") if isinstance(f, dict) else f)
            if is_food and _RESTRICTED_LINE_RE.search(ftext):
                issues.append(
                    f"product_facts[{idx}] 混入了受限的个人疾病指标变化案例「{ftext[:35]}」，请移除并仅在 restricted_claims 中记录类别"
                )
                break
            if _INLINE_CONFLICT_LEAK_RE.search(ftext):
                issues.append(
                    f"product_facts[{idx}] 夹带了未核实的口径冲突表述「{ftext[:35]}」，互斥冲突项应仅放在 conflicts 中，不要写入 product_facts"
                )
                break
        if is_food:
            for sp in obj.get("core_selling_points") or []:
                if _RESTRICTED_LINE_RE.search(str(sp)):
                    issues.append("core_selling_points 混入了受限的个人疾病指标变化案例，请移除")
                    break
    creative_texts: list[str] = []
    for field in (
        "product_name", "category", "positioning", "core_selling_points", "product_facts",
        "third_party_sources", "user_experience", "suitable_for", "not_suitable_for",
    ):
        value = obj.get(field)
        if isinstance(value, str):
            creative_texts.append(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    creative_texts.extend(str(v) for v in item.values())
                else:
                    creative_texts.append(str(item))
    creative_text = "\n".join(creative_texts)
    issues.extend(validate_quantity_relations(creative_text))
    if not skip_disputed_check and _isolate_disputed_claims(obj, source_text) != obj:
        issues.append("conflicts 中的争议数值混入了创作字段，请移除争议数值并保留其余独立事实")
    return issues


def _disputed_quantities(conflicts: list[str], source_text: str) -> set[tuple[Decimal, str]]:
    """隔离无据值及同单位的互斥候选，不把旁述的独立规格一并列为争议。"""
    if not conflicts:
        return set()

    source_quantities = extract_quantities(source_text)
    disputed: set[tuple[Decimal, str]] = set()
    for conflict in conflicts:
        quantities = extract_quantities(str(conflict))
        unsupported = quantities - source_quantities
        disputed.update(unsupported)
        if unsupported:
            # 只有一个有据值时保留它。多个同单位候选都有出处时，额外的无据值不能解除争议。
            if len(quantities - unsupported) >= 2 and len({unit for _, unit in quantities}) == 1:
                disputed.update(quantities)
            continue
        counts = Counter(unit for _, unit in quantities)
        competing = {q for q in quantities if counts[q[1]] > 1}
        disputed.update(competing or quantities)
    return disputed


def sanitize_reference_text(raw_text: str, *, max_chars: int = 30000) -> tuple[str, int]:
    """条件化确定性脱敏：对非监测器械类文档先剔除明显的个人疾病指标变化行，防止高危案例污染生成。"""
    text, quantity_issues = sanitize_quantity_relations(raw_text or "")
    if quantity_issues:
        logger.error("参考资料规格算术校验发现矛盾，已隔离争议数值子句 (issues=%d)", quantity_issues)
        text += "\n[系统资料校验提示：已隔离无法核实的规格数值，创作时禁止补写或推断这些数值]"
    if _MEASUREMENT_DEVICE_HINT_RE.search(text[:2000]):
        logger.debug("参考资料识别为监测/医疗器械类文档，跳过健康指标行脱敏 (raw_chars=%d)", len(text))
        return text.strip()[:max_chars], 0
    kept: list[str] = []
    skipped = 0
    for line in text.splitlines():
        if _RESTRICTED_LINE_RE.search(line):
            skipped += 1
            continue
        kept.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    if skipped:
        cleaned += f"\n\n[系统合规提示：原资料中有 {skipped} 行涉及个人指标前后变化表述已自动脱敏过滤，创作时严禁引用具体疾病指标升降数值]"
    return cleaned[:max_chars], skipped


def _sanitize_raw_reference_fallback(raw_text: str) -> str:
    """编译超时或失败时的确定性脱敏兜底（兼容旧调用签名）。"""
    cleaned, _ = sanitize_reference_text(raw_text, max_chars=12000)
    return cleaned


def schedule_reference_prewarm(reference_text: str) -> None:
    """在参考文档预解析完成后，仅对超长资料（≥2500字）后台异步预热提纯缓存，不阻塞前端回显。"""
    raw = (reference_text or "").strip()
    if len(raw) < SCRIPT_GEN_REFERENCE_COMPILE_CHARS:
        return
    if config.is_test_runtime() or not config.get_model_chain("text"):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _bg() -> None:
        try:
            await compile_reference_async(raw, min_chars=SCRIPT_GEN_REFERENCE_COMPILE_CHARS)
        except Exception:
            logger.exception("参考资料后台预热异常: chars=%d", len(raw))

    logger.info("启动参考资料后台提纯预热: chars=%d", len(raw))
    loop.create_task(_bg())


async def compile_reference_async(
    reference_text: str,
    *,
    timeout_sec: float = REFERENCE_COMPILE_TIMEOUT_SEC,
    min_chars: int = MIN_REFERENCE_COMPILE_CHARS,
) -> dict[str, Any]:
    """对参考资料进行无条件确定性脱敏 + 可选 LLM 创作素材提纯（带 SHA-256 缓存与 Singleflight 去重）。"""
    raw = (reference_text or "").strip()
    logger.info("参考资料提纯开始: chars=%d", len(raw))
    sanitized_raw, sanitized_skipped = sanitize_reference_text(raw, max_chars=MAX_REFERENCE_COMPILE_CHARS + 6000)
    if sanitized_skipped:
        logger.info("参考资料确定性脱敏完成: raw_chars=%d skipped_lines=%d", len(raw), sanitized_skipped)
    if len(raw) < min_chars:
        logger.info("参考资料提纯完成: status=skipped chars=%d", len(raw))
        return {
            "status": "skipped",
            "version": REFERENCE_COMPILER_VERSION,
            "model": "",
            "data": None,
            "warnings": [],
            "prompt_text": sanitized_raw,
        }

    is_truncated = len(sanitized_raw) > MAX_REFERENCE_COMPILE_CHARS
    compile_input = sanitized_raw[:MAX_REFERENCE_COMPILE_CHARS]
    text_chain = config.get_model_chain("text")
    primary_model = f"{text_chain[0]['provider']}:{text_chain[0]['model']}" if text_chain else "none"
    cache_key = hashlib.sha256(
        f"v{REFERENCE_COMPILER_VERSION}|{primary_model}|trunc={int(is_truncated)}\n{REFERENCE_COMPILE_SYSTEM_PROMPT}\n{compile_input}".encode("utf-8")
    ).hexdigest()[:24]
    cache_file = _ref_cache_dir() / f"ref-{cache_key}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                cached.get("version") == REFERENCE_COMPILER_VERSION
                and cached.get("status") in ("ok", "partial")
                and not _validate_compiled_reference(cached.get("data"), source_text=compile_input)
            ):
                cached["prompt_text"] = format_compiled_reference_for_prompt(cached["data"], source_text=compile_input)
                logger.info(
                    "参考资料提纯命中缓存: key=%s raw_chars=%d prompt_chars=%d",
                    cache_key,
                    len(raw),
                    len(cached.get("prompt_text") or ""),
                )
                return cached
        except Exception:
            logger.exception("参考资料缓存读取失败，将重新提纯: key=%s", cache_key)

    existing_task = _REF_COMPILE_INFLIGHT.get(cache_key)
    if existing_task is not None and not existing_task.done():
        logger.info("参考资料提纯命中 Singleflight 并发去重，等待复用: key=%s", cache_key)
        return copy.deepcopy(await asyncio.shield(existing_task))

    async def _run_compile() -> dict[str, Any]:
        started = time.perf_counter()
        known_conflicts: list[str] = []
        isolated = False

        def validate(data: dict[str, Any]) -> list[str]:
            nonlocal isolated
            if not isinstance(data, dict):
                return ["返回结果必须是 JSON 对象"]
            conflicts = data.get("conflicts") or []
            if not isinstance(conflicts, list) or not all(isinstance(c, str) for c in conflicts):
                return ["conflicts 必须为字符串数组"]
            facts = data.get("product_facts")
            if isinstance(facts, list):
                texts = [str(f.get("fact") if isinstance(f, dict) else f) for f in facts]
                conflicts = conflicts + [t for t in texts if _INLINE_CONFLICT_LEAK_RE.search(t) and extract_quantities(t)]
                relation = conflicting_quantity_claims("\n".join(texts))
                if relation:
                    conflicts.append(relation)
            # 修复时即使模型省略了 conflicts，也不能重新采用上一轮的争议值。
            for conflict in conflicts:
                if extract_quantities(conflict) and conflict not in known_conflicts:
                    known_conflicts.append(conflict)
            if known_conflicts:
                data["conflicts"] = list(dict.fromkeys(conflicts + known_conflicts))
            cleaned = _isolate_disputed_claims(data, compile_input)
            isolated = cleaned != data
            issues = _validate_compiled_reference(cleaned, source_text=compile_input, skip_disputed_check=True)
            if not issues:
                # request_audit_json 返回通过校验的同一对象，缓存与写稿均使用清理后的内容。
                data.update(cleaned)
            return issues

        try:
            obj, model_used = await asyncio.wait_for(
                request_audit_json(
                    [
                        {"role": "system", "content": REFERENCE_COMPILE_SYSTEM_PROMPT},
                        {"role": "user", "content": f"【原始参考资料】\n{compile_input}"},
                    ],
                    validate=validate,
                    task_type="text",
                    long_context=True,
                    max_repair_rounds=1,
                    trace_name="reference_compile",
                    merge_partial_repairs=False,
                ),
                timeout=timeout_sec,
            )
            warnings: list[str] = []
            if isolated:
                warnings.append("已隔离局部争议数值，保留其余独立事实")
                logger.info("参考资料已隔离局部争议数值，保留 %d 条产品事实", len(obj["product_facts"]))
            if is_truncated:
                warnings.append(f"参考资料超过 {MAX_REFERENCE_COMPILE_CHARS} 字，已仅对前 {MAX_REFERENCE_COMPILE_CHARS} 字提纯")
            for c in obj.get("conflicts") or []:
                cs = str(c).strip()
                if cs:
                    warnings.append(f"资料口径冲突：{cs}")

            prompt_text = format_compiled_reference_for_prompt(obj, source_text=compile_input)
            result = {
                "status": "partial" if is_truncated or isolated else "ok",
                "version": REFERENCE_COMPILER_VERSION,
                "model": model_used,
                "data": obj,
                "warnings": warnings,
                "prompt_text": prompt_text,
            }
            fallback_models = {f"{c['provider']}:{c['model']}" for c in text_chain[1:]}
            # 仅当未发生熔断降级（产出模型不在备选降级模型集中）时写入主模型磁盘缓存
            if model_used not in fallback_models:
                try:
                    atomic_write_text(cache_file, json.dumps(result, ensure_ascii=False))
                except Exception:
                    logger.exception("参考资料缓存写入失败: key=%s", cache_key)
            else:
                logger.info(
                    "参考资料提纯使用降级模型，跳过主模型磁盘缓存写入: key=%s primary=%s used=%s",
                    cache_key,
                    primary_model,
                    model_used,
                )
            logger.info(
                "参考资料提纯完成 (%dms): model=%s status=%s raw_chars=%d -> prompt_chars=%d points=%d facts=%d sources=%d conflicts=%d",
                int((time.perf_counter() - started) * 1000),
                model_used,
                result["status"],
                len(raw),
                len(prompt_text),
                len(obj.get("core_selling_points") or []),
                len(obj.get("product_facts") or []),
                len(obj.get("third_party_sources") or []),
                len(obj.get("conflicts") or []),
            )
            return result
        except Exception:
            logger.exception("参考资料提纯失败: key=%s chars=%d", cache_key, len(raw))
            logger.info("参考资料提纯完成: status=degraded fallback=sanitized")
            fallback = sanitized_raw
            if known_conflicts:
                fallback = omit_quantity_claims(fallback, _disputed_quantities(known_conflicts, compile_input))
                fallback = "[已隔离争议数值，禁止补写或据此推算。]\n" + fallback
            return {
                "status": "degraded",
                "version": REFERENCE_COMPILER_VERSION,
                "model": "",
                "data": None,
                "warnings": ["参考资料自动提纯未完成，已降级使用合规脱敏原文"],
                "prompt_text": _sanitize_raw_reference_fallback(fallback),
            }

    task = asyncio.create_task(_run_compile())
    _REF_COMPILE_INFLIGHT[cache_key] = task
    try:
        return copy.deepcopy(await task)
    finally:
        if _REF_COMPILE_INFLIGHT.get(cache_key) is task:
            _REF_COMPILE_INFLIGHT.pop(cache_key, None)


def format_compiled_reference_for_prompt(obj: dict[str, Any], *, source_text: str = "") -> str:
    """将结构化创作素材包渲染为清晰饱满的纯文本供脚本生成模型使用（不整行误杀事实、不堆砌无关审校废话）。"""
    conflicts = [str(x).strip() for x in (obj.get("conflicts") or []) if str(x).strip()]
    obj = _isolate_disputed_claims(obj, source_text)

    def clean_text(value: Any) -> str:
        return str(value or "").strip()

    lines: list[str] = []
    for field, label in (("product_name", "产品名称"), ("category", "产品品类"), ("positioning", "产品定位")):
        value = clean_text(obj.get(field))
        if value:
            lines.append(f"{label}：{value}")

    selling_points = [clean_text(x) for x in (obj.get("core_selling_points") or []) if clean_text(x)]
    if selling_points:
        lines.append("【核心卖点与差异化亮点】")
        for sp in selling_points[:12]:
            lines.append(f"- {sp}")

    facts = obj.get("product_facts") or []
    clean_facts: list[str] = []
    for f in facts[:35]:
        if isinstance(f, dict):
            ft = clean_text(f.get("fact"))
            src = clean_text(f.get("source"))
            line = f"- {ft}" + (f"（来源：{src}）" if src else "") if ft else ""
        else:
            ft = clean_text(f)
            line = f"- {ft}" if ft else ""
        if not ft or _INLINE_CONFLICT_LEAK_RE.search(ft):
            continue
        clean_facts.append(line)
    if clean_facts:
        lines.append("【产品规格、参数与客观事实】")
        lines.extend(clean_facts)

    exp = [clean_text(x) for x in (obj.get("user_experience") or []) if clean_text(x)]
    if exp:
        lines.append("【使用方式与真实体验细节】")
        for e in exp[:10]:
            lines.append(f"- {e}")

    # 仅保留与本品直接相关的权威背书（最多 4 条），过滤无关背景文献
    usable_sources: list[str] = []
    for s in obj.get("third_party_sources") or []:
        if not isinstance(s, dict):
            continue
        name = clean_text(s.get("name"))
        usage = clean_text(s.get("safe_usage") or s.get("scope"))
        if not name or _IRRELEVANT_SOURCE_RE.search(f"{name} {usage}"):
            continue
        usable_sources.append(f"- {name}" + (f"（引用口径：{usage}）" if usage else ""))
        if len(usable_sources) >= 4:
            break
    if usable_sources:
        lines.append("【可安全引用的直接背书】")
        lines.extend(usable_sources)

    suit = [clean_text(x) for x in (obj.get("suitable_for") or []) if clean_text(x)]
    if suit:
        lines.append("【适用人群与痛点场景】" + "；".join(suit[:8]))

    not_suit = [clean_text(x) for x in (obj.get("not_suitable_for") or []) if clean_text(x)]
    if not_suit:
        lines.append("【不适用人群与客观短板】" + "；".join(not_suit[:8]))

    if conflicts:
        lines.append("【资料待核实项】")
        lines.extend(f"- {conflict}" for conflict in conflicts if not extract_quantities(conflict))
        if any(extract_quantities(conflict) for conflict in conflicts):
            lines.append("- 争议数值已隔离，禁止在脚本中补写这些数值或据此计算用量及食用天数。")

    restricted = [str(x).strip() for x in (obj.get("restricted_claims") or []) if str(x).strip()]
    if restricted:
        lines.append("【合规禁区（严禁提及）】" + "、".join(restricted[:5]))

    return "\n".join(lines).strip()
