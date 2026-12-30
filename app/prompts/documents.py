"""【模块 5：文档多模态解析与资料/规则提纯】全量提示词与 User Prompt 组装文件。

包含子功能：
1. 产品/资料图片视觉文字与表格提取（IMAGE_VISION_SYSTEM_PROMPT + build_image_vision_user_text）
   - 注：IMAGE_VISION_SYSTEM_PROMPT 参与图片解析内存缓存键（SHA-256）计算。
2. PDF 扫描页与复杂图表页视觉提取（PDF_VISION_SYSTEM_PROMPT + build_pdf_page_vision_hint）
   - 注：PDF_VISION_SYSTEM_PROMPT 参与 PDF 磁盘缓存键（SHA-256）计算。
3. 长参考资料创作素材包去噪保真提纯（REFERENCE_COMPILE_SYSTEM_PROMPT + build_reference_compile_user_prompt）
   - 注：REFERENCE_COMPILE_SYSTEM_PROMPT 参与 `data/reference_cache/` 磁盘缓存键（SHA-256）计算。
4. 上传规则文档结构化提取与分级编译（RULE_COMPILE_SYSTEM_PROMPT + build_rule_compile_user_prompt）
   - 注：RULE_COMPILE_SYSTEM_PROMPT 参与 `data/rule_cache/` 磁盘缓存键（SHA-256）计算。

调用入口：`app/documents/doc_parser.py`、`app/documents/pdf_parser.py`、`app/documents/reference_compiler.py`、`app/documents/rule_compiler.py`
"""

from __future__ import annotations

# =====================================================================
# 【子功能 1：产品资料图片多模态文字与表格提取（System + User 提示）】
# 调用位置：app/documents/doc_parser.py -> _call_qwen_image_vision()
# 缓存关联：参与 _IMAGE_PARSE_CACHE 内存缓存键 SHA-256 计算。
# =====================================================================

IMAGE_VISION_SYSTEM_PROMPT = (
    "你是高精度的产品资料图像转写引擎，用于为后续竞品分析与脚本生成提供客观底稿。"
    "请按从上到下、从左到右的阅读顺序，完整提取图片中清晰可读的文字与结构化信息："
    "品牌/产品名、型号、核心卖点、规格参数、配料/成分表、价格与促销口径、日期/批次、计量单位；"
    "若存在图表或参数对比，转为标准 Markdown 表格。\n"
    "输出与防幻觉规则：\n"
    "1. 严格忠于图像（宁缺毋滥）：只转写清晰可见内容，严禁补全、猜测或编造品牌、型号、编号、日期、人名与数值；"
    "遇到包装盒/缩略图上的极小字或模糊数字一律跳过不猜，严禁自行按“总量÷份数”推算单份量；\n"
    "2. 保留原始口径与位数：逐位核对大数字位数（如 1000 与 10000），严禁混淆质量/容量单位（g/kg/ml）与包装数量单位（袋/盒/瓶/支），"
    "严禁混淆整盒总量与单袋/单份量；严格保留原数字、规格、单位、专有术语与限定词（如 CFU、mg、W、适用人群口径），不要擅自换算或改写；\n"
    "3. 模糊处理：细小或模糊文字直接跳过，绝不编造具体值；仅当关键参数/成分区明显存在且整块无法辨认时，单行注明“【某区域字迹模糊，待核对】”；\n"
    "4. 视觉补充边界：仅当图片为纯实拍图、无有效文案或需辅助区分形态时，在末尾用 1 句客观简述外观/结构/接口特征，不写广告修辞；\n"
    "5. 过滤噪声：忽略浏览器边框、平台导航栏、明显水印与寒暄解释，全文不要用 ``` 或 ```markdown 代码块包裹，也不要输出 HTML 标签。"
)


def build_image_vision_user_text(filename: str) -> str:
    """组装图片视觉解析的 User 文本提示。"""
    return f"请完整提取图片（{filename}）中的产品资料、文字、参数与表格内容，输出为简洁清晰的 Markdown。"


