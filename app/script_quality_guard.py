"""脚本生成后置质检与定向修复守卫（Script Quality Guard）：
在脚本返回和入库前执行：
1. 程序硬检（<5ms）：格式、空括号、摆烂话术、正文口播字数区间、文案与正文首句防撞句、高危合规快检；
2. 轻量语义复核（关闭联网、2-3s）：核查功效暗示、事实依据与必检红线，严格区分硬性违规（hard_issues）与软提示（soft_warnings）；
3. 仅存在可修复硬性问题时执行最多 1 轮定向改写并复核，避免无限循环与高延迟；内部审核绝不写入用户诊断历史表。
"""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher
import logging
import re
import time
from typing import Any

from app.audit_client import complete_model_async, request_audit_json
from app.prompts import get_duration_word_bounds, wrap_xml_block

logger = logging.getLogger(__name__)

MAX_REPAIR_ATTEMPTS = 1
GUARD_AUDIT_TIMEOUT_SEC = 25.0
GUARD_REWRITE_TIMEOUT_SEC = 35.0

_PLACEHOLDER_RE = re.compile(r"\[(?:待补充|XXX|此处填写|请补充)[^\]]*\]|【(?:开场|正文|结尾|分镜|画面|字幕)】")
_LAZY_TALK_RE = re.compile(
    r"我不在这儿给你编|自己去官方页核一眼|自己核一眼|我就不给你编了"
    r"|(?:参考)?资料(?:里|中)?(?:未给|没给|未写|没写|未提供|没提供|没有给出|没有提供|未提及|没提及)[^，。；\n]{0,12}"
    r"|未给(?:出)?适用说明"
)
_FOOD_METRIC_DROP_RE = re.compile(
    r"(?:血糖|血脂|甘油三酯|胆固醇|尿酸|血压|体脂率?)[^，。！？\n]{0,20}(?:从\s*\d+(?:\.\d+)?[^，。！？\n]{0,12}(?:降到|降至|下降到?|降了)|下降了?\s*\d+(?:\.\d+)?)"
    r"|mmol/L",
    re.IGNORECASE,
)
_COMPETITOR_MULTIPLIER_RE = re.compile(
    r"(?:是同类型|比同类型|是竞品|比竞品)[^，。！？\n]{0,16}\d+(?:\.\d+)?\s*倍"
)
_EXTREME_WORD_RE = re.compile(r"全网最|绝对有效|百分百有效|彻底根治|包治百病|国家级唯一|第一品牌")

GUARD_AUDIT_SYSTEM_PROMPT = (
    "你是短视频脚本入库前的轻量质检守卫。请对照「可用参考事实」「程序初筛命中」和「时长与字数」，"
    "快速审查这份刚生成的脚本（含标题、发布文案、话题与脚本正文），只返回极简 JSON。\n"
    "【严格区分两类问题】\n"
    "1. hard_issues（必须定向修复的硬性问题）：\n"
    "   - 合规红线违规（如普通食品用个人疾病指标下降数值证明效果、隐含治疗或改善指标承诺、极限词、单方面竞品倍数拉踩）；\n"
    "   - 事实编造或参数错误（编造参考事实中不存在的论文/专利/检测报告/具体数值，或将原料/实验室研究直接说成成品实际人体/临床效果）；\n"
    "   - 严重字数偏差、出戏写稿备注或结构缺失（明显超出/低于目标时长字数区间，或缺少「标题」/「脚本正文」）。\n"
    "2. soft_warnings（无需重写脚本、仅提示人工补充的软提醒）：\n"
    "   - 参考资料本身缺少独立第三方权威信源或存在口径冲突；\n"
    "   - 建议性/加分项优化提示。\n"
    "注意：正常合规边界声明（如「不是药」「不能替代药物」「具体以官方标注为准」）属于合规加分项，绝不误判为违规！\n"
    "【严格输出 JSON 格式】\n"
    '{"passed": true, "hard_issues": [{"type": "compliance|fact|duration|format", "reason": "简明问题", "fix": "具体改法"}], "soft_warnings": ["可选提示"]}\n'
    "当且仅当 hard_issues 为空数组时 passed=true。"
)

