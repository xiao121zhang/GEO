from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import tempfile
from pathlib import Path
from typing import Any

import config
from app.core.adaptive_rate_pool import AdaptiveRatePool
from app.core.call_log import count_metric, record_failure
from app.core.llm_client import AuditModelError, complete_model_async
from app.core.runtime import atomic_write_text

from .ffmpeg import _extract_audio_chunk_sync
from .timeline import fmt_stamp_m_ss

AUDIO_POLICY_VERSION = "qwen3-asr-flash:mono16k-15s-v2"


async def _transcribe_audio_async(
    *,
    ffmpeg_bin: str,
    video_path: Path,
    duration: float,
    has_audio: bool,
    cache_dir: Path,
    encode_sem: asyncio.Semaphore,
    audio_policy: str = AUDIO_POLICY_VERSION,
) -> dict[str, Any]:
    """分段（15 秒）提取音频并调用 qwen3-asr-flash 转写口播，兼顾前 15 秒结论与口播违规定位精度。"""
    if not has_audio:
        return {
            "status": "absent",
            "segments": [],
            "unavailable_audio_intervals": [],
            "notice": "原视频无音轨，未进行口播转写。",
            "transcript": "",
        }
    if not config.VIDEO_ASR_ENABLED:
        return {
            "status": "disabled",
            "segments": [],
            "unavailable_audio_intervals": [],
            "notice": "系统已关闭口播转写（VIDEO_ASR_ENABLED=false）。",
            "transcript": "",
        }
    asr_chain = config.get_model_chain("asr")
    if not asr_chain:
        return {
            "status": "unavailable",
            "segments": [],
            "unavailable_audio_intervals": [
                {"start_sec": 0.0, "end_sec": round(float(duration or 0.0), 2), "reason": "未配置 ASR 模型"}
            ],
            "notice": "未配置 ASR 模型（DASHSCOPE_ASR_MODEL），跳过口播转写。",
            "transcript": "",
        }

    chunk_sec = 15.0
    total_chunks = max(1, math.ceil(duration / chunk_sec))
    audio_pool = AdaptiveRatePool(config.VIDEO_AUDIO_CONCURRENCY, min_spacing_sec=0.2)

    policy_sig = hashlib.sha256(str(audio_policy).encode("utf-8")).hexdigest()[:8]

    async def _run_chunk(idx: int) -> dict[str, Any]:
        c_start = round(idx * chunk_sec, 2)
        c_end = round(min(duration, (idx + 1) * chunk_sec), 2)
        c_cache = cache_dir / f"audio-{policy_sig}-{idx:03d}.json"
        if c_cache.exists():
            try:
                cached = json.loads(c_cache.read_text(encoding="utf-8"))
                if cached.get("audio_policy") == audio_policy and cached.get("ok"):
                    count_metric("audio_cache_hits")
                    return cached
            except Exception as exc:
                record_failure("audio_cache_read", exc)

        try:
            with tempfile.TemporaryDirectory(prefix=f"geo_aud_{idx}_") as tmp:
                mp3_path = Path(tmp) / f"audio-{idx}.mp3"
                async with encode_sem:
                    is_silent, mp3_bytes = await asyncio.to_thread(
                        _extract_audio_chunk_sync, ffmpeg_bin, video_path, c_start, c_end - c_start, mp3_path
                    )
            if is_silent or not mp3_bytes:
                rec = {
                    "index": idx,
                    "start": c_start,
                    "end": c_end,
                    "text": "",
                    "silent": True,
                    "ok": True,
                    "audio_policy": audio_policy,
                }
                atomic_write_text(c_cache, json.dumps(rec, ensure_ascii=False))
                count_metric("silent_chunks")
                return rec

            b64 = base64.b64encode(mp3_bytes).decode("ascii")
            messages = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": f"data:audio/mp3;base64,{b64}",
                                "format": "mp3",
                            },
                        }
                    ],
                }
            ]
            await audio_pool.acquire()
            rate_limited = False
            retry_after: float | None = None
            try:
                text, _ = await complete_model_async(
                    messages,
                    task_type="asr",
                    json_mode=False,
                    long_context=False,
                    temperature=0.0,
                    timeout_sec=120.0,
                )
                rec = {
                    "index": idx,
                    "start": c_start,
                    "end": c_end,
                    "text": (text or "").strip(),
                    "silent": False,
                    "ok": True,
                    "audio_policy": audio_policy,
                }
                atomic_write_text(c_cache, json.dumps(rec, ensure_ascii=False))
                count_metric("audio_completed")
                return rec
            except AuditModelError as exc:
                if exc.provider_status == 429 or exc.code == "MODEL_RATE_LIMIT":
                    rate_limited = True
                    retry_after = exc.retry_after
                return {"index": idx, "start": c_start, "end": c_end, "text": "", "ok": False, "error": str(exc)[:160]}
            finally:
                await audio_pool.release(rate_limited=rate_limited, retry_after=retry_after)
        except Exception as exc:
            record_failure("audio_processing", exc)
            return {"index": idx, "start": c_start, "end": c_end, "text": "", "ok": False, "error": str(exc)[:160]}

    results = await asyncio.gather(*(_run_chunk(i) for i in range(total_chunks)))
    ok_chunks = [r for r in results if r.get("ok")]
    failed_chunks = [r for r in results if not r.get("ok")]
    speech_chunks = [r for r in ok_chunks if (r.get("text") or "").strip()]
    full_transcript = "\n".join(
        f"[{fmt_stamp_m_ss(r['start'])}–{fmt_stamp_m_ss(r['end'])}] {r['text']}" for r in speech_chunks
    )

    if not ok_chunks:
        status = "unavailable"
        notice = f"口播转写失败（{failed_chunks[0].get('error', '未知错误')}），本次仅基于画面与字幕诊断。"
    elif failed_chunks:
        status = "incomplete"
        notice = f"口播转写部分成功（{len(ok_chunks)}/{total_chunks} 段），缺失片段已标记待核验。"
    elif not speech_chunks:
        status = "no_speech"
        notice = "音轨已检测，未识别到明显人声口播（静音或纯背景音乐）。"
    else:
        status = "transcribed"
        notice = f"口播已完成转写（共 {len(speech_chunks)} 段，{len(full_transcript)} 字，时间为分段范围）。"

    unavailable_audio_intervals = [
        {
            "start_sec": round(float(r.get("start") or 0.0), 2),
            "end_sec": round(float(r.get("end") or 0.0), 2),
            "reason": str(r.get("error") or "口播转写失败")[:160],
        }
        for r in failed_chunks
    ]

    return {
        "status": status,
        "segments": speech_chunks,
        "unavailable_audio_intervals": unavailable_audio_intervals,
        "notice": notice,
        "transcript": full_transcript,
    }
