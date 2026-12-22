"""提问词推荐、同步和持久化共用的规则。"""

import unicodedata

ALLOWED_QUESTION_TYPES = ("generic", "brand")
ALLOWED_COUNTS = (3, 5, 10)
STANDARD_INTENTS = ("购买决策", "产品对比", "功能了解", "场景适配", "痛点避坑", "价格预算", "操作指导", "故障解决")
DEFAULT_QUESTION_TYPE = "generic"
DEFAULT_COUNT = 5
MAX_QUESTION_LENGTH = 255
AI_QUESTION_SOURCE = "AI 智能推荐"
MANUAL_QUESTION_SOURCE = "手动上传"
_AI_SOURCE_ALIASES = (AI_QUESTION_SOURCE, "智能推荐", "系统推荐")


def question_text_key(text: str) -> str:
    """仅用于判重，不改正文；与前端一致地统一全半角、大小写并忽略空白和标点。"""
    normalized_text = unicodedata.normalize("NFKC", text).lower()
    return "".join(
        char for char in normalized_text
        if not char.isspace() and char != "\ufeff" and not unicodedata.category(char).startswith("P")
    )


def normalize_question_source(value: object, default_source: str) -> str:
    source = str(value or "").strip()
    if not source:
        return default_source
    return AI_QUESTION_SOURCE if source in _AI_SOURCE_ALIASES else MANUAL_QUESTION_SOURCE
