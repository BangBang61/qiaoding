"""Insert a frozen source table into the rendered docx placeholder paragraph.

The table is rebuilt from the parsed grid so merged cells survive, and it uses
the same borders/fonts as ``exports.v8.table`` so reused and generated tables
look identical in the final document.
"""
from __future__ import annotations

import io
import os
import re
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from lxml import etree

from app.exports.omml import latex_to_omml, split_math
from app.exports.table_layout import (
    TOTAL_TW,
    font_half_points,
    table_grid_xml,
    table_properties_xml,
    table_widths,
)

from .contracts import (
    TABLE_CAPTION_RE, TABLE_PLACEHOLDER_RE, _SENTINEL_CAPTION_RE,
    caption_parts, normalize_title)
from .quality import malformed_table_reason

_CITATION_RE = re.compile(r"\s*\[EF-[^\]]+\]")
# 渲染后的正文标题不再带〔章标题〕标签，靠阿拉伯数字章号识别章边界。
# 章号限定 1-13 且要求短标题，避免把“24 小时……”这类正文误判为章标题。
_CHAPTER_HEADING_RE = re.compile(r"^\s*(1[0-3]|[1-9])\s+[^\d\s].{0,30}$")

_FONT = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/>'
_BORDERS = (
    '<w:tcBorders>'
    '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '</w:tcBorders>'
)


def _load_document(docx_input):
    if hasattr(docx_input, "paragraphs") and hasattr(docx_input, "save"):
        return docx_input
    if isinstance(docx_input, (bytes, bytearray)):
        return Document(io.BytesIO(bytes(docx_input)))
    return Document(str(docx_input))


_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _style_omml(omml: str, font_val: int, header: bool) -> str:
    """Match native equations to the surrounding table-cell run size and weight."""
    root = etree.fromstring(omml.encode("utf-8"))
    for run in root.iter("{%s}r" % _M_NS):
        rpr = run.find("{%s}rPr" % _W_NS)
        if rpr is None:
            rpr = etree.Element("{%s}rPr" % _W_NS)
            # w:rPr follows an optional m:rPr inside m:r.
            index = 1 if run.find("{%s}rPr" % _M_NS) is not None else 0
            run.insert(index, rpr)
        for tag in ("b", "sz", "szCs"):
            for element in rpr.findall("{%s}%s" % (_W_NS, tag)):
                rpr.remove(element)
        bold = etree.SubElement(rpr, "{%s}b" % _W_NS)
        if not header:
            bold.set("{%s}val" % _W_NS, "0")
        etree.SubElement(rpr, "{%s}sz" % _W_NS).set("{%s}val" % _W_NS, str(font_val))
        etree.SubElement(rpr, "{%s}szCs" % _W_NS).set("{%s}val" % _W_NS, str(font_val))
    return etree.tostring(root, encoding="unicode")


def _runs(text: str, header: bool, font_val: int) -> str:
    # Source drafts may carry evidence markers; they are not plan content.
    text = _CITATION_RE.sub("", str(text or ""))
    if not text:
        return ""
    bold = "<w:b/>" if header else '<w:b w:val="0"/>'
    rpr = (f'{_FONT}{bold}<w:sz w:val="{font_val}"/>'
           f'<w:szCs w:val="{font_val}"/>')
    parts = []
    for index, line in enumerate(text.split("\n")):
        if index:
            parts.append(f'<w:r><w:rPr>{rpr}</w:rPr><w:br/></w:r>')
        for kind, value in split_math(line):
            if kind == "math":
                parts.append(_style_omml(latex_to_omml(value), font_val, header))
            elif value:
                parts.append(f'<w:r><w:rPr>{rpr}</w:rPr>'
                             f'<w:t xml:space="preserve">{escape(value)}</w:t></w:r>')
    return "".join(parts)


def _paragraph(inner: str, *, centered: bool, spacing: str) -> str:
    align = '<w:jc w:val="center"/>' if centered else '<w:jc w:val="left"/>'
    return (f'<w:p><w:pPr><w:spacing {spacing}/>{align}</w:pPr>{inner}</w:p>')


