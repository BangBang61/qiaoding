"""Read-only chapter-three writing projection; frozen inputs remain authoritative."""
import copy
import hashlib
import json
import re
from dataclasses import replace

from app.generation.demand_checks import (
    DEMAND_NOTE, demand_payload, calculation_source_signature, calculation_source_id)
from app.generation.retrieval import (
    CASE_CONTENT_LIMIT, LEGAL_CONTENT_LIMIT, retrieval_prompt)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _fact_id(row):
    return row.get('id') or row.get('fact_id') or row.get('attribute_id')


def _evidence_ids(value):
    if isinstance(value, dict):
        result = set(value.get('evidence_ids') or [])
        for child in value.values():
            result.update(_evidence_ids(child))
        return result
    if isinstance(value, list):
        return set().union(*(_evidence_ids(child) for child in value)) if value else set()
    return set()


def chapter3_preparation_with_basis(prepared, frozen):
    """Restore matches from the pinned archive in memory, never rewrite snapshots."""
    from app.enterprise_facts.fact_index import compact_attribute
    from app.enterprise_facts.rules import stable_id
    if frozen.get('frozen_version') != prepared['frozen_version']:
        raise ValueError('chapter3_frozen_version_mismatch')
    result = {key: copy.deepcopy(value) for key, value in prepared.items() if key != 'frozen_basis'}
    view = json.loads(prepared['fact_view']['text'])
    pack, overlay = frozen['base_pack'], frozen.get('overlay', {})
    wanted = {fid for row in prepared['matches'] for fid in row.get('fact_ids', [])}
    raw = pack.get('review_required_facts', []) + pack.get('approved_facts', [])
    entity_ids = {row['entity_id'] for row in raw if row['attribute_id'] in wanted}
    supporting = {row['attribute_id'] for row in raw if (
        row['entity_id'] in entity_ids and row['field_path'].rsplit('.', 1)[-1] in {'name', 'location'}
        or row['field_path'] == 'source_assertions.grade')}
    selected = [row for row in raw if row['attribute_id'] in wanted | supporting]
    restored = {row['attribute_id']: compact_attribute(row) for row in selected}
    for key in ('shared_facts', 'approved_facts'):
        view[key] = [row for row in view.get(key, []) if _fact_id(row) not in restored]
    existing = {_fact_id(row): row for row in view.get('review_required_facts', [])}
    existing.update(restored)
    view['review_required_facts'] = list(existing.values())
    overlays = {_fact_id(row): row for row in view.get('overlay_facts', [])}
    overlays.update({row['fact_id']: copy.deepcopy(row) for row in overlay.get('facts', []) if row['fact_id'] in wanted})
    view['overlay_facts'] = list(overlays.values())
    evidence = {row['evidence_id']: copy.deepcopy(row) for row in view.get('evidence', [])}
    needed = _evidence_ids(list(restored.values()) + list(overlays.values()))
    for row in pack.get('evidence', []) + overlay.get('evidence', []):
        if row['evidence_id'] in needed:
            evidence[row['evidence_id']] = copy.deepcopy(row)
    for row in selected:
        for candidate in row['field'].get('candidates', []):
            for source in candidate.get('evidence', []):
                eid = source.get('evidence_id') or stable_id(source)
                evidence.setdefault(eid, dict(copy.deepcopy(source), evidence_id=eid))
    view['evidence'] = list(evidence.values())
    entities = {row['entity_id']: row for row in view.get('entities', [])}
    entities.update({row['entity_id']: {key: value for key, value in row.items() if key in
                    {'entity_id', 'entity_type', 'name', 'source_record_id'}}
                     for row in pack.get('entities', []) if row['entity_id'] in entity_ids})
    view['entities'] = list(entities.values())
    result['fact_view']['text'] = _dump(view)
    result['supporting_fact_ids'] = sorted(supporting)
    result['basis_audit'] = dict(frozen_version=prepared['frozen_version'],
        frozen_basis_sha256=hashlib.sha256(_dump(frozen).encode()).hexdigest(),
        original_preparation_sha256=hashlib.sha256(_dump({k: v for k, v in prepared.items() if k != 'frozen_basis'}).encode()).hexdigest(),
        restored_fact_ids=sorted(restored))
    return result


