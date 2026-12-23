"""Risk report P0: shared facts, executed calculations, retries and audit artifacts."""
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.generation.demands import collect_demands, load_catalog, merge_demands
from app.generation.demand_matching import match_demands
from app.generation.materials import generation_pack
from app.generation.orchestrator import build_query, generate_stage, GenerationOptions
from app.generation.stages import get_stage, load_requirements
from app.generation.weknora_client import AgentChatResult


def calculation(task_id, kind, collection, values, *, status='needs_review'):
    return {'id': 'calc-' + kind, 'task_id': task_id, 'kind': kind,
            'collection': collection, 'record_id': kind, 'engine_hash': 'engine-test',
            'revision': 'revision-test', 'blocked_inputs': {},
            'result': {'status': status, 'engine_status': 'computed', 'values': values}}


def pack_for(task_id='task-p0'):
    return {'task_id': task_id, 'enterprise_id': 'enterprise', 'enterprise_name': '测试企业',
            'document_type': 'risk_assessment', 'entities': [], 'review_required_facts': [],
            'evidence': [], 'calculations': {'entries': [
                calculation(task_id, 'accident_water', 'environmental_facilities',
                            {'capacity_sufficient': True, 'required_m3': 12}),
                calculation(task_id, 'leak', 'tanks', {'released_m3': 2}),
                dict(calculation(task_id, 'q', 'risk_assessments', {'q': .2, 'grade': 'Q0'}),
                     medium='air'),
                calculation(task_id, 'enterprise_risk', 'risk_assessments', {'grade': '一般'})]},
            'coverage_summary': {'reliable_for_absence': True}}


def collect(number, pack, *, derived_only=False):
    result = collect_demands(get_stage(number, 'risk_assessment'), '',
                             load_catalog('risk_assessment'), {'hits': []}, pack,
                             allow_dynamic=False)
    if derived_only:
        result['requirements'] = [r for r in result['requirements'] if r['kind'] == 'derived_value']
    return result


def preparation(number, pack):
    requirements = collect(number, pack, derived_only=True)['requirements']
    return {'readiness': 'draft_with_gaps', 'stage_key': f'{number:02d}',
            'frozen_version': 'test', 'requirements': requirements,
            'matches': match_demands(requirements, pack),
            'fact_view': {'text': json.dumps(pack, ensure_ascii=False)},
            'retrieval': {'response': {'status': 'ok', 'hits': []}}}


def answer(body, prepared, *, used=False):
    matches = {m['requirement_id']: m for m in prepared['matches']}
    rows = []
    for r in prepared['requirements']:
        ids = matches[r['id']]['fact_ids'] if used else []
        rows.append({'requirement_id': r['id'], 'disposition': 'used' if ids else 'gap',
                     'used_fact_ids': ids, 'used_evidence_ids': []})
    return body + '\n\n```demand-usage\n' + json.dumps(rows) + '\n```'


