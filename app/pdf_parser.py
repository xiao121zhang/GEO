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
import io
import logging
import re
import time

import config

logger = logging.getLogger(__name__)

MIN_USABLE_CHARS = 25
IMAGE_HEAVY_TEXT_THRESHOLD = 120
MAX_VISION_PAGES = 20

PDF_VISION_SYSTEM_PROMPT = (
    "你是高精度的文档视觉转写引擎。请将输入的 PDF 页面图片完整转写为清晰、准确的 Markdown 文本。"
    "严格保留原文的标题层级、段落结构、表格（使用 Markdown 表格）、所有数值、型号、日期和单位。"
    "不要省略细节，不要添加图片中不存在的内容，不要输出多余的解释或寒暄。"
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


def _is_text_usable(text: str) -> bool:
    """判断提取出的文字层是否清晰可用（非空、非乱码）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    meaningful = _count_meaningful_chars(cleaned)
    if meaningful < MIN_USABLE_CHARS:
        return False
    bad_chars = cleaned.count("\ufffd") + len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", cleaned))
    non_space = len(re.sub(r"\s+", "", cleaned))
    if non_space > 0 and (bad_chars / non_space) > 0.15:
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
    return True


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


def _extract_page_with_tables(
    mupdf_doc,
    page_idx: int,
    prev_header: list[str] | None,
) -> tuple[str, int, list[str] | None]:
    """使用 pymupdf 检测并按版面纵坐标还原【正文 + Markdown 表格】。"""
    page = mupdf_doc[page_idx]
    finder = page.find_tables()
    tables = list(finder.tables) if finder and finder.tables else []
    if not tables:
        return "", 0, prev_header

    table_rects = [tuple(t.bbox) for t in tables]
    elements: list[tuple[float, float, str]] = []
    last_header = prev_header

    # 1. 提取表格外正文块
    for block in page.get_text("blocks"):
        if len(block) < 5:
            continue
        x0, y0, x1, y1, raw_text = block[0], block[1], block[2], block[3], block[4]
        block_type = block[6] if len(block) > 6 else 0
        if block_type != 0:
            continue
        if _rect_overlaps_any((x0, y0, x1, y1), table_rects):
            continue
        cleaned_lines = [ln.strip() for ln in str(raw_text).splitlines() if ln.strip()]
        if cleaned_lines:
            elements.append((y0, x0, "\n".join(cleaned_lines)))

    # 2. 按表格坐标提取并转为 Markdown 表格
    sorted_tables = sorted(tables, key=lambda t: (t.bbox[1], t.bbox[0]))
    for t in sorted_tables:
        rows = t.extract() or []
        md_table, last_header = _rows_to_markdown_table(rows, prev_header=last_header)
        if md_table:
            elements.append((t.bbox[1], t.bbox[0], md_table))

    elements.sort(key=lambda item: (item[0], item[1]))
    merged = "\n\n".join(item[2] for item in elements).strip()
    return merged, len(tables), last_header


def _pil_to_data_url(image) -> str:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _render_page_images(pdfium_doc, page_idx: int, level: int) -> list[str]:
    """根据重试级别生成图片列表：
    level=1: 标准整页图 (scale=1.5)
    level=2: 高清整页图 (scale=2.5)
    level=3: 高清整页图 + 四块局部放大图（2x2 带 8% 重叠区域）
    """
    page = pdfium_doc[page_idx]
    try:
        scale = 1.5 if level == 1 else 2.5
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
        images = [_pil_to_data_url(pil_img)]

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
                images.append(_pil_to_data_url(crop))
        return images
    finally:
        page.close()


def _call_vision_model(provider_cfg: dict[str, str], image_urls: list[str], page_num: int, level: int) -> str:
    """调用千问多模态模型（qwen3-vl-plus）将页面图片转写为 Markdown。"""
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
        temperature=0.1,
    )
    return (completion.choices[0].message.content or "").strip()


def _transcribe_page_with_vision(pdfium_doc, page_idx: int, provider_cfg: dict[str, str]) -> tuple[str, int]:
    """逐级提升清晰度调用视觉模型，每页最多尝试 3 次。"""
    page_num = page_idx + 1
    last_error = None
    for level in (1, 2, 3):
        started = time.perf_counter()
        try:
            image_urls = _render_page_images(pdfium_doc, page_idx, level)
            result = _call_vision_model(provider_cfg, image_urls, page_num, level)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if _is_vision_result_valid(result):
                logger.info(
                    "PDF 第 %d 页视觉识别成功 (level=%d, imgs=%d, %dms, model=%s, chars=%d)",
                    page_num,
                    level,
                    len(image_urls),
                    elapsed_ms,
                    provider_cfg["model"],
                    len(result),
                )
                return result, level
            logger.warning(
                "PDF 第 %d 页视觉识别结果校验未通过 (level=%d, %dms, chars=%d)，准备提升清晰度重试",
                page_num,
                level,
                elapsed_ms,
                len(result),
            )
        except Exception as exc:
            last_error = exc
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.error(
                "PDF 第 %d 页视觉识别调用失败 (level=%d, %dms, model=%s): %s",
                page_num,
                level,
                elapsed_ms,
                provider_cfg["model"],
                exc,
                exc_info=True,
            )

    if last_error:
        logger.warning("PDF 第 %d 页 3 级视觉识别均失败: %s", page_num, last_error)
    return "", 0


def _merge_vision_and_text_layer(vision_text: str, layer_text: str) -> str:
    """将视觉识别结果与文字层比对，补回未出现在视觉结果中的有效文字行。"""
    vision_clean = (vision_text or "").strip()
    layer_clean = (layer_text or "").strip()
    if not vision_clean:
        return layer_clean
    if not layer_clean:
        return vision_clean

    normalized_vision = re.sub(r"\s+", "", vision_clean).lower()
    missing_lines: list[str] = []

    for raw_line in layer_clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.fullmatch(r"[-—\s]*\d{1,4}[-—\s]*", line):
            continue
        if _count_meaningful_chars(line) < 4:
            continue
        norm_line = re.sub(r"\s+", "", line).lower()
        if norm_line and norm_line not in normalized_vision:
            missing_lines.append(line)

    if not missing_lines:
        return vision_clean
    return vision_clean + "\n" + "\n".join(missing_lines)


def _extract_pdfium_page_text(pdfium_doc, page_idx: int) -> str:
    page = pdfium_doc[page_idx]
    textpage = None
    try:
        textpage = page.get_textpage()
        return (textpage.get_text_range() or "").strip()
    except Exception:
        return ""
    finally:
        if textpage is not None:
            textpage.close()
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

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        logger.warning("PDF 打开失败 (%s): %s", filename, exc)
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

    pdfium_doc = None
    mupdf_doc = _open_mupdf(data)
    vision_chain = config.get_model_chain("multimodal")
    vision_cfg = vision_chain[0] if vision_chain else None
    vision_pages_used = 0
    prev_table_header: list[str] | None = None
    page_outputs: list[tuple[int, str]] = []

    try:
        for idx, page in enumerate(reader.pages):
            page_num = idx + 1
            table_count = 0
            text = ""
            source = "pypdf"

            try:
                image_count = len(page.images)
            except Exception:
                image_count = 0

            # 1. 快路径：先尝试 pypdf 按布局提取基础文字层
            try:
                text = (page.extract_text(extraction_mode="layout") or "").strip()
            except Exception:
                text = (page.extract_text() or "").strip()

            # 2. 若 pypdf 提取不到有效文字，回退 pypdfium2 读取文字层
            if not _is_text_usable(text):
                if pdfium_doc is None:
                    pdfium_doc = pdfium.PdfDocument(data)
                pdfium_text = _extract_pdfium_page_text(pdfium_doc, idx)
                if _count_meaningful_chars(pdfium_text) > _count_meaningful_chars(text):
                    text = pdfium_text
                    source = "pypdfium2"

            # 3. 简单文字页且含表格：使用 pymupdf 按单元格提取标准 Markdown 表格，避免折行碎句
            if not _needs_vision(text, image_count) and mupdf_doc is not None:
                try:
                    table_md, table_count, prev_table_header = _extract_page_with_tables(
                        mupdf_doc, idx, prev_table_header
                    )
                    if table_count > 0 and _is_text_usable(table_md):
                        text = table_md
                        source = "pymupdf_table"
                except Exception as exc:
                    logger.warning("PDF (%s) 第 %d 页表格提取异常，回退普通文字层: %s", filename, page_num, exc)

            # 4. 复杂/扫描/多图页：触发 qwen3-vl-plus 3 级视觉识别 + 文字层补漏
            if _needs_vision(text, image_count):
                if vision_cfg is not None and vision_pages_used < MAX_VISION_PAGES:
                    if pdfium_doc is None:
                        pdfium_doc = pdfium.PdfDocument(data)
                    vision_pages_used += 1
                    vision_text, level = _transcribe_page_with_vision(pdfium_doc, idx, vision_cfg)
                    if vision_text:
                        text = _merge_vision_and_text_layer(vision_text, text)
                        source = f"{vision_cfg['model']}:L{level}"
                elif vision_pages_used >= MAX_VISION_PAGES:
                    logger.warning(
                        "PDF (%s) 第 %d 页触发视觉识别，但已达单文件上限 %d 页，跳过视觉识别",
                        filename,
                        page_num,
                        MAX_VISION_PAGES,
                    )

            logger.info(
                "PDF (%s) 第 %d/%d 页解析完成: source=%s tables=%d images=%d chars=%d",
                filename,
                page_num,
                total_pages,
                source,
                table_count,
                image_count,
                len(text),
            )
            if text.strip():
                page_outputs.append((page_num, text.strip()))
    finally:
        if pdfium_doc is not None:
            pdfium_doc.close()
        if mupdf_doc is not None:
            mupdf_doc.close()

    if not page_outputs:
        raise ValueError(
            f"PDF 文件（{filename}）未提取到有效文字，可能是空白/扫描版 PDF 且视觉识别未命中有效内容"
        )

    if total_pages == 1:
        return page_outputs[0][1]

    return "\n\n".join(f"--- 第 {num} 页 ---\n{content}" for num, content in page_outputs)
