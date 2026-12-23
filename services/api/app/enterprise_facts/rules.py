"""Deterministic candidates from explicit labels, relationships and table grids."""
from __future__ import annotations

import hashlib
import json
import re

from app.reference_library.schemas import Block, ParsedReport

from .company_intro import extract_company_intro
from .coordinates import centre_coordinate_matches
from .quantities import normalize_value, valid_credit_code
from .registry import CALCULATION_FIELDS, FIELDS, STATEMENTS, clean, match_field
from .relation_context import implementation_state
from .schemas import BlockCoverage, DocumentBinding, Fact, RuleResult, TaskConfig
from .table_bindings import bind_units
from .paragraph_assertions import extract_assertions
from .q_tables import extract_q_assertions
from .tables import classify_table, evidence, header_field, logical_rows, unit_from_header


def stable_id(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:32]


def eligible(binding: DocumentBinding, task: TaskConfig) -> bool:
    return binding.document_role == "target_material" and binding.subject_id == task.target_subject_id


_SUBJECT_LABELS = "建设单位名称|建设单位|项目单位|业主单位|委托单位|企业名称|公司名称"
# Documents carrying the subject in a table cell (e.g. an EIA form's
# "建设内容" column) still identify the subject explicitly; the name is not a
# passing mention when it is declared, acts as the project owner, or appears in
# a document/project title. Bare mentions and filename-only matches stay
# unverified.
_SUBJECT_CONTEXTS = (
    rf"(?:{_SUBJECT_LABELS})\s*[:：]?\s*{{names}}",
    r"受\s*{names}\s*委托",
    r"{names}\s*(?:成立于|拟投资|投资\d)",
    r"{names}[^。；;！？\n]{0,80}?(?:项目|工程)[^。；;！？\n]{0,30}?"
    r"(?:环境影响|应急预案|报告表|报告书|评价|合同|承诺|验收|批复)",
)


def _subject_in_context(report: ParsedReport, names: set[str]) -> bool:
    if not names:
        return False
    alternation = "|".join(sorted((re.escape(name) for name in names), key=len, reverse=True))
    patterns = [context.replace("{names}", alternation) for context in _SUBJECT_CONTEXTS]
    for block in report.blocks:
        text = clean(block.text)
        if any(re.search(pattern, text) for pattern in patterns):
            return True
    return False


_IDENTITY_CACHE: dict[tuple, list[str]] = {}


def identity_issues(report: ParsedReport, task: TaskConfig) -> list[str]:
    """Document-level identity check.

    The result depends only on the parsed document and the target subject, so it
    is memoized: model validation calls this once per candidate, and an
    uncached scan of every block/table cell costs seconds per candidate.
    """
    key = (report.document_id, task.target.name,
           tuple(sorted(clean(alias) for alias in (task.target.aliases or []))))
    cached = _IDENTITY_CACHE.get(key)
    if cached is not None:
        return list(cached)
    value = _identity_issues_uncached(report, task)
    if len(_IDENTITY_CACHE) > 64:
        _IDENTITY_CACHE.clear()
    _IDENTITY_CACHE[key] = value
    return list(value)


def _identity_issues_uncached(report: ParsedReport, task: TaskConfig) -> list[str]:
    names = {clean(task.target.name), *(clean(n) for n in task.target.aliases)}
    explicit = []
    for block in report.blocks:
        if block.table:
            rows = logical_rows(block)
            labels = [match_field("company", v.text) for row in rows for v in row]
            if sum(label is not None for label in labels) < 2 and not any(
                match_field('company', row[index].text) == 'name'
                and row[index + 1].text.strip()
                and not any(match_field(collection, row[index + 1].text) for collection in FIELDS)
                for row in rows for index in range(len(row) - 1)):
                continue
            for row in rows:
                for index, view in enumerate(row[:-1]):
                    if match_field("company", view.text) == "name" and row[index + 1].text.strip():
                        explicit.append(clean(row[index + 1].text))
    if explicit:
        return [] if all(name in names for name in explicit) else ["ambiguous_entity"]
    # Cover/title identity is supporting evidence only when an exact full name appears.
    if any(clean(b.text) in names for b in report.blocks if b.kind == "paragraph"):
        return []
    if _subject_in_context(report, names):
        return []
    return ["identity_unverified"]


