"""Organize extracted facts into traceable, emergency-plan writing materials."""
from __future__ import annotations

import copy
import json

from app.calculations.risk_inventory import with_derived_risk_inventory
from app.calculations.writing_facts import calculate_writing_facts
from app.calculations.store import display_path, unit_for

from .registry import RULES_VERSION
from .schemas import Fact, FactField, FactSet
from .source_materials import merge_source_materials


MODULES = {
    "risk_assessment": {
        "label": "环境风险分级参数与试算", "company_fields": (),
        "collections": ("risk_assessments", "risk_substances", "risk_scores"),
        "key_fields": (),
    },
    "equipment": {
        "label": "生产设备", "company_fields": (), "collections": ("equipment",),
        "key_fields": ("equipment.name", "equipment.quantity"),
    },
    "rectifications": {
        "label": "整改事项及落实记录", "company_fields": (), "collections": ("rectifications",),
        "key_fields": ("rectifications.problem", "rectifications.measure"),
    },
    "drills": {
        "label": "演练问题与改进记录", "company_fields": (), "collections": ("drills",),
        "key_fields": ("drills.problem", "drills.measure"),
    },
    "company_overview": {
        "label": "企业概况",
        "company_fields": ("name", "credit_code", "nature", "legal_representative", "address", "registered_address", "site_address", "industry_name", "industry_code", "production_scale_statement", "employee_count", "emergency_phone", "incident_history"),
        "collections": (),
        "key_fields": ("company.name", "company.site_address", "company.employee_count", "company.emergency_phone"),
    },
    "projects_production": {
        "label": "项目和生产",
        "company_fields": ("production_scale_statement",),
        "collections": ("projects", "products", "processes"),
        "key_fields": ("projects.name", "products.name", "products.capacity", "processes.name"),
    },
    "materials_storage": {
        "label": "原辅料与储运",
        "company_fields": (),
        "collections": ("materials", "tanks", "warehouses"),
        "key_fields": ("materials.name", "materials.annual_usage", "materials.max_storage", "tanks.material", "tanks.per_tank_volume", "warehouses.name"),
    },
    "environmental_facilities": {
        "label": "环保设施与排水",
        "company_fields": (),
        "collections": ("environmental_facilities", "prevention_measures", "drainage_connections"),
        "key_fields": ("environmental_facilities.name", "environmental_facilities.capacity", "drainage_connections.from", "drainage_connections.to"),
    },
    "waste_management": {
        "label": "废物管理",
        "company_fields": (),
        "collections": ("wastes",),
        "key_fields": ("wastes.name", "wastes.code", "wastes.quantity", "wastes.disposal"),
    },
    "environmental_receptors": {
        "label": "周边环境保护目标",
        "company_fields": (),
        "collections": ("receptors",),
        "key_fields": ("receptors.name", "receptors.direction", "receptors.distance", "receptors.distance_basis"),
    },
    "emergency_organization": {
        "label": "应急组织与联络",
        "company_fields": (),
        "collections": ("emergency_people", "external_contacts"),
        "key_fields": ("emergency_people.name", "emergency_people.duty", "emergency_people.mobile_phone", "external_contacts.name", "external_contacts.phone"),
    },
    "emergency_resources": {
        "label": "应急资源",
        "company_fields": (),
        "collections": ("resources",),
        "key_fields": ("resources.name", "resources.quantity", "resources.unit", "resources.location"),
    },
    "source_plan_statements": {
        "label": "来源预案中的风险和处置陈述",
        "company_fields": (),
        "collections": ("source_assertions", "risk_scenarios", "risk_pathways", "response_levels", "leak_controls", "monitoring_plans", "aftercare", "site_plans"),
        "key_fields": (),
    },
    "reported_totals": {
        "label": "材料中报告的汇总值",
        "company_fields": (),
        "collections": ("reported_totals",),
        "key_fields": (),
    },
    "other_identified_information": {
        "label": "其他已登记信息",
        "company_fields": (),
        "collections": ("extensions",),
        "key_fields": (),
    },
}

