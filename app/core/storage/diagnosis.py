"""脚本与视频诊断记录表（geo_script_diagnosis / geo_video_diagnosis）持久化操作。"""

import json

from .connection import (
    _build_scope_where,
    _execute,
    _fetch_all,
    _format_dt,
    _now_str,
    _parse_json_field,
    init_db,
    normalize_task_id,
    normalize_user_id,
)


def save_script_diagnosis(
    *,
    script_text: str,
    rule_files: list[str],
    model_used: str,
    items: list[dict],
    issues_count: int,
    task_id: str | None = None,
    user_id: str | None = None,
) -> int:
    """持久化一条脚本诊断记录到 geo_script_diagnosis，返回主键 ID。"""
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    now = _now_str()
    rf_json = json.dumps(rule_files or [], ensure_ascii=False)
    items_json = json.dumps(items or [], ensure_ascii=False)
    _, row_id = _execute(
        """
        INSERT INTO geo_script_diagnosis
            (user_id, task_id, script_text, rule_files_json, model_used,
             items_json, issues_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (uid, tid, script_text, rf_json, model_used, items_json, int(issues_count), now),
    )
    return row_id


def list_script_diagnosis(
    limit: int = 50,
    task_id: str | None = None,
    user_id: str | None = None,
) -> list[dict]:
    """查询脚本诊断历史记录（user_id 为 None 时返回全员记录，供管理员查看）。"""
    init_db()
    lim = max(1, min(int(limit or 50), 200))
    where_sql, params = _build_scope_where(user_id, task_id, normalize_task=True)
    params.append(lim)
    rows = _fetch_all(
        f"""
        SELECT id, user_id, task_id, script_text, rule_files_json, model_used,
               items_json, issues_count, created_at
        FROM geo_script_diagnosis
        {where_sql}
        ORDER BY id DESC
        LIMIT ?
        """,
        tuple(params),
    )
    return [
        {
            "id": int(r["id"]),
            "user_id": str(r["user_id"]),
            "task_id": str(r["task_id"]),
            "script_text": r["script_text"],
            "rule_files": _parse_json_field(r["rule_files_json"], []),
            "model_used": r["model_used"],
            "items": _parse_json_field(r["items_json"], []),
            "issues_count": int(r["issues_count"]),
            "created_at": _format_dt(r["created_at"]),
        }
        for r in rows
    ]


def save_video_diagnosis(
    *,
    title: str,
    filename: str,
    duration_sec: float,
    rule_files: list[str],
    model_used: str,
    items: list[dict],
    issues_count: int,
    task_id: str | None = None,
    user_id: str | None = None,
) -> int:
    """持久化一条视频诊断记录到 geo_video_diagnosis，返回主键 ID。"""
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    now = _now_str()
    rf_json = json.dumps(rule_files or [], ensure_ascii=False)
    items_json = json.dumps(items or [], ensure_ascii=False)
    _, row_id = _execute(
        """
        INSERT INTO geo_video_diagnosis
            (user_id, task_id, title, filename, duration_sec,
             rule_files_json, model_used, items_json, issues_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
            tid,
            (title or "")[:255],
            (filename or "")[:255],
            float(duration_sec or 0.0),
            rf_json,
            model_used,
            items_json,
            int(issues_count),
            now,
        ),
    )
    return row_id


def list_video_diagnosis(
    limit: int = 50,
    task_id: str | None = None,
    user_id: str | None = None,
) -> list[dict]:
    """查询视频诊断历史记录（user_id 为 None 时返回全员记录，供管理员查看）。"""
    init_db()
    lim = max(1, min(int(limit or 50), 200))
    where_sql, params = _build_scope_where(user_id, task_id, normalize_task=True)
    params.append(lim)
    rows = _fetch_all(
        f"""
        SELECT id, user_id, task_id, title, filename, duration_sec,
               rule_files_json, model_used, items_json, issues_count, created_at
        FROM geo_video_diagnosis
        {where_sql}
        ORDER BY id DESC
        LIMIT ?
        """,
        tuple(params),
    )
    return [
        {
            "id": int(r["id"]),
            "user_id": str(r["user_id"]),
            "task_id": str(r["task_id"]),
            "title": r["title"],
            "filename": r["filename"],
            "duration_sec": float(r["duration_sec"] or 0.0),
            "rule_files": _parse_json_field(r["rule_files_json"], []),
            "model_used": r["model_used"],
            "items": _parse_json_field(r["items_json"], []),
            "issues_count": int(r["issues_count"]),
            "created_at": _format_dt(r["created_at"]),
        }
        for r in rows
    ]
