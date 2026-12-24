import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from app.core.auth import verify_access_token
from app.core.runtime import get_request_id
from app.core.storage import get_user_by_id
from app.core.task_scope import normalize_task_id

logger = logging.getLogger("app.server")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class Timer:
    def __init__(self):
        self.started = time.perf_counter()

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)


def json_resp(payload: dict, status_code: int = 200) -> JSONResponse:
    req_id = get_request_id()
    body = dict(payload)
    body.setdefault("request_id", req_id)
    return JSONResponse(content=body, status_code=status_code, headers={"X-Request-Id": req_id})


async def read_json_object(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("JSON 请求体必须是对象")
    return body


def extract_task_id(request: Request, explicit: str = "") -> str:
    task_id = (
        explicit.strip()
        or request.headers.get("X-Task-Id", "").strip()
        or request.query_params.get("task_id", "").strip()
    )
    return normalize_task_id(task_id)


def _resolve_history_scope(user: dict, scope: str, *, default: str = "mine") -> tuple[str | None, str]:
    norm = (scope or default).strip().lower()
    if norm not in ("all", "mine"):
        norm = default
    if user.get("role") == "admin" and norm == "all":
        return None, "all"
    return user["username"], "mine"


def public_user(user: dict) -> dict:
    username = str(user.get("username") or "").strip()
    if not username:
        raise ValueError("用户记录缺少有效 username")
    return {"id": int(user["id"]), "username": username, "role": str(user.get("role") or "user")}


async def get_current_user(request: Request) -> dict | None:
    auth_header = (request.headers.get("Authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        return None
    payload = verify_access_token(auth_header[7:].strip())
    if not payload:
        return None
    user = await asyncio.to_thread(get_user_by_id, int(payload["sub"]))
    if not user or not user.get("is_active", True):
        return None
    return public_user(user)


class Unauthorized(Exception):
    pass


async def unauthorized_response(request: Request, exc: Unauthorized) -> JSONResponse:
    return json_resp({"ok": False, "error": str(exc), "code": "UNAUTHORIZED"}, status_code=401)


async def require_user(request: Request) -> dict:
    user = await get_current_user(request)
    if not user:
        raise Unauthorized("请先登录账号")
    return user


CurrentUser = Annotated[dict, Depends(require_user)]


# 数值查询参数校验失败时应先返回 422，不能提前查库或返回 401。
async def deferred_user(request: Request):
    async def resolve() -> dict:
        return await require_user(request)
    return resolve


UserLookup = Annotated[Callable[[], Awaitable[dict]], Depends(deferred_user)]
