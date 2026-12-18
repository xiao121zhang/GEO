"""04 脚本生成业务逻辑：FormData 解析、多格式文档提取、模型降级调用与历史持久化。"""

import asyncio
from difflib import SequenceMatcher
import hashlib
import io
import json
import logging
import re
import time

import config
from app.audit_client import complete_model_async
from app.doc_parser import MAX_DOC_CHARS, extract_document_text
from app.prompts import SCRIPT_FRAMEWORKS, SCRIPT_SYSTEM_PROMPT, build_script_user_prompt
from app.reference_compiler import compile_reference_async, join_reference, split_reference
from app.rule_compiler import format_rules_for_stage
from app.runtime import get_doc_semaphore, get_request_id, track_event
from app.script_quality import InsufficientReference, ScriptQuality, ScriptQualityError
from app.storage import (
    list_rule_documents,
    normalize_task_id,
    normalize_user_id,
    save_generated_scripts,
    save_rule_document,
)

logger = logging.getLogger(__name__)

ALLOWED_DURATIONS = ("60秒", "90秒", "120秒")
MIN_CUSTOM_DURATION_SEC = 5
MAX_CUSTOM_DURATION_SEC = 1800
ALLOWED_COUNTS = (1, 2, 3)
SCRIPT_GENERATION_DEADLINE_SEC = 120.0

# 进程级脚本生成幂等去重表（防止同一用户短时间重复连点同一套输入）
_SCRIPT_GEN_INFLIGHT: dict[str, asyncio.Task[dict]] = {}


def normalize_duration(raw: str) -> str:
    """规范化视频时长：支持 60秒/90秒/120秒 及 5~1800 秒自定义时长（如 45 / 45s / 45秒）。"""
    text = (raw or "").strip() or "60秒"
    if text in ALLOWED_DURATIONS:
        return text
    match = re.fullmatch(r"(\d+)\s*(?:秒|s|S)?", text)
    if not match:
        raise ValueError(
            f"duration 仅支持 {' / '.join(ALLOWED_DURATIONS)} 或 "
            f"{MIN_CUSTOM_DURATION_SEC}～{MAX_CUSTOM_DURATION_SEC} 秒的自定义时长"
        )
    seconds = int(match.group(1))
    if seconds < MIN_CUSTOM_DURATION_SEC or seconds > MAX_CUSTOM_DURATION_SEC:
        raise ValueError(
            f"自定义视频时长需在 {MIN_CUSTOM_DURATION_SEC}～{MAX_CUSTOM_DURATION_SEC} 秒之间"
        )
    return f"{seconds}秒"


def normalize_script_type(raw: str) -> str:
    """校验脚本框架类型：空字符串表示不指定，非空时必须在 SCRIPT_FRAMEWORKS 中。"""
    text = (raw or "").strip()
    if not text:
        return ""
    if text in SCRIPT_FRAMEWORKS:
        return text
    allowed = " / ".join(SCRIPT_FRAMEWORKS.keys())
    raise ValueError(f"不支持的脚本类型（{text}），可选值：{allowed} 或留空")


def normalize_script_output(text: str) -> str:
    """后处理脚本输出：确保「标题：」独立成行、「发布文案与话题」中的 #话题 始终另起一行，不改动脚本正文。"""
    raw = (text or "").strip()
    if not raw:
        return raw

    body_match = re.search(r"\n\s*脚本正文[：:]", raw)
    if body_match:
        header_part = raw[: body_match.start()]
        body_part = raw[body_match.start() :]
    else:
        header_part = raw
        body_part = ""

    fixed_lines: list[str] = []
    for line in header_part.splitlines():
        stripped = line.strip()
        # 若模型将「标题：xxx」写在同一行，规范化为「标题：\nxxx」
        title_inline = re.match(r"^标题[：:]\s*(.+)$", stripped)
        if title_inline:
            fixed_lines.append("标题：")
            fixed_lines.append(title_inline.group(1).strip())
            continue
        if (
            stripped
            and not stripped.startswith("#")
            and not re.match(r"^(?:标题|发布文案与话题)[：:]?$", stripped)
            and re.search(r"#[^\s#]+", stripped)
        ):
            m = re.match(r"^(.+?)\s*(#[^\s#].*)$", stripped)
            if m:
                copy_part = m.group(1).strip()
                tags_part = m.group(2).strip()
                if copy_part:
                    fixed_lines.append(copy_part)
                fixed_lines.append(tags_part)
                continue
        fixed_lines.append(line)

    return ("\n".join(fixed_lines).rstrip() + body_part).strip()


