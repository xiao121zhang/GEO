import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request

from app.core.auth import create_access_token, hash_password, validate_password, validate_username, verify_password
from app.core.runtime import track_event
from app.core.storage import (
    create_user,
    get_task_questions,
    get_user_by_username,
    list_document_history,
    list_rule_files,
    list_script_history,
    normalize_doc_type,
)
from .common import (
    CurrentUser, Timer, Unauthorized, extract_task_id, get_current_user, json_resp, logger, public_user, read_json_object,
)

router = APIRouter()


@router.get("/api/auth")
async def api_auth_me(user: dict | None = Depends(get_current_user)):
    if not user:
        raise Unauthorized("登录状态已失效，请重新登录")
    return json_resp({"ok": True, "user": user})


async def _do_logout(request: Request):
    logger.info("认证请求开始: action=logout")
    user = await get_current_user(request)
    if user:
        logger.info("用户退出: user_id=%d", user["id"])
        track_event("auth_logout", status="ok", user_id=user["id"])
    return json_resp({"ok": True})


async def _do_register(body: dict, timer: Timer):
    logger.info("认证请求开始: action=register")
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
        track_event("auth_register", status="invalid", duration_ms=timer.elapsed_ms(), error_type=type(exc).__name__)
        return json_resp({"ok": False, "error": str(exc)}, 400)
    pub = public_user(user)
    logger.info("新用户注册成功: user_id=%d", pub["id"])
    track_event("auth_register", status="ok", duration_ms=timer.elapsed_ms(), user_id=pub["id"])
    return json_resp({"ok": True, "token": token, "user": pub})


async def _do_login(body: dict, timer: Timer):
    logger.info("认证请求开始: action=login")
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return json_resp({"ok": False, "error": "请输入用户名和密码"}, 400)
    user = await asyncio.to_thread(get_user_by_username, username)
    if not user or not verify_password(password, user["password_hash"]):
        track_event("auth_login", status="failed", duration_ms=timer.elapsed_ms())
        return json_resp({"ok": False, "error": "用户名或密码错误"}, 401)
    if not user.get("is_active", True):
        return json_resp({"ok": False, "error": "该账号已被禁用"}, 403)
    token = create_access_token(user)
    pub = public_user(user)
    logger.info("用户登录成功: user_id=%d role=%s", pub["id"], pub["role"])
    track_event("auth_login", status="ok", duration_ms=timer.elapsed_ms(), user_id=pub["id"], role=pub["role"])
    return json_resp({"ok": True, "token": token, "user": pub})


@router.post("/api/auth/login")
async def api_auth_login(request: Request):
    """账号登录接口。"""
    timer = Timer()
    try:
        body = await read_json_object(request)
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc)}, 400)
    return await _do_login(body, timer)


@router.post("/api/auth/register")
async def api_auth_register(request: Request):
    """账号注册接口。"""
    timer = Timer()
    try:
        body = await read_json_object(request)
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc)}, 400)
    return await _do_register(body, timer)


@router.post("/api/auth/logout")
async def api_auth_logout(request: Request):
    """账号退出接口。"""
    return await _do_logout(request)


@router.post("/api/auth", deprecated=True)
async def api_auth_action(request: Request):
    """兼容旧版统一认证入口：通过 JSON 字段 action 分发 login / register / logout。"""
    timer = Timer()
    try:
        body = await read_json_object(request)
        action = str(body.get("action") or "login").strip().lower()
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc)}, 400)

    if action == "logout":
        return await _do_logout(request)
    if action == "register":
        return await _do_register(body, timer)
    if action == "login":
        return await _do_login(body, timer)
    return json_resp({"ok": False, "error": f"不支持的认证 action：{action}，可选值：login / register / logout"}, 400)


@router.get("/api/bootstrap")
async def api_bootstrap(request: Request, user: CurrentUser):
    timer = Timer()
    task_id = extract_task_id(request)
    owner = user["username"]
    query_params = request.query_params if request.scope.get("query_string") else {}
    clean_history_type = (query_params.get("history_doc_type") or "").strip()
    if clean_history_type:
        raw_limit = (query_params.get("history_limit") or "50").strip()
        try:
            history_limit = int(raw_limit)
            if history_limit < 1 or history_limit > 100:
                raise ValueError("history_limit 必须在 1～100 之间")
            dtype = normalize_doc_type(clean_history_type)
            items = await asyncio.to_thread(list_document_history, dtype, owner, history_limit)
        except ValueError as exc:
            return json_resp({"ok": False, "error": str(exc)}, 400)
        track_event(
            "doc_history_view", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["id"], doc_type=dtype, returned_count=len(items),
        )
        return json_resp({
            "ok": True,
            "user": user,
            "task_id": task_id,
            "doc_type": dtype,
            "document_history": items,
        })

    health = {
        "status": "ok",
        "service": "geo-video-analysis",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    files, question_task, history = await asyncio.gather(
        asyncio.to_thread(list_rule_files, task_id, "rule", owner),
        asyncio.to_thread(get_task_questions, owner, task_id),
        asyncio.to_thread(list_script_history, 3, task_id, owner),
    )
    # 一次最多生成三版，历史按 id 倒序返回，不能把上一批混进本次展示。
    scripts = [
        {"id": item["id"], "text": item["content"], "duration": item["duration"]}
        for item in reversed(history) if item["request_id"] == history[0]["request_id"]
    ]
    track_event("page_bootstrap", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(),
                user_id=user["id"], rule_files_count=len(files))
    return json_resp({
        "ok": True, **health, "user": user, "task_id": task_id, "files": files,
        "question_task": question_task, "scripts": scripts,
    })
