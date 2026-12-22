"""请求和存储层共用的任务标识规则。"""

DEFAULT_TASK_ID = "default"
MAX_TASK_ID_LENGTH = 64


def normalize_task_id(task_id: str | None) -> str:
    cleaned = (task_id or "").strip()[:MAX_TASK_ID_LENGTH]
    return cleaned or DEFAULT_TASK_ID