_GENERIC_SUBSTANCE_NAMES = {'危废', '危险废物', '危化品', '化学品', '物料', '原辅材料', '风险物质', '危险物质'}
# A table cell often says only 危废; the adjacent narrative names the actual
# substance (e.g. 废润滑油). Resolve only when the narrative states it explicitly.
_SUBSTANCE_FROM_NARRATIVE = re.compile(
    r'(?:环\s*境\s*)?风\s*险\s*物\s*质(?:主\s*要)?(?:为|是|包括|有)[：:]?\s*'
    r'([一-鿿][一-鿿A-Za-z0-9（）()\-]{1,19})')
_HJ169 = re.compile(r'HJ\s*169|建设项目环境风险评价技术导则', re.I)


def _narrative_evidence(report: ParsedReport, block: Block, recent_sources: list[Block], quote: str):
    for source in [block, *reversed(recent_sources[-2:])]:
        if source is not None and quote in source.text:
            return evidence(report, source, quote)
    return None


# EIA "项目组成/建设内容" tables use generic headers (名称/内容/备注) and
# category rows (主体工程/储运工程/环保工程).  Without this rule the table is
# unclassified and a warehouse's location never becomes a structured fact.
_COMPOSITION_CATEGORIES = {
    '主体工程', '辅助工程', '储运工程', '公用工程', '环保工程', '配套工程', '工程内容',
}
_COMPOSITION_TITLE = re.compile(r'项目组成|建设内容|工程组成|项目构成|项目组成一览')
_LOCATION_WITH_PREFIX = re.compile(
    r'(?:位于|设置于|设在|布置在|存放于|储存于|紧邻|处于)\s*([^，。；;\n]{1,40})')
_LOCATION_RELATIVE = re.compile(
    r'([^，。；;\n]{0,16}?(?:东侧|西侧|南侧|北侧|西南角|西北角|东北角|东南角|'
    r'车间内部|厂区内部|车间内|厂区内))')
_AREA_PATTERN = re.compile(
    r'(?:占地|建筑)?面积\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(m2|m²|平方米)')


def _composition_header(rows):
    for index, row in enumerate(rows[:4]):
        texts = [clean(view.text) for view in row if view.text.strip()]
        if '名称' in texts and any('内容' in text for text in texts):
            return index
    return None


def _row_location(text: str) -> str | None:
    match = _LOCATION_WITH_PREFIX.search(text)
    if match:
        value = match.group(1).strip(' :：,，、')
        if value:
            return value
    match = _LOCATION_RELATIVE.search(text)
    if match:
        value = match.group(1).strip(' :：,，、')
        return value or None
    return None


def _row_area(text: str) -> str | None:
    match = _AREA_PATTERN.search(text)
    return f'{match.group(1)}{match.group(2)}' if match else None


def _composition_candidates(report: ParsedReport, block: Block, binding: DocumentBinding,
                            task: TaskConfig, rows, title: str, issues: list[str]) -> list:
    """Extract warehouses from generic project-composition tables.

    The table is identified by its category rows, not by a caption, so nested
    tables and documents without a caption still qualify.  Only warehouse rows
    are emitted here; facilities such as 危废间 are already covered by the
    dedicated 设施名称 table shape.
    """
    header_index = _composition_header(rows)
    if header_index is None:
        return []
    has_category = any(clean(view.text) in _COMPOSITION_CATEGORIES
                       for row in rows[header_index + 1:] for view in row)
    if not has_category and not _COMPOSITION_TITLE.search(title):
        return []
    candidates = []
    for row in rows[header_index + 1:]:
        cells = [view for view in row if view.text.strip() and not view.inherited_from]
        if len(cells) < 3:
            continue
        category_index = next((i for i, view in enumerate(cells)
                               if clean(view.text) in _COMPOSITION_CATEGORIES), None)
        if category_index is None:
            continue
        category = cells[category_index]
        name = next((view for view in cells[category_index + 1:] if view.text.strip()), None)
        if name is None:
            continue
        name_text = clean(name.text)
        if '仓库' not in name_text and '库房' not in name_text:
            continue
        description = max((view for view in cells if view is not name and view is not category),
                          key=lambda view: len(view.text), default=None)
        if description is None or not description.text.strip():
            continue
        record_id = stable_id(report.document_id, report.parser_version, block.block_id, row[0].row)
        row_issues = [*issues, 'composition_table_semantics']
        name_evidence = [evidence(report, block, name.text, view=name)]
        description_evidence = [evidence(report, block, description.text, view=description)]
        candidates.append(make_fact(
            report, block, binding, task, 'warehouses.name', name.text,
            name_evidence, record_id=record_id, issues=row_issues))
        candidates.append(make_fact(
            report, block, binding, task, 'warehouses.description', description.text,
            description_evidence, record_id=record_id, issues=row_issues))
        location = _row_location(description.text)
        if location:
            candidates.append(make_fact(
                report, block, binding, task, 'warehouses.location', location,
                description_evidence, record_id=record_id, issues=row_issues))
        area = _row_area(description.text)
        if area:
            candidates.append(make_fact(
                report, block, binding, task, 'warehouses.area', area,
                description_evidence, record_id=record_id, issues=row_issues))
    return candidates


