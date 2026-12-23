"""Fill standard display tables from the frozen Q/M/E ledger.

Only the enterprise columns are filled; standard criteria stay as published in
the registry.  The ledger's M entry carries one row per HJ 941 table 2/table 6
indicator (``name``, ``score``, ``basis``), which matches the display table's
group rows.  Table 1 only exposes a process score, so its group row receives
that total with a neutral note.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.calculations.hj941.scoring import M_INDICATORS
from app.calculations.risk_grading import usable_calculations

from .registry import load_registry

_STRIP = re.compile(r"[\s（）()、，,。；;：:·\-—_/]")
_M_KINDS = frozenset({"m", "m_air", "m_water"})


def _norm(value) -> str:
    return _STRIP.sub("", str(value or "")).replace("近三年", "近3年")


def _score_text(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"{value:g}"


def _m_values(entries: dict) -> dict[str, dict]:
    """Return medium -> result.values for usable M entries."""
    result = {}
    for entry in (entries or {}).values():
        kind = entry.get("kind")
        medium = entry.get("medium") or {"m_air": "air", "m_water": "water"}.get(kind)
        if (kind not in _M_KINDS or medium not in {"air", "water"}
                or entry.get("applicability") == "not_applicable"):
            continue
        values = (entry.get("result") or {}).get("values") or {}
        if _score_text(values.get("score")) is not None:
            result[medium] = values
    return result


def _indicator(key: str, medium: str, indicators: list) -> dict | None:
    """Match one ledger indicator row to a table 2/table 6 group key."""
    label, aliases = M_INDICATORS.get(medium, {}).get(key, (None, ()))
    if not label:
        return None
    candidates = [_norm(label), *(_norm(alias) for alias in aliases)]
    matches = []
    for row in indicators or []:
        name = _norm((row or {}).get("name"))
        if not name:
            continue
        if any(candidate and len(candidate) >= 4
               and (candidate == name or candidate in name)
               for candidate in candidates):
            matches.append(row)
    return matches[0] if len(matches) == 1 else None


def _filled(rows: dict) -> dict:
    return {"rows": rows, "blocked": False}


def build_fill(blocks: dict | None = None, entries: dict | None = None
               ) -> tuple[dict, dict]:
    """Return ``(fill, expected_m)`` derived from usable ledger entries.

    ``fill`` is keyed by block id.  A block that cannot be completely matched
    is omitted, so the inserter keeps its visible ``未评价`` / ``blocked`` state.
    ``expected_m`` maps medium to the ledger M score for the filled export gate.
    """
    blocks = load_registry() if blocks is None else blocks
    values = _m_values(entries)
    fill: dict[str, dict] = {}
    expected = {medium: vals["score"] for medium, vals in values.items()}

    # Table 1 is one merged process group.  The ledger exposes only the capped
    # process total; per-category unit counts are not retained in the result.
    process_scores = [vals.get("process_score") for vals in values.values()
                      if _score_text(vals.get("process_score")) is not None]
    if process_scores and len(set(process_scores)) == 1:
        block = blocks.get("B-T1")
        groups = (block or {}).get("fill_rows") or []
        row = (groups[0].get("rows") or [None])[0] if groups else None
        if row is not None:
            score = process_scores[0]
            basis = ("不涉及以上危险工艺过程或国家规定的禁用工艺/设备"
                     if score == 0 else "按本次生产工艺过程评分合计")
            fill["B-T1"] = _filled({row: {"企业情况": basis,
                                          "企业得分": _score_text(score)}})

    for ident, medium in (("B-T2", "air"), ("B-T6", "water")):
        block = blocks.get(ident)
        vals = values.get(medium)
        if not block or not vals:
            continue
        indicators = vals.get("indicators") or []
        rows = {}
        for group in block.get("fill_rows") or []:
            item = _indicator(group.get("key"), medium, indicators)
            score = _score_text((item or {}).get("score"))
            row = (group.get("rows") or [None])[0]
            if item is None or score is None or row is None:
                rows = {}
                break
            rows[row] = {"企业情况": str(item.get("basis") or "").strip(),
                         "企业得分": score}
        if rows:
            fill[ident] = _filled(rows)
    return fill, expected


def _view_from_file(path: Path) -> dict | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    prepared = data.get("fact_view")
    if isinstance(prepared, dict) and isinstance(prepared.get("text"), str):
        view = json.loads(prepared["text"])
        return view if isinstance(view, dict) else None
    pack = data.get("base_pack")
    if isinstance(pack, dict):
        return {"task_id": pack.get("task_id"), "calculations": pack.get("calculations")}
    return None


def load_run_fill(root: str | Path) -> tuple[dict, dict]:
    """Load a run's frozen view and build its standard-table fill.

    Missing or unreadable files simply mean no fill; the export then keeps the
    existing blocked/未评价 behaviour rather than guessing enterprise values.

    The preparation view may have been compacted to fit the prompt budget, which
    replaces the per-indicator ledger rows with ``indicators_count``.  The frozen
    task pack keeps the complete ledger, so build both candidates and keep the
    one that fills more score tables instead of taking the first readable file.
    """
    root = Path(root)
    best: tuple[dict, dict] = ({}, {})
    for path in (root / "preparation" / "07.json", root / "frozen-facts.json"):
        if not path.is_file():
            continue
        try:
            view = _view_from_file(path)
            if not view:
                continue
            candidate = build_fill(load_registry(), usable_calculations(view))
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if (len(candidate[0]) > len(best[0])
                or (len(candidate[0]) == len(best[0])
                    and len(candidate[1]) > len(best[1]))):
            best = candidate
    return best


def load_markdown_fill(markdown: str | Path) -> tuple[dict, dict]:
    """Find the run view next to a saved chapter or assembled ``plan.md``."""
    markdown = Path(markdown)
    for root in (markdown.parent, markdown.parent.parent):
        fill, expected = load_run_fill(root)
        if fill or expected:
            return fill, expected
    return {}, {}
