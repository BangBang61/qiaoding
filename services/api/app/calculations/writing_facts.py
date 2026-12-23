"""Pure, evidence-bound calculations over the writing facts, without a second ledger."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

from app.enterprise_facts.schemas import FactSet

from .engine import OPERATIONS, calculate
from .fact_profiles import PROFILES
from .store import LABELS, convert, digest, engine_hash, unit_for


VERSION = "1.1"
# These issues permit an explicitly labelled trial, never approval. All other
# issues block the value rather than relying on an incomplete blacklist.
TRIAL_ISSUES = {"time_unknown", "paragraph_subject_review", "legacy_code_label",
                "unit_inferred", "substance_name_from_narrative", "substance_name_from_combined_cell",
                "threshold_standard_mismatch",
                # A documented design-capacity upper bound may support a Q<1 trial.
                # Risk grading refuses a Q>=1 grade from such a bound.
                "derived_capacity_upper_bound",
                # A model value that exactly corroborates a rule value is still
                # rule-backed; model-only records remain blocked by method.
                "model_semantics_review",
                # 前端补充的风险物质数值（如最大存在量）：无来源文档证据，仅作待核实试算。
                "user_override",
                # 系统生成的 5km 受体表小计（丰图+联网规模）：自动预填，仅作待核实试算。
                "generated_receptor_table"}


def _input(facts, record, name, parameter, documents, value_type='number'):
    field = record.fields.get(name)
    source = {"field_path": f"{record.collection}.{name}", "record_id": record.record_id,
              "fact_ids": [], "evidence": [], "issues": []}
    if field is None:
        return None, source, "missing", None
    source.update(original_value=field.value, original_unit=field.unit, fact_status=field.status,
                  candidates=[c.model_dump(mode="json") for c in field.candidates], issues=list(field.issues))
    if field.status not in {"resolved", "needs_review", "candidate"} or len(field.candidates) != 1:
        return None, source, "missing_or_ambiguous", None
    candidate = field.candidates[0]
    source.update(fact_ids=[candidate.fact_id], evidence=[e.model_dump(mode="json") for e in candidate.evidence],
                  issues=sorted(set(field.issues + candidate.issues)), as_of=candidate.as_of, site_id=candidate.site_id)
    if (candidate.subject_id != facts.target_subject_id or candidate.record_id != record.record_id
            or candidate.field_path != source["field_path"]):
        return None, source, "source_identity_mismatch", None
    if candidate.implementation_status in {"planned", "required"}:
        return None, source, "implementation_not_current", None
    # Model record keys currently identify an object, not its scenario. Preserve
    # these proposals for writing/review, but do not combine them numerically.
    if candidate.method == "model":
        return None, source, "model_calculation_scope_unverified", None
    if set(source["issues"]) - TRIAL_ISSUES:
        return None, source, "source_requires_resolution", None
    # 用户补充值（method=user）与系统受体表小计（generated_receptor_table）无来源文档证据，
    # 跳过证据校验；其余事实仍须证据绑定。
    if (candidate.method != "user"
            and "generated_receptor_table" not in source["issues"]
            and (not candidate.evidence or any(
                ev.document_id not in documents or not ev.quote or ev.end - ev.start != len(ev.quote)
                for ev in candidate.evidence))):
        return None, source, "source_evidence_missing", None
    if field.value != candidate.value or field.unit != candidate.unit or type(field.value) is not type(candidate.value):
        return None, source, "field_candidate_mismatch", None
    if value_type in {'text', 'boolean'}:
        expected = str if value_type == 'text' else bool
        if type(candidate.value) is not expected or (expected is str and not candidate.value.strip()) or candidate.unit is not None:
            return None, source, 'not_an_exact_' + value_type, None
        value = candidate.value
    elif (isinstance(candidate.value, bool) or not isinstance(candidate.value, (int, float))
            or not math.isfinite(candidate.value)):
        return None, source, "not_an_exact_number", None
    else:
        try:
            value = convert(candidate.value, candidate.unit, parameter)
        except (ValueError, OverflowError):
            return None, source, "unit_incompatible", None
    source.update(value=value, unit=unit_for(parameter) if value_type == 'number' else None)
    scope = (candidate.site_id, candidate.as_of, tuple(sorted({ev.document_id for ev in candidate.evidence})))
    return value, source, None, scope


def calculate_writing_facts(facts: FactSet) -> dict:
    """Calculate per-record trial references, including blocked/missing inputs."""
    documents = {doc["document_id"] for doc in facts.documents
                 if doc.get("status") == "processed" and doc.get("document_role") == "target_material"
                 and doc.get("subject_id") == facts.target_subject_id and doc.get("document_id")}
    engine = engine_hash()
    adapter = digest({name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                      for name in ("writing_facts.py", "fact_profiles.py", "risk_grading.py",
                                   "risk_inventory.py")})
    entries = []
    for profile in PROFILES:
        binding = profile.binding
        for record in getattr(facts, profile.collection):
            # Ordinary records without explicit engineering input fields do not
            # create imaginary applicable calculations. A shared peak is insufficient.
            triggers = set(binding.values()) - set(profile.shared_fields)
            if not any(record.fields.get(key) and record.fields[key].candidates for key in triggers):
                continue
            identity = f"{profile.kind}-" + digest([facts.task_id, profile.collection, record.record_id])[:24]
            parameters, inputs, blocked, scopes = {}, {}, {}, set()
            for parameter, name in binding.items():
                value, source, reason, scope = _input(facts, record, name, parameter, documents)
                parameters[parameter], inputs[parameter] = value, source
                if reason:
                    blocked[parameter] = reason
                elif scope:
                    scopes.add(scope)
            scope_issues = []
            if len(scopes) > 1:
                scope_issues.append("parameter_scope_mismatch")
                for key in parameters:
                    parameters[key] = None
                    blocked[key] = "parameter_scope_mismatch"
            required = OPERATIONS[profile.kind][1]
            if "confirmed_complete" in required:
                parameters["confirmed_complete"] = False
                parameters["basis"] = "指定任务原文证据；资料与适用工况未经人工确认。"
            result = calculate({"id": identity, "kind": profile.kind, "parameters": parameters})
            if result["status"] in {"computed", "needs_review"}:
                result["engine_status"] = result["status"]
                result["status"] = "needs_review"
                result["warnings"].append("试算待核实：来源事实、适用场景和设施工况须人工确认，不能据此自动定稿。")
            entry = {"id": identity, "kind": profile.kind, "title": LABELS[profile.kind], "task_id": facts.task_id,
                     "collection": profile.collection, "record_id": record.record_id,
                     "module_ids": list(profile.module_ids), "stages": list(profile.stages),
                     "inputs": inputs, "blocked_inputs": blocked, "scope_issues": scope_issues,
                     "engine_hash": engine, "adapter_hash": adapter, "result": result, "can_finalize": False}
            entry["revision"] = digest(entry)
            entries.append(entry)
    from .risk_grading import RISK_KINDS, calculate_risk_chain
    entries.extend(calculate_risk_chain(facts, documents, _input, engine, adapter))
    automatic = [p.kind for p in PROFILES] + list(RISK_KINDS)
    return {"version": VERSION, "automatic_kinds": automatic,
            "explicit_only_kinds": sorted(set(OPERATIONS) - set(automatic)), "entries": entries,
            "scope_note": "从同一来源记录的文案事实自动试算；复杂清单和跨对象计算仍需显式依据与范围。"}
