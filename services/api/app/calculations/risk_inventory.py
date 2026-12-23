"""Derive a conservative HJ 941-2018 inventory from documented waste storage.

Small enterprises often document only a hazardous-waste storage room and its
design capacity, not an annual-maximum inventory.  The design capacity is a
valid *upper bound* on the mass that can be present: actual stored mass cannot
exceed it.  A Q calculated from upper bounds below 1 therefore proves Q0;
a bound at or above 1 is inconclusive and must not be written as a grade.

Derivation is deliberately narrow:
* it runs only when no explicit ``risk_substances`` inventory exists;
* it uses hazardous-waste storage rooms and identified hazardous wastes;
* it never substitutes product, material or historical quantities.
"""
from __future__ import annotations

import re

from app.enterprise_facts.schemas import Fact, FactField, FactSet, Record
from .store import convert, digest

_HAZARD_WAREHOUSE = re.compile(r"危险废物|危废|危险固废")
_HAZARDOUS_WASTE = re.compile(r"废机油|废润滑油|废油")
_NON_CURRENT = re.compile(r"拟建|拟设|拟配|计划建设|计划配备")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def _canonical_waste_name(name: str) -> str:
    """Collapse OCR variants such as 危险废物（废机油）to the substance name."""
    compact = re.sub(r"\s+", "", name)
    for substance in ("废机油", "废润滑油", "废油"):
        if substance in compact:
            return substance
    if "机油" in compact:
        return "废机油"
    if "润滑油" in compact:
        return "废润滑油"
    return compact


def _text(record: Record, name: str) -> str:
    field = record.fields.get(name)
    value = field.value if field is not None else None
    return "" if value is None else str(value).strip()


def _candidate(record: Record, name: str):
    field = record.fields.get(name)
    if field is None or len(field.candidates) != 1:
        return None
    return field.candidates[0]


def _capacity_t(record: Record) -> tuple[float, object] | tuple[None, None]:
    field = record.fields.get("max_storage")
    if field is None or field.value is None:
        return None, None
    try:
        return convert(field.value, field.unit, "mass_t"), field
    except (TypeError, ValueError, OverflowError):
        return None, None


def _warehouse_capacity(facts: FactSet) -> tuple[float, list]:
    """Return the summed hazardous-waste storage capacity and its evidence."""
    total, evidence = 0.0, []
    for record in getattr(facts, "warehouses", []) or []:
        label = _compact(" ".join(_text(record, name) for name in
                                  ("name", "materials", "description", "location")))
        if not _HAZARD_WAREHOUSE.search(label) or _NON_CURRENT.search(label):
            continue
        capacity, _storage_field = _capacity_t(record)
        if capacity is None or capacity <= 0:
            continue
        total += capacity
        candidate = _candidate(record, "max_storage")
        if candidate is not None:
            evidence.extend(candidate.evidence)
    return total, evidence


def _hazardous_wastes(facts: FactSet) -> list[tuple[str, list]]:
    found, seen = [], set()
    for record in getattr(facts, "wastes", []) or []:
        raw_name = re.sub(r"\s+", "", _text(record, "name"))
        category = _text(record, "hw_category")
        code = _text(record, "code")
        if not raw_name or not (_HAZARDOUS_WASTE.search(raw_name)
                                or re.search(r"HW\d{2}", category + " " + code, re.I)):
            continue
        name = _canonical_waste_name(raw_name)
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        candidate = _candidate(record, "name")
        found.append((name, list(candidate.evidence) if candidate is not None else []))
    return found


def _fact(*, path: str, record_id: str, value, raw: str, unit, evidence,
          subject_id: str, issues: list[str], basis: str) -> Fact:
    return Fact(
        fact_id="derived-" + digest([path, record_id, raw, basis])[:24],
        field_path=path, record_id=record_id, value=value, raw=raw, unit=unit,
        subject_id=subject_id, status="needs_review", method="derived",
        implementation_status="existing", evidence=evidence, issues=issues)


def _field(value, unit, candidates: list[Fact], issues: list[str]) -> FactField:
    return FactField(value=value, unit=unit, status="needs_review",
                     candidates=candidates, issues=issues)


def derive_risk_inventory(facts: FactSet) -> list[Record]:
    """Build risk-substance records from hazardous-waste storage capacity."""
    if getattr(facts, "risk_substances", None):
        return []
    capacity, storage_evidence = _warehouse_capacity(facts)
    if capacity <= 0 or not storage_evidence:
        return []
    records = []
    for name, name_evidence in _hazardous_wastes(facts):
        evidence, seen = [], set()
        for item in [*name_evidence, *storage_evidence]:
            key = (item.document_id, item.block_id, item.start, item.end, item.quote)
            if key not in seen:
                seen.add(key)
                evidence.append(item)
        if not evidence:
            continue
        record_id = "derived-" + digest([facts.task_id, name, capacity])[:24]
        basis = (f"按危险废物暂存设施设计最大贮存容量合计{capacity:g}t作为最大存在量上限；"
                 "实际最大存在量不得超过该容量，须按危废入库台账核定。"
                 "临界量由HJ 941-2018附录A按物质名称解析。")
        issues = ["derived_capacity_upper_bound", "time_unknown"]
        records.append(Record(record_id=record_id, collection="risk_substances", fields={
            "name": _field(name, None, [
                _fact(path="risk_substances.name", record_id=record_id, value=name,
                      raw=name, unit=None, evidence=evidence,
                      subject_id=facts.target_subject_id, issues=list(issues), basis=basis)],
                list(issues)),
            "mass_t": _field(capacity, "t", [
                _fact(path="risk_substances.mass_t", record_id=record_id, value=capacity,
                      raw=f"{capacity:g}", unit="t", evidence=evidence,
                      subject_id=facts.target_subject_id, issues=list(issues), basis=basis)],
                list(issues)),
            "basis": _field(basis, None, [
                _fact(path="risk_substances.basis", record_id=record_id, value=basis,
                      raw=basis, unit=None, evidence=evidence,
                      subject_id=facts.target_subject_id, issues=list(issues), basis=basis)],
                list(issues)),
        }))
    return records


def with_derived_risk_inventory(facts: FactSet) -> FactSet:
    """Return a fact-set copy with derived inventory, or the original."""
    records = derive_risk_inventory(facts)
    if not records:
        return facts
    return facts.model_copy(deep=True, update={
        "risk_substances": [*(getattr(facts, "risk_substances", []) or []), *records]})
