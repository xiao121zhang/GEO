"""按采集关联核验相关性，按独立视频核验共性与反例。"""

from __future__ import annotations

import json
import logging
import math
import re
from statistics import median
from typing import Any

from app.core.llm_client import request_audit_json
from app.prompts.rule_analysis import (
    GROUP_RULE_SUMMARY_SYSTEM_PROMPT,
    build_group_rule_summary_user_prompt,
)
from .schemas import (
    ALLOWED_EVIDENCE_SCOPES, ALLOWED_RELEVANCE_STATUSES, ALLOWED_TEMPORAL_SCOPES,
    MAX_GROUP_PROMPT_CHARS, MISSING_INTENT_KEY, RULE_SCORING_VERSION,
    RULE_SUMMARIZE_PROMPT_VERSION, QuestionSnapshot, RuleAnalysisError,
    RuleAnalysisGroupResult, parse_iso_timestamp_utc, parse_round_order,
)
from .video_analyzer import collect_referenced_evidence_ids, select_evidence_for_prompt

logger = logging.getLogger(__name__)
ALLOWED_COMMON_DIMENSIONS = ("title", "script_structure", "proof_credibility", "visual_subtitle", "production_style")
ALLOWED_VERDICTS = ("support", "counterexample", "unknown")
ALLOWED_SECTIONS = ("标题", "开场", "正文", "论证", "画面", "结尾", "时长", "全局")
VISUAL = ("visual:description", "visual:element", "visual:ocr", "visual:overlay")
SUBTITLE = ("visual:ocr", "visual:overlay")
_RELAXED_TEMPORAL_DIMENSIONS = ("script_structure", "proof_credibility")


def _default_section(rule: dict[str, Any]) -> str:
    sec = str(rule.get("section") or "").strip()
    if sec in ALLOWED_SECTIONS:
        return sec
    dim = rule.get("dimension")
    temporal = rule.get("temporal_scope")
    if dim == "title" or rule.get("evidence_scope") == "title":
        return "标题"
    if rule.get("evidence_scope") == "metadata":
        return "时长"
    if temporal == "opening":
        return "开场"
    if temporal == "ending":
        return "结尾"
    if dim == "proof_credibility":
        return "论证"
    if dim == "visual_subtitle":
        return "画面"
    if temporal == "body" or dim == "script_structure":
        return "正文"
    return "全局"


def _default_rule_name(rule: dict[str, Any], *, is_dynamic: bool = False) -> str:
    name = str(rule.get("rule_name") or "").strip()
    if name:
        return name[:20]
    if is_dynamic and _text(rule.get("feature_name")):
        return str(rule["feature_name"]).strip()[:20]
    raw_rule = str(rule.get("rule") or "").strip()
    return raw_rule[:14] + ("…" if len(raw_rule) > 14 else "")


def _latest_valid_value(associations: list[dict[str, Any]], field: str) -> Any:
    def order(a):
        ts = parse_iso_timestamp_utc(a.get("collected_at"))
        return ts is not None, ts, parse_round_order(a.get("collect_round")), str(a.get("sample_key") or "")

    latest = max((a for a in associations if a.get(field) not in (None, "")), key=order, default={})
    return latest.get(field)


def compute_external_stats(unique_video_entries: list[dict[str, Any]]) -> dict[str, Any]:
    """每个指标独立取最近有效快照，不用零填充缺失值。"""
    fields = ("duration_sec", "like_count", "comment_count", "collect_count", "fans_count", "account_vertical")
    total = len(unique_video_entries)
    stats = {"unique_video_count": total, "missing_fields": [], "note": "外部变量仅作样本分布参考，不解释为平台收录原因。"}
    for field in fields:
        values = []
        for entry in unique_video_entries:
            facts = ((entry.get("profile") or {}).get("features") or {}).get("facts") or {}
            value = facts.get(field) if field == "duration_sec" else None
            if value is None:
                value = _latest_valid_value(entry.get("associations") or [], field)
            if value is not None:
                values.append(str(value) if field == "account_vertical" else float(value))
        if not values or len(values) < total:
            stats["missing_fields"].append(field)
        if field == "account_vertical":
            stats[field] = {"valid_count": len(values), "values": sorted(set(values))}
        else:
            stats[field] = {"valid_count": len(values), **{
                fn.__name__: round(fn(values), 2) if values else None for fn in (min, max, median)
            }}
    return stats


