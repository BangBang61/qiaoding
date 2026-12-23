"""Final DOCX cleanup, after rendering and optional figure/table insertion.

Standalone usage: python -m app.exports.cleanup input.docx output.docx
KB markers and 编制依据 legal-list formatting are cleaned; source artifacts stay untouched.
"""
import argparse
from difflib import SequenceMatcher
import io
import logging
from pathlib import Path
import re
import zipfile

from lxml import etree

from app.exports.table_layout import table_geometry_issues

_LOG = logging.getLogger(__name__)


# Models occasionally emit full-width 〔〕 around citation ids; strip both forms.
# 阶段12按专项方向检索时编号形如 KB12-7691b1dd-01（含8位方向哈希）。
_KB_MARKER = re.compile(r'[\[〔【]KB[0-9]+(?:-[A-Za-z0-9]+)*-[0-9]{2}[\]〕】]')
_EF_MARKER = re.compile(r'[\[〔]EF-(?:EF-)?(?:[a-f0-9]{32}|calc-source-[a-f0-9]{24})[\]〕]')
_REQUIREMENT_GAP = re.compile(r'待补[:：]\s*req-[a-f0-9]{24,64}\b')
_REQUIREMENT_ID = re.compile(r'\breq-[a-f0-9]{24,64}\b')
# 正式文稿策略：不保留审核痕迹（待核实/待补充/来源资料等）。
_REVIEW_TRACE = re.compile(
    r'待[^。；，]{0,20}核实|待补充|待补|来源资料|来源记载|待人工审核|需进一步明确'
    r'|本项资料待补充|材料缺项|人工核实|需核实|须核实后使用|逐一核实'
    r'|来源网址|编写资料包|查询日期|待审定|来源于|原表题|资料时间|历史资料'
    r'|进一步明确|资料记载|缺项')
_REVIEW_PAREN = re.compile(r'[（(]([^（）()]*)[）)]')
# 「发现的问题」等表格列里的“需核实”是问题描述，不是待核实审核痕迹。
_REVIEW_TRACE_KEEP_NEED = re.compile(_REVIEW_TRACE.pattern.replace('|需核实', ''))
_MECHANISM_LINE = re.compile(r'^\s*〔参考资料未采用〕')
_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_LEGAL_ITEM = re.compile(
    r'^\s*(?:[（(]\s*(\d+)\s*[）)]|(\d+)\s*[）).、．])\s*《([^》]+)》(.*)$')
# 应急预案在 1.2、风险评估在 2.2 输出「编制依据」，统一按同一规则规范化其条目。
_LEGAL_BASIS_HEADING = re.compile(r'^(\d+)\.2\s*编制依据$')
_LEGAL_BASIS_SUBHEADING = re.compile(r'^(\d+)\.2\.\d+\s*')
# 离开「编制依据」所在小节：其他 x.y 标题或新的章标题。
_LEGAL_BASIS_BOUNDARY = re.compile(
    r'^(?:\d+\.(?!2(?:\.|\s|$))\d+\s|第[一二三四五六七八九十\d]+章)')
# 空表清洗：只有占位符（空、横线、斜杠）的单元格不算数据。
_PLACEHOLDER_CELL = re.compile(r'^[\s\-－—–−─_＿/／]*$')
_TABLE_CAPTION = re.compile(
    r'^表\s*(?P<number>\d+(?:[.\-－—–]\d+)*|[XxＸｘ]\s*[-－—–]\s*(?:[YyＹｙ]|\d+))')
_TABLE_REF = re.compile(r'表\s*(?P<number>\d+(?:\s*[.\-－—–]\s*\d+)+)')
_CAPTION_LINE = re.compile(
    r'^(?P<prefix>\s*(?:\*\*)?表\s*)(?P<number>\d+(?:\s*[.\-－—–]\s*\d+)+)(?P<rest>.*)$')
