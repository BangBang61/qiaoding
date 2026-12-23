"""Region-keyed public emergency contact catalog.

The catalog is an offline, auditable source of local public-agency contacts.
Entries become review-pending overlay facts (quantity_scope='roster') and are
projected into the stage-8 writing pack as a compact roster table. They never
claim an agreement, a 24-hour duty line, or a verified current phone number.
"""
from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from pathlib import Path

from app.storage import atomic_json

from .demand_schemas import OverlayFact
from .external_contacts import _location as location_from_pack

SCHEMA_VERSION = 1
ARTIFACT = 'external-contact-catalog.json'
CATALOG_DIR_ENV = 'EXTERNAL_CONTACT_CATALOG_DIR'
_PHONE_PART = r'(?:0\d{2,3}[- ]?\d{7,8}|1[3-9]\d{9}|110|119|120|123\d{2})'
_PHONE = re.compile(rf'{_PHONE_PART}(?:\s*/\s*{_PHONE_PART})*')
# Universal alarm numbers need no citation; every other number must trace to a
# public official page, never to the enterprise's own plan or a sample report.
_PUBLIC_NUMBERS = {'110', '119', '120', '122'}
_SOURCE_FIELDS = ('source_url', 'source_document', 'source_note')


def _source_backed(phone: str, raw: dict) -> bool:
    parts = [part.strip() for part in phone.split('/') if part.strip()]
    if parts and all(part in _PUBLIC_NUMBERS for part in parts):
        return True
    return any(str(raw.get(key) or '').strip() for key in _SOURCE_FIELDS)
_LOCATION = re.compile(
    r'(?P<province>.+?(?:省|自治区|特别行政区))?'
    r'(?P<city>.+?(?:市|地区|盟|自治州))?'
    r'(?P<county>.+?(?:县|旗|(?<!地)区))')


def default_catalog_dir() -> Path:
    configured = os.getenv(CATALOG_DIR_ENV, '').strip()
    if configured:
        return Path(configured)
    # Docker keeps data in DATA_DIR; local runs keep it next to the code. Walk
    # the parents instead of indexing parents[4], which does not exist when the
    # package is installed at a shallow path such as /app/generation.
    data_dir = Path(os.getenv('DATA_DIR', 'data')) / 'external-contacts'
    if data_dir.is_dir():
        return data_dir
    for parent in Path(__file__).resolve().parents:
        candidate = parent / 'data' / 'external-contacts'
        if candidate.is_dir():
            return candidate
    return data_dir


def _parts(location: str) -> dict:
    match = _LOCATION.match(location or '')
    return match.groupdict() if match else {}


def _score(region: dict, parts: dict) -> int:
    score = 0
    if parts.get('province') and region.get('province') == parts['province']:
        score += 1
    if parts.get('city') and region.get('city') == parts['city']:
        score += 2
    if parts.get('county') and region.get('county') == parts['county']:
        score += 4
    return score


def _documents(directory: Path):
    for path in sorted(directory.glob('*.json')):
        try:
            document = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and isinstance(document.get('units'), list):
            yield path, document


def load_catalog_units(location: str, *, directory=None, enterprise_name=None) -> dict:
    """Merge the most specific matching files; more specific entries win.

    Only files whose ``region`` matches the company jurisdiction are used, so a
    catalog for another county can never leak into this plan. ``units`` is the
    regional candidate pool; ``enterprises[<name>]`` adds contacts that are
    specific to one enterprise (for example its immediate neighbours).
    """
    directory = Path(directory or default_catalog_dir())
    parts = _parts(location)
    result = {'status': 'location_unavailable', 'units': [], 'missing': [],
              'files': [], 'location': location}
    if not parts.get('city') and not parts.get('county'):
        return result
    matched = []
    for path, document in _documents(directory):
        score = _score(document.get('region') or {}, parts)
        if score:
            matched.append((score, path.name, document))
    if not matched:
        result['status'] = 'no_catalog'
        return result
    matched.sort(key=lambda row: (row[0], row[1]))
    units, order = {}, []

    def add(raw_units, *, source, default_date, enterprise_specific):
        for raw in raw_units or []:
            name = str(raw.get('name') or '').strip()
            if not name or len(name) > 80:
                continue
            phone = str(raw.get('phone') or '').strip()
            if phone and not _PHONE.fullmatch(phone):
                phone = ''  # Unparseable number is a gap, not a silently trusted value.
            if phone and not _source_backed(phone, raw):
                # A number copied from an existing plan or sample has no
                # admissible provenance; keep the unit but treat the number as
                # a gap until a public source or enterprise material backs it.
                phone = ''
            if name not in units:
                order.append(name)
            units[name] = {
                'name': name,
                'phone': phone,
                'category': str(raw.get('category') or '属地应急力量').strip(),
                'purpose': str(raw.get('purpose') or '公开联系电话').strip(),
                'priority': 'core' if str(raw.get('priority') or '').lower() == 'core' else 'optional',
                'source_url': str(raw.get('source_url') or '').strip(),
                'verified_at': str(raw.get('verified_at') or default_date).strip(),
                'source': source,
                'enterprise_specific': enterprise_specific,
            }

    for _, filename, document in matched:
        source = str(document.get('source') or filename).strip()
        default_date = str(document.get('verified_at') or '').strip()
        result['files'].append(filename)
        add(document.get('units'), source=source, default_date=default_date,
            enterprise_specific=False)
        if enterprise_name:
            add((document.get('enterprises') or {}).get(enterprise_name),
                source=source, default_date=default_date, enterprise_specific=True)
    result['units'] = [units[name] for name in order]
    result['missing'] = [unit['name'] for unit in result['units'] if not unit['phone']]
    result['status'] = 'available'
    return result


