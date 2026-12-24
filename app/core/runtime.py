import asyncio
from contextvars import ContextVar, Token
from datetime import datetime
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import traceback
import weakref

import config

_request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
_llm_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)
_doc_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)
_video_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)

LOG_FORMAT = "%(asctime)s [%(levelname)s] [req=%(request_id)s] [%(filename)s:%(lineno)d %(funcName)s] %(message)s"
LOG_MAX_BYTES = 5 * 1024 * 1024  # 单文件 5MB
LOG_BACKUP_COUNT = 7
EVENTS_MAX_BYTES = 10 * 1024 * 1024  # 埋点单文件 10MB
EVENTS_BACKUP_COUNT = 14
_EVENT_LOGGER_NAME = "geo.events"


logger = logging.getLogger(__name__)
_SECRET_FIELD = re.compile(
    r"password|passwd|pwd|token|authorization|cookie|secret|api[_-]?key|id[_-]?card|id[_-]?number|"
    r"phone|mobile|username|身份证|密码|密钥|令牌|手机号",
    re.I,
)
_SECRET_VALUE = re.compile(
    r"(?i)\b(?:bearer|basic)\s+[^\s,;]+|\bsk-[\w-]+|\beyJ[\w-]+\.[\w-]+\.[\w-]+|"
    r"(?<!\d)(?:\d{17}[\dX]|\d{15}|1[3-9]\d{9})(?!\d)|"
    r"(?:password|passwd|pwd|(?:access[_-]?|refresh[_-]?)?token|authorization|cookie|secret|api[_-]?key|密码|密钥|令牌)"
    r"""[\"']?\s*[:=：]\s*(?:[\"'][^\"']*[\"']|[^,;\r\n]+)""",
)


def log_ref(value: str) -> str:
    """只在日志中使用短标识，不记录原始用户名或文件名。"""
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12] if value else "-"


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """原子写入文本文件：先写同目录临时文件再 os.replace，避免并发或异常导致半截缓存文件。"""
    if not isinstance(path, (str, os.PathLike)):
        path.write_text(content, encoding=encoding)
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(content)
            fh.flush()
        for attempt in range(4):
            try:
                os.replace(tmp_path, target)
                tmp_path = None
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _redact(text: str) -> str:
    return _SECRET_VALUE.sub("[REDACTED]", text).replace("\r", r"\r").replace("\n", r"\n")


def _safe_prop(value, key: str = ""):
    if key in {"file_ext", "ref_ext"} and not re.fullmatch(r"\.[a-z0-9]{1,5}", str(value)):
        return "other" if value else ""
    if _SECRET_FIELD.search(key) or key.lower() in {
        "text",
        "title",
        "filename",
        "file_name",
        "body",
        "content",
        "prompt",
        "messages",
        "headers",
        "target_question",
    }:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: _safe_prop(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_prop(v) for v in value]
    if isinstance(value, str):
        return log_ref(value) if key == "user_id" else _redact(value)
    if isinstance(value, int) and _SECRET_VALUE.fullmatch(str(value)):
        return "[REDACTED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return type(value).__name__


class SafeFormatter(logging.Formatter):
    def __init__(self, fmt: str | None = None, *, include_exc_detail: bool = False):
        super().__init__(fmt)
        self.include_exc_detail = include_exc_detail

    def formatMessage(self, record):
        record.message = _redact(record.message)
        return super().formatMessage(record)

    def formatException(self, exc_info):
        # 保留调用栈位置；error.log 启用 include_exc_detail 时附加脱敏截断后的异常原因便于排障。
        _, exc, tb = exc_info
        traces = []
        seen = set()
        while exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            lines = ["Traceback (most recent call last):"]
            for frame, line in traceback.walk_tb(tb):
                code = frame.f_code
                lines.append('  File "%s", line %d, in %s' % (Path(code.co_filename).name, line, code.co_name))
            exc_line = type(exc).__name__
            if self.include_exc_detail:
                detail = _redact(str(exc)).strip()
                if detail:
                    exc_line = f"{exc_line}: {detail[:300]}"
            lines.append(exc_line)
            traces.append("\n".join(lines))
            exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
            tb = exc.__traceback__ if exc is not None else None
        return "\n".join(reversed(traces))


