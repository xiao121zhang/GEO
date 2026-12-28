"""提问词任务表（geo_questions）持久化操作。"""

from contextlib import closing
import json

from app.core.question_rules import (
    AI_QUESTION_SOURCE,
    MANUAL_QUESTION_SOURCE,
    normalize_question_source,
    question_text_key,
)
from app.core.storage_migrations import _align_question_lists, _parse_question_list_field

from .connection import _fetch_one, _now_str, _open_conn, _sql, _use_mysql, init_db, normalize_task_id, normalize_user_id

_QUESTIONS_INSERT_SQL = """
    INSERT INTO geo_questions (
        user_id, task_id, task_name, category, brand, product,
        question_text, question_type, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_QUESTIONS_UPDATE_SQL = """
    UPDATE geo_questions
    SET task_name = ?, category = ?, brand = ?, product = ?,
        question_text = ?, question_type = ?, updated_at = ?
    WHERE id = ?
"""


def _dedupe_question_items(items: list[dict], *, default_source: str) -> list[dict]:
    """统一清洗并按提问词正文去重，避免保存/同步重复拼接逻辑。"""
    deduped: list[dict] = []
    seen: set[str] = set()
    for item in items:
        text = str(item.get("text") or "").strip()
        text_key = question_text_key(text)
        if not text_key or text_key in seen:
            continue
        seen.add(text_key)
        deduped.append(
            {
                "text": text,
                "type": "brand" if str(item.get("type") or "").strip().lower() == "brand" else "generic",
                "intent": str(item.get("intent") or "").strip(),
                "source": normalize_question_source(item.get("source"), default_source),
            }
        )
    return deduped


def get_task_questions(user_id: str, task_id: str) -> dict | None:
    init_db()
    row = _fetch_one(
        """SELECT id, task_name, category, brand, product, question_text, question_type
           FROM geo_questions WHERE user_id = ? AND task_id = ?""",
        (normalize_user_id(user_id, allow_default=False), normalize_task_id(task_id)),
    )
    if not row:
        return None
    texts, types = _align_question_lists(
        _parse_question_list_field(row['question_text']), _parse_question_list_field(row['question_type'])
    )
    return {
        'name': row['task_name'], 'category': row['category'], 'brand': row['brand'], 'product': row['product'],
        'words': [{'id': row['id'], 'text': text, 'type': kind} for text, kind in zip(texts, types)],
    }


def save_recommended_questions(
    user_id: str,
    task_id: str,
    task_meta: dict,
    items: list[dict],
    *,
    replace_ai: bool = False,
) -> list[dict]:
    """按 (user_id, task_id) 保存为一条记录：question_text/question_type 两列表严格一一对应。
    replace_ai=True 时，直接用本批提问词替换该任务记录中的列表。
    """
    if not items:
        return []
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    metadata = tuple(task_meta.get(field) or "" for field in ("task_name", "category", "brand", "product"))
    now = _now_str()

    deduped_items = _dedupe_question_items(items, default_source=AI_QUESTION_SOURCE)
    if not deduped_items:
        return []

    lookup_sql = _sql(
        "SELECT id, question_text, question_type FROM geo_questions WHERE user_id = ? AND task_id = ?"
        + (" FOR UPDATE" if _use_mysql() else "")
    )
    insert_sql = _sql(_QUESTIONS_INSERT_SQL)
    update_sql = _sql(_QUESTIONS_UPDATE_SQL)

    with _open_conn() as connection, closing(connection.cursor()) as cursor:
        if not _use_mysql() and not getattr(connection, "in_transaction", False):
            cursor.execute("BEGIN IMMEDIATE")
        cursor.execute(lookup_sql, (uid, tid))
        existing = cursor.fetchone()
        if existing is None:
            texts = [item["text"] for item in deduped_items]
            types = [item["type"] for item in deduped_items]
            cursor.execute(
                insert_sql,
                (
                    uid,
                    tid,
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            record_id = int(cursor.lastrowid)
            inserted_texts = set(texts)
        else:
            record_id = int(existing["id"])
            if replace_ai:
                texts, types = [], []
            else:
                old_texts = _parse_question_list_field(existing["question_text"])
                old_types = _parse_question_list_field(existing["question_type"])
                texts, types = _align_question_lists(old_texts, old_types)

            existing_keys = {question_text_key(text) for text in texts}
            inserted_texts = set()
            for item in deduped_items:
                text_key = question_text_key(item["text"])
                if text_key not in existing_keys:
                    existing_keys.add(text_key)
                    inserted_texts.add(item["text"])
                    texts.append(item["text"])
                    types.append(item["type"])
            cursor.execute(
                update_sql,
                (
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    now,
                    record_id,
                ),
            )

    return [
        {
            "id": record_id,
            "text": item["text"],
            "type": item["type"],
            "intent": item["intent"],
            "source": item["source"],
            "inserted": item["text"] in inserted_texts,
        }
        for item in deduped_items
    ]


def sync_task_questions(user_id: str, task_id: str, task_meta: dict, items: list[dict]) -> dict:
    """全量同步当前任务的提问词列表到 geo_questions（用于手动上传新增、编辑、删除）；空列表时删除该任务空记录。"""
    init_db()
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id)
    metadata = tuple(task_meta.get(field) or "" for field in ("task_name", "category", "brand", "product"))
    now = _now_str()

    deduped_items = _dedupe_question_items(items, default_source=MANUAL_QUESTION_SOURCE)
    lookup_sql = _sql(
        "SELECT id FROM geo_questions WHERE user_id = ? AND task_id = ?"
        + (" FOR UPDATE" if _use_mysql() else "")
    )
    delete_sql = _sql("DELETE FROM geo_questions WHERE id = ?")
    insert_sql = _sql(_QUESTIONS_INSERT_SQL)
    update_sql = _sql(_QUESTIONS_UPDATE_SQL)

    with _open_conn() as connection, closing(connection.cursor()) as cursor:
        if not _use_mysql() and not getattr(connection, "in_transaction", False):
            cursor.execute("BEGIN IMMEDIATE")
        cursor.execute(lookup_sql, (uid, tid))
        existing = cursor.fetchone()
        if not deduped_items:
            if existing is not None:
                cursor.execute(delete_sql, (int(existing["id"]),))
            return {"record_id": None, "count": 0, "questions": []}

        texts = [item["text"] for item in deduped_items]
        types = [item["type"] for item in deduped_items]
        if existing is None:
            cursor.execute(
                insert_sql,
                (
                    uid,
                    tid,
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            record_id = int(cursor.lastrowid)
        else:
            record_id = int(existing["id"])
            cursor.execute(
                update_sql,
                (
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    now,
                    record_id,
                ),
            )

    return {
        "record_id": record_id,
        "count": len(deduped_items),
        "questions": [{"id": record_id, **item} for item in deduped_items],
    }
