"""Resolve only validated candidates; conflicts never silently pick a value."""
from __future__ import annotations

import json
import re
from collections import defaultdict

from .registry import (COLLECTIONS, ENTITY_NAME_FIELDS, FIELDS, OPERATIONAL_COLLECTIONS,
                       STATEMENTS, TEMPORAL_COMPANY, clean, is_placeholder_entity_name)
from .schemas import Fact, FactField, FactSet, Record, TaskConfig


INFORMATIONAL = {"legacy_code_label", "reported_total", "time_unknown"}


def _scope(fact: Fact):
    # Canonical fields already unify label aliases; retain semantic qualifiers only.
    scope_text = clean(fact.quantity_scope or "")
    semantic = set(re.findall(r"在岗|外包|全厂|班次|设计|实际|有效|可用|单罐|罐组|总容积", scope_text))
    collection, name = fact.field_path.split(".")
    labels = FIELDS[collection][name].split("|")
    if fact.field_path == "company.credit_code":
        labels += FIELDS["company"]["organization_code"].split("|")
    # Strip only registered labels and recognizable unit expressions. Unknown
    # qualifiers (白班、夜班、班次一…) remain distinct rather than disappearing.
    for label in sorted(labels, key=len, reverse=True):
        label = re.sub(r"[（(][^()（）]*[）)]", "", label)
        scope_text = scope_text.replace(clean(label), "")
    scope_text = re.sub(r"(?:万吨/年|万t/a|kg/a|t/a|m[³3]/h|m[³3²2]|kg|km|t|人|个|套|台)", "", scope_text)
    residual = re.sub(r"[()（）\s/:：]+", "", scope_text)
    quantity_scope = (tuple(sorted(semantic)), residual)
    return fact.subject_id, fact.site_id, fact.as_of, fact.time_basis, quantity_scope, fact.implementation_status


def _value(fact: Fact):
    return json.dumps([fact.value, fact.unit], ensure_ascii=False, sort_keys=True)


def _check(task: TaskConfig, fact: Fact) -> Fact:
    fact = fact.model_copy(deep=True)
    collection, field = fact.field_path.split(".")
    temporal = collection != "company" or field in TEMPORAL_COMPANY
    if temporal:
        if not task.report_as_of or not fact.as_of:
            fact.issues.append("time_unknown")
        elif str(task.report_as_of) != fact.as_of:
            fact.issues.append("historical_or_future_material")
    if fact.subject_id != task.target_subject_id:
        fact.issues.append("foreign_subject")
    if fact.method == "model":
        fact.issues.append("model_semantics_review")
    if collection in OPERATIONAL_COLLECTIONS:
        fact.issues.append("operational_record_review_required")
        fact.implementation_status = "reported"
    if collection in STATEMENTS:
        fact.issues.append("source_statement_applicability_unverified")
    if fact.implementation_status in {"planned", "required"}:
        fact.issues.append("implementation_not_current")
    fact.issues = list(dict.fromkeys(fact.issues))
    if any(issue not in INFORMATIONAL for issue in fact.issues):
        fact.status = "needs_review"
    elif fact.status == "candidate":
        fact.status = "resolved"
    return fact


def _field(facts: list[Fact]) -> FactField:
    if not facts:
        return FactField()
    scopes = defaultdict(set)
    unique = {}
    for fact in facts:
        scopes[_scope(fact)].add(_value(fact))
        key = (_scope(fact), _value(fact))
        if key not in unique:
            unique[key] = fact.model_copy(deep=True)
        else:
            existing = unique[key]
            # Exact model corroboration cannot demote an independently validated rule value.
            if existing.method == "rule" and fact.method == "model":
                for ev in fact.evidence:
                    if ev not in existing.evidence:
                        existing.evidence.append(ev)
                continue
            if existing.method == "model" and fact.method == "rule":
                fact = fact.model_copy(deep=True)
                for ev in existing.evidence:
                    if ev not in fact.evidence:
                        fact.evidence.append(ev)
                unique[key] = fact
                continue
            for ev in fact.evidence:
                if ev not in existing.evidence:
                    existing.evidence.append(ev)
            existing.issues = list(dict.fromkeys(existing.issues + fact.issues))
            if fact.status == "needs_review":
                existing.status = "needs_review"
    candidates = list(unique.values())
    evidence = [ev for f in candidates for ev in f.evidence]
    issues = list(dict.fromkeys(i for f in candidates for i in f.issues))
    if any(len(values) > 1 for values in scopes.values()):
        for fact in candidates:
            fact.status = "conflict"
        return FactField(status="conflict", candidates=candidates, evidence=evidence, issues=[*issues, "conflicting_values"])
    if len(candidates) > 1:
        return FactField(status="needs_review", candidates=candidates, evidence=evidence, issues=[*issues, "multiple_scopes"])
    fact = candidates[0]
    return FactField(value=fact.value, unit=fact.unit, status=fact.status, candidates=candidates, evidence=evidence, issues=issues)


