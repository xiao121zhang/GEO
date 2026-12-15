from pathlib import Path
import os
import sys

ROOT_DIR = Path(__file__).resolve().parent


def load_env_file(env_path: Path) -> None:
    """使用标准库加载 .env 文件（不覆盖已存在的系统环境变量）。"""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _resolve_path(raw: str, default_rel: str) -> Path:
    path = Path(raw or default_rel)
    return path if path.is_absolute() else (ROOT_DIR / path).resolve()


load_env_file(ROOT_DIR / ".env")

# 1. 服务与运行目录
APP_HOST = os.getenv("APP_HOST") or os.getenv("HOST") or "127.0.0.1"
APP_PORT = int(os.getenv("APP_PORT") or os.getenv("PORT") or "8000")

FRONTEND_DIR = ROOT_DIR / "geo-app"
DATA_DIR = _resolve_path(os.getenv("DATA_DIR") or os.getenv("LINGHU_DATA_DIR") or "", "data")
APP_ENV = (os.getenv("APP_ENV") or "").strip().lower()
_DEFAULT_LOG_DIR = _resolve_path(os.getenv("LOG_DIR") or "", "logs")
TEST_LOG_DIR = _resolve_path(os.getenv("TEST_LOG_DIR") or "", "logs/test")


def is_test_runtime() -> bool:
    """判断当前是否处于自动化测试运行环境（unittest / pytest / APP_ENV=test）。"""
    return (
        APP_ENV == "test"
        or bool(os.getenv("PYTEST_CURRENT_TEST"))
        or "unittest" in sys.modules
        or "pytest" in sys.modules
    )


def get_active_log_dir() -> Path:
    """返回当前生效的日志目录：测试环境写入 logs/test，日常运行写入 logs。"""
    if is_test_runtime() and LOG_DIR == _DEFAULT_LOG_DIR:
        return TEST_LOG_DIR
    return LOG_DIR


LOG_DIR = TEST_LOG_DIR if (is_test_runtime() and not os.getenv("LOG_DIR")) else _DEFAULT_LOG_DIR
LINGHU_PYTHON = os.getenv("LINGHU_PYTHON", "")
LLM_MAX_CONCURRENCY = max(1, int(os.getenv("LLM_MAX_CONCURRENCY") or "30"))
DOC_PARSE_CONCURRENCY = max(1, int(os.getenv("DOC_PARSE_CONCURRENCY") or "4"))
PDF_FAST_CONCURRENCY = max(1, int(os.getenv("PDF_FAST_CONCURRENCY") or "4"))
PDF_VISION_CONCURRENCY = max(1, int(os.getenv("PDF_VISION_CONCURRENCY") or "15"))
PDF_MAX_VISION_PAGES = max(1, int(os.getenv("PDF_MAX_VISION_PAGES") or "40"))
ASYNC_THREAD_POOL_SIZE = max(
    LLM_MAX_CONCURRENCY + DOC_PARSE_CONCURRENCY + 12,
    int(os.getenv("ASYNC_THREAD_POOL_SIZE") or "40"),
)
UVICORN_WORKERS = max(1, int(os.getenv("UVICORN_WORKERS") or "1"))
UVICORN_LIMIT_CONCURRENCY = max(20, int(os.getenv("UVICORN_LIMIT_CONCURRENCY") or "200"))

# 2. 阿里百炼 DashScope 配置
DASHSCOPE_API_BASE = os.getenv("DASHSCOPE_API_BASE", "")
DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "")
DASHSCOPE_MODEL = os.getenv("DASHSCOPE_MODEL", "")
DASHSCOPE_ASR_MODEL = os.getenv("DASHSCOPE_ASR_MODEL", "")
DASHSCOPE_REVIEW_MODEL = os.getenv("DASHSCOPE_REVIEW_MODEL", "")

# 3. DeepSeek 配置（非多模态文本任务首选）
DEEPSEEK_SEARCH_BASE_URL = os.getenv("DEEPSEEK_SEARCH_BASE_URL", "")
DEEPSEEK_SEARCH_API_KEY = os.getenv("DEEPSEEK_SEARCH_API_KEY", "")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")


