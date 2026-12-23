"""Task bindings, source evidence and conservative fact states."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Subject(StrictModel):
    subject_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)


class DocumentBinding(StrictModel):
    path: str = Field(min_length=1)
    document_role: Literal["target_material", "reference_template", "general_reference", "unassigned"]
    subject_id: str | None
    material_as_of: date | None
    version: str = Field(min_length=1)
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class TaskConfig(StrictModel):
    task_id: str = Field(min_length=1)
    target_subject_id: str
    report_as_of: date | None
    subjects: list[Subject] = Field(min_length=1)
    documents: list[DocumentBinding] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_bindings(self):
        ids = [s.subject_id for s in self.subjects]
        if len(set(ids)) != len(ids) or self.target_subject_id not in ids:
            raise ValueError("目标主体必须登记且主体 ID 唯一")
        names = [name.strip() for s in self.subjects for name in [s.name, *s.aliases]]
        if any(not n for n in names) or len(names) != len(set(names)):
            raise ValueError("企业名称和确认别名必须非空且不能歧义")
        paths = [d.path.replace("\\", "/").casefold() for d in self.documents]
        if len(paths) != len(set(paths)):
            raise ValueError("同一材料不能重复绑定")
        for document in self.documents:
            if document.subject_id is not None and document.subject_id not in ids:
                raise ValueError("材料主体未登记")
            if document.document_role == "target_material" and document.subject_id is None:
                raise ValueError("目标材料必须绑定主体")
        return self

    @property
    def target(self) -> Subject:
        return next(s for s in self.subjects if s.subject_id == self.target_subject_id)


class Evidence(StrictModel):
    document_id: str
    filename: str
    parser_version: str
    section_path: list[str]
    block_id: str
    paragraph_id: str | None = None
    page: int | None = Field(default=None, ge=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    quote: str
    table_id: str | None = None
    row: int | None = Field(default=None, ge=1)
    grid_column: int | None = Field(default=None, ge=1)
    cell_id: str | None = None
    merge_anchor: str | None = None
    inherited_from: str | None = None


FactStatus = Literal["candidate", "resolved", "derived", "explicit_none", "missing", "not_applicable", "conflict", "needs_review"]
Value = str | bool | int | float | dict | None


class Fact(StrictModel):
    fact_id: str
    field_path: str
    record_id: str | None = None
    value: Value = None
    raw: str
    unit: str | None = None
    time_basis: str | None = None
    quantity_scope: str | None = None
    subject_id: str | None
    site_id: str | None = None
    as_of: str | None = None
    status: FactStatus = "candidate"
    method: Literal["rule", "model", "derived", "web", "user"] = "rule"
    implementation_status: Literal["existing", "planned", "required", "reported", "unknown"] = "unknown"
    normalization: dict | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class FactField(StrictModel):
    value: Value = None
    unit: str | None = None
    status: FactStatus = "missing"
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Fact] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class Record(StrictModel):
    record_id: str
    collection: str
    fields: dict[str, FactField]


class BlockCoverage(StrictModel):
    document_id: str
    block_id: str
    status: Literal["rules_extracted", "not_extracted", "skipped", "failed"]
    reason: str | None = None
    model_status: Literal["not_requested", "processed", "failed", "limited", "skipped"] = "not_requested"


class RuleResult(StrictModel):
    candidates: list[Fact] = Field(default_factory=list)
    coverage: list[BlockCoverage] = Field(default_factory=list)
    issues: list[dict] = Field(default_factory=list)


class FactSet(StrictModel):
    schema_version: str = "1.1"
    task_id: str
    target_subject_id: str
    report_as_of: str | None
    subjects: list[Subject]
    documents: list[dict] = Field(default_factory=list)
    source_materials: list[dict] = Field(default_factory=list)
    equipment: list[Record] = Field(default_factory=list)
    rectifications: list[Record] = Field(default_factory=list)
    drills: list[Record] = Field(default_factory=list)
    company: dict[str, FactField] = Field(default_factory=dict)
    projects: list[Record] = Field(default_factory=list)
    products: list[Record] = Field(default_factory=list)
    materials: list[Record] = Field(default_factory=list)
    processes: list[Record] = Field(default_factory=list)
    tanks: list[Record] = Field(default_factory=list)
    warehouses: list[Record] = Field(default_factory=list)
    wastes: list[Record] = Field(default_factory=list)
    receptors: list[Record] = Field(default_factory=list)
    environmental_facilities: list[Record] = Field(default_factory=list)
    drainage_connections: list[Record] = Field(default_factory=list)
    prevention_measures: list[Record] = Field(default_factory=list)
    emergency_people: list[Record] = Field(default_factory=list)
    external_contacts: list[Record] = Field(default_factory=list)
    resources: list[Record] = Field(default_factory=list)
    source_assertions: list[Record] = Field(default_factory=list)
    risk_scenarios: list[Record] = Field(default_factory=list)
    risk_pathways: list[Record] = Field(default_factory=list)
    response_levels: list[Record] = Field(default_factory=list)
    leak_controls: list[Record] = Field(default_factory=list)
    monitoring_plans: list[Record] = Field(default_factory=list)
    aftercare: list[Record] = Field(default_factory=list)
    site_plans: list[Record] = Field(default_factory=list)
    extensions: list[Record] = Field(default_factory=list)
    reported_totals: list[Record] = Field(default_factory=list)
    risk_assessments: list[Record] = Field(default_factory=list)
    risk_substances: list[Record] = Field(default_factory=list)
    risk_scores: list[Record] = Field(default_factory=list)
    issues: list[dict] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    unresolved_candidates: list[Fact] = Field(default_factory=list)
    coverage: list[BlockCoverage] = Field(default_factory=list)
    run: dict = Field(default_factory=dict)