def resolve_facts(task: TaskConfig, candidates: list[Fact]) -> FactSet:
    facts = FactSet(task_id=task.task_id, target_subject_id=task.target_subject_id,
        report_as_of=str(task.report_as_of) if task.report_as_of else None, subjects=task.subjects)
    company, records = defaultdict(list), defaultdict(lambda: defaultdict(list))
    seen = set()
    # A table row whose entity-name cell is 无/空/不涉及/— etc. is a negation,
    # not an entity: drop every candidate of that row (all collections share
    # the same record_id within a source table row).
    placeholder_records = set()
    for candidate in candidates:
        collection, field = candidate.field_path.split(".", 1)
        if field != ENTITY_NAME_FIELDS.get(collection):
            continue
        value = candidate.value if isinstance(candidate.value, str) else candidate.raw
        if is_placeholder_entity_name(value):
            placeholder_records.add((collection, candidate.record_id))
    for candidate in candidates:
        if candidate.fact_id in seen:
            continue
        seen.add(candidate.fact_id)
        candidate = _check(task, candidate)
        collection, field = candidate.field_path.split(".")
        if (collection, candidate.record_id) in placeholder_records:
            continue
        if candidate.subject_id != task.target_subject_id:
            facts.unresolved_candidates.append(candidate)
            continue
        if collection == "company":
            company[field].append(candidate)
        else:
            kind = "reported_totals" if "reported_total" in candidate.issues else collection
            records[(kind, candidate.record_id)][field].append(candidate)
    facts.company = {field: _field(company[field]) for field in FIELDS["company"]}
    for (collection, record_id), fields in records.items():
        registered = tuple(fields) if collection == "reported_totals" else FIELDS[collection]
        record = Record(record_id=record_id, collection=collection, fields={field: _field(fields[field]) for field in registered})
        getattr(facts, collection).append(record)
    _compare_detail_sources(facts)
    all_fields = [(f"company.{key}", value) for key, value in facts.company.items()]
    for collection in (*COLLECTIONS, "reported_totals"):
        for record in getattr(facts, collection):
            all_fields.extend((f"{collection}[{record.record_id}].{key}", value) for key, value in record.fields.items())
    for path, field in all_fields:
        if field.status == "missing":
            facts.missing_fields.append(path)
        if field.status in {"needs_review", "conflict", "candidate"}:
            facts.unresolved_candidates.extend(field.candidates)
    unresolved = {}
    for candidate in facts.unresolved_candidates:
        if candidate.fact_id not in unresolved:
            unresolved[candidate.fact_id] = candidate
        else:
            previous = unresolved[candidate.fact_id]
            previous.issues = list(dict.fromkeys([*previous.issues, *candidate.issues]))
    facts.unresolved_candidates = list(unresolved.values())
    return facts


def _compare_detail_sources(facts: FactSet):
    """Retain source records; compare values only with explicit identity and scope."""
    identity_fields = {
        "equipment": ("name", "model", "location", "process"),
        "materials": ("name", "location", "group", "specification"), "products": ("name", "location"),
        "tanks": ("material", "area", "tank_number"), "warehouses": ("name", "location"),
        "wastes": ("name", "source", "producer", "code", "year"),
        "resources": ("name", "model", "location", "group"), "emergency_people": ("name", "duty", "group"),
        "receptors": ("name", "category", "direction", "distance_basis"),
        "projects": ("name", "owner"), "environmental_facilities": ("name", "type"),
    }
    for collection, identity_keys in identity_fields.items():
        groups = defaultdict(list)
        for record in getattr(facts, collection):
            values = tuple(clean(str(record.fields[k].value)) if k in record.fields and record.fields[k].value is not None else None for k in identity_keys)
            if values[0] is not None:
                groups[values].append(record)
        for key, records in groups.items():
            if len(records) < 2:
                continue
            sufficient = sum(value is not None for value in key) >= 2
            for field_name in records[0].fields:
                by_scope = defaultdict(list)
                for record in records:
                    for candidate in record.fields[field_name].candidates:
                        # Repeated CAD labels do not establish physical object
                        # identity across annotations or drawings. Keep these
                        # design candidates source-bound until reviewed.
                        if "drawing_design_unverified" in candidate.issues:
                            continue
                        by_scope[_scope(candidate)].append(candidate)
                for scope, source_candidates in by_scope.items():
                    if len({c.record_id for c in source_candidates}) < 2:
                        continue
                    values = {_value(c) for c in source_candidates}
                    if len(values) < 2:
                        continue
                    for record in records:
                        field = record.fields[field_name]
                        own = [c for c in field.candidates
                               if "drawing_design_unverified" not in c.issues and _scope(c) == scope]
                        if not own:
                            continue
                        if sufficient:
                            replacement = _field(source_candidates)
                            replacement.issues.append("cross_source_conflict")
                            record.fields[field_name] = replacement
                        else:
                            field.status, field.value = "needs_review", None
                            field.issues.append("record_identity_ambiguous")
                            for candidate in field.candidates:
                                candidate.status = "needs_review"
                                candidate.issues.append("record_identity_ambiguous")
