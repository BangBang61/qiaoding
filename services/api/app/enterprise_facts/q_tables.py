"""Rule-based extraction of Q tables and source risk-potential statements.

Q tables are common in EIA/risk reports but are not ordinary field tables: the
final ``Q`` row and the ``q1/Q1`` column are not part of the risk-substance
schema. This module keeps the table's own Q expression as a source assertion so
the writing/calculation layer can use a Q<1 screening result instead of
dropping it.
"""
from __future__ import annotations

import re

from .registry import clean
from .tables import CellView, evidence, header_field, logical_rows

_TOTAL_LABELS = {"q", "q合计", "合计q", "合计", "总计", "q值", "q总", "qtotal"}
_RATIO_HEADER = re.compile(r"q\s*[1₁]?\s*/\s*q\s*[1₁]?|分项比值|比值", re.I)
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_GRADE = (
    re.compile(r"风险潜势\s*(?:为|是|[:：])?\s*([ⅠⅡⅢⅣⅤ]|[IV]+|\d)\s*级?"),
    re.compile(r"(?:环境风险等级|风险等级|风险级别)\s*(?:为|是|[:：])?\s*(一般|较大|重大)"),
)


def _number(text: str) -> float | None:
    match = _NUMBER.search(str(text or "").replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None


def _columns(row: list[CellView]) -> dict[str, int]:
    output: dict[str, int] = {}
    for index, view in enumerate(row):
        if header_field("risk_substances", view.text) == "name":
            output.setdefault("name", index)
        elif header_field("risk_substances", view.text) == "threshold_t":
            output.setdefault("threshold", index)
        elif header_field("risk_substances", view.text) == "mass_t":
            output.setdefault("mass", index)
        elif _RATIO_HEADER.search(clean(view.text)):
            output.setdefault("ratio", index)
    return output


def extract_q_assertions(report, block, binding, task, make_fact, stable_id, block_issues):
    """Return source_assertions facts for a Q table / risk-potential sentence."""
    if not block.table:
        return []
    rows = logical_rows(block)
    if not rows:
        return []
    output = []
    header_index = -1
    columns: dict[str, int] = {}
    for index, row in enumerate(rows[:5]):
        found = _columns(row)
        if "name" in found and (("threshold" in found and "mass" in found) or "ratio" in found):
            header_index, columns = index, found
            break
    if header_index >= 0:
        ratios = []
        total = None
        total_view = None
        header = rows[header_index]
        for row in rows[header_index + 1:]:
            if not row:
                continue
            nonempty = [view for view in row if view.text.strip()]
            if not nonempty:
                continue
            label = clean(nonempty[0].text)
            values = [(index, view) for index, view in enumerate(row) if view.text.strip()]
            if label.lower() in _TOTAL_LABELS:
                candidates = [(index, view) for index, view in values if index != 0]
                if not candidates:
                    candidates = values
                for index, view in candidates:
                    number = _number(view.text)
                    if number is not None:
                        total, total_view = number, view
                        break
                continue
            if sum(header_field("risk_substances", view.text) is not None for view in row) >= 2:
                continue
            if "ratio" in columns and columns["ratio"] < len(row):
                number = _number(row[columns["ratio"]].text)
                if number is not None:
                    ratios.append(number)
            elif "mass" in columns and "threshold" in columns:
                mass = _number(row[columns["mass"]].text) if columns["mass"] < len(row) else None
                threshold = _number(row[columns["threshold"]].text) if columns["threshold"] < len(row) else None
                if mass is not None and threshold:
                    ratios.append(mass / threshold)
        if total is None and ratios:
            total = sum(ratios)
        if total is not None and total > 0:
            raw = total_view.text.strip() if total_view is not None else f"{total:.6g}"
            evs = [evidence(report, block, raw, view=total_view)] if total_view is not None else []
            if not evs:
                # Header plus any numeric cell still anchor the table reading.
                for view in header:
                    if view.text.strip():
                        evs.append(evidence(report, block, view.text, view=view))
                        break
            if evs:
                output.append(make_fact(
                    report, block, binding, task, "source_assertions.q_expression", raw, evs,
                    record_id=stable_id(report.document_id, block.block_id, "q_table", header_index),
                    scope="Q表合计",
                    issues=[*block_issues, "source_statement_applicability_unverified", "q_table_screening"],
                ))
    # A report may state the source risk potential/grade in a table cell or
    # caption. Keep the source wording; it is not the current HJ 941 grade.
    text = block.text or ""
    found_grade = False
    for pattern in _GRADE:
        if found_grade:
            break
        for match in pattern.finditer(text):
            start = match.start(1)
            context = text[max(0, start - 120):match.end(1) + 40]
            # Skip the standard's conditional rule ("当Q<1时，该项目风险潜势为I")
            # and keep the project-specific conclusion ("本项目...风险潜势为I").
            if re.search(r"当\s*Q|若|如果", context):
                continue
            if not re.search(r"本项目|本企业|该公司|企业|厂区", context):
                continue
            if re.search(r"标准|规范|分级方法|示例|例如|目录", context):
                continue
            raw = match.group(1)
            quote = text[start:match.end(1)]
            if not quote:
                continue
            output.append(make_fact(
                report, block, binding, task, "source_assertions.grade", raw,
                [evidence(report, block, quote, start=start)],
                record_id=stable_id(report.document_id, block.block_id, "source_grade", start),
                scope="来源表述",
                issues=[*block_issues, "source_statement_applicability_unverified"],
            ))
            found_grade = True
            break
    return output
