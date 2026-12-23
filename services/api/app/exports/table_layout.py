"""Unified table geometry shared by every table builder.

Native Markdown tables, reused source tables and onsite cards all go through
:func:`table_widths`.  The rules are the same everywhere:

* content width is always :data:`TOTAL_TW` twips;
* 8+ column tables use 9pt (18 half-points), narrower tables 10.5pt (21);
* every column has a floor of :data:`MIN_COL_TW`, and a column holding an
  unbreakable token (number, code, ``0.00008``, ``900-214-08``) is widened to
  the token width plus both cell margins so it never splits mid-token;
* borders and cell margins are emitted from :func:`table_properties_xml`.

The module also exposes :func:`table_geometry_issues`, a cheap post-render
check used to catch tokens that would still not fit their column.
"""
from __future__ import annotations

import re
import unicodedata
from xml.etree import ElementTree as ET

TOTAL_TW = 9000
# A single long-text column is capped at 60% of the usable width; the remaining
# width goes to shorter columns so their text fits in fewer lines.
CAP_RATIO = 0.60
# Left/right cell margin (twips) used by every builder.
CELL_MARGIN_TW = 85
CELL_MARGIN_PAIR_TW = CELL_MARGIN_TW * 2
# Breathing room added to a token's exact width.
TOKEN_PAD_TW = 20
# 1.15 cm: the old short-column minimum, kept so no column is crushed.
MIN_COL_TW = 652
# A pathological token must not eat the whole page; it wraps beyond this.
MAX_FLOOR_TW = 3000
SHORT_HINTS = (
    "序号", "序列", "编号", "数量", "单位", "电话", "日期", "时限",
    "优先级", "分期", "方位", "属性", "规模", "距离", "状态", "比例",
    "投资", "金额",
)
# Numbers, codes and other ASCII tokens Word must not break mid-way.
_TOKEN_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z./%+\-~_#]*$")
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def is_wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def display_width(text: str) -> int:
    return sum(2 if is_wide(ch) else 1 for ch in str(text or ""))


def text_width_cm(text: str) -> float:
    return sum(0.37 if is_wide(ch) else 0.185 for ch in str(text or ""))


def cm_to_tw(value: float) -> int:
    return int(round(float(value) / 2.54 * 1440))


def font_half_points(columns: int) -> int:
    """9pt for wide tables, 10.5pt otherwise (same rule for every builder)."""
    return 18 if columns >= 8 else 21


def normalize_rows(rows: list[list[str]]) -> list[list[str]]:
    width = max((len(row) for row in rows), default=0)
    return [list(row) + [""] * (width - len(row)) for row in rows]


def measure(rows: list[list[str]]):
    rows = normalize_rows(rows)
    columns = len(rows[0]) if rows else 0
    header = rows[0] if rows else []
    max_chars = [0] * columns
    max_dw = [0] * columns
    max_cm = [0.0] * columns
    for row in rows:
        for index, value in enumerate(row):
            text = str(value or "")
            max_chars[index] = max(max_chars[index], len(text))
            max_dw[index] = max(max_dw[index], display_width(text))
            max_cm[index] = max(max_cm[index], text_width_cm(text))
    return header, max_chars, max_dw, max_cm


def is_short(header: str, max_chars: int, max_dw: int) -> bool:
    title = re.sub(r"\s+", "", str(header or ""))
    hinted = any(word in title for word in SHORT_HINTS)
    # Judge by display width (CJK = 2), not raw character count: a column of
    # ten Chinese characters like "应急预案评审、发布和更新" is not narrow.
    return (hinted and max_dw <= 24) or max_dw <= 14


def _exact(widths_tw: list[int], total: int) -> list[int]:
    widths_tw = [max(60, int(value)) for value in widths_tw]
    widths_tw[max(range(len(widths_tw)), key=lambda i: widths_tw[i])] += total - sum(widths_tw)
    return widths_tw


def _scale(widths_tw: list[int], total: int) -> list[int]:
    scale = total / max(1, sum(widths_tw))
    return _exact([max(60, int(round(value * scale))) for value in widths_tw], total)