def _build_group_context(*, question_type: str, intent: str, questions: list[QuestionSnapshot],
                         unique_videos: list[dict[str, Any]]) -> tuple[str, dict[str, dict[str, Any]]]:
    lookup = {}
    blocks = []
    for i, entry in enumerate(unique_videos, 1):
        vk = f"V{i}"
        profile = entry["profile"]
        features = profile.get("features") or {}
        summary = profile.get("evidence_summary") or {}
        facts = features.get("facts") or summary.get("facts") or {}
        per_video_budget = max(60, min(120, 320 // max(1, len(unique_videos))))
        selected, meta = select_evidence_for_prompt(
            summary.get("evidence_index") or [], duration_sec=facts.get("duration_sec") or 0,
            max_items=per_video_budget, pinned_ids=collect_referenced_evidence_ids(features),
        )
        associations = entry.get("associations") or []
        titles = {}
        lines = [f"### {vk}"]
        for n, a in enumerate(associations, 1):
            ref = f"T{n:03d}"
            titles[ref] = dict(title_ref=ref, sample_key=a["sample_key"], question_text=a.get("question_text"), title=a.get("title"))
            lines.append(f"video_key={vk} sample_key={a['sample_key']} [{ref}] 提问：{a.get('question_text')} 标题：{a.get('title') or '（缺失，不可引用）'}")
        lookup[vk] = dict(video_key=vk, video_sha256=entry["video_sha256"], profile_id=profile.get("profile_id", ""),
                          video_ids=sorted({a["video_id"] for a in associations if a.get("video_id")}),
                          facts=facts, title_map=titles, evidence_map={e["evidence_id"]: e for e in selected})
        compact = {k: v for k, v in features.items() if v is not None and k not in ("extract_model", "evidence_selection")}
        if facts.get('duration_sec', 0) and facts['duration_sec'] > 0:
            lines.append(f"[M_DURATION] 探测时长 {facts['duration_sec']} 秒")
            lookup[vk]['duration_evidence'] = dict(ref_type='metadata', evidence_id='M_DURATION',
                                                   duration_sec=facts['duration_sec'])
        compact["facts"] = facts
        lines.extend([json.dumps(compact, ensure_ascii=False), meta["coverage_note"]])
        for e in selected:
            lines.append(f"[{e['evidence_id']}] {e.get('source')} {e.get('start_sec')}-{e.get('end_sec')}s "
                         f"precision={e.get('time_precision')} {e.get('text')}")
        blocks.append("\n".join(lines))
    prompt = build_group_rule_summary_user_prompt(
        question_type=question_type,
        intent=intent,
        question_texts=[q.text for q in questions],
        video_sample_blocks=blocks,
    )
    return prompt, lookup


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _window_valid(window):
    return window is None or (isinstance(window, list) and len(window) == 2
        and all(type(t) in (int, float) and math.isfinite(t) for t in window) and 0 <= window[0] < window[1])


def _validate_raw_group_summary(obj: dict[str, Any], video_lookup: dict[str, dict[str, Any]]) -> list[str]:
    if not isinstance(obj, dict):
        return ["顶层必须是 JSON 对象"]
    issues = []
    expected = {(vk, t["sample_key"]) for vk, info in video_lookup.items() for t in info["title_map"].values()}
    statuses = {}

    def check_refs(item, vk, required, sample=None):
        refs = item.get("evidence_refs", [])
        if not isinstance(refs, list) or (required and (not refs or not _text(item.get("reason")))):
            issues.append(f"{vk} 需提供有效 reason 和 evidence_refs 数组")
            return
        info = video_lookup[vk]
        for ref in refs:
            if isinstance(ref, str):
                if sample is None and ref == 'M_DURATION' and 'duration_evidence' in info:
                    continue
                ev = info["evidence_map"].get(ref)
                if ev and _text(ev.get("text")) and ev.get("source") in (*VISUAL, "asr"):
                    if sample is None or _time_matches(ev, info.get("facts") or {}, {"temporal_scope": "global"}):
                        continue
                title = info["title_map"].get(ref)
                if title and _text(title.get("title")):
                    sk = title["sample_key"]
                    if (sk == sample if sample is not None else statuses.get((vk, sk)) == "relevant"):
                        continue
            issues.append(f"{vk} 未提供或关联不符的证据编号: {ref}")

    rows = obj.get("relevance_assessments")
    if not isinstance(rows, list):
        return ["relevance_assessments 必须是数组"]
    for row in rows:
        if not isinstance(row, dict):
            issues.append("相关性判定必须是对象")
            continue
        vk, sk = row.get("video_key"), row.get("sample_key")
        if not _text(vk) or not _text(sk) or (vk, sk) not in expected or (vk, sk) in statuses:
            issues.append(f"无效或重复的 video_key/sample_key: {vk}/{sk}")
            continue
        status = row.get("relevance_status")
        if status not in ALLOWED_RELEVANCE_STATUSES:
            issues.append(f"{vk}/{sk} relevance_status 非法")
        statuses[vk, sk] = status
        check_refs(row, vk, status != "unknown", sk)
    if expected - statuses.keys():
        issues.append(f"relevance_assessments 缺少关联: {sorted(expected - statuses.keys())}")

    for key in ("common_rules", "dynamic_rules"):
        rules = obj.get(key)
        if not isinstance(rules, list):
            issues.append(f"{key} 必须是数组")
            continue
        for i, rule in enumerate(rules):
            path = f"{key}[{i}]"
            if not isinstance(rule, dict) or not _text(rule.get("rule")):
                issues.append(f"{path}.rule 不能为空")
                continue
            if key == "dynamic_rules":
                if rule.get("dimension") != "dynamic" or not _text(rule.get("feature_name")):
                    issues.append(f"{path} 动态维度或特征名非法")
            elif rule.get("dimension") not in ALLOWED_COMMON_DIMENSIONS:
                issues.append(f"{path}.dimension 非法")
            if rule.get("evidence_scope") not in ALLOWED_EVIDENCE_SCOPES or rule.get("temporal_scope") not in ALLOWED_TEMPORAL_SCOPES:
                issues.append(f"{path} evidence_scope 或 temporal_scope 非法")
            if not _window_valid(rule.get("time_window_sec")):
                issues.append(f"{path}.time_window_sec 非法")
            judgments = rule.get("video_judgments")
            if not isinstance(judgments, list):
                issues.append(f"{path}.video_judgments 必须是数组")
                continue
            seen = set()
            for j in judgments:
                vk = j.get("video_key") if isinstance(j, dict) else None
                if not _text(vk) or vk not in video_lookup or vk in seen:
                    issues.append(f"{path} 无效或重复 video_key: {vk}")
                    continue
                seen.add(vk)
                if j.get("verdict") not in ALLOWED_VERDICTS:
                    issues.append(f"{path} {vk} verdict 非法")
                check_refs(j, vk, j.get("verdict") != "unknown")
            if seen != video_lookup.keys():
                issues.append(f"{path} 缺少视频判定: {sorted(video_lookup.keys() - seen)}")
    return issues


def _time_matches(ev, facts, rule):
    audio = ev.get("source") == "asr"
    gaps = facts.get("unavailable_audio_intervals" if audio else "unavailable_intervals") or []
    if audio and (facts.get("has_audio") is False or facts.get("audio_status") in ("unavailable", "disabled", "no_audio", "absent")
                  or (facts.get("audio_status") == "incomplete" and not gaps)):
        return False
    if not audio and facts.get("visual_valid_segments") == 0:
        return False
    start, end = ev.get("start_sec"), ev.get("end_sec")
    duration = facts.get("duration_sec") or math.inf
    if not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end)) or not 0 <= start <= end <= (duration + 0.5):
        return False
    end_clamped = min(end, duration) if math.isfinite(duration) else end
    temporal = rule["temporal_scope"]
    window = rule.get("time_window_sec")
    dim = rule.get("dimension")
    if temporal == "not_applicable" or (temporal in ("ending", "body") and not math.isfinite(duration)):
        return False
    lo, hi = {"opening": (0, min(5, duration)), "ending": (max(0, duration - 5), duration),
              "body": (5, duration - 5), "global": (0, duration)}[temporal]
    if window:
        lo, hi = max(lo, window[0]), min(hi, window[1])
    match = re.search(r"前\s*([35三五])\s*(?:秒|s)", rule.get("rule", ""), re.I) if temporal == "opening" else None
    if match:
        hi = min(hi, 3 if match[1] in "3三" else 5)
    strict_window = bool(window or match)
    relaxed_narrative = (dim in _RELAXED_TEMPORAL_DIMENSIONS) and not strict_window

    if relaxed_narrative and temporal in ("opening", "body", "ending"):
        if temporal == "body":
            if duration <= 15:
                in_range = True
            else:
                in_range = (end_clamped > lo and start < hi) and (hi > lo)
        elif temporal == "opening":
            in_range = (start <= 12 and end_clamped <= min(20, duration) + 0.5)
        else:  # ending
            tail_start = max(0, duration - 20)
            in_range = (end_clamped >= max(0, duration - 5) and start >= tail_start)
        if not in_range:
            return False
        if audio and start == end:
            return False
        check_lo, check_hi = start, end_clamped
    else:
        if not lo <= start <= end_clamped <= hi or hi <= lo:
            return False
        if audio and (start == end or start + (ev.get("span_sec") or 0) > hi + 1e-6):
            return False
        # 全局规则只核验所引证据，局部规则还要核验整个声明窗口。
        check_lo, check_hi = (start, end_clamped) if (temporal == "global" and not strict_window) else (lo, hi)

    for gap in gaps:
        left = gap.get("start_sec", gap.get("start", 0))
        right = gap.get("end_sec", gap.get("end", duration))
        if left <= check_lo < right or check_lo < left < check_hi:
            return False
    return True