def build_chapter3_projection(prepared: dict) -> dict:
    view = json.loads(prepared['fact_view']['text'])
    payload = copy.deepcopy(demand_payload(prepared))
    evidence = {e['evidence_id']: e for e in payload['evidence']}
    calculation_source_paths = {}

    evidence_by_source = {calculation_source_signature(e): eid for eid, e in evidence.items()}

    def compact_calculation_sources(value, path):
        if isinstance(value, list):
            return [compact_calculation_sources(child, f'{path}/{i}') for i, child in enumerate(value)]
        if not isinstance(value, dict):
            return value
        result = {}
        refs = list(value.get('evidence_ids') or [])
        quotes = set()
        for index, source in enumerate(value.get('evidence') or []):
            if not isinstance(source, dict):
                continue
            signature = calculation_source_signature(source)
            eid = calculation_source_id(source, evidence_by_source)
            evidence_by_source[signature] = eid
            evidence.setdefault(eid, dict(json.loads(signature), evidence_id=eid, citation_id='EF-' + eid))
            calculation_source_paths.setdefault(eid, []).append(f'{path}/evidence/{index}')
            refs.append(eid)
            quotes.add(source.get('quote'))
        for key, child in value.items():
            if key in {'evidence', 'evidence_ids'}:
                continue
            if key == 'raw' and isinstance(child, str) and child in quotes:
                continue
            result[key] = compact_calculation_sources(child, f'{path}/{key}')
        if refs:
            result['evidence_ids'] = list(dict.fromkeys(refs))
        return result
    wanted = {fid for match in prepared['matches'] for fid in match.get('fact_ids', [])} | set(prepared.get('supporting_fact_ids', []))
    result = {key: copy.deepcopy(view[key]) for key in
              ('task_id', 'enterprise_name', 'report_as_of', 'scope_note', 'presence_index',
               'inventory_counts', 'source_materials', 'coverage_summary') if key in view}
    all_facts, visible = set(), set()
    for key in ('shared_facts', 'review_required_facts', 'overlay_facts', 'approved_facts'):
        rows = view.get(key, [])
        all_facts.update(_fact_id(row) for row in rows if _fact_id(row))
        selected = [copy.deepcopy(row) for row in rows if _fact_id(row) in wanted]
        # Keep values, status, candidates and provenance IDs, without source history.
        for row in selected:
            for field in ('source_history', 'stages', 'source_stages', 'quote'):
                row.pop(field, None)
        result[key] = selected
        visible.update(_fact_id(row) for row in selected)
    inventory = {}
    inventory_evidence = {}
    for path, data in view.get('inventories', {}).items():
        records = []
        for row in data.get('records', []):
            if len(row) < 6:
                continue
            all_facts.add(row[3])
            if row[3] not in wanted:
                continue
            visible.add(row[3])
            records.append(copy.deepcopy(row[:5]))
            if row[4]:
                inventory_evidence[row[4]] = row[5]
        if records:
            inventory[path] = {**copy.deepcopy(data), 'records': records}
    if inventory:
        result['inventories'] = inventory
        result['inventory_note'] = '列顺序[record,value,unit,fact_id,evidence_id]，原文见唯一证据表；未展开不代表未提供。'
    # Q/M/E trials are not source conclusions. Only retain full trials if a
    # derived-value contract actually authorizes them.
    derived_ids = {fid for row in payload['usage_contract'] for fid in row.get('allowed_fact_ids', [])
                   if row['requirement_id'] in {r['id'] for r in prepared['requirements']
                                                if r['kind'] == 'derived_value'}}
    entries = []
    risk_status = []
    all_calcs = view.get('calculations', {}).get('entries', [])
    risk_kinds = {'q', 'q_hj941', 'm', 'm_air', 'm_water', 'e_air', 'e_water',
                  'risk_grade', 'enterprise_risk', 'grade_check', 'substance_lookup'}
    for entry in all_calcs:
        if entry.get('kind') in risk_kinds and entry.get('id') not in derived_ids:
            summary = {key: copy.deepcopy(entry[key]) for key in
                       ('id', 'kind', 'assessment_scope', 'assessment_id', 'blocked_inputs',
                        'scope_issues', 'applicability', 'source_report', 'report_section', 'review_status')
                       if key in entry}
            summary['status'] = entry.get('result', {}).get('status')
            risk_status.append(summary)
            continue
        entries.append(compact_calculation_sources(entry, 'calculations/' + str(entry.get('id'))))
    result['calculations'] = {'entries': entries}
    result['risk_calculation_status'] = risk_status
    # Compact, machine-readable grade so the writer can state the level without
    # expanding Q/M/E details or calculation IDs in 3.1.3.
    from app.calculations.risk_grading import risk_conclusion
    result['risk_conclusion'] = risk_conclusion(view)
    visible_calcs = {e['id'] for e in entries if e.get('id')}
    needed_evidence = _evidence_ids(result) | set(inventory_evidence)
    needed_evidence.update(eid for match in prepared['matches'] for eid in match.get('evidence_ids', []))
    for eid, quote in inventory_evidence.items():
        evidence.setdefault(eid, {'evidence_id': eid, 'citation_id': 'EF-' + eid, 'quote': quote})
    payload['evidence'] = [evidence[eid] for eid in sorted(needed_evidence & evidence.keys())]
    visible_evidence = {e['evidence_id'] for e in payload['evidence']}
    entity_ids = {r.get('entity_id') or r.get('object_key') for key in
                  ('shared_facts', 'review_required_facts', 'overlay_facts', 'approved_facts')
                  for r in result[key]}
    result['entities'] = [copy.deepcopy(e) for e in view.get('entities', [])
                          if e.get('entity_id') in entity_ids]
    for row in payload['usage_contract']:
        row['allowed_fact_ids'] = [fid for fid in row.get('allowed_fact_ids', [])
                                   if fid in visible | visible_calcs]
        row['allowed_evidence_ids'] = [eid for eid in row.get('allowed_evidence_ids', [])
                                       if eid in visible_evidence]
    audit = dict(visible_fact_ids=sorted(visible), visible_evidence_ids=sorted(visible_evidence),
                 visible_calculation_ids=sorted(visible_calcs),
                 omitted_fact_ids=sorted(all_facts - visible),
                 omitted_evidence_ids=sorted(evidence.keys() - visible_evidence),
                 omitted_calculation_ids=sorted({e['id'] for e in all_calcs if e.get('id')} - visible_calcs),
                 reasons={'audit_metadata': '写作无需来源目录与选择历史，完整资料留档',
                          'omitted_facts': '非本章匹配事实；上下文省略，不改变匹配状态',
                          'omitted_calculations': 'Q/M/E试算明细留档；3.1.3只可使用risk_conclusion中的等级，不展开明细'},
                 matched_but_not_visible_fact_ids=sorted(wanted - visible - visible_calcs))
    audit['basis'] = copy.deepcopy(prepared.get('basis_audit', {}))
    audit['missing_matched_evidence_ids'] = sorted({eid for m in prepared['matches'] for eid in m.get('evidence_ids', [])} - visible_evidence)
    audit['calculation_evidence_source_paths'] = calculation_source_paths
    audit['summary_only_calculation_ids'] = sorted(r['id'] for r in risk_status if r.get('id'))
    audit['omitted_calculation_detail_ids'] = audit['omitted_calculation_ids'][:]
    audit['visible_calculation_ids'] = sorted(visible_calcs | set(audit['summary_only_calculation_ids']))
    audit['omitted_calculation_ids'] = sorted(set(audit['omitted_calculation_ids']) - set(audit['summary_only_calculation_ids']))
    return dict(fact_view=result, demand_payload=payload,
                retrieval=copy.deepcopy(prepared['retrieval']['response']), audit=audit)


