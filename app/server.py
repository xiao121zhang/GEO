"""FastAPI + Uvicorn 异步并发 Web 服务，对外提供认证、规则、脚本生成与诊断接口，并托管 geo-app 前端静态页面：
1. GET/POST /api/auth — 校验当前登录态 / 统一认证动作（action: login | register | logout）
2. GET  /api/bootstrap — 健康状态 + 当前用户 + 当前已上传规则文件列表
3. POST/DELETE /api/rules — 上传并编译规则文件 / 按 name 删除或清空全部规则文件
4. GET/POST/PUT/DELETE /api/scripts — 历史查询 / 预解析参考资料、异步并发生成脚本或导出 Word / 覆盖保存 / 删除
5. GET/POST /api/diagnosis/script — 脚本诊断历史查询 / 结构化脚本诊断
6. GET/POST /api/diagnosis/video — 视频诊断历史查询 / 完整双轨或抽帧视频诊断
7. POST /api/diagnosis/shooting-sheet — 基于定稿脚本与规则生成拍摄执行清单
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import quote
import uuid

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile as StarletteUploadFile
import uvicorn

import config
from app.core.auth import (
    create_access_token,
    hash_password,
    validate_password,
    validate_username,
    verify_access_token,
    verify_password,
)
from app.diagnosis.diagnoser import diagnose_script_async, diagnose_video_async, generate_shooting_sheet_async
from app.questions.recommender import QuestionRecommendationError, recommend_questions_async, sync_questions_async
from app.documents.rule_compiler import compile_rules_async, summarize_compiled_rules
from app.documents.doc_parser import extract_document_text, parse_rules_from_document
from app.documents.reference_compiler import schedule_reference_prewarm
from app.core.runtime import (
    get_doc_semaphore,
    get_video_semaphore,
    get_request_id,
    log_ref,
    reset_request_id,
    set_request_id,
    setup_runtime,
    track_event,
)
from app.scripts.generator import build_script_docx_bytes, generate_scripts_async
from app.core.storage import (
    clear_custom_rules,
    create_user,
    delete_rules_by_file,
    delete_script_history,
    get_store_summary,
    get_user_by_id,
    get_user_by_username,
    init_db,
    list_rule_files,
    list_script_diagnosis,
    list_script_history,
    list_video_diagnosis,
    save_rule_document,
    update_script_history,
)
from app.core.task_scope import MAX_TASK_ID_LENGTH, normalize_task_id

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_VIDEO_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB
_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MB 分块读取上限
_QUESTION_ERROR_STATUS = {
    "INVALID_REQUEST": 400,
    "QUESTION_MODEL_ERROR": 502,
    "QUESTION_OUTPUT_INVALID": 502,
    "QUESTION_SAVE_FAILED": 500,
}

logger = logging.getLogger(__name__)


def _get_health_status() -> dict:
    return {
        "status": "ok",
        "service": "geo-video-analysis",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def _read_json_object(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("JSON 请求体必须是对象")
    return body


def _parse_extra_rules(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def _resolve_history_scope(user: dict, scope: str, *, default: str = "mine") -> tuple[str | None, str]:
    """统一归一化历史查询 scope（管理员支持 all/mine，普通用户固定 mine）。"""
    norm = (scope or default).strip().lower()
    if norm not in ("all", "mine"):
        norm = default
    if user.get("role") == "admin" and norm == "all":
        return None, "all"
    return user["username"], "mine"


def _parse_video_duration(raw, default: float = 60.0) -> float:
    """安全解析视频时长（秒），拒绝非数字、布尔值、NaN/Inf 与非正数，统一抛出 ValueError 返回 400。"""
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError("视频时长 duration 必须是大于 0 的有效数字")
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return default
        raw = cleaned
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("视频时长 duration 必须是大于 0 的有效数字") from exc
    if not math.isfinite(val) or val <= 0:
        raise ValueError("视频时长 duration 必须是大于 0 的有限数字")
    return val


async def _read_upload_limited(upload: StarletteUploadFile, max_bytes: int, limit_label: str) -> bytes:
    """按 1MB 分块流式读取上传文件，超限立即中止，避免超大文件先整块占满内存。"""
    buf = bytearray()
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        if len(buf) + len(chunk) > max_bytes:
            raise ValueError(f"上传的文件超过 {limit_label} 限制")
        buf.extend(chunk)
    return bytes(buf)


async def _stream_upload_to_tempfile(
    upload: StarletteUploadFile,
    max_bytes: int,
    limit_label: str,
    suffix: str = ".mp4",
) -> Path:
    """按 1MB 分块将大视频流式写入临时文件并校验大小上限，避免 200MB 视频常驻内存。"""
    safe_suffix = suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", suffix or "") else ".mp4"
    fd, tmp_name = tempfile.mkstemp(prefix="geo_upload_", suffix=safe_suffix)
    tmp_path = Path(tmp_name)
    total = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            while True:
                chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"上传的文件超过 {limit_label} 限制")
                await asyncio.to_thread(fh.write, chunk)
        return tmp_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    if not logging.getLogger().handlers:
        setup_runtime()
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(
        max_workers=config.ASYNC_THREAD_POOL_SIZE,
        thread_name_prefix="geo-worker",
    )
    loop.set_default_executor(executor)
    try:
        yield
    finally:
        executor.shutdown(wait=False)


fastapi_app = FastAPI(title="GEO 视频分析", docs_url="/docs", redoc_url=None, lifespan=_lifespan)


def _json_resp(payload: dict, status_code: int = 200) -> JSONResponse:
    req_id = get_request_id()
    body = dict(payload)
    body.setdefault("request_id", req_id)
    return JSONResponse(content=body, status_code=status_code, headers={"X-Request-Id": req_id})


@fastapi_app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    incoming_id = (request.headers.get("X-Request-Id") or "").strip()
    req_id = incoming_id[:32] if incoming_id else uuid.uuid4().hex[:8]
    token = set_request_id(req_id)
    started = time.perf_counter()
    # 只记应用注册的路由，不把查询参数、任意路径或请求体写入日志；静态资源(route=other)正常请求下沉 DEBUG。
    route = next((r.path for r in fastapi_app.routes if getattr(r, "path", None) == request.scope["path"]), "other")
    is_static_or_other = route == "other"
    try:
        logger.log(
            logging.DEBUG if is_static_or_other else logging.INFO,
            "HTTP 请求开始: method=%s route=%s",
            request.method,
            route,
        )
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        if request.url.path == "/" or request.url.path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 500:
            level = logging.ERROR
        elif response.status_code >= 400:
            level = logging.WARNING
        elif is_static_or_other:
            level = logging.DEBUG
        else:
            level = logging.INFO
        logger.log(
            level, "HTTP 请求结束: method=%s route=%s status=%d duration_ms=%d",
            request.method, route, response.status_code, elapsed_ms,
        )
        return response
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.exception(
            'HTTP 未捕获异常: "%s %s" (%dms)',
            request.method,
            route,
            elapsed_ms,
        )
        track_event(
            "http_unhandled_error",
            status="error",
            duration_ms=elapsed_ms,
            method=request.method,
            path=route,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, status_code=500)
    finally:
        reset_request_id(token)


def _extract_task_id(request: Request, explicit: str = "") -> str:
    task_id = (
        explicit.strip()
        or request.headers.get("X-Task-Id", "").strip()
        or request.query_params.get("task_id", "").strip()
    )
    return normalize_task_id(task_id)


def _public_user(user: dict) -> dict:
    return {
        "id": int(user["id"]),
        "username": str(user["username"]),
        "role": str(user.get("role") or "user"),
    }


async def _get_current_user(request: Request) -> dict | None:
    auth_header = (request.headers.get("Authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        return None
    token = auth_header[7:].strip()
    payload = verify_access_token(token)
    if not payload:
        return None
    user = await asyncio.to_thread(get_user_by_id, int(payload["sub"]))
    if not user or not user.get("is_active", True):
        return None
    return _public_user(user)


def _unauthorized_resp(msg: str = "请先登录账号") -> JSONResponse:
    return _json_resp({"ok": False, "error": msg, "code": "UNAUTHORIZED"}, status_code=401)


@fastapi_app.get("/api/auth")
async def api_auth_me(request: Request):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp("登录状态已失效，请重新登录")
    return _json_resp({"ok": True, "user": user})


@fastapi_app.post("/api/auth")
async def api_auth_action(request: Request):
    """统一认证入口：通过 JSON 字段 action 分发 login / register / logout。"""
    started = time.perf_counter()
    try:
        body = await _read_json_object(request)
        action = str(body.get("action") or "login").strip().lower()
    except (ValueError, json.JSONDecodeError) as exc:
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)

    if action in ("login", "logout", "register"):
        logger.info("认证请求开始: action=%s", action)
    if action == "logout":
        user = await _get_current_user(request)
        if user:
            logger.info("用户退出: user_id=%d", user["id"])
            track_event("auth_logout", status="ok", user_id=user["id"])
        return _json_resp({"ok": True})

    if action == "register":
        try:
            username = validate_username(str(body.get("username") or ""))
            password = validate_password(str(body.get("password") or ""))
            confirm = body.get("confirm_password")
            if confirm is not None and str(confirm) != password:
                raise ValueError("两次输入的密码不一致")
            pwd_hash = await asyncio.to_thread(hash_password, password)
            user = await asyncio.to_thread(create_user, username, pwd_hash, "user")
            token = create_access_token(user)
        except ValueError as exc:
            track_event(
                "auth_register",
                status="invalid",
                duration_ms=int((time.perf_counter() - started) * 1000),
                error_type=type(exc).__name__,
            )
            return _json_resp({"ok": False, "error": str(exc)}, status_code=400)

        pub = _public_user(user)
        logger.info("新用户注册成功: user_id=%d", pub["id"])
        track_event(
            "auth_register",
            status="ok",
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=pub["id"],
        )
        return _json_resp({"ok": True, "token": token, "user": pub})

    if action == "login":
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        if not username or not password:
            return _json_resp({"ok": False, "error": "请输入用户名和密码"}, status_code=400)
        user = await asyncio.to_thread(get_user_by_username, username)
        if not user or not verify_password(password, user["password_hash"]):
            track_event(
                "auth_login",
                status="failed",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            return _json_resp({"ok": False, "error": "用户名或密码错误"}, status_code=401)
        if not user.get("is_active", True):
            return _json_resp({"ok": False, "error": "该账号已被禁用"}, status_code=403)
        token = create_access_token(user)
        pub = _public_user(user)
        logger.info("用户登录成功: user_id=%d role=%s", pub["id"], pub["role"])
        track_event(
            "auth_login",
            status="ok",
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=pub["id"],
            role=pub["role"],
        )
        return _json_resp({"ok": True, "token": token, "user": pub})

    return _json_resp(
        {"ok": False, "error": f"不支持的认证 action：{action}，可选值：login / register / logout"},
        status_code=400,
    )


@fastapi_app.get("/api/bootstrap")
async def api_bootstrap(request: Request):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    health = _get_health_status()
    files = await asyncio.to_thread(list_rule_files, task_id, "rule", user["username"])
    track_event(
        "page_bootstrap",
        status="ok",
        task_id=task_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
        user_id=user["id"],
        rule_files_count=len(files),
    )
    return _json_resp(
        {
            "ok": True,
            **health,
            "user": user,
            "task_id": task_id,
            "files": files,
        }
    )


async def _parse_question_request_body(request: Request) -> tuple[dict, str]:
    """统一解析提问词接口 JSON 请求体与 task_id 校验。"""
    try:
        body = await _read_json_object(request)
    except ValueError as exc:
        raise QuestionRecommendationError("INVALID_REQUEST", "请求体必须是有效的 JSON 对象") from exc
    explicit_task_id = body.get("task_id", "")
    if not isinstance(explicit_task_id, str) or len(explicit_task_id.strip()) > MAX_TASK_ID_LENGTH:
        raise QuestionRecommendationError("INVALID_REQUEST", f"任务 ID 必须是 {MAX_TASK_ID_LENGTH} 字以内的文本")
    return body, _extract_task_id(request, explicit_task_id)


@fastapi_app.post("/api/questions/recommend")
async def api_recommend_questions(request: Request) -> JSONResponse:
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    try:
        body, task_id = await _parse_question_request_body(request)
        result = await recommend_questions_async(
            user_id=user["username"],
            task_id=task_id,
            task_name=body.get("task_name", ""),
            category=body.get("category", ""),
            brand=body.get("brand", ""),
            product=body.get("product", ""),
            question_type=body.get("question_type"),
            count=body.get("count"),
            replace=body.get("replace", False),
        )
    except QuestionRecommendationError as exc:
        status_code = _QUESTION_ERROR_STATUS.get(exc.code, 500)
        logger.log(
            logging.WARNING if status_code == 400 else logging.ERROR,
            "提问词推荐失败: code=%s cause=%s",
            exc.code,
            type(exc.__cause__ or exc).__name__,
        )
        track_event(
            "question_recommend",
            status="invalid" if status_code == 400 else "error",
            task_id=log_ref(task_id),
            user_id=user["id"],
            error_code=exc.code,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return _json_resp({"ok": False, "error": str(exc), "code": exc.code}, status_code=status_code)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    count = len(result["questions"])
    logger.info("提问词推荐完成: count=%d saved_count=%d duration_ms=%d", count, result["saved_count"], elapsed_ms)
    track_event(
        "question_recommend",
        status="ok",
        task_id=log_ref(task_id),
        user_id=user["id"],
        duration_ms=elapsed_ms,
        has_brand=result["has_brand"],
        question_type=result["question_type"],
        count=count,
        saved_count=result["saved_count"],
    )
    return _json_resp({"ok": True, **result})


@fastapi_app.put("/api/questions")
async def api_sync_questions(request: Request) -> JSONResponse:
    """同步当前任务的提问词清单到数据库（手动上传新增、编辑、删除统一走此接口）。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    try:
        body, task_id = await _parse_question_request_body(request)
        result = await sync_questions_async(
            user_id=user["username"],
            task_id=task_id,
            task_name=body.get("task_name", ""),
            category=body.get("category", ""),
            brand=body.get("brand", ""),
            product=body.get("product", ""),
            questions=body.get("questions"),
        )
    except QuestionRecommendationError as exc:
        status_code = _QUESTION_ERROR_STATUS.get(exc.code, 500)
        logger.log(
            logging.WARNING if status_code == 400 else logging.ERROR,
            "提问词同步失败: code=%s cause=%s",
            exc.code,
            type(exc.__cause__ or exc).__name__,
        )
        track_event(
            "question_sync",
            status="invalid" if status_code == 400 else "error",
            task_id=log_ref(task_id),
            user_id=user["id"],
            error_code=exc.code,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return _json_resp({"ok": False, "error": str(exc), "code": exc.code}, status_code=status_code)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info("提问词同步完成: count=%d duration_ms=%d", result["count"], elapsed_ms)
    track_event(
        "question_sync",
        status="ok",
        task_id=log_ref(task_id),
        user_id=user["id"],
        duration_ms=elapsed_ms,
        count=result["count"],
    )
    return _json_resp({"ok": True, **result})


@fastapi_app.post("/api/rules")
async def api_upload_rules(request: Request):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    form = None
    file_ext = ""
    file_bytes = 0
    try:
        form = await request.form()
        if form.get("task_id") and not isinstance(form.get("task_id"), StarletteUploadFile):
            task_id = normalize_task_id(str(form.get("task_id")))
        upload = form.get("rules_file")
        if not isinstance(upload, StarletteUploadFile):
            for val in form.values():
                if isinstance(val, StarletteUploadFile):
                    upload = val
                    break
        if not isinstance(upload, StarletteUploadFile) or not upload.filename:
            raise ValueError("缺少上传文件字段：rules_file")

        file_ext = Path(upload.filename).suffix.lower()
        content = await upload.read()
        file_bytes = len(content)
        if not content or file_bytes > MAX_UPLOAD_BYTES:
            raise ValueError("上传文件为空或超过 20MB 限制")

        async with get_doc_semaphore():
            logger.info("规则上传开始: task=%s bytes=%d", task_id, file_bytes)
            parsed = await asyncio.to_thread(parse_rules_from_document, upload.filename, content)
        compiled = await compile_rules_async(
            parsed["markdown_text"],
            filename=parsed["filename"],
            source_truncated=bool(parsed["truncated"]),
        )
        res = await asyncio.to_thread(
            save_rule_document,
            parsed["filename"],
            parsed["markdown_text"],
            task_id,
            "rule",
            user["username"],
            compiled,
        )
    except ValueError as exc:
        logger.warning("上传规则文件校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "rule_upload",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            file_ext=file_ext,
            file_bytes=file_bytes,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("上传规则文件处理异常 (task=%s)", task_id)
        track_event(
            "rule_upload",
            status="error",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            file_ext=file_ext,
            file_bytes=file_bytes,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "解析或保存规则文件失败，请查看 logs/error.log"}, status_code=500)
    finally:
        if form is not None:
            await form.close()

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    compiled_summary = summarize_compiled_rules(compiled)
    logger.info(
        "已从文件解析并保存规则文档: task=%s md_chars=%d compile_status=%s compiled_rules=%d",
        task_id,
        len(parsed["markdown_text"]),
        compiled_summary["status"],
        compiled_summary["total"],
    )
    track_event(
        "rule_upload",
        status="partial" if compiled_summary["status"] in ("partial", "failed") else "ok",
        task_id=task_id,
        duration_ms=elapsed_ms,
        file_ext=file_ext,
        file_bytes=file_bytes,
        md_chars=len(parsed["markdown_text"]),
        compile_status=compiled_summary["status"],
        compiled_rules=compiled_summary["total"],
        truncated=bool(parsed["truncated"]),
    )
    return _json_resp(
        {
            "ok": True,
            "task_id": task_id,
            "filename": parsed["filename"],
            "compile_status": compiled_summary["status"],
            "compile_error": compiled_summary["error"],
            "files": res["files"],
        }
    )


@fastapi_app.delete("/api/rules")
async def api_delete_rules(request: Request, name: str = Query(default="")):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    filename = (name or "").strip()
    if filename:
        deleted = await asyncio.to_thread(delete_rules_by_file, filename, task_id, "rule", user["username"])
        logger.info("规则删除完成: user_id=%d task=%s deleted=%d", user["id"], task_id, deleted)
    else:
        deleted = await asyncio.to_thread(clear_custom_rules, task_id, "rule", user["username"])
        logger.info("已清空持久化规则文件: user_id=%d task=%s count=%d", user["id"], task_id, deleted)
    files = await asyncio.to_thread(list_rule_files, task_id, "rule", user["username"])
    track_event(
        "rule_delete",
        status="ok",
        task_id=task_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
        user_id=user["id"],
        scope="single" if filename else "all",
        deleted_count=deleted,
        remaining_files=len(files),
    )
    return _json_resp({"ok": True, "task_id": task_id, "deleted": deleted, "files": files})


@fastapi_app.get("/api/scripts")
async def api_list_scripts(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    task_id: str = Query(default=""),
    scope: str = Query(default="all"),
):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="all")
    history = await asyncio.to_thread(list_script_history, limit, task_id or None, query_uid)
    track_event(
        "script_history_view",
        status="ok",
        task_id=_extract_task_id(request, task_id),
        duration_ms=int((time.perf_counter() - started) * 1000),
        user_id=user["id"],
        scope=resolved_scope,
        limit=limit,
        filtered_by_task=bool(task_id),
        returned_count=len(history),
    )
    return _json_resp({"ok": True, "history": history, "scope": resolved_scope})


