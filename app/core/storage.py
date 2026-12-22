"""持久化存储层：优先对接 .env 配置的 MySQL（同时保留 SQLite 兼容供本地测试使用）。

核心表支持账号级（user_id）+ 多任务（task_id）双重隔离：
1. geo_users：系统用户表（自动初始化管理员 admin，支持自主注册普通用户）
2. geo_rule_documents：上传的规则/参考资料及清洗后的完整 Markdown 正文（按 user_id + task_id + doc_type + filename 唯一隔离）
3. geo_script_history：每次生成的脚本历史（按 user_id 隔离，管理员支持查看全部用户历史）
4. geo_questions：智能推荐提问词（按 user_id + task_id + question_text 去重）
"""

from contextlib import closing, contextmanager
from datetime import datetime
import json
import logging
import sqlite3
import threading

import config
from app.core.auth import hash_password
from app.core.question_rules import (
    AI_QUESTION_SOURCE,
    MANUAL_QUESTION_SOURCE,
    normalize_question_source,
    question_text_key,
)
from app.core.task_scope import DEFAULT_TASK_ID, normalize_task_id

logger = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_INITIALIZED_TARGETS: set[tuple] = set()


def _current_db_target() -> tuple:
    if _use_mysql():
        return ("mysql", config.LINGHU_DB_HOST, int(config.LINGHU_DB_PORT), config.LINGHU_DB_NAME)
    return ("sqlite", str(config.DB_PATH))


def normalize_user_id(user_id: str | int | None) -> str:
    cleaned = str(user_id or "").strip()[:64]
    return cleaned or config.ADMIN_USERNAME


def _use_mysql() -> bool:
    return (config.LINGHU_STORE or "").strip().lower() == "mysql"


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_store_summary() -> str:
    if _use_mysql():
        return f"mysql://{config.LINGHU_DB_HOST}:{config.LINGHU_DB_PORT}/{config.LINGHU_DB_NAME}"
    return f"sqlite:///{config.DB_PATH}"


@contextmanager
def _connect():
    if _use_mysql():
        import pymysql

        conn = pymysql.connect(
            host=config.LINGHU_DB_HOST,
            port=int(config.LINGHU_DB_PORT),
            user=config.LINGHU_DB_USER,
            password=config.LINGHU_DB_PASSWORD,
            database=config.LINGHU_DB_NAME,
            charset="utf8mb4",
            connect_timeout=10,
            read_timeout=30,
            write_timeout=30,
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
        )
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(config.DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()


def _sql(query: str) -> str:
    """将统一 `?` 占位符 SQL 按当前存储引擎转换为 MySQL `%s` 或保留 SQLite `?`。"""
    return query.replace("?", "%s") if _use_mysql() else query


def _fetch_one(sql: str, params: tuple = ()) -> dict | None:
    q = _sql(sql)
    with _connect() as conn:
        if _use_mysql():
            with conn.cursor() as cur:
                cur.execute(q, params)
                return cur.fetchone()
        row = conn.execute(q, params).fetchone()
        return dict(row) if row else None


def _fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    q = _sql(sql)
    with _connect() as conn:
        if _use_mysql():
            with conn.cursor() as cur:
                cur.execute(q, params)
                return list(cur.fetchall())
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def _execute(sql: str, params: tuple = ()) -> tuple[int, int]:
    q = _sql(sql)
    with _connect() as conn:
        if _use_mysql():
            with conn.cursor() as cur:
                cur.execute(q, params)
                return int(cur.rowcount), int(cur.lastrowid or 0)
        cur = conn.execute(q, params)
        return int(cur.rowcount), int(cur.lastrowid or 0)


def _build_scope_where(
    user_id: str | None,
    task_id: str | None,
    *,
    normalize_task: bool = True,
) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(normalize_user_id(user_id))
    clean_tid = (task_id or "").strip()
    if clean_tid:
        clauses.append("task_id = ?")
        params.append(normalize_task_id(clean_tid) if normalize_task else clean_tid)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def _parse_json_field(val, default):
    """安全解析数据库中存储的 JSON 字段（支持 dict / list，异常回退 default）。"""
    if val is None:
        return default
    if isinstance(val, type(default)):
        return val
    try:
        parsed = json.loads(val)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, json.JSONDecodeError):
        return default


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