def _resolve(rule, judgment, info):
    scope, temporal = rule.get("evidence_scope"), rule.get("temporal_scope")
    dim = rule.get("dimension")
    refs = judgment.get("evidence_refs")
    if not isinstance(refs, list) or not refs or not all(_text(r) for r in refs) or not _text(judgment.get("reason")):
        return []
    if temporal not in ALLOWED_TEMPORAL_SCOPES or not _window_valid(rule.get("time_window_sec")):
        return []
    resolved = []
    if scope == 'metadata':
        if (dim in ('production_style', 'dynamic') and temporal in ('not_applicable', 'global')
                and not rule.get('time_window_sec') and refs == ['M_DURATION'] and 'duration_evidence' in info):
            return [info['duration_evidence']]
        return []
    if scope == "title":
        if dim not in ("title", "dynamic") or temporal not in ("not_applicable", "global") or rule.get("time_window_sec"):
            return []
        for ref in dict.fromkeys(refs):
            title = info["title_map"].get(ref)
            if not title or not _text(title.get("title")):
                return []
            if "relevant_samples" in info and title["sample_key"] not in info["relevant_samples"]:
                return []
            resolved.append({**title, "ref_type": "title_snapshot"})
        return resolved
    if dim == "title" or (dim in ("visual_subtitle", "production_style") and scope == "audio"):
        return []
    allowed = {"visual": VISUAL, "subtitle": SUBTITLE, "audio": ("asr",), "multimodal": (*VISUAL, "asr")}.get(scope, ())
    for ref in dict.fromkeys(refs):
        ev = info["evidence_map"].get(ref)
        if not ev or ev.get("source") not in allowed or not _text(ev.get("text")):
            return []
        if not _time_matches(ev, info.get("facts") or {}, rule):
            return []
        resolved.append({**ev, "ref_type": "video_evidence"})
    if scope == "multimodal" and len({e["source"] == "asr" for e in resolved}) != 2:
        return []
    return resolved


