"""Bind explicit survey tables to the existing risk engine.

No inventory discovery, clause scoring or historical-grade inference happens
here. A formal report is not required: when the survey rows exist, a trial is
computed without a completeness declaration and flagged for review. All outputs
remain trials; missing or contradictory inputs still block the affected value.
"""
import math
import re
from collections import defaultdict

from .engine import OPERATIONS, calculate
from .hj941 import appendix_a, scoring as hj941_scoring
from .store import LABELS, digest

RISK_KINDS = ('q', 'm', 'e_air', 'e_water', 'risk_grade', 'enterprise_risk')
COLLECTIONS = ('risk_assessments', 'risk_substances', 'risk_scores')
BASIS = '本任务显式评价范围内的原文参数；来源事实、清单完整性及适用条款待人工核实。'
LEVELS = ('一般', '较大', '重大')
# Only these statuses mean a source declared the value explicitly. A missing
# completeness declaration no longer blocks a trial when the survey rows exist.
DECLARED = {'resolved', 'needs_review', 'candidate'}

_CLASSIFIER = None
_CLASSIFY_CACHE = {}


def _classifier():
    """Lazy extraction-model classifier for unresolved substance names."""
    global _CLASSIFIER
    if _CLASSIFIER is None:
        try:
            from app.model_config import create_extraction_model
            _CLASSIFIER = create_extraction_model()
        except Exception:
            _CLASSIFIER = False
    return _CLASSIFIER if _CLASSIFIER is not False else None


def _classify(name):
    """Model fallback for a substance name, cached per normalized name."""
    key = appendix_a.normalize(name)
    if key in _CLASSIFY_CACHE:
        return _CLASSIFY_CACHE[key]
    model = _classifier()
    result = appendix_a.classify_via_model(name, model) if model else None
    _CLASSIFY_CACHE[key] = result
    return result


def _resolve_threshold(name):
    """Resolve a substance name to Appendix A rows, dictionary then model.

    Returns ``(inferred, matches)`` where ``inferred`` is the provenance dict
    from :func:`appendix_a.resolve_inferred` / :func:`appendix_a.classify_via_model`
    and ``matches`` is the list of matched rows; both are empty/None on failure.
    """
    inferred = appendix_a.resolve_inferred(name=name)
    if inferred is None:
        inferred = _classify(name)
    return inferred or None


_COMPOSITE_LABEL = re.compile(r'[、,，/]')


def _is_composite_label(name: str) -> bool:
    """Whether a label lists several substances rather than one substance.

    A composite label cannot inherit a single substance's threshold: doing so
    turns an uncountable summary/product row into a "countable" row with no
    mass, which blocks Q instead of dropping it with an audit note.
    """
    return bool(_COMPOSITE_LABEL.search(str(name or '')))


def _value_key(value):
    """Compare split-table values without int/float or bool aliasing."""
    if isinstance(value, bool):
        return ('bool', value)
    if isinstance(value, (int, float)):
        return ('number', float(value))
    return ('text', value)


_AIR_WORDS = ('涉气', '大气', '废气', '空气', '气态')
_WATER_WORDS = ('涉水', '水环境', '废水', '地表水', '地下水', '水体', '河流', '湖库')
_SPECIAL_AREA = re.compile(r'军事禁区|军事管理区|保密区域|特殊区域')
_DRINKING_WATER = re.compile(r'饮用水|水源保护区|水源地')
_SENSITIVE_AREA = re.compile(
    r'自然保护区|风景名胜区|森林公园|湿地公园|地质公园|水产种质资源保护区|世界自然遗产|世界文化遗产')
_PROVINCIAL = re.compile(r'省界|跨省')
_INTERNATIONAL = re.compile(r'国界|跨国|界河|边境')
_VULNERABLE = re.compile(r'岩溶|溶洞|脆弱地貌|地下水补给区')
_UPSTREAM = re.compile(r'上游')
_WATER_RECEPTOR = re.compile(r'水|河|湖|库|海域|海湾|湿地|水源|保护区|排口')
_PROCESS_SCORE = re.compile(r'生产工艺|工艺过程|工艺评分|工艺风险')
_MISSING_REASONS = {'missing', 'missing_or_ambiguous', 'missing_assessment_record'}


def _field_value(record, name):
    field = (record.fields or {}).get(name) if record is not None else None
    if field is None or getattr(field, 'status', None) in {'missing', 'conflict', 'not_applicable'}:
        return None, None
    candidates = getattr(field, 'candidates', None) or []
    if len(candidates) > 1 and len({_value_key(candidate.value) for candidate in candidates}) > 1:
        return None, None
    value, unit = field.value, field.unit
    if value is None and candidates:
        value, unit = candidates[0].value, candidates[0].unit
    return value, unit


def _field_text(record, name):
    value, _ = _field_value(record, name)
    return '' if value is None else str(value).strip()


def _parse_distance(raw):
    text = str(raw or '').replace(',', '')
    match = re.search(r'(\d+(?:\.\d+)?)\s*(km|千米|公里|m|米)?', text, re.I)
    if not match:
        return None
    value = float(match.group(1))
    return value * 1000 if (match.group(2) or '').lower() in {'km', '千米', '公里'} else value


def _parse_population(raw):
    text = str(raw or '').replace(',', '')
    match = re.search(r'(\d+(?:\.\d+)?)\s*万?\s*人?', text)
    if not match:
        return None
    value = float(match.group(1))
    return int(round(value * 10000 if '万' in match.group(0) else value))


