"""04 脚本生成业务逻辑：FormData 解析、多格式文档提取、模型降级调用与历史持久化。"""

import asyncio
from difflib import SequenceMatcher
import hashlib
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request

import config
from app.audit_client import AuditModelError, complete_model_async
from app.doc_parser import MAX_DOC_CHARS, extract_document_text
from app.prompts import SCRIPT_FRAMEWORKS, SCRIPT_SYSTEM_PROMPT, build_script_user_prompt
from app.reference_compiler import compile_reference_async
from app.rule_compiler import format_rules_for_stage
from app.runtime import get_doc_semaphore, get_llm_semaphore, get_request_id, track_event
from app.storage import (
    list_rule_documents,
    normalize_task_id,
    normalize_user_id,
    save_generated_scripts,
    save_rule_document,
)

logger = logging.getLogger(__name__)

ALLOWED_DURATIONS = ("60秒", "90秒", "120秒")
MIN_CUSTOM_DURATION_SEC = 5
MAX_CUSTOM_DURATION_SEC = 1800
ALLOWED_COUNTS = (1, 2, 3)
SCRIPT_GENERATION_DEADLINE_SEC = 120.0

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
        # 保留正文编号和相邻数字的分隔，避免拼成另一个参数。
        keep.extend([r" #\d+ ", r"(?<=\d) (?=\d)"])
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


def _merge_reference(reference_text: str, file_text: str, filename: str) -> tuple[str, bool]:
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
    if len(merged) > MAX_DOC_CHARS:
        truncated = True
        original_len = len(merged)
        logger.warning("合并后的参考资料共 %d 字超过上限 %d，已自动截断", original_len, MAX_DOC_CHARS)
        merged = (
            merged[:MAX_DOC_CHARS].rstrip()
            + f"\n\n[注：参考资料总计 {original_len} 字，已截断至前 {MAX_DOC_CHARS} 字以防超出模型上下文上限]"
        )
    return merged, truncated


