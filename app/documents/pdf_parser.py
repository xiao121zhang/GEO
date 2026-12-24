"""分层 PDF 解析模块：
1. 简单 PDF 快路径：
   - 若页面包含结构化表格：使用 pymupdf page.find_tables() 按坐标交错还原【正文 + 标准 Markdown 表格】，
     单元格内换行自动合并为完整句子，避免多列表格折行产生碎行；
   - 若页面无表格：使用 pypdf（layout 模式）-> pypdfium2 文字层兜底；
2. 复杂 PDF 慢路径（扫描版/截图/多图报告）：
   - 使用 pypdfium2 渲染 + qwen3-vl-plus 视觉转写 Markdown，
     按“标准整页图 -> 高清整页图 -> 高清整页图+四块局部放大图”逐级重试（最多 3 次），
     并与文字层比对补漏，最后按原页码合并。
"""

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import logging
import re
import threading
from contextvars import copy_context

import config
from app.core.call_log import call_batch, count_metric, model_request, record_failure
from app.core.runtime import atomic_write_text, log_ref
from app.documents.reference_integrity import (
    prefer_native_specifications,
    sanitize_quantity_relations,
    validate_quantity_relations,
)

logger = logging.getLogger(__name__)

MIN_USABLE_CHARS = 25
IMAGE_HEAVY_TEXT_THRESHOLD = 120
MAX_VISION_PAGES = config.PDF_MAX_VISION_PAGES
PDF_CACHE_MAX_ITEMS = 32
PDF_DISK_CACHE_VERSION = 2
_PDF_PARSE_CACHE: "OrderedDict[str, str]" = OrderedDict()
_PDF_INFLIGHT: dict[str, threading.Event] = {}
_PDF_CACHE_LOCK = threading.Lock()
# PDFium 底层 C 库非线程安全，全进程内所有 pdfium 打开/取页/渲染操作必须串行加锁
_PDFIUM_LOCK = threading.Lock()
# 复用同步 OpenAI 客户端连接池，避免多页 PDF 视觉并发每页重复 TLS 握手
_VISION_CLIENTS: dict[tuple[str, str], object] = {}
_VISION_CLIENTS_LOCK = threading.Lock()


def _pdf_cache_key(file_hash: str) -> str:
    """统一内存、Singleflight 与磁盘缓存键（含版本、文件哈希、多模态模型与提示词指纹）。"""
    vision_chain = config.get_model_chain("multimodal")
    vmodel = vision_chain[0]["model"] if vision_chain else "none"
    prompt_sig = hashlib.sha256(PDF_VISION_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    return hashlib.sha256(
        f"v{PDF_DISK_CACHE_VERSION}|{file_hash}|{vmodel}|{prompt_sig}".encode("utf-8")
    ).hexdigest()[:24]


def _pdf_disk_cache_path(cache_key: str) -> "Path":
    from pathlib import Path

    d = Path(config.DATA_DIR) / "pdf_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"pdf-{cache_key}.txt"


def _get_vision_client(base_url: str, api_key: str):
    from openai import OpenAI

    key = (base_url, api_key)
    with _VISION_CLIENTS_LOCK:
        client = _VISION_CLIENTS.get(key)
        if client is None:
            client = OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=90.0,
                max_retries=1,
            )
            _VISION_CLIENTS[key] = client
        return client


def clear_pdf_cache() -> None:
    """清空 PDF 解析结果内存与磁盘缓存（主要用于测试隔离）。"""
    from pathlib import Path

    with _PDF_CACHE_LOCK:
        _PDF_PARSE_CACHE.clear()
    cache_dir = Path(config.DATA_DIR) / "pdf_cache"
    if cache_dir.exists():
        for p in cache_dir.glob("pdf-*.txt"):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def _set_cached_pdf_text(file_hash: str, text: str) -> None:
    with _PDF_CACHE_LOCK:
        _PDF_PARSE_CACHE[file_hash] = text
        _PDF_PARSE_CACHE.move_to_end(file_hash)
        while len(_PDF_PARSE_CACHE) > PDF_CACHE_MAX_ITEMS:
            _PDF_PARSE_CACHE.popitem(last=False)