def parse_rules_json(raw: str) -> list[str]:
    """解析前端传入的 rules JSON，归一化为去重后的字符串列表。"""
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("rules 字段不是合法的 JSON 格式") from exc

    if isinstance(parsed, dict) and isinstance(parsed.get("rules"), list):
        parsed = parsed["rules"]
    if not isinstance(parsed, list):
        raise ValueError("rules 字段必须是 JSON 数组")

    result: list[str] = []
    for item in parsed:
        text = ""
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            for key in ("title", "name", "rule", "text", "content"):
                if isinstance(item.get(key), str) and item[key].strip():
                    text = item[key].strip()
                    break
        if text and text not in result:
            result.append(text)
    return result


def _merge_reference(reference_text: str, file_text: str, filename: str) -> tuple[str, bool]:
    parts = split_reference(reference_text)
    label = "主推" if "主推" in parts else "资料"
    text, attachment = parts[label], file_text.strip()
    if text == "（见附件）":
        text = ""
    if attachment and attachment not in text:
        text = attachment if text in attachment else f"{text}\n\n【附件参考资料：{filename}】\n{attachment}"
    parts[label] = text
    if "主推" in parts and not all(parts.values()):
        raise ValueError("请补充主推和对比产品的参考资料")
    original_size = sum(map(len, parts.values()))
    merged = join_reference(parts, MAX_DOC_CHARS)
    truncated = sum(map(len, split_reference(merged).values())) < original_size
    if truncated:
        logger.warning("合并后的参考资料共 %d 字，已按来源分配截断额度", original_size)
        merged += f"\n\n[注：参考资料总计 {original_size} 字，已按来源截断至 {MAX_DOC_CHARS} 字以内]"
    return merged, truncated


def _build_mock_script(
    target_question: str,
    merged_reference: str,
    requirements: str,
    duration: str,
    rules_list: list[str],
    index: int,
) -> str:
    openings = [
        "挑选时先看使用场景，再核对影响体验的规格。",
        "适合自己的配置，取决于日常最常用的功能。",
        "预算有限时，优先考虑每天都能用到的功能。",
    ]
    opening = openings[index % len(openings)]
    topic = target_question or "好物选购指南"
    body_ref = merged_reference or "从日常真实需求出发，把核心参数和适用场景一次讲透。"
    return (
        f"标题：\n"
        f"{topic}值不值得买？看完再决定\n\n"
        f"发布文案与话题：\n"
        "选购时哪些规格真正影响体验？\n\n"
        f"#好物推荐 #选购攻略 #实用干货\n\n"
        f"脚本正文：\n"
        f"{opening}\n\n"
        f"{body_ref}\n\n"
        "把预算和使用习惯对照起来，选择就更清楚了。"
    )


def _extract_spoken_body(text: str) -> str:
    raw = (text or "").strip()
    m = re.search(r"脚本正文[：:]\s*(.+)", raw, re.S)
    return m.group(1).strip() if m else raw


