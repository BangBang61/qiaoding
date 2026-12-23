"""Fixed table blocks: replace explicit tokens with authored Word tables.

A table entry declares a complete grid (including colspan / vertical merges and
optional diagonal borders) plus its caption token.  The writer model outputs the
caption and a standalone token; export replaces the token paragraph with the
fixed table built by ``reuse.insert.table_xml`` so structure and default data
do not depend on model formatting.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

from docx.oxml import parse_xml

from app.reuse.insert import _load_document, table_xml

_REGISTRY = Path(__file__).resolve().parent / 'fixed-tables-v1.json'
_TOKEN_RE = re.compile(r'^【固定表[：:]\s*(?P<id>[^】]+?)\s*】$')


class FixedTableError(ValueError):
    """A fixed-table token is unknown, malformed, or left unresolved."""


def load_registry(path: str | Path | None = None) -> dict[str, dict]:
    source = Path(path) if path else _REGISTRY
    data = json.loads(source.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('tables'), list):
        raise ValueError('fixed table registry requires a tables list')
    tables: dict[str, dict] = {}
    for entry in data['tables']:
        if not isinstance(entry, dict):
            raise ValueError('fixed table entry must be an object')
        for field in ('id', 'document_type', 'token', 'title'):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f'fixed table entry requires {field}')
        if entry['id'] in tables:
            raise ValueError(f"duplicate fixed table id: {entry['id']}")
        if not entry['token'].strip().startswith('【固定表') or not entry['token'].strip().endswith('】'):
            raise ValueError(f"invalid fixed table token: {entry['id']}")
        rows = ((entry.get('table') or {}).get('rows') or [])
        cols = entry.get('cols')
        if not isinstance(cols, int) or cols < 1 or not rows:
            raise ValueError(f"invalid fixed table grid: {entry['id']}")
        tables[entry['id']] = entry
    return tables


def fixed_table_specs(document_type: str | None) -> dict[str, dict]:
    if not document_type:
        return {}
    return {key: item for key, item in load_registry().items()
            if item['document_type'] == document_type}


def find_tokens(text: str) -> list[str]:
    """Return fixed-table ids referenced by standalone token lines."""
    found = []
    for line in str(text or '').splitlines():
        match = _TOKEN_RE.match(line.strip())
        if match:
            found.append(match.group('id').strip())
    return found


def insert_fixed_tables(docx_input, document_type: str | None, *,
                        output: str | Path | None = None) -> tuple[bytes, dict]:
    """Replace each standalone fixed-table token paragraph with its Word table."""
    specs = fixed_table_specs(document_type)
    by_token = {item['token'].strip(): key for key, item in specs.items()}
    document = _load_document(docx_input)
    inserted = []
    for paragraph in list(document.paragraphs):
        text = paragraph.text.strip()
        if '【固定表' not in text:
            continue
        match = _TOKEN_RE.match(text)
        if match is None:
            raise FixedTableError(f'固定表占位语法错误：{text[:60]}')
        ident = match.group('id').strip()
        # Allow the token text itself (e.g. 编制说明表4) as alias for its id.
        key = ident if ident in specs else by_token.get(text)
        if key is None:
            raise FixedTableError(f'未知固定表：{ident}')
        item = specs[key]
        paragraph._p.addnext(parse_xml(table_xml(item)))
        parent = paragraph._p.getparent()
        if parent is not None:
            parent.remove(paragraph._p)
        inserted.append({'id': key, 'token': text})

    # Backward compatibility: older runs contain a model-written Markdown table
    # under the fixed table's caption instead of the token. Replace that table
    # with the authored grid so re-exporting old runs gets the fixed structure.
    from docx.oxml.ns import qn
    inserted_ids = {item['id'] for item in inserted}
    for key, item in specs.items():
        if key in inserted_ids:
            continue
        title = item.get('title', '')
        if not title:
            continue
        for paragraph in list(document.paragraphs):
            text = paragraph.text.strip()
            if not (title in text and '表' in text and '。' not in text and len(text) <= 120):
                continue
            sibling = paragraph._p.getnext()
            while (sibling is not None and sibling.tag == qn('w:p')
                   and not ''.join(sibling.itertext()).strip()):
                sibling = sibling.getnext()
            if sibling is None or sibling.tag != qn('w:tbl'):
                continue
            sibling.addnext(parse_xml(table_xml(item)))
            sibling.getparent().remove(sibling)
            inserted.append({'id': key, 'token': '(caption)', 'caption': text})
            inserted_ids.add(key)
            break

    if '【固定表' in '\n'.join(p.text for p in document.paragraphs):
        raise FixedTableError('固定表占位未解析或不在独立段落')
    stream = io.BytesIO()
    document.save(stream)
    data = stream.getvalue()
    if output is not None:
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return data, {'version': 1, 'inserted': inserted}


__all__ = [
    'FixedTableError', 'load_registry', 'fixed_table_specs', 'find_tokens',
    'insert_fixed_tables',
]
