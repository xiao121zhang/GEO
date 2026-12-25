"""数据库连接、双引擎（MySQL / SQLite）执行辅助、建表与无损迁移入口。"""

from contextlib import contextmanager
import json
import logging
import sqlite3
import threading

import config
from app.core.auth import hash_password
from app.core.storage_migrations import (
    _format_dt,
    _migrate_geo_questions_mysql,
    _migrate_geo_questions_sqlite,
    _migrate_mysql_task_isolation,
    _now_str,
)
from app.core.task_scope import DEFAULT_TASK_ID, normalize_task_id

logger = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_INITIALIZED_TARGETS: set[tuple] = set()

ALLOWED_DOC_TYPES = ("rule", "reference")


def _current_db_target() -> tuple:
    if _use_mysql():
        return ("mysql", config.LINGHU_DB_HOST, int(config.LINGHU_DB_PORT), config.LINGHU_DB_NAME)
    return ("sqlite", str(config.DB_PATH))


def normalize_user_id(user_id: str | int | None, *, allow_default: bool = True) -> str:
    cleaned = str(user_id or "").strip()[:64]
    if cleaned:
        return cleaned
    if not allow_default:
        raise ValueError("缺少有效 user_id")
    if not config.is_test_runtime():
        logger.warning("normalize_user_id 收到空值，已回退到默认管理员账户")
    return config.ADMIN_USERNAME


