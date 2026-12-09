"""FastAPI + Uvicorn 异步并发 Web 服务：
对外保持 3 个精简 /api 资源入口，同时托管 geo-app 前端静态页面：
1. GET  /api/bootstrap — 健康状态 + 前端配置 + 当前已上传规则文件列表
2. POST/DELETE /api/rules — 上传规则文件 / 按 name 删除或清空全部规则文件
3. GET/POST/PUT/DELETE /api/scripts — 历史查询 / 异步并发生成脚本或导出 Word(action) / 覆盖保存 / 删除
"""

import asyncio
import json
import logging
import sys
import time
from urllib.parse import quote
import uuid

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile as StarletteUploadFile
import uvicorn

import config
from app.doc_parser import parse_rules_from_document
from app.runtime import get_doc_semaphore, get_request_id, reset_request_id, set_request_id, setup_runtime
from app.script_generator import build_script_docx_bytes, generate_scripts_async
from app.services import get_health_status
from app.storage import (
    clear_custom_rules,
    delete_rules_by_file,
    delete_script_history,
    get_store_summary,
    init_db,
    list_rule_files,
    list_script_history,
    normalize_task_id,
    save_rule_document,
    update_script_history,
)

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

logger = logging.getLogger(__name__)

fastapi_app = FastAPI(title="GEO 视频分析", docs_url="/docs", redoc_url=None)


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
    try:
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        client_host = request.client.host if request.client else "-"
        logger.info(
            'HTTP %s - "%s %s" %d (%dms)',
            client_host,
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response
    except Exception:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.exception(
            'HTTP 未捕获异常: "%s %s" (%dms)',
            request.method,
            request.url.path,
            elapsed_ms,
        )
        return _json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, status_code=500)
    finally:
        reset_request_id(token)


def _extract_task_id(request: Request, explicit: str = "") -> str:
    raw = explicit or request.headers.get("X-Task-Id") or request.query_params.get("task_id") or ""
    return normalize_task_id(raw)


@fastapi_app.get("/api/bootstrap")
async def api_bootstrap(request: Request):
    task_id = _extract_task_id(request)
    health = get_health_status()
    files = await asyncio.to_thread(list_rule_files, task_id)
    return _json_resp(
        {
            "ok": True,
            **health,
            "task_id": task_id,
            "ui_hide_sidebar": config.UI_HIDE_SIDEBAR,
            "files": files,
        }
    )


@fastapi_app.post("/api/rules")
async def api_upload_rules(request: Request):
    task_id = _extract_task_id(request)
    form = None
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

        content = await upload.read()
        if not content or len(content) > MAX_UPLOAD_BYTES:
            raise ValueError("上传文件为空或超过 20MB 限制")

        async with get_doc_semaphore():
            parsed = await asyncio.to_thread(parse_rules_from_document, upload.filename, content)
        res = await asyncio.to_thread(
            save_rule_document,
            parsed["filename"],
            parsed["markdown_text"],
            len(parsed["rules"]),
            task_id,
        )
    except ValueError as exc:
        logger.warning("上传规则文件校验失败 (task=%s): %s", task_id, exc)
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("上传规则文件处理异常 (task=%s)", task_id)
        return _json_resp({"ok": False, "error": "解析或保存规则文件失败，请查看 logs/error.log"}, status_code=500)
    finally:
        if form is not None:
            await form.close()

    logger.info(
        "已从文件解析并保存规则文档: task=%s file=%s parsed=%d md_chars=%d",
        task_id,
        parsed["filename"],
        len(parsed["rules"]),
        len(parsed["markdown_text"]),
    )
    return _json_resp(
        {
            "ok": True,
            "task_id": task_id,
            "filename": parsed["filename"],
            "parsed_count": len(parsed["rules"]),
            "truncated": parsed["truncated"],
            "files": res["files"],
        }
    )


@fastapi_app.delete("/api/rules")
async def api_delete_rules(request: Request, name: str = Query(default="")):
    task_id = _extract_task_id(request)
    filename = (name or "").strip()
    if filename:
        deleted = await asyncio.to_thread(delete_rules_by_file, filename, task_id)
        logger.info("已移除规则文件: task=%s file=%s deleted=%d", task_id, filename, deleted)
    else:
        deleted = await asyncio.to_thread(clear_custom_rules, task_id)
        logger.info("已清空持久化规则文件: task=%s count=%d", task_id, deleted)
    files = await asyncio.to_thread(list_rule_files, task_id)
    return _json_resp({"ok": True, "task_id": task_id, "deleted": deleted, "files": files})