class RequestIdFilter(logging.Filter):
    """自动为每条日志注入当前请求的 request_id，并过滤底层 HTTP 客户端的 INFO 噪音。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING and record.name.split(".", 1)[0] in ("httpx", "httpcore", "openai"):
            return False
        record.request_id = _redact(_request_id_var.get())
        record.stack_info = None  # 不打印含源码的调试栈；异常栈由 SafeFormatter 统一输出。
        record.exc_text = None  # 不复用第三方 handler 缓存的原始异常文本
        return True


def set_request_id(request_id: str) -> Token:
    return _request_id_var.set(request_id or "-")


def reset_request_id(token: Token) -> None:
    _request_id_var.reset(token)


def get_request_id() -> str:
    return _request_id_var.get()


def get_llm_semaphore() -> asyncio.Semaphore:
    """获取当前事件循环的 LLM 并发信号量（默认 20）。"""
    loop = asyncio.get_running_loop()
    sem = _llm_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.LLM_MAX_CONCURRENCY)
        _llm_semaphores[loop] = sem
    return sem


def get_doc_semaphore() -> asyncio.Semaphore:
    """获取当前事件循环的文档解析并发信号量（默认 4）。"""
    loop = asyncio.get_running_loop()
    sem = _doc_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.DOC_PARSE_CONCURRENCY)
        _doc_semaphores[loop] = sem
    return sem


def get_video_semaphore() -> asyncio.Semaphore:
    """限制同一进程内同时执行的完整视频诊断任务，保护内存与转码资源。"""
    loop = asyncio.get_running_loop()
    sem = _video_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.VIDEO_REQUEST_CONCURRENCY)
        _video_semaphores[loop] = sem
    return sem


def track_event(
    event: str,
    *,
    status: str = "ok",
    task_id: str = "",
    duration_ms: int | None = None,
    **props,
) -> None:
    """写入结构化 JSONL 业务埋点（logs/events.jsonl），专用于后续统计分析。

    内部异常只写运行日志兜底，绝不阻塞或影响主业务流程。
    """
    try:
        event_logger = logging.getLogger(_EVENT_LOGGER_NAME)
        if not event_logger.handlers:
            return
        record: dict = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "event": _redact(event),
            "request_id": _redact(get_request_id()),
            "task_id": _redact(task_id or ""),
            "status": _redact(status),
        }
        if duration_ms is not None:
            record["duration_ms"] = int(duration_ms)
        if props:
            record["props"] = _safe_prop(props)
        event_logger.info("%s", json.dumps(record, ensure_ascii=False))
    except Exception:
        logger.exception("业务埋点写入失败: event=%s", event)


def setup_runtime() -> None:
    """初始化运行目录、分层滚动日志（控制台 + app.log + error.log）与结构化埋点（events.jsonl）。"""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_dir = config.get_active_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)

    logging.raiseExceptions = False  # 日志写入失败时禁止标准库向 stderr 转储原始参数。
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for old_handler in list(root_logger.handlers):
        old_handler.close()
    root_logger.handlers.clear()

    # 不记录 HTTP SDK 原始 URL、响应体、重试明细，统一由业务边界记录安全摘要。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    formatter = SafeFormatter(LOG_FORMAT)
    error_formatter = SafeFormatter(LOG_FORMAT, include_exc_detail=True)
    req_filter = RequestIdFilter()

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(req_filter)

    app_file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    app_file_handler.setLevel(logging.INFO)
    app_file_handler.setFormatter(formatter)
    app_file_handler.addFilter(req_filter)

    error_file_handler = RotatingFileHandler(
        log_dir / "error.log",
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    error_file_handler.setLevel(logging.ERROR)
    error_file_handler.setFormatter(error_formatter)
    error_file_handler.addFilter(req_filter)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(app_file_handler)
    root_logger.addHandler(error_file_handler)

    # 独立结构化埋点 logger（JSONL 格式，不向 root 传播，不污染运行日志）
    event_logger = logging.getLogger(_EVENT_LOGGER_NAME)
    event_logger.setLevel(logging.INFO)
    event_logger.propagate = False
    for old_handler in list(event_logger.handlers):
        old_handler.close()
    event_logger.handlers.clear()

    event_handler = RotatingFileHandler(
        log_dir / "events.jsonl",
        maxBytes=EVENTS_MAX_BYTES,
        backupCount=EVENTS_BACKUP_COUNT,
        encoding="utf-8",
    )
    event_handler.setLevel(logging.INFO)
    event_handler.setFormatter(logging.Formatter("%(message)s"))
    event_logger.addHandler(event_handler)
