"""参考资料事实提纯与合规脱敏模块（Reference Compiler）：
在脚本生成前对长参考资料做一次性结构化提炼，提取可用事实、量化参数、信源核实状态与口径冲突，
同时隔离受限宣传案例（如普通食品的个人疾病指标前后对比数值），带 SHA-256 磁盘缓存与超时降级。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import config
from app.audit_client import request_audit_json

logger = logging.getLogger(__name__)

REFERENCE_COMPILER_VERSION = 2
REFERENCE_COMPILE_TIMEOUT_SEC = 35.0
MIN_REFERENCE_COMPILE_CHARS = 350
MAX_REFERENCE_COMPILE_CHARS = 24000

_RESTRICTED_LINE_RE = re.compile(
    r"(?:血糖|血脂|甘油三酯|胆固醇|尿酸|血压|体重|体脂率?)[^\n]{0,24}(?:下降|降至|降到|降了|降低|减少|从\s*\d)"
    r"|mmol/L|mg/dL|食用前[^\n]{0,16}食用后",
    re.IGNORECASE,
)

REFERENCE_COMPILE_SYSTEM_PROMPT = (
    "你是一位资深的短视频内容合规与事实提纯专家。请从用户提供的产品参考资料中，提取可供短视频脚本安全使用的客观事实，并彻底隔离高危违规宣传案例。\n"
    "【核心提取原则】\n"
    "1. 先准确判断产品品类（如：普通食品 / 膳食补充剂 / 保健食品 / 3C数码 / 家电 / 美妆护肤 / 服饰箱包 / 其他）。\n"
    "2. 若资料包含多款产品（例如标注了【主推产品参考资料】和【对比产品参考资料】），必须分别保留各款产品的名称、规格、客观参数与差异，不得遗漏对比产品。\n"
    "3. 客观量化参数（product_facts）必须原样保留数值、单位和计量口径（区分总量与单份量、标称值与实测值）；若不同页面出现规格或数值冲突，写入 conflicts 标记待核实，不得擅自二选一。\n"
    "4. 第三方信源（third_party_sources）须注明名称、核实状态（已附完整出处 / 待核实）及支持范围（例如「仅针对单一原料或实验室机制研究，不直接等同成品实际效果」）。\n"
    "5. 主观体验（user_experience）只保留有出处的客观形态、工艺或使用方式描述，绝不虚构主播亲测。\n"
    "6. 受限宣传信息（restricted_claims）：凡涉及普通食品/膳食补充剂的「个人疾病指标前后变化（如血糖/血脂/甘油三酯/体重下降案例）」「疾病治疗功效暗示」「极限词」「单方面竞品倍数拉踩话术」，**严禁把具体案例或数值写入 product_facts 或 user_experience**，仅将风险类别名称记入 restricted_claims（例如：\"个人血糖/血脂前后变化案例\"）。\n"
    "【严格输出 JSON 格式】\n"
    "只返回一个合法 JSON 对象：\n"
    "{\n"
    '  "product_name": "产品全称（多款产品用「 / 」分隔）",\n'
    '  "category": "产品品类（如 普通食品 / 3C数码 / 家电 等）",\n'
    '  "positioning": "一句话客观定位与适用边界",\n'
    '  "product_facts": [\n'
    '    {"fact": "客观事实或量化参数（含单位与计量口径）", "source": "出处页码或章节（无则写资料原文）"}\n'
    "  ],\n"
    '  "third_party_sources": [\n'
    '    {"name": "机构/期刊/专利/认证名称", "verification_status": "已附完整出处 或 待核实", "scope": "实际支持范围说明"}\n'
    "  ],\n"
    '  "user_experience": ["有出处的客观使用体验、形态/工艺或操作方式描述"],\n'
    '  "suitable_for": ["适用人群或场景"],\n'
    '  "not_suitable_for": ["不适用人群或局限短板"],\n'
    '  "conflicts": ["资料内部口径冲突说明，无则空数组"],\n'
    '  "restricted_claims": ["被隔离的受限宣传类别名称（不含具体违规数值），无则空数组"]\n'
    "}\n"
    "格式要求：JSON 字符串内引号请用中文「」或“”，避免未转义英文双引号。"
)


def _ref_cache_dir() -> Path:
    d = config.DATA_DIR / "reference_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _validate_compiled_reference(obj: dict[str, Any]) -> list[str]:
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
        is_food = any(k in cat for k in ("食品", "膳食", "营养", "益生菌", "奶粉", "饮料"))
        if is_food:
            for idx, f in enumerate(facts):
                ftext = str(f.get("fact") if isinstance(f, dict) else f)
                if _RESTRICTED_LINE_RE.search(ftext):
                    issues.append(
                        f"product_facts[{idx}] 混入了受限的个人疾病指标变化案例「{ftext[:35]}」，请移除并仅在 restricted_claims 中记录类别"
                    )
                    break
    return issues


def _sanitize_raw_reference_fallback(raw_text: str) -> str:
    """编译超时或失败时的确定性脱敏兜底：剔除明显的个人疾病指标变化行，防止高危案例直接污染生成。"""
    kept: list[str] = []
    skipped = 0
    for line in (raw_text or "").splitlines():
        if _RESTRICTED_LINE_RE.search(line):
            skipped += 1
            continue
        kept.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    if skipped:
        cleaned += f"\n\n[系统合规提示：原资料中有 {skipped} 行涉及个人指标前后变化表述已自动脱敏过滤，创作时严禁引用具体疾病指标升降数值]"
    return cleaned[:12000]


async def compile_reference_async(
    reference_text: str,
    *,
    timeout_sec: float = REFERENCE_COMPILE_TIMEOUT_SEC,
) -> dict[str, Any]:
    """对参考资料进行事实提纯与合规脱敏，返回 `{status, version, model, data, warnings, prompt_text}`。"""
    raw = (reference_text or "").strip()
    if len(raw) < MIN_REFERENCE_COMPILE_CHARS:
        return {
            "status": "skipped",
            "version": REFERENCE_COMPILER_VERSION,
            "model": "",
            "data": None,
            "warnings": [],
            "prompt_text": raw,
        }

    is_truncated = len(raw) > MAX_REFERENCE_COMPILE_CHARS
    compile_input = raw[:MAX_REFERENCE_COMPILE_CHARS]
    text_chain = config.get_model_chain("text")
    primary_model = f"{text_chain[0]['provider']}:{text_chain[0]['model']}" if text_chain else "none"
    cache_key = hashlib.sha256(
        f"v{REFERENCE_COMPILER_VERSION}|{primary_model}|trunc={int(is_truncated)}\n{compile_input}".encode("utf-8")
    ).hexdigest()[:24]
    cache_file = _ref_cache_dir() / f"ref-{cache_key}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("version") == REFERENCE_COMPILER_VERSION and cached.get("status") in ("ok", "partial"):
                logger.info(
                    "参考资料提纯命中缓存: key=%s raw_chars=%d prompt_chars=%d",
                    cache_key,
                    len(raw),
                    len(cached.get("prompt_text") or ""),
                )
                return cached
        except Exception:
            pass

    started = time.perf_counter()
    try:
        obj, model_used = await asyncio.wait_for(
            request_audit_json(
                [
                    {"role": "system", "content": REFERENCE_COMPILE_SYSTEM_PROMPT},
                    {"role": "user", "content": f"【原始参考资料】\n{compile_input}"},
                ],
                validate=_validate_compiled_reference,
                task_type="text",
                long_context=True,
                max_repair_rounds=1,
                trace_name="reference_compile",
            ),
            timeout=timeout_sec,
        )
        warnings: list[str] = []
        if is_truncated:
            warnings.append(f"参考资料超过 {MAX_REFERENCE_COMPILE_CHARS} 字，已仅对前 {MAX_REFERENCE_COMPILE_CHARS} 字提纯")
        for c in obj.get("conflicts") or []:
            cs = str(c).strip()
            if cs:
                warnings.append(f"资料口径冲突（请人工核实）：{cs}")
        unverified_srcs = [
            s.get("name", "")
            for s in (obj.get("third_party_sources") or [])
            if isinstance(s, dict) and "待核实" in str(s.get("verification_status") or "")
        ]
        if unverified_srcs:
            warnings.append(f"以下信源缺少完整可查证出处，建议补充：{'、'.join(unverified_srcs[:4])}")
        elif not (obj.get("third_party_sources") or []):
            warnings.append("参考资料未提供独立第三方信源，如需满足高信源权重建议补充权威出处")

        prompt_text = format_compiled_reference_for_prompt(obj)
        result = {
            "status": "partial" if is_truncated else "ok",
            "version": REFERENCE_COMPILER_VERSION,
            "model": model_used,
            "data": obj,
            "warnings": warnings,
            "prompt_text": prompt_text,
        }
        try:
            cache_file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        logger.info(
            "参考资料提纯完成 (%dms): model=%s category=%s raw_chars=%d -> prompt_chars=%d facts=%d restricted=%d conflicts=%d",
            int((time.perf_counter() - started) * 1000),
            model_used,
            obj.get("category", ""),
            len(raw),
            len(prompt_text),
            len(obj.get("product_facts") or []),
            len(obj.get("restricted_claims") or []),
            len(obj.get("conflicts") or []),
        )
        return result
    except Exception as exc:
        logger.warning("参考资料提纯失败或超时，启用确定性脱敏兜底: %s", exc)
        return {
            "status": "failed",
            "version": REFERENCE_COMPILER_VERSION,
            "model": "",
            "data": None,
            "warnings": ["参考资料自动提纯未完成，已启用合规脱敏兜底，请重点核对参数与合规表达"],
            "prompt_text": _sanitize_raw_reference_fallback(raw),
        }


def _extract_conflict_tokens(conflicts: list[str]) -> list[str]:
    """从冲突说明中提取争议字段/数值关键词，用于将争议条目从「可用客观事实」中剔除。"""
    tokens: list[str] = []
    for c in conflicts:
        s = str(c or "").strip()
        if not s:
            continue
        # 1. 引号内的争议取值（如「30g（1.5g×20）」「10000亿CFU/盒」「苦瓜肽」）
        for q in re.findall(r"[「“\"]([^」”\"\n]{2,30})[」”\"]", s):
            tokens.append(q.strip())
        # 2. 冒号前的冲突主题词（如「净含量/规格冲突」「益生菌添加量冲突」）
        head = re.split(r"[：:]", s, maxsplit=1)[0]
        head = re.sub(r"冲突|口径|不一致|差异|问题", "", head).strip()
        for part in re.split(r"[/、，,\s]+", head):
            p = part.strip()
            if len(p) >= 2:
                tokens.append(p)
    return list(dict.fromkeys(tokens))


def format_compiled_reference_for_prompt(obj: dict[str, Any]) -> str:
    """将结构化参考事实转为精简纯文本供脚本生成模型使用（大幅节省 Token 且隔离高危案例与口径冲突项）。"""
    lines: list[str] = []
    if obj.get("product_name"):
        lines.append(f"产品名称：{obj['product_name']}")
    if obj.get("category"):
        lines.append(f"产品品类：{obj['category']}")
    if obj.get("positioning"):
        lines.append(f"客观定位与边界：{obj['positioning']}")

    conflicts = [str(x).strip() for x in (obj.get("conflicts") or []) if str(x).strip()]
    conflict_tokens = _extract_conflict_tokens(conflicts)

    facts = obj.get("product_facts") or []
    clean_facts: list[str] = []
    for f in facts[:24]:
        if isinstance(f, dict):
            ft = str(f.get("fact") or "").strip()
            src = str(f.get("source") or "").strip()
            line = f"- {ft}" + (f"（来源：{src}）" if src else "") if ft else ""
        else:
            ft = str(f).strip()
            line = f"- {ft}" if ft else ""
        if not ft:
            continue
        # 若该事实命中已识别的口径冲突项，移出「可用客观事实」防止模型当成确定事实写入脚本
        if conflict_tokens and any(tok in ft for tok in conflict_tokens):
            continue
        clean_facts.append(line)

    if clean_facts:
        lines.append("【可用客观事实与量化参数】")
        lines.extend(clean_facts[:20])
    elif conflicts:
        lines.append("【可用客观事实与量化参数】\n- 部分参数存在资料口径冲突已剔除，请勿自行猜测或挑值补齐，改用中性表达（如「具体规格以官方包装标注为准」）。")

    sources = obj.get("third_party_sources") or []
    if sources:
        lines.append("【第三方信源与支持范围】")
        for s in sources[:8]:
            if isinstance(s, dict):
                name = str(s.get("name") or "").strip()
                st_str = str(s.get("verification_status") or "").strip()
                scope = str(s.get("scope") or "").strip()
                if name:
                    lines.append(f"- {name}（状态：{st_str or '待核实'}；支持范围：{scope or '仅作背景参考'}）")

    exp = [str(x).strip() for x in (obj.get("user_experience") or []) if str(x).strip()]
    if exp:
        lines.append("【有出处的客观体验/使用方式】")
        for e in exp[:6]:
            lines.append(f"- {e}")

    suit = [str(x).strip() for x in (obj.get("suitable_for") or []) if str(x).strip()]
    if suit:
        lines.append("【适用人群/场景】" + "；".join(suit[:6]))

    not_suit = [str(x).strip() for x in (obj.get("not_suitable_for") or []) if str(x).strip()]
    if not_suit:
        lines.append("【不适用人群/局限短板】" + "；".join(not_suit[:6]))

    conflicts = [str(x).strip() for x in (obj.get("conflicts") or []) if str(x).strip()]
    if conflicts:
        lines.append("【资料口径冲突（未核实前禁止写死具体冲突数值）】" + "；".join(conflicts[:4]))

    restricted = [str(x).strip() for x in (obj.get("restricted_claims") or []) if str(x).strip()]
    if restricted:
        lines.append("【禁用宣传类别（严禁写入标题、文案、话题或脚本正文）】" + "；".join(restricted[:6]))

    return "\n".join(lines).strip()