def _field_number(record, name, dimension):
    value, unit = _field_value(record, name)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if dimension == 'distance':
            if unit in ('km', '千米', '公里'):
                return float(value) * 1000
            if unit in ('m', '米', None):
                return float(value)
        elif dimension == 'population':
            return int(round(float(value)))
    raw = _field_text(record, name)
    return _parse_distance(raw) if dimension == 'distance' else _parse_population(raw)


def _evidence_medium(record):
    """Infer air/water from the section path or header evidence, never from values."""
    chunks = []
    for field in (record.fields or {}).values():
        for evidence in getattr(field, 'evidence', []) or []:
            chunks.extend(getattr(evidence, 'section_path', []) or [])
            chunks.append(getattr(evidence, 'quote', ''))
        for candidate in getattr(field, 'candidates', []) or []:
            chunks.append(getattr(candidate, 'raw', ''))
            for evidence in getattr(candidate, 'evidence', []) or []:
                chunks.extend(getattr(evidence, 'section_path', []) or [])
                chunks.append(getattr(evidence, 'quote', ''))
    text = ' '.join(str(chunk) for chunk in chunks if chunk)
    air, water = any(word in text for word in _AIR_WORDS), any(word in text for word in _WATER_WORDS)
    return 'air' if air and not water else 'water' if water and not air else None


def _receptor_rows(facts, site_id=None):
    rows = []
    for record in getattr(facts, 'receptors', []) or []:
        name, category = _field_text(record, 'name'), _field_text(record, 'category')
        direction, scope = _field_text(record, 'direction'), _field_text(record, 'scope')
        field = (record.fields or {}).get('name')
        candidate = field.candidates[0] if field and getattr(field, 'candidates', None) else None
        row_site = getattr(candidate, 'site_id', None) if candidate else None
        if site_id and row_site not in (None, site_id):
            continue
        label = re.sub(r'\s+', '', name or record.record_id)
        rows.append({'record_id': record.record_id, 'label': label, 'name': name,
                     'text': ' '.join(value for value in (name, category, direction, scope) if value),
                     'basis': _field_text(record, 'distance_basis'),
                     'distance': _field_number(record, 'distance', 'distance'),
                     'population': _field_number(record, 'population', 'population')})
    return rows


def _unique_receptors(rows):
    """Count a named receptor once; keep its nearest distance and largest population."""
    unique = {}
    for row in rows:
        key = row['label'] or row['record_id']
        current = unique.get(key)
        if current is None:
            unique[key] = dict(row)
            continue
        distances = [item for item in (current['distance'], row['distance']) if item is not None]
        populations = [item for item in (current['population'], row['population']) if item is not None]
        current['distance'] = min(distances) if distances else None
        current['population'] = max(populations) if populations else None
    return list(unique.values())


def _derive_e_from_receptors(facts, medium, site_id=None):
    """Derive a trial E from the chapter-three receptor inventory."""
    rows = _unique_receptors(_receptor_rows(facts, site_id))
    if not rows:
        return {}, []
    usable = [row for row in rows if row['distance'] is not None]
    if not usable:
        return {}, ['受体表缺少可解析的距离，未据此聚合E。']
    if medium == 'air':
        if not any(row['population'] is not None for row in usable):
            return {}, ['受体表缺少可解析的人口，未据此聚合E。']
        values = {
            'population_500m': sum(row['population'] for row in usable
                                   if row['distance'] <= 500 and row['population'] is not None),
            'population_5km': sum(row['population'] for row in usable
                                  if row['distance'] <= 5000 and row['population'] is not None),
            'special_area_5km': any(_SPECIAL_AREA.search(row['text']) and row['distance'] <= 5000
                                    for row in usable),
        }
        notes = ['E按第三章受体表聚合试算：500m、5km人口按受体行去重后求和；'
                 '距离口径、人口口径及受体完整性须人工核实。']
        missing_population = [row['name'] or row['label'] for row in usable
                              if row['population'] is None]
        if missing_population:
            notes.append('部分受体缺少人口，未计入：' + '、'.join(missing_population[:5]) + '。')
        if not values['special_area_5km']:
            notes.append('受体表未出现军事/保密区域关键词，特殊区域按未识别试算，须人工核实。')
        bases = {row['basis'] for row in usable if row['basis']}
        if len(bases) > 1:
            notes.append('受体距离基准不一致（' + '、'.join(sorted(bases)) + '），聚合结果须核实。')
        return values, notes
    water_rows = [row for row in usable if _WATER_RECEPTOR.search(row['text'])]
    if not water_rows:
        return {}, ['受体表未出现可识别的水环境受体，未据此聚合水介质E。']
    values = {
        'drinking_water_10km': any(_DRINKING_WATER.search(row['text'])
                                   and not _UPSTREAM.search(row['text']) and row['distance'] <= 10000
                                   for row in usable),
        'international_24h': any(_INTERNATIONAL.search(row['text']) for row in usable),
        'sensitive_area_10km': any(_SENSITIVE_AREA.search(row['text'])
                                   and not _UPSTREAM.search(row['text']) and row['distance'] <= 10000
                                   for row in usable),
        'provincial_10km': any(_PROVINCIAL.search(row['text']) for row in usable),
        'vulnerable_location': any(_VULNERABLE.search(row['text']) for row in usable),
    }
    notes = ['水介质E按第三章受体表名称/类别/方位关键词试算；'
             '下游关系、10公里流经范围及标准规定的全部受体须人工核定。']
    bases = {row['basis'] for row in usable if row['basis']}
    if len(bases) > 1:
        notes.append('受体距离基准不一致（' + '、'.join(sorted(bases)) + '），聚合结果须核实。')
    return values, notes


