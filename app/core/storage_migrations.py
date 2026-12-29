"""存储层旧表迁移，沿用调用方的连接或游标。"""

from datetime import datetime
import json

import config


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _format_dt(val) -> str:
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return str(val or "")


def _migrate_mysql_task_isolation(cur) -> None:
    """对已有 MySQL 旧表无损迁移：移除 rule_count、将 user_id 转为用户名 VARCHAR(64) 并重建索引。"""
    # 1. geo_rule_documents
    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'rule_count'")
    if cur.fetchone():
        cur.execute("ALTER TABLE geo_rule_documents DROP COLUMN rule_count")

    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'user_id'")
    doc_uid_col = cur.fetchone()
    if not doc_uid_col:
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名' AFTER id"
        )
    elif not str(doc_uid_col.get("Type") or "").lower().startswith("varchar"):
        cur.execute("SHOW INDEX FROM geo_rule_documents WHERE Key_name = 'uk_geo_doc_user_task_type_file'")
        if cur.fetchone():
            cur.execute("ALTER TABLE geo_rule_documents DROP INDEX uk_geo_doc_user_task_type_file")
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "MODIFY COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名'"
        )
    cur.execute(
        """
        UPDATE geo_rule_documents d
        LEFT JOIN geo_users u ON CAST(d.user_id AS UNSIGNED) = u.id
        SET d.user_id = COALESCE(u.username, %s)
        WHERE d.user_id REGEXP '^[0-9]+$'
        """,
        (config.ADMIN_USERNAME,),
    )

    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'task_id'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD COLUMN task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID' AFTER user_id"
        )
    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'doc_type'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD COLUMN doc_type VARCHAR(32) NOT NULL DEFAULT 'rule' "
            "COMMENT '文档用途：rule=规则文件 / reference=参考资料' AFTER task_id"
        )
    for old_idx in ("uk_geo_rule_filename", "uk_geo_rule_task_file", "uk_geo_doc_task_type_file"):
        cur.execute("SHOW INDEX FROM geo_rule_documents WHERE Key_name = %s", (old_idx,))
        if cur.fetchone():
            cur.execute(f"ALTER TABLE geo_rule_documents DROP INDEX {old_idx}")
    cur.execute("SHOW INDEX FROM geo_rule_documents WHERE Key_name = 'uk_geo_doc_user_task_type_file'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD UNIQUE KEY uk_geo_doc_user_task_type_file (user_id, task_id, doc_type, filename)"
        )

    # 2. geo_script_history
    cur.execute("SHOW COLUMNS FROM geo_script_history LIKE 'user_id'")
    hist_uid_col = cur.fetchone()
    if not hist_uid_col:
        cur.execute(
            "ALTER TABLE geo_script_history "
            "ADD COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名' AFTER id"
        )
    elif not str(hist_uid_col.get("Type") or "").lower().startswith("varchar"):
        cur.execute("SHOW INDEX FROM geo_script_history WHERE Key_name = 'idx_geo_script_user_created'")
        if cur.fetchone():
            cur.execute("ALTER TABLE geo_script_history DROP INDEX idx_geo_script_user_created")
        cur.execute(
            "ALTER TABLE geo_script_history "
            "MODIFY COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名'"
        )
        cur.execute(
            """
            UPDATE geo_script_history h
            LEFT JOIN geo_users u ON CAST(h.user_id AS UNSIGNED) = u.id
            SET h.user_id = COALESCE(u.username, %s)
            WHERE h.user_id REGEXP '^[0-9]+$'
            """,
            (config.ADMIN_USERNAME,),
        )

    cur.execute("SHOW COLUMNS FROM geo_script_history LIKE 'task_id'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_script_history "
            "ADD COLUMN task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID' AFTER user_id"
        )
    cur.execute("SHOW INDEX FROM geo_script_history WHERE Key_name = 'idx_geo_script_task'")
    if not cur.fetchone():
        cur.execute("ALTER TABLE geo_script_history ADD KEY idx_geo_script_task (task_id)")
    cur.execute("SHOW INDEX FROM geo_script_history WHERE Key_name = 'idx_geo_script_user_created'")
    if not cur.fetchone():
        cur.execute("ALTER TABLE geo_script_history ADD KEY idx_geo_script_user_created (user_id, created_at)")