_DASH_TABLE = str.maketrans({'－': '-', '—': '-', '–': '-'})
_TABLE_PLACEHOLDER = re.compile(r'【(?:复用表|标准表)')
# 复合表内部的分块小标题（如「**（一）企事业单位基本信息**」）：表题与其
# 第一张子表之间可能隔着这类小标题，判断表题/空表时须跳过它们。
_SUB_BLOCK_LABEL = re.compile(
    r'^(?:\*\*|__)?\s*[（(][一二三四五六七八九十\d]+[）)]\s*[^。；;|]{1,40}?\s*(?:\*\*|__)?$')
_EXPLICIT_NONE = frozenset({'无', '暂无', '不涉及'})


def _is_sub_block_label(text: str) -> bool:
    return bool(_SUB_BLOCK_LABEL.fullmatch(str(text or '').strip()))


def _node_text(node) -> str:
    return ''.join(text.text or '' for text in node.iter(_W + 't'))


def _is_placeholder_cell(text: str) -> bool:
    return bool(_PLACEHOLDER_CELL.fullmatch(str(text or '').replace('**', '').strip()))


def _normalize_table_number(value: str) -> str:
    return re.sub(r'\s+', '', str(value or '')).translate(_DASH_TABLE)


def _table_scope(number: str) -> str:
    """表号所属编号域：``7.1-2`` -> ``7.1``；``3-1`` -> ``3``。"""
    return number.rsplit('-', 1)[0] if '-' in number else number


def _caption_number(text: str) -> str | None:
    """从表题段提取可引用的数字表号（如 3.1-1）；占位号 X-Y 不参与引用重定向。"""
    plain = re.sub(r'〔[^〕]*〕', '', str(text or '').replace('**', '')).strip()
    match = _TABLE_CAPTION.match(plain)
    if not match:
        return None
    number = _normalize_table_number(match.group('number'))
    if not number or not number[0].isdigit() or not any(ch in number for ch in '.-'):
        return None
    return number


def _is_table_caption(text: str) -> bool:
    """识别紧邻表格上方的表题段（去掉〔表题〕等排版标签后匹配）。"""
    plain = re.sub(r'〔[^〕]*〕', '', str(text or '').replace('**', '')).strip()
    if not plain or len(plain) > 120 or '。' in plain:
        return False
    return bool(_TABLE_CAPTION.match(plain))


def _rewrite_table_refs(text: str, removed: set[str], mapping: dict[str, str]) -> str:
    """改写正文引用：指向被删空表的表号 -> “相关资料”，重排后的表号 -> 新表号。"""
    if (not removed and not mapping) or '表' not in text:
        return text

    def replace(match):
        number = _normalize_table_number(match.group('number'))
        if number in removed:
            return '相关资料'
        if number in mapping:
            return '表' + mapping[number]
        return match.group(0)

    return _TABLE_REF.sub(replace, text)


def _is_header_row(row) -> bool:
    properties = row.find(_W + 'trPr')
    return properties is not None and properties.find(_W + 'tblHeader') is not None


def _row_has_data(row) -> bool:
    cells = row.findall(_W + 'tc')
    return any(not _is_placeholder_cell(_node_text(cell)) for cell in cells)


def _is_empty_table(table) -> bool:
    """表头下没有任何含实质内容的行：仅有表头、数据行全空或全为占位符。"""
    rows = table.findall(_W + 'tr')
    if not rows:
        return True
    if any(_is_header_row(row) for row in rows):
        data_rows = [row for row in rows if not _is_header_row(row)]
    else:
        # 渲染器生成的表格首行都是表头（基础导出的 python-docx 表不带 tblHeader）。
        data_rows = rows[1:]
    return not any(_row_has_data(row) for row in data_rows)


def _remove_empty_table(table) -> str | None:
    """删除空表及其紧邻上方的表题段，返回被删表题的数字表号（如有）。"""
    parent = table.getparent()
    if parent is None:
        return None
    previous = table.getprevious()
    while previous is not None and previous.tag == _W + 'p' and not _node_text(previous).strip():
        previous = previous.getprevious()
    parent.remove(table)
    if (previous is not None and previous.tag == _W + 'p'
            and _is_table_caption(_node_text(previous))):
        number = _caption_number(_node_text(previous))
        caption_parent = previous.getparent()
        if caption_parent is not None:
            caption_parent.remove(previous)
        return number
    return None


