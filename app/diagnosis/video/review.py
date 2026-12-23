from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.documents.rule_compiler import _VIDEO_OUT_OF_SCOPE_RE

from .timeline import fmt_stamp_m_ss

REVIEW_SCHEMA_VERSION = 15

_VIDEO_OUT_OF_SCOPE_WHY_RE = re.compile(
    r"属账号侧变量|属发布(?:后)?运营信息|描述文案未在证据中提供|无法从成片证据观测"
)
_VIDEO_UNVERIFIABLE_WHY_RE = re.compile(
    r"无法(?:从|直接)?[^，。；]{0,12}(?:核实|核查|观测|确认|判定)|(?:需|须)人工(?:核对|核查|确认)"
)
_VIDEO_STATUS_PRIORITY = {"issue": 3, "unverifiable": 2, "optional": 1, "pass": 0}
_MEANINGLESS_TITLE_RE = re.compile(
    r"^(?:[0-9a-fA-F\-_]{16,}|(?:IMG|VID|MOV|CLIP|VIDEO|WX_CAMERA|EXPORT|OUTPUT|FINAL|SCREEN)[_\-\s0-9]*)$",
    re.IGNORECASE,
)

def _is_meaningless_title(title: str, filename: str = "") -> bool:
    t = (title or "").strip()
    if not t:
        return True
    if _MEANINGLESS_TITLE_RE.match(t):
        return True
    if filename:
        stem = Path(filename).stem.strip()
        if stem and t == stem and not re.search(r"[\u4e00-\u9fff]", t):
            return True
    return False


def _extract_video_rule_id(it: dict[str, Any]) -> str:
    raw_id = str(it.get("rule_id") or "").strip().upper()
    m = re.search(r"[RM]\d{3}", raw_id)
    if m:
        return m.group(0)
    m2 = re.search(r"\[?([RM]\d{3})\]?", str(it.get("rule") or "").upper())
    return m2.group(1) if m2 else ""


def _parse_stamp_m_ss(stamp: str) -> float | None:
    m = re.match(r"^\s*(\d+):(\d{2})\s*$", str(stamp or ""))
    if not m:
        return None
    return float(int(m.group(1)) * 60 + int(m.group(2)))


def _parse_valid_start(val: Any, duration: float) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        s = float(val)
    except (TypeError, ValueError):
        return None
    if s < 0.0 or s > max(1.0, duration) + 1.0:
        return None
    return min(duration, s)


def _coerce_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() not in ("false", "0", "no", "off", "否", "")
    return bool(val)


