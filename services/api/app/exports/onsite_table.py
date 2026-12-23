"""Program-owned merged Word layouts for generated onsite cards.

Widths, font size, borders and cell margins come from ``table_layout`` so an
onsite card looks like every other table in the report.
"""
from lxml import etree

from app.exports.table_layout import (
    font_half_points,
    table_grid_xml,
    table_properties_xml,
    table_widths,
)
from app.generation.onsite_contract import OnsiteCard
from app.generation.onsite_content import CHARACTER_LABELS, LIST_LABELS

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def element(tag, **attrs):
    return etree.Element('{%s}%s' % (W, tag), {'{%s}%s' % (W, k): str(v) for k, v in attrs.items()})


def _card_rows(card: dict) -> list[list[tuple]]:
    """Build the (text, span, align, bold, merge) rows once for width + XML."""
    rows: list[list[tuple]] = []

    def row(cells):
        rows.append(cells)

    def section(title):
        row([(title, 4, 'center', True, None)])

    def pair(label, text):
        row([(label, 2, 'center', False, None), (text, 2, 'left', False, None)])

    section('事故特征')
    for key, label in CHARACTER_LABELS.items():
        if card['characteristics'][key]:
            pair(label, card['characteristics'][key])
    section('应急处置')
    pair('处置程序', card['response_procedure'])
    if card['response_levels']:
        pair('事件分级', '\n'.join(card['response_levels']))
    if card['layout'] == 'simple':
        pair('处置措施', '\n'.join(
            f"{i}. {s['action']}：{s['measure']}（责任岗位：{s['responsible']}）"
            for i, s in enumerate(card['steps'], 1)))
    else:
        row([('步骤', 1, 'center', True, None), ('处置措施', 2, 'center', True, None),
             ('责任岗位', 1, 'center', True, None)])
        steps = card['steps']
        for i, step in enumerate(steps):
            previous = i > 0 and steps[i - 1]['action'] == step['action']
            following = i + 1 < len(steps) and steps[i + 1]['action'] == step['action']
            merge = 'continue' if previous else 'restart' if following else None
            row([('' if previous else step['action'], 1, 'center', False, merge),
                 (step['measure'], 2, 'left', False, None),
                 (step['responsible'], 1, 'center', False, None)])
    for key, label in LIST_LABELS.items():
        if key != 'response_levels' and card[key]:
            pair(label, '\n'.join(f'{i}. {v}' for i, v in enumerate(card[key], 1)))
    return rows


def build_onsite_table(card: dict, *, total_width: int = 9000) -> etree._Element:
    card = OnsiteCard.model_validate(card).model_dump()
    rows = _card_rows(card)
    ncols = 4
    ratios = (.16, .08, .62)
    source_tw = [round(total_width * ratio) for ratio in ratios]
    source_tw.append(total_width - sum(source_tw))

    # Only single-column cells inform a column's natural width; merged rows
    # (section titles, labels) would otherwise inflate one arbitrary column.
    matrix = []
    for cells in rows:
        line = [''] * ncols
        offset = 0
        for text, span, _align, _bold, _merge in cells:
            if span == 1 and offset < ncols:
                line[offset] = str(text or '')
            offset += span
        matrix.append(line)
    widths = table_widths(matrix, source_tw=source_tw, total=total_width)
    font_val = font_half_points(ncols)

    table = etree.fromstring(
        '<w:tbl xmlns:w="' + W + '">'
        + table_properties_xml(widths) + table_grid_xml(widths) + '</w:tbl>')

    for cells in rows:
        tr = element('tr')
        offset = 0
        for text, span, align, bold, merge in cells:
            tc = element('tc')
            pr = element('tcPr')
            pr.append(element('tcW', w=sum(widths[offset:offset + span]), type='dxa'))
            offset += span
            if span > 1:
                pr.append(element('gridSpan', val=span))
            if merge:
                pr.append(element('vMerge', val=merge))
            pr.append(element('vAlign', val='center'))
            tc.append(pr)
            for line in str(text).split('\n'):
                p = element('p')
                pp = element('pPr')
                pp.append(element('jc', val=align))
                pp.append(element('spacing', before=0, after=0, line=240, lineRule='auto'))
                p.append(pp)
                run = element('r')
                rp = element('rPr')
                rp.append(element('rFonts', ascii='SimSun', hAnsi='SimSun', eastAsia='宋体'))
                rp.append(element('sz', val=font_val))
                rp.append(element('szCs', val=font_val))
                if bold:
                    rp.append(element('b'))
                run.append(rp)
                t = element('t')
                t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
                t.text = line
                run.append(t)
                p.append(run)
                tc.append(p)
            tr.append(tc)
        table.append(tr)
    return table