class Chapter3PromptBudgetError(ValueError):
    def __init__(self, diagnostics: dict):
        super().__init__('chapter3_prompt_budget_exceeded')
        self.diagnostics = diagnostics


class Chapter3PromptContextError(ValueError):
    def __init__(self, diagnostics):
        super().__init__('chapter3_prompt_required_context_missing')
        self.diagnostics = diagnostics


def _prior_table_index(prior):
    try:
        value = json.loads(prior)
        tables = value.get('table_index', []) if isinstance(value, dict) else []
    except ValueError:
        tables = re.findall(r'^.*表\s*\d+[.\d]*-\d+[^\n]*$', prior, re.M)
    return _dump({'table_index': tables}) if tables else ''


def _continuous_excerpt(text, limit=600):
    """Keep a continuous prefix ending at a sentence boundary, never join spans."""
    text = str(text)
    if len(text) <= limit:
        return text
    ends = [match for match in re.finditer(r'[。！？!?]|\.(?=\s|$)', text)
            if match.end() <= limit]
    return text[:ends[-1].end()] if ends else text[:limit]


def chapter3_visibility_issue(text, audit):
    """Reject guessed archive IDs before the full checker can normalize them."""
    from app.generation.demand_checks import _usage_block
    rows, body = _usage_block(text)
    # Normalize full-width brackets so guessed ids cannot slip past this audit.
    body = re.sub(r'〔EF-(?:EF-)?([^〕\s]+)〕', r'[EF-\1]', body)
    cited_ef = set(re.findall(r'\[EF-(?:EF-)?([^\]\s]+)\]', body))
    cited_kb = set(re.findall(r'[\[〔](KB[^\]〕\s]+)[\]〕]', body))
    allowed_evidence = (set(audit['visible_evidence_ids'])
                        | set(audit.get('prior_evidence_ids', [])))
    if cited_ef - allowed_evidence:
        return '正文引用了提示不可见的企业证据ID'
    if cited_kb - set(audit['selected_kb_ids']):
        return '正文引用了提示不可见的KB编号'
    usable_ids = set(audit.get('usable_calculation_ids', []))
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for key in ('used_fact_ids', 'used_evidence_ids'):
            values = row.get(key, [])
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                return '机器块的事实与证据ID必须为字符串数组'
        # Evidence ids are occasionally written into the fact column. They are
        # visible and traceable, and the per-requirement usage checker trims
        # them, so this audit only rejects ids the prompt never showed.
        if set(row.get('used_fact_ids') or []) - (
                set(audit['visible_fact_ids']) | usable_ids | allowed_evidence):
            unknown = sorted(set(row.get('used_fact_ids') or []) - (
                set(audit['visible_fact_ids']) | usable_ids | allowed_evidence))
            return '机器块引用了提示不可见或不可用的事实/计算ID：' + ','.join(unknown[:5])
        if {eid.removeprefix('EF-') for eid in row.get('used_evidence_ids') or []} - allowed_evidence:
            return '机器块引用了提示不可见的企业证据ID'
    return None


