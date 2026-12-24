"""上传文档表（geo_rule_documents：规则文档与参考资料）持久化操作。"""

from .connection import (
    _execute,
    _fetch_all,
    _format_dt,
    _now_str,
    _parse_json_field,
    _use_mysql,
    init_db,
    normalize_doc_type,
    normalize_task_id,
    normalize_user_id,
)


def save_rule_document(
    filename: str,
    markdown_text: str,
    task_id: str | None = None,
    doc_type: str = "rule",
    user_id: str | None = None,
    structured_rules: dict | None = None,
) -> dict:
    """按 (user_id, task_id, doc_type, filename) 保存或更新上传文档（user_id 存用户名）。"""
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    now = _now_str()
    from app.documents.rule_compiler import serialize_structured_rules_for_db

    sr_json = serialize_structured_rules_for_db(structured_rules)
    if _use_mysql():
        sql = """
            INSERT INTO geo_rule_documents
                (user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                markdown_text = VALUES(markdown_text),
                structured_rules_json = VALUES(structured_rules_json),
                updated_at = VALUES(updated_at)
        """
    else:
        sql = """
            INSERT INTO geo_rule_documents
                (user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, task_id, doc_type, filename) DO UPDATE SET
                markdown_text = excluded.markdown_text,
                structured_rules_json = excluded.structured_rules_json,
                updated_at = excluded.updated_at
        """
    _execute(sql, (uid, tid, dtype, filename, markdown_text, sr_json, now, now))
    return {"files": list_rule_files(task_id=tid, doc_type=dtype, user_id=uid)}


def list_rule_documents(
    task_id: str | None = None,
    doc_type: str | None = "rule",
    user_id: str | None = None,
) -> list[dict]:
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type) if doc_type else None
    if dtype:
        rows = _fetch_all(
            """
            SELECT id, user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at
            FROM geo_rule_documents
            WHERE user_id = ? AND task_id = ? AND doc_type = ?
            ORDER BY id ASC
            """,
            (uid, tid, dtype),
        )
    else:
        rows = _fetch_all(
            """
            SELECT id, user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at
            FROM geo_rule_documents
            WHERE user_id = ? AND task_id = ?
            ORDER BY id ASC
            """,
            (uid, tid),
        )

    for r in rows:
        r["created_at"] = _format_dt(r.get("created_at"))
        r["updated_at"] = _format_dt(r.get("updated_at"))
        r["structured_rules"] = _parse_json_field(r.get("structured_rules_json"), None)
    return rows


def list_rule_files(
    task_id: str | None = None,
    doc_type: str = "rule",
    user_id: str | None = None,
) -> list[dict]:
    """返回指定 (user_id, task_id, doc_type) 的上传文件摘要列表（含编译状态与规则预览）。"""
    from app.documents.rule_compiler import parse_structured_rules_blob, summarize_compiled_rules

    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    rows = _fetch_all(
        """
        SELECT id, doc_type, filename, structured_rules_json, updated_at
        FROM geo_rule_documents
        WHERE user_id = ? AND task_id = ? AND doc_type = ?
        ORDER BY id ASC
        """,
        (uid, tid, dtype),
    )

    out: list[dict] = []
    for r in rows:
        item = {
            "id": int(r["id"]),
            "doc_type": r.get("doc_type") or dtype,
            "filename": r["filename"],
            "updated_at": _format_dt(r.get("updated_at")),
        }
        if item["doc_type"] == "rule":
            blob = parse_structured_rules_blob(r.get("structured_rules_json"))
            item["compiled"] = summarize_compiled_rules(blob)
        out.append(item)
    return out


def delete_rules_by_file(
    filename: str,
    task_id: str | None = None,
    doc_type: str = "rule",
    user_id: str | None = None,
) -> int:
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    rowcount, _ = _execute(
        "DELETE FROM geo_rule_documents "
        "WHERE user_id = ? AND task_id = ? AND doc_type = ? AND filename = ?",
        (uid, tid, dtype, filename),
    )
    return rowcount


def clear_custom_rules(
    task_id: str | None = None,
    doc_type: str = "rule",
    user_id: str | None = None,
) -> int:
    """仅清空指定 (user_id, task_id) 下指定用途（默认 rule）的上传文档，不影响其他用户或参考资料档案。"""
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    rowcount, _ = _execute(
        "DELETE FROM geo_rule_documents WHERE user_id = ? AND task_id = ? AND doc_type = ?",
        (uid, tid, dtype),
    )
    return rowcount
