"""文档解析层：支持文本 / Word / PDF / Excel（.xlsx/.xls）/ 图片（千问多模态）字节流提取与安全截断。"""

import base64
from collections import OrderedDict
from datetime import date, datetime
import hashlib
import io
import json
import logging
from pathlib import Path
import re
import threading
import time

import config
from app.core.call_log import count_metric, model_request
from app.documents.pdf_parser import extract_pdf_text
from app.core.runtime import log_ref

logger = logging.getLogger(__name__)

MAX_DOC_CHARS = 30000
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
EXCEL_EXTENSIONS = {".xlsx", ".xls"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
RULE_SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | EXCEL_EXTENSIONS | {".pdf", ".docx"}
SUPPORTED_EXTENSIONS = RULE_SUPPORTED_EXTENSIONS | IMAGE_EXTENSIONS

_IMAGE_CACHE_MAX_ITEMS = 32
_IMAGE_PARSE_CACHE: "OrderedDict[str, str]" = OrderedDict()
_IMAGE_CACHE_LOCK = threading.Lock()

IMAGE_VISION_SYSTEM_PROMPT = (
    "你是高精度的产品资料与图片信息转写引擎。请客观、完整提取图片中清晰可读的全部文字、产品名称、规格参数、"
    "配料/成分表、价格、卖点、图表数据（转为标准 Markdown 表格）、日期与单位。\n"
    "核心防幻觉要求：\n"
    "1. 只提取图片中清晰可见的内容，看不清的细小文字直接跳过，严禁编造人名、编号或数值；\n"
    "2. 严格保留原始数字、规格与计量单位（不要擅自换算、省略口径或改词）；\n"
    "3. 若为纯产品实拍图且文字较少，可简洁客观补充图片中可见的外观/形态特征；\n"
    "4. 禁止输出 ```markdown 代码块包裹、HTML 标签或寒暄解释。"
)


def decode_text_bytes(data: bytes) -> str:
    """兼容 UTF-8-BOM / UTF-8 / GB18030 解码纯文本字节流。"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip()


def _extract_docx_text(data: bytes, filename: str) -> str:
    try:
        import docx
    except ImportError as exc:
        raise ValueError("后端未安装 python-docx，请先执行 pip install -r requirements.txt") from exc

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        logger.warning("Word 文档打开失败: file_id=%s type=%s", log_ref(filename), type(exc).__name__)
        raise ValueError(f"Word 文件（{filename}）已损坏或不是有效的 .docx 文档") from exc

    blocks: list[str] = []
    for para in document.paragraphs:
        text = para.text.strip()
        if text:
            blocks.append(text)

    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells if cell.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))

    merged = "\n".join(blocks).strip()
    if not merged:
        raise ValueError(f"Word 文件（{filename}）中未提取到有效文字内容")
    return merged


def _format_excel_cell(val) -> str:
    """将 Excel 单元格值格式化为单行安全 Markdown 文本。"""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%Y-%m-%d")
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    text = str(val).replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"\s*\n\s*", " ", text)
    return text.replace("|", "\\|")


def _rows_to_markdown_table(rows: list[list[str]]) -> str:
    """将二维字符串行转为标准 Markdown 表格（自动裁剪空行与尾随空列）。"""
    non_empty = [r for r in rows if any(cell.strip() for cell in r)]
    if not non_empty:
        return ""
    max_col = 0
    for r in non_empty:
        for idx in range(len(r) - 1, -1, -1):
            if r[idx].strip():
                max_col = max(max_col, idx + 1)
                break
    if max_col == 0:
        return ""
    norm_rows = [(r + [""] * max_col)[:max_col] for r in non_empty]
    if len(norm_rows) == 1:
        return " | ".join(c for c in norm_rows[0] if c)
    header = "| " + " | ".join(norm_rows[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(max_col)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm_rows[1:]]
    return "\n".join([header, sep, *body])


def _extract_xlsx_text(data: bytes, filename: str) -> str:
    """解析 .xlsx 文件（支持多工作表、合并单元格还原与公式计算值提取）。"""
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError("后端未安装 openpyxl，请先执行 pip install -r requirements.txt") from exc

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:
        logger.warning("Excel (.xlsx) 打开失败: file_id=%s type=%s", log_ref(filename), type(exc).__name__)
        raise ValueError(f"Excel 文件（{filename}）已损坏或不是有效的 .xlsx 文档") from exc

    sheet_blocks: list[tuple[str, str]] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            merged_map: dict[tuple[int, int], object] = {}
            for mrange in ws.merged_cells.ranges:
                top_val = ws.cell(mrange.min_row, mrange.min_col).value
                for r in range(mrange.min_row, mrange.max_row + 1):
                    for c in range(mrange.min_col, mrange.max_col + 1):
                        merged_map[(r, c)] = top_val

            rows: list[list[str]] = []
            max_r = ws.max_row or 0
            max_c = ws.max_column or 0
            for r in range(1, max_r + 1):
                row_vals = []
                for c in range(1, max_c + 1):
                    val = ws.cell(r, c).value
                    if val is None and (r, c) in merged_map:
                        val = merged_map[(r, c)]
                    row_vals.append(_format_excel_cell(val))
                rows.append(row_vals)
            table_md = _rows_to_markdown_table(rows)
            if table_md:
                sheet_blocks.append((sheet_name, table_md))
    finally:
        wb.close()

    if not sheet_blocks:
        raise ValueError(f"Excel 文件（{filename}）中未提取到有效单元格内容")
    if len(sheet_blocks) == 1:
        return sheet_blocks[0][1]
    return "\n\n".join(f"### 工作表：{name}\n{md}" for name, md in sheet_blocks)


def _extract_xls_text(data: bytes, filename: str) -> str:
    """解析旧版 .xls 文件（支持多工作表、日期与合并单元格还原）。"""
    try:
        import xlrd
    except ImportError as exc:
        raise ValueError("后端未安装 xlrd，请另存为 .xlsx 或安装 xlrd 后重试") from exc

    try:
        wb = xlrd.open_workbook(file_contents=data, formatting_info=False)
    except Exception as exc:
        logger.warning("Excel (.xls) 打开失败: file_id=%s type=%s", log_ref(filename), type(exc).__name__)
        raise ValueError(f"Excel 文件（{filename}）已损坏或不是有效的 .xls 文档") from exc

    sheet_blocks: list[tuple[str, str]] = []
    for sheet in wb.sheets():
        merged_map: dict[tuple[int, int], object] = {}
        for rlo, rhi, clo, chi in getattr(sheet, "merged_cells", []):
            top_val = sheet.cell_value(rlo, clo)
            for r in range(rlo, rhi):
                for c in range(clo, chi):
                    merged_map[(r, c)] = top_val

        rows: list[list[str]] = []
        for r in range(sheet.nrows):
            row_vals = []
            for c in range(sheet.ncols):
                ctype = sheet.cell_type(r, c)
                val = sheet.cell_value(r, c)
                if ctype == xlrd.XL_CELL_DATE:
                    try:
                        val = datetime(*xlrd.xldate_as_tuple(val, wb.datemode))
                    except Exception:
                        pass
                elif (val == "" or val is None) and (r, c) in merged_map:
                    val = merged_map[(r, c)]
                row_vals.append(_format_excel_cell(val))
            rows.append(row_vals)
        table_md = _rows_to_markdown_table(rows)
        if table_md:
            sheet_blocks.append((sheet.name, table_md))

    if not sheet_blocks:
        raise ValueError(f"Excel 文件（{filename}）中未提取到有效单元格内容")
    if len(sheet_blocks) == 1:
        return sheet_blocks[0][1]
    return "\n\n".join(f"### 工作表：{name}\n{md}" for name, md in sheet_blocks)


def _call_qwen_image_vision(provider_cfg: dict[str, str], image_data_url: str, filename: str) -> str:
    """调用千问多模态模型（qwen3-vl-plus）解析参考图片内容。"""
    from openai import OpenAI

    base_url = provider_cfg["base_url"].rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[: -len("/chat/completions")]

    client = OpenAI(
        api_key=provider_cfg["api_key"],
        base_url=base_url,
        timeout=90.0,
        max_retries=1,
    )
    completion = client.chat.completions.create(
        model=provider_cfg["model"],
        messages=[
            {"role": "system", "content": IMAGE_VISION_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"请完整提取图片（{filename}）中的产品资料、文字、参数与表格内容，输出为简洁清晰的 Markdown。",
                    },
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            },
        ],
        temperature=0.0,
    )
    raw = (completion.choices[0].message.content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*\n?", "", raw)
        raw = re.sub(r"\n?```\s*$", "", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    return raw.strip()


def _extract_image_text(data: bytes, filename: str) -> str:
    """使用千问多模态模型解析图片文件（带 SHA-256 + 模型/提示词指纹内存缓存与大图规范化）。"""
    vision_chain = config.get_model_chain("multimodal")
    if not vision_chain:
        raise ValueError("未配置千问多模态模型（DASHSCOPE_API_BASE / DASHSCOPE_API_KEY / DASHSCOPE_MODEL），无法解析图片")
    provider_cfg = vision_chain[0]

    file_hash = hashlib.sha256(data).hexdigest()
    prompt_sig = hashlib.sha256(IMAGE_VISION_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    cache_key = f"{file_hash}|{provider_cfg['model']}|{prompt_sig}"
    with _IMAGE_CACHE_LOCK:
        cached = _IMAGE_PARSE_CACHE.get(cache_key)
        if cached is not None:
            _IMAGE_PARSE_CACHE.move_to_end(cache_key)
            logger.info("图片命中解析缓存: file_id=%s chars=%d", file_hash[:12], len(cached))
            return cached

    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("后端未安装 Pillow，请先执行 pip install -r requirements.txt") from exc

    try:
        with Image.open(io.BytesIO(data)) as img:
            img = img.convert("RGB")
            max_side = 2400
            if max(img.size) > max_side:
                img.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=92)
            image_data_url = f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
    except Exception as exc:
        logger.warning("图片打开失败: file_id=%s type=%s", log_ref(filename), type(exc).__name__)
        raise ValueError(f"图片文件（{filename}）已损坏或格式无效，无法解析") from exc

    started = time.perf_counter()
    try:
        with model_request(provider_cfg["model"]):
            text = _call_qwen_image_vision(provider_cfg, image_data_url, filename)
            count_metric("output_chars", len(text))
    except Exception as exc:
        raise ValueError(f"图片（{filename}）视觉解析失败：{exc}") from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if not text:
        raise ValueError(f"图片（{filename}）未能识别出有效文字或产品信息")

    logger.info(
        "图片视觉解析完成: file_id=%s (%dms, model=%s, chars=%d)",
        file_hash[:12],
        elapsed_ms,
        provider_cfg["model"],
        len(text),
    )
    with _IMAGE_CACHE_LOCK:
        _IMAGE_PARSE_CACHE[cache_key] = text
        _IMAGE_PARSE_CACHE.move_to_end(cache_key)
        while len(_IMAGE_PARSE_CACHE) > _IMAGE_CACHE_MAX_ITEMS:
            _IMAGE_PARSE_CACHE.popitem(last=False)
    return text


def extract_document_text(
    filename: str,
    data: bytes,
    max_chars: int = MAX_DOC_CHARS,
    *,
    allow_images: bool = True,
) -> dict:
    """根据后缀提取文档/图片文本，并执行空内容校验与超长截断保护。"""
    safe_name = Path(filename or "upload.txt").name
    ext = Path(safe_name).suffix.lower()
    logger.info("文档解析开始: file_id=%s bytes=%d allow_images=%s", log_ref(safe_name), len(data), allow_images)

    if not data:
        raise ValueError(f"上传的文件（{safe_name}）为空文件")

    if ext == ".doc":
        raise ValueError("暂不支持旧版 .doc 格式，请在 Word 中另存为 .docx 后重新上传")

    allowed = SUPPORTED_EXTENSIONS if allow_images else RULE_SUPPORTED_EXTENSIONS
    if ext and ext not in allowed:
        supported = " / ".join(sorted(allowed))
        raise ValueError(f"不支持的文件格式（{ext}），目前支持：{supported}")

    if ext == ".pdf":
        text = extract_pdf_text(data, safe_name)
    elif ext == ".docx":
        text = _extract_docx_text(data, safe_name)
    elif ext == ".xlsx":
        text = _extract_xlsx_text(data, safe_name)
    elif ext == ".xls":
        text = _extract_xls_text(data, safe_name)
    elif ext in IMAGE_EXTENSIONS:
        text = _extract_image_text(data, safe_name)
    else:
        text = decode_text_bytes(data)
        if not text:
            raise ValueError(f"上传的文本文件（{safe_name}）内容为空")

    original_len = len(text)
    truncated = False
    if original_len > max_chars:
        truncated = True
        logger.warning(
            "文档 %s 长度 %d 字符超过上限 %d，已自动截断以防 Token 溢出",
            log_ref(safe_name),
            original_len,
            max_chars,
        )
        text = (
            text[:max_chars].rstrip()
            + f"\n\n[注：原文档共 {original_len} 字，已自动截断至前 {max_chars} 字以防超出模型上下文上限]"
        )

    logger.info("文档解析完成: ext=%s chars=%d truncated=%s", ext or ".txt", len(text), truncated)
    return {
        "filename": safe_name,
        "ext": ext or ".txt",
        "text": text,
        "char_count": len(text),
        "original_char_count": original_len,
        "truncated": truncated,
    }


_WATERMARK_PREFIXES = (
    "导出自资料库在线文档",
)


def _split_md_row(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [c.replace("\\|", "|").strip() for c in inner.split("|")]


def _is_md_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


def _format_table_row_as_rule(headers: list[str], cells: list[str]) -> str:
    """将 Markdown 表格的一行按表头语义组装为一条完整规则。"""
    pairs: list[tuple[str, str]] = []
    for idx, val in enumerate(cells):
        v = val.strip()
        if not v or v in ("-", "—", "无"):
            continue
        h = headers[idx].strip() if idx < len(headers) else ""
        # 跳过纯序号列（如 1、2、#）
        if h in ("序号", "#", "编号") and re.fullmatch(r"\d+", v):
            continue
        pairs.append((h, v))

    if not pairs:
        return ""
    if len(pairs) == 1:
        return pairs[0][1]

    parts = []
    for idx, (h, v) in enumerate(pairs):
        if idx == 0 and h in ("变量名称", "规则项", "维度", "名称", "标题"):
            parts.append(v)
        elif h:
            parts.append(f"{h}：{v}")
        else:
            parts.append(v)
    return " | ".join(parts)


MAX_RULE_DOC_CHARS = 80000


def parse_rules_from_document(filename: str, data: bytes) -> dict:
    """从 .txt / .md / .csv / .json / .pdf / .docx / .xlsx / .xls 文件中提取结构化规则列表与完整 Markdown 正文。"""
    doc = extract_document_text(filename, data, max_chars=MAX_RULE_DOC_CHARS, allow_images=False)
    raw = doc["text"].strip()
    ext = doc["ext"]
    rules: list[str] = []

    if ext == ".json" or raw.startswith("[") or raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else parsed.get("rules", []) if isinstance(parsed, dict) else []
            for item in items:
                text = ""
                if isinstance(item, str):
                    text = item.strip()
                elif isinstance(item, dict):
                    for key in ("title", "name", "rule", "text", "content"):
                        if isinstance(item.get(key), str) and item[key].strip():
                            text = item[key].strip()
                            break
                if text and text not in rules:
                    rules.append(text)
        except json.JSONDecodeError:
            rules = []

    if not rules:
        lines = raw.splitlines()
        i = 0
        while i < len(lines):
            stripped = lines[i].strip()
            if not stripped:
                i += 1
                continue
            if re.fullmatch(r"-+\s*第\s*\d+\s*页\s*-+", stripped):
                i += 1
                continue
            if stripped.startswith("[注：原文档共") or any(stripped.startswith(p) for p in _WATERMARK_PREFIXES):
                i += 1
                continue

            # Markdown 表格块感知：按整行语义提取规则，跳过表头与分隔线
            if stripped.startswith("|") and stripped.endswith("|") and i + 1 < len(lines):
                next_line = lines[i + 1].strip()
                if next_line.startswith("|") and _is_md_separator_row(_split_md_row(next_line)):
                    headers = _split_md_row(stripped)
                    i += 2
                    while i < len(lines):
                        row_line = lines[i].strip()
                        if not (row_line.startswith("|") and row_line.endswith("|")):
                            break
                        cells = _split_md_row(row_line)
                        if not _is_md_separator_row(cells) and cells != headers:
                            rule_text = _format_table_row_as_rule(headers, cells)
                            if rule_text and rule_text not in rules:
                                rules.append(rule_text)
                        i += 1
                    continue

            cleaned = re.sub(r"^\s*(?:[-*•·]|(?:\d+|[一二三四五六七八九十]+)[.、)）])\s*", "", stripped).strip()
            if cleaned and cleaned not in rules:
                rules.append(cleaned)
            i += 1

    if not rules:
        raise ValueError(f"未能从文件（{doc['filename']}）中解析出有效规则")

    # 清洗分页符和水印后作为完整 Markdown 正文保存，供 LLM 直接阅读
    md_lines = [
        ln
        for ln in raw.splitlines()
        if not re.fullmatch(r"-+\s*第\s*\d+\s*页\s*-+", ln.strip())
        and not any(ln.strip().startswith(p) for p in _WATERMARK_PREFIXES)
    ]
    clean_markdown = re.sub(r"\n{3,}", "\n\n", "\n".join(md_lines)).strip()

    return {
        "filename": doc["filename"],
        "ext": ext,
        "rules": rules,
        "markdown_text": clean_markdown,
        "truncated": doc["truncated"],
    }
