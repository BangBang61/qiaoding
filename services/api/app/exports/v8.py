"""V8 渲染：把带〔层级〕标签的内容 .md，按显式提供的 V8 样稿渲染成 .docx。

run 级 rPr 忠实取自 V8渲染/v8_render.py，未做任何美化；仅把脚本改造成可复用函数。
API 与 CLI 默认走这里；样稿未配置或不可用时由调用方回退基础导出。
用法：render(md_path, out_path, template_path) 或 render_bytes(markdown, template_path)。
保留通用样稿封面及前置页版式，导出时按当前预案填充占位符；样稿只读。
"""
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from lxml import etree

from app.exports.omml import formula_line, latex_to_omml, split_math
from app.exports.table_layout import (
    allocate_content_tw,
    font_half_points,
    normalize_rows,
    table_grid_xml,
    table_properties_xml,
)


@dataclass(frozen=True)
class V8Profile:
    """样稿的样式 ID 与标题是否直接带格式。

    应急预案 V8 样稿用 pStyle 1/2/3 分别表示章/节/小节，标题自带 rPr；
    风险评估样稿沿用标准报告的 heading 1/2/3（styleId 2/3/4），
    标题格式由样式控制，不再写直接格式。
    """
    chapter_style: str = "1"
    section_style: str = "2"
    subsection_style: str = "3"
    body_style: str = "aff"
    direct_heading_format: bool = True
    restart_page_numbering: bool = False


EMERGENCY_PROFILE = V8Profile()
RISK_PROFILE = V8Profile(chapter_style="2", section_style="3", subsection_style="4",
                         body_style="1", direct_heading_format=True,
                         restart_page_numbering=True)
# 编制说明样稿与风险评估样稿同属标准报告版式（标题样式 2/3/4、正文样式 1），
# 独立声明便于样稿版式调整后只改这一处。
COMPILATION_NOTES_PROFILE = V8Profile(
    chapter_style="2", section_style="3", subsection_style="4",
    body_style="1", direct_heading_format=True, restart_page_numbering=True)
# 环境应急资源调查报告沿用标准报告版式（章/节/小节样式 2/3/4、正文样式 1，
# 正文页码从 1 起编），独立样稿与配置见 document_types。
RESOURCE_SURVEY_PROFILE = V8Profile(
    chapter_style="2", section_style="3", subsection_style="4",
    body_style="1", direct_heading_format=True, restart_page_numbering=True)
RENDER_PROFILES = {
    "v8": EMERGENCY_PROFILE,
    "v8-risk": RISK_PROFILE,
    "v8-compilation-notes": COMPILATION_NOTES_PROFILE,
    "v8-resource-survey": RESOURCE_SURVEY_PROFILE,
}


def render_profile_for(name: str | None) -> V8Profile:
    """Resolve a document registry ``render_profile`` to its V8Profile."""
    return RENDER_PROFILES.get(str(name or "v8"), EMERGENCY_PROFILE)


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def board_title(t: str) -> str:
    pr = '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/><w:b w:val="0"/><w:bCs w:val="0"/><w:color w:val="auto"/><w:kern w:val="44"/><w:sz w:val="44"/><w:szCs w:val="44"/>'
    return '<w:p><w:pPr><w:pStyle w:val="1"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def chapter_title(t: str, style: str = "1", direct: bool = True) -> str:
    if not direct:
        return ('<w:p><w:pPr><w:pStyle w:val="' + style + '"/><w:keepLines/></w:pPr>'
                '<w:r><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>')
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/><w:bCs w:val="0"/><w:color w:val="auto"/><w:spacing w:val="0"/><w:kern w:val="44"/><w:sz w:val="32"/><w:szCs w:val="28"/>'
    return '<w:p><w:pPr><w:pStyle w:val="' + style + '"/><w:keepLines/><w:spacing w:beforeLines="0" w:before="0" w:afterLines="0" w:after="0" w:line="360" w:lineRule="auto"/><w:jc w:val="left"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def special_title(t: str, style: str = "1", direct: bool = True) -> str:
    return chapter_title(t, style, direct)


