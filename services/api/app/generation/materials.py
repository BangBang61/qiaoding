"""Small, evidence-linked generation views of immutable enterprise snapshots."""
import copy
import json
import os
import re
from app.enterprise_facts.fact_index import build_fact_index, compact_attribute, canonical_path


def _spec_for(pack: dict):
    from app.document_types import get_spec
    return get_spec(pack.get('document_type') or 'emergency_plan')


# Source materials stay lossless in the task archive. The chapter view keeps only
# what the writer needs: the table grid (cell ids, spans, merge anchors) is
# rendered once to TSV, so merged headers remain readable without the JSON bulk.
_SOURCE_VIEW_KEYS = ('version', 'material_id', 'kind', 'topics', 'subject_id',
                     'as_of', 'section_path', 'status', 'issues')
_EVIDENCE_VIEW_KEYS = ('filename', 'block_id', 'page', 'row', 'grid_column', 'quote')


def _table_tsv(table: dict) -> str:
    """Render a parsed table as TSV, filling horizontally/vertically merged cells."""
    rows = table.get('rows') or []
    text_by_id, width = {}, 0
    for row in rows:
        for cell in row.get('cells') or []:
            if cell.get('cell_id'):
                text_by_id[cell['cell_id']] = str(cell.get('text') or '')
            width = max(width, int(cell.get('grid_column') or 0)
                        + max(1, int(cell.get('colspan') or 1)))
    if not width:
        return ''
    anchors, lines = {}, []
    for row in rows:
        grid = [''] * width
        for cell in row.get('cells') or []:
            column = int(cell.get('grid_column') or 0)
            span = max(1, int(cell.get('colspan') or 1))
            text = str(cell.get('text') or '')
            if not text and (cell.get('vertical_merge') == 'continue' or cell.get('merge_anchor')):
                text = anchors.get(column) or text_by_id.get(cell.get('merge_anchor') or '', '')
            if cell.get('vertical_merge') == 'restart':
                for column_index in range(column, min(width, column + span)):
                    anchors[column_index] = text
            for column_index in range(column, min(width, column + span)):
                grid[column_index] = text
        line = '\t'.join(grid).rstrip()
        if line:
            lines.append(line)
    return '\n'.join(lines)


def _evidence_view(item: dict, *, include_quote: bool = True) -> dict:
    keys = _EVIDENCE_VIEW_KEYS if include_quote else _EVIDENCE_VIEW_KEYS[:-1]
    return {key: item[key] for key in keys
            if key in item and item[key] is not None}


def generation_source_material(item: dict) -> dict:
    """Project a source material to the chapter-writing view (no table grid)."""
    result = {key: item[key] for key in _SOURCE_VIEW_KEYS if key in item}
    text = item.get('text') or ''
    if item.get('kind') == 'table' and item.get('table'):
        rendered = _table_tsv(item['table'])
        if rendered:
            text = rendered
    result['text'] = text
    result['context'] = [_evidence_view(ev) for ev in item.get('context') or []]
    # ``text`` already carries the whole block, so repeating it in every
    # evidence quote doubles the payload; keep only the source location.
    result['evidence'] = [_evidence_view(ev, include_quote=False)
                          for ev in item.get('evidence') or []]
    return result


