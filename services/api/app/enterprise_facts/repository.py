"""Transactional, append-only SQLite snapshots for enterprise writing evidence."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .knowledge import KnowledgeSnapshot
from .schemas import FactSet
from .writing_materials import build_writing_materials


SCHEMA = """
CREATE TABLE IF NOT EXISTS enterprises (
 enterprise_id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS extraction_runs (
 task_id TEXT PRIMARY KEY, enterprise_id TEXT NOT NULL REFERENCES enterprises,
 created_at TEXT NOT NULL, report_as_of TEXT, header_json TEXT NOT NULL,
 facts_json TEXT NOT NULL, materials_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_by_enterprise ON extraction_runs(enterprise_id, created_at);
CREATE TABLE IF NOT EXISTS documents (
 task_id TEXT NOT NULL REFERENCES extraction_runs, document_index INTEGER NOT NULL,
 document_id TEXT, archive_path TEXT, payload TEXT NOT NULL,
 PRIMARY KEY(task_id, document_index)
);
CREATE TABLE IF NOT EXISTS entities (
 task_id TEXT NOT NULL REFERENCES extraction_runs, entity_id TEXT NOT NULL,
 entity_type TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(task_id, entity_id)
);
CREATE TABLE IF NOT EXISTS evidence (
 task_id TEXT NOT NULL REFERENCES extraction_runs, evidence_id TEXT NOT NULL,
 document_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(task_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS facts (
 task_id TEXT NOT NULL, attribute_id TEXT NOT NULL, entity_id TEXT NOT NULL,
 field_path TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(task_id, attribute_id),
 FOREIGN KEY(task_id, entity_id) REFERENCES entities(task_id, entity_id)
);
CREATE TABLE IF NOT EXISTS relations (
 task_id TEXT NOT NULL, relation_id TEXT NOT NULL, subject_id TEXT NOT NULL,
 predicate TEXT NOT NULL, object_id TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(task_id, relation_id),
 FOREIGN KEY(task_id, subject_id) REFERENCES entities(task_id, entity_id),
 FOREIGN KEY(task_id, object_id) REFERENCES entities(task_id, entity_id)
);
CREATE TABLE IF NOT EXISTS fact_evidence (
 task_id TEXT NOT NULL, attribute_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
 PRIMARY KEY(task_id, attribute_id, evidence_id),
 FOREIGN KEY(task_id, attribute_id) REFERENCES facts(task_id, attribute_id),
 FOREIGN KEY(task_id, evidence_id) REFERENCES evidence(task_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS relation_evidence (
 task_id TEXT NOT NULL, relation_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
 PRIMARY KEY(task_id, relation_id, evidence_id),
 FOREIGN KEY(task_id, relation_id) REFERENCES relations(task_id, relation_id),
 FOREIGN KEY(task_id, evidence_id) REFERENCES evidence(task_id, evidence_id)
);
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _field_display(fields: dict, name: str):
    field = fields.get(name)
    if not isinstance(field, dict):
        return None
    value = field.get("value")
    if value is None:
        candidates = field.get("candidates") or []
        if candidates and isinstance(candidates[0], dict):
            value = candidates[0].get("value")
    return value


def _risk_substance_scope(facts: dict) -> list[dict]:
    """Match extracted risk substances against HJ 941-2018 Appendix A.

    Returns only deterministic scope/threshold hints for the supplement form;
    it never overrides extracted facts or decides a final medium.
    """
    from app.calculations.hj941 import appendix_a

    rows = []
    for record in facts.get("risk_substances") or []:
        fields = record.get("fields") or {}
        name = _field_display(fields, "name")
        if not isinstance(name, str) or not name.strip():
            continue
        entry = {
            "record_id": record.get("record_id"),
            "name": name.strip(),
            "matched": False, "ambiguous": False, "source": None,
            "seq": None, "appendix_name": None, "part": None,
            "threshold_t": None, "air": None, "water": None,
            "air_basis": None, "water_basis": None, "note": "",
        }
        match = appendix_a.resolve_inferred(name=name)
        if match:
            matched_rows = match.get("rows") or []
            entry["matched"] = bool(matched_rows)
            entry["source"] = match.get("source")
            entry["note"] = match.get("note") or ""
            if matched_rows:
                first = matched_rows[0]
                entry.update(
                    seq=first["seq"],
                    appendix_name=first["name"],
                    part=first["part"],
                    threshold_t=first["threshold_t"],
                    air=appendix_a.applicability(first, "air"),
                    water=appendix_a.applicability(first, "water"),
                    air_basis=appendix_a.applicability_basis(first, "air"),
                    water_basis=appendix_a.applicability_basis(first, "water"),
                    ambiguous=len(matched_rows) > 1,
                )
        rows.append(entry)
    return rows


class KnowledgeRepository:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "enterprise-facts" / "knowledge.sqlite3"

    @contextmanager
    def connection(self, *, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30)
        else:
            if not self.path.is_file():
                raise KeyError("knowledge_not_found")
            conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                conn.executescript(SCHEMA)
            with conn:
                yield conn
        finally:
            conn.close()

    def save(self, snapshot: KnowledgeSnapshot, facts: dict, materials: dict, archives: dict[str, str]):
        """One task is one immutable version; an insertion failure rolls back all rows."""
        graph = snapshot.model_dump(mode="json")
        header = {k: v for k, v in graph.items() if k not in {"entities", "attributes", "relations", "evidence"}}
        task = snapshot.task_id
        with self.connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO enterprises VALUES (?, ?)",
                       (snapshot.enterprise_id, snapshot.enterprise_name))
            db.execute("INSERT INTO extraction_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (task, snapshot.enterprise_id, datetime.now(timezone.utc).isoformat(),
                        snapshot.report_as_of, dump(header), dump(facts), dump(materials)))
            for index, doc in enumerate(facts["documents"]):
                doc_id = doc.get("document_id")
                db.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?)",
                           (task, index, doc_id, archives.get(doc_id), dump(doc)))
            for entity in graph["entities"]:
                db.execute("INSERT INTO entities VALUES (?, ?, ?, ?)",
                           (task, entity["entity_id"], entity["entity_type"], dump(entity)))
            for ev in graph["evidence"]:
                db.execute("INSERT INTO evidence VALUES (?, ?, ?, ?)",
                           (task, ev["evidence_id"], ev["document_id"], dump(ev)))
            for fact in graph["attributes"]:
                db.execute("INSERT INTO facts VALUES (?, ?, ?, ?, ?)",
                           (task, fact["attribute_id"], fact["entity_id"], fact["field_path"], dump(fact)))
                db.executemany("INSERT INTO fact_evidence VALUES (?, ?, ?)",
                               [(task, fact["attribute_id"], key) for key in fact["evidence_ids"]])
            for relation in graph["relations"]:
                db.execute("INSERT INTO relations VALUES (?, ?, ?, ?, ?, ?)",
                           (task, relation["relation_id"], relation["subject_id"], relation["predicate"],
                            relation["object_id"], dump(relation)))
                db.executemany("INSERT INTO relation_evidence VALUES (?, ?, ?)",
                               [(task, relation["relation_id"], key) for key in relation["evidence_ids"]])

    def knowledge(self, task_id: str) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT header_json FROM extraction_runs WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task_not_found")
            result = json.loads(row[0])
            # Table names are internal constants, never request input.
            for name, table in (("entities", "entities"), ("attributes", "facts"),
                                ("relations", "relations"), ("evidence", "evidence")):
                result[name] = [json.loads(r[0]) for r in db.execute(
                    f"SELECT payload FROM {table} WHERE task_id=? ORDER BY rowid", (task_id,))]
            return result

    def versions(self, enterprise_id: str, *, limit=50, offset=0) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT name FROM enterprises WHERE enterprise_id=?", (enterprise_id,)).fetchone()
            if row is None:
                raise KeyError("enterprise_not_found")
            total = db.execute("SELECT count(*) FROM extraction_runs WHERE enterprise_id=?", (enterprise_id,)).fetchone()[0]
            versions = [dict(r) for r in db.execute(
                "SELECT task_id,created_at,report_as_of FROM extraction_runs WHERE enterprise_id=? "
                "ORDER BY created_at DESC,task_id LIMIT ? OFFSET ?", (enterprise_id, limit, offset))]
            return {"enterprise_id": enterprise_id, "enterprise_name": row[0], "total": total,
                    "limit": limit, "offset": offset, "versions": versions}

    def writing_pack(self, task_id: str, *, collection: str | None = None) -> dict:
        graph = self.knowledge(task_id)
        with self.connection() as db:
            row = db.execute("SELECT facts_json,materials_json FROM extraction_runs WHERE task_id=?", (task_id,)).fetchone()
            facts, materials = json.loads(row[0]), json.loads(row[1])
        # 前端补充的风险物质数值（最小闭环：最大存在量/临界量）叠加在不可变事实之上，
        # 不改写 facts.json；缺文件时静默跳过。
        from .risk_overrides import (
            apply_generated_receptor_defaults, apply_risk_overrides,
            load_generated_receptor_defaults, load_risk_overrides)
        facts = apply_risk_overrides(facts, load_risk_overrides(self.path.parent, task_id))
        receptor_defaults = load_generated_receptor_defaults(self.path.parent, task_id)
        facts = apply_generated_receptor_defaults(facts, receptor_defaults)
        # Derived references are rebuilt with current formulas from the pinned
        # immutable facts, including tasks created before calculations existed.
        materials = build_writing_materials(FactSet.model_validate(facts))
        calculations = {**materials["calculations"], "entries": [entry for entry in materials["calculations"]["entries"]
                        if collection is None or entry["collection"] == collection]}
        attributes = [a for a in graph["attributes"] if collection is None or a["field_path"].split(".")[0] == collection]
        entity_ids = {a["entity_id"] for a in attributes}
        entity_ids.update(e["entity_id"] for e in graph["entities"]
                          if collection == e["entity_type"] or collection in e.get("collection_hints", []))
        relations = [r for r in graph["relations"] if collection is None or r["subject_id"] in entity_ids or r["object_id"] in entity_ids]
        entity_ids.update(key for r in relations for key in (r["subject_id"], r["object_id"]))
        evidence_ids = {key for a in attributes for key in a["evidence_ids"]}
        evidence_ids.update(key for r in relations for key in r["evidence_ids"])
        # No review workflow has approved these proposals. Never promote resolved to approved.
        return {"task_id": task_id, "enterprise_id": graph["enterprise_id"],
                "enterprise_name": graph["enterprise_name"], "report_as_of": graph["report_as_of"],
                "collection": collection, "can_finalize": False,
                "schema_version": facts.get("schema_version", "1.0"),
                "rules_version": facts.get("run", {}).get("rules_version"),
                "coverage_summary": facts.get("run", {}).get("coverage_summary", {"available": False}),
                # 事实模型单元预算：超限时 limited_units/limited_blocks > 0，
                # 表示这些来源块只走了规则抽取，需提高 EXTRACT_MAX_FACT_UNITS 补跑。
                "model_budget": facts.get("run", {}).get("model_budget", {"available": False}),
                "relation_extraction": graph["relation_run"],
                "approved_facts": [], "approved_relations": [],
                "review_required_facts": attributes, "review_required_relations": relations,
                "entities": [e for e in graph["entities"] if e["entity_id"] in entity_ids],
                "evidence": [e for e in graph["evidence"] if e["evidence_id"] in evidence_ids],
                "writing_materials": materials if collection is None else None,
                "generated_receptor_defaults": receptor_defaults,
                "risk_substance_scope": (_risk_substance_scope(facts)
                                         if collection in (None, "risk_substances") else []),
                "source_materials": materials['source_materials'] if collection is None else [],
                "conflict_summary": [item for item in materials['conflict_summary']
                                     if collection is None or item['field_path'].split('.')[0] == collection],
                "calculations": calculations,
                "issues": [*facts["issues"], *graph["issues"]],
                "missing_fields": [p for p in facts["missing_fields"] if collection is None or p.split(".")[0].split("[")[0] == collection],
                "scope_note": "这是指定任务版本的待审核编写依据，不是已确认现状；不跨版本自动选值。"}