def _validate_video_review(
    obj: dict[str, Any],
    duration: float,
    required_rule_ids: list[str] | None = None,
) -> list[str]:
    issues: list[str] = []
    items = obj.get("items")
    if not isinstance(items, list) or not items:
        issues.append("items 必须为非空数组")
        return issues

    seen_ids: set[str] = set()
    dur_limit = max(1.0, float(duration or 0.0)) + 1.0
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            issues.append(f"items[{idx}] 必须是对象")
            continue
        rid = _extract_video_rule_id(it)
        if rid:
            seen_ids.add(rid)
        if not str(it.get("rule") or "").strip():
            issues.append(f"items[{idx}].rule 不能为空")
        if not isinstance(it.get("ok"), bool):
            issues.append(f"items[{idx}].ok 必须是布尔值 true/false，不得使用字符串")
        if not str(it.get("why") or "").strip():
            issues.append(f"items[{idx}].why 不能为空")
        advice_val = str(it.get("advice") or "").strip()
        if not advice_val:
            issues.append(f"items[{idx}].advice 不能为空")
        elif it.get("ok") is False and advice_val in ("保留当前表现。", "保留当前表现", "保留", "无"):
            issues.append(f"items[{idx}] 为 ok=false 时 advice 必须给出具体修改建议，不能写「保留当前表现」")

        raw_loc = str(it.get("loc") or "").strip()
        is_global = bool(it.get("is_global")) or raw_loc.startswith("全片") or raw_loc == "拟发布标题"
        if not is_global:
            m_loc = re.match(r"^(\d+:\d{2})\s*[–\-~]\s*(\d+:\d{2})$", raw_loc)
            if m_loc:
                lo_t = _parse_stamp_m_ss(m_loc.group(1))
                hi_t = _parse_stamp_m_ss(m_loc.group(2))
                if lo_t is None or lo_t < 0 or lo_t > dur_limit:
                    issues.append(f"items[{idx}].loc 起始时间超出视频时长（{fmt_stamp_m_ss(duration)}）")
                if hi_t is None or hi_t < 0 or hi_t > dur_limit:
                    issues.append(f"items[{idx}].loc 结束时间超出视频时长（{fmt_stamp_m_ss(duration)}）")
                if lo_t is not None and hi_t is not None and hi_t < lo_t:
                    issues.append(f"items[{idx}].loc 结束时间早于起始时间")
            else:
                raw_start = it.get("start")
                raw_end = it.get("end")
                try:
                    start_num = None if raw_start in (None, "") else float(raw_start)
                except (TypeError, ValueError):
                    start_num = None
                try:
                    end_num = None if raw_end in (None, "") else float(raw_end)
                except (TypeError, ValueError):
                    end_num = None
                if start_num is None or start_num < 0 or start_num > dur_limit:
                    issues.append(
                        f"items[{idx}] 非全片项缺少有效时间定位（loc 需为 M:SS–M:SS 或 start 在 0~{round(duration, 1)}s 范围内）"
                    )
                if end_num is not None and (end_num < 0 or end_num > dur_limit):
                    issues.append(f"items[{idx}] 结束时间超出视频时长（{fmt_stamp_m_ss(duration)}）")
                if start_num is not None and end_num is not None and end_num < start_num:
                    issues.append(f"items[{idx}] 结束时间早于起始时间")

    if required_rule_ids:
        missing = [rid for rid in required_rule_ids if rid not in seen_ids]
        if missing:
            issues.append(
                f"遗漏了必须核查的核心/一票否决/手动规则编号：{', '.join(missing)}，请补齐并在每条结果填写对应 rule_id"
            )
    return issues


def _video_item_interval(item: dict[str, Any], duration: float) -> tuple[float, float] | None:
    loc = str(item.get("loc") or "").strip()
    if not loc or loc in ("全片", "拟发布标题") or loc.startswith("全片"):
        return None
    m = re.match(r"^(\d+:\d{2})\s*[–\-~]\s*(\d+:\d{2})$", loc)
    if m:
        start = _parse_stamp_m_ss(m.group(1))
        end = _parse_stamp_m_ss(m.group(2))
        if start is not None and end is not None:
            return max(0.0, start), min(float(duration), max(start, end))
    start = item.get("start")
    try:
        start_num = float(start)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(float(duration), start_num)), min(float(duration), max(start_num, start_num + 6.0))


def _apply_video_evidence_guards(
    items: list[dict[str, Any]],
    *,
    duration: float,
    unavailable_intervals: list[dict[str, Any]],
    audio_status: str,
) -> list[dict[str, Any]]:
    """当规则对应证据缺失时禁止静默判为通过，保留结果但标记为无法核实。"""
    # 仅在音频取证异常或关闭时视为音频证据缺失；absent/no_speech 是已观测到的“无音轨/无口播”事实，不应误伤。
    audio_unavailable = audio_status in {"unavailable", "incomplete", "disabled"}
    # 排除视觉轨硬字幕及宽泛单字“说”，避免误伤纯画面/静音视频里的字幕与说明类规则。
    audio_rule_re = re.compile(r"口播|旁白|音频|声音|语音|配音|念白|口述", re.I)
    for item in items:
        if item.get("status") not in {"pass", "optional"}:
            continue
        interval = _video_item_interval(item, duration)
        overlaps_unavailable = False
        if interval is not None:
            start, end = interval
            overlaps_unavailable = any(
                start < float(u.get("end", 0)) and end > float(u.get("start", 0))
                for u in unavailable_intervals
            )
        elif item.get("loc") == "全片" and unavailable_intervals:
            overlaps_unavailable = True
        audio_dependent = audio_unavailable and audio_rule_re.search(
            f"{item.get('rule', '')} {item.get('why', '')}"
        )
        if overlaps_unavailable or audio_dependent:
            item["ok"] = False
            item["status"] = "unverifiable"
            reason = "对应时间段存在未完成的画面取证，无法确认该规则是否达标。" if overlaps_unavailable else "音频/口播证据不可用，无法确认该规则是否达标。"
            item["why"] = f"{item.get('why', '').rstrip('。')}；{reason}"
            item["advice"] = item.get("advice") or "请补充可用的成片或音频证据后重新诊断。"
    return items


