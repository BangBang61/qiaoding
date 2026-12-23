"""Stage A: freeze which source tables/images may be copied and where.

The catalog is built from the lossless ``source_materials`` produced during
extraction. Deterministic rules pre-screen obvious cases; an optional model
may refine the decision. Either way the model only labels an existing item,
so table cells and image bytes stay under code control.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from app.storage import atomic_json

from .contracts import (
    CATALOG_VERSION,
    CLASSIFIER_PROMPT_VERSION,
    DECISIONS,
    IMAGE_DECISIONS,
    TABLE_DECISIONS,
    TABLE_CAPTION_RE,
    normalize_title,
)
from .prompt import classify_items
from .quality import malformed_table_reason

REUSABLE_PATTERN = re.compile(
    r"基本情况|基础信息|企业信息|设备|原辅料|原辅材料|原料|物料|产品方案|"
    r"物资|器材|通讯录|联系电话|联系方式|通信联络|联络方式|联系人|"
    r"受体|保护目标|危废|废物|应急队伍|指挥部成员|指挥机构|人员名单|"
    r"经济技术指标|主要指标|功能分区|项目组成|产排污环节|环保设施|治理设施|"
    r"设施|危险有害特性|理化性质"
)
DERIVED_PATTERN = re.compile(
    r"Q\s*值|临界量|风险分级|分级矩阵|差距分析|整改计划|评估打分|"
    r"评分表|评估表|计算表|矩阵表|风险等级|等级划分|"
    r"分析|评估|检查|维护|保养|故障|监测结果|监测数据|质量现状|检测|核算"
)
# Working drafts and unconfirmed source data are not copied into a formal plan.
PROVISIONAL_PATTERN = re.compile(r"待核实|待确认|框架|拟定|环评阶段|设计值|资料清单")
# Full-width merged rows are in-table group headings, not data rows to split.
_STRUCTURAL_ROW_RISK_RE = re.compile(
    r"分组行|分组标题|结构行|整行合并|拆分.*分组|分组.*拆分")
_ADVISORY_RISK_RE = re.compile(
    r"no_caption|表题|标题|年用量|用量|数量|stale|时点|核对|确认|建议|待补")
_BLOCKING_RISK_RE = re.compile(
    r"foreign_subject|derived_table|provisional|无法|其他企业|过期|公式|"
    r"空表|占位|缺失|矛盾|冲突|删除|替换|时点不明|来源不明|待核实|待确认|资料清单")
COMPANY_PATTERN = re.compile(
    r"[㐀-鿿A-Za-z0-9（）()·&.\-]{2,}"
    r"(?:有限责任公司|股份有限公司|有限公司|分公司|公司|厂)"
)
REAL_IMAGE_PATTERN = re.compile(
    r"平面布置|总平面|地理位置|区位图|管网|受体|保护目标|物资分布|"
    r"疏散路线|风险源分布|事故废水走向|卫星|影像|地图"
)
STRUCTURE_IMAGE_PATTERN = re.compile(
    r"应急响应|响应程序|组织架构|组织机构|预案体系|体系构成|"
    r"工艺流程|三级防控|预警流程|处置流程|关系图"
)
TABLE_IMAGE_PATTERN = re.compile(r"表格|清单截图|台账截图")

TOPIC_STAGES = {
    "企业概况": (1, 2),
    "生产规模与项目": (2, 3),
    "生产工艺与设备": (2, 3),
    "原辅材料与储运": (2, 3),
    "废气与治理": (2, 3, 6),
    "废水与排水": (3, 6, 11),
    "固废与危险废物": (7,),
    "自然环境": (2,),
    "环境质量与功能区": (2, 3),
    "周边环境保护目标": (2, 3, 11),
    "风险识别与评价": (3,),
    "防控与应急措施": (5, 6, 8),
    "整改事项": (5, 9),
    "培训演练": (9,),
}
CAPTION_STAGES = (
    (re.compile(r"基本情况|概况"), (2,)),
    (re.compile(r"设备|原辅料|原料|物料|产品方案"), (2, 3)),
    (re.compile(r"受体|保护目标|敏感目标"), (2, 3, 11)),
    (re.compile(r"物资|器材|装备"), (6, 8)),
    (re.compile(r"通讯|联系电话|联系方式|联系人|指挥部|应急队伍|人员"), (4, 8, 10)),
    (re.compile(r"危废|废物"), (7,)),
    (re.compile(r"风险源|风险因素|事故类型"), (3,)),
    (re.compile(r"管网|排水|事故废水"), (6, 11)),
)
DEFAULT_STAGES = (2, 3, 6, 8)
FIGURE_CAPTION_RE = re.compile(
    r"^(?:附\s*)?图\s*\d+(?:\s*[.\-－—]\s*\d+)*\s*[:：]?\s*")
IMAGE_STAGE_RULES = (
    (re.compile(r"平面|总平面|布置"), (2, 11)),
    (re.compile(r"受体|保护目标"), (2, 3, 11)),
    (re.compile(r"管网|雨水|污水|排水"), (3, 6, 11)),
    (re.compile(r"物资|器材"), (8, 11)),
    (re.compile(r"疏散"), (11,)),
    (re.compile(r"风险源"), (3, 11)),
    (re.compile(r"事故废水|走向"), (6, 11)),
    (re.compile(r"响应程序|流程"), (6, 11)),
    (re.compile(r"地理位置|区位"), (2, 11)),
)


def _source_materials(facts) -> list[dict]:
    if isinstance(facts, dict):
        return list(facts.get("source_materials") or [])
    return list(getattr(facts, "source_materials", []) or [])


def _subjects(facts) -> list:
    if isinstance(facts, dict):
        return list(facts.get("subjects") or [])
    return list(getattr(facts, "subjects", []) or [])


def _target_names(facts) -> list[str]:
    names: list[str] = []
    for subject in _subjects(facts):
        if isinstance(subject, dict):
            names.append(str(subject.get("name") or ""))
            names.extend(str(alias) for alias in subject.get("aliases") or [])
        else:
            names.append(str(getattr(subject, "name", "") or ""))
            names.extend(str(alias) for alias in getattr(subject, "aliases", []) or [])
    return [name for name in dict.fromkeys(names) if name]


def _caption_of(item: dict) -> tuple[str, str, str]:
    """Return (caption, number, label) from adjacent context or section path."""
    candidates: list[str] = []
    for evidence in item.get("context") or []:
        if isinstance(evidence, dict):
            candidates.append(str(evidence.get("quote") or ""))
    candidates.extend(str(part) for part in item.get("section_path") or [])
    for candidate in candidates:
        for line in candidate.splitlines():
            line = line.strip()
            match = TABLE_CAPTION_RE.match(line)
            if match:
                return line, match.group("number").strip(), match.group("label").strip()
    # A section heading like "2.4主要生产设备" is still a usable label.
    section = next((str(part).strip() for part in reversed(item.get("section_path") or [])
                    if str(part).strip()), "")
    return "", "", section


def _grid_of(item: dict) -> tuple[list[dict], int]:
    table = item.get("table") or {}
    rows: list[dict] = []
    ncols = 0
    for row in table.get("rows") or []:
        cells = []
        for cell in row.get("cells") or []:
            column = int(cell.get("grid_column") or 0)
            span = max(1, int(cell.get("colspan") or 1))
            cells.append({
                "text": str(cell.get("text") or ""),
                "grid_column": column,
                "colspan": span,
                "vertical_merge": cell.get("vertical_merge"),
                "merge_anchor": cell.get("merge_anchor"),
            })
            ncols = max(ncols, column + span)
        rows.append({
            "grid_before": int(row.get("grid_before") or 0),
            "grid_after": int(row.get("grid_after") or 0),
            "cells": cells,
        })
    return rows, ncols


def _row_text(row: dict) -> str:
    return " | ".join(
        str(cell.get("text") or "").replace("\n", " ").strip()
        for cell in sorted(row.get("cells") or [], key=lambda value: value["grid_column"])
    ).strip()


def _is_structural_row(row: dict, ncols: int) -> bool:
    """A full-width merged row used as an in-table product/project group heading.

    These rows carry no material data of their own; they only split the rows
    below into groups.  They must not be treated as data rows that need
    replacement or deletion when judging whether a table can be reused.
    """
    cells = [
        cell for cell in row.get("cells") or []
        if str(cell.get("text") or "").strip()
    ]
    if len(cells) != 1:
        return False
    cell = cells[0]
    start = int(cell.get("grid_column") or 0)
    span = max(1, int(cell.get("colspan") or 1))
    # Full-width, or full-width after an empty leading index column.
    return start <= 1 and start + span >= ncols


def _structural_rows(rows: list[dict], ncols: int) -> list[dict]:
    return [
        {"row": index + 1, "text": _row_text(row)[:120]}
        for index, row in enumerate(rows)
        if _is_structural_row(row, ncols)
    ]


def _data_preview(rows: list[dict], start: int, count: int, ncols: int) -> list[str]:
    """Preview data rows only; in-table group headings are listed separately."""
    output = []
    for row in rows[start:]:
        if _is_structural_row(row, ncols):
            continue
        text = _row_text(row)
        if text:
            output.append(text[:240])
        if len(output) >= count:
            break
    return output


def _structure_key(rows: list[dict], ncols: int) -> str:
    canonical = json.dumps(
        [[{
            "text": cell.get("text"),
            "grid_column": cell.get("grid_column"),
            "colspan": cell.get("colspan"),
            "vertical_merge": cell.get("vertical_merge"),
        } for cell in row.get("cells", [])] for row in rows],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(f"{ncols}|{canonical}".encode("utf-8")).hexdigest()


def _table_structure_key(item: dict) -> str | None:
    """Structure-only key for a frozen catalog table item."""
    rows = (item.get("table") or {}).get("rows") or []
    if not rows:
        return None
    return _structure_key(rows, int(item.get("cols") or 0))


def dedupe_tables(items: list[dict]) -> list[dict]:
    """Collapse table items whose frozen grids are identical.

    The same table is routinely copied into several source documents (for
    example an emergency-material table repeated in the risk report and the
    material inventory). Keying only on structure keeps one entry, so one
    physical table cannot fill two placeholders with identical content.
    """
    kept: dict[str, dict] = {}
    output: list[dict] = []
    for item in items:
        if item.get("item_type") != "table":
            output.append(item)
            continue
        key = _table_structure_key(item)
        if key is None:
            output.append(item)
            continue
        existing = kept.get(key)
        if existing is None:
            kept[key] = item
            output.append(item)
            continue
        existing["candidate_stages"] = sorted(set(existing.get("candidate_stages") or [])
                                               | set(item.get("candidate_stages") or []))
        existing["required_in"] = sorted(set(existing.get("required_in") or [])
                                         | set(item.get("required_in") or []))
        existing["duplicates"] = sorted(set(existing.get("duplicates") or [])
                                        | {str(item.get("material_id") or "")}
                                        | set(item.get("duplicates") or []))
        # Prefer a copy that carries a caption; it gives the table a real title.
        if not existing.get("caption") and item.get("caption"):
            for field in ("caption", "caption_number", "title", "filename", "as_of"):
                if item.get(field):
                    existing[field] = item[field]
    return output


def _candidate_stages(topics: list[str], caption: str) -> list[int]:
    stages: set[int] = set()
    for topic in topics:
        stages.update(TOPIC_STAGES.get(str(topic), ()))
    for pattern, values in CAPTION_STAGES:
        if pattern.search(caption):
            stages.update(values)
    # 表类条目不进总则（第 1 章）：总则不含数据表。
    stages.discard(1)
    return sorted(stages or DEFAULT_STAGES)


def _image_title(caption: str) -> str:
    value = FIGURE_CAPTION_RE.sub("", caption or "").strip()
    return value or (caption or "").strip()


def _image_stages(text: str) -> list[int]:
    stages: set[int] = set()
    for pattern, values in IMAGE_STAGE_RULES:
        if pattern.search(text):
            stages.update(values)
    return sorted(stages or (11,))


def _foreign_subject(caption: str, names: list[str]) -> bool:
    known = {re.sub(r"\s+", "", name) for name in names if name}
    for match in COMPANY_PATTERN.finditer(caption or ""):
        name = re.sub(r"\s+", "", match.group(0))
        if name and name not in known:
            return True
    return False


def _rule_decision(caption: str, title: str, rows: list[dict], ncols: int,
                   names: list[str], header: str = "") -> tuple[str, str, list[str]]:
    text = f"{caption} {title} {header}"
    if len(rows) < 2 or ncols < 2:
        return "regenerate", "low", ["too_small"]
    if DERIVED_PATTERN.search(text):
        return "regenerate", "high", ["derived_table"]
    if PROVISIONAL_PATTERN.search(caption or title):
        return "regenerate", "medium", ["provisional_source"]
    if _foreign_subject(caption or title, names):
        return "regenerate", "high", ["foreign_subject"]
    if REUSABLE_PATTERN.search(text):
        risks = [] if caption else ["no_caption"]
        return "verbatim", "high" if caption else "medium", risks
    return "regenerate", "low", ["no_caption" if not caption else "not_a_registered_reusable_type"]


def _apply_structural_row_guard(item: dict, rule_decision: str) -> None:
    """Restore the rule verdict when partial was caused only by group rows.

    A model may read a full-width merged group heading as a row that needs
    splitting.  Such rows are structure, not data, so they alone must not turn
    a reusable ledger table into ``partial``.  A real blocker (other company,
    derived table, missing data, ...) still keeps the model's partial verdict.
    """
    if (item.get("item_type") != "table"
            or item.get("decision") != "partial"
            or rule_decision != "verbatim"
            or not item.get("structural_rows")):
        return
    if _BLOCKING_RISK_RE.search(str(item.get("reason") or "")):
        return
    risks = [str(risk) for risk in item.get("risks") or []]
    remaining = [risk for risk in risks if not _STRUCTURAL_ROW_RISK_RE.search(risk)]
    if any(_BLOCKING_RISK_RE.search(risk) for risk in remaining):
        return
    if any(not _ADVISORY_RISK_RE.search(risk) for risk in remaining):
        return
    item["decision"] = "verbatim"
    item["confidence"] = "medium"
    reason = str(item.get("reason") or "").strip()
    item["reason"] = (
        "含整行合并的结构分组行；分组行不计入需要替换或删除的数据行，"
        "按表体原样复用。" + (f"模型原判定：{reason}" if reason else "")
    )
    item["risks"] = remaining
    item["decided_by"] = "agent_structural_guard"


def _rule_image_decision(caption: str, label: str) -> tuple[str, str, list[str]]:
    text = f"{caption} {label}"
    if TABLE_IMAGE_PATTERN.search(text):
        return "table_screenshot", "medium", ["table_screenshot"]
    if STRUCTURE_IMAGE_PATTERN.search(text):
        return "structural_diagram", "medium", ["structure_may_be_outdated"]
    if REAL_IMAGE_PATTERN.search(text):
        return "verbatim", "high", []
    return "verbatim", "medium", []


def _item_id(prefix: str, value: str) -> str:
    return f"{prefix}-{hashlib.sha1(value.encode('utf-8')).hexdigest()[:16]}"


def _post_validate(item: dict, names: list[str]) -> None:
    if item["item_type"] == "table":
        if item["decision"] not in TABLE_DECISIONS:
            item["decision"] = "regenerate"
            item["confidence"] = "low"
            item["risks"] = sorted(set([*(item.get("risks") or []), "invalid_decision"]))
        if item["decision"] == "verbatim":
            if set(item.get("risks") or ()) & {"foreign_subject", "derived_table"}:
                item["decision"] = "regenerate"
                item["confidence"] = "low"
            if _foreign_subject(f"{item.get('caption') or ''} {item.get('title') or ''}", names):
                item["decision"] = "regenerate"
                item["confidence"] = "low"
                item["risks"] = sorted(set([*(item.get("risks") or []), "foreign_subject"]))
            if not item.get("caption"):
                item["confidence"] = "medium"
            if normalize_title(item.get("title") or "") in {"表格", "表", "来源表格"}:
                item["decision"] = "regenerate"
                item["confidence"] = "low"
                item["risks"] = sorted(set([*(item.get("risks") or []), "missing_title"]))
    else:
        if item["decision"] not in IMAGE_DECISIONS:
            item["decision"] = "real_placeholder"
            item["confidence"] = "low"
    if item["decision"] not in DECISIONS:
        item["decision"] = "regenerate"
        item["confidence"] = "low"


def build_reuse_catalog(
    facts,
    *,
    model=None,
    target_names: list[str] | None = None,
    max_items: int = 80,
    images: list[dict] | None = None,
    as_of: str | None = None,
    overrides: dict[str, dict] | None = None,
    log_path: str | Path | None = None,
) -> dict:
    """Build a frozen catalog from one extraction snapshot."""
    names = list(target_names or _target_names(facts))
    if as_of is None:
        as_of = facts.get("report_as_of") if isinstance(facts, dict) else getattr(facts, "report_as_of", None)
    items: list[dict] = []
    seen: dict[str, dict] = {}
    for source in _source_materials(facts):
        if not source.get("table"):
            continue
        rows, ncols = _grid_of(source)
        if not rows:
            continue
        caption, number, label = _caption_of(source)
        title = label or normalize_title(caption) or (source.get("section_path") or ["表格"])[-1]
        topic_list = [str(topic) for topic in source.get("topics") or []]
        key = _structure_key(rows, ncols)
        if key in seen:
            # A copy of the same table in another document is still the same
            # table; merge where it may be used instead of offering it twice.
            seen[key]["duplicates"] = sorted(set([
                *(seen[key].get("duplicates") or []), str(source.get("material_id") or ""),
            ]))
            seen[key]["candidate_stages"] = sorted(
                set(seen[key].get("candidate_stages") or [])
                | set(_candidate_stages(topic_list, caption)))
            continue
        header_index = next(
            (index for index, row in enumerate(rows)
             if not _is_structural_row(row, ncols)),
            0,
        )
        header = _row_text(rows[header_index])[:240] if rows else ""
        sample_rows = _data_preview(rows, header_index + 1, 3, ncols)
        structural_rows = _structural_rows(rows, ncols)
        decision, confidence, risks = _rule_decision(
            caption, title, rows, ncols, names, header)
        item = {
            "item_id": _item_id("tbl", str(source.get("material_id") or key)),
            "item_type": "table",
            "material_id": source.get("material_id"),
            "document_id": (source.get("evidence") or [{}])[0].get("document_id")
            if source.get("evidence") else None,
            "filename": (source.get("evidence") or [{}])[0].get("filename")
            if source.get("evidence") else None,
            "caption": caption,
            "title": title,
            "caption_number": number,
            "section_path": list(source.get("section_path") or []),
            "topics": topic_list,
            "as_of": source.get("as_of"),
            "rows": len(rows),
            "cols": ncols,
            "header": [header] if header else [],
            "sample_rows": sample_rows,
            "structural_rows": structural_rows,
            "table": {"rows": rows},
            "col_widths_twips": (list((source.get("table") or {}).get("grid_cols") or [])
                                 or None),
            "candidate_stages": _candidate_stages(topic_list, caption),
            "required_in": [],
            "decision": decision,
            "confidence": confidence,
            "reason": "规则判定" if decision == "verbatim" else "规则判定：不按原样复用",
            "chapter_hint": None,
            "template_hint": None,
            "risks": risks,
            "evidence": [caption] if caption else [],
            "decided_by": "rule",
            "review_status": "pending",
            "input_sha256": hashlib.sha256(
                json.dumps(
                    [caption, title, header, sample_rows, structural_rows],
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest(),
            "duplicates": [],
        }
        seen[key] = item
        items.append(item)

    for image in images or []:
        caption = str(image.get("caption") or image.get("semantic_label") or "")
        title = _image_title(caption) or "来源图片"
        decision, confidence, risks = _rule_image_decision(
            caption, str(image.get("semantic_label") or ""))
        items.append({
            "item_id": _item_id("img", str(image.get("image_id") or image.get("png_file") or title)),
            "item_type": "image",
            "image_id": image.get("image_id"),
            "material_id": None,
            "document_id": image.get("document_id"),
            "filename": image.get("filename"),
            "caption": caption,
            "title": title,
            "section_path": [],
            "topics": [],
            "as_of": image.get("material_as_of"),
            "rows": 0,
            "cols": 0,
            "context": str(image.get("context") or "")[:400],
            "semantic_label": image.get("semantic_label") or "",
            "png_file": image.get("png_file"),
            "candidate_stages": _image_stages(
                f"{caption} {image.get('semantic_label') or ''}"),
            "required_in": [],
            "decision": decision,
            "confidence": confidence,
            "reason": "规则判定：来源图片",
            "chapter_hint": None,
            "template_hint": None,
            "risks": risks,
            "evidence": [caption] if caption else [],
            "decided_by": "rule",
            "review_status": "pending",
            "input_sha256": hashlib.sha256(caption.encode("utf-8")).hexdigest(),
            "duplicates": [],
        })

    items.sort(key=lambda item: (
        bool((overrides or {}).get(item["item_id"], {}).get("required_in")),
        item["decision"] != "verbatim",
        item["confidence"] != "high",
        item["item_type"] != "table",
        item["title"],
    ))
    items = items[:max_items]
    rule_decisions = {item["item_id"]: item["decision"] for item in items}

    if model is not None and items:
        try:
            decisions = classify_items(
                items, model, target_names=names, as_of=as_of, log_path=log_path)
        except Exception:
            decisions = {}
        for item in items:
            decision = decisions.get(item["item_id"])
            if not decision:
                continue
            item.update({
                "decision": decision["decision"],
                "confidence": decision["confidence"],
                "reason": decision["reason"],
                "risks": sorted(set([*(item.get("risks") or []), *(decision.get("risks") or [])])),
                "evidence": decision.get("evidence") or item.get("evidence") or [],
                "decided_by": "agent",
            })
            if decision.get("title"):
                item["title"] = str(decision["title"])[:60]
            if decision.get("chapter_hint"):
                item["chapter_hint"] = decision["chapter_hint"]
            if decision.get("template_hint"):
                item["template_hint"] = decision["template_hint"]

    for item in items:
        _apply_structural_row_guard(item, rule_decisions.get(item["item_id"], ""))
    for item in items:
        _post_validate(item, names)
    if overrides:
        for item in items:
            override = overrides.get(item["item_id"])
            if not override:
                continue
            for key in ("decision", "confidence", "review_status", "note", "required_in",
                        "chapter_hint", "template_hint"):
                if key in override:
                    item[key] = override[key]
            item["decided_by"] = "human" if "decision" in override else item.get("decided_by", "rule")
        for item in items:
            _post_validate(item, names)

    # Last gate: never let a structurally broken table be auto-reused. The
    # model and human overrides may still keep it in the catalog for review,
    # but only as a regenerate item.
    for item in items:
        if item.get("item_type") != "table":
            continue
        reason = malformed_table_reason(item)
        if reason:
            item["decision"] = "regenerate"
            item["confidence"] = "low"
            item["risks"] = sorted(set([
                *(item.get("risks") or []), f"malformed_table:{reason}",
            ]))
            item["note"] = f"malformed_table:{reason}"

    # Physicochemical / hazard-property tables from source reports are not
    # reused verbatim (they are often stale or should come from the fixed MSDS
    # library instead). Apply the same title policy as the export filter, but
    # at catalog level and with an explicit origin exemption so MSDS-origin
    # tables are never blocked.
    apply_source_table_policy(items)

    return {
        "version": CATALOG_VERSION,
        "prompt_version": CLASSIFIER_PROMPT_VERSION,
        "task_id": facts.get("task_id") if isinstance(facts, dict) else getattr(facts, "task_id", None),
        "target_subject_id": facts.get("target_subject_id") if isinstance(facts, dict)
        else getattr(facts, "target_subject_id", None),
        "target_names": names,
        "report_as_of": as_of,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "items": items,
    }


def apply_source_table_policy(items: list[dict]) -> None:
    """Downgrade source-report physicochemical/hazard tables to regenerate.

    Mirrors the export-time ``REUSE_SKIP_TITLE_PATTERNS`` policy at catalog
    level; ``origin == "msds"`` fixed safety cards are exempt.
    """
    pattern = os.getenv("REUSE_SKIP_TITLE_PATTERNS", "理化性质|危险特性").strip()
    if not pattern:
        return
    skip = re.compile(pattern)
    for item in items:
        if not isinstance(item, dict) or item.get("item_type") != "table":
            continue
        if item.get("origin") == "msds":
            continue
        title_text = f"{item.get('title') or ''} {item.get('caption') or ''}"
        if skip.search(title_text) and item.get("decision") in {"verbatim", "partial"}:
            item["decision"] = "regenerate"
            item["confidence"] = "low"
            item["risks"] = sorted(set([
                *(item.get("risks") or []), "source_physchem_table_not_reused",
            ]))
            item["note"] = "source_physchem_table_not_reused"


def load_overrides(path: str | Path | None) -> dict[str, dict]:
    if not path:
        return {}
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items() if isinstance(item, dict)}


def write_catalog(catalog: dict, path: str | Path) -> None:
    atomic_json(Path(path), catalog)
