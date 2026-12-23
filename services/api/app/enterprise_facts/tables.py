"""Logical cells, exact evidence and semantic table classification."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.reference_library.schemas import Block, ParsedReport, TableCell

from .registry import FIELDS, clean, match_field
from .schemas import Evidence


@dataclass
class CellView:
    cell: TableCell
    row: int
    text: str
    start: int
    end: int
    inherited_from: str | None = None
    invalid_merge: bool = False


def logical_rows(block: Block) -> list[list[CellView]]:
    """Inherit only exact, contiguous vertical merge regions, independently checked."""
    rows, offset, previous = [], 0, {}
    for index, row in enumerate(block.table.rows):
        cells, current = [], {}
        for cell in row.cells:
            start, end = offset, offset + len(cell.text)
            view = CellView(cell, index + 1, cell.text, start, end)
            key = (cell.grid_column, cell.colspan)
            if cell.vertical_merge == "restart":
                current[key] = view
            elif cell.vertical_merge == "continue":
                anchor = previous.get(key)
                if anchor is not None and cell.merge_anchor == anchor.cell.cell_id:
                    view.text, view.start, view.end = anchor.text, anchor.start, anchor.end
                    view.inherited_from = anchor.cell.cell_id
                    current[key] = anchor
                else:
                    view.invalid_merge = True
            cells.append(view)
            offset = end + 1  # one tab or newline follows each physical cell
        rows.append(cells)
        previous = current
    return rows


def evidence(report: ParsedReport, block: Block, quote: str, *, start: int | None = None, view: CellView | None = None) -> Evidence:
    if view is not None:
        start = view.start
    if start is None:
        start = block.text.find(quote)
    if start < 0 or block.text[start:start + len(quote)] != quote or not quote:
        raise ValueError("evidence_mismatch")
    return Evidence(document_id=report.document_id, filename=report.filename, parser_version=report.parser_version,
        section_path=block.section_path[:], block_id=block.block_id,
        paragraph_id=block.block_id if block.kind == "paragraph" else None,
        page=block.position.get("page"),
        start=start, end=start + len(quote), quote=quote,
        table_id=block.table.table_id if block.table else None,
        row=view.row if view else None, grid_column=view.cell.grid_column + 1 if view else None,
        cell_id=view.cell.cell_id if view else None,
        merge_anchor=view.cell.merge_anchor if view else None,
        inherited_from=view.inherited_from if view else None)


def header_field(collection: str, text: str) -> str | None:
    field = match_field(collection, text)
    if field:
        return field
    text = clean(text)
    # Headers often carry units and formula symbols: 最大储存量q(t)、临界量Q、
    # 最大存在量w/(t)。 Parentheses and trailing symbols are not field names.
    text = re.sub(r"\([^()]*\)", "", text)
    for _ in range(2):
        text = re.sub(r"(?:万吨/年|万t/a|万吨|万t|kg/a|kg/年|t/a|m[³3²2]|t|m|吨|人|个)$", "", text).rstrip("/")
        # Formula symbols can carry subscripts: 最大储存量q1(t)、临界量Q1.
        text = re.sub(r"(?:[qQwW]\d*|\d+[qQwW])$", "", text).rstrip("/")
        # Column labels often carry a scope prefix: 本项目最大储量、该项目临界量.
        text = re.sub(r"^(?:本项目|该项目|项目|全厂|厂区|企业|公司)", "", text)
    return match_field(collection, text)


def unit_from_header(header: str) -> str | None:
    text = clean(header)
    if "s/m^(1/3)" in text:
        return "s/m^(1/3)"
    # Read the whole unit expression, never the kg or t/a inside kg/a or 万t/a.
    parenthetical = re.findall(r"\(([^()]*)\)", text)
    for part in reversed(parenthetical):
        # "折纯，t" / "q/t" / "Q/t": the unit is the last segment without a
        # leading formula symbol.
        for candidate in reversed(re.split(r"[，,；;]", part)):
            candidate = re.sub(r"^[qQwW]\s*/\s*", "", candidate.strip())
            if re.fullmatch(r"[万千]?(?:[a-zA-Z³²0-9/%]+|吨|人|个|套|台|米|平方米|立方米|分)(?:[/／](?:年|小时|a|h))?", candidate):
                return candidate
    match = re.search(r"(?:万吨[/／](?:年|a)|万t/a|kg/a|kg/年|吨[/／]年|t/a|t/年|万吨|万t|m[³3]/h|m[³3]|m[²2]|kg|km|吨|人|个|套|台|t$|m$)$", text, re.I)
    return match.group(0) if match else None


_RISK_SURVEY_FIELDS = {
    'inventory_complete', 'scoring_complete', 'process_score', 'population_500m',
    'population_5km', 'special_area_5km', 'drinking_water_10km', 'international_24h',
    'sensitive_area_10km', 'provincial_10km', 'vulnerable_location', 'penalty_last_3y',
}


def classify_table(rows: list[list[CellView]], title: str) -> tuple[str | None, int, dict[int, tuple[str, CellView]]]:
    """Require specific fields; generic 名称/数量 alone never classify a table."""
    context = clean(title)
    candidates = []
    for row_index, row in enumerate(rows[:5]):
        for collection in FIELDS:
            if collection in {"company", "extensions", "source_assertions"}:
                continue
            mapping = {v.cell.grid_column: (field, v) for v in row if (field := header_field(collection, v.text))}
            fields = {field for field, _ in mapping.values()}
            required = {
                # Scope and medium are optional: many reports list risk substances
                # and scores without those columns. The calculation layer infers
                # the medium from the section/table context and flags the trial.
                "risk_substances": [{"name", "mass_t", "threshold_t"}],
                "risk_scores": [{"name", "score"}],
                # A formal report's completeness column is optional; any explicit
                # survey field identifies the assessment table.
                "risk_assessments": [],
                "equipment": [{"name", "quantity", "model"}, {"name", "quantity", "process"}, {"name", "quantity", "location"}],
                "rectifications": [{"problem", "measure", "responsible_person"}, {"problem", "measure", "deadline"}, {"problem", "measure", "completion_status"}, {"measure", "deadline", "responsible_person"}],
                "drills": [{"name", "date", "problem"}, {"name", "date", "measure"}],
                "projects": [{"name", "approval_number"}, {"name", "acceptance"}],
                "products": [{"name", "capacity"}], "materials": [{"name", "annual_usage"}],
                "tanks": [{"material", "type", "per_tank_volume"}, {"material", "type", "count"}],
                "warehouses": [{"name", "description"}], "wastes": [{"name", "code"}, {"name", "disposal", "category"}],
                "receptors": [{"name", "direction"}, {"name", "distance"}],
                "prevention_measures": [{"area", "description"}],
                "emergency_people": [{"name", "mobile_phone", "duty"}, {"name", "mobile_phone", "position"}],
                "external_contacts": [{"name", "phone"}],
                "resources": [{"name", "quantity", "model"}, {"name", "quantity", "location"}],
                "risk_scenarios": [{"event", "worst_case"}], "risk_pathways": [{"event", "pathway"}],
                "response_levels": [{"level", "condition", "content"}], "leak_controls": [{"position", "type", "method"}],
                "monitoring_plans": [{"factor", "point"}], "aftercare": [{"object", "measure", "supervision"}],
                "site_plans": [{"risk_analysis", "procedure"}], "processes": [{"name", "description"}],
                "environmental_facilities": [{"name", "description"}, {"name", "capacity"}],
                "drainage_connections": [{"from", "to", "relation"}],
            }.get(collection, [])
            if collection == 'resources' and re.search(r'应急物资|救援装备|应急资源|应急器材', context) and not re.search(r'产品库存|原料储备', context):
                required = [*required, {'name', 'quantity'}]
                mapping.update({v.cell.grid_column: ('custodian', v) for v in row if clean(v.text) == '责任人'})
            if collection == 'resources' and re.search(r'产品库存|原料储备|原料库存', context):
                continue
            header_text = " ".join(v.text for v in row)
            equipment_semantics = bool(re.search(r'生产设备|主要设备|工艺设备|设备清单|设备一览', context) or re.search(r'设备名称|生产设备名称|主要设备名称|设备数量|设备型号|所属工艺|生产工序|安装位置|设备位置', header_text))
            drill_semantics = bool(re.search(r'演练', context + header_text))
            if collection == 'equipment' and equipment_semantics:
                required = [*required, {'name', 'quantity'}]
            if collection == 'drills' and drill_semantics:
                required = [*required, {'problem', 'measure'}]
            if collection == 'rectifications' and re.search(r'整改', context):
                required = [*required, {'problem', 'deadline'}]
            if collection == 'equipment' and (not equipment_semantics or re.search(r'应急物资|应急器材|应急资源|救援装备', context)):
                continue
            if collection == 'resources' and equipment_semantics and not re.search(r'应急物资|应急器材|应急资源|救援装备', context):
                continue
            if collection == 'drills' and not drill_semantics:
                continue
            if collection == 'rectifications' and drill_semantics:
                continue
            if collection == "risk_assessments":
                # Scope/medium link the survey. Without them, require at least two
                # explicit survey fields so a generic table is not misclassified.
                survey_fields = fields & _RISK_SURVEY_FIELDS
                matched = bool(survey_fields) and (
                    {"assessment_id", "medium"} <= fields or len(survey_fields) >= 2)
            else:
                matched = any(r <= fields for r in required)
                # 只有名称一列的风险物质清单（如“危险物质”表）也识别，
                # 但名称列必须是“危险物质/风险物质”这类具体标签；危险废物
                # 名称、泛化的名称/物料名称不在此列（前者归 wastes）。
                if (not matched and collection == "risk_substances"
                        and fields == {"name"}):
                    name_labels = [v.text for v in row
                                   if header_field("risk_substances", v.text) == "name"]
                    if name_labels and re.search(r"危险物质|风险物质", clean(name_labels[0])):
                        matched = True
            if not matched:
                continue
            # Disambiguate generic table shapes with explicit source semantics.
            if collection == "risk_scores" and not re.search(r"风险|防控|评分|指标", context + header_text):
                continue
            if collection == "products" and not ("产品" in context or any("产品" in v.text or "生产" in v.text or "产能" in v.text for v in row)):
                continue
            if collection == "warehouses" and not ("仓库" in context or any("仓库" in v.text for v in row)):
                continue
            if collection == "external_contacts" and not re.search(r"外部|外联|联系|通信", context):
                continue
            candidates.append((len(fields), collection, row_index, mapping))
    if not candidates:
        return None, -1, {}
    candidates.sort(key=lambda value: (-value[0], value[2], value[1]))
    best = candidates[0]
    tied = {c[1] for c in candidates if c[0] == best[0] and c[2] == best[2]}
    if len(tied) > 1:
        return None, -1, {}
    collection, header_index, mapping = best[1], best[2], best[3]
    # Expand parent columns, then let explicit child labels refine each column.
    for col, (field, header) in list(mapping.items()):
        for column in range(col, col + header.cell.colspan):
            mapping[column] = (field, header)
    for index in range(header_index + 1, min(header_index + 3, len(rows))):
        row = rows[index]
        recognized = [(v, header_field(collection, v.text) or
                       (mapping[v.cell.grid_column][0] if v.cell.grid_column in mapping
                        and unit_from_header(v.text) == clean(v.text) else None))
                      for v in row if v.text.strip()]
        if not recognized or not all(field is not None for _, field in recognized):
            break
        # A continuation header needs at least one new physical label.
        if not any(not v.inherited_from for v, _ in recognized):
            break
        for view, field in recognized:
            for column in range(view.cell.grid_column, view.cell.grid_column + view.cell.colspan):
                mapping[column] = (field, view)
        header_index = index
    return collection, header_index, mapping