def make_fact(report: ParsedReport, block: Block, binding: DocumentBinding, task: TaskConfig,
              path: str, raw: str, evs: list, *, record_id: str | None = None,
              unit: str | None = None, scope: str | None = None, method: str = "rule",
              issues: list[str] | None = None, subject_id: str | None = None, site_id: str | None = None,
              as_of: str | None = None) -> Fact:
    normalized = normalize_value(path, raw, unit)
    text = " ".join(ev.quote for ev in evs)
    implementation = "unknown"
    if re.search(r"拟建|拟设|拟配|计划建设|计划配备|拟采取", text):
        implementation = "planned"
    elif re.search(r"应设置|应配备|建议|需设置|应建设", text):
        implementation = "required"
    elif re.search(r"已建|现有|已配|已采取", text):
        implementation = "existing"
    if path.split(".")[0] in STATEMENTS:
        implementation = "reported"
    all_issues = list(dict.fromkeys([*(issues or []), *normalized.issues]))
    if path in {"company.longitude", "company.latitude"} and "coordinate_system_unknown" not in all_issues:
        all_issues.append("coordinate_system_unknown")
    candidate = Fact(fact_id=stable_id(report.document_id, path, record_id, [e.model_dump() for e in evs], method),
        field_path=path, record_id=record_id, value=normalized.value, raw=raw,
        unit=normalized.unit, time_basis=normalized.time_basis, quantity_scope=scope,
        subject_id=subject_id if subject_id is not None else binding.subject_id, site_id=site_id,
        as_of=as_of or (str(binding.material_as_of) if binding.material_as_of else None),
        status=normalized.status, evidence=evs, issues=all_issues, method=method,
        normalization=normalized.normalization, implementation_status=implementation)
    return candidate


