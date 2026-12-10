"""04 脚本生成业务逻辑：FormData 解析、多格式文档提取、模型降级调用与历史持久化。"""

import asyncio
from email.parser import BytesParser
from email.policy import default as email_default_policy
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request

import config
from app.doc_parser import MAX_DOC_CHARS, extract_document_text
from app.prompts import SCRIPT_FRAMEWORKS, SCRIPT_SYSTEM_PROMPT, build_script_user_prompt
from app.runtime import get_doc_semaphore, get_llm_semaphore, get_request_id, track_event
from app.storage import list_rule_documents, normalize_task_id, save_generated_scripts

logger = logging.getLogger(__name__)

ALLOWED_DURATIONS = ("60秒", "90秒", "120秒")
MIN_CUSTOM_DURATION_SEC = 5
MAX_CUSTOM_DURATION_SEC = 1800
ALLOWED_COUNTS = (1, 2, 3)


def normalize_duration(raw: str) -> str:
    """规范化视频时长：支持 60秒/90秒/120秒 及 5~1800 秒自定义时长（如 45 / 45s / 45秒）。"""
    text = (raw or "").strip() or "60秒"
    if text in ALLOWED_DURATIONS:
        return text
    match = re.fullmatch(r"(\d+)\s*(?:秒|s|S)?", text)
    if not match:
        raise ValueError(
            f"duration 仅支持 {' / '.join(ALLOWED_DURATIONS)} 或 {MIN_CUSTOM_DURATION_SEC}～{MAX_CUSTOM_DURATION_SEC} 秒的自定义时长"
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


def normalize_script_output(text: str) -> str:
    """后处理脚本输出：确保「发布文案与话题」中的 #话题 始终另起一行，不改动脚本正文。"""
    raw = (text or "").strip()
    if not raw:
        return raw

    body_match = re.search(r"\n\s*脚本正文[：:]", raw)
    if body_match:
        header_part = raw[: body_match.start()]
        body_part = raw[body_match.start() :]
    else:
        header_part = raw
        body_part = ""

    fixed_lines: list[str] = []
    for line in header_part.splitlines():
        stripped = line.strip()
        if (
            stripped
            and not stripped.startswith("#")
            and not re.match(r"^发布文案与话题[：:]?$", stripped)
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

    return ("\n".join(fixed_lines).rstrip() + body_part).strip()


def parse_multipart_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, dict]]:
    """使用 Python 标准库解析 multipart/form-data。"""
    if "multipart/form-data" not in (content_type or "").lower():
        raise ValueError("请求格式必须为 multipart/form-data")

    raw_message = (
        f"Content-Type: {content_type}\r\n"
        "MIME-Version: 1.0\r\n\r\n"
    ).encode("utf-8") + body

    msg = BytesParser(policy=email_default_policy).parsebytes(raw_message)
    if not msg.is_multipart():
        raise ValueError("无法解析 multipart/form-data 请求体")

    fields: dict[str, str] = {}
    files: dict[str, dict] = {}

    for part in msg.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            if filename:
                files[name] = {
                    "filename": filename,
                    "content_type": part.get_content_type(),
                    "content": payload,
                }
        else:
            fields[name] = payload.decode("utf-8", errors="replace")

    return fields, files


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

    try:
        from openai import OpenAI
    except ImportError:
        OpenAI = None

    if OpenAI is not None:
        base_url = provider_cfg["base_url"].rstrip("/")
        if base_url.endswith("/chat/completions"):
            base_url = base_url[: -len("/chat/completions")]
        client = OpenAI(
            api_key=provider_cfg["api_key"],
            base_url=base_url,
            timeout=60.0,
            max_retries=2,
        )
        completion = client.chat.completions.create(
            model=provider_cfg["model"],
            messages=[
                {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.7,
        )
        content = completion.choices[0].message.content or ""
        return normalize_script_output(content)

    # 兜底：若未安装 openai SDK，退回标准库 urllib
    base_url = provider_cfg["base_url"].rstrip("/")
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": provider_cfg["model"],
        "messages": [
            {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.7,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider_cfg['api_key']}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return normalize_script_output(data["choices"][0]["message"]["content"])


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
        base_url = provider_cfg["base_url"].rstrip("/")
        if base_url.endswith("/chat/completions"):
            base_url = base_url[: -len("/chat/completions")]
        async with AsyncOpenAI(
            api_key=provider_cfg["api_key"],
            base_url=base_url,
            timeout=60.0,
            max_retries=2,
        ) as client:
            completion = await client.chat.completions.create(
                model=provider_cfg["model"],
                messages=[
                    {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.7,
            )
        content = completion.choices[0].message.content or ""
        return normalize_script_output(content)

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
        f"发布文案与话题：\n"
        f"{topic}，看完这条少走弯路！\n"
        f"#好物推荐 #选购攻略 #实用干货\n\n"
        f"脚本正文：\n"
        f"{opening}\n\n"
        f"{body_ref}\n\n"
        f"所以大家在选的时候，直接对照自己的预算和使用习惯来挑，基本就不会踩坑。"
    )


def generate_scripts(fields: dict[str, str], files: dict[str, dict]) -> dict:
    """校验 FormData 参数、解析参考文档、按优先级调用模型并持久化脚本历史。"""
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
        parsed_doc = extract_document_text(ref_file["filename"], ref_file["content"])
        logger.info(
            "参考文档解析完成: file=%s ext=%s chars=%d truncated=%s",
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
    tid = normalize_task_id(fields.get("task_id", ""))
    rule_docs = list_rule_documents(tid)

    model_chain = config.get_model_chain("text")
    scripts = []
    overall_mode = "llm" if model_chain else "mock"
    used_providers: list[str] = []

    logger.info(
        "开始生成脚本: target=%s duration=%s count=%d rule_docs=%d extra_rules=%d ref_chars=%d model_chain=%s",
        target_question[:40] if target_question else "-",
        duration,
        count,
        len(rule_docs),
        len(rules_list),
        len(merged_reference),
        [f"{m['provider']}:{m['model']}" for m in model_chain] or ["mock"],
    )

    for i in range(count):
        text = ""
        item_mode = "mock"
        item_provider = "mock"
        item_model = "mock"

        for idx, provider_cfg in enumerate(model_chain):
            llm_started = time.perf_counter()
            try:
                text = _call_llm_script(
                    provider_cfg=provider_cfg,
                    target_question=target_question,
                    merged_reference=merged_reference,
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
            overall_mode = "mock"
            text = _build_mock_script(
                target_question=target_question,
                merged_reference=merged_reference,
                requirements=requirements,
                duration=duration,
                rules_list=rules_list,
                index=i,
            )

        tag = f"{item_provider}:{item_model}"
        if tag not in used_providers:
            used_providers.append(tag)

        scripts.append(
            {
                "target": target_question,
                "duration": duration,
                "text": text,
                "rules_used": rules_list,
                "mode": item_mode,
                "provider": item_provider,
                "model": item_model,
            }
        )

    saved_ids = save_generated_scripts(
        request_id=get_request_id(),
        duration=duration,
        rule_files=[d["filename"] for d in rule_docs],
        extra_rules=rules_list,
        reference_filename=merged_reference or None,
        requirements=requirements,
        scripts=scripts,
    )
    for item, sid in zip(scripts, saved_ids):
        item["id"] = sid

    return {
        "ok": True,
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


async def generate_scripts_async(
    fields: dict[str, str],
    files: dict[str, dict],
    task_id: str | None = None,
) -> dict:
    """异步并发版脚本生成：文档解析与 LLM 调用受全局信号量限流，规则与历史按 task_id 隔离。"""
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
    rule_docs = await asyncio.to_thread(list_rule_documents, tid)

    model_chain = config.get_model_chain("text")

    logger.info(
        "开始异步并发生成脚本: task=%s target=%s duration=%s script_type=%s count=%d rule_docs=%d extra_rules=%d ref_chars=%d model_chain=%s",
        tid,
        target_question[:40] if target_question else "-",
        duration,
        script_type or "-",
        count,
        len(rule_docs),
        len(rules_list),
        len(merged_reference),
        [f"{m['provider']}:{m['model']}" for m in model_chain] or ["mock"],
    )

    llm_sem = get_llm_semaphore()

    async def _generate_one(i: int) -> dict:
        text = ""
        item_mode = "mock"
        item_provider = "mock"
        item_model = "mock"

        for idx, provider_cfg in enumerate(model_chain):
            llm_started = time.perf_counter()
            try:
                async with llm_sem:
                    text = await _call_llm_script_async(
                        provider_cfg=provider_cfg,
                        target_question=target_question,
                        merged_reference=merged_reference,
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
            text = _build_mock_script(
                target_question=target_question,
                merged_reference=merged_reference,
                requirements=requirements,
                duration=duration,
                rules_list=rules_list,
                index=i,
            )

        return {
            "target": target_question,
            "duration": duration,
            "text": text,
            "rules_used": rules_list,
            "mode": item_mode,
            "provider": item_provider,
            "model": item_model,
        }

    scripts = list(await asyncio.gather(*(_generate_one(i) for i in range(count))))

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

    section_headers = ("发布文案与话题：", "发布文案与话题:", "脚本正文：", "脚本正文:")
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
        if line in section_headers or line.startswith(("发布文案与话题", "脚本正文")):
            run.bold = True
            run.font.size = Pt(12)

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()
