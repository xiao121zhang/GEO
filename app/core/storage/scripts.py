"""脚本生成历史表（geo_script_history）持久化操作。"""

import json

from .connection import (
    DEFAULT_TASK_ID,
    _build_scope_where,
    _execute,
    _fetch_all,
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


def save_generated_scripts(
    *,
    request_id: str,
    duration: str,
    rule_files: list[str],
    extra_rules: list[str],
    reference_filename: str | None,
    requirements: str,
    scripts: list[dict],
    task_id: str | None = None,
    user_id: str | None = None,
) -> list[int]:
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    now = _now_str()
    rule_files_json = json.dumps(rule_files or [], ensure_ascii=False)
    extra_rules_json = json.dumps(extra_rules or [], ensure_ascii=False)
    sql = _sql(
        """
        INSERT INTO geo_script_history (
            user_id, task_id, request_id, duration, rule_files_json, extra_rules_json,
            reference_filename, requirements, content, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
    )
    ids: list[int] = []
    with _open_conn() as conn:
        for item in scripts:
            params = (
                uid,
                tid,
                request_id,
                item.get("duration") or duration,
                rule_files_json,
                extra_rules_json,
                reference_filename,
                requirements or None,
                item.get("text") or "",
                now,
                now,
            )
            if _use_mysql():
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    ids.append(int(cur.lastrowid))
            else:
                cur = conn.execute(sql, params)
                ids.append(int(cur.lastrowid))
    return ids


def list_script_history(
    limit: int = 50,
    task_id: str | None = None,
    user_id: str | None = None,
) -> list[dict]:
    """查询历史脚本；传入 user_id（用户名）时仅返回该用户记录，user_id=None 时返回全部用户记录（管理员视图）。"""
    init_db()
    where_sql, params = _build_scope_where(user_id, task_id, normalize_task=False)
    params.append(int(limit))
    rows = _fetch_all(
        f"""
        SELECT id, user_id, task_id, request_id, duration,
               rule_files_json, extra_rules_json, reference_filename,
               requirements, content, created_at, updated_at
        FROM geo_script_history
        {where_sql}
        ORDER BY id DESC
        LIMIT ?
        """,
        tuple(params),
    )

    result = []
    for row in rows:
        owner = normalize_user_id(row.get("user_id"))
        result.append(
            {
                "id": int(row["id"]),
                "user_id": owner,
                "username": owner,
                "task_id": row.get("task_id") or DEFAULT_TASK_ID,
                "request_id": row["request_id"],
                "duration": row["duration"],
                "rule_files": _parse_json_field(row.get("rule_files_json"), []),
                "extra_rules": _parse_json_field(row.get("extra_rules_json"), []),
                "reference_filename": row.get("reference_filename"),
                "requirements": row.get("requirements") or "",
                "content": row.get("content") or "",
                "created_at": _format_dt(row.get("created_at")),
                "updated_at": _format_dt(row.get("updated_at")),
            }
        )
    return result


def update_script_history(
    script_id: int,
    content: str,
    user_id: str | None = None,
    is_admin: bool = False,
) -> bool:
    """人工修改并保存脚本时，直接覆盖原记录的 content；非管理员强制校验归属 user_id（用户名）。"""
    init_db()
    now = _now_str()
    if user_id is not None and not is_admin:
        rowcount, _ = _execute(
            "UPDATE geo_script_history SET content = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (content, now, int(script_id), normalize_user_id(user_id)),
        )
    else:
        rowcount, _ = _execute(
            "UPDATE geo_script_history SET content = ?, updated_at = ? WHERE id = ?",
            (content, now, int(script_id)),
        )
    return rowcount > 0


def delete_script_history(
    script_id: int,
    user_id: str | None = None,
    is_admin: bool = False,
) -> bool:
    """删除历史脚本；非管理员强制校验归属 user_id（用户名），防止越权删除。"""
    init_db()
    if user_id is not None and not is_admin:
        rowcount, _ = _execute(
            "DELETE FROM geo_script_history WHERE id = ? AND user_id = ?",
            (int(script_id), normalize_user_id(user_id)),
        )
    else:
        rowcount, _ = _execute("DELETE FROM geo_script_history WHERE id = ?", (int(script_id),))
    return rowcount > 0
