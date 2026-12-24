import asyncio
import json
import math
import os
from pathlib import Path
import re
import tempfile

from fastapi import APIRouter, Query, Request
from starlette.datastructures import UploadFile

from app.core.runtime import get_video_semaphore, track_event
from app.core.storage import list_script_diagnosis, list_video_diagnosis
from app.diagnosis.diagnoser import diagnose_script_async, generate_shooting_sheet_async
from app.diagnosis.video import diagnose_video_file_async
from .common import (
    CurrentUser, Timer, UserLookup, _resolve_history_scope, extract_task_id, json_resp, logger, read_json_object,
)

router = APIRouter()
MAX_VIDEO_UPLOAD_BYTES = 200 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 1024 * 1024


def _parse_extra_rules(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def _parse_video_duration(raw, default: float = 60.0) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError("视频时长 duration 必须是大于 0 的有效数字")
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return default
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("视频时长 duration 必须是大于 0 的有效数字") from exc
    if not math.isfinite(val) or val <= 0:
        raise ValueError("视频时长 duration 必须是大于 0 的有限数字")
    return val


async def _read_upload_limited(upload: UploadFile, max_bytes: int, limit_label: str) -> bytes:
    buf = bytearray()
    while chunk := await upload.read(_UPLOAD_CHUNK_BYTES):
        if len(buf) + len(chunk) > max_bytes:
            raise ValueError(f"上传的文件超过 {limit_label} 限制")
        buf.extend(chunk)
    return bytes(buf)


async def _stream_upload_to_tempfile(
    upload: UploadFile, max_bytes: int, limit_label: str, suffix: str = ".mp4",
) -> Path:
    safe_suffix = suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", suffix or "") else ".mp4"
    fd, tmp_name = tempfile.mkstemp(prefix="geo_upload_", suffix=safe_suffix)
    tmp_path = Path(tmp_name)
    total = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            while chunk := await upload.read(_UPLOAD_CHUNK_BYTES):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"上传的文件超过 {limit_label} 限制")
                await asyncio.to_thread(fh.write, chunk)
        return tmp_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


@router.get("/api/diagnosis/script")
async def api_list_script_diagnosis(
    lookup: UserLookup,
    limit: int = Query(default=50),
    scope: str = Query(default="mine"),
    task_id: str | None = Query(default=None),
):
    """查询脚本诊断历史（管理员传 scope=all 可查全员记录）。"""
    user = await lookup()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="mine")
    records = await asyncio.to_thread(list_script_diagnosis, limit, task_id, query_uid)
    return json_resp({"ok": True, "records": records, "scope": resolved_scope})


@router.post("/api/diagnosis/script")
async def api_diagnose_script(request: Request, user: CurrentUser):
    """脚本诊断专属接口（JSON：text / extra_rules / task_id）。"""
    timer = Timer()
    task_id = extract_task_id(request)
    try:
        body = await read_json_object(request)
        task_id = extract_task_id(request, str(body.get("task_id") or ""))
        extra_rules = _parse_extra_rules(body.get("extra_rules"))
        res = await diagnose_script_async(
            script_text=str(body.get("text") or ""), extra_rules=extra_rules, task_id=task_id, user_id=user["username"],
        )
        return json_resp(res)
    except ValueError as exc:
        logger.warning("脚本诊断参数校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "script_diagnose", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["username"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        logger.exception("脚本诊断执行异常: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "script_diagnose", status="error", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["username"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "脚本诊断失败，请查看 logs/error.log"}, 500)


@router.get("/api/diagnosis/video")
async def api_list_video_diagnosis(
    lookup: UserLookup,
    limit: int = Query(default=50),
    scope: str = Query(default="mine"),
    task_id: str | None = Query(default=None),
):
    """查询视频诊断历史（管理员传 scope=all 可查全员记录）。"""
    user = await lookup()
    query_uid, resolved_scope = _resolve_history_scope(user, scope, default="mine")
    records = await asyncio.to_thread(list_video_diagnosis, limit, task_id, query_uid)
    return json_resp({"ok": True, "records": records, "scope": resolved_scope})


