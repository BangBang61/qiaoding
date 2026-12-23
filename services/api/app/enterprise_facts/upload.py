"""DOCX/DWG upload workflow for enterprise fact extraction and writing materials."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from time import perf_counter
import uuid
import zipfile

from fastapi import HTTPException, UploadFile
from fastapi import APIRouter, Body, File, Form, Query, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from app.storage import atomic_json

from app.drawings.backend import DrawingReadError, MAX_DWG_BYTES, validate_content
from app.reference_library.parser import parse_report
from app.reference_library.legacy_doc import LegacyDocError, validate_doc
from app.reference_library.pdf import PdfError

from .identity import CompanyIdentificationError, declared_company_name, identify_company
from .knowledge import build_knowledge, enterprise_id
from .output import render_markdown
from .pipeline import MAX_INPUT_BYTES, build_facts
from .registry import COLLECTIONS
from .repository import KnowledgeRepository
from .risk_overrides import (load_risk_overrides, overrides_path, sanitize_overrides)
from .relation_model import add_model_relations
from .schemas import DocumentBinding, Subject, TaskConfig
from .writing_materials import build_writing_materials, render_writing_materials_markdown

logger = logging.getLogger(__name__)
router = APIRouter(tags=["企业事实提取"])
MAX_FILES = 10
MAX_BATCH_BYTES = 50 * 1024 * 1024
MAX_DWG_BATCH_BYTES = 256 * 1024 * 1024
MAX_BATCH_EXPANDED_BYTES = 400 * 1024 * 1024
MAX_DOCX_EXPANDED_BYTES = 200 * 1024 * 1024
DWG_STATUS = {"dwg_backend_unavailable": 503, "oda_backend_unavailable": 503, "dwg_busy": 429,
              "dwg_timeout": 504, "invalid_dwg": 415, "dwg_too_large": 413,
              "dwg_output_too_large": 413, "dwg_io_error": 500}
ARTIFACTS = {
    "facts.json", "facts.md", "writing-materials.json", "writing-materials.md",
    "extraction-issues.json", "unresolved-candidates.json",
    "knowledge.json", "reuse-catalog.json", "figure-bindings.json",
    "regional-profile.json", "company-profile-candidates.json",
    "company-profile-candidates.md",
}


DEFAULT_FACT_UNITS = 200


def _bounded_fact_units(value: int | None, settings) -> int:
    """Apply the configured ceiling to the requested fact-model unit budget.

    Omitted values fall back to ``DEFAULT_FACT_UNITS`` but never exceed the
    ceiling. Oversized requests fail loudly instead of being silently clipped, so
    the caller knows how to raise ``EXTRACT_MAX_FACT_UNITS``.
    """
    ceiling = int(getattr(settings, "extract_max_fact_units", 1000))
    if value is None:
        return min(DEFAULT_FACT_UNITS, ceiling)
    if value > ceiling:
        raise HTTPException(status_code=422, detail={
            "code": "max_fact_units_exceeded",
            "message": f"max_fact_units 超过上限 {ceiling}；如需处理更多单元，请调高 EXTRACT_MAX_FACT_UNITS。",
        })
    return value


def _form_bool(value) -> bool:
    """Parse a form flag.

    FastAPI 0.150 ignores declared defaults for ``bool`` form fields and always
    passes ``False`` when the client omits the field, so these flags are declared
    as ``str`` and parsed here. Empty input keeps the documented default (True).
    """
    text = str(value).strip().lower() if value is not None else ""
    if not text:
        return True
    return text not in {"0", "false", "no", "off"}


def _write_json(directory: Path, name: str, value) -> None:
    (directory / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _persist_result(task_id: str, root: Path, facts, materials: dict, *, files, parsed_reports,
                    knowledge, timings: dict | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    destination = root / task_id
    if destination.exists():
        raise FileExistsError("task_output_exists")
    staging = Path(tempfile.mkdtemp(prefix=".enterprise-facts-", dir=root))
    published = False

    def mark(name: str, started: float) -> None:
        if timings is not None:
            timings[name] = round(perf_counter() - started, 3)

    step_at = perf_counter()
    try:
        sources = staging / "sources"
        sources.mkdir()
        archives = {}
        manifest = []
        for filename, path in files:
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            # Keep the real source suffix so DWG evidence stays distinguishable from DOCX.
            relative = f"sources/{digest}{path.suffix.lower() or '.bin'}"
            (staging / relative).write_bytes(content)
            archives[digest] = relative
            manifest.append({"filename": filename, "sha256": digest, "archive_path": relative})
        mark('persist_sources_s', step_at)
        if any(d.get("sha256") not in archives for d in facts.documents):
            raise ValueError("archived_source_hash_mismatch")
        _write_json(staging, "source-manifest.json", manifest)
        _write_json(staging, "parsed-reports.json", parsed_reports)
        _write_json(staging, "knowledge.json", knowledge.model_dump(mode="json"))
        _write_json(staging, "facts.json", facts.model_dump(mode="json"))
        (staging / "facts.md").write_text(render_markdown(facts), encoding="utf-8")
        _write_json(staging, "writing-materials.json", materials)
        md = render_writing_materials_markdown(materials)
        if materials.get("regional_profile"):
            from .regional_profile import render_markdown as render_regional_markdown
            md += "\n\n" + render_regional_markdown(materials["regional_profile"])
            _write_json(staging, "regional-profile.json", materials["regional_profile"])
        if materials.get("company_profile"):
            from .company_profile import render_markdown as render_company_profile_markdown
            _write_json(staging, "company-profile-candidates.json", materials["company_profile"])
            company_md = render_company_profile_markdown(materials["company_profile"])
            (staging / "company-profile-candidates.md").write_text(company_md, encoding="utf-8")
            md += "\n\n" + company_md
        (staging / "writing-materials.md").write_text(md, encoding="utf-8")
        _write_json(staging, "extraction-issues.json", {
            "task_id": task_id,
            "run": facts.run,
            "documents": facts.documents,
            "issues": facts.issues,
            "missing_fields": facts.missing_fields,
            "coverage": [item.model_dump(mode="json") for item in facts.coverage],
        })
        _write_json(staging, "unresolved-candidates.json", {
            "task_id": task_id,
            "candidates": [item.model_dump(mode="json") for item in facts.unresolved_candidates],
        })
        mark('persist_files_s', step_at)
        step_at = perf_counter()
        os.replace(staging, destination)
        published = True
        mark('persist_publish_s', step_at)
        step_at = perf_counter()
        KnowledgeRepository(root.parent).save(knowledge, facts.model_dump(mode="json"), materials, archives)
        mark('persist_db_s', step_at)
    except Exception:
        if published:
            shutil.rmtree(destination)
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _drawing_backend_available() -> bool:
    """Report whether this process can convert DWG at all, without exposing paths."""
    from app.drawings.backend import DrawingReadError as BackendError, executable as libredwg
    from app.drawings.oda import executable as oda
    try:
        libredwg()
        return True
    except BackendError:
        pass
    try:
        return bool(oda())
    except BackendError:
        return False


def _declared_name(company_name: str | None) -> str | None:
    if company_name is None or not company_name.strip():
        return None
    try:
        return declared_company_name(company_name)
    except CompanyIdentificationError as exc:
        raise HTTPException(status_code=422, detail={
            "code": exc.code,
            "message": "company_name 必须是本次预案编制主体的企业全称，不能为空或使用占位内容。",
        }) from exc


def process_uploads(*, files: list[tuple[str, Path]], data_dir: Path, relation_model=None,
                    max_relation_units=20, company_name: str | None = None,
                    fact_model=None, max_fact_units: int | None = None,
                    max_fact_units_ceiling: int | None = None, auto_fact_units: bool = True,
                    reuse_model=None, reuse_max_items: int = 80,
                    reuse_overrides: dict | None = None, docx_ocr: bool = False, max_workers: int = 1):
    """Identify every material's owner before rule and optional model extraction.

    DWG title blocks name the construction project and its 建设单位, not necessarily the
    operating enterprise that the plan is written for. A batch containing drawings
    therefore requires an explicit ``company_name``; DOCX-only batches keep identifying
    the company from the document itself.
    """
    declared = _declared_name(company_name)
    has_drawing = any(path.suffix.lower() == ".dwg" for _, path in files)
    if has_drawing:
        if declared is None:
            raise HTTPException(status_code=422, detail={
                "code": "company_name_required",
                "message": "资料包含 DWG 图纸时必须提供 company_name（本次预案的编制主体全称）。"
                           "图纸图签只说明建设单位和项目名称，不能据此认定运营企业。",
            })
        if not _drawing_backend_available():
            raise HTTPException(status_code=503, detail={
                "code": "dwg_backend_unavailable",
                "message": "服务进程未找到 DWG 转换器（ODAFileConverter 或 LibreDWG dwgread），无法读取图纸；"
                           "请在本机配置转换器后重试。",
            })
    names = set()
    identification_notes = []
    preparsed_reports = {}
    preparse_started = perf_counter()
    for filename, path in files:
        if path.suffix.lower() not in {".doc", ".docx", ".pdf"}:
            continue
        try:
            report = parse_report(filename, path.read_bytes(), ocr_images=docx_ocr)
            preparsed_reports[path.name] = report
        except PdfError as exc:
            status = {"ocr_unavailable": 503, "pdf_backend_unavailable": 503, "ocr_timeout": 504,
                      "pdf_too_large": 413, "pdf_page_limit": 413, "pdf_page_too_large": 413,
                      "invalid_pdf": 415}.get(exc.code, 422)
            raise HTTPException(status_code=status, detail={"code": exc.code, "filename": filename, "message": str(exc)}) from exc
        except LegacyDocError as exc:
            status = {"doc_converter_unavailable": 503, "doc_conversion_timeout": 504,
                      "doc_too_large": 413, "invalid_doc": 415}.get(exc.code, 422)
            raise HTTPException(status_code=status, detail={
                "code": exc.code, "filename": filename, "message": str(exc),
            }) from exc
        except Exception as exc:
            logger.warning("Enterprise identity parsing failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=422, detail={
                "code": "company_source_unreadable", "filename": filename,
                "message": "无法读取文档正文，请检查 DOC/DOCX 是否损坏或超过解析限制；旧版文件可用 Word/WPS 另存为 .docx。",
            }) from exc
        try:
            names.add(identify_company(report))
        except CompanyIdentificationError as exc:
            if declared is not None:
                # The caller declared the compilation subject; document-level
                # identification is advisory. Per-document identity is still
                # checked against the declared subject during fact extraction.
                identification_notes.append({"filename": filename, "code": exc.code})
            else:
                message = ("未找到明确的企业名称，请在文档封面或企业基本信息表中补全企业全称后重新上传。"
                           if exc.code == "company_not_found" else
                           "文档中出现多个主体名称，请核对封面及企业基本信息表，分开上传不同企业的资料。")
                raise HTTPException(status_code=422, detail={
                    "code": exc.code, "filename": filename, "message": message,
                }) from exc
    preparse_seconds = perf_counter() - preparse_started
    if declared is not None:
        if names and names != {declared}:
            identification_notes.append({"code": "declared_vs_document_name_mismatch",
                                         "detected": sorted(names)})
        target_name = declared
    else:
        if not names:
            raise HTTPException(status_code=422, detail={
                "code": "company_not_found",
                "message": "未找到明确的企业名称，请在文档封面或企业基本信息表中补全企业全称后重新上传。",
            })
        if len(names) != 1:
            raise HTTPException(status_code=422, detail={
                "code": "ambiguous_company", "message": "本批文件属于不同企业，请按企业分别上传。",
            })
        target_name = next(iter(names))
    task_id = str(uuid.uuid4())
    subject = Subject(subject_id=enterprise_id(target_name), name=target_name)
    bindings = []
    for filename, path in files:
        bindings.append(DocumentBinding(
            path=path.name,
            document_role="target_material",
            subject_id=subject.subject_id,
            material_as_of=None,
            version="user_upload",
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        ))
    task = TaskConfig(task_id=task_id, target_subject_id=subject.subject_id,
                      report_as_of=None, subjects=[subject], documents=bindings)
    reuse_counts = {"items": 0, "verbatim": 0, "images": 0}
    stage_timings: dict[str, float] = {"preparse_s": preparse_seconds}
    try:
        stage_started = perf_counter()
        facts, parsed_reports = build_facts(task, files[0][1].parent,
                               display_filenames={path.name: filename for filename, path in files},
                               preparsed_reports=preparsed_reports,
                               model=fact_model, max_model_units=max_fact_units if fact_model is not None else None,
                               max_workers=max_workers,
                               unit_ceiling=max_fact_units_ceiling,
                               auto_scale_units=auto_fact_units)
        stage_timings["facts_s"] = perf_counter() - stage_started
        facts.run["model_id"] = (str(getattr(fact_model, "model_name", None) or
                                     getattr(fact_model, "model", None) or type(fact_model).__name__)
                                 if fact_model is not None else None)
        facts.run["subject_identification"] = (
            "explicit_company_name" if declared is not None else "automatic_from_document")
        if identification_notes:
            facts.run["subject_identification_notes"] = identification_notes
        stage_started = perf_counter()
        regional_profile = None
        company_profile = None
        regional_enabled = os.getenv('REGIONAL_PROFILE_ENABLED', '1').strip().lower() not in (
            '0', 'false', 'no', '')
        company_enabled = os.getenv('COMPANY_PROFILE_ENABLED', '1').strip().lower() not in (
            '0', 'false', 'no', '')

        def load_regional_profile():
            # 区域自然概况联网补充：注入 facts.source_materials，使 build_writing_materials
            # 与 writing_pack 都带上；任务级、带缓存；失败绝不影响提取。
            try:
                from .regional_profile import supplement_regional_profile
                return supplement_regional_profile(facts, data_dir)
            except Exception:
                return None

        def load_company_profile():
            # 联网补充工商登记信息：默认只对信用代码精确一致的字段自动采纳，
            # 其余只写入 company-profile-candidates.json，不进入 facts/正文。
            # 只读检索/判定在后台线程执行，写回 facts 留给主线程，避免与区域概况并发读冲突。
            try:
                from .company_profile import enrich_company_profile
                return enrich_company_profile(
                    facts, target_name, data_dir, task_id=task_id, apply=False)
            except Exception as exc:
                logger.warning("Company profile enrichment failed (%s)", type(exc).__name__)
                return None

        regional = None
        if regional_enabled or company_enabled:
            with ThreadPoolExecutor(max_workers=2) as pool:
                regional_future = pool.submit(load_regional_profile) if regional_enabled else None
                company_future = pool.submit(load_company_profile) if company_enabled else None
                regional = regional_future.result() if regional_future is not None else None
                company_profile = company_future.result() if company_future is not None else None
        if regional:
            facts.source_materials.extend(regional["source_materials"])
            regional_profile = regional["profile"]
        if company_profile and company_profile.get("status") != "failed":
            from .company_profile import apply_artifact
            apply_artifact(facts, company_profile)
        materials = build_writing_materials(facts)
        if regional_profile:
            materials["regional_profile"] = regional_profile
        if company_profile and company_profile.get("status") != "failed":
            materials["company_profile"] = company_profile
        knowledge = build_knowledge(facts, parsed_reports)
        stage_timings["materials_s"] = perf_counter() - stage_started
        if relation_model is not None:
            stage_started = perf_counter()
            add_model_relations(knowledge, facts, parsed_reports, relation_model, max_units=max_relation_units,
                                max_workers=max_workers)
            stage_timings["relation_s"] = perf_counter() - stage_started
        stage_started = perf_counter()
        _persist_result(task_id, data_dir / "enterprise-facts", facts, materials,
                        files=files, parsed_reports=parsed_reports, knowledge=knowledge,
                        timings=stage_timings)
        stage_timings["persist_s"] = perf_counter() - stage_started
        # 企业地址/坐标已随事实落盘：立即在后台并行生成 5km 受体表，
        # 与后续复用目录判定、DOCX 图件 OCR/绑定并行，不等到提取全部结束。
        try:
            from types import SimpleNamespace
            from .receptor_prebuild import start_prebuild
            start_prebuild(SimpleNamespace(data_dir=Path(data_dir)), task_id)
        except Exception as exc:  # noqa: BLE001 - optional enrichment
            logger.warning("receptor prebuild not started (%s)", type(exc).__name__)
        try:
            stage_started = perf_counter()
            from app.reuse.catalog import build_reuse_catalog, write_catalog
            from app.reuse.service import catalog_path
            images = []
            try:
                from app.figures.source_catalog import build_source_figure_catalog
                figures_dir = data_dir / "enterprise-facts" / task_id / "reuse-figures"
                images = (build_source_figure_catalog(data_dir, task_id, figures_dir)
                          .get("images") or [])
            except Exception:
                # Image extraction is DOCX-only and must not block table reuse.
                images = []

            def build_reuse():
                catalog = build_reuse_catalog(
                    facts, model=reuse_model, max_items=reuse_max_items,
                    images=images, overrides=reuse_overrides,
                    log_path=data_dir / "enterprise-facts" / task_id / "reuse-model-calls.jsonl",
                )
                write_catalog(catalog, catalog_path(data_dir, task_id))
                return {
                    "items": len(catalog["items"]),
                    "verbatim": sum(1 for item in catalog["items"]
                                    if item.get("decision") == "verbatim"),
                    "images": sum(1 for item in catalog["items"]
                                  if item.get("item_type") == "image"),
                    "figure_bindings": 0,
                }

            def build_figure_bindings():
                from app.figures.bindings import build_bindings, write_bindings
                from app.figures.source_judge import judge_scan
                from app.figures.source_scan import scan_docx
                merged = {}
                for filename, path in files:
                    if path.suffix.lower() != ".docx":
                        continue
                    scan = scan_docx(path.read_bytes(), filename,
                                     target_names=[target_name], ocr=True)
                    scan = judge_scan(
                        scan, reuse_model, max_items=60,
                        log_path=data_dir / "enterprise-facts" / task_id
                        / "figure-judge-calls.jsonl")
                    merged.update(build_bindings(scan, images)["bindings"])
                if merged:
                    write_bindings(
                        data_dir / "enterprise-facts" / task_id / "figure-bindings.json",
                        {"version": "figure-bindings-v1", "bindings": merged})
                return len(merged)

            figures_started = perf_counter()
            with ThreadPoolExecutor(max_workers=2) as pool:
                reuse_future = pool.submit(build_reuse)
                bindings_future = (pool.submit(build_figure_bindings)
                                   if reuse_model is not None and images else None)
                reuse_ok = False
                try:
                    reuse_counts = reuse_future.result()
                    reuse_ok = True
                    stage_timings["reuse_s"] = perf_counter() - stage_started
                except Exception as exc:
                    # Reuse classification is optional; extraction results remain usable.
                    logger.warning("Reuse catalog build failed (%s)", type(exc).__name__)
                if bindings_future is not None:
                    try:
                        bindings_count = bindings_future.result()
                        if reuse_ok:
                            reuse_counts["figure_bindings"] = bindings_count
                    except Exception as exc:
                        # Figure bindings are optional; table/fact extraction stays usable.
                        logger.warning("Figure bindings build failed (%s)", type(exc).__name__)
                    finally:
                        stage_timings["figures_s"] = perf_counter() - figures_started
        except Exception as exc:
            # Reuse classification is optional; extraction results remain usable.
            logger.warning("Reuse catalog build failed (%s)", type(exc).__name__)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Enterprise facts upload extraction failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="资料解析或提取失败；请检查文件格式后重试") from exc
    counts = facts.run.get("record_counts", {})
    return {
        "task_id": task_id,
        "enterprise_id": knowledge.enterprise_id,
        "entity_count": len(knowledge.entities),
        "relation_count": len(knowledge.relations),
        "relation_extraction": knowledge.relation_run,
        "knowledge_url": f"/enterprise-facts/tasks/{task_id}/knowledge",
        "writing_pack_url": f"/enterprise-facts/tasks/{task_id}/writing-pack",
        "target_subject_name": target_name,
        "status": facts.run.get("status", "partial"),
        "mode": facts.run.get("mode"),
        "document_count": len(files),
        "processed_document_count": sum(item.get("status") == "processed" for item in facts.documents),
        "candidate_count": facts.run.get("candidate_count", 0),
        "coverage_summary": facts.run.get("coverage_summary", {"available": False}),
        "unresolved_candidate_count": len(facts.unresolved_candidates),
        "record_counts": counts,
        "module_count": len(materials["modules"]),
        "follow_up_question_count": len(materials["follow_up_questions"]),
        "model_units_requested": facts.run.get("model_requested_units", 0),
        "model_units_total": facts.run.get("model_total_units", 0),
        "reuse": reuse_counts,
        "timings": {**facts.run.get("timings", {}),
                    **{key: round(value, 2) for key, value in stage_timings.items()}},
        "reuse_catalog_url": f"/enterprise-facts/{task_id}/reuse-catalog.json",
        "can_finalize": False,
        "artifacts": {name: f"/enterprise-facts/{task_id}/{name}" for name in sorted(ARTIFACTS)},
    }


def artifact_path(data_dir: Path, task_id: str, name: str) -> Path:
    try:
        normalized_id = str(uuid.UUID(task_id))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail="提取任务不存在") from exc
    if name not in ARTIFACTS:
        raise HTTPException(status_code=404, detail="结果文件不存在")
    path = data_dir / "enterprise-facts" / normalized_id / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="结果文件不存在")
    return path


def _clean_filename(filename: str | None) -> str:
    basename = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not basename or len(basename) > 255 or any(ord(char) < 32 for char in basename):
        raise HTTPException(status_code=422, detail="上传文件名无效")
    if Path(basename).suffix.lower() not in {".doc", ".docx", ".pdf", ".dwg"}:
        raise HTTPException(status_code=415, detail="企业事实提取仅支持 DOC、DOCX、PDF 与 DWG 图纸")
    return basename


def _docx_expanded_size(path: Path) -> int:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            expanded_size = sum(entry.file_size for entry in entries)
    except (OSError, zipfile.BadZipFile):
        raise HTTPException(status_code=415, detail=f"{path.name} 不是有效的 DOCX 文档")
    if "[Content_Types].xml" not in names or "word/document.xml" not in names:
        raise HTTPException(status_code=415, detail=f"{path.name} 不是有效的 DOCX 文档")
    if len(entries) > 10000 or expanded_size > MAX_DOCX_EXPANDED_BYTES:
        raise HTTPException(status_code=413, detail=f"{path.name} 解压后超过 DOCX 大小限制")
    return expanded_size


async def receive_uploads(files: list[UploadFile], temp_dir: Path, max_single_bytes: int,
                          *, max_batch_bytes: int | None = None) -> list[tuple[str, Path]]:
    if not files or len(files) > MAX_FILES:
        for upload in files:
            await upload.close()
        raise HTTPException(status_code=422, detail=f"每次需上传 1 至 {MAX_FILES} 份 DOC、DOCX、PDF 或 DWG")
    has_drawing = any((upload.filename or "").lower().endswith(".dwg") for upload in files)
    batch_limit = MAX_DWG_BATCH_BYTES if has_drawing else (max_batch_bytes if max_batch_bytes is not None else MAX_BATCH_BYTES)
    seen_names = set()
    seen_safe_names = set()
    total_size = 0
    total_expanded_size = 0
    stored = []
    try:
        for index, upload in enumerate(files):
            filename = _clean_filename(upload.filename)
            if filename.casefold() in seen_names:
                raise HTTPException(status_code=422, detail="上传文件名重复，请先重命名")
            seen_names.add(filename.casefold())
            suffix = Path(filename).suffix.lower()
            limit = MAX_DWG_BYTES if suffix == ".dwg" else max_single_bytes
            content = await upload.read(limit + 1)
            if not content or len(content) > limit:
                raise HTTPException(status_code=413, detail=f"{filename} 为空或超过单文件大小限制")
            total_size += len(content)
            if total_size > batch_limit:
                raise HTTPException(status_code=413, detail=f"本次上传总量超过 {batch_limit // (1024 * 1024)} MiB")
            safe_name = re.sub(r"[^\w.\-\u3400-\u9fff]+", "_", filename)
            reserved_stem = safe_name.split(".", 1)[0].upper()
            if reserved_stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
                safe_name = f"upload_{safe_name}"
            if safe_name.casefold() in seen_safe_names:
                raise HTTPException(status_code=422, detail="文件名规范化后重复，请先调整文件名")
            seen_safe_names.add(safe_name.casefold())
            path = temp_dir / safe_name
            path.write_bytes(content)
            if suffix == ".dwg":
                try:
                    validate_content(content)
                except DrawingReadError as exc:
                    raise HTTPException(DWG_STATUS.get(exc.code, 422), detail={
                        "code": exc.code, "filename": filename, "message": f"{filename}：{exc}",
                    }) from exc
            elif suffix == ".pdf":
                if not content.startswith(b"%PDF-"):
                    raise HTTPException(status_code=415, detail={"code": "invalid_pdf", "message": "文件不是有效 PDF。"})
            elif suffix == ".doc":
                try:
                    validate_doc(content)
                except LegacyDocError as exc:
                    raise HTTPException(status_code=415, detail={
                        "code": exc.code, "filename": filename, "message": str(exc),
                    }) from exc
            else:
                expanded_size = _docx_expanded_size(path)
                total_expanded_size += expanded_size
                if total_expanded_size > MAX_BATCH_EXPANDED_BYTES:
                    raise HTTPException(status_code=413, detail="上传文档解压后的总量超过 400 MiB")
            stored.append((filename, path))
    finally:
        for upload in files:
            await upload.close()
    return stored


@router.post("/enterprise-facts/extract", status_code=201, summary="上传 DOC/DOCX/PDF/DWG，识别或绑定企业并提取应急预案资料")
async def extract_uploaded_enterprise_facts(
    request: Request,
    files: list[UploadFile] = File(..., description="同一家企业的 1 至 10 份 DOC/DOCX/PDF/DWG；扫描 PDF 需要中文 Tesseract；含 DWG 时须提供 company_name"),
    company_name: str | None = Form(default=None, description="本次预案编制主体的企业全称；含 DWG 时必填，DOCX-only 可省略由正文识别"),
    with_fact_model: str = Form(default="true", description="启用模型补充事实字段候选，保留原文证据和待审核状态，会产生模型费用；默认 true，传 false 退回纯规则"),
    max_fact_units: int | None = Form(default=None, ge=1, description="本批事实模型来源单元数的期望值（整批合计，按各文档单元数做水位分配）；省略时默认 200，实际预算按资料量自动放大，上限由 EXTRACT_MAX_FACT_UNITS 配置（默认 1000）"),
    with_reuse_model: str = Form(default="true", description="启用模型判定来源表格/图片能否原样复用；会产生模型费用；默认 true，传 false 关闭"),
    with_relation_model: str = Form(default="true", description="启用模型补充正文关系候选，会产生模型费用；默认 true，传 false 关闭"),
    max_relation_units: int = Form(default=20, ge=1, le=300, description="本批最多请求的关系模型单元数（上限 300）"),
    with_docx_ocr: bool = Form(default=False, description="识别 DOCX 内嵌图片文字，作为待核实候选来源；需要本地 OCR 依赖，明显变慢"),
    max_workers: int = Form(default=4, ge=1, le=8,
                            description="事实/关系模型调用并发数；默认 4，1=串行，过高可能触发供应商限流"),
):
    settings = request.app.state.settings
    max_fact_units = _bounded_fact_units(max_fact_units, settings)
    with_fact_model = _form_bool(with_fact_model)
    with_relation_model = _form_bool(with_relation_model)
    with_reuse_model = _form_bool(with_reuse_model)
    max_single_bytes = min(settings.max_upload_bytes, MAX_INPUT_BYTES)
    try:
        with tempfile.TemporaryDirectory(prefix="enterprise-facts-upload-") as temp_name:
            temp_dir = Path(temp_name)
            stored = await receive_uploads(files, temp_dir, max_single_bytes,
                max_batch_bytes=getattr(settings, 'max_batch_upload_bytes', MAX_BATCH_BYTES))
            fact_model = getattr(request.app.state, "fact_model", None) if with_fact_model else None
            if with_fact_model and fact_model is None:
                from app.model_config import create_extraction_model
                try:
                    fact_model = create_extraction_model()
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="事实模型未配置，请关闭模型选项或配置提取模型") from exc
            relation_model = getattr(request.app.state, "relation_model", None) if with_relation_model else None
            if with_relation_model and relation_model is None:
                from app.model_config import create_extraction_model
                try:
                    relation_model = fact_model if fact_model is not None else create_extraction_model()
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="关系模型未配置，请关闭模型选项或配置提取模型") from exc
            reuse_model = None
            if with_reuse_model:
                reuse_model = fact_model
                if reuse_model is None:
                    from app.model_config import create_extraction_model
                    try:
                        reuse_model = create_extraction_model()
                    except ValueError as exc:
                        raise HTTPException(status_code=422, detail="复用判定模型未配置，请关闭模型选项或配置提取模型") from exc
            from app.reuse.catalog import load_overrides
            overrides = load_overrides(getattr(settings, "reuse_overrides_path", None))
            try:
                result = await run_in_threadpool(
                    process_uploads,
                    files=stored,
                    data_dir=settings.data_dir,
                    relation_model=relation_model,
                    max_relation_units=max_relation_units,
                    company_name=company_name,
                    fact_model=fact_model,
                    max_fact_units=max_fact_units,
                    max_fact_units_ceiling=getattr(settings, "extract_max_fact_units", 1000),
                    auto_fact_units=getattr(settings, "extract_auto_fact_units", True),
                    reuse_model=reuse_model,
                    reuse_max_items=getattr(settings, "reuse_max_items", 80),
                    reuse_overrides=overrides,
                    docx_ocr=with_docx_ocr,
                    max_workers=max_workers,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="企业主体或上传任务信息无效") from exc
            # 提取完成后后台生成 5km 受体表（丰图 + 联网规模），不阻塞提取返回；
            # 补充表单预填人口、生成阶段复用该产物。
            try:
                from .receptor_prebuild import start_prebuild
                start_prebuild(settings, str(result.get("task_id") or ""))
            except Exception as exc:  # noqa: BLE001 - optional enrichment
                logger.warning("receptor prebuild not started (%s)", type(exc).__name__)
            return result
    except HTTPException:
        raise
    except OSError as exc:
        logger.exception("Enterprise facts upload storage failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="上传文件无法安全保存或结果目录不可写") from exc


@router.get("/enterprise-facts/{task_id}/{artifact_name}", summary="下载企业事实提取结果")
def get_enterprise_facts_artifact(task_id: str, artifact_name: str, request: Request):
    path = artifact_path(request.app.state.settings.data_dir, task_id, artifact_name)
    media_type = "text/markdown; charset=utf-8" if path.suffix == ".md" else "application/json"
    return FileResponse(path, media_type=media_type, filename=artifact_name)


def _repository_read(request, action):
    try:
        return action(KnowledgeRepository(request.app.state.settings.data_dir))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="企业或任务版本不存在") from exc


@router.get("/enterprise-facts/tasks/{task_id}/knowledge", summary="查询任务版本的企业事实与关系")
def get_knowledge(task_id: uuid.UUID, request: Request):
    return _repository_read(request, lambda repo: repo.knowledge(str(task_id)))


@router.get("/enterprise-facts/tasks/{task_id}/writing-pack", summary="获取后续文档编写依据")
def get_writing_pack(task_id: uuid.UUID, request: Request, collection: str | None = None):
    if collection is not None and collection not in {"company", *COLLECTIONS, "reported_totals"}:
        raise HTTPException(status_code=422, detail="未知事实集合")
    return _repository_read(request, lambda repo: repo.writing_pack(str(task_id), collection=collection))


@router.get("/enterprise-facts/tasks/{task_id}/risk-overrides", summary="读取风险数据补充（Q/M/E 人工确认值）")
def get_risk_overrides(task_id: uuid.UUID, request: Request):
    data_dir = Path(request.app.state.settings.data_dir)
    _repository_read(request, lambda repo: repo.knowledge(str(task_id)))
    return load_risk_overrides(data_dir / "enterprise-facts", str(task_id))


@router.get("/enterprise-facts/tasks/{task_id}/receptor-defaults",
            summary="查询系统受体表生成进度与 500m/5km 人口预填值")
def get_receptor_defaults(task_id: uuid.UUID, request: Request):
    from .receptor_prebuild import load_prebuild_status, load_prebuilt_item
    from .risk_overrides import receptor_table_defaults

    _repository_read(request, lambda repo: repo.knowledge(str(task_id)))
    task_dir = Path(request.app.state.settings.data_dir) / "enterprise-facts" / str(task_id)
    status = load_prebuild_status(task_dir)
    defaults = receptor_table_defaults(load_prebuilt_item(task_dir))
    return {
        "status": status.get("status", "missing"),
        "started_at": status.get("started_at"),
        "finished_at": status.get("finished_at"),
        **defaults,
    }


@router.put("/enterprise-facts/tasks/{task_id}/risk-overrides", summary="保存风险数据补充（Q/M/E 人工确认值）")
def put_risk_overrides(task_id: uuid.UUID, request: Request, payload: dict = Body(...)):
    try:
        cleaned = sanitize_overrides(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    def save(repo):
        repo.knowledge(str(task_id))
        path = overrides_path(Path(request.app.state.settings.data_dir) / "enterprise-facts",
                              str(task_id))
        atomic_json(path, cleaned)
        return cleaned

    return _repository_read(request, save)


@router.get("/enterprise-facts/enterprises/{enterprise_id}/versions", summary="列出企业资料的提取版本")
def get_knowledge_versions(enterprise_id: str, request: Request,
                           limit: int = Query(default=50, ge=1, le=100),
                           offset: int = Query(default=0, ge=0)):
    if not re.fullmatch(r"[0-9a-f]{32}", enterprise_id):
        raise HTTPException(status_code=404, detail="企业不存在")
    return _repository_read(request, lambda repo: repo.versions(enterprise_id, limit=limit, offset=offset))
