"""规则分析三张业务表（MySQL / SQLite 双引擎共用）持久化操作。

表清单：
1. geo_rule_analysis_runs      —— 规则分析任务与结果快照
2. geo_collected_videos        —— 采集关联快照（含标题、互动、账号等外部变量）
3. geo_video_feature_profiles  —— 版本化单视频内容画像缓存
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any
import uuid

from .connection import (
    _execute,
    _fetch_all,
    _fetch_one,
    _format_dt,
    _now_str,
    _open_conn,
    _parse_json_field,
    _sql,
    _use_mysql,
    init_db,
    normalize_task_id,
    normalize_user_id,
)


class IdempotencyConflictError(ValueError):
    """同一 (user_id, task_id, request_key) 传入了不同请求输入时抛出。"""


def _serialize_json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _hydrate_run_row(row: dict[str, Any] | None, *, include_large: bool = True) -> dict[str, Any] | None:
    if not row:
        return None
    out = dict(row)
    out["created_at"] = _format_dt(out.get("created_at"))
    out["updated_at"] = _format_dt(out.get("updated_at"))
    out["heartbeat_at"] = _format_dt(out.get("heartbeat_at"))
    out["total_associations"] = int(out.get("total_associations") or 0)
    out["total_videos"] = int(out.get("total_videos") or 0)
    out["parsed_videos"] = int(out.get("parsed_videos") or 0)
    out["incomplete_videos"] = int(out.get("incomplete_videos") or 0)
    out["failed_videos"] = int(out.get("failed_videos") or 0)
    out["missing_media_count"] = int(out.get("missing_media_count") or 0)
    out["usable_rule_count"] = int(out.get("usable_rule_count") or 0)
    if include_large:
        out["input_snapshot"] = _parse_json_field(out.get("input_json"), {})
        out["result"] = _parse_json_field(out.get("result_json"), {}) or None
    else:
        out.pop("input_json", None)
        out.pop("result_json", None)
    return out


def create_rule_analysis_run(
    *,
    user_id: str,
    task_id: str,
    source_mode: str,
    request_key: str | None,
    request_hash: str,
    input_snapshot: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """创建规则分析任务（支持按 user_id + task_id + request_key 幂等）。

    返回 `(run_dict, created)`；若命中已有幂等键且输入一致，返回 `(existing, False)`；
    若命中已有幂等键但 `request_hash` 不同，抛出 `IdempotencyConflictError`。
    """
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    now = _now_str()

    if request_key:
        existing = _fetch_one(
            """
            SELECT * FROM geo_rule_analysis_runs
            WHERE user_id = ? AND task_id = ? AND request_key = ?
            """,
            (uid, tid, request_key),
        )
        if existing:
            if (existing.get("request_hash") or "") != request_hash:
                raise IdempotencyConflictError("Idempotency-Key 已被不同参数的请求使用")
            return _hydrate_run_row(existing, include_large=True) or {}, False

    run_id = f"ra_{uuid.uuid4().hex[:24]}"
    input_json = _serialize_json(input_snapshot) or "{}"
    try:
        _execute(
            """
            INSERT INTO geo_rule_analysis_runs (
                run_id, user_id, task_id, source_mode, request_key, request_hash,
                input_json, status, total_associations, total_videos, parsed_videos,
                incomplete_videos, failed_videos, missing_media_count, usable_rule_count,
                result_json, error_message, heartbeat_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, 0, 0, 0, 0, 0, 0, NULL, '', ?, ?, ?)
            """,
            (run_id, uid, tid, source_mode, request_key, request_hash, input_json, now, now, now),
        )
    except Exception:
        if request_key:
            existing = _fetch_one(
                """
                SELECT * FROM geo_rule_analysis_runs
                WHERE user_id = ? AND task_id = ? AND request_key = ?
                """,
                (uid, tid, request_key),
            )
            if existing:
                if (existing.get("request_hash") or "") != request_hash:
                    raise IdempotencyConflictError("Idempotency-Key 已被不同参数的请求使用")
                return _hydrate_run_row(existing, include_large=True) or {}, False
        raise

    created_row = get_rule_analysis_run(run_id, user_id=uid, task_id=tid)
    return created_row or {"run_id": run_id, "status": "pending"}, True


def claim_pending_run(run_id: str) -> bool:
    """通过条件更新原子领取 pending 任务，避免多进程重复启动。"""
    init_db()
    now = _now_str()
    rowcount, _ = _execute(
        """
        UPDATE geo_rule_analysis_runs
        SET status = 'collecting', heartbeat_at = ?, updated_at = ?
        WHERE run_id = ? AND status = 'pending'
        """,
        (now, now, run_id),
    )
    return rowcount == 1


def touch_run_heartbeat(run_id: str) -> bool:
    """刷新运行中任务心跳；若任务已进入终态或不存在返回 False。"""
    init_db()
    now = _now_str()
    rowcount, _ = _execute(
        """
        UPDATE geo_rule_analysis_runs
        SET heartbeat_at = ?, updated_at = ?
        WHERE run_id = ? AND status IN ('collecting', 'analyzing', 'summarizing')
        """,
        (now, now, run_id),
    )
    return _matched_active_run(run_id, rowcount)


def _matched_active_run(run_id: str, rowcount: int, *, pending: bool = False) -> bool:
    # MySQL 默认只计变更行，同秒心跳和重复进度可能没有实际改值。
    if rowcount or not _use_mysql():
        return rowcount == 1
    return bool(_fetch_one(
        "SELECT 1 FROM geo_rule_analysis_runs WHERE run_id = ? "
        "AND (status IN ('collecting', 'analyzing', 'summarizing') OR (status = 'pending' AND ? = 1))",
        (run_id, int(pending)),
    ))


def update_run_progress(
    run_id: str,
    *,
    status: str | None = None,
    total_associations: int | None = None,
    total_videos: int | None = None,
    parsed_videos: int | None = None,
    incomplete_videos: int | None = None,
    failed_videos: int | None = None,
    missing_media_count: int | None = None,
    error_message: str | None = None,
) -> bool:
    """更新运行中任务进度：禁止覆盖终态，计数单调不倒退；返回是否实际更新。"""
    init_db()
    now = _now_str()
    max_fn = "GREATEST" if _use_mysql() else "MAX"
    sets = ["heartbeat_at = ?", "updated_at = ?"]
    params: list[Any] = [now, now]
    if status is not None:
        stages = ('collecting', 'analyzing', 'summarizing')
        if status not in stages:
            return False
        later = stages[stages.index(status) + 1:]
        if later:
            marks = ', '.join('?' for _ in later)
            sets.append(f'status = CASE WHEN status IN ({marks}) THEN status ELSE ? END')
            params.extend(later)
        else:
            sets.append('status = ?')
        params.append(status)
    if total_associations is not None:
        sets.append(f"total_associations = {max_fn}(total_associations, ?)")
        params.append(int(total_associations))
    if total_videos is not None:
        sets.append(f"total_videos = {max_fn}(total_videos, ?)")
        params.append(int(total_videos))
    if parsed_videos is not None:
        sets.append(f"parsed_videos = {max_fn}(parsed_videos, ?)")
        params.append(int(parsed_videos))
    if incomplete_videos is not None:
        sets.append(f"incomplete_videos = {max_fn}(incomplete_videos, ?)")
        params.append(int(incomplete_videos))
    if failed_videos is not None:
        sets.append(f"failed_videos = {max_fn}(failed_videos, ?)")
        params.append(int(failed_videos))
    if missing_media_count is not None:
        sets.append(f"missing_media_count = {max_fn}(missing_media_count, ?)")
        params.append(int(missing_media_count))
    if error_message is not None:
        sets.append("error_message = ?")
        params.append(str(error_message)[:1000])
    params.append(run_id)
    rowcount, _ = _execute(
        f"""
        UPDATE geo_rule_analysis_runs
        SET {', '.join(sets)}
        WHERE run_id = ? AND status NOT IN ('completed', 'partial', 'failed')
        """,
        tuple(params),
    )
    return _matched_active_run(run_id, rowcount, pending=True)


def finalize_run(
    run_id: str,
    *,
    status: str,
    result: dict[str, Any] | None,
    total_associations: int,
    total_videos: int,
    parsed_videos: int,
    failed_videos: int,
    missing_media_count: int,
    incomplete_videos: int = 0,
    usable_rule_count: int = 0,
    scoring_version: int | None = None,
    error_message: str = "",
) -> bool:
    """最终结果、统计数量与终态原子一起提交；禁止旧执行器覆盖已终态任务。"""
    from app.rule_analysis.schemas import RULE_SCORING_VERSION, TERMINAL_RUN_STATUSES

    if status not in TERMINAL_RUN_STATUSES:
        return False
    if scoring_version is None:
        scoring_version = (result or {}).get('scoring_version', RULE_SCORING_VERSION)
    init_db()
    now = _now_str()
    max_fn = 'GREATEST' if _use_mysql() else 'MAX'
    rowcount, _ = _execute(
        f"""
        UPDATE geo_rule_analysis_runs
        SET status = ?,
            total_associations = {max_fn}(total_associations, ?),
            total_videos = {max_fn}(total_videos, ?),
            parsed_videos = {max_fn}(parsed_videos, ?),
            incomplete_videos = {max_fn}(incomplete_videos, ?),
            failed_videos = {max_fn}(failed_videos, ?),
            missing_media_count = {max_fn}(missing_media_count, ?),
            usable_rule_count = ?,
            scoring_version = ?,
            result_json = ?,
            error_message = ?,
            heartbeat_at = ?,
            updated_at = ?
        WHERE run_id = ? AND status NOT IN ('completed', 'partial', 'failed')
        """,
        (
            status,
            int(total_associations),
            int(total_videos),
            int(parsed_videos),
            int(incomplete_videos),
            int(failed_videos),
            int(missing_media_count),
            int(usable_rule_count),
            int(scoring_version or 0),
            _serialize_json(result),
            str(error_message or "")[:1000],
            now,
            now,
            run_id,
        ),
    )
    return rowcount == 1


def reconcile_stale_runs(*, stale_after_sec: int = 600) -> int:
    """经超时核对后将超时未领取的 pending 或无心跳的运行中任务标记为失败，不误杀其他进程活跃任务。"""
    init_db()
    cutoff = (datetime.now() - timedelta(seconds=max(30, int(stale_after_sec)))).strftime("%Y-%m-%d %H:%M:%S")
    now = _now_str()
    rowcount, _ = _execute(
        """
        UPDATE geo_rule_analysis_runs
        SET status = 'failed',
            error_message = CASE
                WHEN error_message = '' THEN '任务执行超时或进程中断，请重新发起（已完成视频画像将自动复用）'
                ELSE error_message
            END,
            updated_at = ?
        WHERE status IN ('pending', 'collecting', 'analyzing', 'summarizing')
          AND heartbeat_at < ?
        """,
        (now, cutoff),
    )
    return rowcount


def get_rule_analysis_run(
    run_id: str,
    *,
    user_id: str,
    task_id: str,
) -> dict[str, Any] | None:
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    row = _fetch_one(
        """
        SELECT * FROM geo_rule_analysis_runs
        WHERE run_id = ? AND user_id = ? AND task_id = ?
        """,
        (run_id, uid, tid),
    )
    return _hydrate_run_row(row, include_large=True)


def list_rule_analysis_runs(
    *,
    user_id: str,
    task_id: str,
    source_mode: str | None = None,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    clauses = ["user_id = ?", "task_id = ?"]
    params: list[Any] = [uid, tid]
    if source_mode:
        clauses.append("source_mode = ?")
        params.append(source_mode)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where_sql = " AND ".join(clauses)

    count_row = _fetch_one(f"SELECT COUNT(*) AS cnt FROM geo_rule_analysis_runs WHERE {where_sql}", tuple(params))
    total = int((count_row or {}).get("cnt") or 0)

    rows = _fetch_all(
        f"""
        SELECT run_id, user_id, task_id, source_mode, request_key, status,
               total_associations, total_videos, parsed_videos, incomplete_videos,
               failed_videos, missing_media_count, usable_rule_count, scoring_version,
               error_message, heartbeat_at, created_at, updated_at
        FROM geo_rule_analysis_runs
        WHERE {where_sql}
        ORDER BY created_at DESC, run_id DESC
        LIMIT ? OFFSET ?
        """,
        tuple(params + [max(1, min(int(limit), 100)), max(0, int(offset))]),
    )
    return [_hydrate_run_row(r, include_large=False) for r in rows if r], total


def get_latest_rule_analysis_run(
    *,
    user_id: str,
    task_id: str,
    source_mode: str,
    min_scoring_version: int | None = None,
) -> dict[str, Any] | None:
    """按来源隔离，直接通过 SQL 查询最近一次完整成功（status='completed' 且 usable_rule_count > 0）并符合版本要求的运行。"""
    from app.rule_analysis.schemas import RULE_SCORING_VERSION

    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    if min_scoring_version is not None and int(min_scoring_version) > RULE_SCORING_VERSION:
        return None
    row = _fetch_one(
        """
        SELECT * FROM geo_rule_analysis_runs
        WHERE user_id = ? AND task_id = ? AND source_mode = ? AND scoring_version = ?
          AND status = 'completed' AND usable_rule_count > 0 AND result_json IS NOT NULL
          AND incomplete_videos = 0 AND failed_videos = 0 AND missing_media_count = 0
        ORDER BY updated_at DESC, run_id DESC LIMIT 1
        """,
        (uid, tid, source_mode, RULE_SCORING_VERSION),
    )
    return _hydrate_run_row(row)


def save_collected_videos(
    *,
    run_id: str,
    user_id: str,
    task_id: str,
    records: list[dict[str, Any]],
) -> None:
    """批量写入采集关联快照，同一 run_id 内按 (run_id, sample_key) 去重幂等。"""
    if not records:
        return
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    now = _now_str()
    if _use_mysql():
        sql = _sql(
            """
            INSERT INTO geo_collected_videos (
                user_id, task_id, run_id, sample_key,
                question_text, question_type, intent, normalized_intent,
                source_platform, publish_platform, video_id, video_url, media_ref,
                title, duration_sec, published_at, collected_at, collect_round,
                like_count, comment_count, account_name, fans_count, account_vertical,
                video_sha256, profile_id, status, error_message, raw_payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                status = VALUES(status),
                video_sha256 = VALUES(video_sha256),
                profile_id = VALUES(profile_id),
                error_message = VALUES(error_message)
            """
        )
    else:
        sql = _sql(
            """
            INSERT INTO geo_collected_videos (
                user_id, task_id, run_id, sample_key,
                question_text, question_type, intent, normalized_intent,
                source_platform, publish_platform, video_id, video_url, media_ref,
                title, duration_sec, published_at, collected_at, collect_round,
                like_count, comment_count, account_name, fans_count, account_vertical,
                video_sha256, profile_id, status, error_message, raw_payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, sample_key) DO UPDATE SET
                status = excluded.status,
                video_sha256 = excluded.video_sha256,
                profile_id = excluded.profile_id,
                error_message = excluded.error_message
            """
        )
    with _open_conn() as conn:
        for rec in records:
            params = (
                uid,
                tid,
                run_id,
                rec["sample_key"],
                rec["question_text"],
                rec["question_type"],
                rec.get("intent") or "",
                rec.get("normalized_intent") or "",
                rec.get("source_platform") or "doubao",
                rec.get("publish_platform"),
                rec["video_id"],
                rec.get("video_url"),
                rec.get("media_ref") or "",
                rec.get("title"),
                rec.get("duration_sec"),
                rec.get("published_at"),
                rec.get("collected_at"),
                rec.get("collect_round"),
                rec.get("like_count"),
                rec.get("comment_count"),
                rec.get("account_name"),
                rec.get("fans_count"),
                rec.get("account_vertical"),
                rec.get("video_sha256") or "",
                rec.get("profile_id") or "",
                rec.get("status") or "pending",
                str(rec.get("error_message") or "")[:500],
                _serialize_json(rec.get("raw_payload") or {}),
                now,
            )
            if _use_mysql():
                with conn.cursor() as cur:
                    cur.execute(sql, params)
            else:
                conn.execute(sql, params)


def update_collected_video_result(
    *,
    run_id: str,
    sample_key: str,
    video_sha256: str = "",
    profile_id: str = "",
    status: str,
    error_message: str = "",
) -> None:
    init_db()
    _execute(
        """
        UPDATE geo_collected_videos
        SET video_sha256 = ?, profile_id = ?, status = ?, error_message = ?
        WHERE run_id = ? AND sample_key = ?
        """,
        (video_sha256, profile_id, status, str(error_message or "")[:500], run_id, sample_key),
    )


def list_collected_videos(*, run_id: str, user_id: str, task_id: str) -> list[dict[str, Any]]:
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    rows = _fetch_all(
        """
        SELECT id, user_id, task_id, run_id, sample_key,
               question_text, question_type, intent, normalized_intent,
               source_platform, publish_platform, video_id, video_url, media_ref,
               title, duration_sec, published_at, collected_at, collect_round,
               like_count, comment_count, account_name, fans_count, account_vertical,
               video_sha256, profile_id, status, error_message, created_at
        FROM geo_collected_videos
        WHERE run_id = ? AND user_id = ? AND task_id = ?
        ORDER BY id ASC
        """,
        (run_id, uid, tid),
    )
    for r in rows:
        r["created_at"] = _format_dt(r.get("created_at"))
    return rows


def get_reusable_video_profile(
    *,
    user_id: str,
    task_id: str,
    video_sha256: str,
    profile_version: str,
) -> dict[str, Any] | None:
    """仅复用状态为 completed 的完整成功画像；失败或不完整画像不复用。"""
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    row = _fetch_one(
        """
        SELECT * FROM geo_video_feature_profiles
        WHERE user_id = ? AND task_id = ? AND video_sha256 = ? AND profile_version = ? AND status = 'completed'
        """,
        (uid, tid, video_sha256, profile_version),
    )
    if not row:
        return None
    out = dict(row)
    out["features"] = _parse_json_field(out.get("features_json"), {})
    out["evidence_summary"] = _parse_json_field(out.get("evidence_summary_json"), {})
    out["created_at"] = _format_dt(out.get("created_at"))
    out["updated_at"] = _format_dt(out.get("updated_at"))
    return out


def save_video_feature_profile(
    *,
    user_id: str,
    task_id: str,
    video_sha256: str,
    profile_version: str,
    schema_version: int,
    prompt_version: int,
    features: dict[str, Any] | None,
    evidence_summary: dict[str, Any] | None,
    status: str,
    error_message: str = "",
) -> str:
    """原子 UPSERT 单视频版本化画像：禁止失败或不完整结果覆盖已有完整画像，并返回库中真实 profile_id。"""
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    now = _now_str()
    new_profile_id = f"vp_{uuid.uuid4().hex[:24]}"
    feat_json = _serialize_json(features)
    ev_json = _serialize_json(evidence_summary)
    err_str = str(error_message or "")[:1000]

    if _use_mysql():
        _execute(
            """
            INSERT INTO geo_video_feature_profiles (
                profile_id, user_id, task_id, video_sha256, profile_version,
                schema_version, prompt_version, features_json, evidence_summary_json,
                status, error_message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                schema_version = IF(status = 'completed' AND VALUES(status) != 'completed', schema_version, VALUES(schema_version)),
                prompt_version = IF(status = 'completed' AND VALUES(status) != 'completed', prompt_version, VALUES(prompt_version)),
                features_json = IF(status = 'completed' AND VALUES(status) != 'completed', features_json, VALUES(features_json)),
                evidence_summary_json = IF(status = 'completed' AND VALUES(status) != 'completed', evidence_summary_json, VALUES(evidence_summary_json)),
                error_message = IF(status = 'completed' AND VALUES(status) != 'completed', error_message, VALUES(error_message)),
                updated_at = IF(status = 'completed' AND VALUES(status) != 'completed', updated_at, VALUES(updated_at)),
                status = IF(status = 'completed' AND VALUES(status) != 'completed', status, VALUES(status))
            """,
            (
                new_profile_id,
                uid,
                tid,
                video_sha256,
                profile_version,
                int(schema_version),
                int(prompt_version),
                feat_json,
                ev_json,
                status,
                err_str,
                now,
                now,
            ),
        )
    else:
        _execute(
            """
            INSERT INTO geo_video_feature_profiles (
                profile_id, user_id, task_id, video_sha256, profile_version,
                schema_version, prompt_version, features_json, evidence_summary_json,
                status, error_message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, task_id, video_sha256, profile_version) DO UPDATE SET
                schema_version = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.schema_version ELSE excluded.schema_version END,
                prompt_version = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.prompt_version ELSE excluded.prompt_version END,
                features_json = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.features_json ELSE excluded.features_json END,
                evidence_summary_json = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.evidence_summary_json ELSE excluded.evidence_summary_json END,
                error_message = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.error_message ELSE excluded.error_message END,
                updated_at = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.updated_at ELSE excluded.updated_at END,
                status = CASE WHEN geo_video_feature_profiles.status = 'completed' AND excluded.status != 'completed' THEN geo_video_feature_profiles.status ELSE excluded.status END
            """,
            (
                new_profile_id,
                uid,
                tid,
                video_sha256,
                profile_version,
                int(schema_version),
                int(prompt_version),
                feat_json,
                ev_json,
                status,
                err_str,
                now,
                now,
            ),
        )

    row = _fetch_one(
        """
        SELECT profile_id FROM geo_video_feature_profiles
        WHERE user_id = ? AND task_id = ? AND video_sha256 = ? AND profile_version = ?
        """,
        (uid, tid, video_sha256, profile_version),
    )
    if not row or not row.get('profile_id'):
        raise RuntimeError('画像写入后未找到对应记录')
    return str(row['profile_id'])
