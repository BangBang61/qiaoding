"""Application workflow: evidence pack -> WeKnora stages -> saved draft."""
import json
import logging
import re
import time
from uuid import uuid4
from app.storage import atomic_json
from app.config import Settings
from app.enterprise_facts.repository import KnowledgeRepository
from app.figures.contracts import PLACEHOLDER_RE
from app.generation.contracts import PlanRequest, PlanInputError, RunInProgressError
from app.generation.materials import chapter_context, generation_pack
from app.generation.presence_checks import check_missing_claims
from app.generation.orchestrator import GenerationOptions, assemble_stages, generate_stage
from app.generation.telemetry import (
    STAGE_TIMES_FILENAME, USAGE_SUMMARY_FILENAME,
    append_event, iso_time, write_usage_summary)
from app.document_types import get_spec, kb_stage_for
from app.generation.stages import get_stage
from app.generation.table_carryforward import build_required_tables
from app.generation.weknora_client import WeKnoraClient, WeKnoraError
from app.generation.figure_workflow import generate_run_figures, attach_task_sources
from app.generation.quality import review_output

logger = logging.getLogger(__name__)

_REUSE_MENTION = re.compile(r"(?:见|参见|详见|如)(?:本章|全章|下章|本章节|第\s*\d+(?:\.\d+)*\s*节)?\s*复用表")
# The writer occasionally copies its own retrieval bookkeeping into the body.
_MECHANISM = re.compile(
    r"(?:本章|全篇|本文)?未采用知识库内容[，。；]?"
    r"|参考(?:图片|资料|文献)?未采用[，。；]?")
# Renderer only knows 板块/章/专项/节/小节/处置方案 levels.
_HEADING_TAGS = {"一级标题": "章标题", "二级标题": "节标题", "三级标题": "小节标题",
                 "四级标题": "小节标题", "五级标题": "小节标题", "六级标题": "小节标题"}


def place_generated_contact_item(item: dict, spec) -> None:
    """Pin the generated contact table to the document type's contact stage.

    ``resolve_table_placements`` resolves owners against the emergency-plan
    requirement catalog, so a report type with a narrower ``owner_stages``
    (e.g. resource_survey stage 5) would otherwise miss its own contact table.
    """
    owner_stage = spec.contact_roster_stages[0]
    item['candidate_stages'] = list(spec.contact_roster_stages)
    item['required_in'] = list(spec.contact_roster_stages)
    if item.get('primary_stage') != owner_stage:
        for key in ('primary_section', 'preferred_number',
                    'requirement_adjustment', 'adjusted_from_number'):
            item[key] = None
        item['primary_stage'] = owner_stage
        item['placement_source'] = 'contact_rule'
        item['placement_reason'] = f'联络表归属由文档类型登记为第{owner_stage}章'
    if item.get('placement_status') != 'resolved':
        item['placement_status'] = 'resolved'