def _paragraph_nodes(paragraph):
    return [node for node in paragraph.iter(_W + 't')
            if next(node.iterancestors(_W + 'p'), None) is paragraph]


def _paragraph_text(paragraph) -> str:
    return ''.join(node.text or '' for node in _paragraph_nodes(paragraph))


def _table_anchor_after(paragraph):
    """表题段后紧跟的表格块：原生表，或尚未展开的复用表/标准表占位段。"""
    sibling = paragraph.getnext()
    while (sibling is not None and sibling.tag == _W + 'p'
           and not _node_text(sibling).strip()):
        sibling = sibling.getnext()
    if sibling is None:
        return False
    if sibling.tag == _W + 'tbl':
        return True
    if sibling.tag == _W + 'p' and _TABLE_PLACEHOLDER.search(_node_text(sibling)):
        return True
    return False


def _sync_docx_table_numbers(root, removed: set[str]) -> bool:
    """删表后重排同一部件内的剩余表号，并同步更新表题和正文引用。"""
    changed = False
    paragraphs = list(root.iter(_W + 'p'))
    captions = []  # (paragraph, text, old_number, match)
    for paragraph in paragraphs:
        text = _paragraph_text(paragraph)
        if '表' not in text or not _is_table_caption(text):
            continue
        if not _table_anchor_after(paragraph):
            continue
        match = _CAPTION_LINE.match(text)
        if not match:
            continue
        number = _normalize_table_number(match.group('number'))
        if not number or not number[0].isdigit():
            continue
        captions.append((paragraph, text, number, match))

    affected_scopes = {_table_scope(number) for number in removed}
    counters: dict[str, int] = {}
    mapping: dict[str, str] = {}
    caption_paragraphs = set()
    for paragraph, text, number, match in captions:
        caption_paragraphs.add(paragraph)
        scope = _table_scope(number)
        if scope not in affected_scopes:
            continue
        counters[scope] = counters.get(scope, 0) + 1
        new_number = f'{scope}-{counters[scope]}'
        if new_number == number:
            continue
        mapping.setdefault(number, new_number)
        new_text = text[:match.start('number')] + new_number + text[match.end('number'):]
        _replace_text(_paragraph_nodes(paragraph), text, new_text)
        changed = True

    if removed or mapping:
        for paragraph in paragraphs:
            if paragraph in caption_paragraphs:
                continue
            nodes = _paragraph_nodes(paragraph)
            text = ''.join(node.text or '' for node in nodes)
            if '表' not in text:
                continue
            cleaned = _rewrite_table_refs(text, removed, mapping)
            if cleaned != text:
                _replace_text(nodes, text, cleaned)
                changed = True
    return changed