def _identity(info):
    return {k: info[k] for k in ("video_key", "video_sha256", "profile_id", "video_ids")}


def verify_and_score_rules(raw_rules: list[dict[str, Any]], *, video_lookup: dict[str, dict[str, Any]],
                           failed_video_count: int, is_dynamic: bool = False) -> tuple[list[dict[str, Any]], int]:
    eligible = {k: v for k, v in video_lookup.items() if v.get("relevance_status") != "irrelevant"}
    uncertain = sum(v.get("relevance_status") == "unknown" for v in eligible.values())
    accepted = []
    for rule in raw_rules:
        if not isinstance(rule, dict) or rule.get("dimension") not in (("dynamic",) if is_dynamic else ALLOWED_COMMON_DIMENSIONS):
            continue
        judgments = {j["video_key"]: j for j in rule.get("video_judgments", [])}
        buckets = {v: [] for v in ALLOWED_VERDICTS}
        for vk, info in eligible.items():
            if info.get("relevance_status") == "unknown":
                continue
            j = judgments.get(vk, {})
            verdict = j.get("verdict", "unknown")
            reason = j.get("reason", "")
            evidence = _resolve(rule, j, info) if verdict in ("support", "counterexample") else []
            if not evidence and verdict != "unknown":
                verdict, reason = "unknown", "证据缺失或不符合关联、来源、维度或时间范围"
            buckets[verdict].append({**_identity(info), "reason": reason, "evidence": evidence})
        s, c, u = (len(buckets[v]) for v in ALLOWED_VERDICTS)
        if s < 2 or 2 * s <= s + c + u + uncertain:
            continue
        ratio = round(s / (s + c), 4)
        display = f"{s}/{s + c}（{round(ratio * 100)}%）"
        if u:
            display += f"，另 {u} 未知"
        if uncertain:
            display += f"，另 {uncertain} 相关性未知"
        item = {k: rule.get(k) for k in ("dimension", "rule", "actionable_suggestion", "applicable_condition",
                                         "evidence_scope", "temporal_scope", "time_window_sec")}
        item["rule_name"] = _default_rule_name(rule, is_dynamic=is_dynamic)
        item["section"] = _default_section(rule)
        item["shooting_requirement"] = str(rule.get("shooting_requirement") or "").strip()
        item.update(support_videos=buckets["support"], counterexamples=buckets["counterexample"], unknown_videos=buckets["unknown"],
                    stats=dict(support_count=s, counterexample_count=c, unknown_count=u, decidable_count=s + c,
                               unknown_relevance_video_count=uncertain, valid_video_count=len(eligible),
                               failed_video_count=failed_video_count, support_rate=ratio, support_rate_display=display))
        if is_dynamic:
            item["feature_name"] = rule["feature_name"]
        accepted.append(item)
    return accepted, len(raw_rules) - len(accepted)


