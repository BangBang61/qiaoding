"""User-supplied risk-fact overrides merged on top of immutable task facts.

The frontend collects the missing values right after extraction and writes a
small overlay file.  Minimal loop: 风险物质最大存在量/临界量 (risk_substances).
Once Q >= 1 the same step also collects M/E inputs (risk_assessments /
risk_scores).  This module merges those values into the facts dict when the
writing pack is built, *without* rewriting ``facts.json``: the original
extracted facts stay intact, and every user value is carried as a
``needs_review`` fact with ``method="user"`` + the ``user_override`` issue, so
it can only ever produce a trial, never an auto-finalized grade.

File format (``risk-substance-overrides.json``): a dict with optional sections,
or a bare list of substance overrides for backward compatibility.

    {
      "risk_substances":  [{"record_id": "...", "mass_t": 300.0, "medium": "water"}],
      "risk_assessments": [{"record_id": "user-air", "medium": "air",
                            "process_score": 0, "population_500m": 506,
                            "population_5km": 23079, "special_area_5km": false,
                            "inventory_complete": true, "scoring_complete": true}],
      "risk_scores":      [{"record_id": "user-air-gas", "medium": "air",
                            "name": "厂界泄漏监控预警系统", "score": 25, "basis": "不具备"}]
    }
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

OVERRIDES_FILENAME = "risk-substance-overrides.json"

# Per-collection accepted field names -> value kind.
#   text    : non-empty string, unit None
#   number  : int/float, unit None
#   tons    : int/float, unit "t"
#   boolean : bool
SUBSTANCE_FIELDS = {"name": "text", "medium": "text", "mass_t": "tons",
                    "threshold_t": "tons", "basis": "text"}
ASSESSMENT_FIELDS = {
    "medium": "text", "process_score": "number",
    "process_listed_count": "number", "process_high_temp_pressure_count": "number",
    "process_obsolete_count": "number",
    "inventory_complete": "boolean", "scoring_complete": "boolean",
    "population_500m": "number", "population_5km": "number",
    "special_area_5km": "boolean",
    "drinking_water_10km": "boolean", "international_24h": "boolean",
    "sensitive_area_10km": "boolean", "provincial_10km": "boolean",
    "vulnerable_location": "boolean",
    "penalty_last_3y": "boolean",
}
SCORE_FIELDS = {"medium": "text", "name": "text", "score": "number", "basis": "text"}
COLLECTION_FIELDS = {
    "risk_substances": SUBSTANCE_FIELDS,
    "risk_assessments": ASSESSMENT_FIELDS,
    "risk_scores": SCORE_FIELDS,
}


def load_risk_overrides(facts_dir: Path, task_id: str) -> dict | list:
    """Read the overlay file for one facts task; return {} when absent/invalid."""
    path = Path(facts_dir) / str(task_id) / OVERRIDES_FILENAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, (dict, list)) else {}


def _digest(*parts) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _candidate(record_id: str, field_path: str, value, unit, subject_id,
               *, method: str = "user", issues: list[str] | None = None) -> dict:
    return {
        "fact_id": ("user-override-" if method == "user" else "generated-")
                   + _digest(record_id, field_path, value, unit)[:24],
        "field_path": field_path,
        "record_id": record_id,
        "value": value,
        "raw": f"{value:g}" if isinstance(value, float) else str(value),
        "unit": unit,
        "subject_id": subject_id,
        "site_id": None,
        "as_of": None,
        "status": "needs_review",
        "method": method,
        "implementation_status": "existing",
        "evidence": [],
        "issues": list(issues) if issues is not None else ["user_override"],
    }


def _set_generated_field(record: dict, collection: str, name: str, value, unit,
                         subject_id) -> None:
    fields = record.setdefault("fields", {})
    fields[name] = {
        "value": value,
        "unit": unit,
        "status": "needs_review",
        "evidence": [],
        "candidates": [_candidate(record["record_id"], f"{collection}.{name}",
                                  value, unit, subject_id, method="derived",
                                  issues=["generated_receptor_table"])],
        "issues": ["generated_receptor_table"],
    }


def _set_field(record: dict, collection: str, name: str, value, unit, subject_id) -> None:
    fields = record.setdefault("fields", {})
    fields[name] = {
        "value": value,
        "unit": unit,
        "status": "needs_review",
        "evidence": [],
        "candidates": [_candidate(record["record_id"], f"{collection}.{name}",
                                  value, unit, subject_id)],
        "issues": ["user_override"],
    }


def _number_unit(name: str):
    """Unit expected by the calculation engine for a numeric field (or None)."""
    try:
        from app.calculations.store import unit_for
        return unit_for(name)
    except Exception:
        return None


def _coerce(kind: str, name: str, value):
    """Return (value, unit) or None when the value does not match the kind."""
    if kind == "text":
        return (value, None) if isinstance(value, str) and value.strip() else None
    if kind == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        return (value, _number_unit(name))
    if kind == "tons":
        return (float(value), "t") if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if kind == "boolean":
        return (value, None) if isinstance(value, bool) else None
    return None


def overrides_path(facts_dir: Path, task_id: str) -> Path:
    return Path(facts_dir) / str(task_id) / OVERRIDES_FILENAME


def sanitize_overrides(payload) -> dict:
    """Validate user-supplied sections and return a normalized overlay dict."""
    if not isinstance(payload, dict):
        raise ValueError("风险数据补充须为 JSON 对象")
    unknown = sorted(set(payload) - set(COLLECTION_FIELDS))
    if unknown:
        raise ValueError("未知字段：" + "、".join(unknown))
    cleaned: dict = {}
    for collection in ("risk_substances", "risk_assessments", "risk_scores"):
        items = payload.get(collection)
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError(f"{collection} 须为数组")
        field_spec = COLLECTION_FIELDS[collection]
        rows = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"{collection}[{index}] 须为对象")
            record_id = item.get("record_id")
            if (not isinstance(record_id, str) or not record_id.strip()
                    or len(record_id.strip()) > 128):
                raise ValueError(f"{collection}[{index}].record_id 无效")
            row: dict = {"record_id": record_id.strip()}
            for name, kind in field_spec.items():
                if name not in item or item[name] is None:
                    continue
                value = item[name]
                if name == "medium" and value not in ("air", "water"):
                    raise ValueError(f"{collection}[{index}].medium 只能为 air 或 water")
                coerced = _coerce(kind, name, value)
                if coerced is None:
                    raise ValueError(f"{collection}[{index}].{name} 类型无效")
                row[name] = coerced[0]
            rows.append(row)
        cleaned[collection] = rows
    return cleaned


GENERATED_RECEPTOR_RECORD = "generated-receptor-air"


def _cell_text(row, column: int) -> str:
    cells = row.get("cells") if isinstance(row, dict) else None
    for cell in cells or []:
        if isinstance(cell, dict) and cell.get("grid_column") == column:
            return str(cell.get("text") or "").strip()
    return ""


def receptor_table_defaults(item) -> dict:
    """从程序生成的 5km 受体表提取空气 E 用的 500m/5km 人口与特殊区域标记。"""
    defaults = {"available": False, "population_500m": None, "population_5km": None,
                "special_area_5km": None, "rows": 0, "as_of": None}
    if not isinstance(item, dict) or item.get("item_id") != "tbl-generated-receptor":
        return defaults
    table = item.get("table") if isinstance(item.get("table"), dict) else {}
    rows = table.get("rows") if isinstance(table.get("rows"), list) else []
    data_rows = rows[1:] if rows else []
    if not data_rows:
        return defaults
    defaults["available"] = True
    defaults["rows"] = len(data_rows)
    defaults["as_of"] = item.get("as_of")
    special = False
    for row in data_rows:
        name = _cell_text(row, 2)
        if "人口数小计" in name:
            scale = _cell_text(row, 5)
            value = int(scale) if re.fullmatch(r"\d+", scale) else None
            if "500m" in name:
                defaults["population_500m"] = value
            elif "5km" in name:
                defaults["population_5km"] = value
            continue
        if re.search(r"军事禁区|军事管理区|保密区域|国家相关保密", name):
            distance = _cell_text(row, 4)
            match = re.search(r"\d+(?:\.\d+)?", distance)
            if not match or float(match.group(0)) <= 5000:
                special = True
    defaults["special_area_5km"] = special
    return defaults


def load_generated_receptor_defaults(facts_dir: Path, task_id: str) -> dict:
    path = Path(facts_dir) / str(task_id) / "receptor-generated-item.json"
    try:
        item = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return receptor_table_defaults(None)
    return receptor_table_defaults(item)


def apply_generated_receptor_defaults(facts: dict, defaults: dict) -> dict:
    """把受体表小计作为待核实试算参数并入 facts（不覆盖已有的提取/人工值）。"""
    if not defaults or not defaults.get("available"):
        return facts
    records = facts.setdefault("risk_assessments", [])
    declared = set()
    for record in records:
        fields = record.get("fields") or {}
        for name in ("population_500m", "population_5km", "special_area_5km"):
            field = fields.get(name)
            if (isinstance(field, dict) and field.get("value") is not None
                    and field.get("status") not in {"missing", "conflict", "not_applicable"}):
                declared.add(name)
    values = []
    for name in ("population_500m", "population_5km"):
        value = defaults.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and name not in declared:
            values.append((name, value, _number_unit(name)))
    special = defaults.get("special_area_5km")
    if isinstance(special, bool) and "special_area_5km" not in declared:
        values.append(("special_area_5km", special, None))
    if not values:
        return facts
    subject_id = facts.get("target_subject_id")
    record = next((r for r in records if r.get("record_id") == GENERATED_RECEPTOR_RECORD), None)
    if record is None:
        record = {"record_id": GENERATED_RECEPTOR_RECORD,
                  "collection": "risk_assessments", "fields": {}}
        records.append(record)
    # 不声明 medium：避免把仅有无介质声明的物质/评分误归到单介质，
    # 两项介质可共享该默认值；用户保存补充后由 user-air/user-water 接管。
    for name, value, unit in values:
        _set_generated_field(record, "risk_assessments", name, value, unit, subject_id)
    return facts


def _apply_section(facts: dict, collection: str, items: list, subject_id: str) -> None:
    records = facts.setdefault(collection, [])
    field_spec = COLLECTION_FIELDS[collection]
    for item in items:
        if not isinstance(item, dict) or not item.get("record_id"):
            continue
        record_id = item["record_id"]
        record = next((r for r in records if r.get("record_id") == record_id), None)
        if record is None:
            record = {"record_id": record_id, "collection": collection, "fields": {}}
            records.append(record)
        for name, kind in field_spec.items():
            if name not in item:
                continue
            coerced = _coerce(kind, name, item[name])
            if coerced is None:
                continue
            value, unit = coerced
            _set_field(record, collection, name, value, unit, subject_id)


def apply_risk_overrides(facts: dict, overrides: dict | list) -> dict:
    """Merge overlay sections into the facts dict (mutates the fresh copy)."""
    if not overrides:
        return facts
    subject_id = facts.get("target_subject_id")
    sections = (overrides if isinstance(overrides, dict)
                else {"risk_substances": overrides})
    for collection in ("risk_substances", "risk_assessments", "risk_scores"):
        items = sections.get(collection) or []
        if isinstance(items, list) and items:
            _apply_section(facts, collection, items, subject_id)
    return facts
