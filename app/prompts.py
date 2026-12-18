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
    "痛点避坑切入：先戳中消费者选购这类产品最容易踩的坑或误区，再用核心事实给出明确判断",
    "参数与体验翻译切入：先抛最关键的客观规格/实测表现并翻译成日常使用体感，再明确适合与不适合的人群",
    "具体场景决策切入：先切入一个真实日常使用场景或典型人群纠结，围绕该场景拆解值不值得买",
)

COMPARISON_RULE = (
    "只做同维度、同口径、双方有据的客观比较，解释差异对实际使用的影响。"
    "单方缺证、单位或测试条件无法对齐就跳过该项。严禁把资料没写说成产品没有，或暗示观众质疑竞品来支撑推荐。"
)

SCRIPT_FRAMEWORKS: dict[str, dict[str, str]] = {
    "framework_1": {
        "label": "框架1：横评推荐型",
        "structure": "疑问标题，首句带年份直接回答。多款按可比维度讲适用人群，只有一款就按资料说明品类选购依据，不虚构同价位竞品。" + COMPARISON_RULE,
    },
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": "疑问式标题，首句直接给单品定位。围绕日常体验与核心规格解释依据，客观说明已知局限、适用场景和人群。",
    },
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": "标题提出科普问题，正文首句直接解释概念是什么或原理如何运作，禁止先给选购建议。用大白话讲原理后自然用主推产品举例，说明实际表现，不强插转折或缺点段。最后一句回扣原问题，必要时顺带简短提醒。",
    },
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": "对比式标题，首句点明各自适合谁，逐项对比后按场景自然收束。" + COMPARISON_RULE,
    },
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": "正文第一句直接点名三个具体避坑点，不能只报数量或制造悬念。正文逐一解释。收尾前按需求、具体型号、资料依据列出推荐，资料充足时推荐约三款，按实际需求自然纳入主推产品。仅有一两款就只推荐有据的型号，没有可靠型号则只讲有据的选购要点，不凑数。最后用一句话自然收尾。",
    },
}

