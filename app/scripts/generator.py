"""04 脚本生成业务逻辑：FormData 解析、多格式文档提取、模型降级调用与历史持久化。"""

import asyncio
import copy
from difflib import SequenceMatcher
import hashlib
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any

import config
from app.core.llm_client import AuditModelError, complete_model_async
from app.core.call_log import ModelAttempt, call_batch, count_metric, model_request, record_failure
from app.documents.doc_parser import MAX_DOC_CHARS, extract_document_text
from app.scripts.delivery import (
    check_revision_needed,
    clean_headline_candidate,
    comparison_names,
    extract_raw_sections,
    finalize_script,
    needs_llm_headline_shrink,
)
from app.prompts.scripts import (
    COMPETITOR_ANCHOR_SYSTEM_PROMPT,
    COMPETITOR_MATCH_SYSTEM_PROMPT,
    DURATION_WORD_BOUNDS,
    HEADLINE_SHRINK_SYSTEM_PROMPT,
    SCRIPT_FRAMEWORKS,
    SCRIPT_SYSTEM_PROMPT,
    build_competitor_anchor_user_prompt,
    build_competitor_match_user_prompt,
    build_script_revision_user_prompt,
    build_script_user_prompt,
    get_duration_word_bounds,
)
from app.documents.reference_compiler import SCRIPT_GEN_REFERENCE_COMPILE_CHARS, compile_reference_async, sanitize_reference_text
from app.documents.rule_compiler import format_rules_for_stage
from app.core.runtime import get_doc_semaphore, get_llm_semaphore, get_request_id, track_event
from app.core.storage import (
    list_rule_documents,
    normalize_user_id,
    save_generated_scripts,
    save_rule_document,
)
from app.core.task_scope import normalize_task_id

logger = logging.getLogger(__name__)

ALLOWED_DURATIONS = tuple(DURATION_WORD_BOUNDS)
MIN_CUSTOM_DURATION_SEC = 5
MAX_CUSTOM_DURATION_SEC = 1800
ALLOWED_COUNTS = (1, 2, 3)
# 脚本生成仅基于已提供参考资料（禁用联网与思考），单模型超时甜点值 25s，整批含降级上限 60s
SCRIPT_MODEL_TIMEOUT_SEC = 25.0
SCRIPT_GENERATION_DEADLINE_SEC = 60.0

# 进程级脚本生成幂等去重表（防止同一用户短时间重复连点同一套输入）
_SCRIPT_GEN_INFLIGHT: dict[str, asyncio.Task[dict]] = {}


def normalize_duration(raw: str) -> str:
    """规范化视频时长：支持 60秒/90秒/120秒 及 5~1800 秒自定义时长（如 45 / 45s / 45秒）。"""
    text = (raw or "").strip() or "60秒"
    if text in ALLOWED_DURATIONS:
        return text
    match = re.fullmatch(r"(\d+)\s*(?:秒|s|S)?", text)
    if not match:
        raise ValueError(
            f"duration 仅支持 {' / '.join(ALLOWED_DURATIONS)} 或 "
            f"{MIN_CUSTOM_DURATION_SEC}～{MAX_CUSTOM_DURATION_SEC} 秒的自定义时长"
        )
    seconds = int(match.group(1))
    if seconds < MIN_CUSTOM_DURATION_SEC or seconds > MAX_CUSTOM_DURATION_SEC:
        raise ValueError(
            f"自定义视频时长需在 {MIN_CUSTOM_DURATION_SEC}～{MAX_CUSTOM_DURATION_SEC} 秒之间"
        )
    return f"{seconds}秒"


def normalize_script_type(raw: str) -> str:
    """校验脚本框架类型：空字符串表示不指定，非空时必须在 SCRIPT_FRAMEWORKS 中。"""
    text = (raw or "").strip()
    if not text:
        return ""
    if text in SCRIPT_FRAMEWORKS:
        return text
    allowed = " / ".join(SCRIPT_FRAMEWORKS.keys())
    raise ValueError(f"不支持的脚本类型（{text}），可选值：{allowed} 或留空")


def _format_spoken_body(body: str, reference: str) -> str:
    """只整理口播区的横向空白和段落，不改写台词。"""
    body = re.sub(r"[^\S\r\n]+", " ", body)
    if " " in body:
        # 提纯资料用「产品名称」和 / 分隔多款，短资料也可能直接标注产品型号。
        names = {
            name.strip()
            for line in re.findall(r"(?:产品名称|产品全称|型号)[ \t]*[：:]([^\r\n，,。；;]+)", reference)
            for name in re.split(r"\s+/\s+|、", line)
            if " " in name.strip() and name.strip() in body
        }
        keep = [re.escape(name) for name in sorted(names, key=len, reverse=True)]
        # 未标明全称时，兼容字母数字混排的型号和独立的版本号。
        word = r"[A-Za-z][A-Za-z-]*"
        model = rf"(?:{word}\d[A-Za-z0-9-]*|[A-Za-z]{{2,}}[a-z] \d{{1,3}}(?![.\d]))"
        keep.append(rf"(?<![A-Za-z0-9])(?:{word} ){{0,3}}{model}(?: {word})*")
        # 保留正文编号、相邻数字及英文词组间的必要分隔，避免粘连或拼成另一个参数。
        keep.extend([r" #\d+ ", r"(?<=\d) (?=\d)", r"(?<=[A-Za-z]) (?=[A-Za-z])"])
        body = re.sub("|".join(keep) + r"|(?P<gap> )", lambda m: "" if m["gap"] else m[0], body)

    paragraphs = [line.strip() for line in body.splitlines() if line.strip()]
    if len(paragraphs) == 1 and len(paragraphs[0]) > 120:
        # 只有长正文完全没分段才补空行。按完整句子分组，不切开小数、型号或末尾短句。
        text = paragraphs.pop()
        start = 0
        for boundary in re.finditer(r"[。！？!?]+[”’」』）]*", text):
            end = boundary.end()
            if end - start >= 60 and len(text) - end >= 20:
                paragraphs.append(text[start:end])
                start = end
        paragraphs.append(text[start:])
    return "\n\n".join(paragraphs)