async def _handle_json_script_action(request: Request, user: dict) -> Response:
    """处理 JSON 动作：export_docx（导出 Word 文档）。"""
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    text_chars = 0
    try:
        body = await _read_json_object(request)
        action = str(body.get("action") or "").strip().lower()
        task_id = _extract_task_id(request, str(body.get("task_id") or ""))
        if action != "export_docx":
            raise ValueError(f"不支持的 action：{action or '(空)'}，目前仅支持 export_docx")
        text = str(body.get("text") or body.get("content") or "").strip()
        if not text:
            raise ValueError("脚本内容为空，无法导出 Word 文档")
        text_chars = len(text)
        filename = str(body.get("filename") or "脚本.docx").strip() or "脚本.docx"
        if not filename.lower().endswith(".docx"):
            filename += ".docx"
        title = str(body.get("title") or "").strip()
        logger.info("脚本导出开始: task=%s chars=%d", task_id, text_chars)
        docx_bytes = await asyncio.to_thread(build_script_docx_bytes, text, title)
    except (ValueError, json.JSONDecodeError) as exc:
        track_event(
            "script_export_docx",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            text_chars=text_chars,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("导出 Word 文档失败: task=%s chars=%d", task_id, text_chars)
        track_event(
            "script_export_docx",
            status="error",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            text_chars=text_chars,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "导出 Word 文档失败，请查看 logs/error.log"}, status_code=500)

    track_event(
        "script_export_docx",
        status="ok",
        task_id=task_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
        text_chars=text_chars,
        docx_bytes=len(docx_bytes),
    )
    encoded_name = quote(filename)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"script.docx\"; filename*=UTF-8''{encoded_name}",
            "X-Request-Id": get_request_id(),
        },
    )


