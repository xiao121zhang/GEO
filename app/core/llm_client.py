"""结构化诊断 LLM 公共调用层：模型路由、熔断冷却、瞬时重试与 4 级 JSON 自愈。

设计原则：
1. 模型只负责分析，程序只负责结构校验与容错，绝不改写模型分数、结论或证据。
2. 纯文本诊断优先 DeepSeek，连续 2 次连接失败后熔断冷却 60 秒并自动切换 Qwen。
3. JSON 模式下显式关闭思考（thinking / enable_thinking）避免模型报错或输出非 JSON。
4. 遇到 finish_reason='length'（截断）绝不本地补括号造假，直接触发精简重跑。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import re
import threading
import time
from typing import Any, Callable

import config
from app.core.call_log import ModelAttempt, call_batch, count_metric, model_request, record_failure
from app.core.runtime import get_llm_semaphore

from app.prompts.json_repair import (
    JSON_LENGTH_REPAIR_PROMPT,
    JSON_STRUCTURE_REPAIR_PROMPT,
    JSON_SYNTAX_REPAIR_PROMPT,
    build_json_structure_repair_user_prompt,
    build_json_syntax_repair_messages,
)

logger = logging.getLogger(__name__)

# 进程级 DeepSeek 熔断状态（连续 2 次连接/超时失败后冷却 60 秒）
_DEEPSEEK_FAIL_STREAK = 0
_DEEPSEEK_COOLDOWN_UNTIL = 0.0

# 进程级同步多模态 OpenAI 客户端连接池（供 PDF 多页并发与图片解析线程复用 TLS 连接）
_SYNC_VISION_CLIENTS: dict[tuple[str, str], Any] = {}
_SYNC_VISION_LOCK = threading.Lock()

TRANSIENT_HTTP_STATUS = {408, 429, 500, 502, 503, 504}


def call_sync_vision_chat(
    provider_cfg: dict[str, str],
    system_prompt: str,
    user_content: list[dict[str, Any]],
) -> str:
    """同步调用多模态视觉模型（复用连接池并自动剥离 Markdown 代码块围栏）。"""
    from openai import OpenAI

    base_url = provider_cfg["base_url"].rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[: -len("/chat/completions")]

    key = (base_url, provider_cfg["api_key"])
    with _SYNC_VISION_LOCK:
        client = _SYNC_VISION_CLIENTS.get(key)
        if client is None:
            client = OpenAI(
                api_key=provider_cfg["api_key"],
                base_url=base_url,
                timeout=90.0,
                max_retries=1,
            )
            _SYNC_VISION_CLIENTS[key] = client

    completion = client.chat.completions.create(
        model=provider_cfg["model"],
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=0.0,
    )
    return _strip_json_fences(completion.choices[0].message.content or "")


class AuditModelError(RuntimeError):
    """带错误分类的模型调用异常。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MODEL_ERROR",
        provider_status: int | None = None,
        retry_after: float | None = None,
        fallback_attempted: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.provider_status = provider_status
        self.retry_after = retry_after
        self.fallback_attempted = fallback_attempted


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").lstrip("\ufeff").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
    if text.endswith("```"):
        text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _escape_control_chars_in_strings(text: str) -> str:
    """将 JSON 字符串内部未转义的控制字符（换行/制表符等）安全转义。"""
    out: list[str] = []
    in_str = False
    escaped = False
    for ch in text:
        if not in_str:
            if ch == '"':
                in_str = True
            out.append(ch)
            continue
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_str = False
            out.append(ch)
            continue
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def recover_audit_json(raw: str) -> dict[str, Any]:
    """尝试解析并做安全级本地修复（不补齐截断内容，不编造事实）。"""
    cleaned = _strip_json_fences(raw)
    if not cleaned:
        raise ValueError("模型返回为空")

    # 截取最外层 JSON 对象（容忍模型前后偶尔附带短说明）
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = cleaned[first_brace : last_brace + 1]
    else:
        candidate = cleaned

    # 1. 直接解析
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 2. 转义字符串内部控制字符 + 清除闭合符前多余逗号
    repaired = _escape_control_chars_in_strings(candidate)
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    try:
        obj = json.loads(repaired)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 3. 去除尾随多余右括号（仅 1~2 个）
    trimmed = repaired
    for _ in range(2):
        if trimmed.endswith("}}") or trimmed.endswith("]}"):
            trimmed = trimmed[:-1]
            try:
                obj = json.loads(trimmed)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
        else:
            break

    raise ValueError("无法本地修复为合法 JSON 对象")


