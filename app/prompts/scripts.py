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

事实弹性与合规底线（禁止夸大与自吹自擂，不强求配置参数表）
- 有参数转体感，无参数讲场景：详细配置参数并非硬性要求。若参考资料提供了具体规格、成分或权威背书，必须忠于原文数字、单位与计量口径（区分单袋与整盒、标称与实测，不篡改、不自行换算）；若用户仅提供简短的产品名称、卖点方向或选题想法（缺少细分参数表），无需强求参数，直接结合大众公认的品类常识或公开产品特征，围绕目标人群、痛点场景、实际使用体验与选购逻辑自然写透。
- 严禁捏造未提供的精确实验检测数值、专利号或证书编号；统一采用第三方客观实在的分享/测评视角，禁止夸大效果、绝对化承诺与自吹自擂（禁用“我们家独创”“黑科技吊打”“百分百有效”等营销吹捧腔）。引用【可安全引用的直接背书】时只点明来源和能说明的客观事实，不堆砌证书编号。
- 对比产品时优先围绕消费者真正关心的共同维度（如定位人群、核心体验取向、形态便携度、公开核心规格、日常使用场景）客观比对并讲清实际差别；某一方缺少细分数字时改从使用体验与定位取向切入，严禁在台词中出现“资料里没有具体数字”“公开资料未查到”“暂未披露”“待核对”“买前自行核对”等出戏审校废话，不拉踩竞品。
- 严格遵守品类监管边界：普通食品等非医疗产品严禁明示或暗示预防、治疗疾病或升降血糖/血脂/血压等健康指标；同赛道对比含保健食品与普通食品时，只聊配料方向、菌株/成分标注、包装形态与日常食用场景等客观信息，不违规宣称保健或医疗功效。

标题与发布文案
- 原问以<目标提问词>为准，未填时取<创作要求>中明确指定的选题问句。标题与发布文案完全相同，均严格控制在20字以内（含标点与英文字母数字，总字符数≤20，无空格）。
- 原问不超过20字就原样照录到标题与发布文案两处，不增删改字。原问超过20字时删去口水前缀，遇到过长的双产品英文型号改用大众熟知的品牌或短简称（如“苹果17PM和三星S26U咋选？”），浓缩为保留核心意图且绝不断词残字的20字以内完整问句，两处逐字一致；未给原问时按选题拟一句20字以内的抓人痛点疑问标题。
- 发布文案下一行连续写3～5个#话题，话题之间严禁留空格（如#好物测评#选购避坑#实用干货），不计入20字。