def section_title(t: str, style: str = "2", direct: bool = True) -> str:
    if not direct:
        return ('<w:p><w:pPr><w:pStyle w:val="' + style + '"/></w:pPr>'
                '<w:r><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>')
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/><w:b w:val="0"/><w:bCs w:val="0"/><w:spacing w:val="0"/><w:sz w:val="28"/><w:szCs w:val="28"/>'
    return '<w:p><w:pPr><w:pStyle w:val="' + style + '"/><w:spacing w:before="0" w:after="0" w:line="360" w:lineRule="auto"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def subsection_title(t: str, style: str = "3", direct: bool = True) -> str:
    if not direct:
        return ('<w:p><w:pPr><w:pStyle w:val="' + style + '"/></w:pPr>'
                '<w:r><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>')
    pr = '<w:rFonts w:eastAsia="黑体"/><w:b w:val="0"/><w:sz w:val="24"/><w:szCs w:val="24"/>'
    return '<w:p><w:pPr><w:pStyle w:val="' + style + '"/><w:adjustRightInd w:val="0"/><w:spacing w:before="0" w:after="0" w:line="360" w:lineRule="auto"/><w:textAlignment w:val="baseline"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def disposal_title(t: str) -> str:
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman" w:hint="eastAsia"/><w:spacing w:val="6"/>'
    return '<w:p><w:pPr><w:pStyle w:val="2"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def caption(t: str) -> str:
    pr = '<w:rFonts w:eastAsia="宋体"/><w:b/><w:bCs/><w:sz w:val="24"/><w:szCs w:val="24"/>'
    return '<w:p><w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:jc w:val="center"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def table_title(t: str) -> str:
    return caption(t)


def figure_title(t: str) -> str:
    return caption(t)


def _inline_runs(t: str, pr: str) -> str:
    """Text runs plus native equations for ``$...$`` spans in one paragraph."""
    parts = []
    for kind, value in split_math(t):
        if kind == "math":
            parts.append(latex_to_omml(value))
        elif value:
            parts.append('<w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">'
                         + esc(value) + '</w:t></w:r>')
    return "".join(parts)


def body_text(t: str, style: str = "aff") -> str:
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman" w:cs="Times New Roman"/><w:color w:val="auto"/><w:sz w:val="24"/><w:szCs w:val="24"/>'
    return '<w:p><w:pPr><w:pStyle w:val="' + style + '"/><w:spacing w:before="0" w:beforeAutospacing="0" w:after="0" w:afterAutospacing="0" w:line="360" w:lineRule="auto"/><w:ind w:firstLineChars="200" w:firstLine="480"/><w:jc w:val="both"/><w:rPr>' + pr + '</w:rPr></w:pPr>' + _inline_runs(t, pr) + '</w:p>'


def math_paragraph(omml: str, label: str = "", style: str = "aff") -> str:
    """Centered equation paragraph used for standalone formula lines."""
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/><w:sz w:val="24"/><w:szCs w:val="24"/>'
    label_run = ('<w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">'
                 + esc(label) + '</w:t></w:r>') if label else ""
    return ('<w:p><w:pPr><w:pStyle w:val="' + style + '"/>'
            '<w:spacing w:before="60" w:after="60" w:line="360" w:lineRule="auto"/>'
            '<w:jc w:val="center"/><w:rPr>' + pr + '</w:rPr></w:pPr>'
            + label_run + omml + '</w:p>')


def figure_placeholder(t: str) -> str:
    pr = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/><w:b w:val="0"/><w:color w:val="auto"/>'
    return '<w:p><w:pPr><w:pStyle w:val="aff"/><w:spacing w:before="0" w:after="0" w:line="360" w:lineRule="auto"/><w:jc w:val="center"/><w:rPr>' + pr + '</w:rPr></w:pPr><w:r><w:rPr>' + pr + '</w:rPr><w:t xml:space="preserve">' + esc(t) + '</w:t></w:r></w:p>'


def _strip_markdown_bold(text: str) -> str:
    """Table cells are plain text; drop Markdown bold markers left by the model."""
    return re.sub(r"\*\*(.+?)\*\*", r"\1", str(text or "")).replace("**", "")


