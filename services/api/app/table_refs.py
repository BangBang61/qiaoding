"""Correct table references that point at table numbers which do not exist.

Table captions are renumbered by section in two places: ``renumber_tables`` at
generation time and ``normalize_table_captions`` at export time.  Both build an
``old -> new`` mapping from real captions only.  A reference such as
``表5.3-2`` when the section contains ``表5.3-1`` and ``表5.3-3`` has no
mapping entry, so it survives unchanged and can even start pointing at a
different table after the captions are renumbered.

This module resolves those references from the local caption set *before*
renumbering.  It applies three deterministic rules in order:

1. the reference's section has exactly one table;
2. exactly one table title/header is a clear keyword match for the sentence;
3. the sentence also cites an existing table and the missing number is the
   adjacent number before/after it.

Anything still unresolved is returned to the caller, which is expected to
block the draft instead of exporting a wrong pointer.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

_TABLE_REF = re.compile(r"表\s*(?P<number>\d+(?:\s*[.\-－—]\s*\d+)+)")
_CAPTION = re.compile(
    r"^\s*表\s*(?P<number>\d+(?:\s*[.\-－—]\s*\d+)+)\s*(?P<title>.*?)\s*(?:〔表题〕)?\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_HEADING_TAG = re.compile(r"〔[^〕]*标题〕")
_NUMBER_HEAD = re.compile(r"^(\d+(?:\.\d+)*)(?:\s|$)")
_SENTENCE = re.compile(r"[^。；;！？!?]+")
_DASH = str.maketrans({"－": "-", "—": "-"})

# Short matches made only of these words say nothing about which table is meant.
_GENERIC = frozenset({
    "分析", "情况", "一览表", "序号", "对应", "情景", "需求", "差距",
    "可能", "后果", "能力", "措施", "设施", "环境", "风险", "现有",
    "应急", "表", "标题",
})
_MIN_KEYWORD_SCORE = 2


class TableReferenceError(ValueError):
    """A table reference cannot be resolved without guessing."""


@dataclass(frozen=True)
class _Table:
    number: str          # 5.3-1
    scope: str           # 5.3
    title: str
    header: str
    line: int            # zero-based


@dataclass(frozen=True)
class _Ref:
    number: str
    scope: str
    line: int
    start: int
    end: int
    text: str
    sentence: str
    sentence_start: int
    sentence_end: int


def _norm(number: str) -> str:
    return re.sub(r"\s+", "", str(number).translate(_DASH))


def _heading_body(line: str) -> str | None:
    text = line.strip()
    markdown = _HEADING.match(text)
    if markdown:
        return markdown.group(2).strip()
    if _HEADING_TAG.search(text):
        return _HEADING_TAG.sub("", text).strip() or None
    return None


def _scope_of(number: str) -> str:
    return number.rsplit("-", 1)[0]


def _chapter_of(number: str) -> int | None:
    head = number.split(".", 1)[0]
    return int(head) if head.isdigit() else None


def _suffix(number: str) -> int | None:
    tail = number.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _caption_at(lines: list[str], index: int):
    """Return the caption match only for a real caption line.

    A prose line can also start with ``表5.3-2所列物资...``; it is not a
    caption unless it carries the table tag or is followed by a table.
    """
    raw = lines[index]
    match = _CAPTION.match(raw.strip())
    if match is None:
        return None
    if "〔表题〕" in raw:
        return match
    probe = index + 1
    while probe < len(lines) and not lines[probe].strip():
        probe += 1
    if probe < len(lines) and lines[probe].lstrip().startswith("|"):
        return match
    return None


def _tables(lines: list[str]) -> list[_Table]:
    result: list[_Table] = []
    chapter = section = ""
    for index, raw in enumerate(lines):
        body = _heading_body(raw)
        if body is not None:
            numbered = _NUMBER_HEAD.match(body)
            if numbered:
                parts = numbered.group(1).split(".")
                chapter = parts[0]
                section = ".".join(parts[:2]) if len(parts) > 1 else ""
            continue
        caption = _caption_at(lines, index)
        if caption is None:
            continue
        number = _norm(caption.group("number"))
        title = re.sub(r"\s*〔表题〕\s*$", "", caption.group("title")).strip()
        header = ""
        probe = index + 1
        while probe < len(lines) and not lines[probe].strip():
            probe += 1
        if probe < len(lines) and lines[probe].lstrip().startswith("|"):
            cells = [cell.strip() for cell in lines[probe].strip().strip("|").split("|")]
            header = " ".join(cells)
        result.append(_Table(number=number, scope=_scope_of(number) or section,
                             title=title, header=header, line=index))
    return result


def _sentence(line: str, start: int) -> tuple[str, int, int]:
    for match in _SENTENCE.finditer(line):
        if match.start() <= start < match.end():
            return match.group(0), match.start(), match.end()
    return line, 0, len(line)


def _refs(lines: list[str], skip_lines: set[int]) -> list[_Ref]:
    result: list[_Ref] = []
    for index, raw in enumerate(lines):
        if index in skip_lines:
            continue
        for match in _TABLE_REF.finditer(raw):
            number = _norm(match.group("number"))
            sentence, sentence_start, sentence_end = _sentence(raw, match.start())
            result.append(_Ref(
                number=number, scope=_scope_of(number), line=index,
                start=match.start(), end=match.end(), text=match.group(0),
                sentence=sentence, sentence_start=sentence_start,
                sentence_end=sentence_end))
    return result


def _keyword_score(sentence: str, table: _Table, others: list[_Table]) -> int:
    """Score a table by title/header words that are unique among candidates.

    A phrase shared by every candidate ("差距及可能后果", "对应情景") cannot
    tell tables apart, so it is ignored even when it is the longest match.
    """
    target = f"{table.title} {table.header}"
    other_targets = [f"{other.title} {other.header}"
                     for other in others if other is not table]
    matcher = difflib.SequenceMatcher(None, sentence, target, autojunk=False)
    best = 0
    for block in matcher.get_matching_blocks():
        if block.size < _MIN_KEYWORD_SCORE:
            continue
        matched = sentence[block.a:block.a + block.size].strip()
        if matched in _GENERIC:
            continue
        if any(matched in other for other in other_targets):
            continue
        best = max(best, block.size)
    return best


def _tables_in_scope(tables: list[_Table], scope: str) -> list[_Table]:
    return [table for table in tables if table.scope == scope]


def _neighbor_target(ref: _Ref, siblings: list[_Ref], tables: list[_Table]) -> _Table | None:
    """Resolve ``表5.3-2、表5.3-3`` to the table just before 5.3-3."""
    ref_suffix = _suffix(ref.number)
    if ref_suffix is None:
        return None
    scoped = sorted(_tables_in_scope(tables, ref.scope), key=lambda item: item.line)
    if not scoped:
        return None
    by_number = {table.number: table for table in scoped}
    for sibling in siblings:
        if sibling is ref or sibling.scope != ref.scope:
            continue
        if sibling.number not in by_number:
            continue
        sibling_suffix = _suffix(sibling.number)
        if sibling_suffix is None:
            continue
        if ref_suffix == sibling_suffix - 1:
            index = scoped.index(by_number[sibling.number])
            if index > 0:
                return scoped[index - 1]
        elif ref_suffix == sibling_suffix + 1:
            index = scoped.index(by_number[sibling.number])
            if index + 1 < len(scoped):
                return scoped[index + 1]
    return None


def _resolve(ref: _Ref, siblings: list[_Ref], tables: list[_Table]) -> tuple[_Table | None, str]:
    candidates = _tables_in_scope(tables, ref.scope)
    if not candidates and "." not in ref.scope:
        # A chapter-level number (``表5-2``) may borrow the chapter's tables;
        # a subsection number (``表5.4-1``) must not fall back to 5.1/5.2/5.3.
        chapter = str(_chapter_of(ref.number) or "")
        candidates = [table for table in tables
                      if table.number.split(".", 1)[0] == chapter]
    if len(candidates) == 1:
        return candidates[0], "unique"
    scored = sorted(((_keyword_score(ref.sentence, table, candidates), table)
                     for table in candidates),
                    key=lambda item: item[0], reverse=True)
    if scored and scored[0][0] >= _MIN_KEYWORD_SCORE:
        best_score = scored[0][0]
        tied = [table for score, table in scored if score == best_score]
        if len(tied) == 1:
            return tied[0], "keyword"
    neighbor = _neighbor_target(ref, siblings, tables)
    if neighbor is not None:
        return neighbor, "neighbor"
    return None, ""


def correct_table_references(text: str, *, chapter: int | None = None
                             ) -> tuple[str, list[dict], list[dict]]:
    """Correct chapter-local dangling table references.

    ``chapter`` limits work to references in that chapter; pass ``None`` to
    validate a fully assembled document.  References to other chapters are
    left untouched in chapter mode because their captions are not in ``text``.

    Returns ``(markdown, corrections, unresolved)``.  ``corrections`` and
    ``unresolved`` are JSON-friendly records for an export/audit sidecar.
    """
    source = str(text or "")
    lines = source.splitlines()
    tables = _tables(lines)
    if not tables:
        return source, [], []
    table_numbers = {table.number for table in tables}
    caption_lines = {table.line for table in tables}
    present_chapters = {table.number.split(".", 1)[0] for table in tables}
    refs = [ref for ref in _refs(lines, caption_lines)
            if chapter is None or _chapter_of(ref.number) == int(chapter)]

    corrections: list[dict] = []
    unresolved: list[dict] = []
    replacements: dict[int, list[tuple[int, int, str]]] = {}
    for ref in refs:
        if ref.number in table_numbers:
            continue
        if chapter is None:
            # In full-document mode a chapter that has no captions in this
            # text cannot be validated; do not flag its references.
            ref_chapter = str(_chapter_of(ref.number) or "")
            if ref_chapter not in present_chapters:
                continue
        siblings = [item for item in refs if item.line == ref.line]
        target, rule = _resolve(ref, siblings, tables)
        if target is None:
            unresolved.append({
                "line": ref.line + 1,
                "reference": f"表{ref.number}",
                "sentence": ref.sentence.strip(),
                "candidates": [f"表{table.number} {table.title}"
                               for table in _tables_in_scope(tables, ref.scope)],
            })
            continue
        replacements.setdefault(ref.line, []).append(
            (ref.start, ref.end, f"表{target.number}"))
        corrections.append({
            "line": ref.line + 1,
            "from": f"表{ref.number}",
            "to": f"表{target.number}",
            "rule": rule,
            "target_title": target.title,
            "sentence": ref.sentence.strip(),
        })

    for index, edits in replacements.items():
        line = lines[index]
        for start, end, replacement in sorted(edits, reverse=True):
            line = line[:start] + replacement + line[end:]
        lines[index] = line
    return ("\n".join(lines), corrections, unresolved)