PDF_VISION_SYSTEM_PROMPT = (
    "你是高精度的文档文字与图表转写引擎。只提取 PDF 页面图片中**清晰可读**的正文、标题、图注、表格（标准 Markdown 表格）、"
    "数值、型号、日期和单位。\n"
    "核心防幻觉铁律（宁缺毋滥，宁可不写也绝不猜字）：\n"
    "1. 缩略图细字严禁辨认与编造：遇到并排缩小的专利证书、荣誉证书或论文截图，只提取页面大字正文与图片下方图注标题；"
    "严禁尝试辨认或编造缩略图内部看不清的发明人姓名、专利号、申请/授权日期、印章/局长签名、完整英文作者列表，看不清一律跳过不写；\n"
    "2. 严守单位与原词：准确区分总量与单份量、标称值与实测值，保留原始计量单位与量级；严禁混淆质量/容量单位（如 g/kg/ml）与包装数量单位（如袋/包/瓶/支），严禁凭包装外观推断未标注的包装数量；"
    "严禁擅自替换相近专业词或英文缩写，图表坐标轴与图例标签须逐字符核对；\n"
    "3. 关键标注不遗漏：若页面有明确方框/箭头标注的设备/仪器屏幕信息（如检测日期、时间、实测数值）或清晰的统计/科研图表标题及坐标轴趋势，准确简洁提取。\n"
    "严格禁止输出以下冗余内容：\n"
    "1. 禁止使用 ```markdown 代码块包裹输出；\n"
    "2. 禁止输出任何 HTML 标签（如 <span>、<br>、style 属性）；\n"
    "3. 禁止输出 ![](...) 图片占位符、背景颜色、字体颜色、排版布局或图片外观描述；\n"
    "4. 若整页仅为章节过渡页或致谢页，仅输出标题文字，不要重复抄写装饰性包装图上的文字；\n"
    "5. 不要输出任何额外解释或寒暄。"
)

_VISION_FAILURE_MARKERS = (
    "无法识别",
    "无法读取",
    "看不清",
    "过于模糊",
    "空白页",
    "没有文字",
    "未能识别",
)


def _count_meaningful_chars(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text or ""))


def _is_garbled_text(text: str) -> bool:
    """检测自定义字体缺 ToUnicode 映射导致的伪乱码（如 âÈÑ´¥、孤立符号堆砌等）。"""
    non_space = re.sub(r"\s+", "", text or "")
    if not non_space:
        return True
    total = len(non_space)
    # 控制字符 + 替换字符 + 常见 Latin-1/Extended 乱码区字符（正常中文文档极少密集出现）
    bad_chars = (
        non_space.count("\ufffd")
        + len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u0080-\u024f\u2018-\u2026\u02c6\u02dc]", non_space))
    )
    if (bad_chars / total) > 0.08:
        return True
    meaningful = _count_meaningful_chars(non_space)
    if total >= 20 and (meaningful / total) < 0.45:
        return True
    # 没有任何汉字且充斥大量非标点符号（如 L(9/ %' !$）
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", non_space))
    weird_punct = len(re.findall(r"[`~^\\|<>@#$%&*+=_\[\]{}]", non_space))
    if cjk_count == 0 and total >= 20 and (weird_punct / total) > 0.12:
        return True
    return False


