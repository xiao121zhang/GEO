"""竞品匹配结果清洗与格式化：优先保障主流真实竞品召回，过滤自身/跨受众/非替代品，缺失参数直接标注“待核对”，不做硬报错拦截、不产出额外 warning 字段。"""

import json
import re
import unicodedata
from urllib.parse import urlsplit

_PLACEHOLDER_KEYS = {
    "", "无", "未知", "暂无", "不详", "待核实", "待核对", "未提供", "未披露", "na", "null", "none", "unknown",
}
_FAKE_BRAND_RE = re.compile(r"^(?:竞品[A-Z甲乙丙1-9]?|某品牌|其他品牌|同行[A-Z1-9]?|品牌[A-Z甲乙丙1-9])$", re.I)


def _key(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", str(text or "")).casefold() if c.isalnum())


def _text(value) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if _key(text) in _PLACEHOLDER_KEYS:
        return ""
    return text


def _strings(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(text for v in value if (text := _text(v))))


def _is_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and not parts.username
            and not re.search(r"\s", url)
        )
    except ValueError:
        return False


def _search_links(sources, suggested, brand, model):
    links = []
    b_key = _key(brand)
    m_key = _key(model)
    # 提取型号首个核心词干，兼容短摘要未完整展开后缀的情况
    m_tokens = [tok for tok in re.split(r"[\s\-_/（）()]+", str(model or "")) if len(_key(tok)) >= 2]
    m_stem = _key(m_tokens[0]) if m_tokens else m_key
    for entry in sources:
        url = re.sub(r"#\d+$", "", entry.get("url") or "")
        if not _is_url(url) or url.endswith("..."):
            continue
        page = _key((entry.get("title") or "") + " " + (entry.get("snippet") or ""))
        if url in suggested or (b_key and b_key in page and ((m_key and m_key in page) or (m_stem and m_stem in page))):
            links.append(url)
    return list(dict.fromkeys(links))[:3]


def _extract_json_payload(raw: str):
    cleaned = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", (raw or "").strip(), flags=re.I).strip()
    if not cleaned:
        return []
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # 容忍模型偶发在 JSON 前后附带一两句说明文字
    first_obj = cleaned.find("{")
    last_obj = cleaned.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        try:
            return json.loads(cleaned[first_obj : last_obj + 1])
        except json.JSONDecodeError:
            pass
    first_arr = cleaned.find("[")
    last_arr = cleaned.rfind("]")
    if first_arr != -1 and last_arr > first_arr:
        try:
            return json.loads(cleaned[first_arr : last_arr + 1])
        except json.JSONDecodeError:
            pass
    return []


def _extract_spec_list(row: dict) -> tuple[list[str], list[str], list[str]]:
    raw_specs = row.get("specs")
    clean_specs: list[str] = []
    unverified: list[str] = _strings(row.get("unverified_dimensions"))

    if isinstance(raw_specs, list):
        for s in raw_specs:
            raw_s = " ".join(s.split()) if isinstance(s, str) else ""
            if not raw_s:
                continue
            parts = re.split(r"[:：]", raw_s, maxsplit=1)
            if len(parts) == 2:
                k_part, v_part = parts[0].strip(), parts[1].strip()
                if not _text(v_part) or re.search(r"待核实|待核对|未披露|未公开|不详|暂无|以.{0,8}(?:实物|包装|标签)为准", v_part):
                    if _text(k_part) and _text(k_part) not in unverified:
                        unverified.append(_text(k_part))
                    continue
            elif re.search(r"^(?:待核实|待核对|未知|不详|暂无)$", raw_s):
                continue
            if _text(raw_s) and _text(raw_s) not in clean_specs:
                clean_specs.append(_text(raw_s))

    raw_dims = row.get("common_dimensions")
    dims: list[str] = []
    if isinstance(raw_dims, list):
        for d in raw_dims:
            if isinstance(d, dict):
                label = _text(d.get("name"))
            else:
                label = _text(d)
            if label and label not in dims:
                dims.append(label)

    return clean_specs, dims, unverified


def _is_main_product_duplicate(brand: str, model: str, ref_key: str, anchor: dict | None = None) -> bool:
    b_key = _key(brand)
    m_key = _key(model)
    if anchor:
        ab = _key(anchor.get("brand") or "")
        ap = _key(anchor.get("product_name") or "")
        if ab and ap and b_key == ab and (m_key in ap or ap in m_key):
            return True
    if b_key and m_key and b_key in ref_key and re.search(re.escape(m_key) + r"(?![a-z0-9])", ref_key):
        return True
    return False