def extract_rules(report: ParsedReport, binding: DocumentBinding, task: TaskConfig) -> RuleResult:
    result = RuleResult()
    if not eligible(binding, task):
        result.coverage = [BlockCoverage(document_id=report.document_id, block_id=b.block_id,
                            status="skipped", reason="excluded_document_role_or_subject") for b in report.blocks]
        return result
    identity = identity_issues(report, task)
    recent_text, recent_sources = [], []
    for block in report.blocks:
        start_count = len(result.candidates)
        # OCR text is a candidate source only; it always needs the original image checked.
        block_issues = [*identity, *(["ocr_text_unverified"] if block.position.get("ocr_image") else [])]
        if any(i.affects_completeness and block.block_id in i.block_ids for i in report.issues):
            block_issues.append("source_structure_uncertain")
        # 企业简介常写成“成立于…，法定代表人为…，在…厂房”的长句，
        # 不是键值表；这里用确定性句式补一层，证据仍是原句。
        result.candidates.extend(extract_company_intro(report, block, binding, task, block_issues))
        # "中心坐标：北纬…、东经…" is one sentence, often inside a merged
        # "建设内容" cell.  It has no 中心经度/中心纬度 key/value row, so the
        # company label rules never see it.
        for start, quote, latitude_raw, longitude_raw in centre_coordinate_matches(block.text):
            coordinate_evidence = evidence(report, block, quote, start=start)
            record_id = stable_id(report.document_id, block.block_id, start, "centre_coordinate")
            for path, raw in (("company.latitude", latitude_raw),
                              ("company.longitude", longitude_raw)):
                result.candidates.append(make_fact(
                    report, block, binding, task, path, raw, [coordinate_evidence],
                    record_id=record_id, scope="中心坐标", issues=block_issues))
        if block.table:
            rows = logical_rows(block)
            result.candidates.extend(extract_q_assertions(
                report, block, binding, task, make_fact, stable_id, block_issues))
            plan_rows = [(row[0], row[1], match_field("site_plans", row[0].text)) for row in rows if len(row) == 2 and match_field("site_plans", row[0].text)]
            plan_fields = {field for _, _, field in plan_rows}
            if len(plan_fields) >= 3 and {"scenario", "area"} <= plan_fields:
                record_id = stable_id(report.document_id, report.parser_version, block.block_id, "site_plan")
                for label, value_view, field in plan_rows:
                    if value_view.text.strip():
                        result.candidates.append(make_fact(report, block, binding, task, f"site_plans.{field}", value_view.text,
                            [evidence(report, block, value_view.text, view=value_view), evidence(report, block, label.text, view=label)],
                            record_id=record_id, issues=block_issues))
            # Key/value forms can have several pairs on a row.
            label_count = sum(match_field("company", v.text) is not None for row in rows for v in row)
            is_company = any(match_field("company", row[index].text) == "name" and row[index + 1].text.strip()
                             and not any(match_field(collection, row[index + 1].text) for collection in FIELDS)
                             for row in rows for index in range(len(row) - 1))
            if plan_rows and len(plan_fields) >= 3 and {"scenario", "area"} <= plan_fields:
                pass
            elif is_company:
                for row in rows:
                    for index, view in enumerate(row[:-1]):
                        field = match_field("company", view.text)
                        value_view = row[index + 1]
                        if not field or match_field("company", value_view.text) or not value_view.text.strip():
                            continue
                        path = f"company.{field}"
                        issues = block_issues[:]
                        if value_view.invalid_merge:
                            issues.append("invalid_vertical_merge")
                        if field == "organization_code" and valid_credit_code(clean(value_view.text)):
                            path = "company.credit_code"
                            issues.append("legacy_code_label")
                        evs = [evidence(report, block, value_view.text, view=value_view), evidence(report, block, view.text, view=view)]
                        result.candidates.append(make_fact(report, block, binding, task, path, value_view.text, evs,
                            scope=view.text.strip(), issues=issues))
            else:
                title = " / ".join([*block.section_path, *recent_text[-2:]])
                caption = next((source for source in reversed(recent_sources[-2:]) if re.search(r"(?:19|20)\d{2}年", source.text)), None)
                caption_years = set(re.findall(r"((?:19|20)\d{2})年", caption.text)) if caption else set()
                caption_year = next(iter(caption_years)) if len(caption_years) == 1 else None
                collection, header_index, mapping = classify_table(rows, title)
                composition = []
                if not collection:
                    composition = _composition_candidates(
                        report, block, binding, task, rows, title, block_issues)
                    result.candidates.extend(composition)
                if not collection and not composition and any(v.text.strip() for row in rows for v in row):
                    result.issues.append({'code': 'unclassified_table', 'document_id': report.document_id, 'block_id': block.block_id, 'reason': 'no_unique_semantic_classification', 'recognized_columns': [v.text for row in rows[:5] for v in row if any(header_field(c, v.text) for c in FIELDS)]})
                if collection:
                    context_constraints = []
                    if collection in CALCULATION_FIELDS:
                        context_sources = [source for source in recent_sources if source.block_id in block.section_ids]
                        if recent_sources and recent_sources[-1].order == block.order - 1 and recent_sources[-1] not in context_sources:
                            context_sources.append(recent_sources[-1])
                        context_constraints = [(source, state) for source in context_sources
                                               if (state := implementation_state(source.text)) != "unknown"]
                    inferred_medium = None
                    if (collection in {'risk_substances', 'risk_scores', 'risk_assessments'}
                            and 'medium' not in {name for name, _ in mapping.values()}):
                        medium_pattern = r'涉气|大气|废气|涉水|水环境|废水|地表水|地下水'
                        caption_sources = [source for source in reversed(recent_sources)
                            if re.search(r'表\s*\d|一览表|清单|调查表|评分表', source.text)]
                        medium_source = next((source for source in caption_sources
                            if re.search(medium_pattern, source.text)), None)
                        if medium_source is None:
                            medium_source = next((source for source in reversed(recent_sources)
                                if re.search(medium_pattern, source.text)), None)
                        if medium_source:
                            air = bool(re.search(r'涉气|大气|废气', medium_source.text))
                            water = bool(re.search(r'涉水|水环境|废水|地表水|地下水', medium_source.text))
                            if air != water:
                                inferred_medium = ('air' if air else 'water', medium_source)
                    group = None
                    mapped_fields = {name for name, _ in mapping.values()}
                    standard_match = _HJ169.search(" ".join([block.text, *block.section_path, *recent_text[-2:]]))
                    standard_quote = standard_match.group(0) if standard_match else None
                    if standard_quote and '169' not in standard_quote:
                        code = re.search(r'HJ\s*169(?:-\d{4})?', block.text, re.I)
                        standard_quote = code.group(0) if code else standard_quote
                    for row in rows[header_index + 1:]:
                        nonempty = [v for v in row if v.text.strip() and not v.inherited_from]
                        if not nonempty:
                            continue
                        if len(nonempty) == 1 and nonempty[0].cell.colspan > 1:
                            group = nonempty[0]
                            continue
                        if sum(header_field(collection, v.text) is not None for v in row) >= 2:
                            continue  # repeated header, never a data record
                        is_total = any(re.search(r"合计|总计|小计|\d+(?:m|米|km).*人口", clean(v.text)) for v in nonempty)
                        if collection == "risk_substances":
                            # Q tables often close with a Q/Q/Q/Q/<ratio> row.
                            name_view = next(
                                (v for v in row
                                 if (mapping.get(v.cell.grid_column) or ("", ""))[0] == "name"),
                                None)
                            if name_view and clean(name_view.text).upper() in {"Q", "合计", "总计", "小计"}:
                                is_total = True
                        record_id = stable_id(report.document_id, report.parser_version, block.block_id, row[0].row)
                        # Owner and producing subject refer to the record, not external recipients.
                        producer = next((v.text for v in row if (mapping.get(v.cell.grid_column) or (None,))[0] in {"producer", "owner"} and v.text.strip()), None)
                        if producer is None and collection == "wastes":
                            source_text = next((v.text for v in row if (mapping.get(v.cell.grid_column) or (None,))[0] == "source"), "")
                            producer_match = re.search(r"([\u4e00-\u9fffA-Za-z0-9（）()]+(?:有限责任公司|股份有限公司|有限公司))的?.{0,30}产生", source_text)
                            producer = producer_match.group(1) if producer_match else None
                        foreign = producer and clean(producer) not in {clean(task.target.name), *(clean(n) for n in task.target.aliases)}
                        row_issues = [*block_issues, *(["foreign_subject"] if foreign else [])]
                        contextual = {field: v for v in row if (mapped := mapping.get(v.cell.grid_column)) and (field := mapped[0]) in {"year", "implementation_status", "site"}}
                        year_view = contextual.get("year")
                        row_as_of = clean(year_view.text) if year_view and re.fullmatch(r"\d{4}(?:年)?", clean(year_view.text)) else None
                        row_as_of = row_as_of.rstrip("年") if row_as_of else caption_year
                        state_view = contextual.get("implementation_status")
                        row_state = state_view.text if state_view else ""
                        if not row_state:
                            row_state = " ".join(v.text for v in row if re.search(r"拟建|拟设置|拟配备|建议|应设置|已建|现有", v.text))
                        row_constraints = [(view, state) for view in row
                                           if collection in CALCULATION_FIELDS
                                           and (state := implementation_state(view.text)) != "unknown"]
                        for view in row:
                            mapped = mapping.get(view.cell.grid_column)
                            if not mapped or not view.text.strip():
                                continue
                            field, header = mapped
                            if collection == "receptors" and field == "population" and re.search(r"小型|中型|大型", view.text):
                                field = "scale"
                            evs = [evidence(report, block, view.text, view=view), evidence(report, block, header.text, view=header)]
                            parent_headers = [parent for header_row in rows[:header.row - 1] for parent in header_row
                                if parent.cell.grid_column <= view.cell.grid_column < parent.cell.grid_column + parent.cell.colspan
                                and header_field(collection, parent.text) == field and parent.text.strip()]
                            evs.extend(evidence(report, block, parent.text, view=parent) for parent in parent_headers if parent.cell.cell_id != header.cell.cell_id)
                            evs.extend(evidence(report, block, v.text, view=v) for v in contextual.values() if v.text.strip() and v is not view)
                            if caption_year and not year_view:
                                evs.append(evidence(report, caption, caption.text, start=0))
                            evs.extend(evidence(report, source, source.text, start=0)
                                       for source, _state in context_constraints)
                            evs.extend(evidence(report, block, source.text, view=source)
                                       for source, _state in row_constraints if source is not view)
                            issues = row_issues + (["invalid_vertical_merge"] if view.invalid_merge else [])
                            path = f"{collection}.{field}"
                            raw_value = view.text
                            if (collection == 'risk_substances' and field == 'name'
                                    and clean(raw_value) in _GENERIC_SUBSTANCE_NAMES):
                                match = _SUBSTANCE_FROM_NARRATIVE.search(
                                    " ".join([block.text, *recent_text[-2:]]))
                                narrative_ev = (_narrative_evidence(report, block, recent_sources, match.group(0))
                                                if match else None)
                                if narrative_ev is not None:
                                    raw_value = match.group(1)
                                    evs.append(narrative_ev)
                                    issues.append('substance_name_from_narrative')
                            if collection == 'risk_substances' and standard_quote:
                                issues.append('threshold_standard_mismatch')
                            unit_hint = unit_from_header(header.text) or next((unit_from_header(parent.text) for parent in reversed(parent_headers) if unit_from_header(parent.text)), None)
                            statements = []
                            if recent_sources and recent_sources[-1].order == block.order - 1:
                                source = recent_sources[-1]
                                declaration = re.fullmatch(r'\s*单位[:：]\s*([^，。；\s]+)\s*', source.text)
                                if declaration:
                                    statements.append((declaration[1], evidence(report, source, source.text, start=0)))
                            bound_unit, unit_evs, unit_issues = bind_units(report, block, rows, mapping, collection, row, field, view, header, parent_headers, statements)
                            unit_hint = bound_unit or unit_hint
                            evs.extend(unit_evs)
                            issues.extend(unit_issues)
                            scope = " / ".join(dict.fromkeys([*(p.text.strip() for p in parent_headers), header.text.strip()]))
                            # 合并写法（如“丙烯酸乳液、水性色浆”）拆成多条风险物质记录，
                            # 每条单独一个 record_id，供第七章逐项解析临界量/最大存在量。
                            emit = [(raw_value, record_id)]
                            if collection == 'risk_substances' and field == 'name':
                                parts = [part.strip() for part in re.split(r'[、,，/]', str(raw_value)) if part.strip()]
                                if len(parts) > 1:
                                    emit = [(part, stable_id(report.document_id, report.parser_version,
                                                             block.block_id, row[0].row, 'substance', part))
                                            for part in parts]
                            for emit_value, emit_record_id in emit:
                                emit_issues = list(issues)
                                if len(emit) > 1:
                                    emit_issues.append('substance_name_from_combined_cell')
                                fact = make_fact(report, block, binding, task, path, emit_value, evs,
                                    record_id=emit_record_id, unit=unit_hint, scope=scope, issues=emit_issues,
                                    subject_id="unresolved-foreign" if foreign else None, as_of=row_as_of,
                                    site_id=contextual["site"].text if "site" in contextual else None)
                                if unit_evs and fact.normalization is None:
                                    fact.normalization = {'raw': fact.raw, 'raw_unit': unit_hint,
                                        'multiplier': 1, 'factor': 1, 'from_unit': unit_hint,
                                        'to_unit': fact.unit, 'operation': 'multiply'}
                                if re.search(r"拟建|拟设|拟配|计划", row_state):
                                    fact.implementation_status = "planned"
                                elif re.search(r"建议|应设置|应配备|需设置", row_state):
                                    fact.implementation_status = "required"
                                elif re.search(r"已建|现有|已配备", row_state):
                                    fact.implementation_status = "existing"
                                if context_constraints or row_constraints:
                                    # Explicit non-current scope in a caption/section
                                    # remains a constraint even if a row says existing.
                                    states = {state for _source, state in [*context_constraints, *row_constraints]}
                                    fact.implementation_status = "planned" if "planned" in states else "required"
                                if is_total:
                                    fact.quantity_scope = f"{collection}: {group.text if group else ''} {header.text}"
                                    # Retain the original registered field path; resolver groups it as a total.
                                    fact.issues.append("reported_total")
                                result.candidates.append(fact)
                            if (collection == 'risk_substances' and field == 'name'
                                    and standard_quote and 'basis' not in mapped_fields):
                                basis_ev = _narrative_evidence(report, block, recent_sources, standard_quote)
                                if basis_ev is not None:
                                    basis = make_fact(report, block, binding, task, 'risk_substances.basis',
                                        standard_quote, [basis_ev], record_id=record_id,
                                        issues=['threshold_standard_mismatch'],
                                        subject_id="unresolved-foreign" if foreign else None,
                                        as_of=row_as_of,
                                        site_id=contextual["site"].text if "site" in contextual else None)
                                    if re.search(r"拟建|拟设|拟配|计划", row_state):
                                        basis.implementation_status = "planned"
                                    elif re.search(r"建议|应设置|应配备|需设置", row_state):
                                        basis.implementation_status = "required"
                                    elif re.search(r"已建|现有|已配备", row_state):
                                        basis.implementation_status = "existing"
                                    result.candidates.append(basis)
                            if field == 'notes' and 'storage_mode' in FIELDS[collection]:
                                storage = re.fullmatch(r'\s*(?:储存方式[:：]?\s*)?(桶装|袋装|罐装|瓶装|散装|槽罐储存|储罐储存|密闭储存)\s*', view.text)
                                if storage:
                                    result.candidates.append(make_fact(report, block, binding, task,
                                        f'{collection}.storage_mode', storage[1], evs,
                                        record_id=record_id, issues=issues, as_of=row_as_of))
                        if inferred_medium and 'medium' not in {name for name, _ in mapping.values()}:
                            medium_value, medium_source = inferred_medium
                            result.candidates.append(make_fact(
                                report, block, binding, task, f'{collection}.medium', medium_value,
                                [evidence(report, medium_source, medium_source.text, start=0)],
                                record_id=record_id, issues=row_issues, as_of=row_as_of,
                                subject_id="unresolved-foreign" if foreign else None,
                                site_id=contextual["site"].text if "site" in contextual else None))
                        if group and "group" in FIELDS[collection] and not is_total:
                            result.candidates.append(make_fact(report, block, binding, task, f"{collection}.group", group.text,
                                [evidence(report, block, group.text, view=group)], record_id=record_id, issues=row_issues))
                        if group and collection == "tanks":
                            result.candidates.append(make_fact(report, block, binding, task, "tanks.area", group.text,
                                [evidence(report, block, group.text, view=group)], record_id=record_id, issues=row_issues))
        else:
            recent_text.append(block.text)
            recent_sources.append(block)
            result.candidates.extend(extract_assertions(report, block, binding, task, make_fact, stable_id, block_issues))
            # Exact attribute relationship within a sentence; models handle other descriptions.
            if not str(block.position.get("style", "")).upper().startswith("TOC"):
                for match in re.finditer(r"(?:本公司|本企业|全厂|公司)?(?:现有)?(?:职工人数|员工人数|从业人数|职工|员工)\s*(?:为|共|有|:|：)?\s*(\d+)\s*人", block.text):
                    raw = match.group(1) + "人"
                    quote = match.group(0)
                    result.candidates.append(make_fact(report, block, binding, task, "company.employee_count", raw,
                        [evidence(report, block, quote, start=match.start())], scope="职工人数", issues=[*block_issues, "paragraph_subject_review"]))
        extracted = len(result.candidates) > start_count
        heading = block.block_id in {s.section_id for s in report.sections}
        result.coverage.append(BlockCoverage(document_id=report.document_id, block_id=block.block_id,
            status="rules_extracted" if extracted else "skipped" if heading or not block.text.strip() else "not_extracted",
            reason=None if extracted else "heading_or_empty" if heading or not block.text.strip() else "no_registered_rule_match"))
    if (report.parser_version.startswith("dwg-text-") and report.filename.lower().endswith(".dwg")
            and all("entity_handle" in block.position for block in report.blocks)):
        from .cad_rules import extract_cad_rules
        cad = extract_cad_rules(report, binding, task, identity)
        result.candidates.extend(cad.candidates)
        extracted = {c.block_id for c in cad.coverage if c.status == "rules_extracted"}
        for item in result.coverage:
            if item.block_id in extracted:
                item.status, item.reason = "rules_extracted", None
        result.issues.extend(cad.issues)
    return result