def table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    rows = [[_strip_markdown_bold(cell) for cell in row]
            for row in normalize_rows(rows)]
    ncol = len(rows[0])
    widths = allocate_content_tw(rows)
    font_val = font_half_points(ncol)
    grid = table_grid_xml(widths)
    trs = []
    for ri, row in enumerate(rows):
        tcs = []
        for ci, cell in enumerate(row):
            text = str(cell or "")
            numeric = bool(text) and re.fullmatch(
                r"[\d./%（）()、\-—－~～]+", text.replace("\n", "")) is not None
            centered = ri == 0 or not text.strip() or numeric or len(text) <= 15
            bold = "<w:b/>" if ri == 0 else '<w:b w:val="0"/>'
            rpr = ('<w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体" w:hAnsi="Times New Roman"/>'
                   + bold + f'<w:sz w:val="{font_val}"/><w:szCs w:val="{font_val}"/>')
            tcw = '<w:tcW w:type="dxa" w:w="%d"/>' % widths[ci]
            align = "center" if centered else "left"
            tcs.append(
                '<w:tc><w:tcPr>' + tcw +
                '<w:tcBorders>'
                '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
                '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
                '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
                '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
                '</w:tcBorders><w:vAlign w:val="center"/></w:tcPr>'
                '<w:p><w:pPr><w:spacing w:before="30" w:after="30" w:line="288" w:lineRule="auto"/><w:jc w:val="' + align + '"/><w:rPr>' + rpr + '</w:rPr></w:pPr>'
                + _inline_runs(text, rpr) + '</w:p></w:tc>'
            )
        trpr = "<w:trPr><w:cantSplit/>" + ("<w:tblHeader/>" if ri == 0 else "") + "</w:trPr>"
        trs.append("<w:tr>" + trpr + "".join(tcs) + "</w:tr>")
    return (
        '<w:tbl>' + table_properties_xml(widths) + grid
        + "".join(trs) + "</w:tbl>"
    )


HANDLER = {
    "板块标题": board_title,
    "章标题": chapter_title,
    "专项标题": special_title,
    "节标题": section_title,
    "小节标题": subsection_title,
    "处置方案标题": disposal_title,
    "表题": table_title,
    "图题": figure_title,
    "图件": figure_placeholder,
}


# 已知语义标签：与 app.exports.docx 的标签集合保持一致，行首和行尾都识别。
_KNOWN_TAGS = {*HANDLER, "正文"}
# 模型偶尔写成〔三级标题〕这类渲染器不认识的层级：按序号映射到已有层级。
_TAG_ALIASES = {"一级标题": "章标题", "二级标题": "节标题", "三级标题": "小节标题",
                "四级标题": "小节标题", "五级标题": "小节标题", "六级标题": "小节标题"}


def _canonical(tag: str) -> str:
    return _TAG_ALIASES.get(tag, tag)


def _split_tag(line: str) -> tuple[str | None, str]:
    """取行首或行尾的〔层级〕标签，返回 (标签, 去除标签后的正文)。"""
    level = None
    prefix = re.match(r"^〔([^〕]+)〕\s*", line)
    candidate = _canonical(prefix.group(1).strip()) if prefix else ""
    if prefix and candidate in _KNOWN_TAGS:
        level = candidate
        line = line[prefix.end():].strip()
    suffix = re.search(r"〔([^〕]+)〕\s*$", line)
    if suffix:
        level = level or suffix.group(1).strip()
        line = line[: suffix.start()].strip()
    return level, line.strip()


def _build_body_inner(lines: list[str], profile: V8Profile = EMERGENCY_PROFILE) -> str:
    handlers = {
        "板块标题": board_title,
        "章标题": lambda t: chapter_title(t, profile.chapter_style, profile.direct_heading_format),
        "专项标题": lambda t: special_title(t, profile.chapter_style, profile.direct_heading_format),
        "节标题": lambda t: section_title(t, profile.section_style, profile.direct_heading_format),
        "小节标题": lambda t: subsection_title(t, profile.subsection_style, profile.direct_heading_format),
        "处置方案标题": disposal_title,
        "表题": table_title,
        "图题": figure_title,
        "图件": figure_placeholder,
    }
    structural_levels = {"板块标题", "章标题", "专项标题", "节标题", "小节标题", "处置方案标题"}
    out = []
    last_heading = None
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        i += 1
        if not stripped or stripped.startswith(">") or set(stripped) == {"-"}:
            continue
        if stripped.startswith("|"):
            rows = []
            while i <= len(lines):
                row = lines[i - 1].strip()
                if not row.startswith("|"):
                    # 表格后的第一行不是表格行时，把这一行还给外层循环；
                    # 否则“表格后紧跟标题/正文且无空行”会丢掉该行（如 8.2）。
                    i -= 1
                    break
                i += 1
                if not set(row.replace("|", "").replace("-", "").replace(":", "").strip()):
                    continue
                rows.append([c.strip() for c in row.strip("|").split("|")])
            out.append(table(rows))
            last_heading = None
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        level, text = _split_tag(heading.group(2).strip() if heading else stripped)
        if text and not heading and level in (None, "正文"):
            parsed = formula_line(text)
            if parsed is not None:
                label, omml = parsed
                out.append(math_paragraph(omml, label, profile.body_style))
                last_heading = None
                continue
        fn = handlers.get(level)
        if text:
            if fn and level in structural_levels:
                key = (level, text)
                if key == last_heading:
                    # 规划结果偶发连续重复同一章/节标题；保留第一次，避免目录重复。
                    continue
                last_heading = key
            else:
                last_heading = None
            out.append(fn(text) if fn else body_text(text, profile.body_style))
    return "".join(out)


