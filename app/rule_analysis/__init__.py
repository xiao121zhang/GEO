"""规则分析模块：采集契约、单视频结构化解析、按类型与意图分组汇总共性规则。"""

from .collector import (
    CollectorError,
    DoubaoCrawlerProvider,
    MockCollectorProvider,
    VideoCollectorProvider,
    get_collector_provider,
)
from .schemas import (
    ALLOWED_QUESTION_TYPES,
    ALLOWED_SOURCE_MODES,
    MAX_GROUP_PROMPT_CHARS,
    MAX_INTENT_LENGTH,
    MAX_SAMPLES_PER_RUN,
    MAX_UNIQUE_VIDEOS_PER_RUN,
    MISSING_INTENT_KEY,
    RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    CollectedVideoSample,
    RuleAnalysisError,
)

__all__ = [
    "ALLOWED_QUESTION_TYPES",
    "ALLOWED_SOURCE_MODES",
    "CollectedVideoSample",
    "CollectorError",
    "DoubaoCrawlerProvider",
    "MAX_GROUP_PROMPT_CHARS",
    "MAX_INTENT_LENGTH",
    "MAX_SAMPLES_PER_RUN",
    "MAX_UNIQUE_VIDEOS_PER_RUN",
    "MISSING_INTENT_KEY",
    "MockCollectorProvider",
    "RUN_STATUSES",
    "RuleAnalysisError",
    "TERMINAL_RUN_STATUSES",
    "VideoCollectorProvider",
    "get_collector_provider",
]
