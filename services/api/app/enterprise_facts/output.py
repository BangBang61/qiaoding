"""UTF-8 review artifacts with full evidence and no destructive overwrite."""
from __future__ import annotations

import json
from pathlib import Path

from .registry import COLLECTIONS, FIELDS
from .schemas import FactSet

STATUS_LABELS = {"resolved": "校验通过", "needs_review": "待核实", "conflict": "冲突", "missing": "未找到", "candidate": "候选", "explicit_none": "明确无", "not_applicable": "不适用", "derived": "派生"}


def _value(value):
    return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value


def _render_field(path, field):
    label = FIELDS.get(path.split(".")[0], {}).get(path.split(".")[-1], path).split("|")[0]
    lines = [f"#### {label}（{path}）", "", f"- 状态：{STATUS_LABELS[field.status]}"]
    if field.value is not None:
        lines.append(f"- 值：{_value(field.value)}" + (f" {field.unit}" if field.unit else ""))
    if field.issues:
        lines.append(f"- 问题：{'、'.join(field.issues)}")
    for fact in field.candidates:
        lines += [f"- 候选 `{fact.fact_id}`：{_value(fact.value)}；主体 `{fact.subject_id}`；材料时点 {fact.as_of or '未知'}；实施状态 {fact.implementation_status}",
                  f"- 原值：{fact.raw}"]
        if fact.time_basis or fact.quantity_scope:
            lines.append(f"- 口径：{fact.quantity_scope or '未明确'}；时间基准：{fact.time_basis or '未明确'}")
        if fact.normalization:
            lines.append(f"- 换算：{json.dumps(fact.normalization, ensure_ascii=False)}")
        for ev in fact.evidence:
            location = f"{ev.block_id} [{ev.start}:{ev.end}]"
            if ev.row:
                location += f"，第 {ev.row} 行、第 {ev.grid_column} 逻辑列"
            if ev.inherited_from:
                location += f"，合法合并继承自 {ev.inherited_from}"
            lines += [f"- 来源：{ev.filename} / {' / '.join(ev.section_path)} / {location}", "",
                      *[f"> {line}" for line in ev.quote.splitlines()], ""]
    return lines + [""]


def render_markdown(facts: FactSet) -> str:
    subject = next(s for s in facts.subjects if s.subject_id == facts.target_subject_id)
    lines = [f"# 企业事实提取：{subject.name}", "", f"任务：`{facts.task_id}`；报告时点：{facts.report_as_of or '未知'}；运行状态：`{facts.run['status']}`。", "",
        "本文件保存来源材料中的事实与方案陈述。校验通过不表示人工批准；待核实和冲突项需要逐项核对。未找到不等于企业没有。", "",
        f"提取方式：`{facts.run['mode']}`；候选 {facts.run['candidate_count']} 项；未解决候选 {len(facts.unresolved_candidates)} 项。", "",
        facts.run["scope_note"], "", "## 材料范围", ""]
    for document in facts.documents:
        lines.append(f"- {document['path']}：{document['document_role']} / {document['status']}；材料时点 {document.get('material_as_of') or '未知'}")
    lines += ["", "## 企业基本信息", ""]
    for field, value in facts.company.items():
        lines.extend(_render_field(f"company.{field}", value))
    for collection in (*COLLECTIONS, "reported_totals"):
        records = getattr(facts, collection)
        lines += [f"## {collection}（{len(records)} 条记录）", ""]
        if not records:
            lines += ["本次未提取到可定位的记录，不代表不存在。", ""]
        for record in records:
            lines += [f"### 记录 `{record.record_id}`", ""]
            for field, value in record.fields.items():
                if value.status != "missing":
                    lines.extend(_render_field(f"{collection}.{field}", value))
            missing = [name for name, value in record.fields.items() if value.status == "missing"]
            if missing:
                lines += ["本记录未找到字段：" + "、".join(missing), ""]
    lines += ["## 问题和覆盖", "", f"解析／执行问题 {len(facts.issues)} 项；缺失字段 {len(facts.missing_fields)} 项。", "",
        "逐块处理范围、失败原因及问题见 extraction-issues.json；未解决候选见 unresolved-candidates.json。", ""]
    return "\n".join(lines)


def write_outputs(facts: FactSet, reports: list[dict], output: Path):
    from .writing_materials import build_writing_materials, render_writing_materials_markdown
    materials = build_writing_materials(facts)
    output.mkdir(exist_ok=False)
    artifacts = {"facts.json": facts.model_dump(mode="json"), "parsed-reports.json": reports,
        "writing-materials.json": materials,
        "unresolved-candidates.json": {"task_id": facts.task_id, "candidates": [f.model_dump(mode="json") for f in facts.unresolved_candidates]},
        "extraction-issues.json": {"task_id": facts.task_id, "run": facts.run, "documents": facts.documents,
            "issues": facts.issues, "missing_fields": facts.missing_fields,
            "coverage": [c.model_dump() for c in facts.coverage]}}
    for name, value in artifacts.items():
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "facts.md").write_text(render_markdown(facts), encoding="utf-8")
    (output / "writing-materials.md").write_text(render_writing_materials_markdown(materials), encoding="utf-8")
