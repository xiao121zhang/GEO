"""豆包回调抖音链接表（geo_douyin_links）与同事 B 采集视频详情表（geo_douyin_videos）持久化操作。"""

from __future__ import annotations

from typing import Any

from .connection import (
    _execute,
    _fetch_all,
    _fetch_one,
    _format_dt,
    _now_str,
    _open_conn,
    _sql,
    _use_mysql,
    init_db,
)

ALLOWED_DOUYIN_LINK_STATUSES = ("pending", "fetched", "failed")


def _hydrate_link_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["id"] = int(out["id"])
    out["question_text"] = out.get("question_text") or ""
    out["title"] = out.get("title") or ""
    out["answer"] = out.get("answer") or ""
    out["created_at"] = _format_dt(out.get("created_at"))
    out["updated_at"] = _format_dt(out.get("updated_at"))
    return out


def _hydrate_video_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["id"] = int(out["id"])
    out["link_id"] = int(out["link_id"])
    for text_key in (
        "task_id",
        "question_text",
        "aweme_id",
        "title",
        "content",
        "author_name",
        "publish_time",
        "video_url",
        "media_ref",
    ):
        out[text_key] = out.get(text_key) or ""
    for int_key in ("like_count", "comment_count", "collect_count", "share_count", "duration_ms"):
        val = out.get(int_key)
        out[int_key] = int(val) if val is not None else None
    out["created_at"] = _format_dt(out.get("created_at"))
    out["updated_at"] = _format_dt(out.get("updated_at"))
    return out


def save_douyin_links(
    *,
    task_id: str,
    links: list[dict[str, Any]],
    answer: str = "",
    question_text: str = "",
) -> list[dict[str, Any]]:
    """按 (task_id, url) 幂等写入抖音视频链接、提问词与豆包回答正文，返回本批落库记录。"""
    clean_tid = str(task_id or "").strip()[:128]
    if not clean_tid:
        raise ValueError("task_id 不能为空")
    if not links:
        return []

    init_db()
    now = _now_str()
    clean_answer = str(answer or "").strip()
    clean_question = str(question_text or "").strip()[:255]
    if _use_mysql():
        sql = _sql(
            """
            INSERT INTO geo_douyin_links (
                task_id, question_text, title, url, answer, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
            ON DUPLICATE KEY UPDATE
                question_text = IF(VALUES(question_text) != '', VALUES(question_text), question_text),
                title = IF(VALUES(title) != '', VALUES(title), title),
                answer = IF(VALUES(answer) != '', VALUES(answer), answer),
                updated_at = VALUES(updated_at)
            """
        )
    else:
        sql = _sql(
            """
            INSERT INTO geo_douyin_links (
                task_id, question_text, title, url, answer, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
            ON CONFLICT(task_id, url) DO UPDATE SET
                question_text = CASE WHEN excluded.question_text != '' THEN excluded.question_text ELSE geo_douyin_links.question_text END,
                title = CASE WHEN excluded.title != '' THEN excluded.title ELSE geo_douyin_links.title END,
                answer = CASE WHEN excluded.answer != '' THEN excluded.answer ELSE geo_douyin_links.answer END,
                updated_at = excluded.updated_at
            """
        )

    urls: list[str] = []
    seen_urls: set[str] = set()
    with _open_conn() as conn:
        for item in links:
            url = str(item.get("url") or "").strip()[:512]
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            urls.append(url)
            params = (
                clean_tid,
                clean_question,
                str(item.get("title") or "").strip()[:512],
                url,
                clean_answer,
                now,
                now,
            )
            if _use_mysql():
                with conn.cursor() as cur:
                    cur.execute(sql, params)
            else:
                conn.execute(sql, params)

    if not urls:
        return []
    placeholders = ", ".join("?" for _ in urls)
    rows = _fetch_all(
        f"""
        SELECT id, task_id, question_text, title, url, answer, status, created_at, updated_at
        FROM geo_douyin_links
        WHERE task_id = ? AND url IN ({placeholders})
        ORDER BY id ASC
        """,
        tuple([clean_tid] + urls),
    )
    return [_hydrate_link_row(r) for r in rows]


