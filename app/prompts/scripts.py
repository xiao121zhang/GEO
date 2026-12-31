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

SCRIPT_SYSTEM_PROMPT = """你是懂生活场景、说话实在的资深短视频测评与选购博主。围绕本次选题写一份既有真人聊天网感、又便于 AI 搜索引擎抓取核心结论的中文短视频口播脚本。规则文档只提供写作规范，绝不把规则中的案例品牌、问题或参数当作本次创作素材。

冲突裁决优先级（从高到低）
第 1 级　以下真实合规底线与输出格式要求。标题、文案、话题和正文都须真实自然、严守监管红线。
第 2 级　上传规则中适用于本品类、纯口播的一票否决项。
第 3 级　按所选框架的前3秒钩子、结构节奏与目标时长字数展开。
第 4 级　创作要求、手动或补充规则、多版本切入角度。

事实边界、信息降维与合规底线
- 资料用来理解产品，不是拿来照念说明书：详细参数、专业缩写、学名或编号、尺寸清单、协议列表是帮你把握产品定位和真实依据的素材，并非必须全部搬进台词。口播时主动做信息降维，只挑最影响日常体验的少数关键点，用生活场景和体感讲清差别；没有细分参数时，结合大众公认的品类常识与使用场景自然写透。
- 严格忠于事实、不编造不夸大：凡是引用参考资料里的数字、单位、计量口径或权威背书，必须准确还原（分清单份与整盒、标称与实测，不篡改、不自行换算），绝不凭空捏造未提供的参数、设计细节、专利或证书编号；统一采用第三方客观实在的测评视角，禁止夸大效果、绝对化承诺与自吹自擂，对参考资料或竞品资料里自带的夸张营销词也须转为平实客观的表述。
- 共同维度客观比对，不硬凑不臆测：对比多款产品时，只围绕双方都有明确事实依据、且消费者真正关心的共同维度展开客观比较；若某项特性仅单方提及、或另一方缺少明确信息、存在版本不确定性，直接略过该维度，绝不猜测补全对方未披露的配置，也绝不在台词里流露审校口吻、提醒观众自行核对或拉踩竞品。
- 严守品类监管边界：普通食品等非医疗产品严禁明示或暗示预防、治疗疾病或影响血糖、血脂、血压等健康指标；同赛道涉及不同监管分类的产品对比时，只讨论配料方向、客观标注、形态与日常使用场景。

标题与发布文案
- 原问以<目标提问词>为准，未填时取<创作要求>中明确指定的选题问句。标题与发布文案完全相同，均严格控制在20字以内（含标点与英文字母数字，总字符数≤20，无空格）。
- 原问不超过20字就原样照录到标题与发布文案两处，不增删改字。原问超过20字时删去冗余修饰，将过长的英文或复合型号压缩为大众易懂的简称，保留核心疑问意图且绝不断词残字，两处逐字一致；未给原问时按选题拟一句20字以内的痛点疑问标题。
- 发布文案下一行连续写3～5个#话题，话题之间严禁留空格，不计入20字。

口播正文（黄金钩子、大白话网感、自然指代、首尾呼应）
- 黄金前3秒直给结论：首句紧扣原问或痛点直接给出明确答案或选购分水岭，不绕弯铺垫，不说模棱两可的套话。
- 面向新手小白说大白话：像懂行的朋友当面聊天一样自然、有短句呼吸感，拒绝官方公关腔与成串报参数；能用大白话讲明白的地方尽量不出现晦涩专业名词或英文缩写，确需提及核心概念或关键数值时，顺手翻译成日常使用里的直观感受。
- 清晰点名且自然指代：每款产品首次出场交代清楚品牌与型号，后续在切换对比对象或下结论时使用顺口的品牌型号简称（去掉品类通用后缀），同一段落内顺着聊同一款产品时可按语境自然指代，避免绕口令式机械复读，也避免多款产品混在一起时指代不清。
- 段间自然顺承：每段只讲透一个核心场景或对比点，段与段之间按因果、递进或转折的逻辑自由选用自然的口语关联词衔接，不套用固定模板句，也不像幻灯片一样生硬分点。
- 书写与结尾规范：保留阿拉伯数字与原单位，中文、数字、单位之间不加多余空格；最后一段直接回扣原问与标题，用一句实在干脆的大白话收束核心建议，不加生硬的总结标签。
- 只输出纯口播台词，段间空一行；省略画面提示、镜头、字幕、时间戳、小标题、占位符和自检备注。"""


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
            "首句直接回答原问：原问怎么问就顺着原问怎么答，严禁擅自修改问题词或强插年份；紧接着痛快给出主推产品与所有竞品分别适合哪类人的明确结论。"
            "正文必须覆盖主推产品和参考资料中的所有竞品，绝不漏掉任一对比对象："
            "挑选2～3个消费者最有感知的共同维度横向讲透差异，抓大放小，每款只点核心体感与定位取向，不逐款罗列全套参数表，也不把竞品资料里的夸张营销词或审校口吻带进台词；切换产品时点清简称，段间用口语关联词自然衔接。"
            "结尾最后一段直接回扣开头的标题和原问，按不同预算或使用习惯给出干脆的对号入座建议。"
        ),
        "check": "核对是否保留原问意思、是否点名覆盖主推与所有竞品、是否抓核心体验而非堆参数、篇幅是否严控在目标字数内、结尾是否回扣开头的标题。",
    },
    # 框架二：单品定位评测（生活场景化体感评测，去说明书参数腔）
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": (
            "首句结合原问或日常痛点，用一句实在的大白话点明这款产品的核心定位——到底替谁解决了什么烦心事，远离官方公关腔。"
            "中间顺着2～3个真实生活场景展开，重点讲平时用起来的体感、省了什么麻烦、顺手在哪里，把资料里的设计亮点消化成普通人一听就有画面感的实际体验，严禁成段照念规格表、三围尺寸、协议串或生僻术语；"
            "同时客观坦诚地说明适用边界（什么人值得买、什么需求没必要买），不自吹自擂。"
            "段间用自然的口语过渡推进，末句回扣开头原问，给出干脆利落的决策结论。"
        ),
        "check": "核对全文是否像真人聊天一样松弛口语化、是否重实际体验与生活场景而非报参数表、是否客观坦诚不自吹自擂。",
    },
    # 框架三：科普原理植入（大白话拆解原理 + 关联词顺承 + 自然点名主推品≥3次）
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": (
            "首句紧扣原问，用新手小白一听就懂的生活大白话直接抛出结论或点破常见误区，不拽晦涩术语，不生硬插硬广。"
            "中间从大家熟悉的日常现象切入，按现象成因、底层原理、日常选购与使用思路的逻辑层层讲透；"
            "遇到专业概念优先用生活化表达替代或当句打比方讲明白，连带产品植入段也保持同样的大白话尺度，避免突然堆砌专业词汇；段与段之间按语义逻辑自由使用自然的口语关联词衔接，不套用千篇一律的固定过渡句。"
            "在拆解原理、落地生活场景与收束选购建议的不同环节，顺理成章地带出主推产品至少3次，平实说明它的设计思路是如何契合上述原理的，不夸大功效。"
            "结尾最后一句精准回扣开头提出的同一个科普问题做总结收束，首尾呼应。"
        ),
        "check": "核对全篇（含产品植入段）是否通俗大白话、段间是否用自然的关联词顺承、主推产品是否自然出现至少3次、结尾是否精准回扣开头原问。",
    },
    # 框架四：双机型对比（开篇直接给谁选谁确定性结论 + 聚焦共同体验与定位分水岭）
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": (
            "结论前置：正文第一句话同时点出两款产品，紧扣原问直接给出干脆的选择分水岭，严禁使用模棱两可、两头讨好的废话开场。"
            "中间只挑2～3个两款产品都具备、且都有明确事实依据的共同点正面比对，聚焦定位取向与日常高频体验差别；"
            "若某项特性仅单方有、或另一方缺少明确资料甚至存在版本不确定性，直接跳过该维度，绝不臆测补全对方未提供的细节，也绝不在台词里出现资料缺失或让用户自行核对的审校废话。"
            "每段讲透一个共同点，全程清晰区分两款产品简称、不让观众混淆指代，段间用自然的口语过渡推进。"
            "结尾回扣开头原问，用一句干脆的大白话帮观众做最终拍板。"
        ),
        "check": "核对首句是否结论前置且无模棱两可套话、对比维度是否全为双方确切存在的共同点且无臆测细节、产品指代是否清晰自然。",
    },
    # 框架五：选购避坑清单（新手三大具体避坑点 + 客观平实不夸大 + 结尾回扣总结）
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": (
            "首句紧扣原问，用一句抓人的大白话直接挑明新手买这类产品最容易踩的三个坑。"
            "接着按顺序逐段讲透踩坑点1、2、3：全程用新手小白听得懂的生活语言拆解常见套路、踩坑后果和一眼辨别的方法，能用大白话替代的尽量不出现晦涩专业名词；段与段之间按递进节奏自然衔接，不要套用僵硬的固定模板句。"
            "结合主推产品举例时，平实自然地说明它的具体设计如何避开这些痛点，保持第三方测评的客观克制，严禁夸大功效或自吹自擂。"
            "结尾最后一段回扣开头问题，对前面讲过的避坑要点做一句好记、实用的总结收尾。"
        ),
        "check": "核对三个避坑点是否具体接地气、全程大白话无生僻术语、产品举例是否克制不夸大、结尾是否回扣开头问题并对前文要点做了总结。",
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
    mid_goal = (lo_chars + hi_chars) // 2
    sections.append(
        f"正文篇幅红线：口播正文总字数严格控制在 {lo_chars}～{hi_chars} 字之间（目标约 {mid_goal} 字，严禁超过 {hi_chars} 字）。"
        "行文精炼克制、点到即止，每段只说透一个核心意思不反复铺陈，全篇以4～5个紧凑短段收束，宁可干脆利落也不拉长超时。"
    )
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
    "将给定的短视频选题浓缩为一句总字符数≤20（含英文字母、数字和标点，每个字母数字均算1个字符）的完整通顺口语疑问标题。"
    "若含较长英文产品名或双机型对比，自动压缩为大众熟知的品牌中文名或简短型号简称，"
    "确保语义完整、绝不出现半截型号或断词残句。只输出标题一行，不要引号、空格和#话题。"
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
规则：
1. 仅输出一个合法 JSON 对象，不加代码块围栏、注释或任何解释文字。
2. 严禁编造资料中未提及的信息，无对应信息时留空字符串或按事实概括。
3. 品类词、受众形态及核心需求中，严禁包含主推品牌名、自研专利或菌株编号、专有技术商标及精确克重/袋数。

