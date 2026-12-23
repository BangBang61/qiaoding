"""Receptor table builder: horizontal summary spans + two vertical merge columns."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, Twips

HEADERS = ["序号", "保护类别", "名称", "相对公司方位", "距离（m）", "规模（人数）", "属性", "环境级别"]


@dataclass
class ReceptorRow:
    seq: str
    category: str
    name: str
    direction: str = ""
    distance: str = ""
    scale: str = ""
    attribute: str = ""
    level: str = ""
    name_span: int = 1


def groups_for(row: ReceptorRow) -> list[dict]:
    """Return cell groups with grid start/span for one table row."""
    if row.name_span == 1:
        texts = [row.seq, row.category, row.name, row.direction,
                 row.distance, row.scale, row.attribute, row.level]
        return [{"start": i, "span": 1, "text": text} for i, text in enumerate(texts)]
    if row.name_span == 3:
        return [
            {"start": 0, "span": 1, "text": row.seq},
            {"start": 1, "span": 1, "text": row.category},
            {"start": 2, "span": 3, "text": row.name},
            {"start": 5, "span": 1, "text": row.scale},
            {"start": 6, "span": 1, "text": row.attribute},
            {"start": 7, "span": 1, "text": row.level},
        ]
    if row.name_span == 5:
        return [
            {"start": 0, "span": 1, "text": row.seq},
            {"start": 1, "span": 1, "text": row.category},
            {"start": 2, "span": 5, "text": row.name},
            {"start": 7, "span": 1, "text": row.level},
        ]
    raise ValueError(f"unsupported name_span: {row.name_span}")


def _set_cell(cell, text: str, size: float = 8.5) -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run(str(text))
    run.font.size = Pt(size)


def build_table(rows: list[ReceptorRow], output: str | Path,
                caption: str = "表2.2-1  企业5km范围内环境风险受体分布情况一览表") -> Path:
    """Render the table as a standalone Word document."""
    document = Document()
    style = document.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(9)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    caption_paragraph = document.add_paragraph()
    caption_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption_run = caption_paragraph.add_run(caption)
    caption_run.bold = True
    caption_run.font.size = Pt(10.5)

    table = document.add_table(rows=1, cols=8)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False

    for index, text in enumerate(HEADERS):
        cell = table.rows[0].cells[index]
        cell.width = Twips(1125)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        paragraph = cell.paragraphs[0]
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = paragraph.add_run(text)
        run.bold = True
        run.font.size = Pt(9)

    for row in rows:
        cells = table.add_row().cells
        for index in range(8):
            cells[index].width = Twips(1125)
        for group in groups_for(row):
            start, span = group["start"], group["span"]
            if span == 1:
                cells[start].vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                _set_cell(cells[start], group["text"])
                continue
            for offset in range(1, span):
                cells[start + offset].text = ""
            merged = cells[start].merge(cells[start + span - 1])
            _set_cell(merged, group["text"])
            merged.vertical_alignment = WD_ALIGN_VERTICAL.CENTER

    def merge_vertical(column: int) -> None:
        index = 1
        while index < len(table.rows):
            value = " ".join(table.cell(index, column).text.split())
            end = index
            while end + 1 < len(table.rows):
                nxt = " ".join(table.cell(end + 1, column).text.split())
                if nxt != value:
                    break
                end += 1
            if end > index and value:
                merged = table.cell(index, column).merge(table.cell(end, column))
                _set_cell(merged, value)
                merged.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            index = end + 1

    merge_vertical(7)
    merge_vertical(1)

    note = document.add_paragraph()
    note_run = note.add_run("说明：保护类别和环境级别两列纵向合并；汇总行按 name_span 横向合并。")
    note_run.font.size = Pt(8)
    note_run.italic = True

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    document.save(output)
    return output


def _norm(value: str) -> str:
    return " ".join(str(value or "").split())


def item_rows(rows: list[ReceptorRow]) -> dict:
    """Return the catalog-item ``table`` payload (cols + rows with spans/merges)."""
    output = []
    for index, row in enumerate(rows):
        cells = []
        for group in groups_for(row):
            cell = {"text": group["text"], "grid_column": group["start"],
                    "colspan": group["span"]}
            if group["start"] in {1, 7} and group["span"] == 1:
                column = group["start"]
                above = rows[index - 1] if index > 0 else None
                below = rows[index + 1] if index + 1 < len(rows) else None
                above_value = _norm(above.category if column == 1 else above.level) if above else None
                below_value = _norm(below.category if column == 1 else below.level) if below else None
                value = _norm(group["text"])
                if above_value == value:
                    cell["vertical_merge"] = "continue"
                elif below_value == value:
                    cell["vertical_merge"] = "restart"
            cells.append(cell)
        output.append({"cells": cells})
    return {"cols": len(HEADERS), "rows": output}


def item_rows_json(rows: list[ReceptorRow], output: str | Path) -> Path:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(item_rows(rows), ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return output
