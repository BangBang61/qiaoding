"""Optional extraction-model configuration shared by fact and reference modules."""
from dataclasses import dataclass, field
import math
import os
from urllib.parse import urlparse


@dataclass(frozen=True)
class ExtractionChatSettings:
    api_key: str = field(repr=False)
    base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"
    timeout: float = 90.0

    @classmethod
    def from_env(cls):
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        base = os.getenv("DEEPSEEK_BASE_URL", cls.base_url).strip()
        model = os.getenv("CHAT_MODEL", cls.chat_model).strip()
        timeout = float(os.getenv("MODEL_TIMEOUT_SECONDS", "90"))
        parsed = urlparse(base)
        if not key:
            raise ValueError("可选模型提取需要 DEEPSEEK_API_KEY")
        if (parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password
                or parsed.fragment or any(c.isspace() for c in base)):
            raise ValueError("提取模型地址必须为无凭据的 HTTP(S) 地址")
        if not model or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("提取模型和超时配置无效")
        return cls(key, base, model, timeout)


def create_extraction_model():
    from langchain_openai import ChatOpenAI
    settings = ExtractionChatSettings.from_env()
    return ChatOpenAI(api_key=settings.api_key, base_url=settings.base_url, model=settings.chat_model,
                      temperature=0.1, timeout=settings.timeout, max_retries=1, use_responses_api=False,
                      extra_body={"thinking": {"type": "disabled"}, "max_tokens": 8000})


def create_review_model(model: str | None = None, timeout: float | None = None):
    """AI 审核模型：复用 DeepSeek 连接配置，默认低温度、不重试。

    审核只产出问题报告，不允许改写或补齐正文；不重试是为了避免同一章节
    在超时或限流时被重复计费。模型名可由 AI_REVIEW_MODEL 覆盖。
    """
    from langchain_openai import ChatOpenAI
    settings = ExtractionChatSettings.from_env()
    name = (model or os.getenv("AI_REVIEW_MODEL", "").strip() or settings.chat_model).strip()
    if timeout is None:
        timeout = float(os.getenv("AI_REVIEW_TIMEOUT_SECONDS", "180"))
    if not name or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("AI_REVIEW_MODEL 或 AI_REVIEW_TIMEOUT_SECONDS 配置无效")
    return ChatOpenAI(api_key=settings.api_key, base_url=settings.base_url, model=name,
                      temperature=0.0, timeout=timeout, max_retries=0, use_responses_api=False,
                      extra_body={"thinking": {"type": "disabled"}, "max_tokens": 16000})


def create_figure_model():
    """图件规划模型：DeepSeek 直连，强制 JSON 输出。

    未配置 DEEPSEEK_API_KEY 时返回 None，图件管线落回离线模板默认文案。
    模型名可由 FIGURE_MODEL 覆盖（默认 deepseek-chat，比提取用的 flash 强）。
    """
    import os
    from langchain_openai import ChatOpenAI
    if not os.getenv("DEEPSEEK_API_KEY", "").strip():
        return None
    settings = ExtractionChatSettings.from_env()
    model = os.getenv("FIGURE_MODEL", "deepseek-chat").strip()
    return ChatOpenAI(
        api_key=settings.api_key, base_url=settings.base_url, model=model,
        temperature=0.1, timeout=180, max_retries=1, use_responses_api=False,
        model_kwargs={"response_format": {"type": "json_object"}},
        extra_body={"max_tokens": 8000},
    )