@fastapi_app.get("/api/scripts")
async def api_list_scripts(limit: int = Query(default=50, ge=1, le=200), task_id: str = Query(default="")):
    history = await asyncio.to_thread(list_script_history, limit, task_id or None)
    return _json_resp({"ok": True, "history": history})


@fastapi_app.post("/api/scripts")
async def api_post_scripts(request: Request):
    content_type = (request.headers.get("Content-Type") or "").lower()

    # JSON 动作分发（目前支持 action=export_docx）
    if "application/json" in content_type:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("JSON 请求体必须是对象")
            action = str(body.get("action") or "").strip().lower()
            if action != "export_docx":
                raise ValueError(f"不支持的 action：{action or '(空)'}，目前 JSON 模式仅支持 export_docx")
            text = str(body.get("text") or body.get("content") or "").strip()
            if not text:
                raise ValueError("脚本内容为空，无法导出 Word 文档")
            filename = str(body.get("filename") or "脚本.docx").strip() or "脚本.docx"
            if not filename.lower().endswith(".docx"):
                filename += ".docx"
            title = str(body.get("title") or "").strip()
            docx_bytes = await asyncio.to_thread(build_script_docx_bytes, text, title)
        except (ValueError, json.JSONDecodeError) as exc:
            return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
        except Exception:
            logger.exception("导出 Word 脚本失败")
            return _json_resp({"ok": False, "error": "导出 Word 文档失败，请查看 logs/error.log"}, status_code=500)

        encoded_name = quote(filename)
        return Response(
            content=docx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f"attachment; filename=\"script.docx\"; filename*=UTF-8''{encoded_name}",
                "X-Request-Id": get_request_id(),
            },
        )

    # 默认 FormData：异步并发生成脚本
    started = time.perf_counter()
    if "multipart/form-data" not in content_type:
        return _json_resp({"ok": False, "error": "请求格式必须为 multipart/form-data 或 application/json"}, status_code=400)

    form = None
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
                    files[key] = {
                        "filename": val.filename,
                        "content_type": val.content_type or "application/octet-stream",
                        "content": data,
                    }
            else:
                fields[key] = str(val)

        task_id = _extract_task_id(request, fields.get("task_id", ""))
        result = await generate_scripts_async(fields, files, task_id=task_id)
    except ValueError as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning("脚本生成参数校验失败 (%dms): %s", elapsed_ms, exc)
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.exception("脚本生成接口未捕获异常 (%dms)", elapsed_ms)
        return _json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, status_code=500)
    finally:
        if form is not None:
            await form.close()

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "脚本生成完成 (%dms): mode=%s models=%s count=%d rule_files=%d extra_rules=%d has_file=%s",
        elapsed_ms,
        result.get("mode"),
        result.get("models_used"),
        len(result.get("scripts", [])),
        result.get("received", {}).get("rule_files_count", 0),
        result.get("received", {}).get("rules_count", 0),
        result.get("received", {}).get("has_reference_file", False),
    )
    return _json_resp(result, status_code=200)


@fastapi_app.put("/api/scripts")
async def api_update_script(request: Request):
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("JSON 请求体必须是对象")
        raw_id = body.get("id")
        try:
            script_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("缺少或无效的脚本 id") from exc
        text = str(body.get("text") or body.get("content") or "")
        updated = await asyncio.to_thread(update_script_history, script_id, text)
    except (ValueError, json.JSONDecodeError) as exc:
        return _json_resp({"ok": False, "error": str(exc)}, status_code=400)

    if not updated:
        return _json_resp({"ok": False, "error": "未找到对应的历史脚本"}, status_code=404)
    logger.info("已覆盖保存历史脚本: id=%d chars=%d", script_id, len(text))
    return _json_resp({"ok": True, "id": script_id})


@fastapi_app.delete("/api/scripts")
async def api_delete_script(id: int = Query(...)):
    deleted = await asyncio.to_thread(delete_script_history, id)
    return _json_resp({"ok": True, "deleted": deleted})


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
        "并发限流配置: LLM_MAX_CONCURRENCY=%d | DOC_PARSE_CONCURRENCY=%d",
        config.LLM_MAX_CONCURRENCY,
        config.DOC_PARSE_CONCURRENCY,
    )
    logger.info("接口列表: GET /api/bootstrap | POST,DELETE /api/rules | GET,POST,PUT,DELETE /api/scripts")
    logger.info("数据库存储: %s", get_store_summary())
    logger.info("日志文件: %s (错误日志: %s)", config.LOG_DIR / "app.log", config.LOG_DIR / "error.log")
    logger.info("按 Ctrl+C 停止服务")

    uvicorn.run(
        fastapi_app,
        host=config.APP_HOST,
        port=config.APP_PORT,
        log_config=None,
        access_log=False,
    )
