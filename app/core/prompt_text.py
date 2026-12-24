"""提示词构建共用的文本分块工具。"""

import re

_RESERVED_XML_TAGS = (
    "任务",
    "规则",
    "手动规则",
    "脚本",
    "对照脚本",
    "证据时间轴",
    "未观测区间",
    "视频信息",
    "拟发布标题",
)


def escape_xml_tag(text: str, tag: str) -> str:
    """转义用户内容中可能出现的同名或系统保留分块标签（如 </规则>、<规则>），防止破坏标签分块边界。"""
    raw = str(text or "")
    if not raw:
        return raw
    tags = [t for t in dict.fromkeys((*_RESERVED_XML_TAGS, str(tag or "").strip())) if t]
    if not tags:
        return raw
    pattern = "|".join(re.escape(t) for t in tags)
    return re.sub(
        rf"<(/?)\s*({pattern})\b([^>]*)>",
        lambda m: f"&lt;{m.group(1)}{m.group(2)}{m.group(3)}&gt;",
        raw,
        flags=re.IGNORECASE,
    )


def wrap_xml_block(tag: str, content: str, attrs: dict[str, str] | None = None) -> str:
    """将业务文本包裹为成对 XML 分块标签，自动转义内容中的同名/保留标签与属性尖括号。"""
    attr_str = ""
    if attrs:
        parts = []
        for k, v in attrs.items():
            safe_v = (
                str(v or "")
                .replace('"', "”")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\n", " ")
                .strip()
            )
            if safe_v:
                parts.append(f'{k}="{safe_v}"')
        if parts:
            attr_str = " " + " ".join(parts)
    body = escape_xml_tag(content, tag).strip()
    if "\n" not in body and len(body) <= 60:
        return f"<{tag}{attr_str}>{body}</{tag}>"
    return f"<{tag}{attr_str}>\n{body}\n</{tag}>"