def _check_cross_version_similarity(scripts: list[dict]) -> list[tuple[int, int, float]]:
    """跨版本查重（<5ms）：检测多版口播正文是否高度雷同，返回相似度 > 0.80 的版本对。"""
    if len(scripts) < 2:
        return []
    bodies = [_extract_spoken_body(s.get("text") or "") for s in scripts]
    overlaps: list[tuple[int, int, float]] = []
    for i in range(len(bodies)):
        for j in range(i + 1, len(bodies)):
            if not bodies[i] or not bodies[j]:
                continue
            sim = SequenceMatcher(None, bodies[i][:1200], bodies[j][:1200]).ratio()
            if sim > 0.80:
                overlaps.append((i + 1, j + 1, round(sim, 3)))
    return overlaps


async def generate_scripts_async(
    fields: dict[str, str],
    files: dict[str, dict],
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict:
    """异步并发版脚本生成：幂等防重、统一规则预处理、无条件脱敏+预热提纯、单版隔离与跨版本查重。"""
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id or fields.get("task_id"))
    target_question = (fields.get("target_question") or "").strip()
    reference_text = (fields.get("reference_text") or "").strip()
    requirements = (fields.get("requirements") or "").strip()
    duration = normalize_duration(fields.get("duration") or "60秒")
    script_type = normalize_script_type(fields.get("script_type") or "")
    raw_count = (fields.get("count") or "1").strip()
    raw_rules = fields.get("rules") or "[]"

    try:
        count = int(raw_count)
    except ValueError as exc:
        raise ValueError("count 必须为整数（1 / 2 / 3）") from exc
    if count not in ALLOWED_COUNTS:
        raise ValueError("count 仅支持 1 / 2 / 3")

    ref_file = files.get("reference_file")
    parsed_doc = None
    if ref_file:
        async with get_doc_semaphore():
            parsed_doc = await asyncio.to_thread(
                extract_document_text, ref_file["filename"], ref_file["content"]
            )
        await asyncio.to_thread(
            save_rule_document,
            parsed_doc["filename"],
            parsed_doc["text"],
            tid,
            "reference",
            uid,
        )
        logger.info(
            "参考文档解析完成: task=%s file=%s ext=%s chars=%d truncated=%s",
            tid,
            parsed_doc["filename"],
            parsed_doc["ext"],
            parsed_doc["char_count"],
            parsed_doc["truncated"],
        )

    merged_reference, merged_truncated = _merge_reference(
        reference_text,
        parsed_doc["text"] if parsed_doc else "",
        parsed_doc["filename"] if parsed_doc else "",
    )
    reference_truncated = bool((parsed_doc and parsed_doc["truncated"]) or merged_truncated)

    if not merged_reference:
        raise ValueError("请填写参考资料或上传参考资料文件")

    rules_list = parse_rules_json(raw_rules)
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)

    model_chain = config.get_model_chain("text")

    # 进程级幂等防重（仅真实生产链路启用，避免连点重复跑整批 LLM）
    inflight_key = ""
    if model_chain:
        sig = hashlib.sha256(
            json.dumps(
                [
                    uid,
                    tid,
                    target_question,
                    merged_reference,
                    requirements,
                    duration,
                    script_type,
                    count,
                    rules_list,
                    [d["filename"] for d in rule_docs],
                ],
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        inflight_key = f"{uid}:{tid}:{sig}"
        existing_task = _SCRIPT_GEN_INFLIGHT.get(inflight_key)
        if existing_task is not None and not existing_task.done():
            logger.info("脚本生成命中幂等防重，等待已有请求完成: key=%s", inflight_key)
            return dict(await asyncio.shield(existing_task))

    async def _execute_batch() -> dict:
        batch_start = time.monotonic()
        deadline_monotonic = batch_start + SCRIPT_GENERATION_DEADLINE_SEC

        # 整个请求只做一次素材与规则准备
        preformatted_rules = format_rules_for_stage(rule_docs, stage="script").payload if rule_docs else []

        try:
            compiled_ref = await asyncio.wait_for(
                compile_reference_async(merged_reference), timeout=deadline_monotonic - time.monotonic()
            )
        except asyncio.TimeoutError as exc:
            raise ScriptQualityError("参考资料准备超时，请稍后重试") from exc
        effective_reference = compiled_ref["prompt_text"]
        quality = ScriptQuality(compiled_ref["sources"], compiled_ref["data"], script_type)
        ref_compile_status = compiled_ref["status"]

        logger.info("脚本素材准备: task=%s status=%s elapsed_ms=%d", tid, ref_compile_status,
                    int((time.monotonic() - batch_start) * 1000))
        logger.info(
            "开始异步并发生成脚本: task=%s target=%s duration=%s script_type=%s "
            "count=%d rule_docs=%d extra_rules=%d ref_chars=%d effective_ref_chars=%d ref_status=%s model_chain=%s",
            tid,
            target_question[:40] if target_question else "-",
            duration,
            script_type or "-",
            count,
            len(rule_docs),
            len(rules_list),
            len(merged_reference),
            len(effective_reference),
            ref_compile_status,
            [f"{m['provider']}:{m['model']}" for m in model_chain] or ["mock"],
        )

        async def _call(messages: list[dict], i: int, attempt: int, *, review: bool = False) -> tuple[str, str]:
            stage = "审读" if review else ("重写" if attempt else "创作")
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0:
                raise ScriptQualityError("脚本生成超时，请稍后重试")
            started = time.perf_counter()
            model_tag = "chain:text"
            status = "error"
            try:
                # 外层限制包括排队、网关重试与供应商降级，内层限制单次请求。
                content, model_tag = await asyncio.wait_for(
                    complete_model_async(
                        messages, task_type="text", json_mode=review, temperature=0 if review else 0.7,
                        web_search_enabled=False, timeout_sec=min(60.0, remaining),
                    ), timeout=remaining,
                )
                status = "ok"
                return content, model_tag
            except asyncio.TimeoutError as exc:
                raise ScriptQualityError(f"脚本{stage}超时，请稍后重试") from exc
            finally:
                elapsed = int((time.perf_counter() - started) * 1000)
                provider, _, model = model_tag.partition(":")
                logger.info("脚本%s: task=%s version=%d/%d attempt=%d status=%s model=%s elapsed_ms=%d",
                            stage, tid, i + 1, count, attempt + 1, status, model_tag, elapsed)
                track_event("llm_call", status=status, stage=stage, task_id=tid, duration_ms=elapsed,
                            provider=provider, model=model, script_index=i + 1, attempt=attempt + 1)

        async def _generate_one(i: int) -> dict:
            model_tag = "mock:mock"
            if model_chain:
                user_prompt = build_script_user_prompt(
                    target_question=target_question, merged_reference=effective_reference,
                    requirements=requirements, duration=duration, rules_list=rules_list,
                    index=i, total=count, preformatted_rules=preformatted_rules, script_type=script_type,
                )
                messages = [{"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt}]
                for attempt in range(2):
                    text, model_tag = await _call(messages, i, attempt)
                    try:
                        text = quality.prepare(normalize_script_output(text))
                    except ValueError as exc:
                        fixes = [str(exc)]
                    else:
                        raw, _ = await _call(quality.messages(text, target_question, requirements), i, attempt, review=True)
                        fixes = quality.review(text, raw)
                    if not fixes:
                        break
                    logger.warning("脚本校验未通过: task=%s version=%d attempt=%d reason=%.240s",
                                   tid, i + 1, attempt + 1, fixes)
                    if attempt:
                        raise ScriptQualityError("脚本重写后仍未通过质量校验，请核对资料后重试")
                    messages = [*messages, {"role": "assistant", "content": text}, {
                        "role": "user", "content": "仅修正以下问题，保留有依据的内容，重新输出完整三段脚本：\n" + "\n".join(fixes),
                    }]
            else:
                text = _build_mock_script(target_question, effective_reference, requirements, duration, rules_list, i)
                try:
                    text = quality.prepare(normalize_script_output(text))
                except ValueError as exc:
                    raise ScriptQualityError("模拟脚本未通过输出校验") from exc
            provider, _, model = model_tag.partition(":")
            return {
                "target": target_question, "duration": duration, "text": text, "rules_used": rules_list,
                "mode": "llm" if model_chain else "mock", "provider": provider if model else "llm",
                "model": model or model_tag,
            }

        raw_outcomes = await asyncio.gather(*(_generate_one(i) for i in range(count)), return_exceptions=True)

        scripts: list[dict] = []
        failures = []
        for idx, outcome in enumerate(raw_outcomes):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, Exception):
                logger.warning("脚本生成失败: task=%s version=%d/%d reason=%s: %s",
                               tid, idx + 1, count, type(outcome).__name__, outcome)
                failures.append(outcome)
            else:
                scripts.append(outcome)

        if not scripts:
            for failure in failures:
                if isinstance(failure, (InsufficientReference, ScriptQualityError)):
                    raise failure
            raise ScriptQualityError("脚本生成服务暂时不可用，请稍后重试")

        # 跨版本查重（<5ms）
        overlaps = _check_cross_version_similarity(scripts)
        if overlaps:
            logger.warning("检测到多版本脚本正文高度雷同: task=%s overlaps=%s", tid, overlaps)

        overall_mode = "llm" if scripts and all(s["mode"] == "llm" for s in scripts) else "mock"
        used_providers: list[str] = []
        for s in scripts:
            tag = f"{s['provider']}:{s['model']}"
            if tag not in used_providers:
                used_providers.append(tag)

        req_id = get_request_id()
        saved_ids = await asyncio.to_thread(
            save_generated_scripts,
            request_id=req_id,
            duration=duration,
            rule_files=[d["filename"] for d in rule_docs],
            extra_rules=rules_list,
            reference_filename=merged_reference or None,
            requirements=requirements,
            scripts=scripts,
            task_id=tid,
            user_id=uid,
        )
        for item, sid in zip(scripts, saved_ids):
            item["id"] = sid

        return {
            "ok": True,
            "task_id": tid,
            "mode": overall_mode,
            "models_used": used_providers,
            "saved_ids": saved_ids,
            "received": {
                "target_question": target_question,
                "has_reference_file": bool(ref_file),
                "reference_filename": parsed_doc["filename"] if parsed_doc else None,
                "reference_truncated": reference_truncated,
                "duration": duration,
                "script_type": script_type,
                "count": count,
                "rules_count": len(rules_list),
                "rule_files_count": len(rule_docs),
            },
            "scripts": scripts,
        }

    if inflight_key:
        task = asyncio.create_task(_execute_batch())
        _SCRIPT_GEN_INFLIGHT[inflight_key] = task
        try:
            return dict(await task)
        finally:
            if _SCRIPT_GEN_INFLIGHT.get(inflight_key) is task:
                _SCRIPT_GEN_INFLIGHT.pop(inflight_key, None)

    return await _execute_batch()


def build_script_docx_bytes(text: str, title: str = "") -> bytes:
    """将脚本正文生成为排版清晰的 Word (.docx) 二进制字节流。"""
    import docx
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = docx.Document()
    normal_style = document.styles["Normal"]
    normal_style.font.name = "Microsoft YaHei"
    normal_style.font.size = Pt(11)
    normal_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    if title.strip():
        heading = document.add_heading(title.strip(), level=1)
        for run in heading.runs:
            run.font.name = "Microsoft YaHei"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    section_headers = ("标题：", "标题:", "发布文案与话题：", "发布文案与话题:", "脚本正文：", "脚本正文:")
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        p = document.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.35
        run = p.add_run(line)
        run.font.name = "Microsoft YaHei"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        if line in section_headers or line.startswith(("标题：", "标题:", "发布文案与话题", "脚本正文")):
            run.bold = True
            run.font.size = Pt(12)

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()