def strip_empty_tables(markdown: str) -> str:
    """移除 Markdown 空表（仅表头/数据行全空或全为占位符）及其表题。

    指向被删表号的正文引用同步改写为“相关资料”。在导出渲染、表题重新
    编号之前调用，避免空表占用表号或留下孤立表题。
    """
    lines = str(markdown or '').splitlines()
    deleted: set[int] = set()
    removed: set[str] = set()
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith('|'):
            index += 1
            continue
        end = index
        rows: list[list[str]] = []
        while end < len(lines) and lines[end].strip().startswith('|'):
            raw = lines[end].strip()
            cells = [cell.strip() for cell in raw.strip('|').split('|')]
            if not (re.fullmatch(r'[\s|:\-]+', raw) and '-' in raw):
                rows.append(cells)
            end += 1
        data_rows = rows[1:]
        substantive = [sum(1 for cell in row if not _is_placeholder_cell(cell))
                       for row in data_rows]
        has_data = any(count > 0 for count in substantive)
        # A multi-column table where every data row has only one filled cell
        # (e.g. 职务骨架「组长/组员」而姓名、任务、进度、经费全空) is empty too.
        # 明确写「无」「暂无」的单行表是有效结论（如无外部支持单位），不按骨架删除。
        explicit_none = any(
            str(cell or '').replace('**', '').strip() in _EXPLICIT_NONE
            for row in data_rows for cell in row)
        skeleton = (bool(rows) and len(rows[0]) >= 2 and bool(data_rows)
                    and all(count <= 1 for count in substantive)
                    and not explicit_none)
        if not has_data or skeleton:
            deleted.update(range(index, end))
            probe = index - 1
            while probe >= 0 and (not lines[probe].strip()
                                  or _is_sub_block_label(lines[probe])):
                if lines[probe].strip():
                    deleted.add(probe)
                probe -= 1
            if probe >= 0 and probe not in deleted and _is_table_caption(lines[probe]):
                number = _caption_number(lines[probe])
                if number:
                    removed.add(number)
                deleted.update(range(probe, index))
        index = end

    # 模型有时只写了表题（如无资料时仍保留“表1 …〔表题〕”）而没有表体。
    # 孤立表题同样删除；其表号之后由平表/章节重排逻辑处理引用。
    target_re = re.compile(r'^(?:\||【(?:固定表|复用表|标准表))')
    for position, raw in enumerate(lines):
        if position in deleted or '〔表题〕' not in raw:
            continue
        probe = position + 1
        while probe < len(lines) and (
                probe in deleted or not lines[probe].strip()
                or _is_sub_block_label(lines[probe])):
            probe += 1
        following = lines[probe].strip() if probe < len(lines) else ''
        if not target_re.match(following):
            deleted.add(position)
            number = _caption_number(raw)
            if number:
                removed.add(number)

    if not deleted:
        return str(markdown or '')

    def surviving_caption(position: int) -> bool:
        probe = position + 1
        while probe < len(lines) and (
                probe in deleted or not lines[probe].strip()
                or _is_sub_block_label(lines[probe])):
            probe += 1
        if probe >= len(lines) or not _is_table_caption(lines[position]):
            return False
        following = lines[probe].strip()
        return following.startswith('|') or bool(_TABLE_PLACEHOLDER.search(following))

    caption_positions = {
        position for position in range(len(lines))
        if position not in deleted and surviving_caption(position)}
    affected_scopes = {_table_scope(number) for number in removed}
    counters: dict[str, int] = {}
    mapping: dict[str, str] = {}
    rewritten_captions: dict[int, str] = {}
    for position in sorted(caption_positions):
        match = _CAPTION_LINE.match(lines[position])
        if not match:
            continue
        number = _normalize_table_number(match.group('number'))
        if not number or not number[0].isdigit():
            continue
        scope = _table_scope(number)
        if scope not in affected_scopes:
            continue
        counters[scope] = counters.get(scope, 0) + 1
        new_number = f'{scope}-{counters[scope]}'
        if new_number == number:
            continue
        mapping.setdefault(number, new_number)
        rewritten_captions[position] = (
            match.group('prefix') + new_number + match.group('rest'))

    output: list[str] = []
    for position, line in enumerate(lines):
        if position in deleted:
            continue
        if position in rewritten_captions:
            line = rewritten_captions[position]
        elif position not in caption_positions:
            line = _rewrite_table_refs(line, removed, mapping)
        output.append(line)
    result = '\n'.join(output)
    return result + ('\n' if markdown.endswith('\n') and result else '')


_FLAT_CAPTION = re.compile(r'^(?P<prefix>\s*(?:\*\*)?表\s*)(?P<number>\d+)(?P<rest>.*)$')
_FLAT_REF = re.compile(r'表\s*(\d+)(?![\d.\-－—–])')
_FIXED_TABLE_LINE = re.compile(r'【(?:固定表|复用表|标准表)')


def _table_follows_flat_caption(lines: list[str], position: int) -> bool:
    probe = position + 1
    while probe < len(lines) and not lines[probe].strip():
        probe += 1
    if probe >= len(lines):
        return False
    following = lines[probe].strip()
    return following.startswith('|') or bool(_FIXED_TABLE_LINE.match(following))