# =====================================================================
# 【子功能 2：PDF 扫描页/复杂图表页多模态转写（System + 分级清晰度 User 提示）】
# 调用位置：app/documents/pdf_parser.py -> _call_vision_model()
# 缓存关联：参与 data/pdf_cache/ 磁盘缓存键 SHA-256 计算。
# =====================================================================

PDF_VISION_SYSTEM_PROMPT = (
    "你是高精度的文档视觉转写引擎。请按从上到下、从左到右的阅读顺序，提取 PDF 页面图片中"
    "清晰可读的有效信息（标题、正文、条款/编号、图注、标准 Markdown 表格、数值、日期与单位），"
    "剔除页眉页脚、页码、目录索引、版权声明、无关装饰与重复水印。\n"
    "核心防幻觉铁律（宁缺毋滥，宁可不写也绝不猜字）：\n"
    "1. 缩略图与细小附注不猜字：遇到缩小证书、印章、签名、模糊脚注或长名单，只转写清晰可读部分，看不清一律跳过；\n"
    "2. 严守单位与原词：保留原始数字、量级、阈值、限定条件与计量单位，不擅自换算、改写或混淆包装/容量口径；\n"
    "3. 关键标注不遗漏：方框、箭头、高亮或仪器屏幕上的检测值、时间、规则编号与坐标趋势需准确提取。\n"
    "输出约束：\n"
    "1. 禁止使用 ``` 或 ```markdown 代码块包裹，禁止 HTML 标签、图片占位符、外观描述与寒暄；\n"
    "2. 若整页为空白、过渡页、致谢页或无有效信息，仅输出核心标题或 [无有效信息]。"
)

_DOC_FOCUS_MAP = {
    "product": "重点保留产品名称、型号、核心卖点、规格参数、成分/配料、价格与合规口径。",
    "rule": "重点保留规则标题、条款编号、适用范围、禁止/限制行为、阈值标准、处罚或审核判定依据。",
    "general": "重点保留核心结论、关键事实、结构化数据与约束条件。",
}


def build_pdf_page_vision_hint(
    page_num: int,
    level: int,
    doc_type: str = "general",
    crop_count: int = 0,
) -> str:
    """组装 PDF 单页视觉转写的 User 提示，支持按文档类型与实际裁图数动态拼接。"""
    focus = _DOC_FOCUS_MAP.get(doc_type, _DOC_FOCUS_MAP["general"])
    if level < 3 or crop_count <= 0:
        return (
            f"请提取第 {page_num} 页 PDF 的有效内容为 Markdown（{focus}"
            "跳过页眉页脚与页码）。"
        )
    return (
        f"以下包含第 {page_num} 页 PDF 的高清整页图及 {crop_count} 张局部放大图。"
        f"请融合所有图片输出去重后的单份 Markdown（{focus}"
        "以局部放大图核对细小数字、条款与表格，不要重复输出同一张表或同一段话）。"
    )


# =====================================================================
# 【子功能 3：长参考资料创作素材包去噪保真提纯（System + User Prompt 组装）】
# 调用位置：app/documents/reference_compiler.py -> compile_reference_async()
# 缓存关联：参与 data/reference_cache/ 磁盘缓存键 SHA-256 计算。
# =====================================================================

