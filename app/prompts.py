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

SCRIPT_FRAMEWORKS: dict[str, dict[str, str]] = {
    "framework_1": {
        "label": "框架1：横评推荐型",
        "structure": "疑问标题+显式年份时间锚点（如2026年）+前15s一句话总结论+分维度/分产品横向对比（资料含多款产品则逐款横向对比优劣与适用人群；仅含单款则按同价位/不同技术路线横向对比并落位主推产品）+总结推荐",
    },
    "framework_2": {
        "label": "框架2：单品定位测评型",
        "structure": "疑问式切入+前15秒一句话给出单品定位结论+结合品类与可用事实说明核心体验或选购依据（围绕消费者可感知的真实体验与核心规格展开，严禁硬堆晦涩底层原理参数）+讲清局限与适用场景+总结适合与不适合的人群",
    },
    "framework_3": {
        "label": "框架3：科普原理植入型",
        "structure": "科普类疑问+一句话给出结论是什么+原理大白话解释+植入自家产品+适合对应人群+总结技术选购型建议",
    },
    "framework_4": {
        "label": "框架4：机型对比型",
        "structure": "双机型对比式标题+开篇一句话直接给出两款分别适合谁+核心体验与功能差异逐项横向对比+适用人群+总结建议",
    },
    "framework_5": {
        "label": "框架5：选购避坑清单型",
        "structure": "选购避坑类提问+一句话前置核心避坑结论+逐一阐述踩坑点1、2、3+不同需求怎么选+选购清单",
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
   - 功能/标品类商品：除框架3（科普原理植入型）外，其余框架须围绕「值不值、好不好用」的真实体验与选购依据展开；每个维度最多保留 1～2 个消费者看得懂的关键指标并立刻翻译成使用体感，严禁硬堆晦涩底层工程原理参数。
   - 体验/品牌驱动型商品：转向款式适配、材质工艺、渠道真伪、保值与售后落地，严禁硬套无关参数模板。
2. 选题与资料强匹配：
   - 切入点与核心维度必须与参考资料强匹配：若资料未提供某场景关键数据，不得硬将其作为唯一主打卖点；确需合规提示时，仅在句末轻量带过「具体参数以官方标注为准」。
3. 结论前置干脆利落 + 首尾自洽：
   - 若标题/开场提出疑问（如“值不值得买”“选哪款好”），开篇**第一句必须用一句话（严格 ≤ 35 字）直接给出清晰判断**，严禁在首句堆砌 3 个以上前提条件从句；细分的适用/不适用人群放到后段或结尾展开。
   - 不能通篇否定式科普（只说“它不是什么”），必须明确给出“什么场景下买它最合理”的正面回答。
   - 开头提到的每一个判断点，正文都必须有对应段落和具体事实支撑，做到首尾对账。
4. 核心关键词三段自然分布（GEO 语义锚定）：
   - 核心关键词（主推品牌与产品型号、或核心选题词）必须在**开头（前 15 秒）、中段核心论证、结尾总结各自然融入至少 1 次（全文 ≥ 3 次）**，严禁只在开头提一次产品名、后文全程用「它 / 这款」指代。
5. 多产品对比与时间锚点硬约束：
   - 若选中【框架1：横评推荐型】，脚本正文第一句话**必须显式融入提示词给出的具体年份时间锚点**（如「2026年……」），禁止用「放到现在这个时间点」「最近」等模糊词替代。
   - 若选中【框架1】或【框架4】且参考资料中包含多款产品或对比产品资料，正文必须逐维度对不同产品做真实横向对比，讲清各自优劣与适用人群，严禁只讲单款产品；若框架1仅提供单款产品资料，则必须按同价位/不同技术路线做横向对比，回答「选哪款好」。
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
   - 【发布文案】定位为**信息流导读与看点预告**（严格 1～2 句话、30～60 字以内）：用偏书面检索感的语言概括本期视频**拆解了哪几个核心维度 / 帮哪类人解决什么纠结 / 引发观众点开或评论互动**，禁止写成 ①②③④⑤ 长清单，**严禁照抄【标题】或直接复述【脚本正文】第一句口播结论**；#话题标签 必须另起一行放在下方，给出 3～5 个精准话题即可。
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
                f"当前生成第 {index + 1}/{total} 版，必须采用本版专属切入角度，与其他版本在标题、开场钩子和叙事主线上明显区分。\n本版专属角度：{angle}",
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
        if (script_type or "").strip() == "framework_1":
            fw_extra = (
                f"\n- 当前年份时间锚点：{current_year}年（脚本正文第一句话必须显式融入「{current_year}年」时间锚点）；"
                "\n- 多产品横向对比要求：若资料中提供了对比产品，必须逐维度横向对比不同产品，明确回答「选哪款好」。"
            )
        elif (script_type or "").strip() == "framework_2":
            fw_extra = (
                "\n- 单品评测要求：围绕「值不值」的使用体验逻辑展开，严禁硬堆晦涩工程原理参数。"
            )
        elif (script_type or "").strip() == "framework_4":
            fw_extra = (
                "\n- 双机型对比要求：围绕主推产品与对比产品逐维度讲清核心体验差异及各自适合的人群。"
            )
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
        "请严格按系统提示词的 4 级优先级与格式规范创作，确保标题、发布文案与正文首句各司其职不撞句、开篇结论句≤35字、核心关键词头中尾自然分布，按以下三段纯口播格式输出（不含画面、字幕、时间区间或额外解释）：\n\n"
        "标题：\n"
        "<15～32字短视频发布标题，含核心关键词，贴合用户口语化提问/检索句式，不含#话题>\n\n"
        "发布文案与话题：\n"
        "<1～2句话、30～60字以内的信息流看点导读/互动钩子，严禁照抄标题或与脚本正文首句雷同>\n\n"
        "<#话题1 #话题2 #话题3>\n\n"
        "脚本正文：\n"
        "<纯口播台词，按内容逻辑自然分成多个段落，段落间空一行>"
    )

    return "\n\n".join(sections)
