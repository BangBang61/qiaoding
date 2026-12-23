"""Import MSDS (chemical safety data sheet) tables as reusable plan tables.

Only chemicals that the extracted facts mark as ``risk_substances`` are used.
The MSDS folder is a fixed local library; nothing is uploaded to WeKnora and
no report-specific table positions are hard-coded. Matching is exact-name or
an explicit general synonym; fuzzy matches are never auto-used.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import OrderedDict
from datetime import date
from pathlib import Path

SCHEMA_VERSION = "msds-import-v2"
DEFAULT_FOLDER_NAME = "8-MSDS(化学品安全卡）(1)"
# General chemical synonyms, not enterprise-specific data.
SYNONYMS = {
    "废机油": "机油",
    "钛白粉": "二氧化钛",
}
# Fields inside facts.json risk_substances that may carry the chemical name.
NAME_FIELDS = ("name", "substance_name", "chemical_name", "material_name")
_CAS_RE = re.compile(r"^\d{2,7}-\d{2}-\d$")


def default_msds_dir() -> Path | None:
    env = os.getenv("MSDS_DIR", "").strip()
    if env and Path(env).is_dir():
        return Path(env)
    # services/api/app/reuse/msds_import.py -> project root is parents[6]
    root = Path(__file__).resolve().parents[6]
    candidate = root / DEFAULT_FOLDER_NAME
    return candidate if candidate.is_dir() else None


def _norm_name(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"的?理化性质及危险特性.*$", "", text)
    text = re.sub(r"物质安全数据表|化学品安全技术说明书|安全数据表", "", text)
    return re.sub(r"\s+", "", text)


def _fact_value(field):
    return field.get("value") if isinstance(field, dict) else field


def risk_substance_names(facts: dict) -> list[str]:
    names: "OrderedDict[str, None]" = OrderedDict()
    for record in facts.get("risk_substances") or []:
        fields = record.get("fields") or {}
        for key in NAME_FIELDS:
            name = _fact_value(fields.get(key))
            if isinstance(name, str) and name.strip() and name.strip() not in {"水", "电"}:
                names[name.strip()] = None
                break
    return list(names)


def _index_folder(folder: Path) -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = {}
    for path in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if (not path.is_file() or path.name.startswith("~$")
                or path.suffix.lower() not in {".doc", ".docx"}):
            continue
        parts = path.stem.split("_")
        cas = next((part for part in parts if _CAS_RE.match(part)), None)
        name_part = next(
            (part for part in reversed(parts)
             if part != cas and not re.fullmatch(r"\d+", part)), path.stem)
        name = _norm_name(name_part)
        if name:
            index.setdefault(name, []).append(path)
    return index


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _convert_doc_to_docx(source: Path, target: Path) -> None:
    errors = []
    if os.name == "nt":
        script = (
            "$ErrorActionPreference='Stop';"
            "$w=New-Object -ComObject Word.Application; $w.Visible=$false; $w.DisplayAlerts=0;"
            f"$d=$w.Documents.Open({_ps_quote(str(source))},$false,$true);"
            f"$d.SaveAs([ref]{_ps_quote(str(target))},[ref]12);"
            "try{$d.Close($false)}catch{}; try{$w.Quit()}catch{};"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True, text=True, timeout=180)
            # Word 2007 的 Quit 偶尔报 RPC 错误，但目标文件已经写出，按文件判断成功。
            if target.is_file():
                return
            errors.append("word_com_no_output")
        except Exception as exc:  # noqa: BLE001 - fall through to LibreOffice
            errors.append(type(exc).__name__)
    # Linux/Docker（以及 Windows 无 Word 或 COM 失败）回退到 LibreOffice。
    try:
        from app.reference_library.legacy_doc import convert_doc
        target.write_bytes(convert_doc(source.read_bytes()))
        return
    except Exception as exc:  # noqa: BLE001
        errors.append(type(exc).__name__)
    raise RuntimeError("msds_doc_conversion_failed:" + ",".join(errors))


def _col_widths_cm(table, ncols: int) -> list[float] | None:
    """Keep the source table's column proportions, scaled to plan width (9000 twips)."""
    from docx.oxml.ns import qn

    grid = [int(g.get(qn("w:w"))) for g in table._tbl.tblGrid.gridCol_lst]
    if len(grid) != ncols or sum(grid) <= 0:
        return None
    scaled = [max(1, round(w * 9000 / sum(grid))) for w in grid]
    scaled[-1] += 9000 - sum(scaled)
    return [round(w / 1440 * 2.54, 3) for w in scaled]


