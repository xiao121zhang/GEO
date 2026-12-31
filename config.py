from pathlib import Path
import math
import os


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
    if val is None or not val.strip():
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_int(
    key: str,
    default: int,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
    fallback_keys: tuple[str, ...] = (),
) -> int:
    raw = os.getenv(key)
    if (raw is None or not raw.strip()) and fallback_keys:
        for fk in fallback_keys:
            cand = os.getenv(fk)
            if cand is not None and cand.strip():
                raw = cand
                break
    value = default
    if raw is not None and raw.strip():
        try:
            value = int(raw.strip())
        except ValueError:
            value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _env_float(
    key: str,
    default: float,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    raw = os.getenv(key)
    value = default
    if raw is not None and raw.strip():
        try:
            parsed = float(raw.strip())
            if math.isfinite(parsed):
                value = parsed
        except ValueError:
            value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _resolve_path(raw: str, default_rel: str) -> Path:
    path = Path(raw or default_rel)
    return path if path.is_absolute() else (ROOT_DIR / path).resolve()


ROOT_DIR = Path(__file__).resolve().parent
load_env_file(ROOT_DIR / ".env")

# 1. 服务与运行目录
APP_HOST = os.getenv("APP_HOST") or os.getenv("HOST") or "127.0.0.1"
APP_PORT = _env_int("APP_PORT", 8000, min_val=1, max_val=65535, fallback_keys=("PORT",))

FRONTEND_DIR = ROOT_DIR / "geo-app"
DATA_DIR = _resolve_path(os.getenv("DATA_DIR") or os.getenv("LINGHU_DATA_DIR") or "", "data")
APP_ENV = (os.getenv("APP_ENV") or "").strip().lower()
_DEFAULT_LOG_DIR = _resolve_path(os.getenv("LOG_DIR") or "", "logs")
TEST_LOG_DIR = _resolve_path(os.getenv("TEST_LOG_DIR") or "", "logs/test")
LOG_DIR = _DEFAULT_LOG_DIR


def is_test_runtime() -> bool:
    """仅根据显式测试环境变量判断当前是否为测试运行环境，避免第三方依赖间接导入 unittest/pytest 导致生产误判。"""
    active_env = (os.getenv("APP_ENV") or APP_ENV or "").strip().lower()
    return active_env == "test" or bool(os.getenv("PYTEST_CURRENT_TEST"))


def get_active_log_dir() -> Path:
    """统一返回当前生效的日志目录：
    1. 若调用方（如单测 setUp）显式改写了 config.LOG_DIR，则优先使用改写值；
    2. 若处于显式测试环境（APP_ENV=test / PYTEST_CURRENT_TEST）且未指定 LOG_DIR 环境变量，则使用 TEST_LOG_DIR；
    3. 其余情况使用默认 LOG_DIR（logs/）。
    """
    if LOG_DIR != _DEFAULT_LOG_DIR:
        return LOG_DIR
    if is_test_runtime() and not (os.getenv("LOG_DIR") or "").strip():
        return TEST_LOG_DIR
    return LOG_DIR


LLM_MAX_CONCURRENCY = _env_int("LLM_MAX_CONCURRENCY", 30, min_val=1)
DOC_PARSE_CONCURRENCY = _env_int("DOC_PARSE_CONCURRENCY", 4, min_val=1)
PDF_FAST_CONCURRENCY = _env_int("PDF_FAST_CONCURRENCY", 4, min_val=1)
PDF_VISION_CONCURRENCY = _env_int("PDF_VISION_CONCURRENCY", 15, min_val=1)
PDF_MAX_VISION_PAGES = _env_int("PDF_MAX_VISION_PAGES", 40, min_val=1)
ASYNC_THREAD_POOL_SIZE = max(
    LLM_MAX_CONCURRENCY + DOC_PARSE_CONCURRENCY + 12,
    _env_int("ASYNC_THREAD_POOL_SIZE", 40, min_val=1),
)
UVICORN_WORKERS = _env_int("UVICORN_WORKERS", 1, min_val=1)
UVICORN_LIMIT_CONCURRENCY = _env_int("UVICORN_LIMIT_CONCURRENCY", 200, min_val=20)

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

# 3.5 纯文本大模型联网搜索开关（支持总开关 + 分厂商覆写）
LLM_WEB_SEARCH_ENABLED = _env_bool("LLM_WEB_SEARCH_ENABLED", False)
DEEPSEEK_WEB_SEARCH_ENABLED = _env_bool("DEEPSEEK_WEB_SEARCH_ENABLED", LLM_WEB_SEARCH_ENABLED)
DASHSCOPE_WEB_SEARCH_ENABLED = _env_bool("DASHSCOPE_WEB_SEARCH_ENABLED", LLM_WEB_SEARCH_ENABLED)


def is_web_search_enabled(provider: str) -> bool:
    """判断指定模型厂商是否开启联网搜索。"""
    p = (provider or "").strip().lower()
    if p == "deepseek":
        return bool(DEEPSEEK_WEB_SEARCH_ENABLED)
    if p == "dashscope":
        return bool(DASHSCOPE_WEB_SEARCH_ENABLED)
    return False


def build_web_search_params(provider: str, *, enabled: bool | None = None) -> tuple[list[dict] | None, dict]:
    """返回指定厂商的联网搜索请求参数 `(tools, extra_body)`。"""
    p = (provider or "").strip().lower()
    active = is_web_search_enabled(p) if enabled is None else bool(enabled)
    if not active:
        return None, {}
    if p == "deepseek":
        return (
            [
                {"type": "deepseek_web_search", "name": "deepseek_web_search"},
                {"type": "deepseek_read_url", "name": "deepseek_read_url"},
            ],
            {},
        )
    if p == "dashscope":
        return None, {"enable_search": True}
    return None, {}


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


# 4. 视频处理配置
VIDEO_ASR_ENABLED = _env_bool("VIDEO_ASR_ENABLED", True)
VIDEO_REVIEW_WINDOW_SECONDS = _env_int("VIDEO_REVIEW_WINDOW_SECONDS", 10, min_val=3, max_val=24)
VIDEO_REVIEW_FPS = _env_float("VIDEO_REVIEW_FPS", 1.0, min_val=0.5, max_val=4.0)
VIDEO_ENCODE_CONCURRENCY = _env_int("VIDEO_ENCODE_CONCURRENCY", 4, min_val=1)
VIDEO_VISION_CONCURRENCY = _env_int("VIDEO_VISION_CONCURRENCY", 20, min_val=1)
VIDEO_AUDIO_CONCURRENCY = _env_int("VIDEO_AUDIO_CONCURRENCY", 4, min_val=1)
VIDEO_REQUEST_CONCURRENCY = _env_int("VIDEO_REQUEST_CONCURRENCY", 2, min_val=1)
VIDEO_MAX_DURATION_SECONDS = _env_int("VIDEO_MAX_DURATION_SECONDS", 3600, min_val=60)
VIDEO_CACHE_DIR = DATA_DIR / "video_cache"
FFMPEG_PATH = os.getenv("FFMPEG_PATH", "")
FFPROBE_PATH = os.getenv("FFPROBE_PATH", "")

# 5. 数据存储与 MySQL 配置
LINGHU_STORE = os.getenv("LINGHU_STORE", "sqlite")
LINGHU_DB_HOST = os.getenv("LINGHU_DB_HOST", "")
LINGHU_DB_PORT = _env_int("LINGHU_DB_PORT", 3306, min_val=1, max_val=65535)
LINGHU_DB_USER = os.getenv("LINGHU_DB_USER", "")
LINGHU_DB_PASSWORD = os.getenv("LINGHU_DB_PASSWORD", "")
LINGHU_DB_NAME = os.getenv("LINGHU_DB_NAME", "")
DB_PATH = _resolve_path(os.getenv("DB_PATH") or "", "data/geo.db")

# 6. 用户认证与管理员初始化配置
AUTH_SECRET_KEY = os.getenv("AUTH_SECRET_KEY") or "geo-video-auth-secret-key-2026"
AUTH_TOKEN_EXPIRE_HOURS = _env_int("AUTH_TOKEN_EXPIRE_HOURS", 168, min_val=1)
ADMIN_USERNAME = (os.getenv("ADMIN_USERNAME") or "admin").strip() or "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD") or "123456"