def _cell_xml(cell: dict, width: int, header: bool, font_val: int) -> str:
    span = max(1, int(cell.get("colspan") or 1))
    merge = cell.get("vertical_merge")
    properties = [f'<w:tcW w:type="dxa" w:w="{width}"/>']
    if span > 1:
        properties.append(f'<w:gridSpan w:val="{span}"/>')
    if merge == "restart":
        properties.append('<w:vMerge w:val="restart"/>')
    elif merge == "continue":
        properties.append('<w:vMerge/>')
    borders = _BORDERS
    if cell.get("diagonal"):
        borders = borders.replace(
            '</w:tcBorders>',
            '<w:tl2br w:val="single" w:sz="4" w:space="0" w:color="auto"/></w:tcBorders>')
    properties.extend([borders, '<w:vAlign w:val="center"/>'])
    if merge == "continue":
        body = "<w:p/>"
    else:
        text = str(cell.get("text") or "")
        numeric = bool(text) and re.fullmatch(
            r"[\d./%（）()、\-—－~～]+", text.replace("\n", "")) is not None
        centered = header or not text.strip() or numeric or len(text) <= 15
        body = _paragraph(
            _runs(text, header, font_val),
            centered=centered,
            spacing='w:before="30" w:after="30" w:line="288" w:lineRule="auto"',
        )
    return f'<w:tc><w:tcPr>{"".join(properties)}</w:tcPr>{body}</w:tc>'


def _empty_cell(width: int) -> str:
    return (f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="{width}"/>'
            f'{_BORDERS}<w:vAlign w:val="center"/></w:tcPr><w:p/></w:tc>')


def _row_xml(row: dict, ncols: int, widths: list[int], header: bool,
             font_val: int) -> str:
    cells = sorted(row.get("cells") or [], key=lambda cell: int(cell.get("grid_column") or 0))
    by_column: dict[int, dict] = {}
    for cell in cells:
        by_column.setdefault(int(cell.get("grid_column") or 0), cell)
    parts: list[str] = []
    column = 0
    for _ in range(max(0, int(row.get("grid_before") or 0))):
        if column >= ncols:
            break
        parts.append(_empty_cell(widths[column]))
        column += 1
    while column < ncols:
        cell = by_column.get(column)
        if cell is None:
            parts.append(_empty_cell(widths[column]))
            column += 1
            continue
        span = max(1, int(cell.get("colspan") or 1))
        parts.append(_cell_xml(cell, sum(widths[column:column + span]), header, font_val))
        column += span
    for _ in range(max(0, int(row.get("grid_after") or 0))):
        parts.append(_empty_cell(widths[min(column, ncols - 1)]))
    trpr = "<w:trPr><w:cantSplit/>" + ("<w:tblHeader/>" if header else "") + "</w:trPr>"
    return "<w:tr>" + trpr + "".join(parts) + "</w:tr>"


def _catalog_matrix(rows: list[dict], ncols: int) -> list[list[str]]:
    """Text-only grid used for width floors.

    Cross-column cells say nothing about any single column's natural width, so
    they are left out; otherwise a full-width footer would inflate column 0.
    """
    matrix = [[""] * ncols for _ in rows]
    for row_index, row in enumerate(rows):
        for cell in row.get("cells") or []:
            column = int(cell.get("grid_column") or 0)
            span = max(1, int(cell.get("colspan") or 1))
            if span == 1 and 0 <= column < ncols:
                matrix[row_index][column] = str(cell.get("text") or "")
    return matrix


def table_xml(item: dict) -> str:
    rows = (item.get("table") or {}).get("rows") or []
    ncols = int(item.get("cols") or 0)
    if not rows or ncols <= 0:
        raise ValueError("reusable_table_empty")
    # 显式宽度 > 源表 tblGrid 宽度 > 等分；三条分支都归一到 9000 twips，
    # 并由 table_widths 为数字/编号列补足不换行的最小宽度。
    matrix = _catalog_matrix(rows, ncols)
    cm = item.get("col_widths_cm")
    source_twips = item.get("col_widths_twips")
    if isinstance(cm, list) and len(cm) == ncols:
        widths = table_widths(matrix, explicit_cm=cm)
    elif isinstance(source_twips, list) and len(source_twips) == ncols:
        widths = table_widths(matrix, source_tw=source_twips)
    else:
        base, remainder = divmod(TOTAL_TW, ncols)
        equal = [base + (1 if index < remainder else 0) for index in range(ncols)]
        widths = table_widths(matrix, source_tw=equal)
    font_val = font_half_points(ncols)
    rows_xml = "".join(
        _row_xml(row, ncols, widths, index < int(item.get("header_rows", 1)), font_val)
        for index, row in enumerate(rows)
    )
    return (
        f'<w:tbl {nsdecls("w")}>' + table_properties_xml(widths)
        + table_grid_xml(widths) + rows_xml + '</w:tbl>'
    )