def _table_item(source: Path, chemical: str, digest: str) -> dict:
    from docx import Document
    from app.reference_library.parser import _table_data

    with tempfile.TemporaryDirectory(prefix="msds-") as tmp:
        if source.suffix.lower() == ".docx":
            target = source
        else:
            target = Path(tmp) / "source.docx"
            _convert_doc_to_docx(source, target)
        document = Document(str(target))
        if not document.tables:
            raise ValueError("msds_table_missing")
        table = max(document.tables, key=lambda item: len(item.rows) * len(item.columns))
        issues = []
        parsed = _table_data(table, f"msds:{digest[:12]}", None, issues)
    rows = [
        {"grid_before": row.grid_before, "grid_after": row.grid_after,
         "cells": [cell.model_dump(exclude_none=True) for cell in row.cells]}
        for row in parsed.rows
    ]
    cols = max((cell["grid_column"] + cell["colspan"]
                for row in rows for cell in row["cells"]), default=0)
    if not rows or cols <= 0:
        raise ValueError("msds_table_empty")
    first = rows[0]["cells"]
    header = [" | ".join(str(cell.get("text") or "") for cell in first)]
    sample = [" | ".join(str(cell.get("text") or "") for cell in row["cells"])
              for row in rows[1:4]]
    title = f"{chemical}理化性质及危险特性表"
    return {
        "item_id": f"msds-{digest[:16]}",
        "col_widths_cm": _col_widths_cm(table, cols),
        "item_type": "table",
        "material_id": None,
        "document_id": None,
        "filename": source.name,
        "caption": title,
        "title": title,
        "caption_number": None,
        "section_path": [],
        "topics": ["物质理化与危险特性", "风险识别与评价", chemical],
        "as_of": None,
        "rows": len(rows),
        "cols": cols,
        "header": header,
        "sample_rows": sample,
        "table": {"rows": rows},
        "candidate_stages": [3],
        "required_in": [],
        "decision": "verbatim" if not issues else "partial",
        "confidence": "high" if not issues else "medium",
        "reason": "MSDS 化学品安全卡固定资料，按风险物质匹配后原样复用。",
        "chapter_hint": "涉及的环境风险物质",
        "template_hint": None,
        "risks": [issue.code for issue in issues],
        "evidence": [title],
        "decided_by": "msds_import",
        "review_status": "pending",
        "input_sha256": digest,
        "duplicates": [],
        "origin": "msds",
        "primary_stage": None,
        "primary_section": None,
        "preferred_number": None,
        "placement_status": "unresolved",
    }


def _cached_item(data_dir: Path, source: Path, chemical: str) -> dict:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    cache_dir = Path(data_dir) / "msds-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{digest}.json"
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("schema_version") == SCHEMA_VERSION and cached.get("item"):
                item = cached["item"]
                item["title"] = item["caption"] = f"{chemical}理化性质及危险特性表"
                return item
        except Exception:
            pass
    item = _table_item(source, chemical, digest)
    cache_path.write_text(json.dumps(
        {"schema_version": SCHEMA_VERSION, "item": item},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return item


def import_msds_tables(catalog: dict | None, data_dir: Path, task_id: str, *,
                       root: Path | None = None, logger=None) -> tuple[dict | None, dict]:
    """Match risk substances to the fixed MSDS folder and add reusable tables."""
    report = {"enabled": False, "used": [], "skipped": [], "replaced": [], "unmatched": []}
    folder = default_msds_dir()
    if folder is None:
        report["skipped"].append({"reason": "msds_folder_missing"})
        return catalog, report
    facts_path = Path(data_dir) / "enterprise-facts" / str(task_id) / "facts.json"
    try:
        facts = json.loads(facts_path.read_text(encoding="utf-8"))
    except Exception:
        report["skipped"].append({"reason": "facts_unavailable"})
        return catalog, report
    names = risk_substance_names(facts)
    if not names:
        report["skipped"].append({"reason": "no_risk_substances"})
        return catalog, report
    report["enabled"] = True
    index = _index_folder(folder)
    items = list((catalog or {}).get("items") or [])
    if catalog is None:
        catalog = {"version": 1, "items": items}
    used_canonical: set[str] = set()
    for original in names:
        canonical = SYNONYMS.get(original, original)
        key = _norm_name(canonical)
        if key in used_canonical:
            report["skipped"].append({"name": original, "reason": f"与{canonical}共用一张表"})
            continue
        matches = index.get(key) or []
        if not matches:
            report["unmatched"].append({"name": original, "reason": "未找到同名 MSDS，不做模糊匹配"})
            continue
        # 风险物质：固定 MSDS 表优先于源报告里的表；只有已有 MSDS 表时才跳过。
        related = [item for item in items
                   if item.get("item_type") == "table"
                   and canonical in str(item.get("title") or "")
                   and ("理化性质" in str(item.get("title") or "")
                        or "危险特性" in str(item.get("title") or ""))]
        if any(item.get("origin") == "msds" for item in related):
            report["skipped"].append({"name": original, "reason": "已有 MSDS 表"})
            used_canonical.add(key)
            continue
        source = matches[0]
        try:
            item = _cached_item(Path(data_dir), source, canonical)
        except Exception as exc:  # noqa: BLE001 - optional enrichment
            report["skipped"].append({"name": original, "reason": f"转换失败:{type(exc).__name__}"})
            continue
        if related:
            items = [existing for existing in items if existing not in related]
            report["replaced"].extend(item.get("title") for item in related)
        items.append(item)
        catalog["items"] = items
        used_canonical.add(key)
        report["used"].append({"name": original, "canonical": canonical,
                               "file": source.name, "title": item["title"],
                               "item_id": item["item_id"],
                               "decision": item["decision"]})
        if logger is not None:
            logger.info("MSDS 表已加入复用目录：%s（%s）", item["title"], source.name)
    if root is not None:
        try:
            from app.storage import atomic_json
            atomic_json(Path(root) / "msds-report.json", report)
        except Exception:
            pass
    return catalog if catalog.get("items") else None, report
