"""豆包爬虫任务提交、回调接收与抖音视频链接分发接口。

链路：
1. 本系统调用 POST /api/crawler/doubao/tasks -> 向同事 A 提交提问词任务（固定 dispatchPriority='1'）。
2. 同事 A 回调 POST /api/crawler/doubao/callback（带 taskId 与 references[]）
   -> 筛选仅保留抖音视频链接 -> 幂等写入 geo_douyin_links。
3. 同事 B 调用 GET /api/crawler/douyin-links
   -> 拉取待采集的抖音视频链接列表（含 id、task_id、title、url 等）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib import error as urllib_error, request as urllib_request
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
import uuid

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

import config
from app.core.question_rules import question_text_key
from app.core.runtime import track_event
from app.core.storage import (
    ALLOWED_DOUYIN_LINK_STATUSES,
    list_douyin_links,
    list_douyin_videos,
    save_douyin_links,
    save_douyin_video,
    update_douyin_link_status,
)

from .common import CurrentUser, Timer, extract_task_id, json_resp, logger, read_json_object

router = APIRouter()

# 回调后自动后台拉取同事 B 的进程内任务集合（防止 GC 回收）
_ACTIVE_AUTO_FETCH_TASKS: set[asyncio.Task[Any]] = set()

DOUYIN_ALLOWED_HOSTS = frozenset(
    {
        "douyin.com",
        "www.douyin.com",
        "v.douyin.com",
        "m.douyin.com",
        "iesdouyin.com",
        "www.iesdouyin.com",
    }
)
_NON_VIDEO_PATH_PREFIXES = (
    "/user/",
    "/user",
    "/search/",
    "/search",
    "/hot/",
    "/hot",
    "/discover/",
    "/discover",
    "/channel/",
    "/live/",
    "/tag/",
    "/music/",
    "/challenge/",
)
_VIDEO_PATH_MARKERS = ("/video/", "/share/video/", "/note/")


def _verify_crawler_api_key(request: Request) -> JSONResponse | None:
    """服务间鉴权：.env 未配置 CRAWLER_CALLBACK_API_KEY 时直接放行（便于本地测试）；
    配置后支持 X-API-Key / X-Callback-Secret 请求头或 ?token= 查询参数。
    """
    expected = (config.CRAWLER_CALLBACK_API_KEY or "").strip()
    if not expected:
        return None
    provided = (
        (request.headers.get("X-API-Key") or "").strip()
        or (request.headers.get("X-Callback-Secret") or "").strip()
        or (request.query_params.get("token") or "").strip()
    )
    if not provided or not hmac.compare_digest(provided, expected):
        return json_resp({"ok": False, "error": "爬虫接口鉴权失败，请检查密钥", "code": "UNAUTHORIZED"}, 401)
    return None


def _attach_webhook_token(webhook_url: str) -> str:
    """仅当配置了 CRAWLER_CALLBACK_API_KEY 且 URL 未包含 token 时自动拼接 ?token=。"""
    key = (config.CRAWLER_CALLBACK_API_KEY or "").strip()
    if not key or not webhook_url:
        return webhook_url
    parts = urlsplit(webhook_url)
    qs = parse_qs(parts.query)
    if "token" in qs:
        return webhook_url
    extra = urlencode({"token": key})
    new_query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def filter_douyin_video_url(raw_url: Any) -> str | None:
    """判断并规范化抖音视频链接；非抖音或明显非视频链接（如用户主页/搜索页）返回 None。"""
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return None

    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or host not in DOUYIN_ALLOWED_HOSTS:
        return None

    path = parts.path or ""
    path_lower = path.lower()

    if any(path_lower == p or path_lower.startswith(p) for p in _NON_VIDEO_PATH_PREFIXES if p.endswith("/")):
        return None
    if path_lower.rstrip("/") in {p.rstrip("/") for p in _NON_VIDEO_PATH_PREFIXES}:
        return None

    if host == "v.douyin.com":
        if not path.strip("/"):
            return None
    else:
        qs = parse_qs(parts.query)
        has_modal_id = bool(qs.get("modal_id"))
        has_video_path = any(marker in path_lower for marker in _VIDEO_PATH_MARKERS)
        if not has_video_path and not has_modal_id:
            return None

    normalized = urlunsplit((scheme, parts.netloc, path, parts.query, ""))
    return normalized[:512]


def build_crawler_sub_task_id(workspace_task_id: str, prompt: str) -> str:
    """将业务大任务 task_id 与提问词指纹确定性编码为唯一的子 taskId，保证全链路 task_id 一致可反查。"""
    clean_ws = str(workspace_task_id or "default").strip()[:64] or "default"
    q_key = question_text_key(prompt) or prompt.strip()
    q_hash = hashlib.sha256(q_key.encode("utf-8")).hexdigest()[:10]
    return f"{clean_ws}__q_{q_hash}"


def _normalize_crawl_task_list(body: dict[str, Any], *, workspace_task_id: str = "default") -> list[dict[str, str]]:
    """支持传 task_list=[{taskId, prompt}] 或 questions=['提问词1', ...] 两种格式。"""
    raw_list = body.get("task_list")
    if raw_list is None:
        raw_list = body.get("questions")
    if not isinstance(raw_list, list) or not raw_list:
        raise ValueError("task_list（或 questions）必须是非空数组")

    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_list, start=1):
        if isinstance(item, str):
            prompt = item.strip()
            sub_id = build_crawler_sub_task_id(workspace_task_id, prompt) if prompt else ""
        elif isinstance(item, dict):
            prompt = str(item.get("prompt") or item.get("text") or "").strip()
            explicit_id = str(item.get("taskId") or item.get("task_id") or "").strip()
            sub_id = explicit_id or (build_crawler_sub_task_id(workspace_task_id, prompt) if prompt else "")
        else:
            raise ValueError(f"task_list[{idx - 1}] 格式无效")
        if not prompt:
            raise ValueError(f"task_list[{idx - 1}] 缺少提问词 prompt")
        if len(sub_id) > 128:
            raise ValueError(f"task_list[{idx - 1}].taskId 超过 128 字符")
        if sub_id in seen_ids:
            continue
        seen_ids.add(sub_id)
        out.append({"taskId": sub_id, "prompt": prompt})
    return out


def _post_json_sync(url: str, payload: dict[str, Any], timeout_sec: float) -> tuple[int, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib_request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout_sec) as resp:
            status_code = int(resp.getcode() or 200)
            raw_text = resp.read().decode("utf-8", errors="replace")
    except urllib_error.HTTPError as exc:
        status_code = int(exc.code)
        raw_text = exc.read().decode("utf-8", errors="replace")
    try:
        body: Any = json.loads(raw_text) if raw_text.strip() else {}
    except json.JSONDecodeError:
        body = raw_text[:1000]
    return status_code, body


async def submit_doubao_crawl_task_async(
    *,
    task_list: list[dict[str, str]],
    batch_id: str | None = None,
    phone: str | None = None,
    webhook_url: str | None = None,
    platform: str | None = None,
    target_url: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, Any]:
    """向同事 A 的豆包采集服务提交提问词批次（固定 dispatchPriority='1'）。"""
    endpoint = (target_url or config.CRAWLER_DOUBAO_TASK_URL or "").strip()
    if not endpoint:
        raise ValueError("未配置 CRAWLER_DOUBAO_TASK_URL")

    resolved_batch = (batch_id or "").strip() or f"{datetime.now().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:6]}"
    resolved_webhook = _attach_webhook_token((webhook_url or config.CRAWLER_WEBHOOK_URL or "").strip())
    if not resolved_webhook:
        raise ValueError("缺少 webhook_url，请在请求中传入或在 .env 中配置 CRAWLER_WEBHOOK_URL")

    payload = {
        "batchId": resolved_batch,
        "taskId": resolved_batch,
        "phone": (phone or config.CRAWLER_DOUBAO_PHONE or "").strip(),
        "platform": (platform or config.CRAWLER_DOUBAO_PLATFORM or "doubao_app").strip(),
        "dispatchPriority": "1",
        "webhook_url": resolved_webhook,
        "task_list": task_list,
    }
    status_code, upstream_body = await asyncio.to_thread(_post_json_sync, endpoint, payload, timeout_sec)
    return {
        "endpoint": endpoint,
        "payload": payload,
        "upstream_status": status_code,
        "upstream_ok": 200 <= status_code < 300,
        "upstream_response": upstream_body,
    }


@router.post("/api/crawler/doubao/tasks")
async def api_submit_doubao_crawl_task(request: Request, user: CurrentUser) -> JSONResponse:
    """将提问词列表提交给同事 A 的豆包爬虫接口（固定 dispatchPriority='1'，子 taskId 绑定当前业务 task_id）。"""
    timer = Timer()
    try:
        body = await read_json_object(request)
        workspace_task_id = extract_task_id(request, str(body.get("workspace_task_id") or body.get("task_id") or ""))
        task_list = _normalize_crawl_task_list(body, workspace_task_id=workspace_task_id)
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc), "code": "invalid_request"}, 400)

    batch_id = str(body.get("batchId") or body.get("taskId") or body.get("batch_id") or "").strip() or workspace_task_id
    phone = str(body.get("phone") or "").strip() or None
    webhook_url = str(body.get("webhook_url") or "").strip() or None
    if not webhook_url and not (config.CRAWLER_WEBHOOK_URL or "").strip():
        # 本地未配 CRAWLER_WEBHOOK_URL 时默认使用当前请求的基地址拼接回调路径
        base = str(request.base_url).rstrip("/")
        webhook_url = f"{base}/api/crawler/doubao/callback"

    try:
        res = await submit_doubao_crawl_task_async(
            task_list=task_list,
            batch_id=batch_id,
            phone=phone,
            webhook_url=webhook_url,
        )
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc), "code": "invalid_request"}, 400)
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        logger.warning("提交豆包采集任务网络异常: err=%s", type(exc).__name__)
        track_event(
            "crawler_doubao_submit",
            status="error",
            user_id=user["id"],
            error_type=type(exc).__name__,
            duration_ms=timer.elapsed_ms(),
        )
        return json_resp({"ok": False, "error": f"调用同事 A 采集接口失败: {exc}", "code": "crawler_upstream_error"}, 502)

    track_event(
        "crawler_doubao_submit",
        status="ok" if res["upstream_ok"] else "upstream_error",
        user_id=user["id"],
        task_count=len(task_list),
        upstream_status=res["upstream_status"],
        duration_ms=timer.elapsed_ms(),
    )
    status_code = 200 if res["upstream_ok"] else 502
    return json_resp(
        {
            "ok": res["upstream_ok"],
            "batch_id": res["payload"]["batchId"],
            "task_count": len(task_list),
            "submitted_payload": res["payload"],
            "upstream_status": res["upstream_status"],
            "upstream_response": res["upstream_response"],
        },
        status_code,
    )


def _schedule_auto_fetch_from_b(link_ids: list[int]) -> bool:
    """回调入库后自动在后台触发同事 B 拉取元数据并下载 MP4，不阻塞回调响应。"""
    if not link_ids:
        return False
    if not (config.CRAWLER_DOUYIN_STATS_URL or "").strip() or not (config.CRAWLER_DOUYIN_STATS_API_KEY or "").strip():
        return False

    async def _run() -> None:
        try:
            res = await fetch_douyin_links_from_b_async(link_ids=link_ids, limit=len(link_ids), download_video=True)
            logger.info(
                "回调自动拉取同事 B 完成: processed=%d fetched=%d failed=%d",
                res["processed"],
                res["fetched"],
                res["failed"],
            )
        except Exception:
            logger.exception("回调自动拉取同事 B 异常: link_ids=%s", link_ids[:10])

    task = asyncio.create_task(_run(), name=f"crawler-auto-fetch-{link_ids[0]}")
    _ACTIVE_AUTO_FETCH_TASKS.add(task)
    task.add_done_callback(_ACTIVE_AUTO_FETCH_TASKS.discard)
    return True


@router.post("/api/crawler/doubao/callback")
async def api_doubao_crawler_callback(request: Request) -> JSONResponse:
    """同事 A 豆包采集回调接口：筛选抖音视频链接并按 (task_id, url) 幂等落库。"""
    timer = Timer()
    auth_err = _verify_crawler_api_key(request)
    if auth_err is not None:
        return auth_err

    try:
        body = await read_json_object(request)
    except ValueError:
        return json_resp({"ok": False, "error": "请求体必须是有效的 JSON 对象", "code": "invalid_request"}, 400)

    raw_task_id = body.get("taskId") if body.get("taskId") is not None else body.get("task_id")
    if not isinstance(raw_task_id, str) or not raw_task_id.strip() or len(raw_task_id.strip()) > 128:
        return json_resp({"ok": False, "error": "taskId 必须是 1~128 位非空字符串", "code": "invalid_task_id"}, 400)
    task_id = raw_task_id.strip()

    status = str(body.get("status") or "success").strip().lower()
    reason = str(body.get("reason") or "").strip()[:500]
    raw_refs = body.get("references")
    if raw_refs is None:
        raw_refs = []
    if not isinstance(raw_refs, list):
        return json_resp({"ok": False, "error": "references 必须是数组", "code": "invalid_references"}, 400)

    if status != "success":
        logger.warning("豆包爬虫回调返回非成功状态: task_id=%s status=%s", task_id, status)
        track_event(
            "crawler_doubao_callback",
            status=status or "failed",
            task_id=task_id,
            duration_ms=timer.elapsed_ms(),
        )
        return json_resp(
            {
                "ok": True,
                "task_id": task_id,
                "status": status,
                "reason": reason,
                "total_references": len(raw_refs),
                "saved_count": 0,
                "filtered_out_count": len(raw_refs),
                "links": [],
            }
        )

    douyin_items: list[dict[str, Any]] = []
    filtered_out = 0
    for ref in raw_refs:
        if not isinstance(ref, dict):
            filtered_out += 1
            continue
        valid_url = filter_douyin_video_url(ref.get("url"))
        if not valid_url:
            filtered_out += 1
            continue
        douyin_items.append(
            {
                "title": str(ref.get("title") or "").strip(),
                "url": valid_url,
            }
        )

    answer_text = str(body.get("answer") or "").strip()
    saved = await asyncio.to_thread(save_douyin_links, task_id=task_id, links=douyin_items, answer=answer_text)
    auto_fetch_triggered = _schedule_auto_fetch_from_b([int(item["id"]) for item in saved])
    track_event(
        "crawler_doubao_callback",
        status="ok",
        task_id=task_id,
        total_references=len(raw_refs),
        saved_count=len(saved),
        filtered_out_count=filtered_out,
        auto_fetch_triggered=auto_fetch_triggered,
        duration_ms=timer.elapsed_ms(),
    )
    return json_resp(
        {
            "ok": True,
            "task_id": task_id,
            "status": status,
            "total_references": len(raw_refs),
            "saved_count": len(saved),
            "filtered_out_count": filtered_out,
            "auto_fetch_triggered": auto_fetch_triggered,
            "links": saved,
        }
    )


_DOUYIN_DOWNLOAD_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_MAX_MP4_DOWNLOAD_BYTES = 300 * 1024 * 1024
_SAFE_AWEME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,48}$")


def _optional_int(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _fetch_douyin_stats_sync(url: str, *, endpoint: str, api_key: str, timeout_sec: float = 30.0) -> dict[str, Any]:
    """同步调用同事 B 接口获取抖音视频统计元数据与 video_url。"""
    data = json.dumps({"url": url}, ensure_ascii=False).encode("utf-8")
    req = urllib_request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-API-Key": api_key,
        },
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout_sec) as resp:
            raw_text = resp.read().decode("utf-8", errors="replace")
    except urllib_error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"同事 B 接口返回 HTTP {exc.code}: {err_body}") from exc
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"调用同事 B 接口网络异常: {exc}") from exc

    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise RuntimeError("同事 B 接口返回非 JSON 对象")
    return parsed


def _download_mp4_sync(video_url: str, *, aweme_id: str, media_dir: Path, timeout_sec: float = 120.0) -> str:
    """下载同事 B 返回的 video_url 为本地受控 MP4 文件，返回受控 media_ref（文件名）。"""
    clean_url = str(video_url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        raise RuntimeError("缺少有效的 MP4 下载链接 video_url")

    clean_id = str(aweme_id or "").strip()
    if _SAFE_AWEME_ID_RE.fullmatch(clean_id):
        filename = f"dy_{clean_id}.mp4"
    else:
        filename = f"dy_{hashlib.sha256(clean_url.encode('utf-8')).hexdigest()[:16]}.mp4"

    media_dir.mkdir(parents=True, exist_ok=True)
    target = media_dir / filename
    if target.exists() and target.is_file() and target.stat().st_size > 0:
        return filename

    tmp_path = media_dir / f".{filename}.{uuid.uuid4().hex[:8]}.tmp"
    req = urllib_request.Request(
        clean_url,
        headers={
            "User-Agent": _DOUYIN_DOWNLOAD_UA,
            "Referer": "https://www.douyin.com/",
            "Accept": "*/*",
        },
        method="GET",
    )
    total = 0
    try:
        with urllib_request.urlopen(req, timeout=timeout_sec) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                raise RuntimeError(f"下载链接返回非视频内容 (Content-Type={ctype})")
            with tmp_path.open("wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_MP4_DOWNLOAD_BYTES:
                        raise RuntimeError("视频文件超过 300MB 下载上限")
                    fh.write(chunk)
        if total <= 0:
            raise RuntimeError("下载的视频文件为空")
        os.replace(tmp_path, target)
        return filename
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


async def fetch_douyin_links_from_b_async(
    *,
    task_id: str | None = None,
    link_ids: list[int] | None = None,
    limit: int = 20,
    download_video: bool = True,
) -> dict[str, Any]:
    """从 geo_douyin_links 取待采集链接 → 调同事 B 拿元数据与 video_url → 下载 MP4 → 写回 geo_douyin_links。"""
    endpoint = (config.CRAWLER_DOUYIN_STATS_URL or "").strip()
    api_key = (config.CRAWLER_DOUYIN_STATS_API_KEY or "").strip()
    if not endpoint or not api_key:
        raise ValueError("请先在 .env 中配置 CRAWLER_DOUYIN_STATS_URL 与 CRAWLER_DOUYIN_STATS_API_KEY")

    status_filter = "all" if link_ids else "pending"
    rows, _ = await asyncio.to_thread(
        list_douyin_links,
        task_id=(task_id or "").strip() or None,
        status=status_filter,
        limit=max(1, min(int(limit), 50)),
        offset=0,
        link_ids=link_ids,
    )
    if not rows:
        return {"processed": 0, "fetched": 0, "failed": 0, "items": []}

    fetched_cnt = 0
    failed_cnt = 0
    results: list[dict[str, Any]] = []

    for row in rows:
        link_id = int(row["id"])
        url = str(row["url"] or "").strip()
        try:
            stats = await asyncio.to_thread(_fetch_douyin_stats_sync, url, endpoint=endpoint, api_key=api_key)
            aweme_id = str(stats.get("aweme_id") or "").strip()
            video_url = str(stats.get("video_url") or "").strip()
            media_ref = ""
            if download_video:
                media_ref = await asyncio.to_thread(
                    _download_mp4_sync,
                    video_url,
                    aweme_id=aweme_id,
                    media_dir=config.CRAWLER_MEDIA_DIR,
                )
            saved_video = await asyncio.to_thread(
                save_douyin_video,
                link_id=link_id,
                task_id=row["task_id"],
                stats=stats,
                media_ref=media_ref,
            )
            await asyncio.to_thread(update_douyin_link_status, link_id, "fetched")
            fetched_cnt += 1
            results.append(
                {
                    "id": link_id,
                    "video_record_id": saved_video.get("id"),
                    "task_id": row["task_id"],
                    "url": url,
                    "aweme_id": aweme_id,
                    "media_ref": media_ref,
                    "status": "fetched",
                }
            )
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            logger.warning("拉取同事 B 视频数据或下载 MP4 失败: link_id=%d err=%s", link_id, err_msg[:200])
            await asyncio.to_thread(update_douyin_link_status, link_id, "failed")
            failed_cnt += 1
            results.append(
                {
                    "id": link_id,
                    "task_id": row["task_id"],
                    "url": url,
                    "status": "failed",
                    "error": err_msg,
                }
            )

    return {
        "processed": len(rows),
        "fetched": fetched_cnt,
        "failed": failed_cnt,
        "media_dir": str(config.CRAWLER_MEDIA_DIR),
        "items": results,
    }


@router.post("/api/crawler/douyin-links/fetch")
async def api_fetch_douyin_links(request: Request, user: CurrentUser) -> JSONResponse:
    """触发后端批量调同事 B 接口获取抖音视频元数据并下载 MP4 至 data/crawler_media/。"""
    timer = Timer()
    try:
        raw_bytes = await request.body()
        body = json.loads(raw_bytes.decode("utf-8")) if raw_bytes.strip() else {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
    except (ValueError, json.JSONDecodeError) as exc:
        return json_resp({"ok": False, "error": f"请求体非法: {exc}", "code": "invalid_request"}, 400)

    task_id = str(body.get("task_id") or "").strip() or None
    raw_ids = body.get("link_ids")
    link_ids: list[int] | None = None
    if raw_ids is not None:
        if not isinstance(raw_ids, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in raw_ids):
            return json_resp({"ok": False, "error": "link_ids 必须是整数数组", "code": "invalid_request"}, 400)
        link_ids = raw_ids

    limit = body.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 50:
        return json_resp({"ok": False, "error": "limit 必须是 1~50 的整数", "code": "invalid_request"}, 400)
    download_video = bool(body.get("download_video", True))

    try:
        res = await fetch_douyin_links_from_b_async(
            task_id=task_id,
            link_ids=link_ids,
            limit=limit,
            download_video=download_video,
        )
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc), "code": "crawler_b_not_configured"}, 503)

    track_event(
        "crawler_douyin_fetch_b",
        status="ok" if res["failed"] == 0 else "partial",
        user_id=user["id"],
        processed=res["processed"],
        fetched=res["fetched"],
        failed=res["failed"],
        duration_ms=timer.elapsed_ms(),
    )
    return json_resp({"ok": True, **res})


@router.get("/api/crawler/douyin-videos")
async def api_list_douyin_videos(
    request: Request,
    task_id: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    """分页查询 geo_douyin_videos 中已采集的视频详情与本地 MP4 记录。"""
    auth_err = _verify_crawler_api_key(request)
    if auth_err is not None:
        return auth_err

    videos, total = await asyncio.to_thread(
        list_douyin_videos,
        task_id=task_id.strip() or None,
        limit=limit,
        offset=offset,
    )
    return json_resp(
        {
            "ok": True,
            "total": total,
            "limit": limit,
            "offset": offset,
            "videos": videos,
        }
    )


@router.get("/api/crawler/douyin-links")
async def api_list_douyin_links(
    request: Request,
    task_id: str = Query(default=""),
    status: str = Query(default="pending"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    """供同事 B 拉取已筛选落库的抖音视频链接列表。"""
    auth_err = _verify_crawler_api_key(request)
    if auth_err is not None:
        return auth_err

    clean_status = (status or "pending").strip().lower()
    if clean_status != "all" and clean_status not in ALLOWED_DOUYIN_LINK_STATUSES:
        return json_resp(
            {
                "ok": False,
                "error": f"status 仅支持 {' / '.join(ALLOWED_DOUYIN_LINK_STATUSES)} / all",
                "code": "invalid_status",
            },
            400,
        )

    links, total = await asyncio.to_thread(
        list_douyin_links,
        task_id=task_id.strip() or None,
        status=clean_status,
        limit=limit,
        offset=offset,
    )
    return json_resp(
        {
            "ok": True,
            "total": total,
            "limit": limit,
            "offset": offset,
            "links": links,
        }
    )
