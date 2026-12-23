"""File-bound extraction pipeline with explicit material and block coverage."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from time import perf_counter
import uuid

from app.reference_library.parser import parse_report
from app.reference_library.legacy_doc import LegacyDocError
from app.reference_library.pdf import PdfError
from app.reference_library.schemas import ParsedReport
from app.drawings.backend import DrawingReadError, MAX_DWG_BYTES

from .coverage import document_coverage as summarize_document_coverage, coverage_summary
from .model import PROMPT_VERSION, extract_model, make_model_units
from .registry import COLLECTIONS, RULE_CONFIG_PATH, RULES_VERSION
from .rules import eligible, extract_rules
from .schemas import BlockCoverage, TaskConfig
from .validation import resolve_facts
from .source_materials import collect_source_materials, merge_source_materials, SOURCE_MATERIAL_VERSION

MAX_INPUT_BYTES = 50 * 1024 * 1024
MAX_TASK_BYTES = 1024 * 1024


def _constrain_drawing_candidates(candidates):
    for candidate in candidates:
        candidate.issues.append("drawing_design_unverified")
        candidate.status = "needs_review"
        if candidate.implementation_status == "existing":
            candidate.implementation_status = "unknown"


def load_task(path: Path) -> TaskConfig:
    if path.stat().st_size > MAX_TASK_BYTES:
        raise ValueError("任务文件超过 1 MiB")
    return TaskConfig.model_validate_json(path.read_text(encoding="utf-8-sig"))


def effective_unit_budget(requested: int | None, ceiling: int | None, total_units: int,
                          *, auto_scale: bool = True) -> int | None:
    """Decide how many model units this batch may process.

    ``requested`` is the caller's expectation, ``ceiling`` the configured hard
    limit. With ``auto_scale`` the budget grows to cover every parsed unit as long
    as the ceiling allows, so a batch of 346 units is not clipped to a default of
    200. ``None`` means uncapped.
    """
    if auto_scale:
        wanted = max(requested or 0, total_units)
        return wanted if ceiling is None else min(ceiling, wanted)
    limits = [value for value in (requested, ceiling) if value is not None]
    return min(limits) if limits else None


def allocate_unit_quotas(unit_counts: list[int], budget: int | None) -> list[int]:
    """Allocate the fact-model budget with integer water-filling.

    Every quota is capped by that document's own ``unit_count``. Small documents
    are covered in full, the remaining budget is split evenly across documents
    that need more, and the integer remainder goes to the earliest of them. When
    the budget is finite, ``sum(quotas) <= budget`` always; when the total unit
    count exceeds the budget, the quotas consume it exactly.
    """
    counts = [max(0, int(count)) for count in unit_counts]
    if budget is None:
        return counts
    quotas = [0] * len(counts)
    remaining = max(0, int(budget))
    order = sorted((index for index, count in enumerate(counts) if count > 0),
                   key=lambda index: (counts[index], index))
    position = 0
    while position < len(order):
        group = order[position:]
        share = remaining // len(group)
        if share == 0:
            # Fewer units left than documents needing them: one each, in order.
            for doc_index in group[:remaining]:
                quotas[doc_index] = 1
            break
        index = order[position]
        if counts[index] <= share:
            quotas[index] = counts[index]
            remaining -= counts[index]
            position += 1
            continue
        remainder = remaining - share * len(group)
        for offset, doc_index in enumerate(group):
            quotas[doc_index] = share + (1 if offset < remainder else 0)
        break
    return quotas


def _prepare_documents(task: TaskConfig, task_dir: Path, *, model, exclude_images: bool,
                       docx_ocr: bool, display_filenames: dict[str, str] | None,
                       preparsed_reports: dict[str, ParsedReport] | None,
                       timings: dict[str, float]) -> list[dict]:
    """Parse every eligible document once, before the first model call.

    Fair-share quotas need each document's real unit count, so parsing has to
    finish up front. Failures and duplicates are only recorded here; the caller
    renders them into ``documents``/``issues`` in the original document order so
    outputs stay identical to the previous per-document loop.
    """
    prepared = []
    seen_hashes, seen_paths = set(), set()
    for binding in task.documents:
        if not eligible(binding, task):
            prepared.append({"state": "excluded"})
            continue
        parse_started = perf_counter()
        try:
            path = Path(binding.path)
            if not path.is_absolute():
                path = task_dir / path
            path = path.resolve(strict=True)
            if path in seen_paths:
                raise ValueError("duplicate_material_path")
            seen_paths.add(path)
            is_drawing = path.suffix.lower() == ".dwg"
            if path.suffix.lower() not in {".doc", ".docx", ".pdf", ".dwg"} or not path.is_file():
                raise ValueError("input_must_be_docx")
            limit = MAX_DWG_BYTES if is_drawing else MAX_INPUT_BYTES
            if path.stat().st_size > limit:
                raise ValueError("input_too_large")
            content = path.read_bytes()
            if len(content) > limit:
                raise ValueError("input_too_large")
            document_id = hashlib.sha256(content).hexdigest()
            if binding.sha256 and binding.sha256 != document_id:
                raise ValueError("hash_mismatch")
            if document_id in seen_hashes:
                prepared.append({"state": "duplicate", "document_id": document_id})
                continue
            seen_hashes.add(document_id)
            display_name = (display_filenames or {}).get(binding.path, path.name)
            if is_drawing:
                from app.drawings.reader import read_drawing, to_parsed_report
                drawing = read_drawing(path, filename=display_name)
                if drawing.document_id != document_id:
                    raise ValueError("hash_mismatch")
                report = to_parsed_report(drawing)
            else:
                report = (preparsed_reports or {}).get(binding.path)
                if report is None:
                    report = parse_report(display_name, content, exclude_images=exclude_images,
                                          ocr_images=docx_ocr)
                if report.document_id != document_id:
                    raise ValueError("hash_mismatch")
        except Exception as exc:
            # Do not expose arbitrary parser error strings or filesystem secrets.
            code = exc.code if isinstance(exc, (DrawingReadError, LegacyDocError, PdfError)) else str(exc) if isinstance(exc, ValueError) and str(exc) in {"hash_mismatch", "input_too_large", "input_must_be_docx", "duplicate_material_path"} else type(exc).__name__
            timings["parse_s"] += perf_counter() - parse_started
            prepared.append({"state": "failed", "code": code,
                             "message": str(exc) if isinstance(exc, (LegacyDocError, PdfError)) else None})
            continue
        timings["parse_s"] += perf_counter() - parse_started
        unit_count = len(make_model_units(report)[0]) if model is not None else 0
        prepared.append({"state": "parsed", "report": report, "is_drawing": is_drawing,
                         "unit_count": unit_count})
    return prepared


def build_facts(task: TaskConfig, task_dir: Path, *, model=None, max_model_units: int | None = None,
                exclude_images: bool = False, docx_ocr: bool = False,
                display_filenames: dict[str, str] | None = None,
                preparsed_reports: dict[str, ParsedReport] | None = None, max_workers: int = 1,
                unit_ceiling: int | None = None, auto_scale_units: bool = True):
    candidates, documents, coverage, issues, parsed_reports = [], [], [], [], []
    source_materials = []
    started_at = datetime.now(timezone.utc).isoformat()
    timings = {"parse_s": 0.0, "rules_s": 0.0, "model_s": 0.0}
    prepared = _prepare_documents(task, task_dir, model=model, exclude_images=exclude_images,
                                  docx_ocr=docx_ocr, display_filenames=display_filenames,
                                  preparsed_reports=preparsed_reports, timings=timings)
    unit_counts = [item.get("unit_count", 0) for item in prepared]
    model_total_units = sum(unit_counts)
    effective_budget = (effective_unit_budget(max_model_units, unit_ceiling, model_total_units,
                                              auto_scale=auto_scale_units)
                        if model is not None else None)
    quotas = (allocate_unit_quotas(unit_counts, effective_budget)
              if model is not None else [None] * len(prepared))
    model_requested_units, model_limited_units = 0, 0
    for doc_index, binding in enumerate(task.documents):
        metadata = binding.model_dump(mode="json")
        prepared_document = prepared[doc_index]
        state = prepared_document["state"]
        if state == "excluded":
            documents.append({**metadata, "status": "excluded", "reason": "excluded_document_role_or_subject"})
            continue
        if state == "failed":
            documents.append({**metadata, "status": "failed", "error_type": prepared_document["code"]})
            issue = {"code": prepared_document["code"], "path": binding.path}
            if prepared_document["message"] is not None:
                issue["message"] = prepared_document["message"]
            issues.append(issue)
            continue
        if state == "duplicate":
            documents.append({**metadata, "document_id": prepared_document["document_id"], "status": "duplicate"})
            issues.append({"code": "duplicate_material_content", "path": binding.path})
            continue
        report, is_drawing = prepared_document["report"], prepared_document["is_drawing"]
        parsed_reports.append(report.model_dump(mode="json"))
        source_materials.extend(collect_source_materials(report, binding, task))
        for issue in report.issues:
            issues.append({"document_id": report.document_id, "stage": "parse", **issue.model_dump()})
        rules_started = perf_counter()
        try:
            rule_result = extract_rules(report, binding, task)
        except Exception as exc:
            issues.append({"document_id": report.document_id, "stage": "rules", "code": "rule_extraction_failed", "error_type": type(exc).__name__})
            documents.append({**metadata, "document_id": report.document_id, "status": "failed", "stage": "rules", "error_type": type(exc).__name__})
            coverage.extend(BlockCoverage(document_id=report.document_id, block_id=b.block_id,
                status="failed", reason="rule_extraction_failed") for b in report.blocks)
            timings["rules_s"] += perf_counter() - rules_started
            continue
        timings["rules_s"] += perf_counter() - rules_started
        if is_drawing:
            _constrain_drawing_candidates(rule_result.candidates)
        document_candidate_start = len(candidates)
        candidates.extend(rule_result.candidates)
        issues.extend(rule_result.issues)
        document_coverage = rule_result.coverage
        unit_count = 0
        quota, requested = None, 0
        if model is not None:
            units, _ = make_model_units(report)
            unit_count = len(units)
            # 配额由整数水位法预先分配，单份文档不会超过自己的 unit_count。
            quota = quotas[doc_index]
            requested = min(quota, unit_count)
            model_requested_units += requested
            model_limited_units += unit_count - requested
            model_started = perf_counter()
            try:
                model_result = extract_model(report, binding, task, model, max_units=quota, max_workers=max_workers)
            except Exception as exc:
                issues.append({"document_id": report.document_id, "stage": "model", "code": "model_extraction_failed", "error_type": type(exc).__name__})
                model_result = None
            timings["model_s"] += perf_counter() - model_started
            if model_result is not None:
                if is_drawing:
                    _constrain_drawing_candidates(model_result.candidates)
                candidates.extend(model_result.candidates)
                issues.extend({"document_id": report.document_id, "stage": "model", **i} for i in model_result.issues)
                by_block = {c.block_id: c.model_status for c in model_result.coverage}
            else:
                by_block = {b.block_id: "failed" for b in report.blocks}
            for item in document_coverage:
                item.model_status = by_block.get(item.block_id, "skipped")
        coverage.extend(document_coverage)
        documents.append({**metadata, "document_id": report.document_id, "filename": report.filename,
            "parser_version": report.parser_version, "status": "processed", "block_count": len(report.blocks),
            "table_count": sum(b.kind == "table" for b in report.blocks), "model_units": unit_count,
            "model_quota_units": quota, "model_requested_units": requested,
            "images_excluded": exclude_images,
            "coverage_report": summarize_document_coverage(report.document_id, document_coverage, len(candidates) - document_candidate_start, issues)})
    for document in documents:
        if 'coverage_report' not in document:
            doc_id = document.get('document_id')
            document['coverage_report'] = summarize_document_coverage(doc_id,
                [c for c in coverage if doc_id and c.document_id == doc_id],
                sum(any(e.document_id == doc_id for e in c.evidence) for c in candidates),
                issues, parse_status='processed' if document.get('stage') == 'rules' else document['status'])
    if model_limited_units > 0:
        # 超预算的单元只保留规则抽取结果；必须显式告知，避免静默丢失资料覆盖。
        issues.append({
            "code": "model_unit_budget_exceeded",
            "reason": (f"本次资料共 {model_total_units} 个模型单元，本次预算 {effective_budget}，"
                       f"实际送模型 {model_requested_units} 个，有 {model_limited_units} 个单元仅做规则抽取、未送模型。"),
            "advice": "调高 EXTRACT_MAX_FACT_UNITS（或接口参数 max_fact_units）后重新提取以补齐这些单元。",
            "affects_completeness": True,
            "total_units": model_total_units,
            "requested_units": model_requested_units,
            "limited_units": model_limited_units,
            "max_units": effective_budget,
        })
    facts = resolve_facts(task, candidates)
    facts.source_materials = merge_source_materials(source_materials)
    facts.documents, facts.coverage, facts.issues = documents, coverage, issues
    unprocessed = any(c.status in {"not_extracted", "failed"} and c.model_status != "processed" for c in coverage)
    failed = any(d["status"] in {"failed", "duplicate"} for d in documents) or not parsed_reports
    model_failed = any(c.model_status in {"failed", "limited"} for c in coverage)
    parse_gaps = any(i.get("affects_completeness") for i in issues)
    partial = failed or unprocessed or model_failed or parse_gaps or bool(facts.unresolved_candidates)
    field_states = Counter(field.status for field in facts.company.values())
    for collection in (*COLLECTIONS, "reported_totals"):
        for record in getattr(facts, collection):
            field_states.update(field.status for field in record.fields.values())
    implementation_hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(Path(__file__).parent.glob("*.py"))}
    implementation_hashes[RULE_CONFIG_PATH.name] = hashlib.sha256(RULE_CONFIG_PATH.read_bytes()).hexdigest()
    if any(Path(b.path).suffix.lower() == ".dwg" for b in task.documents):
        for path in sorted((Path(__file__).parent.parent / "drawings").glob("*.py")):
            implementation_hashes[f"drawings/{path.name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    facts.run = {"run_id": str(uuid.uuid4()), "mode": "rules_and_model" if model is not None else "rules_only",
        "status": "partial" if partial else "complete", "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(), "prompt_version": PROMPT_VERSION if model is not None else None,
        "rules_version": RULES_VERSION,
        "model_total_units": model_total_units, "model_requested_units": model_requested_units,
        "model_limited_units": model_limited_units,
        "max_model_units": effective_budget, "candidate_count": len(candidates), "field_states": dict(field_states),
        "record_counts": {c: len(getattr(facts, c)) for c in (*COLLECTIONS, "reported_totals")},
        "block_states": dict(Counter(c.status for c in coverage)),
        "model_block_states": dict(Counter(c.model_status for c in coverage)),
        "implementation_sha256": implementation_hashes,
        "scope_note": "仅代表本次绑定材料的已解析范围；处理完成不代表完整企业档案或人工批准。"}
    facts.run["timings"] = {key: round(value, 2) for key, value in timings.items()}
    facts.run["model_budget"] = {
        "max_units": effective_budget,
        "requested_param": max_model_units,
        "ceiling": unit_ceiling,
        "auto_scaled": bool(auto_scale_units and effective_budget is not None
                            and max_model_units is not None and effective_budget > max_model_units),
        "total_units": model_total_units,
        "requested_units": model_requested_units,
        "limited_units": model_limited_units,
        "limited_blocks": sum(1 for c in coverage if c.model_status == "limited"),
        "exhausted": bool(model_limited_units > 0),
    }
    facts.run["coverage_summary"] = coverage_summary(documents)
    facts.run['source_material_version'] = SOURCE_MATERIAL_VERSION
    facts.run['source_material_count'] = len(facts.source_materials)
    return facts, parsed_reports
