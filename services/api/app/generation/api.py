"""HTTP routes for pre-defined emergency-plan stages and saved draft runs."""
import json
import logging
import os
import re
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from app.exports.cleanup import strip_empty_tables
from app.exports.docx import export_plan
from app.exports.v8 import (chinese_month, normalize_heading_tags,
                            normalize_table_captions, render_bytes,
                            render_profile_for, title_without_company)
from app.generation.ai_review import (AI_REVIEW_FILENAME, AIReviewNotConfigured,
                                      AIReviewRequest, AIReviewUnavailable, run_ai_review)
from app.generation.contracts import (
    ChapterRegenerationRequest, PlanRequest, PlanInputError, RunInProgressError)
from app.generation.regenerate import ChapterRegenerationError, regenerate_run_chapter
from app.generation.service import PlanWriter
from app.generation.weknora_client import WeKnoraError
from app.storage import atomic_json
from app.standard_blocks.parser import StandardBlockError
from app.table_refs import TableReferenceError

router = APIRouter(prefix="/plans", tags=["应急预案"])
logger = logging.getLogger(__name__)


@router.get("/stages")
def stages(document_type: str = 'emergency_plan'):
    from app.document_types import get_spec
    try:
        spec = get_spec(document_type)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None
    return [{"number": s.number, "name": s.name, "board": s.board, "variable": s.variable}
            for s in spec.stages]


@router.post("/generate", status_code=201)
def generate(body: PlanRequest, request: Request):
    def run():
        return PlanWriter(request.app.state.settings).generate(body)
    try:
        if body.run_id is not None:
            with _run_lock(body.run_id):
                return run()
        return run()
    except WeKnoraError as exc:
        raise HTTPException(503, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "企业事实任务不存在") from exc
    except RunInProgressError as exc:
        raise HTTPException(409, str(exc)) from exc
    except PlanInputError as exc:
        raise HTTPException(422, str(exc)) from exc


def load_run(run_id: UUID, request: Request):
    root = request.app.state.settings.data_dir / "plans" / str(run_id)
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "预案生成记录不存在") from exc
    return root, manifest


def strip_excluded_tables(markdown: str, protected_titles=()) -> str:
    """Drop whole table blocks whose title matches REUSE_SKIP_TITLE_PATTERNS.

    The placeholder and its own caption line are removed together, and prose
    references to those table numbers are redirected to the source materials so
    the body never points at a table that is not printed.

    ``protected_titles`` exempts tables whose normalized titles are listed
    (for example fixed ``origin=msds`` chemical safety cards, which share the
    "理化性质及危险特性表" wording with the source-report tables this filter
    targets).
    """
    from app.reuse.contracts import TABLE_CAPTION_RE, TABLE_PLACEHOLDER_RE, normalize_title
    pattern = os.environ.get("REUSE_SKIP_TITLE_PATTERNS", "理化性质|危险特性").strip()
    if not pattern:
        return markdown
    protected = {normalize_title(title) for title in (protected_titles or ()) if title}
    skip = re.compile(pattern)
    lines = markdown.splitlines()
    kept: list[str] = []
    numbers: list[str] = []
    for line in lines:
        match = TABLE_PLACEHOLDER_RE.search(line)
        if (match and skip.search(match.group("title"))
                and normalize_title(match.group("title")) not in protected):
            for index in range(len(kept) - 1, -1, -1):
                if kept[index].strip():
                    caption = TABLE_CAPTION_RE.match(kept[index].strip())
                    if caption:
                        numbers.append(caption.group("number").replace(" ", ""))
                        kept.pop(index)
                    break
            continue
        kept.append(line)
    text = "\n".join(kept)
    for number in dict.fromkeys(numbers):
        text = text.replace(f"表 {number}", "相关资料").replace(f"表{number}", "相关资料")
    return text


