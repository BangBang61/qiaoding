"""Normalize extracted Unicode before strict models, hashing and persistence."""
from __future__ import annotations

import json
import re

from pydantic import BaseModel

_SURROGATE = re.compile(r'[\ud800-\udfff]')


def clean_text(text: str, issues: list, *, location: dict, block_id: str = '') -> str:
    """Replace invalid scalar values one-for-one; offsets are zero-based code points.

    Valid astral characters are single Python code points and remain untouched.
    Keep the first 50 offsets per field plus the full count to bound diagnostics.
    """
    matches = list(_SURROGATE.finditer(text))
    if not matches:
        return text
    from .schemas import Issue

    details = {
        **location, 'count': len(matches),
        'offsets': [m.start() for m in matches[:50]],
        'codepoints': [f'U+{ord(m.group()):04X}' for m in matches[:50]],
        'offset_unit': 'zero_based_python_code_point',
        'positions_truncated': len(matches) > 50,
    }
    # A filename or OCR metadata value can itself contain invalid characters.
    diagnostic = _SURROGATE.sub('\ufffd', json.dumps(details, ensure_ascii=False))
    issues.append(Issue(
        code='invalid_unicode_replaced', block_ids=[block_id] if block_id else [],
        message='非法 Unicode 字符已替换为 �，请核对原件：' + diagnostic,
        affects_completeness=True,
    ))
    return _SURROGATE.sub('\ufffd', text)


def normalize_report(report):
    """Cover native text, tables, headings, OCR metadata and cached reports alike.

    Run at the ParsedReport boundary, before enterprise identification/extraction.
    Existing parse issues are retained, and repeat validation is idempotent.
    """
    findings = []

    def visit(value, path, location, block_id=''):
        if isinstance(value, str):
            return clean_text(value, findings, location={**location, 'field': path},
                              block_id=block_id)
        if isinstance(value, BaseModel):
            if hasattr(value, 'block_id'):
                block_id = value.block_id
                location = {**location, 'block_id': block_id,
                            'position': getattr(value, 'position', {})}
            if hasattr(value, 'cell_id'):
                location = {**location, 'cell_id': value.cell_id}
            if hasattr(value, 'section_id'):
                location = {**location, 'section_id': value.section_id}
            for name in type(value).model_fields:
                current = getattr(value, name)
                setattr(value, name, visit(current, f'{path}.{name}' if path else name,
                                           location, block_id))
            return value
        if isinstance(value, list):
            return [visit(item, f'{path}[{i}]', location, block_id)
                    for i, item in enumerate(value)]
        if isinstance(value, dict):
            return {key: visit(item, f'{path}.{key}', location, block_id)
                    for key, item in value.items()}
        return value

    visit(report, '', {'filename': report.filename, 'document_id': report.document_id})
    report.issues.extend(findings)
    return report
