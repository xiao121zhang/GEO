"""视频采集接入层：统一抽象、受控 Mock 数据源与预留豆包爬虫适配入口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import config
from app.core.question_rules import question_text_key

from .schemas import (
    CollectedVideoSample,
    MAX_SAMPLES_PER_RUN,
    QuestionSnapshot,
    RuleAnalysisError,
    normalize_intent_label,
    normalize_question_type,
    sanitize_raw_payload,
    validate_media_ref,
)

DEFAULT_FIXTURES_DIR = config.ROOT_DIR / "reports" / "real_model_qa_20261222" / "live_verified" / "fixtures"

# 受控测试素材注册表：仅允许通过编号引用服务端受控媒体，绝不接受客户端任意路径或 URL 自动下载
CONTROLLED_MEDIA_REGISTRY: dict[str, Path] = {
    "voiced": DEFAULT_FIXTURES_DIR / "voiced.mp4",
    "silent": DEFAULT_FIXTURES_DIR / "silent.mp4",
    "no_audio": DEFAULT_FIXTURES_DIR / "no-audio.mp4",
    "bad": DEFAULT_FIXTURES_DIR / "bad.mp4",
}

# 默认服务端受控模拟清单（用于省略 samples[] 时的固定映射）
DEFAULT_MOCK_MANIFEST: list[dict[str, Any]] = [
    {
        "match_question_type": "generic",
        "video_id": "mock_doubao_voiced_01",
        "source_platform": "doubao",
        "publish_platform": "douyin",
        "media_ref": "voiced",
        "video_url": "https://www.douyin.com/video/mock_doubao_voiced_01",
        "title": "家用空调选购避坑：一级能效与核心参数实测对比",
        "duration_sec": None,
        "published_at": "2026-12-10T10:00:00+08:00",
        "collect_round": "mock-r1",
        "like_count": 1280,
        "comment_count": 94,
        "account_name": "家电参数实验室",
        "fans_count": None,
        "account_vertical": None,
    },
    {
        "match_question_type": "generic",
        "video_id": "mock_doubao_silent_02",
        "source_platform": "doubao",
        "publish_platform": "douyin",
        "media_ref": "silent",
        "video_url": "https://www.douyin.com/video/mock_doubao_silent_02",
        "title": "2026客厅空调怎么选？三步看懂风量与噪音表现",
        "duration_sec": None,
        "published_at": "2026-12-12T15:30:00+08:00",
        "collect_round": "mock-r1",
        "like_count": 860,
        "comment_count": 41,
        "account_name": "装修电器清单",
        "fans_count": None,
        "account_vertical": None,
    },
    {
        "match_question_type": "brand",
        "video_id": "mock_doubao_noaudio_03",
        "source_platform": "doubao",
        "publish_platform": "douyin",
        "media_ref": "no_audio",
        "video_url": "https://www.douyin.com/video/mock_doubao_noaudio_03",
        "title": "品牌旗舰机型实拍：外观工艺与核心卖点展示",
        "duration_sec": None,
        "published_at": "2026-12-14T19:20:00+08:00",
        "collect_round": "mock-r1",
        "like_count": 530,
        "comment_count": 22,
        "account_name": "品牌体验官",
        "fans_count": None,
        "account_vertical": None,
    },
]


class CollectorError(RuleAnalysisError):
    """采集接入层异常。"""


def resolve_controlled_media_path(
    media_ref: str,
    *,
    registry: dict[str, Path] | None = None,
) -> Path | None:
    """根据受控 media_ref 解析服务端本地测试媒体路径；未注册或文件不存在返回 None。"""
    clean_ref = validate_media_ref(media_ref)
    if not clean_ref:
        return None
    active_registry = registry if registry is not None else CONTROLLED_MEDIA_REGISTRY
    candidate = active_registry.get(clean_ref)
    if candidate is None:
        return None
    resolved = Path(candidate).resolve()
    if not resolved.exists() or not resolved.is_file():
        return None
    return resolved


class VideoCollectorProvider(ABC):
    """采集提供方统一抽象：上游爬虫协议变化只隔离在实现类中。"""

    source_mode: str = "mock"

    @abstractmethod
    def ensure_configured(self) -> None:
        """检查采集源是否可用；不可用时抛出 CollectorError（创建任务前调用，不触发实际采集）。"""
        raise NotImplementedError

    @abstractmethod
    async def collect_samples(
        self,
        *,
        task_id: str,
        questions: list[QuestionSnapshot],
        mock_samples: list[dict[str, Any]] | None = None,
    ) -> list[CollectedVideoSample]:
        raise NotImplementedError

    @abstractmethod
    def resolve_media(self, media_ref: str) -> Path | None:
        """解析受控媒体引用为服务端本地媒体路径；未定位时返回 None。"""
        raise NotImplementedError


def _match_question_snapshot(
    raw_item: dict[str, Any],
    questions: list[QuestionSnapshot],
) -> QuestionSnapshot:
    """校验样本必须匹配本轮问题快照，类型与意图以问题快照为准。"""
    q_text = str(raw_item.get("question_text") or "").strip()
    q_key = question_text_key(q_text)
    if not q_key:
        raise CollectorError("样本缺少 question_text，无法匹配本轮提问词", code="sample_question_mismatch", status_code=400)

    raw_type = str(raw_item.get("question_type") or "").strip().lower()
    has_intent = "intent" in raw_item and raw_item.get("intent") is not None
    raw_intent = normalize_intent_label(raw_item.get("intent")) if has_intent else None

    exact_matches: list[QuestionSnapshot] = []
    text_matches: list[QuestionSnapshot] = []
    for q in questions:
        if q.question_key != q_key:
            continue
        text_matches.append(q)
        if raw_type and q.type != raw_type:
            continue
        if raw_intent is not None and q.intent != raw_intent:
            continue
        exact_matches.append(q)

    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1:
        raise CollectorError(
            f"样本提问词「{q_text}」匹配到多条问题快照，请显式指定 question_type 与 intent",
            code="sample_question_ambiguous",
            status_code=400,
        )
    if len(text_matches) == 1 and not raw_type and raw_intent is None:
        return text_matches[0]
    raise CollectorError(
        f"样本提问词「{q_text}」未在本轮问题快照中，或类型/意图不匹配",
        code="sample_question_mismatch",
        status_code=400,
    )


class MockCollectorProvider(VideoCollectorProvider):
    """服务端受控模拟数据源：支持显式 samples[] 匹配或受控清单固定映射。"""

    source_mode = "mock"

    def __init__(
        self,
        *,
        manifest: list[dict[str, Any]] | None = None,
        manifest_path: Path | None = None,
        media_registry: dict[str, Path] | None = None,
    ) -> None:
        self._manifest = manifest
        self._manifest_path = manifest_path
        self._media_registry = media_registry if media_registry is not None else CONTROLLED_MEDIA_REGISTRY

    def _load_manifest(self) -> list[dict[str, Any]]:
        if self._manifest is not None:
            return list(self._manifest)
        if self._manifest_path and self._manifest_path.exists():
            data = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        return list(DEFAULT_MOCK_MANIFEST)

    def ensure_configured(self) -> None:
        return None

    def resolve_media(self, media_ref: str) -> Path | None:
        return resolve_controlled_media_path(media_ref, registry=self._media_registry)

    async def collect_samples(
        self,
        *,
        task_id: str,
        questions: list[QuestionSnapshot],
        mock_samples: list[dict[str, Any]] | None = None,
    ) -> list[CollectedVideoSample]:
        collected_now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        samples: list[CollectedVideoSample] = []

        if mock_samples is not None:
            for item in mock_samples:
                q_snap = _match_question_snapshot(item, questions)
                media_ref = validate_media_ref(item.get("media_ref") or "") if item.get("media_ref") else ""
                if media_ref and media_ref not in self._media_registry:
                    # 未注册的素材编号仍允许在执行期记为缺媒体，但禁止路径穿越（validate_media_ref 已拦截）
                    pass
                raw_copy = sanitize_raw_payload(item)
                samples.append(
                    CollectedVideoSample(
                        question_text=q_snap.text,
                        question_type=q_snap.type,
                        intent=q_snap.intent,
                        video_id=str(item.get("video_id") or "").strip(),
                        source_platform=str(item.get("source_platform") or "doubao").strip().lower(),
                        publish_platform=item.get("publish_platform"),
                        media_ref=media_ref,
                        video_url=item.get("video_url"),
                        title=item.get("title"),
                        duration_sec=item.get("duration_sec"),
                        published_at=item.get("published_at"),
                        collected_at=item.get("collected_at") or collected_now,
                        collect_round=item.get("collect_round") or "mock-r1",
                        like_count=item.get("like_count"),
                        comment_count=item.get("comment_count"),
                        collect_count=item.get("collect_count"),
                        account_name=item.get("account_name"),
                        fans_count=item.get("fans_count"),
                        account_vertical=item.get("account_vertical"),
                        raw_payload=raw_copy,
                    )
                )
        else:
            manifest = self._load_manifest()
            for q_snap in questions:
                for entry in manifest:
                    match_text = str(entry.get("match_question_text") or "").strip()
                    match_type = str(entry.get("match_question_type") or "").strip().lower()
                    match_intent = entry.get("match_intent")
                    if match_text and question_text_key(match_text) != q_snap.question_key:
                        continue
                    if match_type and match_type != q_snap.type:
                        continue
                    if match_intent is not None and normalize_intent_label(match_intent) != q_snap.intent:
                        continue
                    raw_copy = sanitize_raw_payload(
                        {
                            **entry,
                            "question_text": q_snap.text,
                            "question_type": q_snap.type,
                            "intent": q_snap.intent,
                        }
                    )
                    samples.append(
                        CollectedVideoSample(
                            question_text=q_snap.text,
                            question_type=q_snap.type,
                            intent=q_snap.intent,
                            video_id=str(entry.get("video_id") or "").strip(),
                            source_platform=str(entry.get("source_platform") or "doubao").strip().lower(),
                            publish_platform=entry.get("publish_platform"),
                            media_ref=str(entry.get("media_ref") or "").strip(),
                            video_url=entry.get("video_url"),
                            title=entry.get("title"),
                            duration_sec=entry.get("duration_sec"),
                            published_at=entry.get("published_at"),
                            collected_at=entry.get("collected_at") or collected_now,
                            collect_round=entry.get("collect_round") or "mock-r1",
                            like_count=entry.get("like_count"),
                            comment_count=entry.get("comment_count"),
                            collect_count=entry.get("collect_count"),
                            account_name=entry.get("account_name"),
                            fans_count=entry.get("fans_count"),
                            account_vertical=entry.get("account_vertical"),
                            raw_payload=raw_copy,
                        )
                    )

        if len(samples) > MAX_SAMPLES_PER_RUN:
            raise CollectorError(
                f"本轮匹配到 {len(samples)} 条采集关联，超过上限 {MAX_SAMPLES_PER_RUN} 条，请拆批提交",
                code="sample_limit_exceeded",
                status_code=400,
            )
        return samples


class DoubaoCrawlerProvider(VideoCollectorProvider):
    """豆包爬虫采集适配实现：从 geo_douyin_links 读取同事 B 已拉取并下载 MP4 的记录。"""

    source_mode = "crawler"

    def __init__(self, *, base_url: str | None = None, api_token: str | None = None, media_dir: Path | None = None) -> None:
        self.base_url = (base_url if base_url is not None else config.CRAWLER_DOUYIN_STATS_URL or "").strip()
        self.api_token = (api_token if api_token is not None else config.CRAWLER_DOUYIN_STATS_API_KEY or "").strip()
        self.media_dir = Path(media_dir) if media_dir is not None else config.CRAWLER_MEDIA_DIR

    @staticmethod
    def map_crawler_record(raw_record: dict[str, Any], question: QuestionSnapshot) -> CollectedVideoSample:
        """将 geo_douyin_links / 同事 B 采集记录映射为统一的 CollectedVideoSample。"""
        duration_sec = raw_record.get("duration_sec")
        if duration_sec is None and raw_record.get("duration_ms"):
            duration_sec = round(float(raw_record["duration_ms"]) / 1000.0, 2)
        video_id = str(raw_record.get("aweme_id") or raw_record.get("video_id") or raw_record.get("id") or "").strip()
        return CollectedVideoSample(
            question_text=question.text,
            question_type=normalize_question_type(question.type),
            intent=question.intent,
            video_id=video_id,
            source_platform=str(raw_record.get("source_platform") or "doubao").strip().lower(),
            publish_platform=raw_record.get("publish_platform") or "douyin",
            media_ref=str(raw_record.get("media_ref") or "").strip(),
            video_url=raw_record.get("url") or raw_record.get("video_url"),
            title=raw_record.get("title"),
            duration_sec=duration_sec,
            published_at=raw_record.get("publish_time") or raw_record.get("published_at"),
            collected_at=raw_record.get("updated_at") or raw_record.get("collected_at"),
            collect_round=raw_record.get("collect_round") or "crawler-r1",
            like_count=raw_record.get("like_count"),
            comment_count=raw_record.get("comment_count"),
            collect_count=raw_record.get("collect_count"),
            account_name=raw_record.get("author_name") or raw_record.get("account_name"),
            fans_count=raw_record.get("fans_count"),
            account_vertical=raw_record.get("account_vertical"),
            raw_payload=sanitize_raw_payload(raw_record),
        )

    def ensure_configured(self) -> None:
        if not self.base_url or not self.api_token:
            raise CollectorError(
                "豆包爬虫采集接口尚未配置接入（缺少 CRAWLER_DOUYIN_STATS_API_KEY），请先配置 .env 或使用 source_mode=mock",
                code="crawler_not_configured",
                status_code=501,
            )

    def resolve_media(self, media_ref: str) -> Path | None:
        clean_ref = validate_media_ref(media_ref)
        if not clean_ref:
            return None
        root_dir = self.media_dir.resolve()
        candidate = (root_dir / clean_ref).resolve()
        if candidate.parent != root_dir or not candidate.exists() or not candidate.is_file():
            return None
        return candidate

    async def collect_samples(
        self,
        *,
        task_id: str,
        questions: list[QuestionSnapshot],
        mock_samples: list[dict[str, Any]] | None = None,
    ) -> list[CollectedVideoSample]:
        import asyncio
        from app.api.crawler import build_crawler_sub_task_id
        from app.core.storage import list_douyin_videos

        self.ensure_configured()
        clean_tid = (task_id or "").strip()
        sub_id_to_question: dict[str, QuestionSnapshot] = {}
        for q in questions:
            sub_id = build_crawler_sub_task_id(clean_tid, q.text)
            sub_id_to_question[sub_id] = q

        query_ids = list(sub_id_to_question.keys())
        if clean_tid:
            query_ids.append(clean_tid)

        rows, _ = await asyncio.to_thread(
            list_douyin_videos,
            task_ids=query_ids,
            limit=MAX_SAMPLES_PER_RUN,
            offset=0,
        )
        if not rows:
            return []

        samples: list[CollectedVideoSample] = []
        for row in rows:
            row_tid = str(row.get("task_id") or "").strip()
            matched_q = sub_id_to_question.get(row_tid) or questions[0]
            samples.append(self.map_crawler_record(row, matched_q))

        if len(samples) > MAX_SAMPLES_PER_RUN:
            raise CollectorError(
                f"本轮匹配到 {len(samples)} 条采集关联，超过上限 {MAX_SAMPLES_PER_RUN} 条，请拆批提交",
                code="sample_limit_exceeded",
                status_code=400,
            )
        return samples


def get_collector_provider(source_mode: str) -> VideoCollectorProvider:
    mode = str(source_mode or "").strip().lower()
    if mode == "mock":
        return MockCollectorProvider()
    if mode == "crawler":
        return DoubaoCrawlerProvider()
    raise CollectorError(f"不支持的采集来源 source_mode={source_mode}", code="invalid_source_mode", status_code=400)
