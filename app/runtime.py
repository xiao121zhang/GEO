import asyncio
from contextvars import ContextVar, Token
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
    """获取当前事件循环的 LLM 并发信号量（默认甜点值 6）。"""
    loop = asyncio.get_running_loop()
    sem = _llm_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.LLM_MAX_CONCURRENCY)
        _llm_semaphores[loop] = sem
    return sem


def get_doc_semaphore() -> asyncio.Semaphore:
    """获取当前事件循环的文档解析并发信号量（默认甜点值 3）。"""
    loop = asyncio.get_running_loop()
    sem = _doc_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(config.DOC_PARSE_CONCURRENCY)
        _doc_semaphores[loop] = sem
    return sem


def setup_runtime() -> None:
    """初始化运行目录与分层滚动日志（控制台 + app.log + error.log）。"""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)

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
        config.LOG_DIR / "app.log",
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    app_file_handler.setLevel(logging.INFO)
    app_file_handler.setFormatter(formatter)
    app_file_handler.addFilter(req_filter)

    error_file_handler = RotatingFileHandler(
        config.LOG_DIR / "error.log",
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