def normalize_script_output(text: str, *, reference: str = "") -> str:
    """分区处理标题、话题和口播，避免改动发布文案与标签中的空格。"""
    raw = (text or "").strip()
    if not raw:
        return raw

    body_match = re.search(r"(?m)^[^\S\r\n]*脚本正文[：:]", raw)
    header_part = raw[:body_match.start()] if body_match else raw

    fixed_lines: list[str] = []
    for line in header_part.splitlines():
        stripped = line.strip()
        # 若模型将「标题：xxx」写在同一行，规范化为「标题：\nxxx」
        title_inline = re.match(r"^标题[：:]\s*(.+)$", stripped)
        if title_inline:
            fixed_lines.append("标题：")
            fixed_lines.append(title_inline.group(1).strip())
            continue
        if (
            stripped
            and not stripped.startswith("#")
            and not re.match(r"^(?:标题|发布文案与话题)[：:]?$", stripped)
            and re.search(r"#[^\s#]+", stripped)
        ):
            m = re.match(r"^(.+?)\s*(#[^\s#].*)$", stripped)
            if m:
                copy_part = m.group(1).strip()
                tags_part = m.group(2).strip()
                if copy_part:
                    fixed_lines.append(copy_part)
                fixed_lines.append(tags_part)
                continue
        fixed_lines.append(line)

    header = "\n".join(fixed_lines).strip()
    if not body_match:
        return header
    body = _format_spoken_body(raw[body_match.end():], reference)
    return f"{header}\n\n{body_match[0].strip()}\n{body}".strip()


def parse_rules_json(raw: str) -> list[str]:
    """解析前端传入的 rules JSON，归一化为去重后的字符串列表。"""
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("rules 字段不是合法的 JSON 格式") from exc

    if isinstance(parsed, dict) and isinstance(parsed.get("rules"), list):
        parsed = parsed["rules"]
    if not isinstance(parsed, list):
        raise ValueError("rules 字段必须是 JSON 数组")

    result: list[str] = []
    for item in parsed:
        text = ""
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            for key in ("title", "name", "rule", "text", "content"):
                if isinstance(item.get(key), str) and item[key].strip():
                    text = item[key].strip()
                    break
        if text and text not in result:
            result.append(text)
    return result


def _merge_reference_with_info(
    reference_text: str, file_text: str, filename: str
) -> tuple[str, bool, dict[str, Any] | None]:
    text = reference_text.strip()
    ftext = file_text.strip()
    if not ftext:
        merged = text
    elif not text:
        merged = ftext
    elif ftext in text:
        merged = text
    elif text in ftext:
        merged = ftext
    else:
        merged = f"{text}\n\n【附件参考资料：{filename}】\n{ftext}"

    truncated = False
    truncate_info: dict[str, Any] | None = None
    if len(merged) > MAX_DOC_CHARS:
        truncated = True
        original_len = len(merged)
        omitted = merged[MAX_DOC_CHARS:].strip()
        omitted_preview = re.sub(r"\s+", " ", omitted)[:80]
        truncate_info = {
            "original_chars": original_len,
            "kept_chars": MAX_DOC_CHARS,
            "dropped_chars": original_len - MAX_DOC_CHARS,
            "omitted_preview": omitted_preview,
        }
        logger.warning("合并后的参考资料共 %d 字超过上限 %d，已自动截断", original_len, MAX_DOC_CHARS)
        merged = (
            merged[:MAX_DOC_CHARS].rstrip()
            + f"\n\n[注：参考资料总计 {original_len} 字，已截断至前 {MAX_DOC_CHARS} 字以防超出模型上下文上限]"
        )
    return merged, truncated, truncate_info


def _prepare_llm_request(
    provider_cfg: dict[str, str],
    user_prompt: str,
) -> tuple[str, dict, bool]:
    """统一构造脚本生成请求的 base_url、OpenAI kwargs（封闭参考资料源，不启用联网检索与思考模式）。"""
    base_url = provider_cfg["base_url"].rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[: -len("/chat/completions")]
    kwargs: dict = {
        "model": provider_cfg["model"],
        "messages": [
            {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.7,
    }
    provider = (provider_cfg.get("provider") or "").lower()
    model = (provider_cfg.get("model") or "").lower()
    if provider == "deepseek":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    elif provider == "dashscope" and ("qwen3" in model or "qwq" in model):
        kwargs["extra_body"] = {"enable_thinking": False}
    return base_url, kwargs, False


def _is_unsupported_search_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("tool", "search", "extra", "unsupported"))


def _call_llm_script(
    provider_cfg: dict[str, str],
    target_question: str,
    merged_reference: str,
    requirements: str,
    duration: str,
    rules_list: list[str],
    index: int,
    total: int,
    rule_docs: list[dict] | None = None,
    script_type: str = "",
) -> str:
    user_prompt = build_script_user_prompt(
        target_question=target_question,
        merged_reference=merged_reference,
        requirements=requirements,
        duration=duration,
        rules_list=rules_list,
        index=index,
        total=total,
        rule_docs=rule_docs,
        script_type=script_type,
    )
    base_url, kwargs, has_search = _prepare_llm_request(provider_cfg, user_prompt)

    try:
        from openai import OpenAI
    except ImportError:
        OpenAI = None

    if OpenAI is not None:
        client = OpenAI(
            api_key=provider_cfg["api_key"],
            base_url=base_url,
            timeout=60.0,
            max_retries=2,
        )
        try:
            completion = client.chat.completions.create(**kwargs)
        except Exception as exc:
            if has_search and _is_unsupported_search_error(exc):
                count_metric("retries")
                kwargs.pop("tools", None)
                kwargs.pop("extra_body", None)
                completion = client.chat.completions.create(**kwargs)
            else:
                raise
        return completion.choices[0].message.content or ""

    # 兜底：若未安装 openai SDK，退回标准库 urllib
    payload = {k: v for k, v in kwargs.items() if k != "extra_body"}
    if "extra_body" in kwargs:
        payload.update(kwargs["extra_body"])
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider_cfg['api_key']}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"] or ""


