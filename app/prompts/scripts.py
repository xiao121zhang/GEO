"""【模块 3：脚本生成】全量提示词、五类专项框架与 User Prompt 组装单文件。

包含子功能：
1. 时长口播字数预算、多版本切入角度与通用口播创作规范（DURATION_WORD_BOUNDS / SCRIPT_SYSTEM_PROMPT）
2. 五大类专项脚本框架配置表与写稿 User Prompt 组装（SCRIPT_FRAMEWORKS / build_script_user_prompt）
3. 成稿按需返修与 >20 字标题轻量浓缩提示词（HEADLINE_SHRINK_SYSTEM_PROMPT / build_script_revision_user_prompt）
4. AI 竞品匹配 Step 1 —— 主推资料通用消费者赛道锚点提炼（COMPETITOR_ANCHOR_SYSTEM_PROMPT / build_competitor_anchor_user_prompt）
5. AI 竞品匹配 Step 2 —— 市面主流在售竞品联网检索（COMPETITOR_MATCH_SYSTEM_PROMPT / build_competitor_match_user_prompt）

调用入口：`app/scripts/generator.py`
"""

from __future__ import annotations

import re

from app.core.prompt_text import escape_xml_tag, wrap_xml_block

# =====================================================================
# 【子功能 1：时长字数上下限、多版本差异化角度 & 通用口播创作 System Prompt】
# 调用位置：app/scripts/generator.py -> _generate_one()
# 作用：定义所有短视频脚本共通的 4 级冲突裁决优先级、事实与广告合规底线、≤20 字标题与文案一致规范、大白话口播要求。
# =====================================================================

DURATION_WORD_BOUNDS: dict[str, tuple[int, int]] = {
    "60秒": (180, 240),
    "90秒": (280, 360),
    "120秒": (380, 480),
    "180秒": (540, 720),
}


def get_duration_word_bounds(duration: str) -> tuple[int, int]:
    """提示词与程序校验共用的口播正文字数上下限 `(min_chars, max_chars)`。"""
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


MULTI_VERSION_ANGLES = (
    "从新手最容易纠结或误解的地方切入",
    "用一个最直观的核心事实讲清实际体验差别",
    "从目标人群的典型日常生活场景展开",
)