_CHANNEL_LABEL = {
    "asr": "口播",
    "ocr": "字幕",
    "element": "画面要素",
    "description": "画面",
    "overlay": "常驻叠字",
}


def _attach_video_evidence(
    items: list[dict[str, Any]],
    compact_evidence: list[dict[str, Any]],
    duration: float,
) -> list[dict[str, Any]]:
    """为每条视频诊断项关联对应时间段的原始视听证据片段，补齐前端证据链。"""
    if not compact_evidence:
        return items
    for item in items:
        if item.get("loc") == "拟发布标题":
            item["evidence"] = []
            continue
        interval = _video_item_interval(item, duration)
        matched: list[dict[str, str]] = []
        seen_keys: set[tuple[str, str]] = set()
        if interval is not None:
            s_lo, s_hi = interval[0] - 2.0, interval[1] + 2.0
            candidates = [
                e
                for e in compact_evidence
                if s_lo <= float(e.get("start") or 0.0) <= s_hi
            ]
        else:
            # 全片规则优先摘录高价值证据（口播/字幕/画面要素/常驻叠字）
            candidates = [
                e for e in compact_evidence if e.get("channel") in ("asr", "ocr", "element", "overlay")
            ] or compact_evidence

        for e in candidates:
            ch = str(e.get("channel") or "info")
            text = str(e.get("text") or "").strip()
            if not text:
                continue
            tc = str(e.get("timecode") or fmt_stamp_m_ss(float(e.get("start") or 0.0)))
            dedup = (ch, text[:40])
            if dedup in seen_keys:
                continue
            seen_keys.add(dedup)
            matched.append(
                {
                    "timecode": tc,
                    "channel": ch,
                    "channel_label": _CHANNEL_LABEL.get(ch, ch),
                    "text": text[:140] + ("…" if len(text) > 140 else ""),
                }
            )
            if len(matched) >= 4:
                break
        item["evidence"] = matched
    return items