def _use_mysql() -> bool:
    return (config.LINGHU_STORE or "").strip().lower() == "mysql"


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
        conn = sqlite3.connect(str(config.DB_PATH), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()


def _open_conn():
    """通过包顶层属性获取连接，确保测试对 storage._connect 的 patch 始终生效。"""
    import app.core.storage as storage_pkg

    return storage_pkg._connect()


def _sql(query: str) -> str:
    """将统一 `?` 占位符 SQL 按当前存储引擎转换为 MySQL `%s` 或保留 SQLite `?`。"""
    return query.replace("?", "%s") if _use_mysql() else query


def _fetch_one(sql: str, params: tuple = ()) -> dict | None:
    q = _sql(sql)
    with _open_conn() as conn:
        if _use_mysql():
            with conn.cursor() as cur:
                cur.execute(q, params)
                return cur.fetchone()
        row = conn.execute(q, params).fetchone()
        return dict(row) if row else None


def _fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    q = _sql(sql)
    with _open_conn() as conn:
        if _use_mysql():
            with conn.cursor() as cur:
                cur.execute(q, params)
                return list(cur.fetchall())
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def _execute(sql: str, params: tuple = ()) -> tuple[int, int]:
    q = _sql(sql)
    with _open_conn() as conn:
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


def normalize_doc_type(doc_type: str | None) -> str:
    raw = (doc_type or "rule").strip().lower()
    if raw not in ALLOWED_DOC_TYPES:
        raise ValueError(f"不支持的文档用途 doc_type={raw}，仅支持 {' / '.join(ALLOWED_DOC_TYPES)}")
    return raw


def init_db(force: bool = False) -> None:
    """初始化并迁移业务表（同目标库仅执行一次）。"""
    import app.core.storage as storage_pkg

    targets = storage_pkg._INITIALIZED_TARGETS
    target = _current_db_target()
    if not force and target in targets and (_use_mysql() or config.DB_PATH.exists()):
        return

    with _INIT_LOCK:
        targets = storage_pkg._INITIALIZED_TARGETS
        if not force and target in targets and (_use_mysql() or config.DB_PATH.exists()):
            return
        _init_db_once()
        targets.add(target)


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


def _compute_run_backfill_counts(result_json: str | dict | None) -> tuple[int, int]:
    """从已有 result_json 计算 (usable_rule_count, incomplete_videos)，用于无损增量迁移回填。"""
    data = _parse_json_field(result_json, {})
    if not isinstance(data, dict):
        return 0, 0
    def objects(items):
        if isinstance(items, list):
            yield from (item for item in items if isinstance(item, dict))

    usable = sum(1 for group in objects(data.get('groups'))
                 for key in ('common_rules', 'dynamic_rules') for _ in objects(group.get(key)))
    counts = data.get('counts')
    incomplete = sum(v.get('status') == 'incomplete' for v in objects(data.get('videos')))
    if isinstance(counts, dict):
        incomplete = max(incomplete, _snapshot_int(counts.get('incomplete_videos')))
    return usable, incomplete


def _snapshot_int(value) -> int:
    text = str(value).strip()
    return int(text) if text.isdecimal() and len(text) <= 9 else 0


def _backfill_runs(cur, placeholder: str) -> None:
    cur.execute('''
        SELECT run_id, result_json FROM geo_rule_analysis_runs
        WHERE scoring_version = 0 AND result_json IS NOT NULL
    ''')
    for row in cur.fetchall():
        data = _parse_json_field(row['result_json'], {})
        if not data:
            continue
        usable, incomplete = _compute_run_backfill_counts(data)
        version = _snapshot_int(data.get('scoring_version'))
        # MySQL ON UPDATE 会把迁移时间误记为完成时间，必须显式保留原值。
        cur.execute('''
            UPDATE geo_rule_analysis_runs SET
                usable_rule_count = CASE WHEN usable_rule_count = 0 THEN ? ELSE usable_rule_count END,
                incomplete_videos = CASE WHEN incomplete_videos = 0 THEN ? ELSE incomplete_videos END,
                scoring_version = ?, updated_at = updated_at
            WHERE run_id = ? AND scoring_version = 0
              AND ((usable_rule_count = 0 AND ? > 0) OR (incomplete_videos = 0 AND ? > 0) OR ? > 0)
        '''.replace('?', placeholder), (usable, incomplete, version, row['run_id'], usable, incomplete, version))


def _migrate_rule_analysis_runs_mysql(cur) -> None:
    """无损增量迁移 geo_rule_analysis_runs：补充 incomplete_videos / usable_rule_count 列、索引与历史回填。"""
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
    _backfill_runs(cur, '%s')


def _migrate_rule_analysis_runs_sqlite(conn) -> None:
    """无损增量迁移 SQLite geo_rule_analysis_runs：补充 incomplete_videos / usable_rule_count 列、索引与历史回填。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(geo_rule_analysis_runs)").fetchall()}
    if "incomplete_videos" not in cols:
        conn.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN incomplete_videos INTEGER NOT NULL DEFAULT 0")
    if "usable_rule_count" not in cols:
        conn.execute("ALTER TABLE geo_rule_analysis_runs ADD COLUMN usable_rule_count INTEGER NOT NULL DEFAULT 0")
    if 'scoring_version' not in cols:
        conn.execute('ALTER TABLE geo_rule_analysis_runs ADD COLUMN scoring_version INTEGER NOT NULL DEFAULT 0')
    conn.execute('''
        CREATE INDEX IF NOT EXISTS idx_geo_ra_latest_v2
            ON geo_rule_analysis_runs(user_id, task_id, source_mode, status, scoring_version, updated_at, run_id)
    ''')
    _backfill_runs(conn.cursor(), '?')


def _init_db_once() -> None:
    """执行建表、无损迁移与默认管理员初始化逻辑。"""
    if _use_mysql():
        with _open_conn() as conn:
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
                        question_text MEDIUMTEXT NOT NULL COMMENT '提问词列表JSON',
                        question_type MEDIUMTEXT NOT NULL COMMENT '提问词类型列表JSON（与question_text一一对应）',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        updated_at DATETIME NOT NULL COMMENT '最近更新时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_q_user_task (user_id, task_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO提问词表（每任务一条记录）'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_rule_analysis_runs (
                        run_id VARCHAR(64) NOT NULL COMMENT '规则分析任务ID',
                        user_id VARCHAR(64) NOT NULL COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务隔离ID',
                        source_mode VARCHAR(32) NOT NULL COMMENT '采集来源：mock / crawler',
                        request_key VARCHAR(128) NULL COMMENT '幂等请求键（Idempotency-Key）',
                        request_hash VARCHAR(64) NOT NULL DEFAULT '' COMMENT '请求输入摘要',
                        input_json MEDIUMTEXT NOT NULL COMMENT '本轮问题与输入快照JSON',
                        status VARCHAR(32) NOT NULL DEFAULT 'pending' COMMENT '任务状态',
                        total_associations INT NOT NULL DEFAULT 0 COMMENT '采集关联总数',
                        total_videos INT NOT NULL DEFAULT 0 COMMENT '去重后独立视频数',
                        parsed_videos INT NOT NULL DEFAULT 0 COMMENT '完整解析独立视频数',
                        incomplete_videos INT NOT NULL DEFAULT 0 COMMENT '部分解析独立视频数',
                        failed_videos INT NOT NULL DEFAULT 0 COMMENT '失败独立视频数',
                        missing_media_count INT NOT NULL DEFAULT 0 COMMENT '未能定位媒体数',
                        usable_rule_count INT NOT NULL DEFAULT 0 COMMENT '通过校验的有效共性规则数',
                        scoring_version INT NOT NULL DEFAULT 0,
                        result_json MEDIUMTEXT NULL COMMENT '最终分组规则与统计结果JSON',
                        error_message VARCHAR(1000) NOT NULL DEFAULT '' COMMENT '错误摘要',
                        heartbeat_at DATETIME NOT NULL COMMENT '最近活跃心跳时间',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        updated_at DATETIME NOT NULL COMMENT '更新时间',
                        PRIMARY KEY (run_id),
                        UNIQUE KEY uk_geo_ra_user_task_reqkey (user_id, task_id, request_key),
                        KEY idx_geo_ra_scope_created (user_id, task_id, source_mode, status, created_at),
                        KEY idx_geo_ra_latest_v2 (user_id, task_id, source_mode, status, scoring_version, updated_at, run_id),
                        KEY idx_geo_ra_status_hb (status, heartbeat_at)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO规则分析任务与结果表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_collected_videos (
                        id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                        user_id VARCHAR(64) NOT NULL COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务隔离ID',
                        run_id VARCHAR(64) NOT NULL COMMENT '所属规则分析任务ID',
                        sample_key VARCHAR(64) NOT NULL COMMENT '来源记录去重键',
                        question_text VARCHAR(255) NOT NULL COMMENT '提问词正文',
                        question_type VARCHAR(32) NOT NULL COMMENT '提问词类型：generic / brand',
                        intent VARCHAR(64) NOT NULL DEFAULT '' COMMENT '归一化自由意图标签',
                        normalized_intent VARCHAR(64) NOT NULL DEFAULT '' COMMENT '分组意图键（空为missing_intent）',
                        source_platform VARCHAR(64) NOT NULL DEFAULT 'doubao' COMMENT '采集渠道',
                        publish_platform VARCHAR(64) NULL COMMENT '视频发布平台',
                        video_id VARCHAR(128) NOT NULL COMMENT '来源视频ID',
                        video_url VARCHAR(1024) NULL COMMENT '视频播放/引用链接',
                        media_ref VARCHAR(128) NOT NULL DEFAULT '' COMMENT '服务端受控媒体引用',
                        title VARCHAR(512) NULL COMMENT '视频标题/发布文案快照',
                        duration_sec DOUBLE NULL COMMENT '采集时长(秒)',
                        published_at VARCHAR(64) NULL COMMENT '发布时间',
                        collected_at VARCHAR(64) NULL COMMENT '采集时间',
                        collect_round VARCHAR(64) NULL COMMENT '采集轮次',
                        like_count INT NULL COMMENT '点赞数',
                        comment_count INT NULL COMMENT '评论数',
                        account_name VARCHAR(128) NULL COMMENT '发布账号名',
                        fans_count INT NULL COMMENT '账号粉丝量（预留）',
                        account_vertical VARCHAR(128) NULL COMMENT '账号垂直度（预留）',
                        video_sha256 VARCHAR(64) NOT NULL DEFAULT '' COMMENT '媒体内容SHA-256',
                        profile_id VARCHAR(64) NOT NULL DEFAULT '' COMMENT '关联单视频画像ID',
                        status VARCHAR(32) NOT NULL DEFAULT 'pending' COMMENT '样本处理状态',
                        error_message VARCHAR(500) NOT NULL DEFAULT '' COMMENT '错误摘要',
                        raw_payload_json MEDIUMTEXT NULL COMMENT '白名单排错字段JSON',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_geo_cv_run_sample (run_id, sample_key),
                        KEY idx_geo_cv_scope_run (user_id, task_id, run_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO规则分析采集关联快照表'
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS geo_video_feature_profiles (
                        profile_id VARCHAR(64) NOT NULL COMMENT '视频画像ID',
                        user_id VARCHAR(64) NOT NULL COMMENT '所属用户名',
                        task_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '任务隔离ID',
                        video_sha256 VARCHAR(64) NOT NULL COMMENT '视频文件SHA-256',
                        profile_version VARCHAR(64) NOT NULL COMMENT '版本指纹',
                        schema_version INT NOT NULL DEFAULT 1 COMMENT '特征结构版本',
                        prompt_version INT NOT NULL DEFAULT 1 COMMENT '提示词版本',
                        features_json MEDIUMTEXT NULL COMMENT '结构化内容特征JSON',
                        evidence_summary_json MEDIUMTEXT NULL COMMENT '证据索引快照JSON',
                        status VARCHAR(32) NOT NULL DEFAULT 'pending' COMMENT '解析状态',
                        error_message VARCHAR(1000) NOT NULL DEFAULT '' COMMENT '错误摘要',
                        created_at DATETIME NOT NULL COMMENT '创建时间',
                        updated_at DATETIME NOT NULL COMMENT '更新时间',
                        PRIMARY KEY (profile_id),
                        UNIQUE KEY uk_geo_vfp_scope_ver (user_id, task_id, video_sha256, profile_version)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='GEO单视频版本化内容画像表'
                    """
                )
                _ensure_default_admin_mysql(cur)
                _migrate_mysql_task_isolation(cur)
                _migrate_geo_questions_mysql(cur)
                _migrate_rule_analysis_runs_mysql(cur)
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
        with _open_conn() as conn:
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

                CREATE TABLE IF NOT EXISTS geo_rule_analysis_runs (
                    run_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT 'default',
                    source_mode TEXT NOT NULL,
                    request_key TEXT,
                    request_hash TEXT NOT NULL DEFAULT '',
                    input_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    total_associations INTEGER NOT NULL DEFAULT 0,
                    total_videos INTEGER NOT NULL DEFAULT 0,
                    parsed_videos INTEGER NOT NULL DEFAULT 0,
                    incomplete_videos INTEGER NOT NULL DEFAULT 0,
                    failed_videos INTEGER NOT NULL DEFAULT 0,
                    missing_media_count INTEGER NOT NULL DEFAULT 0,
                    usable_rule_count INTEGER NOT NULL DEFAULT 0,
                    scoring_version INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    error_message TEXT NOT NULL DEFAULT '',
                    heartbeat_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, task_id, request_key)
                );
                CREATE INDEX IF NOT EXISTS idx_geo_ra_scope_created
                    ON geo_rule_analysis_runs(user_id, task_id, source_mode, status, created_at);
                CREATE INDEX IF NOT EXISTS idx_geo_ra_status_hb
                    ON geo_rule_analysis_runs(status, heartbeat_at);

                CREATE TABLE IF NOT EXISTS geo_collected_videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT 'default',
                    run_id TEXT NOT NULL,
                    sample_key TEXT NOT NULL,
                    question_text TEXT NOT NULL,
                    question_type TEXT NOT NULL,
                    intent TEXT NOT NULL DEFAULT '',
                    normalized_intent TEXT NOT NULL DEFAULT '',
                    source_platform TEXT NOT NULL DEFAULT 'doubao',
                    publish_platform TEXT,
                    video_id TEXT NOT NULL,
                    video_url TEXT,
                    media_ref TEXT NOT NULL DEFAULT '',
                    title TEXT,
                    duration_sec REAL,
                    published_at TEXT,
                    collected_at TEXT,
                    collect_round TEXT,
                    like_count INTEGER,
                    comment_count INTEGER,
                    account_name TEXT,
                    fans_count INTEGER,
                    account_vertical TEXT,
                    video_sha256 TEXT NOT NULL DEFAULT '',
                    profile_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    error_message TEXT NOT NULL DEFAULT '',
                    raw_payload_json TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, sample_key)
                );
                CREATE INDEX IF NOT EXISTS idx_geo_cv_scope_run
                    ON geo_collected_videos(user_id, task_id, run_id);

                CREATE TABLE IF NOT EXISTS geo_video_feature_profiles (
                    profile_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT 'default',
                    video_sha256 TEXT NOT NULL,
                    profile_version TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    prompt_version INTEGER NOT NULL DEFAULT 1,
                    features_json TEXT,
                    evidence_summary_json TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, task_id, video_sha256, profile_version)
                );
                """
            )
            _ensure_default_admin_sqlite(conn)
            _migrate_geo_questions_sqlite(conn)
            _migrate_rule_analysis_runs_sqlite(conn)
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


__all__ = [
    "ALLOWED_DOC_TYPES",
    "DEFAULT_TASK_ID",
    "_INITIALIZED_TARGETS",
    "_INIT_LOCK",
    "_build_scope_where",
    "_connect",
    "_current_db_target",
    "_execute",
    "_fetch_all",
    "_fetch_one",
    "_format_dt",
    "_now_str",
    "_open_conn",
    "_parse_json_field",
    "_sql",
    "_use_mysql",
    "get_store_summary",
    "init_db",
    "normalize_doc_type",
    "normalize_task_id",
    "normalize_user_id",
]
