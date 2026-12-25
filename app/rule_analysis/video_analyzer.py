"""单视频客观事实解析与版本化内容画像缓存（V2）。

原则：
1. 复用 app/diagnosis/video/pipeline.py 中的 capture_video_evidence_async，不读取诊断规则、不调用合规终审、不写诊断历史。
2. 完整保留所有合并后的证据索引（不截断丢失中后段/结尾）；送入模型时按「必要证据 → 开头 → 结尾 → 核心论证 → 中段均衡采样」预算选取，并显式记录省略范围。
3. 内容画像只记录视频本体事实（时长、音轨、画面/音频缺失区间、证据索引、固定维度、动态特征）；严禁写入标题、提问词、意图匹配、互动数据或账号信息。
4. 进程内通过 _PROFILE_INFLIGHT Singleflight 合并并发解析，等待者取消不影响共享任务；数据库层原子 UPSERT 且禁止失败/不完整覆盖已有完整画像。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import config
from app.core.llm_client import AuditModelError, request_audit_json
from app.core.prompt_text import wrap_xml_block
from app.core.runtime import get_video_semaphore
from app.core.storage import get_reusable_video_profile, save_video_feature_profile
from app.diagnosis.video.audio import AUDIO_POLICY_VERSION
from app.diagnosis.video.pipeline import (
    _hash_file_sha256,
    _model_chain_identity,
    capture_video_evidence_async,
)
from app.diagnosis.video.prompts import FRAME_OBSERVATION_SYSTEM_PROMPT
from app.diagnosis.video.timeline import fmt_stamp_m_ss
from app.diagnosis.video.vision import FRAME_OBSERVATION_VERSION

from .prompts import SINGLE_VIDEO_FEATURE_SYSTEM_PROMPT
from .schemas import (
    FEATURE_EXTRACT_PROMPT_VERSION,
    PROFILE_SCHEMA_VERSION,
    RuleAnalysisError,
    SingleVideoFeatures,
)

logger = logging.getLogger(__name__)

# 进程内 Singleflight 去重表：key = (user_id, task_id, video_sha256, profile_version)
_PROFILE_INFLIGHT: dict[tuple[str, str, str, str], asyncio.Task[dict[str, Any]]] = {}

REQUIRED_FEATURE_KEYS = (
    "opening_3_5s",
    "body_structure",
    "core_claims",
    "ending_style",
    "proof_and_credibility",
    "visual_and_subtitle",
    "content_type",
    "editing_pace",
    "dynamic_features",
)
ALLOWED_PACE_VALUES = {"fast", "medium", "slow"}
SINGLE_VIDEO_PROMPT_EVIDENCE_BUDGET = 60


def compute_profile_version() -> dict[str, Any]:
    """计算内容画像版本指纹：覆盖视觉/ASR/提取模型、采样参数、音频策略、特征结构与提示词。"""
    vl_chain = config.get_model_chain("multimodal")
    asr_chain = config.get_model_chain("asr") if config.VIDEO_ASR_ENABLED else []
    text_chain = config.get_model_chain("text")

    vl_id = _model_chain_identity(vl_chain)
    asr_id = _model_chain_identity(asr_chain) if config.VIDEO_ASR_ENABLED else "disabled"
    text_id = _model_chain_identity(text_chain)
    window_sec = config.VIDEO_REVIEW_WINDOW_SECONDS
    fps = config.VIDEO_REVIEW_FPS
    obs_prompt_sig = hashlib.sha256(FRAME_OBSERVATION_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    feat_prompt_sig = hashlib.sha256(SINGLE_VIDEO_FEATURE_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    audio_policy_key = f"{AUDIO_POLICY_VERSION}|{asr_id}" if config.VIDEO_ASR_ENABLED else "disabled"

    payload = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "prompt_version": FEATURE_EXTRACT_PROMPT_VERSION,
        "frame_obs_version": FRAME_OBSERVATION_VERSION,
        "evidence_index_version": "raw-v2",
        "evidence_budget": SINGLE_VIDEO_PROMPT_EVIDENCE_BUDGET,
        "obs_prompt_sig": obs_prompt_sig,
        "feat_prompt_sig": feat_prompt_sig,
        "vl_model": vl_id,
        "audio_policy": audio_policy_key,
        "text_model": text_id,
        "window_sec": window_sec,
        "fps": fps,
    }
    version_hash = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    return {
        "profile_version": f"v{PROFILE_SCHEMA_VERSION}_{version_hash}",
        "schema_version": PROFILE_SCHEMA_VERSION,
        "prompt_version": FEATURE_EXTRACT_PROMPT_VERSION,
        "vl_chain": vl_chain,
        "vl_id": vl_id,
        "audio_policy_key": audio_policy_key,
        "obs_prompt_sig": obs_prompt_sig,
        "window_sec": window_sec,
        "fps": fps,
        "fingerprint": payload,
    }


def _parse_end_from_timecode(timecode: str, fallback: float) -> float:
    parts = str(timecode or "").replace("—", "–").replace("-", "–").split("–")
    if len(parts) < 2:
        return fallback
    end_str = parts[-1].strip()
    if ":" not in end_str:
        return fallback
    try:
        mins, secs = end_str.split(":", 1)
        return round(float(int(mins) * 60 + float(secs)), 2)
    except (ValueError, TypeError):
        return fallback


def _build_evidence_index(timeline_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """逐条编号，原始来源与供下游筛选的通道标签分开保存。"""
    indexed: list[dict[str, Any]] = []
    for ev in timeline_items:
        if not isinstance(ev, dict) or not _has_text(ev.get("text")):
            continue
        text = ev["text"]
        start_sec = float(ev.get("start", ev.get("start_sec")) or 0.0)
        raw_end = ev.get("end", ev.get("end_sec"))
        end_sec = float(raw_end) if raw_end is not None else _parse_end_from_timecode(ev.get("timecode"), start_sec)
        end_sec = max(start_sec, end_sec)
        channel = ev.get("channel") or ev.get("kind") or "visual"
        audio = channel in ("asr", "audio") or ev.get("source") == "asr" or ev.get("kind") == "audio"
        source = "asr" if audio else f"visual:{channel}"
        precision = ev.get("timePrecision") or ev.get("time_precision") or ("range" if audio else "frame")
        idx = len(indexed) + 1
        indexed.append(
            {
                **copy.deepcopy(ev),
                "raw_source": ev.get("source"),
                "evidence_id": f"E{idx:03d}",
                "source": source,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "span_sec": round(end_sec - start_sec, 2),
                "time_precision": precision,
                "time_range": f"{fmt_stamp_m_ss(start_sec)}-{fmt_stamp_m_ss(end_sec)}",
                "text": text,
            }
        )
    return indexed


def _prompt_evidence(ev: dict[str, Any]) -> dict[str, Any]:
    summary = {k: ev[k] for k in (
        "evidence_id", "source", "start_sec", "end_sec", "span_sec", "time_range",
        "time_precision", "elementType", "legibility", "boundaryConfidence",
    ) if k in ev}
    text = ev["text"]
    summary["text"] = text if len(text) <= 300 else text[:199] + "…" + text[-100:]
    return summary


def select_evidence_for_prompt(
    evidence_index: list[dict[str, Any]],
    *,
    duration_sec: float,
    max_items: int = SINGLE_VIDEO_PROMPT_EVIDENCE_BUDGET,
    pinned_ids: set[str] | list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """分层预算选取送入模型的证据：
    1. pinned_ids（必要证据，强制保留；若必要证据本身超过 max_items 则明确报错，不静默截断）
    2. 开头关键证据（前 10s 或前 15%）
    3. 结尾关键证据（后 10s 或后 15%）
    4. 核心论证/视觉元素/叠字（visual:element, visual:overlay）
    5. 中段证据按时间顺序均衡采样
    """
    total = len(evidence_index)
    by_id = {ev["evidence_id"]: i for i, ev in enumerate(evidence_index)}
    unique_pinned = set(pinned_ids or ())

    if len(unique_pinned) > max_items:
        raise RuleAnalysisError(
            f"必要关键证据数量（{len(unique_pinned)} 条）超过上下文预算上限（{max_items} 条），已停止执行以避免静默截断",
            code="evidence_budget_exceeded",
            status_code=400,
        )

    missing = unique_pinned.difference(by_id)
    if missing:
        raise RuleAnalysisError(f"必要证据缺失: {', '.join(sorted(missing))}", code="missing_evidence", status_code=400)

    if total <= max_items:
        meta = {
            "original_count": total,
            "selected_count": total,
            "omitted_count": 0,
            "omitted_intervals": [],
            "coverage_note": f"已传入全部 {total} 条证据（无省略）。",
        }
        return [_prompt_evidence(ev) for ev in evidence_index], meta

    selected_indices: set[int] = {by_id[eid] for eid in unique_pinned}
    dur = max(float(duration_sec or 0.0), max((float(ev.get("end_sec") or 0.0) for ev in evidence_index), default=0.0))
    head_limit = min(10.0, max(5.0, dur * 0.15))
    tail_start = max(0.0, dur - min(10.0, max(5.0, dur * 0.15)))

    opening_idx = [i for i, ev in enumerate(evidence_index) if i not in selected_indices and float(ev.get("start_sec") or 0.0) <= head_limit]
    ending_idx = [i for i, ev in enumerate(evidence_index) if i not in selected_indices and float(ev.get("end_sec") or 0.0) >= tail_start]
    high_value_idx = [
        i
        for i, ev in enumerate(evidence_index)
        if i not in selected_indices
        and i not in opening_idx
        and i not in ending_idx
        and ev.get("source") in ("visual:element", "visual:overlay")
    ]

    def _add_evenly(candidates: list[int], budget: int) -> None:
        if budget <= 0 or not candidates:
            return
        if len(candidates) <= budget:
            selected_indices.update(candidates)
            return
        step = (len(candidates) - 1) / max(1, budget - 1) if budget > 1 else 0.0
        for k in range(budget):
            pos = min(len(candidates) - 1, int(round(k * step)))
            selected_indices.add(candidates[pos])

    # 优先保障开头和结尾，各分配合理预算，再补充高价值证据和中段均衡采样
    rem = max_items - len(selected_indices)
    if rem > 0 and (opening_idx or ending_idx):
        half_edge = max(1, min(len(opening_idx), max(rem // 3, 1)))
        tail_edge = max(1, min(len(ending_idx), max(rem // 3, 1)))
        if half_edge + tail_edge > rem:
            half_edge = rem // 2
            tail_edge = rem - half_edge
        _add_evenly(opening_idx, half_edge)
        _add_evenly(ending_idx[::-1], tail_edge)

    rem = max_items - len(selected_indices)
    if rem > 0 and high_value_idx:
        hv_budget = min(len(high_value_idx), max(1, rem // 2))
        _add_evenly(high_value_idx, hv_budget)

    rem = max_items - len(selected_indices)
    if rem > 0:
        remaining_idx = [i for i in range(total) if i not in selected_indices]
        _add_evenly(remaining_idx, rem)

    ordered = [_prompt_evidence(evidence_index[i]) for i in sorted(selected_indices)]
    omitted_idx = [i for i in range(total) if i not in selected_indices]

    omitted_intervals: list[dict[str, Any]] = []
    if omitted_idx:
        run_start = omitted_idx[0]
        run_prev = omitted_idx[0]
        for idx in omitted_idx[1:] + [-1]:
            if idx == run_prev + 1:
                run_prev = idx
                continue
            s_sec = float(evidence_index[run_start].get("start_sec") or 0.0)
            e_sec = float(evidence_index[run_prev].get("end_sec") or s_sec)
            omitted_intervals.append(
                {
                    "start_sec": round(s_sec, 2),
                    "end_sec": round(e_sec, 2),
                    "time_range": f"{fmt_stamp_m_ss(s_sec)}-{fmt_stamp_m_ss(e_sec)}",
                    "omitted_count": run_prev - run_start + 1,
                }
            )
            run_start = idx
            run_prev = idx

    omitted_desc = "、".join(f"{o['time_range']}({o['omitted_count']}条)" for o in omitted_intervals[:6])
    coverage_note = (
        f"共 {total} 条合并证据，受上下文预算限制选取 {len(ordered)} 条（已优先保留必要、开头、结尾及核心证据），"
        f"省略 {len(omitted_idx)} 条（省略区间：{omitted_desc}；未展示不代表不存在）。"
    )
    meta = {
        "original_count": total,
        "selected_count": len(ordered),
        "omitted_count": len(omitted_idx),
        "omitted_intervals": omitted_intervals,
        "coverage_note": coverage_note,
    }
    return ordered, meta


def _format_indexed_evidence(evidence_items: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for ev in evidence_items:
        prec = ev.get('time_precision', 'frame')
        uncertain = '，待确认' if ev.get('legibility') == 'uncertain' else ''
        lines.append(
            f"[{ev['evidence_id']}] ({ev['source']} {ev['time_range']} / "
            f"{ev['start_sec']}s-{ev['end_sec']}s, precision={prec}{uncertain}) {ev['text'][:300]}"
        )
    return "\n".join(lines)


def _has_text(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _validate_single_video_features(
    obj: dict[str, Any],
    allowed_evidence_ids: set[str],
) -> list[str]:
    """严格校验单视频客观特征输出：禁止空对象、禁止全空画像、强制固定顶层字段存在、有结论必有证据。"""
    issues: list[str] = []
    if not isinstance(obj, dict) or not obj:
        return ["顶层必须是非空 JSON 对象"]

    missing_keys = [k for k in REQUIRED_FEATURE_KEYS if k not in obj]
    if missing_keys:
        issues.append(f"缺少必填固定维度字段: {', '.join(missing_keys)}")
        return issues

    def _check_ids(raw_ids: Any, path: str, *, required: bool = False) -> list[str]:
        if raw_ids is None:
            if required:
                issues.append(f"{path} 不能为空，必须提供有效证据编号")
            return []
        if not isinstance(raw_ids, list):
            issues.append(f"{path} 必须是字符串数组")
            return []
        valid_found: list[str] = []
        for eid in raw_ids:
            if not isinstance(eid, str) or eid not in allowed_evidence_ids:
                issues.append(f"{path} 包含不存在或未提供给模型的证据编号: {eid}")
            else:
                valid_found.append(eid)
        if required and not valid_found:
            issues.append(f"{path} 必须至少包含 1 个有效证据编号")
        return valid_found

    meaningful_fields = 0

    for block_key in ("opening_3_5s", "ending_style"):
        block = obj.get(block_key)
        if block is not None:
            if not isinstance(block, dict):
                issues.append(f"{block_key} 必须是对象或 null")
            else:
                has_sum = _has_text(block.get("summary"))
                _check_ids(block.get("evidence_ids"), f"{block_key}.evidence_ids", required=has_sum)
                if has_sum:
                    meaningful_fields += 1

    body = obj.get("body_structure")
    if body is not None:
        if not isinstance(body, dict):
            issues.append("body_structure 必须是对象或 null")
        else:
            supported_segment = False
            segs = body.get("segments")
            if segs is not None and not isinstance(segs, list):
                issues.append("body_structure.segments 必须是数组")
            elif isinstance(segs, list):
                for idx, seg in enumerate(segs):
                    if not isinstance(seg, dict):
                        issues.append(f"body_structure.segments[{idx}] 必须是对象")
                        continue
                    has_seg = _has_text(seg.get("summary")) or _has_text(seg.get("stage"))
                    ids = _check_ids(seg.get("evidence_ids"), f"body_structure.segments[{idx}].evidence_ids", required=has_seg)
                    if has_seg and ids:
                        supported_segment = True
                        meaningful_fields += 1
            has_summary = _has_text(body.get("summary"))
            body_ids = _check_ids(body.get("evidence_ids"), "body_structure.evidence_ids",
                                  required=has_summary and not supported_segment)
            if has_summary and body_ids:
                meaningful_fields += 1

    claims = obj.get("core_claims")
    if not isinstance(claims, list):
        issues.append("core_claims 必须是数组")
    else:
        for idx, item in enumerate(claims):
            if not isinstance(item, dict):
                issues.append(f"core_claims[{idx}] 必须是对象")
                continue
            if not _has_text(item.get("claim")):
                issues.append(f"core_claims[{idx}].claim 不能为空")
            else:
                meaningful_fields += 1
            _check_ids(item.get("evidence_ids"), f"core_claims[{idx}].evidence_ids", required=True)

    proof = obj.get("proof_and_credibility")
    if not isinstance(proof, dict):
        issues.append("proof_and_credibility 必须是对象")
    else:
        for sub_key in ("params_and_comparison", "reports_or_demos"):
            sub = proof.get(sub_key)
            if sub is not None and not isinstance(sub, list):
                issues.append(f"proof_and_credibility.{sub_key} 必须是数组")
            elif isinstance(sub, list):
                for idx, item in enumerate(sub):
                    if not isinstance(item, dict):
                        issues.append(f"proof_and_credibility.{sub_key}[{idx}] 必须是对象")
                        continue
                    if not _has_text(item.get("detail")):
                        issues.append(f"proof_and_credibility.{sub_key}[{idx}].detail 不能为空")
                    else:
                        meaningful_fields += 1
                    _check_ids(
                        item.get("evidence_ids"),
                        f"proof_and_credibility.{sub_key}[{idx}].evidence_ids",
                        required=True,
                    )

    vis = obj.get("visual_and_subtitle")
    if vis is not None:
        if not isinstance(vis, dict):
            issues.append("visual_and_subtitle 必须是对象或 null")
        else:
            has_vis = _has_text(vis.get("visual_style")) or _has_text(vis.get("subtitle_and_overlay"))
            _check_ids(vis.get("evidence_ids"), "visual_and_subtitle.evidence_ids", required=has_vis)
            if has_vis:
                meaningful_fields += 1

    ct = obj.get("content_type")
    if ct is not None and not isinstance(ct, str):
        issues.append("content_type 必须是字符串或 null")
    pace_obj = obj.get("editing_pace")
    if pace_obj is not None:
        if not isinstance(pace_obj, dict):
            issues.append("editing_pace 必须是对象或 null")
        else:
            pace_val = pace_obj.get("pace")
            shot_val = pace_obj.get("shot_estimate")
            basis_val = pace_obj.get("basis")
            if pace_val is not None and str(pace_val).strip().lower() not in ALLOWED_PACE_VALUES:
                issues.append(f"editing_pace.pace 非法: {pace_val}")
            has_pace_claim = (pace_val is not None and str(pace_val).strip() != "") or (
                shot_val is not None and str(shot_val).strip() != ""
            )
            if has_pace_claim and not _has_text(basis_val):
                issues.append("editing_pace 给出节奏或镜头估计时必须提供判断依据 basis")
            _check_ids(pace_obj.get("evidence_ids"), "editing_pace.evidence_ids", required=has_pace_claim)
            if has_pace_claim:
                meaningful_fields += 1

    dyn = obj.get("dynamic_features")
    if not isinstance(dyn, list):
        issues.append("dynamic_features 必须是数组")
    else:
        for idx, item in enumerate(dyn):
            if not isinstance(item, dict):
                issues.append(f"dynamic_features[{idx}] 必须是对象")
                continue
            if not _has_text(item.get("name")):
                issues.append(f"dynamic_features[{idx}].name 不能为空")
            if not _has_text(item.get("description")):
                issues.append(f"dynamic_features[{idx}].description 不能为空")
            _check_ids(item.get("evidence_ids"), f"dynamic_features[{idx}].evidence_ids", required=True)
            if _has_text(item.get("name")) and _has_text(item.get("description")):
                meaningful_fields += 1

    if meaningful_fields == 0:
        issues.append("所有特征维度均为空，不允许输出全空画像")

    return issues


def collect_referenced_evidence_ids(features: dict[str, Any] | None) -> set[str]:
    """收集单视频结构化特征中已引用的所有 evidence_id，供分组汇总时 pinned_ids 强制保留。"""
    refs: set[str] = set()
    if not isinstance(features, dict):
        return refs

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "evidence_ids" and isinstance(v, list):
                    for eid in v:
                        if isinstance(eid, str) and eid.strip():
                            refs.add(eid.strip())
                else:
                    _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(features)
    return refs


def _is_capture_complete(tl: dict[str, Any], audio: dict[str, Any]) -> tuple[bool, list[str]]:
    """判断取证是否达到完整可复用标准。"""
    reasons: list[str] = []
    if not tl.get("timeline"):
        reasons.append("未提取到有效画面或音频证据")
    if tl.get("unavailable_intervals"):
        reasons.append(f"存在 {len(tl['unavailable_intervals'])} 段未观测画面区间")
    audio_unavail = tl.get("unavailable_audio_intervals") or audio.get("unavailable_audio_intervals") or []
    if audio.get("status") in ("unavailable", "incomplete") or audio_unavail:
        reasons.append(f"音频转写不完整({audio.get('status')})")
    return len(reasons) == 0, reasons


async def _analyze_single_video_core(
    *,
    video_path: Path,
    user_id: str,
    task_id: str,
    sha: str,
    ver_info: dict[str, Any],
) -> dict[str, Any]:
    profile_version = ver_info["profile_version"]

    # 1. 优先复用同用户、同任务、同版本且 status=completed 的内容画像
    cached = await asyncio.to_thread(
        get_reusable_video_profile,
        user_id=user_id,
        task_id=task_id,
        video_sha256=sha,
        profile_version=profile_version,
    )
    if cached:
        return {
            "profile_id": cached["profile_id"],
            "video_sha256": sha,
            "profile_version": profile_version,
            "cache_hit": True,
            "status": cached["status"],
            "features": cached["features"],
            "evidence_summary": cached["evidence_summary"],
        }

    # 2. 沿用现有视频请求信号量进行双轨取证
    cache_dir = config.VIDEO_CACHE_DIR / sha[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    capture_key = hashlib.sha256(
        json.dumps(
            [sha, FRAME_OBSERVATION_VERSION, ver_info["obs_prompt_sig"], ver_info["vl_id"], ver_info["window_sec"], ver_info["fps"]],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:24]

    async with get_video_semaphore():
        captured = await capture_video_evidence_async(
            video_path=video_path,
            filename=video_path.name,
            cache_dir=cache_dir,
            vl_chain=ver_info["vl_chain"],
            window_sec=ver_info["window_sec"],
            fps=ver_info["fps"],
            capture_key=capture_key,
            tid=task_id,
            audio_policy_key=ver_info["audio_policy_key"],
        )

    duration = round(float(captured["duration"] or 0.0), 2)
    meta = captured["meta"]
    audio = captured["audio"]
    tl = captured["timeline"]
    evidence_index = _build_evidence_index(tl.get("timeline") or [])
    capture_complete, incomplete_reasons = _is_capture_complete(tl, audio)
    unavail_audio = list(tl.get("unavailable_audio_intervals") or audio.get("unavailable_audio_intervals") or [])

    facts_block = {
        "duration_sec": duration,
        "width": int(meta.get("width") or 0),
        "height": int(meta.get("height") or 0),
        "has_audio": bool(meta.get("has_audio")),
        "audio_status": str(audio.get("status") or "unknown"),
        "visual_valid_segments": int(tl.get("valid_segments") or 0),
        "visual_total_segments": int(tl.get("total_segments") or 0),
        "visual_coverage_percent": float(tl.get("coverage_percent") or 0.0),
        "unavailable_intervals": tl.get("unavailable_intervals") or [],
        "unavailable_audio_intervals": unavail_audio,
        "capture_complete": capture_complete,
        "incomplete_reasons": incomplete_reasons,
    }
    evidence_summary = {
        "facts": facts_block,
        "evidence_index": evidence_index,
    }

    if not evidence_index:
        err_msg = "未能从视频中提取到有效画面或音频证据"
        await asyncio.to_thread(
            save_video_feature_profile,
            user_id=user_id,
            task_id=task_id,
            video_sha256=sha,
            profile_version=profile_version,
            schema_version=PROFILE_SCHEMA_VERSION,
            prompt_version=FEATURE_EXTRACT_PROMPT_VERSION,
            features=None,
            evidence_summary=evidence_summary,
            status="failed",
            error_message=err_msg,
        )
        raise RuntimeError(err_msg)

    # 3. 按分层预算选取送入单视频特征整理的证据（保留开头、结尾、核心论证与中段均衡采样）
    selected_evidence, selection_meta = select_evidence_for_prompt(
        evidence_index,
        duration_sec=duration,
        max_items=SINGLE_VIDEO_PROMPT_EVIDENCE_BUDGET,
    )
    allowed_eids = {ev["evidence_id"] for ev in selected_evidence}

    unavail_vis_text = (
        "\n".join(
            f"- {fmt_stamp_m_ss(u.get('start', 0))}-{fmt_stamp_m_ss(u.get('end', 0))}: {u.get('reason') or '画面未观测'}"
            for u in (tl.get("unavailable_intervals") or [])
        )
        or "（无）"
    )
    unavail_aud_text = (
        "\n".join(
            f"- {fmt_stamp_m_ss(u.get('start_sec', 0))}-{fmt_stamp_m_ss(u.get('end_sec', 0))}: {u.get('reason') or '音频转写失败'}"
            for u in unavail_audio
        )
        or "（无）"
    )
    user_prompt = "\n\n".join(
        [
            wrap_xml_block(
                "视频基础事实",
                f"实际时长：{duration} 秒（{fmt_stamp_m_ss(duration)}）\n"
                f"音轨状态：{facts_block['audio_status']}（has_audio={facts_block['has_audio']}）\n"
                f"视觉覆盖率：{facts_block['visual_valid_segments']}/{facts_block['visual_total_segments']}（{facts_block['visual_coverage_percent']}%）\n"
                f"证据选取：{selection_meta['coverage_note']}",
            ),
            wrap_xml_block("未观测画面区间", unavail_vis_text),
            wrap_xml_block("音频缺失区间", unavail_aud_text),
            wrap_xml_block("带编号证据时间轴", _format_indexed_evidence(selected_evidence)),
            "请严格依据 `<带编号证据时间轴>` 输出单视频客观特征 JSON，所有固定维度顶层键必须存在，所有 evidence_ids 必须来自真实编号。",
        ]
    )
    messages = [
        {"role": "system", "content": SINGLE_VIDEO_FEATURE_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    try:
        extracted, extract_model = await request_audit_json(
            messages,
            validate=lambda obj: _validate_single_video_features(obj, allowed_eids),
            task_type="text",
            long_context=True,
            max_repair_rounds=2,
            trace_name="rule_analysis_single_video",
            task_id=task_id,
            merge_partial_repairs=False,
        )
    except (AuditModelError, Exception) as exc:
        err_msg = f"单视频特征整理失败: {exc}"
        await asyncio.to_thread(
            save_video_feature_profile,
            user_id=user_id,
            task_id=task_id,
            video_sha256=sha,
            profile_version=profile_version,
            schema_version=PROFILE_SCHEMA_VERSION,
            prompt_version=FEATURE_EXTRACT_PROMPT_VERSION,
            features=None,
            evidence_summary=evidence_summary,
            status="failed",
            error_message=err_msg,
        )
        raise

    features_obj = SingleVideoFeatures(
        facts=facts_block,
        opening_3_5s=extracted.get("opening_3_5s"),
        body_structure=extracted.get("body_structure"),
        core_claims=extracted.get("core_claims") or [],
        ending_style=extracted.get("ending_style"),
        proof_and_credibility=extracted.get("proof_and_credibility") or {},
        visual_and_subtitle=extracted.get("visual_and_subtitle"),
        content_type=extracted.get("content_type"),
        editing_pace=extracted.get("editing_pace"),
        dynamic_features=extracted.get("dynamic_features") or [],
        extract_model=extract_model,
        evidence_selection=selection_meta,
    )
    features = features_obj.to_dict()

    profile_status = "completed" if capture_complete else "incomplete"
    profile_id = await asyncio.to_thread(
        save_video_feature_profile,
        user_id=user_id,
        task_id=task_id,
        video_sha256=sha,
        profile_version=profile_version,
        schema_version=PROFILE_SCHEMA_VERSION,
        prompt_version=FEATURE_EXTRACT_PROMPT_VERSION,
        features=features,
        evidence_summary=evidence_summary,
        status=profile_status,
        error_message="; ".join(incomplete_reasons) if incomplete_reasons else "",
    )
    return {
        "profile_id": profile_id,
        "video_sha256": sha,
        "profile_version": profile_version,
        "cache_hit": False,
        "status": profile_status,
        "features": features,
        "evidence_summary": evidence_summary,
    }


async def analyze_single_video_async(
    *,
    video_path: Path,
    user_id: str,
    task_id: str,
    video_sha256: str | None = None,
) -> dict[str, Any]:
    """解析单条独立视频并返回版本化内容画像（支持进程内 Singleflight 并发合并）。"""
    if not video_path.exists() or not video_path.is_file():
        raise FileNotFoundError(f"媒体文件不存在: {video_path.name}")

    sha = video_sha256
    if not sha:
        sha, size = await asyncio.to_thread(_hash_file_sha256, video_path)
        if size <= 0:
            raise ValueError("视频文件为空")

    ver_info = compute_profile_version()
    inflight_key = (user_id, task_id, sha, ver_info["profile_version"])

    existing = _PROFILE_INFLIGHT.get(inflight_key)
    if existing is not None and not existing.done():
        logger.info("单视频画像命中进程内 Singleflight 去重，等待共享任务完成: sha=%s", sha[:12])
        result = await asyncio.shield(existing)
        cloned = copy.deepcopy(result)
        cloned["cache_hit"] = True
        return cloned

    shared_task = asyncio.create_task(
        _analyze_single_video_core(
            video_path=video_path,
            user_id=user_id,
            task_id=task_id,
            sha=sha,
            ver_info=ver_info,
        )
    )
    _PROFILE_INFLIGHT[inflight_key] = shared_task

    def _cleanup(done_task: asyncio.Task[Any]) -> None:
        if _PROFILE_INFLIGHT.get(inflight_key) is done_task:
            _PROFILE_INFLIGHT.pop(inflight_key, None)
        # 所有等待者都已取消时，也要回收共享任务的异常。
        if not done_task.cancelled():
            done_task.exception()

    shared_task.add_done_callback(_cleanup)
    # 使用 shield：单个等待者被取消时不会中断共享解析任务
    result = await asyncio.shield(shared_task)
    return copy.deepcopy(result)