SCRIPT_SYSTEM_PROMPT = """围绕本次选题写一份中文短视频口播脚本。规则文档只提供写作规范，绝不把规则中的案例品牌、问题或参数当作本次创作素材。

冲突裁决优先级（从高到低）
第 1 级　以下事实、合规与输出格式要求。标题、文案、话题和正文都须真实合规。
第 2 级　上传规则中适用于本品类、纯口播的一票否决项。
第 3 级　按所选框架的首句、结构顺序与目标时长字数展开。
第 4 级　创作要求、手动或补充规则、多版本切入角度。

事实与合规（严禁夸大与自吹自擂）
- 产品信息只取自本次参考资料；标有“待核对/待核实”、存在冲突或缺少依据的细分数字直接略过，不虚构体验、参数或背书。
- 统一采用第三方客观实在的分享/测评视角，禁止夸大效果、绝对化承诺与自吹自擂（禁用“我们家独创”“黑科技吊打”“百分百有效”等营销吹捧腔）。引用【可安全引用的直接背书】时点明来源和能说明的具体事实，不堆砌证书编号。
- 对比产品时只找双方都有依据的共同点或同维度特征进行客观比对（如产品定位、适用人群、核心规格、包装形态、使用便利度），解释差异对日常使用的实际影响；一方未披露或明显不存在的点直接跳过，绝不硬凑对比，不得把未提及写成“没有”，不拉踩竞品。
- 严格遵守品类监管边界：普通食品等非医疗产品严禁明示或暗示预防、治疗疾病或改善血糖/血脂/血压等健康指标，不用个人指标升降证明效果；同赛道对比含保健食品与普通食品时，只对比配料、菌株/成分标注、净含量、包装与适用场景等公开客观标签，不违规宣称保健或医疗功效。

标题与发布文案
- 原问以<目标提问词>为准，未填时取<创作要求>中明确指定的选题问句。标题与发布文案完全相同，均严格控制在20字以内（含标点，无空格）。
- 原问不超过20字就原样照录到标题与发布文案两处，不增删改字。原问超过20字时删去口水前缀和修饰词，浓缩为一句保留原问核心意图与对象的20字以内短问句，两处保持逐字一致；正文仍完整回答原问。未给原问时按选题拟一句20字以内的口语疑问标题。
- 发布文案下一行连续写3～5个#话题，话题之间严禁留空格（如#好物测评#选购避坑#实用干货），不计入20字。

口播正文（大白话、自然衔接、明确点名、首尾呼应）
- 首句开门见山：第一句话紧扣原问或标题直接给明确答案/结论，不改写问题方向、不绕弯铺垫、不说模棱两可的“看个人需求/各有千秋”。
- 全文面向新手小白说大白话，去官方说明书感，不报参数表：尽量少用生僻专业名词；必须提到专业概念或核心数值时，当句就用生活大白话解释清楚“落到日常使用里到底省了什么事、有什么实际差别”，绝不连续堆砌干巴参数。
- 消灭模糊代词，顺口点名产品：每款产品首次出场说出品牌与产品型号名称；后续复现一律用简练顺口的“品牌+核心型号简称”（如用“thinkplus灵迅”“倍思GR11”“悠瑞安糖盾”，不要把容量、瓦数或“固体饮料/移动电源”等冗长后缀连着名字反复背诵），把“它、这款、前者、后者、第一款”替换成顺口的品牌型号简称，切换对比对象时必带名字。
- 严禁把审校备注念进台词：对于未提供或待核对的参数直接跳过不提，台词里绝对不能出现“公开资料未查到”“资料未明确”“暂未披露”“买前自行核对”等出戏表述。
- 段间顺畅衔接：每段只讲一个核心意思，段与段之间必须用自然的口语关联词或承接短句（如“搞清楚了这一点，咱们再看…”“除了这个区别，更关键的是…”“另外还得提醒一句…”“所以落到平时怎么选上…”）顺着上文意思自然过渡，不要像PPT分点汇报一样生硬切段。
- 必须引用的数值保留资料原有数字、符号、单位与计量口径（区分单袋与整盒、标称与实测），不把阿拉伯数字转成汉字，不自行换算推算；段内仅保留产品型号固有空格，中文、数字、单位之间不加多余空格（如8瓦、140W）。
- 结尾精准回扣原问：最后一段必须直接回应开头的原问/标题，用一句通俗实在的话对前文核心结论做总结收尾，首尾呼应，不跑题、不写“总结一下”等套话标签。
- 只输出纯口播台词，段间空一行；省略画面提示、镜头、字幕、时间戳、小标题、占位符和写稿自检备注。"""


# =====================================================================
# 【子功能 2：五大类专项脚本框架配置表 & 脚本创作 User Prompt 组装】
# 调用位置：app/scripts/generator.py -> _generate_one() -> build_script_user_prompt()
# 说明：框架一（多品横评）、框架二（单品评测）、框架三（科普原理）、框架四（双机对比）、框架五（选购避坑）集中在此统一管理。
# =====================================================================

