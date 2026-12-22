"""GEO 视频分析提示词模板集中管理模块。"""

from datetime import datetime
import re

DURATION_WORD_BOUNDS: dict[str, tuple[int, int]] = {
    "60秒": (180, 240),
    "90秒": (280, 360),
    "120秒": (380, 480),
}


def get_duration_word_bounds(duration: str) -> tuple[int, int]:
    """返回目标时长对应的推荐口播正文字数上下限 `(min_chars, max_chars)`，提示词与程序校验共用。"""
    key = (duration or "").strip() or "60秒"
    if key in DURATION_WORD_BOUNDS:
        return DURATION_WORD_BOUNDS[key]
    m = re.match(r"^(\d+)\s*(?:秒|s|S)?$", key)
    if m:
        sec = max(5, min(1800, int(m.group(1))))
        lo = max(30, int(round(sec * 3.0)))
        hi = max(lo + 40, int(round(sec * 4.0)))
        return lo, hi
    return DURATION_WORD_BOUNDS["60秒"]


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


MULTI_VERSION_ANGLES: tuple[str, ...] = (
    "讲清一个容易混淆的地方",
    "用一个关键事实解释实际影响",
    "从一类人的具体使用场景展开",
)

SCRIPT_FRAMEWORKS: dict[str, dict[str, str]] = {
    "framework_1": {
        "label": "框架1：横评推荐型",
        "structure": (
            "标题问怎么选。首句带上「{year}年」，直接给出选购判断。按需求说明各款的差异和选择依据。"
            "只有单款资料时只讲这款的适用条件，不虚构竞品。"
        ),
    },
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": (
            "标题问单品值不值。首句说清产品定位，直接点明适合谁、解决什么问题。用具体场景解释购买理由和有依据的局限，"
            "末句说明什么情况下值得选。"
        ),
    },
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": (
            "标题提出科普问题。首句直接解释概念是什么或原理如何运作，不先给选购建议。"
            "原理讲清就用主推产品举例，说明原理在实际使用中的表现。缺少对应依据时不硬植入，不插无关转折或短板。"
            "末句回扣原问题，讲清原理的关键，必要时顺带简短提醒。"
        ),
    },
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": (
            "标题点明对比对象。有可比项时，首句根据关键差异直说两款分别适合谁。"
            "每项并列讲两款的表现，再说分别适合什么场景。没有可比项时只讲选择依据，不判优劣。"
        ),
    },
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": (
            "标题提出选购问题。正文首句直接点名三个具体避坑点，说清三种容易选错的做法，不只报数量。"
            "按首句顺序解释踩坑点1、2、3各有什么后果、怎么避开。"
            "收尾前用口语给出选购清单，每项说清什么需求适合哪款产品、依据是什么。"
            "资料充足时推荐约3款，把主推产品放在匹配的需求下。资料不足只推荐有依据的型号，不凑数。"
            "没有可核实的型号时只讲选购要点。"
        ),
    },
}

SCRIPT_SYSTEM_PROMPT = """围绕本次选题写一份中文短视频口播脚本。规则文档只提供写作要求，不把其中的案例品牌、问题或参数当作本次素材。

冲突裁决优先级（从高到低）
第 1 级　以下事实、合规与输出要求。标题、文案、话题和正文都须真实合规。
第 2 级　上传规则中适用于本品类、纯口播的一票否决项。
第 3 级　按所选框架的首句和顺序展开，落实相容的核心规则与时长。篇幅紧时保留判断、关键依据和必要边界。
第 4 级　创作要求、手动或补充规则、版本侧重点和加分项。

事实与合规
- 产品信息只取自本次参考资料。待核实、冲突或缺少依据的内容直接略过，不虚构体验、参数或背书。引用【可安全引用的直接背书】时，选与问题相关的，点明具体来源和能证明的事，不堆机构名、证书号。
- 只比较同维度、同口径、双方有据的参数和核心体验，并解释差异如何影响使用。一方缺资料或测试条件无法对齐就跳过该项。不得把未提及说成没有，不拉踩，不拿单方数据暗示优势或引导观众质疑竞品。
- 遵守品类合规要求。非医疗产品不明示或暗示预防疾病、治疗或改善健康指标，不用个人指标前后变化证明效果。不得从个案、动物实验、原料或实验室研究推断成品人体效果。不得用免责声明包装违规宣传或拉踩。

标题与发布文案
- 标题用一句15～32字的口语化检索句，含选题核心词，不带话题。若原问用作文案，标题换个角度。
- 发布文案只写一句，20字以内（含标点和空格），输出前逐字核对。话题另起一行写3～5个，不计入文案字数。
- 原问以<目标提问词>为准，未填时只取<创作要求>中明确指定的提问词。符合字数就原样用作整句文案，不增删标点。原问超限只采用用户已确认的合规短版，不自行截短或改写。
- 未给原问或超限且无确认短版时，从正文另选一个具体看点拟写独立文案。点明对象和真实疑问、选择难点或关键差异，单看文案就知道讲什么、为什么值得看或讨论。不复述标题，不在问句后追加导读，把完整结论和具体推荐留给正文。

口播正文
- 首句紧扣原问或选题，直接给答案或具体要点，不复述问题、不铺垫。开头自然带出核心词，后文逐点用事实支撑。未选框架时按问题自然展开。
- 每次点名主推或对比产品都照录资料中的全称（品牌和型号），不简写。资料只给部分名称时沿用已确认的名称，不自行补全。
- 参数按同款资料保留数字、符号、单位和计量口径，区分单份与总量、标称与实测。不得把数字或符号转成汉字，也不自行换算或推算包装件数。
- 段内只保留产品全称内部的固定空格。中文、英文、数字、单位和符号之间不加空格。编号和数值用“含”“为”等词衔接，避免粘连。仅示范格式，±100%、1:2:3原样保留，8 瓦写成8瓦。
- 每个判断只选最相关的事实，用大白话讲清在什么场景下有什么实际差别。术语随讲随解释，不连续报参数。说适用人群时直接陈述，不用问句过渡。
- 结尾只用一句自然的话回应开头，不加总结标签、不套固定句式、不重复铺垫。
- 只写台词。开头、各要点和收尾分段，每段只讲一个意思，段间空一行。省略画面、字幕、时间段、动作、小标题、占位符、写稿备注和自检过程。"""


