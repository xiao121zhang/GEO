from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any


def fmt_stamp_m_ss(sec: float) -> str:
    n = max(0, int(round(float(sec or 0.0))))
    return f"{n // 60}:{n % 60:02d}"


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).lower())


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe + 0.05:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def build_evidence_timeline(
    pieces: list[dict[str, Any]],
    audio: dict[str, Any],
    duration: float,
    window_sec: int,
    fps: float,
) -> dict[str, Any]:
    """将视觉分窗观察与音频转写归并为按时间排序的统一证据时间轴，并计算覆盖率。"""
    raw_items: list[dict[str, Any]] = []
    overlay_map: dict[str, list[tuple[float, float, str]]] = {}
    valid_intervals: list[tuple[float, float]] = []
    unavailable_intervals: list[dict[str, Any]] = []

    for p in pieces:
        win = p["window"]
        if p.get("unavailable") or not p.get("observation"):
            unavailable_intervals.append(
                {
                    "start": win["start"],
                    "end": win["end"],
                    "refused": bool(p.get("refused")),
                    "reason": p.get("reason") or "画面未取证",
                }
            )
            continue

        valid_intervals.append((win["start"], win["end"]))
        obs = p["observation"]
        win_overlay_keys: set[str] = set()
        for ov in obs.get("global_overlays") or []:
            k = _norm_key(ov)
            if not k:
                continue
            win_overlay_keys.add(k)
            overlay_map.setdefault(k, []).append((win["start"], win["end"], ov))

        for seg in obs.get("segments") or []:
            ts, te = seg["t_start"], seg["t_end"]
            bc = seg.get("boundary_confidence", "high")
            uncertain_fields = seg.get("uncertain_fields") or []

            sub = seg.get("subtitle_verbatim")
            if sub and _norm_key(sub) not in win_overlay_keys:
                raw_items.append(
                    {
                        "kind": "visual",
                        "channel": "ocr",
                        "start": ts,
                        "end": te,
                        "text": sub,
                        "source": "vlm",
                        "legibility": "uncertain" if "subtitle_verbatim" in uncertain_fields else "clear",
                        "suspected": seg.get("subtitle_suspected") or [],
                        "boundaryConfidence": bc,
                    }
                )
            scene = seg.get("scene")
            if scene:
                raw_items.append(
                    {
                        "kind": "visual",
                        "channel": "description",
                        "start": ts,
                        "end": te,
                        "text": scene,
                        "source": "vlm",
                        "legibility": "clear",
                        "boundaryConfidence": bc,
                    }
                )
            for el in seg.get("evidence_elements") or []:
                etype = el["type"]
                raw_items.append(
                    {
                        "kind": "visual",
                        "channel": "element",
                        "start": ts,
                        "end": te,
                        "text": el.get("text") or etype,
                        "source": "vlm",
                        "elementType": etype,
                        "legibility": el.get("legibility", "clear"),
                        "illustration": etype in ("animation", "real_footage"),
                        "boundaryConfidence": bc,
                    }
                )

    # 聚合固定叠字为 overlay 区间记录
    for k, spans in overlay_map.items():
        merged_spans = _merge_intervals([(s, e) for s, e, _ in spans])
        sample_text = spans[0][2]
        for s, e in merged_spans:
            raw_items.append(
                {
                    "kind": "visual",
                    "channel": "overlay",
                    "start": round(s, 2),
                    "end": round(e, 2),
                    "text": sample_text,
                    "source": "vlm",
                    "legibility": "clear",
                }
            )

    # 合入音频口播（标注 timePrecision=range）
    for seg in audio.get("segments") or []:
        if (seg.get("text") or "").strip():
            raw_items.append(
                {
                    "kind": "audio",
                    "channel": "asr",
                    "start": seg["start"],
                    "end": seg["end"],
                    "text": seg["text"].strip(),
                    "source": seg.get("source") or "asr",
                    "timePrecision": seg.get("timePrecision") or seg.get("time_precision") or "range",
                }
            )

    # 按时间排序并预计算精确 M:SS–M:SS timecode（连续重复区间统一由 _compact_timeline_for_review 一次归并）
    raw_items.sort(key=lambda x: (x["start"], x["end"], x["channel"]))
    for item in raw_items:
        item["timecode"] = f"{fmt_stamp_m_ss(item['start'])}–{fmt_stamp_m_ss(item['end'])}"

    covered = _merge_intervals(valid_intervals)
    covered_sec = round(sum(e - s for s, e in covered), 2)
    cov_pct = round(min(100.0, (covered_sec / max(0.1, duration)) * 100.0), 1)
    valid_cnt = len(pieces) - len(unavailable_intervals)

    unavail_text = ""
    if unavailable_intervals:
        parts = [
            f"{fmt_stamp_m_ss(u['start'])}–{fmt_stamp_m_ss(u['end'])}（{u['reason']}）"
            for u in unavailable_intervals[:6]
        ]
        unavail_text = "待核验区间：" + "、".join(parts) + "。"

    scope = (
        f"处理范围：原视频 {round(duration, 1)} 秒，画面取证 {valid_cnt}/{len(pieces)} 段，"
        f"有效记录覆盖 {covered_sec} 秒（{cov_pct}%）。按每秒 {fps:g} 帧取样，{window_sec} 秒划分一个核验区间。"
        f"{unavail_text}{audio.get('notice', '')}"
    )

    return {
        "timeline": raw_items,
        "covered_intervals": [[round(s, 2), round(e, 2)] for s, e in covered],
        "unavailable_intervals": unavailable_intervals,
        "unavailable_audio_intervals": list(audio.get("unavailable_audio_intervals") or []),
        "covered_seconds": covered_sec,
        "coverage_percent": cov_pct,
        "valid_segments": valid_cnt,
        "total_segments": len(pieces),
        "scope": scope,
    }