def _note_paragraph(item: dict) -> str:
    source = item.get("filename") or "文件名未记录"
    caption = item.get("caption") or item.get("title") or ""
    as_of = item.get("as_of") or "未知"
    text = (f"来源资料：{source}；原表题：{caption}；资料时间：{as_of}；"
            f"历史资料，待人工审核。")
    run = (f'<w:r><w:rPr>{_FONT}<w:color w:val="595959"/>'
           f'<w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr>'
           f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>')
    return (f'<w:p {nsdecls("w")}><w:pPr>'
            f'<w:spacing w:before="0" w:after="60" w:line="288" w:lineRule="auto"/>'
            f'<w:jc w:val="left"/></w:pPr>{run}</w:p>')


def _drop_placeholder(paragraphs, position: int, paragraph) -> None:
    """Remove a placeholder paragraph together with its own caption line."""
    parent = paragraph._p.getparent()
    if parent is not None:
        parent.remove(paragraph._p)
    for index in range(position - 1, -1, -1):
        text = paragraphs[index].text.strip()
        if not text:
            continue
        if TABLE_CAPTION_RE.match(text) or _SENTINEL_CAPTION_RE.match(text):
            caption_parent = paragraphs[index]._p.getparent()
            if caption_parent is not None:
                caption_parent.remove(paragraphs[index]._p)
        break


def _previous_caption(paragraphs, position: int) -> str:
    for index in range(position - 1, -1, -1):
        text = paragraphs[index].text.strip()
        if text:
            return text
    return ""


def _title_matches(placeholder_title: str, item: dict) -> bool:
    wanted = normalize_title(placeholder_title)
    if len(wanted) < 2:
        return False
    for value in (item.get("title"), item.get("caption")):
        candidate = normalize_title(value or "")
        if not candidate:
            continue
        if wanted == candidate or wanted in candidate or candidate in wanted:
            return True
    return False


_CONFIDENCE_RANK = {"high": 3, "medium": 2, "low": 1}
_DECISION_RANK = {"verbatim": 2, "partial": 1}


def _candidate_rank(item: dict) -> tuple:
    """同名复用表的确定性优先序：正式复用、置信度高、表体完整、行列多。"""
    rows = int(item.get("rows") or 0)
    cols = int(item.get("cols") or 0)
    header = item.get("header") or []
    header_cells = len(header) if isinstance(header, list) else 0
    well_formed = 1 if rows >= 2 and cols >= 2 and header_cells >= 2 else 0
    return (
        _DECISION_RANK.get(item.get("decision"), 0),
        _CONFIDENCE_RANK.get(str(item.get("confidence") or "").lower(), 0),
        well_formed,
        rows * max(cols, 1),
        cols,
    )


def _choose(candidates: list[dict], caption: str, placeholder_title: str) -> dict | None:
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    # The new document renumbers tables, so exact title is a stronger key than
    # the source caption number. Only use the number as a final tie-breaker.
    wanted_title = normalize_title(placeholder_title)
    exact = [item for item in candidates if normalize_title(item.get("title") or "") == wanted_title]
    if len(exact) == 1:
        return exact[0]
    number, _label = caption_parts(caption)
    if number:
        wanted = number.replace(" ", "")
        matched = [item for item in candidates
                   if str(item.get("caption_number") or "").replace(" ", "") == wanted]
        if len(matched) == 1:
            return matched[0]
    # 同名源表常来自不同资料。按主来源质量排序选一张，而不是整表丢弃；
    # sorted 稳定，同分时保留目录顺序作为确定性兜底。
    ranked = sorted(candidates, key=_candidate_rank, reverse=True)
    return ranked[0] if ranked else None


def insert_tables(docx_input, catalog: dict, output: str | Path | None = None) -> tuple[bytes, dict]:
    """Replace table placeholders with frozen source tables; never fail the export."""
    document = _load_document(docx_input)
    items = [
        item for item in catalog.get("items", [])
        if item.get("item_type") == "table"
        and item.get("decision") in {"verbatim", "partial"}
        and item.get("review_status") != "rejected"
    ]
    paragraphs = list(document.paragraphs)
    report = {
        "version": 1,
        "inserted": [],
        "missing": [],
        "skipped": [],
        "deduplicated": [],
        "non_primary_skipped": [],
    }
    # One frozen table is inserted at most once: later placeholders become a
    # cross reference instead of a full copy. Set REUSE_DEDUPE=0 to restore the
    # old behaviour where every placeholder received its own copy.
    dedupe = os.environ.get("REUSE_DEDUPE", "1").strip().lower() not in {"0", "false", "no"}
    seen: dict[str, str] = {}
    current_chapter = 0
    # Excluded titles are removed from the Markdown before rendering, so they
    # never reach this function; see generation.api.strip_excluded_tables.
    for index, paragraph in enumerate(paragraphs):
        text = paragraph.text.strip()
        heading = _CHAPTER_HEADING_RE.match(text)
        if heading:
            current_chapter = int(heading.group(1))
        match = TABLE_PLACEHOLDER_RE.search(text)
        if not match:
            continue
        title = match.group("title").strip()
        caption = _previous_caption(paragraphs, index)
        candidates = [
            item for item in items
            if _title_matches(title, item)
        ]
        # Old catalogs were frozen before the structural guard existed. Filter
        # broken tables here as well so a bad candidate is never chosen and,
        # importantly, never falls back to another equally broken copy.
        valid, malformed = [], []
        for item in candidates:
            reason = malformed_table_reason(item)
            if reason:
                malformed.append((item, reason))
            else:
                valid.append(item)
        candidates = valid
        if not candidates and malformed:
            item, reason = malformed[0]
            report["skipped"].append({
                "title": title,
                "item_id": item.get("item_id"),
                "decision": item.get("decision"),
                "reason": f"malformed_table:{reason}",
            })
            _drop_placeholder(paragraphs, index, paragraph)
            continue
        chosen = _choose(candidates, caption, title)
        if chosen is None:
            report["missing"].append({"title": title, "reason": "no_unique_match"})
            _drop_placeholder(paragraphs, index, paragraph)
            continue
        owner = chosen.get("primary_stage")
        if (dedupe and isinstance(owner, int) and current_chapter
                and current_chapter != owner):
            # The table belongs to another chapter; the Markdown pass normally
            # removes this placeholder, so dropping it only guards old runs.
            _drop_placeholder(paragraphs, index, paragraph)
            report.setdefault("non_primary_skipped", []).append({
                "title": title,
                "item_id": chosen.get("item_id"),
                "chapter": current_chapter,
                "owner": owner,
            })
            continue
        if dedupe and chosen["item_id"] in seen:
            _drop_placeholder(paragraphs, index, paragraph)
            report["deduplicated"].append({
                "title": title,
                "item_id": chosen["item_id"],
                "first_occurrence": seen[chosen["item_id"]],
            })
            continue
        if chosen.get("decision") != "verbatim" or chosen.get("confidence") == "low":
            report["skipped"].append({
                "title": title,
                "item_id": chosen.get("item_id"),
                "decision": chosen.get("decision"),
                "reason": "requires_manual_confirmation",
            })
            _drop_placeholder(paragraphs, index, paragraph)
            continue
        try:
            table = parse_xml(table_xml(chosen))
        except (ValueError, IndexError):
            report["missing"].append({"title": title, "reason": "invalid_table_grid"})
            continue
        paragraph._p.addnext(table)
        table.addnext(parse_xml(_note_paragraph(chosen)))
        parent = paragraph._p.getparent()
        if parent is not None:
            parent.remove(paragraph._p)
        # Each chapter may reference the same frozen source table. Selection
        # must remain independent per placeholder, including ambiguity checks.
        report["inserted"].append({
            "title": title,
            "item_id": chosen["item_id"],
            "source": chosen.get("filename"),
        })
        seen[chosen["item_id"]] = caption or title

    stream = io.BytesIO()
    document.save(stream)
    data = stream.getvalue()
    if output is not None:
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return data, report