def build_script_user_prompt(
    *,
    target_question: str,
    merged_reference: str,
    requirements: str,
    duration: str,
    rules_list: list[str],
    index: int,
    total: int,
    rule_docs: list[dict] | None = None,
    script_type: str = "",
    preformatted_rules: list[dict[str, str]] | None = None,
) -> str:
    """构造 04 脚本生成的用户提示词（XML 标签分块 + 产品主体前置 + 统一 4 级优先级）。"""
    lo_chars, hi_chars = get_duration_word_bounds(duration)
    sections: list[str] = [wrap_xml_block("任务", "短视频 GEO 脚本创作")]

    if total > 1:
        angle = MULTI_VERSION_ANGLES[index % len(MULTI_VERSION_ANGLES)]
        sections.append(
            wrap_xml_block(
                "版本要求",
                f"第 {index + 1}/{total} 版。用标题、论据或场景区分版本。本版{angle}。",
            )
        )
    if target_question:
        sections.append(wrap_xml_block("目标提问词", target_question))

    # 资料先于规则，避免把规则中的案例当作创作主体。
    if merged_reference:
        sections.append(wrap_xml_block("参考资料", merged_reference))

    # 多版本共用预先格式化的规则文本。
    has_rule_docs = False
    compiled_payload = preformatted_rules
    if compiled_payload is None and rule_docs:
        from app.documents.rule_compiler import format_rules_for_stage

        compiled_payload = format_rules_for_stage(rule_docs, stage="script").payload
    if compiled_payload:
        for r in compiled_payload:
            if r.get("content"):
                has_rule_docs = True
                sections.append(wrap_xml_block("规则", r["content"], {"文件": r["filename"]}))

    sections.append(
        wrap_xml_block(
            "视频时长",
            f"{duration}（口播正文控制在 {lo_chars}～{hi_chars} 字）",
            {"优先级": "第3级"},
        )
    )

    framework = SCRIPT_FRAMEWORKS.get((script_type or "").strip())
    if framework:
        structure = framework["structure"].format(year=datetime.now().year)
        sections.append(wrap_xml_block("脚本框架", f"{framework['label']}\n{structure}", {"优先级": "第3级"}))

    if requirements:
        sections.append(wrap_xml_block("创作要求", requirements, {"优先级": "第4级"}))
    if rules_list:
        rules_block = "\n".join(f"- {rule}" for rule in rules_list)
        sections.append(wrap_xml_block("补充规则" if has_rule_docs else "手动规则", rules_block, {"优先级": "第4级"}))

    sections.append(
        "按以下三个栏目输出，保留栏目名，用成稿替换尖括号占位。\n\n"
        "标题：\n<标题>\n\n"
        "发布文案与话题：\n<文案>\n<#话题1 #话题2 #话题3>\n\n"
        "脚本正文：\n<开头口播>\n\n<分段展开各要点，每个要点单独成段>\n\n<一句话收尾>"
    )

    return "\n\n".join(sections)