def build_chapter3_request(stage, requirements_text: str, options, prepared: dict, *,
                           variables: dict | None = None, max_chars: int = 60000,
                           feedback: str = '') -> dict:
    from app.generation.orchestrator import build_query
    from app.calculations.risk_grading import usable_calculations
    if type(max_chars) is not int or max_chars <= 0:
        raise ValueError('CHAPTER3_QUERY_CHAR_BUDGET 必须为正整数')
    if prepared.get('frozen_basis') is not None:
        prepared = chapter3_preparation_with_basis(prepared, prepared['frozen_basis'])
    projection = build_chapter3_projection(prepared)
    view, payload, retrieval, audit = (projection[key] for key in
                                      ('fact_view', 'demand_payload', 'retrieval', 'audit'))
    audit['usable_calculation_ids'] = sorted(usable_calculations(view))
    all_source_ids = {s['material_id'] for s in view.get('source_materials', []) if s.get('material_id')}
    audit['partially_expanded_source_material_ids'] = []
    prior = options.prior_context
    # 前序章节草稿里的 EF 编号对模型是可见的，允许本章续引；仍拒绝凭空编造的编号。
    audit['prior_evidence_ids'] = sorted(set(
        re.findall(r'\[EF-(?:EF-)?([^\]\s]+)\]', prior or '')))
    original_kb = {hit['citation_id'] for hit in retrieval['hits']}
    # Collapse identical KB content deterministically while retaining the first ID.
    seen, hits = set(), []
    audit['shortened_kb_ids'] = []
    for hit in retrieval['hits']:
        signature = str(hit.get('content', ''))
        if signature in seen:
            continue
        seen.add(signature)
        limit = (LEGAL_CONTENT_LIMIT if hit.get('source_group') == 'legal'
                 else CASE_CONTENT_LIMIT)
        if len(signature) > limit:
            hit['content'] = _continuous_excerpt(signature, limit)
            audit['shortened_kb_ids'].append(hit['citation_id'])
        if not str(hit.get('content', '')).strip():
            continue
        hits.append(hit)
    retrieval['hits'] = hits
    audit['reductions'] = ['重复KB内容去重'] if len(hits) < len(original_kb) else []
    # Source chunks are optional background. Their audit history and embedded
    # evidence quotes already live in the frozen input / unique evidence list.
    view['source_materials'] = [{key: value for key, value in source.items() if key in
        {'material_id', 'section_path', 'status', 'text', 'context', 'kind', 'as_of'}}
        for source in view.get('source_materials', [])]
    note = DEMAND_NOTE.replace(
        '列顺序为 [record,value,unit,fact_id,evidence_id,quote]',
        '列顺序为 [record,value,unit,fact_id,evidence_id]，原文见 evidence')
    feedback_text = ('\n【校验退回】' + feedback +
                     '。请遵守执行边界重新输出完整正文，不得声称执行未发生的操作。') if feedback else ''

    def assemble():
        projected_options = replace(options, facts='\n【冻结企业事实】\n' + _dump(view),
                                    prior_context=prior,
                                    calculation_record_ids=tuple(usable_calculations(view)))
        base = build_query(stage, requirements_text, projected_options, variables)
        base = base.replace('企业证据在正文原位引用 [EF-...]（半角方括号）；导出Word时由程序统一清理。'
                            '通用依据引用本章检索提供的 [KB...] 编号。不得使用全角〔EF-…〕，'
                            '不得引用本章证据列表之外的企业证据编号。',
                            '企业事实按唯一证据表原位引用[EF-ID]；通用依据引用实际可见[KB编号]。')
        base = base.replace('fact_digest 是本章相关集合的全量事实摘要（只有值、单位、状态，不含候选和证据）：'
                            '先查摘要确认企业已有记载，摘要里存在的字段不得写成未提供；候选与细节以 '
                            'review_required_facts 为准。',
                            '事实状态、冲突候选与实体归属以本章编写投影为准；未展开不代表未提供。')
        demand = '\n【冻结需求与企业证据】\n' + _dump(payload) + note
        knowledge = retrieval_prompt(retrieval)
        query = base + demand + knowledge + feedback_text
        evidence_chars = len(_dump(payload['evidence']))
        fact_chars = len(projected_options.facts)
        prior_chars = len(prior)
        sizes = dict(facts=fact_chars, evidence=evidence_chars,
                     requirements=len(demand) - evidence_chars,
                     retrieval=len(knowledge), prior=prior_chars,
                     feedback=len(feedback_text), rules=len(base) - fact_chars - prior_chars)
        audit.update(block_characters=sizes, total_chars=len(query), budget=max_chars,
                     selected_source_material_ids=sorted({s['material_id'] for s in view['source_materials'] if s.get('material_id')}),
                     omitted_source_material_ids=sorted(all_source_ids - {s['material_id'] for s in view['source_materials'] if s.get('material_id')}),
                     selected_kb_ids=[hit['citation_id'] for hit in retrieval['hits']],
                     omitted_kb_ids=sorted(original_kb - {h['citation_id'] for h in retrieval['hits']}))
        return query

    query = assemble()
    if audit['matched_but_not_visible_fact_ids'] or audit['missing_matched_evidence_ids']:
        raise Chapter3PromptContextError(copy.deepcopy(audit))
    if len(query) > max_chars:
        prior = _prior_table_index(prior)
        audit['reductions'].append('移除前文摘录，保留实际表号索引')
        query = assemble()
    if len(query) > max_chars:
        for source in view['source_materials']:
            if len(str(source.get('text', ''))) > 600 and source.get('material_id'):
                audit['partially_expanded_source_material_ids'].append(source['material_id'])
            source['text'] = _continuous_excerpt(source.get('text', ''))
        for hit in retrieval['hits']:
            if len(str(hit.get('content', ''))) > 600 and hit['citation_id'] not in audit['shortened_kb_ids']:
                audit['shortened_kb_ids'].append(hit['citation_id'])
            hit['content'] = _continuous_excerpt(hit.get('content', ''))
        retrieval['hits'] = [hit for hit in retrieval['hits'] if str(hit.get('content', '')).strip()]
        audit['reductions'].append('原文与KB保留连续完整句节选')
        query = assemble()
    if len(query) > max_chars:
        view['source_materials'] = []
        audit['reductions'].append('删除非关键原文背景，事实与企业证据保持完整')
        query = assemble()
    if len(query) > max_chars:
        raise Chapter3PromptBudgetError(copy.deepcopy(audit))
    audit['query_sha256'] = hashlib.sha256(query.encode()).hexdigest()
    return dict(query=query, audit=audit, retrieval=retrieval)