def _normalize_video_items(
    items: list[dict[str, Any]],
    duration: float,
    bonus_rule_ids: set[str] | list[str] | None = None,
    rule_levels: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    from app.diagnosis.diagnoser import _resolve_item_level, _rule_dedup_key

    bonus_set = set(bonus_rule_ids or ())
    levels_map = dict(rule_levels or {})
    raw_rows: list[tuple[str, dict[str, Any]]] = []
    for idx, item in enumerate(items):
        raw_loc = str(item.get("loc") or "").strip()
        is_global = bool(item.get("is_global")) or raw_loc.startswith("全片") or raw_loc == "拟发布标题"
        s: float | None
        if is_global:
            s = None
            loc = "拟发布标题" if raw_loc == "拟发布标题" else "全片"
        else:
            m_loc = re.match(r"^(\d+:\d{2})\s*[–\-~]\s*(\d+:\d{2})$", raw_loc)
            parsed_start = _parse_valid_start(item.get("start"), duration)
            if m_loc:
                lo_t = _parse_stamp_m_ss(m_loc.group(1))
                hi_t = _parse_stamp_m_ss(m_loc.group(2))
                lo_c = max(0.0, min(duration, lo_t if lo_t is not None else (parsed_start or 0.0)))
                hi_c = max(lo_c, min(duration, hi_t if hi_t is not None else min(duration, lo_c + 6.0)))
                s = round(lo_c, 1)
                loc = f"{fmt_stamp_m_ss(lo_c)}–{fmt_stamp_m_ss(hi_c)}"
            elif parsed_start is not None:
                s = round(parsed_start, 1)
                raw_end = _parse_valid_start(item.get("end"), duration)
                e = max(parsed_start, raw_end) if raw_end is not None else min(duration, parsed_start + 6.0)
                loc = f"{fmt_stamp_m_ss(parsed_start)}–{fmt_stamp_m_ss(e)}"
            else:
                # 无有效时间定位时归为全片，不伪造 0:00–0:06
                s = None
                loc = "全片"

        ok = _coerce_bool(item.get("ok"))
        rule_id = _extract_video_rule_id(item)
        rule_name = re.sub(r"^\[?[RM]\d{3}\]?\s*", "", str(item.get("rule") or f"检查项 {idx + 1}").strip()).strip()
        why_str = re.sub(r"[（(\[]\s*[RM]\d{3}\s*[）)\]]|(?<![A-Za-z0-9])[RM]\d{3}(?![A-Za-z0-9])", "", str(item.get("why") or "")).strip()
        advice_str = re.sub(
            r"[（(\[]\s*[RM]\d{3}\s*[）)\]]|(?<![A-Za-z0-9])[RM]\d{3}(?![A-Za-z0-9])",
            "",
            str(item.get("advice") or ("保留当前表现。" if ok else "")),
        ).strip()
        status = "pass" if ok else "issue"

        if not ok and rule_id and rule_id in bonus_set:
            status = "optional"
            if advice_str and not advice_str.startswith(("可选优化：", "可选优化:", "建议优化：")):
                advice_str = f"可选优化：{re.sub(r'^必须(?:立即)?整改[：:]?', '', advice_str).strip()}"

        # 确定性一致性兜底：无法核实/视频外不可观测项标记为 unverifiable，不再事后静默删除已过检条目
        if (
            _VIDEO_UNVERIFIABLE_WHY_RE.search(why_str)
            or _VIDEO_OUT_OF_SCOPE_RE.search(rule_name)
            or _VIDEO_OUT_OF_SCOPE_WHY_RE.search(why_str)
        ):
            ok = False
            status = "unverifiable"

        level = _resolve_item_level(rule_id, status, levels_map, bonus_set)
        raw_rows.append(
            (
                rule_id,
                {
                    "rule_id": rule_id,
                    "level": level,
                    "rule": rule_name,
                    "start": s,
                    "loc": loc,
                    "ok": ok,
                    "status": status,
                    "why": why_str,
                    "advice": advice_str,
                },
            )
        )

    # 去重策略：防止同一规则既判 pass 又判 issue，同时保留同一规则在不同时间点的多条违规记录

    # 先判断每个 rule_key 是否存在非 pass 项
    has_non_pass: set[str] = set()
    for rid, r in raw_rows:
        rk = rid or _rule_dedup_key(r["rule"])
        if rk and r["status"] != "pass":
            has_non_pass.add(rk)

    deduped: list[dict[str, Any]] = []
    seen_pos: dict[tuple[str, str], int] = {}
    for rid, r in raw_rows:
        rk = rid or _rule_dedup_key(r["rule"])
        if rk in has_non_pass and r["status"] == "pass":
            # 同一规则已有违规/可选优化/无法核实记录时，丢弃矛盾的 pass 记录
            continue
        dedup_key = (rk, r["loc"]) if r["status"] != "pass" else (rk, "__pass__")
        if dedup_key in seen_pos:
            prev = deduped[seen_pos[dedup_key]]
            if _VIDEO_STATUS_PRIORITY.get(r["status"], 0) > _VIDEO_STATUS_PRIORITY.get(prev["status"], 0):
                deduped[seen_pos[dedup_key]] = r
            elif r["status"] != "pass" and prev["status"] != "pass":
                if r["why"] and r["why"] not in prev["why"]:
                    prev["why"] = f"{prev['why']}；{r['why']}"
                if r["advice"] and r["advice"] not in prev["advice"]:
                    prev["advice"] = f"{prev['advice']}；{r['advice']}"
            continue
        seen_pos[dedup_key] = len(deduped)
        deduped.append(r)

    return deduped