def _parse_question_list_field(raw) -> list[str]:
    """解析 geo_questions 中存储的 JSON 列表字段（向下兼容旧版单字符串标量）。"""
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    text = str(raw).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return [text]
    return [str(item) for item in parsed] if isinstance(parsed, list) else [text]


def _align_question_lists(texts: list[str], types: list[str]) -> tuple[list[str], list[str]]:
    """保证 question_text / question_type 两个列表长度完全一致、下标一一对应。"""
    n = len(texts)
    aligned_types = [types[i] if i < len(types) and types[i] else "generic" for i in range(n)]
    return texts, aligned_types


def _merge_legacy_question_rows(rows: list[dict]) -> list[dict]:
    """将旧版“每条提问词一行”的记录按 (user_id, task_id) 合并为一任务一条列表记录。"""
    grouped: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (str(row["user_id"]), str(row["task_id"]))
        texts = _parse_question_list_field(row.get("question_text"))
        types = _parse_question_list_field(row.get("question_type"))
        texts, types = _align_question_lists(texts, types)
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "keep_id": int(row["id"]),
                "delete_ids": [],
                "user_id": key[0],
                "task_id": key[1],
                "task_name": str(row.get("task_name") or ""),
                "category": str(row.get("category") or ""),
                "brand": str(row.get("brand") or ""),
                "product": str(row.get("product") or ""),
                "created_at": _format_dt(row.get("created_at")) or _now_str(),
                "updated_at": _format_dt(row.get("updated_at") or row.get("created_at")) or _now_str(),
                "texts": [],
                "types": [],
                "seen": set(),
            }
            grouped[key] = entry
        else:
            entry["delete_ids"].append(int(row["id"]))
            for field in ("task_name", "category", "brand", "product"):
                if row.get(field):
                    entry[field] = str(row[field])
            row_ts = _format_dt(row.get("updated_at") or row.get("created_at"))
            if row_ts and row_ts > entry["updated_at"]:
                entry["updated_at"] = row_ts
        for t, tp in zip(texts, types):
            if t and t not in entry["seen"]:
                entry["seen"].add(t)
                entry["texts"].append(t)
                entry["types"].append(tp)
    return list(grouped.values())


