"""规则分析统一数据契约、输入归一化、时间/轮次解析与版本常量（V2）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Any
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.core.question_rules import ALLOWED_QUESTION_TYPES, MAX_QUESTION_LENGTH, question_text_key

ALLOWED_SOURCE_MODES = ("mock", "crawler")
MAX_INTENT_LENGTH = 64
MISSING_INTENT_KEY = "missing_intent"

# 首版可调整保护上限：超过上限明确提示拆批，不静默丢弃或截断
MAX_SAMPLES_PER_RUN = 20
MAX_UNIQUE_VIDEOS_PER_RUN = 10
MAX_GROUP_PROMPT_CHARS = 120000
MAX_QUESTIONS_PER_RUN = 20

RUN_STATUSES = (
    "pending",
    "collecting",
    "analyzing",
    "summarizing",
    "completed",
    "partial",
    "failed",
)
TERMINAL_RUN_STATUSES = ("completed", "partial", "failed")

ALLOWED_RELEVANCE_STATUSES = ("relevant", "irrelevant", "unknown")
ALLOWED_EVIDENCE_SCOPES = ("title", "visual", "subtitle", "audio", "multimodal", "metadata")
ALLOWED_TEMPORAL_SCOPES = ("opening", "body", "ending", "global", "not_applicable")

# V2 版本号：使旧版缺陷画像与旧版评分结果自动失效，不冒充新版有效规则
PROFILE_SCHEMA_VERSION = 2
FEATURE_EXTRACT_PROMPT_VERSION = 2
RULE_SUMMARIZE_PROMPT_VERSION = 2
RULE_SCORING_VERSION = 2

# 业务默认时区（无时区时间按北京时间 UTC+8 解释）
BUSINESS_TZ = timezone(timedelta(hours=8))

_SAFE_MEDIA_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SENSITIVE_QUERY_KEYS = frozenset(
    {"token", "access_token", "auth", "authorization", "sig", "signature", "sign", "key", "api_key", "secret", "cookie", "x-amz-signature"}
)
_ROUND_NUM_RE = re.compile(r"(\d+)")

RAW_PAYLOAD_WHITELIST = frozenset(
    {
        "source_platform",
        "publish_platform",
        "video_id",
        "video_url",
        "media_ref",
        "title",
        "duration_sec",
        "published_at",
        "collected_at",
        "collect_round",
        "like_count",
        "comment_count",
        "collect_count",
        "account_name",
        "fans_count",
        "account_vertical",
        "question_text",
        "question_type",
        "intent",
    }
)


class RuleAnalysisError(RuntimeError):
    """规则分析业务/校验异常，携带稳定错误码和建议 HTTP 状态码。"""

    def __init__(self, message: str, *, code: str = "RULE_ANALYSIS_ERROR", status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def sanitize_url(value: Any) -> str | None:
    """移除 URL 中可能包含认证凭证的查询参数。"""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        if not parts.query:
            return raw[:1024]
        safe_pairs = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.strip().lower() not in _SENSITIVE_QUERY_KEYS
        ]
        cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(safe_pairs), parts.fragment))
        return cleaned[:1024]
    except Exception:
        return raw[:1024]


def parse_iso_timestamp_utc(value: Any) -> float | None:
    """统一解析 ISO/常见时间字符串为 UTC 时间戳（秒）；无时区按北京时间 UTC+8 处理。"""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    candidate = raw.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BUSINESS_TZ)
    return dt.astimezone(timezone.utc).timestamp()


def parse_round_order(value: Any) -> tuple[int, str]:
    """自然轮次排序键：提取末尾数字使 r10 > r9，无数字时退化为 (0, raw)。"""
    raw = str(value or "").strip()
    if not raw:
        return (0, "")
    matches = _ROUND_NUM_RE.findall(raw)
    if matches:
        return (int(matches[-1]), raw)
    return (0, raw)


def normalize_intent_label(value: Any) -> str:
    """仅统一全半角与空白，保留自由标签原意，不自动合并近义词。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RuleAnalysisError("intent 必须是字符串", code="invalid_intent", status_code=400)
    normalized = unicodedata.normalize("NFKC", value)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if len(normalized) > MAX_INTENT_LENGTH:
        raise RuleAnalysisError(
            f"intent 长度不能超过 {MAX_INTENT_LENGTH} 个字符",
            code="invalid_intent",
            status_code=400,
        )
    return normalized


