"""持久化存储层：优先对接 .env 配置的 MySQL（同时保留 SQLite 兼容供本地测试使用）。

仅维护两张核心表，均支持多任务/多会话 task_id 隔离：
1. geo_rule_documents：上传的规则文件及清洗后的完整 Markdown 正文（按 task_id + filename 唯一隔离）
2. geo_script_history：每次生成的脚本历史（记录归属 task_id，查看历史默认全局共享，亦支持按 task_id 筛选）
"""

from contextlib import contextmanager
from datetime import datetime
import json
import logging
import sqlite3
import threading

import config

logger = logging.getLogger(__name__)

DEFAULT_TASK_ID = "default"
_INIT_LOCK = threading.Lock()
_INITIALIZED_TARGETS: set[tuple] = set()


def _current_db_target() -> tuple:
    if _use_mysql():
        return ("mysql", config.LINGHU_DB_HOST, int(config.LINGHU_DB_PORT), config.LINGHU_DB_NAME)
    return ("sqlite", str(config.DB_PATH))


def normalize_task_id(task_id: str | None) -> str:
    cleaned = (task_id or "").strip()[:64]
    return cleaned or DEFAULT_TASK_ID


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


def _parse_json_list(val) -> list:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    try:
        parsed = json.loads(val)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _format_dt(val) -> str:
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return str(val or "")


def _migrate_mysql_task_isolation(cur) -> None:
    """对已有 MySQL 旧表无损补充 task_id / doc_type 列与联合唯一索引。"""
    # 1. geo_rule_documents
    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'task_id'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD COLUMN task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID' AFTER id"
        )
    cur.execute("SHOW COLUMNS FROM geo_rule_documents LIKE 'doc_type'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD COLUMN doc_type VARCHAR(32) NOT NULL DEFAULT 'rule' "
            "COMMENT '文档用途：rule=规则文件 / reference=参考资料' AFTER task_id"
        )
    for old_idx in ("uk_geo_rule_filename", "uk_geo_rule_task_file"):
        cur.execute("SHOW INDEX FROM geo_rule_documents WHERE Key_name = %s", (old_idx,))
        if cur.fetchone():
            cur.execute(f"ALTER TABLE geo_rule_documents DROP INDEX {old_idx}")
    cur.execute("SHOW INDEX FROM geo_rule_documents WHERE Key_name = 'uk_geo_doc_task_type_file'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_rule_documents "
            "ADD UNIQUE KEY uk_geo_doc_task_type_file (task_id, doc_type, filename)"
        )

    # 2. geo_script_history
    cur.execute("SHOW COLUMNS FROM geo_script_history LIKE 'task_id'")
    if not cur.fetchone():
        cur.execute(
            "ALTER TABLE geo_script_history "
            "ADD COLUMN task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID' AFTER id"
        )
    cur.execute("SHOW INDEX FROM geo_script_history WHERE Key_name = 'idx_geo_script_task'")
    if not cur.fetchone():
        cur.execute("ALTER TABLE geo_script_history ADD KEY idx_geo_script_task (task_id)")


ALLOWED_DOC_TYPES = ("rule", "reference")


def normalize_doc_type(doc_type: str | None) -> str:
    raw = (doc_type or "rule").strip().lower()
    if raw not in ALLOWED_DOC_TYPES:
        raise ValueError(f"不支持的文档用途 doc_type={raw}，仅支持 {' / '.join(ALLOWED_DOC_TYPES)}")
    return raw


def init_db(force: bool = False) -> None:
    """初始化并迁移 geo_rule_documents 与 geo_script_history 两张核心表（同目标库仅执行一次）。"""
    target = _current_db_target()
    if not force and target in _INITIALIZED_TARGETS and (_use_mysql() or config.DB_PATH.exists()):
        return

    with _INIT_LOCK:
        if not force and target in _INITIALIZED_TARGETS and (_use_mysql() or config.DB_PATH.exists()):
            return
        _init_db_once()
        _INITIALIZED_TARGETS.add(target)


