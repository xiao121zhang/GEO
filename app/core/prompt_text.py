"""提示词构建共用的文本分块工具。"""

import re


def escape_xml_tag(text: str, tag: str) -> str:
    """转义用户内容中可能出现的同名闭合标签（如 </脚本>），防止破坏标签分块边界。"""
    raw = str(text or "")
    if not raw or not tag:
        return raw
    return re.sub(
        rf"</\s*{re.escape(tag)}\s*>",
        f"&lt;/{tag}&gt;",
        raw,
        flags=re.IGNORECASE,
    )


def wrap_xml_block(tag: str, content: str, attrs: dict[str, str] | None = None) -> str:
    """将业务文本包裹为成对 XML 分块标签，自动转义内容中的同名闭合标签。"""
    attr_str = ""
    if attrs:
        parts = []
        for k, v in attrs.items():
            safe_v = str(v or "").replace('"', "”").replace("\n", " ").strip()
            if safe_v:
                parts.append(f'{k}="{safe_v}"')
        if parts:
            attr_str = " " + " ".join(parts)
    body = escape_xml_tag(content, tag).strip()
    if "\n" not in body and len(body) <= 60:
        return f"<{tag}{attr_str}>{body}</{tag}>"
    return f"<{tag}{attr_str}>\n{body}\n</{tag}>"