def renumber_flat_tables(markdown: str) -> str:
    """按实际出现的顺序连续重排平表（表1、表2…）并同步正文引用。

    编制说明使用平表编号；若某张表因缺项被省略，后续表需要顺延补号。
    指向已省略旧表号的引用改写为“相关资料”，固定表/复用表占位行不参与替换。
    """
    source = str(markdown or '')
    lines = source.splitlines()
    captions: dict[int, tuple[str, re.Match]] = {}
    for position, line in enumerate(lines):
        text = line.strip()
        if not text.startswith('表') or '。' in text or len(text) > 120:
            continue
        match = _FLAT_CAPTION.match(line)
        if match is None or not _table_follows_flat_caption(lines, position):
            continue
        captions[position] = (match.group('number'), match)
    if not captions:
        return source
    mapping: dict[str, str] = {}
    surviving_old: set[str] = set()
    for order, (position, (old, match)) in enumerate(sorted(captions.items()), start=1):
        surviving_old.add(old)
        if old != str(order):
            mapping[old] = str(order)
    if not mapping:
        return source

    def replace_ref(match: re.Match) -> str:
        old = match.group(1)
        if old in mapping:
            return '表' + mapping[old]
        if old not in surviving_old:
            return '相关资料'
        return match.group(0)

    output: list[str] = []
    for position, line in enumerate(lines):
        if position in captions:
            old, match = captions[position]
            line = match.group('prefix') + mapping.get(old, old) + match.group('rest')
        elif '〔表题〕' not in line and not _FIXED_TABLE_LINE.search(line):
            line = _FLAT_REF.sub(replace_ref, line)
        output.append(line)
    result = '\n'.join(output)
    return result + ('\n' if source.endswith('\n') and result else '')


def _legal_item(text: str) -> str:
    match = _LEGAL_ITEM.fullmatch(text)
    if not match:
        return text
    left_number, right_number, title, detail = match.groups()
    detail = detail.strip().rstrip('；;。．.').strip()
    # Strip just the outer pair: titles and metadata can contain nested parentheses.
    if detail.startswith(('（', '(')) and detail.endswith(('）', ')')):
        detail = detail[1:-1].strip()
    detail = detail.strip()
    if detail:
        return f'{left_number or right_number}）《{title.strip()}》（{detail}）；'
    return f'{left_number or right_number}）《{title.strip()}》；'


def _strip_paren(match: re.Match, pattern=_REVIEW_TRACE) -> str:
    """Keep a parenthetical's usable clauses and drop its hedge clauses."""
    inner = match.group(1)
    if not pattern.search(inner):
        return match.group(0)
    kept, buffer = [], ''
    for part in re.split(r'([，,；;])', inner):
        if part in {'，', ',', '；', ';'}:
            if buffer and not pattern.search(buffer):
                kept.append(buffer + part)
            buffer = ''
        else:
            buffer += part
    if buffer and not pattern.search(buffer):
        kept.append(buffer)
    value = ''.join(kept).strip('，,；; ')
    if not value:
        return ''
    return match.group(0)[0] + value + match.group(0)[-1]


def _strip_review_trace(text: str, *, keep_need_verify: bool = False) -> str:
    """Drop review-trace wording at sentence/clause granularity.

    A sentence that only carries a hedge (e.g. "……待核实") disappears; when a
    sentence also carries usable content, only the hedge clause is removed.
    Parenthetical details keep their usable parts (dates, document numbers).
    ``keep_need_verify`` protects the legitimate "需核实" issue wording in
    review-finding table columns.
    """
    pattern = _REVIEW_TRACE_KEEP_NEED if keep_need_verify else _REVIEW_TRACE
    text = _REQUIREMENT_GAP.sub('', text)
    text = re.sub(r'(应急预案版本号[:：]\s*)待填写', r'\1', text)
    text = re.sub(r'(编制日期[:：]\s*)待填写（[^）]*）', r'\1', text)
    text = re.sub(r'(编制日期[:：]\s*)待填写', r'\1', text)
    text = _REVIEW_PAREN.sub(lambda match: _strip_paren(match, pattern), text)
    if not pattern.search(text):
        return text
    kept_sentences = []
    for sentence in re.split(r'(?<=[。！？])', text):
        if not sentence:
            continue
        if not pattern.search(sentence):
            kept_sentences.append(sentence)
            continue
        clauses = re.split(r'(?<=[，,；;])', sentence)
        joined = ''.join(clause for clause in clauses if not pattern.search(clause))
        joined = re.sub(r'[，,；;]+(?=[。！？])', '', joined)
        joined = re.sub(r'^[，,；;]+', '', joined).strip()
        if joined:
            joined = re.sub(r'[，,；;]+$', '', joined)
            if not joined.endswith(('。', '！', '？')):
                joined += '。'
            kept_sentences.append(joined)
    return ''.join(kept_sentences)