# 目录（toc 1 / toc 2）样式修正：把样稿里目录条目的「固定格式」写进样式本身，
# 使 Word 里「更新整个目录」后行距/制表位/字体不再回退到默认值。
_TOC_STYLE_FIXES = (
    # toc 1：页码制表位 9540 -> 9070；保留段前段后 6pt，行距改为固定 15pt
    (
        '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9540"/></w:tabs><w:spacing w:before="120" w:after="120"/>',
        '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9070"/></w:tabs><w:spacing w:before="120" w:after="120" w:line="300" w:lineRule="exact"/>',
    ),
    # toc 1：去掉全部大写
    (
        '<w:b/><w:bCs/><w:caps/><w:sz w:val="28"/>',
        '<w:b/><w:bCs/><w:sz w:val="28"/>',
    ),
    # toc 2：页码制表位 9520 -> 9070；1.5 倍行距 -> 固定行距 15pt
    (
        '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9520"/></w:tabs><w:spacing w:line="360" w:lineRule="auto"/>',
        '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9070"/></w:tabs><w:spacing w:line="300" w:lineRule="exact"/>',
    ),
    # toc 2：西文字体 仿宋_GB2312 -> Times New Roman；去掉小型大写
    (
        '<w:rFonts w:ascii="仿宋_GB2312"/><w:smallCaps/><w:sz w:val="24"/>',
        '<w:rFonts w:ascii="Times New Roman"/><w:sz w:val="24"/>',
    ),
)


def _patch_toc_styles(styles_xml: str) -> str:
    """把目录固定格式写进 toc 1 / toc 2 样式。"""
    for old, new in _TOC_STYLE_FIXES:
        styles_xml = styles_xml.replace(old, new)
    return styles_xml


def _fill_placeholders(data: bytes, values: dict[str, str]) -> bytes:
    """替换跨 Word run 的占位符，保留各 run 格式；替换值只处理一次。"""
    try:
        root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        raise ValueError('V8 样稿 XML 损坏') from exc
    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    paragraphs = list(root.iter(ns + 'p'))
    groups = [[node for node in p.iter(ns + 't')
               if next(node.iterancestors(ns + 'p'), None) is p] for p in paragraphs]
    if not paragraphs:  # core.xml 等文档属性中的文本节点
        groups = [[node] for node in root.iter() if len(node) == 0 and node.text]
    pattern = re.compile('|'.join(re.escape(token) for token in values))
    for nodes in groups:
        text = ''.join(node.text or '' for node in nodes)
        matches = list(pattern.finditer(text))
        if not matches:
            continue
        spans, offset = [], 0
        for node in nodes:
            end = offset + len(node.text or '')
            spans.append((node, offset, end))
            offset = end
        for match in reversed(matches):
            affected = [(node, start, end) for node, start, end in spans
                        if start < match.end() and end > match.start()]
            for index, (node, start, end) in enumerate(affected):
                prefix = (node.text or '')[:max(0, match.start() - start)] if index == 0 else ''
                suffix = (node.text or '')[match.end() - start:] if index == len(affected) - 1 else ''
                node.text = prefix + (values[match.group()] if index == 0 else '') + suffix
                # 仅 WordprocessingML 的 w:t 需要 xml:space；core.xml 等文档属性
                # 的元素不在该架构内，写入 xml:space 会让 Word 判定 docx 损坏。
                if node.tag == ns + 't':
                    node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    return etree.tostring(root, encoding='utf-8', xml_declaration=True)


