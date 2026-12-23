"""Order-preserving DOCX parser with explicit source locations and gaps."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from .legacy_doc import convert_doc

from docx import Document as WordDocument
from docx.oxml.ns import qn
from docx.table import Table as WordTable, _Cell
from docx.text.paragraph import Paragraph

from .schemas import (
    PARSER_VERSION, Block, ImageReference, Issue, ParsedReport, Section,
    TableCell, TableData, TableRow,
)

MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_EXTRACTED_CHARACTERS = 1_000_000
_TRACKED_CHANGE_TAGS = {
    qn("w:ins"), qn("w:del"), qn("w:moveFrom"), qn("w:moveTo"),
}
_NUMBERED_HEADING = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百千万零〇0-9]+[章节篇部分]|"
    r"[一二三四五六七八九十百千万零〇]+[、.．]|\d{1,2}[、.．])\s*"
    r"([^\n]{1,24})\s*$"
)
_DATE_OR_QUANTITY = re.compile(r"(?:\d{4}[-年/.]\d{1,2}|\d+(?:\.\d+)?\s*(?:人|吨|天|小时|分钟|米|万元|%))")


def _paragraph_level(paragraph: Paragraph) -> int | None:
    style = getattr(paragraph, "style", None)
    name = getattr(style, "name", "") or ""
    match = re.fullmatch(r"Heading\s*([1-9])", name, re.IGNORECASE)
    if match:
        return int(match.group(1))
    ppr = paragraph._p.pPr
    outline = ppr.find(qn("w:outlineLvl")) if ppr is not None else None
    if outline is not None:
        try:
            return min(9, int(outline.get(qn("w:val"))) + 1)
        except (TypeError, ValueError):
            return None
    return None


def _numbered_heading(text: str) -> tuple[str, int] | None:
    match = _NUMBERED_HEADING.fullmatch(text)
    if not match or _DATE_OR_QUANTITY.search(text):
        return None
    title = text.strip()
    if len(title) > 30 or len(match.group(1).strip()) < 2:
        return None
    prefix = text.strip().split(match.group(1), 1)[0].strip()
    if prefix.startswith("第"):
        return title, 1
    digits = re.match(r"\d+", prefix)
    if digits:
        return title, max(1, prefix.count(".") + prefix.count("．") + 1)
    return title, 1


def _image_reference(blip, part, index: int) -> ImageReference:
    relationship_id = blip.get(qn("r:embed")) or blip.get(qn("r:link")) or "unknown"
    relationship = part.rels.get(relationship_id)
    target = None
    if relationship is not None:
        try:
            target = str(relationship.target_part.partname)
        except (AttributeError, KeyError, ValueError):
            pass
    return ImageReference(relationship_id=relationship_id, part_path=target, position=index, status="unrecognized")


def _paragraph_images(paragraph: Paragraph, part) -> list[ImageReference]:
    return [_image_reference(blip, part, index) for index, blip in enumerate(paragraph._p.iter(qn("a:blip")))]


def _direct_cell_text(tc) -> str:
    texts = []
    for child in tc:
        if child.tag == qn("w:p"):
            texts.append(Paragraph(child, None).text)
    return "\n".join(texts)


def _int_attr(el, default: int) -> int:
    """安全解析 w:val 网格属性；空/非数字回退默认值，避免单个畸形单元格使整篇解析失败。"""
    if el is None:
        return default
    try:
        return int(el.get(qn("w:val"), default))
    except (TypeError, ValueError):
        return default


def _table_data(table: WordTable, table_id: str, parent_cell: str | None, issues: list[Issue]) -> TableData:
    rows: list[TableRow] = []
    previous_anchors: dict[int, str] = {}
    for row_index, tr in enumerate(table._tbl.tr_lst):
        trpr = tr.trPr
        before_el = trpr.find(qn("w:gridBefore")) if trpr is not None else None
        after_el = trpr.find(qn("w:gridAfter")) if trpr is not None else None
        grid_before = _int_attr(before_el, 0)
        grid_after = _int_attr(after_el, 0)
        grid_column = grid_before
        cells: list[TableCell] = []
        current_anchors: dict[int, str] = {}
        for physical_column, tc in enumerate(tr.tc_lst):
            tcpr = tc.tcPr
            span_el = tcpr.find(qn("w:gridSpan")) if tcpr is not None else None
            colspan = max(1, _int_attr(span_el, 1))
            merge_el = tcpr.find(qn("w:vMerge")) if tcpr is not None else None
            merge_value = None
            if merge_el is not None:
                merge_value = merge_el.get(qn("w:val")) or "continue"
                if merge_value not in ("restart", "continue"):
                    merge_value = "continue"
            cell_id = f"{table_id}:r{row_index}:c{grid_column}"
            anchor = None
            if merge_value == "restart":
                anchor = cell_id
                for column in range(grid_column, grid_column + colspan):
                    current_anchors[column] = cell_id
            elif merge_value == "continue":
                anchors = {previous_anchors.get(column) for column in range(grid_column, grid_column + colspan)}
                anchors.discard(None)
                if len(anchors) == 1:
                    anchor = next(iter(anchors))
                    for column in range(grid_column, grid_column + colspan):
                        current_anchors[column] = anchor
                else:
                    issues.append(Issue(code="merge_without_anchor", block_ids=[table_id], message=f"{cell_id} 的纵向续接没有有效起始单元格", affects_completeness=True))
            cells.append(TableCell(
                cell_id=cell_id, text=_direct_cell_text(tc), grid_column=grid_column,
                colspan=colspan, vertical_merge=merge_value, merge_anchor=anchor,
            ))
            grid_column += colspan
        previous_anchors = current_anchors
        rows.append(TableRow(grid_before=grid_before, grid_after=grid_after, cells=cells))
    grid_cols: list[int] = []
    grid = table._tbl.find(qn("w:tblGrid"))
    if grid is not None:
        for grid_col in grid.findall(qn("w:gridCol")):
            try:
                value = int(grid_col.get(qn("w:w")) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                grid_cols.append(value)
    return TableData(table_id=table_id, rows=rows, parent_cell=parent_cell,
                     grid_cols=grid_cols)


def _table_text(table: TableData) -> str:
    return "\n".join("\t".join(cell.text for cell in row.cells) for row in table.rows)


def _attach_docx_ocr(content: bytes, blocks: list[Block], issues: list[Issue],
                     *, filename: str = '') -> tuple[list[Block], list[Issue]]:
    """Turn recognized image text into extra review-only paragraph blocks."""
    from .docx_ocr import ocr_docx_images

    def _mark_unrecognized():
        for block in blocks:
            if block.images:
                issues.append(Issue(code="images_unrecognized", block_ids=[block.block_id],
                                    message="图片包含未识别文字；未执行 OCR", affects_completeness=True))

    try:
        results = ocr_docx_images(content)
    except Exception:
        issues.append(Issue(code="ocr_unavailable", message="图片 OCR 失败，保留正文提取结果",
                            affects_completeness=True))
        _mark_unrecognized()
        return blocks, issues
    if "__error__" in results:
        issues.append(Issue(code="ocr_engine_unavailable",
                            message="本地 OCR 引擎不可用；图片文字未提取", affects_completeness=True))
        _mark_unrecognized()
        return blocks, issues
    extra, seen_parts, seen_text = [], set(), set()
    for host in blocks:
        if not host.images:
            continue
        recognized = 0
        for index, reference in enumerate(host.images):
            part = (reference.part_path or "").lstrip("/")
            entry = results.get(part)
            text = (entry or {}).get("text", "").strip()
            if not text:
                continue
            from .unicode_text import clean_text
            text = clean_text(text, issues, block_id=f'{host.block_id}/ocr-{index + 1}',
                              location={'filename': filename, 'ocr_image': part,
                                        'host_block_id': host.block_id,
                                        'position': host.position, 'field': 'ocr.text'})
            recognized += 1
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if part in seen_parts or digest in seen_text:
                continue
            seen_parts.add(part)
            seen_text.add(digest)
            extra.append(Block(
                block_id=f"{host.block_id}/ocr-{index + 1}", order=0, kind="paragraph",
                section_ids=host.section_ids[:], section_path=host.section_path[:],
                text=text,
                position={"ocr_image": part, "ocr_host_block": host.block_id,
                          "ocr_status": str((entry or {}).get("status", "")),
                          "ocr_confidence": f"{float((entry or {}).get('avg_confidence') or 0):.4f}"},
            ))
        if recognized:
            issues.append(Issue(code="ocr_text_recognized", block_ids=[host.block_id],
                                message="图片文字由本地 OCR 识别，仅作候选来源，需对照原图核实"))
        if recognized < len(host.images):
            issues.append(Issue(code="images_unrecognized", block_ids=[host.block_id],
                                message="部分图片未识别出文字；未提取其中内容", affects_completeness=True))
    base = len(blocks)
    for offset, block in enumerate(extra, 1):
        block.order = base + offset
    return [*blocks, *extra], issues


def parse_report(filename: str, content: bytes, *, exclude_images: bool = False,
                 ocr_images: bool = False) -> ParsedReport:
    """Parse document text and tables with source provenance."""
    if filename.lower().endswith(".pdf"):
        from .pdf import parse_pdf
        return parse_pdf(filename, content)
    document_id = hashlib.sha256(content).hexdigest()
    if Path(filename).suffix.lower() == ".doc":
        content = convert_doc(content)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("DOCX 解压内容超过 100 MiB")
            bad_file = archive.testzip()
            if bad_file:
                raise ValueError("DOCX 压缩包校验失败")
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise ValueError("输入不是有效的 DOCX 压缩包") from exc
    try:
        document = WordDocument(io.BytesIO(content))
    except Exception as exc:
        raise ValueError("DOCX 结构无法读取") from exc

    blocks: list[Block] = []
    sections: list[Section] = []
    issues: list[Issue] = []
    section_stack: list[Section] = []
    paragraph_number = 0
    table_number = 0
    order = 0
    nested_counter = 0

    def append_table(table: WordTable, table_id: str, position: dict[str, int | str], parent_cell: str | None = None):
        nonlocal order, nested_counter
        if any(element.tag in _TRACKED_CHANGE_TAGS for element in table._tbl.iter()):
            issues.append(Issue(
                code="tracked_changes_uncovered", block_ids=[table_id],
                message="表格包含未按修订视图解析的插入、删除或移动内容",
                affects_completeness=True,
            ))
        table_data = _table_data(table, table_id, parent_cell, issues)
        text = _table_text(table_data)
        order += 1
        block = Block(
            block_id=table_id, order=order, kind="table",
            section_ids=[section.section_id for section in section_stack],
            section_path=[section.title for section in section_stack],
            text=text, table=table_data,
            images=[] if exclude_images else [_image_reference(blip, document.part, index) for index, blip in enumerate(table._tbl.iter(qn("a:blip")))],
            position=position,
        )
        blocks.append(block)
        if block.images and not ocr_images:
            issues.append(Issue(code="images_unrecognized", block_ids=[table_id], message="表格包含未识别图片；未执行 OCR", affects_completeness=True))
        for row_index, tr in enumerate(table._tbl.tr_lst):
            for cell_index, tc in enumerate(tr.tc_lst):
                cell_id = table_data.rows[row_index].cells[cell_index].cell_id
                current_cell = _Cell(tc, table)
                for child in tc:
                    if child.tag == qn("w:tbl"):
                        nested_counter += 1
                        nested_id = f"{table_id}/nested-{nested_counter}"
                        append_table(WordTable(child, current_cell), nested_id, {"parent_table": table_id, "row": row_index, "cell": cell_index}, cell_id)

    body = document.element.body
    for body_index, child in enumerate(body):
        if child.tag == qn("w:p"):
            paragraph_number += 1
            paragraph = Paragraph(child, document)
            text = paragraph.text
            block_id = f"p-{paragraph_number}"
            if any(element.tag in _TRACKED_CHANGE_TAGS for element in child.iter()):
                issues.append(Issue(
                    code="tracked_changes_uncovered", block_ids=[block_id],
                    message="段落包含未按修订视图解析的插入、删除或移动内容",
                    affects_completeness=True,
                ))
            style_name = getattr(getattr(paragraph, "style", None), "name", "") or ""
            level = _paragraph_level(paragraph)
            candidate = _numbered_heading(text) if level is None and text.strip() and not style_name.upper().startswith("TOC") else None
            if candidate and re.match(r"^\s*\d{1,2}\s*[、]", text) and any(item.level >= 2 for item in section_stack):
                issues.append(Issue(code="heading_uncertain", block_ids=[block_id], message="无样式序号标题位于章节内部，无法确认是标题还是编号条目", affects_completeness=True))
                candidate = None
            if candidate:
                title, level = candidate
                block_heading = True
            else:
                block_heading = level is not None and bool(text.strip())
                title = text.strip()
            if block_heading:
                while section_stack and section_stack[-1].level >= level:
                    section_stack.pop()
                parent_id = section_stack[-1].section_id if section_stack else None
                section = Section(section_id=block_id, title=title, level=level, parent_id=parent_id)
                sections.append(section)
                section_stack.append(section)
            images = [] if exclude_images else _paragraph_images(paragraph, document.part)
            has_textbox = child.find(".//" + qn("w:txbxContent")) is not None
            if has_textbox:
                issues.append(Issue(code="text_box_uncovered", block_ids=[block_id], message="段落包含文本框内容，未提取其中文字", affects_completeness=True))
            if not text.strip() and not images and not has_textbox:
                continue
            order += 1
            blocks.append(Block(
                block_id=block_id, order=order, kind="paragraph",
                section_ids=[section.section_id for section in section_stack],
                section_path=[section.title for section in section_stack], text=text,
                images=images, position={"body_index": body_index, "paragraph_index": paragraph_number, "style": style_name},
            ))
            if images and not ocr_images:
                issues.append(Issue(code="images_unrecognized", block_ids=[block_id], message="段落包含未识别图片；未执行 OCR", affects_completeness=True))
        elif child.tag == qn("w:tbl"):
            table_number += 1
            table_id = f"table-{table_number}"
            if child.find(".//" + qn("w:txbxContent")) is not None:
                issues.append(Issue(code="text_box_uncovered", block_ids=[table_id], message="表格包含文本框内容，未提取其中文字", affects_completeness=True))
            append_table(WordTable(child, document), table_id, {"body_index": body_index, "table_index": table_number})
        elif child.tag != qn("w:sectPr"):
            issues.append(Issue(code="unsupported_body_container", message=f"正文容器 {child.tag.rsplit('}', 1)[-1]} 未覆盖", affects_completeness=True))

    for part in document.part.package.parts:
        part_name = str(part.partname)
        if ("/header" in part_name or "/footer" in part_name) and getattr(part, "blob", b""):
            try:
                from lxml import etree
                root = etree.fromstring(part.blob)
                if "".join(root.itertext()).strip():
                    issues.append(Issue(code="header_footer_uncovered", message=f"{part_name} 含未提取的页眉或页脚文字", affects_completeness=True))
            except Exception:
                issues.append(Issue(code="header_footer_uncovered", message=f"{part_name} 无法检查", affects_completeness=True))

    if ocr_images and filename.lower().endswith((".doc", ".docx")):
        blocks, issues = _attach_docx_ocr(content, blocks, issues, filename=filename)

    total_characters = sum(len(block.text) for block in blocks)
    if total_characters > MAX_EXTRACTED_CHARACTERS:
        raise ValueError("DOCX 提取文字超过 100 万字符")
    return ParsedReport(
        document_id=document_id, filename=filename, parser_version=PARSER_VERSION,
        images_excluded=exclude_images,
        sections=sections, blocks=blocks, issues=issues,
    )