SCRIPT_FRAMEWORKS: dict[str, dict[str, str]] = {
    # 框架一：多产品横评对比（主推产品 + 2~3 款同赛道竞品并列对比）
    "framework_1": {
        "label": "框架1：横评推荐型",
        "structure": (
            "首句直接回答原问：原问怎么问就顺着原问怎么答，严禁擅自修改问题词或把具体疑问硬套成别的选题，不强插年份。"
            "紧接着在开篇直接给出主推产品与各款对比竞品分别适合哪类人的清晰结论。"
            "正文必须逐一明确点名主推产品和参考资料中的所有竞品（绝不能只讲主推产品而漏掉其他竞品名字）："
            "围绕原问挑选各款都具备的共同维度（如定位人群、核心公开规格、形态便携度、日常使用场景），用大白话并列讲清差别和选择依据，段间用口语关联词顺畅衔接，全程紧扣原问不跑题。"
            "结尾最后一段直接回扣开头的标题和原问，用一句大白话把不同需求分别选哪款产品总结清楚。"
        ),
        "check": "核对是否保留了原问核心意思未篡改、是否明确点名了主推产品与每一款对比竞品、是否全程紧扣原问不跑题、结尾是否回扣标题做总结。",
    },
    # 框架二：单品定位评测（生活场景化体感评测，去说明书参数腔）
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": (
            "首句结合原问用大白话直说这款产品的核心定位：到底适合谁、能解决日常什么具体麻烦，拒绝官方公关套话。"
            "中间段落顺着真实生活使用场景展开，把资料里的规格或设计翻译成普通人听得懂的实际体验（比如平时怎么用、省了什么事、在什么环境下好使），"
            "严禁罗列说明书参数表或生硬堆砌术语；客观说明适用边界或注意事项，不虚构未记载的个人亲测数据，不自吹自擂。"
            "段与段之间用口语连接词自然串起来，全程用具体产品名称代替“它/这款”。"
            "末句回扣开头原问，干脆利落地总结什么需求的人值得入手、什么情况不必选。"
        ),
        "check": "核对全文是否像真人聊天一样口语化、是否把冰冷参数转化成了生活场景体感、是否去掉了官方宣传腔且未虚构亲测体验。",
    },
    # 框架三：科普原理植入（大白话拆解原理 + 关联词顺承 + 自然点名主推品≥3次）
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": (
            "首句紧扣原问，用新手小白一听就懂的生活大白话直接给出结论或解释核心原理，不绕专业术语，不先弹硬广。"
            "中间从普通人熟悉的日常现象切入，把“为什么会这样 → 关键作用原理是什么 → 落到平时怎么用”顺着讲透；"
            "专业词汇尽量少用，必须提到时当句就用生活比喻讲明白。相邻段落之间必须用“之所以会这样”“顺着这个道理看”“也正因为这一点”等关联词或过渡短句自然衔接，拒绝生硬分段。"
            "在解释原理机制和落地使用场景的不同段落中，结合资料事实自然点名主推产品至少3次（不要只提一次名字，也不要用“它”代替产品名），客观说明产品设计如何契合该原理，不夸大功效。"
            "结尾最后一句必须精准回扣开篇提出的同一个科普问题做总结收束，确保首尾问题严格对应、不答非所问。"
        ),
        "check": "核对是否做到了新手小白一听就懂的大白话、段与段之间是否有自然关联词衔接、全文具体产品名是否自然出现了至少3次、结尾是否准确回扣了开头的科普原问。",
    },
    # 框架四：双机型对比（开篇直接给谁选谁确定性结论 + 仅比双方共同点）
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": (
            "结论前置：正文第一句话必须同时点名两款产品的名称，紧扣原问直接给出明确选购结论（例如“看重A场景直接选产品甲，平时更需要B体验选产品乙”），"
            "严禁出现“各有优势”“主要看个人需求”“取决于你怎么用”等模棱两可的废话开场。"
            "中间只挑选两款产品资料中都存在、同维度的共同点进行客观比对（如核心公开规格、定位与适用人群、形态设计、日常使用便利度）；"
            "某一方明显不存在或未公开的细分项直接跳过，绝不硬凑在一块强行对比，更不得把未提及说成没有。"
            "每段围绕一个共同对比点，用大白话讲清两款在实际使用中的具体差别，段间用口语连接词自然过渡；全程把“它、前者、后者、这一款”等代词全部替换成两款产品的具体名称。"
            "结尾回扣开头原问，用一句干脆的大白话总结两款产品的核心选择分水岭。"
        ),
        "check": "核对首句是否直接给出两款明确结论且无模棱两可表述、全文代词是否已替换为具体产品名、对比项是否均为两款都存在的共同维度。",
    },
    # 框架五：选购避坑清单（新手三大具体避坑点 + 客观平实不夸大 + 结尾回扣总结）
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": (
            "首句紧扣原问，用大白话直接点明新手选购时最容易踩的三个具体坑（直接说清哪三种选法容易吃亏，不只报数量）。"
            "接着按首句顺序逐段讲清踩坑点1、2、3：用小白也能听懂的日常大白话解释为什么会踩坑、平时买的时候怎么一眼避开，尽量不出现生僻专业名词，段间用“第一个坑说完，第二个更常见的是…”“第三个容易忽略的是…”自然衔接。"
            "涉及主推产品举例时，只基于资料已核实的客观设计或规格平实说明它是怎么解决对应痛点的，保持客观中立，严禁夸大功效或自吹自擂，用具体产品名称代替模糊代词。"
            "结尾最后一段必须回扣开头提出的问题，对前面讲的三个避坑核心要点做一句清晰实在的总结收尾。"
        ),
        "check": "核对是否全程大白话无生僻术语、是否客观实在无夸大功效和自吹自擂、结尾是否回扣开头问题并对前文三个避坑要点做了总结。",
    },
}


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
    """组装 04 脚本生成的 User Prompt（资料前置 + 四级优先级 + 首尾扣题锚点）。"""
    lo_chars, hi_chars = get_duration_word_bounds(duration)
    sections = [wrap_xml_block("任务", "短视频 GEO 脚本创作")]
    if total > 1:
        angle = MULTI_VERSION_ANGLES[index % len(MULTI_VERSION_ANGLES)]
        sections.append(wrap_xml_block(
            "版本要求", f"第 {index + 1}/{total} 版。用不同论据切入点或生活场景区分版本。本版{angle}。",
        ))
    if target_question:
        sections.append(wrap_xml_block("目标提问词", target_question))

    # 资料先于规则，避免把规则中的案例当作创作主体。
    if merged_reference:
        sections.append(wrap_xml_block("参考资料", merged_reference))

    compiled_payload = preformatted_rules
    if compiled_payload is None and rule_docs:
        from app.documents.rule_compiler import format_rules_for_stage

        compiled_payload = format_rules_for_stage(rule_docs, stage="script").payload
    has_rule_docs = False
    for rule in compiled_payload or []:
        if rule.get("content"):
            has_rule_docs = True
            sections.append(wrap_xml_block("规则", rule["content"], {"文件": rule["filename"]}))

    sections.append(wrap_xml_block(
        "视频时长", f"{duration}（口播正文控制在 {lo_chars}～{hi_chars} 字）", {"优先级": "第3级"},
    ))
    framework = SCRIPT_FRAMEWORKS.get((script_type or "").strip())
    if framework:
        sections.append(wrap_xml_block(
            "脚本框架", f"{framework['label']}\n{framework['structure']}", {"优先级": "第3级"},
        ))
    if requirements:
        sections.append(wrap_xml_block("创作要求", requirements, {"优先级": "第4级"}))
    if rules_list:
        rules_block = "\n".join(f"- {rule}" for rule in rules_list)
        sections.append(wrap_xml_block("补充规则" if has_rule_docs else "手动规则", rules_block, {"优先级": "第4级"}))

    if target_question.strip():
        sections.append(
            f"首尾扣题锚点：全文紧紧围绕「{target_question.strip()}」展开，不跑题；"
            "正文第一句话直接回答该问题，最后一段直接回扣该问题做总结。"
        )
    if duration == "60秒":
        sections.append("正文篇幅预算：开头与结尾各约30字，中间2～3个核心段落各约50～60字，紧扣问题不铺垫。")
    sections.append(
        "按以下三个栏目输出，保留栏目名，用成稿替换尖括号占位（标题控制在20字以内，发布文案与标题逐字一致，话题间无空格）。\n\n"
        "标题：\n<20字以内口语标题>\n\n"
        "发布文案与话题：\n<标题原文>\n<#话题1#话题2#话题3>\n\n"
        "脚本正文：\n<第一句直接回答原问/给出明确结论>\n\n<用自然口语关联词衔接各段，大白话讲透场景与依据，用具体产品名替代代词>\n\n<回扣开头原问与标题，一句话总结核心建议>"
    )
    focus = framework.get("check") if framework else None
    if focus:
        sections.append("交稿前自检（不要输出检查过程）：" + focus)
    return "\n\n".join(sections)


