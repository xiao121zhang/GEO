import asyncio
from contextvars import ContextVar, Token
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import sys
import weakref

import config

_request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
_llm_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
_doc_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()

LOG_FORMAT = "%(asctime)s [%(levelname)s] [req=%(request_id)s] [%(filename)s:%(lineno)d %(funcName)s] %(message)s"
LOG_MAX_BYTES = 5 * 1024 * 1024  # 单文件 5MB
LOG_BACKUP_COUNT = 7
EVENTS_MAX_BYTES = 10 * 1024 * 1024  # 埋点单文件 10MB
EVENTS_BACKUP_COUNT = 14
_EVENT_LOGGER_NAME = "geo.events"


class RequestIdFilter(logging.Filter):
    """自动为每条日志注入当前请求的 request_id。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get()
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


def track_event(
    event: str,
    *,
    status: str = "ok",
    task_id: str = "",
    duration_ms: int | None = None,
    **props,
) -> None:
    """写入结构化 JSONL 业务埋点（logs/events.jsonl），专用于后续统计分析。

    内部异常静默兜底，绝不阻塞或影响主业务流程。
    """
    try:
        event_logger = logging.getLogger(_EVENT_LOGGER_NAME)
        if not event_logger.handlers:
            return
        record: dict = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "event": event,
            "request_id": get_request_id(),
            "task_id": task_id or "",
            "status": status,
        }
        if duration_ms is not None:
            record["duration_ms"] = int(duration_ms)
        if props:
            record["props"] = props
        event_logger.info(json.dumps(record, ensure_ascii=False, default=str))
    except Exception:
        pass


def setup_runtime() -> None:
    """初始化运行目录、分层滚动日志（控制台 + app.log + error.log）与结构化埋点（events.jsonl）。"""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_dir = config.get_active_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for old_handler in list(root_logger.handlers):
        old_handler.close()
    root_logger.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT)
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
    error_file_handler.setFormatter(formatter)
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
