"""Carry complete previous-chapter tables into a later chapter's prompt.

The risk-assessment chapters are written one at a time.  A later chapter that
must follow a table from an earlier chapter (for example 第六章 must carry the
Z1..Zn rows of 第五章表5.5-1) cannot do so from the lossy ``chapter_context``
summary alone: it only keeps table captions and a few signal lines.  This
module extracts the complete Markdown table and hands it to the prompt as a
required input.
"""
from __future__ import annotations

import re
from typing import Iterable

_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_CAPTION = re.compile(r"^\s*表\s*[0-9]+(?:\.[0-9]+)*[-－][0-9]+\s*(.+?)\s*$")
_TAG = re.compile(r"〔[^〕]+〕")
_ID = re.compile(r"^[A-Za-z]{0,4}\d{1,4}$")
_SCENARIO = re.compile(r"^S\d{1,3}$")
_SECTION_HEADING = re.compile(r"^(#{1,6})\s")
_TAG_HEADING = re.compile(r"^〔([^〕]+)〕")


def _clean_cell(value: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", str(value or ""), flags=re.I)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = text.replace("**", "")
    return re.sub(r"\s+", " ", text).strip()


def _split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [_clean_cell(part.replace("\\|", "|"))
            for part in re.split(r"(?<!\\)\|", text)]


def iter_tables(text: str) -> Iterable[dict]:
    """Yield contiguous Markdown tables with their nearest caption."""
    lines = str(text or "").splitlines()
    index = 0
    while index < len(lines):
        if not _TABLE_ROW.match(lines[index]):
            index += 1
            continue
        start = index
        block: list[str] = []
        while index < len(lines) and _TABLE_ROW.match(lines[index]):
            block.append(lines[index])
            index += 1
        rows: list[list[str]] = []
        for line in block:
            if _SEPARATOR.match(line):
                continue
            cells = _split_row(line)
            if cells:
                rows.append(cells)
        if len(rows) < 2:
            continue
        caption = ""
        for probe in range(start - 1, max(-1, start - 5), -1):
            if not lines[probe].strip():
                continue
            match = _CAPTION.match(lines[probe].strip())
            if match:
                caption = _TAG.sub("", match.group(1)).strip()
            break
        yield {"caption": caption, "markdown": "\n".join(block),
               "rows": rows, "start": start}


def find_table(text: str, keywords: Iterable[str], *, min_score: int | None = None) -> dict | None:
    """Find the table whose caption/header best matches the keywords."""
    keywords = tuple(keywords)
    best = None
    best_score = 0
    for table in iter_tables(text):
        header = " ".join(table["rows"][0]) if table["rows"] else ""
        haystack = table["caption"] + " " + header
        score = sum(1 for keyword in keywords if keyword in haystack)
        if score > best_score:
            best, best_score = table, score
    threshold = min_score if min_score is not None else max(2, len(keywords) // 2)
    return best if best is not None and best_score >= threshold else None


def extract_section(text: str, keywords: Iterable[str], max_chars: int = 12000) -> str:
    """Fallback: return the section that contains one of the keywords."""
    keywords = tuple(keywords)
    lines = str(text or "").splitlines()
    start = None
    level = 99
    for index, line in enumerate(lines):
        if not any(keyword in line for keyword in keywords):
            continue
        heading = _SECTION_HEADING.match(line)
        if heading:
            start, level = index, len(heading.group(1))
            break
        tag = _TAG_HEADING.match(line)
        if tag:
            start, level = index, 99
            break
    if start is None:
        return ""
    out = [lines[start]]
    for line in lines[start + 1:]:
        heading = _SECTION_HEADING.match(line)
        if heading and len(heading.group(1)) <= level:
            break
        out.append(line)
        if sum(len(part) for part in out) > max_chars:
            break
    return "\n".join(out).strip()


def _id_parts(cell: str) -> list[str]:
    parts = re.split(r"[、,，;；/\s]+", str(cell or "").strip())
    return [part for part in parts if _ID.match(part)]


def extract_id_rows(rows: list[list[str]]) -> list[tuple[list[str], list[str]]]:
    """Return (ids, row) for every data row whose first cell carries ids."""
    result: list[tuple[list[str], list[str]]] = []
    for row in rows[1:]:
        if not row:
            continue
        ids = _id_parts(row[0])
        if ids:
            result.append((ids, row))
    return result


def extract_ids(rows: list[list[str]]) -> list[str]:
    result: list[str] = []
    for ids, _row in extract_id_rows(rows):
        for value in ids:
            if value not in result:
                result.append(value)
    return result


def _phase_index(rows: list[list[str]]) -> int | None:
    if not rows:
        return None
    for index, header in enumerate(rows[0]):
        if any(word in header for word in ("分期安排", "分期", "实施期限", "时间安排", "完成时限")):
            return index
    return None


def normalize_phase(value: str) -> str:
    text = str(value or "")
    for phase in ("短期", "中期", "长期"):
        if phase in text:
            return phase
    if re.search(r"(?:1|一)\s*个?月", text):
        return "短期"
    if re.search(r"1\s*[至~-]\s*3\s*个?月", text):
        return "中期"
    if re.search(r"(?:6\s*个?月|每年|年度)", text):
        return "长期"
    return ""


def extract_phases(rows: list[list[str]]) -> dict[str, str]:
    index = _phase_index(rows)
    if index is None:
        return {}
    result: dict[str, str] = {}
    for ids, row in extract_id_rows(rows):
        if len(ids) != 1 or index >= len(row):
            continue
        phase = normalize_phase(row[index])
        if phase:
            result[ids[0]] = phase
    return result


# document_type, stage -> (source stage, table keywords, role, label)
_SPECS: dict[tuple[str, int], dict] = {
    ("risk_assessment", 5): {
        "source_stage": 4,
        "keywords": ("情景", "污染物", "扩散", "受体"),
        "role": "scenario",
        "label": "第四章表4.3-1 情景—污染物—扩散途径—受体—防控措施—资源对应表",
    },
    ("risk_assessment", 6): {
        "source_stage": 5,
        "keywords": ("整改", "短期", "中期", "长期"),
        "role": "rectification",
        "label": "第五章表5.5-1 需要整改的短期、中期和长期项目内容清单",
    },
}


def build_required_tables(document_type: str, stage: int,
                          stage_texts: dict[int, str]) -> list[dict]:
    """Extract the complete tables a risk-assessment stage must follow.

    Returns an empty list for other document types/stages, when the source
    chapter is absent, or when neither a table nor a usable section exists.
    The ``ids`` list is empty for prose fallbacks so strict validators stay
    quiet instead of rejecting a chapter written from prose.
    """
    spec = _SPECS.get((document_type, int(stage)))
    if spec is None:
        return []
    text = str(stage_texts.get(int(spec["source_stage"])) or "")
    if not text:
        return []

    table = find_table(text, spec["keywords"])
    if table is not None:
        rows = table["rows"]
        return [{
            "title": spec["label"],
            "caption": table["caption"],
            "markdown": table["markdown"],
            "ids": extract_ids(rows),
            "phases": extract_phases(rows),
            "source_stage": spec["source_stage"],
            "role": spec["role"],
            "mode": "table",
        }]

    section = extract_section(text, spec["keywords"])
    if section:
        return [{
            "title": spec["label"],
            "caption": "",
            "markdown": section,
            "ids": [],
            "phases": {},
            "source_stage": spec["source_stage"],
            "role": spec["role"],
            "mode": "prose",
        }]
    return []


def _rectification_table(text: str) -> dict | None:
    best = None
    best_rows = 0
    for table in iter_tables(text):
        header = " ".join(table["rows"][0]) if table["rows"] else ""
        if "编号" not in header:
            continue
        if not any(word in header for word in ("措施", "验收", "问题", "整改")):
            continue
        rows = len(table["rows"])
        if rows > best_rows:
            best, best_rows = table, rows
    return best


def _no_rectification(text: str) -> bool:
    return bool(re.search(r"无(?:需)?整改项目|无需整改|不涉及整改|无整改事项", text or ""))


def chapter6_issue(text: str, required_tables: list[dict] | None) -> str | None:
    """Block a 第六章 table whose ids/phases do not match 第五章表5.5-1."""
    required = next((item for item in (required_tables or [])
                     if item.get("role") == "rectification"
                     or "整改" in str(item.get("title") or "")), None)
    if required is None or not required.get("ids"):
        return None

    table = _rectification_table(text)
    if table is None:
        if _no_rectification(text):
            return f"第五章表5.5-1列有{len(required['ids'])}项整改项目，第六章不得写无整改项目"
        return (f"第六章未列出整改实施计划表，无法逐项承接第五章表5.5-1的"
                f"{len(required['ids'])}项整改项目")

    rows = table["rows"]
    id_rows = extract_id_rows(rows)
    if not id_rows:
        return "第六章整改实施计划表未按编号逐项列出整改项目"

    grouped = [ids for ids, _row in id_rows if len(ids) != 1]
    if grouped:
        return ("第六章整改实施计划表应每个项目独占一行，不得合并编号："
                + "；".join("、".join(ids) for ids in grouped))

    got = [ids[0] for ids, _row in id_rows]
    required_ids = list(required["ids"])
    missing = [item for item in required_ids if item not in got]
    extra = [item for item in got if item not in required_ids]
    duplicates = sorted({item for item in got if got.count(item) > 1})
    if missing:
        return ("第六章整改项目编号未承接第五章表5.5-1：缺少"
                + "、".join(missing))
    if extra:
        return ("第六章整改项目编号超出第五章表5.5-1：多出"
                + "、".join(extra))
    if duplicates:
        return "第六章整改项目编号重复：" + "、".join(duplicates)

    required_phases = required.get("phases") or {}
    phase_index = _phase_index(rows)
    if required_phases and phase_index is not None:
        mismatches = []
        for ids, row in id_rows:
            item = ids[0]
            if item not in required_phases or phase_index >= len(row):
                continue
            actual = normalize_phase(row[phase_index])
            expected = required_phases[item]
            if actual and actual != expected:
                mismatches.append(f"{item}（第五章{expected}，第六章{actual}）")
        if mismatches:
            return "第六章整改分期与第五章表5.5-1不一致：" + "；".join(mismatches)
    return None


def chapter5_issue(text: str, required_tables: list[dict] | None) -> str | None:
    """Light check: 第五章 must only cite scenario ids defined by 第四章表4.3-1."""
    required = next((item for item in (required_tables or [])
                     if item.get("role") == "scenario"), None)
    if required is None or not required.get("ids"):
        return None

    table = next((item for item in iter_tables(text)
                  if any("对应情景" in header or "情景编号" in header
                         for header in item["rows"][0])), None)
    if table is None:
        return None

    rows = table["rows"]
    if not rows:
        return None
    phase_index = next((index for index, header in enumerate(rows[0])
                        if "对应情景" in header or header.strip() == "情景"), None)
    if phase_index is None:
        return None

    allowed = set(required["ids"])
    unknown: list[str] = []
    for row in rows[1:]:
        if phase_index >= len(row):
            continue
        for part in re.split(r"[、,，;；/\s]+", row[phase_index]):
            if _SCENARIO.match(part) and part not in allowed and part not in unknown:
                unknown.append(part)
    if unknown:
        return ("第五章引用了第四章表4.3-1中没有的情景编号："
                + "、".join(unknown))
    return None