ALLOWED_DOC_TYPES = ("rule", "reference")


def normalize_doc_type(doc_type: str | None) -> str:
    raw = (doc_type or "rule").strip().lower()
    if raw not in ALLOWED_DOC_TYPES:
        raise ValueError(f"不支持的文档用途 doc_type={raw}，仅支持 {' / '.join(ALLOWED_DOC_TYPES)}")
    return raw


def init_db(force: bool = False) -> None:
    """初始化并迁移业务表（同目标库仅执行一次）。"""
    target = _current_db_target()
    if not force and target in _INITIALIZED_TARGETS and (_use_mysql() or config.DB_PATH.exists()):
        return

    with _INIT_LOCK:
        if not force and target in _INITIALIZED_TARGETS and (_use_mysql() or config.DB_PATH.exists()):
            return
        _init_db_once()
        _INITIALIZED_TARGETS.add(target)


def _ensure_default_admin_mysql(cur) -> None:
    cur.execute("SELECT id FROM geo_users WHERE username = %s", (config.ADMIN_USERNAME,))
    if not cur.fetchone():
        now = _now_str()
        cur.execute(
            """
            INSERT INTO geo_users (username, password_hash, role, is_active, created_at, updated_at)
            VALUES (%s, %s, 'admin', 1, %s, %s)
            """,
            (config.ADMIN_USERNAME, hash_password(config.ADMIN_PASSWORD), now, now),
        )


def _ensure_default_admin_sqlite(conn) -> None:
    row = conn.execute("SELECT id FROM geo_users WHERE username = ?", (config.ADMIN_USERNAME,)).fetchone()
    if not row:
        now = _now_str()
        conn.execute(
            """
            INSERT INTO geo_users (username, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, 'admin', 1, ?, ?)
            """,
            (config.ADMIN_USERNAME, hash_password(config.ADMIN_PASSWORD), now, now),
        )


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


