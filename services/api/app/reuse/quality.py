"""Structural checks for frozen reusable tables.

The checks look only at table shape (grid, rows, cell text length). They do not
special-case a company, document or table title, so the same guard applies to
every extraction task.

Two source-document failures are recognised:

* a page border detected as a one-row table whose left cell is empty and whose
  right cell contains the whole page's prose;
* a four-column table collapsed into two columns by OCR, leaving rows whose
  cells are all single characters (e.g. 污 | 环, 染 | 境).
"""
from __future__ import annotations

import re

_CAPTION_RE = re.compile(r"表\s*\d+(?:[.\-]\d+)+")
_LABEL_SPLIT_RE = re.compile(r"\s{2,}|\|")


def _rows(item: dict) -> list[dict]:
    return (item.get("table") or {}).get("rows") or []


def _cell_text(cell: dict | None) -> str:
    return str((cell or {}).get("text") or "").strip()


def _cells(rows: list[dict]) -> list[str]:
    return [_cell_text(cell) for row in rows for cell in row.get("cells") or []]


def _single_char_rows(rows: list[dict]) -> int:
    """Count rows whose every non-empty cell is exactly one character."""
    count = 0
    for row in rows:
        values = [_cell_text(cell) for cell in row.get("cells") or []]
        values = [value for value in values if value]
        if values and all(len(value) == 1 for value in values):
            count += 1
    return count


def _header_labels(rows: list[dict]) -> int:
    """Count logical header labels, including labels squeezed into one cell."""
    if not rows:
        return 0
    labels = 0
    for cell in rows[0].get("cells") or []:
        labels += len([part for part in _LABEL_SPLIT_RE.split(_cell_text(cell)) if part.strip()])
    return labels


def malformed_table_reason(item: dict) -> str | None:
    """Return a stable reason code when a frozen table must not be reused."""
    rows = _rows(item)
    if not rows:
        return None
    cols = int(item.get("cols") or 0)
    cells = _cells(rows)
    max_len = max((len(value) for value in cells), default=0)

    # Page frame: one row, empty left cell, whole page's prose in the right cell.
    if len(rows) == 1 and cols == 2:
        first = [_cell_text(cell) for cell in rows[0].get("cells") or []]
        if len(first) >= 2 and not first[0] and len(first[1]) > 500:
            return "empty_left_page_frame"

    # Column collapse: a wider header compressed into one or two grid columns.
    # Requiring both single-character rows and a header/column mismatch keeps
    # legitimate narrow tables (e.g. 是/否 columns) untouched.
    if cols <= 2 and len(rows) >= 5:
        if _single_char_rows(rows) >= 2 and _header_labels(rows) > cols:
            return "collapsed_columns"

    if max_len > 3000:
        return "huge_cell_text"

    if len(set(_CAPTION_RE.findall(" ".join(cells)))) >= 5 and max_len > 1000:
        return "multiple_table_captions"

    return None