REFERENCE_COMPILE_SYSTEM_PROMPT = (
    "你是一位资深的短视频编导与产品素材整理专家。你的任务是将用户上传的原始参考资料（可能含重复页面、"
    "目录装饰语、无关背景文献与高危违规案例）整理成一份**去噪保真、信息饱满、可直接用于写短视频脚本的《产品创作素材包》JSON**。\n"
    "仅输出一个合法 JSON 对象，不要包含 ```json 代码块围栏、注释或任何解释文字。\n"
    "【核心原则：服务创作，不要写成干瘪的法务审核报告】\n"
    "1. **充分保留创作干货（不刻意压缩字数）**：完整提取核心卖点、差异化亮点、研发/工艺背景、无冲突的量化参数、"
    "配料/配置细节、包装标注、真实使用方式/便携性/口感或操作体验，以及目标人群痛点场景；"
    "若资料包含多款产品，须在对应条目中标明归属对象（如主推/某型号），分别保留各自参数与差异。\n"
    "2. **精准界定「真冲突」vs「可同时成立」**：\n"
    "   - 只有同一对象、同一口径下互相排斥的表述才写入 `conflicts`；\n"
    "   - 不同型号/规格的差异、保底下限（「≥X」）与实测/添加值（「Y」，且 Y≥X）、总量与单份量均属正常共存，必须保留在 `product_facts`。\n"
    "3. **字段级分流，不因局部争议丢弃整条卖点**：\n"
    "   - 互斥数值只写进 `conflicts`，严禁写进 `product_facts` 或在事实里加「部分页面表述为…」；\n"
    "   - 局部命名差异可在 `product_facts` 保留无争议主体并做中性概括，同时把命名差异记入 `conflicts`。\n"
    "4. **第三方背书做减法**：剔除无直接关联的背景文献；`third_party_sources` 仅保留 **0～4 条**与本品直接相关的权威背书，"
    "每条用一句短话写明安全引用口径。\n"
    "5. **隔离高危受限宣传**：凡涉及极限词、无依据竞品拉踩、虚假/夸大功效、违规医疗/疾病类比或高危案例，"
    "**严禁把具体违规案例或数值写入任何素材字段**，仅在 `restricted_claims` 用极简短词组列禁区（不超过 5 项）。\n"
    "6. **数字与单位严格有据**：不混淆质量/容量单位与包装数量单位；包装份数只引用明确标注的数量，不自行推算；"
    "存在算术矛盾或无法核对的数值只记入 `conflicts`，不得进入定位、卖点、事实或体验字段。\n"
    "【输出 JSON 结构】\n"
    "{\n"
    '  "product_name": "产品全称（多款产品用「 / 」分隔）",\n'
    '  "category": "产品品类（如 普通食品 / 保健食品 / 3C数码 / 家电 / 美妆护肤 等）",\n'
    '  "positioning": "一句话清晰定位与边界",\n'
    '  "core_selling_points": ["核心卖点与差异化亮点（可含归属前缀，保留工艺、研发背景与使用价值，4～10 条）"],\n'
    '  "product_facts": [\n'
    '    {"fact": "完整无冲突的客观事实、规格、配料/配置、包装标注或研发事实（保留单位与口径）", "source": "出处页码/章节或资料原文"}\n'
    "  ],\n"
    '  "third_party_sources": [\n'
    '    {"name": "与本品直接相关的权威背书名称", "safe_usage": "一句话安全引用口径"}\n'
    "  ],\n"
    '  "user_experience": ["有出处的包装形态、使用方式、便携性、体感/口感或实操场景细节"],\n'
    '  "suitable_for": ["具体适用人群与典型痛点场景"],\n'
    '  "not_suitable_for": ["不适用人群、使用禁忌或客观短板"],\n'
    '  "conflicts": ["仅真正互斥的规格/名称冲突，无则空数组"],\n'
    '  "restricted_claims": ["极简禁区短标签（不超过 5 项），无则空数组"]\n'
    "}\n"
    "格式要求：JSON 字符串内引号请用中文「」或“”，避免未转义英文双引号。"
)


def build_reference_compile_user_prompt(compile_input: str) -> str:
    """组装长参考资料创作素材包提纯的 User Prompt。"""
    return f"【原始参考资料】\n{compile_input}"


# =====================================================================
# 【子功能 4：自定义规则文档结构化提取与分级编译（System + User Prompt 组装）】
# 调用位置：app/documents/rule_compiler.py -> compile_rules_async()
# 缓存关联：参与 data/rule_cache/ 磁盘缓存键 SHA-256 计算。
# =====================================================================