# =====================================================================
# 【子功能 3：超 20 字标题轻量浓缩提示词 & 初稿缺漏按需返修提示词】
# 调用位置：app/scripts/generator.py -> _generate_one()
# 作用：当原问与模型标题均 >20 字时做 1 秒轻量缩句；仅在初稿缺栏目、漏对比产品或字数严重超界时触发单次返修。
# =====================================================================

HEADLINE_SHRINK_SYSTEM_PROMPT = (
    "将用户给出的短视频选题浓缩成一句不超过20字（含标点）的通顺口语问句或短句，"
    "保留核心产品与问题原意，只输出标题本身一行，不要引号和#话题。"
)


def build_script_revision_user_prompt(revision_reason: str) -> str:
    """组装初稿缺漏时的单次返修 User Prompt。"""
    return (
        f"{revision_reason} 请严格按三栏格式（标题、发布文案与话题、脚本正文）重写完整口播成稿，"
        "开头直接回答原问，结尾回扣原问，不输出解释。"
    )


# =====================================================================
# 【子功能 4：AI 自动匹配竞品 Step 1 —— 通用消费者赛道锚点提炼（离线去污染）】
# 调用位置：app/scripts/generator.py -> _extract_competitor_anchor_async()
# 作用：从长篇主推产品资料中剥离自研专利菌株号/独有复配词，提取干净的消费者选购品类词与对比维度 JSON。
# =====================================================================

