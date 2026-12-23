"""Conservative object-level matching of pinned facts; no review promotion."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import json

from app.enterprise_facts.fact_index import canonical_path
from app.enterprise_facts.registry import FIELDS


_UNITS = {'t': ('mass', 1), 'kg': ('mass', .001), 'g': ('mass', .000001),
          'm³': ('volume', 1), 'm3': ('volume', 1), 'L': ('volume', .001),
          'm': ('length', 1), 'km': ('length', 1000), 'm²': ('area', 1),
          '人': ('count', 1), '个': ('count', 1), '台': ('count', 1), '1': ('dimensionless', 1)}


def _quantity(value, unit):
    if isinstance(value, bool):
        return value, None
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return None, None
    except (InvalidOperation, ValueError):
        return json.dumps(value, ensure_ascii=False, sort_keys=True), None
    dimension, factor = _UNITS.get(unit, (unit, 1))
    return str((number * Decimal(str(factor))).normalize()), dimension


def _registered(path):
    collection, _, prop = canonical_path(path or '').partition('.')
    return prop in FIELDS.get(collection, {})


def _facts(pack, overlay):
    for attribute in pack.get('review_required_facts', []) + pack.get('approved_facts', []):
        field = attribute.get('field', {})
        if field.get('status') == 'missing':
            continue
        candidates = field.get('candidates') or [field]
        for candidate in candidates:
            yield dict(candidate, fact_id=attribute.get('attribute_id'),
                       object_key=attribute.get('entity_id'), field_path=attribute.get('field_path'),
                       property_key=canonical_path(attribute.get('field_path', '')).split('.')[-1],
                       value=candidate.get('value', field.get('value')),
                       unit=candidate.get('unit', field.get('unit')),
                       evidence_ids=candidate.get('evidence_ids') or attribute.get('evidence_ids', []),
                       fact_status=field.get('status'), review_status='pending')
    for fact in (overlay or {}).get('facts', []):
        # Generated overlays cannot confer human approval.
        yield dict(fact, review_status='pending')


def match_demands(requirements, pack, *, overlay=None):
    """Produce one row per unique requirement without changing source snapshots."""
    ids = [r['id'] for r in requirements]
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate_requirement_id')
    entities = {e['entity_id']: e for e in pack.get('entities', [])}
    evidence = {e['evidence_id'] for e in pack.get('evidence', []) + (overlay or {}).get('evidence', [])}
    facts = list(_facts(pack, overlay))
    results = []
    for req in requirements:
        row = dict(requirement_id=req['id'], status='unresolved', fact_ids=[], evidence_ids=[],
                   reasons=[], review_status='pending', search_coverage={
                       'status': 'not_searched', 'searched_block_ids': []})
        results.append(row)
        if req.get('applicability') == 'not_applicable':
            row['status'] = 'not_applicable'
            row['reasons'] = ['excluded_by_requirement']
            continue
        if req.get('kind') == 'derived_value':
            from app.calculations.risk_grading import usable_calculations
            executed = usable_calculations(pack, req)
            # Derived records have computation provenance, not raw evidence IDs.
            # Keep their review state separate from matched enterprise facts.
            row.update(status='partial' if executed else 'unresolved', fact_ids=sorted(executed),
                       reasons=['calculation_scope_requires_review'] if executed else ['calculation_execution_unavailable'])
            continue
        if req.get('kind') != 'enterprise_fact':
            row['reasons'] = ['non_enterprise_requirement']
            continue
        if req.get('applicability') == 'unknown':
            row['reasons'] = ['applicability_unknown']
            continue
        candidates = []
        selector = req.get('object_selector', {})
        scope = req.get('scope', {})
        for fact in facts:
            extension = req['id'] in fact.get('requirement_ids', [])
            if not extension and canonical_path(fact.get('field_path') or '') != canonical_path(req.get('field_path') or ''):
                continue
            if fact.get('property_key') != req['property_key']:
                continue
            entity = entities.get(fact.get('object_key'), {})
            if extension:
                if pack.get('enterprise_id') and fact.get('enterprise_id') != pack['enterprise_id']:
                    continue
                identity = selector.get('object_key') or selector.get('entity_id') or selector.get('id')
                if identity and identity != fact.get('object_key'):
                    continue
                if selector.get('name') and selector['name'] not in [
                    entity.get('name'), *entity.get('aliases', []), fact.get('object_key')]:
                    continue
                if selector.get('record_id') and selector['record_id'] not in [
                    entity.get('source_record_id'), fact.get('object_key')]:
                    continue
            else:
                object_key = selector.get('object_key') or selector.get('entity_id') or selector.get('id')
                if object_key and object_key != fact.get('object_key'):
                    continue
                if selector.get('name') and selector['name'] not in [entity.get('name'), *entity.get('aliases', [])]:
                    continue
                if selector.get('record_id') and selector['record_id'] != entity.get('source_record_id'):
                    continue
                if any(selector.get(k) is not None and selector[k] != entity.get(k)
                       for k in selector if k not in {'object_key', 'entity_id', 'id', 'record_id', 'name', 'aliases'}):
                    continue
            # A roster fact is a line in the list-level table, not a generic
            # single-contact slot; it must not silently satisfy other stages.
            if fact.get('quantity_scope') == 'roster' and scope.get('quantity_scope') != 'roster':
                continue
            candidates.append(fact)
        if not candidates:
            row['reasons'] = ['unsupported_field' if not _registered(req.get('field_path')) else 'object_or_property_not_found']
            continue
        accepted, rejected = [], []
        for fact in candidates:
            reasons = []
            for key in ('site_id', 'as_of', 'quantity_scope', 'implementation_status'):
                expected = scope.get(key)
                actual = fact.get(key)
                if expected is not None and actual != expected:
                    reasons.append(key + ('_unknown' if actual is None else '_mismatch'))
            if not fact.get('evidence_ids') or set(fact['evidence_ids']) - evidence:
                reasons.append('evidence_unavailable')
            explicit_none = fact.get('fact_status') == 'explicit_none' or fact.get('value') in ('无', '没有', '不存在')
            if not explicit_none and req.get('expected_unit'):
                expected_unit, actual_unit = req['expected_unit'], fact.get('unit')
                if expected_unit in _UNITS:
                    if actual_unit not in _UNITS or _UNITS[actual_unit][0] != _UNITS[expected_unit][0]:
                        reasons.append('unit_missing' if actual_unit is None else 'unit_incompatible')
                elif actual_unit != expected_unit:
                    reasons.append('unit_constraint_unverifiable')
            if not explicit_none and req.get('expected_dimension'):
                _, dimension = _quantity(fact.get('value'), fact.get('unit'))
                if dimension != req['expected_dimension']:
                    reasons.append('unit_missing' if fact.get('unit') is None else 'dimension_mismatch')
            (rejected if reasons else accepted).append((fact, reasons))
        usable = accepted or rejected
        row['fact_ids'] = sorted({f['fact_id'] for f, _ in usable if f.get('fact_id')})
        row['evidence_ids'] = sorted({eid for f, _ in usable for eid in f.get('evidence_ids', []) if eid in evidence})
        row['reasons'] = sorted({r for _, reasons in rejected for r in reasons})
        if not accepted:
            row['status'] = 'unverifiable' if 'evidence_unavailable' in row['reasons'] else 'partial'
            continue
        inventory = (not any(selector.get(k) for k in (
            'object_key', 'entity_id', 'id', 'record_id', 'name'))
            and req.get('object_type') != 'company')
        if inventory:
            # List-level requirement: different objects legitimately carry
            # different values; only an intra-object disagreement is a conflict.
            by_object = {}
            for fact, _ in usable:
                by_object.setdefault(fact.get('object_key'), set()).add(
                    _quantity(fact.get('value'), fact.get('unit')))
            conflict = (any(len(values) > 1 for values in by_object.values())
                        or any(fact.get('fact_status') == 'conflict' for fact, _ in usable))
        else:
            values = {_quantity(f.get('value'), f.get('unit')) for f, _ in accepted}
            conflict = len(values) > 1 or any(f.get('fact_status') == 'conflict' for f, _ in usable)
        # Contradicting or incompletely scoped evidence is never silently selected away.
        row['status'] = 'conflict' if conflict else 'partial' if rejected else 'matched'
        # A wildcard row expresses a list-level inventory. It is matched when the
        # inventory facts exist; the reason records that the enumeration itself is
        # not individually pinned (grouped requirements must stay usable).
        if inventory:
            row['reasons'].append('object_inventory_unresolved')
        if conflict:
            row['reasons'].append('conflicting_candidates')
        # Only a persisted explicit human decision can approve an existing fact.
        reviews = pack.get('human_reviews', [])
        if isinstance(reviews, list) and all(any(
            review.get('fact_id') == fid and review.get('status') == 'approved'
            and review.get('reviewer') and review.get('reviewed_at') and review.get('id')
            for review in reviews) for fid in row['fact_ids']) and row['fact_ids']:
            row['review_status'] = 'approved'
            row['review_record_ids'] = [r['id'] for r in reviews if r.get('fact_id') in row['fact_ids']
                and r.get('status') == 'approved' and r.get('reviewer') and r.get('reviewed_at') and r.get('id')]
    return results


def summarize_matches(requirements, matches):
    """Unique whole-document denominator; chapter counts overlap by design."""
    applicable = {r['id'] for r in requirements if r.get('kind') == 'enterprise_fact'
                  and r.get('applicability') == 'applicable'}
    counts = Counter(m['status'] for m in matches if m['requirement_id'] in applicable)
    return {'unique_requirements': len(applicable), 'counts': dict(counts),
            'unknown_applicability': [r['id'] for r in requirements if r.get('applicability') == 'unknown'],
            'approved': sum(m['review_status'] == 'approved' for m in matches if m['requirement_id'] in applicable),
            'chapter_counts_additive': False}