SOURCE_STATEMENT_COLLECTIONS = frozenset((*MODULES["source_plan_statements"]["collections"], "reported_totals"))
STATUS_TO_USE = {
    "resolved": "ready",
    "derived": "review_required",
    "needs_review": "review_required",
    "candidate": "review_required",
    "conflict": "conflicting",
    "explicit_none": "explicit_none",
    "not_applicable": "not_applicable",
    "missing": "missing",
}
QUESTION_TEXT = {
    "company.name": "请确认企业全称及本次预案的编制主体。",
    "company.site_address": "请提供本次预案覆盖厂区的生产地址，并说明对应厂区。",
    "company.employee_count": "请提供适用于本次报告的职工人数、统计范围和资料日期。",
    "company.emergency_phone": "请确认企业应急值班电话及其有效日期。",
    "materials.annual_usage": "请补充该物料的用量数值、单位和统计周期。",
    "materials.max_storage": "请补充该物料的最大在厂量、单位、存放位置和适用日期。",
    "tanks.per_tank_volume": "请补充对应储罐的单罐容积及单位，并提供罐号或对应关系。",
    "environmental_facilities.capacity": "请补充该设施的容积或处理能力、单位和已建/拟建状态。",
    "drainage_connections.to": "请提供该排水起点的明确去向及其文字或图件依据。",
    "wastes.code": "请确认该废物代码及代码适用的废物类别。",
    "receptors.distance_basis": "请确认该距离以厂界、厂址中心还是其他位置为基准。",
    "emergency_people.mobile_phone": "请确认该联系人电话及其有效日期。",
    "resources.quantity": "请补充该物资的实有数量、单位和最近盘点日期。",
}


def _fact_reference(fact: Fact, field_path: str, record_id: str | None, source_statement: bool) -> dict:
    status = STATUS_TO_USE.get(fact.status, "review_required")
    if source_statement and status == "ready":
        status = "source_statement"
    elif status == "ready" and field_path.split(".", 1)[0] in {"environmental_facilities", "prevention_measures", "resources"} and fact.implementation_status != "existing":
        status = "review_required"
    return {
        "fact_id": fact.fact_id,
        "record_id": record_id,
        "field_path": field_path,
        "fact_type": "source_statement" if source_statement else "enterprise_fact",
        "value": fact.value,
        "raw": fact.raw,
        "unit": fact.unit,
        "time_basis": fact.time_basis,
        "quantity_scope": fact.quantity_scope,
        "subject_id": fact.subject_id,
        "site_id": fact.site_id,
        "as_of": fact.as_of,
        "implementation_status": fact.implementation_status,
        "fact_status": fact.status,
        "writing_status": status,
        "issues": list(fact.issues),
        "evidence": [item.model_dump(mode="json") for item in fact.evidence],
    }


def _field_references(field: FactField, field_path: str, record_id: str | None, source_statement: bool) -> list[dict]:
    references = [_fact_reference(fact, field_path, record_id, source_statement) for fact in field.candidates]
    if references:
        return references
    return [{
        "fact_id": None,
        "record_id": record_id,
        "field_path": field_path,
        "fact_type": "source_statement" if source_statement else "enterprise_fact",
        "value": field.value,
        "unit": field.unit,
        "fact_status": field.status,
        "writing_status": STATUS_TO_USE.get(field.status, "review_required"),
        "issues": list(field.issues),
        "evidence": [item.model_dump(mode="json") for item in field.evidence],
    }]


def _question(field_path: str, record_id: str | None, record_label: str | None, reason: str, issues: list[str]) -> dict:
    return {
        "field_path": field_path,
        "record_id": record_id,
        "record_label": record_label,
        "reason": reason,
        "question": QUESTION_TEXT.get(field_path, f"请补充 {field_path} 的明确值、适用范围和来源日期。"),
        "issues": issues,
    }


def _append_fact(module: dict, field: FactField, path: str, record_id: str | None, record_label: str | None, source_statement: bool, questions: list[dict]):
    references = _field_references(field, path, record_id, source_statement)
    for reference in references:
        reference['field_status'] = field.status
        reference['field_issues'] = list(field.issues)
        module["facts"].append(reference)
        status = reference["writing_status"]
        module["summary"][status] = module["summary"].get(status, 0) + 1
        if reference["writing_status"] in {"review_required", "conflicting"}:
            questions.append(_question(path, record_id, record_label, reference["writing_status"], reference.get("issues", [])))
    if field.status == "missing":
        questions.append(_question(path, record_id, record_label, "missing", list(field.issues)))