def _migrate_geo_questions_mysql(cur) -> None:
    """将 MySQL geo_questions 无损迁移为一任务一行（仅保留 question_text 与 question_type 列表），移除 dimension 与 source 列。"""
    cur.execute("SHOW INDEX FROM geo_questions WHERE Key_name = 'uk_geo_q_user_task_text'")
    has_old_idx = bool(cur.fetchone())
    cur.execute("SHOW COLUMNS FROM geo_questions LIKE 'updated_at'")
    has_updated_at = bool(cur.fetchone())
    cur.execute("SHOW COLUMNS FROM geo_questions LIKE 'dimension'")
    has_dimension = bool(cur.fetchone())
    cur.execute("SHOW COLUMNS FROM geo_questions LIKE 'source'")
    has_source = bool(cur.fetchone())
    cur.execute("SHOW INDEX FROM geo_questions WHERE Key_name = 'uk_geo_q_user_task'")
    has_new_idx = bool(cur.fetchone())

    if not has_old_idx and has_updated_at and has_new_idx and not has_dimension and not has_source:
        return

    if has_old_idx:
        cur.execute("ALTER TABLE geo_questions DROP INDEX uk_geo_q_user_task_text")

    cur.execute(
        "ALTER TABLE geo_questions "
        "MODIFY COLUMN question_text MEDIUMTEXT NOT NULL COMMENT '提问词列表JSON', "
        "MODIFY COLUMN question_type MEDIUMTEXT NOT NULL COMMENT '提问词类型列表JSON（与question_text一一对应）'"
    )
    if not has_updated_at:
        cur.execute(
            "ALTER TABLE geo_questions "
            "ADD COLUMN updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '最近更新时间' AFTER created_at"
        )
        cur.execute("UPDATE geo_questions SET updated_at = created_at")

    if has_old_idx:
        cur.execute("SELECT * FROM geo_questions ORDER BY id ASC")
        rows = list(cur.fetchall() or [])
        for entry in _merge_legacy_question_rows(rows):
            cur.execute(
                """
                UPDATE geo_questions
                SET task_name = %s, category = %s, brand = %s, product = %s,
                    question_text = %s, question_type = %s, updated_at = %s
                WHERE id = %s
                """,
                (
                    entry["task_name"],
                    entry["category"],
                    entry["brand"],
                    entry["product"],
                    json.dumps(entry["texts"], ensure_ascii=False),
                    json.dumps(entry["types"], ensure_ascii=False),
                    entry["updated_at"],
                    entry["keep_id"],
                ),
            )
            if entry["delete_ids"]:
                placeholders = ",".join(["%s"] * len(entry["delete_ids"]))
                cur.execute(f"DELETE FROM geo_questions WHERE id IN ({placeholders})", tuple(entry["delete_ids"]))

    if has_dimension:
        cur.execute("ALTER TABLE geo_questions DROP COLUMN dimension")
    if has_source:
        cur.execute("ALTER TABLE geo_questions DROP COLUMN source")

    if not has_new_idx:
        cur.execute("ALTER TABLE geo_questions ADD UNIQUE KEY uk_geo_q_user_task (user_id, task_id)")


def _migrate_geo_questions_sqlite(conn) -> None:
    """将旧版 SQLite geo_questions 无损迁移为一任务一行结构，移除 dimension 与 source 列。"""
    q_cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_questions)").fetchall()}
    if "updated_at" in q_cols and "dimension" not in q_cols and "source" not in q_cols:
        return
    rows = [dict(r) for r in conn.execute("SELECT * FROM geo_questions ORDER BY id ASC").fetchall()]
    merged = _merge_legacy_question_rows(rows)
    conn.execute("DROP TABLE geo_questions")
    conn.execute(
        """
        CREATE TABLE geo_questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT 'admin',
            task_id TEXT NOT NULL DEFAULT 'default',
            task_name TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            brand TEXT NOT NULL DEFAULT '',
            product TEXT NOT NULL DEFAULT '',
            question_text TEXT NOT NULL,
            question_type TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, task_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_geo_q_user_task ON geo_questions(user_id, task_id)")
    for entry in merged:
        conn.execute(
            """
            INSERT INTO geo_questions (
                id, user_id, task_id, task_name, category, brand, product,
                question_text, question_type, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry["keep_id"],
                entry["user_id"],
                entry["task_id"],
                entry["task_name"],
                entry["category"],
                entry["brand"],
                entry["product"],
                json.dumps(entry["texts"], ensure_ascii=False),
                json.dumps(entry["types"], ensure_ascii=False),
                entry["created_at"],
                entry["updated_at"],
            ),
        )


def _parse_json_obj(val) -> dict:
    if isinstance(val, dict):
        return val
    if not val:
        return {}
    try:
        parsed = json.loads(val) if isinstance(val, str) else val
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _snapshot_int(value) -> int:
    text = str(value).strip()
    return int(text) if text.isdecimal() and len(text) <= 9 else 0