class RiskP0IntegrationTests(unittest.TestCase):
    def test_catalog_shared_substances_merge_across_chapters_three_and_seven(self):
        catalog = load_catalog('risk_assessment')
        wanted = {'assessment_id', 'medium', 'name', 'mass_t', 'threshold_t', 'basis', 'site', 'year'}
        rows = [r for r in catalog['stages']['03'] if r['object_type'] == 'risk_substances']
        self.assertEqual({r['property_key'] for r in rows}, wanted)
        for stage_rows in catalog['stages'].values():
            keys = [r['key'] for r in stage_rows]
            self.assertEqual(len(keys), len(set(keys)))
        merged = merge_demands([collect(3, {}), collect(7, {})])
        shared = [r for r in merged['requirements'] if r['object_type'] == 'risk_substances']
        self.assertEqual({r['property_key'] for r in shared}, wanted)
        self.assertTrue(all(r['stage_keys'] == ['03', '07'] for r in shared))

    def test_chapter_four_derived_demands_match_unscoped_calculations(self):
        pack = pack_for()
        # Explicit list-level binding must survive future entity-type additions.
        pack['entities'] = [{'entity_id': 'tank-1', 'entity_type': 'tank', 'name': '储罐', 'site_id': 'site'},
                            {'entity_id': 'facility-1', 'entity_type': 'facility', 'name': '事故池', 'site_id': 'site'}]
        reqs = collect(4, pack)['requirements']
        derived = [r for r in reqs if r['kind'] == 'derived_value']
        self.assertEqual({r['property_key'] for r in derived}, {'capacity_sufficient', 'released_m3'})
        self.assertTrue(all(r['object_selector'] == {} for r in derived))
        self.assertTrue(all(not any(v is not None for v in r['scope'].values()) for r in derived))
        matches = match_demands(derived, pack)
        self.assertEqual({fid for m in matches for fid in m['fact_ids']}, {'calc-accident_water', 'calc-leak'})
        self.assertTrue(all(m['status'] == 'partial' for m in matches))
        resources = [r for r in reqs if r['object_type'] == 'resources']
        self.assertEqual({r['property_key'] for r in resources},
                         {'name', 'category', 'quantity', 'unit', 'location', 'function', 'expiry_date', 'site', 'year'})

    def test_chapter_views_keep_substances_and_resources(self):
        pack = pack_for()
        for collection, value in [('risk_substances', '甲苯'), ('resources', '吸附棉')]:
            pack['entities'].append({'entity_id': collection, 'entity_type': collection, 'name': value})
            pack['review_required_facts'].append({
                'attribute_id': collection + '-name', 'entity_id': collection,
                'field_path': collection + '.name', 'evidence_ids': [collection + '-evidence'],
                'field': {'status': 'extracted', 'candidates': [
                    {'value': value, 'evidence_ids': [collection + '-evidence']}]}})
            pack['evidence'].append({'evidence_id': collection + '-evidence', 'quote': value})
        for number, field_path in [(3, 'risk_substances.name'), (7, 'risk_substances.name'), (4, 'resources.name')]:
            with self.subTest(number=number):
                view = generation_pack(pack, number)
                paths = {f.get('field_path') or f.get('path')
                         for f in view['review_required_facts'] + view['shared_facts']}
                self.assertIn(field_path, paths)

    def test_report_query_explicitly_allows_evaluation_gaps(self):
        stage = get_stage(7, 'risk_assessment')
        query = build_query(stage, load_requirements(stage), GenerationOptions(agent_id='test'))
        self.assertIn('【风险评估结论与缺项说明】', query)
        self.assertNotIn('人工复核', query)
        self.assertIn('不写审核或待核实类用语', query)
        self.assertIn('仅当没有冻结台账等级、只有源表Q<1结论时', query)
        self.assertIn('7.3', query)
        self.assertIn('风险物质、参数及结论须保留来源依据与可读定位', query)
        ordinary = get_stage(7)
        self.assertNotIn('【风险评估结论与缺项说明】',
                         build_query(ordinary, load_requirements(ordinary), GenerationOptions(agent_id='test')))

    def test_chapter_four_unused_calculation_retries_then_saves_issue(self):
        self._chapter_four_case(available=True, used=False, issue=True)

    def test_chapter_four_used_calculation_passes(self):
        self._chapter_four_case(available=True, used=True, issue=False)

    def test_chapter_four_missing_parameters_allows_qualitative_prose(self):
        self._chapter_four_case(available=False, used=False, issue=False)

    def test_seven_chapter_writer_checks_grades_usage_and_saved_quality_report(self):
        from app.config import Settings
        from app.generation.contracts import PlanRequest
        from app.generation.service import PlanWriter

        for wrong_grade, unused_water in [(False, False), (True, False), (False, True)]:
            with self.subTest(wrong_grade=wrong_grade, unused_water=unused_water), TemporaryDirectory() as tmp:
                task_id = str(uuid4())
                pack = pack_for(task_id)
                pack['entities'] = [{'entity_id': 'sub', 'entity_type': 'risk_substances', 'name': '甲苯'}]
                pack['review_required_facts'] = [{
                    'attribute_id': 'sub-name', 'entity_id': 'sub', 'field_path': 'risk_substances.name',
                    'evidence_ids': ['sub-evidence'],
                    'field': {'status': 'extracted', 'candidates': [{'value': '甲苯', 'evidence': [
                        {'evidence_id': 'sub-evidence', 'quote': '甲苯'}]}]}}]
                pack['evidence'] = [{'evidence_id': 'sub-evidence', 'quote': '甲苯'}]
                sources = {'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
                           'coverage': {'status': 'available', 'issues': []}, 'documents': [], 'version': 'test'}
                calls = []

                def chat(session, query, *args):
                    number = int(re.search(r'第 (\d+) 阶段', query)[1])
                    calls.append(number)
                    payload, _ = json.JSONDecoder().raw_decode(query.split('【冻结需求与企业证据】\n', 1)[1])
                    reqs = {r['id']: r for r in payload['requirements']}
                    usage = []
                    for row in payload['usage_contract']:
                        req = reqs[row['requirement_id']]
                        ids = row.get('allowed_fact_ids', []) if req['kind'] == 'derived_value' else []
                        if number == 4 and unused_water and req['property_key'] == 'capacity_sufficient':
                            ids = []
                        usage.append({'requirement_id': row['requirement_id'],
                                      'disposition': 'used' if ids else 'gap', 'used_fact_ids': ids,
                                      'used_evidence_ids': []})
                    body = f'〔章标题〕{number} 报告章节\n本章依据调查资料分析。〔正文〕'
                    if number == 3:
                        body += ('\n本章调查风险物质、最大存在量及来源依据。〔正文〕\n'
                                 '〔小节标题〕3.1.3 风险等级\n'
                                 '依据HJ 941-2018，按本次资料评价，企业风险等级为一般。〔正文〕')
                    elif number == 4:
                        body += ('\n〔节标题〕4.2 源强\n采用体积法，释放体积=容积×释放比例，'
                                 '参数2 m³与比例1，结果2 m³。〔正文〕\n'
                                 '〔小节标题〕4.2.3 事故废水源强分析\n【标准表：B-G3】\n'
                                 '本项目缺少消防设计流量参数，本次不代入计算。〔正文〕\n'
                                 '〔节标题〕4.3 事故水\n按事故水量平衡法校核，需求为12 m³，'
                                 '有效收集能力满足需求。〔正文〕')
                    elif number == 7:
                        grade = '较大' if wrong_grade else '一般'
                        body += ('\n〔节标题〕7.1 物质比值\n'
                                 '〔小节标题〕7.1.1 Q计算\n'
                                 '【标准表：B-G1】\n【标准表：B-G2】\nQ=0.2（Q0），'
                                 '按最大存在量与临界量的比值求和。〔正文〕\n'
                                 '〔节标题〕7.3 企业风险等级确定与调整\n'
                                 '〔小节标题〕7.3.1 风险等级确定\n'
                                 f'按HJ 941-2018依据本次评价资料计算，企业风险等级为{grade}，'
                                 '为本次评价结论。〔正文〕')
                    return AgentChatResult(answer=body + '\n\n```demand-usage\n' +
                                           json.dumps(usage) + '\n```', references=[])

                client = SimpleNamespace(create_session=lambda **kw: 'session', agent_chat=chat)
                settings = Settings(data_dir=Path(tmp), weknora_api_key='offline', weknora_agent_id='offline',
                                    weknora_risk_assessment_agent_id='risk-agent')
                with patch('app.generation.service.KnowledgeRepository.writing_pack', return_value=pack), \
                     patch('app.enterprise_facts.source_catalog.load_source_catalog', return_value=sources), \
                     patch('app.generation.preparation.retrieve', return_value={'status': 'ok', 'hits': []}), \
                     patch('app.generation.service.WeKnoraClient', return_value=client), \
                     patch('app.generation.service.generate_run_figures', return_value={'figures': []}), \
                     patch('app.generation.service.attach_task_sources', side_effect=lambda text, figures, **kw: figures):
                    result = PlanWriter(settings, extraction_model_factory=lambda: None).generate(PlanRequest(
                        title='测试企业风险评估', document_type='risk_assessment', facts_task_id=task_id,
                        supplement_facts=False, supplement_external_receptors=False))
                self.assertEqual(result['status'], 'draft')
                self.assertEqual(len(result['stages']), 7)
                self.assertTrue(all(s['status'] == 'draft' for s in result['stages']))
                self.assertEqual(calls.count(7), 2 if wrong_grade else 1)
                self.assertEqual(calls.count(4), 2 if unused_water else 1)
                root = Path(tmp) / 'plans' / result['run_id']
                report = json.loads((root / 'quality-report.json').read_text(encoding='utf-8'))
                expected = {7} if wrong_grade else {4} if unused_water else set()
                self.assertEqual({r['number'] for r in report.get('saved_with_issues', [])}, expected)
                self.assertEqual({s['number'] for s in result['stages'] if s.get('saved_with_issues')}, expected)
                matrix = json.loads((root / 'requirement-matrix.json').read_text(encoding='utf-8'))
                frozen = json.loads((root / 'frozen-facts.json').read_text(encoding='utf-8'))
                derived_ids = {r['id'] for r in frozen['requirements']
                               if r['kind'] == 'derived_value' and '04' in r['stage_keys']}
                derived_matches = [m for m in matrix if m['requirement_id'] in derived_ids]
                self.assertEqual(len(derived_matches), 2)
                self.assertEqual({fid for m in derived_matches for fid in m['fact_ids']},
                                 {'calc-accident_water', 'calc-leak'})
                self.assertTrue(all(m['status'] == 'partial' for m in derived_matches))
                substance = [r for r in frozen['requirements'] if r['object_type'] == 'risk_substances']
                self.assertTrue(substance)
                self.assertTrue(all(r['stage_keys'] == ['03', '07'] for r in substance))
                chapter3 = json.loads((root / 'preparation' / '03.json').read_text(encoding='utf-8'))
                self.assertIn('甲苯', chapter3['fact_view']['text'])
                chapter3_text = (root / 'stages' / result['stages'][2]['file']).read_text(encoding='utf-8')
                self.assertNotRegex(chapter3_text, r'[QME]\s*=|[QME][0-9]')
                usage_paths = list((root / 'stages' / 'demand-usage').glob('*.json'))
                self.assertEqual(len(usage_paths), 7 + bool(wrong_grade) + bool(unused_water))
                for path in usage_paths:
                    audit = json.loads(path.read_text(encoding='utf-8'))
                    self.assertFalse(audit['errors'])
                    self.assertTrue(audit['requirement_results'])

    def _chapter_four_case(self, *, available, used, issue):
        pack = pack_for()
        if not available:
            for entry in pack['calculations']['entries'][:2]:
                entry['blocked_inputs'] = {'duration': 'missing'}
                entry['result'] = {'status': 'missing_parameters', 'missing_parameters': ['duration']}
        prepared = preparation(4, pack)
        queries = []
        def chat(session, query, *args):
            queries.append(query)
            return AgentChatResult(answer=answer(
                '〔章标题〕4 后果分析\n缺少持续时间，无法量化，按已有途径进行定性分析。〔正文〕',
                prepared, used=used), references=[])
        client = SimpleNamespace(create_session=lambda **kw: 'session', agent_chat=chat)
        with TemporaryDirectory() as tmp:
            result = generate_stage(client, get_stage(4, 'risk_assessment'),
                                    GenerationOptions(agent_id='test', fact_view=pack),
                                    output_dir=Path(tmp) / 'stages', prepared=prepared)
            self.assertEqual(bool(result.saved_with_issues), issue)
            self.assertEqual(len(queries), 2 if issue else 1)
            if issue:
                self.assertIn('计算ID', result.saved_with_issues)
                self.assertIn('【校验退回】', queries[-1])
            self.assertNotIn('demand-usage', result.text)
            self.assertGreater(queries[-1].rfind('【风险评估结论与缺项说明】'),
                               queries[-1].rfind('【冻结需求与企业证据】'))
            records = list((Path(tmp) / 'stages' / 'demand-usage').glob('*.json'))
            self.assertEqual(len(records), 2 if issue else 1)
            rows = json.loads(records[-1].read_text(encoding='utf-8'))['requirement_results']
            self.assertTrue(rows)
            self.assertTrue(all(r['disposition'] == ('used' if used else 'gap') for r in rows))


if __name__ == '__main__':
    unittest.main()