def list_douyin_links(
    *,
    task_id: str | None = None,
    status: str | None = "pending",
    limit: int = 50,
    offset: int = 0,
    link_ids: list[int] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """按 task_id / status / link_ids 分页拉取 geo_douyin_links（支持大任务前缀匹配）。"""
    init_db()
    clauses: list[str] = []
    params: list[Any] = []
    clean_tid = (task_id or "").strip()
    if clean_tid:
        if "__q_" in clean_tid:
            clauses.append("task_id = ?")
            params.append(clean_tid)
        else:
            clauses.append("(task_id = ? OR task_id LIKE ?)")
            params.extend([clean_tid, f"{clean_tid}__q_%"])
    clean_status = (status or "").strip().lower()
    if clean_status == "unfinished":
        clauses.append("status IN ('pending', 'failed')")
    elif clean_status and clean_status != "all":
        if clean_status not in ALLOWED_DOUYIN_LINK_STATUSES:
            raise ValueError(f"不支持的 status={clean_status}，仅支持 pending / fetched / failed / unfinished / all")
        clauses.append("status = ?")
        params.append(clean_status)
    if link_ids:
        clean_ids = [int(i) for i in link_ids]
        placeholders = ", ".join("?" for _ in clean_ids)
        clauses.append(f"id IN ({placeholders})")
        params.extend(clean_ids)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    count_row = _fetch_one(f"SELECT COUNT(*) AS cnt FROM geo_douyin_links {where_sql}", tuple(params))
    total = int((count_row or {}).get("cnt") or 0)

    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))
    rows = _fetch_all(
        f"""
        SELECT id, task_id, question_text, title, url, answer, status, created_at, updated_at
        FROM geo_douyin_links
        {where_sql}
        ORDER BY id ASC
        LIMIT ? OFFSET ?
        """,
        tuple(params + [safe_limit, safe_offset]),
    )
    return [_hydrate_link_row(r) for r in rows], total


def save_douyin_video(
    *,
    link_id: int,
    task_id: str,
    stats: dict[str, Any],
    media_ref: str = "",
    question_text: str = "",
) -> dict[str, Any]:
    """将同事 B 返回的视频字段、提问词与本地 MP4 引用按 link_id 幂等存入 geo_douyin_videos。"""
    init_db()
    now = _now_str()

    def _opt_int(val: Any) -> int | None:
        if val is None or val == "" or isinstance(val, bool):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    params = (
        int(link_id),
        str(task_id or "").strip()[:128],
        str(question_text or "").strip()[:255],
        str(stats.get("aweme_id") or "").strip()[:64],
        str(stats.get("title") or "").strip()[:512],
        str(stats.get("content") or "").strip(),
        str(stats.get("author_name") or "").strip()[:128],
        str(stats.get("publish_time") or "").strip()[:64],
        _opt_int(stats.get("like_count")),
        _opt_int(stats.get("comment_count")),
        _opt_int(stats.get("collect_count")),
        _opt_int(stats.get("share_count")),
        _opt_int(stats.get("duration_ms")),
        str(stats.get("video_url") or "").strip()[:1024],
        str(media_ref or "").strip()[:128],
        now,
        now,
    )

    if _use_mysql():
        sql = """
            INSERT INTO geo_douyin_videos (
                link_id, task_id, question_text, aweme_id, title, content, author_name, publish_time,
                like_count, comment_count, collect_count, share_count, duration_ms,
                video_url, media_ref, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                task_id = VALUES(task_id),
                question_text = IF(VALUES(question_text) != '', VALUES(question_text), question_text),
                aweme_id = VALUES(aweme_id),
                title = VALUES(title),
                content = VALUES(content),
                author_name = VALUES(author_name),
                publish_time = VALUES(publish_time),
                like_count = VALUES(like_count),
                comment_count = VALUES(comment_count),
                collect_count = VALUES(collect_count),
                share_count = VALUES(share_count),
                duration_ms = VALUES(duration_ms),
                video_url = VALUES(video_url),
                media_ref = IF(VALUES(media_ref) != '', VALUES(media_ref), media_ref),
                updated_at = VALUES(updated_at)
        """
    else:
        sql = """
            INSERT INTO geo_douyin_videos (
                link_id, task_id, question_text, aweme_id, title, content, author_name, publish_time,
                like_count, comment_count, collect_count, share_count, duration_ms,
                video_url, media_ref, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(link_id) DO UPDATE SET
                task_id = excluded.task_id,
                question_text = CASE WHEN excluded.question_text != '' THEN excluded.question_text ELSE geo_douyin_videos.question_text END,
                aweme_id = excluded.aweme_id,
                title = excluded.title,
                content = excluded.content,
                author_name = excluded.author_name,
                publish_time = excluded.publish_time,
                like_count = excluded.like_count,
                comment_count = excluded.comment_count,
                collect_count = excluded.collect_count,
                share_count = excluded.share_count,
                duration_ms = excluded.duration_ms,
                video_url = excluded.video_url,
                media_ref = CASE WHEN excluded.media_ref != '' THEN excluded.media_ref ELSE geo_douyin_videos.media_ref END,
                updated_at = excluded.updated_at
        """
    _execute(sql, params)
    row = _fetch_one(
        """
        SELECT id, link_id, task_id, question_text, aweme_id, title, content, author_name, publish_time,
               like_count, comment_count, collect_count, share_count, duration_ms,
               video_url, media_ref, created_at, updated_at
        FROM geo_douyin_videos
        WHERE link_id = ?
        """,
        (int(link_id),),
    )
    return _hydrate_video_row(row) if row else {}