def _drop_redundant_section_page_breaks(document_xml: str) -> str:
    """节分隔段里再写分页符会多出空白页；nextPage 节本身已换页。"""
    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    root = etree.fromstring(document_xml.encode('utf-8'))
    changed = False
    for paragraph in root.iter(ns + 'p'):
        section = paragraph.find(ns + 'pPr/' + ns + 'sectPr')
        if section is None:
            continue
        section_type = section.find(ns + 'type')
        if section_type is not None and section_type.get(ns + 'val') == 'continuous':
            continue
        for br in paragraph.findall('.//' + ns + 'br'):
            if br.get(ns + 'type') == 'page':
                br.getparent().remove(br)
                changed = True
    if not changed:
        return document_xml
    return etree.tostring(root, xml_declaration=True, encoding='UTF-8',
                          standalone=True).decode('utf-8')


def _ensure_decimal_page_start(sect_xml: str) -> str:
    """正文节从 1 开始用阿拉伯数字编号；TOC 域更新后页码才与正文一致。"""
    sect_xml = re.sub(r'<w:pgNumType\b[^>]*/>', '', sect_xml, count=1)
    tag = '<w:pgNumType w:fmt="decimal" w:start="1"/>'
    for anchor in ('<w:cols', '<w:docGrid'):
        index = sect_xml.find(anchor)
        if index >= 0:
            return sect_xml[:index] + tag + sect_xml[index:]
    return sect_xml.replace('</w:sectPr>', tag + '</w:sectPr>', 1)


def _page_footer(zin: zipfile.ZipFile) -> tuple[str | None, str | None]:
    """找样稿中带 PAGE 域的页脚；返回 (关系 Id, 部件名)。"""
    import posixpath
    try:
        rels = etree.fromstring(zin.read('word/_rels/document.xml.rels'))
    except KeyError:
        return None, None
    for rel in rels:
        if not (rel.get('Type') or '').endswith('/footer'):
            continue
        target = rel.get('Target') or ''
        part = posixpath.normpath(posixpath.join('word', target)).lstrip('/')
        try:
            footer = zin.read(part)
        except KeyError:
            continue
        if b'PAGE' in footer:
            return rel.get('Id'), part
    return None, None


def _page_footer_xml() -> bytes:
    """正文页脚：居中的 PAGE 域，不用浮动文本框，避免页码不随页更新。"""
    rpr = ('<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
           'w:eastAsia="宋体"/><w:sz w:val="21"/><w:szCs w:val="21"/></w:rPr>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:p><w:pPr><w:jc w:val="center"/>' + rpr + '</w:pPr>'
        '<w:r>' + rpr + '<w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r>' + rpr + '<w:instrText xml:space="preserve"> PAGE  \\* MERGEFORMAT </w:instrText></w:r>'
        '<w:r>' + rpr + '<w:fldChar w:fldCharType="separate"/></w:r>'
        '<w:r>' + rpr + '<w:t>1</w:t></w:r>'
        '<w:r>' + rpr + '<w:fldChar w:fldCharType="end"/></w:r>'
        '</w:p></w:ftr>'
    ).encode('utf-8')


def _ensure_body_page_footer(sect_xml: str, rel_id: str) -> str:
    """正文节引用带 PAGE 的页脚，并去掉同类型旧引用。"""
    sect_xml = re.sub(
        r'<w:footerReference\b[^>]*w:type="default"[^>]*/>', '', sect_xml, count=1)
    ref = f'<w:footerReference w:type="default" r:id="{rel_id}"/>'
    index = sect_xml.find('<w:pgSz')
    if index >= 0:
        return sect_xml[:index] + ref + sect_xml[index:]
    return sect_xml.replace('</w:sectPr>', ref + '</w:sectPr>', 1)


