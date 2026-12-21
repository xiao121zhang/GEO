"""确定性校验产品资料中的计量单位、包装换算和数值来源。"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

_NUMBER = r"\d+(?:\.\d+)?"
_MASS_UNIT = r"kg|mg|g|千克|公斤|毫克|克"
_QUANTITY_RE = re.compile(
    rf"(?P<value>{_NUMBER})\s*(?P<unit>万亿\s*CFU|亿\s*CFU|万\s*CFU|CFU|{_MASS_UNIT}|袋|包|天)",
    re.IGNORECASE,
)
_PACK_RE = re.compile(
    rf"(?P<total>{_NUMBER})\s*(?P<total_unit>{_MASS_UNIT})\s*[(（]\s*"
    rf"(?P<single>{_NUMBER})\s*(?P<single_unit>{_MASS_UNIT})(?:\s*/\s*[袋包])?\s*"
    rf"[×x*]\s*(?P<count>{_NUMBER})\s*(?:[袋包])?",
    re.IGNORECASE,
)
_MULTIPLIED_COUNT_RE = re.compile(
    rf"{_NUMBER}\s*(?:{_MASS_UNIT})(?:\s*/\s*[袋包])?\s*[×x*]\s*(?P<count>{_NUMBER})",
    re.IGNORECASE,
)
_BOX_COUNT_RE = re.compile(
    rf"(?:每盒|整盒|一盒|规格|净含量)[^\d\n，,。；;]{{0,6}}(?P<prefix>{_NUMBER})\s*[袋包]"
    rf"|(?P<suffix>{_NUMBER})\s*[袋包]\s*[/／]\s*盒"
)
_CFU_RE = re.compile(
    rf"(?P<scope>每袋|单袋|每包|单包|每盒|整盒|全盒)[^\d\n，,。；;]{{0,14}}?"
    rf"(?P<bound>[≥≤><]|不少于|不低于|至少|约)?\s*(?P<value>{_NUMBER})\s*(?P<unit>万亿\s*CFU|亿\s*CFU|万\s*CFU|CFU)",
    re.IGNORECASE,
)
_SPEC_LABEL_RE = re.compile(r"净含量|净重|包装规格|规格|net\s*content", re.IGNORECASE)
_SKU_RE = re.compile(r"[A-Za-z\d]+款|(?:基础|升级|家庭|便携|轻享|标准|旗舰)(?:款|装)")


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def extract_sku_labels(text: str) -> set[str]:
    """仅识别原文明示的款型，不根据相邻数字推断产品归属。"""
    return set(_SKU_RE.findall(_normalize(text)))


def _quantity(value: str, unit: str) -> tuple[Decimal, str]:
    number = Decimal(value)
    unit = re.sub(r"\s+", "", unit).lower()
    if unit in ("kg", "千克", "公斤"):
        return number * 1000, "g"
    if unit in ("mg", "毫克"):
        return number / 1000, "g"
    if unit == "克":
        return number, "g"
    if unit.endswith("cfu"):
        scale = {"万": 10000, "亿": 100000000, "万亿": 1000000000000}.get(unit[:-3], 1)
        return number * scale, "cfu"
    if unit in ("袋", "包"):
        return number, "portion"
    return number, unit


def extract_quantities(text: str) -> set[tuple[Decimal, str]]:
    """保留数值的物理单位，质量与包装数量不会互相充当来源。"""
    normalized = _normalize(text)
    quantities = {_quantity(m["value"], m["unit"]) for m in _QUANTITY_RE.finditer(normalized)}
    quantities.update((Decimal(m["count"]), "portion") for m in _MULTIPLIED_COUNT_RE.finditer(normalized))
    return quantities


def _pack_specs(text: str) -> set[tuple[Decimal, Decimal, Decimal]]:
    return {
        (_quantity(m["total"], m["total_unit"])[0], _quantity(m["single"], m["single_unit"])[0], Decimal(m["count"]))
        for m in _PACK_RE.finditer(_normalize(text))
    }


def _relation_conflicts(text: str) -> tuple[list[str], set[tuple[Decimal, str]]]:
    normalized = _normalize(text)
    specs = _pack_specs(normalized)
    issues: list[str] = []
    blocked: set[tuple[Decimal, str]] = set()
    for total, single, count in specs:
        if total != single * count:
            issues.append("净含量与单份质量乘以包装数量不一致，请核对原文并移除争议规格")
            blocked.update(((total, "g"), (single, "g"), (count, "portion")))

    # 多规格资料只校验各自的明确等式，避免跨 SKU 计算。
    if len(specs) > 1 or len(extract_sku_labels(normalized)) > 1:
        return issues, blocked
    counts = {Decimal(m["prefix"] or m["suffix"]) for m in _BOX_COUNT_RE.finditer(normalized)}
    counts.update(count for total, single, count in specs if total == single * count)
    if len(specs) == 1 and not issues:
        expected = next(iter(specs))[2]
        for count in counts - {expected}:
            issues.append("包装数量与净含量规格中的乘法关系不一致，请移除未经核实的袋数")
            blocked.add((count, "portion"))
        counts = {expected}

    per_bag: set[Decimal] = set()
    per_box: set[Decimal] = set()
    for match in _CFU_RE.finditer(normalized):
        if match["bound"]:
            continue
        target = per_bag if match["scope"].endswith(("袋", "包")) else per_box
        target.add(_quantity(match["value"], match["unit"])[0])
    if len(counts) == len(per_bag) == len(per_box) == 1:
        count, single, total = next(iter(counts)), next(iter(per_bag)), next(iter(per_box))
        if count * single != total:
            issues.append("整盒 CFU 与单袋 CFU 乘以包装数量不一致，请核对原文并移除争议数值")
            blocked.update(((count, "portion"), (single, "cfu"), (total, "cfu")))
    return issues, blocked


def validate_quantity_relations(text: str) -> list[str]:
    return _relation_conflicts(text)[0]


def _split_quantity_claims(text: str, blocked: set[tuple[Decimal, str]]) -> tuple[str, str]:
    """将有算术争议的子句和独立内容分开，避免整段进入争议列表。"""
    if not blocked:
        return text, ""
    kept, removed = [], []
    for clause in re.split(r"(?<=[，,。；;\n])", text):
        target = removed if extract_quantities(clause).intersection(blocked) else kept
        target.append(clause)
    return "".join(kept).strip(), "".join(removed).strip()


def omit_quantity_claims(text: str, blocked: set[tuple[Decimal, str]]) -> str:
    return _split_quantity_claims(text, blocked)[0]


def conflicting_quantity_claims(text: str) -> str:
    """提取确实参与错误算式的子句，包括分散在多条事实中的参数。"""
    _, blocked = _relation_conflicts(text)
    return _split_quantity_claims(text, blocked)[1]


def sanitize_quantity_relations(text: str) -> tuple[str, int]:
    """清理历史解析文本中的确定性矛盾，供提纯与降级路径共用。"""
    issues, blocked = _relation_conflicts(text)
    return omit_quantity_claims(text, blocked), len(issues)


def prefer_native_specifications(vision_text: str, layer_text: str) -> str:
    """用同页文字层的明确规格约束视觉转写，保留相容的图文补充。"""
    native_specs = [line for line in layer_text.splitlines() if _SPEC_LABEL_RE.search(line)]
    native_values: set[tuple[Decimal, str]] = set()
    for line in native_specs:
        label = _SPEC_LABEL_RE.search(line)
        match = _QUANTITY_RE.search(_normalize(line[label.end():]))
        if match:
            native_values.add(_quantity(match["value"], match["unit"]))
    if not native_values:
        return vision_text

    native_packs = _pack_specs("\n".join(native_specs))
    native_skus = extract_sku_labels(layer_text)
    kept: list[str] = []
    for clause in re.split(r"(?<=[，,。；;\n])", vision_text):
        label = _SPEC_LABEL_RE.search(clause)
        skus = extract_sku_labels(clause)
        different_sku = bool(skus and native_skus and skus.isdisjoint(native_skus))
        if label and not different_sku:
            match = _QUANTITY_RE.search(_normalize(clause[label.end():]))
            if match and _quantity(match["value"], match["unit"]) not in native_values:
                continue
            vision_packs = _pack_specs(clause)
            if native_packs and vision_packs and vision_packs.isdisjoint(native_packs):
                continue
        kept.append(clause)
    return "".join(kept).strip()
