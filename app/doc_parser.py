"""文档解析层：支持 .txt / .md / .csv / .json / .pdf / .docx 字节流提取与安全截断。"""

import io
import json
import logging
from pathlib import Path
import re

from app.pdf_parser import extract_pdf_text

logger = logging.getLogger(__name__)

MAX_DOC_CHARS = 12000
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | {".pdf", ".docx"}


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
        logger.warning("Word 文档打开失败 (%s): %s", filename, exc)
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


def extract_document_text(filename: str, data: bytes, max_chars: int = MAX_DOC_CHARS) -> dict:
    """根据后缀提取文档文本，并执行空内容校验与超长截断保护。"""
    safe_name = Path(filename or "upload.txt").name
    ext = Path(safe_name).suffix.lower()

    if not data:
        raise ValueError(f"上传的文件（{safe_name}）为空文件")

    if ext == ".doc":
        raise ValueError("暂不支持旧版 .doc 格式，请在 Word 中另存为 .docx 后重新上传")

    if ext and ext not in SUPPORTED_EXTENSIONS:
        supported = " / ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"不支持的文件格式（{ext}），目前支持：{supported}")

    if ext == ".pdf":
        text = extract_pdf_text(data, safe_name)
    elif ext == ".docx":
        text = _extract_docx_text(data, safe_name)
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
            safe_name,
            original_len,
            max_chars,
        )
        text = (
            text[:max_chars].rstrip()
            + f"\n\n[注：原文档共 {original_len} 字，已自动截断至前 {max_chars} 字以防超出模型上下文上限]"
        )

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


def parse_rules_from_document(filename: str, data: bytes) -> dict:
    """从 .txt / .md / .csv / .json / .pdf / .docx 文件中提取结构化规则列表与完整 Markdown 正文。"""
    doc = extract_document_text(filename, data)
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