COMPETITOR_ANCHOR_SYSTEM_PROMPT = """你是消费品赛道分析专家。请从用户提供的主推产品资料中提炼一份简短纯净的《竞品检索锚点》JSON，供下游联网搜索市面主流竞品使用。
仅输出一个合法 JSON 对象，不加代码块围栏或解释：
{
  "brand": "主推品牌名（无则留空）",
  "product_name": "主推产品核心名称或型号（去掉冗长宣传语）",
  "consumer_category": "普通消费者在选购时搜索的通用细分品类词（如 成人控糖益生菌粉 / 中老年益生菌粉 / 自带伸缩线笔记本充电宝，严禁包含主推品牌名、自研专利菌株编号、专有技术商标或精确克重袋数）",
  "broad_category": "更宽一级的通用选购大类词（如 成人益生菌粉剂 / 大功率自带线移动电源，供宽泛召回）",
  "audience_and_form": "目标受众与物理产品形态（如 成人及中老年日常冲饮条袋粉剂 / 商务出差便携自带线充电宝）",
  "core_need": "消费者购买该产品想解决的核心场景需求（一句大白话）",
  "main_dimensions": ["主推产品可用于和竞品对比的3～5个通用维度（如 活菌添加量、功能配料方向、单袋/整盒规格、适用人群、最大输出功率 等）"]
}"""


def build_competitor_anchor_user_prompt(
    reference_text: str,
    target_question: str = "",
    requirements: str = "",
) -> str:
    """组装竞品赛道锚点提炼的 User Prompt。"""
    parts = [f"【主推产品资料】\n{(reference_text or '').strip()[:8000]}"]
    if target_question.strip():
        parts.append(f"【目标提问词】\n{target_question.strip()}")
    if requirements.strip():
        parts.append(f"【创作要求】\n{requirements.strip()}")
    return "\n\n".join(parts)


# =====================================================================
# 【子功能 5：AI 自动匹配竞品 Step 2 —— 市面主流在售竞品联网检索】
# 调用位置：app/scripts/generator.py -> match_competitors_async()
# 作用：由主模型基于无偏赛道锚点联网检索同人群、同形态主流品牌在售竞品，实事求是输出公开规格与待核对维度。
# =====================================================================

COMPETITOR_MATCH_SYSTEM_PROMPT = """你是资深的消费品市场横评研究员。请根据提供的主推产品信息与赛道方向，通过联网搜索找到国内市场**真实在售、同受众、同形态的主流知名品牌竞品**，仅输出一个 JSON 对象，不加围栏、解释或 Markdown。下游会自行排版为“1. **品牌 型号**”。

【检索与选品原则】
1. 站在消费者选购对比视角找**市面主流知名品牌大单品**：
   - 搜索时**只用通用消费者品类词、目标人群、核心用途与形态**（例如搜“成人益生菌粉 哪个牌子好 主流品牌 对比”“中老年控糖益生菌 品牌”或“自带伸缩线充电宝 100W以上 对比”），**严禁把主推产品的专有专利菌株号、独有配方组合或精确包装克重当作必要搜索条件**！
   - 若用户指定了竞品品牌/型号，优先检索该指定竞品。
   - **允许纳入同受众、同形态的市面主流品牌竞品**（例如普通食品级成人益生菌粉可与同为成人粉剂的主流保健食品/蓝帽子益生菌大单品同台对比客观标签信息；但严禁跨受众混比，如成人产品不得匹配婴幼儿专用产品，不得匹配配件或无关品类）。
   - 排除主推产品自身及同一款产品的不同包装规格。
2. 数量目标：
   - 双机型对比（framework_4）：精选 **1 款** 最具代表性的主流直接竞品（可多备选 1 款防重）；
   - 多产品横评（framework_1）：精选 **2～3 款** 不同主流品牌的代表性竞品。
   - 若搜索到的公开信息有限，搜到几款真实主流竞品就返回几款，不强凑虚构型号。
3. 参数实事求是（有则写实，无则标待核对）：
   - `specs` 只填写联网查到的公开客观规格（保留数字与单位，如活菌量、主要配料特点、净含量规格、功率容量、参考价位段等）；
   - 某项对比维度未查到公开确切数值时，不要编造数字，直接放入 `unverified_dimensions`（下游会标注“待核对”供编导微调）；
   - 益生菌等食品仅列出标签公开客观信息（菌株种数/标示活菌量/配料特点/净含量/适用人群），严禁虚构疗效或疾病防治功效；
   - `source_urls` 仅填写本次检索结果中真实对应的完整 HTTP(S) 链接，无确切直链填空数组 `[]`。

【输出 JSON 结构】
{
  "competitors": [
    {
      "brand": "竞品品牌名",
      "model": "不含品牌名的具体产品名称或型号（去掉冗长电商促销词）",
      "category": "产品细分品类",
      "relation": "substitute",
      "positioning": "产品定位、核心卖点方向与适用人群差异",
      "specs": ["已查到的公开客观规格1（含数值/单位或明确特征）", "已查到的公开客观规格2"],
      "common_dimensions": ["与主推产品可横向对比的共同维度名1", "共同维度名2"],
      "unverified_dimensions": ["暂未查到确切公开数值、需编导核对的维度（无则空数组）"],
      "source_urls": ["检索结果中的真实URL，无则空数组"]
    }
  ]
}"""