def _routing(record):
    """Route by source identity only; actual inputs are validated separately."""
    field = record.fields.get('assessment_id')
    candidate = field.candidates[0] if field and len(field.candidates) == 1 else None
    value = field.value if field and isinstance(field.value, str) else None
    scope = ((candidate.site_id, candidate.as_of,
              tuple(sorted({e.document_id for e in candidate.evidence}))) if candidate else None)
    declared = _field_value(record, 'medium')[0]
    return value, scope, declared if declared else _evidence_medium(record)


def calculate_risk_chain(facts, documents, read_input, engine_hash, adapter_hash):
    groups = defaultdict(list)
    for collection in COLLECTIONS:
        for record in getattr(facts, collection):
            identity, scope, medium = _routing(record)
            groups[(identity, scope)].append((record, medium))
    if not groups:
        groups[(None, None)] = []
    entries = []
    for (assessment_id, scope), members in sorted(groups.items(), key=lambda item: digest(item[0])):
        group_id = digest([facts.task_id, assessment_id, scope])[:24]
        # A formal report is not required. Missing scope/completeness declarations
        # are audit warnings; only contradictory or unusable inputs block a trial.
        group_issues = []
        if not assessment_id or scope is None:
            group_issues.append('assessment_scope_unspecified')
        elif not all(scope):
            group_issues.append('assessment_scope_partial')
        if any(medium not in {'air', 'water'} for _, medium in members):
            group_issues.append('assessment_medium_missing_or_invalid')
        if any(sum(1 for row, m in members
                   if m == medium and row.collection == 'risk_assessments') > 1
               for medium in ('air', 'water')):
            group_issues.append('assessment_records_merged')
        unscoped = [(row, medium) for row, medium in members if medium is None]
        explicit_media = {medium for _, medium in members if medium in {'air', 'water'}}
        if unscoped and not explicit_media:
            group_issues.append('assessment_medium_inferred')
        elif unscoped and len(explicit_media) == 1:
            # One explicit medium plus unscoped rows: attach the generic rows to
            # that medium instead of dropping them or double counting them.
            group_issues.append('assessment_medium_inferred')
        elif unscoped and len(explicit_media) == 2:
            group_issues.append('assessment_medium_unscoped_ignored')
        media_results = {}
        surveys = {}

        def execute(kind, medium, parameters, inputs, blocked, dependencies=None,
                    not_required=False, notes=()):
            identity = f'{kind}-{group_id}' + (f'-{medium}' if medium else '')
            if blocked:
                result = dict(id=identity, kind=kind, status='missing_parameters',
                              missing_parameters=sorted(blocked), warnings=list(notes))
            else:
                result = calculate(dict(id=identity, kind=kind, parameters=parameters))
                if result['status'] in {'computed', 'needs_review'}:
                    result['engine_status'] = result['status']
                    result['status'] = 'needs_review'
                    result['warnings'].append('试算待核实：须审核来源事实、评价范围、完整清单和适用条款，不能自动定稿。')
                    if group_issues:
                        result['warnings'].append(
                            '评价范围、厂区、时点或完整清单未完整声明；按现有资料试算，结果待核实。')
                    result['warnings'].extend(notes)
            entry = dict(id=identity, kind=kind, title=LABELS[kind], task_id=facts.task_id,
                collection='risk_assessments', record_id=assessment_id or '待明确评价范围',
                assessment_id=assessment_id, medium=medium,
                assessment_scope=dict(site_id=scope[0], as_of=scope[1], document_ids=list(scope[2])) if scope else None,
                module_ids=['risk_assessment'], stages=['03'], inputs=inputs,
                blocked_inputs=blocked, scope_issues=list(group_issues),
                dependencies=dependencies or {}, engine_hash=engine_hash, adapter_hash=adapter_hash,
                result=result, can_finalize=False,
                applicability='not_applicable' if not_required else 'applicable')
            entry['revision'] = digest(entry)
            entries.append(entry)
            return entry

        def read(row, name, inputs, blocked, *, parameter=None, value_type='number', path=None):
            path = path or (f'{row.record_id}.{name}' if row else name)
            if row is None:
                blocked[path] = 'missing_assessment_record'
                return None
            value, source, reason, value_scope = read_input(
                facts, row, name, parameter or name, documents, value_type)
            # Scope is enforced only when the source supplied one. Without a formal
            # report there may be no site/time/document scope to compare against.
            if not reason and scope is not None and value_scope != scope:
                reason = 'parameter_scope_mismatch'
            if not reason and scope is not None and facts.report_as_of and value_scope[1] != facts.report_as_of:
                reason = 'assessment_time_mismatch'
            inputs[path] = source
            if reason:
                blocked[path] = reason
                return None
            return value

        def declared(row, name):
            field = row.fields.get(name) if row else None
            return bool(field and field.status in DECLARED and field.candidates)

        def any_declared(rows, name):
            return any(declared(row, name) for row in rows or [])

        def read_group(rows, name, inputs, blocked, **kwargs):
            """Read one survey field that may sit on any of several split tables."""
            if not rows:
                return read(None, name, inputs, blocked, **kwargs)
            present = [row for row in rows if declared(row, name)]
            if not present:
                return read(rows[0], name, inputs, blocked, **kwargs)
            local_inputs, local_blocked, values = {}, {}, []
            for row in present:
                value = read(row, name, local_inputs, local_blocked, **kwargs)
                if value is not None:
                    values.append(value)
            if not values:
                inputs.update(local_inputs)
                blocked.update(local_blocked)
                return None
            if len({_value_key(value) for value in values}) > 1:
                blocked[name] = 'conflicting_survey_values'
                return None
            inputs.update(local_inputs)
            return values[0]

        def check_row(row, medium, inputs, blocked):
            if declared(row, 'assessment_id'):
                identity = read(row, 'assessment_id', inputs, blocked, value_type='text')
                if identity is not None and assessment_id is not None and identity != assessment_id:
                    blocked[row.record_id + '.scope'] = 'assessment_identity_mismatch'
            if declared(row, 'medium'):
                actual_medium = read(row, 'medium', inputs, blocked, value_type='text')
                if actual_medium is not None and actual_medium != medium:
                    blocked[row.record_id + '.scope'] = 'assessment_identity_mismatch'

        def dependency(entry, key, inputs, blocked, dependencies):
            dependencies[entry['id']] = entry['revision']
            result = entry['result']
            if result['status'] not in {'computed', 'needs_review'}:
                blocked[key] = 'dependency_' + result['status']
                return None
            value = result['values'][key]
            inputs[key] = dict(value=value, unit=None, evidence=[], fact_ids=[],
                               calculation_id=entry['id'], revision=entry['revision'])
            return value

        any_q_missing = False
        for medium in ('air', 'water'):
            medium_members = [(row, m) for row, m in members if m == medium]
            # When no row declares a medium, use the generic inventory for both
            # media as an explicitly flagged trial. When exactly one medium is
            # explicit, generic rows belong to that medium. When both media are
            # explicit, unscoped rows are ignored rather than double counted.
            if unscoped and not explicit_media:
                medium_members = [*medium_members, *unscoped]
            elif unscoped and explicit_media == {medium}:
                medium_members = [*medium_members, *unscoped]
            # A medium with no survey data at all is not an invalid assessment;
            # the enterprise grade is computed from the media that do have data.
            if not medium_members:
                surveys[medium] = None
                media_results[medium] = None
                continue
            survey_rows = [row for row, _ in medium_members if row.collection == 'risk_assessments']
            surveys[medium] = survey_rows
            common = dict(medium=medium, confirmed_complete=False)

            inputs, blocked = {}, {}
            for row in survey_rows:
                check_row(row, medium, inputs, blocked)
            # Absent declaration: compute from the extracted inventory and flag the
            # result for review. An explicit "incomplete" declaration still blocks.
            if any_declared(survey_rows, 'inventory_complete'):
                if read_group(survey_rows, 'inventory_complete', inputs, blocked, value_type='boolean') is False:
                    blocked['inventory_complete'] = 'inventory_declared_incomplete'
            substances = []
            derived_upper_bounds = []
            inventory = [row for row, _ in medium_members if row.collection == 'risk_substances']
            if not inventory:
                blocked['substances'] = 'missing_inventory'
            q_notes = []
            read_rows = []
            for row in inventory:
                check_row(row, medium, inputs, blocked)
                values = {key: read(row, key, inputs, blocked, value_type='text' if key in {'name', 'basis'} else 'number')
                          for key in ('name', 'mass_t', 'threshold_t', 'basis')}
                mass_field = row.fields.get('mass_t')
                if mass_field is not None and 'derived_capacity_upper_bound' in (mass_field.issues or []):
                    derived_upper_bounds.append(values['name'] or row.record_id)
                if (values['threshold_t'] is None and values['name']
                        and not _is_composite_label(values['name'])):
                    # A source table may omit the threshold column.  Resolve it
                    # from HJ 941-2018 Appendix A: exact name/alias first, then
                    # the curated substance dictionary/family keywords, then a
                    # model fallback.  Unknown names stay blocked.  Composite
                    # labels are left unresolved so the summary/product row is
                    # dropped below instead of blocking Q on a missing mass.
                    inferred = _resolve_threshold(values['name'])
                    matches = inferred['rows'] if inferred else []
                    thresholds = {item['threshold_t'] for item in matches}
                    if len(thresholds) == 1:
                        values['threshold_t'] = thresholds.pop()
                        blocked.pop(row.record_id + '.threshold_t', None)
                        source_note = f"HJ 941-2018 附录A 序号{matches[0]['seq']}"
                        if inferred['source'] == 'family':
                            source_note += '；按物质族关键词推断'
                        elif inferred['source'] == 'model':
                            source_note += '；按模型分类兜底'
                        if inferred.get('note'):
                            source_note += f"（{inferred['note']}）"
                        inputs[row.record_id + '.threshold_t'] = {
                            'value': values['threshold_t'], 'unit': 't',
                            'evidence': [], 'fact_ids': [], 'source': 'appendix_a',
                            'note': source_note}
                if (values['basis'] is None and values['name']
                        and values['mass_t'] is not None and values['threshold_t'] is not None):
                    # The threshold column is usable without a separate basis column.
                    for path in [path for path, reason in blocked.items()
                                 if path == row.record_id + '.basis' and reason in _MISSING_REASONS]:
                        blocked.pop(path, None)
                    values['basis'] = '来源表临界量；适用条款待人工核实'
                    inputs[row.record_id + '.basis'] = {
                        'value': values['basis'], 'unit': None, 'evidence': [], 'fact_ids': [],
                        'source': 'source_table', 'note': '来源表未单列依据，按临界量列试算。'}
                read_rows.append((row, values))

            counted_names = {appendix_a.normalize(values['name']) for _, values in read_rows
                             if (values['name'] and values['mass_t'] is not None
                                 and values['threshold_t'] is not None)}

            def drop_row(row):
                prefix = row.record_id + '.'
                for path in [path for path in blocked if path.startswith(prefix)]:
                    blocked.pop(path, None)
                for path in [path for path in inputs if path.startswith(prefix)]:
                    inputs.pop(path, None)

            def split_parts(name):
                parts = [part.strip() for part in re.split(r'[、,，/]', name or '') if part.strip()]
                return parts, {part: {item['seq'] for item in appendix_a.resolve(name=part)}
                               for part in parts}

            names = set()
            for row, values in read_rows:
                name = values['name']
                # A blocked model-derived name still carries a readable label.
                # Use it only to classify an uncountable row (duplicate summary
                # or product name), never as an authoritative quantity.
                field = row.fields.get('name')
                raw_name = getattr(field, 'value', None) if field is not None else None
                if not isinstance(raw_name, str):
                    candidates = getattr(field, 'candidates', None) or []
                    raw_name = next((c.value for c in candidates
                                     if isinstance(getattr(c, 'value', None), str)), None)
                label = name or (raw_name.strip() if isinstance(raw_name, str) else None)
                # A summary/product row with no quantity cannot be counted. If it
                # only repeats substances already listed with a quantity, keep it
                # out of Q as a duplicate. If its name resolves to no Appendix A
                # entry at all, keep it out with an audit note: a product name
                # cannot be treated as a single regulated substance. A resolvable
                # substance with a missing quantity still blocks Q: unknown mass
                # must never be treated as zero.
                if (label and values['mass_t'] is None and values['threshold_t'] is None
                        and not appendix_a.resolve(name=label)):
                    parts, resolved = split_parts(label)
                    if parts and all(resolved[part] for part in parts):
                        if all(appendix_a.normalize(part) in counted_names for part in parts):
                            drop_row(row)
                            q_notes.append(f'风险物质记录「{label}」与已单列物质重复，未重复计入Q。')
                            continue
                    elif parts and not any(resolved[part] for part in parts):
                        drop_row(row)
                        q_notes.append(
                            f'风险物质记录「{label}」未在HJ 941-2018附录A中解析为单一物质，'
                            '本次未计入Q；须按成分（如铬及其化合物、残留单体）核定后再判定。')
                        continue
                # 名称已被带数量的记录覆盖时，仅名称的重复行不参与 Q（否则会因缺
                # 最大存在量把整表 Q 阻塞）。新出现的名称仍保留并因缺量阻塞。
                if (values['mass_t'] is None and label
                        and appendix_a.normalize(label) in counted_names):
                    drop_row(row)
                    q_notes.append(f'风险物质记录「{label}」与已单列且带数量的物质重复，未重复计入Q。')
                    continue
                if name in names:
                    blocked[row.record_id + '.name'] = 'duplicate_substance_requires_scope_review'
                names.add(name)
                substances.append(values)
            if inventory and not substances:
                blocked['substances'] = 'no_resolvable_inventory'
            if derived_upper_bounds:
                q_notes.append('最大存在量按危险废物暂存设施设计容量上限试算（'
                               + '、'.join(derived_upper_bounds)
                               + '）：Q<1时Q0结论成立；Q≥1时不足以判定实际等级。')
            q_entry = execute('q', medium, dict(**common, substances=substances),
                              inputs, blocked, notes=q_notes)
            q_values = q_entry['result'].get('values') or {}
            q0 = q_values.get('q', 1) < 1
            q_conditional = None
            if 'q' not in q_values:
                q_conditional = ('Q未形成，尚不能判断是否适用Q<1直接判级；M、E仅按Q≥1路径作条件性试算，'
                                 '补齐风险物质最大存在量和临界量是确定等级的首要事项。')
                any_q_missing = True

            inputs, blocked = {}, {}
            for row in survey_rows:
                check_row(row, medium, inputs, blocked)
            if any_declared(survey_rows, 'scoring_complete'):
                if read_group(survey_rows, 'scoring_complete', inputs, blocked, value_type='boolean') is False:
                    blocked['scoring_complete'] = 'scoring_declared_incomplete'
            process_score = read_group(survey_rows, 'process_score', inputs, blocked)
            scores = [row for row, _ in medium_members if row.collection == 'risk_scores']
            if not scores:
                blocked['indicators'] = 'missing_control_indicators'
            score_rows = []
            for row in scores:
                check_row(row, medium, inputs, blocked)
                score_rows.append((row, {
                    key: read(row, key, inputs, blocked, value_type='number' if key == 'score' else 'text')
                    for key in ('name', 'score', 'basis')}))
            process_row, row_process_score = None, None
            # A score table may carry the process score as its own row. Identify
            # it even when the survey already declares process_score, so the same
            # score is never counted both as process and as a control indicator.
            for row, values in score_rows:
                score = values.get('score')
                if (values.get('name') and _PROCESS_SCORE.search(str(values['name']))
                        and isinstance(score, (int, float)) and not isinstance(score, bool)
                        and 0 <= score <= 30):
                    process_row, row_process_score = row, score
                    break
            m_notes = []
            if process_score is None and process_row is not None:
                process_score = row_process_score
                for path in [path for path, reason in blocked.items()
                             if (path in {'process_score', process_row.record_id + '.process_score',
                                          process_row.record_id + '.basis'})
                             and reason in _MISSING_REASONS]:
                    blocked.pop(path, None)
                inputs[process_row.record_id + '.process_score'] = {
                    'value': process_score, 'unit': None, 'evidence': [], 'fact_ids': [],
                    'source': 'risk_scores', 'note': '评分表中生产工艺行用作工艺评分。'}
                m_notes.append('评分表中生产工艺行用作工艺评分，适用性须人工核实。')
            elif process_row is not None:
                # The process row is excluded from indicators; its own optional
                # columns must not block the M trial.
                for path in [path for path, reason in blocked.items()
                             if path.startswith(process_row.record_id + '.')
                             and reason in _MISSING_REASONS]:
                    blocked.pop(path, None)
                m_notes.append('评分表中生产工艺行未重复计入防控指标。')
            score_names = [values.get('name') for row, values in score_rows
                           if row is not process_row]
            missing_indicators = hj941_scoring.missing_m_indicators(medium, score_names)
            if missing_indicators:
                blocked.setdefault('indicators', 'incomplete_control_indicators')
                for key, _ in missing_indicators:
                    blocked.setdefault(f'indicators.{key}', 'incomplete_control_indicators')
                m_notes.append(
                    'M评分缺少HJ 941-2018表2/表6评分项：'
                    + '、'.join(label for _, label in missing_indicators)
                    + '；M与介质风险等级待补齐后确定。')
                if any_declared(survey_rows, 'scoring_complete'):
                    blocked['scoring_complete'] = 'scoring_declared_complete_but_rows_incomplete'
            indicators = []
            for row, values in score_rows:
                if row is process_row:
                    continue
                if (values['basis'] is None and values.get('name')
                        and values.get('score') is not None):
                    for path in [path for path, reason in blocked.items()
                                 if path == row.record_id + '.basis' and reason in _MISSING_REASONS]:
                        blocked.pop(path, None)
                    values['basis'] = '来源表评分；适用条款待人工核实'
                    inputs[row.record_id + '.basis'] = {
                        'value': values['basis'], 'unit': None, 'evidence': [], 'fact_ids': [],
                        'source': 'source_table', 'note': '来源表未单列依据，按评分列试算。'}
                indicators.append(values)
            m_entry = execute('m', medium, dict(**common, process_score=process_score, indicators=indicators),
                              inputs, blocked, not_required=q0,
                              notes=[*m_notes, *([q_conditional] if q_conditional else [])])

            kind = 'e_air' if medium == 'air' else 'e_water'
            inputs, blocked, parameters = {}, {}, dict(confirmed_complete=False, basis=BASIS)
            for row in survey_rows:
                check_row(row, medium, inputs, blocked)
            derived, derived_notes = _derive_e_from_receptors(
                facts, medium, scope[0] if scope else None)
            for key in OPERATIONS[kind][1]:
                if key in {'confirmed_complete', 'basis'}:
                    continue
                parameters[key] = read_group(survey_rows, key, inputs, blocked,
                    value_type='number' if key.startswith('population_') else 'boolean')
                if parameters[key] is None and key in derived:
                    # Only a genuinely absent survey value falls back to the
                    # receptor inventory; conflicts and invalid units stay blocked.
                    for path in [path for path, reason in blocked.items()
                                 if (path == key or path.endswith('.' + key))
                                 and reason in _MISSING_REASONS]:
                        blocked.pop(path, None)
                    parameters[key] = derived[key]
                    inputs['receptors.' + key] = {
                        'value': derived[key], 'unit': None, 'evidence': [], 'fact_ids': [],
                        'source': 'receptors', 'note': '第三章受体表聚合试算，待人工核实。'}
            if derived:
                parameters['basis'] = BASIS + '；E由第三章受体表聚合试算。'
            e_entry = execute(kind, medium, parameters, inputs, blocked,
                              not_required=q0,
                              notes=[*derived_notes, *([q_conditional] if q_conditional else [])])

            inputs, blocked, dependencies = {}, {}, {}
            q = dependency(q_entry, 'q', inputs, blocked, dependencies)
            if q is not None and q >= 1 and derived_upper_bounds:
                # An upper bound above the threshold proves only that the bound
                # is too loose; actual mass may still be below it.
                blocked['q'] = 'derived_upper_bound_not_conclusive'
                q = None
                any_q_missing = True
            parameters = dict(**common, q=q, basis=BASIS)
            # Q0 exempts M/E under the existing engine. Invalid optional inputs
            # are retained in their own records but are not supplied to Q0.
            if q is None or q >= 1:
                parameters['m_score'] = dependency(m_entry, 'score', inputs, blocked, dependencies)
                parameters['e_grade'] = dependency(e_entry, 'grade', inputs, blocked, dependencies)
            media_results[medium] = execute('risk_grade', medium, parameters, inputs, blocked, dependencies,
                                            notes=[q_conditional] if q_conditional else [])

        inputs, blocked, dependencies, assessments, penalties = {}, {}, {}, [], []
        notes = []
        media_with_data = []
        for medium in ('air', 'water'):
            entry = media_results.get(medium)
            if entry is None:
                continue
            if entry['result']['status'] in {'computed', 'needs_review'} or medium in explicit_media:
                media_with_data.append(medium)
            else:
                # A generic inventory broadened to this medium may have Q/M but
                # no E evidence. Do not let the extra trial block the other
                # medium's enterprise grade; the gap is reported instead.
                notes.append(('大气' if medium == 'air' else '水')
                             + '介质分级缺少必要数据，未参与企业等级合成。')
        for medium in media_with_data:
            parent = media_results[medium]
            dependencies[parent['id']] = parent['revision']
            result = parent['result']
            if result['status'] not in {'computed', 'needs_review'}:
                blocked[medium + '.assessment'] = 'dependency_' + result['status']
            else:
                assessments.append(result['substituted_parameters'])
            if any_declared(surveys.get(medium), 'penalty_last_3y'):
                penalty = read_group(surveys.get(medium), 'penalty_last_3y', inputs, blocked,
                                     value_type='boolean', path=medium + '.penalty_last_3y')
                if penalty is not None:
                    penalties.append(penalty)
        if not media_with_data:
            blocked['assessments'] = 'missing_medium_assessment'
        if any_q_missing:
            notes.append('Q未形成，介质等级无法形成；应先补齐风险物质最大存在量和临界量，'
                         '不能把M评分或受体人口缺项作为无法分级的首要原因。')
        elif not media_with_data:
            notes.append('没有形成可用的介质评价；应先补齐对应介质的判级参数。')
        if len(penalties) == 2 and penalties[0] != penalties[1]:
            blocked['penalty_last_3y'] = 'conflicting_penalty_survey'
        elif not penalties:
            notes.append('近三年适用处罚未声明，按无处罚调整试算，须人工核实。')
        if len(media_with_data) == 1:
            absent = 'water' if media_with_data[0] == 'air' else 'air'
            notes.append('仅' + ('大气' if media_with_data[0] == 'air' else '水')
                         + '介质有评价数据，' + ('水' if absent == 'water' else '大气')
                         + '介质未提取到评价数据；企业等级按现有介质试算。')
        parameters = dict(assessments=assessments,
                          penalty_last_3y=penalties[0] if penalties else False,
                          confirmed_complete=False, basis=BASIS)
        execute('enterprise_risk', None, parameters, inputs, blocked, dependencies, notes=notes)
    return entries