@router.post("/api/diagnosis/video")
async def api_diagnose_video(request: Request, user: CurrentUser):
    """视频诊断专属接口：统一接收 multipart/form-data 完整视频文件并执行双轨取证终审。"""
    timer = Timer()
    task_id = extract_task_id(request)
    content_type = (request.headers.get("content-type") or "").lower()
    form = None
    tmp_video_path: Path | None = None
    try:
        if "multipart/form-data" not in content_type:
            raise ValueError("视频诊断需上传完整视频文件（multipart/form-data）")

        # 预检明显超限的请求，避免在 multipart 解析阶段占用过多内存。
        raw_cl = (request.headers.get("content-length") or "").strip()
        if raw_cl:
            try:
                size = int(raw_cl)
            except ValueError:
                size = 0
            if size > MAX_VIDEO_UPLOAD_BYTES + 10 * 1024 * 1024:
                raise ValueError("上传的视频文件超过 200MB 限制")

        form = await request.form()
        fields: dict[str, str] = {}
        video_filename = ""
        for key, val in form.multi_items():
            if isinstance(val, UploadFile):
                if val.filename and key in ("video_file", "file") and tmp_video_path is None:
                    video_filename = val.filename
                    tmp_video_path = await _stream_upload_to_tempfile(
                        val, MAX_VIDEO_UPLOAD_BYTES, "200MB", suffix=Path(val.filename).suffix.lower() or ".mp4",
                    )
            else:
                fields[key] = str(val)

        if tmp_video_path is None:
            raise ValueError("缺少上传视频字段：video_file")
        task_id = extract_task_id(request, fields.get("task_id", ""))
        _parse_video_duration(fields.get("duration"), 60.0)
        extra_rules_raw = (fields.get("extra_rules") or "").strip()
        extra_rules = []
        if extra_rules_raw:
            try:
                extra_rules = _parse_extra_rules(json.loads(extra_rules_raw))
            except json.JSONDecodeError:
                extra_rules = [line.strip() for line in extra_rules_raw.splitlines() if line.strip()]

        async with get_video_semaphore():
            res = await diagnose_video_file_async(
                title=fields.get("title", ""), filename=video_filename, script_text=fields.get("script_text", ""),
                video_path=tmp_video_path, extra_rules=extra_rules, task_id=task_id, user_id=user["username"],
            )
        return json_resp(res)
    except ValueError as exc:
        logger.warning("视频诊断参数校验失败: task=%s type=%s", task_id, type(exc).__name__)
        track_event(
            "video_diagnose", status="invalid", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["username"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        logger.exception("视频诊断执行异常: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "video_diagnose", status="error", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["username"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": "视频诊断失败，请查看 logs/error.log"}, 500)
    finally:
        if form is not None:
            await form.close()
        if tmp_video_path is not None:
            tmp_video_path.unlink(missing_ok=True)


@router.post("/api/diagnosis/shooting-sheet")
async def api_generate_shooting_sheet(request: Request, user: CurrentUser):
    """基于定稿脚本与规则文档，由 LLM 生成拍摄执行清单。"""
    timer = Timer()
    task_id = extract_task_id(request)
    try:
        body = await read_json_object(request)
        task_id = extract_task_id(request, str(body.get("task_id") or ""))
        extra_rules = _parse_extra_rules(body.get("extra_rules"))
        res = await generate_shooting_sheet_async(
            script_text=str(body.get("script_text") or body.get("text") or ""),
            extra_rules=extra_rules, task_id=task_id, user_id=user["username"],
        )
        return json_resp(res)
    except ValueError as exc:
        return json_resp({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        logger.exception("生成拍摄执行清单失败: task=%s user_id=%d", task_id, user["id"])
        track_event(
            "shooting_sheet_generate", status="error", task_id=task_id, duration_ms=timer.elapsed_ms(),
            user_id=user["username"], error_type=type(exc).__name__,
        )
        return json_resp({"ok": False, "error": f"生成拍摄执行清单失败：{exc}"}, 500)
