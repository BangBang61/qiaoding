"""DeepSeek Search API client (standalone, no backend imports)."""
from __future__ import annotations

from typing import Any

import httpx

from .config import Settings


class SearchError(RuntimeError):
    pass


class DeepSeekSearchClient:
    def __init__(self, settings: Settings, *, client: httpx.Client | None = None):
        self.settings = settings
        self._client = client

    def search(self, query: str, *, count: int | None = None,
               need_content: bool = True) -> dict[str, Any]:
        body = {
            "query": str(query or "").strip(),
            "count": int(count or self.settings.count),
            "need_content": bool(need_content),
            "ori_question": str(query or "").strip(),
        }
        if not body["query"]:
            raise SearchError("query 不能为空")
        url = self.settings.base_url + "/v1/tools/search"
        headers = {"Authorization": f"Bearer {self.settings.api_key}"}
        try:
            if self._client is not None:
                response = self._client.post(url, json=body, headers=headers)
            else:
                response = httpx.post(url, json=body, timeout=self.settings.timeout, headers=headers)
        except httpx.HTTPError as exc:
            raise SearchError(f"search_http_error:{type(exc).__name__}") from None
        if response.status_code >= 400:
            raise SearchError(f"search_http_{response.status_code}:{response.text[:200]}")
        try:
            return response.json()
        except ValueError:
            raise SearchError("search_invalid_json") from None