def _compute_run_backfill_counts(result_json: str | dict | None) -> tuple[int, int]:
    """从已有 result_json 计算 (usable_rule_count, incomplete_videos)，用于无损增量迁移回填。"""
    data = _parse_json_obj(result_json)
    if not data:
        return 0, 0

    def objects(items):
        if isinstance(items, list):
            yield from (item for item in items if isinstance(item, dict))

    usable = sum(
        1
        for group in objects(data.get("groups"))
        for key in ("common_rules", "dynamic_rules")
        for _ in objects(group.get(key))
    )
    counts = data.get("counts")
    incomplete = sum(v.get("status") == "incomplete" for v in objects(data.get("videos")))
    if isinstance(counts, dict):
        incomplete = max(incomplete, _snapshot_int(counts.get("incomplete_videos")))
    return usable, incomplete


def _backfill_runs(cur, placeholder: str) -> None:
    cur.execute(
        """
        SELECT run_id, result_json FROM geo_rule_analysis_runs
        WHERE scoring_version = 0 AND result_json IS NOT NULL
        """
    )
    for row in cur.fetchall():
        data = _parse_json_obj(row["result_json"])
        if not data:
            continue
        usable, incomplete = _compute_run_backfill_counts(data)
        version = _snapshot_int(data.get("scoring_version"))
        cur.execute(
            """
            UPDATE geo_rule_analysis_runs SET
                usable_rule_count = CASE WHEN usable_rule_count = 0 THEN ? ELSE usable_rule_count END,
                incomplete_videos = CASE WHEN incomplete_videos = 0 THEN ? ELSE incomplete_videos END,
                scoring_version = ?, updated_at = updated_at
            WHERE run_id = ? AND scoring_version = 0
              AND ((usable_rule_count = 0 AND ? > 0) OR (incomplete_videos = 0 AND ? > 0) OR ? > 0)
            """.replace("?", placeholder),
            (usable, incomplete, version, row["run_id"], usable, incomplete, version),
        )


def _migrate_rule_analysis_runs_mysql(cur) -> None:
    """无损增量迁移 MySQL geo_rule_analysis_runs：补充列、索引与历史回填。"""
    cur.execute("SHOW COLUMNS FROM geo_rule_analysis_runs LIKE 'incomplete_videos'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_analysis_runs "
            "ADD COLUMN incomplete_videos INT NOT NULL DEFAULT 0 COMMENT '部分解析独立视频数' AFTER parsed_videos"
        )
    cur.execute("SHOW COLUMNS FROM geo_rule_analysis_runs LIKE 'usable_rule_count'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_analysis_runs "
            "ADD COLUMN usable_rule_count INT NOT NULL DEFAULT 0 COMMENT '通过校验的有效共性规则数' AFTER missing_media_count"
        )
    cur.execute("SHOW COLUMNS FROM geo_rule_analysis_runs LIKE 'scoring_version'")
    if not cur.fetchone():
        cur.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN scoring_version INT NOT NULL DEFAULT 0")
    cur.execute("SHOW INDEX FROM geo_rule_analysis_runs WHERE Key_name = 'idx_geo_ra_latest_v2'")
    if not cur.fetchone():
        cur.execute(
            "CREATE INDEX idx_geo_ra_latest_v2 "
            "ON geo_rule_analysis_runs (user_id, task_id, source_mode, status, scoring_version, updated_at, run_id)"
        )
    _backfill_runs(cur, "%s")


def _migrate_rule_analysis_runs_sqlite(conn) -> None:
    """无损增量迁移 SQLite geo_rule_analysis_runs：补充列、索引与历史回填。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_rule_analysis_runs)").fetchall()}
    if "incomplete_videos" not in cols:
        conn.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN incomplete_videos INTEGER NOT NULL DEFAULT 0")
    if "usable_rule_count" not in cols:
        conn.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN usable_rule_count INTEGER NOT NULL DEFAULT 0")
    if "scoring_version" not in cols:
        conn.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN scoring_version INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_geo_ra_latest_v2
            ON geo_rule_analysis_runs(user_id, task_id, source_mode, status, scoring_version, updated_at, run_id)
        """
    )
    _backfill_runs(conn.cursor(), "?")
