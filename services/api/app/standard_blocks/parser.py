"""Explicit standard block tokens, independent of enterprise source-table reuse.

This module validates what the writer explicitly requested. It does not select,
invent, deduplicate or append missing standard blocks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .registry import load_registry


class StandardBlockError(ValueError):
    """A required standard block cannot be safely rendered."""


TOKEN_RE = re.compile(
    r'【标准表(?P<reference>引用)?[：:][ \t]*(?P<id>[^】\n]+?)[ \t]*】'
    r'(?:[ \t]*[（(][ \t]*占位[ \t]*[)）])?')
_TOKEN_START = re.compile(r'【标准表')
_HEADING = re.compile(r'^(?=(?:#{1,6}\s*|〔[^〕]*标题〕|7\.\d|[^\n]*〔[^〕]*标题〕\s*$))'
                      r'(?:#{1,6}\s*)?(?:〔[^〕]*标题〕\s*)?'
                      r'(?P<code>\d+(?:\.\d+)*)(?![\d.])(?:\s|(?=[^\d.]))')
_CAPTION = re.compile(
    r'^\s*(?:\*\*)?表\s*(?:[XxＸｘ]\s*[-－—]\s*(?:[YyＹｙ]|\d+)'
    r'|\d+(?:[.\-－—]\d+)*)\s*.*')
_NUMBERED = re.compile(r'^表\s*(\d+(?:[.\-－—]\d+)*)\s')
# A reference token may carry a model-instantiated caption such as
# ``表X-8 …〔表题〕`` above it.  The caption is not a table and must not
# consume a number; the export drops it and rewrites prose references.
_PLACEHOLDER_CAPTION = re.compile(r'^表\s*([XxＸｘ]\s*[-－—]\s*\d+)\s')
# A writer may spell out the table number before a reference token, e.g.
# "见表7.1-2【标准表引用：B-T1】"; resolving the token would then render
# "表7.1-2表7.1-2".  Collapse only identical adjacent numbers.
_REPEATED_TABLE_REF = re.compile(
    r'(表\s*\d+(?:[.\-－—]\d+)*)\s*(表\s*\d+(?:[.\-－—]\d+)*)')


def _collapse_repeated_table_refs(text: str) -> str:
    """Remove a duplicated table number produced by a pre-numbered reference."""
    def collapse(match):
        first, second = match.group(1), match.group(2)
        if re.sub(r'\s+', '', first) == re.sub(r'\s+', '', second):
            return first
        return match.group(0)
    previous = None
    while previous != text:
        previous = text
        text = _REPEATED_TABLE_REF.sub(collapse, text)
    return text
_SECTIONS = {
    'B-G1': {'7.1.1', '7.2.1'}, 'B-G2': {'7.1.1', '7.2.1'},
    'B-G3': {'4.2.3'},
    'B-T1': {'7.1.2', '7.2.2'}, 'B-T2': {'7.1.2'},
    'B-T3': {'7.1.2', '7.2.2'}, 'B-T4': {'7.1.3'},
    'B-T5': {'7.1.4', '7.2.4', '7.3', '7.3.1', '7.3.2', '7.3.3'},
    'B-T6': {'7.2.2'}, 'B-T7': {'7.2.3'},
}


@dataclass(frozen=True)
class StandardPlaceholder:
    line_index: int
    block_id: str
    reference: bool
    placeholder: str
    section: str


def find_standard_placeholders(markdown: str) -> list[StandardPlaceholder]:
    result = []
    section = ''
    for index, line in enumerate(str(markdown or '').splitlines()):
        heading = _HEADING.match(line.strip())
        if heading:
            section = heading['code']
        for token in TOKEN_RE.finditer(line):
            result.append(StandardPlaceholder(index, token['id'].strip(),
                                              bool(token['reference']), token.group(), section))
    return result


def _validated_tokens(markdown: str, blocks: dict) -> list[StandardPlaceholder]:
    if _TOKEN_START.search(TOKEN_RE.sub('', markdown)):
        raise StandardBlockError('标准表占位语法错误')
    tokens = find_standard_placeholders(markdown)
    primary = {}
    slots = set()
    lines = markdown.splitlines()
    for token in tokens:
        block = blocks.get(token.block_id)
        if block is None:
            raise StandardBlockError(f'未知标准块：{token.block_id}')
        medium = ('air' if token.section.startswith('7.1.') else
                  'water' if token.section.startswith('7.2.') else None)
        if medium and block.get('medium') in {'air', 'water'} and block['medium'] != medium:
            raise StandardBlockError(f'{token.section} 标准块介质不匹配：{token.block_id}')
        allowed_section = (token.section in _SECTIONS.get(token.block_id, set())
                           if not token.reference else
                           bool(re.fullmatch(r'7\.(?:[12]\.[1-4]|3(?:\.[1-3])?)', token.section)))
        if not allowed_section:
            raise StandardBlockError(f'{token.section or "未注明小节"} 不允许标准块：{token.block_id}')
        if token.reference:
            continue
        if token.section.startswith('7.3'):
            raise StandardBlockError('7.3只允许引用已有标准表')
        if lines[token.line_index].strip() != token.placeholder:
            raise StandardBlockError(f'标准块须独占一行：{token.block_id}')
        slot = block['slot']
        if token.block_id in primary or slot in slots:
            raise StandardBlockError(f'标准块/槽位重复主表：{token.block_id}')
        primary[token.block_id] = token
        slots.add(slot)
    for token in tokens:
        if token.reference and token.block_id not in primary:
            raise StandardBlockError(f'标准表引用没有主块：{token.block_id}')
    return tokens


def _caption_index(lines: list[str], index: int) -> int | None:
    for pos in range(index - 1, -1, -1):
        if not lines[pos].strip():
            continue
        return pos if _CAPTION.match(lines[pos]) else None
    return None


def _symbol_text(item: dict) -> str:
    """Render a variable symbol as inline math when a LaTeX form is supplied."""
    latex = str(item.get('latex') or '').strip()
    return f"${latex}$" if latex else str(item.get('symbol') or '').strip()


def _prose(block: dict) -> str:
    content = block.get('content') or {}
    if isinstance(content, str):
        return content
    if block['kind'] == 'formula':
        text = f"$${content['latex']}$$" if content.get('latex') else str(content.get('plain') or '')
        for item in content.get('sub_formulas', []):
            if item.get('latex'):
                text += f"\n$${item['latex']}$$"
            elif item.get('plain'):
                text += f"\n{item['plain']}"
        for item in content.get('variables', []):
            text += f"\n{_symbol_text(item)}：{item['meaning']}" + (f"（{item['unit']}）" if item.get('unit') else '') + '。'
        return text
    # Rules may provide an inline-math rendering; fall back to plain text.
    return str(content.get('inline') or content.get('plain') or '')


def ensure_pending_m(text: str) -> None:
    """No current numeric M is exportable until enterprise columns are filled.

    Use the ledger presentation contract's claim semantics so historical,
    conditional and normative descriptions retain the same meaning here.
    Removing inline Markdown wrappers also covers ``$M$=25`` and bold M.  The
    enterprise total may also be written with the table column label
    (``企业得分25分``); it must not slip past this guard.
    """
    from app.generation.risk_contract import _current_claims, _M_SCORE_CLAIMS, _STANDARD_RANGE
    text = str(text or '').replace('**', '').replace('$', '')
    for pattern in _M_SCORE_CLAIMS:
        if next(_current_claims(text, pattern, _STANDARD_RANGE), None) is not None:
            raise StandardBlockError(
                '标准评分表企业列未填充（blocked），M只能写待补充，不得给出M数值')


def ensure_m_matches(text: str, expected: dict | None) -> None:
    """Filled exports may carry a numeric M only when it matches the ledger.

    ``expected`` maps medium to the ledger M score.  Sub-scores such as
    ``工艺得分0分`` remain ordinary prose; only M totals and the enterprise
    total column are claims.
    """
    values = {float(value) for value in (expected or {}).values()
              if isinstance(value, (int, float)) and not isinstance(value, bool)}
    if not values:
        return
    from app.generation.risk_contract import _current_claims, _M_SCORE_CLAIMS, _STANDARD_RANGE
    text = str(text or '').replace('**', '').replace('$', '')
    for pattern in _M_SCORE_CLAIMS:
        for claim in _current_claims(text, pattern, _STANDARD_RANGE):
            if float(claim.group(1)) not in values:
                raise StandardBlockError(
                    f'M数值与计算台账不一致：台账为{"/".join(f"{value:g}" for value in sorted(values))}')


def prepare_standard_export(markdown: str, registry: dict | None = None, *,
                            require_pending_m: bool = False,
                            allow_numeric_m: bool = False) -> tuple[str, dict]:
    """Expand prose blocks and resolve stable IDs after shared table numbering.

    Table tokens remain for the DOCX insertion adapter. Formula/rule references
    point to their defining subsection; they never consume a table number.
    """
    markdown = str(markdown or '')
    report = {'version': 1, 'numbers': {}, 'expanded': [], 'references': []}
    if not _TOKEN_START.search(markdown):
        return markdown, report
    blocks = load_registry() if registry is None else registry
    tokens = _validated_tokens(markdown, blocks)
    if (require_pending_m and not allow_numeric_m
            and any(not t.reference and blocks[t.block_id].get('fill_columns') for t in tokens)):
        ensure_pending_m(markdown)
    lines = markdown.splitlines()
    primary = {t.block_id: t for t in tokens if not t.reference}
    removed_captions = []
    for token in tokens:
        caption = _caption_index(lines, token.line_index)
        if caption is None:
            continue
        raw = lines[caption].strip()
        match = _PLACEHOLDER_CAPTION.match(raw) or _NUMBERED.match(raw)
        if match is None:
            continue
        key = re.sub(r'\s+', '', match.group(1)).replace('－', '-').replace('—', '-')
        if token.reference:
            lines[caption] = ''
            removed_captions.append({'block_id': token.block_id, 'caption': raw})
        if key.upper() == 'X-Y':
            # Literal placeholders are not unique to one caption; prose must
            # use the reference token instead.
            continue
        pattern = re.compile(
            r'表\s*' + re.escape(key).replace(r'\-', '[-－—]')
            + r'(?![\d.．\-－—])')
        replaced = 0
        for index, line in enumerate(lines):
            if index in (caption, token.line_index) or '〔表题〕' in line:
                continue
            lines[index], count = pattern.subn(f'【标准表引用：{token.block_id}】', line)
            replaced += count
        if token.reference:
            only_reference = re.compile(
                r'^【标准表引用\s*[：:]\s*' + re.escape(token.block_id) + r'\s*】$')
            if replaced and only_reference.match(lines[token.line_index].strip()):
                # The prose now carries the reference; a standalone token would
                # render as an orphan table number under the removed caption.
                lines[token.line_index] = ''
    if removed_captions:
        report['removed_reference_captions'] = removed_captions
    for token in primary.values():
        block = blocks[token.block_id]
        caption = _caption_index(lines, token.line_index)
        if block['kind'] == 'table':
            if caption is None:
                raise StandardBlockError(f'标准表缺少表题：{token.block_id}')
            lines[caption] = f"表0 {block['title']}〔表题〕"
        else:
            if caption is not None:
                lines[caption] = ''
            lines[token.line_index] = _prose(block)
            if not lines[token.line_index].strip():
                raise StandardBlockError(f'标准文字块为空：{token.block_id}')
            report['expanded'].append(token.block_id)
    # Native Q calculation tables, reused tables and standard tables must share
    # one counter. Import locally so v8 can call this adapter without a cycle.
    from app.exports.v8 import normalize_table_captions
    normalized = normalize_table_captions('\n'.join(lines))
    numbered_lines = normalized.splitlines()
    labels = {}
    for token in find_standard_placeholders(normalized):
        if token.reference:
            continue
        caption = _caption_index(numbered_lines, token.line_index)
        match = _NUMBERED.match(numbered_lines[caption].strip()) if caption is not None else None
        if match is None or match[1] == '0':
            raise StandardBlockError(f'无法分配标准表号：{token.block_id}')
        report['numbers'][token.block_id] = match[1]
        labels[token.block_id] = '表' + match[1]
    for ident, token in primary.items():
        if blocks[ident]['kind'] != 'table':
            labels[ident] = f"第{token.section}节{blocks[ident]['title']}"

    def replace(match):
        if not match['reference']:
            return match.group()
        ident = match['id'].strip()
        report['references'].append({'block_id': ident, 'target': labels[ident]})
        return labels[ident]

    return _collapse_repeated_table_refs(TOKEN_RE.sub(replace, normalized)), report


def validate_writing(markdown: str, *, q_by_medium: dict | None = None,
                     registry: dict | None = None, require_complete: bool = False) -> list[str]:
    """Validate explicit placement and, when Q is supplied, branch applicability.

    Q must come from the caller's calculation ledger, never from prose guesses.
    No missing placeholder is automatically inserted.
    """
    blocks = load_registry() if registry is None else registry
    try:
        tokens = _validated_tokens(markdown, blocks)
    except StandardBlockError as exc:
        return [str(exc)]
    issues = []
    for medium, prefix in (('air', '7.1.'), ('water', '7.2.')):
        q = (q_by_medium or {}).get(medium)
        if q is None:
            continue
        present = {t.block_id for t in tokens if t.section.startswith(prefix)}
        if q < 1:
            forbidden = sorted(ident for ident in present if ident.startswith('B-T'))
            if forbidden:
                issues.append(f'{medium} Q0不得使用M/E/矩阵块：' + '、'.join(forbidden))
        if require_complete:
            required = {'B-G1', 'B-G2'}
            if q >= 1:
                required |= ({'B-T1', 'B-T2', 'B-T3', 'B-T4', 'B-T5'} if medium == 'air'
                             else {'B-T1', 'B-T3', 'B-T5', 'B-T6', 'B-T7'})
            missing = required - present
            if missing:
                issues.append(f'{medium} 缺少适用标准块：' + '、'.join(sorted(missing)))
    return issues
