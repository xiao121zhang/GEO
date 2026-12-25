"""视频诊断双轨流水线：探测 + 两级缓存 + (分窗抽帧 VLM ∥ 音频 ASR) + 证据时间轴 + 纯文本终审。

参考主流工业界多模态质检架构：
1. 视觉轨：ffmpeg 按时间窗（默认 10 秒 × 1fps，长边 ≤ 960px）抽帧，调用 qwen3-vl-plus 做纯客观记录，
   程序严格校验每条片段的 t_start/t_end 必须精确匹配真实帧标签，杜绝时间幻觉。
2. 音频轨：ffmpeg 按 15 秒切分单声道 16kHz MP3，通过 astats 检测数字静音（-inf 直接跳过），
   调用 qwen3-asr-flash 转写口播。
3. 两级缓存：capture_key（视频内容+取证参数+模型+Prompt指纹）与 review_key（取证+规则+标题+脚本+模型+Prompt指纹）分离，
   修改规则或标题复诊时直接复用视觉与音频证据，秒级出结果。
4. 终审轨：合并时间轴证据、覆盖率、常驻叠字、标题、定稿脚本与 GEO 规则，走纯文本大模型（DeepSeek→Qwen）
   通过 request_audit_json() 输出结构化报告，并做证据缺失守卫与证据链挂载。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import config
from app.core.adaptive_rate_pool import AdaptiveRatePool
from app.core.call_log import call_batch
from app.core.llm_client import request_audit_json
from app.core.prompt_text import wrap_xml_block
from app.core.runtime import atomic_write_text, log_ref, track_event
from app.core.storage import list_rule_documents, normalize_user_id, save_video_diagnosis
from app.core.task_scope import normalize_task_id
from app.documents.rule_compiler import RULE_COMPILER_VERSION, format_rules_for_stage

from .audio import AUDIO_POLICY_VERSION, _transcribe_audio_async
from .ffmpeg import probe_video_file
from .prompts import FRAME_OBSERVATION_SYSTEM_PROMPT, VIDEO_FINAL_REVIEW_SYSTEM_PROMPT
from .review import (
    REVIEW_SCHEMA_VERSION,
    _apply_video_evidence_guards,
    _is_meaningless_title,
    _normalize_video_items,
    _validate_video_review,
)
from .timeline import (
    _compact_timeline_for_review,
    _format_evidence_lines,
    build_evidence_timeline,
    fmt_stamp_m_ss,
)
from .vision import FRAME_OBSERVATION_VERSION, _observe_window_async

logger = logging.getLogger(__name__)

# 进程级视频诊断 Singleflight 去重表：同一 review_key 并发请求共享同一次执行，杜绝连点重复跑 VLM
_VIDEO_INFLIGHT: dict[str, asyncio.Task[dict[str, Any]]] = {}


def _model_chain_identity(chain: list[dict[str, Any]] | None) -> str:
    return ",".join(
        f"{item.get('provider', '')}:{item.get('model', '')}" for item in (chain or [])
    ) or "none"


def _hash_file_sha256(path: Path) -> tuple[str, int]:
    """流式分块计算文件 SHA-256 与字节大小，避免大视频一次性读入内存。"""
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


async def diagnose_video_file_async(
    *,
    video_bytes: bytes | None = None,
    video_path: Path | None = None,
    filename: str = "",
    title: str,
    script_text: str = "",
    extra_rules: list[str] | None = None,
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """完整双轨视频诊断：探测 + 两级缓存 + (分窗抽帧 VLM ∥ 15秒分段 ASR) + 时间轴 + 纯文本终审。"""
    clean_title = (title or "").strip()
    if video_path is not None:
        if not video_path.exists():
            raise ValueError("视频文件为空，请重新选择视频")
        video_sha, video_size = await asyncio.to_thread(_hash_file_sha256, video_path)
        if video_size <= 0:
            raise ValueError("视频文件为空，请重新选择视频")
    elif video_bytes:
        video_size = len(video_bytes)
        video_sha = hashlib.sha256(video_bytes).hexdigest()
    else:
        raise ValueError("视频文件为空，请重新选择视频")

    started = time.perf_counter()
    tid = normalize_task_id(task_id)
    uid = normalize_user_id(user_id)
    logger.info(
        "视频双轨诊断开始: user=%s task=%s bytes=%d title_chars=%d manual_rules=%d",
        log_ref(uid), tid, video_size, len(clean_title), len(extra_rules or []),
    )
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)
    manual_rules = [str(r).strip() for r in (extra_rules or []) if str(r).strip()]
    if len(manual_rules) > 20:
        raise ValueError("手动补充规则最多支持 20 条，请精简后再试")
    for idx_m, mr in enumerate(manual_rules, start=1):
        if len(mr) > 300:
            raise ValueError(f"第 {idx_m} 条手动补充规则超过 300 字上限，请精简后再试")
    cache_dir = config.VIDEO_CACHE_DIR / video_sha[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)

    vl_chain = config.get_model_chain("multimodal")
    asr_chain = config.get_model_chain("asr") if config.VIDEO_ASR_ENABLED else []
    vl_model_name = _model_chain_identity(vl_chain)
    audio_policy_key = f"{AUDIO_POLICY_VERSION}|{_model_chain_identity(asr_chain)}"
    window_sec = config.VIDEO_REVIEW_WINDOW_SECONDS
    fps = config.VIDEO_REVIEW_FPS
    obs_prompt_sig = hashlib.sha256(FRAME_OBSERVATION_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    review_prompt_sig = hashlib.sha256(VIDEO_FINAL_REVIEW_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]

    capture_key = hashlib.sha256(
        json.dumps([video_sha, FRAME_OBSERVATION_VERSION, obs_prompt_sig, vl_model_name, window_sec, fps], sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]

    from app.diagnosis.diagnoser import _clean_rule_doc_for_script

    raw_rule_chars = sum(len(d.get("markdown_text") or "") for d in rule_docs)
    title_is_placeholder = _is_meaningless_title(clean_title, filename or "")
    stage_rules = format_rules_for_stage(
        rule_docs,
        stage="video",
        fallback_cleaner=_clean_rule_doc_for_script,
        skip_video_out_of_scope=True,
        skip_video_title_rules=title_is_placeholder,
    )
    rules_payload = stage_rules.payload
    active_rule_ids = stage_rules.required_ids
    bonus_rule_ids = stage_rules.bonus_ids
    skipped_rules = stage_rules.skipped_rules

    numbered_manual_rules: list[str] = []
    manual_rule_ids: list[str] = []
    for idx_m, mr in enumerate(manual_rules, start=1):
        mid = f"M{idx_m:03d}"
        manual_rule_ids.append(mid)
        numbered_manual_rules.append(f"[{mid}] {mr}")
    required_rule_ids = list(active_rule_ids) + manual_rule_ids

    rule_chars = sum(len(r["content"]) for r in rules_payload)
    logger.debug(
        "视频诊断加载规则文档: count=%d compiled_ids=%d manual_ids=%d bonus_ids=%d skipped=%d raw_chars=%d clean_chars=%d",
        len(rules_payload),
        len(active_rule_ids),
        len(manual_rule_ids),
        len(bonus_rule_ids),
        len(skipped_rules),
        raw_rule_chars,
        rule_chars,
    )
    text_chain = config.get_model_chain("text")
    primary_text_model = _model_chain_identity(text_chain)
    review_key = hashlib.sha256(
        json.dumps(
            {
                "capture_key": capture_key,
                "audio_policy": audio_policy_key if config.VIDEO_ASR_ENABLED else "disabled",
                "review_version": REVIEW_SCHEMA_VERSION,
                "review_prompt_sig": review_prompt_sig,
                "compiler_version": RULE_COMPILER_VERSION,
                "text_model": primary_text_model,
                "title": clean_title,
                "script_hash": hashlib.sha256((script_text or "").strip().encode("utf-8")).hexdigest()[:16],
                "rules": rules_payload,
                "manual_rules": manual_rules,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:24]

    # 1. 命中终审缓存直接秒回（同时为当前用户/任务独立落库，避免复用他人旧 record_id）
    review_cache_file = cache_dir / f"review-{review_key}.json"
    if review_cache_file.exists():
        try:
            cached_resp = json.loads(review_cache_file.read_text(encoding="utf-8"))
            if cached_resp.get("ok") and cached_resp.get("items"):
                resp_copy = {
                    "ok": True,
                    "model": cached_resp.get("model", ""),
                    "duration": cached_resp.get("duration", 0.0),
                    "rule_files": [d["filename"] for d in rule_docs],
                    "items": cached_resp["items"],
                    "coverage": cached_resp.get("coverage"),
                }
                save_warning = ""
                try:
                    resp_copy["record_id"] = await asyncio.to_thread(
                        save_video_diagnosis,
                        title=clean_title,
                        filename=filename or "本地成片",
                        duration_sec=float(resp_copy["duration"] or 0.0),
                        rule_files=resp_copy["rule_files"],
                        model_used=resp_copy["model"],
                        items=resp_copy["items"],
                        issues_count=sum(
                            1 for r in resp_copy["items"] if r.get("status", "pass" if r.get("ok") else "issue") == "issue"
                        ),
                        task_id=tid,
                        user_id=uid,
                    )
                except Exception:
                    logger.exception("视频诊断缓存命中后入库失败: task=%s key=%s", tid, review_key)
                    save_warning = "诊断已完成，但历史记录保存失败，请稍后重试或先导出报告。"
                saved = resp_copy.get("record_id") is not None
                resp_copy["status"] = "ok" if saved else "partial"
                resp_copy["saved"] = saved
                resp_copy["save_warning"] = save_warning
                resp_copy["cache_hit"] = True
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                logger.info(
                    "视频诊断命中终审缓存 (%dms): user=%s task=%s saved=%s review_key=%s items=%d",
                    elapsed_ms,
                    log_ref(uid),
                    tid,
                    saved,
                    review_key,
                    len(resp_copy["items"]),
                )
                track_event(
                    "video_diagnose",
                    status="ok" if saved else "partial",
                    saved=saved,
                    task_id=tid,
                    duration_ms=elapsed_ms,
                    user_id=uid,
                    model=resp_copy.get("model", ""),
                    cache_hit="review",
                    items_count=len(resp_copy["items"]),
                )
                return resp_copy
        except Exception:
            logger.exception("视频终审缓存读取失败: task=%s key=%s", tid, review_key)

    # 1.5 Singleflight 并发去重：相同 review_key 正在执行时直接等待复用，杜绝连点重复跑 VLM
    inflight_key = f"{uid}:{tid}:{review_key}"
    existing_task = _VIDEO_INFLIGHT.get(inflight_key)
    if existing_task is not None and not existing_task.done():
        logger.info("视频诊断命中 Singleflight 并发去重，等待已有任务完成: review_key=%s", review_key)
        return copy.deepcopy(await asyncio.shield(existing_task))

    async def _execute_dual_track() -> dict[str, Any]:
        return await _diagnose_video_file_core(
            video_bytes=video_bytes,
            video_path=video_path,
            filename=filename,
            clean_title=clean_title,
            script_text=script_text,
            rule_docs=rule_docs,
            rules_payload=rules_payload,
            required_rule_ids=required_rule_ids,
            bonus_rule_ids=bonus_rule_ids,
            numbered_manual_rules=numbered_manual_rules,
            title_is_placeholder=title_is_placeholder,
            cache_dir=cache_dir,
            vl_chain=vl_chain,
            audio_policy_key=audio_policy_key,
            skipped_rules=skipped_rules,
            window_sec=window_sec,
            fps=fps,
            capture_key=capture_key,
            review_cache_file=review_cache_file,
            started=started,
            tid=tid,
            uid=uid,
        )

    task = asyncio.create_task(_execute_dual_track())
    _VIDEO_INFLIGHT[inflight_key] = task
    try:
        return copy.deepcopy(await task)
    finally:
        if _VIDEO_INFLIGHT.get(inflight_key) is task:
            _VIDEO_INFLIGHT.pop(inflight_key, None)


async def capture_video_evidence_async(
    *,
    video_bytes: bytes | None = None,
    video_path: Path | None = None,
    filename: str = "video.mp4",
    cache_dir: Path,
    vl_chain: list[dict[str, str]],
    window_sec: int,
    fps: float,
    capture_key: str,
    tid: str,
    audio_policy_key: str = AUDIO_POLICY_VERSION,
) -> dict[str, Any]:
    """共用视频双轨取证：探测 + (分窗抽帧 VLM ∥ 15秒分段 ASR) + 统一证据时间轴。"""
    suffix = Path(filename or "video.mp4").suffix.lower() or ".mp4"
    tmp_ctx = nullcontext(None) if video_path is not None else tempfile.TemporaryDirectory(prefix="geo_video_src_")
    with tmp_ctx as src_tmp:
        if video_path is not None:
            src_path = video_path
        else:
            src_path = Path(src_tmp) / f"source{suffix}"
            src_path.write_bytes(video_bytes or b"")

        probe_started = time.perf_counter()
        meta = await asyncio.to_thread(probe_video_file, src_path)
        duration = meta["duration"]
        ffmpeg_bin = meta["ffmpeg_bin"]

        total_windows = max(1, math.ceil(duration / window_sec))
        audio_chunks = max(1, math.ceil(duration / 15.0)) if meta["has_audio"] and config.VIDEO_ASR_ENABLED else 0
        logger.info(
            "视频探测完成 (%dms): task=%s duration=%.2fs resolution=%dx%d has_audio=%s windows=%d (window=%ds, fps=%g) audio_chunks=%d (15s)",
            int((time.perf_counter() - probe_started) * 1000),
            tid,
            duration,
            meta["width"],
            meta["height"],
            meta["has_audio"],
            total_windows,
            window_sec,
            fps,
            audio_chunks,
        )
        windows = [
            {"start": round(i * window_sec, 2), "end": round(min(duration, (i + 1) * window_sec), 2)}
            for i in range(total_windows)
        ]

        # 视觉分窗观察 ∥ 音频分段 ASR 并行执行
        extract_started = time.perf_counter()
        encode_sem = asyncio.Semaphore(config.VIDEO_ENCODE_CONCURRENCY)
        vision_pool = AdaptiveRatePool(config.VIDEO_VISION_CONCURRENCY, min_spacing_sec=0.05)

        async def _run_visual() -> list[dict[str, Any]]:
            if not vl_chain:
                return [
                    {
                        "index": i,
                        "window": w,
                        "capture_key": capture_key,
                        "unavailable": True,
                        "refused": False,
                        "reason": "未配置多模态视觉模型",
                        "observation": None,
                    }
                    for i, w in enumerate(windows)
                ]
            return list(
                await asyncio.gather(
                    *(
                        _observe_window_async(
                            win_idx=i,
                            total_windows=total_windows,
                            window=w,
                            ffmpeg_bin=ffmpeg_bin,
                            video_path=src_path,
                            cache_dir=cache_dir,
                            capture_key=capture_key,
                            fps=fps,
                            encode_sem=encode_sem,
                            vision_pool=vision_pool,
                        )
                        for i, w in enumerate(windows)
                    )
                )
            )

        with call_batch("video_capture", size=total_windows + audio_chunks, task_id=tid):
            pieces, audio = await asyncio.gather(
                _run_visual(),
                _transcribe_audio_async(
                    ffmpeg_bin=ffmpeg_bin,
                    video_path=src_path,
                    duration=duration,
                    has_audio=meta["has_audio"],
                    cache_dir=cache_dir,
                    encode_sem=encode_sem,
                    audio_policy=audio_policy_key,
                ),
            )

    tl = build_evidence_timeline(pieces, audio, duration, window_sec, fps)
    logger.info(
        "视频双轨取证与时间轴归并完成 (%dms): visual=%d/%d (coverage=%.1f%%) audio=%s transcript_chars=%d timeline_events=%d",
        int((time.perf_counter() - extract_started) * 1000),
        tl["valid_segments"],
        tl["total_segments"],
        tl["coverage_percent"],
        audio["status"],
        len(audio.get("transcript") or ""),
        len(tl["timeline"]),
    )
    if tl["unavailable_intervals"]:
        logger.warning("视频视觉取证存在未观测区间: task=%s count=%d", tid, len(tl["unavailable_intervals"]))
    if audio["status"] in ("unavailable", "incomplete"):
        logger.warning("视频音频取证不完整: task=%s status=%s", tid, audio["status"])
    return {
        "meta": meta,
        "duration": duration,
        "pieces": pieces,
        "audio": audio,
        "timeline": tl,
    }


async def _diagnose_video_file_core(
    *,
    video_bytes: bytes | None = None,
    video_path: Path | None = None,
    filename: str,
    clean_title: str,
    script_text: str,
    rule_docs: list[dict[str, Any]],
    rules_payload: list[dict[str, Any]],
    required_rule_ids: list[str],
    bonus_rule_ids: list[str],
    numbered_manual_rules: list[str],
    title_is_placeholder: bool,
    cache_dir: Path,
    vl_chain: list[dict[str, str]],
    window_sec: int,
    fps: float,
    capture_key: str,
    review_cache_file: Path,
    started: float,
    tid: str,
    uid: str,
    audio_policy_key: str = AUDIO_POLICY_VERSION,
    skipped_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # 2~4. 复用共用双轨取证与时间轴归并
    captured = await capture_video_evidence_async(
        video_bytes=video_bytes,
        video_path=video_path,
        filename=filename,
        cache_dir=cache_dir,
        vl_chain=vl_chain,
        window_sec=window_sec,
        fps=fps,
        capture_key=capture_key,
        tid=tid,
        audio_policy_key=audio_policy_key,
    )
    duration = captured["duration"]
    pieces = captured["pieces"]
    audio = captured["audio"]
    tl = captured["timeline"]
    if not tl["timeline"]:
        refused_any = any(u.get("refused") for u in tl["unavailable_intervals"])
        raise RuntimeError(
            "视频内容安全审核拒绝了全部画面区间，无法完成自动诊断"
            if refused_any
            else "未能从视频中提取到有效画面或音频证据，请检查视频编码与模型配置"
        )

    # 5. 纯文本终审（DeepSeek 优先 → qwen3.7-max 兜底，带 4 级 JSON 自愈）
    has_baseline = bool((script_text or "").strip())
    compact_evidence = _compact_timeline_for_review(tl["timeline"])
    prompt_parts: list[str] = [
        wrap_xml_block("任务", "视频成片 GEO 终审"),
        wrap_xml_block(
            "视频信息",
            f"时长：{round(duration, 2)} 秒（{fmt_stamp_m_ss(duration)}）\n"
            f"有效视觉分段：{tl['valid_segments']}/{tl['total_segments']}（覆盖率 {tl['coverage_percent']}%）",
        ),
        wrap_xml_block(
            "拟发布标题",
            "（未提供有效标题；跳过标题类检查，严禁把文件名当标题批）" if title_is_placeholder else clean_title,
        ),
    ]
    if rules_payload:
        for rp in rules_payload:
            if rp.get("content"):
                prompt_parts.append(
                    wrap_xml_block("规则", rp["content"], {"文件": rp.get("filename") or "规则文档"})
                )
    else:
        prompt_parts.append(wrap_xml_block("规则", "（无上传规则文档）"))
    manual_text = "\n\n".join(numbered_manual_rules) if numbered_manual_rules else "（无）"
    prompt_parts.append(wrap_xml_block("手动规则", manual_text))
    if has_baseline:
        prompt_parts.append(
            wrap_xml_block(
                "对照脚本",
                (script_text or "").strip()[:3500],
                {"说明": "仅供参考，严禁当作实际成片口播引用"},
            )
        )
    if tl["unavailable_intervals"]:
        unavail_lines = "\n".join(
            f"- {fmt_stamp_m_ss(u.get('start', 0))}–{fmt_stamp_m_ss(u.get('end', 0))}：{u.get('reason') or '画面未观测'}"
            for u in tl["unavailable_intervals"]
        )
        prompt_parts.append(wrap_xml_block("未观测区间", unavail_lines))
    prompt_parts.append(wrap_xml_block("证据时间轴", _format_evidence_lines(compact_evidence)))
    prompt_parts.append(
        "请严格依据上述 `<证据时间轴>` 对照 `<规则>` 逐条审核，非全片项必须原样照抄对应行的 `M:SS–M:SS` 与秒数，只输出 JSON。"
    )
    user_prompt = "\n\n".join(prompt_parts)

    review_obj, model_used = await request_audit_json(
        [
            {"role": "system", "content": VIDEO_FINAL_REVIEW_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        validate=lambda obj: _validate_video_review(obj, duration, required_rule_ids),
        task_type="text",
        long_context=True,
        max_repair_rounds=2,
        trace_name="video_final_review",
        task_id=tid,
    )
    items = _normalize_video_items(
        review_obj["items"],
        duration,
        bonus_rule_ids=bonus_rule_ids,
    )

    real_frames_used = sum(
        int(p.get("real_frames") or 0) for p in pieces if not p.get("unavailable")
    )

    coverage = {
        "coverage_percent": tl["coverage_percent"],
        "valid_segments": tl["valid_segments"],
        "total_segments": tl["total_segments"],
        "unavailable_intervals": tl["unavailable_intervals"],
        "audio_status": audio["status"],
        "audio_notice": audio.get("notice", ""),
        "sampling": {
            "window_seconds": window_sec,
            "fps": fps,
            "basis": "valid_windows",
            "full_frame": False,
        },
        "incomplete": bool(tl["unavailable_intervals"]) or audio["status"] in ("unavailable", "incomplete"),
    }
    items = _apply_video_evidence_guards(
        items,
        duration=duration,
        unavailable_intervals=coverage["unavailable_intervals"],
        audio_status=coverage["audio_status"],
    )
    issues_count = sum(1 for r in items if r.get("status") == "issue")
    response = {
        "ok": True,
        "status": "partial" if coverage["incomplete"] else "ok",
        "model": model_used,
        "duration": duration,
        "rule_files": [d["filename"] for d in rule_docs],
        "items": items,
        "coverage": coverage,
    }

    # 仅在无音频/视觉异常缺失时写入终审缓存
    can_cache = not coverage["incomplete"]
    saved_cache = False
    cache_warning = ""
    if can_cache:
        try:
            atomic_write_text(review_cache_file, json.dumps(response, ensure_ascii=False))
            saved_cache = True
        except Exception:
            logger.exception("视频终审缓存写入失败: task=%s model=%s", tid, model_used)
            cache_warning = "诊断完成，但复诊缓存写入失败。"

    save_warning = ""
    try:
        response["record_id"] = await asyncio.to_thread(
            save_video_diagnosis,
            title=clean_title,
            filename=filename or "本地成片",
            duration_sec=duration,
            rule_files=[d["filename"] for d in rule_docs],
            model_used=model_used,
            items=items,
            issues_count=issues_count,
            task_id=tid,
            user_id=uid,
        )
    except Exception:
        logger.exception("视频诊断结果入库失败: task=%s model=%s", tid, model_used)
        save_warning = "诊断已完成，但历史记录保存失败，请稍后重试或先导出报告。"
    saved = response.get("record_id") is not None
    response["status"] = "ok" if saved and not coverage["incomplete"] else "partial"
    response["saved"] = saved
    response["saved_cache"] = saved_cache
    response["save_warning"] = "；".join(x for x in (save_warning, cache_warning) if x)

    total_ms = int((time.perf_counter() - started) * 1000)
    optional_count = sum(1 for r in items if r.get("status") == "optional")
    unverifiable_count = sum(1 for r in items if r.get("status") == "unverifiable")
    logger.info(
        "视频双轨诊断终审完成 (%dms): user=%s task=%s model=%s frames=%d items=%d issues=%d optional=%d unverifiable=%d incomplete=%s saved_cache=%s saved=%s",
        total_ms,
        log_ref(uid),
        tid,
        model_used,
        real_frames_used,
        len(items),
        issues_count,
        optional_count,
        unverifiable_count,
        coverage["incomplete"],
        saved_cache,
        saved,
    )
    track_event(
        "video_diagnose",
        status="ok" if saved and saved_cache else "partial",
        saved=saved,
        saved_cache=saved_cache,
        incomplete=coverage["incomplete"],
        task_id=tid,
        duration_ms=total_ms,
        user_id=uid,
        model=model_used,
        pipeline="dual_track",
        duration_sec=duration,
        coverage_percent=tl["coverage_percent"],
        audio_status=audio["status"],
        items_count=len(items),
        issues_count=issues_count,
    )
    return response
