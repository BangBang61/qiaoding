"""把属地应急联络清单组装成可直接插入的复用表目录条目。

与 ``receptor_table`` 相同的复用口径：

- 上传资料中已有 verbatim 的联络表时，跳过程序生成；
- 否则把预案 8.1 / 风险评估 3.7 共用的联络清单冻结成一张 ``origin=generated``
  的复用表，两个报告只输出表题和占位，导出时插入同一张表；
- 生成的表只采用清单中的单位名称和联系方式，不改写号码、不补造单位；
- 属地清单之外固定补齐 110/119/120，按号码去重；即使属地清单为空也保证有 110/119/120 三行兜底。
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from app.reuse.contracts import normalize_title
from app.storage import atomic_json

TITLE = '当地突发环境事件应急救援力量联系方式一览表'
HEADER = ['序号', '单位名称', '联系方式']
COL_WIDTHS = [1.2, 8.0, 5.0]
ITEM_ID = 'tbl-generated-contact'
_MAX_NAME = 80
_DEFAULT_MAX_UNITS = 50

# Internal staff rosters are a different table (预案表8.1-1) and must not be
# mistaken for the external rescue-force roster.
_INTERNAL_HINTS = ('内部', '公司应急', '应急人员', '领导小组', '指挥部成员', '员工')
_CONTACT_HINTS = ('应急救援力量', '应急队伍', '外部应急', '应急联系', '应急联络',
                  '外部联络', '通讯录')
# 通用报警电话不依赖属地清单或政府网页；按号码去重后补在表首。
UNIVERSAL_CONTACTS = (
    {'name': '公安报警', 'phone': '110'},
    {'name': '消防救援', 'phone': '119'},
    {'name': '医疗急救', 'phone': '120'},
)
_PHONE_SPLIT_RE = re.compile(r'[/、,，;；\s]+')


def is_contact_title(value: str) -> bool:
    """Return whether a table caption names the external rescue-force roster."""
    text = normalize_title(value)
    if not text or any(hint in text for hint in _INTERNAL_HINTS):
        return False
    if '通讯录' in text:
        return '应急' in text or '外部' in text
    if '联系' not in text and '联络' not in text:
        return False
    return any(hint in text for hint in _CONTACT_HINTS) or '外部' in text or '救援' in text


def has_reusable_contact(catalog: dict | None, min_confidence: str = 'medium') -> bool:
    """上传资料中存在可复用的 verbatim 联络表时，跳过程序生成。"""
    if not isinstance(catalog, dict):
        return False
    order = {'high': 3, 'medium': 2, 'low': 1}
    minimum = order.get(min_confidence, 2)
    for item in catalog.get('items') or []:
        if not isinstance(item, dict):
            continue
        if item.get('item_type') != 'table' or item.get('decision') != 'verbatim':
            continue
        if item.get('origin') == 'generated' or item.get('review_status') == 'rejected':
            continue
        if order.get(item.get('confidence'), 0) < minimum:
            continue
        if is_contact_title(f"{item.get('title') or ''}|{item.get('caption') or ''}"):
            return True
    return False


def _clean_phone(value) -> str:
    return str(value or '').strip()


def _ordered_units(roster) -> list[dict]:
    """Keep one row per unit, core first, then the remaining list order."""
    seen: set[str] = set()
    core, rest = [], []
    for unit in roster or []:
        if not isinstance(unit, dict):
            continue
        name = str(unit.get('name') or '').strip()
        if not name or len(name) > _MAX_NAME or name in seen:
            continue
        seen.add(name)
        row = {
            'name': name,
            'phone': _clean_phone(unit.get('phone')),
            'priority': str(unit.get('priority') or 'optional'),
        }
        (core if row['priority'] == 'core' else rest).append(row)
    try:
        limit = max(1, min(200, int(os.getenv('CONTACT_TABLE_MAX_UNITS', _DEFAULT_MAX_UNITS))))
    except (TypeError, ValueError):
        limit = _DEFAULT_MAX_UNITS
    return (core + rest)[:limit]


def _with_universal(units: list[dict]) -> list[dict]:
    """Prepend 110/119/120 unless the same name or number is already present."""
    names = {unit['name'] for unit in units}
    numbers = set()
    for unit in units:
        numbers.update(part for part in _PHONE_SPLIT_RE.split(unit.get('phone') or '')
                       if part)
    extra = [{**contact, 'priority': 'core'} for contact in UNIVERSAL_CONTACTS
             if contact['name'] not in names and contact['phone'] not in numbers]
    return extra + units


def _cell(text, column: int) -> dict:
    return {'text': str(text), 'grid_column': column, 'colspan': 1}


def _table_rows(units: list[dict]) -> list[dict]:
    rows = [{'cells': [_cell(text, index) for index, text in enumerate(HEADER)]}]
    for index, unit in enumerate(units, start=1):
        rows.append({'cells': [
            _cell(index, 0), _cell(unit['name'], 1), _cell(unit['phone'], 2)]})
    return rows


def build_contact_item(roster, contact_stages) -> dict | None:
    """Build the frozen reuse-table item from roster units.

    Universal alarm numbers (110/119/120) are always present even when no
    local unit was discovered, so the contact table never becomes an empty
    table. A source verbatim table still wins and is never rewritten by this
    function.
    """
    units = _with_universal(_ordered_units(roster))
    rows = _table_rows(units)
    return {
        'item_id': ITEM_ID,
        'item_type': 'table',
        'title': TITLE,
        'caption': TITLE,
        'caption_number': '',
        'header': list(HEADER),
        'rows': len(rows),  # 含表头行，与解析来源的表格计数一致
        'cols': len(HEADER),
        'table': {'cols': len(HEADER), 'rows': rows},
        'col_widths_cm': list(COL_WIDTHS),
        'decision': 'verbatim',
        'confidence': 'medium',
        'review_status': 'pending',
        'origin': 'generated',
        'filename': '属地应急联络清单及政府官网公开信息（自动生成，待核实）',
        'as_of': date.today().isoformat(),
        'candidate_stages': list(contact_stages),
        'required_in': list(contact_stages),
        'risks': ['自动生成表；公开来源，电话待核实；不得表述为已建立协作或24小时值守'],
    }


def add_generated_contact_table(catalog: dict, overlay: dict, contact_stages,
                                *, min_confidence: str = 'medium',
                                output_dir: str | Path | None = None) -> bool:
    """Add or refresh the generated contact table in a reuse catalog.

    A verbatim source table always wins: when the uploaded materials already
    contain the roster, this returns False and the source table is reused.
    """
    if not contact_stages or has_reusable_contact(catalog, min_confidence):
        return False
    item = build_contact_item((overlay or {}).get('contact_roster') or [], contact_stages)
    if item is None:
        return False
    items = catalog.setdefault('items', [])
    items[:] = [existing for existing in items
                if not (isinstance(existing, dict)
                        and existing.get('item_id') == ITEM_ID)]
    items.append(item)
    if output_dir is not None:
        try:
            atomic_json(Path(output_dir) / 'contact-generated-item.json', item)
        except OSError:
            pass
    return True


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _merge_units(roster: list[dict], by_name: dict[str, dict], units) -> None:
    fields = ('phone', 'category', 'purpose', 'priority', 'source_url',
              'verified_at', 'source', 'enterprise_specific')
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        name = str(unit.get('name') or '').strip()
        if not name or len(name) > _MAX_NAME:
            continue
        entry = by_name.get(name)
        if entry is None:
            entry = {'name': name, 'phone': '', 'category': '属地应急力量',
                     'purpose': '公开联系电话', 'priority': 'optional',
                     'enterprise_specific': False}
            by_name[name] = entry
            roster.append(entry)
        for key in fields:
            value = unit.get(key)
            if value in (None, ''):
                continue
            if key == 'priority':
                if value == 'core':
                    entry['priority'] = 'core'
            elif not entry.get(key):
                entry[key] = value


def roster_from_artifacts(root: str | Path) -> list[dict]:
    """Rebuild ``contact_roster`` from a source run's copied contact artifacts.

    Snapshot reuse copies the artifacts but frozen-facts may predate the
    ``contact_roster`` field; this keeps an existing roster available without a
    new catalog or web lookup.
    """
    root = Path(root)
    roster: list[dict] = []
    by_name: dict[str, dict] = {}
    for name in ('external-contact-catalog.json', 'external-contact-discovery.json'):
        _merge_units(roster, by_name, _read_json(root / name).get('units'))
    lookup_units: dict[str, dict] = {}
    for fact in _read_json(root / 'external-contact-lookup.json').get('facts') or []:
        if not isinstance(fact, dict):
            continue
        name = str(fact.get('object_key') or '').strip()
        key = fact.get('property_key')
        if not name or key not in {'name', 'phone'}:
            continue
        unit = lookup_units.setdefault(name, {'name': name})
        if fact.get('value') not in (None, ''):
            unit[key] = fact['value']
    if lookup_units:
        for unit in lookup_units.values():
            unit.setdefault('category', '政府官网补查')
            unit.setdefault('priority', 'optional')
        _merge_units(roster, by_name, lookup_units.values())
    return roster