def _split_source_text(text, limit):
    """Split on line boundaries; only over-long single lines are hard-cut."""
    chunks, current, size = [], [], 0
    for line in text.splitlines():
        if len(line) > limit:
            if current:
                chunks.append('\n'.join(current))
                current, size = [], 0
            chunks.extend(line[start:start + limit] for start in range(0, len(line), limit))
            continue
        if current and size + len(line) + 1 > limit:
            chunks.append('\n'.join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append('\n'.join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def source_material_chunks(item, limit=1500):
    """Bound one source unit so a single giant table cell cannot crowd out the rest."""
    view = generation_source_material(item)
    text = view.get('text') or ''
    if len(text) <= limit:
        return [view]
    parts = _split_source_text(text, limit)
    chunks = []
    for index, part in enumerate(parts, 1):
        chunk = dict(view)
        chunk['material_id'] = f"{item['material_id']}#p{index}"
        chunk['parent_material_id'] = item['material_id']
        chunk['part'] = index
        chunk['parts'] = len(parts)
        chunk['text'] = part
        if index != 1:
            # Location and context belong to the parent unit once, not every part.
            chunk['context'] = []
            chunk['evidence'] = []
        chunks.append(chunk)
    return chunks


def _stage_source_topic_config(pack, stage):
    """Return (allowed topics, whether overlap ordering applies).

    An explicit ``source_topics`` stage entry filters and ranks by topic
    overlap. Stages without one use ``default_source_topics`` as a plain filter
    (None means all topics) and keep original order, matching the previous
    "all topics" behavior for emergency plan / risk assessment.
    """
    spec = _spec_for(pack)
    configured = spec.source_topics.get(stage)
    if configured is not None:
        return configured, True
    return spec.default_source_topics, False


def _stage_source_topics(pack, stage):
    """Risk reports keep all excerpts except the preface, which needs none.

    The preface is generic background and purpose; supplying enterprise evidence
    there made the model restate the company profile that belongs to chapter 3.
    """
    return _stage_source_topic_config(pack, stage)[0]


def source_material_index(pack, stage, *, budget=None):
    """Compact directory of relevant source units, so omitted text is still known."""
    limit = budget if budget is not None else int(os.getenv('SOURCE_INDEX_CHAR_BUDGET', '15000'))
    topics = _stage_source_topics(pack, stage)
    rows = []
    for item in pack.get('source_materials', []):
        if topics is not None and not topics.intersection(item.get('topics') or []):
            continue
        excerpt = re.sub(r'\s+', ' ', item.get('text') or '')[:120]
        rows.append([item['material_id'], item.get('topics') or [], item.get('section_path') or [],
                     item.get('kind'), excerpt])
        if len(json.dumps(rows, ensure_ascii=False, separators=(',', ':'))) > limit:
            rows.pop()
            break
    return rows


def select_source_materials(pack, stage, *, budget):
    """Select source chunks by stage topic overlap, under a dedicated budget."""
    from app.enterprise_facts.source_materials import merge_source_materials, SOURCE_NOTE
    topics, prioritize = _stage_source_topic_config(pack, stage)
    relevant, irrelevant, chosen, omitted = [], [], [], []
    for item in merge_source_materials(pack.get('source_materials', [])):
        if topics is not None and not topics.intersection(item['topics']):
            irrelevant.append(item['material_id'])
            continue
        relevant.append(item)
    # More topic overlap first; original order stays stable for ties (including
    # stages that only use default_source_topics without explicit ranking).
    ordered = [item for _, item in sorted(
        enumerate(relevant),
        key=lambda pair: (-len(set(pair[1]['topics']) & topics) if prioritize and topics else 0, pair[0]))]
    queues = [(item, source_material_chunks(item)) for item in ordered]
    used, expanded, partial = 0, [], []
    included = {item['material_id']: 0 for item in ordered}
    position = 0
    while any(position < len(chunks) for _, chunks in queues):
        for item, chunks in queues:
            if position >= len(chunks):
                continue
            chunk = chunks[position]
            size = len(json.dumps(chunk, ensure_ascii=False, separators=(',', ':')))
            if used + size > budget:
                continue
            chosen.append(chunk)
            expanded.append(chunk['material_id'])
            used += size
            included[item['material_id']] += 1
        position += 1
    for item, chunks in queues:
        if included[item['material_id']] == 0:
            omitted.append(item['material_id'])
        elif included[item['material_id']] < len(chunks):
            partial.append(item['material_id'])
    return chosen, dict(expanded_source_material_ids=expanded,
        budget_omitted_source_material_ids=omitted,
        partially_expanded_source_material_ids=partial,
        irrelevant_source_material_ids=irrelevant,
        source_material_note=SOURCE_NOTE), used


# 清单里的 ID 列表只用于提示词审计。资料多时全量 ID 会挤占正文预算
# （数百条×32 字符），因此在视图里保留样本并附总数；完整清单仍在任务产物中。
SOURCE_MANIFEST_ID_LIMIT = 40


def compact_source_manifest(manifest: dict) -> dict:
    """Cap ID lists in a selection manifest, keeping totals for audit."""
    if not isinstance(manifest, dict):
        return manifest
    compact = dict(manifest)
    for key, value in list(manifest.items()):
        if key.endswith('_ids') and isinstance(value, list) and len(value) > SOURCE_MANIFEST_ID_LIMIT:
            compact[key] = value[:SOURCE_MANIFEST_ID_LIMIT]
            compact[key[:-4] + '_count'] = len(value)
    return compact


def _record_source_audit(audit, mode, stage, source_manifest, chunks, source_size,
                         source_budget, fact_budget):
    """Keep the full source-selection audit out of the prompt, for run artifacts."""
    if audit is None:
        return
    audit.update({'mode': mode, 'stage': stage,
                  'fact_budget': fact_budget, 'source_budget': source_budget,
                  'source_chars': source_size,
                  'selected_source_material_ids': [c.get('material_id') for c in chunks],
                  'source_manifest': source_manifest})


def chapter_context(text: str, budget: int = 1900) -> str:
    """Structured draft context; facts still come from the pinned shared pack."""
    if budget < 100:
        raise ValueError('fact_pack_budget_exceeded: chapter_context minimum 100')
    signals = r'指挥|组长|负责人|响应|分钟|小时|值班|已建|拟建|待确认|待核实|[RS]\d{2}|图\s*\d|表\s*\d'
    lines = text.splitlines()
    priority = [line[:500] for line in lines if re.search(signals, line)]
    context = {'status': 'draft', 'note': '前章节选，草稿安排不提升为企业事实',
               'table_index': list(dict.fromkeys(line.strip() for line in lines
                   if re.match(r'^\s*表\s*\d+[.\d]*[-－]\d+\s+', line))),
               'coordination': [], 'excerpt': text[:min(500, budget // 3)]}
    while len(json.dumps(context, ensure_ascii=False)) > budget and context['excerpt']:
        context['excerpt'] = context['excerpt'][:-1]
    for line in dict.fromkeys(priority):
        context['coordination'].append(line)
        if len(json.dumps(context, ensure_ascii=False)) > budget:
            context['coordination'].pop()
            break
    return json.dumps(context, ensure_ascii=False)


def chapter_calculations(pack, stage):
    """Keep chapter bindings and audit identities, removing repeated candidates."""
    calculations = pack.get('calculations', {})
    spec = _spec_for(pack)
    if spec.calculation_mode == 'ledger':
        # Preserve the complete calculation ledger, including substituted inputs.
        return copy.deepcopy(calculations) if stage in spec.full_calculation_stages else {'entries': []}
    entries = []
    for original in calculations.get('entries', []):
        if stage is not None and not any(s.split(':')[0] == f'{stage:02d}' for s in original.get('stages', [])):
            continue
        entry = copy.deepcopy(original)
        if entry.get('kind') in {'q', 'q_hj941', 'm', 'm_air', 'm_water', 'e_air', 'e_water',
                                 'risk_grade', 'enterprise_risk', 'grade_check', 'substance_lookup'}:
            # The immutable writing pack contains every row and its evidence.
            # Keep scalars and source counts here so inventories do not consume
            # the entire chapter budget or force the final grade out of view.
            entry['input_record_count'] = len({s.get('record_id') for s in entry.get('inputs', {}).values()
                                               if s.get('record_id')})
            entry['input_detail_location'] = '本任务完整编写资料包；按计算ID及记录版本核对逐项参数和原文证据'
            entry['inputs'] = {name: {k: source[k] for k in ('value', 'unit', 'fact_ids', 'calculation_id', 'revision')
                                     if k in source}
                               for name, source in entry.get('inputs', {}).items()
                               if not name.endswith(('.assessment_id', '.medium'))
                               and (entry['kind'] not in {'q', 'm'} or name.endswith(
                                   ('.inventory_complete', '.scoring_complete', '.process_score')))}
            # Full substituted parameters remain in the source writing pack.
            # Values already include inventory contributions and scored rows.
            entry.get('result', {}).pop('substituted_parameters', None)
            values = entry.get('result', {}).get('values', {})
            for key in ('contributions', 'indicators'):
                if key in values:
                    values[key + '_count'] = len(values.pop(key))
        entries.append(entry)
    result = {**calculations, 'entries': entries}
    if stage == 3:
        result['presentation_note'] = ('风险分级记录供审核核验，完整记录保存在编写资料包；'
            '3.1企业基本信息中的风险等级小节（按本章实际子节编号）只写风险等级结论：'
            '本次台账已有可用等级的，直接写该等级并注明按HJ 941-2018由本次资料评价，'
            '该等级须与第七章同一份冻结台账一致；'
            '台账无可用等级但有报告等级结论的，注明报告名称及章节或页码（可为《环境影响报告书》）。'
            '该小节不展开Q/M/E分档、公式、计算ID或试算表，不得照抄来源句中的Q/E/M数值或分档字母；缺失或冲突简述待核实，不冒充已确认等级。'
            '事故废水校核仍在对应节展开。')
    return result


_CALCULATION_RESULT_LIST_KEYS = ('contributions', 'indicators')


def _compact_calculation_entry(entry):
    """Keep values/status; drop audit-only substituted inputs and list detail.

    The frozen task pack keeps the complete ledger. The prompt view only needs
    the conclusion and its scalars, so these fields can be trimmed when the
    baseline view itself exceeds its budget.
    """
    entry = copy.deepcopy(entry)
    result = entry.get('result')
    if isinstance(result, dict):
        result.pop('substituted_parameters', None)
        values = result.get('values')
        if isinstance(values, dict):
            for key in _CALCULATION_RESULT_LIST_KEYS:
                if isinstance(values.get(key), list):
                    values[key + '_count'] = len(values.pop(key))
    inputs = entry.get('inputs')
    if isinstance(inputs, dict):
        entry['input_record_count'] = len({
            source.get('record_id') for source in inputs.values()
            if isinstance(source, dict) and source.get('record_id')})
        entry['input_detail_location'] = '完整参数与原文证据见本任务编写资料包'
        entry['inputs'] = {
            name: {key: source[key] for key in
                   ('value', 'unit', 'fact_ids', 'calculation_id', 'revision')
                   if key in source}
            for name, source in inputs.items()
            if isinstance(source, dict)
            and not name.endswith(('.assessment_id', '.medium'))
        }
    return entry


def _compact_calculations(calculations):
    compacted = copy.deepcopy(calculations)
    entries = compacted.get('entries')
    if isinstance(entries, list):
        compacted['entries'] = [_compact_calculation_entry(entry) for entry in entries]
    compacted['compacted'] = True
    return compacted


def _drop_calculations(calculations):
    """Keep the ledger shell so the writer knows it exists but was omitted."""
    entries = list(calculations.get('entries') or [])
    dropped = {key: value for key, value in calculations.items() if key != 'entries'}
    dropped['entries'] = []
    dropped['omitted_entry_count'] = len(entries)
    return dropped


def _generation_pack(pack: dict, stage: int, *, shared_budget=8000, detail_budget=24000,
                    requirement_ids=None, overlay=None, source_budget=None,
                    audit=None) -> dict:
    """Remove duplicated graph/material representations, retaining review states.

    The API's full writing pack and archived source facts remain unchanged. This
    view selects collections per chapter; it never approves pending candidates.
    """
    spec = _spec_for(pack)
    collections = spec.collections.get(stage)
    preface = stage == 1 and spec.preface_company_only
    selected_ids = set(requirement_ids or [])
    requirements = [r for r in (overlay or {}).get('requirements', []) if r['id'] in selected_ids]
    required_paths = {canonical_path(r['field_path']) for r in requirements if r.get('field_path')}

    def selected(path):
        # The preface only needs the enterprise name; address/project/process
        # facts belong to chapter 3 and pull the company profile into chapter 1.
        if preface:
            return canonical_path(path) == 'company.name'
        return (canonical_path(path) in required_paths
                # The source risk grade drives 3.1.3 even though source_assertions
                # is not a stage-3 survey collection.
                or (stage == 3 and path == 'source_assertions.grade')
                # A source Q table supports the Q<1 screening path in chapter 7
                # even when the calculation ledger cannot resolve every scope field.
                or (stage == 7 and path == 'source_assertions.q_expression')
                or collections is None
                or path.split('.')[0].split('[')[0] in {'company', 'extensions', *collections})

    result = {key: pack.get(key) for key in ('task_id', 'enterprise_name', 'report_as_of', 'scope_note')}
    result.update(can_finalize=False, approved_facts=[], approved_relations=[], review_required_facts=[])
    evidence_ids = set()
    entity_ids = set()
    for attribute in pack.get('review_required_facts', []):
        field = attribute['field']
        if not selected(attribute['field_path']) or field['status'] == 'missing':
            continue
        row = compact_attribute(attribute)
        for candidate in row['candidates']:
            evidence_ids.update(candidate['evidence_ids'])
        result['review_required_facts'].append(row)
        evidence_ids.update(row['evidence_ids'])
        entity_ids.add(row['entity_id'])
    result['review_required_relations'] = [r for r in pack.get('review_required_relations', [])
                                           if r['subject_id'] in entity_ids or r['object_id'] in entity_ids]
    if preface:
        result['review_required_relations'] = []
    for relation in result['review_required_relations']:
        evidence_ids.update(relation.get('evidence_ids', []))
        entity_ids.update((relation['subject_id'], relation['object_id']))
    result['entities'] = [{k: v for k, v in e.items() if k in {'entity_id', 'entity_type', 'name', 'source_record_id'}}
                          for e in pack.get('entities', []) if e['entity_id'] in entity_ids]
    result['evidence'] = [{k: v for k, v in ev.items() if v is not None and k in {
        'evidence_id', 'filename', 'page', 'block_id', 'row', 'grid_column', 'quote'}}
        for ev in pack.get('evidence', []) if ev['evidence_id'] in evidence_ids]
    result['calculations'] = chapter_calculations(pack, stage)
    result['missing_fields'] = sorted({re.sub(r'\[[^\]]+\]', '[]', p)
                                      for p in pack.get('missing_fields', []) if selected(p)})
    issues = {}
    for issue in pack.get('issues', []):
        if isinstance(issue, dict):
            key = tuple(issue.get(k) for k in ('document_id', 'stage', 'code', 'severity', 'affects_completeness'))
            if key not in issues:
                issues[key] = {k: issue[k] for k in ('document_id', 'code', 'severity', 'affects_completeness') if k in issue}
                issues[key].update(count=0, example=issue.get('message'))
            issues[key]['count'] += 1
        else:
            issues[json.dumps(issue, ensure_ascii=False)] = issue
    result['issues'] = list(issues.values())
    index = build_fact_index(pack)
    if preface:
        index['shared_facts'] = [row for row in index['shared_facts']
                                 if canonical_path(row['path']) == 'company.name']
    def length(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    def row_evidence_ids(row):
        return set(row['evidence_ids']) | {eid for c in row['candidates'] for eid in c['evidence_ids']}
    evidence_by_id = {ev['evidence_id']: {k: v for k, v in ev.items() if v is not None and k in {
        'evidence_id', 'filename', 'document_id', 'page', 'block_id', 'row', 'grid_column', 'quote'}}
        for ev in pack.get('evidence', [])}
    shared_evidence = {eid for row in index['shared_facts'] for eid in row_evidence_ids(row)}

    def shared_evidence_view(evidence):
        """Coordinates only: the full quote stays on disk and in the detail view."""
        return {k: evidence[k] for k in (
            'evidence_id', 'filename', 'page', 'block_id', 'row', 'grid_column')
            if evidence.get(k) is not None}

    shared_length = length(index['shared_facts']) + length([
        shared_evidence_view(evidence_by_id[eid]) for eid in sorted(shared_evidence) if eid in evidence_by_id])
    if shared_length > shared_budget:
        raise ValueError(f'fact_pack_budget_exceeded: shared_facts {shared_length}>{shared_budget}')
    expanded, omitted, detail, used = [], [], [], 0
    evidence_ids = set(shared_evidence)
    entity_ids = {row['entity_id'] for row in index['shared_facts']}
    prioritized = sorted(result['review_required_facts'], key=lambda row: canonical_path(row['path']) not in required_paths)
    for row in prioritized:
        new_evidence = row_evidence_ids(row) - evidence_ids
        size = length(row) + length([evidence_by_id[eid] for eid in sorted(new_evidence) if eid in evidence_by_id])
        if used + size > detail_budget:
            omitted.append(row['path'])
        else:
            detail.append(row)
            expanded.append(row['path'])
            used += size
            evidence_ids.update(new_evidence)
            entity_ids.add(row['entity_id'])
    result['review_required_facts'] = detail
    result.update(index)
    if preface:
        result['shared_facts'] = [row for row in result.get('shared_facts', [])
                                  if canonical_path(row['path']) == 'company.name']
        result['presence_index'] = {path: entry for path, entry in result['presence_index'].items()
                                    if path == 'company.name'}
    relations, omitted_relations = [], []
    for relation in result['review_required_relations']:
        if relation['subject_id'] not in entity_ids and relation['object_id'] not in entity_ids:
            continue
        new_evidence = set(relation.get('evidence_ids', [])) - evidence_ids
        size = length(relation) + length([evidence_by_id[eid] for eid in sorted(new_evidence) if eid in evidence_by_id])
        if used + size > detail_budget:
            omitted_relations.append(relation.get('relation_id'))
        else:
            used += size
            relations.append(relation)
            evidence_ids.update(new_evidence)
            entity_ids.update((relation['subject_id'], relation['object_id']))
    result['review_required_relations'] = relations
    for row in index['shared_facts']:
        if preface and canonical_path(row['path']) != 'company.name':
            continue
        evidence_ids.update(row['evidence_ids'])
        for candidate in row['candidates']:
            evidence_ids.update(candidate['evidence_ids'])
        entity_ids.add(row['entity_id'])
    result['evidence'] = [shared_evidence_view(ev) if ev['evidence_id'] in shared_evidence else
        {k: v for k, v in ev.items() if v is not None and k in {
            'evidence_id', 'filename', 'document_id', 'page', 'block_id', 'row', 'grid_column', 'quote'}}
        for ev in pack.get('evidence', []) if ev['evidence_id'] in evidence_ids]
    result['entities'] = [{k: v for k, v in e.items() if k in {'entity_id', 'entity_type', 'name', 'source_record_id'}}
                          for e in pack.get('entities', []) if e['entity_id'] in entity_ids]
    result['selection_manifest'] = {'expanded': sorted(set(expanded)),
        'shared': sorted({row['path'] for row in index['shared_facts']}),
        'indexed_only': sorted(set(index['presence_index']) - {canonical_path(p) for p in expanded}
                               - {canonical_path(row['path']) for row in index['shared_facts']}),
        'budget_omitted': sorted(set(omitted)),
        'omitted_relation_ids': omitted_relations,
        'budgets': {'shared': shared_budget, 'details': detail_budget},
        'lengths': {'shared': shared_length, 'details': used}}
    if preface:
        result['selection_manifest']['shared'] = ['company.name']
        result['selection_manifest']['indexed_only'] = []
    result['schema_version'] = pack.get('schema_version', '1.0')
    result['rules_version'] = pack.get('rules_version')
    result['selection_note'] = '仅选本章相关集合；缺项按字段汇总，未找到不代表不存在。候选与历史记载均待核实。'
    result['selection_manifest']['lengths']['presence_index'] = length(result['presence_index'])
    result['selection_manifest']['lengths']['view_without_length_record'] = length(result)
    if requirement_ids is not None:
        omitted_paths = {canonical_path(path) for path in omitted}
        omitted_requirements = {r['id'] for r in requirements
                                if r.get('field_path') and canonical_path(r['field_path']) in omitted_paths}
        # The roster is a compact table source; its 40+ individual overlay facts
        # would crowd out chapter facts, so they stay in the audit artifacts.
        roster = (overlay or {}).get('contact_roster') or []
        if stage in spec.contact_roster_stages and roster:
            result['external_contact_roster'] = roster
            result['external_contact_roster_note'] = (
                '属地应急联络清单（公开来源、待核实）：生成表8.1-2时逐条采用名称与电话，'
                '不得改写号码、不得增删单位、不得写成已建立协作或24小时值守。'
                '来源只在资料包留档，正文不要输出网址或查询日期。')
        result['overlay_facts'] = []
        overlay_evidence = {e['evidence_id']: e for e in (overlay or {}).get('evidence', [])}
        for fact in (overlay or {}).get('facts', []):
            if fact.get('quantity_scope') == 'roster':
                continue
            if not selected_ids.intersection(fact.get('requirement_ids', [])):
                continue
            path = fact.get('field_path') or fact['property_key']
            result['presence_index'].setdefault(path, {'status': 'present_pending', 'record_count': 0,
                'attribute_ids': [], 'evidence_ids': []})
            presence = result['presence_index'][path]
            presence['record_count'] += 1
            presence.setdefault('attribute_ids', []).append(fact['fact_id'])
            presence.setdefault('evidence_ids', []).extend(fact['evidence_ids'])
            additions = [overlay_evidence[eid] for eid in fact['evidence_ids']
                         if eid not in evidence_ids and eid in overlay_evidence]
            size = length(fact) + length(additions)
            if used + size > detail_budget:
                omitted_requirements.update(selected_ids.intersection(fact['requirement_ids']))
                continue
            used += size
            result['overlay_facts'].append(fact)
            result['evidence'].extend(additions)
            evidence_ids.update(fact['evidence_ids'])
        result['selection_manifest']['budget_omitted_requirement_ids'] = sorted(omitted_requirements)
        result['selection_manifest']['lengths']['details'] = used
    # Source text has its own budget; details no longer starve it to zero.
    source_budget = (source_budget if source_budget is not None
                     else int(os.getenv('SOURCE_MATERIAL_CHAR_BUDGET', '30000')))
    sources, source_manifest, source_size = select_source_materials(pack, stage, budget=source_budget)
    _record_source_audit(audit, 'full_pack', stage, source_manifest, sources,
                         source_size, source_budget, shared_budget + detail_budget)
    result['source_materials'] = sources
    result['source_material_index'] = source_material_index(pack, stage)
    result['selection_manifest'].update(compact_source_manifest(source_manifest))
    result['selection_manifest']['lengths']['source_materials'] = source_size
    result['selection_manifest']['lengths']['source_index'] = _serialized_length(
        result['source_material_index'])
    result['selection_manifest']['lengths']['details'] = used
    return result


def fact_digest(pack, stage=None, budget=None):
    """Every valued fact for this stage's collections, values only.

    The digest is awareness, not evidence: it carries no candidates, quotes or
    record structure, so it can stay small enough to ride along with each
    chapter while detail rows keep the review/evidence contract.
    """
    limit = budget if budget is not None else int(os.getenv('FACT_DIGEST_CHAR_BUDGET', '40000'))
    spec = _spec_for(pack)
    allowed = None if stage is None else set(spec.collections.get(stage, frozenset())) | {'company', 'extensions'}
    preface = stage == 1 and spec.preface_company_only
    rows = []
    for attribute in pack.get('review_required_facts', []):
        field = attribute.get('field') or {}
        if field.get('status') == 'missing':
            continue
        path = attribute.get('field_path')
        if not path or (allowed is not None and path.split('.', 1)[0] not in allowed):
            if not (stage == 7 and path == 'source_assertions.q_expression'):
                continue
        if preface and path != 'company.name':
            continue
        value = field.get('value')
        if isinstance(value, str):
            value = re.sub(r'\s+', ' ', value).strip()
        rows.append([path, value, field.get('unit'), field.get('status')])
        if _serialized_length(rows) > limit:
            rows.pop()
            break
    return rows


def attach_fact_digest(view, pack, stage=None, *, total_budget=None):
    digest = fact_digest(pack, stage)
    if not digest:
        return view
    original_view = view
    view = dict(view)
    view['fact_digest'] = digest
    view['fact_digest_note'] = ('本章相关集合的全量事实摘要，只有值与状态，不含候选和证据；'
                                '了解已有记载用摘要，细节与候选以 review_required_facts 为准。'
                                '正文不输出内部证据编号。')
    manifest = view.get('selection_manifest')
    if isinstance(manifest, dict):
        manifest = dict(manifest)
        view['selection_manifest'] = manifest
        manifest['fact_digest_rows'] = len(digest)
        manifest['fact_digest_characters'] = _serialized_length(digest)
    if total_budget is not None and _serialized_length(view) > total_budget:
        view['fact_digest_note'] = ('事实摘要受预算限制，未展开不代表未提供；'
                                    '完整事实及证据见冻结任务资料包。')
        while digest and _serialized_length(view) > total_budget:
            digest.pop()
            if isinstance(manifest, dict):
                manifest['fact_digest_rows'] = len(digest)
                manifest['fact_digest_characters'] = _serialized_length(digest)
        if _serialized_length(view) > total_budget:
            return original_view  # Even the digest metadata cannot fit.
    return view


def _serialized_length(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))


def compact_inventory_enabled():
    return os.getenv('COMPACT_INVENTORY', '0').strip().lower() not in (
        '0', 'false', 'no', '')


def _quote_window(quote, value, limit=260):
    """Keep a short window around the fact value; the full quote stays on disk."""
    text = str(quote or '')
    if len(text) <= limit:
        return text
    needle = '' if value in (None, '') else str(value)
    index = text.find(needle) if needle else -1
    if index >= 0:
        start = max(0, index - 100)
        end = min(len(text), index + len(needle) + 140)
        return text[start:end]
    return text[:limit]


def _prompt_evidence_view(evidence, value):
    row = {key: evidence.get(key) for key in (
        'evidence_id', 'filename', 'block_id', 'page', 'row', 'grid_column')
        if evidence.get(key) is not None}
    row['quote'] = _quote_window(evidence.get('quote'), value)
    return row


def compact_inventory_attribute(attribute):
    """List-level inventory row: value/unit/evidence only, no candidates/issues."""
    field = attribute['field']
    return {'id': attribute['attribute_id'], 'entity_id': attribute['entity_id'],
            'path': attribute['field_path'], 'value': field.get('value'),
            'unit': field.get('unit'), 'status': field['status'],
            'evidence_ids': attribute.get('evidence_ids', [])}


def _scenario_attribute_ids(pack):
    """Ordered risk-source facts for stage-13 scenario judging.

    Stage 13's requirements do not request wastes/facilities explicitly, so the
    bounded view would otherwise carry only company fields. Group by record and
    round-robin across collections so a large wastes table cannot consume the
    whole detail budget before facilities are included.
    """
    from .onsite_scenarios import PRIORITY_COLLECTIONS, FIELD_WHITELIST, FIELD_PRIORITY
    records = {}
    for attribute in pack.get('review_required_facts', []) + pack.get('approved_facts', []):
        path = str(attribute.get('field_path') or '')
        collection, _, field = path.partition('.')
        if collection not in PRIORITY_COLLECTIONS:
            continue
        allowed = FIELD_WHITELIST.get(collection)
        if allowed is not None and field not in allowed:
            continue
        field_data = attribute.get('field') or {}
        if field_data.get('status') == 'missing':
            continue
        if field_data.get('value') in (None, '', [], {}):
            continue
        order = FIELD_PRIORITY.get(collection, ())
        rank = order.index(field) if field in order else len(order)
        record_key = attribute.get('entity_id') or attribute['attribute_id']
        records.setdefault(collection, {}).setdefault(record_key, []).append(
            (rank, path, attribute['attribute_id']))
    bundles = {}
    for collection, by_record in records.items():
        ordered = []
        for record_key in sorted(by_record):
            fields = sorted(by_record[record_key])
            # Per record, keep the identifying/quantity fields first.
            ordered.append([fid for _, _, fid in fields[:6]])
        bundles[collection] = ordered
    ordered = []
    max_records = max((len(items) for items in bundles.values()), default=0)
    for index in range(max_records):
        for collection in PRIORITY_COLLECTIONS:
            items = bundles.get(collection) or []
            if index < len(items):
                ordered.extend(items[index])
    return ordered


def bounded_generation_view(pack, overlay, requirements, matches, budget, *, stage=None,
                            source_budget=None, audit=None):
    """Select atomic demand/evidence and source units against the actual JSON size.

    The full task snapshot remains the authority for omitted index entries. A
    compact presence entry keeps counts/status, never the unbounded record IDs.
    Omitted requirements remain in the frozen stage contract and are reported.
    """
    from .presence_checks import TOPICS

    source_budget = (source_budget if source_budget is not None
                     else int(os.getenv('SOURCE_MATERIAL_CHAR_BUDGET', '30000')))

    preface = stage == 1 and _spec_for(pack).preface_company_only
    full_index = build_fact_index(pack)
    index = full_index['presence_index']
    roster = (overlay or {}).get('contact_roster') or []
    roster_req_ids = {r['id'] for r in requirements
                      if (r.get('scope') or {}).get('quantity_scope') == 'roster'}
    presence = {path: {key: entry[key] for key in ('status', 'record_count', 'unit_count', 'states')
                       if key in entry} for path, entry in index.items()}
    if preface:
        presence = {path: entry for path, entry in presence.items() if path == 'company.name'}
    for fact in overlay.get('facts', []):
        path = canonical_path(fact.get('field_path') or fact['property_key'])
        row = presence.setdefault(path, dict(status='present_pending', record_count=0, unit_count=0))
        row['record_count'] += 1
        row['unit_count'] = row.get('unit_count', 0) + bool(fact.get('unit'))
        if row['status'] != 'present_conflict':
            row['status'] = 'present_pending'
    attrs = {a['attribute_id']: compact_attribute(a) for a in
             pack.get('review_required_facts', []) + pack.get('approved_facts', [])}
    overlays = {f['fact_id']: f for f in overlay.get('facts', [])}
    evidence = {e['evidence_id']: e for e in pack.get('evidence', []) + overlay.get('evidence', [])}
    entities = {e['entity_id']: {k: v for k, v in e.items() if k in {
        'entity_id', 'entity_type', 'name', 'source_record_id'}} for e in pack.get('entities', [])}
    match_map = {m['requirement_id']: m for m in matches}
    inventory_requirements = [r for r in requirements
        if r['id'] not in roster_req_ids
        and not any((r.get('object_selector') or {}).get(key) for key in
                    ('object_key', 'entity_id', 'id', 'record_id', 'name'))]
    inventory_fact_ids = {fid for req in inventory_requirements
                          for fid in (match_map.get(req['id'], {}).get('fact_ids') or [])}
    inventory_attrs = {a['attribute_id']: compact_inventory_attribute(a)
                       for a in pack.get('review_required_facts', []) + pack.get('approved_facts', [])
                       if a['attribute_id'] in inventory_fact_ids}
    inventory_counts = {}
    for req in inventory_requirements:
        path = canonical_path(req.get('field_path') or '')
        count = presence.get(path, {}).get('record_count')
        if path and count:
            inventory_counts[path] = count
    inventories = {}
    if compact_inventory_enabled():
        for req in inventory_requirements:
            fact_ids = list(match_map.get(req['id'], {}).get('fact_ids') or [])
            if not fact_ids:
                continue
            path = canonical_path(req.get('field_path') or '')
            records = []
            for fid in fact_ids:
                row = inventory_attrs.get(fid) or attrs.get(fid)
                if row is None:
                    continue
                evidence_ids = list(row.get('evidence_ids') or [])
                if not evidence_ids:
                    for candidate in row.get('candidates') or []:
                        evidence_ids.extend(candidate.get('evidence_ids') or [])
                evidence_id = evidence_ids[0] if evidence_ids else None
                quote = (_quote_window(evidence[evidence_id].get('quote'), row.get('value'))
                         if evidence_id in evidence else '')
                entity = entities.get(row.get('entity_id'), {})
                records.append([entity.get('name') or row.get('entity_id'),
                                row.get('value'), row.get('unit'), fid, evidence_id, quote])
            if records:
                inventories[path] = {'count': len(fact_ids), 'records': records}
    inventoried_req_ids = {req['id'] for req in inventory_requirements
                           if match_map.get(req['id'], {}).get('fact_ids')} if inventories else set()
    source_chunks, source_manifest, source_size = select_source_materials(pack, stage,
                                                                         budget=source_budget)
    source_index = source_material_index(pack, stage)
    omitted = sorted(r['id'] for r in requirements
                     if r['id'] not in roster_req_ids and match_map.get(r['id'], {}).get('fact_ids'))
    manifest = dict(compact_fallback=True, budget_omitted_requirement_ids=omitted,
        source_material_chars=source_size,
        source_index_chars=_serialized_length(source_index),
        presence_index_complete=not presence,
        presence_index_omitted_path_count=len(presence),
        presence_index_note='索引仅保留状态及计数；未展开路径不代表不存在，完整记录见冻结任务资料包。',
        calculations_omitted=False)
    view = dict(task_id=pack.get('task_id'), can_finalize=False, approved_facts=[], approved_relations=[],
        shared_facts=[], review_required_facts=[], overlay_facts=[], evidence=[], entities=[],
        presence_index={}, source_materials=[], calculations=chapter_calculations(pack, stage),
        inventory_counts=inventory_counts, inventories={}, selection_manifest=manifest)
    if stage in _spec_for(pack).contact_roster_stages and roster:
        view['external_contact_roster'] = roster
        view['external_contact_roster_note'] = (
            '属地应急联络清单（待核实）：候选池，非固定模板。priority=core 应列入，'
            'optional 按企业位置与风险取舍，enterprise_specific 仅适用于对应企业；'
            '名称原样采用，phone 为空即未经核实、列入时写“待核实”，不得补造或改写号码，'
            '不得编造清单外单位，不得写成已建立协作或24小时值守。'
            '来源只在资料包留档，正文不要输出网址或查询日期。')
    baseline_trimmed = []

    def _fit_baseline():
        """Degrade optional baseline blocks before declaring the view unfittable.

        Risk stages 3/4/5/7 embed the complete calculation ledger and stage 8
        adds a contact roster; either can exceed the whole chapter budget on its
        own. They are useful but not required for a usable prompt view, so trim
        them here instead of raising before any normal selection runs.
        """
        if _serialized_length(view) <= budget:
            return
        calculations = view.get('calculations')
        if isinstance(calculations, dict) and calculations.get('entries'):
            view['calculations'] = _compact_calculations(calculations)
            baseline_trimmed.append('calculations_compacted')
            if _serialized_length(view) <= budget:
                return
            view['calculations'] = _drop_calculations(view['calculations'])
            view['selection_manifest']['calculations_omitted'] = True
            baseline_trimmed.append('calculations_omitted')
            if _serialized_length(view) <= budget:
                return
        roster = view.get('external_contact_roster')
        if isinstance(roster, list) and roster:
            view['external_contact_roster'] = roster = list(roster)
            while roster and _serialized_length(view) > budget:
                roster.pop()
            view['external_contact_roster_count'] = len(roster)
            baseline_trimmed.append('external_contact_roster_trimmed')
        if _serialized_length(view) > budget:
            raise ValueError('context_budget: minimum selection manifest exceeds total budget')

    _fit_baseline()

    def include_facts(current, fact_ids, evidence_ids):
        candidate = copy.deepcopy(current)
        known_facts = {r['id'] for r in candidate['review_required_facts']} | {
            r['fact_id'] for r in candidate['overlay_facts']}
        needed_evidence = set(evidence_ids)
        expected_values = {}
        entity_ids = {e['entity_id'] for e in candidate['entities']}
        for fid in sorted(set(fact_ids) - known_facts):
            row = inventory_attrs.get(fid)
            if row is None and fid in attrs:
                row = attrs[fid]
            if row is not None:
                candidate['review_required_facts'].append(row)
                entity_ids.add(row['entity_id'])
                values = [row.get('value')] + [c.get('value') for c in row.get('candidates') or []]
                value = next((item for item in values if item not in (None, '')), None)
                row_evidence = set(row.get('evidence_ids', []))
                for item in row.get('candidates') or []:
                    row_evidence.update(item.get('evidence_ids', []))
                needed_evidence.update(row_evidence)
                for eid in row_evidence:
                    expected_values.setdefault(eid, value)
            elif fid in overlays:
                row = overlays[fid]
                candidate['overlay_facts'].append(row)
                needed_evidence.update(row.get('evidence_ids', []))
                entity_ids.add(row.get('object_key'))
            else:
                return None  # Never describe a dangling matched fact as included.
        known_evidence = {e['evidence_id'] for e in candidate['evidence']}
        if needed_evidence - evidence.keys():
            return None
        candidate['evidence'].extend(_prompt_evidence_view(evidence[eid], expected_values.get(eid))
                                     for eid in sorted(needed_evidence - known_evidence))
        candidate['entities'] = [entities[eid] for eid in sorted(e for e in entity_ids if e in entities)]
        return candidate

    # Absence checks rely on the compact presence index; reserve a slice of the
    # budget for it before matched facts, otherwise a large inventory (stage 02
    # has >100 matched requirements) evicts the whole index.
    required_paths = {canonical_path(r['field_path']) for r in requirements if r.get('field_path')}
    check_paths = {p for _, _, paths in TOPICS for p in paths}
    presence_reserve = min(6000, max(1000, budget // 5))
    presence_limit = _serialized_length(view) + presence_reserve

    def include_presence(path, limit):
        nonlocal view
        candidate = copy.deepcopy(view)
        candidate['presence_index'][path] = presence[path]
        count = len(presence) - len(candidate['presence_index'])
        candidate['selection_manifest'].update(presence_index_complete=count == 0,
                                               presence_index_omitted_path_count=count)
        if _serialized_length(candidate) <= limit:
            view = candidate

    for path in sorted(presence.keys() & (required_paths | check_paths)):
        include_presence(path, presence_limit)
    for path in sorted(presence.keys() - required_paths - check_paths):
        include_presence(path, presence_limit)

    # COMPACT_INVENTORY=1: send every grouped-inventory record as a compact
    # [record, value, unit, fact_id, evidence_id, quote] row instead of a handful
    # of full attributes. Falls back to trimming if the view budget is exceeded.
    if inventories:
        candidate = copy.deepcopy(view)
        candidate['inventories'] = inventories
        if _serialized_length(candidate) <= budget:
            view = candidate
        else:
            trimmed = copy.deepcopy(inventories)
            while True:
                candidate = copy.deepcopy(view)
                candidate['inventories'] = trimmed
                if _serialized_length(candidate) <= budget:
                    view = candidate
                    break
                largest = max(trimmed.values(), key=lambda item: len(item['records']))
                if not largest['records']:
                    break
                largest['records'].pop()
                largest['truncated'] = True
        manifest_ids = view['selection_manifest']['budget_omitted_requirement_ids']
        for rid in inventoried_req_ids:
            if rid in manifest_ids:
                manifest_ids.remove(rid)

    # Round-robin one fact per requirement: a single grouped inventory must not
    # consume the whole detail budget before other properties get a turn.
    ordered = [req for req in sorted(
        requirements, key=lambda r: (not r.get('required'), not r.get('critical'), r['id']))
        if match_map.get(req['id'], {}).get('fact_ids')
        and req['id'] not in inventoried_req_ids
        and req['id'] not in roster_req_ids]
    queues = {req['id']: list(match_map[req['id']]['fact_ids']) for req in ordered}
    included_counts = {}
    max_per_requirement = 6
    progress = True
    while progress:
        progress = False
        for req in ordered:
            rid = req['id']
            queue = queues[rid]
            if not queue or included_counts.get(rid, 0) >= max_per_requirement:
                continue
            candidate = include_facts(view, [queue.pop(0)], [])
            if candidate is None or _serialized_length(candidate) > budget:
                continue
            manifest_ids = candidate['selection_manifest']['budget_omitted_requirement_ids']
            if rid in manifest_ids:
                manifest_ids.remove(rid)
            view = candidate
            included_counts[rid] = included_counts.get(rid, 0) + 1
            progress = True

    for row in full_index['shared_facts']:
        if not row['path'].startswith('company.'):
            continue
        if preface and canonical_path(row['path']) != 'company.name':
            continue
        candidate = include_facts(view, [row['id']], row.get('evidence_ids', []))
        if candidate is not None and _serialized_length(candidate) <= budget:
            view = candidate

    # 3.1.3 resolves its grade from source_assertions.grade; keep that fact even
    # when no requirement matched it explicitly.
    if stage == 3:
        grade_ids = [a['attribute_id'] for a in
                     pack.get('review_required_facts', []) + pack.get('approved_facts', [])
                     if a.get('field_path') == 'source_assertions.grade'
                     and a.get('field', {}).get('status') != 'missing']
        if grade_ids:
            candidate = include_facts(view, grade_ids, [])
            if candidate is not None and _serialized_length(candidate) <= budget:
                view = candidate

    # Stage 13 judges on-site scenarios from risk-source facts, but its own
    # requirements are mostly legal/plan text. Add the scenario evidence the
    # judge needs, key fields first, until the detail budget is full.
    if stage == 13:
        for fid in _scenario_attribute_ids(pack):
            candidate = include_facts(view, [fid], [])
            if candidate is not None and _serialized_length(candidate) <= budget:
                view = candidate

    # Any presence entries that did not fit in the reserve can still use leftover
    # space after facts.
    for path in sorted(set(presence) - set(view['presence_index'])):
        include_presence(path, budget)

    # 清单只保留样本与计数；完整 ID 列表交给 audit，落盘到 run 目录。
    _record_source_audit(audit, 'bounded_view', stage, source_manifest, source_chunks,
                         source_size, source_budget, budget)
    view['selection_manifest'].update(compact_source_manifest(source_manifest))
    view['source_materials'] = source_chunks
    view['source_material_index'] = source_index
    limit = budget + source_budget + _serialized_length(source_index)
    trimmed = baseline_trimmed
    # Trimming diagnostics are part of the serialized prompt too. Keep the
    # live list in the view so every budget check includes their current size.
    view['selection_manifest']['budget_trimmed'] = trimmed

    def _over_budget():
        return _serialized_length(view) > limit

    # 溢出按价值从低到高逐级降级，任何一节超限都不再让整轮失败。
    while view['source_materials'] and _over_budget():
        dropped = view['source_materials'].pop()
        if dropped['material_id'] in view['selection_manifest']['expanded_source_material_ids']:
            view['selection_manifest']['expanded_source_material_ids'].remove(dropped['material_id'])
        if not trimmed or trimmed[-1] != 'source_materials':
            trimmed.append('source_materials')
    if _over_budget() and view['source_material_index']:
        # limit 已按索引大小计过额度，移除索引只会释放空间。
        view['source_material_index'] = []
        trimmed.append('source_material_index')
    if _over_budget():
        for key, value in list(view['selection_manifest'].items()):
            if key.endswith('_ids') and isinstance(value, list) and value:
                view['selection_manifest'][key] = []
        if trimmed[-1:] != ['source_manifest_samples']:
            trimmed.append('source_manifest_samples')
    if _over_budget():
        # 存在性索引是最后的信息保障，只有前面都腾不出空间时才裁尾部。
        trimmed.append('presence_index_entries')
        keys = sorted(view['presence_index'])
        while keys and _over_budget():
            view['presence_index'].pop(keys.pop(), None)
    if trimmed:
        if audit is not None:
            audit['trimmed'] = trimmed
    else:
        view['selection_manifest'].pop('budget_trimmed')
    if _over_budget():
        # 初始最小视图已校验 ≤ budget；到这里说明核心内容本身超限。
        raise ValueError(f'context_budget: assembled view {_serialized_length(view)}>{limit}')
    return (attach_fact_digest(view, pack, stage, total_budget=limit),
            view['selection_manifest']['budget_omitted_requirement_ids'])


def generation_pack(pack: dict, stage: int, *, shared_budget=8000, detail_budget=24000,
                    requirement_ids=None, overlay=None, source_budget=None,
                    audit=None) -> dict:
    """Keep the entire serialized chapter view inside the configured total."""
    source_budget = (source_budget if source_budget is not None
                     else int(os.getenv('SOURCE_MATERIAL_CHAR_BUDGET', '30000')))
    try:
        result = _generation_pack(pack, stage, shared_budget=shared_budget, detail_budget=detail_budget,
                                  requirement_ids=requirement_ids, overlay=overlay,
                                  source_budget=source_budget, audit=audit)
        index_size = _serialized_length(result.get('source_material_index', []))
        if _serialized_length(result) <= shared_budget + detail_budget + source_budget + index_size:
            return attach_fact_digest(result, pack, stage)
    except ValueError as exc:
        if requirement_ids is None or not str(exc).startswith('fact_pack_budget_exceeded'):
            raise
    from .demand_matching import match_demands
    selected_ids = set(requirement_ids or [])
    requirements = [r for r in (overlay or {}).get('requirements', []) if r['id'] in selected_ids]
    matches = match_demands(requirements, pack, overlay=overlay)
    return bounded_generation_view(pack, overlay or {}, requirements, matches,
                                   shared_budget + detail_budget, stage=stage,
                                   source_budget=source_budget, audit=audit)[0]
