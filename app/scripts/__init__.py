"""脚本生成业务子包（全量提示词统一收口于 `app.prompts.scripts`，保留旧模块路径别名兼容）。"""

import sys

from app.prompts import scripts as prompts

sys.modules.setdefault("app.scripts.prompts", prompts)