def _problem_column_paragraphs(root) -> set:
    """Paragraphs in table columns whose header records problems/隐患."""
    protected = set()
    for table in root.iter(_W + 'tbl'):
        rows = table.findall(_W + 'tr')
        if not rows:
            continue

        def cells_of(row):
            column = 0
            found = []
            for cell in row.findall(_W + 'tc'):
                span = 1
                properties = cell.find(_W + 'tcPr')
                if properties is not None:
                    grid_span = properties.find(_W + 'gridSpan')
                    if grid_span is not None:
                        try:
                            span = max(1, int(grid_span.get(_W + 'val') or 1))
                        except (TypeError, ValueError):
                            span = 1
                found.append((column, span, cell))
                column += span
            return found

        header_columns = set()
        for column, span, cell in cells_of(rows[0]):
            text = ''.join(cell.itertext())
            if '问题' in text or '隐患' in text:
                header_columns.update(range(column, column + span))
        if not header_columns:
            continue
        for row in rows[1:]:
            for column, span, cell in cells_of(row):
                if header_columns & set(range(column, column + span)):
                    protected.update(cell.iter(_W + 'p'))
    return protected


def _replace_text(nodes, original: str, cleaned: str) -> None:
    """Apply edits backwards, preserving the original text runs and their properties."""
    spans = []
    offset = 0
    for node in nodes:
        end = offset + len(node.text or '')
        spans.append((node, offset, end))
        offset = end
    for operation, start, end, new_start, new_end in reversed(
            SequenceMatcher(None, original, cleaned, autojunk=False).get_opcodes()):
        if operation == 'equal':
            continue
        replacement = cleaned[new_start:new_end]
        if start == end:
            node, left, _ = next((span for span in spans if span[1] <= start < span[2]), spans[-1])
            value = node.text or ''
            node.text = value[:start - left] + replacement + value[start - left:]
        else:
            for node, left, right in spans:
                a, b = max(start, left), min(end, right)
                if a < b:
                    value = node.text or ''
                    node.text = value[:a - left] + (replacement if a == start else '') + value[b - left:]
    for node in nodes:
        if node.text and (node.text[0].isspace() or node.text[-1].isspace()):
            node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')