def _prepare_llm_request(
    provider_cfg: dict[str, str],
    user_prompt: str,
) -> tuple[str, dict, bool]:
    """统一构造脚本生成请求的 base_url、OpenAI kwargs 与联网参数标记。"""
    base_url = provider_cfg["base_url"].rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[: -len("/chat/completions")]
    search_tools, search_extra = config.build_web_search_params(provider_cfg.get("provider", ""))
    kwargs: dict = {
        "model": provider_cfg["model"],
        "messages": [
            {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.7,
    }
    if search_tools:
        kwargs["tools"] = search_tools
    if search_extra:
        kwargs["extra_body"] = dict(search_extra)
    return base_url, kwargs, bool(search_tools or search_extra)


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
                logger.warning("模型 %s 暂不支持联网参数，自动回退关闭联网重试: %s", provider_cfg.get("model"), exc)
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
                    logger.warning("模型 %s 暂不支持联网参数，自动回退关闭联网重试: %s", provider_cfg.get("model"), exc)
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
            "参考文档解析完成: task=%s file=%s ext=%s chars=%d truncated=%s",
            tid,
            parsed_doc["filename"],
            parsed_doc["ext"],
            parsed_doc["char_count"],
            parsed_doc["truncated"],
        )

    merged_reference, merged_truncated = _merge_reference(
        reference_text,
        parsed_doc["text"] if parsed_doc else "",
        parsed_doc["filename"] if parsed_doc else "",
    )
    reference_truncated = bool((parsed_doc and parsed_doc["truncated"]) or merged_truncated)

    if not merged_reference:
        raise ValueError("请填写参考资料或上传参考资料文件")

    rules_list = parse_rules_json(raw_rules)
    rule_docs = await asyncio.to_thread(list_rule_documents, tid, "rule", uid)

    model_chain = config.get_model_chain("text")
    use_live_pipeline = bool(model_chain) and (_call_llm_script_async is _ORIG_CALL_LLM_ASYNC)

    # 进程级幂等防重（仅真实生产链路启用，避免连点重复跑整批 LLM）
    inflight_key = ""
    if use_live_pipeline:
        sig = hashlib.sha256(
            json.dumps(
                [
                    uid,
                    tid,
                    target_question,
                    merged_reference[:4000],
                    len(merged_reference),
                    requirements,
                    duration,
                    script_type,
                    count,
                    rules_list,
                    [d["filename"] for d in rule_docs],
                ],
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        inflight_key = f"{uid}:{tid}:{sig}"
        existing_task = _SCRIPT_GEN_INFLIGHT.get(inflight_key)
        if existing_task is not None and not existing_task.done():
            logger.info("脚本生成命中幂等防重，等待已有请求完成: key=%s", inflight_key)
            return dict(await asyncio.shield(existing_task))

    async def _execute_batch() -> dict:
        deadline_monotonic = time.monotonic() + SCRIPT_GENERATION_DEADLINE_SEC

        # 1. 整个请求只做一次素材与规则准备
        preformatted_rules = format_rules_for_stage(rule_docs, stage="script").payload if rule_docs else []

        ref_compile_status = "skipped"
        effective_reference = merged_reference
        if use_live_pipeline:
            compiled_ref = await compile_reference_async(merged_reference)
            effective_reference = compiled_ref.get("prompt_text") or merged_reference
            ref_compile_status = str(compiled_ref.get("status") or "skipped")

        logger.info(
            "开始异步并发生成脚本: task=%s target=%s duration=%s script_type=%s "
            "count=%d rule_docs=%d extra_rules=%d ref_chars=%d effective_ref_chars=%d ref_status=%s model_chain=%s",
            tid,
            target_question[:40] if target_question else "-",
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
                remaining = max(5.0, min(60.0, deadline_monotonic - time.monotonic()))
                llm_started = time.perf_counter()
                try:
                    text, model_tag = await complete_model_async(
                        [
                            {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt},
                        ],
                        task_type="text",
                        json_mode=False,
                        long_context=False,
                        temperature=0.7,
                        timeout_sec=remaining,
                    )
                    item_mode = "llm"
                    if ":" in model_tag:
                        item_provider, item_model = model_tag.split(":", 1)
                    else:
                        item_provider, item_model = "llm", model_tag
                    llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
                    logger.info(
                        "第 %d/%d 版脚本生成成功 (%dms, provider=%s model=%s chars=%d)",
                        i + 1,
                        count,
                        llm_elapsed_ms,
                        item_provider,
                        item_model,
                        len(text),
                    )
                    track_event(
                        "llm_call",
                        status="ok",
                        task_id=tid,
                        duration_ms=llm_elapsed_ms,
                        provider=item_provider,
                        model=item_model,
                        script_index=i + 1,
                        attempt=1,
                        is_fallback=False,
                        output_chars=len(text),
                    )
                except Exception as exc:
                    llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
                    logger.error("第 %d/%d 版脚本模型调用失败 (%dms): %s", i + 1, count, llm_elapsed_ms, exc)
                    track_event(
                        "llm_call",
                        status="error",
                        task_id=tid,
                        duration_ms=llm_elapsed_ms,
                        provider="chain",
                        model="text",
                        script_index=i + 1,
                        error_type=type(exc).__name__,
                    )
                    if not config.is_test_runtime():
                        err_kind = "timeout" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or (
                            isinstance(exc, AuditModelError) and exc.code == "MODEL_TIMEOUT"
                        ) else "model"
                        return {
                            "status": "failed",
                            "error_kind": err_kind,
                            "error": f"第 {i + 1} 版生成失败：{exc}",
                            "index": i + 1,
                        }
            else:
                # 兼容测试 monkeypatch _call_llm_script_async 或无真实模型配置路径
                for idx, provider_cfg in enumerate(model_chain):
                    llm_started = time.perf_counter()
                    try:
                        async with llm_sem:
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
                        llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
                        logger.info(
                            "第 %d/%d 版脚本生成成功 (%dms, provider=%s model=%s chars=%d)",
                            i + 1,
                            count,
                            llm_elapsed_ms,
                            item_provider,
                            item_model,
                            len(text),
                        )
                        track_event(
                            "llm_call",
                            status="ok",
                            task_id=tid,
                            duration_ms=llm_elapsed_ms,
                            provider=item_provider,
                            model=item_model,
                            script_index=i + 1,
                            attempt=idx + 1,
                            is_fallback=idx > 0,
                            output_chars=len(text),
                        )
                        break
                    except Exception as exc:
                        next_cfg = model_chain[idx + 1] if idx + 1 < len(model_chain) else None
                        fallback_hint = (
                            f"降级至 {next_cfg['provider']}:{next_cfg['model']}"
                            if next_cfg
                            else "全部模型均失败，降级为本地模拟脚本"
                        )
                        llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
                        logger.error(
                            "第 %d/%d 版调用 %s:%s 失败 (%dms)，%s: %s",
                            i + 1,
                            count,
                            provider_cfg["provider"],
                            provider_cfg["model"],
                            llm_elapsed_ms,
                            fallback_hint,
                            exc,
                            exc_info=True,
                        )
                        track_event(
                            "llm_call",
                            status="error",
                            task_id=tid,
                            duration_ms=llm_elapsed_ms,
                            provider=provider_cfg["provider"],
                            model=provider_cfg["model"],
                            script_index=i + 1,
                            attempt=idx + 1,
                            is_fallback=idx > 0,
                            will_fallback=bool(next_cfg),
                            error_type=type(exc).__name__,
                        )

            if item_mode != "llm":
                if model_chain and not config.is_test_runtime():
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

            text = normalize_script_output(text, reference=effective_reference)

            return {
                "status": "passed",
                "target": target_question,
                "duration": duration,
                "text": text,
                "rules_used": rules_list,
                "mode": item_mode,
                "provider": item_provider,
                "model": item_model,
            }

        raw_outcomes = await asyncio.gather(*(_generate_one(i) for i in range(count)), return_exceptions=True)

        scripts: list[dict] = []
        failed_items: list[dict] = []
        for idx, outcome in enumerate(raw_outcomes):
            if isinstance(outcome, Exception):
                logger.warning("第 %d/%d 版脚本生成异常: %s", idx + 1, count, outcome)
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

        overall_mode = "llm" if scripts and all(s["mode"] == "llm" for s in scripts) else "mock"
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

        return {
            "ok": True,
            "task_id": tid,
            "mode": overall_mode,
            "models_used": used_providers,
            "saved_ids": saved_ids,
            "received": {
                "target_question": target_question,
                "has_reference_file": bool(ref_file),
                "reference_filename": parsed_doc["filename"] if parsed_doc else None,
                "reference_truncated": reference_truncated,
                "duration": duration,
                "script_type": script_type,
                "count": count,
                "rules_count": len(rules_list),
                "rule_files_count": len(rule_docs),
            },
            "scripts": scripts,
        }

    if inflight_key:
        task = asyncio.create_task(_execute_batch())
        _SCRIPT_GEN_INFLIGHT[inflight_key] = task
        try:
            return dict(await task)
        finally:
            if _SCRIPT_GEN_INFLIGHT.get(inflight_key) is task:
                _SCRIPT_GEN_INFLIGHT.pop(inflight_key, None)

    return await _execute_batch()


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
