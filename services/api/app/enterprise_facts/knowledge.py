"""Evidence-bound knowledge snapshots; extracted assertions are never approvals."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from app.reference_library.schemas import ParsedReport
from .registry import COLLECTIONS, clean
from .rules import stable_id
from .relation_context import PLANNED, blocked_context, collection_hints, implementation_state
from .schemas import Evidence, FactSet, StrictModel
from .tables import evidence
from .tables import unit_from_header
from .quantities import normalize_value

KNOWLEDGE_VERSION = "1.1"
RELATION_RULES_VERSION = "enterprise-relations-v1"
Predicate = Literal["located_in", "stores", "drains_to", "uses", "produces", "serves", "responsible_for", "configured_at"]


def enterprise_id(name: str) -> str:
    return stable_id("enterprise-name-v1", clean(name).casefold())


class Entity(StrictModel):
    entity_id: str
    entity_type: str
    name: str
    source_record_id: str | None = None
    document_id: str | None = None
    identity_status: Literal["source_bound", "name_grouped"] = "source_bound"
    collection_hints: list[str] = Field(default_factory=list)


class KnowledgeEvidence(Evidence):
    evidence_id: str


class Attribute(StrictModel):
    attribute_id: str
    entity_id: str
    field_path: str
    field: dict
    evidence_ids: list[str] = Field(default_factory=list)
    review_status: Literal["pending"] = "pending"


class Relation(StrictModel):
    relation_id: str
    subject_id: str
    predicate: Predicate
    object_id: str
    evidence_ids: list[str] = Field(min_length=1)
    as_of: str | None = None
    site_id: str | None = None
    implementation_status: Literal["existing", "planned", "required", "reported", "unknown"] = "unknown"
    status: Literal["needs_review"] = "needs_review"
    review_status: Literal["pending"] = "pending"
    method: Literal["rule", "model"] = "rule"
    issues: list[str] = Field(default_factory=lambda: ["relation_semantics_review"])


class KnowledgeSnapshot(StrictModel):
    schema_version: str = KNOWLEDGE_VERSION
    relation_rules_version: str = RELATION_RULES_VERSION
    task_id: str
    enterprise_id: str
    enterprise_name: str
    report_as_of: str | None = None
    entities: list[Entity] = Field(default_factory=list)
    attributes: list[Attribute] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    evidence: list[KnowledgeEvidence] = Field(default_factory=list)
    issues: list[dict] = Field(default_factory=list)
    relation_run: dict = Field(default_factory=lambda: {"mode": "rules_only", "requested_units": 0})


def build_knowledge(facts: FactSet, parsed_reports: list[dict]) -> KnowledgeSnapshot:
    target = next(s for s in facts.subjects if s.subject_id == facts.target_subject_id)
    eid = enterprise_id(target.name)
    result = KnowledgeSnapshot(task_id=facts.task_id, enterprise_id=eid,
                               enterprise_name=target.name, report_as_of=facts.report_as_of)
    reports = {r.document_id: r for r in map(ParsedReport.model_validate, parsed_reports)}
    blocks = {(r.document_id, b.block_id): b for r in reports.values() for b in r.blocks}
    eligible_docs = {d["document_id"]: d for d in facts.documents
                     if d.get("status") == "processed" and d.get("document_role") == "target_material"
                     and d.get("subject_id") == facts.target_subject_id}
    entities, evidences, relations = {}, {}, {}

    def node(kind, name, scope, *, record_id=None, document_id=None):
        key = eid if kind == "enterprise" else stable_id(eid, kind, scope)
        entities.setdefault(key, Entity(entity_id=key, entity_type=kind, name=name,
                            source_record_id=record_id, document_id=document_id,
                            identity_status="name_grouped" if kind == "enterprise" else "source_bound"))
        return key

    def cite(ev):
        # 联网补充的工商信息不是本地解析文档；它有自己的来源 URL 和检索日期，
        # 不能按 block/字符 span 去本地 parsed-reports 里找。
        if ev.parser_version == "web-search":
            key = stable_id(ev.model_dump(mode="json"))
            evidences.setdefault(key, KnowledgeEvidence(**ev.model_dump(), evidence_id=key))
            return key
        block = blocks.get((ev.document_id, ev.block_id))
        if ev.document_id not in eligible_docs or block is None or ev.end <= ev.start or block.text[ev.start:ev.end] != ev.quote:
            raise ValueError("knowledge_evidence_mismatch")
        key = stable_id(ev.model_dump(mode="json"))
        evidences.setdefault(key, KnowledgeEvidence(**ev.model_dump(), evidence_id=key))
        return key

    def link(src, predicate, dst, evs, *, as_of=None, site_id=None, implementation_status="unknown"):
        ids = sorted(set(cite(ev) for ev in evs))
        if not ids:
            return
        key = stable_id(eid, src, predicate, dst, ids, as_of, site_id, implementation_status)
        relations[key] = Relation(relation_id=key, subject_id=src, predicate=predicate, object_id=dst,
                                 evidence_ids=ids, as_of=as_of, site_id=site_id,
                                 implementation_status=implementation_status)

    root = node("enterprise", target.name, eid)

    def attribute(entity, path, field):
        # Keep missing fields and all candidate alternatives; do not choose a winner.
        ids = list(dict.fromkeys(cite(ev) for ev in field.evidence))
        for candidate in field.candidates:
            for ev in candidate.evidence:
                key = cite(ev)
                if key not in ids:
                    ids.append(key)
        payload = field.model_dump(mode="json")
        for source, candidate in zip(field.candidates, payload['candidates']):
            if source.normalization:
                # Unit sources are attached by extraction as actual evidence.
                # Allocate their IDs through the same validated graph citation path.
                unit_ids = [cite(ev) for ev in source.evidence if ev.table_id and ev.cell_id
                            and (unit_from_header(ev.quote) or
                                 (normalize_value(source.field_path, '1', ev.quote).unit
                                  and 'unsupported_unit' not in normalize_value(source.field_path, '1', ev.quote).issues))]
                unit_ids.extend(cite(ev) for ev in source.evidence if re.match(r'\s*单位[:：]', ev.quote))
                candidate['normalization']['unit_source_evidence_ids'] = list(dict.fromkeys(unit_ids))
        result.attributes.append(Attribute(attribute_id=stable_id(entity, path), entity_id=entity,
                                           field_path=path, field=payload, evidence_ids=ids))

    for name, field in facts.company.items():
        attribute(root, f"company.{name}", field)
    for collection in (*COLLECTIONS, "reported_totals"):
        for record in getattr(facts, collection):
            candidates = [c for f in record.fields.values() for c in f.candidates]
            docs = sorted({ev.document_id for c in candidates for ev in c.evidence})
            if not docs or not set(docs) <= eligible_docs.keys():
                continue
            label = next((str(record.fields[k].value) for k in ("tank_number", "name", "area", "from", "event")
                          if k in record.fields and record.fields[k].value is not None), record.record_id)
            obj = node(collection, label, record.record_id, record_id=record.record_id, document_id=docs[0])
            for name, field in record.fields.items():
                attribute(obj, f"{collection}.{name}", field)

            def usable(name):
                field = record.fields.get(name)
                if not field or field.status in {"missing", "conflict", "explicit_none", "not_applicable"}:
                    return None
                valid = [c for c in field.candidates if c.subject_id == facts.target_subject_id
                         and "foreign_subject" not in c.issues and c.value is not None]
                if not valid or len({str(c.value) for c in valid}) != 1:
                    return None
                return valid[0]

            for field_name, predicate, kind in {
                "tanks": [("area", "located_in", "area"), ("material", "stores", "materials")],
                "materials": [("location", "located_in", "location")],
                "products": [("location", "located_in", "location")],
                "warehouses": [("location", "located_in", "location")],
                "resources": [("location", "located_in", "location")],
            }.get(collection, []):
                value = usable(field_name)
                if value:
                    destination = node(kind, str(value.value), (record.record_id, field_name, value.value), document_id=docs[0])
                    link(obj, predicate, destination, value.evidence, as_of=value.as_of,
                         site_id=value.site_id, implementation_status=value.implementation_status)
            if collection == "drainage_connections":
                start, end, description = (usable(k) for k in ("from", "to", "relation"))
                if start and end and description and re.fullmatch(r"排水|排入|流向|通向|接入", str(description.value)):
                    src = node("drainage_node", str(start.value), (record.record_id, "from"), document_id=docs[0])
                    dst = node("drainage_node", str(end.value), (record.record_id, "to"), document_id=docs[0])
                    link(src, "drains_to", dst, [*start.evidence, *end.evidence, *description.evidence],
                         as_of=description.as_of, site_id=description.site_id,
                         implementation_status=description.implementation_status)

    # Narrow, complete clauses only: no pronoun resolution or cross-sentence inference.
    token = r"[\w\u3400-\u9fff（）()\-]{1,60}"
    patterns = [
        (re.compile(fr"(?P<a>{token})储存在(?P<b>{token})"), "stores", True),
        (re.compile(fr"(?P<a>{token})位于(?P<b>{token})"), "located_in", False),
        (re.compile(fr"(?P<a>{token})(?:通向|排入|流入)(?P<b>{token})"), "drains_to", False),
    ]
    for doc_id, metadata in eligible_docs.items():
        report = reports.get(doc_id)
        if report is None:
            continue
        for block in report.blocks:
            if block.kind != "paragraph":
                continue
            # Conditions elsewhere in a sentence constrain all its comma-separated clauses.
            for sentence in re.finditer(r"[^。！？\n]+", block.text):
                text = sentence.group(0).strip()
                if blocked_context(text, block.section_path, [target.name, *target.aliases]):
                    continue
                for clause in re.finditer(r"[^，,；;]+", sentence.group(0)):
                    raw = clause.group(0)
                    state = implementation_state(text)
                    prefix = re.match(fr"\s*(?:{PLANNED}|现有|本厂|本公司)?", raw)
                    offset = prefix.end()
                    assertion = raw[offset:].strip()
                    for pattern, predicate, reverse in patterns:
                        match = pattern.fullmatch(assertion)
                        if not match:
                            continue
                        a, b = match.group("a", "b")
                        if predicate == "located_in" and not re.search(r"储罐|罐|仓库|库房|装置|车间|设施|设备|物资", a):
                            continue
                        if predicate == "drains_to" and not (re.search(r"沟|管|口|水|渠", a) and re.search(r"池|沟|管|口|水|河|渠|站", b)):
                            continue
                        ev = evidence(report, block, raw, start=sentence.start() + clause.start())
                        anchor = (doc_id, block.block_id)
                        # Labels within one paragraph share an anchor; other documents remain separate.
                        src = node("source_object", a, (*anchor, a), document_id=doc_id)
                        dst = node("source_object", b, (*anchor, b), document_id=doc_id)
                        if reverse:
                            src, dst = dst, src
                        for key, is_subject in ((src, True), (dst, False)):
                            entity = entities[key]
                            entity.collection_hints = sorted(set(entity.collection_hints) |
                                set(collection_hints(entity.name, predicate, subject=is_subject)))
                        link(src, predicate, dst, [ev], as_of=metadata.get("material_as_of"),
                             implementation_status=state)
                        break
    result.entities = list(entities.values())
    result.relations = list(relations.values())
    result.evidence = list(evidences.values())
    result.issues = [{"code": "source_bound_identity", "message": "对象按来源锚定，跨文档同名对象未自动合并。"},
                     {"code": "limited_relation_coverage", "message": "关系仅提取明确字段和限定句式；未命中不代表没有关系。"}]
    return result