def normalize_question_type(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw not in ALLOWED_QUESTION_TYPES:
        raise RuleAnalysisError(
            f"question_type 仅支持 {' / '.join(ALLOWED_QUESTION_TYPES)}",
            code="invalid_question_type",
            status_code=400,
        )
    return raw


def normalize_source_mode(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw not in ALLOWED_SOURCE_MODES:
        raise RuleAnalysisError(
            f"source_mode 仅支持 {' / '.join(ALLOWED_SOURCE_MODES)}",
            code="invalid_source_mode",
            status_code=400,
        )
    return raw


def validate_media_ref(value: Any) -> str:
    """只接受受控的素材标识符，拒绝任意本地路径或 URL。"""
    if not isinstance(value, str):
        raise RuleAnalysisError("media_ref 必须是字符串标识", code="invalid_media_ref", status_code=400)
    ref = value.strip()
    if not ref:
        return ""
    if "://" in ref or "/" in ref or "\\" in ref or ".." in ref or ":" in ref:
        raise RuleAnalysisError(
            "media_ref 不允许包含路径分隔符、相对路径或 URL，仅允许使用受控测试素材编号",
            code="invalid_media_ref",
            status_code=400,
        )
    if not _SAFE_MEDIA_REF_RE.fullmatch(ref):
        raise RuleAnalysisError(
            "media_ref 格式无效，仅允许字母、数字、点、下划线和短横线",
            code="invalid_media_ref",
            status_code=400,
        )
    return ref


def validate_request_key(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if not _SAFE_REQUEST_KEY_RE.fullmatch(raw):
        raise RuleAnalysisError(
            "Idempotency-Key 格式无效，仅允许 1~128 位字母、数字及 . _ : -",
            code="invalid_idempotency_key",
            status_code=400,
        )
    return raw


def _optional_non_negative_int(value: Any, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise RuleAnalysisError(f"{field_name} 必须是非负整数", code="invalid_sample", status_code=400)
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise RuleAnalysisError(f"{field_name} 必须是非负整数", code="invalid_sample", status_code=400) from exc
    if num < 0:
        raise RuleAnalysisError(f"{field_name} 不能为负数", code="invalid_sample", status_code=400)
    return num


def _optional_non_negative_float(value: Any, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise RuleAnalysisError(f"{field_name} 必须是非负数字", code="invalid_sample", status_code=400)
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise RuleAnalysisError(f"{field_name} 必须是非负数字", code="invalid_sample", status_code=400) from exc
    if num < 0:
        raise RuleAnalysisError(f"{field_name} 不能为负数", code="invalid_sample", status_code=400)
    return round(num, 3)


def _optional_str(value: Any, max_len: int = 512) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def sanitize_raw_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """仅保留排错需要的白名单字段，不保存凭证、原始二进制、敏感 URL 参数或本机绝对路径。"""
    if not isinstance(payload, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in payload.items():
        if k not in RAW_PAYLOAD_WHITELIST:
            continue
        if k == "video_url":
            clean[k] = sanitize_url(v)
        elif isinstance(v, (str, int, float, bool)) or v is None:
            clean[k] = v
    return clean


@dataclass
class QuestionSnapshot:
    text: str
    type: str
    intent: str
    normalized_intent: str
    intent_missing: bool
    question_key: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_questions_input(raw_questions: Any) -> list[QuestionSnapshot]:
    if not isinstance(raw_questions, list) or not raw_questions:
        raise RuleAnalysisError("questions 必须是非空数组", code="invalid_questions", status_code=400)
    if len(raw_questions) > MAX_QUESTIONS_PER_RUN:
        raise RuleAnalysisError(
            f"单次任务最多支持 {MAX_QUESTIONS_PER_RUN} 条提问词，请拆批提交",
            code="question_limit_exceeded",
            status_code=400,
        )

    out: list[QuestionSnapshot] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for idx, item in enumerate(raw_questions):
        if not isinstance(item, dict):
            raise RuleAnalysisError(f"questions[{idx}] 必须是对象", code="invalid_questions", status_code=400)
        text = str(item.get("text") or "").strip()
        if not text or len(text) > MAX_QUESTION_LENGTH:
            raise RuleAnalysisError(
                f"questions[{idx}].text 不能为空且不能超过 {MAX_QUESTION_LENGTH} 字",
                code="invalid_questions",
                status_code=400,
            )
        q_type = normalize_question_type(item.get("type"))
        intent = normalize_intent_label(item.get("intent"))
        q_key = question_text_key(text)
        if not q_key:
            raise RuleAnalysisError(f"questions[{idx}].text 缺少有效正文", code="invalid_questions", status_code=400)
        dedupe_key = (q_type, intent, q_key)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        out.append(
            QuestionSnapshot(
                text=text,
                type=q_type,
                intent=intent,
                normalized_intent=intent or MISSING_INTENT_KEY,
                intent_missing=not bool(intent),
                question_key=q_key,
            )
        )
    if not out:
        raise RuleAnalysisError("questions 缺少有效提问词", code="invalid_questions", status_code=400)
    return out


@dataclass
class CollectedVideoSample:
    """采集层与分析层之间的统一契约（只表达采集事实与元数据，不含分析结论）。"""

    question_text: str
    question_type: str
    intent: str
    video_id: str
    source_platform: str
    media_ref: str
    publish_platform: str | None = None
    video_url: str | None = None
    title: str | None = None
    duration_sec: float | None = None
    published_at: str | None = None
    collected_at: str | None = None
    collect_round: str | None = None
    like_count: int | None = None
    comment_count: int | None = None
    collect_count: int | None = None
    account_name: str | None = None
    fans_count: int | None = None
    account_vertical: str | None = None
    sample_key: str = ""
    raw_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.question_text = str(self.question_text or "").strip()
        self.question_type = normalize_question_type(self.question_type)
        self.intent = normalize_intent_label(self.intent)
        self.video_id = str(self.video_id or "").strip()[:128]
        self.source_platform = str(self.source_platform or "doubao").strip().lower()[:64] or "doubao"
        self.media_ref = validate_media_ref(self.media_ref) if self.media_ref else ""
        if not self.question_text:
            raise RuleAnalysisError("样本缺少 question_text", code="invalid_sample", status_code=400)
        if not self.video_id:
            raise RuleAnalysisError("样本缺少 video_id", code="invalid_sample", status_code=400)
        self.publish_platform = _optional_str(self.publish_platform, 64)
        self.video_url = sanitize_url(self.video_url)
        self.title = _optional_str(self.title, 512)
        self.duration_sec = _optional_non_negative_float(self.duration_sec, "duration_sec")
        self.published_at = _optional_str(self.published_at, 64)
        self.collected_at = _optional_str(self.collected_at, 64)
        self.collect_round = _optional_str(self.collect_round, 64)
        self.like_count = _optional_non_negative_int(self.like_count, "like_count")
        self.comment_count = _optional_non_negative_int(self.comment_count, "comment_count")
        self.collect_count = _optional_non_negative_int(self.collect_count, "collect_count")
        self.account_name = _optional_str(self.account_name, 128)
        self.fans_count = _optional_non_negative_int(self.fans_count, "fans_count")
        self.account_vertical = _optional_str(self.account_vertical, 128)
        self.raw_payload = sanitize_raw_payload(self.raw_payload)
        if not self.sample_key:
            self.sample_key = build_sample_key(
                question_text=self.question_text,
                question_type=self.question_type,
                intent=self.intent,
                source_platform=self.source_platform,
                video_id=self.video_id,
                collect_round=self.collect_round or "",
            )

    @property
    def normalized_intent(self) -> str:
        return self.intent or MISSING_INTENT_KEY

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SingleVideoFeatures:
    """单视频客观内容特征契约（不含标题/提问/互动等外部变量）。"""

    facts: dict[str, Any]
    opening_3_5s: dict[str, Any] | None
    body_structure: dict[str, Any] | None
    core_claims: list[dict[str, Any]]
    ending_style: dict[str, Any] | None
    proof_and_credibility: dict[str, Any]
    visual_and_subtitle: dict[str, Any] | None
    content_type: str | None
    editing_pace: dict[str, Any] | None
    dynamic_features: list[dict[str, Any]]
    extract_model: str = ""
    evidence_selection: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RuleAnalysisGroupResult:
    """单分组共性规则分析结果契约。"""

    group_key: str
    question_type: str
    intent: str
    intent_status: str
    status: str
    sample_tier: str
    questions: list[str]
    valid_video_count: int
    relevant_video_count: int
    irrelevant_video_count: int
    unknown_relevance_video_count: int
    failed_video_count: int
    external_stats: dict[str, Any]
    relevant_external_stats: dict[str, Any]
    relevance_assessments: list[dict[str, Any]]
    irrelevant_videos: list[dict[str, Any]]
    unknown_relevance_videos: list[dict[str, Any]]
    common_rules: list[dict[str, Any]]
    dynamic_rules: list[dict[str, Any]]
    filtered_candidate_count: int
    summarize_model: str
    prompt_version: int
    scoring_version: int
    notice: str = ""
    single_observation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if data.get("single_observation") is None:
            data.pop("single_observation", None)
        return data


def build_sample_key(
    *,
    question_text: str,
    question_type: str,
    intent: str,
    source_platform: str,
    video_id: str,
    collect_round: str = "",
) -> str:
    """按来源记录键生成稳定 sample_key，用于同一 run 内的重复投递去重。"""
    payload = [
        source_platform.strip().lower(),
        video_id.strip(),
        question_type.strip().lower(),
        normalize_intent_label(intent),
        question_text_key(question_text),
        collect_round.strip(),
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]


def normalize_mock_samples_input(raw_samples: Any) -> list[dict[str, Any]] | None:
    """校验并白名单过滤 mock 模式下客户端可选提交的 samples[]。

    明确保留 None（使用服务端默认模拟清单）与 []（明确指定空样本）的区别。
    """
    if raw_samples is None:
        return None
    if not isinstance(raw_samples, list):
        raise RuleAnalysisError("samples 必须是数组", code="invalid_samples", status_code=400)
    if len(raw_samples) > MAX_SAMPLES_PER_RUN:
        raise RuleAnalysisError(
            f"单次最多提交 {MAX_SAMPLES_PER_RUN} 条采集关联，请拆批提交",
            code="sample_limit_exceeded",
            status_code=400,
        )
    forbidden_keys = {"local_path", "file_path", "path", "abs_path", "download_url", "token", "cookie", "authorization"}
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_samples):
        if not isinstance(item, dict):
            raise RuleAnalysisError(f"samples[{idx}] 必须是对象", code="invalid_samples", status_code=400)
        bad_keys = sorted(forbidden_keys.intersection({str(k).lower() for k in item.keys()}))
        if bad_keys:
            raise RuleAnalysisError(
                f"samples[{idx}] 不允许传入受限字段: {', '.join(bad_keys)}，请仅使用受控 media_ref",
                code="forbidden_sample_field",
                status_code=400,
            )
        if "media_ref" in item and item["media_ref"] is not None:
            validate_media_ref(item["media_ref"])
        cleaned.append(sanitize_raw_payload(item))
    return cleaned


def compute_request_hash(
    *,
    task_id: str,
    source_mode: str,
    questions: list[QuestionSnapshot],
    samples: list[dict[str, Any]] | None,
) -> str:
    """计算规范化请求摘要，严格区分 samples=None 与 samples=[]。"""
    canonical = {
        "task_id": task_id,
        "source_mode": source_mode,
        "questions": [q.to_dict() for q in questions],
        "samples_provided": samples is not None,
        "samples": samples if samples is not None else None,
    }
    return hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
