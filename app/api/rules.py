import asyncio
from pathlib import Path

from fastapi import APIRouter, Query, Request
from starlette.datastructures import UploadFile

from app.core.runtime import get_doc_semaphore, track_event
from app.core.storage import (
    clear_custom_rules,
    delete_document_history,
    delete_rules_by_file,
    list_rule_files,
    normalize_doc_type,
    reuse_history_documents,
    save_rule_document,
)
from app.core.task_scope import normalize_task_id
from app.documents.doc_parser import parse_rules_from_document
from app.documents.reference_compiler import schedule_reference_prewarm
from app.documents.rule_compiler import compile_rules_async, summarize_compiled_rules
from .common import MAX_UPLOAD_BYTES, CurrentUser, Timer, extract_task_id, json_resp, logger, read_json_object

router = APIRouter()


@router.post("/api/rules")
async def api_upload_rules(request: Request, user: CurrentUser):
    timer = Timer()
    task_id = extract_task_id(request)
    content_type = (request.headers.get("Content-Type") or "").lower()
    if "application/json" in content_type:
        dtype = "reference"
        try:
            body = await read_json_object(request)
            if body.get("task_id"):
                task_id = extract_task_id(request, str(body.get("task_id") or ""))
            dtype = normalize_doc_type(str(body.get("doc_type") or "rule"))
            raw_ids = body.get("reuse_ids")
            if raw_ids is None:
                raw_ids = body.get("ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ValueError("请选择至少一份历史文档")
            if len(raw_ids) > 20:
                raise ValueError("单次最多载入 20 份历史文档")
            try:
                doc_ids = [int(x) for x in raw_ids if not isinstance(x, bool)]
            except (TypeError, ValueError) as exc:
                raise ValueError("历史文档 ID 必须为整数") from exc
            if len(doc_ids) != len(raw_ids):
                raise ValueError("历史文档 ID 必须为整数")
            res = await asyncio.to_thread(reuse_history_documents, doc_ids, task_id, dtype, user["username"])
        except ValueError as exc:
            track_event(
                "doc_history_reuse", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
                user_id=user["id"], doc_type=dtype, error_type=type(exc).__name__,
            )
            return json_resp({"ok": False, "error": str(exc)}, 400)

        reused = res["reused"]
        if dtype == "reference":
            merged_text = "\n\n".join(str(item.get("text") or "").strip() for item in reused if str(item.get("text") or "").strip())
            if merged_text:
                schedule_reference_prewarm(merged_text)
        logger.info(
            "历史文档载入完成 (%dms): user_id=%d task=%s doc_type=%s count=%d",
            timer.elapsed_ms(), user["id"], task_id, dtype, len(reused),
        )
        track_event(
            "doc_history_reuse", status="ok", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["id"], doc_type=dtype, reused_count=len(reused),
        )
        return json_resp({
            "ok": True, "task_id": task_id, "doc_type": dtype, "reused": reused, "files": res["files"],
        })

    form = None
    file_ext = ""
    file_bytes = 0
    try:
        form = await request.form()
        if form.get("task_id") and not isinstance(form.get("task_id"), UploadFile):
            task_id = normalize_task_id(str(form.get("task_id")))
        uploads = [val for _, val in form.multi_items() if isinstance(val, UploadFile) and val.filename]
        if not uploads:
            raise ValueError("缺少上传文件字段：rules_file")
        if len(uploads) > 20:
            raise ValueError("单次最多同时上传 20 份规则文件")

        raw_items: list[tuple[str, bytes]] = []
        for up in uploads:
            ext = Path(up.filename).suffix.lower()
            if not file_ext:
                file_ext = ext
            content = await up.read()
            if not content or len(content) > MAX_UPLOAD_BYTES:
                raise ValueError("上传文件为空或超过 20MB 限制")
            file_bytes += len(content)
            raw_items.append((up.filename, content))

        logger.info("规则上传开始: task=%s count=%d bytes=%d", task_id, len(raw_items), file_bytes)

        async def _process_one(fname: str, raw_bytes: bytes) -> tuple[dict, dict, dict]:
            async with get_doc_semaphore():
                p_doc = await asyncio.to_thread(parse_rules_from_document, fname, raw_bytes)
            comp = await compile_rules_async(
                p_doc["markdown_text"], filename=p_doc["filename"], source_truncated=bool(p_doc["truncated"]),
            )
            saved = await asyncio.to_thread(
                save_rule_document, p_doc["filename"], p_doc["markdown_text"], task_id, "rule", user["username"], comp,
            )
            return p_doc, comp, saved

        processed: list[tuple[dict, dict, dict]] = []
        for fname, raw_bytes in raw_items:
            processed.append(await _process_one(fname, raw_bytes))
        parsed, compiled, res = processed[-1]
        res = {"files": await asyncio.to_thread(list_rule_files, task_id, "rule", user["username"])}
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
    summaries = [summarize_compiled_rules(comp) for _, comp, _ in processed]
    total_md_chars = sum(len(p["markdown_text"]) for p, _, _ in processed)
    total_compiled_rules = sum(int(s["total"] or 0) for s in summaries)
    any_partial_or_failed = any(s["status"] in ("partial", "failed") for s in summaries)
    any_truncated = any(bool(p["truncated"]) for p, _, _ in processed)
    summary = summaries[-1]
    logger.info(
        "已从文件解析并保存规则文档: task=%s count=%d md_chars=%d compile_status=%s compiled_rules=%d",
        task_id, len(processed), total_md_chars, summary["status"], total_compiled_rules,
    )
    track_event(
        "rule_upload", status="partial" if any_partial_or_failed else "ok",
        task_id=task_id, duration_ms=elapsed_ms, file_count=len(processed), file_ext=file_ext, file_bytes=file_bytes,
        md_chars=total_md_chars, compile_status=summary["status"],
        compiled_rules=total_compiled_rules, truncated=any_truncated,
    )
    return json_resp({
        "ok": True,
        "task_id": task_id,
        "filename": parsed["filename"] if len(processed) == 1 else "、".join(p["filename"] for p, _, _ in processed),
        "filenames": [p["filename"] for p, _, _ in processed],
        "compile_status": "failed" if all(s["status"] == "failed" for s in summaries) else summary["status"],
        "compile_error": summary["error"],
        "files": res["files"],
    })


@router.delete("/api/rules")
async def api_delete_rules(request: Request, user: CurrentUser, name: str = Query(default="")):
    timer = Timer()
    task_id = extract_task_id(request)
    query_params = request.query_params if request.scope.get("query_string") else {}
    scope = (query_params.get("scope") or "").strip().lower()
    if scope == "history":
        raw_id = (query_params.get("id") or "").strip()
        try:
            doc_id = int(raw_id)
            if doc_id < 1:
                raise ValueError("历史文档 id 必须为正整数")
            dtype = normalize_doc_type(query_params.get("doc_type") or "rule")
            deleted = await asyncio.to_thread(delete_document_history, doc_id, dtype, user["username"])
        except ValueError as exc:
            return json_resp({"ok": False, "error": str(exc)}, 400)
        logger.info(
            "历史文档删除完成: user_id=%d task=%s doc_type=%s doc_id=%d deleted=%d",
            user["id"], task_id, dtype, doc_id, deleted,
        )
        track_event(
            "doc_history_delete", status="ok" if deleted else "not_found", task_id=task_id,
            duration_ms=timer.elapsed_ms(), user_id=user["id"], doc_type=dtype, doc_id=doc_id, deleted_count=deleted,
        )
        files = await asyncio.to_thread(list_rule_files, task_id, dtype, user["username"])
        return json_resp({"ok": True, "task_id": task_id, "deleted": deleted, "files": files})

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
