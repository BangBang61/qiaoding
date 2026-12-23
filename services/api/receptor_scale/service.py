"""Public service: query -> DeepSeek search -> strict extraction -> ScaleResult."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from pathlib import Path

from .cache import SearchCache
from .config import Settings
from .extract import build_query, extract_scale
from .models import ReceptorQuery, ScaleResult
from .search import DeepSeekSearchClient, SearchError


def diff_pct(current: str | None, value: float | None) -> float | None:
    if current is None or value is None:
        return None
    try:
        base = float(re.sub(r"[^0-9.]", "", str(current)))
    except ValueError:
        return None
    if not base:
        return None
    return round((float(value) - base) / base * 100, 1)


class ReceptorScaleService:
    def __init__(self, settings: Settings, *, search_client=None, cache: SearchCache | None = None):
        self.settings = settings
        self.search_client = search_client or DeepSeekSearchClient(settings)
        self.cache = cache or SearchCache(settings.cache_dir)

    @classmethod
    def from_env(cls) -> "ReceptorScaleService":
        return cls(Settings.from_env())

    def resolve(self, query: ReceptorQuery, *, refresh: bool = False) -> ScaleResult:
        text = build_query(query)
        key = SearchCache.key(query.name, query.kind, query.county, text)
        payload = None if refresh else self.cache.load(key)
        if payload is None:
            try:
                search_data = self.search_client.search(text)
            except SearchError as exc:
                return ScaleResult(name=query.name, kind=query.kind, county=query.county,
                                   query=text, current_value=query.current_value,
                                   found=False, confidence="low", reason=str(exc))
            results = search_data.get("results") or []
            extracted = extract_scale(self.settings, query, results)
            payload = {"search": search_data, "extract": extracted}
            self.cache.save(key, payload)
        else:
            results = (payload.get("search") or {}).get("results") or []
            extracted = payload.get("extract") or {}

        value = extracted.get("value")
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return ScaleResult(
            name=query.name, kind=query.kind, county=query.county,
            found=bool(extracted.get("found")),
            value=value,
            zero_value=bool(extracted.get("zero_value")),
            estimated=bool(extracted.get("estimated")),
            value_basis=str(extracted.get("value_basis") or ""),
            unit=str(extracted.get("unit") or ""),
            metric=str(extracted.get("metric") or ""),
            year=extracted.get("year"),
            source_url=str(extracted.get("source_url") or ""),
            title=str(extracted.get("title") or ""),
            authority=extracted.get("authority"),
            date=extracted.get("date"),
            confidence=str(extracted.get("confidence") or "low"),
            reason=str(extracted.get("reason") or ""),
            query=text, current_value=query.current_value,
            diff_pct=diff_pct(query.current_value, extracted.get("value")),
            result_count=len(results),
        )

    def batch(self, queries: list[ReceptorQuery], *, refresh: bool = False,
              sleep: float = 0.8) -> list[ScaleResult]:
        output = []
        for index, query in enumerate(queries):
            output.append(self.resolve(query, refresh=refresh))
            if sleep and index + 1 < len(queries):
                time.sleep(sleep)
        return output
