import asyncio
from pathlib import Path

from fastapi import APIRouter, Query, Request
from starlette.datastructures import UploadFile

from app.core.runtime import get_doc_semaphore, track_event
from app.core.storage import clear_custom_rules, delete_rules_by_file, list_rule_files, save_rule_document
from app.core.task_scope import normalize_task_id
from app.documents.doc_parser import parse_rules_from_document
from app.documents.rule_compiler import compile_rules_async, summarize_compiled_rules
from .common import MAX_UPLOAD_BYTES, CurrentUser, Timer, extract_task_id, json_resp, logger

router = APIRouter()


@router.post("/api/rules")
async def api_upload_rules(request: Request, user: CurrentUser):
    timer = Timer()
    task_id = extract_task_id(request)
    form = None
    file_ext = ""
    file_bytes = 0
    try:
        form = await request.form()
        if form.get("task_id") and not isinstance(form.get("task_id"), UploadFile):
            task_id = normalize_task_id(str(form.get("task_id")))
        upload = form.get("rules_file")
        if not isinstance(upload, UploadFile):
            upload = next((val for val in form.values() if isinstance(val, UploadFile)), None)
        if not isinstance(upload, UploadFile) or not upload.filename:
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
            parsed["markdown_text"], filename=parsed["filename"], source_truncated=bool(parsed["truncated"]),
        )
        res = await asyncio.to_thread(
            save_rule_document, parsed["filename"], parsed["markdown_text"], task_id, "rule", user["username"], compiled,
        )
    except ValueError as exc:
        logger.warning("上传规则文件校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "rule_upload", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
            file_ext=file_ext, file_bytes=file_bytes, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        logger.exception("上传规则文件处理异常 (task=%s)", task_id)
        track_event(
            "rule_upload", status="error", task_id=task_id, duration_ms=timer.elapsed_ms(),
            file_ext=file_ext, file_bytes=file_bytes, error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "解析或保存规则文件失败，请查看 logs/error.log"}, 500)
    finally:
        if form is not None:
            await form.close()

    elapsed_ms = timer.elapsed_ms()
    summary = summarize_compiled_rules(compiled)
    logger.info(
        "已从文件解析并保存规则文档: task=%s md_chars=%d compile_status=%s compiled_rules=%d",
        task_id, len(parsed["markdown_text"]), summary["status"], summary["total"],
    )
    track_event(
        "rule_upload", status="partial" if summary["status"] in ("partial", "failed") else "ok",
        task_id=task_id, duration_ms=elapsed_ms, file_ext=file_ext, file_bytes=file_bytes,
        md_chars=len(parsed["markdown_text"]), compile_status=summary["status"],
        compiled_rules=summary["total"], truncated=bool(parsed["truncated"]),
    )
    return json_resp({
        "ok": True, "task_id": task_id, "filename": parsed["filename"], "compile_status": summary["status"],
        "compile_error": summary["error"], "files": res["files"],
    })


@router.delete("/api/rules")
async def api_delete_rules(request: Request, user: CurrentUser, name: str = Query(default="")):
    timer = Timer()
    task_id = extract_task_id(request)
    filename = (name or "").strip()
    if filename:
        deleted = await asyncio.to_thread(delete_rules_by_file, filename, task_id, "rule", user["username"])
        logger.info("规则删除完成: user_id=%d task=%s deleted=%d", user["id"], task_id, deleted)
    else:
        deleted = await asyncio.to_thread(clear_custom_rules, task_id, "rule", user["username"])
        logger.info("已清空持久化规则文件: user_id=%d task=%s count=%d", user["id"], task_id, deleted)
    files = await asyncio.to_thread(list_rule_files, task_id, "rule", user["username"])
    track_event(
        "rule_delete", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(), user_id=user["id"],
        scope="single" if filename else "all", deleted_count=deleted, remaining_files=len(files),
    )
    return json_resp({"ok": True, "task_id": task_id, "deleted": deleted, "files": files})