def roster_requirement_ids(requirements) -> dict:
    """Stage-8 list-level requirements that the catalog roster fills."""
    ids = {}
    for req in requirements:
        if (req.get('kind') != 'enterprise_fact'
                or req.get('object_type') != 'external_contacts'
                or req.get('applicability') != 'applicable'):
            continue
        if (req.get('scope') or {}).get('quantity_scope') != 'roster':
            continue
        property_key = req.get('property_key')
        if property_key in {'name', 'phone'}:
            ids.setdefault(property_key, []).append(req['id'])
    return ids


def _evidence(unit: dict) -> dict:
    digest = sha256(json.dumps(
        [unit['name'], unit['phone'], unit['source']], ensure_ascii=False).encode()).hexdigest()[:16]
    evidence = {
        'evidence_id': f'CAT-{digest}',
        'block_id': f'CAT-{digest}',
        'quote': f"{unit['name']}，{unit['purpose']}：{unit['phone'] or '待核实'}。",
        'filename': f"属地应急联络清单（来源：{unit['source']}；核验日期：{unit['verified_at'] or '待核实'}）",
        'organization': unit['name'],
        'phone_purpose': unit['purpose'],
        'source_kind': 'local_catalog',
        'retrieved_at': unit['verified_at'],
        'category': unit['category'],
        'review_status': 'pending',
    }
    if unit.get('source_url'):
        evidence['filename'] += f"：{unit['source_url']}"
        evidence['url'] = unit['source_url']
    return evidence


def supplement_catalog_contacts(requirements, pack, *, output_dir, directory=None) -> dict:
    """Inject the region catalog as review-pending facts for the roster table."""
    output_dir = Path(output_dir)
    result = {'schema_version': SCHEMA_VERSION, 'status': 'not_needed', 'location': None,
              'files': [], 'units': [], 'missing': [], 'facts': [], 'evidence': [],
              'calls': [], 'can_finalize': False}

    def save():
        atomic_json(output_dir / ARTIFACT, result)
        return result

    location = location_from_pack(pack, output_dir)
    result['location'] = location
    if not location:
        result['status'] = 'location_unavailable'
        return save()
    if not pack.get('enterprise_id'):
        result['status'] = 'enterprise_unavailable'
        return save()
    loaded = load_catalog_units(location, directory=directory,
                                enterprise_name=pack.get('enterprise_name'))
    result.update(status=loaded['status'], files=loaded['files'],
                  units=loaded['units'], missing=loaded['missing'])
    if not loaded['units']:
        return save()
    requirement_ids = roster_requirement_ids(requirements)
    if not requirement_ids.get('name') or not requirement_ids.get('phone'):
        result['status'] = 'roster_requirement_missing'
        return save()
    for unit in loaded['units']:
        evidence = _evidence(unit)
        result['evidence'].append(evidence)
        for property_key, value in (('name', unit['name']), ('phone', unit['phone'])):
            if not value:
                continue
            digest = evidence['evidence_id'][4:]
            result['facts'].append(OverlayFact(
                fact_id=f'DF-CAT-{digest}-{property_key[:2]}',
                requirement_ids=requirement_ids[property_key],
                enterprise_id=pack['enterprise_id'],
                object_key=unit['name'],
                property_key=property_key,
                field_path=f'external_contacts.{property_key}',
                raw=value, value=value, unit=None,
                as_of=unit['verified_at'] or None, site_id=None,
                quantity_scope='roster', implementation_status='reported',
                evidence_ids=[evidence['evidence_id']], review_status='pending',
            ).model_dump(mode='json'))
    result['status'] = 'catalog_loaded' if result['facts'] else 'not_needed'
    result['calls'].append({'purpose': 'catalog_contacts',
                            'outcome': 'loaded' if result['facts'] else 'empty',
                            'units': len(loaded['units']), 'facts': len(result['facts']),
                            'missing': len(result['missing'])})
    return save()
