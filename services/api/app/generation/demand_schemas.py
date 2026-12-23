"""Validated demand, evidence and preparation contracts.

Evidence satisfaction and human approval are deliberately independent states.
Review record references must be checked against the repository by the caller;
these contracts never manufacture an approval from a successful match.
"""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints, model_validator

from app.enterprise_facts.schemas import StrictModel

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ReviewStatus = Literal["pending", "approved"]
DemandKind = Literal["enterprise_fact", "plan_measure", "legal_general", "derived_value", "figure_requirement"]
MatchStatus = Literal["matched", "partial", "conflict", "unresolved", "not_found", "unverifiable", "not_applicable"]


def _finite(value: JsonValue) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite numbers are not evidence values")
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, list):
        for item in value:
            _finite(item)


def _unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate {label}")


class RequirementOrigin(StrictModel):
    kind: Literal["catalog", "retrieval", "stage", "stage_requirement", "knowledge", "calculation", "human"]
    source_id: Identifier
    source_hash: str | None = None
    quote: str | None = None
    reason: str | None = None


class ObjectSelector(StrictModel):
    name: Identifier | None = None
    object_key: Identifier | None = None
    record_id: Identifier | None = None
    id: Identifier | None = None
    aliases: list[Identifier] = Field(default_factory=list)
    role: str | None = None


class RequirementScope(StrictModel):
    site_id: Identifier | None = None
    as_of: str | None = None
    quantity_scope: str | None = None
    implementation_status: Literal["existing", "planned", "required", "reported", "unknown"] | None = None


class Requirement(StrictModel):
    id: Identifier
    stage_keys: list[Identifier] = Field(min_length=1)
    kind: DemandKind
    object_type: Identifier
    object_selector: ObjectSelector
    property_key: Identifier
    field_path: Identifier | None = None
    required: bool
    critical: bool
    applicability: Literal["applicable", "not_applicable", "unknown"]
    applicability_reason: str | None = None
    applicability_source_ids: list[Identifier] = Field(default_factory=list)
    scope: RequirementScope
    expected_dimension: Identifier | None = None
    expected_unit: Identifier | None = None
    origins: list[RequirementOrigin] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_requirement(self):
        _unique(self.stage_keys, "stage keys")
        if self.applicability == "not_applicable" and (
            not self.applicability_reason or not self.applicability_reason.strip()
            or not self.applicability_source_ids
        ):
            raise ValueError("not_applicable requires a reason and source references")
        return self


class SearchCoverage(StrictModel):
    status: Literal["not_searched", "selected_blocks_searched", "limited", "parse_incomplete"] = "not_searched"
    searched_block_ids: list[Identifier] = Field(default_factory=list)
    selected_block_ids: list[Identifier] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_coverage(self):
        _unique(self.searched_block_ids, "searched block IDs")
        if self.status == "not_searched" and self.searched_block_ids:
            raise ValueError("not_searched cannot contain searched blocks")
        if self.status == "selected_blocks_searched" and not self.searched_block_ids:
            raise ValueError("searched coverage requires block references")
        return self


class DemandMatch(StrictModel):
    requirement_id: Identifier
    status: MatchStatus
    fact_ids: list[Identifier] = Field(default_factory=list)
    evidence_ids: list[Identifier] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    review_status: ReviewStatus = "pending"
    review_record_ids: list[Identifier] = Field(default_factory=list)
    search_coverage: SearchCoverage = Field(default_factory=SearchCoverage)

    @model_validator(mode="after")
    def validate_match(self):
        _unique(self.fact_ids, "fact IDs")
        _unique(self.evidence_ids, "evidence IDs")
        if self.status == "matched" and (not self.fact_ids or not self.evidence_ids):
            raise ValueError("matched requires facts and evidence")
        if self.status == "not_found" and not self.search_coverage.searched_block_ids:
            raise ValueError("not_found requires recorded block search coverage")
        if self.review_status == "approved" and not self.review_record_ids:
            raise ValueError("approved requires actual human review record references")
        return self


class OverlayFact(StrictModel):
    fact_id: Identifier
    requirement_ids: list[Identifier] = Field(min_length=1)
    enterprise_id: Identifier
    object_key: Identifier
    property_key: Identifier
    field_path: Identifier | None
    raw: str
    value: JsonValue
    unit: str | None
    as_of: str | None
    site_id: str | None
    quantity_scope: str | None
    implementation_status: Literal["existing", "planned", "required", "reported", "unknown"]
    evidence_ids: list[Identifier] = Field(min_length=1)
    review_status: ReviewStatus = "pending"
    review_record_ids: list[Identifier] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_overlay(self):
        _finite(self.value)
        _unique(self.requirement_ids, "requirement IDs")
        _unique(self.evidence_ids, "evidence IDs")
        if self.review_status == "approved" and not self.review_record_ids:
            raise ValueError("approved requires actual human review record references")
        return self


class RetrievalFragment(StrictModel):
    id: Identifier
    text: str
    sha256: str | None = None
    source_id: str | None = None


class RetrievalSnapshot(StrictModel):
    query: str = ""
    fragments: list[RetrievalFragment] = Field(default_factory=list)
    selected_ids: list[Identifier] = Field(default_factory=list)
    version: str | None = None
    response: JsonValue = None
    issues: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_response(self):
        _finite(self.response)
        return self


class FactView(StrictModel):
    fact_ids: list[Identifier] = Field(default_factory=list)
    evidence_ids: list[Identifier] = Field(default_factory=list)
    overlay: list[OverlayFact] = Field(default_factory=list)
    text: str = ""
    budget_omitted: list[Identifier] = Field(default_factory=list)


class PreparationIssue(StrictModel):
    code: Identifier
    message: str = ""
    requirement_ids: list[Identifier] = Field(default_factory=list)
    source_ids: list[Identifier] = Field(default_factory=list)


class DemandSet(StrictModel):
    requirements: list[Requirement]
    version: Identifier

    @model_validator(mode="after")
    def validate_unique_ids(self):
        _unique([r.id for r in self.requirements], "requirement IDs")
        return self


class StagePreparation(StrictModel):
    stage_key: Identifier
    requirements: list[Requirement]
    retrieval: RetrievalSnapshot
    matches: list[DemandMatch]
    fact_view: FactView
    frozen_version: Identifier
    readiness: Literal["ready", "draft_with_gaps", "blocked"]
    issues: list[PreparationIssue]

    @model_validator(mode="after")
    def validate_requirement_matches(self):
        requirement_ids = [r.id for r in self.requirements]
        match_ids = [m.requirement_id for m in self.matches]
        _unique(requirement_ids, "requirement IDs")
        _unique(match_ids, "match requirement IDs")
        if set(requirement_ids) != set(match_ids):
            raise ValueError("each requirement must have exactly one match")
        if any(self.stage_key not in r.stage_keys for r in self.requirements):
            raise ValueError("requirement does not belong to this stage")
        return self