def _display_facts(references):
    """Collapse identical cross-document record content only in presentation."""
    records = {}
    for item in references:
        records.setdefault(item['record_id'], []).append(item)
    groups, output = {}, []
    for record_id, rows in records.items():
        signature = json.dumps([{k: v for k, v in row.items()
            if k not in {'fact_id', 'record_id', 'evidence'}} for row in rows],
            ensure_ascii=False, sort_keys=True)
        docs = {e['document_id'] for row in rows for e in row['evidence']}
        # A repeated row in the same document may be a separate physical object.
        target = next((group for group in groups.get(signature, [])
                       if record_id is not None and docs and group['docs'].isdisjoint(docs)), None)
        if target is None:
            displayed = copy.deepcopy(rows)
            for row in displayed:
                row['source_record_ids'] = [record_id] if record_id is not None else []
                row['source_fact_ids'] = [row['fact_id']] if row.get('fact_id') else []
            groups.setdefault(signature, []).append(dict(rows=displayed, docs=set(docs)))
            output.extend(displayed)
        else:
            target['docs'].update(docs)
            for existing, row in zip(target['rows'], rows):
                if record_id not in existing['source_record_ids']:
                    existing['source_record_ids'].append(record_id)
                if row.get('fact_id') and row['fact_id'] not in existing['source_fact_ids']:
                    existing['source_fact_ids'].append(row['fact_id'])
                for ev in row['evidence']:
                    if ev not in existing['evidence']:
                        existing['evidence'].append(copy.deepcopy(ev))
    return output