def _is_text_usable(text: str) -> bool:
    """判断提取出的文字层是否清晰可用（非空、非乱码）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    meaningful = _count_meaningful_chars(cleaned)
    if meaningful < MIN_USABLE_CHARS:
        return False
    if _is_garbled_text(cleaned):
        return False
    return True


def _needs_vision(text: str, image_count: int) -> bool:
    """判断该页是否需要触发视觉模型识别。"""
    if not _is_text_usable(text):
        return True
    meaningful = _count_meaningful_chars(text)
    if image_count >= 1 and meaningful < IMAGE_HEAVY_TEXT_THRESHOLD:
        return True
    if image_count >= 3:
        return True
    return False


def _is_vision_result_valid(text: str) -> bool:
    cleaned = (text or "").strip()
    if _count_meaningful_chars(cleaned) < 10:
        return False
    if len(cleaned) < 60 and any(marker in cleaned for marker in _VISION_FAILURE_MARKERS):
        return False
    return not validate_quantity_relations(cleaned)


def _clean_cell_text(cell: str | None) -> str:
    """将单元格内换行合并为连贯句子，并转义 Markdown 竖线。"""
    if not cell:
        return ""
    lines = [ln.strip() for ln in str(cell).splitlines() if ln.strip()]
    if not lines:
        return ""
    merged = ""
    for ln in lines:
        if not merged:
            merged = ln
        elif re.search(r"[\u4e00-\u9fff]$", merged) and re.match(r"^[\u4e00-\u9fff]", ln):
            merged += ln
        else:
            merged += " " + ln
    merged = re.sub(r"\s{2,}", " ", merged).strip()
    return merged.replace("|", "\\|")


def _join_cell_fragments(prev: str, nxt: str) -> str:
    if not prev:
        return nxt
    if not nxt:
        return prev
    if re.search(r"[\u4e00-\u9fff]$", prev) and re.match(r"^[\u4e00-\u9fff]", nxt):
        return prev + nxt
    return f"{prev} {nxt}"


def _rows_to_markdown_table(
    rows: list[list[str | None]],
    prev_header: list[str] | None = None,
) -> tuple[str, list[str] | None]:
    """将 pymupdf 提取的二维表格转为标准 Markdown 表格：
    - 自动裁剪全空列
    - 自动合并被拆成子行的折行续写（首列为空且非表头行）
    - 支持跨页重复表头衔接
    """
    cleaned_rows: list[list[str]] = []
    for row in rows:
        cells = [_clean_cell_text(c) for c in row]
        if any(cells):
            cleaned_rows.append(cells)

    if not cleaned_rows:
        return "", prev_header

    col_count = max(len(r) for r in cleaned_rows)
    normalized = [r + [""] * (col_count - len(r)) for r in cleaned_rows]

    # 1. 裁剪全空列
    non_empty_cols = [c for c in range(col_count) if any(r[c] for r in normalized)]
    if not non_empty_cols:
        return "", prev_header
    normalized = [[r[c] for c in non_empty_cols] for r in normalized]
    col_count = len(non_empty_cols)

    header = normalized[0]
    raw_body = normalized[1:]

    # 2. 合并折行续写：若当前行首列为空且已有上一行数据，则合并到上一行对应单元格
    body: list[list[str]] = []
    for r in raw_body:
        if body and col_count >= 2 and not r[0] and any(r[1:]):
            prev_row = body[-1]
            for c in range(1, col_count):
                if r[c]:
                    prev_row[c] = _join_cell_fragments(prev_row[c], r[c])
        else:
            body.append(r)

    if not body:
        return " | ".join(c for c in header if c), prev_header

    md_lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for r in body:
        md_lines.append("| " + " | ".join(r) + " |")
    return "\n".join(md_lines), header


def _rect_overlaps_any(
    bbox: tuple[float, float, float, float],
    table_rects: list[tuple[float, float, float, float]],
) -> bool:
    bx0, by0, bx1, by1 = bbox
    b_area = max((bx1 - bx0) * (by1 - by0), 1e-6)
    for tx0, ty0, tx1, ty1 in table_rects:
        ix0 = max(bx0, tx0)
        iy0 = max(by0, ty0)
        ix1 = min(bx1, tx1)
        iy1 = min(by1, ty1)
        if ix1 > ix0 and iy1 > iy0:
            inter = (ix1 - ix0) * (iy1 - iy0)
            if inter / b_area >= 0.45:
                return True
    return False


_NEW_LINE_ITEM_RE = re.compile(
    r"^(?:[•·▪▸\-*]\s+|☐\s*|☑\s*|⚠️|版本[：:]|生效日期[：:]|上一版[：:]|数据基础[：:]|置信度[：:]|产品身份[：:]|合规负责人[：:]|\d+[、.．]\s*)"
)


def _is_callout_fill(fill) -> bool:
    """判断 PyMuPDF 填充色是否为淡黄/暖色警告框背景。"""
    if not fill or not isinstance(fill, (list, tuple)) or len(fill) < 3:
        return False
    r, g, b = float(fill[0]), float(fill[1]), float(fill[2])
    return r >= 0.85 and g >= 0.78 and b <= 0.92 and (r - b) >= 0.06


def _detect_callout_rects(
    page,
    table_rects: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """检测页面中的黄色/暖色背景提示框（排除表格内部底色）。"""
    rects: list[tuple[float, float, float, float]] = []
    try:
        drawings = page.get_drawings() or []
    except Exception:
        return rects
    for d in drawings:
        if not _is_callout_fill(d.get("fill")):
            continue
        r = d.get("rect")
        if not r:
            continue
        bbox = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
        if (bbox[2] - bbox[0]) < 120 or (bbox[3] - bbox[1]) < 18:
            continue
        if _rect_overlaps_any(bbox, table_rects):
            continue
        rects.append(bbox)
    return rects


def _is_emphasized_span(span: dict) -> bool:
    """判断 span 是否为红色重点或加粗强调文本。"""
    flags = int(span.get("flags") or 0)
    font = str(span.get("font") or "").lower()
    is_bold = bool(flags & 16) or ("bold" in font) or ("heavy" in font) or ("semibold" in font)
    color = int(span.get("color") or 0)
    r = ((color >> 16) & 0xFF) / 255.0
    g = ((color >> 8) & 0xFF) / 255.0
    b = (color & 0xFF) / 255.0
    is_red = r >= 0.55 and g <= 0.35 and b <= 0.35
    return is_bold or is_red


def _format_dict_line(line: dict, *, apply_inline_emphasis: bool) -> tuple[str, float, bool]:
    """将 PyMuPDF dict 的单行转为文本，并返回 (文本, 平均字号, 是否整行加粗/重点)。"""
    spans = line.get("spans") or []
    parts: list[str] = []
    sizes: list[float] = []
    emph_chars = 0
    total_chars = 0
    for sp in spans:
        raw = str(sp.get("text") or "")
        if not raw:
            continue
        sz = float(sp.get("size") or 0.0)
        stripped = raw.strip()
        if stripped:
            if sz > 0:
                sizes.append(sz)
            total_chars += len(stripped)
            emph = _is_emphasized_span(sp)
            if emph:
                emph_chars += len(stripped)
            if apply_inline_emphasis and emph and len(stripped) >= 2 and not re.fullmatch(r"[\W_]+", stripped):
                lead = raw[: len(raw) - len(raw.lstrip())]
                trail = raw[len(raw.rstrip()) :]
                parts.append(f"{lead}**{stripped}**{trail}")
            else:
                parts.append(raw)
        else:
            parts.append(raw)

    text = "".join(parts).strip()
    text = re.sub(r"\*\*(\s*)\*\*", r"\1", text)
    avg_size = (sum(sizes) / len(sizes)) if sizes else 0.0
    mostly_emph = total_chars > 0 and (emph_chars / total_chars) >= 0.75
    return text, avg_size, mostly_emph


def _join_block_lines(lines: list[str]) -> str:
    """合并同一文本块内的软换行折行，同时保留独立的列表/键值对/警告行。"""
    if not lines:
        return ""
    merged_lines: list[str] = [lines[0]]
    for nxt in lines[1:]:
        prev = merged_lines[-1]
        if (
            _NEW_LINE_ITEM_RE.match(nxt)
            or re.search(r"[。！？!?；;：:]$", prev)
            or prev.startswith("☐")
        ):
            merged_lines.append(nxt)
        else:
            merged_lines[-1] = _join_cell_fragments(prev, nxt)
    return "\n".join(merged_lines)


def _extract_page_with_tables(
    mupdf_doc,
    page_idx: int,
    prev_header: list[str] | None,
) -> tuple[str, int, list[str] | None]:
    """使用 pymupdf 检测并按版面纵坐标还原【分级标题 + 警告引用块 + 重点加粗 + Markdown 表格】。"""
    page = mupdf_doc[page_idx]
    finder = page.find_tables()
    tables = list(finder.tables) if finder and finder.tables else []
    if not tables:
        return "", 0, prev_header

    table_rects = [tuple(t.bbox) for t in tables]
    callout_rects = _detect_callout_rects(page, table_rects)
    elements: list[tuple[float, float, str]] = []
    last_header = prev_header

    # 1. 估算本页正文字号中位数（含表格正文，避免全表页缺少表外正文导致标题字号被误当正文字号）
    page_dict = page.get_text("dict") or {}
    text_blocks = [b for b in (page_dict.get("blocks") or []) if b.get("type") == 0]
    body_sizes: list[float] = []
    for blk in text_blocks:
        for ln in blk.get("lines") or []:
            for sp in ln.get("spans") or []:
                if str(sp.get("text") or "").strip() and float(sp.get("size") or 0) > 0:
                    body_sizes.append(float(sp["size"]))
    body_sizes.sort()
    median_size = body_sizes[len(body_sizes) // 2] if body_sizes else 10.5

    # 2. 提取表格外正文块（还原标题层级、警告引用块、红色/加粗重点与软换行合并）
    for blk in text_blocks:
        bbox = tuple(blk.get("bbox") or (0, 0, 0, 0))
        if len(bbox) < 4 or _rect_overlaps_any(bbox, table_rects):
            continue
        x0, y0 = float(bbox[0]), float(bbox[1])
        in_callout = _rect_overlaps_any(bbox, callout_rects)

        raw_lines = blk.get("lines") or []
        plain_meta = [_format_dict_line(ln, apply_inline_emphasis=False) for ln in raw_lines]
        plain_meta = [m for m in plain_meta if m[0]]
        if not plain_meta:
            continue

        avg_blk_size = sum(m[1] for m in plain_meta) / len(plain_meta)
        all_emph = all(m[2] for m in plain_meta)
        plain_joined = _join_block_lines([m[0] for m in plain_meta])

        if not in_callout and avg_blk_size >= median_size * 1.55 and len(plain_joined) <= 80:
            formatted = f"# {plain_joined.replace(chr(10), ' ')}"
        elif not in_callout and (
            (avg_blk_size >= median_size * 1.22 and len(plain_joined) <= 90)
            or (all_emph and avg_blk_size >= median_size * 1.08 and len(plain_joined) <= 60)
        ):
            formatted = f"## {plain_joined.replace(chr(10), ' ')}"
        else:
            emph_lines = [_format_dict_line(ln, apply_inline_emphasis=True)[0] for ln in raw_lines]
            emph_lines = [t for t in emph_lines if t]
            formatted = _join_block_lines(emph_lines)
            if in_callout:
                formatted = "\n".join(f"> {ln}" for ln in formatted.splitlines())

        if formatted.strip():
            elements.append((y0, x0, formatted.strip()))

    # 3. 按表格坐标提取并转为 Markdown 表格
    sorted_tables = sorted(tables, key=lambda t: (t.bbox[1], t.bbox[0]))
    for t in sorted_tables:
        rows = t.extract() or []
        md_table, last_header = _rows_to_markdown_table(rows, prev_header=last_header)
        if md_table:
            elements.append((t.bbox[1], t.bbox[0], md_table))

    elements.sort(key=lambda item: (item[0], item[1]))
    merged = "\n\n".join(item[2] for item in elements).strip()
    return merged, len(tables), last_header


_MD_TABLE_SEP_RE = re.compile(r"^\|\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)*\s*\|$")


def _extract_trailing_table_header(text: str) -> str | None:
    """若页面文本以 Markdown 表格结尾，返回该表格的表头行；否则返回 None。"""
    lines = [ln.rstrip() for ln in (text or "").strip().splitlines()]
    if len(lines) < 3 or not lines[-1].startswith("|"):
        return None
    i = len(lines) - 1
    while i >= 0 and lines[i].startswith("|"):
        i -= 1
    table_start = i + 1
    if table_start + 1 < len(lines) and _MD_TABLE_SEP_RE.match(lines[table_start + 1].strip()):
        return lines[table_start].strip()
    return None


def _split_leading_table(text: str) -> tuple[str | None, list[str], str]:
    """若页面文本以 Markdown 表格开头，返回 (表头行, 数据行列表, 剩余正文)；否则返回 (None, [], 原文)。"""
    lines = (text or "").strip().splitlines()
    if len(lines) < 3 or not lines[0].strip().startswith("|"):
        return None, [], (text or "").strip()
    if not _MD_TABLE_SEP_RE.match(lines[1].strip()):
        return None, [], (text or "").strip()
    header = lines[0].strip()
    data_rows: list[str] = []
    idx = 2
    while idx < len(lines) and lines[idx].strip().startswith("|"):
        data_rows.append(lines[idx].strip())
        idx += 1
    rest = "\n".join(lines[idx:]).strip()
    return header, data_rows, rest


def _assemble_page_outputs(page_outputs: list[tuple[int, str]]) -> str:
    """按页码拼接最终 Markdown：自动无缝合并跨页同表头续表，消除重复表头与断表。"""
    if not page_outputs:
        return ""
    if len(page_outputs) == 1:
        return page_outputs[0][1]

    chunks: list[str] = []
    for num, content in page_outputs:
        if not chunks:
            chunks.append(f"--- 第 {num} 页 ---\n{content}")
            continue
        prev_header = _extract_trailing_table_header(chunks[-1])
        lead_header, lead_rows, rest = _split_leading_table(content)
        if prev_header and lead_header and prev_header == lead_header and lead_rows:
            chunks[-1] = chunks[-1].rstrip() + "\n" + "\n".join(lead_rows)
            if rest:
                chunks.append(f"--- 第 {num} 页 ---\n{rest}")
        else:
            chunks.append(f"--- 第 {num} 页 ---\n{content}")
    return "\n\n".join(chunks)


def _pil_to_data_url(image, *, max_side: int = 1600, quality: int = 85) -> str:
    """将渲染后的页面图按需限边并编码为高质量 JPEG Data URL，兼顾小字清晰度与传输/推理速度。"""
    buf = io.BytesIO()
    img = image.convert("RGB") if image.mode != "RGB" else image
    w, h = img.size
    if max_side and max(w, h) > max_side:
        ratio = max_side / float(max(w, h))
        img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))))
    img.save(buf, format="JPEG", quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _render_page_images(pdfium_doc, page_idx: int, level: int) -> list[str]:
    """根据重试级别生成图片列表：
    level=1: 高清晰整页图 (scale=1.8, 长边≤1600px，兼顾速度与小字清晰度)
    level=2: 超清整页图 (scale=2.6, 长边≤2200px)
    level=3: 超清整页图 + 四块局部放大图（2x2 带 8% 重叠区域）
    """
    page = pdfium_doc[page_idx]
    try:
        scale = 1.8 if level == 1 else 2.6
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
        images = [_pil_to_data_url(pil_img, max_side=1600 if level == 1 else 2200, quality=85 if level == 1 else 90)]

        if level >= 3:
            w, h = pil_img.size
            overlap_x = int(w * 0.08)
            overlap_y = int(h * 0.08)
            mid_x, mid_y = w // 2, h // 2
            boxes = [
                (0, 0, min(w, mid_x + overlap_x), min(h, mid_y + overlap_y)),
                (max(0, mid_x - overlap_x), 0, w, min(h, mid_y + overlap_y)),
                (0, max(0, mid_y - overlap_y), min(w, mid_x + overlap_x), h),
                (max(0, mid_x - overlap_x), max(0, mid_y - overlap_y), w, h),
            ]
            for box in boxes:
                crop = pil_img.crop(box)
                images.append(_pil_to_data_url(crop, max_side=1600, quality=88))
        return images
    finally:
        page.close()


def _call_vision_model(provider_cfg: dict[str, str], image_urls: list[str], page_num: int, level: int) -> str:
    """调用千问多模态模型（qwen3-vl-plus）将页面图片转写为 Markdown（复用连接池）。"""
    base_url = provider_cfg["base_url"].rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[: -len("/chat/completions")]

    client = _get_vision_client(base_url, provider_cfg["api_key"])

    hint = (
        f"请完整转写第 {page_num} 页 PDF 的全部内容为 Markdown（保留标题、段落、表格、数值与单位）。"
        if level < 3
        else f"以下包含第 {page_num} 页 PDF 的高清整页图及 4 张局部放大图，请综合所有图片完整转写该页全部内容为 Markdown，确保小字、表格数值与单位无遗漏、不重复。"
    )
    user_content: list[dict] = [{"type": "text", "text": hint}]
    for url in image_urls:
        user_content.append({"type": "image_url", "image_url": {"url": url}})

    completion = client.chat.completions.create(
        model=provider_cfg["model"],
        messages=[
            {"role": "system", "content": PDF_VISION_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        temperature=0.0,
    )
    raw = (completion.choices[0].message.content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*\n?", "", raw)
        raw = re.sub(r"\n?```\s*$", "", raw)
    return raw.strip()


def _transcribe_page_with_vision(
    pdfium_doc,
    page_idx: int,
    provider_cfg: dict[str, str],
    render_lock=None,
) -> tuple[str, int]:
    """逐级提升清晰度调用视觉模型，每页最多尝试 3 次（渲染加锁保证线程安全，网络调用全并发）。"""
    page_num = page_idx + 1
    for level in (1, 2, 3):
        if level > 1:
            count_metric("retries")
        try:
            if render_lock is not None:
                with render_lock:
                    image_urls = _render_page_images(pdfium_doc, page_idx, level)
            else:
                image_urls = _render_page_images(pdfium_doc, page_idx, level)
        except Exception as exc:
            record_failure("pdf_render", exc)
            continue
        try:
            with model_request(provider_cfg["model"]):
                result = _call_vision_model(provider_cfg, image_urls, page_num, level)
                if _is_vision_result_valid(result):
                    count_metric("output_chars", len(result))
                    return result, level
                count_metric("invalid_pages")
        except Exception:
            # model_request 已保存异常，整份文件只输出一次错误摘要。
            continue
    count_metric("failed_pages")
    return "", 0


def _merge_vision_and_text_layer(vision_text: str, layer_text: str) -> str:
    """将视觉识别结果与文字层比对，补回未出现在视觉结果中的有效文字行（跳过乱码文字层）。"""
    vision_clean = (vision_text or "").strip()
    layer_clean = (layer_text or "").strip()
    if not vision_clean:
        return "" if _is_garbled_text(layer_clean) else layer_clean
    if not layer_clean or _is_garbled_text(layer_clean):
        return vision_clean

    checked_vision = prefer_native_specifications(vision_clean, layer_clean)
    if checked_vision != vision_clean:
        count_metric("spec_conflicts")
    vision_clean = checked_vision
    normalized_vision = re.sub(r"\s+", "", vision_clean).lower()
    missing_lines: list[str] = []

    for raw_line in layer_clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.fullmatch(r"[-—\s]*\d{1,4}[-—\s]*", line):
            continue
        if _count_meaningful_chars(line) < 4 or _is_garbled_text(line):
            continue
        norm_line = re.sub(r"\s+", "", line).lower()
        if norm_line and norm_line not in normalized_vision:
            missing_lines.append(line)

    if not missing_lines:
        return vision_clean
    return "\n".join([vision_clean, *missing_lines]).strip()


def _extract_pdfium_page_text(pdfium_doc, page_idx: int) -> str:
    page = None
    textpage = None
    try:
        page = pdfium_doc[page_idx]
        textpage = page.get_textpage()
        return (textpage.get_text_range() or "").strip()
    except Exception as exc:
        record_failure("pdf_text_layer", exc)
        return ""
    finally:
        if textpage is not None:
            textpage.close()
        if page is not None:
            page.close()


def _open_mupdf(data: bytes):
    try:
        import pymupdf

        return pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return None


def extract_pdf_text(data: bytes, filename: str) -> str:
    """分层解析 PDF：
    - 表格页：pymupdf 表格结构化提取（Markdown 表格 + 单元格折行合并）
    - 普通文字页：pypdf(layout) -> pypdfium2 文字层兜底
    - 复杂/扫描页：pypdfium2 渲染 + qwen3-vl-plus 3 级视觉识别 + 文字层补漏
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("后端未安装 pypdf，请先执行 pip install -r requirements.txt") from exc

    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ValueError("后端未安装 pypdfium2，请先执行 pip install -r requirements.txt") from exc

    file_hash = hashlib.sha256(data).hexdigest()
    cache_key = _pdf_cache_key(file_hash)
    logger.info("PDF 解析开始: file_id=%s bytes=%d", file_hash[:12], len(data))
    waited = False
    inflight_event: threading.Event | None = None
    while True:
        with _PDF_CACHE_LOCK:
            cached_text = _PDF_PARSE_CACHE.get(cache_key)
            if cached_text is not None:
                _PDF_PARSE_CACHE.move_to_end(cache_key)
                break
            existing = _PDF_INFLIGHT.get(cache_key)
            if existing is None:
                inflight_event = threading.Event()
                _PDF_INFLIGHT[cache_key] = inflight_event
                break
        # Singleflight：另一线程正在解析同一份 PDF，等待其写缓存后直接复用，避免缓存击穿
        waited = True
        existing.wait()

    if cached_text is not None:
        logger.info("PDF 解析缓存命中: file_id=%s waited=%s chars=%d", file_hash[:12], waited, len(cached_text))
        return cached_text

    try:
        # 生产环境复用磁盘缓存，服务重启后同一份 PDF 无需重复视觉识别（测试环境保持内存缓存隔离）
        disk_cache = None if config.is_test_runtime() else _pdf_disk_cache_path(cache_key)
        if disk_cache is not None and disk_cache.exists():
            try:
                disk_text = disk_cache.read_text(encoding="utf-8")
                if disk_text.strip():
                    _set_cached_pdf_text(cache_key, disk_text)
                    logger.info("PDF 解析命中磁盘缓存: file_id=%s chars=%d", file_hash[:12], len(disk_text))
                    return disk_text
            except Exception:
                pass

        final_text = _extract_pdf_text_uncached(data, filename, PdfReader, pdfium)
        _set_cached_pdf_text(cache_key, final_text)
        if disk_cache is not None:
            try:
                atomic_write_text(disk_cache, final_text)
            except Exception:
                pass
        return final_text
    finally:
        if inflight_event is not None:
            with _PDF_CACHE_LOCK:
                if _PDF_INFLIGHT.get(cache_key) is inflight_event:
                    _PDF_INFLIGHT.pop(cache_key, None)
            inflight_event.set()