def _extract_error_meta(exc: Exception) -> tuple[str, int | None, float | None]:
    status = getattr(exc, "status_code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None) if resp is not None else None

    retry_after: float | None = None
    resp = getattr(exc, "response", None)
    if resp is not None:
        headers = getattr(resp, "headers", None) or {}
        ra = headers.get("retry-after") or headers.get("Retry-After")
        if ra:
            try:
                retry_after = float(ra)
            except (TypeError, ValueError):
                retry_after = None

    msg = str(exc).lower()
    if isinstance(exc, TimeoutError) or "timeout" in msg or "timed out" in msg:
        return "MODEL_TIMEOUT", status, retry_after
    if "connection" in msg or "connect" in msg or "network" in msg:
        return "MODEL_CONNECTION", status, retry_after
    if status == 429:
        return "MODEL_RATE_LIMIT", 429, retry_after
    return "MODEL_ERROR", status, retry_after


def _is_transient_error(exc: AuditModelError) -> bool:
    if exc.fallback_attempted:
        return False
    if exc.code in ("MODEL_TIMEOUT", "MODEL_CONNECTION", "MODEL_RATE_LIMIT"):
        return True
    return exc.provider_status in TRANSIENT_HTTP_STATUS


def _build_extra_body(
    cfg: dict[str, str],
    json_mode: bool,
    *,
    disable_thinking: bool | None = None,
) -> dict[str, Any]:
    """关闭 DeepSeek / Qwen3 混合模型的思考模式（JSON 模式默认关闭，非 JSON 可显式指定）。"""
    should_disable = json_mode if disable_thinking is None else bool(disable_thinking)
    if not should_disable:
        return {}
    provider = (cfg.get("provider") or "").lower()
    model = (cfg.get("model") or "").lower()
    if provider == "deepseek":
        return {"thinking": {"type": "disabled"}}
    if provider == "dashscope" and ("qwen3" in model or "qwq" in model):
        return {"enable_thinking": False}
    return {}


def _ordered_text_chain() -> list[dict[str, str]]:
    chain = config.get_model_chain("text")
    now = time.monotonic()
    if now < _DEEPSEEK_COOLDOWN_UNTIL and len(chain) > 1:
        non_ds = [c for c in chain if c.get("provider") != "deepseek"]
        ds = [c for c in chain if c.get("provider") == "deepseek"]
        return non_ds + ds
    return chain


def _record_provider_outcome(provider: str, ok: bool, code: str = "") -> None:
    global _DEEPSEEK_FAIL_STREAK, _DEEPSEEK_COOLDOWN_UNTIL
    if provider != "deepseek":
        return
    if ok:
        if _DEEPSEEK_FAIL_STREAK >= 2 or _DEEPSEEK_COOLDOWN_UNTIL > 0.0:
            logger.info("模型连接已恢复: provider=deepseek failures=%d", _DEEPSEEK_FAIL_STREAK)
        _DEEPSEEK_FAIL_STREAK = 0
        _DEEPSEEK_COOLDOWN_UNTIL = 0.0
        return
    if code in ("MODEL_TIMEOUT", "MODEL_CONNECTION"):
        _DEEPSEEK_FAIL_STREAK += 1
        if _DEEPSEEK_FAIL_STREAK >= 2:
            now = time.monotonic()
            if now >= _DEEPSEEK_COOLDOWN_UNTIL:
                logger.warning("DeepSeek 连续连接失败，进入 60s 冷却期: failures=%d", _DEEPSEEK_FAIL_STREAK)
            _DEEPSEEK_COOLDOWN_UNTIL = now + 60.0


def _clip_log_text(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "..."


def _to_plain_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    model_dump = getattr(obj, "model_dump", None)
    if callable(model_dump):
        try:
            dumped = model_dump(exclude_none=True)
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    extra = getattr(obj, "model_extra", None)
    return dict(extra) if isinstance(extra, dict) else {}


def _extract_web_search_meta(resp: Any, choice: Any) -> dict[str, Any]:
    """从模型响应中提取联网搜索元信息（仅用于日志排查，不改变业务输出）。"""
    resp_dict = _to_plain_dict(resp)
    choice_dict = _to_plain_dict(choice)
    msg_dict = _to_plain_dict(getattr(choice, "message", None)) or _to_plain_dict(choice_dict.get("message"))
    usage_dict = _to_plain_dict(getattr(resp, "usage", None)) or _to_plain_dict(resp_dict.get("usage"))

    meta: dict[str, Any] = {}

    ws_count = usage_dict.get("web_search_requests")
    server_tool_use = _to_plain_dict(usage_dict.get("server_tool_use"))
    if server_tool_use:
        tool_search = server_tool_use.get("tool_search")
        tool_fetch = server_tool_use.get("tool_fetch")
        tool_image_search = server_tool_use.get("tool_image_search")
        if any(isinstance(v, int) and not isinstance(v, bool) for v in (tool_search, tool_fetch, tool_image_search)):
            meta["server_tool_use"] = {
                k: v
                for k, v in (
                    ("tool_search", tool_search),
                    ("tool_fetch", tool_fetch),
                    ("tool_image_search", tool_image_search),
                )
                if isinstance(v, int) and not isinstance(v, bool)
            }
        if ws_count is None:
            ws_count = server_tool_use.get("web_search_requests")
            if ws_count is None and isinstance(tool_search, int) and not isinstance(tool_search, bool):
                ws_count = tool_search
    if isinstance(ws_count, int) and not isinstance(ws_count, bool):
        meta["web_search_requests"] = ws_count

    raw_tool_calls = msg_dict.get("server_tool_calls") or choice_dict.get("server_tool_calls") or []
    nested_sources: list[dict[str, Any]] = []
    if isinstance(raw_tool_calls, list) and raw_tool_calls:
        calls = []
        for item in raw_tool_calls[:10]:
            d = _to_plain_dict(item)
            inner_items = d.get("calls") if isinstance(d.get("calls"), list) else [d]
            for inner in inner_items[:10]:
                if len(calls) >= 10:
                    break
                cd = _to_plain_dict(inner)
                entry: dict[str, Any] = {}
                for k in ("type", "name", "kind", "status"):
                    if cd.get(k):
                        entry[k] = _clip_log_text(cd[k], 64)
                action = _to_plain_dict(cd.get("action"))
                queries = action.get("queries")
                if isinstance(queries, list) and queries:
                    entry["queries"] = [_clip_log_text(q, 160) for q in queries[:10] if q]
                inp = _to_plain_dict(cd.get("input")) or cd
                for k in ("query", "url"):
                    if inp.get(k):
                        entry[k] = _clip_log_text(inp[k], 200)
                if action.get("url") and "url" not in entry:
                    entry["url"] = _clip_log_text(action["url"], 260)
                raw_src = cd.get("sources")
                if isinstance(raw_src, list) and raw_src:
                    for src in raw_src:
                        if len(nested_sources) >= 15:
                            break
                        sd = _to_plain_dict(src)
                        if sd:
                            nested_sources.append(sd)
                    entry["source_count"] = len(raw_src)
                if entry:
                    calls.append(entry)
        if calls:
            meta["server_tool_calls"] = calls

    raw_results = msg_dict.get("search_results") or resp_dict.get("search_results")
    if not raw_results and isinstance(resp_dict.get("search_info"), dict):
        raw_results = resp_dict["search_info"].get("search_results")
    if not raw_results and nested_sources:
        raw_results = nested_sources
    if isinstance(raw_results, list) and raw_results:
        results = []
        for item in raw_results[:15]:
            d = _to_plain_dict(item)
            entry = {}
            if d.get("title"):
                entry["title"] = _clip_log_text(d["title"], 120)
            if d.get("url") or d.get("link"):
                entry["url"] = _clip_log_text(d.get("url") or d.get("link"), 260)
            if d.get("site_name") or d.get("source"):
                entry["site"] = _clip_log_text(d.get("site_name") or d.get("source"), 60)
            snippet = d.get("snippet") or d.get("content") or d.get("summary")
            if snippet:
                entry["snippet"] = _clip_log_text(snippet, 120)
            if entry:
                results.append(entry)
        if results:
            meta["search_results"] = results

    raw_annotations = msg_dict.get("annotations") or []
    if isinstance(raw_annotations, list) and raw_annotations:
        citations = []
        for item in raw_annotations[:15]:
            d = _to_plain_dict(item)
            cite = _to_plain_dict(d.get("url_citation")) or d
            entry = {}
            if cite.get("title"):
                entry["title"] = _clip_log_text(cite["title"], 120)
            if cite.get("url"):
                entry["url"] = _clip_log_text(cite["url"], 260)
            if cite.get("snippet") or cite.get("content"):
                entry["snippet"] = _clip_log_text(cite.get("snippet") or cite.get("content"), 120)
            if entry:
                citations.append(entry)
        if citations:
            meta["citations"] = citations

    if meta:
        meta["search_result_count"] = len(meta.get("search_results") or [])
        meta["citation_count"] = len(meta.get("citations") or [])
    return meta


def _log_web_search_meta(resp: Any, choice: Any, provider: str, model: str) -> None:
    """将联网搜索元信息写入日志并统计搜索次数（不影响主流程）。"""
    try:
        search_meta = _extract_web_search_meta(resp, choice)
        ws_count = search_meta.get("web_search_requests")
        if isinstance(ws_count, int) and ws_count > 0:
            count_metric("web_search_requests", ws_count)
        if search_meta:
            logger.info(
                "模型联网搜索明细: provider=%s model=%s %s",
                provider,
                model,
                json.dumps(search_meta, ensure_ascii=False),
            )
        else:
            logger.info(
                "模型联网搜索未返回检索明细: provider=%s model=%s",
                provider,
                model,
            )
    except Exception:
        logger.debug("提取联网搜索日志明细失败", exc_info=True)


async def complete_model_async(
    messages: list[dict[str, Any]],
    *,
    task_type: str = "text",
    json_mode: bool = False,
    long_context: bool = False,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout_sec: float | None = None,
    attempts: list[ModelAttempt] | None = None,
    web_search: bool | None = None,
    force_web_search: bool = False,
    search_meta_out: dict[str, Any] | None = None,
    disable_thinking: bool | None = None,
    deadline_monotonic: float | None = None,
) -> tuple[str, str]:
    """统一模型调用（支持 DeepSeek→Qwen 自动降级、JSON 关闭思考、finish_reason 截断检测）。

    返回 `(content, model_used)`。
    """
    from openai import AsyncOpenAI

    chain = _ordered_text_chain() if task_type == "text" else config.get_model_chain(task_type)
    if not chain:
        raise AuditModelError(f"未配置可用的 {task_type} 模型链", code="MODEL_NOT_CONFIGURED")

    llm_sem = get_llm_semaphore()
    last_exc: AuditModelError | None = None
    fallback_attempted = False

    def remaining_budget() -> float | None:
        if deadline_monotonic is None:
            return None
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            count_metric("deadline_exhausted")
            raise AuditModelError("脚本生成时间预算已耗尽", code="MODEL_TIMEOUT", fallback_attempted=fallback_attempted)
        return remaining

    @asynccontextmanager
    async def model_slot():
        remaining = remaining_budget()
        if remaining is None:
            async with llm_sem:
                yield
            return
        try:
            async with asyncio.timeout(remaining):
                await llm_sem.acquire()
        except TimeoutError as exc:
            count_metric("deadline_exhausted")
            raise AuditModelError("脚本生成排队时间预算已耗尽", code="MODEL_TIMEOUT", fallback_attempted=fallback_attempted) from exc
        try:
            yield
        finally:
            llm_sem.release()

    async def _send(client, params, tag, attempt_deadline):
        remaining = remaining_budget()
        with model_request(tag, attempts):
            if attempt_deadline is None:
                return await client.chat.completions.create(**params)
            timeout = min(remaining, attempt_deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError("model attempt timeout")
            async with asyncio.timeout(timeout):
                return await client.chat.completions.create(**params)

    with call_batch(task_type, model=chain[0]["model"]):
        for idx, cfg in enumerate(chain):
            provider = cfg["provider"]
            model = cfg["model"]
            base_url = cfg["base_url"].rstrip("/")
            if base_url.endswith("/chat/completions"):
                base_url = base_url[: -len("/chat/completions")]

            if timeout_sec is not None:
                req_timeout = timeout_sec
            elif provider == "deepseek":
                req_timeout = 120.0 if long_context else 60.0
            else:
                req_timeout = 180.0 if (long_context or task_type != "text") else 110.0

            kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            if max_tokens is not None:
                kwargs["max_tokens"] = max_tokens
            elif long_context:
                kwargs["max_tokens"] = 8192

            extra_body = _build_extra_body(cfg, json_mode=json_mode, disable_thinking=disable_thinking)
            search_tools: list[dict[str, Any]] | None = None
            search_extra: dict[str, Any] = {}
            search_requested = False
            # JSON 结构化审核/编译任务需封闭证据源且追求低延迟，不启用联网搜索；调用方也可显式传 web_search=False 关闭
            allow_search = (task_type == "text" and not json_mode) if web_search is None else bool(web_search)
            if task_type == "text" and (allow_search or force_web_search):
                search_tools, search_extra = config.build_web_search_params(
                    provider,
                    enabled=True if force_web_search else None,
                )
                if search_tools:
                    kwargs["tools"] = search_tools
                    search_requested = True
                if search_extra:
                    extra_body = {**extra_body, **search_extra}
                    search_requested = True
            if force_web_search and not search_requested:
                continue
            if force_web_search and provider == 'dashscope':
                extra_body['search_options'] = {'forced_search': True, 'enable_source': True}
            if extra_body:
                kwargs["extra_body"] = extra_body

            failure_stage = "model_client"
            started = time.perf_counter()
            try:
                resp = None
                for provider_try in range(2):
                    failure_stage = "model_client"
                    try:
                        async with model_slot():
                            remaining = remaining_budget()
                            attempt_timeout = min(req_timeout, remaining) if remaining is not None else req_timeout
                            attempt_deadline = time.monotonic() + attempt_timeout if remaining is not None else None
                            async with AsyncOpenAI(
                                api_key=cfg["api_key"],
                                base_url=base_url,
                                timeout=attempt_timeout,
                                max_retries=0,
                            ) as client:
                                failure_stage = None  # SDK 调用异常已由 model_request 记录。
                                try:
                                    resp = await _send(client, kwargs, f"{provider}:{model}", attempt_deadline)
                                except Exception as inner_exc:
                                    inner_msg = str(inner_exc).lower()
                                    if not force_web_search and (extra_body or search_tools) and any(
                                        k in inner_msg for k in ("thinking", "extra", "tool", "search", "unsupported")
                                    ):
                                        count_metric("retries")
                                        count_metric("unsupported_params")
                                        kwargs.pop("tools", None)
                                        kwargs.pop("extra_body", None)
                                        if search_requested:
                                            count_metric("search_disabled_retry")
                                        search_requested = False
                                        resp = await _send(client, kwargs, f"{provider}:{model}", attempt_deadline)
                                    else:
                                        raise
                        break
                    except Exception as retry_cand_exc:
                        _, cand_status, _ = _extract_error_meta(retry_cand_exc)
                        rem = remaining_budget()
                        # 仅对服务端瞬时 5xx 做 1 次快速同模型自愈重试（0.4s），避免偶发 500 盲切慢速备选模型
                        if provider_try == 0 and cand_status in {500, 502, 503, 504} and (rem is None or rem > 20.0):
                            count_metric("retries")
                            await asyncio.sleep(0.4)
                            continue
                        raise

                failure_stage = "model_response"
                choice = resp.choices[0]
                msg_obj = getattr(choice, "message", None)
                finish_reason = getattr(choice, "finish_reason", None)
                content = (getattr(msg_obj, "content", None) or "").strip()
                _record_provider_outcome(provider, ok=True)

                if search_requested:
                    extracted_meta = _extract_web_search_meta(resp, choice)
                    if search_meta_out is not None:
                        search_meta_out.clear()
                        search_meta_out.update(extracted_meta)
                    _log_web_search_meta(resp, choice, provider, model)

                if finish_reason == "length":
                    raise AuditModelError(
                        f"模型 {provider}:{model} 输出达到长度上限被截断",
                        code="MODEL_OUTPUT_LENGTH",
                        fallback_attempted=fallback_attempted,
                    )
                if not content:
                    raise AuditModelError(
                        f"模型 {provider}:{model} 返回内容为空",
                        code="MODEL_EMPTY_OUTPUT",
                        fallback_attempted=fallback_attempted,
                    )
                count_metric("output_chars", len(content))
                return content, f"{provider}:{model}"
            except AuditModelError as exc:
                last_exc = exc
                if exc.code == "MODEL_EMPTY_OUTPUT" and idx + 1 < len(chain):
                    count_metric("fallbacks")
                    fallback_attempted = True
                    continue
                if exc.code == "MODEL_OUTPUT_LENGTH" or (
                    deadline_monotonic is not None and exc.code == "MODEL_TIMEOUT"
                ):
                    raise
            except Exception as exc:
                if failure_stage:
                    record_failure(failure_stage, exc)
                    if attempts is not None:
                        if failure_stage == "model_response":
                            # 网络请求成功但响应格式异常，不把同一次调用记成两次。
                            previous = attempts.pop()
                            elapsed_ms = previous.duration_ms
                        else:
                            elapsed_ms = int((time.perf_counter() - started) * 1000)
                        attempts.append(ModelAttempt(f"{provider}:{model}", elapsed_ms, type(exc).__name__))
                code, status, retry_after = _extract_error_meta(exc)
                _record_provider_outcome(provider, ok=False, code=code)
                last_exc = AuditModelError(
                    f"{provider}:{model} 调用失败: {exc}",
                    code=code,
                    provider_status=status,
                    retry_after=retry_after,
                    fallback_attempted=fallback_attempted,
                )
                count_metric(code)
                if status is not None:
                    count_metric(f"http_{status}")
                if idx + 1 < len(chain):
                    count_metric("fallbacks")
                    fallback_attempted = True

        raise last_exc or AuditModelError("所有候选模型调用失败")


async def retry_step_async(
    step_name: str,
    action: Callable[[], Any],
    *,
    retry_rounds: int = 2,
) -> Any:
    """对瞬时模型错误执行最多 2 轮指数退避重试（1s、2s）。"""
    for attempt in range(retry_rounds + 1):
        try:
            return await action()
        except AuditModelError as exc:
            if attempt >= retry_rounds or not _is_transient_error(exc):
                raise
            delay = exc.retry_after if (exc.retry_after and 0 < exc.retry_after <= 15) else float(2**attempt)
            count_metric("retries")
            count_metric("retry_transient")
            await asyncio.sleep(delay)


def _merge_dict_fields(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """结构修复合并：新结果覆盖对应字段，模型未返回的字段保留上一轮值。"""
    if not isinstance(previous, dict):
        return current
    merged = dict(previous)
    for k, v in current.items():
        if v is not None and v != [] and v != "":
            merged[k] = v
    return merged



async def request_audit_json(
    messages: list[dict[str, Any]],
    *,
    validate: Callable[[dict[str, Any]], list[str]],
    task_type: str = "text",
    long_context: bool = True,
    max_repair_rounds: int = 2,
    trace_name: str = "audit",
    task_id: str = "-",
    merge_partial_repairs: bool = True,
) -> tuple[dict[str, Any], str]:
    """结构化诊断调用核心（JSON 模式 + 本地修复 + 语法修复 + 结构修复 + 截断精简重试）。

    validate(obj) 返回问题列表；空列表表示校验通过。
    merge_partial_repairs=False 时以完整重写结果替换前一轮，允许清除错误字段。
    返回 `(validated_dict, model_used)`。
    """
    current_messages = list(messages)
    previous_obj: dict[str, Any] | None = None
    last_model = ""
    last_err = ""

    with call_batch(trace_name, task_id=task_id):
        for round_idx in range(max_repair_rounds + 1):
            try:
                raw, model_used = await retry_step_async(
                    f"{trace_name}_r{round_idx}",
                    lambda: complete_model_async(
                        current_messages,
                        task_type=task_type,
                        json_mode=True,
                        long_context=long_context,
                        temperature=0.0,
                    ),
                )
                last_model = model_used
            except AuditModelError as exc:
                if exc.code == "MODEL_OUTPUT_LENGTH" and round_idx < max_repair_rounds:
                    count_metric("retries")
                    count_metric("retry_length")
                    current_messages = list(messages) + [
                        {"role": "user", "content": JSON_LENGTH_REPAIR_PROMPT},
                    ]
                    continue
                raise

            # 1. JSON 解析 / 本地安全修复
            try:
                parsed = recover_audit_json(raw)
            except Exception as parse_exc:
                last_err = f"JSON解析失败: {parse_exc}"
                if round_idx >= max_repair_rounds:
                    raise AuditModelError(last_err, code="INVALID_JSON") from parse_exc
                count_metric("retries")
                count_metric("retry_syntax")
                snippet = raw[:24000]
                current_messages = build_json_syntax_repair_messages(parse_exc, snippet)
                continue

            merged = _merge_dict_fields(previous_obj, parsed) if merge_partial_repairs else parsed
            issues = validate(merged)
            if not issues:
                return merged, last_model

            previous_obj = merged
            last_err = "；".join(issues[:5])
            if round_idx >= max_repair_rounds:
                raise AuditModelError(f"结构校验未通过: {last_err}", code="SCHEMA_INVALID")

            count_metric("retries")
            count_metric("retry_schema")
            prev_text = json.dumps(merged, ensure_ascii=False)[:24000]
            current_messages = list(messages) + [
                {"role": "user", "content": build_json_structure_repair_user_prompt(issues, prev_text)}
            ]

        raise AuditModelError(last_err or "诊断结构化调用失败")