def build_competitor_match_user_prompt(
    *,
    reference_text: str = "",
    script_type: str = "framework_1",
    target_question: str = "",
    requirements: str = "",
    competitor_hint: str = "",
    anchor: dict | None = None,
    broaden: bool = False,
) -> str:
    """组装 AI 联网匹配竞品资料的 User Prompt（优先使用无偏赛道锚点，支持宽泛大类词二次召回）。"""
    is_dual = (script_type or "").strip() == "framework_4"
    mode_desc = (
        "框架4：双机型对比类（请匹配 1 款国内市面主流在售的同赛道直接竞品）"
        if is_dual
        else "框架1：多产品横评对比（请匹配 2～3 款国内市面不同主流品牌的同赛道在售竞品）"
    )
    sections = [wrap_xml_block("对比模式", mode_desc)]

    if anchor and (anchor.get("consumer_category") or anchor.get("broad_category")):
        cat = anchor.get("broad_category") or anchor.get("consumer_category") if broaden else anchor.get("consumer_category")
        broad_cat = anchor.get("broad_category") or ""
        dims = "、".join(anchor.get("main_dimensions") or [])
        anchor_lines = [
            f"主推品牌（需排除）：{anchor.get('brand') or '见资料'}",
            f"主推产品（需排除）：{anchor.get('product_name') or '见资料'}",
            f"建议优先搜索的消费者品类赛道：{cat}",
        ]
        if broad_cat and broad_cat != cat:
            anchor_lines.append(f"宽泛同赛道大类词：{broad_cat}")
        if anchor.get("audience_and_form"):
            anchor_lines.append(f"目标人群与产品形态：{anchor['audience_and_form']}")
        if anchor.get("core_need"):
            anchor_lines.append(f"消费者核心需求：{anchor['core_need']}")
        if dims:
            anchor_lines.append(f"建议优先关注的对比维度：{dims}")
        if broaden:
            anchor_lines.append("检索提示：请直接按宽泛同赛道大类词搜索国内知名度最高的头部品牌在售单品，已查到的规格写实，未查到的维度放入 unverified_dimensions。")
        sections.append(wrap_xml_block("主推产品赛道锚点", "\n".join(anchor_lines)))
        if reference_text.strip():
            sections.append(wrap_xml_block("主推产品基础摘要（仅供排除自身与对齐维度，勿用专有配方词作搜索条件）", reference_text.strip()[:900]))
    else:
        sections.append(wrap_xml_block("主推产品参考资料", (reference_text or "").strip()[:4000]))

    if target_question.strip():
        sections.append(wrap_xml_block("目标提问词", target_question.strip()))
    if requirements.strip():
        sections.append(wrap_xml_block("创作要求与选题", requirements.strip()))
    if competitor_hint.strip():
        sections.append(wrap_xml_block("指定竞品或对比方向", competitor_hint.strip()))
    sections.append("请仅返回包含 competitors 数组的 JSON 对象。")
    return "\n\n".join(sections)


__all__ = [
    "COMPETITOR_ANCHOR_SYSTEM_PROMPT",
    "COMPETITOR_MATCH_SYSTEM_PROMPT",
    "DURATION_WORD_BOUNDS",
    "HEADLINE_SHRINK_SYSTEM_PROMPT",
    "MULTI_VERSION_ANGLES",
    "SCRIPT_FRAMEWORKS",
    "SCRIPT_SYSTEM_PROMPT",
    "build_competitor_anchor_user_prompt",
    "build_competitor_match_user_prompt",
    "build_script_revision_user_prompt",
    "build_script_user_prompt",
    "escape_xml_tag",
    "get_duration_word_bounds",
    "wrap_xml_block",
]