def token_width_tw(text: str, font_val: int) -> int:
    """Natural width of a single unbreakable token, or 0 when it may wrap."""
    widest = 0
    for line in str(text or "").split("\n"):
        line = line.strip()
        if line and _TOKEN_RE.fullmatch(line):
            # Half-points -> twips: one em is font_val*10 twips, ASCII is half.
            widest = max(widest, len(line) * font_val * 5)
    return widest


def token_floors_tw(rows: list[list[str]], font_val: int) -> list[int]:
    """Per-column floor that keeps tokens (numbers/codes) on one line."""
    rows = normalize_rows(rows)
    columns = len(rows[0]) if rows else 0
    floors = [0] * columns
    for row in rows:
        for index, value in enumerate(row):
            width = token_width_tw(value, font_val)
            if width:
                floors[index] = max(floors[index], width + CELL_MARGIN_PAIR_TW + TOKEN_PAD_TW)
    return [min(MAX_FLOOR_TW, floor) for floor in floors]


def _content_base(rows: list[list[str]], total: int, font_val: int) -> list[int]:
    rows = normalize_rows(rows)
    columns = len(rows[0]) if rows else 0
    if not columns:
        return []
    header, max_chars, max_dw, max_cm = measure(rows)
    # ``text_width_cm`` is calibrated at 10.5pt; scale it for 9pt wide tables.
    ratio = font_val / 21
    max_cm = [value * ratio for value in max_cm]
    total_cm = total / 1440 * 2.54
    short = [is_short(header[index], max_chars[index], max_dw[index])
             for index in range(columns)]
    minimum = MIN_COL_TW / 1440 * 2.54
    if minimum * columns > total_cm:
        return _scale([1] * columns, total)

    pad_cm = CELL_MARGIN_PAIR_TW / 1440 * 2.54
    cap_cm = total_cm * CAP_RATIO
    # Natural need of each column: longest cell text + cell padding, capped so
    # a very long prose column cannot squeeze the remaining columns to specks.
    needs = [max(minimum, min(value + pad_cm, cap_cm)) for value in max_cm]
    if sum(needs) <= total_cm:
        # Everyone gets its natural width; spare space goes to prose columns.
        spare = total_cm - sum(needs)
        flexible = [index for index in range(columns) if not short[index]]
        if not flexible:
            flexible = list(range(columns))
        weight = sum(needs[index] for index in flexible) or 1.0
        widths = [needs[index] + (spare * needs[index] / weight
                                  if index in flexible else 0.0)
                  for index in range(columns)]
    else:
        # Keep short columns at their natural need and share the rest among
        # long columns in proportion to how much room they still want.
        fixed = sum(needs[index] for index in range(columns) if short[index])
        long_columns = [index for index in range(columns) if not short[index]]
        if not long_columns:
            return _scale([cm_to_tw(value) for value in needs], total)
        available = total_cm - fixed
        floor_long = minimum * len(long_columns)
        if available <= floor_long:
            return _scale([cm_to_tw(value) for value in needs], total)
        wants = {index: max(0.0, needs[index] - minimum) for index in long_columns}
        total_want = sum(wants.values())
        widths = [0.0] * columns
        for index in range(columns):
            if short[index]:
                widths[index] = needs[index]
        for index in long_columns:
            share = (wants[index] / total_want if total_want
                     else 1 / len(long_columns))
            widths[index] = minimum + (available - floor_long) * share
    return _exact([cm_to_tw(value) for value in widths], total)


def _apply_floors(base: list[int], floors: list[int], total: int) -> list[int]:
    """Lift columns to their token floor, taking width from columns with slack."""
    safe = [max(60, int(value)) for value in base]
    floors = [max(MIN_COL_TW, int(value)) for value in floors]
    if sum(floors) >= total:
        return _scale(floors, total)
    widths = [max(value, floor) for value, floor in zip(safe, floors)]
    excess = sum(widths) - total
    slack = [max(0, value - floor) for value, floor in zip(widths, floors)]
    total_slack = sum(slack)
    if excess > 0 and total_slack > 0:
        take = min(excess, total_slack)
        widths = [value - take * room / total_slack
                  for value, room in zip(widths, slack)]
    return _exact([int(round(value)) for value in widths], total)