def build_writing_materials(facts: FactSet) -> dict:
    """Build writing-oriented references without changing the underlying fact set."""
    # A documented hazardous-waste storage capacity can bound the missing
    # annual-maximum inventory.  The copy is local to the writing pack; the
    # frozen task facts stay untouched.
    facts = with_derived_risk_inventory(facts)
    subject = next(item for item in facts.subjects if item.subject_id == facts.target_subject_id)
    result_modules = []
    for module_id, definition in MODULES.items():
        module = {
            "module_id": module_id,
            "label": definition["label"],
            "applicability": "unknown",
            "applicability_reason": "本次材料未明确说明该模块不适用。",
            "facts": [],
            "summary": {},
            "questions": [],
        }
        has_key_fact = False
        has_explicit_absence = False
        for name in definition["company_fields"]:
            field = facts.company.get(name)
            if field is not None:
                path = f"company.{name}"
                if field.status == "missing" and path not in definition["key_fields"]:
                    continue
                if path in definition["key_fields"]:
                    has_explicit_absence |= field.status in {"explicit_none", "not_applicable"}
                    has_key_fact |= field.status not in {"missing", "explicit_none", "not_applicable", "conflict", "needs_review"} and field.value is not None
                _append_fact(module, field, path, None, None, False, module["questions"])
        for collection in definition["collections"]:
            records = getattr(facts, collection, [])
            for record in records:
                label_field = next((record.fields.get(name) for name in ("name", "material", "area", "event", "element", "object") if record.fields.get(name) and record.fields[name].value is not None), None)
                record_label = str(label_field.value) if label_field else None
                for name, field in record.fields.items():
                    path = f"{collection}.{name}"
                    if field.status == "missing" and path not in definition["key_fields"]:
                        continue
                    if path in definition["key_fields"]:
                        has_explicit_absence |= field.status in {"explicit_none", "not_applicable"}
                        has_key_fact |= field.status not in {"missing", "explicit_none", "not_applicable", "conflict", "needs_review"} and field.value is not None
                    _append_fact(module, field, path, record.record_id, record_label,
                                 collection in SOURCE_STATEMENT_COLLECTIONS, module["questions"])
            if not records and any(key.startswith(f"{collection}.") for key in definition["key_fields"]):
                module["questions"].append(_question(f"{collection}.*", None, None, "no_records_found", []))
        for field_path in definition["key_fields"]:
            if not field_path.startswith("company."):
                continue
            name = field_path.split(".", 1)[1]
            field = facts.company.get(name)
            if field and field.status == "missing":
                module["questions"].append(_question(field_path, None, None, "missing", list(field.issues)))
        if module_id == "source_plan_statements" and module["facts"]:
            module["questions"].append(_question("module.source_plan_statements", None, None, "applicability_unknown", []))
        elif not module["facts"] and module["applicability"] == "unknown":
            module["questions"].append(_question(f"module.{module_id}", None, None, "applicability_unknown", []))
        if module_id == "source_plan_statements":
            if module["facts"]:
                module["applicability_reason"] = "材料包含来源方案陈述；这些陈述是否适用于本次预案需要确认。"
                module["questions"].append(_question("module.source_plan_statements", None, None, "applicability_unknown", []))
        elif has_key_fact:
            module["applicability"] = "true"
            module["applicability_reason"] = "材料包含该模块登记的关键信息。"
        elif has_explicit_absence:
            module["applicability"] = "false"
            module["applicability_reason"] = "目标材料对该模块登记的关键信息明确记载为无或不适用。"
        unique_questions = {}
        for item in module["questions"]:
            key = (item["field_path"], item["record_id"], item["reason"])
            unique_questions[key] = item
        module["questions"] = list(unique_questions.values())
        result_modules.append(module)

    calculations = calculate_writing_facts(facts)
    for module in result_modules:
        module["calculation_ids"] = []
        for entry in calculations["entries"]:
            if module["module_id"] not in entry["module_ids"]:
                continue
            module["calculation_ids"].append(entry["id"])
            if entry.get('applicability') == 'not_applicable':
                continue
            result = entry["result"]
            missing = result.get("missing_parameters", [])
            module["questions"].append({
                "field_path": f"calculations.{entry['kind']}", "record_id": entry["record_id"],
                "calculation_id": entry["id"], "record_label": entry["title"], "reason": result["status"],
                "question": (f"请为{entry['title']}补充或解决参数：" + "、".join(display_path([p]) for p in missing)
                             if missing else f"请核实{entry['title']}的参数来源、适用场景、工况及试算结果。"),
                "issues": [*entry["scope_issues"], *entry["blocked_inputs"].values()],
            })
    global_questions = [question for module in result_modules for question in module["questions"]]
    conflict_summary = []
    for module in result_modules:
        grouped = {}
        for reference in module['facts']:
            if reference.get('field_status') == 'conflict' or any(issue in reference.get('field_issues', [])
                    for issue in ('multiple_scopes', 'cross_source_conflict', 'conflicting_values')):
                key = (reference['field_path'], reference['record_id'])
                grouped.setdefault(key, []).append(reference)
        conflict_summary.extend(dict(field_path=path, record_id=record_id, status='needs_review',
            candidates=references) for (path, record_id), references in grouped.items())
    return {
        "schema_version": "1.0",
        "rules_version": RULES_VERSION,
        "task_id": facts.task_id,
        "target_subject_id": facts.target_subject_id,
        "target_subject_name": subject.name,
        "report_as_of": facts.report_as_of,
        "source_run_id": facts.run.get("run_id"),
        "source_run_status": facts.run.get("status", "unknown"),
        "can_finalize": False,
        "finalization_note": "本资料包仅整理事实和来源陈述，不提供完整模板填写、专业适用性审核或预案定稿判定。",
        "modules": result_modules,
        "source_materials": merge_source_materials(facts.source_materials),
        "conflict_summary": conflict_summary,
        "calculations": calculations,
        "follow_up_questions": global_questions,
        "scope_note": "未找到不代表企业不存在；未处理或解析失败范围须结合提取问题清单阅读。",
    }


