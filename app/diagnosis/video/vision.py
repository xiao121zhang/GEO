from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from app.core.adaptive_rate_pool import AdaptiveRatePool
from app.core.call_log import count_metric, record_failure
from app.core.llm_client import AuditModelError, complete_model_async
from app.core.runtime import atomic_write_text

from .ffmpeg import _extract_window_frames_sync
from .prompts import FRAME_OBSERVATION_SYSTEM_PROMPT

FRAME_OBSERVATION_VERSION = 7

ALLOWED_EVIDENCE_TYPES = {
    "packaging",
    "certificate",
    "report",
    "data_subtitle",
    "real_footage",
    "comparison",
    "ranking",
    "animation",
}


def _parse_and_validate_observation(
    obs: dict[str, Any],
    window: dict[str, float],
    frame_labels: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """程序硬校验视觉观察结果：窗口边界与每段 t_start/t_end 必须精确匹配真实帧标签。"""
    win = obs.get("window")
    if not isinstance(win, dict):
        return None, "missing_window"
    try:
        ws = float(win.get("start"))
        we = float(win.get("end"))
    except (TypeError, ValueError):
        return None, "invalid_window"
    if abs(ws - window["start"]) > 0.05 or abs(we - window["end"]) > 0.05:
        return None, "invalid_window"

    raw_segments = obs.get("segments")
    raw_overlays = obs.get("global_overlays")
    raw_missing = obs.get("missing")
    if not isinstance(raw_segments, list) or not isinstance(raw_overlays, list):
        return None, "invalid_arrays"
    if raw_missing is not None and not isinstance(raw_missing, list):
        raw_missing = []

    valid_starts = [float(x["t_start"]) for x in frame_labels]
    valid_ends = [float(x["t_end"]) for x in frame_labels]

    def _match_time(val: Any, pool: list[float]) -> float | None:
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        for p in pool:
            if abs(f - p) <= 0.05:
                return p
        return None

    clean_segments: list[dict[str, Any]] = []
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        ts = _match_time(seg.get("t_start"), valid_starts)
        te = _match_time(seg.get("t_end"), valid_ends)
        if ts is None or te is None or te < ts:
            continue

        speech_source = seg.get("speech_source")
        if speech_source not in (None, "hardsub", "asr"):
            speech_source = None
        subtitle = seg.get("subtitle_verbatim")
        if speech_source != "hardsub" or not isinstance(subtitle, str) or not subtitle.strip():
            subtitle = None
            speech_source = None

        elements: list[dict[str, str]] = []
        for el in seg.get("evidence_elements") or []:
            if not isinstance(el, dict):
                continue
            etype = str(el.get("type") or "").strip().lower()
            if etype not in ALLOWED_EVIDENCE_TYPES:
                continue
            leg = str(el.get("legibility") or "clear").strip().lower()
            if leg not in ("clear", "uncertain"):
                leg = "uncertain"
            etext = str(el.get("text") or "").strip()
            elements.append({"type": etype, "text": etext, "legibility": leg})

        bc = str(seg.get("boundary_confidence") or "high").strip().lower()
        if bc not in ("high", "low"):
            bc = "high"

        clean_segments.append(
            {
                "t_start": ts,
                "t_end": te,
                "scene": str(seg.get("scene") or "").strip(),
                "subtitle_verbatim": subtitle.strip() if subtitle else None,
                "subtitle_suspected": [str(x) for x in (seg.get("subtitle_suspected") or []) if x],
                "speech_source": speech_source,
                "evidence_elements": elements,
                "uncertain_fields": [str(x) for x in (seg.get("uncertain_fields") or []) if x],
                "boundary_confidence": bc,
            }
        )

    clean_overlays = [str(x).strip() for x in raw_overlays if isinstance(x, str) and x.strip()]
    if not clean_segments and not clean_overlays:
        return None, "no_valid_events"

    return {
        "window": {"start": window["start"], "end": window["end"]},
        "global_overlays": clean_overlays,
        "segments": clean_segments,
        "missing": [str(x) for x in (raw_missing or []) if x],
    }, ""


async def _observe_window_async(
    *,
    win_idx: int,
    total_windows: int,
    window: dict[str, float],
    ffmpeg_bin: str,
    video_path: Path,
    cache_dir: Path,
    capture_key: str,
    fps: float,
    encode_sem: asyncio.Semaphore,
    vision_pool: AdaptiveRatePool,
) -> dict[str, Any]:
    """对单个 6 秒时间窗执行抽帧 + qwen3-vl-plus 结构化观察（带磁盘缓存与失败隔离）。"""
    seg_cache = cache_dir / f"segment-{capture_key[:8]}-{win_idx:04d}.json"
    if seg_cache.exists():
        try:
            cached = json.loads(seg_cache.read_text(encoding="utf-8"))
            if cached.get("capture_key") == capture_key and not cached.get("unavailable"):
                count_metric("visual_cache_hits")
                return cached
        except Exception as exc:
            record_failure("visual_cache_read", exc)

    try:
        with tempfile.TemporaryDirectory(prefix=f"geo_win_{win_idx}_") as tmp:
            async with encode_sem:
                frame_labels, data_urls, real_count = await asyncio.to_thread(
                    _extract_window_frames_sync,
                    ffmpeg_bin,
                    video_path,
                    window["start"],
                    window["end"],
                    fps,
                    Path(tmp),
                )
    except Exception as exc:
        record_failure("frame_extraction", exc)
        return {
            "index": win_idx,
            "window": window,
            "capture_key": capture_key,
            "unavailable": True,
            "refused": False,
            "reason": str(exc)[:180],
            "observation": None,
        }

    pad_note = f"\n注意：本窗共传入 {len(data_urls)} 张图，仅前 {real_count} 张为真实帧，其余为尾帧补齐，不得为其建段。" if real_count < len(data_urls) else ""
    last_reason = ""

    for attempt in range(2):
        if attempt:
            count_metric("retries")
        correction = f"\n上一轮未通过取证校验：{last_reason}。请核对 JSON 格式与 frame_labels 时间标签。" if last_reason else ""
        user_content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": json.dumps(
                    {"task": "客观记录视频画面", "window": window, "frame_labels": frame_labels},
                    ensure_ascii=False,
                ),
            },
            # 优先使用 DashScope 原生帧序列协议（P95 更稳且更省视觉 Token）
            {"type": "video", "video": data_urls, "fps": max(1, int(round(fps)))},
        ]

        messages = [
            {"role": "system", "content": FRAME_OBSERVATION_SYSTEM_PROMPT + pad_note + correction},
            {"role": "user", "content": user_content},
        ]

        await vision_pool.acquire()
        rate_limited = False
        retry_after: float | None = None
        try:
            raw, _ = await complete_model_async(
                messages,
                task_type="multimodal",
                json_mode=True,
                long_context=False,
                temperature=0.1,
                timeout_sec=90.0,
            )
            from app.core.llm_client import recover_audit_json

            parsed = recover_audit_json(raw)
            validated, reason = _parse_and_validate_observation(parsed, window, frame_labels)
            if validated is not None:
                result = {
                    "index": win_idx,
                    "window": window,
                    "capture_key": capture_key,
                    "real_frames": real_count,
                    "unavailable": False,
                    "refused": False,
                    "reason": "",
                    "observation": validated,
                }
                atomic_write_text(seg_cache, json.dumps(result, ensure_ascii=False))
                count_metric("visual_completed")
                return result
            count_metric("invalid_observations")
            last_reason = reason or "validation_failed"
        except AuditModelError as exc:
            err_msg = str(exc)
            if exc.provider_status == 429 or exc.code == "MODEL_RATE_LIMIT":
                rate_limited = True
                retry_after = exc.retry_after
            if "datainspectionfailed" in err_msg.lower() or "inappropriate" in err_msg.lower():
                return {
                    "index": win_idx,
                    "window": window,
                    "capture_key": capture_key,
                    "unavailable": True,
                    "refused": True,
                    "reason": "内容安全审核拒绝该画面区间",
                    "observation": None,
                }
            last_reason = err_msg[:160]
        except Exception as exc:
            record_failure("visual_processing", exc)
            last_reason = str(exc)[:160]
        finally:
            await vision_pool.release(rate_limited=rate_limited, retry_after=retry_after)

    return {
        "index": win_idx,
        "window": window,
        "capture_key": capture_key,
        "unavailable": True,
        "refused": False,
        "reason": last_reason or "视觉取证校验未通过",
        "observation": None,
    }