def table_widths(rows: list[list[str]], *, source_tw: list[int] | None = None,
                 explicit_cm: list[float] | None = None,
                 total: int = TOTAL_TW, font_val: int | None = None) -> list[int]:
    """Single width entry point for every table producer.

    ``explicit_cm`` (reused tables with authored widths) and ``source_tw``
    (source ``tblGrid``) keep their proportions; otherwise columns are sized
    from content.  All paths end at ``total`` and honour token floors.
    """
    rows = normalize_rows(rows)
    columns = len(rows[0]) if rows else 0
    if not columns:
        return []
    font_val = font_val or font_half_points(columns)
    floors = token_floors_tw(rows, font_val)
    if isinstance(explicit_cm, list) and len(explicit_cm) == columns:
        base = [cm_to_tw(value) for value in explicit_cm]
    elif isinstance(source_tw, list) and len(source_tw) == columns:
        base = [int(value) for value in source_tw]
    else:
        base = _content_base(rows, total, font_val)
    return _apply_floors(_scale(base, total), floors, total)


def allocate_content_tw(rows: list[list[str]], total: int = TOTAL_TW) -> list[int]:
    """Size native Markdown columns from their content."""
    return table_widths(rows, total=total)


def source_width_tw(rows: list[list[str]], source_tw: list[int],
                    total: int = TOTAL_TW) -> list[int]:
    """Keep the source table's column proportions; lift token columns only."""
    return table_widths(rows, source_tw=source_tw, total=total)


def table_properties_xml(widths: list[int], *, justification: str = "center") -> str:
    """Shared ``tblPr``: fixed layout, same borders and cell margins everywhere."""
    return (
        f'<w:tblPr><w:tblW w:type="dxa" w:w="{sum(widths)}"/>'
        f'<w:jc w:val="{justification}"/>'
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '</w:tblBorders><w:tblLayout w:type="fixed"/>'
        '<w:tblCellMar><w:top w:w="20" w:type="dxa"/>'
        f'<w:left w:w="{CELL_MARGIN_TW}" w:type="dxa"/>'
        '<w:bottom w:w="20" w:type="dxa"/>'
        f'<w:right w:w="{CELL_MARGIN_TW}" w:type="dxa"/></w:tblCellMar>'
        '</w:tblPr>'
    )


def table_grid_xml(widths: list[int]) -> str:
    grid = "".join(f'<w:gridCol w:w="{int(width)}"/>' for width in widths)
    return f"<w:tblGrid>{grid}</w:tblGrid>"


def table_geometry_issues(document) -> list[str]:
    """Report cells whose unbreakable token cannot fit the declared column.

    ``document`` may be XML text/bytes or an already-parsed element tree
    (stdlib or lxml).  Used by the final cleanup pass as a regression guard.
    """
    root = document
    if isinstance(document, (str, bytes, bytearray)):
        try:
            root = ET.fromstring(document)
        except ET.ParseError:
            # v8 emits ``<w:tbl>`` fragments that rely on the template root's
            # namespace declaration; give them one for standalone checks.
            text = document.decode("utf-8") if isinstance(document, (bytes, bytearray)) else document
            root = ET.fromstring(f'<root xmlns:w="{_W_NS}">{text}</root>')
    tag = lambda name: f"{{{_W_NS}}}{name}"  # noqa: E731
    issues: list[str] = []
    for table in root.iter(tag("tbl")):
        grid_node = table.find(tag("tblGrid"))
        if grid_node is None:
            continue
        grid = [int(node.get(tag("w")) or 0)
                for node in grid_node.findall(tag("gridCol"))]
        if not grid:
            continue
        for row in table.findall(tag("tr")):
            column = 0
            for cell in row.findall(tag("tc")):
                span_node = cell.find(f'{tag("tcPr")}/{tag("gridSpan")}')
                span = int(span_node.get(tag("val")) or 1) if span_node is not None else 1
                if span == 1 and column < len(grid):
                    text = "".join(node.text or "" for node in cell.iter(tag("t")))
                    size_node = cell.find(f'.//{tag("sz")}')
                    font_val = int(size_node.get(tag("val")) or 21) if size_node is not None else 21
                    need = token_width_tw(text, font_val)
                    required = need + CELL_MARGIN_PAIR_TW + TOKEN_PAD_TW
                    if need and required > grid[column]:
                        issues.append(
                            f"第{column + 1}列宽{grid[column]}twips，"
                            f"内容“{text.strip()}”需{required}twips")
                column += span
    return issues