def clean_docx(content: bytes) -> bytes:
    """Clean final output across runs, retaining run properties and media."""
    replacements = {}
    with zipfile.ZipFile(io.BytesIO(content)) as source:
        for name in source.namelist():
            if not (name.startswith('word/') and name.endswith('.xml')):
                continue
            original = source.read(name)
            root = etree.fromstring(original)
            changed = False
            legal_basis = False
            legal_basis_section = None
            remove_paragraphs = []
            problem_paragraphs = _problem_column_paragraphs(root)
            for paragraph in root.iter(_W + 'p'):
                # Text boxes can contain nested paragraphs; process each only once.
                nodes = [node for node in paragraph.iter(_W + 't')
                         if next(node.iterancestors(_W + 'p'), None) is paragraph]
                texts = [node.text or '' for node in nodes]
                text = ''.join(texts)
                cleaned = _KB_MARKER.sub('', text)
                cleaned = _EF_MARKER.sub('', cleaned)
                # 去掉引用标记后残留的“空格+中文标点”。
                cleaned = re.sub(r'[ \t]+([，。；：、！？）])', r'\1', cleaned)
                cleaned = _REQUIREMENT_GAP.sub('', cleaned)
                cleaned = _REQUIREMENT_ID.sub('', cleaned)
                keep_need_verify = paragraph in problem_paragraphs
                cleaned = _strip_review_trace(cleaned, keep_need_verify=keep_need_verify)
                pattern = _REVIEW_TRACE_KEEP_NEED if keep_need_verify else _REVIEW_TRACE
                mechanism = bool(_MECHANISM_LINE.match(text.strip()))
                if re.fullmatch(r'〔\s*〕', text.strip()):
                    mechanism = True
                if mechanism:
                    cleaned = ''
                if cleaned.strip() == '' and text.strip() and (
                        mechanism or pattern.search(text)):
                    in_cell = any(parent.tag == _W + 'tc'
                                  for parent in paragraph.iterancestors())
                    if in_cell:
                        cleaned = '—'
                    else:
                        remove_paragraphs.append(paragraph)
                        continue
                if name == 'word/document.xml' and paragraph.getparent().tag == _W + 'body':
                    heading = cleaned.strip()
                    basis = _LEGAL_BASIS_HEADING.fullmatch(heading)
                    subheading = _LEGAL_BASIS_SUBHEADING.match(heading)
                    if basis:
                        # 应急预案 1.2、风险评估 2.2 等「N.2 编制依据」按同一规则排版。
                        legal_basis = True
                        legal_basis_section = basis.group(1)
                    elif (legal_basis and subheading
                          and subheading.group(1) == legal_basis_section):
                        legal_basis = not bool(re.search(r'标准|规范', heading)
                                               and not re.search(r'法律|法规|规章|文件', heading))
                    elif _LEGAL_BASIS_BOUNDARY.match(heading):
                        legal_basis = False
                        legal_basis_section = None
                    if legal_basis:
                        cleaned = _legal_item(cleaned)
                if cleaned != text:
                    _replace_text(nodes, text, cleaned)
                    changed = True
            for paragraph in remove_paragraphs:
                parent = paragraph.getparent()
                if parent is not None:
                    parent.remove(paragraph)
                    changed = True
            # 审核痕迹清洗后可能出现数据行全被清空/只剩“—”的表；连同仅表头的
            # 空表一起移除，并删掉紧邻上方的表题段。剩余表号按编号域重排，
            # 正文中指向被删表的引用改写为“相关资料”，其余引用同步新表号。
            removed_tables: set[str] = set()
            removed_any = False
            for table in reversed(list(root.iter(_W + 'tbl'))):
                if table.getparent() is not None and _is_empty_table(table):
                    number = _remove_empty_table(table)
                    removed_any = True
                    if number:
                        removed_tables.add(number)
                    changed = True
            if removed_any and _sync_docx_table_numbers(root, removed_tables):
                changed = True
            if name == 'word/document.xml':
                # 渲染后的兜底检查：数字/编号等不可断词的内容是否仍超列宽。
                for issue in table_geometry_issues(root):
                    _LOG.warning('表格几何检查：%s', issue)
            if changed:
                replacements[name] = etree.tostring(root, encoding='UTF-8', xml_declaration=True)
        if not replacements:
            cleaned = content
        else:
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w') as target:
                target.comment = source.comment
                for item in source.infolist():
                    target.writestr(item, replacements.get(item.filename,
                                                           source.read(item.filename)))
            cleaned = output.getvalue()
    from app.exports.normalize import normalize_docx
    return normalize_docx(cleaned)


def main() -> None:
    parser = argparse.ArgumentParser(description='清洗最终 Word 引用标记及第一章法律法规条目格式')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.resolve() == args.source.resolve() or (
            args.output.exists() and args.output.samefile(args.source)):
        parser.error('请选择独立的输出文件，以保留原文档')
    cleaned = clean_docx(args.source.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(cleaned)


if __name__ == '__main__':
    main()