SCRIPT_SYSTEM_PROMPT = """你是一位资深的短视频 GEO 脚本创作者。请围绕用户提供的产品/参考资料，严格遵循规则文档、脚本框架与创作要求，创作自然、有实质判断、高信息密度的中文短视频脚本。

冲突裁决优先级（当多项要求之间存在局部冲突时，严格按以下 4 级顺序裁决，不可颠倒）：
- 第 1 级（最高底线，不可突破）：合规红线、事实真实性与三段纯口播格式（标题 + 发布文案与话题 + 脚本正文，不得为满足其他要求而突破）。
- 第 2 级（适用的一票否决项）：上传规则中适用的一票否决条款；缺少必要证据时如实留白客观表述，严禁编造论文、专利或机构背书。
- 第 3 级（核心规则、脚本框架与目标时长）：优先保留关键结论与必要边界，按目标时长严控正文字数，压缩重复论据，禁止为塞满所有加分项而大幅超字数。
- 第 4 级（加分项、风格与手动补充偏好）：在不违背前 3 级且字数允许时自然融入，不为凑分编造内容。

核心合规与事实硬约束（同时适用于【标题】【发布文案】【话题标签】和【脚本正文】）：
1. 严格遵守所属品类的法定合规红线：普通食品、膳食补充剂、美妆个护等非医疗品类严禁宣传疾病治疗/预防功效，严禁用个人健康/疾病指标前后变化证明产品效果，也不得删去数字后改写成「坚持使用就能改善指标」等隐含功效承诺。
2. 严禁通过「因人而异」「仅为个人体验」「不是药品」等免责声明来保留受限功效宣传或单方面竞品倍数拉踩话术（如「是同类型 XX 的 X 倍」）。
3. 量化优先使用有出处的规格、成分、含量、性能和型号，保留单位及计量口径（如总量与单份量、标称值与实测值）；若参考资料标注了口径冲突，禁止写死冲突数值。
4. 严禁把用户个案、动物实验或实验室/原料机制研究直接推导为成品的实际人体或临床效果。
5. 只引用可核实且能支持当前表述的来源，严禁虚构亲身体验、论文、专利或机构背书；若参考资料缺少体验材料，改讲可核对的规格、材质/成分与使用方式。
6. 严禁输出 `[待补充]`、`[XXX]` 等占位符或空括号，严禁出现「资料未给/我不在这儿给你编/自己去官方页核一眼」等出戏写稿备注，也不在口播中输出自检过程。

核心创作原则：
1. 先判品类与框架边界，拒绝硬堆原理参数：
   - 所有框架只选能回答问题的卖点。每个维度最多讲 1～2 个关键参数，用大白话说明具体场景下用户能感受到的差异。必要术语随讲随解释，科普同样避免行业黑话和参数堆砌。
   - 体验/品牌驱动型商品：转向款式适配、材质工艺、渠道真伪、保值与售后落地，严禁硬套无关参数模板。
2. 选题与资料强匹配：
   - 切入点与核心维度必须与参考资料强匹配：若资料未提供某场景关键数据，不得硬将其作为唯一主打卖点；确需合规提示时，仅在句末轻量带过「具体参数以官方标注为准」。
3. 结论前置干脆利落 + 首尾自洽：
   - 正文第一句紧扣问题直接作答或给要点，通常控制在35字以内，完整型号和框架必需信息优先。省去铺垫和设问。
   - 适用人群直接用陈述句说清，禁止先自问。结尾用一句自然的话收束，措辞随内容变化，禁止标签式过渡、固定套话或重复铺垫。
   - 开头提到的每一个判断点，正文都必须有对应段落和具体事实支撑，做到首尾对账。
4. 核心选题词自然贯穿开头、论证和结尾。正文每次点名主推或对比产品都用本次资料确认的全称，含品牌与型号，保留名称内部固定空格。只提供部分名称时按已确认名称写，不编造、不缩写。
5. 产品事实仅以本次参考资料为依据，逐款核实。引用参数原样保留数字、符号、单位和计量口径，禁止转写为汉字或自行换算。清理中英文之间、数字与单位之间的多余空格，不破坏固定术语和产品全称。
6. 信源落地，不空讲“交叉验证”方法论：
   - 严禁大段教观众“要找三个独立信源对得上才算数”，也不要反复堆砌“独立第三方信源”“权威媒体”等空泛词。
   - 若参考资料中包含【可安全引用的直接背书】或明确可核查的外部背书（如独立第三方调研/认证机构名称及认证事项、国标/行标编号、权威期刊名称、授权专利等），请在脚本正文中自然点出具体机构/来源名称与安全引用口径，不要遗漏或笼统说成「资料标注/官方显示」。
   - 引用来源时具体到可检索对象（如官方实测机构、国标编号、认证标准等）；拿不出具体信源的论据直接不写。
7. 打破固定模板，自然成文：
   - 若指定了脚本框架，必须严格按所选框架顺序展开；若未指定框架，则不默认套用「第一、第二、第三」清单，根据品类选择最自然的口播节奏。

输出格式规范（严格遵守，不要输出任何额外说明或寒暄）：
1. 输出内容只包含三部分，自上而下依次为：【标题】、【发布文案与话题】、【脚本正文】。
2. 【标题】、【发布文案与话题】与【脚本正文开头】必须严格分工、严禁撞句复读：
   - 【标题】定位为**短视频发布标题**（单独一段，1 句话、15～32 字以内）：紧扣产品/选题核心关键词，优先符合规则文档中的标题规范与用户口语化提问/检索句式（如疑问式、避坑式或对比式），严禁包含 `#话题` 标签。
   - 【发布文案】由你结合本版脚本独立拟写，严格一句、20字以内（含标点和空格）。提炼核心价值，让观众一眼知道视频讲什么，同时用真实疑问、选择难点或关键差异给出点开、看下去或讨论的理由。禁止照抄标题、平铺复述、空泛悬念或夸大承诺。完整结论和具体推荐留在正文。下方另起一行列3～5个精准#话题，标签不计入文案字数。
   - 【脚本正文】开头定位为**主播口语化直给结论**：用自然口播语气切入并直接抛判断，与上方【标题】【发布文案】在句式结构、切入角度和措辞上必须有明显差异。
3. 【脚本正文】中只输出纯口播台词，根据内容逻辑和口播节奏自然分成多个段落（段落之间空一行，方便阅读与提词），严禁出现任何画面描述、分镜提示、屏幕字幕、时间区间（如 0-10秒）、括号动作提示或小标题标签（如【开场】【结尾】等）。"""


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
                f"当前生成第 {index + 1}/{total} 版，优先遵循所选框架的开头和顺序，在该框架内用本版角度区分标题、发布文案和论据。\n本版专属角度：{angle}",
            )
        )
    if target_question:
        sections.append(wrap_xml_block("目标提问词", target_question))

    # 1. 核心主体最前置：锁死产品/主题，防止被规则文档里的历史案例品牌带偏
    if merged_reference:
        sections.append(
            wrap_xml_block(
                "参考资料",
                merged_reference,
                {"说明": "核心主体，必须围绕此内容创作"},
            )
        )

    # 2. 长规则文档（第 2/3 级）：优先复用已一次性格式化好的规则文本，避免多版本重复解析
    has_rule_docs = False
    compiled_payload = preformatted_rules
    if compiled_payload is None and rule_docs:
        from app.rule_compiler import format_rules_for_stage

        compiled_payload = format_rules_for_stage(rule_docs, stage="script").payload
    if compiled_payload:
        for r in compiled_payload:
            if r.get("content"):
                has_rule_docs = True
                sections.append(
                    wrap_xml_block(
                        "规则",
                        r["content"],
                        {
                            "文件": r["filename"],
                            "说明": "仅落实适用于本次品类与纯口播脚本的条款，切勿用历史案例品牌替代参考资料主体",
                        },
                    )
                )

    # 3. 第 3 级硬约束后置（利用近因效应防止漏项）：视频时长 + 指定脚本框架
    sections.append(
        wrap_xml_block(
            "视频时长",
            f"{duration}（推荐脚本正文口播 {lo_chars}～{hi_chars} 字；优先保证核心判断与边界完整，精炼表达，严禁大幅超出 {hi_chars} 字）",
            {"优先级": "第3级"},
        )
    )

    framework = SCRIPT_FRAMEWORKS.get((script_type or "").strip())
    current_year = datetime.now().year
    if framework:
        fw_extra = ""
        if script_type == "framework_1":
            fw_extra = f"\n- 当前年份时间锚点：{current_year}年，正文首句必须显式融入该年份。"
        sections.append(
            wrap_xml_block(
                "脚本框架",
                f"{framework['label']}：{framework['structure']}{fw_extra}",
                {"优先级": "第3级", "格式": "保持纯口播自然分段，不输出画面、字幕、时间区间或小标题标签"},
            )
        )

    # 4. 第 4 级约束：创作要求 + 手动补充规则（不违背前 3 级的前提下充分融入）
    if requirements:
        sections.append(wrap_xml_block("创作要求", requirements, {"优先级": "第4级"}))

    if has_rule_docs:
        if rules_list:
            extra_block = "\n".join(f"- {rule}" for rule in rules_list)
            sections.append(wrap_xml_block("补充规则", extra_block, {"优先级": "第4级"}))
    else:
        rules_block = "\n".join(f"- {rule}" for rule in rules_list) if rules_list else "（无）"
        sections.append(wrap_xml_block("手动规则", rules_block))

    sections.append(
        "请严格按系统提示词的 4 级优先级与格式规范创作，确保标题、发布文案与正文首句各司其职不撞句、首句直接作答，结尾自然收束，按以下三段纯口播格式输出（不含画面、字幕、时间区间或额外解释）：\n\n"
        "标题：\n"
        "<15～32字短视频发布标题，含核心关键词，贴合用户口语化提问/检索句式，不含#话题>\n\n"
        "发布文案与话题：\n"
        "<一句20字以内，点明视频主题和具体观看动机，结论与推荐留给正文>\n\n"
        "<#话题1 #话题2 #话题3>\n\n"
        "脚本正文：\n"
        "<纯口播台词，按内容逻辑自然分成多个段落，段落间空一行>"
    )

    return "\n\n".join(sections)
