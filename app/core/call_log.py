"""合并同一次业务操作中的并发模型请求、分页处理及重试日志。"""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
from threading import Lock
import time

logger = logging.getLogger(__name__)

_OPERATION_LABELS: dict[str, str] = {
    "pdf_vision": "PDF 视觉识别",
    "image_vision": "图片内容识别",
    "rule_compile": "规则文档编译",
    "reference_compile": "参考资料提纯",
    "script_generate": "脚本生成",
    "script_diag": "脚本诊断",
    "shooting_sheet": "拍摄清单生成",
    "video_capture": "视频双轨取证",
    "video_final_review": "视频终审",
    "model": "模型调用",
}


def _op_label(operation: str) -> str:
    return _OPERATION_LABELS.get(operation, operation)


@dataclass(frozen=True)
class ModelAttempt:
    model: str
    duration_ms: int
    error_type: str


class _Batch:
    def __init__(self, *, label: str = "", task_id: str = "-", size: int = 1):
        self.lock = Lock()
        self.label = label
        self.task_id = task_id
        self.size = size
        self.counts = Counter()
        self.errors = Counter()
        self.first_error = None


_current: ContextVar[_Batch | None] = ContextVar("log_batch", default=None)


def count_metric(name: str, value: int = 1) -> None:
    """只接受固定分类名或配置的模型名，不传请求原文及异常信息。"""
    batch = _current.get()
    if batch is not None:
        milestone = 0
        with batch.lock:
            batch.counts[name] += value
            if name == "responses" and batch.size >= 15:
                done = batch.counts["responses"]
                if done > 0 and done < batch.size and done % 10 == 0:
                    milestone = done
        if milestone:
            logger.info("批量处理进度 [%s]: task=%s 已完成 %d/%d", batch.label, batch.task_id, milestone, batch.size)


def record_failure(stage: str, exc: Exception) -> None:
    batch = _current.get()
    if batch is None:
        logger.error("处理失败: stage=%s", stage, exc_info=exc)
        return
    with batch.lock:
        batch.errors[stage] += 1
        if batch.first_error is None:
            batch.first_error = exc


@contextmanager
def call_batch(operation: str, *, size: int = 1, task_id: str = "-", model: str = "-", external: bool = True):
    """单次调用写一对摘要；嵌套调用复用外层批次，错误计数并保留首个堆栈。"""
    parent = _current.get()
    if parent is not None:
        yield parent.counts
        return
    label = _op_label(operation)
    batch = _Batch(label=label, task_id=task_id, size=size)
    token = _current.set(batch)
    started = time.perf_counter()
    if external:
        logger.info("外部调用开始 [%s]: operation=%s task=%s size=%d model=%s", label, operation, task_id, size, model)
    completed = False
    try:
        yield batch.counts
        completed = True
    except Exception as exc:
        if not batch.errors:
            record_failure(operation, exc)
        raise
    finally:
        _current.reset(token)
        elapsed = int((time.perf_counter() - started) * 1000)
        if batch.errors:
            logger.error(
                "调用或处理失败 [%s]: operation=%s task=%s errors=%s",
                label,
                operation,
                task_id,
                dict(batch.errors),
                exc_info=batch.first_error,
            )
            batch.first_error = None  # 释放可能引用大文件的异常栈。
        counts = batch.counts
        if counts["retries"] or counts["rate_limited"] or counts["fallbacks"]:
            logger.warning(
                "调用重试、限流或降级 [%s]: operation=%s task=%s retries=%d rate_limited=%d fallbacks=%d",
                label,
                operation,
                task_id,
                counts["retries"],
                counts["rate_limited"],
                counts["fallbacks"],
            )
        if external:
            status = "partial" if batch.errors or counts["failed_pages"] else "ok"
            if (
                not completed
                or (batch.errors and not counts["responses"])
                or (size and counts["failed_pages"] == size)
            ):
                status = "error"
            logger.info(
                "外部调用结束 [%s]: operation=%s task=%s status=%s requests=%d responses=%d duration_ms=%d metrics=%s",
                label,
                operation,
                task_id,
                status,
                counts["requests"],
                counts["responses"],
                elapsed,
                dict(counts),
            )


@contextmanager
def model_request(model: str, attempts: list[ModelAttempt] | None = None):
    """在 SDK 边界计数，不记录 URL、请求头、提示词、图片或响应正文。"""
    with call_batch("model", model=model):
        count_metric("requests")
        count_metric(f"model:{model}")
        started = time.perf_counter()
        error_type = ""
        try:
            yield
        except Exception as exc:
            error_type = type(exc).__name__
            record_failure(model, exc)
            raise
        else:
            count_metric("responses")
        finally:
            if attempts is not None:
                elapsed = int((time.perf_counter() - started) * 1000)
                attempts.append(ModelAttempt(model, elapsed, error_type))
