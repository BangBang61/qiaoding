"""平面图落点配置：直接复用后端环境变量，不再自找 .env 文件。

后端进程启动时已通过 ``app.config.load_dotenv`` 读取 .env；这里只负责取
模型名/地址/密钥，以及落点流程的开关和参数。
"""
from __future__ import annotations

import os

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MAX_EDGE = 1600
DEFAULT_PASSES = 2
DEFAULT_TIMEOUT = 180.0

_BASE_STEMS = ("plan-base", "planpoint-base", "平面底图", "厂区平面图")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")


def enabled() -> bool:
    return os.getenv("PLANPOINT_ENABLED", "1").strip().lower() not in ("0", "false", "no", "")


def model_name(override: str | None = None) -> str:
    value = (override or os.getenv("PLANPOINT_MODEL", "").strip()
             or os.getenv("CHAT_MODEL", "").strip() or DEFAULT_MODEL)
    return value.strip()


def api_base(override: str | None = None) -> str:
    value = (override or os.getenv("DEEPSEEK_BASE_URL", "").strip()
             or DEFAULT_BASE_URL).rstrip("/")
    return value


def api_key() -> str:
    return os.getenv("DEEPSEEK_API_KEY", "").strip()


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def max_edge() -> int:
    return _env_int("PLANPOINT_MAX_EDGE", DEFAULT_MAX_EDGE, minimum=400, maximum=4096)


def passes() -> int:
    return _env_int("PLANPOINT_PASSES", DEFAULT_PASSES, minimum=1, maximum=3)


def timeout() -> float:
    return _env_float("PLANPOINT_TIMEOUT", DEFAULT_TIMEOUT, minimum=5.0, maximum=600.0)


def base_image_override() -> str:
    return os.getenv("PLANPOINT_BASE_IMAGE", "").strip()
