"""豆包爬虫任务提交、回调接收与抖音视频链接分发接口。

链路：
1. 本系统调用 POST /api/crawler/doubao/tasks -> 向同事 A 提交提问词任务（固定 dispatchPriority=1）。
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
import random
import re
import time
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

# 采集全链路超时与重试配置（行业标准：正常 P95 耗时约 120s，业务超时设 300s = 2.5x）
CRAWLER_CALLBACK_TIMEOUT_SEC = 300
CRAWLER_B_STATS_MAX_ATTEMPTS = 3
CRAWLER_B_MP4_MAX_ATTEMPTS = 2
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

# 进程内按 workspace_task_id 追踪最近一次采集批次状态，解决“已回调但无抖音链接”与“超时未回调”前端不可见问题
_CRAWL_JOB_STATES: dict[str, dict[str, Any]] = {}
_SUB_TASK_TO_WORKSPACE: dict[str, str] = {}
_SUB_TASK_TO_PROMPT: dict[str, str] = {}
_MAX_TRACKED_JOBS = 200


def _resolve_workspace_key(task_id: str) -> str:
    clean = (task_id or "").strip()
    if not clean:
        return "default"
    if clean in _SUB_TASK_TO_WORKSPACE:
        return _SUB_TASK_TO_WORKSPACE[clean]
    if "__q_" in clean:
        return clean.split("__q_", 1)[0] or "default"
    return clean


def _record_crawl_submit(workspace_task_id: str, batch_id: str, task_list: list[dict[str, str]], webhook_url: str) -> None:
    ws_key = (workspace_task_id or "default").strip() or "default"
    now_ts = time.time()
    sub_states: dict[str, dict[str, Any]] = {}
    for item in task_list:
        sub_id = item["taskId"]
        _SUB_TASK_TO_WORKSPACE[sub_id] = ws_key
        if item.get("prompt"):
            _SUB_TASK_TO_PROMPT[sub_id] = str(item["prompt"]).strip()[:255]
        sub_states[sub_id] = {
            "task_id": sub_id,
            "prompt": item["prompt"],
            "stage": "submitted",
            "reason": "",
            "total_references": 0,
            "saved_count": 0,
            "filtered_out_count": 0,
            "callback_at": None,
        }
    _CRAWL_JOB_STATES[ws_key] = {
        "workspace_task_id": ws_key,
        "batch_id": batch_id,
        "webhook_url": webhook_url,
        "submitted_at": now_ts,
        "timeout_sec": CRAWLER_CALLBACK_TIMEOUT_SEC,
        "sub_tasks": sub_states,
        "b_fetching": False,
        "last_b_summary": None,
        "updated_at": now_ts,
    }
    if len(_CRAWL_JOB_STATES) > _MAX_TRACKED_JOBS:
        oldest_key = min(_CRAWL_JOB_STATES.items(), key=lambda kv: kv[1].get("updated_at", 0))[0]
        _CRAWL_JOB_STATES.pop(oldest_key, None)


def _record_crawl_callback(
    *,
    task_id: str,
    status: str,
    reason: str,
    total_references: int,
    saved_count: int,
    filtered_out_count: int,
    auto_fetch_triggered: bool,
) -> None:
    ws_key = _resolve_workspace_key(task_id)
    now_ts = time.time()
    job = _CRAWL_JOB_STATES.get(ws_key)
    if job is None:
        job = {
            "workspace_task_id": ws_key,
            "batch_id": ws_key,
            "webhook_url": "",
            "submitted_at": now_ts,
            "timeout_sec": CRAWLER_CALLBACK_TIMEOUT_SEC,
            "sub_tasks": {},
            "b_fetching": False,
            "last_b_summary": None,
            "updated_at": now_ts,
        }
        _CRAWL_JOB_STATES[ws_key] = job
    if status != "success":
        stage = "callback_failed"
    elif saved_count == 0:
        stage = "callback_empty"
    elif auto_fetch_triggered:
        stage = "fetching_b"
    else:
        stage = "callback_ok"
    existing = job["sub_tasks"].get(task_id) or {"task_id": task_id, "prompt": ""}
    existing.update(
        {
            "stage": stage,
            "reason": reason,
            "total_references": total_references,
            "saved_count": saved_count,
            "filtered_out_count": filtered_out_count,
            "callback_at": now_ts,
        }
    )
    job["sub_tasks"][task_id] = existing
    if auto_fetch_triggered:
        job["b_fetching"] = True
    job["updated_at"] = now_ts


def _record_b_fetch_done(task_ids: list[str], summary: dict[str, Any]) -> None:
    now_ts = time.time()
    touched_ws: set[str] = set()
    for tid in task_ids:
        ws_key = _resolve_workspace_key(tid)
        touched_ws.add(ws_key)
        job = _CRAWL_JOB_STATES.get(ws_key)
        if job and tid in job["sub_tasks"]:
            if summary.get("fetched", 0) > 0 and summary.get("failed", 0) == 0:
                job["sub_tasks"][tid]["stage"] = "completed"
            elif summary.get("fetched", 0) > 0:
                job["sub_tasks"][tid]["stage"] = "partial"
            else:
                job["sub_tasks"][tid]["stage"] = "failed"
    for ws_key in touched_ws:
        job = _CRAWL_JOB_STATES.get(ws_key)
        if job:
            job["b_fetching"] = False
            job["last_b_summary"] = {
                "processed": summary.get("processed", 0),
                "fetched": summary.get("fetched", 0),
                "failed": summary.get("failed", 0),
                "finished_at": now_ts,
            }
            job["updated_at"] = now_ts


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, urllib_error.HTTPError):
        return int(exc.code) in _RETRYABLE_HTTP_CODES
    return isinstance(exc, (urllib_error.URLError, TimeoutError, OSError))


def _call_with_retry_sync(
    fn,
    *,
    max_attempts: int,
    base_delay: float,
    stage_label: str,
    context: str,
):
    """对可重试网络/5xx/429 错误执行指数退避 + 随机抖动重试；对 4xx 参数/鉴权错误直接抛出。"""
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except Exception as exc:
            retryable = _is_retryable_error(exc)
            if not retryable or attempt >= max_attempts:
                logger.error(
                    "[采集链路][%s] 最终失败(attempt=%d/%d retryable=%s): %s err=%s",
                    stage_label,
                    attempt,
                    max_attempts,
                    retryable,
                    context,
                    str(exc)[:240],
                )
                raise
            delay = round(base_delay * (2 ** (attempt - 1)) + random.uniform(0.2, 0.8), 2)
            logger.warning(
                "[采集链路][%s] 第%d/%d次失败，将在%.2fs后重试: %s err=%s",
                stage_label,
                attempt,
                max_attempts,
                delay,
                context,
                str(exc)[:200],
            )
            time.sleep(delay)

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
    login_id: str | None = None,
    login_pwd: str | None = None,
    crawl_mode: dict[str, Any] | None = None,
    proxy: dict[str, Any] | None = None,
    webhook_url: str | None = None,
    platform: str | None = None,
    target_url: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, Any]:
    """向同事 A 的豆包采集服务提交提问词批次（固定 dispatchPriority=1，适配 23301 新协议）。"""
    endpoint = (target_url or config.CRAWLER_DOUBAO_TASK_URL or "").strip()
    if not endpoint:
        raise ValueError("未配置 CRAWLER_DOUBAO_TASK_URL")

    resolved_batch = (batch_id or "").strip() or f"{datetime.now().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:6]}"
    resolved_webhook = _attach_webhook_token((webhook_url or config.CRAWLER_WEBHOOK_URL or "").strip())
    if not resolved_webhook:
        raise ValueError("缺少 webhook_url，请在请求中传入或在 .env 中配置 CRAWLER_WEBHOOK_URL")

    resolved_login_id = (login_id or phone or config.CRAWLER_DOUBAO_LOGIN_ID or config.CRAWLER_DOUBAO_PHONE or "").strip()
    resolved_login_pwd = login_pwd if login_pwd is not None else (config.CRAWLER_DOUBAO_LOGIN_PWD or "")
    resolved_crawl_mode = (
        crawl_mode
        if isinstance(crawl_mode, dict)
        else {
            "mode": int(getattr(config, "CRAWLER_DOUBAO_CRAWL_MODE", 0)),
            "web_search": int(getattr(config, "CRAWLER_DOUBAO_WEB_SEARCH", 1)),
        }
    )

    payload: dict[str, Any] = {
        "batchId": resolved_batch,
        "loginId": resolved_login_id,
        "loginPwd": resolved_login_pwd,
        "platform": (platform or config.CRAWLER_DOUBAO_PLATFORM or "doubao_app").strip(),
        "dispatchPriority": 1,
        "crawlMode": resolved_crawl_mode,
        "webhook_url": resolved_webhook,
        "task_list": task_list,
    }

    if isinstance(proxy, dict) and str(proxy.get("server") or "").strip():
        payload["proxy"] = {
            "server": str(proxy.get("server") or "").strip(),
            "username": str(proxy.get("username") or "").strip(),
            "password": str(proxy.get("password") or ""),
        }
    elif (getattr(config, "CRAWLER_DOUBAO_PROXY_SERVER", "") or "").strip():
        payload["proxy"] = {
            "server": config.CRAWLER_DOUBAO_PROXY_SERVER.strip(),
            "username": (config.CRAWLER_DOUBAO_PROXY_USERNAME or "").strip(),
            "password": config.CRAWLER_DOUBAO_PROXY_PASSWORD or "",
        }

    safe_webhook = urlsplit(resolved_webhook)
    webhook_display = urlunsplit((safe_webhook.scheme, safe_webhook.netloc, safe_webhook.path, "", ""))
    logger.info(
        "[采集链路][1/4 提交同事A] 开始: batch_id=%s task_count=%d platform=%s dispatchPriority=1 has_login=%s has_proxy=%s webhook_url=%s sub_task_ids=%s",
        resolved_batch,
        len(task_list),
        payload["platform"],
        bool(resolved_login_id),
        "proxy" in payload,
        webhook_display,
        [t["taskId"] for t in task_list],
    )
    t0 = time.monotonic()
    status_code, upstream_body = await asyncio.to_thread(_post_json_sync, endpoint, payload, timeout_sec)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    upstream_ok = 200 <= status_code < 300
    if upstream_ok:
        logger.info(
            "[采集链路][1/4 提交同事A] 成功: batch_id=%s upstream_status=%d duration_ms=%d upstream_resp=%s",
            resolved_batch,
            status_code,
            elapsed_ms,
            str(upstream_body)[:240],
        )
    else:
        logger.error(
            "[采集链路][1/4 提交同事A] 失败: batch_id=%s upstream_status=%d duration_ms=%d upstream_resp=%s",
            resolved_batch,
            status_code,
            elapsed_ms,
            str(upstream_body)[:300],
        )
    safe_payload = dict(payload)
    if safe_payload.get("loginPwd"):
        safe_payload["loginPwd"] = "***"
    if isinstance(safe_payload.get("proxy"), dict):
        safe_payload["proxy"] = {
            "server": safe_payload["proxy"].get("server", ""),
            "username": "***" if safe_payload["proxy"].get("username") else "",
            "password": "***" if safe_payload["proxy"].get("password") else "",
        }
    return {
        "endpoint": endpoint,
        "payload": safe_payload,
        "upstream_status": status_code,
        "upstream_ok": upstream_ok,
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
    login_id = str(body.get("loginId") or body.get("login_id") or "").strip() or None
    login_pwd = str(body["loginPwd"]) if body.get("loginPwd") is not None else None
    crawl_mode = body.get("crawlMode") if isinstance(body.get("crawlMode"), dict) else None
    proxy = body.get("proxy") if isinstance(body.get("proxy"), dict) else None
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
            login_id=login_id,
            login_pwd=login_pwd,
            crawl_mode=crawl_mode,
            proxy=proxy,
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
        return json_resp({"ok": False, "error": f"提交豆包采集任务失败: {exc}", "code": "crawler_upstream_error"}, 502)

    if res["upstream_ok"]:
        _record_crawl_submit(
            workspace_task_id=workspace_task_id,
            batch_id=res["payload"]["batchId"],
            task_list=task_list,
            webhook_url=res["payload"]["webhook_url"],
        )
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


def _schedule_auto_fetch_from_b(link_ids: list[int], *, task_id: str = "") -> bool:
    """回调入库后自动在后台触发同事 B 拉取元数据并下载 MP4，不阻塞回调响应。"""
    if not link_ids:
        return False
    if not (config.CRAWLER_DOUYIN_STATS_URL or "").strip() or not (config.CRAWLER_DOUYIN_STATS_API_KEY or "").strip():
        logger.warning(
            "[采集链路][3/4 拉取同事B] 未配置 CRAWLER_DOUYIN_STATS_URL 或 API Key，跳过自动拉取: task_id=%s link_ids=%s",
            task_id,
            link_ids[:10],
        )
        return False

    async def _run() -> None:
        t0 = time.monotonic()
        try:
            res = await fetch_douyin_links_from_b_async(link_ids=link_ids, limit=len(link_ids), download_video=True)
            _record_b_fetch_done([task_id] if task_id else [], res)
            logger.info(
                "[采集链路][汇总] 回调自动拉取同事B完成: task_id=%s processed=%d fetched=%d failed=%d duration_ms=%d",
                task_id,
                res["processed"],
                res["fetched"],
                res["failed"],
                int((time.monotonic() - t0) * 1000),
            )
        except Exception:
            _record_b_fetch_done([task_id] if task_id else [], {"processed": len(link_ids), "fetched": 0, "failed": len(link_ids)})
            logger.exception("[采集链路][汇总] 回调自动拉取同事B异常: task_id=%s link_ids=%s", task_id, link_ids[:10])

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

    logger.info(
        "[采集链路][2/4 同事A回调] 收到: task_id=%s status=%s reason=%s total_refs=%d",
        task_id,
        status,
        reason or "-",
        len(raw_refs),
    )

    if status != "success":
        logger.warning("[采集链路][2/4 同事A回调] 返回非成功状态: task_id=%s status=%s reason=%s", task_id, status, reason or "-")
        _record_crawl_callback(
            task_id=task_id,
            status=status,
            reason=reason or f"豆包采集返回状态 {status}",
            total_references=len(raw_refs),
            saved_count=0,
            filtered_out_count=len(raw_refs),
            auto_fetch_triggered=False,
        )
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
    question_text = str(body.get("prompt") or body.get("question_text") or body.get("question") or "").strip()[:255]
    if not question_text:
        question_text = _SUB_TASK_TO_PROMPT.get(task_id, "")
    if not question_text and "__q_" in task_id:
        ws_tid = task_id.split("__q_", 1)[0]
        try:
            from app.core.storage.connection import _fetch_all as _db_fetch_all, _parse_json_field
            qrows = await asyncio.to_thread(
                _db_fetch_all,
                "SELECT question_text FROM geo_questions WHERE task_id = ?",
                (ws_tid,),
            )
            for qr in qrows:
                raw_q = qr.get("question_text")
                q_list = _parse_json_field(raw_q, []) if isinstance(raw_q, str) and raw_q.strip().startswith("[") else ([raw_q] if raw_q else [])
                for cand in q_list:
                    cand_text = str(cand or "").strip()
                    if cand_text and build_crawler_sub_task_id(ws_tid, cand_text) == task_id:
                        question_text = cand_text[:255]
                        break
                if question_text:
                    break
        except Exception:
            pass

    saved = await asyncio.to_thread(
        save_douyin_links,
        task_id=task_id,
        links=douyin_items,
        answer=answer_text,
        question_text=question_text,
    )
    auto_fetch_triggered = _schedule_auto_fetch_from_b([int(item["id"]) for item in saved], task_id=task_id)
    _record_crawl_callback(
        task_id=task_id,
        status=status,
        reason=reason,
        total_references=len(raw_refs),
        saved_count=len(saved),
        filtered_out_count=filtered_out,
        auto_fetch_triggered=auto_fetch_triggered,
    )
    if saved:
        logger.info(
            "[采集链路][2/4 同事A回调] 筛选完成: task_id=%s saved_douyin=%d filtered_out=%d auto_fetch=%s",
            task_id,
            len(saved),
            filtered_out,
            auto_fetch_triggered,
        )
    else:
        logger.warning(
            "[采集链路][2/4 同事A回调] 无有效抖音链接: task_id=%s total_refs=%d filtered_out=%d（本次豆包回答未引用抖音视频）",
            task_id,
            len(raw_refs),
            filtered_out,
        )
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
    include_failed: bool = False,
) -> dict[str, Any]:
    """从 geo_douyin_links 取待采集链接 → 调同事 B 拿元数据与 video_url → 下载 MP4 → 写回 geo_douyin_videos。"""
    endpoint = (config.CRAWLER_DOUYIN_STATS_URL or "").strip()
    api_key = (config.CRAWLER_DOUYIN_STATS_API_KEY or "").strip()
    if not endpoint or not api_key:
        raise ValueError("请先在 .env 中配置 CRAWLER_DOUYIN_STATS_URL 与 CRAWLER_DOUYIN_STATS_API_KEY")

    if link_ids:
        status_filter = "all"
    elif include_failed:
        status_filter = "unfinished"
    else:
        status_filter = "pending"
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

    concurrency = max(1, min(int(getattr(config, "CRAWLER_B_FETCH_CONCURRENCY", 4) or 4), 8))
    sem = asyncio.Semaphore(concurrency)
    batch_t0 = time.monotonic()
    logger.info(
        "[采集链路][3/4 批量并发拉取同事B] 开始: total_links=%d concurrency=%d download_video=%s",
        len(rows),
        concurrency,
        download_video,
    )

    async def _process_one(row: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        link_id = int(row["id"])
        row_tid = str(row["task_id"] or "")
        url = str(row["url"] or "").strip()
        async with sem:
            try:
                logger.info("[采集链路][3/4 拉取同事B] 开始: link_id=%d task_id=%s url=%s", link_id, row_tid, url)
                t_b = time.monotonic()
                stats = await asyncio.to_thread(
                    _call_with_retry_sync,
                    lambda u=url: _fetch_douyin_stats_sync(u, endpoint=endpoint, api_key=api_key),
                    max_attempts=CRAWLER_B_STATS_MAX_ATTEMPTS,
                    base_delay=2.0,
                    stage_label="3/4 拉取同事B",
                    context=f"link_id={link_id} task_id={row_tid}",
                )
                aweme_id = str(stats.get("aweme_id") or "").strip()
                video_url = str(stats.get("video_url") or "").strip()
                logger.info(
                    "[采集链路][3/4 拉取同事B] 成功: link_id=%d aweme_id=%s like=%s duration_ms=%s has_video_url=%s cost_ms=%d",
                    link_id,
                    aweme_id,
                    stats.get("like_count"),
                    stats.get("duration_ms"),
                    bool(video_url),
                    int((time.monotonic() - t_b) * 1000),
                )
                media_ref = ""
                if download_video:
                    logger.info("[采集链路][4/4 下载MP4] 开始: link_id=%d aweme_id=%s", link_id, aweme_id)
                    t_dl = time.monotonic()
                    media_ref = await asyncio.to_thread(
                        _call_with_retry_sync,
                        lambda vu=video_url, aid=aweme_id: _download_mp4_sync(
                            vu,
                            aweme_id=aid,
                            media_dir=config.CRAWLER_MEDIA_DIR,
                        ),
                        max_attempts=CRAWLER_B_MP4_MAX_ATTEMPTS,
                        base_delay=3.0,
                        stage_label="4/4 下载MP4",
                        context=f"link_id={link_id} aweme_id={aweme_id}",
                    )
                    mp4_path = config.CRAWLER_MEDIA_DIR / media_ref
                    size_mb = (mp4_path.stat().st_size / (1024 * 1024)) if mp4_path.exists() else 0.0
                    logger.info(
                        "[采集链路][4/4 下载MP4] 完成: link_id=%d aweme_id=%s media_ref=%s size_mb=%.2f cost_ms=%d",
                        link_id,
                        aweme_id,
                        media_ref,
                        size_mb,
                        int((time.monotonic() - t_dl) * 1000),
                    )
                saved_video = await asyncio.to_thread(
                    save_douyin_video,
                    link_id=link_id,
                    task_id=row_tid,
                    stats=stats,
                    media_ref=media_ref,
                    question_text=str(row.get("question_text") or ""),
                )
                await asyncio.to_thread(update_douyin_link_status, link_id, "fetched")
                return (
                    True,
                    row_tid,
                    {
                        "id": link_id,
                        "video_record_id": saved_video.get("id"),
                        "task_id": row_tid,
                        "url": url,
                        "aweme_id": aweme_id,
                        "media_ref": media_ref,
                        "status": "fetched",
                    },
                )
            except Exception as exc:
                err_msg = str(exc) or type(exc).__name__
                logger.warning(
                    "[采集链路][3/4-4/4] 失败已标记failed: link_id=%d task_id=%s err=%s",
                    link_id,
                    row_tid,
                    err_msg[:240],
                )
                await asyncio.to_thread(update_douyin_link_status, link_id, "failed")
                return (
                    False,
                    row_tid,
                    {
                        "id": link_id,
                        "task_id": row_tid,
                        "url": url,
                        "status": "failed",
                        "error": err_msg,
                    },
                )

    outcomes = await asyncio.gather(*[_process_one(row) for row in rows])
    fetched_cnt = sum(1 for ok, _, _ in outcomes if ok)
    failed_cnt = len(outcomes) - fetched_cnt
    touched_task_ids = {tid for _, tid, _ in outcomes if tid}
    results = [item for _, _, item in outcomes]

    logger.info(
        "[采集链路][3/4 批量并发拉取同事B] 完成: processed=%d fetched=%d failed=%d concurrency=%d cost_ms=%d",
        len(rows),
        fetched_cnt,
        failed_cnt,
        concurrency,
        int((time.monotonic() - batch_t0) * 1000),
    )
    summary = {
        "processed": len(rows),
        "fetched": fetched_cnt,
        "failed": failed_cnt,
        "concurrency": concurrency,
        "media_dir": str(config.CRAWLER_MEDIA_DIR),
        "items": results,
    }
    _record_b_fetch_done(list(touched_task_ids), summary)
    return summary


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
    include_failed = bool(body.get("include_failed", True))

    try:
        res = await fetch_douyin_links_from_b_async(
            task_id=task_id,
            link_ids=link_ids,
            limit=limit,
            download_video=download_video,
            include_failed=include_failed,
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


def _build_crawler_status_payload(ws_key: str) -> dict[str, Any]:
    """汇总当前任务最近一次采集批次的阶段状态。"""
    job = _CRAWL_JOB_STATES.get(ws_key)
    if not job:
        return {
            "workspace_task_id": ws_key,
            "batch_id": "",
            "stage": "idle",
            "message": "",
            "elapsed_sec": 0,
            "timeout_sec": CRAWLER_CALLBACK_TIMEOUT_SEC,
            "counts": {},
            "sub_tasks": [],
        }

    now_ts = time.time()
    elapsed_sec = max(0, int(now_ts - float(job.get("submitted_at") or now_ts)))
    timeout_sec = int(job.get("timeout_sec") or CRAWLER_CALLBACK_TIMEOUT_SEC)
    sub_list = list(job.get("sub_tasks", {}).values())
    total = len(sub_list)
    waiting_a = sum(1 for s in sub_list if s.get("stage") == "submitted")
    empty_a = sum(1 for s in sub_list if s.get("stage") == "callback_empty")
    failed_a = sum(1 for s in sub_list if s.get("stage") == "callback_failed")
    fetching_b = sum(1 for s in sub_list if s.get("stage") == "fetching_b")
    done_cnt = sum(1 for s in sub_list if s.get("stage") in ("completed", "partial"))
    failed_b = sum(1 for s in sub_list if s.get("stage") == "failed")
    total_refs = sum(int(s.get("total_references") or 0) for s in sub_list)
    total_saved = sum(int(s.get("saved_count") or 0) for s in sub_list)

    if fetching_b > 0 or job.get("b_fetching"):
        overall = "fetching_b"
        message = f"已筛选出 {total_saved} 条抖音视频链接，正在获取视频数据与素材…"
    elif waiting_a > 0:
        if elapsed_sec >= timeout_sec:
            overall = "timed_out"
            message = f"已等待 {elapsed_sec} 秒（超过 {timeout_sec // 60} 分钟）暂未收到采集结果，请稍后点击「刷新结果」或重新采集"
        else:
            overall = "waiting_callback"
            message = f"采集任务已提交，正在等待豆包检索结果返回，已等待 {elapsed_sec} 秒（预计 2 分钟内）…"
    elif done_cnt > 0:
        overall = "completed" if failed_b == 0 and failed_a == 0 else "partial"
        message = f"本批视频采集已完成（成功 {done_cnt} 组）"
    elif empty_a > 0 and failed_a == 0:
        overall = "callback_empty"
        message = f"豆包检索已完成（共返回 {total_refs} 条参考链接），但本次回答未引用抖音视频，可调整提问词后重新采集"
    elif failed_a > 0:
        reasons = [s.get("reason") for s in sub_list if s.get("reason")]
        overall = "callback_failed"
        message = f"豆包采集返回异常：{reasons[0] if reasons else '未知原因'}"
    elif failed_b > 0:
        overall = "failed"
        message = "部分视频数据或素材获取失败，可点击「重试未完成项」"
    else:
        overall = "idle"
        message = ""

    return {
        "workspace_task_id": ws_key,
        "batch_id": job.get("batch_id", ""),
        "stage": overall,
        "message": message,
        "elapsed_sec": elapsed_sec,
        "timeout_sec": timeout_sec,
        "counts": {
            "total": total,
            "waiting_a": waiting_a,
            "empty_a": empty_a,
            "failed_a": failed_a,
            "fetching_b": fetching_b,
            "done": done_cnt,
            "failed_b": failed_b,
            "total_references": total_refs,
            "saved_douyin": total_saved,
        },
        "sub_tasks": sub_list,
    }


@router.get("/api/crawler/results")
async def api_get_crawler_results(
    request: Request,
    task_id: str = Query(default=""),
    link_status: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    """统一查询接口：一次返回采集批次阶段状态、已回调抖音链接列表与同事 B 视频详情列表。"""
    auth_err = _verify_crawler_api_key(request)
    if auth_err is not None:
        return auth_err

    clean_status = (link_status or "all").strip().lower()
    if clean_status not in ("all", "unfinished") and clean_status not in ALLOWED_DOUYIN_LINK_STATUSES:
        return json_resp(
            {
                "ok": False,
                "error": f"link_status 仅支持 {' / '.join(ALLOWED_DOUYIN_LINK_STATUSES)} / unfinished / all",
                "code": "invalid_status",
            },
            400,
        )

    filter_tid = task_id.strip() or None
    ws_key = extract_task_id(request, task_id)
    status_info = _build_crawler_status_payload(ws_key)

    (links, links_total), (videos, videos_total) = await asyncio.gather(
        asyncio.to_thread(
            list_douyin_links,
            task_id=filter_tid,
            status=clean_status,
            limit=limit,
            offset=offset,
        ),
        asyncio.to_thread(
            list_douyin_videos,
            task_id=filter_tid,
            limit=limit,
            offset=offset,
        ),
    )
    return json_resp(
        {
            "ok": True,
            "workspace_task_id": ws_key,
            "status": status_info,
            "links": links,
            "links_total": links_total,
            "videos": videos,
            "videos_total": videos_total,
            "limit": limit,
            "offset": offset,
        }
    )