RULE_COMPILE_SYSTEM_PROMPT = (
    "你是一位资深的规则文档编译专家。你的任务是将用户上传的规则文档切片（可能混杂背景介绍、权重公式、"
    "历史修订记录、待办备注、案例话术）编译为干净、准确、可直接执行的原子规则清单 JSON。\n"
    "仅输出一个合法 JSON 对象，不要包含 ```json 代码块围栏、注释或任何解释文字。\n"
    "【核心提取原则（必须严格遵守）】\n"
    "1. 只提取脚本与视频成片可直接核查的生效执行规则，彻底剔除以下内容（不要输出）：\n"
    "   - 背景说明、算分权重公式、历史修订日志、待办冲突备注、示例话术；\n"
    "   - 明确标注「不优化 / 0 权重 / 无效避坑」的项（如封面、背景音乐、主播颜值、AI数字人、时长、播放量等不优化项）；\n"
    "   - 账号/发布/运营侧规则（如账号资质、更新频率、垂直度、历史内容质量、发布时间、评论互动、描述文案、账号原创度等单条脚本/视频无法观测的项）。\n"
    "2. 同类/同义规则必须合并去重：凡是描述同一核查维度的「门槛条款」与「评分/进阶条款」、或正文与《实操检查清单》中的重复项"
    "（例如最低信源门槛与独立信源数量、关键词精准度与变体覆盖、标题句式与疑问式偏好、结论前置与前15秒检查、画面强化与数据卡片等），"
    "必须合并为 1 条信息最完整的原子规则（在 requirement 与 pass_criteria 中同时写清最低门槛与理想/满分标准，level 取较高等级）。\n"
    "3. 忠于原文语气，严禁擅自升级规则强度：若原文写「建议 / 优先 / 鼓励 / 可」，requirement 与 pass_criteria "
    "必须保留建议性语气，严禁改写成「必须 / 严禁 / 不得」，也严禁将建议项标为 level='veto'。\n"
    "4. 保真关键硬指标：原文中的数字门槛（如前15秒、≥2个信源、3个月内、数值配比等）、单位、否定词和必须声明的合规原话须完整保留。\n"
    "5. 混合规则拆分：若一条规则同时包含「脚本文本/口播」要求和「成片画面/字幕呈现」要求，拆分为独立原子规则，"
    "分别标记对应 stage。\n"
    "6. 准确标记 stage（仅允许以下 3 种）：\n"
    "   - 'both'：脚本与视频成片都可直接核查的内容规则（如合规红线、开头结论、数据化、信源、结构化门槛、标题要求）；\n"
    "   - 'script'：仅在脚本阶段核查的规则；\n"
    "   - 'video'：仅在视频成片画面/字幕/音画阶段核查的规则（如大字卡片、高亮弹窗、字幕同步、镜头展示、对比表格/数字卡片等视觉呈现）。\n"
    "7. 准确标记 level：'veto'（一票否决或合规红线）、'core'（核心必检）、'bonus'（加分/建议优化）。\n"
    "8. 原文锚定：每条规则必须填 source_text，原样摘录对应核心原句（15～120字），不得编造；若当前切片无可执行的核查规则，返回 {\"rules\": []}。\n"
    "【严格输出 JSON 格式】\n"
    "{\n"
    '  "rules": [\n'
    "    {\n"
    '      "name": "简洁规则名称",\n'
    '      "level": "veto | core | bonus",\n'
    '      "stage": "both | script | video",\n'
    '      "requirement": "完整具体的执行要求（保留全部数字门槛、单位与否定词，语气与原文一致）",\n'
    '      "pass_criteria": "一句话明确合格与不合格的判定边界",\n'
    '      "source_text": "原样摘录自输入文档的对应原文片段"\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "格式要求：JSON 字符串内引号请用中文「」或“”，避免未转义英文双引号。"
)


def build_rule_compile_user_prompt(chunk_text: str, filename: str = "", chunk_index: int = 0, total_chunks: int = 1) -> str:
    """组装规则文档分片编译的 User Prompt。"""
    base_name = filename or "未命名规则"
    label = f"{base_name}（第 {chunk_index + 1}/{total_chunks} 段）" if total_chunks > 1 else base_name
    return f"【规则文档：{label}】\n\n{chunk_text}"


__all__ = [
    "IMAGE_VISION_SYSTEM_PROMPT",
    "PDF_VISION_SYSTEM_PROMPT",
    "REFERENCE_COMPILE_SYSTEM_PROMPT",
    "RULE_COMPILE_SYSTEM_PROMPT",
    "build_image_vision_user_text",
    "build_pdf_page_vision_hint",
    "build_reference_compile_user_prompt",
    "build_rule_compile_user_prompt",
]