def _extract_pdf_text_uncached(data: bytes, filename: str, PdfReader, pdfium) -> str:
    """无缓存时的完整分层 PDF 解析执行体。"""
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        logger.warning("PDF 打开失败: file_id=%s type=%s", log_ref(filename), type(exc).__name__)
        raise ValueError(f"PDF 文件（{filename}）已损坏或格式无效，无法解析") from exc

    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise ValueError(f"PDF 文件（{filename}）已加密，请解密后再上传")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"PDF 文件（{filename}）已加密，请解密后再上传") from exc

    total_pages = len(reader.pages)
    if total_pages == 0:
        raise ValueError(f"PDF 文件（{filename}）不包含任何页面")

    vision_chain = config.get_model_chain("multimodal")
    vision_cfg = vision_chain[0] if vision_chain else None
    max_vision_pages = max(1, int(getattr(config, "PDF_MAX_VISION_PAGES", MAX_VISION_PAGES)))
    fast_concurrency = max(1, int(getattr(config, "PDF_FAST_CONCURRENCY", 4)))
    vision_concurrency = max(1, int(getattr(config, "PDF_VISION_CONCURRENCY", 15)))
    vision_pages_scheduled = 0
    page_results: dict[int, tuple[str, str, int, int]] = {}
    vision_tasks: list[dict] = []

    def _fast_parse_single_page(page_idx: int) -> dict:
        """单页快路径解析：优先 PyMuPDF 单次打开提取图片数/文本/按需表格，无边框纯文字页跳过 find_tables()。"""
        page_num = page_idx + 1
        table_count = 0
        text = ""
        source = "pymupdf"
        image_count = 0

        local_mupdf = _open_mupdf(data)
        try:
            if local_mupdf is not None:
                m_page = local_mupdf[page_idx]
                try:
                    image_count = len(m_page.get_images(full=False))
                except Exception:
                    image_count = 0
                try:
                    text = (m_page.get_text("text") or "").strip()
                except Exception:
                    text = ""
            else:
                local_reader = PdfReader(io.BytesIO(data))
                if local_reader.is_encrypted:
                    local_reader.decrypt("")
                page = local_reader.pages[page_idx]
                try:
                    image_count = len(page.images)
                except Exception:
                    image_count = 0
                try:
                    text = (page.extract_text(extraction_mode="layout") or "").strip()
                except Exception:
                    text = (page.extract_text() or "").strip()
                source = "pypdf"

            if not _is_text_usable(text):
                with _PDFIUM_LOCK:
                    local_pdfium = pdfium.PdfDocument(data)
                    try:
                        pdfium_text = _extract_pdfium_page_text(local_pdfium, page_idx)
                    finally:
                        local_pdfium.close()
                if _is_text_usable(pdfium_text) or (
                    not _is_garbled_text(pdfium_text)
                    and _count_meaningful_chars(pdfium_text) > _count_meaningful_chars(text)
                ):
                    text = pdfium_text
                    source = "pypdfium2"

            # 仅当页面存在矢量线框/矩形且文字可用时才触发较慢的 find_tables()
            if local_mupdf is not None and not _needs_vision(text, image_count):
                m_page = local_mupdf[page_idx]
                has_drawings = False
                try:
                    has_drawings = bool(m_page.get_drawings())
                except Exception:
                    has_drawings = True
                if has_drawings:
                    try:
                        table_md, table_count, _ = _extract_page_with_tables(local_mupdf, page_idx, None)
                        plain_check = re.sub(r"[|*#>-]+", " ", table_md)
                        if table_count > 0 and _is_text_usable(plain_check):
                            text = table_md
                            source = "pymupdf_table"
                    except Exception as exc:
                        record_failure("pdf_table", exc)
        finally:
            if local_mupdf is not None:
                local_mupdf.close()

        return {
            "idx": page_idx,
            "page_num": page_num,
            "text": text,
            "source": source,
            "table_count": table_count,
            "image_count": image_count,
        }

    skipped_vision = 0
    pdfium_doc = None
    try:
        # 阶段一：普通 PDF 页间并发快路径提取（单页直接本线程跑，多页并发跑）
        with call_batch("pdf_text", size=total_pages, external=False):
            if total_pages == 1 or fast_concurrency == 1:
                fast_pages = [_fast_parse_single_page(i) for i in range(total_pages)]
            else:
                fast_workers = min(fast_concurrency, total_pages)
                fast_map: dict[int, dict] = {}
                with ThreadPoolExecutor(max_workers=fast_workers, thread_name_prefix="pdf-fast") as pool:
                    futs = {pool.submit(copy_context().run, _fast_parse_single_page, i): i for i in range(total_pages)}
                    for fut in as_completed(futs):
                        res = fut.result()
                        fast_map[res["idx"]] = res
                fast_pages = [fast_map[i] for i in range(total_pages)]

        # 按页码顺序分流：简单页直接落结果，复杂/扫描/乱码页入视觉并发队列
        for item in fast_pages:
            idx = item["idx"]
            page_num = item["page_num"]
            text = item["text"]
            source = item["source"]
            table_count = item["table_count"]
            image_count = item["image_count"]

            if source != "pymupdf_table" and _needs_vision(text, image_count):
                if vision_cfg is not None and vision_pages_scheduled < max_vision_pages:
                    if pdfium_doc is None:
                        with _PDFIUM_LOCK:
                            pdfium_doc = pdfium.PdfDocument(data)
                    vision_pages_scheduled += 1
                    vision_tasks.append(
                        {
                            "idx": idx,
                            "page_num": page_num,
                            "layer_text": text,
                            "source": source,
                            "table_count": table_count,
                            "image_count": image_count,
                        }
                    )
                    continue
                if vision_pages_scheduled >= max_vision_pages:
                    skipped_vision += 1
                if _is_garbled_text(text):
                    text = ""

            page_results[page_num] = (text.strip(), source, table_count, image_count)

        # 阶段二：并发执行视觉识别（渲染受全局 _PDFIUM_LOCK 保护，网络推理全并发），按原页码汇总
        if vision_tasks and vision_cfg is not None:
            workers = min(vision_concurrency, len(vision_tasks))
            def _run_vision_task(task: dict) -> tuple[int, str, str, int, int]:
                vision_text, level = _transcribe_page_with_vision(
                    pdfium_doc,
                    task["idx"],
                    vision_cfg,
                    render_lock=_PDFIUM_LOCK,
                )
                if vision_text:
                    merged = _merge_vision_and_text_layer(vision_text, task["layer_text"])
                    return (
                        task["page_num"],
                        merged.strip(),
                        f"{vision_cfg['model']}:L{level}",
                        task["table_count"],
                        task["image_count"],
                    )
                fallback_text = "" if _is_garbled_text(task["layer_text"]) else task["layer_text"].strip()
                return (
                    task["page_num"],
                    fallback_text,
                    task["source"],
                    task["table_count"],
                    task["image_count"],
                )

            with (
                call_batch("pdf_vision", size=len(vision_tasks), model=vision_cfg["model"]) as metrics,
                ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pdf-vision") as pool,
            ):
                future_map = {pool.submit(copy_context().run, _run_vision_task, t): t for t in vision_tasks}
                for fut in as_completed(future_map):
                    pnum, ptext, psrc, tcnt, icnt = fut.result()
                    page_results[pnum] = (ptext, psrc, tcnt, icnt)

            if metrics["spec_conflicts"]:
                logger.error("PDF 视觉与文字层规格不一致，已隔离: pages=%d", metrics["spec_conflicts"])
            if metrics["failed_pages"]:
                logger.warning("PDF 部分页面未通过视觉识别，回退文字层: pages=%d", metrics["failed_pages"])

        page_outputs = [(n, values[0]) for n, values in sorted(page_results.items()) if values[0]]
    finally:
        if pdfium_doc is not None:
            with _PDFIUM_LOCK:
                pdfium_doc.close()

    if skipped_vision:
        logger.warning("PDF 视觉识别达到上限: skipped=%d limit=%d", skipped_vision, max_vision_pages)
    if not page_outputs:
        raise ValueError(
            f"PDF 文件（{filename}）未提取到有效文字，可能是空白/扫描版 PDF 且视觉识别未命中有效内容"
        )

    assembled = _assemble_page_outputs(page_outputs)
    cleaned, quantity_issues = sanitize_quantity_relations(assembled)
    if quantity_issues:
        logger.error("PDF 规格数据不一致，已隔离: file_id=%s issues=%d", log_ref(filename), quantity_issues)
    logger.info(
        "PDF 解析完成: pages=%d text_pages=%d vision_pages=%d empty_pages=%d chars=%d",
        total_pages, total_pages - len(vision_tasks), len(vision_tasks), total_pages - len(page_outputs), len(cleaned),
    )
    return cleaned
