"""Backfill source ``tblGrid`` widths into an existing frozen reuse catalog.

Runs built before the parser captured ``grid_cols`` have no ``col_widths_twips``
on their table items. This module matches catalog tables back to their source
documents by filename and table structure, then adds the source widths. It does
not change rows, decisions or any other catalog field.

Usage::

    python -m app.reuse.backfill \
        --catalog data/enterprise-facts/<task>/reuse-catalog.json \
        --source-root /path/to/source/documents \
        --out data/enterprise-facts/<task>/reuse-catalog.backfilled.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import docx
from docx.oxml.ns import qn


def table_key(rows: list[dict]) -> str:
    data = [
        [
            (
                int(cell.get("grid_column") or 0),
                int(cell.get("colspan") or 1),
                cell.get("vertical_merge") or "",
                str(cell.get("text") or ""),
            )
            for cell in row.get("cells") or []
        ]
        for row in rows
    ]
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def source_tables(path: Path) -> dict[str, list[int]]:
    document = docx.Document(str(path))
    output: dict[str, list[int]] = {}
    for table in document.element.body.iter(qn("w:tbl")):
        trs = table.findall(qn("w:tr"))
        if not trs:
            continue
        grid = table.find(qn("w:tblGrid"))
        grid_cols = [
            int(col.get(qn("w:w")) or 0)
            for col in (grid.findall(qn("w:gridCol")) if grid is not None else [])
        ]
        rows = []
        for tr in trs:
            trpr = tr.find(qn("w:trPr"))
            before = trpr.find(qn("w:gridBefore")) if trpr is not None else None
            after = trpr.find(qn("w:gridAfter")) if trpr is not None else None
            column = int(before.get(qn("w:val")) or 0) if before is not None else 0
            cells = []
            for tc in tr.findall(qn("w:tc")):
                tcpr = tc.find(qn("w:tcPr"))
                span_el = tcpr.find(qn("w:gridSpan")) if tcpr is not None else None
                span = int(span_el.get(qn("w:val")) or 1) if span_el is not None else 1
                merge_el = tcpr.find(qn("w:vMerge")) if tcpr is not None else None
                merge = (
                    (merge_el.get(qn("w:val")) or "continue")
                    if merge_el is not None else None
                )
                texts = []
                for paragraph in tc.findall(qn("w:p")):
                    text = "".join(node.text or "" for node in paragraph.iter(qn("w:t")))
                    if text:
                        texts.append(text)
                cells.append({
                    "grid_column": column,
                    "colspan": span,
                    "vertical_merge": merge,
                    "text": "\n".join(texts),
                })
                column += span
            rows.append({"grid_before": 0, "grid_after": 0, "cells": cells})
        if grid_cols:
            output[table_key(rows)] = grid_cols
    return output


def find_source(filename: str, source_root: Path) -> Path | None:
    matches = [path for path in source_root.rglob(filename) if path.is_file()]
    return matches[0] if matches else None


def backfill(catalog: dict, source_root: str | Path) -> tuple[dict, dict]:
    root = Path(source_root)
    cache: dict[str, dict[str, list[int]]] = {}
    matched = 0
    unmatched: list[str] = []
    for item in catalog.get("items", []):
        if item.get("item_type") != "table" or item.get("decision") != "verbatim":
            continue
        if item.get("col_widths_cm") or item.get("col_widths_twips"):
            continue
        filename = item.get("filename")
        if not filename:
            continue
        if filename not in cache:
            path = find_source(filename, root)
            if path is None:
                unmatched.append(str(item.get("title") or filename))
                continue
            cache[filename] = source_tables(path)
        grid = cache[filename].get(table_key((item.get("table") or {}).get("rows") or []))
        if not grid:
            unmatched.append(str(item.get("title") or filename))
            continue
        item["col_widths_twips"] = grid
        matched += 1
    report = {
        "matched": matched,
        "unmatched": unmatched,
        "source_files": sorted(cache),
    }
    return catalog, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回填复用目录的源表列宽（col_widths_twips）")
    parser.add_argument("--catalog", required=True, help="现有 reuse-catalog.json 路径")
    parser.add_argument("--source-root", required=True, help="源资料目录，按 filename 递归查找")
    parser.add_argument("--out", help="输出路径；省略时写到 <catalog>.backfilled.json")
    args = parser.parse_args(argv)
    catalog_path = Path(args.catalog)
    output = Path(args.out) if args.out else catalog_path.with_suffix(".backfilled.json")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog, report = backfill(catalog, args.source_root)
    output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({**report, "output": str(output)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