def _render_docx(markdown: str, template_path: Path, values: dict[str, str],
                 profile: V8Profile = EMERGENCY_PROFILE) -> bytes:
    body_inner = _build_body_inner(markdown.splitlines(), profile)

    with zipfile.ZipFile(template_path) as zin:
        tdoc = _fill_placeholders(zin.read("word/document.xml"), values).decode("utf-8")
        if profile.restart_page_numbering:
            tdoc = _drop_redundant_section_page_breaks(tdoc)
            footer_rel, footer_part = _page_footer(zin)
        else:
            footer_rel, footer_part = None, None
        first1 = re.search(
            r'<w:p\b[^>]*>(?:(?!</w:p>).)*?<w:pStyle w:val="'
            + re.escape(profile.chapter_style) + r'"', tdoc, re.S)
        if not first1:
            raise ValueError(
                f"样稿中未找到第一个章标题（pStyle={profile.chapter_style}），无法定位内容正文区起点")
        last_sect = tdoc.rfind("<w:sectPr")
        if last_sect < 0:
            raise ValueError("样稿中未找到 sectPr")
        tail = tdoc[last_sect:]
        if profile.restart_page_numbering:
            tail = _ensure_decimal_page_start(tail)
            if footer_rel:
                tail = _ensure_body_page_footer(tail, footer_rel)
        newdoc = tdoc[: first1.start()] + body_inner + tail

        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "word/document.xml":
                    data = newdoc.encode("utf-8")
                elif footer_part and item.filename == footer_part:
                    data = _page_footer_xml()
                elif item.filename == "word/styles.xml":
                    data = _patch_toc_styles(data.decode("utf-8")).encode("utf-8")
                elif re.fullmatch(r'word/(?:header|footer)\d*\.xml', item.filename) or item.filename == 'docProps/core.xml':
                    data = _fill_placeholders(data, values)
                zout.writestr(item, data)
    return output.getvalue()


def render_bytes(markdown: str, template_path: str | Path, *, title: str | None = None,
                 company_name: str | None = None, plan_version: str | None = None,
                 compilation_date: str | None = None,
                 profile: V8Profile = EMERGENCY_PROFILE,
                 standard_report: dict | None = None,
                 fill: dict | None = None, expected_m: dict | None = None) -> bytes:
    """把内容渲染进 V8 样稿，返回 docx 字节；样稿只读。"""
    from app.exports.cleanup import clean_docx, strip_empty_tables
    from app.standard_blocks.parser import prepare_standard_export
    from app.standard_blocks.insert import insert_standard_tables
    markdown = strip_empty_tables(markdown)
    markdown, prepared_report = prepare_standard_export(
        markdown, require_pending_m=True, allow_numeric_m=bool(fill))
    template = Path(template_path)
    if not template.is_file():
        raise FileNotFoundError(f"V8 样稿文件不存在：{template}")
    if not company_name and title and title.endswith('突发环境事件应急预案'):
        company_name = title.removesuffix('突发环境事件应急预案').strip() or None
    values = {'{{企业名称}}': company_name or '待填写',
              '{{标题}}': title or ((company_name or '') + '突发环境事件应急预案'),
              '{{版本号}}': plan_version or '待填写', '{{编制日期}}': compilation_date or '待填写'}
    data = clean_docx(_render_docx(markdown, template, values, profile))
    data, insertion_report = insert_standard_tables(
        data, fill=fill, expected_m=expected_m)
    if standard_report is not None:
        standard_report.update(prepared_report | insertion_report)
    return data


def normalize_heading_tags(markdown: str, *, chapter_levels=(1, 2), section_levels=(3,),
                           subsection_levels=(4, 5, 6)) -> str:
    """把 Markdown 井号标题转成〔章标题/节标题/小节标题〕，已有层级标签的行不动。

    风险评估等文档正文用 ``## 1 前言`` 这类标题，而 V8 只认〔层级〕标签；
    渲染前统一转换，避免标题被当成正文段落。
    """
    mapping = {}
    mapping.update({n: "章标题" for n in chapter_levels})
    mapping.update({n: "节标题" for n in section_levels})
    mapping.update({n: "小节标题" for n in subsection_levels})
    out = []
    for line in markdown.splitlines():
        match = re.match(r"^(#{1,6})\s+(.*)$", line)
        if match and not _has_heading_tag(match.group(2)):
            tag = mapping.get(len(match.group(1)))
            out.append(f"〔{tag}〕{match.group(2).strip()}" if tag else line)
        else:
            out.append(line)
    return "\n".join(out)


def _has_heading_tag(text: str) -> bool:
    prefix = re.match(r"^〔([^〕]+)〕\s*", text)
    if prefix and _canonical(prefix.group(1).strip()) in _KNOWN_TAGS:
        return True
    suffix = re.search(r"〔([^〕]+)〕\s*$", text)
    return bool(suffix and _canonical(suffix.group(1).strip()) in _KNOWN_TAGS)


