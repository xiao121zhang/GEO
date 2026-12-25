import logging
from io import BytesIO

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from pydantic import BaseModel, Field

from app.core.runtime import log_ref, track_event
from app.core.task_scope import MAX_TASK_ID_LENGTH
from app.questions.recommender import QuestionRecommendationError, recommend_questions_async, sync_questions_async
from .common import CurrentUser, Timer, extract_task_id, json_resp, logger, read_json_object

router = APIRouter()
_QUESTION_ERROR_STATUS = {
    "INVALID_REQUEST": 400,
    "QUESTION_MODEL_ERROR": 502,
    "QUESTION_OUTPUT_INVALID": 502,
    "QUESTION_SAVE_FAILED": 500,
}


async def _parse_question_request_body(request: Request) -> tuple[dict, str]:
    try:
        body = await read_json_object(request)
    except ValueError as exc:
        raise QuestionRecommendationError("INVALID_REQUEST", "请求体必须是有效的 JSON 对象") from exc
    explicit_task_id = body.get("task_id", "")
    if not isinstance(explicit_task_id, str) or len(explicit_task_id.strip()) > MAX_TASK_ID_LENGTH:
        raise QuestionRecommendationError("INVALID_REQUEST", f"任务 ID 必须是 {MAX_TASK_ID_LENGTH} 字以内的文本")
    return body, extract_task_id(request, explicit_task_id)


def _question_error(exc: QuestionRecommendationError, event: str, task_id: str, user: dict, timer: Timer):
    status_code = _QUESTION_ERROR_STATUS.get(exc.code, 500)
    logger.log(
        logging.WARNING if status_code == 400 else logging.ERROR,
        "提问词推荐失败: code=%s cause=%s" if event == "question_recommend" else "提问词同步失败: code=%s cause=%s",
        exc.code, type(exc.__cause__ or exc).__name__,
    )
    track_event(
        event, status="invalid" if status_code == 400 else "error", task_id=log_ref(task_id),
        user_id=user["id"], error_code=exc.code, duration_ms=timer.elapsed_ms(),
    )
    return json_resp({"ok": False, "error": str(exc), "code": exc.code}, status_code)


class QuestionExport(BaseModel):
    rows: list[tuple[str, str, str, str]] = Field(min_length=1, max_length=1048575)


@router.post("/api/questions/export", response_class=Response)
def export_questions(body: QuestionExport, user: CurrentUser) -> Response:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("提问词")
    sheet.append(["提问词", "用户意图", "提问词类型", "来源"])
    for row in body.rows:
        cells = [WriteOnlyCell(sheet, value=value) for value in row]
        for cell in cells:
            cell.data_type = "s"  # 用户输入即使以等号开头也只作为文本导出。
        sheet.append(cells)
    output = BytesIO()
    workbook.save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/api/questions/recommend")
async def api_recommend_questions(request: Request, user: CurrentUser) -> JSONResponse:
    timer = Timer()
    task_id = extract_task_id(request)
    try:
        body, task_id = await _parse_question_request_body(request)
        if body.get("preview"):
            raise QuestionRecommendationError("INVALID_REQUEST", "生成方式已更新，请刷新页面后重试")
        result = await recommend_questions_async(
            user_id=user["username"],
            task_id=task_id,
            task_name=body.get("task_name", ""),
            category=body.get("category", ""),
            brand=body.get("brand", ""),
            product=body.get("product", ""),
            question_type=body.get("question_type"),
            count=body.get("count"),
            replace=body.get("replace", False),
            reference_text=body.get("reference_text", ""),
            history_questions=body.get("history_questions"),
        )
    except QuestionRecommendationError as exc:
        return _question_error(exc, "question_recommend", task_id, user, timer)

    elapsed_ms = timer.elapsed_ms()
    count = len(result["questions"])
    logger.info("提问词推荐完成: count=%d saved_count=%d duration_ms=%d", count, result["saved_count"], elapsed_ms)
    track_event(
        "question_recommend", status="ok", task_id=log_ref(task_id), user_id=user["id"], duration_ms=elapsed_ms,
        has_brand=result["has_brand"], question_type=result["question_type"], count=count, saved_count=result["saved_count"],
    )
    return json_resp({"ok": True, **result})


@router.put("/api/questions")
async def api_sync_questions(request: Request, user: CurrentUser) -> JSONResponse:
    """同步当前任务的提问词清单到数据库（手动上传新增、编辑、删除统一走此接口）。"""
    timer = Timer()
    task_id = extract_task_id(request)
    try:
        body, task_id = await _parse_question_request_body(request)
        result = await sync_questions_async(
            user_id=user["username"],
            task_id=task_id,
            task_name=body.get("task_name", ""),
            category=body.get("category", ""),
            brand=body.get("brand", ""),
            product=body.get("product", ""),
            questions=body.get("questions"),
        )
    except QuestionRecommendationError as exc:
        return _question_error(exc, "question_sync", task_id, user, timer)

    elapsed_ms = timer.elapsed_ms()
    logger.info("提问词同步完成: count=%d duration_ms=%d", result["count"], elapsed_ms)
    track_event(
        "question_sync", status="ok", task_id=log_ref(task_id), user_id=user["id"],
        duration_ms=elapsed_ms, count=result["count"],
    )
    return json_resp({"ok": True, **result})