def _compact_timeline_for_review(
    timeline: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """一次遍历精简送入终审 LLM 的证据时间轴：按通道独立合并连续重复区间、过滤低价值占位噪音。"""
    compact: list[dict[str, Any]] = []
    last_desc: dict[str, Any] | None = None
    last_elem_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    last_ocr_by_key: dict[str, dict[str, Any]] = {}
    last_overlay_by_key: dict[str, dict[str, Any]] = {}

    for item in timeline:
        ch = item.get("channel") or ""
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        start_sec = float(item.get("start") or 0.0)
        end_sec = float(item.get("end") or start_sec)
        if end_sec < start_sec:
            end_sec = start_sec
        tc = str(item.get("timecode") or f"{fmt_stamp_m_ss(start_sec)}–{fmt_stamp_m_ss(end_sec)}")
        el_type = str(item.get("elementType") or "").strip()
        leg = str(item.get("legibility") or "").strip()

        if ch == "ocr":
            okey = _norm_key(text)
            prev = last_ocr_by_key.get(okey)
            if prev is not None and start_sec - prev["_end"] <= 2.5:
                prev["_end"] = max(prev["_end"], end_sec)
                prev["timecode"] = f"{fmt_stamp_m_ss(prev['start'])}–{fmt_stamp_m_ss(prev['_end'])}"
                continue
        elif ch == "overlay":
            ov_key = _norm_key(text)
            prev = last_overlay_by_key.get(ov_key)
            if prev is not None and start_sec - prev["_end"] <= 0.1:
                prev["_end"] = max(prev["_end"], end_sec)
                prev["timecode"] = f"{fmt_stamp_m_ss(prev['start'])}–{fmt_stamp_m_ss(prev['_end'])}"
                continue
        elif ch == "description":
            if len(text) > 90:
                text = text[:90].rstrip("，、； ") + "…"
            if last_desc is not None and start_sec - last_desc["_end"] <= 2.5:
                prev_norm = _norm_key(last_desc["text"])
                curr_norm = _norm_key(text)
                is_same = prev_norm == curr_norm or SequenceMatcher(None, prev_norm, curr_norm).ratio() >= 0.9
                is_cont = text.startswith(("同前场景", "画面保持", "持续", "屏幕仍为"))
                if is_same or is_cont:
                    last_desc["_end"] = max(last_desc["_end"], end_sec)
                    last_desc["timecode"] = f"{fmt_stamp_m_ss(last_desc['start'])}–{fmt_stamp_m_ss(last_desc['_end'])}"
                    continue
        elif ch == "element":
            if el_type == "animation" and leg == "uncertain" and text.lower() in ("animation", "3d动画", "动画"):
                continue
            ekey = (el_type, _norm_key(text))
            prev = last_elem_by_key.get(ekey)
            if prev is not None and start_sec - prev["_end"] <= 2.5:
                prev["_end"] = max(prev["_end"], end_sec)
                prev["timecode"] = f"{fmt_stamp_m_ss(prev['start'])}–{fmt_stamp_m_ss(prev['_end'])}"
                continue

        entry: dict[str, Any] = {
            "channel": ch,
            "start": round(start_sec, 1),
            "_end": end_sec,
            "timecode": tc,
            "text": text,
        }
        if el_type:
            entry["elementType"] = el_type
        if leg == "uncertain":
            entry["legibility"] = "uncertain"
        compact.append(entry)

        if ch == "description":
            last_desc = entry
        elif ch == "element":
            last_elem_by_key[(el_type, _norm_key(text))] = entry
        elif ch == "ocr":
            last_ocr_by_key[_norm_key(text)] = entry
        elif ch == "overlay":
            last_overlay_by_key[_norm_key(text)] = entry

    for e in compact:
        e.pop("_end", None)
    return compact


def _format_evidence_lines(compact_evidence: list[dict[str, Any]]) -> str:
    """将精简后的证据时间轴渲染为紧凑行式纯文本（每行显式携带 M:SS–M:SS 与秒数 start）。"""
    lines: list[str] = []
    for e in compact_evidence:
        ch = e.get("channel") or "info"
        el = e.get("elementType")
        tag = f"{ch}:{el}" if el else ch
        start_s = float(e.get("start") or 0.0)
        tc = str(e.get("timecode") or fmt_stamp_m_ss(start_s))
        suffix = " [画面模糊/待确认]" if e.get("legibility") == "uncertain" else ""
        lines.append(f"[{tc} | {start_s:.1f}s][{tag}] {e.get('text', '')}{suffix}")
    return "\n".join(lines)
