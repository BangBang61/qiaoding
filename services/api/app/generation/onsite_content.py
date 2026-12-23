"""One semantic response projects into validation prose and public prose."""
import json
import re
from app.generation.onsite_contract import OnsiteResponse

CHARACTER_LABELS = {'event_type': '事故类型', 'location': '发生区域', 'hazard': '危险物质及设施',
    'signs': '事故征兆', 'season': '发生季节', 'secondary_impacts': '次生及衍生影响'}
LIST_LABELS = {'response_levels': '事件分级', 'precautions': '注意事项', 'first_aid': '现场急救',
    'firefighting': '扑救方法', 'communication': '现场应急联络'}


def onsite_reuse_items(items):
    """Exclude whole onsite cards; retain supplies/contact and other source tables."""
    return [i for i in items if not (i.get('item_type') == 'table' and
            re.search(r'现场处置(?:方案|卡)|现场应急处置(?:方案|卡)', str(i.get('title', ''))))]


def map_text(value, fn):
    if isinstance(value, str): return fn(value)
    if isinstance(value, list): return [map_text(v, fn) for v in value]
    if isinstance(value, dict): return {k: map_text(v, fn) for k, v in value.items()}
    return value


def visible_data(prepared):
    view = json.loads(prepared['fact_view']['text']) if prepared else {}
    facts = [f for key in ('review_required_facts', 'shared_facts', 'overlay_facts') for f in view.get(key, [])]
    ids = {f.get('id', f.get('fact_id')) for f in facts} - {None}
    evidence = {e['evidence_id'] for e in view.get('evidence', [])}
    for fact in facts:
        for candidate in [fact, *fact.get('candidates', [])]: evidence.update(candidate.get('evidence_ids', []))
    for inv in view.get('inventories', {}).values():
        for row in inv.get('records', []):
            if len(row) >= 6:
                if row[3]: ids.add(row[3])
                if row[4]: evidence.add(row[4])
    return view, facts, ids, evidence


def normalize_onsite_response(response: OnsiteResponse, prepared: dict | None) -> OnsiteResponse:
    _, _, facts, evidence = visible_data(prepared)
    if any(set(c.source_fact_ids) - facts for c in response.cards): raise ValueError('onsite_unknown_fact')
    if prepared:
        reqs = [r['id'] for r in prepared['requirements']]
        used = [u.requirement_id for u in response.usage]
        if len(used) != len(set(used)) or set(used) != set(reqs): raise ValueError('onsite_usage_set')
    def clean(text):
        text = '\n'.join(line.rstrip() for line in text.splitlines())
        text = re.sub(r'〔(KB[^〕\s]+)〕', r'[\1]', text)
        text = re.sub(r'\[EF-(?:EF-)+([^\]\s]+)\]', r'[EF-\1]', text)
        if prepared:
            text = re.sub(r'\[EF-([^\]\s]+)\]', lambda m: m[0] if m[1] in evidence else '', text)
        return text
    data = response.model_dump()
    # Identifiers and usage are machine data, never rewritten as prose.
    for card in data['cards']:
        for key in ('title', 'characteristics', 'response_procedure', *LIST_LABELS, 'steps'):
            card[key] = map_text(card[key], clean)
    data['review_notes'] = map_text(data['review_notes'], clean)
    if data['kb_unused_reason']: data['kb_unused_reason'] = clean(data['kb_unused_reason'])
    return OnsiteResponse.model_validate(data)


def public_response(response):
    def clean(text):
        text = re.sub(r'\[EF-[^\]\s]+\]', '', text)
        text = re.sub(r'待补[:：]\s*[A-Za-z0-9_.:/-]+', '本项资料待补充，需核实后填写', text)
        return text.strip() or '本项资料待补充，需核实后填写'
    data = response.model_dump()
    for card in data['cards']:
        for key in ('title', 'characteristics', 'response_procedure', *LIST_LABELS, 'steps'):
            card[key] = map_text(card[key], clean)
    data['review_notes'] = map_text(data['review_notes'], clean)
    if data['kb_unused_reason']: data['kb_unused_reason'] = clean(data['kb_unused_reason'])
    return OnsiteResponse.model_validate(data)