def usable_calculations(view, requirement=None):
    """Executed trials may support writing, while approval stays pending."""
    found = {}
    for entry in view.get('calculations', {}).get('entries', []):
        result = entry.get('result', {})
        if (not entry.get('id') or entry.get('task_id') != view.get('task_id')
                or entry.get('applicability') == 'not_applicable'
                or not entry.get('engine_hash') or not entry.get('revision') or entry.get('blocked_inputs')
                or result.get('status') not in {'computed', 'needs_review'} or 'values' not in result
                or result.get('engine_status', result['status']) not in {'computed', 'needs_review'}):
            continue
        if requirement is not None:
            object_type, prop = requirement.get('object_type'), requirement.get('property_key')
            if object_type == 'risk':
                kinds = {'grade': {'risk_grade', 'enterprise_risk'},
                         'q': {'q', 'q_hj941'}, 'm_score': {'m', 'm_air', 'm_water'},
                         'e_grade': {'e_air', 'e_water'}}.get(prop, set())
                if entry.get('kind') not in kinds:
                    continue
            else:
                collection = {'facility': 'environmental_facilities', 'tank': 'tanks'}.get(object_type, object_type)
                if entry.get('collection') != collection or prop not in result['values']:
                    continue
            scope = requirement.get('scope') or {}
            if any((entry.get('assessment_scope') or {}).get(k) != v for k, v in scope.items() if v is not None):
                continue
            selector = requirement.get('object_selector') or {}
            if any(v not in {entry.get('assessment_id'), entry.get('record_id'), entry['id']}
                   for k, v in selector.items() if v and k in {'name', 'record_id', 'object_key', 'id'}):
                continue
        found[entry['id']] = entry
    return found