def _init_db_once() -> None:
    """执行建表与无损迁移逻辑。"""
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_rule_documents (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务/会话隔离ID',
                        doc_type VARCHAR(32) NOT NULL DEFAULT 'rule' COMMENT '文档用途：rule=规则文件 / reference=参考资料',
                        filename VARCHAR(255) NOT NULL COMMENT '上传文件名',
                        markdown_text MEDIUMTEXT NOT NULL COMMENT '解析清洗后的完整Markdown正文',
                        rule_count INT NOT NULL DEFAULT 0 COMMENT '解析规则条数（参考资料为0）',
                        created_at DATETIME NOT NULL COMMENT '首次上传时间',
                        updated_at DATETIME NOT NULL COMMENT '最近更新时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_doc_task_type_file (task_id, doc_type, filename)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO上传文档表（规则/参考资料）'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_script_history (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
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
                        KEY idx_geo_script_req (request_id),
                        KEY idx_geo_script_created (created_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO脚本生成历史表'
                    """
                )
                _migrate_mysql_task_isolation(cur)
    else:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS geo_rule_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL DEFAULT 'default',
                    doc_type TEXT NOT NULL DEFAULT 'rule',
                    filename TEXT NOT NULL,
                    markdown_text TEXT NOT NULL,
                    rule_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(task_id, doc_type, filename)
                );

                CREATE TABLE IF NOT EXISTS geo_script_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                """
            )


def save_rule_document(
    filename: str,
    markdown_text: str,
    rule_count: int = 0,
    task_id: str | None = None,
    doc_type: str = "rule",
) -> dict:
    """按 (task_id, doc_type, filename) 保存或更新上传文档（支持规则 rule / 参考资料 reference）。"""
    init_db()
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    now = _now_str()
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO geo_rule_documents
                        (task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        markdown_text = VALUES(markdown_text),
                        rule_count = VALUES(rule_count),
                        updated_at = VALUES(updated_at)
                    """,
                    (tid, dtype, filename, markdown_text, int(rule_count), now, now),
                )
    else:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO geo_rule_documents
                    (task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, doc_type, filename) DO UPDATE SET
                    markdown_text = excluded.markdown_text,
                    rule_count = excluded.rule_count,
                    updated_at = excluded.updated_at
                """,
                (tid, dtype, filename, markdown_text, int(rule_count), now, now),
            )
    return {"files": list_rule_files(task_id=tid, doc_type=dtype)}


def list_rule_documents(task_id: str | None = None, doc_type: str | None = "rule") -> list[dict]:
    init_db()
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type) if doc_type else None
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                if dtype:
                    cur.execute(
                        """
                        SELECT id, task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at
                        FROM geo_rule_documents
                        WHERE task_id = %s AND doc_type = %s
                        ORDER BY id ASC
                        """,
                        (tid, dtype),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at
                        FROM geo_rule_documents
                        WHERE task_id = %s
                        ORDER BY id ASC
                        """,
                        (tid,),
                    )
                rows = cur.fetchall()
    else:
        with _connect() as conn:
            if dtype:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at
                        FROM geo_rule_documents
                        WHERE task_id = ? AND doc_type = ?
                        ORDER BY id ASC
                        """,
                        (tid, dtype),
                    ).fetchall()
                ]
            else:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, task_id, doc_type, filename, markdown_text, rule_count, created_at, updated_at
                        FROM geo_rule_documents
                        WHERE task_id = ?
                        ORDER BY id ASC
                        """,
                        (tid,),
                    ).fetchall()
                ]

    for r in rows:
        r["created_at"] = _format_dt(r.get("created_at"))
        r["updated_at"] = _format_dt(r.get("updated_at"))
    return rows


def list_rule_files(task_id: str | None = None, doc_type: str = "rule") -> list[dict]:
    """返回指定 task_id 与 doc_type 的上传文件摘要列表 [{id, filename, doc_type, count, updated_at}]。"""
    init_db()
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, doc_type, filename, rule_count, updated_at
                    FROM geo_rule_documents
                    WHERE task_id = %s AND doc_type = %s
                    ORDER BY id ASC
                    """,
                    (tid, dtype),
                )
                rows = cur.fetchall()
    else:
        with _connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, doc_type, filename, rule_count, updated_at
                    FROM geo_rule_documents
                    WHERE task_id = ? AND doc_type = ?
                    ORDER BY id ASC
                    """,
                    (tid, dtype),
                ).fetchall()
            ]

    return [
        {
            "id": int(r["id"]),
            "doc_type": r.get("doc_type") or dtype,
            "filename": r["filename"],
            "count": int(r["rule_count"]),
            "updated_at": _format_dt(r.get("updated_at")),
        }
        for r in rows
    ]


def delete_rules_by_file(filename: str, task_id: str | None = None, doc_type: str = "rule") -> int:
    init_db()
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM geo_rule_documents WHERE task_id = %s AND doc_type = %s AND filename = %s",
                    (tid, dtype, filename),
                )
                return int(cur.rowcount)
    else:
        with _connect() as conn:
            cur = conn.execute(
                "DELETE FROM geo_rule_documents WHERE task_id = ? AND doc_type = ? AND filename = ?",
                (tid, dtype, filename),
            )
            return int(cur.rowcount)


def clear_custom_rules(task_id: str | None = None, doc_type: str = "rule") -> int:
    """仅清空指定 task_id 下指定用途（默认 rule）的上传文档，不影响其他用户或参考资料档案。"""
    init_db()
    tid = normalize_task_id(task_id)
    dtype = normalize_doc_type(doc_type)
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM geo_rule_documents WHERE task_id = %s AND doc_type = %s",
                    (tid, dtype),
                )
                return int(cur.rowcount)
    else:
        with _connect() as conn:
            cur = conn.execute(
                "DELETE FROM geo_rule_documents WHERE task_id = ? AND doc_type = ?",
                (tid, dtype),
            )
            return int(cur.rowcount)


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
) -> list[int]:
    init_db()
    tid = normalize_task_id(task_id)
    now = _now_str()
    rule_files_json = json.dumps(rule_files or [], ensure_ascii=False)
    extra_rules_json = json.dumps(extra_rules or [], ensure_ascii=False)
    ids: list[int] = []

    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                for item in scripts:
                    cur.execute(
                        """
                        INSERT INTO geo_script_history (
                            task_id, request_id, duration, rule_files_json, extra_rules_json,
                            reference_filename, requirements, content, created_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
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
                        ),
                    )
                    ids.append(int(cur.lastrowid))
    else:
        with _connect() as conn:
            for item in scripts:
                cur = conn.execute(
                    """
                    INSERT INTO geo_script_history (
                        task_id, request_id, duration, rule_files_json, extra_rules_json,
                        reference_filename, requirements, content, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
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
                    ),
                )
                ids.append(int(cur.lastrowid))
    return ids


def list_script_history(limit: int = 50, task_id: str | None = None) -> list[dict]:
    """查询历史脚本；默认 task_id=None 时全局共享，传入 task_id 时按任务筛选。"""
    init_db()
    filter_tid = (task_id or "").strip()
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                if filter_tid:
                    cur.execute(
                        """
                        SELECT id, task_id, request_id, duration, rule_files_json, extra_rules_json,
                               reference_filename, requirements, content, created_at, updated_at
                        FROM geo_script_history
                        WHERE task_id = %s
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (filter_tid, int(limit)),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, task_id, request_id, duration, rule_files_json, extra_rules_json,
                               reference_filename, requirements, content, created_at, updated_at
                        FROM geo_script_history
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (int(limit),),
                    )
                rows = cur.fetchall()
    else:
        with _connect() as conn:
            if filter_tid:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, task_id, request_id, duration, rule_files_json, extra_rules_json,
                               reference_filename, requirements, content, created_at, updated_at
                        FROM geo_script_history
                        WHERE task_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                        """,
                        (filter_tid, int(limit)),
                    ).fetchall()
                ]
            else:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, task_id, request_id, duration, rule_files_json, extra_rules_json,
                               reference_filename, requirements, content, created_at, updated_at
                        FROM geo_script_history
                        ORDER BY id DESC
                        LIMIT ?
                        """,
                        (int(limit),),
                    ).fetchall()
                ]

    result = []
    for row in rows:
        result.append(
            {
                "id": int(row["id"]),
                "task_id": row.get("task_id") or DEFAULT_TASK_ID,
                "request_id": row["request_id"],
                "duration": row["duration"],
                "rule_files": _parse_json_list(row.get("rule_files_json")),
                "extra_rules": _parse_json_list(row.get("extra_rules_json")),
                "reference_filename": row.get("reference_filename"),
                "requirements": row.get("requirements") or "",
                "content": row.get("content") or "",
                "created_at": _format_dt(row.get("created_at")),
                "updated_at": _format_dt(row.get("updated_at")),
            }
        )
    return result


def update_script_history(script_id: int, content: str) -> bool:
    """人工修改并保存脚本时，直接覆盖原记录的 content 并更新 updated_at。"""
    init_db()
    now = _now_str()
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE geo_script_history SET content = %s, updated_at = %s WHERE id = %s",
                    (content, now, int(script_id)),
                )
                return cur.rowcount > 0
    else:
        with _connect() as conn:
            cur = conn.execute(
                "UPDATE geo_script_history SET content = ?, updated_at = ? WHERE id = ?",
                (content, now, int(script_id)),
            )
            return cur.rowcount > 0


def delete_script_history(script_id: int) -> bool:
    init_db()
    if _use_mysql():
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM geo_script_history WHERE id = %s", (int(script_id),))
                return cur.rowcount > 0
    else:
        with _connect() as conn:
            cur = conn.execute("DELETE FROM geo_script_history WHERE id = ?", (int(script_id),))
            return cur.rowcount > 0