def _markdown(response, bounds, *, include_review_notes: bool = True):
    lines = ['现场处置方案〔板块标题〕', '', '本方案为待人工审核草稿，措施、岗位及联络方式须核实后使用。']
    if not response.cards: lines += ['', '场景清单待核实：场景依据不足，需补充企业风险源资料。']
    for index, card in enumerate(response.cards, 1):
        lines += ['']
        if bounds: lines += [f'<!-- onsite:{card.scenario_id}:start -->']
        lines += [f'{index} {card.title}〔处置方案标题〕', '', '事故特征〔小节标题〕']
        for key, label in CHARACTER_LABELS.items():
            value = getattr(card.characteristics, key)
            if value: lines += [f'{label}：{value}']
        lines += ['', '应急处置〔小节标题〕', card.response_procedure]
        for step in card.steps:
            lines += [f'{step.action}：{step.measure}（责任岗位：{step.responsible}）']
        for key, label in LIST_LABELS.items():
            values = getattr(card, key)
            if values: lines += ['', label + '〔小节标题〕', *[f'{i}. {v}' for i, v in enumerate(values, 1)]]
        if bounds: lines += [f'<!-- onsite:{card.scenario_id}:end -->']
    if include_review_notes and response.review_notes:
        lines += ['', '审核说明〔节标题〕', *response.review_notes]
    if response.kb_unused_reason: lines += ['', '〔参考资料未采用〕' + response.kb_unused_reason]
    return '\n'.join(lines).rstrip()


def to_validation_markdown(response: OnsiteResponse, *, include_review_notes: bool = True) -> str:
    # 审核说明只留在内部审计物，不进正式文档；默认包含以保持旧行为，校验时传 False，
    # 避免内部备注里的"N个现场处置方案"之类自述被当成正文事实。
    if not response.usage:
        # The legacy checker recognizes nonempty usage arrays only. An empty
        # frozen requirement set has nothing to encode; still run the checker.
        return _markdown(response, False, include_review_notes=include_review_notes)
    return _markdown(response, False, include_review_notes=include_review_notes) + '\n\n```demand-usage\n' + json.dumps(
        [u.model_dump() for u in response.usage], ensure_ascii=False) + '\n```'


def to_public_markdown(response: OnsiteResponse, *, include_bounds: bool = True) -> str:
    # 审核说明只留在内部审计物（onsite-audit / plan.onsite.json），不进正式文档。
    return _markdown(public_response(response), include_bounds, include_review_notes=False)


def backfill_onsite_fact_ids(response: OnsiteResponse, scenario_plan: dict | None,
                             prepared: dict | None) -> tuple[OnsiteResponse, dict[str, list[str]]]:
    """按场景计划补全卡片的 source_fact_ids，让覆盖率由代码保证。

    卡片 id（onsite-00X）与场景 id（S-xxxx）没有稳定对应关系，按卡片已引用
    事实与各场景 fact_ids 的重叠度取最大者作为对应场景；重叠为 0 的卡片不补，
    交给覆盖校验暴露。只补可见事实 id，不改动正文。
    """
    backfilled: dict[str, list[str]] = {}
    scenarios = (scenario_plan or {}).get('scenarios') or []
    if not scenarios:
        return response, backfilled
    _, _, visible, _ = visible_data(prepared)
    for card in response.cards:
        cited = set(card.source_fact_ids)
        best = None
        best_overlap = 0
        for scenario in scenarios:
            overlap = len(cited & set(scenario.get('fact_ids') or []))
            if overlap > best_overlap:
                best, best_overlap = scenario, overlap
        if best is None:
            continue
        extra = (set(best.get('fact_ids') or []) & visible) - cited
        if extra:
            card.source_fact_ids = sorted(cited | extra)
            backfilled[card.scenario_id] = sorted(extra)
    return response, backfilled


def check_onsite_coverage(response: OnsiteResponse, prepared: dict | None) -> dict:
    view, facts, visible, _ = visible_data(prepared)
    risks = {f.get('id', f.get('fact_id')) for f in facts if f.get('path', f.get('field_path')) == 'risk_scenarios.event'}
    risk_requirements = {r['id'] for r in (prepared or {}).get('requirements', [])
        if r.get('field_path') == 'risk_scenarios.event' or
        (r.get('object_type') in {'risk_scenario', 'risk_scenarios'} and r.get('property_key') == 'event')}
    risk_matches = {fid for m in (prepared or {}).get('matches', [])
                    if m['requirement_id'] in risk_requirements and m.get('status') == 'matched'
                    for fid in m.get('fact_ids', [])}
    risks.update(risk_matches & visible)
    matched = {fid for m in (prepared or {}).get('matches', []) if m.get('status') == 'matched' for fid in m.get('fact_ids', [])}
    required = risks & matched & visible
    covered = {fid for c in response.cards for fid in c.source_fact_ids}
    missing = sorted(required - covered)
    return {'errors': ['onsite_uncovered_scenario:' + fid for fid in missing],
            'covered_fact_ids': sorted(required & covered), 'uncovered_fact_ids': missing,
            'coverage_limited': True}  # Always a chapter-visible/matched scope, never the full original corpus.