def _align_question_lists(
    texts: list[str],
    types: list[str],
    intents: list[str],
    sources: list[str] | None = None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """保证 question_text / question_type / dimension / source 四个列表长度完全一致、下标一一对应。"""
    n = len(texts)
    aligned_types = [types[i] if i < len(types) and types[i] else "generic" for i in range(n)]
    aligned_intents = [intents[i] if i < len(intents) else "" for i in range(n)]
    src_list = sources or []
    default_src = normalize_question_source(src_list[0], AI_QUESTION_SOURCE) if len(src_list) == 1 else AI_QUESTION_SOURCE
    aligned_sources = [
        normalize_question_source(src_list[i], default_src) if i < len(src_list) else default_src
        for i in range(n)
    ]
    return texts, aligned_types, aligned_intents, aligned_sources


def _merge_legacy_question_rows(rows: list[dict]) -> list[dict]:
    """将旧版“每条提问词一行”的记录按 (user_id, task_id) 合并为一任务一条列表记录。"""
    grouped: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (str(row["user_id"]), str(row["task_id"]))
        texts = _parse_question_list_field(row.get("question_text"))
        types = _parse_question_list_field(row.get("question_type"))
        intents = _parse_question_list_field(row.get("dimension"))
        sources = _parse_question_list_field(row.get("source"))
        texts, types, intents, sources = _align_question_lists(texts, types, intents, sources)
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
                "intents": [],
                "sources": [],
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
        for t, tp, intent, src in zip(texts, types, intents, sources):
            if t and t not in entry["seen"]:
                entry["seen"].add(t)
                entry["texts"].append(t)
                entry["types"].append(tp)
                entry["intents"].append(intent)
                entry["sources"].append(src)
    return list(grouped.values())


def _migrate_geo_questions_mysql(cur) -> None:
    """将旧版 MySQL geo_questions 无损迁移为一任务一行 4 列表（question_text/type/dimension/source）结构。"""
    cur.execute("SHOW INDEX FROM geo_questions WHERE Key_name = 'uk_geo_q_user_task_text'")
    has_old_idx = bool(cur.fetchone())
    cur.execute("SHOW COLUMNS FROM geo_questions LIKE 'updated_at'")
    has_updated_at = bool(cur.fetchone())
    cur.execute("SHOW COLUMNS FROM geo_questions LIKE 'source'")
    source_col = cur.fetchone()
    source_is_text = bool(source_col and "text" in str(source_col.get("Type") or "").lower())
    cur.execute("SHOW INDEX FROM geo_questions WHERE Key_name = 'uk_geo_q_user_task'")
    has_new_idx = bool(cur.fetchone())

    if not has_old_idx and has_updated_at and has_new_idx and source_is_text:
        return

    if has_old_idx:
        cur.execute("ALTER TABLE geo_questions DROP INDEX uk_geo_q_user_task_text")

    cur.execute(
        "ALTER TABLE geo_questions "
        "MODIFY COLUMN question_text MEDIUMTEXT NOT NULL COMMENT '提问词列表JSON（与dimension一一对应）', "
        "MODIFY COLUMN question_type MEDIUMTEXT NOT NULL COMMENT '提问词类型列表JSON（与question_text一一对应）', "
        "MODIFY COLUMN dimension MEDIUMTEXT NOT NULL COMMENT '用户意图列表JSON（与question_text一一对应）', "
        "MODIFY COLUMN source MEDIUMTEXT NOT NULL COMMENT '来源列表JSON（与question_text一一对应：AI 智能推荐 / 手动上传）'"
    )
    if not has_updated_at:
        cur.execute(
            "ALTER TABLE geo_questions "
            "ADD COLUMN updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '最近更新时间' AFTER created_at"
        )
        cur.execute("UPDATE geo_questions SET updated_at = created_at")

    cur.execute("SELECT * FROM geo_questions ORDER BY id ASC")
    rows = list(cur.fetchall() or [])
    for entry in _merge_legacy_question_rows(rows):
        cur.execute(
            """
            UPDATE geo_questions
            SET task_name = %s, category = %s, brand = %s, product = %s,
                question_text = %s, question_type = %s, dimension = %s, source = %s, updated_at = %s
            WHERE id = %s
            """,
            (
                entry["task_name"],
                entry["category"],
                entry["brand"],
                entry["product"],
                json.dumps(entry["texts"], ensure_ascii=False),
                json.dumps(entry["types"], ensure_ascii=False),
                json.dumps(entry["intents"], ensure_ascii=False),
                json.dumps(entry["sources"], ensure_ascii=False),
                entry["updated_at"],
                entry["keep_id"],
            ),
        )
        if entry["delete_ids"]:
            placeholders = ",".join(["%s"] * len(entry["delete_ids"]))
            cur.execute(f"DELETE FROM geo_questions WHERE id IN ({placeholders})", tuple(entry["delete_ids"]))

    if not has_new_idx:
        cur.execute("ALTER TABLE geo_questions ADD UNIQUE KEY uk_geo_q_user_task (user_id, task_id)")


def _migrate_geo_questions_sqlite(conn) -> None:
    """将旧版 SQLite geo_questions（一词一行）无损迁移为一任务一行 4 列表结构。"""
    q_cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_questions)").fetchall()}
    if "updated_at" in q_cols:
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
            dimension TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT '[]',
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
                question_text, question_type, dimension, source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                json.dumps(entry["intents"], ensure_ascii=False),
                json.dumps(entry["sources"], ensure_ascii=False),
                entry["created_at"],
                entry["updated_at"],
            ),
        )


