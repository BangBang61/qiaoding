"""Data models shared by the CLI and backend integration."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

KIND_ALIASES = {
    "村庄": "village", "村": "village",
    "居民区": "residential", "小区": "residential", "住宅": "residential",
    "学校": "school", "幼儿园": "school", "中学": "school", "小学": "school",
    "企业": "enterprise", "公司": "enterprise",
    "河流": "river", "河": "river",
    "水库": "reservoir",
}

VALID_KINDS = {"village", "residential", "school", "enterprise", "river", "reservoir", "other"}


def normalize_kind(value: str) -> str:
    text = str(value or "").strip()
    return KIND_ALIASES.get(text, text if text in VALID_KINDS else "other")


@dataclass
class ReceptorQuery:
    name: str
    kind: str
    county: str
    town: str | None = None
    current_value: str | None = None
    query: str | None = None

    def __post_init__(self):
        self.name = str(self.name or "").strip()
        self.kind = normalize_kind(self.kind)
        self.county = str(self.county or "").strip()
        if not self.name or not self.county:
            raise ValueError("name 和 county 不能为空")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScaleResult:
    name: str
    kind: str
    county: str
    found: bool = False
    value: float | int | None = None
    zero_value: bool = False
    estimated: bool = False
    value_basis: str = ""
    unit: str = ""
    metric: str = ""
    year: int | None = None
    source_url: str = ""
    title: str = ""
    authority: int | None = None
    date: str | None = None
    confidence: str = "low"
    reason: str = ""
    query: str = ""
    current_value: str | None = None
    diff_pct: float | None = None
    result_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
