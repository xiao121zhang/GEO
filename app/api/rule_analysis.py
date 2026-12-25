"""规则分析异步任务 API 路由。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.core.runtime import log_ref, track_event
from app.core.storage import (
    get_latest_rule_analysis_run,
    get_rule_analysis_run,
    list_collected_videos,
    list_rule_analysis_runs,
)
from app.core.task_scope import MAX_TASK_ID_LENGTH
from app.rule_analysis.pipeline import (
    reconcile_stale_rule_analysis_runs,
    submit_rule_analysis_run_async,
)
from app.rule_analysis.schemas import (
    ALLOWED_SOURCE_MODES,
    RUN_STATUSES,
    RuleAnalysisError,
    normalize_source_mode,
)

from .common import CurrentUser, Timer, UserLookup, extract_task_id, json_resp, logger, read_json_object

router = APIRouter()


def _format_run_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": row["run_id"],
        "task_id": row["task_id"],
        "source": row["source_mode"],
        "is_mock": row["source_mode"] == "mock",
        "status": row["status"],
        "scoring_version": row.get("scoring_version", 0),
        "counts": {
            "total_associations": row.get("total_associations", 0),
            "total_videos": row.get("total_videos", 0),
            "parsed_videos": row.get("parsed_videos", 0),
            "incomplete_videos": row.get("incomplete_videos", 0),
            "usable_rule_count": row.get("usable_rule_count", 0),
            "failed_videos": row.get("failed_videos", 0),
            "missing_media_count": row.get("missing_media_count", 0),
        },
        "error_message": row.get("error_message") or "",
        "heartbeat_at": row.get("heartbeat_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


@router.post("/api/rule-analysis/runs")
async def api_create_rule_analysis_run(request: Request, user: CurrentUser) -> JSONResponse:
    timer = Timer()
    try:
        body = await read_json_object(request)
    except ValueError:
        return json_resp({"ok": False, "error": "请求体必须是有效的 JSON 对象", "code": "invalid_request"}, 400)

    explicit_task_id = body.get("task_id", "")
    if explicit_task_id is not None and (
        not isinstance(explicit_task_id, str) or len(explicit_task_id.strip()) > MAX_TASK_ID_LENGTH
    ):
        return json_resp(
            {"ok": False, "error": f"task_id 必须是 {MAX_TASK_ID_LENGTH} 字以内的文本", "code": "invalid_task_id"},
            400,
        )
    task_id = extract_task_id(request, explicit_task_id or "")
    idempotency_key = (request.headers.get("Idempotency-Key") or "").strip() or None

    try:
        run_row, created = await submit_rule_analysis_run_async(
            user_id=user["username"],
            task_id=task_id,
            body=body,
            idempotency_key=idempotency_key,
        )
    except RuleAnalysisError as exc:
        logger.warning(
            "创建规则分析任务拒绝: user=%s task=%s code=%s status=%d",
            log_ref(user["username"]),
            task_id,
            exc.code,
            exc.status_code,
        )
        track_event(
            "rule_analysis_create",
            status="rejected",
            task_id=task_id,
            user_id=user["id"],
            error_code=exc.code,
            duration_ms=timer.elapsed_ms(),
        )
        return json_resp({"ok": False, "error": str(exc), "code": exc.code}, exc.status_code)
    except Exception:
        logger.exception("创建规则分析任务异常: user=%s task=%s", log_ref(user["username"]), task_id)
        return json_resp({"ok": False, "error": "创建规则分析任务失败，请查看 logs/error.log", "code": "internal_error"}, 500)

    track_event(
        "rule_analysis_create",
        status="ok",
        task_id=task_id,
        user_id=user["id"],
        source_mode=run_row.get("source_mode"),
        created=created,
        duration_ms=timer.elapsed_ms(),
    )
    payload = {
        "ok": True,
        "idempotent_replay": not created,
        **_format_run_summary(run_row),
    }
    return json_resp(payload, 202)


@router.get("/api/rule-analysis/runs")
async def api_list_rule_analysis_runs(
    request: Request,
    resolve_user: UserLookup,
    task_id: str = Query(default=""),
    source_mode: str = Query(default=""),
    status: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    user = await resolve_user()
    tid = extract_task_id(request, task_id)

    clean_source: str | None = None
    if source_mode.strip():
        try:
            clean_source = normalize_source_mode(source_mode)
        except RuleAnalysisError as exc:
            return json_resp({"ok": False, "error": str(exc), "code": exc.code}, 400)

    clean_status: str | None = None
    if status.strip():
        cand = status.strip().lower()
        if cand not in RUN_STATUSES:
            return json_resp(
                {"ok": False, "error": f"status 仅支持 {' / '.join(RUN_STATUSES)}", "code": "invalid_status"},
                400,
            )
        clean_status = cand

    await asyncio.to_thread(reconcile_stale_rule_analysis_runs)
    rows, total = await asyncio.to_thread(
        list_rule_analysis_runs,
        user_id=user["username"],
        task_id=tid,
        source_mode=clean_source,
        status=clean_status,
        limit=limit,
        offset=offset,
    )
    return json_resp(
        {
            "ok": True,
            "task_id": tid,
            "total": total,
            "limit": limit,
            "offset": offset,
            "runs": [_format_run_summary(r) for r in rows],
        }
    )


@router.get("/api/rule-analysis/runs/{run_id}")
async def api_get_rule_analysis_run(
    run_id: str,
    request: Request,
    user: CurrentUser,
    task_id: str = Query(default=""),
) -> JSONResponse:
    tid = extract_task_id(request, task_id)
    await asyncio.to_thread(reconcile_stale_rule_analysis_runs)
    row = await asyncio.to_thread(
        get_rule_analysis_run,
        run_id.strip(),
        user_id=user["username"],
        task_id=tid,
    )
    if not row:
        return json_resp({"ok": False, "error": "规则分析任务不存在或无权访问", "code": "not_found"}, 404)

    associations = await asyncio.to_thread(
        list_collected_videos,
        run_id=row["run_id"],
        user_id=user["username"],
        task_id=tid,
    )
    result = row.get("result") or {}
    return json_resp(
        {
            "ok": True,
            **_format_run_summary(row),
            "questions": (row.get("input_snapshot") or {}).get("questions") or [],
            "associations": associations,
            "videos": result.get("videos") or [],
            "groups": result.get("groups") or [],
            "failures": result.get("failures") or [],
            "profile_version": result.get("profile_version") or "",
        }
    )


@router.get("/api/rule-analysis/latest")
async def api_get_latest_rule_analysis(
    request: Request,
    user: CurrentUser,
    task_id: str = Query(default=""),
    source_mode: str = Query(default="crawler"),
) -> JSONResponse:
    tid = extract_task_id(request, task_id)
    try:
        clean_source = normalize_source_mode(source_mode)
    except RuleAnalysisError as exc:
        return json_resp(
            {
                "ok": False,
                "error": f"source_mode 仅支持 {' / '.join(ALLOWED_SOURCE_MODES)}",
                "code": exc.code,
            },
            400,
        )

    row = await asyncio.to_thread(
        get_latest_rule_analysis_run,
        user_id=user["username"],
        task_id=tid,
        source_mode=clean_source,
    )
    if not row:
        return json_resp(
            {
                "ok": True,
                "task_id": tid,
                "source": clean_source,
                "is_mock": clean_source == "mock",
                "has_result": False,
                "run_id": None,
                "generated_at": None,
                "result": None,
            }
        )

    return json_resp(
        {
            "ok": True,
            "task_id": tid,
            "source": row["source_mode"],
            "is_mock": row["source_mode"] == "mock",
            "has_result": True,
            "run_id": row["run_id"],
            "status": row["status"],
            "generated_at": row["updated_at"],
            "created_at": row["created_at"],
            "result": row.get("result"),
        }
    )
