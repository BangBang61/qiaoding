"""Typed contracts for the traceable reference-material workflow."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.0"
MATERIAL_SCHEMA_VERSION = "1.1"
PARSER_VERSION = "1.0"
TOPICS = (
    "编制目的", "编制依据", "适用范围", "预案体系", "工作原则", "企业概况", "风险评估",
    "组织职责", "预防预警", "信息报告", "应急响应", "应急处置", "应急监测", "应急保障",
    "善后恢复", "培训演练", "预案管理", "其他",
)
TOPIC_ALIASES = {"应急原则": "工作原则", "响应程序": "应急响应", "岗位职责": "组织职责", "培训与演练": "培训演练"}
Category = Literal["general_material", "enterprise_case", "uncertain"]


def normalize_topic(value: str) -> str:
    topic = value.strip()
    topic = TOPIC_ALIASES.get(topic, topic)
    if topic not in TOPICS:
        raise ValueError(f"未知素材标签: {value!r}")
    return topic


class Issue(BaseModel):
    code: str
    block_ids: list[str] = Field(default_factory=list)
    message: str
    severity: Literal["info", "warning", "error"] = "warning"
    affects_completeness: bool = False


class ImageReference(BaseModel):
    relationship_id: str
    part_path: str | None = None
    position: int
    status: Literal["unrecognized"] = "unrecognized"


class TableCell(BaseModel):
    cell_id: str
    text: str
    grid_column: int
    colspan: int = 1
    vertical_merge: Literal["restart", "continue"] | None = None
    merge_anchor: str | None = None


class TableRow(BaseModel):
    grid_before: int = 0
    grid_after: int = 0
    cells: list[TableCell] = Field(default_factory=list)


class TableData(BaseModel):
    table_id: str
    rows: list[TableRow] = Field(default_factory=list)
    parent_cell: str | None = None
    # 源表 w:tblGrid 的列宽（twips）。复用表导出时沿用这组比例，
    # 不再按内容重新分配；旧 JSON 没有该字段时为空列表。
    grid_cols: list[int] = Field(default_factory=list)


class Section(BaseModel):
    section_id: str
    title: str
    level: int
    parent_id: str | None = None


class Block(BaseModel):
    block_id: str
    order: int
    kind: Literal["paragraph", "table"]
    section_ids: list[str] = Field(default_factory=list)
    section_path: list[str] = Field(default_factory=list)
    text: str
    table: TableData | None = None
    images: list[ImageReference] = Field(default_factory=list)
    position: dict[str, int | str] = Field(default_factory=dict)


class ParsedReport(BaseModel):
    schema_version: str = SCHEMA_VERSION
    parser_version: str = PARSER_VERSION
    document_id: str
    filename: str
    images_excluded: bool = False
    sections: list[Section] = Field(default_factory=list)
    blocks: list[Block] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)

    @model_validator(mode='after')
    def normalize_extracted_unicode(self):
        from .unicode_text import normalize_report
        return normalize_report(self)


class SourceSpan(BaseModel):
    block_id: str
    start: int
    end: int


class Unit(BaseModel):
    unit_id: str
    section_ids: list[str] = Field(default_factory=list)
    section_path: list[str] = Field(default_factory=list)
    block_ids: list[str]
    source_spans: list[SourceSpan] = Field(default_factory=list)
    context_block_ids: list[str] = Field(default_factory=list)
    content: str


class Coverage(BaseModel):
    block_id: str
    start: int
    end: int
    unit_id: str | None = None
    status: Literal["pending", "extracted", "skipped", "failed"] = "pending"
    reason: str | None = None


class UnitBatch(BaseModel):
    units: list[Unit] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    coverage: list[Coverage] = Field(default_factory=list)


class Quote(BaseModel):
    block_id: str
    start: int
    end: int
    text: str


class MaterialSource(BaseModel):
    document_id: str
    filename: str
    unit_id: str
    block_ids: list[str]
    quotes: list[Quote] = Field(default_factory=list)


class Material(BaseModel):
    id: str
    title: str
    section_ids: list[str] = Field(default_factory=list)
    section_path: list[str] = Field(default_factory=list)
    topic: str
    category: Category
    original_text: str
    usage_note: str = ""
    enterprise_specific_items: list[str] = Field(default_factory=list)
    applicability_limits: list[str] = Field(default_factory=list)
    sources: list[MaterialSource] = Field(default_factory=list)
    status: Literal["needs_review"] = "needs_review"


class ExtractionResult(BaseModel):
    unit_id: str
    materials: list[Material] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    coverage: list[Coverage] = Field(default_factory=list)


class RunInfo(BaseModel):
    run_id: str
    run_mode: Literal["extract", "parse_only"]
    model_id: str | None = None
    prompt_version: str | None = None
    selected_section_id: str | None = None
    started_at: str
    finished_at: str


class BlockCoverage(BaseModel):
    block_id: str
    status: Literal["extracted", "skipped", "failed", "partial"]
    reasons: list[str] = Field(default_factory=list)


class BuildSummary(BaseModel):
    run_mode: Literal["extract", "parse_only"]
    run_status: Literal["complete", "partial"]
    material_count: int = 0
    issue_count: int = 0
    coverage_counts: dict[str, int] = Field(default_factory=dict)


class ModelQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_id: str
    text: str


class ModelMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    topic: str
    category: Category
    quotes: list[ModelQuote]
    usage_note: str = ""
    enterprise_specific_items: list[str] = Field(default_factory=list)
    applicability_limits: list[str] = Field(default_factory=list)


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    materials: list[ModelMaterial]
    skip_reason: str | None = None
