import asyncio
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile

from app.core.runtime import get_doc_semaphore, get_request_id, track_event
from app.core.storage import delete_script_history, list_script_history, save_rule_document, update_script_history
from app.documents.doc_parser import extract_document_text
from app.documents.reference_compiler import schedule_reference_prewarm
from app.scripts.generator import build_script_docx_bytes, generate_scripts_async
from .common import (
    MAX_UPLOAD_BYTES, CurrentUser, Timer, UserLookup, _resolve_history_scope, extract_task_id, json_resp, logger, read_json_object,
)

router = APIRouter()


@router.get("/api/scripts")
async def api_list_scripts(
    request: Request,
    lookup: UserLookup,
    limit: int = Query(default=50, ge=1, le=200),
    task_id: str = Query(default=""),
    scope: str = Query(default="all"),
):
    user = await lookup()
    timer = Timer()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="all")
    history = await asyncio.to_thread(list_script_history, limit, task_id or None, query_uid)
    track_event(
        "script_history_view", status="ok", task_id=extract_task_id(request, task_id), duration_ms=timer.elapsed_ms(),
        user_id=user["id"], scope=resolved_scope, limit=limit, filtered_by_task=bool(task_id), returned_count=len(history),
    )
    return json_resp({"ok": True, "history": history, "scope": resolved_scope})


