"""单章重写：只重新生成指定章节，成功后再重建整篇正文与质量报告。

设计边界：
- 输入只来自已保存的运行目录（request.json、manifest.json、冻结事实/需求准备、
  阶段文件和复用目录），调用方不能改写企业事实或阶段集合。
- 章节通过既有 ``generate_stage`` 管线生成，沿用既有校验；校验不通过或调用失败
  时删除本次新文件，原章节、plan.md、manifest 均保持不变。
- 成功后按 manifest 中的有效阶段文件重新拼装 plan.md，重建现场处置方案绑定、
  质量报告和复用表位置报告，再更新 manifest；导出读取 plan.md，因此自动使用新正文。
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from uuid import UUID

from app.document_types import get_spec, kb_stage_for
from app.enterprise_facts.repository import KnowledgeRepository
from app.figures.contracts import PLACEHOLDER_RE as FIGURE_PLACEHOLDER_RE
from app.generation.chapter3_contract import chapter_reuse_items
from app.generation.contracts import PlanRequest
from app.generation.demands import stage_key
from app.generation.materials import chapter_context, generation_pack
from app.generation.table_carryforward import build_required_tables
from app.generation.orchestrator import GenerationOptions, assemble_stages, generate_stage
from app.generation.presence_checks import check_missing_claims
from app.generation.quality import review_output
from app.generation.stages import get_stage
from app.generation.weknora_client import WeKnoraClient, WeKnoraError
from app.reuse.contracts import find_table_placeholders, normalize_title
from app.storage import atomic_json

logger = logging.getLogger(__name__)

_REFERENCE_HEADING = re.compile(
    r'(?m)^[ \t]*(?:参考来源|参考文献|引用来源|参考资料)(?:[（(]本章实际引用[）)])?[ \t]*〔节标题〕[ \t]*$')
_REFERENCE_DECLINED = re.compile(r'(?m)^〔参考资料未采用〕.*(?:\n|$)')


class ChapterRegenerationError(Exception):
    """可直接展示给用户的单章重写失败。"""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def _chapter_title(number: int, name: str, direction: str) -> str:
    return f'{direction}专项应急预案' if number == 12 else name


def _entry_file(root: Path, entry: dict) -> Path | None:
    name = entry.get('file')
    if not name:
        return None
    path = root / 'stages' / str(name)
    return path if path.is_file() else None


def _excerpt(text: str) -> str:
    """生成修改基线：去掉自动参考来源清单和旧 KB 编号。

    旧 KB 编号来自上一次检索；重写会重新给出本章检索结果，保留旧编号反而
    可能让模型引用到新检索里不存在的片段，导致引用校验失败。
    """
    text = _REFERENCE_DECLINED.sub('', text)
    match = _REFERENCE_HEADING.search(text)
    text = text[:match.start()] if match else text
    text = re.sub(r'[\[〔]KB[^\]〕\s]+[\]〕]', '', text)
    return text.rstrip()


def _reuse_titles(files: list[Path]) -> set[str]:
    titles: set[str] = set()
    for path in files:
        text = path.read_text(encoding='utf-8')
        titles.update(normalize_title(item.title) for item in find_table_placeholders(text))
        titles.update(normalize_title(match.group('title'))
                      for match in FIGURE_PLACEHOLDER_RE.finditer(text))
    return titles


def _load_catalog(settings, root: Path) -> dict | None:
    if not getattr(settings, 'reuse_enabled', True):
        return None
    try:
        from app.reuse.service import load_run_catalog
        return load_run_catalog(root)
    except (OSError, ValueError):
        logger.warning('单章重写读取复用目录失败，按无复用件继续', exc_info=True)
        return None


def _presence_index(settings, root: Path, request: PlanRequest, pack: dict | None,
                    entry: dict, cache: dict[int, dict]) -> dict:
    """取该章节生成时使用的事实存在性索引；缺失时返回空索引（不阻断重写）。"""
    number = int(entry['number'])
    direction = str(entry.get('direction') or '')
    if request.demand_driven:
        path = root / 'preparation' / f'{stage_key(get_stage(number, request.document_type), direction)}.json'
        if not path.is_file():
            return {}
        try:
            prepared = _read_json(path)
            return json.loads(prepared['fact_view']['text']).get('presence_index', {})
        except (OSError, KeyError, ValueError, TypeError):
            return {}
    if pack is None:
        return {}
    if number not in cache:
        try:
            cache[number] = generation_pack(
                pack, number, shared_budget=settings.fact_shared_char_budget,
                detail_budget=settings.fact_detail_char_budget).get('presence_index', {})
        except Exception:  # noqa: BLE001 - 告警重算不应阻断有效章节
            logger.warning('重算章节事实存在性索引失败：stage=%s', number, exc_info=True)
            cache[number] = {}
    return cache[number]


def _chapter_warnings(settings, root: Path, request: PlanRequest, entries: list[dict],
                      pack: dict | None, catalog: dict | None, report: dict,
                      figures: dict | None, placement_report: dict | None) -> list[str]:
    """重算 manifest.quality_warnings，避免保留被替换章节的旧告警。"""
    warnings: list[str] = list(((pack or {}).get('coverage_summary') or {}).get('warnings', []))
    if request.generation_mode == 'legacy':
        warnings.append('legacy_generation_not_official_pipeline')
    if pack is None:
        warnings.append('presence_index_unavailable')
    elif not (pack.get('coverage_summary') or {}).get('reliable_for_absence', False):
        warnings.append('material_coverage_requires_review')
    if pack and any(item.get('field', {}).get('status') != 'missing'
                    for item in pack.get('review_required_facts', [])):
        warnings.append('pending_fact_review')

    presence_cache: dict[int, dict] = {}
    for entry in entries:
        path = _entry_file(root, entry)
        if path is None:
            if entry.get('saved_with_issues'):
                warnings.append(f"chapter{int(entry['number']):02d}_saved_with_issues")
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        number = int(entry['number'])
        try:
            _, chapter_findings = check_missing_claims(
                text, _presence_index(settings, root, request, pack, entry, presence_cache))
            warnings.extend(chapter_findings)
            if catalog:
                from app.reuse.service import select_for_stage, validate_placeholders
                items = chapter_reuse_items(number, select_for_stage(
                    catalog, number,
                    min_confidence=getattr(settings, 'reuse_min_confidence', 'medium')))
                warnings.extend(validate_placeholders(text, items)['warnings'])
        except Exception:  # noqa: BLE001 - 告警重算不应阻断有效章节
            logger.warning('重算章节质量告警失败：stage=%s', number, exc_info=True)
        if entry.get('saved_with_issues'):
            warnings.append(f"chapter{number:02d}_saved_with_issues")
        if entry.get('direction'):
            warnings.extend(f"{finding.get('code')}:{entry['direction']}"
                            for finding in entry.get('direction_checks') or [])

    warnings.extend(item['code'] for item in report.get('issues', []) if item.get('code'))
    if placement_report:
        warnings.extend(placement_report.get('warnings', []))
    figure_rows = (figures or {}).get('figures') or []
    warnings.extend(
        'source_figure_' + str(row.get('extra', {}).get('source_match', {}).get('status', 'unavailable'))
        for row in figure_rows if isinstance(row, dict)
        and row.get('extra', {}).get('source_match', {}).get('status') in {'missing', 'ambiguous'})
    coverage = (figures or {}).get('source_coverage') or {}
    if isinstance(coverage, dict):
        warnings.extend(issue['code'] for issue in coverage.get('issues', [])
                        if isinstance(issue, dict) and issue.get('code'))
    return sorted(set(warnings))


def _discard_result(result) -> None:
    """校验失败时删除本次新章节文件，原章节不受影响。"""
    try:
        Path(result.path).unlink(missing_ok=True)
    except OSError:
        logger.warning('删除未通过校验的章节文件失败：%s', result.path, exc_info=True)
    if getattr(result, 'onsite_path', None):
        try:
            Path(result.onsite_path).unlink(missing_ok=True)
        except OSError:
            logger.warning('删除未通过校验的现场处置产物失败：%s', result.onsite_path, exc_info=True)


def _prepare_options(settings, root: Path, manifest: dict, request: PlanRequest,
                     entries: list[dict], chapter_index: int, instruction: str,
                     current_text: str):
    entry = entries[chapter_index - 1]
    number = int(entry['number'])
    direction = str(entry.get('direction') or '')
    stage = get_stage(number, request.document_type)

    pack = None
    if request.facts_task_id is not None and not (root / 'frozen-facts.json').is_file():
        pack = KnowledgeRepository(settings.data_dir).writing_pack(str(request.facts_task_id))
    from app.generation.snapshots import load_run_pack
    pack = load_run_pack(root, pack)
    company_name = ((manifest.get('cover') or {}).get('company_name')
                    or (pack or {}).get('enterprise_name') or request.company_name)

    options = GenerationOptions(
        agent_id=settings.agent_id_for_document(request.document_type),
        chapter3_query_char_budget=settings.chapter3_query_char_budget,
        knowledge_base_ids=list(settings.knowledge_base_ids_for_stage(
            kb_stage_for(request.document_type, number))),
        report_title=request.title,
        company_name=company_name,
        facts=request.facts,
        require_standard_blocks=(request.document_type == 'risk_assessment'),
        figures_enabled=settings.figures_enabled or request.generation_mode == 'task',
    )
    _, legal_ids = settings.knowledge_base_groups_for_stage(
        kb_stage_for(request.document_type, number))
    if request.risk_assessment_run_id is not None:
        from app.generation.risk_report_link import (
            RiskAssessmentLinkError, load_linked_conclusion)
        try:
            options.risk_assessment_conclusion = load_linked_conclusion(
                settings.data_dir, request.risk_assessment_run_id, root=root)
        except RiskAssessmentLinkError as exc:
            raise ChapterRegenerationError(f'无法读取关联的风险评估结论：{exc}', 422) from exc
    options.legal_knowledge_base_ids = list(legal_ids)
    from app.generation.legal_basis import (
        context_from_pack, reference_for, section_for, text_for)
    options.legal_basis_section = section_for(request.document_type, number)
    options.legal_basis_text = (text_for(settings, request.facts_task_id, request.document_type,
                                         number, pack)
                                if options.legal_basis_section else '')
    legal_reference, legal_catalog = reference_for(
        settings, request.facts_task_id,
        enterprise_context=context_from_pack(pack))
    options.legal_reference = '' if options.legal_basis_section else legal_reference
    options.legal_catalog = legal_catalog
    options.enterprise_province = (context_from_pack(pack).get('province', '')
                                   if options.legal_basis_section else '')
    if number in get_spec(request.document_type).web_case_stages:
        from app.generation.historical_cases import load_artifact, render_prompt_block
        options.historical_cases_text = render_prompt_block(load_artifact(root))

    catalog = _load_catalog(settings, root)
    if catalog:
        from app.reuse.placement import placement_index
        from app.reuse.service import reserved_numbers, select_for_stage
        options.reuse_items = select_for_stage(
            catalog, number, min_confidence=getattr(settings, 'reuse_min_confidence', 'medium'))
        options.reuse_reserved = reserved_numbers(catalog, number)
        options.reuse_index = placement_index(
            catalog, min_confidence=getattr(settings, 'reuse_min_confidence', 'medium'))
    if get_spec(request.document_type).reuse_chapter_reuse_items:
        options.reuse_items = chapter_reuse_items(number, options.reuse_items)

    # 与原整篇生成一致：只把前序章节当作“已用过的表图”和衔接上下文。
    stage_texts: dict[int, str] = {}
    prior_files = []
    for item in entries[:chapter_index - 1]:
        path = _entry_file(root, item)
        if path is None:
            continue
        prior_files.append(path)
        stage_texts[int(item['number'])] = path.read_text(encoding='utf-8')
    options.used_reuse_titles = list(_reuse_titles(prior_files))
    prior_texts = [stage_texts[int(item['number'])] for item in entries[:chapter_index - 1]
                   if int(item['number']) in stage_texts]
    options.prior_context = chapter_context('\n'.join(prior_texts),
                                            budget=settings.fact_prior_char_budget)
    options.required_tables = build_required_tables(
        request.document_type, number, stage_texts)

    prepared = None
    if request.demand_driven:
        key = stage_key(stage, direction)
        path = root / 'preparation' / f'{key}.json'
        if not path.is_file():
            raise ChapterRegenerationError(
                '缺少该章节的需求准备资料，无法单独重写；请整篇重新编写', 409)
        prepared = _read_json(path)
        if number == get_spec(request.document_type).frozen_basis_stage:
            frozen = root / 'frozen-facts.json'
            if frozen.is_file():
                prepared = {**prepared, 'frozen_basis': _read_json(frozen)}
        if prepared.get('readiness') == 'blocked':
            codes = ','.join(sorted({issue.get('code', '') for issue in prepared.get('issues', [])
                                     if issue.get('code')}))
            raise ChapterRegenerationError(
                '该章节需求准备被阻断，无法单独重写' + (f'：{codes}' if codes else ''), 409)
        view = json.loads(prepared['fact_view']['text'])
        options.fact_view = view
        options.presence_index = view.get('presence_index', {})
        options.facts = '\n【冻结企业事实】\n' + prepared['fact_view']['text']
    elif pack is not None:
        try:
            view = generation_pack(pack, number,
                                   shared_budget=settings.fact_shared_char_budget,
                                   detail_budget=settings.fact_detail_char_budget)
        except ValueError as exc:
            raise ChapterRegenerationError(f'企业事实资料不完整，无法单独重写：{exc}', 409) from exc
        options.fact_view = view
        options.presence_index = view.get('presence_index', {})
        options.facts += ('\n【指定任务版本的企业编写依据】\n'
                          + json.dumps(view, ensure_ascii=False, separators=(',', ':')))

    options.revision_instruction = instruction
    options.revision_excerpt = _excerpt(current_text)
    return stage, direction, options, prepared, pack, company_name, catalog


def regenerate_run_chapter(settings, run_id: UUID, chapter_index: int, instruction: str,
                           *, root: Path, manifest: dict) -> dict:
    """重写 manifest 中第 ``chapter_index`` 章（1 起）并重建运行产物。"""
    root = Path(root)
    entries = manifest.get('stages') or []
    if type(chapter_index) is not int or not 1 <= chapter_index <= len(entries):
        raise ChapterRegenerationError('章节序号无效', 404)

    try:
        request = PlanRequest.model_validate(_read_json(root / 'request.json'))
    except FileNotFoundError as exc:
        raise ChapterRegenerationError('本次运行的请求记录缺失，无法单独重写', 409) from exc
    except (OSError, ValueError) as exc:
        raise ChapterRegenerationError('本次运行的请求记录损坏，无法单独重写', 409) from exc

    if not settings.weknora_api_key.strip() or not settings.agent_id_for_document(request.document_type):
        agent_env = get_spec(request.document_type).agent_env
        raise ChapterRegenerationError(f'请配置 WEKNORA_API_KEY 和 {agent_env}', 503)

    entry = entries[chapter_index - 1]
    number = int(entry['number'])
    old_file = _entry_file(root, entry)
    previous_file = entry.get('file')
    try:
        old_text = old_file.read_text(encoding='utf-8') if old_file else ''
    except OSError as exc:
        raise ChapterRegenerationError('读取原章节文件失败，无法单独重写', 409) from exc
    try:
        stage, direction, options, prepared, pack, company_name, catalog = _prepare_options(
            settings, root, manifest, request, entries, chapter_index, instruction, old_text)
    except ChapterRegenerationError:
        raise
    except KeyError as exc:
        raise ChapterRegenerationError('原任务的企业事实不存在，无法单独重写', 409) from exc
    except Exception as exc:  # noqa: BLE001 - 对外只暴露可读原因
        logger.exception('单章重写读取运行资料失败：run=%s chapter=%s', run_id, chapter_index)
        raise ChapterRegenerationError(f'读取原任务资料失败：{exc}', 500) from exc

    client = WeKnoraClient(settings.weknora_base_url, settings.weknora_api_key,
                           timeout=settings.weknora_timeout)
    from app.generation import legal_catalog as full_legal_catalog
    from app.generation.legal_basis import context_from_pack
    full_catalog_data = full_legal_catalog.ensure(settings, client)
    full_catalog = full_legal_catalog.catalog(full_catalog_data)
    if full_catalog is not None:
        options.legal_catalog = full_catalog
        options.legal_reference = (
            '' if options.legal_basis_section else
            full_legal_catalog.reference_text(
                full_legal_catalog.items(full_catalog_data),
                context_from_pack(pack).get('province', '')))
    from app.generation.telemetry import append_event, iso_time, write_usage_summary
    stage_started = time.time()
    append_event(root, {
        'event': 'stage_start', 'stage': number, 'direction': direction,
        'name': stage.name, 'action': 'regenerate',
        'started_at': iso_time(stage_started), 'started_epoch': round(stage_started, 3),
    })
    try:
        result = generate_stage(
            client, stage, options, output_dir=root / 'stages',
            variables={'专项方向': direction} if direction else {},
            prepared=prepared)
    except (WeKnoraError, OSError, ValueError) as exc:
        stage_finished = time.time()
        append_event(root, {
            'event': 'stage_finish', 'stage': number, 'direction': direction,
            'name': stage.name, 'action': 'regenerate', 'status': 'failed',
            'started_at': iso_time(stage_started), 'finished_at': iso_time(stage_finished),
            'duration_s': round(stage_finished - stage_started, 3), 'error': str(exc),
        })
        raise ChapterRegenerationError(f'章节重写失败：{exc}', 502) from exc
    stage_finished = time.time()
    stage_issue = getattr(result, 'saved_with_issues', None)
    finish_event = {
        'event': 'stage_finish', 'stage': number, 'direction': direction,
        'name': stage.name, 'action': 'regenerate',
        'status': 'discarded' if stage_issue else 'draft',
        'started_at': iso_time(stage_started), 'finished_at': iso_time(stage_finished),
        'duration_s': round(stage_finished - stage_started, 3),
        'usage': getattr(result, 'usage', None),
        'usage_calls': getattr(result, 'usage_calls', 0),
        'model_id': getattr(result, 'model_id', None),
        'agent_duration_ms': getattr(result, 'agent_duration_ms', None),
        'session_id': getattr(result, 'session_id', None),
        'file': getattr(getattr(result, 'path', None), 'name', None),
    }
    if stage_issue:
        finish_event['error'] = stage_issue
    append_event(root, finish_event)
    write_usage_summary(root, str(run_id), request.document_type,
                        title=manifest.get('title') or request.title)

    if getattr(result, 'saved_with_issues', None):
        issue = result.saved_with_issues
        _discard_result(result)
        raise ChapterRegenerationError(f'章节未通过校验，已保留原章节：{issue}', 409)

    from app.generation.shared_artifacts import legal_basis_policy
    basis_policy = legal_basis_policy(request.document_type)
    if (basis_policy is not None and basis_policy.producer == 'chapter'
            and request.facts_task_id is not None
            and int(entry['number']) == basis_policy.stage):
        # 与整篇生成一致：把这章的编制依据采纳为共用产物，清除 [KB] 引用并按
        # 本文档小节号重排，供其他报告复用。
        from app.generation.legal_basis import capture_from_chapter, context_from_pack
        stored, replaced = capture_from_chapter(
            settings, request.facts_task_id, result.text,
            enterprise_context=context_from_pack(pack),
            section=basis_policy.section)
        if stored and replaced != result.text:
            result.path.write_text(replaced + '\n', encoding='utf-8')
            result.text = replaced

    try:
        return _rebuild_run(settings, root, manifest, request, entries, chapter_index,
                            result, pack, company_name, catalog, previous_file)
    except ChapterRegenerationError:
        _discard_result(result)
        raise
    except Exception as exc:  # noqa: BLE001 - 磁盘/拼装错误需保留原运行
        _discard_result(result)
        logger.exception('单章重写后重建整篇失败：run=%s chapter=%s', run_id, chapter_index)
        raise ChapterRegenerationError(f'整篇正文更新失败：{exc}', 500) from exc


def _public_chapter_text(path: Path) -> str:
    """按整篇拼装规则投影本章，供前端显示；与 plan.md 中的本章保持一致。"""
    from app.generation.orchestrator import assemble_stages
    from app.generation.service import clean_reuse_mentions

    return clean_reuse_mentions(assemble_stages([path])).strip()


def _rebuild_run(settings, root: Path, manifest: dict, request: PlanRequest,
                 entries: list[dict], chapter_index: int, result, pack: dict | None,
                 company_name: str | None, catalog: dict | None,
                 previous_file: str | None) -> dict:
    from app.generation.onsite_artifacts import assemble_onsite_bundle
    from app.generation.service import clean_reuse_mentions

    entry = entries[chapter_index - 1]
    number = int(entry['number'])
    direction = str(entry.get('direction') or '')

    entry.pop('error', None)
    entry.pop('saved_with_issues', None)
    entry.update(status='draft', file=Path(result.path).name,
                 references=result.references, session_id=result.session_id,
                 retrieval=result.retrieval)
    if getattr(result, 'onsite_path', None):
        entry['onsite_file'] = str(Path(result.onsite_path).relative_to(root)).replace('\\', '/')
    else:
        entry.pop('onsite_file', None)
    if catalog:
        from app.reuse.service import select_for_stage, validate_placeholders
        entry['reuse'] = validate_placeholders(
            result.text,
            chapter_reuse_items(number, select_for_stage(
                catalog, number,
                min_confidence=getattr(settings, 'reuse_min_confidence', 'medium'))))
    if direction:
        from app.generation.direction_profiles import enabled as direction_profiles_enabled
        if direction_profiles_enabled():
            from app.generation.direction_checks import check_direction_content
            findings = check_direction_content(result.text, direction)
            entry['direction_checks'] = findings
            if findings:
                atomic_json(root / 'stages' / 'direction-checks' / (Path(result.path).stem + '.json'),
                            {'direction': direction, 'findings': findings})

    files = [path for index, item in enumerate(entries)
             if (path := (Path(result.path) if index == chapter_index - 1
                          else _entry_file(root, item))) is not None]

    text = clean_reuse_mentions(assemble_stages(files))
    legal_fixes = []
    legal_catalog_issues = ''
    from app.generation import legal_catalog as full_legal_catalog
    legal_catalog_obj = full_legal_catalog.catalog(full_legal_catalog.load(settings))
    if legal_catalog_obj is None and request.facts_task_id:
        from app.generation.legal_basis import catalog_for, context_from_pack
        legal_catalog_obj, _ = catalog_for(
            settings, request.facts_task_id,
            enterprise_context=context_from_pack(pack))
    if legal_catalog_obj is not None:
        text, legal_fixes = legal_catalog_obj.align(text)
        legal_catalog_issues = legal_catalog_obj.issue(text) or ''
        if legal_fixes:
            atomic_json(root / 'legal-version-report.json', {'fixes': legal_fixes})

    placement_report = None
    if catalog:
        from app.reuse.placement import check_placement_consistency, strip_non_owner_placeholders
        text, stripped = strip_non_owner_placeholders(text, catalog)
        placement_report = check_placement_consistency(
            text, catalog, min_confidence=getattr(settings, 'reuse_min_confidence', 'medium'))
        placement_report['stripped_placeholders'] = stripped

    if manifest.get('readiness') and manifest['readiness'] != 'ready':
        text = ('企业事实存在待补、冲突或覆盖限制；本稿须人工核实，详见需求报告及材料缺项清单。'
                '〔正文〕\n\n' + text)
    failed = [item for item in entries if item.get('status') == 'failed']
    if failed:
        text = ('未生成章节（本文件为不完整草稿）：'
                + '、'.join(f"阶段{item['number']:02d} {item.get('direction') or item.get('name')}"
                            for item in failed)
                + '〔正文〕\n\n' + text)

    onsite_bundle = assemble_onsite_bundle(files, text)
    chapter_text = _public_chapter_text(Path(result.path))

    from app.figures.service import load_index
    try:
        figures = load_index(root / 'figures')
    except (OSError, ValueError, TypeError, KeyError):
        figures = None
    if figures is None:
        figures = {'version': 1, 'figures': list(manifest.get('figures') or [])}
        if manifest.get('source_figure_coverage'):
            figures['source_coverage'] = manifest['source_figure_coverage']

    report = review_output(text, company_name=company_name, figures=figures,
                           calculations=(pack or {}).get('calculations', {}))
    report.update(task_id=str(request.facts_task_id) if request.facts_task_id else None,
                  generation_mode=request.generation_mode)
    if legal_fixes:
        report['legal_version_fixes'] = legal_fixes
    if legal_catalog_issues:
        report['legal_catalog_issues'] = legal_catalog_issues
    salvaged = [{'number': item['number'], 'direction': item.get('direction', ''),
                 'name': item.get('name', ''), 'issue': item['saved_with_issues']}
                for item in entries if item.get('saved_with_issues')]
    if salvaged:
        report['saved_with_issues'] = salvaged

    manifest['status'] = ('failed' if not files
                          else 'partial' if failed else 'draft')
    manifest['quality_warnings'] = _chapter_warnings(
        settings, root, request, entries, pack, catalog, report, figures, placement_report)
    if legal_catalog_issues:
        manifest['quality_warnings'] = sorted(
            set(manifest['quality_warnings']) | {'legal_catalog_unresolved'})
    manifest['needs_material_review'] = bool(manifest['quality_warnings'])
    manifest['figures'] = figures.get('figures', manifest.get('figures', []))
    if figures.get('source_coverage') is not None:
        manifest['source_figure_coverage'] = figures['source_coverage']
    if onsite_bundle is not None:
        manifest['onsite_bundle'] = 'plan.onsite.json'
    else:
        manifest.pop('onsite_bundle', None)
    manifest['last_regenerated_chapter'] = {
        'index': chapter_index, 'number': number, 'direction': direction,
        'previous_file': previous_file,
        'file': Path(result.path).name,
    }

    (root / 'plan.md').write_text(text, encoding='utf-8')
    (root / 'plan-original.md').write_text(text, encoding='utf-8')
    if onsite_bundle is not None:
        atomic_json(root / 'plan.onsite.json', onsite_bundle)
    else:
        (root / 'plan.onsite.json').unlink(missing_ok=True)
    atomic_json(root / 'quality-report.json', report)
    if placement_report is not None:
        atomic_json(root / 'reuse-placement-report.json', placement_report)
    # 正文已变化，旧 AI 审核报告不再对应当前内容。
    (root / 'ai-review.json').unlink(missing_ok=True)
    atomic_json(root / 'manifest.json', manifest)

    return {
        'run_id': str(manifest.get('run_id') or ''),
        'status': manifest['status'],
        'quality_report_url': manifest.get('quality_report_url'),
        'chapter': {
            'index': chapter_index,
            'title': _chapter_title(number, str(entry.get('name') or stage_name(number)), direction),
            'status': 'draft',
            'content': chapter_text,
            'citations': [],
        },
    }


def stage_name(number: int) -> str:
    return get_stage(number).name