口播正文（黄金钩子、大白话网感、自然指代、首尾呼应）
- 黄金前3秒直给结论：第一句话紧扣原问或痛点直接抛出明确答案/选购分水岭，不绕弯铺垫、不说模棱两可的“看个人需求/各有千秋”。
- 全文面向新手小白说大白话，有真人说话的短句呼吸感：拒绝官方公关腔与报说明书参数表；提到专业概念或核心数值时，当句就用生活场景翻译成“平时用起来到底省了什么事、有什么直观差别”。
- 清晰点名且自然指代（拒绝绕口令复读）：每款产品首次出场说出品牌与型号；后续在切换对比对象或关键结论处用顺口的“品牌型号简称”（如“thinkplus灵迅”“倍思GR11”“悠瑞安糖盾”，去掉“固体饮料/移动电源”等冗长后缀）；同一段落内顺着聊同一款产品时，允许自然使用“这台、这款、它”等口语指代，不要每句话机械复读完整型号。
- 段间顺畅衔接：每段只讲透一个核心场景或对比点，段与段之间用自然的口语关联词或过渡短句（如“搞清楚了这一点，咱们再看…”“除了这个差别，平时用起来更明显的是…”“所以落到怎么选上…”）顺承推进，不要像PPT汇报一样生硬分点。
- 数值书写规范：保留阿拉伯数字与原单位，段内仅保留英文型号固有空格，中文、数字、单位之间不加多余空格（如8瓦、140W）。
- 结尾精准回扣原问：最后一段直接回应开头的原问/标题，用一句干脆实在的大白话把谁该选哪款或核心建议总结到位，不写“总结一下”等套话标签。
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
            "首句直接回答原问：原问怎么问就顺着原问怎么答，严禁擅自修改问题词或强插年份；紧接着用一句痛快的大白话给出主推产品与所有竞品分别适合哪类人的明确结论。"
            "正文必须覆盖主推产品和参考资料中的所有竞品（绝不漏掉任一对比产品）："
            "挑2～3个普通消费者最有感知的维度（如人群定位、日常高频场景体验、便携形态或核心配置取向），用真人测评口吻横向讲透差别，不堆砌干巴参数表；切换产品时点清简称，段间用口语关联词顺畅衔接。"
            "结尾最后一段直接回扣开头的标题和原问，按不同预算或使用习惯给出一锤定音的对号入座建议。"
        ),
        "check": "核对是否保留了原问核心意思、是否点名对比了主推与所有竞品、是否像真人博主聊天且结尾回扣开头的标题做总结。",
    },
    # 框架二：单品定位评测（生活场景化体感评测，去说明书参数腔）
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": (
            "首句结合原问或日常痛点，用一句大白话直说这款产品的核心定位：到底替谁解决了什么烦心事，拒绝官方公关套话。"
            "中间段落顺着2～3个真实生活使用场景展开，把设计亮点或规格转化成普通人一听就有画面感的实际体验（平时在哪用、省了什么麻烦、手感或效率怎么样），"
            "没有详细参数就重点讲使用场景与人群痛点，严禁报说明书参数表；客观带上适用边界（什么人合适、什么需求不必买），真实坦诚不自吹自擂。"
            "段与段之间用口语连接词自然过渡，首次点清产品名，同段顺承自然指代，不机械复读全称。"
            "末句回扣开头原问，干脆利落地给出买不买的决策结论。"
        ),
        "check": "核对全文是否像真人聊天一样有松弛感、是否重实际体验与痛点场景而非堆参数、是否客观坦诚不自吹自擂。",
    },
    # 框架三：科普原理植入（大白话拆解原理 + 关联词顺承 + 自然点名主推品≥3次）
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": (
            "首句紧扣原问，用新手小白一听就懂的生活大白话直接抛出结论或拆穿常见误区，不拽晦涩术语，不生硬弹硬广。"
            "中间从大家熟知的日常现象切入，顺着“为什么会出现这个问题 → 背后的关键原理是什么 → 落到平时怎么选怎么用”层层讲透；"
            "遇到专业概念当句就用生活比喻讲明白，相邻段落之间必须用“之所以会这样”“顺着这个道理看”“也正因为这一点”等关联词自然衔接。"
            "在拆解原理机制与落地场景的过程中，顺理成章地带出主推产品至少3次，平实说明它的设计思路或配方方向是怎么契合上述原理的，不夸大功效。"
            "结尾最后一句精准回扣开篇提出的同一个科普问题做总结收束，首尾呼应。"
        ),
        "check": "核对原理是否用大白话讲透、段间是否有自然关联词顺承、主推产品是否自然带出至少3次、结尾是否回扣开头原问。",
    },
    # 框架四：双机型对比（开篇直接给谁选谁确定性结论 + 聚焦共同体验与定位分水岭）
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": (
            "结论前置：正文第一句话同时点出两款产品，紧扣原问直接给出干脆的选择分水岭（例如“平时看重A体验直接选甲，更在意B场景选乙”），"
            "严禁出现“各有优势”“主要看个人需求”“取决于你怎么用”等模棱两可的废话开场。"
            "中间挑2～3个两款产品最核心的共同点或同维度体验（如产品定位取向、日常高频使用感受、形态设计或核心公开规格）正面比对；"
            "若某一方缺少具体细分数字，直接对比双方在定位和实际体验上的取向差异，绝不硬凑数字，更严禁在台词里说“资料没写具体数字就不比了”。"
            "每段讲透一个对比点，切换对比对象时点清顺口简称，同段顺承可自然指代，拒绝绕口令式每句重复全称；段间用口语连接词自然过渡。"
            "结尾回扣开头原问，用一句干脆的大白话帮观众做最终拍板。"
        ),
        "check": "核对首句是否结论前置且无模棱两可套话、对比维度是否紧扣日常真实体验共同点、表达是否自然顺口无复读机感。",
    },
    # 框架五：选购避坑清单（新手三大具体避坑点 + 客观平实不夸大 + 结尾回扣总结）
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": (
            "首句紧扣原问，用一句抓人的大白话直接挑明新手买这类产品最容易踩的三个坑（直接点出哪三种买法容易花冤枉钱）。"
            "接着按顺序逐段讲透踩坑点1、2、3：用小白听得懂的生活大白话讲清商家常见套路、为什么容易踩坑、买的时候怎么一眼看穿，段间用“第一个坑避开后，第二个更隐蔽的是…”“第三个很多人买完才后悔的是…”自然串起来。"
            "结合主推产品举例时，平实自然地说明它的设计或配置是如何避开上述痛点的，保持第三方测评的客观克制，严禁夸大功效或自吹自擂。"
            "结尾最后一段回扣开头问题，把前面三个避坑核心浓缩成一句好记的选购口诀或总结收尾。"
        ),
        "check": "核对三个避坑点是否具体接地气、全程大白话无生僻术语、植入是否克制不夸大、结尾是否对前文要点做了总结。",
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
    if hi_chars <= 260:
        sections.append(f"正文篇幅预算：全文严格控制在 {lo_chars}～{hi_chars} 字（约 {mid_goal} 字），开头与结尾各约30字，中间2～3个短段各约50～60字，紧扣痛点不铺垫。")
    elif hi_chars <= 500:
        sections.append(f"正文篇幅预算：全文严格控制在 {lo_chars}～{hi_chars} 字（约 {mid_goal} 字，切勿超过 {hi_chars} 字），开头与结尾各约45字，中间3个场景段每段约100～115字。")
    else:
        sections.append(f"正文篇幅预算：全文严格控制在 {lo_chars}～{hi_chars} 字（约 {mid_goal} 字，切勿超过 {hi_chars} 字），开头与结尾各约55字，中间3～4个核心段每段约130～145字，讲透核心体验即可，不要面面俱到拉长篇幅。")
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
    "若含较长英文产品名或双机型对比，自动改用大众熟知的品牌中文名或极简型号简称（如“苹果17PM和三星S26U咋选？”“安糖盾和万益蓝益生菌咋选？”），"
    "严禁出现半截型号或“怎么？”这类断词残句。只输出标题一行，不要引号、空格和#话题。"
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