def _aggregate(rows, lookup, videos, result):
    statuses = {}
    for row in rows:
        vk, sk = row["video_key"], row["sample_key"]
        statuses[vk, sk] = row["relevance_status"]
        result.relevance_assessments.append({**_identity(lookup[vk]), "sample_key": sk,
            "relevance_status": row["relevance_status"], "reason": row.get("reason", ""), "evidence_refs": row.get("evidence_refs", [])})
    relevant = []
    for (vk, info), video in zip(lookup.items(), videos):
        samples = {a["sample_key"]: statuses[vk, a["sample_key"]] for a in video["associations"]}
        states = set(samples.values())
        keys = {k for k, state in samples.items() if state == "relevant"}
        info["relevant_samples"] = keys
        if keys and "irrelevant" not in states:
            info["relevance_status"] = "relevant"
            relevant.append({**video, "associations": [a for a in video["associations"] if a["sample_key"] in keys]})
        elif states == {"irrelevant"}:
            info["relevance_status"] = "irrelevant"
            result.irrelevant_videos.append({**_identity(info), "reason": "所有关联均不相关"})
        else:
            info["relevance_status"] = "unknown"
            result.unknown_relevance_videos.append({**_identity(info), "reason": "关联相关性冲突" if keys else "关联相关性未知"})
    result.relevant_video_count = len(relevant)
    result.irrelevant_video_count = len(result.irrelevant_videos)
    result.unknown_relevance_video_count = len(result.unknown_relevance_videos)
    result.relevant_external_stats = compute_external_stats(relevant)
    return relevant


