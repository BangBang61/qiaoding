"""Placeholder contracts and validated decisions for reusable source items.

A reusable table is not written by the model: the chapter only emits a stable
placeholder line, and the exporter replaces it with the parsed source table.
Keeping the placeholder grammar in one module lets generation, validation and
docx insertion agree without sharing prompt text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CATALOG_VERSION = "reuse-catalog-v1"
CLASSIFIER_PROMPT_VERSION = "reuse-classifier-v1"

TABLE_PLACEHOLDER_RE = re.compile(
    r"【复用表[：:]\s*(?P<title>[^】]+?)\s*】\s*[（(]\s*占位\s*[)）]"
)
TABLE_CAPTION_RE = re.compile(
    r"^表\s*(?P<number>\d+(?:\s*[.\-－—]\s*\d+)*)\s*(?P<label>.*?)\s*(?:〔表题〕)?\s*$"
)
# Caption placeholder emitted when the source table had no caption of its own.
_SENTINEL_CAPTION_RE = re.compile(
    r"^\s*表\s*[XxＸｘ]\s*[-－—]\s*[YyＹｙ]\s*(?P<label>.*?)\s*(?:〔表题〕)?\s*$"
)

_TAG_RE = re.compile(r"〔[^〕]*〕")
_SPACE_RE = re.compile(r"[\s　]+")
_EDGE_RE = re.compile(r"^[：:，,。.;；、]+|[：:，,。.;；、]+$")

Decision = Literal[
    "verbatim", "partial", "regenerate",
    "structural_reuse", "structural_diagram", "real_placeholder", "table_screenshot",
]
Confidence = Literal["high", "medium", "low"]
DECISIONS = frozenset({
    "verbatim", "partial", "regenerate",
    "structural_reuse", "structural_diagram", "real_placeholder", "table_screenshot",
})
TABLE_DECISIONS = frozenset({"verbatim", "partial", "regenerate"})
IMAGE_DECISIONS = frozenset({
    "verbatim", "structural_reuse", "structural_diagram",
    "real_placeholder", "table_screenshot",
})
STRUCTURAL_DECISIONS = frozenset({"structural_reuse", "structural_diagram"})


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReuseDecision(StrictModel):
    """One agent judgement; never contains table cells or image bytes."""

    item_id: str = Field(min_length=1, max_length=128)
    item_type: Literal["table", "image"]
    decision: Decision
    confidence: Confidence
    reason: str = Field(min_length=1, max_length=240)
    title: str | None = Field(default=None, max_length=60)
    chapter_hint: str | None = Field(default=None, max_length=32)
    template_hint: str | None = Field(default=None, max_length=64)
    risks: list[str] = Field(default_factory=list, max_length=8)
    evidence: list[str] = Field(default_factory=list, max_length=4)


class ReuseResponse(StrictModel):
    items: list[ReuseDecision] = Field(default_factory=list, max_length=200)


@dataclass
class TablePlaceholder:
    line_index: int
    title: str
    placeholder: str
    caption: str = ""
    caption_number: str = ""


def clean_caption(text: str) -> str:
    return _TAG_RE.sub("", str(text or "")).strip()


def caption_parts(text: str) -> tuple[str, str]:
    """Return (number, label) for ``表2.1-1 企业基本情况一览表``."""
    match = TABLE_CAPTION_RE.match(clean_caption(text))
    if not match:
        return "", ""
    return match.group("number").strip(), match.group("label").strip()


def normalize_title(text: str) -> str:
    """Normalize a table caption or placeholder title for exact matching."""
    value = clean_caption(text)
    number, label = caption_parts(value)
    if number:
        value = label
    value = _SPACE_RE.sub("", value)
    return _EDGE_RE.sub("", value)


def table_placeholder(title: str) -> str:
    # Ordinary body text on purpose: the WeKnora prompt only allows a closed
    # tag set, and the placeholder is removed before delivery.
    return f"【复用表：{title}】（占位）"


def table_caption(number: str, label: str) -> str:
    return f"表{number} {label}〔表题〕"


def find_table_placeholders(markdown: str) -> list[TablePlaceholder]:
    """Find table placeholders; the caption is expected on the preceding line."""
    lines = str(markdown or "").splitlines()
    found: list[TablePlaceholder] = []
    for index, line in enumerate(lines):
        match = TABLE_PLACEHOLDER_RE.search(line)
        if not match:
            continue
        title = clean_caption(match.group("title"))
        if not title:
            continue
        caption = caption_number = ""
        # Chinese tables put the caption above the table, so look backwards first.
        for offset in (1, 2, 3):
            if index - offset < 0:
                break
            candidate = lines[index - offset].strip()
            if not candidate:
                continue
            number, label = caption_parts(candidate)
            if number:
                caption, caption_number = clean_caption(candidate), number
            break
        if not caption and index + 1 < len(lines):
            number, _label = caption_parts(lines[index + 1].strip())
            if number:
                caption, caption_number = clean_caption(lines[index + 1]), number
        found.append(TablePlaceholder(
            line_index=index, title=title, placeholder=clean_caption(match.group(0)),
            caption=caption, caption_number=caption_number,
        ))
    return found


def _caption_index(lines: list[str]) -> dict[str, int]:
    """Map normalized caption titles to their line index (first occurrence)."""
    index: dict[str, int] = {}
    for position, line in enumerate(lines):
        match = TABLE_CAPTION_RE.match(line.strip())
        if not match:
            continue
        title = normalize_title(match.group("label"))
        if title and title not in index:
            index[title] = position
    return index


def _caption_position(captions: dict[str, int], title: str) -> int | None:
    """Exact caption first, then a unique containment match.

    The writer often shortens a long generated title (e.g. drops the
    “企业5km范围内” prefix). Without this fallback the placeholder would be
    appended at the section end and the model-written table would survive as a
    duplicate.
    """
    if title in captions:
        return captions[title]
    if len(title) < 6:
        return None
    matches = [position for value, position in captions.items()
               if len(value) >= 6 and (value in title or title in value)]
    return matches[0] if len(matches) == 1 else None


def _section_end(lines: list[str], section: str) -> int | None:
    """Return the last body-line index of ``section`` in a single chapter."""
    if not section:
        return None
    start = None
    heading = re.compile(
        r"^〔(?:节标题|小节标题)〕\s*" + re.escape(section) + r"(?:[^\d.]|$)")
    for index, line in enumerate(lines):
        if heading.match(line.strip()):
            start = index
            break
    if start is None:
        return None
    end = len(lines) - 1
    for index in range(start + 1, len(lines)):
        if re.match(r"^〔(?:章标题|节标题)〕", lines[index].strip()):
            end = index - 1
            break
    while end > start and not lines[end].strip():
        end -= 1
    return end


def ensure_table_placeholders(markdown: str, items: list[dict]) -> tuple[str, list[str]]:
    """Place any missing reusable table placeholder where the chapter refers to it.

    The model is asked to place tables in their sections, but it occasionally
    omits the placeholder, or writes only the caption. A missing verbatim/partial
    table is a traceable loss, so the placeholder is inserted:

    1. directly under an existing caption with the same title;
    2. otherwise after the first prose line that cites the table's source number;
    3. otherwise at the end of the owner's chosen section, so the table number
       follows that section;
    4. otherwise appended at the chapter end, but only for the table's primary
       chapter (``fallback``), so a later candidate chapter cannot push the same
       table into an unrelated place such as 总则.
    """
    lines = str(markdown or "").splitlines()
    found = {normalize_title(placeholder.title)
             for placeholder in find_table_placeholders(markdown)}
    captions = _caption_index(lines)
    caption_lines = set(captions.values())
    insert_after: dict[int, list[str]] = {}
    appended: list[str] = []
    titles: list[str] = []
    for item in items or []:
        if item.get("item_type") != "table":
            continue
        if item.get("decision") not in {"verbatim", "partial"}:
            continue
        if item.get("role") == "reference":
            # The table is owned by another chapter; never place a copy here.
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        key = normalize_title(title)
        if key in found:
            continue
        caption = str(item.get("caption") or f"表X-Y {title}").strip()
        if "〔表题〕" not in caption:
            caption += "〔表题〕"
        block = [caption, table_placeholder(title)]
        caption_position = _caption_position(captions, key)
        if caption_position is not None:
            position = caption_position
            block = [table_placeholder(title)]
        elif item.get("fallback", True):
            position = None
            number, _label = caption_parts(caption)
            if number:
                pattern = re.compile(r"表\s*" + re.escape(number) + r"(?![\d.\-－—])")
                for index, line in enumerate(lines):
                    if index in caption_lines or TABLE_PLACEHOLDER_RE.search(line):
                        continue
                    if pattern.search(line):
                        position = index
                        break
            if position is None:
                # Place the owner table inside the section chosen during
                # placement, so its number follows that section and the table
                # is not pushed to the chapter end (e.g. 8.5 instead of 8.3).
                position = _section_end(lines, str(item.get("primary_section") or ""))
            if position is None:
                appended.append("\n".join(block))
                found.add(key)
                titles.append(title)
                continue
        else:
            continue
        insert_after.setdefault(position, []).extend(block)
        found.add(key)
        titles.append(title)
    if not insert_after and not appended:
        return markdown, titles
    output: list[str] = []
    for index, line in enumerate(lines):
        output.append(line)
        output.extend(insert_after.get(index, ()))
    text = "\n".join(output).rstrip()
    if appended:
        text += "\n\n" + "\n\n".join(appended)
    return text + "\n", titles


def _heading_tag_and_body(text: str) -> tuple[str, str]:
    """Return a semantic heading tag and body, accepting Markdown/prefix/suffix forms.

    Raw chapter drafts may use ``### 5.1 …〔节标题〕`` as well as the canonical
    ``〔节标题〕5.1 …``.  Table numbering must key off the same section either way.
    """
    line = str(text or "").strip()
    heading = re.match(r"^(#{1,6})\s+(.*)$", line)
    if heading:
        line = heading.group(2).strip()
    prefix = re.match(r"^〔([^〕]+)〕\s*", line)
    if prefix:
        return prefix.group(1).strip(), line[prefix.end():].strip()
    suffix = re.search(r"〔([^〕]+)〕\s*$", line)
    if suffix:
        return suffix.group(1).strip(), line[:suffix.start()].strip()
    if heading:
        level = len(heading.group(1))
        return ("章标题" if level <= 2 else "节标题" if level == 3 else "小节标题"), line
    return "", line


def renumber_tables(markdown: str, reserved: dict[str, str] | None = None) -> str:
    """Renumber table captions by their chapter/section and update citations.

    Source captions carry the original document numbering (e.g. 表3.1-1). Once a
    table is placed in the target plan it must follow the target chapter's
    numbering (e.g. 表2.1-1), and every prose reference must follow the caption.

    ``reserved`` maps a normalized caption title to a table number fixed by the
    requirement document (for example ``公司应急救援人员联系电话`` -> ``8.1-1``).
    A reserved number is kept and other captions are numbered around it, so the
    requirement-fixed table keeps its number regardless of where it appears.
    """
    source = str(markdown or "")
    lines = source.splitlines()
    chapter = section = ""
    counters: dict[str, int] = {}
    mapping: dict[str, str] = {}
    caption_lines: set[int] = set()
    fixed = {
        normalize_title(title): str(number).replace(" ", "")
        for title, number in (reserved or {}).items()
        if normalize_title(title) and number
    }
    fixed_by_prefix: dict[str, set[int]] = {}
    for number in fixed.values():
        match = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+)", number)
        if match:
            fixed_by_prefix.setdefault(match.group(1), set()).add(int(match.group(2)))
    used: dict[str, set[int]] = {}
    for index, raw in enumerate(lines):
        text = raw.strip()
        tag, body = _heading_tag_and_body(text)
        if tag in ("章标题", "专项标题", "板块标题"):
            match = re.match(r"^(\d+)", body)
            if match:
                chapter, section = match.group(1), ""
            continue
        if tag == "节标题":
            match = re.match(r"^(\d+(?:\.\d+))", body)
            if match:
                section = match.group(1)
            continue
        caption = TABLE_CAPTION_RE.match(text)
        sentinel = None
        if not caption:
            # A source table without its own caption emits ``表X-Y <title>``;
            # it is a real caption that still needs a number.
            sentinel = _SENTINEL_CAPTION_RE.match(text)
        if (not caption and not sentinel) or not chapter:
            continue
        caption_lines.add(index)
        old = re.sub(r"\s+", "", caption.group("number")) if caption else ""
        prefix = section or f"{chapter}.0"
        label = caption.group("label") if caption else sentinel.group("label")
        label_key = normalize_title(label)
        wanted = fixed.get(label_key)
        if not wanted:
            # A model-written label may differ slightly from the requirement
            # phrase; accept a unique containment match of meaningful length.
            matches = {
                number for title, number in fixed.items()
                if len(title) >= 4 and len(label_key) >= 4
                and (title in label_key or label_key in title)
            }
            if len(matches) == 1:
                wanted = matches.pop()
        new = ""
        if wanted:
            fixed_match = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+)", wanted)
            if fixed_match and fixed_match.group(1) == prefix:
                new = wanted
                counters[prefix] = max(counters.get(prefix, 0), int(fixed_match.group(2)))
                used.setdefault(prefix, set()).add(int(fixed_match.group(2)))
        if not new:
            counter = counters.get(prefix, 0)
            blocked = fixed_by_prefix.get(prefix, set()) | used.get(prefix, set())
            while (counter + 1) in blocked:
                counter += 1
            counter += 1
            counters[prefix] = counter
            used.setdefault(prefix, set()).add(counter)
            new = f"{prefix}-{counter}"
        if new == old:
            continue
        if old:
            mapping.setdefault(old, new)
        if sentinel is not None:
            lines[index] = re.sub(r"^(\s*)表\s*[XxＸｘ]\s*[-－—]\s*[YyＹｙ]",
                                  lambda m: m.group(1) + "表" + new, raw, count=1)
        else:
            lines[index] = re.sub(r"(^\s*表\s*)(\d+(?:\s*[.\-－—]\s*\d+)*)",
                                  lambda m: m.group(1) + new, raw, count=1)
    if not mapping:
        return source
    pattern = re.compile(r"表\s*(" + "|".join(
        re.escape(key) for key in sorted(mapping, key=len, reverse=True)) + r")(?![\d.\-－—])")
    lines = [line if index in caption_lines else pattern.sub(
        lambda m: "表" + mapping[m.group(1)], line) for index, line in enumerate(lines)]
    result = "\n".join(lines)
    return result + "\n" if source.endswith("\n") else result


def cleanup_reuse_tables(markdown: str) -> str:
    """Drop model-written Markdown tables directly below a reuse placeholder.

    The placeholder is the only content a chapter may emit for a reusable
    table; a duplicated pipe table would insert the data twice.
    """
    lines = str(markdown or "").splitlines()
    output: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        output.append(line)
        index += 1
        if not TABLE_PLACEHOLDER_RE.search(line):
            continue
        probe = index
        while probe < len(lines) and not lines[probe].strip():
            probe += 1
        if probe >= len(lines) or not lines[probe].lstrip().startswith("|"):
            continue
        while probe < len(lines) and (lines[probe].lstrip().startswith("|") or not lines[probe].strip()):
            probe += 1
        index = probe
    return "\n".join(output)