def render_document(settings, title: str, markdown: str, *, company_name: str | None = None,
                    plan_version: str | None = None, compilation_date: str | None = None,
                    document_type: str = 'emergency_plan',
                    standard_report: dict | None = None,
                    fill: dict | None = None, expected_m: dict | None = None) -> tuple[bytes, str]:
    """Render with the template/profile declared by the document registry.

    A missing template or render failure falls back to the basic exporter so
    the draft stays downloadable; the returned renderer name records which
    path was used.
    """
    from app.document_types import get_spec
    spec = get_spec(document_type)
    template = getattr(settings, spec.template_field, None)
    if template is not None:
        if not Path(template).is_file():
            logger.warning("%s V8 样稿不存在，回退基础 Word 导出：%s", spec.label, template)
        else:
            try:
                from app.exports.cleanup import renumber_flat_tables
                prepared = strip_empty_tables(markdown)
                if spec.table_numbering == 'flat':
                    prepared = renumber_flat_tables(prepared)
                if spec.normalize_export_headings:
                    prepared = normalize_heading_tags(prepared)
                if spec.normalize_table_captions:
                    prepared = normalize_table_captions(prepared, correct_refs=True)
                render_title = (title_without_company(title, company_name)
                                if spec.title_without_company else title)
                profile = render_profile_for(spec.render_profile)
                fill_date = (compilation_date or chinese_month()) if spec.fill_compilation_date else compilation_date
                return render_bytes(
                    prepared, template, title=render_title, company_name=company_name,
                    plan_version=plan_version, compilation_date=fill_date,
                    profile=profile, standard_report=standard_report,
                    fill=fill, expected_m=expected_m), spec.render_profile
            except (StandardBlockError, TableReferenceError):
                raise
            except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
                logger.warning("%s V8 样稿渲染失败，回退基础 Word 导出：%s（%s）",
                               spec.label, template, error)
    return export_plan(title, markdown, standard_report=standard_report,
                       fill=fill, expected_m=expected_m), 'basic'


@router.get("/{run_id}")
def status(run_id: UUID, request: Request):
    return load_run(run_id, request)[1]


@router.post('/{run_id}/chapters/{chapter_index}/regenerate')
def regenerate_chapter(run_id: UUID, chapter_index: int,
                       body: ChapterRegenerationRequest, request: Request):
    """单章重写：结合本章原文、修改要求、原任务事实和章节需求重新生成。

    成功并通过既有校验后替换该章，重建 plan.md、现场处置方案绑定和质量报告；
    失败时原章节、plan.md 与 manifest 保持不变。与 AI 审核共用运行写锁。
    """
    with _run_lock(run_id):
        root, manifest = load_run(run_id, request)
        try:
            return regenerate_run_chapter(
                request.app.state.settings, run_id, chapter_index, body.instruction,
                root=root, manifest=manifest)
        except ChapterRegenerationError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc


def _demand_artifact(run_id, request, filename):
    root, _ = load_run(run_id, request)
    path = root / filename
    if not path.is_file():
        raise HTTPException(404, '本次运行无此需求产物')
    return FileResponse(path, media_type='application/json', filename=filename)


@router.get('/{run_id}/requirements')
def requirements(run_id: UUID, request: Request):
    return _demand_artifact(run_id, request, 'requirements.json')


@router.get('/{run_id}/quality-report')
def quality_report(run_id: UUID, request: Request):
    return _demand_artifact(run_id, request, 'quality-report.json')


@router.get('/{run_id}/requirement-matrix')
def requirement_matrix(run_id: UUID, request: Request):
    return _demand_artifact(run_id, request, 'requirement-matrix.json')


@router.get('/{run_id}/material-gaps')
def material_gaps(run_id: UUID, request: Request):
    return _demand_artifact(run_id, request, 'material-gaps.json')


@router.get('/{run_id}/reuse')
def reuse_report(run_id: UUID, request: Request):
    return _demand_artifact(run_id, request, 'reuse-report.json')


# 每个运行一把写锁，键在无人使用后移除，避免按 run 无限增长。
# AI 审核会读 plan.md，单章重写会改写 plan.md 与质量报告，两者必须串行。
_RUN_LOCKS: dict[str, list] = {}
_RUN_LOCKS_GUARD = threading.Lock()


@contextmanager
def _run_lock(run_id: UUID):
    """同一运行的写操作串行执行，避免并发请求重复调用模型、并发写报告。"""
    key = str(run_id)
    with _RUN_LOCKS_GUARD:
        entry = _RUN_LOCKS.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _RUN_LOCKS_GUARD:
            entry[1] -= 1
            if entry[1] <= 0:
                _RUN_LOCKS.pop(key, None)