_REUSE_PLACEHOLDER_RE = re.compile(r"【[^】]*复用表[^】]*】")
_STANDARD_TABLE_PLACEHOLDER_RE = re.compile(r"【标准表\s*[：:]\s*B-T\d+\s*】")
# 复合表内部的分块小标题（如「**（一）企事业单位基本信息**」）：表题与第一张
# 子表之间隔着这类小标题，识别表题时应跳过，不能把它当成表题或丢失表号。
_SUB_BLOCK_LABEL = re.compile(
    r"^(?:\*\*|__)?\s*[（(][一二三四五六七八九十\d]+[）)]\s*[^。；;|]{1,40}?\s*(?:\*\*|__)?$")


def normalize_table_captions(markdown: str, *, correct_refs: bool = False) -> str:
    """清洗紧邻表格上方的表题，并按所在章节重新编号。

    ``correct_refs=True`` 时先修正指向不存在表号的引用；无法唯一确定时
    抛出 ``TableReferenceError``，避免导出一份指向错误表格的正文。

    模型常输出 ``**表3.1-1 …**``、``表5.1-1 …〔表题〕a`` 或
    ``**第3章 …一览表**`` 这类不规范表题：去掉加粗和多余标签，
    缺号表题按当前章节补号，原有编号也按出现顺序重排，并同步正文引用。
    只处理表格正上方的行，避免把“表5.5-1所列……”这类正文误判为表题。
    章节/节的识别与 _build_body_inner 一致，兼容行首、行尾层级标签及 Markdown 井号标题。
    """
    if correct_refs:
        from app.table_refs import TableReferenceError, correct_table_references
        markdown, _ref_corrections, ref_unresolved = correct_table_references(markdown)
        if ref_unresolved:
            detail = '；'.join(
                f"{item['reference']}（{item['sentence'][:30]}）"
                for item in ref_unresolved[:3])
            raise TableReferenceError('表号引用无法自动修正：' + detail)
    lines = markdown.splitlines()
    caption_indexes: list[int] = []
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        if index and lines[index - 1].strip().startswith("|"):
            continue
        probe = index - 1
        while probe >= 0 and (not lines[probe].strip()
                              or _SUB_BLOCK_LABEL.fullmatch(lines[probe].strip())):
            probe -= 1
        if probe >= 0 and "|" not in lines[probe]:
            caption_indexes.append(probe)
    # 复用表占位符也是表格，其表题必须与原生表共用同一套编号；否则原生表
    # 会从 -1 重新开始，与占位符已占的表号撞车。
    for index, line in enumerate(lines):
        if not (_REUSE_PLACEHOLDER_RE.search(line)
                or _STANDARD_TABLE_PLACEHOLDER_RE.search(line)):
            continue
        probe = index - 1
        while probe >= 0 and (not lines[probe].strip()
                              or _SUB_BLOCK_LABEL.fullmatch(lines[probe].strip())):
            probe -= 1
        if probe >= 0 and "|" not in lines[probe] and lines[probe].strip():
            caption_indexes.append(probe)
    caption_indexes = sorted(set(caption_indexes))
    if not caption_indexes:
        return markdown

    chapter = section = ""
    counters: dict[str, int] = {}
    mapping: dict[str, str] = {}
    captions = set(caption_indexes)
    for index, line in enumerate(lines):
        text = line.strip()
        # 复合表分块小标题（**（一）…**）去掉加粗标记，避免 Word 直出星号。
        if _SUB_BLOCK_LABEL.fullmatch(text) and ("**" in text or "__" in text):
            text = re.sub(r"\*\*|__", "", text).strip()
            lines[index] = text
        # 与 _build_body_inner 使用同一套标题解析：既认行首标签，也认
        # “### 5.1 …〔节标题〕”这种行尾标签。只认行首标签时，重生成章节
        # 若把标签写在行尾，section 会丢失，表号退化为“章-序号”。
        heading = re.match(r"^(#{1,6})\s+(.*)$", text)
        level, body = _split_tag(heading.group(2).strip() if heading else text)
        # Chapter 7 subheadings can appear without their 7.1/7.2 parent.
        # Their tables still belong to the parent's numbering scope.
        numbered_heading = re.match(r"^(\d+(?:\.\d+)*)(?:\s+|$)", body)
        if numbered_heading and index not in captions and (
                heading or level in {"章标题", "专项标题", "板块标题", "节标题", "小节标题"}
                or (level is None and numbered_heading.group(1).startswith("7."))):
            parts = numbered_heading.group(1).split(".")
            chapter = parts[0]
            section = ".".join(parts[:2]) if len(parts) > 1 else ""
            continue
        if level in ("章标题", "专项标题", "板块标题"):
            match = re.match(r"^(\d+)", body)
            if match:
                chapter, section = match.group(1), ""
            continue
        if level == "节标题":
            match = re.match(r"^(\d+(?:\.\d+))", body)
            if match:
                section = match.group(1)
            continue
        if index not in captions:
            continue
        raw = line
        tagged = "〔表题〕" in raw
        text = re.sub(r"\*\*", "", raw).strip()
        text = re.sub(r"〔表题〕\s*[A-Za-z]?", "", text).strip()
        chapter_prefix = re.match(r"^第\s*\d+\s*章\s*(.*)$", text)
        if chapter_prefix:
            text = chapter_prefix.group(1).strip()
        if not text or text.endswith(("。", "；", ";", ".")):
            continue
        numbered = re.match(
            r"^表\s*(\d+(?:\s*[.\-－—]\s*\d+)*"
            r"|[XxＸｘ]\s*[-－—]\s*(?:[YyＹｙ]|\d+))\s*(.*)$", text)
        if not numbered and not (tagged or chapter_prefix or text.startswith("表")):
            continue
        title = numbered.group(2).strip() if numbered else text
        old = re.sub(r"\s+", "", numbered.group(1)) if numbered else ""
        old = old.replace("－", "-").replace("—", "-")
        # ``表X-Y`` is the placeholder and has no stable old number; ``表X-1``
        # is a model-instantiated placeholder that still maps from its caption
        # to the section number so prose references stay in sync.
        if old and not old[0].isdigit() and not re.match(r"^[Xx]-", old):
            old = ""
        if not title or (not section and not chapter):
            continue
        scope = section or chapter
        counters[scope] = counters.get(scope, 0) + 1
        new = f"{scope}-{counters[scope]}"
        if old and old != new:
            mapping.setdefault(old, new)
        lines[index] = f"表{new} {title}〔表题〕"

    if mapping:
        keys = sorted(mapping, key=len, reverse=True)
        pattern = re.compile(r"表\s*(" + "|".join(
            re.escape(key).replace(r"\-", "[-－—]") for key in keys)
            + r")(?![\d.\-－—])")

        def replace(match):
            key = match.group(1).replace("－", "-").replace("—", "-")
            return "表" + mapping[key]

        lines = [line if index in caption_indexes else pattern.sub(replace, line)
                 for index, line in enumerate(lines)]
    return "\n".join(lines)


