"""全站提示词集中管理中心（按大业务功能一模块一文件归口维护）。

目录索引：
- `app/prompts/questions.py`     : 01 提问词管理（AI 智能推荐、联网补充、离线修复与 User Prompt 组装）
- `app/prompts/rule_analysis.py` : 03 规则分析（单视频客观特征提取、同组相关性评估与候选共性规则归纳）
- `app/prompts/scripts.py`       : 04 脚本生成（通用规范、五类专项框架、两步法竞品匹配、标题缩句与按需返修）
- `app/prompts/diagnosis.py`     : 05/06 脚本与视频诊断（脚本逐行诊断、拍摄执行清单、视频抽帧视觉取证、视频成片双轨终审）
- `app/prompts/documents.py`     : 通用文档解析与资料/规则提纯（图片视觉解析、PDF视觉转写、参考资料素材包提纯、规则文档结构化编译）
- `app/prompts/json_repair.py`   : 底层公共大模型 JSON 自愈（语法修复、结构补齐修复、长度截断精简修复）

维护提示：
`documents.py`、`diagnosis.py`、`rule_analysis.py` 中标注“参与缓存指纹”的 System Prompt 正文参与 SHA-256 缓存键计算，
修改其提示词文本后会自动使旧缓存失效并按新提示词重算。
"""