def _existing_ai_review(path: Path, dimensions: list[str]):
    """读取已落盘且审核维度一致的报告；文件缺失、损坏或维度不同时返回 None。"""
    if not path.is_file():
        return None
    try:
        existing = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if isinstance(existing, dict) and set(existing.get('dimensions') or []) == set(dimensions):
        return existing
    return None


@router.post('/{run_id}/ai-review')
def create_ai_review(run_id: UUID, request: Request,
                     body: AIReviewRequest | None = None, force: bool = False):
    """按需审核已生成的整篇预案；只出报告，不改正文、不影响导出。

    默认按全部三个维度审核。已有同维度报告且 force=false 时直接返回旧报告，
    避免重复消耗模型调用。同一运行的审核串行执行，并发请求不会重复调用模型，
    也不会同时替换同一报告文件。
    """
    root, manifest = load_run(run_id, request)
    if manifest.get('status') == 'failed':
        raise HTTPException(409, '本次运行没有可审核的正文')
    options = body or AIReviewRequest()
    path = root / AI_REVIEW_FILENAME
    with _run_lock(run_id):
        if not force:
            existing = _existing_ai_review(path, options.dimensions)
            if existing is not None:
                return existing
        try:
            report = run_ai_review(request.app.state.settings, root, dimensions=options.dimensions)
        except AIReviewNotConfigured as exc:
            raise HTTPException(503, str(exc)) from exc
        except AIReviewUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc
        try:
            atomic_json(path, report)
        except OSError as exc:
            logger.warning('AI 审核报告写入失败：%s', exc)
            raise HTTPException(503, 'AI 审核报告写入失败，请稍后重试') from exc
    return report


@router.get('/{run_id}/ai-review')
def ai_review_report(run_id: UUID, request: Request):
    root, _manifest = load_run(run_id, request)
    path = root / AI_REVIEW_FILENAME
    if not path.is_file():
        raise HTTPException(404, '本次运行尚未执行 AI 审核；请先 POST 本地址')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(409, 'AI 审核报告损坏或不可读') from exc


