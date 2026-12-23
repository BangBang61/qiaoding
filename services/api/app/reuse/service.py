"""Catalog storage, stage selection and placeholder validation."""
from __future__ import annotations

import json
from pathlib import Path

from app.storage import atomic_json

from .catalog import dedupe_tables
from .contracts import find_table_placeholders, normalize_title
from .insert import insert_tables as _insert_tables
from .placement import ensure_placements, owner_stages, reserved_numbers


def _deduped(value):
    """Catalogs built before structural dedupe may still carry table copies."""
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        value = {**value, "items": dedupe_tables(value["items"])}
    return value


def catalog_path(data_dir: str | Path, task_id: str) -> Path:
    return Path(data_dir) / "enterprise-facts" / str(task_id) / "reuse-catalog.json"


def load_task_catalog(data_dir: str | Path, task_id: str) -> dict | None:
    path = catalog_path(data_dir, task_id)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _deduped(value) if isinstance(value, dict) and isinstance(value.get("items"), list) else None


def save_run_catalog(root: str | Path, catalog: dict) -> Path:
    path = Path(root) / "reuse-catalog.json"
    atomic_json(path, catalog)
    return path


def load_run_catalog(root: str | Path) -> dict | None:
    path = Path(root) / "reuse-catalog.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _deduped(value) if isinstance(value, dict) and isinstance(value.get("items"), list) else None


_CONFIDENCE_ORDER = {"high": 3, "medium": 2, "low": 1}


def select_for_stage(catalog: dict | None, stage: int,
                     min_confidence: str = "medium",
                     document_type: str = "emergency_plan") -> list[dict]:
    """Return the fully reusable items a chapter may place.

    Only ``verbatim`` tables and ``verbatim`` / ``structural_reuse`` images
    enter the chapter prompt. ``partial`` tables stay in the catalog for human
    review; they are not turned into placeholders that cannot be auto-inserted.

    A reusable table has exactly one owning chapter resolved before any chapter
    is written. The owner may emit the placeholder; other candidate chapters
    receive a reference-only entry and must not place the table again.
    """
    if not catalog:
        return []
    ensure_placements(catalog)
    stage = int(stage)
    owners = owner_stages(document_type)
    output = []
    for item in catalog.get("items", []):
        if not isinstance(item, dict):
            continue
        if item.get("review_status") == "rejected":
            continue
        if item.get("item_type") == "table" and item.get("decision") != "verbatim":
            continue
        if item.get("item_type") == "image" and item.get("decision") not in {
                "verbatim", "structural_reuse"}:
            continue
        if _CONFIDENCE_ORDER.get(item.get("confidence"), 0) < _CONFIDENCE_ORDER.get(min_confidence, 2):
            continue
        candidate_stages = [int(value) for value in item.get("candidate_stages") or []
                            if isinstance(value, int) or str(value).isdigit()]
        required_in = [int(value) for value in item.get("required_in") or []
                       if isinstance(value, int) or str(value).isdigit()]
        required = stage in required_in
        role = "owner"
        if item.get("item_type") == "table":
            owner = item.get("primary_stage")
            if not isinstance(owner, int) or owner not in owners:
                continue
            if stage in {1, 11}:
                # 总则只写原则性内容，附图只放图；复用表从第 2 章起。
                continue
            if stage == owner:
                role = "owner"
            elif stage in candidate_stages:
                # 其他候选章节只能引用主表，不能再次放置或追加副本。
                role = "reference"
                required = False
            else:
                continue
            fallback = role == "owner"
        else:
            # Images keep the previous candidate-chapter behaviour.
            if stage == 1:
                continue
            if stage == 11 and not required:
                continue
            if stage not in candidate_stages and not required:
                continue
            primary = min([value for value in candidate_stages if value not in {1, 11}]
                          or candidate_stages or [stage])
            fallback = required or stage == primary
            owner = primary if required or stage == primary else None
        output.append({
            "item_id": item.get("item_id"),
            "item_type": item.get("item_type"),
            "title": item.get("title"),
            "caption": item.get("caption"),
            "decision": item.get("decision"),
            "confidence": item.get("confidence"),
            "chapter_hint": item.get("chapter_hint"),
            "template_hint": item.get("template_hint"),
            "rows": item.get("rows"),
            "cols": item.get("cols"),
            "required": required,
            "fallback": fallback,
            "role": role,
            "primary_stage": item.get("primary_stage") if item.get("item_type") == "table" else owner,
            "primary_section": item.get("primary_section"),
            "preferred_number": item.get("preferred_number"),
            "placement_source": item.get("placement_source"),
            "requirement_adjustment": item.get("requirement_adjustment"),
            "adjusted_from_number": item.get("adjusted_from_number"),
        })
    output.sort(key=lambda row: (
        row.get("role") != "owner",
        not row.get("required"),
        row.get("decision") != "verbatim",
        row.get("item_type") != "table",
        str(row.get("title") or ""),
    ))
    return output


def validate_placeholders(markdown: str, items: list[dict]) -> dict:
    """Compare expected reuse placeholders with what the chapter actually wrote.

    Only the owning chapter is expected to emit a placeholder. A placeholder
    for a table owned by another chapter is reported separately so the
    reference-only instruction is not silently violated.
    """
    expected = [item for item in items
                if item.get("decision") in {"verbatim", "partial"}
                and item.get("role", "owner") != "reference"]
    references = [item for item in items if item.get("role") == "reference"]
    found = find_table_placeholders(markdown)
    found_titles = [normalize_title(placeholder.title) for placeholder in found]
    found_set = set(found_titles)
    expected_titles = [normalize_title(item.get("title") or "") for item in expected]
    expected_set = set(expected_titles)
    reference_set = {normalize_title(item.get("title") or "") for item in references}
    missing = [item.get("title") for item in expected
               if normalize_title(item.get("title") or "") not in found_set]
    required_missing = [item.get("title") for item in expected
                        if item.get("required")
                        and normalize_title(item.get("title") or "") not in found_set]
    extra = [placeholder.title for placeholder in found
             if normalize_title(placeholder.title) not in expected_set
             and normalize_title(placeholder.title) not in reference_set]
    misplaced = [placeholder.title for placeholder in found
                 if normalize_title(placeholder.title) in reference_set]
    warnings = []
    if missing:
        warnings.append("reuse_placeholder_missing")
    if required_missing:
        warnings.append("reuse_required_missing")
    if extra:
        warnings.append("reuse_placeholder_unknown")
    if misplaced:
        warnings.append("reuse_placeholder_in_reference_chapter")
    return {
        "expected": expected_titles,
        "found": found_titles,
        "missing": missing,
        "required_missing": required_missing,
        "extra": extra,
        "misplaced": misplaced,
        "warnings": warnings,
    }


def insert_tables(docx_input, catalog: dict, output: str | Path | None = None):
    return _insert_tables(docx_input, catalog, output=output)
