"""Load and validate the standard-block registry.

Chapter-seven blocks are taken from the official HJ 941-2018 release; the
chapter-four accident-water formula block is an internally verified template
whose text is pinned by a content hash.  Every call reads a fresh copy so
report filling cannot mutate a later report.  Table cells use the reuse
parsed-grid format (zero-based columns).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


_DATA_DIR = Path(__file__).resolve().parent
_EXPECTED_IDS = {f"B-T{i}" for i in range(1, 8)} | {"B-G1", "B-G2", "B-G3"}
_KINDS = {"table", "formula", "rule"}
_ALWAYS_BLOCKS = {"B-G1", "B-G2", "B-G3"}
_EXPECTED_LAYOUT = {
    "B-T1": ("table", "shared", "shared.m.process"),
    "B-T2": ("table", "air", "air.m.control"),
    "B-T3": ("table", "shared", "shared.m.type"),
    "B-T4": ("table", "air", "air.e.receptor"),
    "B-T5": ("table", "shared", "shared.risk.matrix"),
    "B-T6": ("table", "water", "water.m.control"),
    "B-T7": ("table", "water", "water.e.receptor"),
    "B-G1": ("formula", "shared", "shared.q.formula"),
    "B-G2": ("rule", "shared", "shared.q.tiers"),
    "B-G3": ("formula", "water", "water.accident.formula"),
}
_EXPECTED_MATRIX = (
    (1, 1, 2, 2), (1, 2, 2, 2), (2, 2, 2, 2),
    (0, 1, 1, 2), (1, 1, 2, 2), (1, 2, 2, 2),
    (0, 0, 1, 1), (0, 1, 1, 2), (1, 1, 2, 2),
)


def _read_json(filename: str):
    with (_DATA_DIR / filename).open(encoding="utf-8") as stream:
        return json.load(stream)


def _decode_blocks(document) -> dict:
    if not isinstance(document, dict) or not isinstance(document.get("blocks"), list):
        raise ValueError("standard registry requires a blocks list")
    blocks = {}
    for block in document["blocks"]:
        if not isinstance(block, dict) or not isinstance(block.get("id"), str):
            raise ValueError("standard registry block requires a string id")
        if block["id"] in blocks:
            raise ValueError(f"duplicate block id: {block['id']}")
        blocks[block["id"]] = block
    return blocks


def load_registry() -> dict:
    """Return validated full blocks keyed by stable block ID; raise ValueError on bad data."""
    blocks = _decode_blocks(_read_json("standard-blocks-v1.json"))
    errors = validate_registry(blocks)
    if errors:
        raise ValueError("Invalid standard registry: " + "; ".join(errors))
    return blocks


def load_manifest() -> dict:
    """Return the chapter-seven section object, checking all referenced blocks."""
    manifest = _read_json("chapter7-manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sections"), list):
        raise ValueError("chapter7 manifest requires sections")
    blocks = load_registry()
    codes = set()
    for section in manifest["sections"]:
        if not isinstance(section, dict):
            raise ValueError("manifest section must be an object")
        code = section.get("code")
        if not isinstance(code, str) or code in codes:
            raise ValueError("manifest section code is missing or duplicated")
        codes.add(code)
        if section.get("path") not in ("always", "q>=1"):
            raise ValueError(f"{code}: invalid path")
        if section.get("medium") not in ("air", "water", None):
            raise ValueError(f"{code}: invalid medium")
        ids = section.get("blocks")
        if not isinstance(ids, list) or any(not isinstance(bid, str) or bid not in blocks for bid in ids):
            raise ValueError(f"{code}: unknown manifest block")
        if len(ids) != len(set(ids)):
            raise ValueError(f"{code}: duplicate manifest block")
        for bid in ids:
            block = blocks[bid]
            if block["medium"] not in ("shared", section["medium"]):
                raise ValueError(f"{code}: {bid} medium mismatch")
            expected_path = "always" if block["applies_when"] == "always" else "q>=1"
            if section["path"] != expected_path:
                raise ValueError(f"{code}: {bid} path mismatch")
    expected = {f"7.{medium}.{sub}" for medium in (1, 2) for sub in range(1, 5)} | {f"7.3.{i}" for i in (1, 2, 3)}
    if codes != expected:
        raise ValueError("chapter7 manifest section coverage is incomplete")
    return manifest


def _integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _content_sha256(block: dict) -> str:
    """Hash the standard text independent of file formatting."""
    content = block.get("content") or {}
    payload = json.dumps(content, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_table(bid: str, block: dict) -> list[str]:
    errors = []
    cols = block.get("cols")
    rows = block.get("table", {}).get("rows")
    headers = block.get("header_rows")
    if not _integer(cols) or cols < 1 or not isinstance(rows, list) or not rows:
        return [f"{bid}: invalid table grid"]
    if not _integer(headers) or not 1 <= headers < len(rows):
        errors.append(f"{bid}: invalid header_rows")
        headers = 1
    widths = block.get("col_widths_cm")
    if not isinstance(widths, list) or len(widths) != cols or any(isinstance(width, bool) or not isinstance(width, (int, float)) or width <= 0 for width in widths):
        errors.append(f"{bid}: invalid column widths")
    active = {}
    standard_text = []
    fill_indices = block.get("fill_column_indices", [])
    for ri, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("cells"), list):
            errors.append(f"{bid} row {ri}: invalid row")
            continue
        before, after = row.get("grid_before"), row.get("grid_after")
        if not _integer(before) or not _integer(after) or min(before, after) < 0 or before + after > cols:
            errors.append(f"{bid} row {ri}: invalid grid bounds")
            before = after = 0
        covered, next_active, texts = set(), {}, []
        for cell in row["cells"]:
            if not isinstance(cell, dict):
                errors.append(f"{bid} row {ri}: invalid cell")
                continue
            start, span = cell.get("grid_column"), cell.get("colspan")
            text, merge = cell.get("text"), cell.get("vertical_merge")
            if not _integer(start) or not _integer(span) or span < 1:
                errors.append(f"{bid} row {ri}: invalid cell bounds")
                continue
            occupied = set(range(start, start + span))
            if start < before or start + span > cols - after:
                errors.append(f"{bid} row {ri}: cell out of bounds")
            if covered & occupied:
                errors.append(f"{bid} row {ri}: grid overlap")
            covered |= occupied
            if not isinstance(text, str):
                errors.append(f"{bid} row {ri}: cell text must be a string")
            if start not in fill_indices:
                texts.append(text)
            elif ri >= headers and text != "":
                errors.append(f"{bid} row {ri}: company cells must be blank")
            key = (start, span)
            if merge == "restart":
                next_active[key] = 1
            elif merge == "continue":
                if key not in active:
                    errors.append(f"{bid} row {ri}: orphan vertical merge")
                if text:
                    errors.append(f"{bid} row {ri}: merge continuation must have empty text")
                next_active[key] = active.get(key, 0) + 1
            elif merge is not None:
                errors.append(f"{bid} row {ri}: invalid vertical merge")
        if covered != set(range(before, cols - after)):
            errors.append(f"{bid} row {ri}: incomplete grid coverage")
        for key, length in active.items():
            if (key not in next_active or next_active[key] == 1) and length < 2:
                errors.append(f"{bid} row {ri}: unpaired vertical merge")
        active = next_active
        standard_text.append(texts)
    if any(length < 2 for length in active.values()):
        errors.append(f"{bid}: unpaired vertical merge at table end")
    digest = hashlib.sha256(json.dumps(standard_text, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if digest != block.get("source_text_sha256"):
        errors.append(f"{bid}: source text checksum mismatch")
    if bid in ("B-T1", "B-T2", "B-T6"):
        expected_cap = 30 if bid == "B-T1" else 70
        scoring = block.get("scoring", {})
        if scoring.get("cap") != expected_cap:
            errors.append(f"{bid}: incorrect scoring cap (expected {expected_cap})")
        expected_indices = [3, 4]
        if fill_indices != expected_indices or block.get("fill_columns") != ["企业情况", "企业得分"]:
            errors.append(f"{bid}: invalid company fill columns")
        if block.get("fill_map") != {"企业情况": "risk_scores.basis", "企业得分": "risk_scores.score"}:
            errors.append(f"{bid}: invalid fill_map")
        mapped_rows = [ri for group in block.get("fill_rows", []) for ri in group["rows"]]
        expected_rows = [ri for ri, row in enumerate(rows) if ri >= headers and row.get("role") != "note"]
        if sorted(mapped_rows) != expected_rows:
            errors.append(f"{bid}: scoring row mapping must cover each assessment row once")
        if bid == "B-T1":
            actual_scores = [next(c["text"] for c in row["cells"] if c["grid_column"] == 2) for row in rows[1:5]]
            if actual_scores != ["10/每套", "5/每套", "5/每套", "0"] or scoring.get("unit_scores") != {"listed": 10, "high_temp_pressure": 5, "obsolete": 5}:
                errors.append(f"{bid}: incorrect process scoring values")
        if bid != "B-T1":
            derived = {}
            for group in block.get("fill_rows", []):
                derived[group["key"]] = max(int(next(c["text"] for c in rows[ri]["cells"] if c["grid_column"] == scoring["score_column"])) for ri in group["rows"])
            if not derived or derived != scoring.get("group_maxima") or sum(derived.values()) != expected_cap:
                errors.append(f"{bid}: scoring group cap mismatch")
    if bid in ("B-T4", "B-T7"):
        whole = "".join(str(text) for row in standard_text for text in row)
        terms = ("E1", "E2", "E3", "5公里", "500米", "军事禁区") if bid == "B-T4" else ("E1", "E2", "E3", "10公里", "24小时", "跨国界", "跨省界", "溶岩", "泄洪区", "泥石流", "边界为准")
        if any(term not in whole for term in terms):
            errors.append(f"{bid}: incomplete receptor source text")
    if bid == "B-T5":
        levels = {"一般": 0, "较大": 1, "重大": 2}
        values = tuple(tuple(levels.get(c["text"], -1) for c in row["cells"] if c["grid_column"] >= 2) for row in rows[2:])
        if headers != 2 or cols != 6 or values != _EXPECTED_MATRIX:
            errors.append(f"{bid}: matrix must contain the official 36 results and two header rows")
        for i, row in enumerate(rows[2:]):
            q_label = next((c["text"] for c in row["cells"] if c["grid_column"] == 1), "")
            tier = i % 3 + 1
            # Accept both plain Q1 labels and native-equation Q_1 markup.
            if (f"Q{tier}" not in q_label and f"Q_{tier}" not in q_label) or "Q0" in q_label:
                errors.append(f"{bid}: invalid matrix Q tier")
    return errors


def validate_registry(blocks=None) -> list[str]:
    """Return errors without mutation; omitted input validates the on-disk registry."""
    if blocks is None:
        try:
            blocks = _decode_blocks(_read_json("standard-blocks-v1.json"))
        except (ValueError, TypeError, OSError) as exc:
            return [str(exc)]
    if not isinstance(blocks, dict):
        return ["registry must be a dict keyed by block id"]
    errors, slots = [], set()
    for missing in sorted(_EXPECTED_IDS - blocks.keys()):
        errors.append(f"missing block {missing}")
    for unexpected in sorted(blocks.keys() - _EXPECTED_IDS, key=str):
        errors.append(f"unexpected block {unexpected}")
    for bid, block in blocks.items():
        if not isinstance(block, dict):
            errors.append(f"{bid}: block must be an object")
            continue
        try:
            if block.get("id") != bid:
                errors.append(f"{bid}: id/key mismatch")
            for field in ("title", "slot", "standard_ref", "version", "status"):
                if not isinstance(block.get(field), str) or not block[field].strip():
                    errors.append(f"{bid}: {field} is required")
            slot = block.get("slot")
            if isinstance(slot, str):
                if slot in slots:
                    errors.append(f"{bid}: duplicate slot {slot}")
                slots.add(slot)
            if block.get("kind") not in _KINDS:
                errors.append(f"{bid}: invalid kind")
            if block.get("medium") not in ("air", "water", "shared"):
                errors.append(f"{bid}: invalid medium")
            if bid in _EXPECTED_LAYOUT:
                for field, expected in zip(("kind", "medium", "slot"), _EXPECTED_LAYOUT[bid]):
                    if block.get(field) != expected:
                        errors.append(f"{bid}: incorrect {field} (expected {expected})")
            expected = "always" if bid in _ALWAYS_BLOCKS else "q >= 1"
            if block.get("applies_when") != expected:
                errors.append(f"{bid}: invalid applies_when")
            source = block.get("source", {})
            sha = source.get("sha256", "")
            sha_valid = (len(sha) == 64
                         and all(c in "0123456789abcdef" for c in sha))
            if source.get("kind") == "internal_reference":
                if (not source.get("reference") or not sha_valid
                        or sha != _content_sha256(block)):
                    errors.append(f"{bid}: incomplete internal reference provenance")
            elif (not source.get("url", "").startswith("https://www.mee.gov.cn/")
                  or not sha_valid or not source.get("pdf_pages")):
                errors.append(f"{bid}: incomplete official source provenance")
            placement = block.get("placement", {})
            if not placement.get("primary") or not isinstance(placement.get("references"), list):
                errors.append(f"{bid}: invalid placement")
            if block.get("kind") == "table":
                errors.extend(_validate_table(bid, block))
            elif not isinstance(block.get("content", {}).get("plain"), str) or not block["content"]["plain"].strip():
                errors.append(f"{bid}: content.plain is required")
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, StopIteration) as exc:
            errors.append(f"{bid}: malformed data ({type(exc).__name__})")
    return errors