@router.get("/{run_id}/markdown")
def markdown(run_id: UUID, request: Request):
    root, manifest = load_run(run_id, request)
    if manifest.get("status") == "running":
        raise HTTPException(409, "报告仍在生成中，请稍后再获取正文")
    content = (root / "plan.md").read_text(encoding="utf-8")
    task_id = manifest.get("facts_task_id")
    settings = request.app.state.settings
    from app.generation import legal_catalog as full_legal_catalog
    legal_catalog_obj = full_legal_catalog.catalog(full_legal_catalog.load(settings))
    if legal_catalog_obj is None and task_id:
        from app.generation.legal_basis import export_catalog_for
        legal_catalog_obj, _ = export_catalog_for(settings, task_id)
    if legal_catalog_obj is not None:
        content, _ = legal_catalog_obj.align(content)
    return Response(content, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="plan.md"'})


def _apply_figures(settings, root, markdown: str, content: bytes,
                   *, document_type: str = 'emergency_plan') -> bytes:
    """导出 Word 时自动补图，并按占位段落插入复用表格。

    图件：固定图件直接使用随包图片；其余缺索引先规划+渲染，再替换占位段落；
    生成阶段已出图时这里只做插入；历史运行或生成时关掉图件的运行在导出时
    补齐（受 ``FIGURES_ENABLED`` 控制）。
    表格：读 run 目录的 ``reuse-catalog.json``，只插 ``verbatim`` 条目。
    两类失败都保留原占位，不阻断导出。
    """
    from app.figures.contracts import has_figure_placeholder
    from app.figures.fixed import merge_fixed_records, prepare_fixed_figures
    from app.figures.insert import drop_unresolved_figures, verify_inserted_images
    from app.figures.service import ensure_figures, insert_index, load_index
    directory = root / 'figures'
    try:
        plan_markdown, fixed_records = prepare_fixed_figures(
            markdown, document_type, directory)
        index = load_index(directory)
        if index is None and settings.figures_enabled and has_figure_placeholder(plan_markdown):
            from app.model_config import create_figure_model
            try:
                from app.figures.planpoint.integration import prepare_base_image
                task_id = None
                manifest_path = root / 'manifest.json'
                if manifest_path.is_file():
                    manifest_data = json.loads(manifest_path.read_text(encoding='utf-8'))
                    task_id = manifest_data.get('facts_task_id')
                prepare_base_image(directory, data_dir=settings.data_dir, task_id=task_id)
            except Exception:
                pass
            model = create_figure_model()
            kind_map = {}
            try:
                from app.figures.bindings import normalize_title
                from app.reuse.service import load_run_catalog
                run_catalog = load_run_catalog(root)
                for item in (run_catalog or {}).get("items", []):
                    if item.get("item_type") == "image" and item.get("template_hint"):
                        title = normalize_title(item.get("title") or "")
                        if title:
                            kind_map[title] = item["template_hint"]
            except Exception:
                kind_map = {}
            index = ensure_figures(
                plan_markdown, directory, model=model,
                max_calls=settings.figures_max_calls, kind_map=kind_map)
        if fixed_records:
            index = merge_fixed_records(index, fixed_records)
            atomic_json(directory / 'index.json', index)
        if index is not None:
            content = insert_index(content, index, directory,
                                   width_cm=settings.figures_width_cm,
                                   max_height_cm=settings.figures_max_height_cm)
            content, unresolved = drop_unresolved_figures(content, index)
            if unresolved.get('removed'):
                atomic_json(directory / 'unresolved-figures.json', unresolved)
            # Prove the embedded media parts are byte-identical to the source.
            try:
                verification = verify_inserted_images(content, index)
                atomic_json(directory / 'verification.json', verification)
                if verification['missing']:
                    logger.warning('图件字节校验未通过：%s', verification['missing'])
            except Exception as exc:
                logger.warning('图件字节校验失败：%s', type(exc).__name__)
    except Exception as exc:
        # Word remains downloadable if optional figure artifacts are damaged.
        logger.warning('图件自动生成/插入失败，保留占位：%s', type(exc).__name__)
    if getattr(settings, 'reuse_enabled', True):
        try:
            from app.reuse.service import insert_tables, load_run_catalog
            catalog = load_run_catalog(root)
            if catalog:
                content, report = insert_tables(content, catalog)
                atomic_json(root / 'reuse-report.json', report)
        except Exception as exc:
            # Reused tables are optional; the placeholder stays readable.
            logger.warning('复用表格插入失败，保留占位：%s', type(exc).__name__)
    return content


@router.get("/{run_id}/document")
def document(run_id: UUID, request: Request, allow_partial: bool = False):
    root, manifest = load_run(run_id, request)
    if manifest.get("status") == "running":
        raise HTTPException(409, "报告仍在生成中，请稍后再导出")
    if manifest["status"] == "failed" or (manifest["status"] == "partial" and not allow_partial):
        raise HTTPException(409, "部分章节未生成；查看失败原因，或显式 allow_partial=true 导出不完整草稿")
    settings = request.app.state.settings
    stored_markdown = (root / "plan.md").read_text(encoding="utf-8")
    # 旧运行重新导出时也按当前编制依据清单对齐旧标准编号。
    legal_fixes = []
    legal_issues = ''
    task_id = manifest.get("facts_task_id")
    from app.generation import legal_catalog as full_legal_catalog
    legal_catalog_obj = full_legal_catalog.catalog(full_legal_catalog.load(settings))
    if legal_catalog_obj is None and task_id:
        from app.generation.legal_basis import export_catalog_for
        legal_catalog_obj, _ = export_catalog_for(settings, task_id)
    if legal_catalog_obj is not None:
        stored_markdown, legal_fixes = legal_catalog_obj.align(stored_markdown)
        legal_issues = legal_catalog_obj.issue(stored_markdown) or ''
        if legal_fixes or legal_issues:
            atomic_json(root / "legal-version-export-report.json",
                        {"fixes": legal_fixes, "issues": legal_issues})
    from app.reuse.service import load_run_catalog
    from app.reuse.contracts import normalize_title
    run_catalog = load_run_catalog(root)
    protected_titles = {
        normalize_title(item.get("title") or "")
        for item in (run_catalog or {}).get("items", [])
        if isinstance(item, dict) and item.get("origin") == "msds" and item.get("title")
    }
    markdown = strip_excluded_tables(stored_markdown, protected_titles=protected_titles)
    from app.exports.onsite import load_onsite_bundle, prepare_onsite_export, insert_onsite_tables, OnsiteExportError
    from app.fixed_tables import FixedTableError, insert_fixed_tables
    standard_report = {}
    try:
        render_copy, onsite = prepare_onsite_export(
            markdown, load_onsite_bundle(root / 'plan.onsite.json'),
            binding_markdown=stored_markdown)
        from app.generation.references import limit_forward_references
        render_copy = limit_forward_references(render_copy)
        render_copy = re.sub(r'(?m)^[ \t]*〔\s*〕[ \t]*\n?', '', render_copy)
        from app.exports.internal import strip_internal_sections
        render_copy = strip_internal_sections(render_copy)
        fill, expected_m = ({}, {})
        if manifest.get('document_type', 'emergency_plan') == 'risk_assessment':
            from app.standard_blocks.fill import load_run_fill
            fill, expected_m = load_run_fill(root)
        content, renderer = render_document(settings, manifest["title"], render_copy, document_type=manifest.get('document_type', 'emergency_plan'), standard_report=standard_report, fill=fill, expected_m=expected_m, **manifest.get('cover', {}))
        content, fixed_report = insert_fixed_tables(
            content, manifest.get('document_type', 'emergency_plan'))
        if fixed_report.get('inserted'):
            atomic_json(root / 'fixed-tables-report.json', fixed_report)
        content = _apply_figures(settings, root, markdown, content,
                                 document_type=manifest.get('document_type', 'emergency_plan'))
        content, onsite_report = insert_onsite_tables(content, onsite)
        if onsite: atomic_json(root / 'onsite-export-report.json', onsite_report)
        if standard_report.get('numbers') or standard_report.get('expanded'):
            atomic_json(root / 'standard-blocks-report.json', standard_report)
    except (OnsiteExportError, StandardBlockError, TableReferenceError, FixedTableError) as exc:
        raise HTTPException(409, str(exc)) from None
    from app.exports.cleanup import clean_docx
    content = clean_docx(content)
    # 目录域只能用 Word 更新；失败时标记 updateFields，让接收方打开时自动刷新。
    from app.document_types import get_spec
    if get_spec(manifest.get('document_type', 'emergency_plan')).include_toc:
        from app.exports.toc import mark_update_fields, update_toc
        updated = update_toc(content, root=root)
        content = updated if updated is not None else mark_update_fields(content)
    from app.exports.normalize import normalize_word2007
    content = normalize_word2007(content)
    _archive_export(settings, manifest, content)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": 'attachment; filename="emergency-plan.docx"',
                             "X-Word-Renderer": renderer})


