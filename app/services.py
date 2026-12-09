"""业务服务占位模块。

后续可将提问词推荐、视频采集、规则分析、脚本生成、收录归因等逻辑
按模块拆分到 app/ 目录下，保持 main.py 仅作为启动入口。
"""

from datetime import datetime, timezone


def get_health_status() -> dict:
    return {
        "status": "ok",
        "service": "geo-video-analysis",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