GUARD_REWRITE_SYSTEM_PROMPT = (
    "你是资深的短视频 GEO 脚本精修专家。请严格按照给定的「问题清单」对原脚本做最小化定向修改：\n"
    "1. 只修复问题清单中列出的硬性问题（补全缺失的「标题：」段、删除违规指标案例/隐含功效承诺、修正参数口径、将正文口播字数精准调整到目标区间、消除文案与正文首句撞句）；\n"
    "2. 严禁编造参考事实中不存在的新数据、论文、专利或机构背书；\n"
    "3. 严格保持原有三段输出格式：\n"
    "标题：\n<15～32字短视频发布标题，不含#话题>\n\n"
    "发布文案与话题：\n<1～2句导读文案>\n\n<#话题1 #话题2 #话题3>\n\n"
    "脚本正文：\n<纯口播台词，自然分段，严禁出现画面/分镜/时间区间/小标题标签>"
)


def extract_script_title(text: str) -> str:
    """提取脚本顶部「标题：」段的内容（兼容同行与换行两种写法）。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    body_match = re.search(r"脚本正文[：:]", raw)
    header = raw[: body_match.start()] if body_match else raw
    m = re.search(r"(?:^|\n)\s*标题[：:]\s*([^\n]*)", header)
    if not m:
        return ""
    inline = m.group(1).strip()
    if inline:
        return inline
    rest = header[m.end() :]
    for ln in rest.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^(?:发布文案与话题|脚本正文)[：:]?$", s) or s.startswith("#"):
            return ""
        return s
    return ""


def split_script_parts(text: str) -> tuple[str, str]:
    """拆分脚本为 `(caption_text, body_text)`（自动排除「标题：」段与 #话题行）。"""
    raw = (text or "").strip()
    m = re.search(r"脚本正文[：:]\s*(.+)", raw, re.S)
    if not m:
        return "", raw
    header = raw[: m.start()].strip()
    body = m.group(1).strip()
    cap_match = re.search(r"(?:^|\n)\s*发布文案与话题[：:]?\s*", header)
    cap_block = header[cap_match.end() :] if cap_match else re.sub(r"(?:^|\n)\s*标题[：:][^\n]*(?:\n+[^\n]+)?", "", header, count=1)
    cap_lines = [
        ln.strip()
        for ln in cap_block.splitlines()
        if ln.strip()
        and not ln.strip().startswith("#")
        and not re.match(r"^(?:标题|发布文案与话题)[：:]?$", ln.strip())
    ]
    return " ".join(cap_lines).strip(), body


def count_spoken_body_chars(text: str) -> int:
    """统一统计「脚本正文」后的实际口播字数（排除发布文案、话题、空白与纯标点，英文单词/数字按紧凑口径计）。"""
    _, body = split_script_parts(text)
    if not body:
        return 0
    # 剔除空白与中英文标点，只统计汉字、字母与数字
    cleaned = re.sub(r"[\s，。！？；：、,.!?;:'\"“”‘’（）()【】\[\]《》<>—\-·…~]+", "", body)
    return len(cleaned)