def get_model_chain(task_type: str = "text") -> list[dict[str, str]]:
    """按任务类型返回有序模型调用链：
    - multimodal: 使用千问多模态模型（DASHSCOPE_MODEL）
    - asr: 使用千问语音转写模型（DASHSCOPE_ASR_MODEL）
    - text（默认，其余任何纯文本任务）: 优先 DeepSeek，失败自动降级到千问文本模型（DASHSCOPE_REVIEW_MODEL）
    """
    deepseek_text = {
        "provider": "deepseek",
        "base_url": DEEPSEEK_SEARCH_BASE_URL,
        "api_key": DEEPSEEK_SEARCH_API_KEY,
        "model": DEEPSEEK_MODEL,
    }
    qwen_text = {
        "provider": "dashscope",
        "base_url": DASHSCOPE_API_BASE,
        "api_key": DASHSCOPE_API_KEY,
        "model": DASHSCOPE_REVIEW_MODEL or DASHSCOPE_MODEL,
    }
    qwen_multimodal = {
        "provider": "dashscope",
        "base_url": DASHSCOPE_API_BASE,
        "api_key": DASHSCOPE_API_KEY,
        "model": DASHSCOPE_MODEL,
    }
    qwen_asr = {
        "provider": "dashscope",
        "base_url": DASHSCOPE_API_BASE,
        "api_key": DASHSCOPE_API_KEY,
        "model": DASHSCOPE_ASR_MODEL,
    }

    if task_type == "multimodal":
        candidates = [qwen_multimodal]
    elif task_type == "asr":
        candidates = [qwen_asr]
    else:
        candidates = [deepseek_text, qwen_text]

    return [c for c in candidates if c["base_url"] and c["api_key"] and c["model"]]


# 默认纯文本首选模型（兼容旧引用：优先 DeepSeek，其次千问）
_default_text_chain = get_model_chain("text")
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or (_default_text_chain[0]["base_url"] if _default_text_chain else "")
LLM_API_KEY = os.getenv("LLM_API_KEY") or (_default_text_chain[0]["api_key"] if _default_text_chain else "")
LLM_MODEL = os.getenv("LLM_MODEL") or (_default_text_chain[0]["model"] if _default_text_chain else "")

# 4. 视频处理与链接解析配置
VIDEO_ASR_ENABLED = _env_bool("VIDEO_ASR_ENABLED", True)
VIDEO_WHOLE_FIRST = _env_bool("VIDEO_WHOLE_FIRST", True)
VIDEO_REVIEW_WINDOW_SECONDS = max(3, min(24, int(os.getenv("VIDEO_REVIEW_WINDOW_SECONDS", "10"))))
VIDEO_REVIEW_FPS = max(0.5, min(4.0, float(os.getenv("VIDEO_REVIEW_FPS", "1.0"))))
VIDEO_ENCODE_CONCURRENCY = max(1, int(os.getenv("VIDEO_ENCODE_CONCURRENCY", "4")))
VIDEO_VISION_CONCURRENCY = max(1, int(os.getenv("VIDEO_VISION_CONCURRENCY", "20")))
VIDEO_AUDIO_CONCURRENCY = max(1, int(os.getenv("VIDEO_AUDIO_CONCURRENCY", "4")))
VIDEO_MAX_DURATION_SECONDS = max(60, int(os.getenv("VIDEO_MAX_DURATION_SECONDS", "3600")))
VIDEO_CACHE_DIR = DATA_DIR / "video_cache"
FFMPEG_PATH = os.getenv("FFMPEG_PATH", "")
FFPROBE_PATH = os.getenv("FFPROBE_PATH", "")
VIDEO_LINK_XIAOAPIS_KEY = os.getenv("VIDEO_LINK_XIAOAPIS_KEY", "")
VIDEO_LINK_XIAOAPIS_PLATFORMS = os.getenv("VIDEO_LINK_XIAOAPIS_PLATFORMS", "all")

# 5. 数据存储与 MySQL 配置
LINGHU_STORE = os.getenv("LINGHU_STORE", "sqlite")
LINGHU_DB_HOST = os.getenv("LINGHU_DB_HOST", "")
LINGHU_DB_PORT = int(os.getenv("LINGHU_DB_PORT", "3306"))
LINGHU_DB_USER = os.getenv("LINGHU_DB_USER", "")
LINGHU_DB_PASSWORD = os.getenv("LINGHU_DB_PASSWORD", "")
LINGHU_DB_NAME = os.getenv("LINGHU_DB_NAME", "")
DB_PATH = _resolve_path(os.getenv("DB_PATH") or "", "data/geo.db")

# 6. 用户认证与管理员初始化配置
AUTH_SECRET_KEY = os.getenv("AUTH_SECRET_KEY") or "geo-video-auth-secret-key-2026"
AUTH_TOKEN_EXPIRE_HOURS = max(1, int(os.getenv("AUTH_TOKEN_EXPIRE_HOURS") or "168"))
ADMIN_USERNAME = (os.getenv("ADMIN_USERNAME") or "admin").strip() or "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD") or "123456"
