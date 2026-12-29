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


def list_document_history(
    doc_type: str = "reference",
    user_id: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """按当前登录用户严格隔离查询历史上传文档（按文件名去重取最新一条记录）。"""
    from app.documents.rule_compiler import parse_structured_rules_blob, summarize_compiled_rules

    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    dtype = normalize_doc_type(doc_type)
    safe_limit = max(1, min(int(limit or 50), 100))
    scan_limit = max(safe_limit * 5, 200)
    rows = _fetch_all(
        """
        SELECT id, task_id, doc_type, filename, markdown_text, structured_rules_json, updated_at
        FROM geo_rule_documents
        WHERE user_id = ? AND doc_type = ?
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
        """,
        (uid, dtype, scan_limit),
    )

    seen_names: set[str] = set()
    out: list[dict] = []
    for r in rows:
        fname = str(r.get("filename") or "").strip()
        if not fname or fname in seen_names:
            continue
        seen_names.add(fname)
        raw_text = str(r.get("markdown_text") or "")
        preview = " ".join(raw_text.split())[:80]
        item: dict = {
            "id": int(r["id"]),
            "doc_type": r.get("doc_type") or dtype,
            "filename": fname,
            "char_count": len(raw_text),
            "preview": preview,
            "updated_at": _format_dt(r.get("updated_at")),
        }
        if dtype == "rule":
            blob = parse_structured_rules_blob(r.get("structured_rules_json"))
            item["compiled"] = summarize_compiled_rules(blob)
        out.append(item)
        if len(out) >= safe_limit:
            break
    return out


def reuse_history_documents(
    doc_ids: list[int],
    task_id: str | None = None,
    doc_type: str = "reference",
    user_id: str | None = None,
) -> dict:
    """将当前用户的历史文档（含已提取的结构化规则 JSON）零耗时克隆挂载到目标 task_id。"""
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)

    clean_ids: list[int] = []
    for raw_id in doc_ids or []:
        cid = int(raw_id)
        if cid > 0 and cid not in clean_ids:
            clean_ids.append(cid)
    if not clean_ids:
        raise ValueError("请至少选择一份历史文档")

    placeholders = ", ".join("?" for _ in clean_ids)
    rows = _fetch_all(
        f"""
        SELECT id, filename, markdown_text, structured_rules_json
        FROM geo_rule_documents
        WHERE user_id = ? AND doc_type = ? AND id IN ({placeholders})
        """,
        (uid, dtype, *clean_ids),
    )
    row_map = {int(r["id"]): r for r in rows}
    ordered_rows = [row_map[cid] for cid in clean_ids if cid in row_map]
    if not ordered_rows:
        raise ValueError("未找到所选历史文档或无权访问")

    now = _now_str()
    if _use_mysql():
        upsert_sql = """
            INSERT INTO geo_rule_documents
                (user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                markdown_text = VALUES(markdown_text),
                structured_rules_json = VALUES(structured_rules_json),
                updated_at = VALUES(updated_at)
        """
    else:
        upsert_sql = """
            INSERT INTO geo_rule_documents
                (user_id, task_id, doc_type, filename, markdown_text, structured_rules_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, task_id, doc_type, filename) DO UPDATE SET
                markdown_text = excluded.markdown_text,
                structured_rules_json = excluded.structured_rules_json,
                updated_at = excluded.updated_at
        """

    reused: list[dict] = []
    for r in ordered_rows:
        fname = str(r["filename"])
        md_text = str(r.get("markdown_text") or "")
        sr_json = r.get("structured_rules_json")
        _execute(upsert_sql, (uid, tid, dtype, fname, md_text, sr_json, now, now))
        reused.append(
            {
                "id": int(r["id"]),
                "filename": fname,
                "text": md_text,
                "char_count": len(md_text),
            }
        )

    return {
        "reused": reused,
        "files": list_rule_files(task_id=tid, doc_type=dtype, user_id=uid),
    }


def delete_document_history(
    doc_id: int,
    doc_type: str = "reference",
    user_id: str | None = None,
) -> int:
    """按历史记录 ID 删除当前用户该同名历史文档（账号严格隔离）。"""
    init_db()
    uid = normalize_user_id(user_id, allow_default=False)
    dtype = normalize_doc_type(doc_type)
    rows = _fetch_all(
        "SELECT filename FROM geo_rule_documents WHERE id = ? AND user_id = ? AND doc_type = ?",
        (int(doc_id), uid, dtype),
    )
    if not rows:
        return 0
    fname = str(rows[0]["filename"])
    rowcount, _ = _execute(
        "DELETE FROM geo_rule_documents WHERE user_id = ? AND doc_type = ? AND filename = ?",
        (uid, dtype, fname),
    )
    return rowcount
