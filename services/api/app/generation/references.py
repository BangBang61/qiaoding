"""Cross-reference guard: only cite tables/figures already written.

A plan is assembled chapter by chapter; a reference such as "见表8.1-2" inside
chapter 5 points to a table the reader has not seen yet. The guard rewrites
forward references to a chapter pointer ("见第8章") while leaving backward and
same-chapter references untouched.
"""
from __future__ import annotations

import re

_CHAPTER_NUMBER = re.compile(r'^〔章标题〕\s*(\d+)')
_CHAPTER_ANY = re.compile(r'^〔章标题〕')
_CAPTION = re.compile(r'^\s*(?:表|图)\s*\d')
_REFERENCE = re.compile(r'(表|图)\s*(\d+)(?:\s*[.\-－—]\s*\d+)+')

_CN_DIGITS = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
              '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
_CHAPTER_REF = re.compile(r'第\s*(\d+|[零〇一二两三四五六七八九十百]+)\s*章')
# 两个章引用之间只允许空白、列举标点或并列连接词（它们常由多个表/图
# 引用指向同一章时改写而来，如“表8.1-1、表8.1-2”→“第8章、第8章”）。
_CHAPTER_REF_SEPARATOR = re.compile(r'(?:\s*(?:[、，,;；/／]|以及|和|及|与|或者?)?\s*)*')


def _chapter_number(token: str) -> int | None:
    """把“第8章/第八章/第十一章”里的数字统一成整数，便于比较是否同章。"""
    if token.isdigit():
        return int(token)
    if token == '十':
        return 10
    total = 0
    current = 0
    for char in token:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == '十':
            total += (current or 1) * 10
            current = 0
        elif char == '百':
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current


def collapse_repeated_chapter_references(text: str) -> str:
    """Collapse adjacent repeated references to the same chapter.

    ``limit_forward_references`` rewrites table/figure references to a later
    chapter into ``第8章``; a sentence citing several items from the same
    chapter (``表8.1-1、表8.1-2``) would otherwise render as
    ``第8章、第8章``. Keep the first occurrence in each adjacent run and drop
    the following identical reference with its connector, e.g.
    ``第8章、第8章`` / ``第8章和第8章`` / ``第八章第八章`` -> ``第8章`` /
    ``第八章``. Different chapters and non-adjacent mentions are untouched.
    """
    lines = str(text or '').splitlines()
    output: list[str] = []
    for line in lines:
        matches = list(_CHAPTER_REF.finditer(line))
        if len(matches) < 2:
            output.append(line)
            continue
        parts: list[str] = []
        cursor = 0
        index = 0
        while index < len(matches):
            match = matches[index]
            number = _chapter_number(match.group(1))
            end = index + 1
            while (end < len(matches)
                   and number is not None
                   and _chapter_number(matches[end].group(1)) == number
                   and _CHAPTER_REF_SEPARATOR.fullmatch(
                       line[matches[end - 1].end():matches[end].start()])):
                end += 1
            parts.append(line[cursor:match.start()])
            parts.append(match.group(0))
            cursor = matches[end - 1].end()
            index = end
        parts.append(line[cursor:])
        output.append(''.join(parts))
    return '\n'.join(output)


def limit_forward_references(text: str, current_chapter: int | None = None) -> str:
    """Rewrite references to later chapters; keep earlier/same-chapter ones.

    ``current_chapter`` is supplied when a single stage is processed. When it
    is omitted, chapter headings in the text drive the current number; an
    unnumbered heading (e.g. 附图/专项标题) resets it to 0 so its captions are
    never rewritten.
    """
    lines = str(text or '').splitlines()
    current = current_chapter or 0
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if _CHAPTER_ANY.match(stripped):
            match = _CHAPTER_NUMBER.match(stripped)
            current = int(match.group(1)) if match else 0
            output.append(line)
            continue
        if current and not _CAPTION.match(stripped):
            def replace(match: re.Match) -> str:
                number = int(match.group(2))
                return match.group(0) if number <= current else f'第{number}章'
            line = _REFERENCE.sub(replace, line)
        output.append(line)
    return '\n'.join(output)