def _source_grades(view):
    values = []
    for key in ('shared_facts', 'review_required_facts', 'overlay_facts', 'approved_facts'):
        for row in view.get(key, []) or []:
            path = row.get('field_path') or row.get('path') if isinstance(row, dict) else None
            if path != 'source_assertions.grade':
                continue
            candidates = row.get('candidates') or []
            found = [c.get('value') for c in candidates if isinstance(c, dict)] or [row.get('value')]
            for value in found:
                if isinstance(value, str) and value.strip():
                    values.append(value.strip())
    return list(dict.fromkeys(values))


def _source_q(view):
    """Return a source-table Q expression, if one was extracted.

    This is a screening value: it may support the Q<1 path before the full
    calculation ledger has resolved every scope field. It is never treated as
    an approved calculation.
    """
    for key in ('shared_facts', 'review_required_facts', 'overlay_facts', 'approved_facts'):
        for row in view.get(key, []) or []:
            if not isinstance(row, dict):
                continue
            path = row.get('field_path') or row.get('path')
            if path != 'source_assertions.q_expression':
                continue
            candidates = [c.get('value') for c in row.get('candidates') or [] if isinstance(c, dict)]
            for value in [*candidates, row.get('value'), row.get('raw')]:
                if value is None:
                    continue
                match = re.search(r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?', str(value).replace(',', ''))
                if not match:
                    continue
                try:
                    number = float(match.group())
                except ValueError:
                    continue
                if math.isfinite(number) and number >= 0:
                    return {'value': number, 'raw': str(value),
                            'record_id': row.get('record_id'),
                            'issues': list(row.get('issues') or [])}
    return None


def _q_blocked(view):
    """Q 台账因已识别风险物质缺最大存在量/临界量而被阻塞。"""
    for entry in (view or {}).get('calculations', {}).get('entries', []):
        if entry.get('kind') not in {'q', 'q_hj941'}:
            continue
        result = entry.get('result') or {}
        if result.get('status') != 'missing_parameters':
            continue
        missing = result.get('missing_parameters') or []
        if any(str(item).endswith(('.mass_t', '.threshold_t')) for item in missing):
            return True
    return False


def _m_blocked(view):
    """M 评分因缺少 HJ 941 表2/表6 评分项而被阻塞的介质及缺项键。"""
    blocked = {}
    for entry in (view or {}).get('calculations', {}).get('entries', []):
        if entry.get('kind') not in {'m', 'm_air', 'm_water'}:
            continue
        medium = entry.get('medium')
        if medium not in {'air', 'water'}:
            continue
        inputs = entry.get('blocked_inputs') or {}
        if not any(str(key) == 'indicators' or str(key).startswith('indicators.')
                   for key in inputs):
            continue
        keys = sorted({str(key).split('.', 1)[1] for key in inputs
                       if str(key).startswith('indicators.')})
        blocked[medium] = keys
    return blocked


def _penalty_undeclared(view):
    """Whether the enterprise ledger filled the penalty input by default.

    ``calculate_risk_chain`` substitutes False when no penalty survey was
    declared, and records that assumption in the warnings.  It is a trial
    default, not a finding that no penalty exists.
    """
    for entry in (view or {}).get('calculations', {}).get('entries', []):
        if entry.get('kind') != 'enterprise_risk':
            continue
        result = entry.get('result') or {}
        if result.get('status') not in {'computed', 'needs_review'}:
            continue
        if any('近三年适用处罚未声明' in str(warning)
               for warning in result.get('warnings') or []):
            return True
    return False


def risk_conclusion(view):
    """Return the single usable grade for chapter three, or no grade.

    Enterprise records win. Medium records are used only when all of them agree;
    conflicting or multiple groups never yield a silently chosen level.
    """
    if not isinstance(view, dict):
        return {'source_grades': [], 'source_q': None, 'computed': None, 'media_grades': [],
                'q_blocked': False, 'm_blocked': {}}
    entries = list(usable_calculations(view).values())
    media = [e for e in entries if e.get('kind') == 'risk_grade'
             and e.get('result', {}).get('values')]
    enterprise = [e for e in entries if e.get('kind') == 'enterprise_risk'
                  and e.get('result', {}).get('values')]
    media_grades = [dict(medium=e.get('medium'), grade=e['result']['values'].get('grade'),
                         expression=e['result']['values'].get('expression'),
                         calculation_id=e['id']) for e in media]
    computed = None
    if enterprise:
        grades = {e['result']['values'].get('grade') for e in enterprise}
        if len(grades) == 1 and next(iter(grades)) in LEVELS:
            chosen = enterprise[0]
            values = chosen['result']['values']
            computed = dict(grade=values['grade'], expression=values.get('expression'),
                            calculation_id=chosen['id'], scope='enterprise',
                            record_count=len(enterprise))
    if computed is None and media_grades:
        grades = {row['grade'] for row in media_grades}
        if len(grades) == 1 and next(iter(grades)) in LEVELS:
            computed = dict(grade=next(iter(grades)), expression=media_grades[0]['expression'],
                            calculation_id=media_grades[0]['calculation_id'],
                            scope='medium', record_count=len(media_grades))
    return {'source_grades': _source_grades(view), 'source_q': _source_q(view),
            'computed': computed, 'media_grades': media_grades,
            'q_blocked': _q_blocked(view), 'm_blocked': _m_blocked(view),
            'penalty_undeclared': _penalty_undeclared(view)}


SUMMARY_KINDS = frozenset(RISK_KINDS) | {'q_hj941', 'm_air', 'm_water'}


def render_risk_summary(view):
    """Always publish the deterministic result or gaps, even if prose omits it."""
    entries = [e for e in view.get('calculations', {}).get('entries', [])
               if e.get('kind') in SUMMARY_KINDS and e.get('task_id') == view.get('task_id')]
    if not entries:
        return ''
    def cell(value):
        return str(value).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')
    lines = ['本次风险分级计算参考：以下为固定计算记录的试算结果，均须人工核实；缺参不按零处理。〔正文〕',
             '表3-计1 本次环境风险分级试算与待补项〔表题〕',
             '| 评价范围 / 介质 | 计算项目 | 结果或待补项 | 状态 / 记录版本 |', '|---|---|---|---|']
    for entry in entries:
        result = entry['result']
        values = result.get('values')
        if entry.get('applicability') == 'not_applicable':
            detail, status = 'Q<1，Q0路径不需采用本项确定风险等级', '分级豁免'
        elif values is None:
            from .store import display_path
            missing = []
            for key in result.get('missing_parameters', []):
                # Raw record IDs stay in the audit, not in plan prose.
                parts = key.split('.')
                label = display_path(parts if parts[0] in {'air', 'water'} else parts[-1])
                if label not in missing:
                    missing.append(label)
            detail = '待补充/核实：' + (result.get('error') or '、'.join(missing))
            if result.get('warnings'):
                detail += '（' + '；'.join(result['warnings']) + '）'
            status = '参数无效' if result['status'] == 'invalid' else '参数待补充'
        else:
            detail = (f"Q={values['q']:g}（{values['grade']}）"
                      if entry['kind'] in {'q', 'q_hj941'}
                      else f"M={values['score']:g}（{values['grade']}）"
                      if entry['kind'] in {'m', 'm_air', 'm_water'}
                      else values.get('expression') or values['grade'])
            status = '试算待核实'
        scope = entry.get('assessment_scope') or {}
        label = ' / '.join(str(v) for v in (entry.get('assessment_id') or '评价范围待明确',
            scope.get('site_id') or '厂区待明确', scope.get('as_of') or '时点待明确',
            {'air': '大气', 'water': '水'}.get(entry.get('medium'), '企业综合')))
        lines.append('| ' + ' | '.join(cell(v) for v in (
            label, entry['title'], detail, f"{status} / {entry['revision'][:12]}")) + ' |')
    lines.append('物质清单、临界量依据、工艺及防控评分、受体调查和近三年适用处罚均以本任务来源资料为依据；'
                 '各项输入、单位、原文证据及计算依赖版本保存在编写资料包中。历史报告等级仅作为来源陈述。〔正文〕')
    return '\n'.join(lines)