def title_without_company(title: str | None, company_name: str | None) -> str | None:
    """封面和页眉已有公司名时，标题不要再重复公司前缀。"""
    if title and company_name:
        prefix = company_name.strip()
        if prefix and title.startswith(prefix):
            rest = title[len(prefix):].strip()
            if rest:
                return rest
    return title


_CN_DIGITS = "〇一二三四五六七八九"


def chinese_month(value: date | None = None) -> str:
    """把日期转成封面常用的“二〇二六年十一月”。"""
    value = value or date.today()
    year = "".join(_CN_DIGITS[int(char)] for char in str(value.year))
    if value.month == 10:
        month = "十"
    elif value.month > 10:
        month = "十" + _CN_DIGITS[value.month - 10]
    else:
        month = _CN_DIGITS[value.month]
    return f"{year}年{month}月"


def validate_template_outputs(template_path: Path, *output_paths: Path) -> None:
    """禁止输出覆盖通用模板，包括相对路径别名、符号链接和硬链接。"""
    template = Path(template_path)
    for path in output_paths:
        output = Path(path)
        if output.resolve() == template.resolve() or (
                output.exists() and template.exists() and output.samefile(template)):
            raise ValueError('输出路径不能指向 V8 通用模板；请选择独立的输出文件')


def render(md_path: Path, out_path: Path, template_path: Path, *, title: str | None = None,
           company_name: str | None = None, plan_version: str | None = None,
           compilation_date: str | None = None) -> None:
    """把内容 .md 渲染进 V8 样稿，写 out_path；样稿只读。"""
    validate_template_outputs(template_path, out_path)
    Path(out_path).write_bytes(render_bytes(Path(md_path).read_text(encoding="utf-8"), template_path,
        title=title, company_name=company_name, plan_version=plan_version, compilation_date=compilation_date))