async def _handle_generate_scripts(request: Request, content_type: str, user: dict) -> JSONResponse:
    """处理 FormData：异步并发生成脚本并持久化。"""
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    if "multipart/form-data" not in content_type:
        track_event(
            "script_generate",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            error_type="InvalidContentType",
        )
        return _json_resp(
            {"ok": False, "error": "请求格式必须为 multipart/form-data 或 application/json"},
            status_code=400,
        )

    form = None
    ref_ext = ""
    operation = "script_generate"
    try:
        form = await request.form()
        fields: dict[str, str] = {}
        files: dict[str, dict] = {}
        for key, val in form.multi_items():
            if isinstance(val, StarletteUploadFile):
                if val.filename:
                    data = await val.read()
                    if len(data) > MAX_UPLOAD_BYTES:
                        raise ValueError("上传的参考资料超过 20MB 限制")
                    if key == "reference_file":
                        ref_ext = Path(val.filename).suffix.lower()
                    files[key] = {
                        "filename": val.filename,
                        "content_type": val.content_type or "application/octet-stream",
                        "content": data,
                    }
            else:
                fields[key] = str(val)

        task_id = _extract_task_id(request, fields.get("task_id", ""))
        form_action = (fields.get("action") or "").strip().lower()

        # 动作分发：仅解析参考资料文件并回显文本
        if form_action == "parse_reference":
            operation = "reference_parse"
            ref_file = files.get("reference_file")
            if not ref_file:
                for val in files.values():
                    ref_file = val
                    break
            if not ref_file:
                raise ValueError("缺少上传文件字段：reference_file")
            async with get_doc_semaphore():
                parsed_doc = await asyncio.to_thread(
                    extract_document_text, ref_file["filename"], ref_file["content"]
                )
            await asyncio.to_thread(
                save_rule_document,
                parsed_doc["filename"],
                parsed_doc["text"],
                task_id,
                "reference",
                user["username"],
            )
            # 后台异步预热参考资料提纯缓存（不阻塞前端回显）
            schedule_reference_prewarm(parsed_doc["text"])
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.info(
                "参考文档预解析完成 (%dms): user_id=%d task=%s ext=%s chars=%d truncated=%s",
                elapsed_ms,
                user["id"],
                task_id,
                parsed_doc["ext"],
                parsed_doc["char_count"],
                parsed_doc["truncated"],
            )
            track_event(
                "reference_parse",
                status="ok",
                task_id=task_id,
                duration_ms=elapsed_ms,
                user_id=user["id"],
                file_ext=parsed_doc["ext"],
                chars=parsed_doc["char_count"],
                truncated=bool(parsed_doc["truncated"]),
            )
            return _json_resp(
                {
                    "ok": True,
                    "filename": parsed_doc["filename"],
                    "ext": parsed_doc["ext"],
                    "text": parsed_doc["text"],
                    "char_count": parsed_doc["char_count"],
                    "truncated": parsed_doc["truncated"],
                },
                status_code=200,
            )

        result = await generate_scripts_async(fields, files, task_id=task_id, user_id=user["username"])
    except ValueError as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning("参数校验失败: operation=%s task=%s type=%s", operation, task_id, type(exc).__name__)
        track_event(
            operation,
            status="invalid",
            task_id=task_id,
            duration_ms=elapsed_ms,
            ref_ext=ref_ext,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.exception("脚本接口异常: operation=%s task=%s duration_ms=%d", operation, task_id, elapsed_ms)
        track_event(
            operation,
            status="error",
            task_id=task_id,
            duration_ms=elapsed_ms,
            ref_ext=ref_ext,
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, status_code=500)
    finally:
        if form is not None:
            await form.close()

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    received = result.get("received", {})
    scripts_out = result.get("scripts", [])
    requested = received.get("count", len(scripts_out))
    status = "ok" if len(scripts_out) == requested else "partial"
    logger.info(
        "脚本生成完成 (%dms): task=%s status=%s requested=%d mode=%s models=%s count=%d rule_files=%d extra_rules=%d has_file=%s",
        elapsed_ms,
        task_id,
        status,
        requested,
        result.get("mode"),
        result.get("models_used"),
        len(scripts_out),
        received.get("rule_files_count", 0),
        received.get("rules_count", 0),
        received.get("has_reference_file", False),
    )
    track_event(
        "script_generate",
        status=status,
        requested=requested,
        task_id=task_id,
        duration_ms=elapsed_ms,
        mode=result.get("mode"),
        models_used=result.get("models_used", []),
        duration=received.get("duration"),
        script_type=received.get("script_type", ""),
        count=len(scripts_out),
        rule_files_count=received.get("rule_files_count", 0),
        extra_rules_count=received.get("rules_count", 0),
        has_ref_file=bool(received.get("has_reference_file", False)),
        ref_ext=ref_ext,
        ref_truncated=bool(received.get("reference_truncated", False)),
        output_chars_total=sum(len(s.get("text", "")) for s in scripts_out),
    )
    return _json_resp(result, status_code=200)


@fastapi_app.post("/api/scripts")
async def api_post_scripts(request: Request):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    content_type = (request.headers.get("Content-Type") or "").lower()
    if "application/json" in content_type:
        return await _handle_json_script_action(request, user)
    return await _handle_generate_scripts(request, content_type, user)


@fastapi_app.put("/api/scripts")
async def api_update_script(request: Request):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    try:
        body = await _read_json_object(request)
        raw_id = body.get("id")
        try:
            script_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("缺少或无效的脚本 id") from exc
        text = str(body.get("text") or body.get("content") or "")
        updated = await asyncio.to_thread(
            update_script_history,
            script_id,
            text,
            user["username"],
            user["role"] == "admin",
        )
    except (ValueError, json.JSONDecodeError) as exc:
        track_event(
            "script_update",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["id"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)

    if not updated:
        track_event(
            "script_update",
            status="not_found",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["id"],
            script_id=script_id,
        )
        return _json_resp({"ok": False, "error": "未找到对应的历史脚本或无权修改"}, status_code=404)
    logger.info("已覆盖保存历史脚本: user_id=%d id=%d chars=%d", user["id"], script_id, len(text))
    track_event(
        "script_update",
        status="ok",
        task_id=task_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
        user_id=user["id"],
        script_id=script_id,
        text_chars=len(text),
    )
    return _json_resp({"ok": True, "id": script_id})


@fastapi_app.delete("/api/scripts")
async def api_delete_script(request: Request, id: int = Query(...)):
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    deleted = await asyncio.to_thread(
        delete_script_history,
        id,
        user["username"],
        user["role"] == "admin",
    )
    logger.info("脚本删除完成: task=%s script_id=%d deleted=%s", task_id, id, deleted)
    track_event(
        "script_delete",
        status="ok" if deleted else "not_found",
        task_id=task_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
        user_id=user["id"],
        script_id=id,
        deleted=deleted,
    )
    return _json_resp({"ok": True, "deleted": deleted})


@fastapi_app.get("/api/diagnosis/script")
async def api_list_script_diagnosis(
    request: Request,
    limit: int = Query(default=50),
    scope: str = Query(default="mine"),
    task_id: str | None = Query(default=None),
):
    """查询脚本诊断历史（管理员传 scope=all 可查全员记录）。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="mine")
    records = await asyncio.to_thread(list_script_diagnosis, limit, task_id, query_uid)
    return _json_resp({"ok": True, "records": records, "scope": resolved_scope})


@fastapi_app.post("/api/diagnosis/script")
async def api_diagnose_script(request: Request):
    """脚本诊断专属接口（JSON：text / extra_rules / task_id）。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    try:
        body = await _read_json_object(request)
        task_id = _extract_task_id(request, str(body.get("task_id") or ""))
        extra_rules = _parse_extra_rules(body.get("extra_rules"))
        res = await diagnose_script_async(
            script_text=str(body.get("text") or ""),
            extra_rules=extra_rules,
            task_id=task_id,
            user_id=user["username"],
        )
        return _json_resp(res, status_code=200)
    except (ValueError, json.JSONDecodeError) as exc:
        logger.warning("脚本诊断参数校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "script_diagnose",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["username"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("脚本诊断执行异常: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "script_diagnose",
            status="error",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["username"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "脚本诊断失败，请查看 logs/error.log"}, status_code=500)


@fastapi_app.get("/api/diagnosis/video")
async def api_list_video_diagnosis(
    request: Request,
    limit: int = Query(default=50),
    scope: str = Query(default="mine"),
    task_id: str | None = Query(default=None),
):
    """查询视频诊断历史（管理员传 scope=all 可查全员记录）。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="mine")
    records = await asyncio.to_thread(list_video_diagnosis, limit, task_id, query_uid)
    return _json_resp({"ok": True, "records": records, "scope": resolved_scope})


@fastapi_app.post("/api/diagnosis/video")
async def api_diagnose_video(request: Request):
    """视频诊断专属接口：统一接收 multipart/form-data 完整视频文件并执行双轨取证终审。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    content_type = (request.headers.get("content-type") or "").lower()
    max_video_bytes = MAX_VIDEO_UPLOAD_BYTES

    form = None
    tmp_video_path: Path | None = None
    try:
        if "multipart/form-data" not in content_type:
            raise ValueError("视频诊断需上传完整视频文件（multipart/form-data）")

        # 预检 Content-Length，提前拦截明显超限请求，避免 multipart 解析阶段吃满内存
        raw_cl = (request.headers.get("content-length") or "").strip()
        if raw_cl:
            try:
                if int(raw_cl) > max_video_bytes + 10 * 1024 * 1024:
                    raise ValueError("上传的视频文件超过 200MB 限制")
            except ValueError as cl_exc:
                if "超过" in str(cl_exc):
                    raise

        form = await request.form()
        fields: dict[str, str] = {}
        video_filename = ""
        for key, val in form.multi_items():
            if isinstance(val, StarletteUploadFile):
                if val.filename and key in ("video_file", "file") and tmp_video_path is None:
                    video_filename = val.filename
                    tmp_video_path = await _stream_upload_to_tempfile(
                        val,
                        max_video_bytes,
                        "200MB",
                        suffix=Path(val.filename).suffix.lower() or ".mp4",
                    )
            else:
                fields[key] = str(val)

        if tmp_video_path is None:
            raise ValueError("缺少上传视频字段：video_file")
        task_id = _extract_task_id(request, fields.get("task_id", ""))
        duration_sec = _parse_video_duration(fields.get("duration"), 60.0)
        extra_rules_raw = (fields.get("extra_rules") or "").strip()
        extra_rules = []
        if extra_rules_raw:
            try:
                parsed_er = json.loads(extra_rules_raw)
                if isinstance(parsed_er, list):
                    extra_rules = [str(x).strip() for x in parsed_er if str(x).strip()]
            except json.JSONDecodeError:
                extra_rules = [line.strip() for line in extra_rules_raw.splitlines() if line.strip()]

        async with get_video_semaphore():
            res = await diagnose_video_async(
                title=fields.get("title", ""),
                filename=video_filename,
                duration_sec=duration_sec,
                script_text=fields.get("script_text", ""),
                video_path=tmp_video_path,
                extra_rules=extra_rules,
                task_id=task_id,
                user_id=user["username"],
            )
        return _json_resp(res, status_code=200)
    except (ValueError, json.JSONDecodeError) as exc:
        logger.warning("视频诊断参数校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "video_diagnose",
            status="invalid",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["username"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("视频诊断执行异常: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "video_diagnose",
            status="error",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["username"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": "视频诊断失败，请查看 logs/error.log"}, status_code=500)
    finally:
        if form is not None:
            await form.close()
        if tmp_video_path is not None:
            tmp_video_path.unlink(missing_ok=True)


@fastapi_app.post("/api/diagnosis/shooting-sheet")
async def api_generate_shooting_sheet(request: Request):
    """基于定稿脚本与规则文档，由 LLM 生成拍摄执行清单。"""
    user = await _get_current_user(request)
    if not user:
        return _unauthorized_resp()
    started = time.perf_counter()
    task_id = _extract_task_id(request)
    try:
        body = await _read_json_object(request)
        task_id = _extract_task_id(request, str(body.get("task_id") or ""))
        extra_rules = _parse_extra_rules(body.get("extra_rules"))
        res = await generate_shooting_sheet_async(
            script_text=str(body.get("script_text") or body.get("text") or ""),
            extra_rules=extra_rules,
            task_id=task_id,
            user_id=user["username"],
        )
        return _json_resp(res, status_code=200)
    except (ValueError, json.JSONDecodeError) as exc:
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("生成拍摄执行清单失败: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "shooting_sheet_generate",
            status="error",
            task_id=task_id,
            duration_ms=int((time.perf_counter() - started) * 1000),
            user_id=user["username"],
            error_type=type(exc).__name__,
        )
        return _json_resp({"ok": False, "error": f"生成拍摄执行清单失败：{exc}"}, status_code=500)


# 静态前端页面挂载在最后，确保所有 /api/* 路由优先匹配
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
        "接口列表: GET,POST /api/auth | GET /api/bootstrap | POST,DELETE /api/rules | "
        "GET,POST,PUT,DELETE /api/scripts | GET,POST /api/diagnosis/script | GET,POST /api/diagnosis/video"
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