def _init_db_once() -> None:
    """执行建表、无损迁移与默认管理员初始化逻辑。"""
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_users (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        username VARCHAR(64) NOT NULL COMMENT '用户名',
                        password_hash VARCHAR(255) NOT NULL COMMENT '密码哈希',
                        role VARCHAR(16) NOT NULL DEFAULT 'user' COMMENT '角色：admin / user',
                        is_active TINYINT(1) NOT NULL DEFAULT 1 COMMENT '是否启用',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        updated_at DATETIME NOT NULL COMMENT '更新时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_users_username (username)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO系统用户表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_rule_documents (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID',
                        doc_type VARCHAR(32) NOT NULL DEFAULT 'rule' COMMENT '文档用途：rule=规则文件 / reference=参考资料',
                        filename VARCHAR(255) NOT NULL COMMENT '上传文件名',
                        markdown_text MEDIUMTEXT NOT NULL COMMENT '解析清洗后的完整Markdown正文',
                        structured_rules_json MEDIUMTEXT NULL COMMENT 'LLM提取的结构化规则清单JSON(version/status/rules)',
                        created_at DATETIME NOT NULL COMMENT '首次上传时间',
                        updated_at DATETIME NOT NULL COMMENT '最近更新时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_doc_user_task_type_file (user_id, task_id, doc_type, filename)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO上传文档表（规则/参考资料）'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_script_history (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID',
                        request_id VARCHAR(32) NOT NULL COMMENT '请求追踪ID',
                        duration VARCHAR(16) NOT NULL COMMENT '视频时长',
                        rule_files_json JSON NOT NULL COMMENT '本次使用的规则文件名列表',
                        extra_rules_json JSON NULL COMMENT '本次手动临时追加的自定义规则',
                        reference_filename MEDIUMTEXT NULL COMMENT '本次使用的参考资料内容（含文本框与上传文件解析正文）',
                        requirements TEXT NULL COMMENT '本次填写的创作要求',
                        content MEDIUMTEXT NOT NULL COMMENT '脚本正文（人工修改保存直接覆盖）',
                        created_at DATETIME NOT NULL COMMENT '生成时间',
                        updated_at DATETIME NOT NULL COMMENT '最近修改时间',
                        PRIMARY KEY (id),
                        KEY idx_geo_script_task (task_id),
                        KEY idx_geo_script_user_created (user_id, created_at),
                        KEY idx_geo_script_req (request_id),
                        KEY idx_geo_script_created (created_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO脚本生成历史表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_script_diagnosis (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务ID',
                        script_text MEDIUMTEXT NOT NULL COMMENT '被诊断脚本原文',
                        rule_files_json JSON NOT NULL COMMENT '本次依据的规则文件名列表',
                        model_used VARCHAR(128) NOT NULL DEFAULT '' COMMENT '诊断模型',
                        items_json JSON NOT NULL COMMENT '逐项诊断明细',
                        issues_count INT NOT NULL DEFAULT 0 COMMENT '待处理问题数',
                        created_at DATETIME NOT NULL COMMENT '诊断时间',
                        PRIMARY KEY (id),
                        KEY idx_geo_sdiag_user_created (user_id, created_at),
                        KEY idx_geo_sdiag_task (task_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO脚本诊断记录表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_video_diagnosis (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务ID',
                        title VARCHAR(255) NOT NULL DEFAULT '' COMMENT '视频拟发布标题',
                        filename VARCHAR(255) NOT NULL DEFAULT '' COMMENT '视频文件名',
                        duration_sec DOUBLE NOT NULL DEFAULT 0 COMMENT '视频时长(秒)',
                        rule_files_json JSON NOT NULL COMMENT '本次依据的规则文件名列表',
                        model_used VARCHAR(128) NOT NULL DEFAULT '' COMMENT '终审模型',
                        items_json JSON NOT NULL COMMENT '逐项诊断明细',
                        issues_count INT NOT NULL DEFAULT 0 COMMENT '待处理问题数',
                        created_at DATETIME NOT NULL COMMENT '诊断时间',
                        PRIMARY KEY (id),
                        KEY idx_geo_vdiag_user_created (user_id, created_at),
                        KEY idx_geo_vdiag_task (task_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO视频诊断记录表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_questions (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL DEFAULT 'admin' COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID',
                        task_name VARCHAR(255) NOT NULL DEFAULT '' COMMENT '任务名称',
                        category VARCHAR(128) NOT NULL DEFAULT '' COMMENT '品类',
                        brand VARCHAR(128) NOT NULL DEFAULT '' COMMENT '品牌（未填为空）',
                        product VARCHAR(255) NOT NULL DEFAULT '' COMMENT '产品名称',
                        question_text MEDIUMTEXT NOT NULL COMMENT '提问词列表JSON（与dimension一一对应）',
                        question_type MEDIUMTEXT NOT NULL COMMENT '提问词类型列表JSON（与question_text一一对应）',
                        dimension MEDIUMTEXT NOT NULL COMMENT '用户意图列表JSON（与question_text一一对应）',
                        source MEDIUMTEXT NOT NULL COMMENT '来源列表JSON（与question_text一一对应：AI 智能推荐 / 手动上传）',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        updated_at DATETIME NOT NULL COMMENT '最近更新时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_q_user_task (user_id, task_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO提问词表（每任务一条记录）'
                    """
                )
                _ensure_default_admin_mysql(cur)
                _migrate_mysql_task_isolation(cur)
                _migrate_geo_questions_mysql(cur)
                cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'structured_rules_json'")
                if not cur.fetchone():
                    cur.execute(
                        "ALTER TABLE geo_rule_documents ADD COLUMN structured_rules_json MEDIUMTEXT NULL "
                        "COMMENT 'LLM提取的结构化规则清单JSON(version/status/rules)' AFTER markdown_text"
                    )
                cur.execute("SHOW COLUMNS FROM geo_script_diagnosis LIKE 'summary_json'")
                if cur.fetchone():
                    cur.execute("ALTER TABLE geo_script_diagnosis DROP COLUMN summary_json")
                cur.execute("SHOW COLUMNS FROM geo_video_diagnosis LIKE 'summary_json'")
                if cur.fetchone():
                    cur.execute("ALTER TABLE geo_video_diagnosis DROP COLUMN summary_json")
                cur.execute("SHOW COLUMNS FROM geo_video_diagnosis LIKE 'transcript'")
                if cur.fetchone():
                    cur.execute("ALTER TABLE geo_video_diagnosis DROP COLUMN transcript")
    else:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS geo_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS geo_rule_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL DEFAULT 'admin',
                    task_id TEXT NOT NULL DEFAULT 'default',
                    doc_type TEXT NOT NULL DEFAULT 'rule',
                    filename TEXT NOT NULL,
                    markdown_text TEXT NOT NULL,
                    structured_rules_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, task_id, doc_type, filename)
                );

                CREATE TABLE IF NOT EXISTS geo_script_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL DEFAULT 'admin',
                    task_id TEXT NOT NULL DEFAULT 'default',
                    request_id TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    rule_files_json TEXT NOT NULL,
                    extra_rules_json TEXT,
                    reference_filename TEXT,
                    requirements TEXT,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS geo_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL DEFAULT 'admin',
                    task_id TEXT NOT NULL DEFAULT 'default',
                    task_name TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    product TEXT NOT NULL DEFAULT '',
                    question_text TEXT NOT NULL,
                    question_type TEXT NOT NULL DEFAULT '[]',
                    dimension TEXT NOT NULL DEFAULT '[]',
                    source TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, task_id)
                );
                CREATE INDEX IF NOT EXISTS idx_geo_q_user_task ON geo_questions(user_id, task_id);

                CREATE TABLE IF NOT EXISTS geo_script_diagnosis (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL DEFAULT 'admin',
                    task_id TEXT NOT NULL DEFAULT 'default',
                    script_text TEXT NOT NULL,
                    rule_files_json TEXT NOT NULL,
                    model_used TEXT NOT NULL DEFAULT '',
                    items_json TEXT NOT NULL,
                    issues_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS geo_video_diagnosis (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL DEFAULT 'admin',
                    task_id TEXT NOT NULL DEFAULT 'default',
                    title TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL DEFAULT '',
                    duration_sec REAL NOT NULL DEFAULT 0,
                    rule_files_json TEXT NOT NULL,
                    model_used TEXT NOT NULL DEFAULT '',
                    items_json TEXT NOT NULL,
                    issues_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
            _ensure_default_admin_sqlite(conn)
            _migrate_geo_questions_sqlite(conn)
            rdoc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_rule_documents)").fetchall()}
            if "structured_rules_json" not in rdoc_cols:
                conn.execute("ALTER TABLE geo_rule_documents ADD COLUMN structured_rules_json TEXT")
            sdiag_cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_script_diagnosis)").fetchall()}
            if "summary_json" in sdiag_cols:
                conn.execute("ALTER TABLE geo_script_diagnosis DROP COLUMN summary_json")
            vdiag_cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_video_diagnosis)").fetchall()}
            if "summary_json" in vdiag_cols:
                conn.execute("ALTER TABLE geo_video_diagnosis DROP COLUMN summary_json")
            if "transcript" in vdiag_cols:
                conn.execute("ALTER TABLE geo_video_diagnosis DROP COLUMN transcript")


def _normalize_user_row(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "password_hash": str(row["password_hash"]),
        "role": str(row.get("role") or "user"),
        "is_active": bool(row.get("is_active", 1)),
        "created_at": _format_dt(row.get("created_at")),
        "updated_at": _format_dt(row.get("updated_at")),
    }


def get_user_by_username(username: str) -> dict | None:
    init_db()
    uname = (username or "").strip()
    if not uname:
        return None
    row = _fetch_one(
        "SELECT id, username, password_hash, role, is_active, created_at, updated_at "
        "FROM geo_users WHERE username = ?",
        (uname,),
    )
    return _normalize_user_row(row)


def get_user_by_id(user_id: int) -> dict | None:
    init_db()
    row = _fetch_one(
        "SELECT id, username, password_hash, role, is_active, created_at, updated_at "
        "FROM geo_users WHERE id = ?",
        (int(user_id),),
    )
    return _normalize_user_row(row)


def create_user(username: str, password_hash: str, role: str = "user") -> dict:
    """注册新用户；若用户名已存在则抛出 ValueError。"""
    init_db()
    uname = (username or "").strip()
    if get_user_by_username(uname):
        raise ValueError("该用户名已被注册，请更换其他用户名")
    now = _now_str()
    user_role = "admin" if role == "admin" else "user"
    _, uid = _execute(
        """
        INSERT INTO geo_users (username, password_hash, role, is_active, created_at, updated_at)
        VALUES (?, ?, ?, 1, ?, ?)
        """,
        (uname, password_hash, user_role, now, now),
    )
    return {
        "id": uid,
        "username": uname,
        "role": user_role,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }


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


_QUESTIONS_INSERT_SQL = """
    INSERT INTO geo_questions (
        user_id, task_id, task_name, category, brand, product,
        question_text, question_type, dimension, source, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_QUESTIONS_UPDATE_SQL = """
    UPDATE geo_questions
    SET task_name = ?, category = ?, brand = ?, product = ?,
        question_text = ?, question_type = ?, dimension = ?, source = ?, updated_at = ?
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
                "intent": str(item.get("intent") or item.get("dimension") or "").strip(),
                "source": normalize_question_source(item.get("source"), default_source),
            }
        )
    return deduped


def save_recommended_questions(
    user_id: str,
    task_id: str,
    task_meta: dict,
    items: list[dict],
    *,
    replace_ai: bool = False,
) -> list[dict]:
    """按 (user_id, task_id) 保存为一条记录：question_text/question_type/dimension/source 四列表严格一一对应。
    replace_ai=True 时，在同一任务记录上用本批 AI 智能推荐替换旧的 AI 智能推荐条目（保留手动上传条目）。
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
        "SELECT id, question_text, question_type, dimension, source FROM geo_questions WHERE user_id = ? AND task_id = ?"
    )
    insert_sql = _sql(_QUESTIONS_INSERT_SQL)
    update_sql = _sql(_QUESTIONS_UPDATE_SQL)

    with _connect() as connection, closing(connection.cursor()) as cursor:
        cursor.execute(lookup_sql, (uid, tid))
        existing = cursor.fetchone()
        if existing is None:
            texts = [item["text"] for item in deduped_items]
            types = [item["type"] for item in deduped_items]
            intents = [item["intent"] for item in deduped_items]
            sources = [item["source"] for item in deduped_items]
            cursor.execute(
                insert_sql,
                (
                    uid,
                    tid,
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    json.dumps(intents, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            record_id = int(cursor.lastrowid)
            inserted_texts = set(texts)
        else:
            record_id = int(existing["id"])
            old_texts = _parse_question_list_field(existing["question_text"])
            old_types = _parse_question_list_field(existing["question_type"])
            old_intents = _parse_question_list_field(existing["dimension"])
            old_sources = _parse_question_list_field(existing["source"])
            old_texts, old_types, old_intents, old_sources = _align_question_lists(
                old_texts, old_types, old_intents, old_sources
            )
            if replace_ai:
                texts, types, intents, sources = [], [], [], []
                for t, tp, intent, src in zip(old_texts, old_types, old_intents, old_sources):
                    if src != AI_QUESTION_SOURCE:
                        texts.append(t)
                        types.append(tp)
                        intents.append(intent)
                        sources.append(src)
            else:
                texts, types, intents, sources = old_texts, old_types, old_intents, old_sources

            existing_keys = {question_text_key(text) for text in texts}
            inserted_texts = set()
            for item in deduped_items:
                text_key = question_text_key(item["text"])
                if text_key not in existing_keys:
                    existing_keys.add(text_key)
                    inserted_texts.add(item["text"])
                    texts.append(item["text"])
                    types.append(item["type"])
                    intents.append(item["intent"])
                    sources.append(item["source"])
            cursor.execute(
                update_sql,
                (
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    json.dumps(intents, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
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
    lookup_sql = _sql("SELECT id FROM geo_questions WHERE user_id = ? AND task_id = ?")
    delete_sql = _sql("DELETE FROM geo_questions WHERE id = ?")
    insert_sql = _sql(_QUESTIONS_INSERT_SQL)
    update_sql = _sql(_QUESTIONS_UPDATE_SQL)

    with _connect() as connection, closing(connection.cursor()) as cursor:
        cursor.execute(lookup_sql, (uid, tid))
        existing = cursor.fetchone()
        if not deduped_items:
            if existing is not None:
                cursor.execute(delete_sql, (int(existing["id"]),))
            return {"record_id": None, "count": 0, "questions": []}

        texts = [item["text"] for item in deduped_items]
        types = [item["type"] for item in deduped_items]
        intents = [item["intent"] for item in deduped_items]
        sources = [item["source"] for item in deduped_items]
        if existing is None:
            cursor.execute(
                insert_sql,
                (
                    uid,
                    tid,
                    *metadata,
                    json.dumps(texts, ensure_ascii=False),
                    json.dumps(types, ensure_ascii=False),
                    json.dumps(intents, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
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
                    json.dumps(intents, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
                    now,
                    record_id,
                ),
            )

    return {
        "record_id": record_id,
        "count": len(deduped_items),
        "questions": [{"id": record_id, **item} for item in deduped_items],
    }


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
    with _connect() as conn:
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
