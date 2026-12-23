"""DeepSeek 联网搜索（chat-completions + ``deepseek_web_search`` 工具）。

区域自然概要和县乡联络方式共用同一个客户端：请求只发公开行政区/类别词，
不发送企业内部信息；返回正文与引用 URL，引用只作为线索，最终数据仍须抓原文核对。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx


@dataclass(frozen=True)
class SearchSettings:
    api_key: str = field(repr=False)
    base_url: str
    model: str = "deepseek-flash"
    timeout: float = 120.0

    def __post_init__(self):
        parsed = urlparse(self.base_url)
        # Public DeepSeek endpoints must use HTTPS. A local proxy may expose the
        # same API over loopback HTTP (the packaged .env points at 127.0.0.1).
        loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if not parsed.hostname or not (
                parsed.scheme == "https" or (parsed.scheme == "http" and loopback)):
            raise ValueError("deepseek_base_url_invalid")
        if not self.api_key.strip():
            raise ValueError("deepseek_api_key_missing")
        if not self.model.strip():
            raise ValueError("deepseek_model_missing")

    @classmethod
    def from_env(cls):
        return cls(
            api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            model=os.getenv("CHAT_MODEL", "deepseek-flash").strip(),
            timeout=float(os.getenv("DEEPSEEK_TIMEOUT", "120")),
        )


@dataclass
class SearchResult:
    content: str
    citations: list[str]
    usage: dict
    raw: dict


def _citation_urls(data: dict) -> list[str]:
    """Collect annotations, server tool sources and legacy citation fields."""
    urls = []
    for choice in data.get("choices") or []:
        message = choice.get("message") or {}
        for annotation in message.get("annotations") or []:
            citation = annotation.get("url_citation") if isinstance(annotation, dict) else None
            if isinstance(citation, dict) and isinstance(citation.get("url"), str):
                urls.append(citation["url"])
        # Some DeepSeek-compatible gateways return web sources only under
        # server_tool_calls[].action.sources or server_tool_calls[].calls[].sources.
        for tool_call in message.get("server_tool_calls") or []:
            action = (tool_call or {}).get("action") or {}
            groups = [action.get("sources") or []]
            for call in (tool_call or {}).get("calls") or []:
                groups.append((call or {}).get("sources") or [])
                groups.append(((call or {}).get("action") or {}).get("sources") or [])
            for sources in groups:
                for source in sources:
                    if isinstance(source, dict) and isinstance(source.get("url"), str):
                        urls.append(source["url"])
    for url in data.get("citations") or []:
        if isinstance(url, str):
            urls.append(url)
    for item in data.get("search_results") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            urls.append(item["url"])
    unique = []
    for url in urls:
        url = url.split("#", 1)[0].strip()
        if url and url not in unique:
            unique.append(url)
    return unique


def search_deepseek(prompt: str, settings: SearchSettings, *,
                    max_tokens: int = 3000) -> SearchResult:
    """One web-search chat call. 404 on /chat/completions retries /v1/chat/completions."""
    payload = {
        "model": settings.model,
        "stream": False,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
        "tools": [{"type": "deepseek_web_search"}],
    }
    headers = {"Authorization": "Bearer " + settings.api_key}
    with httpx.Client(timeout=settings.timeout, trust_env=False) as client:
        for path in ("/chat/completions", "/v1/chat/completions"):
            response = client.post(settings.base_url + path, json=payload, headers=headers)
            if response.status_code == 404 and path == "/chat/completions":
                continue
            response.raise_for_status()
            break
    data = response.json()
    message = (data.get("choices") or [{}])[0].get("message") or {}
    # Some gateways put the final answer in reasoning_content and leave content
    # empty; keep the answer rather than treating a successful search as empty.
    content = (message.get("content") or message.get("reasoning_content") or "").strip()
    return SearchResult(content=content, citations=_citation_urls(data),
                        usage=data.get("usage") or {}, raw=data)


def extract_json(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("json_not_found")
    return json.loads(text[start:end + 1])
