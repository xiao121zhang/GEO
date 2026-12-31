"""FastAPI 服务入口、请求上下文与前端静态页面托管。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import hashlib
import logging
import re
import sys
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

import config
from app.api import auth, crawler, diagnosis, questions, rule_analysis, rules, scripts
from app.rule_analysis.pipeline import reconcile_stale_rule_analysis_runs, shutdown_rule_analysis_tasks
from app.api.common import Timer, Unauthorized, json_resp, logger, unauthorized_response
from app.api.common import _resolve_history_scope as _resolve_history_scope
from app.api.diagnosis import _parse_video_duration as _parse_video_duration
from app.api.diagnosis import _read_upload_limited as _read_upload_limited
from app.api.auth import api_auth_action as api_auth_action
from app.api.scripts import _handle_generate_scripts as _handle_generate_scripts
from app.core.runtime import reset_request_id, set_request_id, setup_runtime, track_event
from app.core.storage import get_store_summary, init_db


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    if not logging.getLogger().handlers:
        setup_runtime()
    if config.UVICORN_WORKERS > 1:
        logger.warning(
            "当前以多进程模式运行 (UVICORN_WORKERS=%d)：模型熔断与 Singleflight 去重为单进程作用域",
            config.UVICORN_WORKERS,
        )
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(
        max_workers=config.ASYNC_THREAD_POOL_SIZE,
        thread_name_prefix="geo-worker",
    )
    loop.set_default_executor(executor)
    try:
        await asyncio.to_thread(reconcile_stale_rule_analysis_runs)
    except Exception:
        logger.exception("启动时核对超时规则分析任务失败")
    try:
        yield
    finally:
        await shutdown_rule_analysis_tasks()
        executor.shutdown(wait=False)


fastapi_app = FastAPI(title="GEO 视频分析", docs_url="/docs", redoc_url=None, lifespan=_lifespan)
fastapi_app.add_exception_handler(Unauthorized, unauthorized_response)

# 部分 FastAPI 版本保留嵌套路由，顶层 routes 不一定包含具体 API 路径。
_registered_paths = {r.path for r in fastapi_app.routes if hasattr(r, "path")}
for router in (auth.router, crawler.router, questions.router, rules.router, rule_analysis.router, scripts.router, diagnosis.router):
    fastapi_app.include_router(router)
    _registered_paths.update(r.path for r in router.routes if hasattr(r, "path"))


@fastapi_app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    incoming_id = (request.headers.get("X-Request-Id") or "").strip()
    req_id = incoming_id[:32] if incoming_id else uuid.uuid4().hex[:8]
    token = set_request_id(req_id)
    timer = Timer()
    # 仅记录注册路径，避免任意路径、查询参数或请求体进入日志。
    path = request.scope["path"]
    route = path if path in _registered_paths else "other"
    is_quiet_route = route == "other" or (request.method == "GET" and route == "/api/crawler/results")
    try:
        logger.log(
            logging.DEBUG if is_quiet_route else logging.INFO,
            "HTTP 请求开始: method=%s route=%s", request.method, route,
        )
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        if request.url.path == "/" or request.url.path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        elapsed_ms = timer.elapsed_ms()
        if response.status_code >= 500:
            level = logging.ERROR
        elif response.status_code >= 400:
            level = logging.WARNING
        elif is_quiet_route:
            level = logging.DEBUG
        else:
            level = logging.INFO
        logger.log(
            level, "HTTP 请求结束: method=%s route=%s status=%d duration_ms=%d",
            request.method, route, response.status_code, elapsed_ms,
        )
        return response
    except Exception as exc:
        elapsed_ms = timer.elapsed_ms()
        logger.exception('HTTP 未捕获异常: "%s %s" (%dms)', request.method, route, elapsed_ms)
        track_event(
            "http_unhandled_error", status="error", duration_ms=elapsed_ms,
            method=request.method, path=route, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, 500)
    finally:
        reset_request_id(token)


_ASSET_REF_RE = re.compile(r'((?:src|href)=["\'])((?:js/|css/)?[^"\'?]+\.(?:js|css))(?:\?v=[^"\']*)?(["\'])')


def _compute_frontend_asset_version() -> str:
    """根据前端静态文件 mtime 与字节大小自动生成 8 位短版本号，免去手动改 ?v=...。"""
    if not config.FRONTEND_DIR.exists():
        return "dev"
    h = hashlib.sha256()
    files = sorted(
        p for p in config.FRONTEND_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in (".html", ".js", ".css")
    )
    for p in files:
        try:
            st = p.stat()
            rel = p.relative_to(config.FRONTEND_DIR).as_posix()
            h.update(f"{rel}:{st.st_size}:{int(st.st_mtime)}|".encode("utf-8"))
        except OSError:
            continue
    return h.hexdigest()[:8] or "dev"


def _render_versioned_index_html() -> str:
    index_path = config.FRONTEND_DIR / "index.html"
    raw = index_path.read_text(encoding="utf-8")
    ver = _compute_frontend_asset_version()
    return _ASSET_REF_RE.sub(rf"\1\2?v={ver}\3", raw)


@fastapi_app.get("/", include_in_schema=False)
@fastapi_app.get("/index.html", include_in_schema=False)
async def serve_frontend_index():
    """托管首页并由服务端自动注入静态资源版本号。"""
    index_path = config.FRONTEND_DIR / "index.html"
    if not index_path.exists():
        return json_resp({"ok": False, "error": "未找到前端页面 index.html"}, 404)
    return HTMLResponse(content=_render_versioned_index_html())


# 静态前端页面挂载在最后，确保所有 /api/* 与首页路由优先匹配
if config.FRONTEND_DIR.exists():
    fastapi_app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")


def run() -> None:
    setup_runtime()
    init_db()

    if not config.FRONTEND_DIR.exists():
        logger.error("未找到前端目录: %s", config.FRONTEND_DIR)
        sys.exit(1)

    url = f"http://{config.APP_HOST}:{config.APP_PORT}"
    logger.info("GEO 视频分析异步服务已启动 (FastAPI + Uvicorn): %s", url)
    logger.info("接口文档: %s/docs", url)
    logger.info(
        "并发限流配置: LLM_MAX_CONCURRENCY=%d | DOC_PARSE_CONCURRENCY=%d | "
        "THREAD_POOL=%d | WORKERS=%d | LIMIT_CONCURRENCY=%d",
        config.LLM_MAX_CONCURRENCY,
        config.DOC_PARSE_CONCURRENCY,
        config.ASYNC_THREAD_POOL_SIZE,
        config.UVICORN_WORKERS,
        config.UVICORN_LIMIT_CONCURRENCY,
    )
    logger.info(
        "接口列表: GET /api/auth | POST /api/auth/{login,register,logout} | GET /api/bootstrap | "
        "POST,DELETE /api/rules | GET,PUT,DELETE /api/scripts | POST /api/scripts/{generate,export} | "
        "POST /api/references/parse | GET,POST /api/diagnosis/script | GET,POST /api/diagnosis/video"
    )
    logger.info("数据库存储: %s", get_store_summary())
    active_log_dir = config.get_active_log_dir()
    logger.info(
        "日志文件: %s (错误日志: %s | 数据埋点: %s)",
        active_log_dir / "app.log",
        active_log_dir / "error.log",
        active_log_dir / "events.jsonl",
    )
    logger.info("按 Ctrl+C 停止服务")

    uvicorn_kwargs = {
        "host": config.APP_HOST,
        "port": config.APP_PORT,
        "log_config": None,
        "access_log": False,
        "limit_concurrency": config.UVICORN_LIMIT_CONCURRENCY,
        "backlog": 2048,
    }
    if config.UVICORN_WORKERS > 1:
        uvicorn.run("app.server:fastapi_app", workers=config.UVICORN_WORKERS, **uvicorn_kwargs)
    else:
        uvicorn.run(fastapi_app, **uvicorn_kwargs)
