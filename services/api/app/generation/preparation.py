"""Prepare every chapter against a single immutable demand/evidence version."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

from app.document_types import get_spec, kb_stage_for
from app.storage import atomic_json
from .demands import collect_demands, merge_demands, load_catalog, stage_key, PROMPT_VERSION
from .direction_profiles import retrieval_terms
from .demand_matching import match_demands, summarize_matches
from .demand_schemas import DemandSet, DemandMatch, StagePreparation
from .materials import generation_pack
from .retrieval import retrieve
from .stages import get_stage, load_requirements


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def supplement_demands(*args, **kwargs):
    # Keep the disabled feature independent of extraction model imports/config.
    from app.enterprise_facts.targeted import supplement_demands as supplement
    return supplement(*args, **kwargs)


def _issue(code, requirement_ids=None, message=''):
    return {'code': code, 'message': message, 'requirement_ids': requirement_ids or [], 'source_ids': []}


def _load_reuse_catalog(settings, pack, root):
    """复用目录优先读 run 目录，其次读企业事实任务的目录。"""
    path = Path(root) / 'reuse-catalog.json'
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            return None
    task_id = pack.get('task_id')
    if not task_id:
        return None
    try:
        from app.reuse.catalog import load_task_catalog
        return load_task_catalog(settings.data_dir, str(task_id))
    except Exception:
        return None


def _has_reusable_receptor(settings, pack, root) -> bool:
    """复用目录里存在可直接插入（verbatim）的受体表时，跳过丰图生成。"""
    if not getattr(settings, 'reuse_enabled', False):
        return False
    catalog = _load_reuse_catalog(settings, pack, root)
    if not catalog:
        return False
    order = {'high': 3, 'medium': 2, 'low': 1}
    minimum = order.get(getattr(settings, 'reuse_min_confidence', 'medium'), 2)
    for item in catalog.get('items', []):
        text = f"{item.get('title', '')}|{item.get('caption', '')}"
        if ('环境风险受体' in text and item.get('decision') == 'verbatim'
                and item.get('origin') != 'generated'
                and order.get(item.get('confidence'), 0) >= minimum):
            return True
    return False


def _has_generated_receptor(settings, pack, root) -> bool:
    """run 目录已由 service 前置生成过受体表（origin=generated），避免重复查询。

    只认受体表：同一目录还会生成企业基本情况、联系方式等其他表，
    不能因为存在任意 generated 表就跳过丰图受体查询。
    """
    catalog = _load_reuse_catalog(settings, pack, root) or {}
    for item in catalog.get('items', []):
        if item.get('origin') != 'generated':
            continue
        if item.get('item_id') == 'tbl-generated-receptor':
            return True
        text = f"{item.get('title', '')}|{item.get('caption', '')}"
        if '环境风险受体' in text:
            return True
    return False


_STAGE_BUDGET_ERROR_PREFIXES = ('context_budget', 'fact_pack_budget_exceeded')


def _stage_budget_view(pack, stage_number, requirement_ids, requirements, overlay, settings, audit):
    """Build one chapter's bounded view; size failures stay local to that chapter.

    A chapter whose minimum view still exceeds the configured budget is blocked
    individually. Other chapters have independent frozen views and must not be
    dragged down by it, so this never retries with the same inputs and never
    raises a size error to the caller.
    """
    try:
        view = generation_pack(
            pack, stage_number, requirement_ids=requirement_ids,
            overlay={**overlay, 'requirements': requirements},
            shared_budget=settings.fact_shared_char_budget,
            detail_budget=settings.fact_detail_char_budget, audit=audit)
    except ValueError as exc:
        message = str(exc)
        if not message.startswith(_STAGE_BUDGET_ERROR_PREFIXES):
            raise
        return None, [], message
    omitted = view.get('selection_manifest', {}).get('budget_omitted_requirement_ids', [])
    return view, omitted, None


def prepare_plan(request, *, pack: dict, source_catalog: dict, client,
                 model, settings, root) -> dict:
    """Retrieve all chapters, merge demands, supplement once, then freeze.

    This function never invokes writing chat. The resulting stage contracts are
    complete inputs for generation; retrieval snapshots are not refreshed later.
    """
    root = Path(root)
    pack = copy.deepcopy(pack)
    try:
        from app.company_location import ensure_artifact
        ensure_artifact(pack, root)
    except Exception:  # noqa: BLE001 - location artifact is optional enrichment
        pass
    catalog = load_catalog(request.document_type)
    context = {'entities': pack.get('entities', []), 'materials': [
        {'name': e['name']} for e in pack.get('entities', [])
        if e.get('entity_type') == 'materials' and e.get('name')]}
    context.update({key: pack[key] for key in ('industry', 'risk_types') if key in pack})
    # 法规检索词需要企业所在省份；与共用编制依据使用同一识别逻辑。
    from .legal_basis import context_from_pack
    province = context_from_pack(pack).get('province')
    if province:
        context['province'] = province
    contact_stages = get_spec(request.document_type).contact_roster_stages
    contact_reused = False
    if contact_stages and getattr(settings, 'reuse_enabled', True):
        from .contact_table import has_reusable_contact
        contact_reused = has_reusable_contact(
            _load_reuse_catalog(settings, pack, root),
            getattr(settings, 'reuse_min_confidence', 'medium'))
    # 同类企业历史事件：只对声明了 web_case_stages 的报告（风险评估第4章）
    # 触发；与章节检索并行，任务级缓存避免重跑重复调用。
    web_case_stages = get_spec(request.document_type).web_case_stages
    case_stage = next((number for number in request.stages
                       if number in web_case_stages), None)
    historical_cases, historical_future = {}, None
    historical_executor, historical_error = None, None
    if case_stage is not None:
        if request.facts_snapshot_run_id:
            from .historical_cases import load_artifact as load_historical_cases
            snapshot_cases = load_historical_cases(root)
            if snapshot_cases:
                historical_cases[case_stage] = snapshot_cases
        elif (getattr(request, 'supplement_historical_cases', False)
              and os.getenv('HISTORICAL_CASES_ENABLED', '1').strip().lower()
              not in {'0', 'false', 'no'}):
            try:
                from concurrent.futures import ThreadPoolExecutor
                from app.enterprise_facts.web_search import SearchSettings
                from .historical_cases import search_historical_cases
                search_settings = SearchSettings.from_env()
                historical_executor = ThreadPoolExecutor(max_workers=1)
                historical_future = historical_executor.submit(
                    search_historical_cases, pack, search_settings,
                    cache_dir=settings.data_dir / 'historical-cases-cache',
                    context=context)
            except Exception as exc:  # noqa: BLE001 - optional enrichment
                historical_error = type(exc).__name__
    # 受体表：复用目录已有 verbatim 表则跳过；否则用丰图查询，且与章节检索并行
    receptors = None
    receptor_reused = False
    receptor_executor = None
    receptor_future = None
    if getattr(request, 'supplement_external_receptors', False):
        receptor_reused = _has_reusable_receptor(settings, pack, root)
        if not receptor_reused and not _has_generated_receptor(settings, pack, root):
            from concurrent.futures import ThreadPoolExecutor
            from .fengtu_receptors import supplement_receptors
            receptor_executor = ThreadPoolExecutor(max_workers=1)
            receptor_future = receptor_executor.submit(supplement_receptors, pack, output_dir=root)
    instances, audits, issues = {}, {}, {}
    tasks = []
    for number in request.stages:
        stage = get_stage(number, request.document_type)
        for direction in request.directions if number == 12 else ['']:
            key = stage_key(stage, direction)
            instances[key] = {'number': number, 'direction': direction, 'name': stage.name}
            tasks.append((key, number, stage, direction))

    from concurrent.futures import ThreadPoolExecutor
    import os as _os

    def _workers(name: str, default: int, cap: int = 8) -> int:
        try:
            return max(1, min(cap, int(_os.getenv(name, default))))
        except (TypeError, ValueError):
            return default

    def _retrieve_task(task):
        key, number, stage, direction = task
        # 第一章：案例库 + 法律法规标准库分开检索后合并。
        kb_stage = kb_stage_for(request.document_type, number)
        case_kb_ids, legal_kb_ids = settings.knowledge_base_groups_for_stage(kb_stage)
        stage_kb_ids = list(settings.knowledge_base_ids_for_stage(kb_stage))
        try:
            audit = retrieve(client, stage, direction, case_kb_ids,
                             enterprise_context=context, terms=retrieval_terms(direction),
                             legal_kb_ids=legal_kb_ids)
        except Exception as exc:
            audit = {'query': '', 'knowledge_base_ids': stage_kb_ids,
                     'case_knowledge_base_ids': list(case_kb_ids),
                     'legal_knowledge_base_ids': list(legal_kb_ids),
                     'status': 'failed', 'hits': [], 'error_type': type(exc).__name__}
        return key, audit

    # 各阶段检索互不依赖；WeKnora 实测 4 路并发正常（单次约 2.5s）。
    with ThreadPoolExecutor(max_workers=_workers('PLAN_RETRIEVAL_WORKERS', 4)) as pool:
        for key, audit in pool.map(_retrieve_task, tasks):
            audits[key] = audit

    disabled_dynamic = set()
    for token in _os.getenv('DYNAMIC_DEMANDS_DISABLED_STAGES', '').replace('，', ',').split(','):
        token = token.strip()
        if token.isdigit():
            disabled_dynamic.add(str(int(token)))

    def _demand_task(task):
        key, number, stage, direction = task
        return key, collect_demands(
            stage, direction, catalog, audits[key], context, model=model,
            allow_dynamic=str(number) not in disabled_dynamic)

    # 15 个阶段的动态需求互不依赖；DeepSeek 实测 8 路并发无 429，默认 5 路留余量。
    with ThreadPoolExecutor(max_workers=_workers('PLAN_DEMAND_WORKERS', 5)) as pool:
        results = dict(pool.map(_demand_task, tasks))

    collected = [results[key] for key, *_ in tasks]
    for key, *_ in tasks:
        result = results[key]
        issues[key] = [_issue(i['code'], [i['requirement_id']] if i.get('requirement_id') else [])
                       for i in result.get('applicability_issues', [])]
    merged = merge_demands(collected)
    requirements = DemandSet(requirements=merged['requirements'], version=merged['version']).model_dump(mode='json')['requirements']
    initial = match_demands(requirements, pack, overlay=pack.get('snapshot_overlay'))
    overlay = {'facts': [], 'evidence': [], 'rejected': [], 'calls': [], 'coverage': {},
               **copy.deepcopy(pack.get('snapshot_overlay') or {})}
    source_issues = source_catalog.get('coverage', {}).get('issues', [])
    source_codes = {i['code'] for i in source_issues}
    blocked_codes = {'source_hash_mismatch', 'unsafe_archive_path', 'unsafe_task_path',
                     'source_identity_invalid', 'target_identity_unresolved', 'task_not_found',
                     'task_metadata_unavailable', 'invalid_task_id', 'report_document_not_in_task',
                     'block_document_not_in_task', 'duplicate_document_report', 'parsed_snapshot_invalid'}
    if source_catalog.get('task_id') != pack.get('task_id'):
        source_codes.add('source_task_mismatch')
        blocked_codes.add('source_task_mismatch')
    target = source_catalog.get('target')
    if not target:
        source_codes.add('target_identity_unresolved')
    elif target.get('enterprise_id') != pack.get('enterprise_id'):
        source_codes.add('target_identity_unresolved')
    source_blocked = bool(source_codes & blocked_codes)
    # 联络表联网发现只依赖 requirements 的 roster 需求 id 和 pack，不依赖
    # supplement_demands / catalog_lookup 的结果；提前在后台线程启动，
    # 与定向补提取、本地目录补查并行，最后在合并 overlay 前取回结果。
    roster_ids = {}
    discovery_executor = None
    discovery_future = None
    discovery_cache_dir = None
    try:
        data_dir = getattr(settings, 'data_dir', None)
        if data_dir:
            discovery_cache_dir = Path(data_dir) / 'external-contact-discovery-cache'
    except Exception:  # noqa: BLE001 - cache directory is optional
        discovery_cache_dir = None
    if (not source_blocked and get_spec(request.document_type).contact_catalog
            and not request.facts_snapshot_run_id and not contact_reused):
        from .contact_catalog import roster_requirement_ids
        roster_ids = roster_requirement_ids(requirements)
        if (getattr(request, 'supplement_external_contacts', False)
                and roster_ids.get('phone')):
            from .external_contacts import discover_external_contacts
            discovery_executor = ThreadPoolExecutor(max_workers=1)
            discovery_future = discovery_executor.submit(
                discover_external_contacts, requirements, pack, output_dir=root,
                cache_dir=discovery_cache_dir)
    if getattr(request, 'supplement_facts', False):
        if model is None:
            for key in issues:
                issues[key].append(_issue('supplement_model_unavailable'))
        elif not source_blocked:
            limit = max(0, min(20, getattr(settings, 'demand_max_supplement_units', 20)))
            try:
                overlay = supplement_demands(requirements, initial, source_catalog, model=model,
                                             max_units=limit, output_dir=root)
            except Exception as exc:
                # Failed supplementation cannot erase the pinned original facts.
                overlay['calls'].append({'purpose': 'supplement', 'outcome': 'failed',
                                         'error_type': type(exc).__name__, 'usage': 'unavailable'})
                for key in issues:
                    issues[key].append(_issue('supplement_failed'))
    matches = match_demands(requirements, pack, overlay=overlay)
    catalog_lookup = None
    roster_ids = {}
    if (not source_blocked and get_spec(request.document_type).contact_catalog
            and not request.facts_snapshot_run_id and not contact_reused):
        try:
            from .contact_catalog import supplement_catalog_contacts, roster_requirement_ids
            catalog_lookup = supplement_catalog_contacts(requirements, pack, output_dir=root)
            roster_ids = roster_requirement_ids(requirements)
            for key in ('facts', 'evidence'):
                overlay.setdefault(key, []).extend(catalog_lookup[key])
            if catalog_lookup.get('facts'):
                overlay['contact_roster'] = [
                    {key: unit.get(key) for key in (
                        'name', 'phone', 'category', 'purpose', 'priority', 'enterprise_specific')}
                    for unit in catalog_lookup.get('units', [])]
                matches = match_demands(requirements, pack, overlay=overlay)
                for key, instance in instances.items():
                    if instance['number'] in contact_stages:
                        issues[key].append(_issue('external_contacts_catalog_pending_review'))
        except Exception as exc:
            catalog_lookup = {'status': 'failed', 'units': [], 'missing': [],
                              'facts': [], 'evidence': [],
                              'calls': [{'purpose': 'catalog_contacts', 'outcome': 'failed',
                                         'error_type': type(exc).__name__}]}
            for key, instance in instances.items():
                if instance['number'] in contact_stages:
                    issues[key].append(_issue('external_contacts_catalog_failed'))
    external_lookup = None
    discovery = None
    if (getattr(request, 'supplement_external_contacts', False)
            and not source_blocked and not contact_reused):
        from .external_contacts import discover_external_contacts, supplement_external_contacts

        def merge_roster(units, evidence):
            roster = overlay.setdefault('contact_roster', [])
            by_name = {unit['name']: unit for unit in roster}
            evidence_by_id = {e['evidence_id']: e for e in evidence}
            for unit in units:
                entry = by_name.get(unit['name'])
                if entry is None:
                    entry = {key: unit.get(key) for key in (
                        'name', 'phone', 'category', 'purpose', 'priority', 'enterprise_specific')}
                    roster.append(entry)
                    by_name[unit['name']] = entry
                elif unit.get('phone') and not entry.get('phone'):
                    entry['phone'] = unit['phone']
                for evidence_id in unit.get('evidence_ids', []):
                    purpose = (evidence_by_id.get(evidence_id) or {}).get('phone_purpose')
                    if purpose and not entry.get('purpose'):
                        entry['purpose'] = purpose

        # Discovery first: the web decides which local agencies apply. The
        # catalog cannot prove the roster complete — it may only carry the
        # universal 110/119/120 rows — so discovery runs whenever enabled.
        needs_discovery = True
        if roster_ids.get('phone') and needs_discovery:
            if discovery_future is not None:
                try:
                    discovery = discovery_future.result()
                except Exception as exc:
                    discovery = {
                        'facts': [], 'evidence': [], 'rejected': [],
                        'calls': [{'purpose': 'catalog_discovery', 'outcome': 'failed',
                                   'error_type': type(exc).__name__}],
                        'status': 'unavailable', 'units': [], 'location': None,
                        'can_finalize': False}
                finally:
                    if discovery_executor is not None:
                        discovery_executor.shutdown()
            else:
                discovery = discover_external_contacts(
                    requirements, pack, output_dir=root, cache_dir=discovery_cache_dir)
            if discovery.get('facts'):
                for key in ('facts', 'evidence'):
                    overlay.setdefault(key, []).extend(discovery[key])
                merge_roster(discovery.get('units', []), discovery.get('evidence', []))
        # Search the exact names that are still without a phone after discovery,
        # instead of repeating catalog gaps the discovery already filled.
        missing = [unit['name'] for unit in overlay.get('contact_roster', [])
                   if unit.get('name') and not unit.get('phone')]
        targets = ([{'id': f'CAT-GAP-{index:03d}', 'name': name}
                    for index, name in enumerate(missing)]
                   if roster_ids.get('phone') else None)
        external_lookup = supplement_external_contacts(
            requirements, matches, pack, output_dir=root, targets=targets,
            requirement_ids=roster_ids.get('phone'),
            quantity_scope='roster' if targets else None)
        for key in ('facts', 'evidence', 'rejected', 'calls'):
            overlay.setdefault(key, []).extend(external_lookup[key])
        if external_lookup.get('facts'):
            # Catalog gaps filled from government pages join the same roster table.
            merge_roster([{'name': fact.get('object_key') or '',
                           'phone': fact.get('value') if fact.get('property_key') == 'phone' else '',
                           'category': '政府官网补查', 'purpose': '',
                           'priority': 'optional', 'enterprise_specific': False,
                           'evidence_ids': fact.get('evidence_ids', [])}
                          for fact in external_lookup['facts'] if fact.get('object_key')],
                         external_lookup.get('evidence', []))
        matches = match_demands(requirements, pack, overlay=overlay)
        for key, instance in instances.items():
            if instance['number'] not in contact_stages:
                continue
            if discovery is not None and discovery['status'] not in {'not_needed'}:
                issues[key].append(_issue(
                    'external_contacts_discovered_pending_review' if discovery.get('facts')
                    else 'external_contacts_discovery_' + discovery['status']))
            if external_lookup['status'] != 'not_needed':
                issues[key].append(_issue('external_contacts_require_review' if external_lookup['facts']
                                         else 'external_contacts_lookup_' + external_lookup['status']))
    # 取回并行的丰图受体查询结果（与上面各章检索并行执行）
    if receptor_future is not None:
        try:
            receptors = receptor_future.result()
        except Exception as exc:
            receptors = {'status': 'unavailable', 'facts': [], 'evidence': [], 'rows': [],
                         'calls': [{'purpose': 'fengtu_receptors', 'outcome': 'failed',
                                    'error_type': type(exc).__name__}]}
        finally:
            receptor_executor.shutdown()
        for key in ('facts', 'evidence'):
            overlay.setdefault(key, []).extend(receptors.get(key, []))
        if receptors.get('facts'):
            matches = match_demands(requirements, pack, overlay=overlay)
        for key, instance in instances.items():
            if instance['number'] in (2, 3):
                if receptors.get('rows'):
                    issues[key].append(_issue('receptor_table_generated_pending_review'))
                else:
                    issues[key].append(_issue('receptor_table_' + str(receptors.get('status'))))
    elif receptor_reused:
        for key, instance in instances.items():
            if instance['number'] in (2, 3):
                issues[key].append(_issue('receptor_table_reused'))
    if contact_reused:
        for key, instance in instances.items():
            if instance['number'] in contact_stages:
                issues[key].append(_issue('external_contacts_reused'))
    if historical_future is not None:
        try:
            historical_result = historical_future.result()
        except Exception as exc:  # noqa: BLE001 - optional enrichment
            historical_result = {'status': 'unavailable', 'cases': [],
                                 'error_type': type(exc).__name__}
        finally:
            historical_executor.shutdown()
        historical_cases[case_stage] = historical_result
        atomic_json(root / 'historical-cases.json', historical_result)
    elif historical_error:
        historical_cases[case_stage] = {'status': 'unavailable', 'cases': [],
                                        'error_type': historical_error}
    if case_stage is not None and case_stage in historical_cases:
        result = historical_cases[case_stage]
        for key, instance in instances.items():
            if instance['number'] != case_stage:
                continue
            if result.get('cases'):
                issues[key].append(_issue('historical_cases_pending_review'))
            elif result.get('status') == 'unavailable':
                issues[key].append(_issue('historical_cases_unavailable'))
            else:
                issues[key].append(_issue('historical_cases_empty'))
    per_requirement_coverage = overlay.get('coverage', {}).get('requirements', {})
    for row in matches:
        if row['requirement_id'] in per_requirement_coverage:
            row['search_coverage'] = copy.deepcopy(per_requirement_coverage[row['requirement_id']])
            if row['search_coverage']['status'] == 'failed':
                row['search_coverage']['status'] = 'not_searched'
                row['search_coverage']['searched_block_ids'] = []
                row['search_coverage'].setdefault('reasons', []).append('request_failed')
            if row['status'] == 'unresolved' and row['search_coverage'].get('searched_block_ids'):
                row['status'] = 'not_found'
        DemandMatch.model_validate(row)
    from app.enterprise_facts.targeted import PROMPT_VERSION as TARGETED_PROMPT_VERSION
    from . import demand_checks
    frozen = {'document_type': request.document_type, 'base_task_id': pack.get('task_id'), 'base_pack': pack,
              'demand_versions': {result['stage_key']: result['version'] for result in collected},
              'prompt_versions': {'demands': PROMPT_VERSION, 'targeted': TARGETED_PROMPT_VERSION,
                                  'demand_usage': demand_checks.PROMPT_VERSION},
              'stage_requirement_hashes': {key: _hash({'direction': instance['direction'],
                  'text': load_requirements(get_stage(instance['number'], request.document_type), instance['direction'])})
                  for key, instance in instances.items()},
              'source_version': source_catalog.get('version'),
              'source_hashes': sorted(d.get('sha256', '') for d in source_catalog.get('documents', [])),
              'catalog': catalog, 'prompt_version': PROMPT_VERSION, 'requirements': requirements,
              'retrieval': audits, 'overlay': {'facts': overlay.get('facts', []),
                  'evidence': overlay.get('evidence', []),
                  'contact_roster': copy.deepcopy(overlay.get('contact_roster') or [])}}
    if external_lookup is not None:
        frozen['external_contact_lookup'] = external_lookup
    if discovery is not None:
        frozen['external_contact_discovery'] = discovery
    if catalog_lookup is not None:
        frozen['external_contact_catalog'] = catalog_lookup
    frozen_version = _hash(frozen)
    stages = {}

    def _prepare_stage(item):
        key, instance = item
        req_ids = merged['stage_requirement_ids'].get(key, [])
        selected = [r for r in requirements if r['id'] in req_ids]
        selected_matches = [r for r in matches if r['requirement_id'] in req_ids]
        local_issues = issues[key]
        local_issues.extend(_issue(code) for code in sorted(source_codes))
        if source_catalog.get('coverage', {}).get('status') != 'available':
            local_issues.append(_issue('source_coverage_incomplete'))
        audit = audits[key]
        audit_info = {}
        view, omitted, budget_error = _stage_budget_view(
            pack, instance['number'], req_ids, requirements, overlay, settings, audit_info)
        if budget_error is not None:
            audit_info['error'] = budget_error
            local_issues.append(_issue('context_budget_exceeded', message=budget_error))
        elif omitted:
            local_issues.append(_issue('context_budget', omitted))
        if audit_info:
            atomic_json(root / 'source-selection-audit' / f'{key}.json', audit_info)
        if view is None:
            # Size failure is local: block this chapter, keep the others usable.
            return key, StagePreparation(
                stage_key=key, requirements=selected, matches=selected_matches,
                retrieval={'query': audit.get('query', ''), 'response': audit,
                           'version': audit.get('snapshot_version'),
                           'selected_ids': [h['citation_id'] for h in audit.get('hits', [])]},
                fact_view={}, frozen_version=frozen_version, readiness='blocked',
                issues=local_issues).model_dump(mode='json')
        trimmed = view.get('selection_manifest', {}).get('budget_trimmed') or []
        if trimmed:
            local_issues.append(_issue('context_budget_trimmed', message=','.join(trimmed)))
        limited = [m['requirement_id'] for m in selected_matches
                   if m.get('search_coverage', {}).get('status') in {'limited', 'parse_incomplete'}
                   or 'request_failed' in m.get('search_coverage', {}).get('reasons', [])]
        if limited:
            local_issues.append(_issue('supplement_coverage_incomplete', limited))
        if any(r['applicability'] == 'unknown' for r in selected):
            local_issues.append(_issue('applicability_unknown'))
        if any(r['kind'] == 'enterprise_fact' and r['applicability'] != 'not_applicable' and
               next(m['status'] for m in selected_matches if m['requirement_id'] == r['id']) != 'matched'
               for r in selected):
            local_issues.append(_issue('unmet_enterprise_requirements'))
        blocked = source_blocked or audit.get('status') in {'failed', 'not_configured'}
        readiness = 'blocked' if blocked else 'draft_with_gaps' if local_issues else 'ready'
        return key, StagePreparation(stage_key=key, requirements=selected, matches=selected_matches,
            retrieval={'query': audit.get('query', ''), 'response': audit,
                       'version': audit.get('snapshot_version'),
                       'selected_ids': [h['citation_id'] for h in audit.get('hits', [])]},
            fact_view={'text': _json(view), 'fact_ids': sorted(
                           {f['id'] for f in view.get('review_required_facts', []) + view.get('shared_facts', [])}
                           | {f['fact_id'] for f in view.get('overlay_facts', [])}),
                       'evidence_ids': [e['evidence_id'] for e in view.get('evidence', [])],
                       'overlay': view.get('overlay_facts', []), 'budget_omitted': omitted},
            frozen_version=frozen_version, readiness=readiness, issues=local_issues).model_dump(mode='json')

    with ThreadPoolExecutor(max_workers=_workers('PLAN_STAGE_WORKERS', 4)) as pool:
        for key, prepared in pool.map(_prepare_stage, instances.items()):
            stages[key] = prepared
            atomic_json(root / 'preparation' / f'{key}.json', prepared)
    summary = summarize_matches(requirements, matches)
    summary.update(readiness='blocked' if any(s['readiness'] == 'blocked' for s in stages.values()) else
                   'draft_with_gaps' if any(s['readiness'] == 'draft_with_gaps' for s in stages.values()) else 'ready',
                   frozen_version=frozen_version, total_requirements=len(requirements),
                   stage_readiness={key: stage['readiness'] for key, stage in stages.items()},
                   can_finalize=False)
    artifacts = {'requirements': 'requirements.json', 'matrix': 'requirement-matrix.json',
                 'frozen_facts': 'frozen-facts.json', 'summary': 'preparation-summary.json',
                 'dynamic_demands': 'dynamic-demands.json'}
    if (root / 'company-location.json').is_file():
        artifacts['company_location'] = 'company-location.json'
    if (root / 'historical-cases.json').is_file():
        artifacts['historical_cases'] = 'historical-cases.json'
    if external_lookup is not None:
        from .external_contacts import ARTIFACT
        artifacts['external_contact_lookup'] = ARTIFACT
    if discovery is not None:
        from .external_contacts import DISCOVERY_ARTIFACT
        artifacts['external_contact_discovery'] = DISCOVERY_ARTIFACT
    if catalog_lookup is not None:
        from .contact_catalog import ARTIFACT as CATALOG_ARTIFACT
        artifacts['external_contact_catalog'] = CATALOG_ARTIFACT
    if receptors is not None:
        from .fengtu_receptors import ARTIFACT as RECEPTOR_ARTIFACT
        artifacts['receptor_lookup'] = RECEPTOR_ARTIFACT
    # 快照复用 run：补查被关闭，产物由 service 从来源 run 复制到 root，仍需登记。
    for key, filename in (('receptor_lookup', 'receptor-lookup.json'),
                          ('external_contact_lookup', 'external-contact-lookup.json'),
                          ('external_contact_discovery', 'external-contact-discovery.json'),
                          ('external_contact_catalog', 'external-contact-catalog.json'),
                          ('company_location', 'company-location.json')):
        if key not in artifacts and (root / filename).is_file():
            artifacts[key] = filename
    dynamic_audit = {'stages': {result['stage_key']: {
        key: result.get(key) for key in ('stage_key', 'version', 'dynamic_status',
                                        'rejected', 'calls', 'applicability_issues')}
        for result in collected}, 'events': []}
    for result in collected:
        if result.get('dynamic_status') == 'unavailable':
            dynamic_audit['events'].append({'stage_key': result['stage_key'],
                'purpose': 'dynamic_demands', 'outcome': 'unavailable', 'reason': 'model_unavailable'})
    if getattr(request, 'supplement_facts', False) and model is None:
        dynamic_audit['events'].append({'purpose': 'supplement', 'outcome': 'unavailable',
                                        'reason': 'model_unavailable'})
    atomic_json(root / artifacts['dynamic_demands'], dynamic_audit)
    atomic_json(root / artifacts['requirements'], requirements)
    atomic_json(root / artifacts['matrix'], matches)
    atomic_json(root / artifacts['frozen_facts'], {**frozen, 'frozen_version': frozen_version})
    atomic_json(root / artifacts['summary'], summary)
    calls = [call for result in collected for call in result.get('calls', [])] + overlay.get('calls', [])
    # Every dynamic and supplement attempt is recorded; no credentials/prompts.
    (root / 'model-calls.jsonl').write_text(''.join(_json(call) + '\n' for call in calls), encoding='utf-8')
    return {'stages': stages, 'stage_instances': instances, 'frozen_version': frozen_version,
            'summary': summary, 'artifacts': artifacts, 'requirements': requirements,
            'matches': matches, 'overlay': overlay, 'historical_cases': historical_cases}
