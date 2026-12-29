"""GEO 脚本诊断引擎（带行号定位、4 级 JSON 自愈、防提示注入、四态分类）。"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from app.core.llm_client import request_audit_json
from app.documents.rule_compiler import _SCRIPT_UNCONTROLLABLE_RE, format_rules_for_stage
from app.core.runtime import log_ref, track_event
from app.core.storage import list_rule_documents, normalize_user_id, save_script_diagnosis
from app.core.task_scope import normalize_task_id
from app.prompts.diagnosis import (
    SCRIPT_DIAG_SYSTEM_PROMPT,
    SHOOTING_SHEET_SYSTEM_PROMPT,
    build_script_diag_user_prompt,
    build_shooting_sheet_user_prompt,
)

logger = logging.getLogger(__name__)

def _clean_rule_doc_for_script(markdown_text: str) -> str:
    """规则编译失败/跳过时的通用轻量回退清洗：去除未完成待办行并压缩多余空行。"""
    raw = (markdown_text or "").strip()
    if not raw:
        return ""
    lines = [
        ln
        for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if not ln.strip().startswith("☐ ")
    ]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return (cleaned or raw)[:20000]


def _extract_item_rule_id(it: dict[str, Any]) -> str:
    raw_id = str(it.get("rule_id") or "").strip().upper()
    m = re.search(r"[RM]\d{3}", raw_id)
    if m:
        return m.group(0)
    m2 = re.search(r"\[?([RM]\d{3})\]?", str(it.get("rule") or "").upper())
    return m2.group(1) if m2 else ""


def _validate_script_review(obj: dict[str, Any], required_rule_ids: list[str] | None = None) -> list[str]:
    issues: list[str] = []
    items = obj.get("items")
    if not isinstance(items, list) or not items:
        issues.append("items 必须为非空数组")
        return issues

    seen_ids: set[str] = set()
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            issues.append(f"items[{idx}] 必须是对象")
            continue
        rid = _extract_item_rule_id(it)
        if rid:
            seen_ids.add(rid)
        if not str(it.get("rule") or "").strip():
            issues.append(f"items[{idx}].rule 不能为空")
        if not isinstance(it.get("ok"), bool):
            issues.append(f"items[{idx}].ok 必须是布尔值 true/false")
        if not str(it.get("why") or "").strip():
            issues.append(f"items[{idx}].why 不能为空")
        advice_val = str(it.get("advice") or "").strip()
        if not advice_val:
            issues.append(f"items[{idx}].advice 不能为空")
        elif it.get("ok") is False and advice_val in ("保留当前表达。", "保留当前表达", "保留", "无"):
            issues.append(f"items[{idx}] 为 ok=false 时 advice 必须给出具体修改建议，不能写「保留当前表达」")

    if required_rule_ids:
        missing = [rid for rid in required_rule_ids if rid not in seen_ids]
        if missing:
            issues.append(
                f"遗漏了必须核查的核心/一票否决规则编号：{', '.join(missing)}，请补齐并在每条结果填写对应 rule_id"
            )
    return issues


_INTERNAL_LINE_TAG_RE = re.compile(
    r"[（(\[]\s*(?:L\d+(?:\s*[-–~～、,，]\s*L?\d+)*|[RM]\d{3})\s*[）)\]]"
    r"|(?<![A-Za-z0-9])(?:L\d+(?:\s*[-–~～]\s*L?\d+)?(?:行)?|[RM]\d{3})(?![A-Za-z0-9])"
)
_UNVERIFIABLE_WHY_RE = re.compile(
    r"无法(?:从|仅从|仅凭|直接)?[^，。；]{0,14}(?:核实|核查|观测|确认|判定|判断)"
    r"|(?:需|须|待)(?:人工|成片|发布|后期|拍摄|线下|工具)[^，。；]{0,10}(?:核对|核查|核实|确认|检查|检测)"
    r"|仅凭脚本(?:文本)?无法"
)
_STATUS_PRIORITY = {"issue": 3, "unverifiable": 2, "optional": 1, "pass": 0}


def _parse_valid_line(val: Any, min_line: int, max_line: int) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None
    if n < min_line or n > max_line:
        return None
    return n


def _strip_internal_line_tags(text: str) -> str:
    """移除模型偶发带出的 L1/L2/L1-L3 等内部行号代号，保持业务可读性。"""
    cleaned = _INTERNAL_LINE_TAG_RE.sub("", str(text or ""))
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"([，。；：、])\1+", r"\1", cleaned)
    return cleaned.strip(" ，、；：")


def _rule_dedup_key(rule_name: str) -> str:
    """提取规范化规则名，用于拦截同名规则被拆成多条（如既判 true 又判 false）。"""
    body = re.sub(r"[（(][^）)]*[）)]", "", rule_name)
    body = re.split(r"[：:]", body, maxsplit=1)[0]
    return re.sub(r"[\s\-_·、，。]+", "", body).lower()


def _normalize_script_items(
    items: list[dict[str, Any]],
    *,
    min_line: int = 1,
    max_line: int = 1,
    bonus_rule_ids: set[str] | list[str] | None = None,
) -> list[dict[str, Any]]:
    bonus_set = set(bonus_rule_ids or ())
    raw_rows: list[tuple[str, str, str, dict[str, Any]]] = []
    for idx, item in enumerate(items):
        ok = bool(item.get("ok"))
        rule_id = _extract_item_rule_id(item)
        why_str = _strip_internal_line_tags(str(item.get("why") or ""))
        advice_str = _strip_internal_line_tags(str(item.get("advice") or ("保留当前表达。" if ok else "")))
        rule_name = re.sub(r"^\[?[RM]\d{3}\]?\s*", "", str(item.get("rule") or f"规则项 {idx + 1}").strip()).strip()
        status = "pass" if ok else "issue"

        if not ok and rule_id and rule_id in bonus_set:
            status = "optional"
            if advice_str and not advice_str.startswith(("可选优化：", "可选优化:", "建议优化：")):
                advice_str = f"可选优化：{re.sub(r'^必须(?:立即)?整改[：:]?', '', advice_str).strip()}"

        # 确定性兜底 1：说明文字明确指出无法核实/需人工或成片核实时，归类为 unverifiable 且禁止标为 ok=True
        if _UNVERIFIABLE_WHY_RE.search(why_str):
            ok = False
            status = "unverifiable"
        # 确定性兜底 2：明确的账号/发布/成片/查重等文本不可控项，归类为 unverifiable
        if _SCRIPT_UNCONTROLLABLE_RE.search(rule_name):
            if ok:
                why_str = "该项属于账号、发布或外部查重维度，单篇脚本文本无法客观核验。"
                if advice_str in ("", "保留当前表达。", "保留当前表达"):
                    advice_str = "该项无法仅凭脚本文本判定，请在拍摄、剪辑或发布前另行核实。"
            ok = False
            status = "unverifiable"

        # 仅当模型返回有效行号时才附带行号定位；无有效行号时保留 None，不强行定位到第 1 行
        ls = _parse_valid_line(item.get("line_start"), min_line, max_line)
        le = _parse_valid_line(item.get("line_end"), min_line, max_line) if ls is not None else None
        if ls is not None:
            le = max(ls, le) if le is not None else ls

        base_loc = str(item.get("loc") or "全文").strip()
        if ls is not None:
            line_hint = f"第{ls}行" if ls == le else f"第{ls}-{le}行"
            loc_display = f"{base_loc} · {line_hint}" if "第" not in base_loc else base_loc
        else:
            loc_display = base_loc

        name_key = _rule_dedup_key(rule_name)
        dedup_key = rule_id or name_key
        raw_rows.append(
            (
                dedup_key,
                name_key,
                rule_id,
                {
                    "rule": rule_name,
                    "loc": loc_display,
                    "line_start": ls,
                    "line_end": le,
                    "ok": ok,
                    "status": status,
                    "why": why_str,
                    "advice": advice_str,
                },
            )
        )

    # 确定性兜底 3：按 rule_id 去重，并合并跨来源（上传 Rxxx vs 手动 Mxxx）同名重复规则
    deduped: list[dict[str, Any]] = []
    deduped_rids: list[str] = []
    key_to_idx: dict[str, int] = {}
    name_to_idx: dict[str, int] = {}

    def _merge_rows(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
        if _STATUS_PRIORITY.get(incoming["status"], 0) > _STATUS_PRIORITY.get(existing["status"], 0):
            return dict(incoming)
        if not incoming["ok"] and not existing["ok"]:
            if incoming["why"] and incoming["why"] not in existing["why"]:
                existing["why"] = f"{existing['why']}；{incoming['why']}"
            if incoming["advice"] and incoming["advice"] not in existing["advice"]:
                existing["advice"] = f"{existing['advice']}；{incoming['advice']}"
            if incoming["line_start"] is not None:
                existing["line_start"] = (
                    min(existing["line_start"], incoming["line_start"])
                    if existing["line_start"] is not None
                    else incoming["line_start"]
                )
            if incoming["line_end"] is not None:
                existing["line_end"] = (
                    max(existing["line_end"], incoming["line_end"])
                    if existing["line_end"] is not None
                    else incoming["line_end"]
                )
        return existing

    for key, name_key, curr_rid, row in raw_rows:
        target_idx: int | None = None
        if key and key in key_to_idx:
            target_idx = key_to_idx[key]
        elif name_key and name_key in name_to_idx:
            prev_rid = deduped_rids[name_to_idx[name_key]]
            if not prev_rid or not curr_rid or prev_rid[:1] != curr_rid[:1]:
                target_idx = name_to_idx[name_key]

        if target_idx is None:
            idx_new = len(deduped)
            if key:
                key_to_idx[key] = idx_new
            if name_key and name_key not in name_to_idx:
                name_to_idx[name_key] = idx_new
            deduped.append(row)
            deduped_rids.append(curr_rid)
            continue

        deduped[target_idx] = _merge_rows(deduped[target_idx], row)
    return deduped


def _validate_shooting_sheet(obj: dict[str, Any]) -> list[str]:
    items = obj.get("items")
    if not isinstance(items, list) or not items:
        return ["items 必须为非空数组"]
    issues: list[str] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            issues.append(f"items[{idx}] 必须是对象")
            continue
        if not str(it.get("name") or "").strip():
            issues.append(f"items[{idx}].name 不能为空")
        if not str(it.get("desc") or "").strip() and not str(it.get("task") or "").strip():
            issues.append(f"items[{idx}] 缺少 desc 或 task")
    return issues


async def generate_shooting_sheet_async(
    *,
    script_text: str = "",
    extra_rules: list[str] | None = None,
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """完全由 LLM 根据定稿脚本与规则文档生成结构化拍摄执行清单（仅限制 JSON 输出格式）。"""
    started = time.perf_counter()
    tid = normalize_task_id(task_id)
    uid = normalize_user_id(user_id)
    logger.info("拍摄清单生成开始: task=%s chars=%d manual_rules=%d", tid, len(script_text or ""), len(extra_rules or []))
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)
    manual_rules = [str(r).strip() for r in (extra_rules or []) if str(r).strip()]
    clean_script = (script_text or "").strip()

    if not clean_script and not rule_docs and not manual_rules:
        raise ValueError("请先提供定稿脚本或上传自定义规则文档，再生成拍摄执行清单")

    stage_rules = format_rules_for_stage(
        rule_docs,
        stage="shooting",
        fallback_cleaner=_clean_rule_doc_for_script,
    )
    rules_payload = stage_rules.payload
    active_rule_ids = stage_rules.required_ids
    user_prompt = build_shooting_sheet_user_prompt(
        clean_script=clean_script,
        rules_payload=rules_payload,
        manual_rules=manual_rules,
    )
    logger.debug(
        "拍摄清单参数就绪: user=%s task=%s script_chars=%d rule_docs=%d compiled_ids=%d manual_rules=%d",
        log_ref(uid),
        tid,
        len(clean_script),
        len(rules_payload),
        len(active_rule_ids),
        len(manual_rules),
    )

    obj, model_used = await request_audit_json(
        [
            {"role": "system", "content": SHOOTING_SHEET_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        validate=_validate_shooting_sheet,
        task_type="text",
        long_context=True,
        max_repair_rounds=2,
        trace_name="shooting_sheet",
        task_id=tid,
    )

    items = [
        {
            "id": f"shot_{idx + 1}",
            "pos": str(it.get("pos") or "全片").strip(),
            "name": str(it.get("name") or f"核对项 {idx + 1}").strip(),
            "source": str(it.get("source") or "脚本").strip(),
            "desc": str(it.get("desc") or "").strip(),
            "task": str(it.get("task") or "").strip(),
            "ref": str(it.get("ref") or "").strip(),
        }
        for idx, it in enumerate(obj["items"])
    ]
    total_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "拍摄执行清单生成完成 (%dms): user=%s task=%s model=%s items=%d",
        total_ms,
        log_ref(uid),
        tid,
        model_used,
        len(items),
    )
    track_event(
        "shooting_sheet_generate",
        status="ok",
        task_id=tid,
        duration_ms=total_ms,
        user_id=uid,
        model=model_used,
        items_count=len(items),
    )
    return {
        "ok": True,
        "model": model_used,
        "rule_files": [d["filename"] for d in rule_docs],
        "items": items,
    }


async def diagnose_script_async(
    *,
    script_text: str,
    extra_rules: list[str] | None = None,
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """结构化单篇脚本诊断：单次规则筛选编号、带行号输入、4 级 JSON 自愈与四态分类。"""
    text = str(script_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ValueError("脚本内容为空，请先输入或选择需要诊断的脚本")

    started = time.perf_counter()
    tid = normalize_task_id(task_id)
    uid = normalize_user_id(user_id)
    logger.info("脚本诊断开始: task=%s chars=%d manual_rules=%d", tid, len(script_text or ""), len(extra_rules or []))
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)
    manual_rules = [str(r).strip() for r in (extra_rules or []) if str(r).strip()]
    if len(manual_rules) > 20:
        raise ValueError("手动补充规则最多支持 20 条，请精简后再试")
    for idx_m, mr in enumerate(manual_rules, start=1):
        if len(mr) > 300:
            raise ValueError(f"第 {idx_m} 条手动补充规则超过 300 字上限，请精简后再试")

    raw_rule_chars = sum(len(d.get("markdown_text") or "") for d in rule_docs)
    stage_rules = format_rules_for_stage(
        rule_docs,
        stage="script",
        fallback_cleaner=_clean_rule_doc_for_script,
        skip_script_unverifiable=True,
    )
    rules_payload = stage_rules.payload
    active_rule_ids = stage_rules.required_ids
    bonus_rule_ids = stage_rules.bonus_ids
    skipped_rules = stage_rules.skipped_rules

    # 为手动补充规则分配请求内稳定编号 M001/M002... 并纳入必检覆盖校验
    numbered_manual_rules: list[str] = []
    manual_rule_ids: list[str] = []
    for idx_m, mr in enumerate(manual_rules, start=1):
        mid = f"M{idx_m:03d}"
        manual_rule_ids.append(mid)
        numbered_manual_rules.append(f"[{mid}] {mr}")
    required_rule_ids = list(active_rule_ids) + manual_rule_ids
    clean_rule_chars = sum(len(r["content"]) for r in rules_payload)

    raw_lines = text.split("\n")
    total_lines = len(raw_lines)
    numbered_script = "\n".join(f"L{ln}: {content}" for ln, content in enumerate(raw_lines, start=1))

    logger.debug(
        "脚本诊断参数就绪: user=%s task=%s chars=%d lines=%d rule_docs=%d compiled_ids=%d bonus_ids=%d skipped=%d raw_rule_chars=%d clean_rule_chars=%d manual_rules=%d",
        log_ref(uid),
        tid,
        len(text),
        total_lines,
        len(rules_payload),
        len(active_rule_ids),
        len(bonus_rule_ids),
        len(skipped_rules),
        raw_rule_chars,
        clean_rule_chars,
        len(manual_rules),
    )

    user_prompt = build_script_diag_user_prompt(
        rules_payload=rules_payload,
        numbered_manual_rules=numbered_manual_rules,
        numbered_script=numbered_script,
        total_lines=total_lines,
    )

    try:
        obj, model_used = await request_audit_json(
            [
                {"role": "system", "content": SCRIPT_DIAG_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            validate=lambda obj: _validate_script_review(obj, required_rule_ids),
            task_type="text",
            long_context=True,
            max_repair_rounds=2,
            trace_name="script_diag",
            task_id=tid,
        )
    except Exception as exc:
        raise RuntimeError(f"脚本诊断大模型调用失败：{exc}") from exc

    items = _normalize_script_items(
        obj["items"],
        min_line=1,
        max_line=total_lines,
        bonus_rule_ids=bonus_rule_ids,
    )

    issues_count = sum(1 for r in items if r.get("status") == "issue")
    record_id: int | None = None
    save_warning = ""
    try:
        record_id = await asyncio.to_thread(
            save_script_diagnosis,
            script_text=text,
            rule_files=[d["filename"] for d in rule_docs],
            model_used=model_used,
            items=items,
            issues_count=issues_count,
            task_id=tid,
            user_id=uid,
        )
    except Exception:
        logger.exception("脚本诊断结果入库失败: task=%s model=%s", tid, model_used)
        save_warning = "诊断已完成，但历史记录保存失败，请稍后重试或先导出报告。"

    total_ms = int((time.perf_counter() - started) * 1000)
    optional_count = sum(1 for r in items if r.get("status") == "optional")
    unverifiable_count = sum(1 for r in items if r.get("status") == "unverifiable")
    logger.info(
        "脚本诊断完成 (%dms): saved=%s user=%s task=%s model=%s items=%d issues=%d optional=%d unverifiable=%d skipped_rules=%d",
        total_ms,
        record_id is not None,
        log_ref(uid),
        tid,
        model_used,
        len(items),
        issues_count,
        optional_count,
        unverifiable_count,
        len(skipped_rules),
    )
    track_event(
        "script_diagnose",
        status="ok" if record_id is not None else "partial",
        saved=record_id is not None,
        task_id=tid,
        duration_ms=total_ms,
        user_id=uid,
        model=model_used,
        items_count=len(items),
        issues_count=issues_count,
    )

    return {
        "ok": True,
        "status": "ok" if record_id is not None else "partial",
        "saved": record_id is not None,
        "save_warning": save_warning,
        "record_id": record_id,
        "model": model_used,
        "rule_files": [d["filename"] for d in rule_docs],
        "items": items,
    }


async def diagnose_video_async(
    *,
    title: str,
    filename: str = "",
    duration_sec: float = 60.0,
    script_text: str = "",
    video_bytes: bytes | None = None,
    video_path: Any = None,
    extra_rules: list[str] | None = None,
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """兼容旧 Python 调用；时长以视频探测结果为准。"""
    from app.diagnosis.video import diagnose_video_file_async

    if not video_bytes and video_path is None:
        raise ValueError("请先上传完整的视频文件后再进行视频诊断")
    return await diagnose_video_file_async(
        video_bytes=video_bytes,
        video_path=video_path,
        filename=filename,
        title=title,
        script_text=script_text,
        extra_rules=extra_rules,
        task_id=task_id,
        user_id=user_id,
    )
