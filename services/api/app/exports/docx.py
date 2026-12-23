"""Export tagged emergency-plan Markdown with headings, tables and page numbers."""
import io
import re
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Pt
from app.exports.cleanup import clean_docx, strip_empty_tables
from app.exports.omml import formula_line, latex_to_omml, split_math


def _add_math(paragraph, omml: str) -> None:
    """Append an OMML equation element to a python-docx paragraph."""
    paragraph._p.append(parse_xml(omml))


def _add_inline(paragraph, text: str) -> None:
    """Write text runs, replacing ``$...$`` spans with native equations."""
    for kind, value in split_math(text):
        if kind == "math":
            _add_math(paragraph, latex_to_omml(value))
        elif value:
            paragraph.add_run(value)


def export_plan(title: str, content: str, *, standard_report: dict | None = None,
                fill: dict | None = None, expected_m: dict | None = None) -> bytes:
    from app.standard_blocks.parser import prepare_standard_export
    from app.standard_blocks.insert import insert_standard_tables
    content = strip_empty_tables(content)
    content, prepared_report = prepare_standard_export(
        content, require_pending_m=True, allow_numeric_m=bool(fill))
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    normal.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    document.add_heading(title, level=0)
    document.add_paragraph("本文为草稿；待补充、待核实事项及适用性须人工审定。")
    levels = {"板块标题": 1, "章标题": 2, "专项标题": 2, "节标题": 3, "小节标题": 4, "处置方案标题": 2}
    # 写作模型偶尔输出「〔三级标题〕」这类渲染器不认识的写法：按序号映射到已有层级，
    # 其余以“标题”结尾的未知标签统一降为小节标题，避免整行变成普通正文。
    heading_aliases = {"一级标题": "章标题", "二级标题": "节标题", "三级标题": "小节标题",
                       "四级标题": "小节标题", "五级标题": "小节标题", "六级标题": "小节标题"}

    def canonical_tag(value):
        if value in levels or value in {"正文", "表题", "图题"}:
            return value
        if value in heading_aliases:
            return heading_aliases[value]
        return "小节标题" if value.endswith("标题") else value

    lines = content.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or set(line) == {"-"}:
            continue
        prefix = re.match(r"^〔([^〕]+)〕\s*", line)
        prefix_tag = canonical_tag(prefix.group(1)) if prefix else None
        if prefix and prefix_tag in {*levels, '正文', '表题', '图题'}:
            line = line[prefix.end():].strip()
        else:
            prefix_tag = None
        if line.startswith("|"):
            rows = []
            while True:
                cells = [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", line.strip("|"))]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                if i >= len(lines) or not lines[i].lstrip().startswith("|"):
                    break
                line = lines[i].strip()
                i += 1
            if rows:
                table = document.add_table(rows=0, cols=max(map(len, rows)))
                table.style = "Table Grid"
                for row in rows:
                    cells = table.add_row().cells
                    for column, value in enumerate(row):
                        _add_inline(cells[column].paragraphs[0], value)
            continue
        match = re.search(r"〔([^〕]+)〕\s*$", line)
        tag = prefix_tag or (canonical_tag(match.group(1)) if match else None)
        text = line[:match.start()].strip() if match else line
        markdown_heading = re.match(r"^(#{1,6})\s+(.*)$", text)
        if markdown_heading:
            text = markdown_heading.group(2)
        if tag in levels or markdown_heading:
            level = levels[tag] if tag in levels else min(len(markdown_heading.group(1)), 4)
            document.add_heading(text, level=level)
        elif text:
            parsed = formula_line(text)
            if parsed is not None:
                label, omml = parsed
                paragraph = document.add_paragraph()
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                if label:
                    paragraph.add_run(label)
                _add_math(paragraph, omml)
            else:
                paragraph = document.add_paragraph()
                _add_inline(paragraph, text)
    footer = document.sections[0].footer.paragraphs[0]
    footer.add_run("第 ")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    footer.add_run(" 页")
    output = io.BytesIO()
    document.save(output)
    data, insertion_report = insert_standard_tables(
        clean_docx(output.getvalue()), fill=fill, expected_m=expected_m)
    if standard_report is not None:
        standard_report.update(prepared_report | insertion_report)
    return data