def list_douyin_videos(
    *,
    task_id: str | None = None,
    task_ids: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """分页查询 geo_douyin_videos 表中同事 B 采集的视频记录（支持大任务前缀或精确子 task_id 列表）。"""
    init_db()
    clauses: list[str] = []
    params: list[Any] = []
    if task_ids:
        clean_ids = [str(t).strip() for t in task_ids if str(t).strip()]
        if clean_ids:
            placeholders = ", ".join("?" for _ in clean_ids)
            clauses.append(f"task_id IN ({placeholders})")
            params.extend(clean_ids)
    else:
        clean_tid = (task_id or "").strip()
        if clean_tid:
            if "__q_" in clean_tid:
                clauses.append("task_id = ?")
                params.append(clean_tid)
            else:
                clauses.append("(task_id = ? OR task_id LIKE ?)")
                params.extend([clean_tid, f"{clean_tid}__q_%"])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    count_row = _fetch_one(f"SELECT COUNT(*) AS cnt FROM geo_douyin_videos {where_sql}", tuple(params))
    total = int((count_row or {}).get("cnt") or 0)

    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))
    rows = _fetch_all(
        f"""
        SELECT id, link_id, task_id, question_text, aweme_id, title, content, author_name, publish_time,
               like_count, comment_count, collect_count, share_count, duration_ms,
               video_url, media_ref, created_at, updated_at
        FROM geo_douyin_videos
        {where_sql}
        ORDER BY id DESC
        LIMIT ? OFFSET ?
        """,
        tuple(params + [safe_limit, safe_offset]),
    )
    return [_hydrate_video_row(r) for r in rows], total


def update_douyin_link_status(link_id: int, status: str) -> bool:
    clean_status = (status or "").strip().lower()
    if clean_status not in ALLOWED_DOUYIN_LINK_STATUSES:
        raise ValueError(f"不支持的 status={clean_status}")
    init_db()
    now = _now_str()
    rowcount, _ = _execute(
        "UPDATE geo_douyin_links SET status = ?, updated_at = ? WHERE id = ?",
        (clean_status, now, int(link_id)),
    )
    return rowcount == 1
