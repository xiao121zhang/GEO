"""规则分析异步任务编排：采集去重 → 单视频解析 → 分组汇总 → 原子落库与心跳维护。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import config
from app.core.runtime import track_event
from app.core.storage import (
    IdempotencyConflictError,
    claim_pending_run,
    create_rule_analysis_run,
    finalize_run,
    reconcile_stale_runs,
    save_collected_videos,
    touch_run_heartbeat,
    update_collected_video_result,
    update_run_progress,
)
from app.diagnosis.video.pipeline import _hash_file_sha256

from .collector import VideoCollectorProvider, get_collector_provider
from .schemas import RULE_SCORING_VERSION
from .rule_summarizer import summarize_single_group_async
from .schemas import (
    CollectedVideoSample,
    MAX_SAMPLES_PER_RUN,
    MAX_UNIQUE_VIDEOS_PER_RUN,
    MISSING_INTENT_KEY,
    QuestionSnapshot,
    RuleAnalysisError,
    compute_request_hash,
    normalize_mock_samples_input,
    normalize_questions_input,
    normalize_source_mode,
    validate_request_key,
)
from .video_analyzer import analyze_single_video_async, compute_profile_version

logger = logging.getLogger(__name__)

# 进程内活跃后台任务集合（随 FastAPI lifespan 优雅清理）
_ACTIVE_RUN_TASKS: set[asyncio.Task[Any]] = set()
HEARTBEAT_INTERVAL_SEC = 15.0
STALE_RUN_TIMEOUT_SEC = 600


async def shutdown_rule_analysis_tasks() -> None:
    """服务关闭时取消仍在运行的进程内规则分析任务。"""
    tasks = list(_ACTIVE_RUN_TASKS)
    for t in tasks:
        if not t.done():
            t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _ACTIVE_RUN_TASKS.clear()


def _group_questions(questions: list[QuestionSnapshot]) -> list[dict[str, Any]]:
    """按 (type, intent) 组织问题分组；空意图每条问题单独成组（missing_intent），不混组。"""
    groups: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for q in questions:
        if q.intent_missing:
            gkey = f"{q.type}:{MISSING_INTENT_KEY}:{q.question_key}"
        else:
            gkey = f"{q.type}:{q.intent}"
        if gkey not in by_key:
            g = {
                "group_key": gkey,
                "question_type": q.type,
                "intent": q.intent,
                "intent_missing": q.intent_missing,
                "questions": [],
            }
            by_key[gkey] = g
            groups.append(g)
        by_key[gkey]["questions"].append(q)
    return groups


def _sample_group_key(sample: CollectedVideoSample) -> str:
    from app.core.question_rules import question_text_key

    if not sample.intent:
        return f"{sample.question_type}:{MISSING_INTENT_KEY}:{question_text_key(sample.question_text)}"
    return f"{sample.question_type}:{sample.intent}"


async def submit_rule_analysis_run_async(
    *,
    user_id: str,
    task_id: str,
    body: dict[str, Any],
    idempotency_key: str | None = None,
    provider: VideoCollectorProvider | None = None,
    launch_background: bool = True,
) -> tuple[dict[str, Any], bool]:
    """校验输入、预检查采集源、落库创建 pending 任务并调度后台执行。"""
    source_mode = normalize_source_mode(body.get("source_mode") or "mock")
    questions = normalize_questions_input(body.get("questions"))
    raw_samples = body.get("samples")
    if raw_samples is not None and source_mode != "mock":
        raise RuleAnalysisError("仅 source_mode=mock 时允许传入 samples[]", code="invalid_samples", status_code=400)
    mock_samples = normalize_mock_samples_input(raw_samples)
    req_key = validate_request_key(idempotency_key)

    active_provider = provider or get_collector_provider(source_mode)
    # 爬虫未配置时立即返回 501 crawler_not_configured，不创建无效任务，绝不静默切换为 mock
    active_provider.ensure_configured()

    req_hash = compute_request_hash(
        task_id=task_id,
        source_mode=source_mode,
        questions=questions,
        samples=mock_samples,
    )
    input_snapshot = {
        "task_id": task_id,
        "source_mode": source_mode,
        "questions": [q.to_dict() for q in questions],
        "mock_samples": mock_samples,
    }
    try:
        run_row, created = await asyncio.to_thread(
            create_rule_analysis_run,
            user_id=user_id,
            task_id=task_id,
            source_mode=source_mode,
            request_key=req_key,
            request_hash=req_hash,
            input_snapshot=input_snapshot,
        )
    except IdempotencyConflictError as exc:
        raise RuleAnalysisError(str(exc), code="idempotency_conflict", status_code=409) from exc

    if created and launch_background:
        task = asyncio.create_task(
            execute_rule_analysis_run_async(
                run_id=run_row["run_id"],
                user_id=user_id,
                task_id=task_id,
                source_mode=source_mode,
                questions=questions,
                mock_samples=mock_samples,
                provider=active_provider,
            ),
            name=f"rule-analysis-{run_row['run_id']}",
        )
        _ACTIVE_RUN_TASKS.add(task)
        task.add_done_callback(_ACTIVE_RUN_TASKS.discard)

    return run_row, created


async def _heartbeat_loop(run_id: str, stopped: asyncio.Event) -> None:
    fail_count = 0
    last_err = ""
    while not stopped.is_set():
        await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
        try:
            if not await asyncio.to_thread(touch_run_heartbeat, run_id):
                stopped.set()
        except Exception as exc:
            fail_count += 1
            last_err = type(exc).__name__
    if fail_count:
        logger.warning("规则分析心跳更新累计异常: run_id=%s failed_ticks=%d last_type=%s", run_id, fail_count, last_err)


async def execute_rule_analysis_run_async(
    *,
    run_id: str,
    user_id: str,
    task_id: str,
    source_mode: str,
    questions: list[QuestionSnapshot],
    mock_samples: list[dict[str, Any]] | None = None,
    provider: VideoCollectorProvider | None = None,
) -> dict[str, Any] | None:
    """执行单个规则分析任务（通过数据库条件更新领取 pending，避免多进程重复执行）。"""
    claimed = await asyncio.to_thread(claim_pending_run, run_id)
    if not claimed:
        logger.info("规则分析任务已被其他执行器领取或非 pending 状态: run_id=%s", run_id)
        return None

    stopped = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat_loop(run_id, stopped))
    active_provider = provider or get_collector_provider(source_mode)
    failures: list[dict[str, Any]] = []

    total_associations = 0
    total_videos = 0
    parsed_videos = 0
    failed_videos = 0
    missing_media_count = 0
    incomplete_videos = 0

    def counts():
        return dict(total_associations=total_associations, total_videos=total_videos,
                    parsed_videos=parsed_videos, failed_videos=failed_videos,
                    incomplete_videos=incomplete_videos, missing_media_count=missing_media_count)

    async def progress(**stage):
        if not stopped.is_set() and not await asyncio.to_thread(update_run_progress, run_id, **counts(), **stage):
            stopped.set()
        return not stopped.is_set()

    try:
        # 1. 采集与去重
        raw_collected = await active_provider.collect_samples(
            task_id=task_id,
            questions=questions,
            mock_samples=mock_samples,
        )
        deduped_samples: list[CollectedVideoSample] = []
        seen_sample_keys: set[str] = set()
        for sample in raw_collected:
            if sample.sample_key in seen_sample_keys:
                continue
            seen_sample_keys.add(sample.sample_key)
            deduped_samples.append(sample)

        if len(deduped_samples) > MAX_SAMPLES_PER_RUN:
            raise RuleAnalysisError(
                f"去重后仍有 {len(deduped_samples)} 条采集关联，超过上限 {MAX_SAMPLES_PER_RUN} 条，请拆批提交",
                code="sample_limit_exceeded",
                status_code=400,
            )

        total_associations = len(deduped_samples)
        db_records: list[dict[str, Any]] = []
        unique_media_by_sha: dict[str, Path] = {}
        sample_sha_map: dict[str, str] = {}

        for sample in deduped_samples:
            if stopped.is_set():
                return None
            resolved_path = active_provider.resolve_media(sample.media_ref)

            if resolved_path is None or not resolved_path.exists():
                missing_media_count += 1
                err_msg = f"未能定位受控媒体文件: media_ref={sample.media_ref or '(空)'}"
                failures.append(
                    {
                        "stage": "collect",
                        "sample_key": sample.sample_key,
                        "video_id": sample.video_id,
                        "question_text": sample.question_text,
                        "reason": err_msg,
                    }
                )
                db_records.append(
                    {
                        **sample.to_dict(),
                        "normalized_intent": sample.normalized_intent,
                        "video_sha256": "",
                        "profile_id": "",
                        "status": "missing_media",
                        "error_message": err_msg,
                    }
                )
                continue

            sha, size = await asyncio.to_thread(_hash_file_sha256, resolved_path)
            if size <= 0:
                missing_media_count += 1
                err_msg = "媒体文件为空"
                failures.append(
                    {
                        "stage": "collect",
                        "sample_key": sample.sample_key,
                        "video_id": sample.video_id,
                        "question_text": sample.question_text,
                        "reason": err_msg,
                    }
                )
                db_records.append(
                    {
                        **sample.to_dict(),
                        "normalized_intent": sample.normalized_intent,
                        "video_sha256": "",
                        "profile_id": "",
                        "status": "missing_media",
                        "error_message": err_msg,
                    }
                )
                continue

            sample_sha_map[sample.sample_key] = sha
            unique_media_by_sha.setdefault(sha, resolved_path)
            db_records.append(
                {
                    **sample.to_dict(),
                    "normalized_intent": sample.normalized_intent,
                    "video_sha256": sha,
                    "profile_id": "",
                    "status": "pending",
                    "error_message": "",
                }
            )

        if len(unique_media_by_sha) > MAX_UNIQUE_VIDEOS_PER_RUN:
            raise RuleAnalysisError(
                f"本轮去重后包含 {len(unique_media_by_sha)} 条独立视频，超过上限 {MAX_UNIQUE_VIDEOS_PER_RUN} 条，请拆批提交",
                code="video_limit_exceeded",
                status_code=400,
            )

        total_videos = len(unique_media_by_sha)
        await asyncio.to_thread(
            save_collected_videos,
            run_id=run_id,
            user_id=user_id,
            task_id=task_id,
            records=db_records,
        )
        if not await progress(status="analyzing"):
            return None

        # 2. 按内容 SHA-256 去重解析独立视频（单视频失败不拖垮其他视频）
        profiles_by_sha: dict[str, dict[str, Any]] = {}
        video_errors_by_sha: dict[str, str] = {}
        video_concurrency = max(1, int(getattr(config, "VIDEO_MAX_CONCURRENCY", 2)))
        sem = asyncio.Semaphore(video_concurrency)

        async def _parse_one(sha: str, media_path: Path) -> None:
            nonlocal parsed_videos, failed_videos, incomplete_videos
            async with sem:
                if stopped.is_set():
                    return
                try:
                    profile = await analyze_single_video_async(
                        video_path=media_path,
                        user_id=user_id,
                        task_id=task_id,
                        video_sha256=sha,
                    )
                    if profile['status'] == 'completed':
                        parsed_videos += 1
                    elif profile['status'] == 'incomplete':
                        incomplete_videos += 1
                        reasons = profile['features']['facts'].get('incomplete_reasons') or ['取证不完整']
                        video_errors_by_sha[sha] = '；'.join(reasons)
                        failures.append(dict(stage='capture', video_sha256=sha, reason=video_errors_by_sha[sha]))
                    else:
                        raise ValueError('无可用视频画像')
                    profiles_by_sha[sha] = profile
                except Exception as exc:
                    err_msg = str(exc) or type(exc).__name__
                    video_errors_by_sha[sha] = err_msg
                    failed_videos += 1
                    failures.append(
                        {
                            "stage": "analyze",
                            "video_sha256": sha,
                            "reason": err_msg,
                        }
                    )
                finally:
                    try:
                        await progress()
                    except Exception:
                        logger.exception("进度更新失败，下一次写入将重试: run_id=%s", run_id)

        if unique_media_by_sha:
            await asyncio.gather(*(_parse_one(sha, path) for sha, path in unique_media_by_sha.items()))

        if stopped.is_set():
            return None
        # 回填每条采集关联的画像 ID 与状态
        for sample in deduped_samples:
            sha = sample_sha_map.get(sample.sample_key)
            if not sha:
                continue
            if sha in profiles_by_sha:
                prof = profiles_by_sha[sha]
                await asyncio.to_thread(
                    update_collected_video_result,
                    run_id=run_id,
                    sample_key=sample.sample_key,
                    video_sha256=sha,
                    profile_id=prof["profile_id"],
                    status=prof["status"],
                    error_message=video_errors_by_sha.get(sha, ""),
                )
            else:
                err_msg = video_errors_by_sha.get(sha, "视频解析失败")
                await asyncio.to_thread(
                    update_collected_video_result,
                    run_id=run_id,
                    sample_key=sample.sample_key,
                    video_sha256=sha,
                    profile_id="",
                    status="failed",
                    error_message=err_msg,
                )

        # 3. 按 (question_type, intent) 分组汇总
        if not await progress(status="summarizing"):
            return None
        question_groups = _group_questions(questions)

        samples_by_group: dict[str, list[CollectedVideoSample]] = {g["group_key"]: [] for g in question_groups}
        for sample in deduped_samples:
            gkey = _sample_group_key(sample)
            if gkey in samples_by_group:
                samples_by_group[gkey].append(sample)

        group_results: list[dict[str, Any]] = []
        group_summarize_failures = 0

        for g in question_groups:
            if stopped.is_set():
                return None
            gkey = g["group_key"]
            g_samples = samples_by_group.get(gkey) or []
            valid_by_sha: dict[str, dict[str, Any]] = {}
            failed_shas_in_group: set[str] = set()
            missing_in_group = 0

            for sample in g_samples:
                sha = sample_sha_map.get(sample.sample_key)
                if not sha:
                    missing_in_group += 1
                    continue
                if sha in profiles_by_sha:
                    entry = valid_by_sha.setdefault(
                        sha,
                        {
                            "video_sha256": sha,
                            "profile": profiles_by_sha[sha],
                            "associations": [],
                        },
                    )
                    entry["associations"].append(sample.to_dict())
                else:
                    failed_shas_in_group.add(sha)

            g_res = await summarize_single_group_async(
                group_key=gkey,
                question_type=g["question_type"],
                intent=g["intent"],
                intent_missing=g["intent_missing"],
                questions=g["questions"],
                valid_unique_videos=list(valid_by_sha.values()),
                failed_video_count=len(failed_shas_in_group) + missing_in_group,
                task_id=task_id,
            )
            if g_res.get("status") in ("failed", "context_limit_exceeded"):
                group_summarize_failures += 1
                failures.append(
                    {
                        "stage": "summarize",
                        "group_key": gkey,
                        "reason": g_res.get("notice") or "分组汇总失败",
                    }
                )
            group_results.append(g_res)

        # 4. 组装最终结果与终态
        ver_info = compute_profile_version()
        videos_output: list[dict[str, Any]] = []
        for sha, prof in profiles_by_sha.items():
            related = [s.to_dict() for s in deduped_samples if sample_sha_map.get(s.sample_key) == sha]
            videos_output.append(
                {
                    "video_sha256": sha,
                    "profile_id": prof["profile_id"],
                    "profile_version": prof["profile_version"],
                    "cache_hit": bool(prof.get("cache_hit")),
                    "status": prof["status"],
                    "video_ids": sorted({r["video_id"] for r in related}),
                    "association_count": len(related),
                    "features": prof["features"],
                    "evidence_summary": prof["evidence_summary"],
                }
            )

        has_failures = bool(failures)
        if not has_failures:
            final_status = "completed"
        elif profiles_by_sha and group_summarize_failures < len(group_results):
            final_status = "partial"
        else:
            final_status = "failed"

        result_payload = {
            "source": source_mode,
            "status": final_status,
            "profile_version": ver_info["profile_version"],
            "counts": counts(),
            "scoring_version": RULE_SCORING_VERSION,
            "videos": videos_output,
            "groups": group_results,
            "failures": failures,
        }
        usable = sum(len(g.get(key) or []) for g in group_results for key in ('common_rules', 'dynamic_rules'))
        result_payload['counts']['usable_rule_count'] = usable
        if stopped.is_set() or not await asyncio.to_thread(
            finalize_run, run_id, status=final_status, result=result_payload,
            **counts(), usable_rule_count=usable, scoring_version=RULE_SCORING_VERSION,
            error_message="" if final_status != "failed" else failures[0]["reason"],
        ):
            return None
        track_event(
            "rule_analysis_run",
            status=final_status,
            task_id=task_id,
            source_mode=source_mode,
            total_videos=total_videos,
            parsed_videos=parsed_videos,
            failed_videos=failed_videos,
        )
        return result_payload
    except Exception as exc:
        err_msg = str(exc) or type(exc).__name__
        logger.exception("规则分析任务异常终止: run_id=%s task=%s", run_id, task_id)
        failures.append({"stage": "run", "reason": err_msg})
        result_payload = {
            "source": source_mode,
            "status": "failed",
            "counts": counts(),
            "scoring_version": RULE_SCORING_VERSION,
            "videos": [],
            "groups": [],
            "failures": failures,
        }
        if not await asyncio.to_thread(
            finalize_run, run_id, status="failed", result=result_payload,
            **counts(), usable_rule_count=0, scoring_version=RULE_SCORING_VERSION, error_message=err_msg,
        ):
            return None
        return result_payload
    finally:
        hb_task.cancel()
        try:
            await hb_task
        except asyncio.CancelledError:
            pass


def reconcile_stale_rule_analysis_runs() -> int:
    return reconcile_stale_runs(stale_after_sec=STALE_RUN_TIMEOUT_SEC)