async def summarize_single_group_async(
    *,
    group_key: str,
    question_type: str,
    intent: str,
    intent_missing: bool,
    questions: list[QuestionSnapshot],
    valid_unique_videos: list[dict[str, Any]],
    failed_video_count: int,
    task_id: str,
) -> dict[str, Any]:
    result = RuleAnalysisGroupResult(
        group_key=group_key, question_type=question_type, intent=intent,
        intent_status=MISSING_INTENT_KEY if intent_missing else "labeled", questions=[q.text for q in questions],
        status="insufficient_samples", sample_tier="insufficient_samples", valid_video_count=len(valid_unique_videos),
        failed_video_count=failed_video_count, relevant_video_count=0, irrelevant_video_count=0,
        unknown_relevance_video_count=0, external_stats=compute_external_stats(valid_unique_videos),
        relevant_external_stats=compute_external_stats([]), relevance_assessments=[], irrelevant_videos=[],
        unknown_relevance_videos=[], common_rules=[], dynamic_rules=[], filtered_candidate_count=0,
        summarize_model="", prompt_version=RULE_SUMMARIZE_PROMPT_VERSION, scoring_version=RULE_SCORING_VERSION,
    )
    if intent_missing:
        result.status = result.sample_tier = MISSING_INTENT_KEY
        result.notice = "该提问词未填写用户意图，单列待补充。"
        return result.to_dict()

    candidates = valid_unique_videos
    if len(candidates) >= 2:
        try:
            prompt, lookup = _build_group_context(question_type=question_type, intent=intent, questions=questions,
                                                  unique_videos=candidates)
            if len(prompt) + len(GROUP_RULE_SUMMARY_SYSTEM_PROMPT) > MAX_GROUP_PROMPT_CHARS:
                raise RuleAnalysisError("分组上下文超过上限，请拆批提交", code="context_limit_exceeded")
            raw, result.summarize_model = await request_audit_json(
                [{"role": "system", "content": GROUP_RULE_SUMMARY_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                validate=lambda obj: _validate_raw_group_summary(obj, lookup), task_type="text", long_context=True,
                max_repair_rounds=2, trace_name="rule_analysis_group_summary", task_id=task_id, merge_partial_repairs=False,
            )
            issues = _validate_raw_group_summary(raw, lookup)
            if issues:
                raise ValueError(issues[0])
            candidates = _aggregate(raw["relevance_assessments"], lookup, candidates, result)
            for key in ("common_rules", "dynamic_rules"):
                rules, filtered = verify_and_score_rules(raw[key], video_lookup=lookup, failed_video_count=failed_video_count,
                                                         is_dynamic=key == "dynamic_rules")
                setattr(result, key, rules)
                result.filtered_candidate_count += filtered
        except Exception as exc:
            limit = isinstance(exc, RuleAnalysisError) and exc.code in ("evidence_budget_exceeded", "context_limit_exceeded")
            result.status = "context_limit_exceeded" if limit else "failed"
            result.notice = f"分组汇总失败: {exc}"
            logger.warning("分组汇总失败 group=%s task=%s: %s", group_key, task_id, exc)
            return result.to_dict()

    if not candidates:
        result.notice = "本组无可用的相关独立视频，无法提炼共性。"
    elif len(candidates) == 1:
        only = candidates[0]
        result.status = result.sample_tier = "single_observation"
        result.notice = "仅展示单样本观察，不提炼共性。"
        result.single_observation = dict(video_sha256=only["video_sha256"], profile_id=only["profile"].get("profile_id", ""),
            video_ids=sorted({a["video_id"] for a in only["associations"] if a.get("video_id")}),
            titles=[a["title"] for a in only["associations"] if a.get("title")], features=only["profile"].get("features") or {})
    else:
        result.status = "completed"
        result.sample_tier = "low_sample" if len(candidates) == 2 else "standard"
        if len(candidates) == 2:
            result.notice = "仅有两条相关视频，属于小样本分组。"
        if not result.common_rules and not result.dynamic_rules:
            result.notice += "未检出至少两条支持且在计入未知后仍超过半数的共性规则。"
    return result.to_dict()