def _archive_export(settings, manifest: dict, content: bytes) -> None:
    """导出 Word 时按 EXPORT_DIR 额外存档一份；未配置或写盘失败不阻断下载。"""
    export_dir = getattr(settings, "export_dir", None)
    if not export_dir:
        return
    from datetime import datetime
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(manifest.get("title") or "document")).strip(" ._")
    suffix = "_草稿" if manifest.get("status") == "partial" else ""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        export_dir.mkdir(parents=True, exist_ok=True)
        target = export_dir / f"{title or 'document'}{suffix}_{stamp}.docx"
        serial = 2
        while target.exists():
            target = export_dir / f"{title or 'document'}{suffix}_{stamp}-{serial}.docx"
            serial += 1
        temp = target.with_name(f".{target.name}.tmp")
        temp.write_bytes(content)
        os.replace(temp, target)
        logger.info("Word 已存档：%s", target)
    except OSError as exc:
        logger.warning("Word 存档失败（不影响下载）：%s", exc)


@router.get('/{run_id}/figures')
def figures(run_id: UUID, request: Request):
    root, _ = load_run(run_id, request)
    from app.figures.service import load_index
    try:
        return load_index(root / 'figures') or {'version': 1, 'figures': []}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, '图件索引损坏或不可读；Word 导出将保留占位') from exc