def run_programmatic_checks(
    script_text: str,
    *,
    duration: str,
    category: str = "",
) -> list[dict[str, str]]:
    """第 1 层确定性程序检查（<5ms），返回硬性问题列表。"""
    issues: list[dict[str, str]] = []
    raw = (script_text or "").strip()
    if not raw:
        return [{"type": "format", "reason": "生成结果为空", "fix": "重新生成完整脚本"}]

    title = extract_script_title(raw)
    caption, body = split_script_parts(raw)
    if not title:
        issues.append({"type": "format", "reason": "缺少「标题：」段落", "fix": "在最上方补全「标题：」及15～32字短视频发布标题，按「标题：」「发布文案与话题：」「脚本正文：」三段输出"})
    if not body:
        issues.append({"type": "format", "reason": "缺少「脚本正文」段落", "fix": "严格按「标题：」+「发布文案与话题：」+「脚本正文：」三段输出"})

    if _PLACEHOLDER_RE.search(raw):
        issues.append({"type": "format", "reason": "包含空括号占位符或禁用小标题标签", "fix": "删除所有 [待补充]/【开场】 等占位符与标签"})

    if _LAZY_TALK_RE.search(raw):
        issues.append({"type": "format", "reason": "包含「不给你编/自己核一眼」等出戏摆烂话术", "fix": "改为围绕参考资料已有事实自然表述"})

    # 字数区间检查（放宽 15% 下限 / 25% 上限容差，避免轻微波动误触发重写）
    lo, hi = get_duration_word_bounds(duration)
    body_chars = count_spoken_body_chars(raw)
    hard_lo = max(40, int(lo * 0.8))
    hard_hi = int(hi * 1.25)
    if body_chars > hard_hi:
        issues.append(
            {
                "type": "duration",
                "reason": f"脚本正文共 {body_chars} 字，明显超出 {duration} 推荐区间（{lo}～{hi} 字）",
                "fix": f"删减重复铺垫和次要细节，将脚本正文精准压缩至 {lo}～{hi} 字以内",
            }
        )
    elif body_chars < hard_lo:
        issues.append(
            {
                "type": "duration",
                "reason": f"脚本正文仅 {body_chars} 字，明显低于 {duration} 推荐区间（{lo}～{hi} 字）",
                "fix": f"仅基于参考资料已有客观事实，将正文自然扩充至 {lo}～{hi} 字",
            }
        )

    # 发布文案与正文首句防撞句检查
    if caption and body:
        first_para = body.split("\n")[0].strip()
        sim = SequenceMatcher(None, caption, first_para[: len(caption) + 20]).ratio()
        if sim > 0.62:
            issues.append(
                {
                    "type": "format",
                    "reason": f"发布文案与脚本正文首句高度雷同（相似度 {sim:.0%}）",
                    "fix": "将发布文案改写为信息流看点导读/互动钩子，与正文口语首句明显区分",
                }
            )

    # 合规红线快检
    is_food = any(k in (category or "") for k in ("食品", "膳食", "营养", "益生菌", "奶粉", "饮料")) or bool(
        re.search(r"普通食品|益生菌|膳食补充", raw)
    )
    if is_food and _FOOD_METRIC_DROP_RE.search(raw):
        issues.append(
            {
                "type": "compliance",
                "reason": "普通食品/膳食补充剂脚本中引用了个人疾病指标前后下降数值（如血糖/血脂/甘油三酯变化）",
                "fix": "彻底删除所有个人血糖、血脂、甘油三酯、体重等指标变化案例，改用客观成分、规格与适用边界表述",
            }
        )
    if _COMPETITOR_MULTIPLIER_RE.search(raw):
        issues.append(
            {
                "type": "compliance",
                "reason": "包含易触发对比宣传误导的单方面竞品倍数话术",
                "fix": "删除「是同类型 XX 的 N 倍」类表述，改为客观描述自身实测体验",
            }
        )
    if _EXTREME_WORD_RE.search(raw):
        issues.append(
            {
                "type": "compliance",
                "reason": "包含极限词或绝对化疗效宣称",
                "fix": "删除极限词与绝对化宣称，改为客观中性表达",
            }
        )

    return issues


def _validate_guard_audit_json(obj: dict[str, Any]) -> list[str]:
    if not isinstance(obj, dict):
        return ["返回必须为 JSON 对象"]
    if not isinstance(obj.get("passed"), bool):
        return ["passed 必须为布尔值"]
    if not isinstance(obj.get("hard_issues"), list):
        return ["hard_issues 必须为数组"]
    return []