async def _handle_export_docx(request: Request, user: dict, *, require_action: bool = False) -> Response:
    timer = Timer()
    task_id = extract_task_id(request)
    text_chars = 0
    try:
        body = await read_json_object(request)
        action = str(body.get("action") or "").strip().lower()
        task_id = extract_task_id(request, str(body.get("task_id") or ""))
        if require_action and action != "export_docx":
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
    except ValueError as exc:
        track_event(
            "script_export_docx", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
            text_chars=text_chars, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        logger.exception("导出 Word 文档失败: task=%s chars=%d", task_id, text_chars)
        track_event(
            "script_export_docx", status="error", task_id=task_id, duration_ms=timer.elapsed_ms(),
            text_chars=text_chars, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "导出 Word 文档失败，请查看 logs/error.log"}, 500)

    track_event(
        "script_export_docx", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(),
        text_chars=text_chars, docx_bytes=len(docx_bytes),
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


async def _handle_generate_scripts(
    request: Request,
    content_type: str,
    user: dict,
    *,
    force_action: str = "",
) -> JSONResponse:
    timer = Timer()
    task_id = extract_task_id(request)
    if "multipart/form-data" not in content_type:
        track_event(
            "reference_parse" if force_action == "parse_reference" else "script_generate",
            status="invalid",
            task_id=task_id,
            duration_ms=timer.elapsed_ms(),
            error_type="InvalidContentType",
        )
        return json_resp({"ok": False, "error": "请求格式必须为 multipart/form-data 或 application/json"}, 400)

    form = None
    ref_ext = ""
    operation = "reference_parse" if force_action == "parse_reference" else "script_generate"
    try:
        form = await request.form()
        fields: dict[str, str] = {}
        files: dict[str, dict] = {}
        for key, val in form.multi_items():
            if isinstance(val, UploadFile):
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

        task_id = extract_task_id(request, fields.get("task_id", ""))
        form_action = force_action or (fields.get("action") or "").strip().lower()
        if form_action == "parse_reference":
            operation = "reference_parse"
            ref_file = files.get("reference_file") or next(iter(files.values()), None)
            if not ref_file:
                raise ValueError("缺少上传文件字段：reference_file")
            async with get_doc_semaphore():
                parsed_doc = await asyncio.to_thread(
                    extract_document_text, ref_file["filename"], ref_file["content"]
                )
            await asyncio.to_thread(
                save_rule_document, parsed_doc["filename"], parsed_doc["text"], task_id, "reference", user["username"],
            )
            schedule_reference_prewarm(parsed_doc["text"])
            elapsed_ms = timer.elapsed_ms()
            logger.info(
                "参考文档预解析完成 (%dms): user_id=%d task=%s ext=%s chars=%d truncated=%s",
                elapsed_ms, user["id"], task_id, parsed_doc["ext"], parsed_doc["char_count"], parsed_doc["truncated"],
            )
            track_event(
                "reference_parse", status="ok", task_id=task_id, duration_ms=elapsed_ms, user_id=user["id"],
                file_ext=parsed_doc["ext"], chars=parsed_doc["char_count"], truncated=bool(parsed_doc["truncated"]),
            )
            return json_resp({
                "ok": True, "filename": parsed_doc["filename"], "ext": parsed_doc["ext"], "text": parsed_doc["text"],
                "char_count": parsed_doc["char_count"], "truncated": parsed_doc["truncated"],
            })

        result = await generate_scripts_async(fields, files, task_id=task_id, user_id=user["username"])
    except ValueError as exc:
        elapsed_ms = timer.elapsed_ms()
        logger.warning("参数校验失败: operation=%s task=%s type=%s", operation, task_id, type(exc).__name__)
        track_event(
            operation, status="invalid", task_id=task_id, duration_ms=elapsed_ms,
            ref_ext=ref_ext, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        elapsed_ms = timer.elapsed_ms()
        logger.exception("脚本接口异常: operation=%s task=%s duration_ms=%d", operation, task_id, elapsed_ms)
        track_event(
            operation, status="error", task_id=task_id, duration_ms=elapsed_ms,
            ref_ext=ref_ext, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "服务器内部错误，请查看 logs/error.log"}, 500)
    finally:
        if form is not None:
            await form.close()

    elapsed_ms = timer.elapsed_ms()
    received = result.get("received", {})
    scripts_out = result.get("scripts", [])
    requested = received.get("count", len(scripts_out))
    status = "ok" if len(scripts_out) == requested else "partial"
    logger.info(
        "脚本生成完成 (%dms): task=%s status=%s requested=%d mode=%s models=%s count=%d rule_files=%d extra_rules=%d has_file=%s",
        elapsed_ms, task_id, status, requested, result.get("mode"), result.get("models_used"), len(scripts_out),
        received.get("rule_files_count", 0), received.get("rules_count", 0), received.get("has_reference_file", False),
    )
    track_event(
        "script_generate", status=status, requested=requested, task_id=task_id, duration_ms=elapsed_ms,
        mode=result.get("mode"), models_used=result.get("models_used", []), duration=received.get("duration"),
        script_type=received.get("script_type", ""), count=len(scripts_out),
        saved_count=len(result.get("saved_ids") or []),
        rule_files_count=received.get("rule_files_count", 0), extra_rules_count=received.get("rules_count", 0),
        has_ref_file=bool(received.get("has_reference_file", False)), ref_ext=ref_ext,
        ref_truncated=bool(received.get("reference_truncated", False)),
        output_chars_total=sum(len(s.get("text", "")) for s in scripts_out),
    )
    return json_resp(result)


@router.post("/api/scripts/generate")
async def api_generate_scripts(request: Request, user: CurrentUser):
    """专职脚本生成接口（multipart/form-data）。"""
    content_type = (request.headers.get("Content-Type") or "").lower()
    return await _handle_generate_scripts(request, content_type, user, force_action="generate")


@router.post("/api/references/parse")
async def api_parse_reference(request: Request, user: CurrentUser):
    """专职参考资料预解析与后台预热接口（multipart/form-data）。"""
    content_type = (request.headers.get("Content-Type") or "").lower()
    return await _handle_generate_scripts(request, content_type, user, force_action="parse_reference")


@router.post("/api/scripts/export")
async def api_export_script_docx(request: Request, user: CurrentUser):
    """专职脚本 Word (.docx) 导出接口（application/json）。"""
    return await _handle_export_docx(request, user, require_action=False)


@router.post("/api/scripts", deprecated=True)
async def api_post_scripts(request: Request, user: CurrentUser):
    """兼容旧版统一脚本入口：按 Content-Type 与 action 分发导出/预解析/生成。"""
    content_type = (request.headers.get("Content-Type") or "").lower()
    if "application/json" in content_type:
        return await _handle_export_docx(request, user, require_action=True)
    return await _handle_generate_scripts(request, content_type, user)


@router.put("/api/scripts")
async def api_update_script(request: Request, user: CurrentUser):
    timer = Timer()
    task_id = extract_task_id(request)
    try:
        body = await read_json_object(request)
        try:
            script_id = int(body.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValueError("缺少或无效的脚本 id") from exc
        text = str(body.get("text") or body.get("content") or "")
        updated = await asyncio.to_thread(
            update_script_history, script_id, text, user["username"], user["role"] == "admin",
        )
    except ValueError as exc:
        track_event(
            "script_update", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["id"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)

    if not updated:
        track_event(
            "script_update", status="not_found", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["id"], script_id=script_id,
        )
        return json_resp({"ok": False, "error": "未找到对应的历史脚本或无权修改"}, 404)
    logger.info("已覆盖保存历史脚本: user_id=%d id=%d chars=%d", user["id"], script_id, len(text))
    track_event(
        "script_update", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(),
        user_id=user["id"], script_id=script_id, text_chars=len(text),
    )
    return json_resp({"ok": True, "id": script_id})


@router.delete("/api/scripts")
async def api_delete_script(request: Request, lookup: UserLookup, id: int = Query(...)):
    user = await lookup()
    timer = Timer()
    task_id = extract_task_id(request)
    deleted = await asyncio.to_thread(delete_script_history, id, user["username"], user["role"] == "admin")
    logger.info("脚本删除完成: task=%s script_id=%d deleted=%s", task_id, id, deleted)
    track_event(
        "script_delete", status="ok" if deleted else "not_found", task_id=task_id,
        duration_ms=timer.elapsed_ms(), user_id=user["id"], script_id=id, deleted=deleted,
    )
    return json_resp({"ok": True, "deleted": deleted})