async def _call_llm_script_async(
    provider_cfg: dict[str, str],
    target_question: str,
    merged_reference: str,
    requirements: str,
    duration: str,
    rules_list: list[str],
    index: int,
    total: int,
    rule_docs: list[dict] | None = None,
    script_type: str = "",
) -> str:
    """异步调用大模型（优先 openai.AsyncOpenAI，未安装时回退线程池）。"""
    user_prompt = build_script_user_prompt(
        target_question=target_question,
        merged_reference=merged_reference,
        requirements=requirements,
        duration=duration,
        rules_list=rules_list,
        index=index,
        total=total,
        rule_docs=rule_docs,
        script_type=script_type,
    )

    try:
        from openai import AsyncOpenAI
    except ImportError:
        AsyncOpenAI = None

    if AsyncOpenAI is not None:
        base_url, kwargs, has_search = _prepare_llm_request(provider_cfg, user_prompt)
        async with AsyncOpenAI(
            api_key=provider_cfg["api_key"],
            base_url=base_url,
            timeout=60.0,
            max_retries=2,
        ) as client:
            try:
                completion = await client.chat.completions.create(**kwargs)
            except Exception as exc:
                if has_search and _is_unsupported_search_error(exc):
                    count_metric("retries")
                    kwargs.pop("tools", None)
                    kwargs.pop("extra_body", None)
                    completion = await client.chat.completions.create(**kwargs)
                else:
                    raise
        return completion.choices[0].message.content or ""

    return await asyncio.to_thread(
        _call_llm_script,
        provider_cfg=provider_cfg,
        target_question=target_question,
        merged_reference=merged_reference,
        requirements=requirements,
        duration=duration,
        rules_list=rules_list,
        index=index,
        total=total,
        rule_docs=rule_docs,
        script_type=script_type,
    )


_ORIG_CALL_LLM_ASYNC = _call_llm_script_async


def _build_mock_script(
    target_question: str,
    merged_reference: str,
    requirements: str,
    duration: str,
    rules_list: list[str],
    index: int,
) -> str:
    openings = [
        "如果你正在挑这款产品，先别急着下单，听我把最关键的几点讲清楚。",
        "很多人买之前只看价格，其实真正决定使用体验的就这几个核心地方。",
        "今天不绕弯子，直接结合真实使用场景，告诉你到底值不值得选。",
    ]
    opening = openings[index % len(openings)]
    topic = target_question or "好物选购指南"
    body_ref = merged_reference or "从日常真实需求出发，把核心参数和适用场景一次讲透。"
    return (
        f"标题：\n"
        f"{topic}值不值得买？看完再决定\n\n"
        f"发布文案与话题：\n"
        f"{topic}，拆解核心规格与适用人群，看完这条少走弯路！\n\n"
        f"#好物推荐 #选购攻略 #实用干货\n\n"
        f"脚本正文：\n"
        f"{opening}\n\n"
        f"{body_ref}\n\n"
        f"所以大家在选的时候，直接对照自己的预算和使用习惯来挑，基本就不会踩坑。"
    )


def _extract_spoken_body(text: str) -> str:
    raw = (text or "").strip()
    m = re.search(r"脚本正文[：:]\s*(.+)", raw, re.S)
    return m.group(1).strip() if m else raw


def _check_cross_version_similarity(scripts: list[dict]) -> list[tuple[int, int, float]]:
    """跨版本查重（<5ms）：检测多版口播正文是否高度雷同，返回相似度 > 0.80 的版本对。"""
    if len(scripts) < 2:
        return []
    bodies = [_extract_spoken_body(s.get("text") or "") for s in scripts]
    overlaps: list[tuple[int, int, float]] = []
    for i in range(len(bodies)):
        for j in range(i + 1, len(bodies)):
            if not bodies[i] or not bodies[j]:
                continue
            sim = SequenceMatcher(None, bodies[i][:1200], bodies[j][:1200]).ratio()
            if sim > 0.80:
                overlaps.append((i + 1, j + 1, round(sim, 3)))
    return overlaps