def render_writing_materials_markdown(materials: dict) -> str:
    lines = [f"# 应急预案编写资料包：{materials['target_subject_name']}", "",
             f"任务 `{materials['task_id']}`；报告时点 {materials['report_as_of'] or '未知'}；提取状态 `{materials['source_run_status']}`。", "",
             materials["finalization_note"], ""]
    for module in materials["modules"]:
        lines += [f"## {module['label']}（适用性：{module['applicability']}）", "", module["applicability_reason"], ""]
        counts = module["summary"]
        lines.append("状态统计：" + ("、".join(f"{key} {value}" for key, value in sorted(counts.items())) or "暂无记录"))
        for item in _display_facts(module['facts']):
            ids = '、'.join(item.get('source_record_ids', [])) or item['record_id'] or '—'
            lines.append(f"- `{item['writing_status']}` `{item['field_path']}`: {item.get('value') if item.get('value') is not None else item.get('raw', '未找到')}" + (f" {item['unit']}" if item.get("unit") else "") + f"；来源记录 `{ids}`；证据 {len(item['evidence'])} 处")
            for evidence in item["evidence"]:
                location = evidence["block_id"]
                if evidence.get("row") is not None:
                    location += f" 第{evidence['row']}行第{evidence.get('grid_column') or '?'}列"
                if evidence.get("start") is not None:
                    location += f" [{evidence['start']}:{evidence['end']}]"
                section = " / ".join(evidence.get("section_path", []))
                lines.append(f"  - 来源：{evidence['filename']} / {section} / {location}")
                lines.extend(f"    > {part}" for part in evidence["quote"].splitlines())
        if module["questions"]:
            lines += ["", "需核实或补充："]
            lines.extend(f"- {item['question']}（`{item['field_path']}`，{item['reason']}）" for item in module["questions"])
        lines.append("")
    if materials.get('conflict_summary'):
        lines += ['## 冲突与不同口径摘要', '', '各来源口径并列，待人工核实；不自动选取较新或较大的值。', '']
        for row in materials['conflict_summary']:
            lines.append(f"- `{row['field_path']}`（记录 `{row['record_id'] or '—'}`）")
            for c in row['candidates']:
                lines.append(f"  - {c.get('value')} {c.get('unit') or ''}；时点 {c.get('as_of') or '未知'}；厂区 {c.get('site_id') or '未知'}")
                for ev in c['evidence']:
                    lines.append(f"    - {ev['filename']} / {ev['block_id']} [{ev['start']}:{ev['end']}]：{ev['quote']}")
    if materials.get('source_materials'):
        lines += ['## 待结构化来源材料', '', '以下原文和表格未转为已确认事实，不直接用于计算；保留来源及待核查状态。', '']
        for item in materials['source_materials']:
            lines += [f"### {' / '.join(item['topics'])}（待核查）", '', item['text'], '']
            for ev in [*item['evidence'], *item['context']]:
                lines.append(f"- 来源：{ev['filename']} / {ev['block_id']} [{ev['start']}:{ev['end']}]；页码 {ev.get('page') or '未知'}：{ev['quote']}")
            lines.append('')
    lines += ["## 计算参考（由本任务事实派生）", "", "以下结果为试算，原始事实与来源陈述保持独立；缺参不按零计算。", ""]
    for entry in materials.get("calculations", {}).get("entries", []):
        result = entry["result"]
        lines += [f"### {entry['title']}（{result['status']}）", "",
                  f"来源记录 `{entry['record_id']}`；计算 `{entry['id']}`；版本 `{entry['revision'][:12]}`。", ""]
        if entry.get('applicability') == 'not_applicable':
            lines.append('Q<1，按Q0路径确定介质风险等级，本项不参与本次分级。')
            continue
        if "values" not in result:
            lines.append("待补充或解决：" + str(result.get("error") or "、".join(
                display_path([p]) for p in result.get("missing_parameters", []))))
            lines.extend(result.get("warnings") or [])
            continue
        lines += [f"公式：{result['formula']}", "", "| 项目 | 代入值/结果 | 单位及来源 |", "|---|---|---|"]
        for key, source in entry["inputs"].items():
            location = "; ".join(dict.fromkeys(f"{e['filename']} / {e['block_id']}" for e in source["evidence"]))
            safe_location = location.replace("|", "\\|").replace("\n", " ").replace("\r", " ")
            dependency = source.get('calculation_id')
            if dependency:
                safe_location = f"计算记录 {dependency}（版本 {source['revision'][:12]}）"
            value = str(source.get('value', '待补充')).replace('|', '\\|').replace('\n', ' ')
            lines.append(f"| 输入：{display_path([key])} | {value} | {source.get('unit') or ''}；{safe_location} |")
        for key, value in result["values"].items():
            lines.append(f"| 结果：{display_path([key])} | {value} | {unit_for(key) or ''} |")
        lines.extend(["", *result["warnings"], ""])
    return "\n".join(lines)