def clean_reuse_mentions(text: str) -> str:
    """Remove wording that exposes the reuse mechanism to readers.

    The writer is told to leave table placeholders, but it sometimes narrates
    them ("见本章复用表"). Placeholders themselves are protected, and every
    mention becomes a plain table reference.
    """
    placeholders: list[str] = []

    def keep(match):
        placeholders.append(match.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    protected = re.sub(r"【[^】]*】", keep, text)
    protected = _REUSE_MENTION.sub("见下表", protected)
    protected = _MECHANISM.sub("", protected)
    # 去掉机制说明后可能留下空的〔〕。
    protected = re.sub(r'〔\s*〕', '', protected)
    for alias, canonical in _HEADING_TAGS.items():
        protected = protected.replace(f"〔{alias}〕", f"〔{canonical}〕")
    protected = protected.replace("复用表", "表")
    return re.sub(r"\x00(\d+)\x00", lambda m: placeholders[int(m.group(1))], protected)


class PlanWriter:
    def __init__(self, settings: Settings, *, extraction_model_factory=None):
        self.settings = settings
        self.extraction_model_factory = extraction_model_factory

    def generate(self, request: PlanRequest) -> dict:
        if not self.settings.weknora_api_key.strip() or not self.settings.agent_id_for_document(request.document_type):
            agent_env = get_spec(request.document_type).agent_env
            raise WeKnoraError(f"请配置 WEKNORA_API_KEY 和 {agent_env}")
        spec = get_spec(request.document_type)
        facts = request.facts
        pack = None
        if request.facts_task_id is not None and not request.facts_snapshot_run_id:
            pack = KnowledgeRepository(self.settings.data_dir).writing_pack(str(request.facts_task_id))
        if request.facts_snapshot_run_id:
            from app.generation.snapshots import load_fact_snapshot
            pack = load_fact_snapshot(self.settings.data_dir, request.facts_snapshot_run_id, str(request.facts_task_id))
            request = request.model_copy(update={'supplement_facts': False,
                'supplement_external_contacts': False, 'supplement_external_receptors': False,
                'supplement_historical_cases': False})
        if pack is not None:
            pack = {**pack, 'document_type': request.document_type}
        if (pack and request.company_name and pack.get('enterprise_name')
                and request.company_name != pack['enterprise_name']):
            raise PlanInputError('company_name_task_mismatch: 封面企业名称必须与所选企业任务一致')
        linked_risk_conclusion = None
        if request.risk_assessment_run_id is not None:
            from app.generation.risk_report_link import (
                RiskAssessmentLinkError, load_risk_assessment_conclusion)
            try:
                linked_risk_conclusion = load_risk_assessment_conclusion(
                    self.settings.data_dir, request.risk_assessment_run_id)
            except RiskAssessmentLinkError as exc:
                raise PlanInputError(str(exc)) from exc
        client = WeKnoraClient(self.settings.weknora_base_url, self.settings.weknora_api_key,
                               timeout=self.settings.weknora_timeout)
        run_id = str(request.run_id) if request.run_id else str(uuid4())
        root = self.settings.data_dir / "plans" / run_id
        root.mkdir(parents=True, exist_ok=True)
        manifest_path = root / "manifest.json"
        if manifest_path.is_file():
            prior = json.loads(manifest_path.read_text(encoding="utf-8"))
            if prior.get("status") in ("draft", "partial", "failed"):
                return prior
            raise RunInProgressError("该报告正在生成中，请勿重复提交；稍后查询 /plans/{run_id} 状态")
        # 先落一条 running 状态的 manifest，让 GET /plans/{run_id} 在生成期间可用。
        atomic_json(manifest_path, {"run_id": run_id, "title": request.title,
                                    "document_type": request.document_type,
                                    "status": "running", "status_url": f"/plans/{run_id}"})
        atomic_json(root / "request.json", request.model_dump(mode="json"))
        if linked_risk_conclusion is not None:
            from app.generation.risk_report_link import RISK_CONCLUSION_ARTIFACT
            atomic_json(root / RISK_CONCLUSION_ARTIFACT, linked_risk_conclusion)
        run_started = time.time()
        planned_stage_count = sum(
            len(request.directions) if number == 12 else 1 for number in request.stages)
        append_event(root, {
            'event': 'run_start', 'run_id': run_id,
            'document_type': request.document_type, 'title': request.title,
            'company_name': request.company_name, 'planned_stages': planned_stage_count,
            'started_at': iso_time(run_started), 'started_epoch': round(run_started, 3),
        })
        write_usage_summary(root, run_id, request.document_type, title=request.title)
        if request.facts_snapshot_run_id:
            from app.generation.snapshots import copy_snapshot_artifacts
            copied = copy_snapshot_artifacts(self.settings.data_dir, request.facts_snapshot_run_id, root)
            if copied:
                logger.info('复用快照产物：%s', '、'.join(copied))
            # 旧快照的 frozen overlay 可能没有 contact_roster；用复制来的联络
            # 产物恢复，避免风险评估复用预案时丢失同一份联络表数据。
            overlay = (pack or {}).get('snapshot_overlay')
            if isinstance(overlay, dict) and not overlay.get('contact_roster'):
                from app.generation.contact_table import roster_from_artifacts
                roster = roster_from_artifacts(root)
                if roster:
                    overlay['contact_roster'] = roster
        if pack is not None:
            try:
                from app.company_location import ensure_artifact
                ensure_artifact(pack, root)
            except Exception:  # noqa: BLE001 - optional enrichment
                pass
        reuse_catalog = None
        if pack is not None and getattr(self.settings, "reuse_enabled", True):
            from app.reuse.service import load_task_catalog, save_run_catalog
            from app.reuse.placement import resolve_risk_placements, resolve_table_placements
            from app.generation.receptor_table import build_receptor_item, has_reusable_receptor
            reuse_catalog = load_task_catalog(self.settings.data_dir, str(request.facts_task_id))
            # 企业基本情况表：按统一行模板生成一次并冻结，两份报告逐字复用。
            try:
                from app.generation.shared_basic_info import (
                    build as build_basic_info, item_for as basic_info_item,
                    load as load_basic_info)
                if pack is not None and load_basic_info(
                        self.settings, str(request.facts_task_id), pack=pack) is None:
                    from app.model_config import create_extraction_model
                    shared_model = None
                    try:
                        shared_model = ((self.extraction_model_factory or create_extraction_model)())
                    except Exception:
                        shared_model = None
                    build_basic_info(
                        self.settings, str(request.facts_task_id), pack, shared_model)
                basic_item = basic_info_item(
                    self.settings, str(request.facts_task_id), pack=pack,
                    document_type=request.document_type)
            except Exception as exc:  # noqa: BLE001 - optional enrichment
                logger.warning('Shared basic-info table skipped (%s)', type(exc).__name__)
                basic_item = None
            if basic_item:
                reuse_catalog = reuse_catalog or {"version": 1, "items": []}
                items = reuse_catalog.setdefault("items", [])
                has_basic = any(
                    isinstance(item, dict) and item.get("item_type") == "table"
                    and item.get("decision") in {"verbatim", "partial"}
                    and "企业基本情况" in str(item.get("title") or "")
                    for item in items)
                if not has_basic:
                    items.append(basic_item)
            if spec.reuse_import_msds:
                # MSDS：固定化学品安全卡目录，只对 facts.risk_substances 精确匹配；
                # 机油/废机油共用一张，已有 verbatim 表时保留现有表。
                try:
                    from app.reuse.msds_import import import_msds_tables
                    reuse_catalog, _msds_report = import_msds_tables(
                        reuse_catalog, self.settings.data_dir, str(request.facts_task_id),
                        root=root, logger=logger)
                except Exception as exc:  # noqa: BLE001 - optional enrichment
                    logger.warning('MSDS import skipped (%s)', type(exc).__name__)
            # 受体表：两种报告共用同一张程序生成的 5km 表；已有 verbatim 表则跳过。
            # 提取完成后台预生成在任务目录的受体表优先复用；没有预生成或失败时
            # 回退到同步生成（同一任务的丰图结果走快照缓存，不会重复消耗额度）。
            if getattr(request, "supplement_external_receptors", False) and not has_reusable_receptor(
                    reuse_catalog, self.settings.reuse_min_confidence):
                receptor_item = None
                try:
                    from app.enterprise_facts.receptor_prebuild import (
                        load_prebuilt_item, task_dir_for, wait_for_prebuild)
                    task_dir = task_dir_for(self.settings, str(request.facts_task_id))
                    wait_for_prebuild(str(request.facts_task_id))
                    prebuilt = load_prebuilt_item(task_dir)
                    if prebuilt is not None:
                        receptor_item = prebuilt
                        # 兼容原有 run 目录产物约定（图件/快照/排查用）
                        try:
                            from pathlib import Path
                            import shutil
                            atomic_json(root / "receptor-generated-item.json", prebuilt)
                            location = Path(root) / "company-location.json"
                            source_location = task_dir / "company-location.json"
                            if source_location.is_file() and not location.is_file():
                                shutil.copyfile(source_location, location)
                        except Exception:  # noqa: BLE001 - optional copy
                            pass
                except Exception:  # noqa: BLE001 - fall back to synchronous build
                    prebuilt = None
                if receptor_item is None:
                    try:
                        receptor_item = build_receptor_item(
                            pack, self.settings, str(request.facts_task_id), root)
                    except Exception:
                        receptor_item = None
                if receptor_item:
                    reuse_catalog = reuse_catalog or {"version": 1, "items": []}
                    reuse_catalog.setdefault("items", []).append(receptor_item)
            if reuse_catalog:
                if spec.reuse_placement == 'risk':
                    # 风险评估：可复用源表统一归入第三章，不做预案的按章语义匹配。
                    resolve_risk_placements(reuse_catalog)
                else:
                    # Resolve one owning chapter/section per table before any chapter
                    # is written. Requirements win; the model chooses the rest.
                    placement_model = None
                    if getattr(self.settings, "reuse_placement_ai", True):
                        try:
                            from app.model_config import create_extraction_model
                            placement_model = ((self.extraction_model_factory or create_extraction_model)())
                        except Exception:
                            placement_model = None
                    try:
                        resolve_table_placements(
                            reuse_catalog, model=placement_model,
                            log_path=root / "reuse-placement-calls.jsonl")
                    except Exception:
                        # Placement is an optimisation; deterministic selection still runs.
                        pass
                # Freeze the catalog with the run so export stays reproducible.
                save_run_catalog(root, reuse_catalog)
        kind_map = {}
        if reuse_catalog and spec.reuse_image_kind_map:
            from app.figures.bindings import normalize_title
            for item in reuse_catalog.get("items", []):
                if item.get("item_type") == "image" and item.get("template_hint"):
                    title = normalize_title(item.get("title") or "")
                    if title:
                        kind_map[title] = item["template_hint"]
        prepared = None
        if request.demand_driven:
            from app.enterprise_facts.source_catalog import load_source_catalog
            from app.generation.preparation import prepare_plan
            from app.generation.demand_reports import write_demand_reports
            from app.model_config import create_extraction_model
            model = None
            try:
                model = (self.extraction_model_factory or create_extraction_model)()
            except Exception:
                # Preparation records dynamic/supplement unavailability explicitly.
                # Provider errors may contain secrets, so do not archive their text.
                pass
            try:
                sources = load_source_catalog(self.settings.data_dir, str(request.facts_task_id),
                                              cache_dir=root / 'source-cache')
                prepared = prepare_plan(request, pack=pack, source_catalog=sources, client=client,
                                        model=model, settings=self.settings, root=root)
                prepared['artifacts'].update(write_demand_reports(prepared, root))
            except Exception as exc:
                # A broken core artifact is a blocked run, never an implicit
                # fallback to unverified writing. Keep prior partial artifacts
                # for diagnosis and do not claim a completed demand matrix.
                from app.generation.demands import stage_key
                failure = {'code': 'demand_preparation_failed', 'error_type': type(exc).__name__,
                           'readiness': 'blocked', 'preparation_complete': False}
                atomic_json(root / 'preparation-failure.json', failure)
                stage_failures = {}
                for number in request.stages:
                    for direction in request.directions if number == 12 else ['']:
                        key = stage_key(get_stage(number, request.document_type), direction)
                        stage_failures[key] = {'readiness': 'blocked',
                            'issues': [{'code': 'demand_preparation_failed'}]}
                prepared = {'stages': stage_failures,
                    'frozen_version': prepared.get('frozen_version') if prepared else None,
                    'summary': {'readiness': 'blocked', 'can_finalize': False,
                                'preparation_complete': False, 'reason': 'demand_preparation_failed'},
                    'artifacts': {**(prepared.get('artifacts', {}) if prepared else {}),
                                  'preparation_failure': 'preparation-failure.json'}}
        # 联络表与受体表同一复用口径：任务资料中的清单冻结成一张 generated
        # 复用表；预案 8.1 与风险评估 3.7 只输出占位，导出时插入同一张表。
        # 上传资料已有 verbatim 联络表时 add_generated_contact_table 返回 False。
        if (pack is not None and getattr(self.settings, "reuse_enabled", True)
                and spec.contact_roster_stages and prepared is not None
                and isinstance(prepared.get('overlay'), dict)):
            from app.generation.contact_table import ITEM_ID, add_generated_contact_table
            created = reuse_catalog if reuse_catalog is not None else {"version": 1, "items": []}
            if add_generated_contact_table(
                    created, prepared['overlay'], spec.contact_roster_stages,
                    min_confidence=getattr(self.settings, "reuse_min_confidence", "medium"),
                    output_dir=root):
                item = next(existing for existing in created['items']
                            if existing.get('item_id') == ITEM_ID)
                try:
                    if spec.reuse_placement == 'risk':
                        from app.reuse.placement import resolve_risk_placements
                        resolve_risk_placements(created)
                    else:
                        # 只解析新加的联络表，避免重跑整个目录的归属并覆盖既有模型结果。
                        from app.reuse.placement import resolve_table_placements
                        probe = {'items': [item]}
                        resolve_table_placements(probe, model=None, allow_model=False)
                        for key in ('primary_stage', 'primary_section', 'preferred_number',
                                    'placement_source', 'placement_reason',
                                    'requirement_adjustment', 'placement_status'):
                            if key in probe['items'][0]:
                                item[key] = probe['items'][0][key]
                except Exception as exc:  # noqa: BLE001 - optional enrichment
                    logger.warning('Contact table placement skipped (%s)', type(exc).__name__)
                # 联络表主位置由文档类型登记的 contact_roster_stages 决定：
                # resolve_table_placements 按预案需求目录解析，会把其他报告类型的
                # 联络表归到预案章节，导致 owner_stages 收窄的报告选不到该表。
                place_generated_contact_item(item, spec)
                from app.reuse.service import save_run_catalog
                save_run_catalog(root, created)
                reuse_catalog = created
        company_name = (pack or {}).get('enterprise_name') or request.company_name
        options = GenerationOptions(agent_id=self.settings.agent_id_for_document(request.document_type),
                                    chapter3_query_char_budget=self.settings.chapter3_query_char_budget,
                                    knowledge_base_ids=list(self.settings.weknora_knowledge_base_ids),
                                    report_title=request.title, company_name=company_name, facts=facts,
                                    require_standard_blocks=(request.document_type == 'risk_assessment'),
                                    risk_assessment_conclusion=linked_risk_conclusion,
                                    figures_enabled=self.settings.figures_enabled or request.generation_mode == 'task')
        if reuse_catalog and spec.reuse_index_enabled:
            from app.reuse.placement import placement_index
            options.reuse_index = placement_index(
                reuse_catalog,
                min_confidence=getattr(self.settings, "reuse_min_confidence", "medium"))
        entries, files = [], []
        quality_warnings = list((pack or {}).get('coverage_summary', {}).get('warnings', []))
        if request.generation_mode == 'legacy':
            quality_warnings.append('legacy_generation_not_official_pipeline')
        if pack is None:
            quality_warnings.append('presence_index_unavailable')
        elif not pack.get('coverage_summary', {}).get('reliable_for_absence', False):
            quality_warnings.append('material_coverage_requires_review')
        if pack and any(a.get('field', {}).get('status') != 'missing' for a in pack.get('review_required_facts', [])):
            quality_warnings.append('pending_fact_review')
        # 编制依据只生成一次：哪个报告消费、由谁生产，全部由共用产物策略决定，
        # service 不再判断文档类型。谁先跑都能复用同一份任务级产物。
        legal_basis_text = ''
        capture_legal_basis = False
        legal_basis_context = {}
        basis_policy = spec.artifacts.legal_basis
        basic_policy = spec.artifacts.basic_info
        if (basis_policy is not None and basis_policy.stage in request.stages
                and request.facts_task_id is not None and pack is not None):
            from app.generation.legal_basis import prepare_shared
            (legal_basis_text, legal_basis_context, capture_legal_basis,
             basis_build_failed) = prepare_shared(
                self.settings, request.facts_task_id, client, pack, basis_policy)
            if basis_build_failed:
                quality_warnings.append('legal_basis_shared_unavailable')
        # 正文白名单以 WeKnora 法规库全量目录为准；编制依据清单只是展示子集。
        from app.generation import legal_catalog
        catalog_data = legal_catalog.ensure(self.settings, client)
        full_catalog = legal_catalog.catalog(catalog_data)
        catalog_items = legal_catalog.items(catalog_data)
        contexts = []
        stage_texts: dict[int, str] = {}
        figure_contexts = {}
        used_reuse_titles: set[str] = set()
        salvaged: list[dict] = []
        for number in request.stages:
            stage = get_stage(number, request.document_type)
            options.required_tables = build_required_tables(
                request.document_type, number, stage_texts)
            # 第一章同时使用案例库和法律法规标准库；其余章节沿用全局知识库。
            kb_stage = kb_stage_for(request.document_type, number)
            _, legal_kb_ids = self.settings.knowledge_base_groups_for_stage(kb_stage)
            options.knowledge_base_ids = list(
                self.settings.knowledge_base_ids_for_stage(kb_stage))
            options.legal_knowledge_base_ids = list(legal_kb_ids)
            from app.generation.legal_basis import reference_for, section_for
            options.legal_basis_section = section_for(request.document_type, number)
            options.legal_basis_text = legal_basis_text if options.legal_basis_section else ''
            if full_catalog is not None:
                # 全量法规库目录：正文可引用库内任意现行条目，不要求进入 1.2 清单。
                options.legal_catalog = full_catalog
                options.legal_reference = (
                    '' if options.legal_basis_section else
                    legal_catalog.reference_text(
                        catalog_items, legal_basis_context.get('province', '')))
            else:
                # 回退：法规库目录不可用时沿用共用编制依据清单。
                legal_reference, fallback_catalog = reference_for(
                    self.settings,
                    str(request.facts_task_id) if request.facts_task_id else None,
                    enterprise_context=legal_basis_context)
                options.legal_reference = (
                    '' if options.legal_basis_section else legal_reference)
                options.legal_catalog = fallback_catalog
            options.enterprise_province = legal_basis_context.get('province', '')
            options.facts = facts
            options.historical_cases_text = ''
            if prepared is not None:
                case_result = (prepared.get('historical_cases') or {}).get(number)
                if case_result:
                    from app.generation.historical_cases import render_prompt_block
                    options.historical_cases_text = render_prompt_block(case_result)
            if reuse_catalog:
                from app.reuse.service import reserved_numbers, select_for_stage
                options.reuse_items = select_for_stage(
                    reuse_catalog, number,
                    min_confidence=getattr(self.settings, "reuse_min_confidence", "medium"),
                    document_type=request.document_type)
                options.reuse_reserved = reserved_numbers(
                    reuse_catalog, number,
                    specs=[] if spec.reuse_reserved_specs_empty else None)
            else:
                options.reuse_items = []
                options.reuse_reserved = {}
            from app.generation.chapter3_contract import chapter_reuse_items
            if spec.reuse_chapter_reuse_items:
                options.reuse_items = chapter_reuse_items(number, options.reuse_items)
            options.used_reuse_titles = list(used_reuse_titles)
            pack_error = None
            if pack is not None and prepared is None:
                try:
                    if any(d.get('parse_status') == 'failed' for d in pack.get('coverage_summary', {}).get('documents', [])):
                        raise ValueError('material_parse_failed')
                    options.fact_view = generation_pack(pack, number,
                        shared_budget=self.settings.fact_shared_char_budget,
                        detail_budget=self.settings.fact_detail_char_budget)
                    options.presence_index = options.fact_view['presence_index']
                    options.facts += "\n【指定任务版本的企业编写依据】\n" + json.dumps(
                        options.fact_view, ensure_ascii=False, separators=(',', ':'))
                    if not options.fact_view['shared_facts'] and not options.fact_view['review_required_facts']:
                        pack_error = 'no_valid_enterprise_basis'
                except ValueError as exc:
                    pack_error = str(exc)
                    atomic_json(root / 'materials' / f'stage-{number:02d}-blocked.json', {
                        'task_id': pack['task_id'], 'schema_version': pack.get('schema_version'),
                        'rules_version': pack.get('rules_version'), 'error': pack_error,
                        'budgets': {'shared': self.settings.fact_shared_char_budget,
                                    'details': self.settings.fact_detail_char_budget}})
                    quality_warnings.append(pack_error)
            for direction in request.directions if number == 12 else [""]:
                entry = {"number": number, "direction": direction, "name": stage.name}
                stage_started = time.time()
                stage_result = None
                append_event(root, {
                    'event': 'stage_start', 'stage': number, 'direction': direction,
                    'name': stage.name, 'started_at': iso_time(stage_started),
                    'started_epoch': round(stage_started, 3),
                })
                try:
                    chapter = None
                    if prepared is not None:
                        from app.generation.demands import stage_key
                        chapter = prepared['stages'][stage_key(stage, direction)]
                        if number == get_spec(request.document_type).frozen_basis_stage:
                            chapter = {**chapter, 'frozen_basis': json.loads(
                                (root / 'frozen-facts.json').read_text(encoding='utf-8'))}
                        if chapter['readiness'] == 'blocked':
                            raise ValueError('demand_preparation_blocked:' + ','.join(i['code'] for i in chapter['issues']))
                        options.fact_view = json.loads(chapter['fact_view']['text'])
                        options.presence_index = options.fact_view.get('presence_index', {})
                        options.facts = '\n【冻结企业事实】\n' + chapter['fact_view']['text']
                        entry.update(readiness=chapter['readiness'], frozen_version=chapter['frozen_version'])
                    if pack_error:
                        raise ValueError(pack_error)
                    kwargs = {'prepared': chapter} if chapter is not None else {}
                    result = generate_stage(client, stage, options, output_dir=root / "stages",
                                            variables={"专项方向": direction} if direction else {}, **kwargs)
                    stage_result = result
                    if (capture_legal_basis and basis_policy is not None
                            and number == basis_policy.stage
                            and result.saved_with_issues is None):
                        from app.generation.legal_basis import (
                            capture_from_chapter, section_text)
                        stored, replaced = capture_from_chapter(
                            self.settings, str(request.facts_task_id), result.text,
                            enterprise_context=legal_basis_context,
                            section=basis_policy.section)
                        if stored:
                            # 本次运行也改用清洗后的共用文本，保证与其他运行逐字一致。
                            if replaced != result.text:
                                result.path.write_text(replaced + '\n', encoding='utf-8')
                                result.text = replaced
                            legal_basis_text = section_text(stored, basis_policy.section)
                        else:
                            quality_warnings.append('legal_basis_shared_unavailable')
                    if (pack is not None and basic_policy is not None
                            and number == basic_policy.produce_after_stage):
                        # 第一份报告写出的基本情况表冻结为任务级共用表，供另一份复用。
                        # 整章可能因引用校验带瑕疵，但表格本身完整即可冻结；解析器会
                        # 校验“企业名称/单位名称 + 法定代表人/成立日期”等真实行标签。
                        try:
                            from app.generation.shared_basic_info import capture as capture_basic_info
                            capture_basic_info(
                                self.settings, str(request.facts_task_id), result.text,
                                pack=pack, document_type=request.document_type)
                        except Exception as exc:  # noqa: BLE001 - never block generation
                            logger.warning('Shared basic-info capture skipped (%s)', type(exc).__name__)
                    files.append(result.path)
                    if self.settings.figures_enabled:
                        figure_contexts[result.path.name] = (chapter, options.fact_view, options.facts, result.text)
                    contexts.append(result.text)
                    stage_texts[number] = result.text
                    if direction:
                        # 方向质检只记录提示，不改写正文、不阻断生成。
                        from app.generation.direction_profiles import enabled as direction_profiles_enabled
                        if direction_profiles_enabled():
                            from app.generation.direction_checks import check_direction_content
                            direction_findings = check_direction_content(result.text, direction)
                            # 空列表表示已检查且本方向关键内容齐全。
                            entry['direction_checks'] = direction_findings
                            if direction_findings:
                                quality_warnings.extend(
                                    f"{item['code']}:{item['direction']}" for item in direction_findings)
                                atomic_json(root / 'stages' / 'direction-checks'
                                            / (result.path.stem + '.json'),
                                            {'direction': direction, 'findings': direction_findings})
                    from app.reuse.contracts import find_table_placeholders, normalize_title
                    used_reuse_titles.update(
                        normalize_title(placeholder.title)
                        for placeholder in find_table_placeholders(result.text))
                    used_reuse_titles.update(
                        normalize_title(match.group("title"))
                        for match in PLACEHOLDER_RE.finditer(result.text))
                    options.prior_context = chapter_context('\n'.join(contexts), budget=self.settings.fact_prior_char_budget)
                    _, warnings = check_missing_claims(result.text, options.presence_index or {})
                    quality_warnings.extend(warnings)
                    if reuse_catalog:
                        from app.reuse.service import validate_placeholders
                        reuse_report = validate_placeholders(result.text, options.reuse_items)
                        entry['reuse'] = reuse_report
                        quality_warnings.extend(reuse_report['warnings'])
                    entry.update(status="draft", file=result.path.name, references=result.references,
                                 session_id=result.session_id, retrieval=result.retrieval)
                    if getattr(result, 'saved_with_issues', None):
                        entry['saved_with_issues'] = result.saved_with_issues
                        salvaged.append({'number': number, 'direction': direction,
                                         'name': stage.name, 'issue': result.saved_with_issues})
                        quality_warnings.append(f'chapter{number:02d}_saved_with_issues')
                    if result.onsite_path:
                        entry['onsite_file'] = str(result.onsite_path.relative_to(root)).replace('\\', '/')
                except (WeKnoraError, OSError, ValueError) as exc:
                    entry.update(status="failed", error=str(exc))
                stage_finished = time.time()
                duration_s = round(stage_finished - stage_started, 3)
                entry.update(started_at=iso_time(stage_started),
                             finished_at=iso_time(stage_finished),
                             duration_s=duration_s)
                finish_event = {
                    'event': 'stage_finish', 'stage': number, 'direction': direction,
                    'name': stage.name, 'status': entry.get('status'),
                    'started_at': entry['started_at'], 'finished_at': entry['finished_at'],
                    'duration_s': duration_s,
                }
                if stage_result is not None:
                    result_usage = getattr(stage_result, 'usage', None)
                    result_usage_calls = getattr(stage_result, 'usage_calls', 0)
                    result_model_id = getattr(stage_result, 'model_id', None)
                    result_agent_ms = getattr(stage_result, 'agent_duration_ms', None)
                    entry.update(usage=result_usage,
                                 usage_calls=result_usage_calls,
                                 model_id=result_model_id,
                                 agent_duration_ms=result_agent_ms)
                    finish_event.update(
                        usage=result_usage,
                        usage_calls=result_usage_calls,
                        model_id=result_model_id,
                        agent_duration_ms=result_agent_ms,
                        session_id=getattr(stage_result, 'session_id', None),
                        file=getattr(getattr(stage_result, 'path', None), 'name', None),
                    )
                if entry.get('error'):
                    finish_event['error'] = entry['error']
                append_event(root, finish_event)
                write_usage_summary(root, run_id, request.document_type, title=request.title)
                entries.append(entry)
        failed = [e for e in entries if e["status"] == "failed"]
        files.sort(key=lambda p: p.name)
        text = clean_reuse_mentions(assemble_stages(files))
        if get_spec(request.document_type).table_numbering == 'flat':
            from app.exports.cleanup import renumber_flat_tables, strip_empty_tables
            text = renumber_flat_tables(strip_empty_tables(text))
        # 全篇兜底：阶段级已按法规库全量目录对齐，这里再处理旧章节/续跑残留。
        legal_fixes = []
        legal_catalog_issues = ''
        legal_catalog_obj = full_catalog
        if legal_catalog_obj is None and request.facts_task_id:
            from app.generation.legal_basis import catalog_for
            legal_catalog_obj, _ = catalog_for(
                self.settings, str(request.facts_task_id),
                enterprise_context=legal_basis_context)
        if legal_catalog_obj is not None:
            text, legal_fixes = legal_catalog_obj.align(text)
            legal_catalog_issues = legal_catalog_obj.issue(text) or ''
            if legal_fixes:
                atomic_json(root / 'legal-version-report.json',
                            {'fixes': legal_fixes})
                quality_warnings.append('legal_version_aligned')
            if legal_catalog_issues:
                quality_warnings.append('legal_catalog_unresolved')
        if reuse_catalog:
            from app.reuse.placement import check_placement_consistency, strip_non_owner_placeholders
            text, stripped_placeholders = strip_non_owner_placeholders(text, reuse_catalog)
            placement_report = check_placement_consistency(
                text, reuse_catalog,
                min_confidence=getattr(self.settings, "reuse_min_confidence", "medium"))
            placement_report["stripped_placeholders"] = stripped_placeholders
            atomic_json(root / "reuse-placement-report.json", placement_report)
            quality_warnings.extend(placement_report.get("warnings", []))
        if prepared is not None and prepared['summary']['readiness'] != 'ready':
            text = '企业事实存在待补、冲突或覆盖限制；本稿须人工核实，详见需求报告及材料缺项清单。〔正文〕\n\n' + text
        if failed:
            text = "未生成章节（本文件为不完整草稿）：" + "、".join(
                f"阶段{e['number']:02d} {e['direction'] or e['name']}" for e in failed) + "〔正文〕\n\n" + text
        (root / "plan.md").write_text(text, encoding="utf-8")
        from app.generation.onsite_artifacts import assemble_onsite_bundle
        onsite_bundle = assemble_onsite_bundle(files, text)
        if onsite_bundle is not None:
            atomic_json(root / 'plan.onsite.json', onsite_bundle)
        (root / 'plan-original.md').write_text(text, encoding='utf-8')
        figures = generate_run_figures(text, files, figure_contexts, root=root, settings=self.settings,
            frozen_version=prepared['frozen_version'] if prepared else None,
            kind_map=kind_map, data_dir=self.settings.data_dir,
            task_id=str(request.facts_task_id) if request.facts_task_id else None)
        if request.generation_mode == 'task' and files:
            try:
                figures = attach_task_sources(text, figures, data_dir=self.settings.data_dir,
                    task_id=str(request.facts_task_id), root=root, company_name=company_name)
            except Exception as exc:
                figures['source_error'] = type(exc).__name__
                quality_warnings.append('source_figure_catalog_unavailable')
        report = review_output(text, company_name=company_name, figures=figures,
                               calculations=(pack or {}).get('calculations', {}))
        report.update(task_id=str(request.facts_task_id) if request.facts_task_id else None,
                      generation_mode=request.generation_mode)
        if legal_fixes:
            report['legal_version_fixes'] = legal_fixes
        if legal_catalog_issues:
            report['legal_catalog_issues'] = legal_catalog_issues
        if salvaged:
            report['saved_with_issues'] = salvaged
        atomic_json(root / 'quality-report.json', report)
        quality_warnings.extend(item['code'] for item in report['issues'])
        quality_warnings.extend('source_figure_' + row.get('extra', {}).get('source_match', {}).get('status', 'unavailable')
            for row in figures.get('figures', [])
            if row.get('extra', {}).get('source_match', {}).get('status') in {'missing', 'ambiguous'})
        quality_warnings.extend(i['code'] for i in figures.get('source_coverage', {}).get('issues', []))
        usage_summary = write_usage_summary(root, run_id, request.document_type, title=request.title)
        run_status = "failed" if not files else "partial" if failed else "draft"
        run_finished = time.time()
        append_event(root, {
            'event': 'run_end', 'run_id': run_id, 'status': run_status,
            'finished_at': iso_time(run_finished),
            'duration_s': round(run_finished - run_started, 3),
            'failed_stage_count': len(failed),
            'total_tokens': usage_summary['total']['total_tokens'],
        })
        manifest = {"run_id": run_id, "title": request.title,
                    "document_type": request.document_type,
                    "facts_snapshot_run_id": str(request.facts_snapshot_run_id) if request.facts_snapshot_run_id else None,
                    "risk_assessment_run_id": str(request.risk_assessment_run_id) if request.risk_assessment_run_id else None,
                    "generation_mode": request.generation_mode,
                    "quality_report_url": f"/plans/{run_id}/quality-report",
                    "cover": {"company_name": company_name, "plan_version": request.plan_version,
                              "compilation_date": request.compilation_date},
                    "facts_task_id": str(request.facts_task_id) if request.facts_task_id else None,
                    "status": run_status,
                    "stage_times": STAGE_TIMES_FILENAME,
                    "usage_summary": USAGE_SUMMARY_FILENAME,
                    "usage_totals": usage_summary['total'],
                    "stages": entries, "can_finalize": False,
                    "quality_warnings": sorted(set(quality_warnings)),
                    "needs_material_review": bool(quality_warnings),
                    "figures": figures.get('figures', []), "figures_error": figures.get('error'),
                    "source_figure_coverage": figures.get('source_coverage'),
                    "figures_url": f"/plans/{run_id}/figures",
                    "status_url": f"/plans/{run_id}", "markdown_url": f"/plans/{run_id}/markdown",
                    "document_url": f"/plans/{run_id}/document",
                    "ai_review_url": f"/plans/{run_id}/ai-review"}
        if reuse_catalog and (root / "reuse-placement-report.json").is_file():
            manifest["reuse_placement_report"] = "reuse-placement-report.json"
        if prepared is not None:
            manifest.update(demand_summary=prepared['summary'], readiness=prepared['summary']['readiness'],
                            frozen_version=prepared['frozen_version'], demand_artifacts=prepared['artifacts'])
        if onsite_bundle is not None:
            manifest['onsite_bundle'] = 'plan.onsite.json'
        if linked_risk_conclusion is not None:
            from app.generation.risk_report_link import RISK_CONCLUSION_ARTIFACT
            manifest['risk_assessment_run_id'] = str(request.risk_assessment_run_id)
            manifest['risk_assessment_conclusion'] = RISK_CONCLUSION_ARTIFACT
        atomic_json(root / "manifest.json", manifest)
        return manifest