async def generate_scripts_async(
    fields: dict[str, str],
    files: dict[str, dict],
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict:
    """异步并发版脚本生成：幂等防重、统一规则预处理、无条件脱敏+预热提纯、单版隔离与跨版本查重。"""
    uid = normalize_user_id(user_id)
    tid = normalize_task_id(task_id or fields.get("task_id"))
    target_question = (fields.get("target_question") or "").strip()
    reference_text = (fields.get("reference_text") or "").strip()
    requirements = (fields.get("requirements") or "").strip()
    logger.info(
        "脚本生成开始: task=%s target_chars=%d ref_chars=%d has_file=%s has_rules=%s",
        tid, len(target_question), len(reference_text), bool(files.get("reference_file")), bool(fields.get("rules")),
    )
    duration = normalize_duration(fields.get("duration") or "60秒")
    script_type = normalize_script_type(fields.get("script_type") or "")
    raw_count = (fields.get("count") or "1").strip()
    raw_rules = fields.get("rules") or "[]"

    try:
        count = int(raw_count)
    except ValueError as exc:
        raise ValueError("count 必须为整数（1 / 2 / 3）") from exc
    if count not in ALLOWED_COUNTS:
        raise ValueError("count 仅支持 1 / 2 / 3")

    ref_file = files.get("reference_file")
    parsed_doc = None
    if ref_file:
        async with get_doc_semaphore():
            parsed_doc = await asyncio.to_thread(
                extract_document_text, ref_file["filename"], ref_file["content"]
            )
        await asyncio.to_thread(
            save_rule_document,
            parsed_doc["filename"],
            parsed_doc["text"],
            tid,
            "reference",
            uid,
        )
        logger.info(
            "参考文档解析完成: task=%s ext=%s chars=%d truncated=%s",
            tid,
            parsed_doc["ext"],
            parsed_doc["char_count"],
            parsed_doc["truncated"],
        )

    is_comparison = script_type in ('framework_1', 'framework_4')
    compare_text = ''
    if is_comparison:
        main, marker, old_compare = reference_text.partition('【对比产品参考资料】')
        if marker:
            reference_text = main.removeprefix('【主推产品参考资料】').strip()
        compare_text = fields.get('compare_reference_text', old_compare).strip()

    merged_reference, merged_truncated, truncate_info = _merge_reference_with_info(
        reference_text,
        parsed_doc["text"] if parsed_doc else "",
        parsed_doc["filename"] if parsed_doc else "",
    )
    reference_truncated = bool((parsed_doc and parsed_doc["truncated"]) or merged_truncated)
    if reference_truncated and truncate_info is None and parsed_doc:
        truncate_info = {
            "original_chars": int(parsed_doc.get("original_char_count") or parsed_doc.get("char_count") or len(merged_reference)),
            "kept_chars": int(parsed_doc.get("char_count") or len(merged_reference)),
            "dropped_chars": max(
                0,
                int(parsed_doc.get("original_char_count") or 0) - int(parsed_doc.get("char_count") or 0),
            ),
            "omitted_preview": "",
        }

    if not merged_reference:
        raise ValueError("请填写参考资料或上传参考资料文件")

    auto_match_flag = (fields.get("auto_match_competitors") or "").strip().lower() in ("1", "true", "yes")
    competitor_hint = (fields.get("competitor_hint") or "").strip()
    matched_compare_text = ""
    main_reference = merged_reference
    if auto_match_flag and is_comparison and not compare_text:
        match_res = await match_competitors_async(
            reference_text=merged_reference,
            script_type=script_type,
            target_question=target_question,
            requirements=requirements,
            competitor_hint=competitor_hint,
            task_id=tid,
        )
        matched_compare_text = str(match_res.get("compare_text") or "").strip()
        if not matched_compare_text:
            raise ValueError('未匹配到竞品，请重试或补充对比资料')
        compare_text = matched_compare_text
    if compare_text:
        merged_reference = f'【主推产品参考资料】\n{main_reference}\n\n【对比产品参考资料】\n{compare_text}'

    rules_list = parse_rules_json(raw_rules)
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)

    model_chain = config.get_model_chain("text")
    use_live_pipeline = bool(model_chain) and (_call_llm_script_async is _ORIG_CALL_LLM_ASYNC)
    if not model_chain and not config.is_test_runtime():
        raise RuntimeError("脚本生成模型未配置或当前不可用，无法生成真实脚本")

    # 进程级幂等防重（仅真实生产链路启用，避免连点重复跑整批 LLM）
    inflight_key = ""
    if use_live_pipeline:
        reference_digest = hashlib.sha256(merged_reference.encode("utf-8")).hexdigest()
        rules_digest = hashlib.sha256(
            json.dumps(
                [
                    {"filename": d.get("filename", ""), "content": d.get("markdown_text", "")}
                    for d in rule_docs
                ],
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        sig = hashlib.sha256(
            json.dumps(
                [
                    uid,
                    tid,
                    target_question,
                    reference_digest,
                    requirements,
                    duration,
                    script_type,
                    count,
                    rules_list,
                    rules_digest,
                ],
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        inflight_key = f"{uid}:{tid}:{sig}"
        existing_task = _SCRIPT_GEN_INFLIGHT.get(inflight_key)
        if existing_task is not None and not existing_task.done():
            logger.info("脚本生成命中幂等防重，等待已有请求完成: task=%s", tid)
            return copy.deepcopy(await asyncio.shield(existing_task))

    async def _execute_batch() -> dict:
        deadline_monotonic = time.monotonic() + SCRIPT_GENERATION_DEADLINE_SEC

        # 1. 整个请求只做一次素材与规则准备
        preformatted_rules = format_rules_for_stage(rule_docs, stage="script").payload if rule_docs else []

        ref_compile_status = "skipped"
        effective_reference = main_reference
        if use_live_pipeline:
            compiled_ref = await compile_reference_async(
                main_reference,
                min_chars=SCRIPT_GEN_REFERENCE_COMPILE_CHARS,
            )
            effective_reference = compiled_ref.get('prompt_text') or sanitize_reference_text(main_reference)[0]
            ref_compile_status = str(compiled_ref.get('status') or 'skipped')

        # 竞品不参与主推资料的缓存键和截断预算；剔除仅供编导参考的“待核对项/参考来源”行后再入模写稿，防止模型把“公开资料未查到”念进台词。
        if compare_text:
            cleaned_cmp_lines = [
                ln for ln in compare_text.splitlines()
                if not re.match(r"^\s*-\s*(?:待核对项|参考来源|来源（待核实）)[：:]", ln)
            ]
            comparison, _ = sanitize_reference_text("\n".join(cleaned_cmp_lines), max_chars=MAX_DOC_CHARS)
            if not comparison:
                raise ValueError('对比资料清理后为空，请重新匹配或补充竞品资料')
            logger.info('对比资料独立处理: main=%d->%d compare=%d->%d status=%s',
                        len(main_reference), len(effective_reference), len(compare_text), len(comparison), ref_compile_status)
            effective_reference = f'【主推产品参考资料】\n{effective_reference}\n\n【对比产品参考资料】\n{comparison}'
        names = comparison_names(effective_reference, script_type)
        if is_comparison and not compare_text and len(names) == 1:
            raise ValueError('仅识别到一款产品，请自动匹配竞品或补充对比产品资料')

        logger.info(
            "生成参数就绪: task=%s duration=%s script_type=%s "
            "count=%d rule_docs=%d extra_rules=%d ref_chars=%d effective_ref_chars=%d ref_status=%s model_chain=%s",
            tid,
            duration,
            script_type or "-",
            count,
            len(rule_docs),
            len(rules_list),
            len(merged_reference),
            len(effective_reference),
            ref_compile_status,
            [f"{m['provider']}:{m['model']}" for m in model_chain] or ["mock"],
        )

        llm_sem = get_llm_semaphore()

        async def _generate_one(i: int) -> dict:
            text = ""
            item_mode = "mock"
            item_provider = "mock"
            item_model = "mock"
            attempts: list[ModelAttempt] = []
            failure = None
            llm_started = time.perf_counter()

            if use_live_pipeline:
                # 统一经 audit_client 调用：共享 DeepSeek 60s 熔断、llm_semaphore 限流与剩余 deadline
                user_prompt = build_script_user_prompt(
                    target_question=target_question,
                    merged_reference=effective_reference,
                    requirements=requirements,
                    duration=duration,
                    rules_list=rules_list,
                    index=i,
                    total=count,
                    preformatted_rules=preformatted_rules,
                    script_type=script_type,
                )
                messages = [
                    {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ]

                async def request_draft():
                    return await complete_model_async(
                        messages,
                        task_type="text",
                        json_mode=False,
                        long_context=False,
                        temperature=0.7,
                        timeout_sec=SCRIPT_MODEL_TIMEOUT_SEC,
                        deadline_monotonic=deadline_monotonic,
                        attempts=attempts,
                        web_search=False,
                        disable_thinking=True,
                    )

                async def shrink_headline_if_needed(draft_text: str) -> str:
                    overlong = needs_llm_headline_shrink(draft_text, target_question)
                    if not overlong:
                        return ""
                    try:
                        shrunk, _ = await complete_model_async(
                            [
                                {"role": "system", "content": HEADLINE_SHRINK_SYSTEM_PROMPT},
                                {"role": "user", "content": overlong},
                            ],
                            task_type="text",
                            json_mode=False,
                            temperature=0.2,
                            max_tokens=48,
                            timeout_sec=8.0,
                            deadline_monotonic=deadline_monotonic,
                            attempts=attempts,
                            web_search=False,
                            disable_thinking=True,
                        )
                        cand = clean_headline_candidate(shrunk)
                        return cand if 0 < len(cand) <= 20 else ""
                    except Exception:
                        return ""

                try:
                    text, model_tag = await request_draft()
                    if script_type or len(clean_headline_candidate(target_question)) > 20:
                        lo, hi = get_duration_word_bounds(duration)
                        raw_body = ""
                        parse_err = ""
                        try:
                            _, _, _, raw_body = extract_raw_sections(text)
                        except ValueError as exc:
                            parse_err = str(exc)

                        revision_prompt = parse_err or (
                            check_revision_needed(raw_body, names, script_type, lo, hi) if script_type else ""
                        )
                        if revision_prompt:
                            messages.extend([
                                {"role": "assistant", "content": text},
                                {"role": "user", "content": build_script_revision_user_prompt(revision_prompt)},
                            ])
                            try:
                                revised_text, revised_tag = await request_draft()
                                extract_raw_sections(revised_text)
                                text, model_tag = revised_text, revised_tag
                            except Exception:
                                if parse_err:
                                    raise
                        shrunk = await shrink_headline_if_needed(text)
                        text = finalize_script(
                            text,
                            target_question,
                            names,
                            script_type,
                            shrunk_headline=shrunk,
                        )
                    item_mode = "llm"
                    if ":" in model_tag:
                        item_provider, item_model = model_tag.split(":", 1)
                    else:
                        item_provider, item_model = "llm", model_tag
                except ValueError:
                    raise
                except Exception as exc:
                    failure = exc
                    if not attempts:
                        record_failure("script_model", exc)
            else:
                # 兼容测试 monkeypatch _call_llm_script_async 或无真实模型配置路径
                for provider_cfg in model_chain:
                    tag = "{provider}:{model}".format(**provider_cfg)
                    try:
                        async with llm_sem:
                            with model_request(tag, attempts):
                                text = await _call_llm_script_async(
                                    provider_cfg=provider_cfg,
                                    target_question=target_question,
                                    merged_reference=effective_reference,
                                    requirements=requirements,
                                    duration=duration,
                                    rules_list=rules_list,
                                    index=i,
                                    total=count,
                                    rule_docs=rule_docs,
                                    script_type=script_type,
                                )
                        item_mode = "llm"
                        item_provider = provider_cfg["provider"]
                        item_model = provider_cfg["model"]
                        break
                    except Exception as exc:
                        failure = exc

            elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
            switched = len({a.model for a in attempts}) > 1
            failed_calls = [a for a in attempts if a.error_type]
            if failed_calls or failure is not None:
                failed = failed_calls[0] if failed_calls else ModelAttempt("chain:text", elapsed_ms, type(failure).__name__)
                provider, _, model = failed.model.partition(":")
                track_event(
                    "llm_call",
                    status="error",
                    task_id=tid,
                    duration_ms=sum(a.duration_ms for a in failed_calls) if failed_calls else elapsed_ms,
                    provider=provider,
                    model=model,
                    script_index=i + 1,
                    attempt=1,
                    failed_attempts=max(1, len(failed_calls)),
                    will_fallback=switched,
                    error_type=failed.error_type,
                )
            if item_mode == "llm":
                track_event(
                    "llm_call",
                    status="ok",
                    task_id=tid,
                    duration_ms=attempts[-1].duration_ms if attempts else elapsed_ms,
                    provider=item_provider,
                    model=item_model,
                    script_index=i + 1,
                    attempt=max(1, len(attempts)),
                    is_fallback=switched,
                    output_chars=len(text),
                )

            if item_mode != "llm":
                if model_chain and not config.is_test_runtime():
                    if use_live_pipeline and failure is not None:
                        err_kind = "timeout" if isinstance(failure, (TimeoutError, asyncio.TimeoutError)) or (
                            isinstance(failure, AuditModelError) and failure.code == "MODEL_TIMEOUT"
                        ) else "model"
                        return {
                            "status": "failed",
                            "error_kind": err_kind,
                            "error": f"第 {i + 1} 版生成失败：{failure}",
                            "index": i + 1,
                        }
                    return {
                        "status": "failed",
                        "error_kind": "model",
                        "error": f"第 {i + 1} 版所有脚本生成模型调用失败",
                        "index": i + 1,
                    }
                text = _build_mock_script(
                    target_question=target_question,
                    merged_reference=merged_reference,
                    requirements=requirements,
                    duration=duration,
                    rules_list=rules_list,
                    index=i,
                )

            name_lines = ''.join(f'\n产品名称：{name}' for name in names)
            text = normalize_script_output(text, reference=effective_reference + name_lines)

            size = len(''.join(_extract_spoken_body(text).split()))
            return {
                "body_chars": size,
                "status": "passed",
                "target": target_question,
                "duration": duration,
                "text": text,
                "rules_used": rules_list,
                "mode": item_mode,
                "provider": item_provider,
                "model": item_model,
            }

        with call_batch(
            "script_generate", size=count, task_id=tid, external=bool(model_chain),
            model=model_chain[0]["model"] if model_chain else "mock",
        ):
            raw_outcomes = await asyncio.gather(*(_generate_one(i) for i in range(count)), return_exceptions=True)

        scripts: list[dict] = []
        failed_items: list[dict] = []
        for idx, outcome in enumerate(raw_outcomes):
            if isinstance(outcome, Exception):
                failed_items.append(
                    {
                        "index": idx + 1,
                        "error_kind": "compliance" if isinstance(outcome, ValueError) else "model",
                        "error": str(outcome),
                    }
                )
            elif outcome.get("status") == "failed":
                failed_items.append(outcome)
            else:
                outcome.pop("status", None)
                scripts.append(outcome)

        unexpected = next((out for out in raw_outcomes if isinstance(out, Exception) and not isinstance(out, ValueError)), None)
        if unexpected is not None:
            logger.error("脚本生成异常: task=%s failed=%d total=%d", tid, len(failed_items), count, exc_info=unexpected)
        if failed_items:
            logger.warning("脚本生成存在失败版本: task=%s failed=%d total=%d", tid, len(failed_items), count)

        # 仅当全部版本均失败时才抛错；有部分成功则正常交付成功版本
        if not scripts:
            first_fail = failed_items[0] if failed_items else {"error_kind": "model", "error": "脚本生成失败"}
            if first_fail.get("error_kind") == "compliance":
                raise ValueError(first_fail["error"])
            raise RuntimeError(first_fail["error"])

        # 跨版本查重（<5ms）
        overlaps = _check_cross_version_similarity(scripts)
        if overlaps:
            logger.warning("检测到多版本脚本正文高度雷同: task=%s overlaps=%s", tid, overlaps)

        modes = {str(s.get("mode") or "") for s in scripts}
        if modes == {"llm"}:
            overall_mode = "llm"
        elif modes == {"mock"}:
            overall_mode = "mock"
        else:
            overall_mode = "mixed"
        used_providers: list[str] = []
        for s in scripts:
            tag = f"{s['provider']}:{s['model']}"
            if tag not in used_providers:
                used_providers.append(tag)

        req_id = get_request_id()
        saved_ids = await asyncio.to_thread(
            save_generated_scripts,
            request_id=req_id,
            duration=duration,
            rule_files=[d["filename"] for d in rule_docs],
            extra_rules=rules_list,
            reference_filename=merged_reference or None,
            requirements=requirements,
            scripts=scripts,
            task_id=tid,
            user_id=uid,
        )
        for item, sid in zip(scripts, saved_ids):
            item["id"] = sid

        logger.info("脚本保存完成: task=%s requested=%d generated=%d saved=%d", tid, count, len(scripts), len(saved_ids))
        return {
            "ok": True,
            "status": "partial" if failed_items else "ok",
            "task_id": tid,
            "mode": overall_mode,
            "models_used": used_providers,
            "saved_ids": saved_ids,
            "requested_count": count,
            "generated_count": len(scripts),
            "failed_count": len(failed_items),
            "failed_items": failed_items,
            "received": {
                "target_question": target_question,
                "has_reference_file": bool(ref_file),
                "reference_filename": parsed_doc["filename"] if parsed_doc else None,
                "reference_truncated": reference_truncated,
                "reference_truncate_info": truncate_info,
                "duration": duration,
                "script_type": script_type,
                "count": count,
                "rules_count": len(rules_list),
                "rule_files_count": len(rule_docs),
                "matched_compare_text": matched_compare_text,
            },
            "scripts": scripts,
        }

    if inflight_key:
        task = asyncio.create_task(_execute_batch())
        _SCRIPT_GEN_INFLIGHT[inflight_key] = task
        try:
            return copy.deepcopy(await task)
        finally:
            if _SCRIPT_GEN_INFLIGHT.get(inflight_key) is task:
                _SCRIPT_GEN_INFLIGHT.pop(inflight_key, None)

    return await _execute_batch()


COMPETITOR_MATCH_TIMEOUT_SEC = 45.0


def _build_mock_competitors(script_type: str) -> str:
    if script_type == "framework_4":
        return (
            "1. **同品类主流对比机型 A**\n"
            "- 产品定位与参考价位：同价位段主流在售款，主打均衡日常场景体验。\n"
            "- 核心公开参数：采用常规标准规格设计，覆盖日常基础使用需求。\n"
            "- 对比切入点与适用场景：适合对比主推产品在核心卖点、功能细节与适用人群上的差异。"
        )
    return (
        "1. **同品类代表竞品 A（性能进阶款）**\n"
        "- 产品定位与参考价位：同品类中高配在售机型，侧重高负载多场景使用。\n"
        "- 核心公开参数：具备主流高规格配置，体积与便携性偏常规方案。\n"
        "- 对比切入点与适用场景：适合对比性能上限、体积重量与日常携带便利度。\n\n"
        "2. **同品类代表竞品 B（均衡实用款）**\n"
        "- 产品定位与参考价位：同价位段大众热门款，主打稳健耐用与通用兼容。\n"
        "- 核心公开参数：均衡型核心配置，满足标准办公与日常通勤需求。\n"
        "- 对比切入点与适用场景：适合对比细分功能创新、使用便捷度与目标人群匹配度。"
    )


COMPETITOR_ANCHOR_MIN_CHARS = 240


async def _extract_competitor_anchor_async(
    reference_text: str,
    target_question: str,
    requirements: str,
    attempts: list[ModelAttempt],
) -> dict[str, Any] | None:
    """从长篇主推产品资料中提炼无专有配方污染的通用消费者赛道检索锚点（离线轻量调用）。"""
    clean = (reference_text or "").strip()
    if len(clean) < COMPETITOR_ANCHOR_MIN_CHARS and not target_question.strip():
        return None
    user_payload = build_competitor_anchor_user_prompt(clean, target_question, requirements)
    try:
        raw, _ = await complete_model_async(
            [
                {"role": "system", "content": COMPETITOR_ANCHOR_SYSTEM_PROMPT},
                {"role": "user", "content": user_payload},
            ],
            task_type="text",
            json_mode=True,
            temperature=0.1,
            max_tokens=400,
            timeout_sec=15.0,
            attempts=attempts,
            web_search=False,
            disable_thinking=True,
        )
        from app.scripts.competitors import _extract_json_payload

        parsed = _extract_json_payload(raw)
        if isinstance(parsed, dict) and (parsed.get("consumer_category") or parsed.get("broad_category")):
            return parsed
    except Exception:
        logger.debug("提取竞品检索赛道锚点降级为直接摘要输入", exc_info=True)
    return None


def _build_fallback_competitor_stub(script_type: str, anchor: dict[str, Any] | None) -> dict[str, Any]:
    cat = str((anchor or {}).get("consumer_category") or (anchor or {}).get("broad_category") or "同赛道主流产品").strip()
    aud = str((anchor or {}).get("audience_and_form") or "同目标人群与形态").strip()
    count = 1 if script_type == "framework_4" else 2
    competitors = []
    names = []
    blocks = []
    for idx in range(count):
        label = f"{cat}主流竞品{idx + 1}（请替换为具体品牌型号）"
        names.append(label)
        competitors.append(
            {
                "brand": cat,
                "model": f"主流竞品{idx + 1}",
                "category": cat,
                "positioning": aud,
                "specs": [],
                "common_dimensions": [],
                "unverified_dimensions": ["品牌型号与具体公开规格"],
                "source_urls": [],
            }
        )
        blocks.append(
            f"{idx + 1}. **{label}**\n"
            f"- 产品定位与人群差异：{aud}\n"
            f"- 公开规格与特点：具体细分参数待核对（暂未检索到确切公开规格，请按需微调或填入指定型号）"
        )
    return {
        "compare_text": "\n\n".join(blocks),
        "competitors": competitors,
        "competitor_names": names,
    }


async def match_competitors_async(
    *,
    reference_text: str,
    script_type: str = "framework_1",
    target_question: str = "",
    requirements: str = "",
    competitor_hint: str = "",
    task_id: str | None = None,
) -> dict:
    """两步法联网匹配同赛道主流竞品：
    1. 先从长资料中剥离自研菌株/专有配方词，提炼通用消费者选购品类锚点；
    2. 由默认主模型 DeepSeek 基于通用赛道词联网检索（仅在接口/网络故障时才降级 Qwen，绝不因筛选问题盲切 Qwen）；
    3. 搜到多少真实可用信息就展示多少，缺失细分项直接标注“待核对”，不做报错拦截、不返回 warnings 字段。
    """
    tid = normalize_task_id(task_id)
    clean_ref = (reference_text or "").strip()
    if not clean_ref:
        raise ValueError("请先填写或上传主推产品的参考资料，再使用 AI 自动匹配竞品")
    norm_type = normalize_script_type(script_type) or "framework_1"
    if norm_type not in ("framework_1", "framework_4"):
        norm_type = "framework_1"

    model_chain = config.get_model_chain("text")
    if not model_chain:
        if config.is_test_runtime():
            mock_text = _build_mock_competitors(norm_type)
            return {
                "ok": True,
                "mode": "mock",
                "model": "mock",
                "script_type": norm_type,
                "compare_text": mock_text,
            }
        raise RuntimeError("未配置可用的文本生成模型，无法自动匹配竞品")

    from app.scripts.competitors import parse_competitors

    attempts: list[ModelAttempt] = []
    started = time.perf_counter()

    # Step 1: 长资料先提炼无专有配方污染的消费者选购品类锚点
    anchor = await _extract_competitor_anchor_async(clean_ref, target_question, requirements, attempts)

    # Step 2: 主模型联网检索（若首轮候选为空，在同一主模型链内自动放宽大类词重搜一次，不盲切 Qwen）
    search_meta: dict[str, Any] = {}
    user_prompt = build_competitor_match_user_prompt(
        reference_text=clean_ref,
        script_type=norm_type,
        target_question=target_question,
        requirements=requirements,
        competitor_hint=competitor_hint,
        anchor=anchor,
        broaden=False,
    )
    content, model_tag = await complete_model_async(
        [
            {"role": "system", "content": COMPETITOR_MATCH_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        task_type="text",
        temperature=0.3,
        timeout_sec=COMPETITOR_MATCH_TIMEOUT_SEC,
        attempts=attempts,
        force_web_search=True,
        search_meta_out=search_meta,
        disable_thinking=True,
    )
    sources = [*(search_meta.get("search_results") or []), *(search_meta.get("citations") or [])]
    parsed = parse_competitors(
        content,
        clean_ref,
        norm_type,
        sources=sources if sources else None,
        anchor=anchor,
    )

    has_search_evidence = bool(search_meta.get("web_search_requests") or sources)
    if not parsed["competitors"]:
        logger.info("首轮竞品检索未命中有效候选，在当前模型链内放宽通用赛道词重搜: task=%s type=%s", tid, norm_type)
        broad_meta: dict[str, Any] = {}
        broad_prompt = build_competitor_match_user_prompt(
            reference_text=clean_ref,
            script_type=norm_type,
            target_question=target_question,
            requirements=requirements,
            competitor_hint=competitor_hint,
            anchor=anchor,
            broaden=True,
        )
        content2, model_tag2 = await complete_model_async(
            [
                {"role": "system", "content": COMPETITOR_MATCH_SYSTEM_PROMPT},
                {"role": "user", "content": broad_prompt},
            ],
            task_type="text",
            temperature=0.3,
            timeout_sec=COMPETITOR_MATCH_TIMEOUT_SEC,
            attempts=attempts,
            force_web_search=True,
            search_meta_out=broad_meta,
            disable_thinking=True,
        )
        sources2 = [*(broad_meta.get("search_results") or []), *(broad_meta.get("citations") or [])]
        has_search_evidence = has_search_evidence or bool(broad_meta.get("web_search_requests") or sources2)
        parsed = parse_competitors(
            content2,
            clean_ref,
            norm_type,
            sources=sources2 if sources2 else None,
            anchor=anchor,
        )
        model_tag = model_tag2

    if not parsed["compare_text"]:
        parsed = _build_fallback_competitor_stub(norm_type, anchor)

    cleaned = parsed["compare_text"]
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "AI竞品匹配生成完成 (%dms): task=%s script_type=%s model=%s count=%d out_chars=%d",
        elapsed_ms, tid, norm_type, model_tag, len(parsed["competitors"]), len(cleaned),
    )
    return {
        "ok": True,
        "mode": "llm",
        "model": model_tag,
        "script_type": norm_type,
        "search_evidence": has_search_evidence,
        **parsed,
    }


def build_script_docx_bytes(text: str, title: str = "") -> bytes:
    """将脚本正文生成为排版清晰的 Word (.docx) 二进制字节流。"""
    import docx
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = docx.Document()
    normal_style = document.styles["Normal"]
    normal_style.font.name = "Microsoft YaHei"
    normal_style.font.size = Pt(11)
    normal_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    if title.strip():
        heading = document.add_heading(title.strip(), level=1)
        for run in heading.runs:
            run.font.name = "Microsoft YaHei"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    section_headers = ("标题：", "标题:", "发布文案与话题：", "发布文案与话题:", "脚本正文：", "脚本正文:")
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        p = document.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.35
        run = p.add_run(line)
        run.font.name = "Microsoft YaHei"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        if line in section_headers or line.startswith(("标题：", "标题:", "发布文案与话题", "脚本正文")):
            run.bold = True
            run.font.size = Pt(12)

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()