def extract_main_product_profile(raw: str) -> str:
    """从竞品匹配响应 JSON 中提取顺带补齐的主推产品公开画像（供主推资料极简时补全信息对称度）。"""
    payload = _extract_json_payload(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("main_product"), dict):
        return ""
    mp = payload["main_product"]
    mp_brand = _text(mp.get("brand"))
    mp_raw_model = _text(mp.get("model") or mp.get("product_name") or mp.get("name"))
    mp_model = mp_raw_model.removeprefix(mp_brand).strip() if mp_brand else mp_raw_model
    mp_name = f"{mp_brand} {mp_model}".strip()
    mp_pos = _text(mp.get("positioning"))
    mp_specs, _, _ = _extract_spec_list(mp)
    if not mp_name or not (mp_pos or mp_specs):
        return ""
    mp_lines = [f"产品名称：{mp_name}"]
    if mp_pos:
        mp_lines.append(f"- 核心定位与适用人群：{mp_pos}")
    if mp_specs:
        mp_lines.append(f"- 公开特征与亮点：{'；'.join(mp_specs[:5])}")
    return "\n".join(mp_lines)


def parse_competitors(
    raw: str,
    reference: str,
    script_type: str,
    *,
    sources=None,
    anchor: dict | None = None,
) -> dict:
    """解析并整理联网检索到的竞品候选：
    - 允许同人群、同形态的市面主流品牌竞品（不因固体饮料/保健食品等监管子标签一刀切误杀）；
    - 搜到多少真实可用信息就展示多少，缺失项直接标“待核对”，不做硬报错拦截，不返回 warnings 字段。
    """
    payload = _extract_json_payload(raw)
    rows = payload.get("competitors") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        rows = []

    maximum = 1 if (script_type or "").strip() == "framework_4" else 3
    ref_key = _key(reference or "")
    audience_hint = f"{reference or ''} {(anchor or {}).get('audience_and_form', '')}"
    is_adult_main = bool(re.search(r"成人|中老年|老人|职场|上班族", audience_hint)) and not bool(
        re.search(r"婴幼儿|婴儿|宝宝|儿童专用", audience_hint)
    )

    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        brand = _text(row.get("brand"))
        raw_model = _text(row.get("model") or row.get("product_name") or row.get("name"))
        model = raw_model.removeprefix(brand).strip() if brand else raw_model
        if not brand or not _key(model) or _FAKE_BRAND_RE.match(brand) or _FAKE_BRAND_RE.match(model):
            continue

        # 过滤显式非替代关系（配件/互补品/无关品）
        rel = _text(row.get("relation")).casefold()
        if rel in {"complement", "accessory", "unrelated", "none"}:
            continue

        category = _text(row.get("category"))
        positioning = _text(row.get("positioning")) or _text(row.get("match_reason")) or category or "同赛道主流在售产品"

        # 过滤明显跨受众冲突（如成人产品误配婴幼儿专用产品）
        profile_text = f"{category} {model} {positioning}"
        if is_adult_main and re.search(r"婴幼儿专用|婴儿专用|宝宝专用|婴幼儿配方", profile_text):
            continue

        # 排除主推产品自身
        if _is_main_product_duplicate(brand, model, ref_key, anchor):
            continue

        specs, dimensions, unverified = _extract_spec_list(row)
        urls = [url for url in _strings(row.get("source_urls")) if _is_url(url)]
        if sources is not None:
            urls = _search_links(sources, urls, brand, model)

        candidates.append(
            {
                "brand": brand,
                "model": model,
                "category": category or (anchor or {}).get("consumer_category") or "同品类竞品",
                "positioning": positioning,
                "specs": specs,
                "common_dimensions": dimensions,
                "unverified_dimensions": unverified,
                "source_urls": urls,
            }
        )

    competitors, names, blocks = [], [], []
    seen = set()
    # 优先排有真实检索来源和公开规格更充实的候选，但不淘汰缺少直链的主流真实竞品
    ranked = sorted(candidates, key=lambda c: (not bool(c["source_urls"]), -len(c["specs"])))
    for item in ranked:
        name = f"{item['brand']} {item['model']}".strip()
        if _key(name) in seen:
            continue
        seen.add(_key(name))
        names.append(name)
        competitors.append(item)

        lines = [f"{len(names)}. **{name}**", f"- 产品定位与人群差异：{item['positioning']}"]
        if item["specs"]:
            lines.append(f"- 公开规格与特点：{'；'.join(item['specs'])}")
        else:
            lines.append("- 公开规格与特点：具体细分参数待核对（可结合商品详情页补充）")
        if item["common_dimensions"]:
            lines.append(f"- 可对比维度：{'、'.join(item['common_dimensions'])}")
        if item["unverified_dimensions"]:
            lines.append(f"- 待核对项：{'、'.join(item['unverified_dimensions'])}（公开资料暂未查到确切同口径数值，可按需微调）")
        if item["source_urls"]:
            lines.append(f"- 参考来源：{'、'.join(item['source_urls'])}")
        blocks.append("\n".join(lines))
        if len(names) >= maximum:
            break

    return {
        "compare_text": "\n\n".join(blocks),
        "competitors": competitors,
        "competitor_names": names,
    }