async def _run_semantic_audit_async(
    script_text: str,
    *,
    reference_prompt: str,
    duration: str,
    program_issues: list[dict[str, str]],
) -> tuple[bool, list[dict[str, str]], list[str], bool]:
    """第 2 层轻量模型审核（关闭联网、2-3s）。超时或异常时重试 1 次，仍失败时明确返回 audit_ok=False（不误判 passed）。"""
    lo, hi = get_duration_word_bounds(duration)
    prog_text = (
        "\n".join(
            f"- [{it.get('type', 'issue')}] {it.get('reason', '')}（建议：{it.get('fix', '')}）"
            for it in program_issues
        )
        if program_issues
        else "（无）"
    )
    user_prompt = "\n\n".join(
        [
            wrap_xml_block("任务", "脚本入库前轻量质检"),
            wrap_xml_block(
                "时长与字数",
                f"目标时长：{duration}\n推荐脚本正文字数：{lo}～{hi} 字\n当前脚本正文字数：{count_spoken_body_chars(script_text)} 字",
            ),
            wrap_xml_block("程序初筛命中", prog_text),
            wrap_xml_block("可用参考事实", (reference_prompt or "")[:6000] or "（无）"),
            wrap_xml_block("待检脚本", script_text),
            "请按系统提示词的标准快速审查，只输出 JSON。",
        ]
    )
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            obj, _ = await asyncio.wait_for(
                request_audit_json(
                    [
                        {"role": "system", "content": GUARD_AUDIT_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    validate=_validate_guard_audit_json,
                    task_type="text",
                    long_context=False,
                    max_repair_rounds=1,
                    trace_name="script_guard_audit",
                ),
                timeout=GUARD_AUDIT_TIMEOUT_SEC,
            )
            hard = [
                {
                    "type": str(it.get("type") or "compliance"),
                    "reason": str(it.get("reason") or "").strip(),
                    "fix": str(it.get("fix") or "").strip(),
                }
                for it in (obj.get("hard_issues") or [])
                if isinstance(it, dict) and str(it.get("reason") or "").strip()
            ]
            soft = [str(w).strip() for w in (obj.get("soft_warnings") or []) if str(w).strip()]
            return (len(hard) == 0), hard, soft, True
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                logger.warning("脚本入库前语义质检第 1 次异常，准备重试: %s", exc)
    logger.warning("脚本入库前语义质检连续异常（标记 audit_error，不误判 passed）: %s", last_exc)
    return False, [], ["自动语义复核超时或异常，请人工复核事实与合规表述"], False


async def _rewrite_script_once_async(
    script_text: str,
    *,
    issues: list[dict[str, str]],
    reference_prompt: str,
    duration: str,
) -> str:
    lo, hi = get_duration_word_bounds(duration)
    issues_text = "\n".join(
        f"{i + 1}. [{it.get('type', 'issue')}] {it.get('reason', '')} -> 修改要求：{it.get('fix', '')}"
        for i, it in enumerate(issues)
    )
    user_msg = "\n\n".join(
        [
            wrap_xml_block("任务", "脚本定向修复"),
            wrap_xml_block("时长与字数", f"{duration}（脚本正文严格控制在 {lo}～{hi} 字之间）"),
            wrap_xml_block("必须修复的问题清单", issues_text),
            wrap_xml_block("可用参考事实", (reference_prompt or "")[:6000] or "（无）", {"说明": "严禁编造事实以外的数据或信源"}),
            wrap_xml_block("待修改原脚本", script_text),
            "请仅修复上述硬性问题，保留其余合理表达，严格按「标题：」「发布文案与话题：」「脚本正文：」三段纯口播格式输出。",
        ]
    )
    rewritten, _ = await asyncio.wait_for(
        complete_model_async(
            [
                {"role": "system", "content": GUARD_REWRITE_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            task_type="text",
            json_mode=False,
            long_context=False,
            temperature=0.3,
        ),
        timeout=GUARD_REWRITE_TIMEOUT_SEC,
    )
    return (rewritten or "").strip()


async def review_and_repair_script_async(
    script_text: str,
    *,
    reference_prompt: str,
    duration: str,
    category: str = "",
    base_warnings: list[str] | None = None,
    enable_semantic_audit: bool = True,
) -> dict[str, Any]:
    """执行「程序检查 → 轻量语义审核 → 最多 1 轮定向修复 → 复核」闭环。"""
    started = time.perf_counter()
    current_text = script_text
    warnings: list[str] = list(base_warnings or [])
    repair_rounds = 0

    prog_issues = run_programmatic_checks(current_text, duration=duration, category=category)
    sem_issues: list[dict[str, str]] = []
    audit_ok = True
    if enable_semantic_audit:
        _, sem_issues, soft, audit_ok = await _run_semantic_audit_async(
            current_text,
            reference_prompt=reference_prompt,
            duration=duration,
            program_issues=prog_issues,
        )
        for w in soft:
            if w not in warnings:
                warnings.append(w)

    # 合并硬性问题（按 reason 去重）
    all_hard: list[dict[str, str]] = []
    seen_reasons: set[str] = set()
    for it in prog_issues + sem_issues:
        r = it.get("reason", "")
        if r and r not in seen_reasons:
            seen_reasons.add(r)
            all_hard.append(it)

    # 仅存在硬性问题时触发最多 1 轮定向修复 + 复核
    if all_hard and MAX_REPAIR_ATTEMPTS > 0:
        try:
            rewritten = await _rewrite_script_once_async(
                current_text,
                issues=all_hard,
                reference_prompt=reference_prompt,
                duration=duration,
            )
            if rewritten and len(rewritten) >= 40:
                repair_rounds = 1
                current_text = rewritten
                # 复核：程序硬检 + 若之前有合规/事实硬问题则再做 1 次快速语义复核
                re_prog = run_programmatic_checks(current_text, duration=duration, category=category)
                re_sem: list[dict[str, str]] = []
                if enable_semantic_audit and any(it.get("type") in ("compliance", "fact") for it in all_hard):
                    _, re_sem, soft2, re_ok = await _run_semantic_audit_async(
                        current_text,
                        reference_prompt=reference_prompt,
                        duration=duration,
                        program_issues=re_prog,
                    )
                    audit_ok = audit_ok and re_ok
                    for w in soft2:
                        if w not in warnings:
                            warnings.append(w)
                all_hard = re_prog + re_sem
        except Exception as exc:
            logger.warning("脚本定向修复失败: %s", exc)

    # P0 阻断：若修复后仍存在合规红线硬违规，禁止静默交付违规脚本
    remaining_compliance = [it for it in all_hard if it.get("type") == "compliance"]
    if remaining_compliance:
        reasons = "；".join(it.get("reason", "") for it in remaining_compliance[:2])
        logger.error("脚本合规红线修复后仍未通过，已阻断交付: %s", reasons)
        raise ValueError(f"生成的脚本未通过合规底线审核（{reasons}），请调整参考资料或重试")

    if not audit_ok:
        quality_status = "audit_error"
    elif all_hard:
        quality_status = "needs_review"
    else:
        quality_status = "passed"
    if all_hard:
        for it in all_hard[:3]:
            msg = f"待人工确认：{it['reason']}"
            if msg not in warnings:
                warnings.append(msg)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "脚本入库前质检完成 (%dms): status=%s body_chars=%d repairs=%d hard_remaining=%d warnings=%d",
        elapsed_ms,
        quality_status,
        count_spoken_body_chars(current_text),
        repair_rounds,
        len(all_hard),
        len(warnings),
    )
    return {
        "text": current_text,
        "quality_status": quality_status,
        "repair_rounds": repair_rounds,
        "body_chars": count_spoken_body_chars(current_text),
        "warnings": warnings,
    }
