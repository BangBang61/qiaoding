"""Reproducible empty and synthetic standard-table Word previews.

Run: PYTHONPATH=services/api python -m app.standard_blocks.preview --out docs/standard-blocks
Synthetic values are isolated to this preview and never enter the registry.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from app.exports.docx import _add_math
from app.exports.omml import latex_to_omml, split_math
from app.reuse.insert import table_xml
from .registry import load_registry


def _add_inline(paragraph, text: str) -> None:
    """Write text runs, replacing ``$...$`` spans with native equations."""
    for kind, value in split_math(text):
        if kind == 'math':
            _add_math(paragraph, latex_to_omml(value))
        elif value:
            paragraph.add_run(value)


def build_preview(path: Path, *, synthetic: bool = False):
    blocks = load_registry()
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.5)
    section.top_margin = section.bottom_margin = Cm(2)
    for name in ('Normal', 'Title', 'Heading 1', 'Heading 2'):
        style = document.styles[name]
        style.font.name = 'Times New Roman'
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), '宋体')
    document.styles['Normal'].font.size = Pt(11)
    document.add_paragraph('标准块预览', 'Title')
    document.add_paragraph('合成数据示例版' if synthetic else '空模板版')
    document.add_paragraph('用于检查标准表文、合并单元格、表头、列宽和换行。'
                           '企业事实列不代表任何企业的评价结果。'
                           '表号由正式报告所在小节分配，此预览按标准原表顺序展示。')
    for ident in ('B-G1', 'B-G2', 'B-G3'):
        block = blocks[ident]
        document.add_heading(f"{ident} {block['title']}", level=1)
        content = block['content']
        if block['kind'] == 'formula':
            _add_math(document.add_paragraph(), latex_to_omml(content['latex']))
            for formula in content.get('sub_formulas', []):
                if formula.get('latex'):
                    _add_math(document.add_paragraph(), latex_to_omml(formula['latex']))
                elif formula.get('plain'):
                    document.add_paragraph(formula['plain'])
            for variable in content.get('variables', []):
                symbol = (f"${variable['latex']}$" if variable.get('latex')
                          else variable['symbol'])
                _add_inline(document.add_paragraph(),
                            f"{symbol}：{variable['meaning']}（{variable.get('unit', '')}）。")
        else:
            text = content.get('inline') or content['plain']
            for line in text.splitlines():
                _add_inline(document.add_paragraph(), line)
    for ident in (f'B-T{i}' for i in range(1, 8)):
        block = deepcopy(blocks[ident])
        document.add_page_break()
        document.add_heading(f"{ident} {block['title']}", level=1)
        document.add_paragraph(f"依据：{block['standard_ref']}。" +
                               ('企业列为合成示例，仅用于检查换行。' if synthetic else '企业列为空，待来源核验后填写。'))
        if synthetic:
            columns = block.get('fill_column_indices', [])
            # Show one illustrative alternative per indicator; filling every
            # mutually exclusive row would misrepresent how a score is chosen.
            selected = {group['rows'][0] for group in block.get('fill_rows', [])}
            for index, row in enumerate(block['table']['rows']):
                if index not in selected:
                    continue
                for cell in row['cells']:
                    if cell['grid_column'] in columns and cell.get('vertical_merge') != 'continue':
                        cell['text'] = ('示例：已核验企业运行记录。'
                                        if cell['grid_column'] == columns[0] and index == min(selected)
                                        else '示例')
        anchor = document.add_paragraph()
        anchor._p.addprevious(parse_xml(table_xml(block)))
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=Path('docs/standard-blocks'))
    args = parser.parse_args()
    print(build_preview(args.out / 'standard-blocks-preview.docx'))
    print(build_preview(args.out / 'standard-blocks-preview-synthetic.docx', synthetic=True))


if __name__ == '__main__':
    main()