# 7. 爬虫服务间回调、拉取与提交配置
CRAWLER_CALLBACK_API_KEY = (os.getenv("CRAWLER_CALLBACK_API_KEY") or "").strip()
CRAWLER_DOUBAO_TASK_URL = (
    os.getenv("CRAWLER_DOUBAO_TASK_URL") or "http://101.42.223.208:23301/geo_spider/api/crawl/task"
).strip()
CRAWLER_DOUBAO_PHONE = (os.getenv("CRAWLER_DOUBAO_PHONE") or "").strip()
CRAWLER_DOUBAO_LOGIN_ID = (os.getenv("CRAWLER_DOUBAO_LOGIN_ID") or CRAWLER_DOUBAO_PHONE or "").strip()
CRAWLER_DOUBAO_LOGIN_PWD = os.getenv("CRAWLER_DOUBAO_LOGIN_PWD") or ""
CRAWLER_DOUBAO_PLATFORM = (os.getenv("CRAWLER_DOUBAO_PLATFORM") or "doubao_app").strip()
CRAWLER_DOUBAO_CRAWL_MODE = _env_int("CRAWLER_DOUBAO_CRAWL_MODE", 0, min_val=0)
CRAWLER_DOUBAO_WEB_SEARCH = _env_int("CRAWLER_DOUBAO_WEB_SEARCH", 1, min_val=0)
CRAWLER_DOUBAO_PROXY_SERVER = (os.getenv("CRAWLER_DOUBAO_PROXY_SERVER") or "").strip()
CRAWLER_DOUBAO_PROXY_USERNAME = (os.getenv("CRAWLER_DOUBAO_PROXY_USERNAME") or "").strip()
CRAWLER_DOUBAO_PROXY_PASSWORD = os.getenv("CRAWLER_DOUBAO_PROXY_PASSWORD") or ""
CRAWLER_WEBHOOK_URL = (os.getenv("CRAWLER_WEBHOOK_URL") or "").strip()
CRAWLER_DOUYIN_STATS_URL = (
    os.getenv("CRAWLER_DOUYIN_STATS_URL") or "http://101.42.223.208:23320/api/v1/douyin/video/stats"
).strip()
CRAWLER_DOUYIN_STATS_API_KEY = (os.getenv("CRAWLER_DOUYIN_STATS_API_KEY") or "").strip()
CRAWLER_B_FETCH_CONCURRENCY = _env_int("CRAWLER_B_FETCH_CONCURRENCY", 4, min_val=1, max_val=8)
CRAWLER_MEDIA_DIR = DATA_DIR / "crawler_media"