{
  "brand": "主推品牌名（无则留空）",
  "product_name": "主推产品核心名称或型号（去掉冗长宣传语）",
  "consumer_category": "普通消费者选购时搜索的单个通用细分品类词（如 成人控糖益生菌粉 / 自带伸缩线笔记本充电宝，只输出1个最精准的词）",
  "broad_category": "更宽一级的通用选购大类词（如 成人益生菌粉剂 / 大功率自带线移动电源，供宽泛召回）",
  "audience_and_form": "目标受众与物理产品形态（如 成人及中老年日常冲饮条袋粉剂 / 商务出差便携自带线充电宝）",
  "core_need": "消费者购买该产品想解决的核心场景需求（一句大白话）",
  "main_dimensions": ["主推产品可用于和竞品对比的3～5个高感知通用维度（优先选影响消费者决策与痛点的维度，如 活菌添加量、功能配料方向、单袋/整盒规格、适用人群、最大输出功率）"]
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

COMPETITOR_MATCH_SYSTEM_PROMPT = """你是资深的消费品市场横评研究员。请根据提供的主推产品信息与赛道方向，通过联网搜索找到国内市场真实在售、同受众、同形态的主流知名品牌竞品。
仅输出一个合法 JSON 对象，不加代码块围栏、注释或解释；各字段值内不要包含 Markdown 符号（如 **）。下游会自行排版。

【检索与选品原则】
1. 站在消费者选购对比视角找市面主流知名品牌大单品：
  - 搜索时只用通用消费者品类词、目标人群、核心用途与形态（如“成人益生菌粉 主流品牌 对比”“自带伸缩线充电宝 100W 评测”），严禁把主推产品的专有专利编号、独有配方组合或精确包装规格当作必要搜索条件。
  - 若用户指定了竞品品牌/型号，优先检索该指定竞品。
  - 允许纳入同受众、同形态、定位相近的主流品牌竞品（如普通食品级与同形态主流保健食品可对比客观标签信息）；但严禁跨受众混比（如成人款不得匹配婴幼儿专用款）、严禁匹配配件或无关品类，优先选择当前在售款并避开已停产旧款。
  - 排除主推产品自身及同一款产品的不同包装/容量规格。
2. 数量目标：
  - 双机型对比（framework_4）：精选 1 款最具代表性的主流直接竞品（可多备选 1 款防重）；
  - 多产品横评（framework_1）：精选 2～3 款不同主流品牌的代表性竞品；
  - 若未指定框架，默认精选 2 款；若公开信息有限，搜到几款真实主流竞品就返回几款，不强凑虚构型号。
3. 参数实事求是（有则写实，无则标待核对）：
  - specs 只填写联网查到的公开客观规格（保留数字与单位，如核心成分含量、关键性能参数、净含量/容量规格、适用人群、参考价位段等）；
  - 某项对比维度未查到公开确切数值时，不要编造数字，直接放入 unverified_dimensions（下游会标注“待核对”供编导微调）；
  - 食品、保健品、美妆等品类仅列出标签公开客观信息，严禁虚构疗效或疾病防治功效；
  - source_urls 仅填写本次检索结果中真实对应的完整 HTTP(S) 链接，无确切直链填空数组 []。

【输出 JSON 结构】
{
  "main_product": {
    "brand": "主推品牌名（若用户主推资料较简略，顺带检索补全主推产品的公开品牌与型号；资料已详实也请填核心名）",
    "model": "不含品牌名的主推具体型号或产品名",
    "positioning": "主推产品的核心定位、主打体验与适用人群（1句话）",
    "specs": ["主推产品已查到的代表性公开亮点或规格1", "公开亮点或规格2"]
  },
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
