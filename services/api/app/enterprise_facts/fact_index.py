"""Whole-task presence and shared facts; never consult a newer task or approve it."""
import re
from collections import Counter

from .rules import stable_id


def canonical_path(path):
    return re.sub(r'\[[^\]]*\]', '', path)


def compact_attribute(attribute, candidate_limit=None, minimal=False):
    field = attribute['field']
    row = {'id': attribute['attribute_id'], 'entity_id': attribute['entity_id'],
           'path': attribute['field_path'], 'value': field.get('value'),
           'unit': field.get('unit'), 'status': field['status'],
           'issues': field.get('issues', []), 'evidence_ids': attribute.get('evidence_ids', [])}
    if minimal:
        row['evidence_ids'] = list(dict.fromkeys(row['evidence_ids']))[:2]
    row['candidates'] = []
    candidates = field.get('candidates', [])
    if candidate_limit is not None:
        candidates = candidates[:candidate_limit]
    for candidate in candidates:
        keys = ({'value', 'raw', 'unit', 'status', 'as_of', 'implementation_status'} if minimal else {
            'value', 'raw', 'unit', 'status', 'as_of', 'quantity_scope', 'time_basis',
            'site_id', 'implementation_status', 'issues', 'normalization'})
        item = {k: v for k, v in candidate.items() if v is not None and k in keys}
        item['evidence_ids'] = list(dict.fromkeys(
            ev.get('evidence_id') or stable_id(ev) for ev in candidate.get('evidence', [])))
        if minimal:
            item['evidence_ids'] = item['evidence_ids'][:2]
        row['candidates'].append(item)
    return row


def build_fact_index(pack):
    """Index every provided attribute, including missing and conflicting fields."""
    evidence = {e['evidence_id']: e for e in pack.get('evidence', [])}
    index, shared = {}, []
    key_people = {a['entity_id'] for a in pack.get('review_required_facts', [])
                  if a['field_path'] in {'emergency_people.duty', 'emergency_people.position'}
                  and re.search(r'总指挥|副总指挥|指挥长|应急指挥', str(a['field']))}
    for attribute in pack.get('review_required_facts', []):
        path = canonical_path(attribute['field_path'])
        field = attribute['field']
        state = field.get('status', 'missing')
        presence = ('present_conflict' if state == 'conflict' else state if state in {
            'missing', 'explicit_none', 'not_applicable'} else 'present_pending')
        entry = index.setdefault(path, {'status': presence, 'record_count': 0, 'unit_count': 0,
                                       'states': {}, 'attribute_ids': [], 'evidence_ids': [], 'sources': []})
        entry['states'][presence] = entry['states'].get(presence, 0) + 1
        entry['record_count'] += 1
        entry['unit_count'] += bool(field.get('unit') or any(c.get('unit') for c in field.get('candidates', [])))
        entry['attribute_ids'].append(attribute['attribute_id'])
        for eid in attribute.get('evidence_ids', []):
            if eid not in entry['evidence_ids']:
                entry['evidence_ids'].append(eid)
                if e := evidence.get(eid):
                    entry['sources'].append({k: e[k] for k in ('evidence_id', 'document_id', 'block_id', 'page', 'row', 'grid_column') if k in e})
        priority = ('present_conflict', 'present_pending', 'explicit_none', 'not_applicable', 'missing')
        entry['status'] = next(s for s in priority if s in entry['states'])
        collection, _, name = path.partition('.')
        # Only identity-level facts stay cross-chapter. Facility details and the
        # full emergency roster are expanded by the chapters whose collection
        # lists ask for them; sharing them everywhere cost the shared budget.
        forced = (collection == 'company' and name in {'name', 'address', 'site_address', 'registered_address', 'emergency_phone'}
                  or collection == 'emergency_people' and bool(key_people) and attribute['entity_id'] in key_people
                  or collection == 'source_assertions' and name in {'statement', 'grade', 'q_expression'})
        # Conflicts stay in presence_index (present_conflict) and expand in the
        # chapter that asks for the collection; carrying every candidate across
        # all chapters crowds out stage-specific facts for no extra signal.
        if forced and state != 'missing':
            shared.append(compact_attribute(attribute, candidate_limit=1, minimal=True))
    for path in pack.get('missing_fields', []):
        index.setdefault(canonical_path(path), {'status': 'missing', 'record_count': 0, 'states': {'missing': 1}, 'references': []})
    return {'shared_facts': shared, 'presence_index': index,
            'coverage_summary': pack.get('coverage_summary', {'available': False})}
