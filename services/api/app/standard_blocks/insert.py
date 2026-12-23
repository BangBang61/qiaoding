"""Insert validated standard grids using the existing report table style."""
from __future__ import annotations

import io
from copy import deepcopy
from pathlib import Path

from docx.oxml import parse_xml

from app.reuse.insert import _load_document, table_xml
from .parser import StandardBlockError, TOKEN_RE, ensure_m_matches, ensure_pending_m
from .registry import load_registry


def _document_text(document) -> str:
    # XML text traversal includes nested tables, headers and footers; token
    # leakage there must block delivery even though insertions are body-only.
    values = [''.join(document.element.itertext())]
    for part in document.part.package.parts:
        if str(part.partname).startswith(('/word/header', '/word/footer')):
            values.append(''.join(part.element.itertext()))
    return '\n'.join(values)


def _fill_columns(block: dict) -> dict[int, str]:
    """Map enterprise column index -> column name from the header row."""
    headers = (block['table']['rows'] or [])[:block.get('header_rows', 1)]
    names = {cell.get('text'): cell.get('grid_column')
             for row in headers for cell in row.get('cells', [])}
    return {names[name]: name for name in block.get('fill_columns', []) if name in names}


def _unfilled(block: dict, blank: bool) -> tuple[dict, bool]:
    item = deepcopy(block)
    columns = _fill_columns(item)
    for row in item['table']['rows'][item.get('header_rows', 1):]:
        for cell in row.get('cells', []):
            if cell['grid_column'] in columns and cell.get('vertical_merge') != 'continue':
                cell['text'] = '' if blank else '未评价'
    return item, bool(columns) and not blank


def _apply_fill(block: dict, values: dict | None, blank: bool) -> tuple[dict, bool]:
    """Write ledger-derived enterprise values, or keep the blocked state."""
    if blank or not values or values.get('blocked'):
        return _unfilled(block, blank)
    columns = _fill_columns(block)
    rows = values.get('rows') or {}
    if not columns or not rows:
        return _unfilled(block, blank)
    item = deepcopy(block)
    for index, cells in rows.items():
        if not isinstance(index, int) or not 0 <= index < len(item['table']['rows']):
            return _unfilled(block, blank)
        for cell in item['table']['rows'][index].get('cells', []):
            name = columns.get(cell['grid_column'])
            if name is not None and cell.get('vertical_merge') != 'continue':
                cell['text'] = str(cells.get(name) or '')
    return item, False


def _claim_text(document) -> str:
    """Read displayed Word text and native equations without losing run order."""
    w = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    m = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
    roots = [document.element]
    roots.extend(part.element for part in document.part.package.parts
                 if str(part.partname).startswith(('/word/header', '/word/footer')))
    return '\n'.join(''.join(node.text or '' for node in paragraph.iter()
                              if node.tag in {w + 't', m + 't'})
                     for root in roots for paragraph in root.iter(w + 'p'))


def insert_standard_tables(docx_input, output: str | Path | None = None, *,
                           preview_blank: bool = False,
                           fill: dict | None = None,
                           expected_m: dict | None = None) -> tuple[bytes, dict]:
    """Replace every standard table token or fail before writing an artifact.

    ``fill`` carries ledger-derived enterprise cells (see ``fill.py``).  Blocks
    without a complete fill keep ``未评价`` and are reported as blocked; only a
    fully filled export may carry a numeric M, which must match ``expected_m``.
    """
    document = _load_document(docx_input)
    report = {'version': 1, 'inserted': [], 'blocked': [], 'filled': [],
              'preview_blank': preview_blank}
    text = _document_text(document)
    if '【标准表' in text:
        blocks = load_registry()
        pending = []
        seen = set()
        unfilled_scores = False
        for paragraph in document.paragraphs:
            if '【标准表' not in paragraph.text:
                continue
            match = TOKEN_RE.fullmatch(paragraph.text.strip())
            if match is None or match['reference']:
                raise StandardBlockError('标准表引用未解析或占位不独占段落')
            ident = match['id'].strip()
            item = blocks.get(ident)
            if not item or item['kind'] != 'table':
                raise StandardBlockError(f'未展开或未知标准块：{ident}')
            slot = item['slot']
            if slot in seen:
                raise StandardBlockError(f'标准表重复主表：{ident}')
            seen.add(slot)
            item, blocked = _apply_fill(item, (fill or {}).get(ident), preview_blank)
            if item.get('fill_columns'):
                unfilled_scores |= blocked or preview_blank
            pending.append((paragraph, ident, blocked, parse_xml(table_xml(item))))
        if unfilled_scores:
            ensure_pending_m(_claim_text(document))
        else:
            ensure_m_matches(_claim_text(document), expected_m)
        # Ensure unsupported locations cannot leak tokens. Work on a loaded
        # document only; output is persisted after every check succeeds.
        for paragraph, ident, blocked, table in pending:
            paragraph._p.addnext(table)
            paragraph._p.getparent().remove(paragraph._p)
            report['inserted'].append({'block_id': ident, 'blocked': blocked})
            if blocked:
                report['blocked'].append(ident)
            elif blocks[ident].get('fill_columns'):
                report['filled'].append(ident)
        if '【标准表' in _document_text(document):
            raise StandardBlockError('标准表占位出现在表格/页眉页脚等不支持的位置')
    if '【标准表' not in text and isinstance(docx_input, (bytes, bytearray)):
        data = bytes(docx_input)
    elif '【标准表' not in text and isinstance(docx_input, (str, Path)):
        data = Path(docx_input).read_bytes()
    else:
        stream = io.BytesIO()
        document.save(stream)
        data = stream.getvalue()
    if output is not None:
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return data, report
