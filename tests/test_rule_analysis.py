"""规则分析模块单元测试与端到端流程验证。"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

import config
from app.core.auth import create_access_token
from app.core.storage import (
    _INITIALIZED_TARGETS,
    create_user,
    get_rule_analysis_run,
    get_user_by_username,
    init_db,
    list_collected_videos,
)
from app.rule_analysis.collector import MockCollectorProvider
from app.rule_analysis.pipeline import execute_rule_analysis_run_async, submit_rule_analysis_run_async
from app.rule_analysis.rule_summarizer import (
    _build_group_context,
    _validate_raw_group_summary,
    compute_external_stats,
    summarize_single_group_async,
    verify_and_score_rules,
)
from app.rule_analysis.schemas import (
    QuestionSnapshot,
    RuleAnalysisError,
    normalize_intent_label,
    normalize_mock_samples_input,
    normalize_questions_input,
    validate_media_ref,
)
from app.server import fastapi_app


@pytest.fixture()
def isolated_db(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory(prefix="geo_ra_test_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "rule_analysis_test.db"
        cache_dir = tmp_path / "video_cache"
        monkeypatch.setattr(config, "LINGHU_STORE", "sqlite")
        monkeypatch.setattr(config, "DB_PATH", db_path)
        monkeypatch.setattr(config, "VIDEO_CACHE_DIR", cache_dir)
        _INITIALIZED_TARGETS.clear()
        init_db(force=True)
        yield tmp_path


def _auth_headers(username: str = "admin", role: str = "admin") -> dict[str, str]:
    user = get_user_by_username(username)
    if not user:
        user = create_user(username, "Pass123456!", role=role)
    token = create_access_token(user)
    return {"Authorization": f"Bearer {token}"}


def _fake_capture_result(duration: float = 30.0, *, complete: bool = True, tag: str = "A") -> dict:
    return {
        "meta": {"duration": duration, "width": 720, "height": 1280, "has_audio": True, "ffmpeg_bin": "ffmpeg"},
        "duration": duration,
        "pieces": [],
        "audio": {"status": "ok" if complete else "incomplete", "transcript": f"样本{tag}口播内容"},
        "timeline": {
            "valid_segments": 3 if complete else 2,
            "total_segments": 3,
            "coverage_percent": 100.0 if complete else 66.7,
            "unavailable_intervals": [] if complete else [{"start": 20.0, "end": 30.0, "reason": "模型超时"}],
            "timeline": [
                {"kind": "visual", "channel": "description", "start": 0.0, "end": 4.0, "text": f"样本{tag}前3秒直给参数对比"},
                {"kind": "audio", "channel": "asr", "start": 0.0, "end": 15.0, "text": f"样本{tag}口播讲解一级能效实测数据"},
                {"kind": "visual", "channel": "ocr", "start": 15.0, "end": 28.0, "text": f"样本{tag}结尾总结选购清单"},
            ],
        },
    }


def _fake_single_video_llm_output(tag: str = "A") -> dict:
    return {
        "opening_3_5s": {"summary": f"{tag}开场3秒直接抛出核心参数对比", "evidence_ids": ["E001"]},
        "body_structure": {
            "summary": "先结论后参数拆解",
            "segments": [{"stage": "参数拆解", "summary": "展示一级能效实测数据", "evidence_ids": ["E002"]}],
        },
        "core_claims": [{"claim": "一级能效更省电", "evidence_ids": ["E002"]}],
        "ending_style": {"summary": "结尾给出选购清单总结", "evidence_ids": ["E003"]},
        "proof_and_credibility": {
            "params_and_comparison": [{"detail": "一级能效参数对比", "evidence_ids": ["E002"]}],
            "reports_or_demos": [],
        },
        "visual_and_subtitle": {"visual_style": "实拍加字幕卡片", "subtitle_and_overlay": "关键参数加粗字幕", "evidence_ids": ["E001"]},
        "content_type": "测评对比",
        "editing_pace": {"pace": "medium", "shot_estimate": None, "basis": "开场参数画面切换到总结卡", "evidence_ids": ["E001", "E003"]},
        "dynamic_features": [{"name": "结尾清单卡", "description": "结尾出现总结清单字幕", "evidence_ids": ["E003"]}],
    }


# ---------- 1. 契约、自由意图、空意图与安全边界 ----------

def test_intent_normalization_and_missing_intent_isolation():
    assert normalize_intent_label("  选购　建议  ") == "选购 建议"
    assert normalize_intent_label("") == ""
    assert normalize_intent_label(None) == ""

    qs = normalize_questions_input(
        [
            {"text": "空调怎么选？", "type": "generic", "intent": "选购　建议"},
            {"text": "客厅空调买什么好？", "type": "generic", "intent": "选购 建议"},
            {"text": "无意图问题一", "type": "generic", "intent": ""},
            {"text": "无意图问题二", "type": "generic", "intent": ""},
        ]
    )
    assert len(qs) == 4
    assert qs[0].intent == qs[1].intent == "选购 建议"
    assert qs[2].intent_missing is True and qs[2].normalized_intent == "missing_intent"
    assert qs[3].intent_missing is True and qs[3].normalized_intent == "missing_intent"


def test_media_ref_and_samples_security_guards():
    assert validate_media_ref("voiced") == "voiced"
    for bad in ("../etc/passwd", "C:\\video.mp4", "/tmp/a.mp4", "https://example.com/a.mp4"):
        with pytest.raises(RuleAnalysisError) as exc:
            validate_media_ref(bad)
        assert exc.value.code == "invalid_media_ref"

    with pytest.raises(RuleAnalysisError) as exc2:
        normalize_mock_samples_input([{"question_text": "q", "video_id": "v1", "local_path": "C:/a.mp4"}])
    assert exc2.value.code == "forbidden_sample_field"


# ---------- 2. 统计与证据硬校验 ----------

def test_verify_and_score_rules_thresholds_and_hallucination_blocking():
    video_lookup = {
        f"V{i}": {
            "video_key": f"V{i}",
            "video_sha256": f"sha_{i}",
            "profile_id": f"vp_{i}",
            "video_ids": [f"vid_{i}"],
            "evidence_map": {
                "E001": {"evidence_id": "E001", "source": "visual:description", "start_sec": 0.0, "end_sec": 4.0, "time_range": "0:00-0:04", "text": "开场对比"},
            },
            "title_map": {
                "T001": {"title_ref": "T001", "sample_key": f"sk_{i}", "question_text": "q", "title": f"标题{i}"},
            },
            "capture_complete": True,
        }
        for i in range(1, 6)
    }

    # 规则 1：5 条中 3 支持、1 反例、1 未知 -> 3/4（75%），另 1 未知（通过门槛）
    # 规则 2：5 条中 2 支持、3 未知 -> 不能凭 2/2 认定为共性（被门槛过滤）
    # 规则 3：2 条支持中 1 条引用了虚构证据 E999 -> 被降级为 unknown，最终仅 1 支持（被过滤）
    raw_rules = [
        {
            "dimension": "title", "evidence_scope": "title", "temporal_scope": "not_applicable",
            "rule": "标题直给参数对比",
            "actionable_suggestion": "开场展示核心对比表",
            "applicable_condition": "通用品类选购",
            "video_judgments": [
                {"video_key": "V1", "verdict": "support", "reason": "有对比", "evidence_refs": ["T001"]},
                {"video_key": "V2", "verdict": "support", "reason": "有对比", "evidence_refs": ["T001"]},
                {"video_key": "V3", "verdict": "support", "reason": "标题也有", "evidence_refs": ["T001"]},
                {"video_key": "V4", "verdict": "counterexample", "reason": "标题为疑问句", "evidence_refs": ["T001"]},
                {"video_key": "V5", "verdict": "unknown", "reason": "缺证据", "evidence_refs": []},
            ],
        },
        {
            "dimension": "title", "evidence_scope": "title", "temporal_scope": "not_applicable",
            "rule": "仅2条支持其余3条未知的伪共性",
            "actionable_suggestion": "x",
            "applicable_condition": "x",
            "video_judgments": [
                {"video_key": "V1", "verdict": "support", "reason": "ok", "evidence_refs": ["T001"]},
                {"video_key": "V2", "verdict": "support", "reason": "ok", "evidence_refs": ["T001"]},
                {"video_key": "V3", "verdict": "unknown", "reason": "缺", "evidence_refs": []},
                {"video_key": "V4", "verdict": "unknown", "reason": "缺", "evidence_refs": []},
                {"video_key": "V5", "verdict": "unknown", "reason": "缺", "evidence_refs": []},
            ],
        },
        {
            "dimension": "visual_subtitle", "evidence_scope": "visual", "temporal_scope": "global",
            "rule": "含虚构证据编号的规则",
            "actionable_suggestion": "x",
            "applicable_condition": "x",
            "video_judgments": [
                {"video_key": "V1", "verdict": "support", "reason": "ok", "evidence_refs": ["E001"]},
                {"video_key": "V2", "verdict": "support", "reason": "虚构", "evidence_refs": ["E999"]},
                {"video_key": "V3", "verdict": "support", "reason": "虚构", "evidence_refs": ["E888"]},
                {"video_key": "V4", "verdict": "unknown", "reason": "缺", "evidence_refs": []},
                {"video_key": "V5", "verdict": "unknown", "reason": "缺", "evidence_refs": []},
            ],
        },
    ]

    # 校验器应拦截虚构编号
    issues = _validate_raw_group_summary(
        {"relevance_assessments": [], "common_rules": raw_rules, "dynamic_rules": []},
        video_lookup,
    )
    assert any("E999" in msg for msg in issues)

    accepted, filtered_out = verify_and_score_rules(raw_rules, video_lookup=video_lookup, failed_video_count=1)
    assert len(accepted) == 1
    assert filtered_out == 2
    stats = accepted[0]["stats"]
    assert stats["support_count"] == 3
    assert stats["counterexample_count"] == 1
    assert stats["decidable_count"] == 4
    assert stats["unknown_count"] == 1
    assert stats["valid_video_count"] == 5
    assert stats["failed_video_count"] == 1
    assert stats["support_rate"] == 0.75
    assert stats["support_rate_display"] == "3/4（75%），另 1 未知"
    # 标题证据指向 title_snapshot 且无虚构时间码
    title_ev = accepted[0]["support_videos"][2]["evidence"][0]
    assert title_ev["ref_type"] == "title_snapshot"
    assert "time_range" not in title_ev


def _assessment(vk, sk, status="relevant"):
    return dict(video_key=vk, sample_key=sk, relevance_status=status, reason="参数对比", evidence_refs=["E001"])


def _videos(count):
    return [dict(video_sha256=str(i), associations=[dict(sample_key=f"s{i}", title="标题", like_count=i)],
                 profile=dict(features={"facts": {"duration_sec": 100}}, evidence_summary={"evidence_index": [
                     dict(evidence_id="E001", source="visual:description", start_sec=0, end_sec=2, text="对比"),
                     dict(evidence_id="E002", source="asr", start_sec=0, end_sec=15, text="口播"),
                 ]})) for i in range(1, count + 1)]


def _rule(n, **kwargs):
    return {"dimension": "script_structure", "rule": "前3秒对比", "evidence_scope": "visual",
            "temporal_scope": "opening", "time_window_sec": [0, 3], "video_judgments": [
                dict(video_key=f"V{i}", verdict="support", reason="对比", evidence_refs=["E001"])
                for i in range(1, n + 1)], **kwargs}


def _summary(videos, obj):
    with patch("app.rule_analysis.rule_summarizer.request_audit_json", return_value=(obj, "mock")) as model:
        result = asyncio.run(summarize_single_group_async(group_key="g", question_type="generic", intent="选购",
            intent_missing=False, questions=[], valid_unique_videos=videos, failed_video_count=2, task_id="test"))
        if result["status"] == "context_limit_exceeded":
            model.assert_not_called()
        return result


def test_association_coverage_and_selected_refs():
    videos = _videos(1)
    videos[0]["associations"].append(dict(sample_key="other", title="另一个标题"))
    profile = videos[0]["profile"]
    profile["evidence_summary"]["evidence_index"] += [dict(evidence_id=f"E{i:03}", source="visual:ocr",
        start_sec=i, end_sec=i, text="字幕") for i in range(3, 151)]
    profile["features"]["core_claims"] = [{"evidence_ids": ["E067"]}]
    prompt, lookup = _build_group_context(question_type="generic", intent="选购", questions=[], unique_videos=videos)
    assert "sample_key=other" in prompt and "E067" in lookup["V1"]["evidence_map"]
    omitted = next(e["evidence_id"] for e in profile["evidence_summary"]["evidence_index"]
                   if e["evidence_id"] not in lookup["V1"]["evidence_map"])
    a, b = _assessment("V1", "s1"), _assessment("V1", "other", "irrelevant")
    def issues(rows, rules=None):
        return _validate_raw_group_summary(dict(relevance_assessments=rows, common_rules=rules or [], dynamic_rules=[]), lookup)
    assert not issues([a, b])
    for rows in ([a], [a, a, b], [a, dict(b, relevance_status=True)], [a, dict(b, sample_key="bad")],
                 [dict(a, evidence_refs=["T002"]), b], [a, dict(b, evidence_refs=[omitted])]):
        assert issues(rows)
    rule = _rule(1, dimension="title", evidence_scope="title", temporal_scope="not_applicable", time_window_sec=None)
    rule["video_judgments"][0]["evidence_refs"] = ["T002"]
    assert issues([a, b], [rule])
    profile["features"]["core_claims"][0]["evidence_ids"] = [f"E{i:03}" for i in range(1, 130)]
    assert _summary(videos + _videos(2)[1:], {})["status"] == "context_limit_exceeded"


def test_independent_relevance_and_majority():
    videos = _videos(5)
    videos[0]["associations"].append(dict(sample_key="extra", title="另一条", like_count=900, collect_round="r10"))
    rows = [_assessment(f"V{i}", f"s{i}", status) for i, status in enumerate(
        ["relevant", "relevant", "irrelevant", "unknown", "irrelevant"], 1)]
    rows.append(_assessment("V1", "extra", "relevant"))
    obj = dict(relevance_assessments=rows, common_rules=[_rule(5)], dynamic_rules=[])
    result = _summary(videos, obj)
    assert result["sample_tier"] == "low_sample" and result["relevant_video_count"] == 2
    assert result["irrelevant_video_count"] == 2 and result["unknown_relevance_video_count"] == 1
    assert result["relevant_external_stats"]["unique_video_count"] == 2
    assert result["scoring_version"] == 2
    stats = result["common_rules"][0]["stats"]
    assert stats["support_count"] == 2 and stats["support_rate"] == 1 and stats["failed_video_count"] == 2
    assert stats["unknown_relevance_video_count"] == 1
    rows[2]["relevance_status"] = "unknown"
    assert not _summary(videos, obj)["common_rules"]
    rows[-1]["relevance_status"] = "irrelevant"
    result = _summary(videos, obj)
    assert result["unknown_relevance_video_count"] == 3 and result["sample_tier"] == "single_observation"
    assert result["single_observation"]["video_sha256"] == "2"
    rows[1]["relevance_status"] = "irrelevant"
    assert _summary(videos, obj)["sample_tier"] == "insufficient_samples"


@pytest.mark.parametrize("dynamic", [False, True])
def test_scope_time_gaps_and_counterexamples(dynamic):
    videos = _videos(3)
    facts = videos[2]["profile"]["features"]["facts"]
    facts.update(unavailable_intervals=[{"start": 1, "end": 2}], unavailable_audio_intervals=[{"start_sec": 30, "end_sec": 40}])
    _, lookup = _build_group_context(question_type="generic", intent="选购", questions=[], unique_videos=videos)
    rule = _rule(3, dimension="dynamic" if dynamic else "visual_subtitle", feature_name="开场对比")
    def score():
        return verify_and_score_rules([rule], video_lookup=lookup, is_dynamic=dynamic, failed_video_count=0)[0]
    j = rule["video_judgments"][-1]
    j["verdict"] = "counterexample"
    assert score()[0]["stats"]["unknown_count"] == 1
    facts["unavailable_intervals"].clear()
    assert score()[0]["stats"]["counterexample_count"] == 1
    for refs in ([], ["E001", "E999"], ["T001"], ["E002"]):
        j["evidence_refs"] = refs
        assert score()[0]["stats"]["unknown_count"] == 1
    rule.update(temporal_scope="ending", time_window_sec=None)
    assert not score()
    for judgment in rule["video_judgments"]:
        judgment["evidence_refs"] = ["E002"]
    rule.update(temporal_scope="opening", time_window_sec=[0, 3], evidence_scope="audio")
    assert not score()
    rule.update(rule="口播对比", temporal_scope="global", time_window_sec=None)
    if not dynamic:
        assert not score()
        rule["dimension"] = "script_structure"
    assert score()[0]["stats"]["counterexample_count"] == 1
    facts["unavailable_audio_intervals"][0]["start_sec"] = 10
    assert score()[0]["stats"]["unknown_count"] == 1
    rule["evidence_scope"] = "multimodal"
    assert not score()
    for judgment in rule["video_judgments"]:
        judgment["evidence_refs"].append("E001")
    assert score()[0]["stats"]["support_count"] == 2
    rule["evidence_scope"] = "subtitle"
    for judgment in rule["video_judgments"]:
        judgment["evidence_refs"] = ["E001"]
    assert not score()
    for info in lookup.values():
        info["evidence_map"]["E001"]["source"] = "visual:ocr"
    assert score()[0]["stats"]["support_count"] == 2


def test_metadata_duration_is_not_opening_evidence():
    videos = _videos(2)
    rule = _rule(2, dimension='production_style', rule='时长约100秒', evidence_scope='metadata',
                 temporal_scope='not_applicable', time_window_sec=None)
    for j in rule['video_judgments']:
        j.update(reason='探测时长', evidence_refs=['M_DURATION'])
    obj = dict(relevance_assessments=[_assessment('V1','s1'), _assessment('V2','s2')],
               common_rules=[rule], dynamic_rules=[])
    result = _summary(videos, obj)
    assert result['common_rules'][0]['support_videos'][0]['evidence'][0]['duration_sec'] == 100
    rule.update(temporal_scope='opening', dimension='script_structure')
    assert not _summary(videos, obj)['common_rules']


def test_latest_utc_and_round_order():
    rows = [{"collected_at": "2026-12-10T10:00:00", "like_count": 1},
            {"collected_at": "2026-12-10T03:00:00Z", "collect_round": "r9", "like_count": 2},
            {"collected_at": "2026-12-10T11:00:00+08:00", "collect_round": "r10", "like_count": 3}]
    assert compute_external_stats([{"associations": rows[:2]}])["like_count"]["max"] == 2
    rows[2]["collected_at"] = rows[1]["collected_at"]
    assert compute_external_stats([{"associations": rows}])["like_count"]["max"] == 3


def test_group_prompt_limit_and_rule_coverage(monkeypatch):
    videos = _videos(2)
    _, lookup = _build_group_context(question_type="generic", intent="选购", questions=[], unique_videos=videos)
    rows = [_assessment("V1", "s1"), _assessment("V2", "s2")]
    obj = dict(relevance_assessments=rows, common_rules=[_rule(2)], dynamic_rules=[])
    assert not _validate_raw_group_summary(obj, lookup)
    judgments = obj["common_rules"][0]["video_judgments"]
    judgments.pop()
    assert _validate_raw_group_summary(obj, lookup)
    judgments.append(judgments[0])
    assert _validate_raw_group_summary(obj, lookup)
    with monkeypatch.context() as m:
        m.setattr("app.rule_analysis.rule_summarizer.MAX_GROUP_PROMPT_CHARS", 10)
        assert _summary(videos, obj)["status"] == "context_limit_exceeded"
    obj["common_rules"] = [_rule(2)]
    assert _summary(videos, obj)["status"] == "completed"


def test_external_stats_missing_values_not_zero():
    entries = [
        {
            "video_sha256": "s1",
            "profile": {"features": {"facts": {"duration_sec": 30.0}}},
            "associations": [
                {"collected_at": "2026-12-10T10:00:00", "like_count": 100, "comment_count": None, "fans_count": None},
                {"collected_at": "2026-12-12T10:00:00", "like_count": 200, "comment_count": 20, "fans_count": None},
            ],
        },
        {
            "video_sha256": "s2",
            "profile": {"features": {"facts": {"duration_sec": 50.0}}},
            "associations": [
                {"collected_at": "2026-12-11T10:00:00", "like_count": None, "comment_count": None, "fans_count": None},
            ],
        },
    ]
    stats = compute_external_stats(entries)
    assert stats["duration_sec"] == {"valid_count": 2, "min": 30.0, "max": 50.0, "median": 40.0}
    assert stats["like_count"] == {"valid_count": 1, "min": 200.0, "max": 200.0, "median": 200.0}
    assert stats["fans_count"] == {"valid_count": 0, "min": None, "max": None, "median": None}
    assert "fans_count" in stats["missing_fields"]
    assert "account_vertical" in stats["missing_fields"]


def test_group_zero_and_single_sample_skip_llm():
    q = QuestionSnapshot("空调怎么选？", "generic", "选购建议", "选购建议", False, "空调怎么选")
    with patch("app.rule_analysis.rule_summarizer.request_audit_json", new_callable=AsyncMock) as mock_llm:
        r0 = asyncio.run(
            summarize_single_group_async(
                group_key="generic:选购建议",
                question_type="generic",
                intent="选购建议",
                intent_missing=False,
                questions=[q],
                valid_unique_videos=[],
                failed_video_count=0,
                task_id="t1",
            )
        )
        assert r0["status"] == "insufficient_samples"
        assert r0["common_rules"] == []

        r1 = asyncio.run(
            summarize_single_group_async(
                group_key="generic:选购建议",
                question_type="generic",
                intent="选购建议",
                intent_missing=False,
                questions=[q],
                valid_unique_videos=[{"video_sha256": "s1", "profile": {"profile_id": "vp_1", "features": {}}, "associations": []}],
                failed_video_count=0,
                task_id="t1",
            )
        )
        assert r1["status"] == "single_observation"
        assert r1["common_rules"] == []
        mock_llm.assert_not_awaited()


# ---------- 3. 端到端编排：去重、跨组独立、缓存复用、失败隔离 ----------

def test_end_to_end_pipeline_dedupe_cache_and_failure_isolation(isolated_db: Path):
    tmp_path = isolated_db
    # 准备 3 个不同内容的受控测试视频文件
    f1 = tmp_path / "v1.mp4"
    f2 = tmp_path / "v2.mp4"
    f3 = tmp_path / "v3.mp4"
    f1.write_bytes(b"video-content-one-unique")
    f2.write_bytes(b"video-content-two-unique")
    f3.write_bytes(b"video-content-three-unique")

    registry = {"vid_a": f1, "vid_b": f2, "vid_c": f3}
    provider = MockCollectorProvider(media_registry=registry)

    questions_body = [
        {"text": "家用空调怎么选？", "type": "generic", "intent": "选购建议"},
        {"text": "客厅空调买哪个好？", "type": "generic", "intent": "选购建议"},
        {"text": "A品牌空调怎么样？", "type": "brand", "intent": "产品对比"},
        {"text": "无意图测试词", "type": "generic", "intent": ""},
    ]
    # vid_a 同时被同组两个问题引用，又被 brand 组引用 -> 应只解析 1 次，generic 组只投 1 票
    # vid_missing 缺媒体 -> 失败隔离，不影响其他视频和组
    samples_body = [
        {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_a", "media_ref": "vid_a", "title": "标题A1", "like_count": 300},
        {"question_text": "客厅空调买哪个好？", "question_type": "generic", "intent": "选购建议", "video_id": "v_a", "media_ref": "vid_a", "title": "标题A2", "like_count": 350},
        {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_b", "media_ref": "vid_b", "title": "标题B", "like_count": 500},
        {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_c", "media_ref": "vid_c", "title": "标题C", "like_count": 700},
        {"question_text": "A品牌空调怎么样？", "question_type": "brand", "intent": "产品对比", "video_id": "v_a", "media_ref": "vid_a", "title": "标题A_brand", "like_count": 350},
        {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_miss", "media_ref": "non_existent", "title": "缺媒体样本"},
    ]

    capture_calls: list[str] = []

    async def fake_capture(**kwargs):
        capture_calls.append(kwargs["video_path"].name)
        return _fake_capture_result(duration=32.0, complete=True, tag=kwargs["video_path"].stem)

    async def fake_audit_json(messages, *, validate, trace_name, **kwargs):
        if trace_name == "rule_analysis_single_video":
            obj = _fake_single_video_llm_output("X")
            assert validate(obj) == []
            return obj, "mock-text-model"
        # 分组汇总：generic:选购建议 共有 3 条独立视频 V1/V2/V3
        obj = {
            "relevance_assessments": [
                _assessment(vk, sk)
                for vk, sk in re.findall(r"video_key=(V\d+) sample_key=(\w+)", messages[1]["content"])
            ],
            "common_rules": [
                {
                    "dimension": "script_structure",
                    "evidence_scope": "visual", "temporal_scope": "opening", "time_window_sec": [0, 5],
                    "rule": "前5秒直给核心参数对比",
                    "actionable_suggestion": "开场直接呈现核心参数",
                    "applicable_condition": "通用品类选购",
                    "video_judgments": [
                        {"video_key": "V1", "verdict": "support", "reason": "开场直给", "evidence_refs": ["E001"]},
                        {"video_key": "V2", "verdict": "support", "reason": "开场直给", "evidence_refs": ["E001"]},
                        {"video_key": "V3", "verdict": "counterexample", "reason": "未直给", "evidence_refs": ["E001"]},
                    ],
                }
            ],
            "dynamic_rules": [],
        }
        assert validate(obj) == []
        return obj, "mock-summary-model"

    with (
        patch("app.rule_analysis.video_analyzer.capture_video_evidence_async", side_effect=fake_capture),
        patch("app.rule_analysis.video_analyzer.request_audit_json", side_effect=fake_audit_json),
        patch("app.rule_analysis.rule_summarizer.request_audit_json", side_effect=fake_audit_json),
    ):
        run1, created1 = asyncio.run(
            submit_rule_analysis_run_async(
                user_id="admin",
                task_id="task_e2e",
                body={"source_mode": "mock", "questions": questions_body, "samples": samples_body},
                provider=provider,
                launch_background=False,
            )
        )
        assert created1 is True
        q_snaps = normalize_questions_input(questions_body)
        res1 = asyncio.run(
            execute_rule_analysis_run_async(
                run_id=run1["run_id"],
                user_id="admin",
                task_id="task_e2e",
                source_mode="mock",
                questions=q_snaps,
                mock_samples=samples_body,
                provider=provider,
            )
        )

        # 3 条独立视频只各解析 1 次（即使 vid_a 被引用 3 次）
        assert len(capture_calls) == 3
        assert res1["status"] == "partial"  # 因为有 1 条缺媒体样本
        assert res1["counts"]["total_associations"] == 6
        assert res1["counts"]["total_videos"] == 3
        assert res1["counts"]["parsed_videos"] == 3
        assert res1["counts"]["missing_media_count"] == 1

        groups_by_key = {g["group_key"]: g for g in res1["groups"]}
        gen_group = groups_by_key["generic:选购建议"]
        assert gen_group["status"] == "completed"
        assert gen_group["valid_video_count"] == 3  # vid_a 同组只投一票
        assert len(gen_group["common_rules"]) == 1
        assert gen_group["common_rules"][0]["stats"]["support_rate_display"] == "2/3（67%）"

        brand_group = groups_by_key["brand:产品对比"]
        assert brand_group["status"] == "single_observation"
        assert brand_group["valid_video_count"] == 1

        missing_intent_groups = [g for g in res1["groups"] if g["intent_status"] == "missing_intent"]
        assert len(missing_intent_groups) == 1
        assert missing_intent_groups[0]["status"] == "missing_intent"

        # 核对入库回读
        stored_run = get_rule_analysis_run(run1["run_id"], user_id="admin", task_id="task_e2e")
        assert stored_run is not None and stored_run["status"] == "partial"
        stored_cv = list_collected_videos(run_id=run1["run_id"], user_id="admin", task_id="task_e2e")
        assert len(stored_cv) == 6

        # 第二次换标题重跑（不含缺媒体样本）-> 应 100% 命中内容画像缓存，不重跑视听模型，且 status=completed
        samples_run2 = [
            {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_a", "media_ref": "vid_a", "title": "新标题A", "like_count": 999},
            {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_b", "media_ref": "vid_b", "title": "新标题B", "like_count": 888},
            {"question_text": "家用空调怎么选？", "question_type": "generic", "intent": "选购建议", "video_id": "v_c", "media_ref": "vid_c", "title": "新标题C", "like_count": 777},
        ]
        run2, _ = asyncio.run(
            submit_rule_analysis_run_async(
                user_id="admin",
                task_id="task_e2e",
                body={"source_mode": "mock", "questions": questions_body[:1], "samples": samples_run2},
                provider=provider,
                launch_background=False,
            )
        )
        res2 = asyncio.run(
            execute_rule_analysis_run_async(
                run_id=run2["run_id"],
                user_id="admin",
                task_id="task_e2e",
                source_mode="mock",
                questions=normalize_questions_input(questions_body[:1]),
                mock_samples=samples_run2,
                provider=provider,
            )
        )
        assert len(capture_calls) == 3  # 视听模型未重跑！
        assert res2["status"] == "completed"
        assert all(v["cache_hit"] is True for v in res2["videos"])


# ---------- 4. API 契约、幂等、501、跨用户隔离与 latest 来源隔离 ----------

def test_api_endpoints_auth_idempotency_501_and_isolation(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "CRAWLER_DOUYIN_STATS_API_KEY", "")
    client = TestClient(fastapi_app)
    h_admin = _auth_headers("admin", "admin")
    h_other = _auth_headers("other_user", "user")

    # 1. 未登录返回 401
    r_unauth = client.post("/api/rule-analysis/runs", json={"questions": [{"text": "q", "type": "generic"}]})
    assert r_unauth.status_code == 401

    # 2. crawler 未配置明确返回 501 crawler_not_configured，不静默切 mock
    r_501 = client.post(
        "/api/rule-analysis/runs",
        headers=h_admin,
        json={"task_id": "t_api", "source_mode": "crawler", "questions": [{"text": "空调推荐", "type": "generic", "intent": "选购"}]},
    )
    assert r_501.status_code == 501
    assert r_501.json()["code"] == "crawler_not_configured"

    # 3. 创建 mock 任务 + Idempotency-Key 幂等重放 + 冲突 409
    with patch("app.rule_analysis.pipeline.execute_rule_analysis_run_async", new_callable=AsyncMock):
        payload_a = {
            "task_id": "t_api",
            "source_mode": "mock",
            "questions": [{"text": "空调怎么选", "type": "generic", "intent": "选购建议"}],
        }
        r1 = client.post("/api/rule-analysis/runs", headers={**h_admin, "Idempotency-Key": "req-001"}, json=payload_a)
        assert r1.status_code == 202
        body1 = r1.json()
        assert body1["ok"] is True and body1["source"] == "mock" and body1["is_mock"] is True
        assert body1["idempotent_replay"] is False

        r2 = client.post("/api/rule-analysis/runs", headers={**h_admin, "Idempotency-Key": "req-001"}, json=payload_a)
        assert r2.status_code == 202
        assert r2.json()["run_id"] == body1["run_id"]
        assert r2.json()["idempotent_replay"] is True

        payload_b = {
            "task_id": "t_api",
            "source_mode": "mock",
            "questions": [{"text": "完全不同的问题", "type": "generic", "intent": "选购建议"}],
        }
        r_conflict = client.post("/api/rule-analysis/runs", headers={**h_admin, "Idempotency-Key": "req-001"}, json=payload_b)
        assert r_conflict.status_code == 409
        assert r_conflict.json()["code"] == "idempotency_conflict"

    # 4. 跨用户 & 跨 task_id 不可读取
    run_id = body1["run_id"]
    assert client.get(f"/api/rule-analysis/runs/{run_id}?task_id=t_api", headers=h_admin).status_code == 200
    assert client.get(f"/api/rule-analysis/runs/{run_id}?task_id=t_api", headers=h_other).status_code == 404
    assert client.get(f"/api/rule-analysis/runs/{run_id}?task_id=other_task", headers=h_admin).status_code == 404

    # 5. 分页历史列表
    r_list = client.get("/api/rule-analysis/runs?task_id=t_api&limit=10&offset=0", headers=h_admin)
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1

    # 6. latest 严格按 source_mode 隔离，无正式结果时明确返回 has_result=False
    r_latest = client.get("/api/rule-analysis/latest?task_id=t_api&source_mode=crawler", headers=h_admin)
    assert r_latest.status_code == 200
    assert r_latest.json()["has_result"] is False
    assert r_latest.json()["run_id"] is None


def test_openapi_json_is_valid_and_contains_rule_analysis_paths():
    spec = json.loads((config.ROOT_DIR / "openapi.json").read_text(encoding="utf-8"))
    for path in ("/api/rule-analysis/runs", "/api/rule-analysis/runs/{run_id}", "/api/rule-analysis/latest"):
        assert path in spec["paths"]


def test_relaxed_narrative_asr_and_structured_rule_fields():
    videos = _videos(2)
    for v in videos:
        v["associations"][0]["collect_count"] = 88
        v["profile"]["evidence_summary"]["evidence_index"].append(
            dict(evidence_id="E003", source="asr", start_sec=85, end_sec=100, text="结尾总结与选购建议")
        )
    _, lookup = _build_group_context(question_type="generic", intent="选购", questions=[], unique_videos=videos)

    # 1. script_structure 在 opening/body/ending 下，不硬写前3秒时，15秒粗粒度 ASR 可正常通过核验
    opening_rule = _rule(
        2,
        dimension="script_structure",
        rule_name="开场先抛核心痛点",
        section="开场",
        rule="开场应优先抛出用户核心痛点并直给结论",
        actionable_suggestion="第一句点出核心对比问题",
        shooting_requirement="配合大字痛点标题卡",
        evidence_scope="audio",
        temporal_scope="opening",
        time_window_sec=None,
    )
    for j in opening_rule["video_judgments"]:
        j["evidence_refs"] = ["E002"]

    body_proof_rule = _rule(
        2,
        dimension="proof_credibility",
        rule_name="实测数据对比论证",
        section="论证",
        rule="正文论证需结合实测口播与画面对比",
        evidence_scope="multimodal",
        temporal_scope="body",
        time_window_sec=None,
    )
    for j in body_proof_rule["video_judgments"]:
        j["evidence_refs"] = ["E001", "E002"]  # E001(0-2)不重叠body(5-95)，需测试主体画面

    ending_rule = _rule(
        2,
        dimension="script_structure",
        rule_name="结尾分层人群推荐",
        section="结尾",
        rule="结尾应按预算或人群分层给出明确选购结论",
        evidence_scope="audio",
        temporal_scope="ending",
        time_window_sec=None,
    )
    for j in ending_rule["video_judgments"]:
        j["evidence_refs"] = ["E003"]

    accepted, filtered = verify_and_score_rules(
        [opening_rule, body_proof_rule, ending_rule],
        video_lookup=lookup,
        failed_video_count=0,
    )
    assert len(accepted) == 2
    assert filtered == 1
    assert accepted[0]["rule_name"] == "开场先抛核心痛点"
    assert accepted[0]["section"] == "开场"
    assert accepted[0]["shooting_requirement"] == "配合大字痛点标题卡"
    assert accepted[1]["section"] == "结尾"

    # 2. 明确宣称“前3秒”时，15秒 ASR 仍然被严格拦截
    strict_opening = dict(opening_rule, rule="前3秒必须直给痛点结论")
    strict_acc, _ = verify_and_score_rules([strict_opening], video_lookup=lookup, failed_video_count=0)
    assert strict_acc == []

    # 3. collect_count 纳入外部统计
    ext = compute_external_stats(videos)
    assert ext["collect_count"] == {"valid_count": 2, "min": 88.0, "max": 88.0, "median": 88.0}
