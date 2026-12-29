"""提问词推荐业务层：基于产品资料生成、修复、分类校验和历史去重，校验后直接入库。"""

import asyncio
import json
import logging
import re

from app.core import llm_client, storage
from app.core.question_rules import (
    ALLOWED_COUNTS,
    ALLOWED_QUESTION_TYPES,
    DEFAULT_COUNT,
    DEFAULT_QUESTION_TYPE,
    MANUAL_QUESTION_SOURCE,
    MAX_INTENT_LENGTH,
    MAX_QUESTION_LENGTH,
    normalize_question_source,
    question_text_key,
)
from app.prompts.questions import (
    QUESTION_GENERATION_INSTRUCTION as _GENERATION_INSTRUCTION,
    QUESTION_INTENTS as _INTENTS,
    QUESTION_REPAIR_INSTRUCTION as _REPAIR_INSTRUCTION,
    QUESTION_SEARCH_INSTRUCTION as _SEARCH_INSTRUCTION,
    build_question_repair_user_prompt,
    build_question_user_prompt as _build_user_prompt,
)

logger = logging.getLogger(__name__)
MAX_QUESTION_REFERENCE_CHARS = 6000


class QuestionRecommendationError(RuntimeError):
    """推荐业务统一异常；只向接口层传递稳定错误码和可公开的提示。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _clean_field(value: str | None, label: str, max_length: int | None = None) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise QuestionRecommendationError("INVALID_REQUEST", f"{label}必须是文本")
    value = value.strip()
    if max_length is not None and len(value) > max_length:
        raise QuestionRecommendationError("INVALID_REQUEST", f"{label}不能超过 {max_length} 字")
    return value


def _normalize_question_type(value: object) -> str:
    if value is None or value == "":
        return DEFAULT_QUESTION_TYPE
    if not isinstance(value, str):
        raise QuestionRecommendationError("INVALID_REQUEST", "提问词类型必须是文本")
    cleaned = value.strip().lower()
    if cleaned not in ALLOWED_QUESTION_TYPES:
        raise QuestionRecommendationError("INVALID_REQUEST", "提问词类型仅支持 generic 或 brand")
    return cleaned


def _normalize_count(value: object) -> int:
    if value is None or value == "":
        return DEFAULT_COUNT
    if isinstance(value, bool) or not isinstance(value, int) or value not in ALLOWED_COUNTS:
        supported_counts = "、".join(map(str, ALLOWED_COUNTS))
        raise QuestionRecommendationError("INVALID_REQUEST", f"生成数量仅支持 {supported_counts}")
    return value


def _clean_reference_text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise QuestionRecommendationError("INVALID_REQUEST", "参考资料必须是文本")
    cleaned = re.sub(r"\r\n?", "\n", value).replace("\x00", "").strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned[:MAX_QUESTION_REFERENCE_CHARS].rstrip()


def _normalize_question(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().rstrip("？?。！!").rstrip()
    return text + "？" if text and len(text) < MAX_QUESTION_LENGTH else ""


def _normalize_intent(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > MAX_INTENT_LENGTH:
        return ""
    return text


def _target_brand_terms(category: str, brand: str, product: str) -> list[str]:
    """提取目标品牌与具体产品/子品牌专属标识词（自动排除纯品类词），供通用型禁词与品牌定向型命中复用。"""
    terms: list[str] = []
    cat_key = question_text_key(category)
    brand_key = question_text_key(brand)
    prod_key = question_text_key(product)

    if brand_key:
        terms.append(brand_key)

    generic_prod_aliases = {cat_key, f"家用{cat_key}", f"商用{cat_key}"} if cat_key else set()
    if prod_key and prod_key not in generic_prod_aliases:
        terms.append(prod_key)
        # 提取去掉品牌前缀、品类后缀与常见版本/系列后缀后的具体产品/子品牌词干（如“卡萨帝洗碗机” -> “卡萨帝”）
        stem = prod_key
        if brand_key and stem.startswith(brand_key):
            stem = stem[len(brand_key):]
        if cat_key and stem.endswith(cat_key):
            stem = stem[: -len(cat_key)]
        for suffix in ("系列", "旗舰版", "尊享版", "标准版", "青春版", "升级版", "pro", "max", "plus", "款", "型", "版"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        if len(stem) >= 2 and stem not in generic_prod_aliases and stem not in ("家用", "商用", "智能", "新款", "全自动"):
            terms.append(stem)

    return list(dict.fromkeys(terms))


_forbidden_generic_terms = _target_brand_terms


def _parse_questions(
    raw: str,
    *,
    category: str = "",
    brand: str,
    product: str = "",
    question_type: str,
    count: int,
    history_questions: tuple[str, ...] = (),
) -> list[dict]:
    items = json.loads(raw)
    if not isinstance(items, list):
        raise ValueError("缺少提问词列表")
    if not items:
        return []

    target_terms = _target_brand_terms(category, brand, product)
    questions: dict[str, dict] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        text = _normalize_question(entry.get("question"))
        text_key = question_text_key(text)
        if not text_key or text_key in questions:
            continue
        intent = _normalize_intent(entry.get("user_intent"))
        dimension = _normalize_intent(entry.get("focus_dimension"))
        if intent not in _INTENTS or not dimension:
            continue
        if question_type == "brand":
            if target_terms and not any(term in text_key for term in target_terms):
                continue
        else:
            if any(term in text_key for term in target_terms):
                continue
        questions[text_key] = {"text": text, "type": question_type, "intent": intent, "focus_dimension": dimension}

    if not questions:
        raise ValueError("缺少符合要求的有效提问词")
    history = {question_text_key(q) for q in history_questions}
    return [item for key, item in questions.items() if key not in history][:count]


async def _call_question_model(system_prompt: str, user_prompt: str, *, repair: bool = False) -> tuple[str, str]:
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]
    try:
        return await llm_client.complete_model_async(
            messages,
            task_type="text",
            web_search=not repair,
            json_mode=False,  # 网关的 JSON 模式限定顶层为对象，此处需要数组。
            temperature=0.2 if repair else 0.6,
            disable_thinking=True,
        )
    except Exception as exc:
        raise QuestionRecommendationError("QUESTION_MODEL_ERROR", "推荐模型暂不可用，请稍后重试") from exc


async def _generate_questions(
    task_meta: dict,
    *,
    question_type: str,
    count: int,
    reference_text: str = "",
    history_questions: tuple[str, ...] = (),
) -> tuple[list[dict], str]:
    brand = task_meta["brand"]
    options = dict(category=task_meta["category"], brand=brand, product=task_meta["product"],
                   question_type=question_type, count=count, history_questions=history_questions)
    prompt = _build_user_prompt(task_meta, question_type, count, reference_text, history_questions)
    logger.info(
        "提问词推荐开始: has_brand=%s type=%s requested_count=%d has_ref=%s",
        bool(brand),
        question_type,
        count,
        bool(reference_text),
    )
    raw, model = await _call_question_model(_GENERATION_INSTRUCTION + _SEARCH_INSTRUCTION, prompt)
    try:
        return _parse_questions(raw, **options), model
    except ValueError as exc:
        logger.warning("提问词首轮结果未通过校验，执行一次离线修复: reason=%s", exc)

    repair_prompt = build_question_repair_user_prompt(prompt, raw)
    repaired, _ = await _call_question_model(_GENERATION_INSTRUCTION + _REPAIR_INSTRUCTION, repair_prompt, repair=True)
    try:
        return _parse_questions(repaired, **options), model
    except ValueError as exc:
        logger.warning("提问词离线修复结果仍未通过校验: reason=%s", exc)
        raise QuestionRecommendationError("QUESTION_OUTPUT_INVALID", "推荐结果不符合要求，请重新生成") from exc


async def recommend_questions_async(
    *,
    user_id: str,
    task_id: str,
    task_name: str = "",
    category: str = "",
    brand: str = "",
    product: str = "",
    question_type: object = DEFAULT_QUESTION_TYPE,
    count: object = DEFAULT_COUNT,
    replace: object = False,
    reference_text: object = "",
    history_questions: object = None,
) -> dict:
    if history_questions is None:
        history_questions = []
    if not isinstance(history_questions, list) or not all(
        isinstance(q, str) and len(q) <= MAX_QUESTION_LENGTH for q in history_questions
    ):
        raise QuestionRecommendationError("INVALID_REQUEST", "历史提问词必须是有效的文本数组")
    task_meta = {
        "task_name": _clean_field(task_name, "任务名称", 255),
        "category": _clean_field(category, "品类", 128),
        "brand": _clean_field(brand, "品牌", 128),
        "product": _clean_field(product, "产品名称", 255),
    }
    requested_type = _normalize_question_type(question_type)
    requested_count = _normalize_count(count)
    cleaned_ref = _clean_reference_text(reference_text)
    if not isinstance(replace, bool):
        raise QuestionRecommendationError("INVALID_REQUEST", "重新推荐标记 replace 必须是布尔值")
    if not all(task_meta.values()):
        raise QuestionRecommendationError("INVALID_REQUEST", "请完整填写任务名称、品类、品牌和产品名称")

    if not cleaned_ref:
        ref_docs = await asyncio.to_thread(storage.list_rule_documents, task_id, "reference", user_id)
        if ref_docs:
            merged_docs = "\n\n".join(
                str(doc.get("markdown_text") or "").strip()
                for doc in ref_docs
                if str(doc.get("markdown_text") or "").strip()
            )
            cleaned_ref = _clean_reference_text(merged_docs)

    items, model = await _generate_questions(
        task_meta,
        question_type=requested_type,
        count=requested_count,
        reference_text=cleaned_ref,
        history_questions=tuple(history_questions),
    )
    logger.info("提问词校验完成，开始入库: count=%d", len(items))
    try:
        questions = await asyncio.to_thread(
            storage.save_recommended_questions,
            user_id,
            task_id,
            task_meta,
            items,
            replace_ai=replace,
        )
    except Exception as exc:
        raise QuestionRecommendationError("QUESTION_SAVE_FAILED", "推荐提问词入库失败，请稍后重试") from exc
    saved_count = 0
    for question in questions:
        saved_count += int(question.pop("inserted"))
    return {
        "model": model,
        "has_brand": True,
        "question_type": requested_type,
        "saved_count": saved_count,
        "questions": questions,
    }


async def sync_questions_async(
    *,
    user_id: str,
    task_id: str,
    task_name: str = "",
    category: str = "",
    brand: str = "",
    product: str = "",
    questions: object = None,
) -> dict:
    """校验并全量同步当前任务的提问词清单（支持手动上传新增、编辑、删除；严格禁止同任务混用 AI 与手动上传）。"""
    task_meta = {
        "task_name": _clean_field(task_name, "任务名称", 255),
        "category": _clean_field(category, "品类", 128),
        "brand": _clean_field(brand, "品牌", 128),
        "product": _clean_field(product, "产品名称", 255),
    }
    if not isinstance(questions, list):
        raise QuestionRecommendationError("INVALID_REQUEST", "questions 必须是数组")

    brand_key = task_meta["brand"].casefold()
    cleaned: list[dict] = []
    incoming_sources: set[str] = set()
    for entry in questions:
        if not isinstance(entry, dict):
            raise QuestionRecommendationError("INVALID_REQUEST", "提问词项必须是对象")
        raw_text = entry.get("text")
        if not isinstance(raw_text, str):
            raise QuestionRecommendationError("INVALID_REQUEST", "提问词内容必须是文本")
        text = raw_text.strip()
        if not text:
            continue
        if len(text) > MAX_QUESTION_LENGTH:
            raise QuestionRecommendationError("INVALID_REQUEST", f"单条提问词不能超过 {MAX_QUESTION_LENGTH} 字")

        raw_type = str(entry.get("type") or "").strip().lower()
        if raw_type in ALLOWED_QUESTION_TYPES:
            q_type = raw_type
        else:
            q_type = "brand" if (brand_key and brand_key in text.casefold()) else "generic"

        raw_intent = entry.get("intent") if entry.get("intent") is not None else entry.get("dimension")
        intent = _normalize_intent(raw_intent) if raw_intent else ""
        source = normalize_question_source(entry.get("source"), MANUAL_QUESTION_SOURCE)
        incoming_sources.add(source)

        cleaned.append({"text": text, "type": q_type, "intent": intent, "source": source})

    if len(incoming_sources) > 1:
        raise QuestionRecommendationError("INVALID_REQUEST", "同一任务不支持混用 AI 智能推荐与手动上传，请新建任务")

    try:
        synced = await asyncio.to_thread(storage.sync_task_questions, user_id, task_id, task_meta, cleaned)
    except Exception as exc:
        raise QuestionRecommendationError("QUESTION_SAVE_FAILED", "提问词同步入库失败，请稍后重试") from exc
    return {"task_id": task_id, **synced}
