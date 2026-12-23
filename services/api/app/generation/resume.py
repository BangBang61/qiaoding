"""复用 partial run 的已完成章节与准备数据，只重跑失败章节，再重组装。

准备数据（preparation/*.json）、前序章节、复用目录、图件都从原运行目录读取，
不重新调用准备/受体/外部联络。失败章节用前序章节作 prior_context 重跑，
随后重组装 plan.md / plan.onsite.json / quality-report.json / manifest.json。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from app.document_types import get_spec, kb_stage_for
from app.enterprise_facts.repository import KnowledgeRepository
from app.figures.contracts import PLACEHOLDER_RE
from app.generation.chapter3_contract import chapter_reuse_items
from app.generation.demands import stage_key
from app.generation.materials import chapter_context
from app.generation.table_carryforward import build_required_tables
from app.generation.onsite_artifacts import assemble_onsite_bundle
from app.generation.orchestrator import (GenerationOptions, assemble_stages,
                                          discover_stage_files, generate_stage)
from app.generation.quality import review_output
from app.generation.service import clean_reuse_mentions
from app.generation.stages import get_stage
from app.generation.weknora_client import WeKnoraClient, WeKnoraError
from app.reuse.contracts import find_table_placeholders, normalize_title
from app.reuse.placement import (check_placement_consistency, placement_index,
                                 strip_non_owner_placeholders)
from app.reuse.service import load_run_catalog, reserved_numbers, select_for_stage
from app.storage import atomic_json


def _completed_files(stages_dir: Path) -> list[Path]:
    return sorted(stages_dir.glob("阶段*.md"), key=lambda p: p.name)


def resume_plan(settings, run_id: str, *, client: WeKnoraClient | None = None) -> dict:
    root = settings.data_dir / "plans" / run_id
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    stages_dir = root / "stages"

    failed = [e for e in manifest.get("stages", []) if e.get("status") == "failed"]
    if not failed:
        return manifest

    pack = (None if (root / 'frozen-facts.json').is_file() else
            KnowledgeRepository(settings.data_dir).writing_pack(str(request["facts_task_id"])))
    from app.generation.snapshots import load_run_pack
    pack = load_run_pack(root, pack)
    linked_risk_conclusion = None
    if request.get('risk_assessment_run_id'):
        from app.generation.risk_report_link import (
            RiskAssessmentLinkError, load_linked_conclusion)
        try:
            linked_risk_conclusion = load_linked_conclusion(
                settings.data_dir, request['risk_assessment_run_id'], root=root)
        except RiskAssessmentLinkError as exc:
            raise ValueError(f'无法读取关联的风险评估结论：{exc}') from exc
    document_type = request.get('document_type', 'emergency_plan')
    if not settings.weknora_api_key.strip() or not settings.agent_id_for_document(document_type):
        raise WeKnoraError('Missing WEKNORA_API_KEY or document agent configuration: WEKNORA_RISK_ASSESSMENT_AGENT_ID / WEKNORA_AGENT_ID')
    company_name = pack.get("enterprise_name") or request.get("company_name")
    title = request["title"]
    client = client or WeKnoraClient(settings.weknora_base_url, settings.weknora_api_key,
                                     timeout=settings.weknora_timeout)
    from app.generation import legal_catalog as full_legal_catalog
    catalog_data = full_legal_catalog.ensure(settings, client)
    full_catalog = full_legal_catalog.catalog(catalog_data)
    catalog_items = full_legal_catalog.items(catalog_data)
    reuse_catalog = load_run_catalog(root)

    prior_files = _completed_files(stages_dir)
    stage_texts: dict[int, str] = {}
    for path in prior_files:
        match = re.match(r"阶段(\d+)_", path.name)
        if match:
            stage_texts[int(match.group(1))] = path.read_text(encoding="utf-8")
    prior_context = chapter_context(
        "\n".join(stage_texts[int(match.group(1))]
                  for path in prior_files
                  if (match := re.match(r"阶段(\d+)_", path.name))),
        budget=settings.fact_prior_char_budget)
    used_titles: set[str] = set()
    for p in prior_files:
        t = p.read_text(encoding="utf-8")
        used_titles.update(normalize_title(x.title) for x in find_table_placeholders(t))
        used_titles.update(normalize_title(m.group("title")) for m in PLACEHOLDER_RE.finditer(t))

    for entry in failed:
        number = entry["number"]
        direction = entry.get("direction") or ""
        stage = get_stage(number, document_type)
        key = stage_key(stage, direction)
        chapter = json.loads((root / "preparation" / f"{key}.json").read_text(encoding="utf-8"))
        spec = get_spec(document_type)
        if number == spec.frozen_basis_stage:
            chapter = {**chapter, 'frozen_basis': json.loads(
                (root / 'frozen-facts.json').read_text(encoding='utf-8'))}

        kb_stage = kb_stage_for(document_type, number)
        options = GenerationOptions(
            agent_id=settings.agent_id_for_document(document_type),
            knowledge_base_ids=list(settings.knowledge_base_ids_for_stage(kb_stage)),
            legal_knowledge_base_ids=list(settings.knowledge_base_groups_for_stage(kb_stage)[1]),
            report_title=title,
            company_name=company_name,
            facts="",
            risk_assessment_conclusion=linked_risk_conclusion,
            figures_enabled=settings.figures_enabled,
            chapter3_query_char_budget=settings.chapter3_query_char_budget,
        )
        from app.generation.legal_basis import (
            context_from_pack, reference_for, section_for, text_for)
        enterprise_context = context_from_pack(pack)
        options.legal_basis_section = section_for(document_type, number)
        options.legal_basis_text = (text_for(settings, request.get('facts_task_id'), document_type,
                                             number, pack)
                                    if options.legal_basis_section else '')
        if full_catalog is not None:
            options.legal_catalog = full_catalog
            options.legal_reference = (
                '' if options.legal_basis_section else
                full_legal_catalog.reference_text(
                    catalog_items, enterprise_context.get('province', '')))
        else:
            legal_reference, fallback_catalog = reference_for(
                settings, request.get('facts_task_id'),
                enterprise_context=enterprise_context)
            options.legal_reference = (
                '' if options.legal_basis_section else legal_reference)
            options.legal_catalog = fallback_catalog
        options.enterprise_province = enterprise_context.get('province', '')
        if reuse_catalog:
            options.reuse_index = placement_index(
                reuse_catalog, min_confidence=settings.reuse_min_confidence)
            options.reuse_items = select_for_stage(
                reuse_catalog, number, min_confidence=settings.reuse_min_confidence)
            options.reuse_reserved = reserved_numbers(reuse_catalog, number)
        if spec.reuse_chapter_reuse_items:
            options.reuse_items = chapter_reuse_items(number, options.reuse_items)
        options.used_reuse_titles = sorted(used_titles)

        fact_view = json.loads(chapter["fact_view"]["text"])
        options.fact_view = fact_view
        options.presence_index = fact_view.get("presence_index", {})
        options.facts = "\n【冻结企业事实】\n" + chapter["fact_view"]["text"]
        options.prior_context = prior_context
        options.required_tables = build_required_tables(document_type, number, stage_texts)

        from app.generation.telemetry import append_event, iso_time, write_usage_summary
        stage_started = time.time()
        append_event(root, {
            'event': 'stage_start', 'stage': number, 'direction': direction,
            'name': stage.name, 'action': 'resume',
            'started_at': iso_time(stage_started), 'started_epoch': round(stage_started, 3),
        })
        try:
            result = generate_stage(client, stage, options, output_dir=stages_dir,
                                    variables={"专项方向": direction} if direction else {},
                                    prepared=chapter)
        except Exception as exc:
            stage_finished = time.time()
            append_event(root, {
                'event': 'stage_finish', 'stage': number, 'direction': direction,
                'name': stage.name, 'action': 'resume', 'status': 'failed',
                'started_at': iso_time(stage_started),
                'finished_at': iso_time(stage_finished),
                'duration_s': round(stage_finished - stage_started, 3), 'error': str(exc),
            })
            raise
        stage_finished = time.time()
        append_event(root, {
            'event': 'stage_finish', 'stage': number, 'direction': direction,
            'name': stage.name, 'action': 'resume',
            'status': 'draft' if not getattr(result, 'saved_with_issues', None) else 'discarded',
            'started_at': iso_time(stage_started), 'finished_at': iso_time(stage_finished),
            'duration_s': round(stage_finished - stage_started, 3),
            'usage': getattr(result, 'usage', None),
            'usage_calls': getattr(result, 'usage_calls', 0),
            'model_id': getattr(result, 'model_id', None),
            'agent_duration_ms': getattr(result, 'agent_duration_ms', None),
            'session_id': getattr(result, 'session_id', None),
            'file': getattr(getattr(result, 'path', None), 'name', None),
        })
        write_usage_summary(root, str(run_id), document_type,
                            title=manifest.get('title') or title)
        entry.update(status="draft", file=result.path.name,
                     readiness=chapter.get("readiness", "draft_with_gaps"),
                     frozen_version=chapter.get("frozen_version"))
        stage_texts[number] = result.text
        if result.onsite_path:
            entry["onsite_file"] = str(result.onsite_path.relative_to(root)).replace("\\", "/")
        entry.pop("error", None)

    files = discover_stage_files(stages_dir)
    text = clean_reuse_mentions(assemble_stages(files))
    legal_fixes = []
    legal_catalog_issues = ''
    legal_catalog_obj = full_catalog
    if legal_catalog_obj is None and request.get('facts_task_id'):
        from app.generation.legal_basis import catalog_for, context_from_pack
        legal_catalog_obj, _ = catalog_for(
            settings, request.get('facts_task_id'),
            enterprise_context=context_from_pack(pack))
    if legal_catalog_obj is not None:
        text, legal_fixes = legal_catalog_obj.align(text)
        legal_catalog_issues = legal_catalog_obj.issue(text) or ''
        if legal_fixes:
            atomic_json(root / 'legal-version-report.json', {'fixes': legal_fixes})
    if reuse_catalog:
        text, stripped = strip_non_owner_placeholders(text, reuse_catalog)
        placement_report = check_placement_consistency(
            text, reuse_catalog, min_confidence=settings.reuse_min_confidence)
        placement_report["stripped_placeholders"] = stripped
        atomic_json(root / "reuse-placement-report.json", placement_report)

    prep_summary = json.loads((root / "preparation-summary.json").read_text(encoding="utf-8"))
    if prep_summary.get("readiness") != "ready":
        text = ("企业事实存在待补、冲突或覆盖限制；本稿须人工核实，详见需求报告及材料缺项清单。〔正文〕\n\n"
                + text)
    (root / "plan.md").write_text(text, encoding="utf-8")
    (root / "plan-original.md").write_text(text, encoding="utf-8")
    onsite_bundle = assemble_onsite_bundle(files, text)
    if onsite_bundle is not None:
        atomic_json(root / "plan.onsite.json", onsite_bundle)

    figures = {"figures": manifest.get("figures", []),
               "source_coverage": manifest.get("source_figure_coverage")}
    report = review_output(text, company_name=company_name, figures=figures,
                           calculations=(pack or {}).get("calculations", {}))
    report.update(task_id=request["facts_task_id"], generation_mode=request.get("generation_mode", "task"))
    if legal_fixes:
        report['legal_version_fixes'] = legal_fixes
    if legal_catalog_issues:
        report['legal_catalog_issues'] = legal_catalog_issues
    atomic_json(root / "quality-report.json", report)

    still_failed = [e for e in manifest.get("stages", []) if e.get("status") == "failed"]
    manifest["status"] = "failed" if not files else ("partial" if still_failed else "draft")
    manifest["can_finalize"] = False
    if onsite_bundle is not None:
        manifest["onsite_bundle"] = "plan.onsite.json"
    warnings = set(manifest.get("quality_warnings", []))
    warnings.update(item["code"] for item in report.get("issues", []))
    if legal_catalog_issues:
        warnings.add('legal_catalog_unresolved')
    manifest["quality_warnings"] = sorted(warnings)
    manifest["needs_material_review"] = bool(warnings)
    atomic_json(root / "manifest.json", manifest)
    return manifest
