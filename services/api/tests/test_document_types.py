"""The document registry is the single place that defines a report type."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from pydantic import ValidationError

from app.document_types import (
    DOCUMENT_TYPES, DocumentTypeSpec, Stage, get_spec, kb_stage_for, stage_for)
from app.generation.contracts import PlanRequest
from app.generation.shared_artifacts import DocumentArtifacts


class RegistryTests(unittest.TestCase):
    def test_registered_types_have_stages_and_requirement_files(self):
        self.assertEqual(list(DOCUMENT_TYPES),
                         ['emergency_plan', 'risk_assessment', 'compilation_notes',
                          'resource_survey'])
        plan = get_spec('emergency_plan')
        risk = get_spec('risk_assessment')
        notes = get_spec('compilation_notes')
        survey = get_spec('resource_survey')
        self.assertEqual(len(plan.stages), 13)
        self.assertEqual(len(risk.stages), 7)
        self.assertEqual(len(notes.stages), 7)
        self.assertEqual(len(survey.stages), 7)
        for spec in (plan, risk, notes, survey):
            self.assertTrue(spec.catalog_path.is_file())
        for spec in (plan, risk, notes, survey):
            for stage in spec.stages:
                self.assertTrue((spec.requirements_dir / stage.file).is_file(),
                                f'{spec.key} 缺少需求文档 {stage.file}')
                self.assertEqual(stage.document_type, spec.key)
        self.assertEqual(plan.contact_roster_stages, (8,))
        self.assertEqual(risk.contact_roster_stages, (3,))
        self.assertEqual(risk.web_case_stages, (4,))
        self.assertTrue(risk.contact_catalog)
        self.assertIn('external_contacts', risk.collections[3])
        self.assertEqual(notes.catalog_path.name, 'catalog-v1.json')
        self.assertEqual([s.name for s in notes.stages], [
            '企业基本情况与编制缘由', '环境应急预案编制过程概述',
            '环境应急预案编制重点内容说明', '征求意见及采纳情况说明',
            '预案内部审核发现的问题及整改', '演练暴露问题及解决措施',
            '环境应急预案评审情况说明'])
        self.assertEqual(notes.agent_field, 'weknora_compilation_notes_agent_id')
        self.assertEqual(notes.template_field, 'v8_compilation_notes_template_docx')
        self.assertEqual(notes.render_profile, 'v8-compilation-notes')
        self.assertIsNone(notes.artifacts.legal_basis)
        self.assertIsNone(notes.artifacts.basic_info)
        self.assertEqual(notes.calculation_mode, 'ledger')
        self.assertEqual(notes.full_calculation_stages, (3,))
        self.assertEqual(notes.table_numbering, 'flat')
        self.assertEqual(notes.kb_stage_alias, {1: 0, 7: 1})
        self.assertEqual(kb_stage_for('compilation_notes', 1), 0)
        self.assertEqual(kb_stage_for('compilation_notes', 2), 2)
        self.assertEqual(kb_stage_for('compilation_notes', 7), 1)
        self.assertEqual(kb_stage_for('compilation_notes', 4), 4)
        self.assertEqual(plan.table_numbering, 'section')
        self.assertFalse(notes.allow_legacy)
        self.assertTrue(notes.require_ordered_stages)
        self.assertFalse(notes.allow_directions)
        self.assertFalse(notes.allow_external_contacts)
        self.assertTrue(notes.normalize_export_headings)
        self.assertFalse(notes.normalize_table_captions)
        self.assertEqual(set(notes.collections), set(range(1, 8)))

        self.assertEqual(survey.catalog_path.name, 'catalog-v1.json')
        self.assertEqual([s.name for s in survey.stages], [
            '环境应急资源调查工作的目的', '公司环境应急救援工作的开展情况',
            '存在的问题', '公司内部救援资源', '外部救援资源',
            '应急资源调查结论', '应急物资维护更新管理制度'])
        self.assertEqual([s.display_number for s in survey.stages[:6]],
                         [1, 2, 3, 4, 5, 6])
        self.assertFalse(any(s.unnumbered for s in survey.stages))
        self.assertEqual([s.number for s in survey.stages if s.appendix], [7])
        self.assertIsNone(survey.stages[6].display_number)
        self.assertEqual(survey.agent_field, 'weknora_resource_survey_agent_id')
        self.assertEqual(survey.agent_env, 'WEKNORA_RESOURCE_SURVEY_AGENT_ID')
        self.assertEqual(survey.template_field, 'v8_resource_survey_template_docx')
        self.assertEqual(survey.template_env, 'V8_RESOURCE_SURVEY_TEMPLATE_DOCX')
        self.assertEqual(survey.template_default,
                         'templates/v8-resource-survey-template.docx')
        self.assertEqual(survey.render_profile, 'v8-resource-survey')
        self.assertIsNone(survey.artifacts.legal_basis)
        self.assertIsNone(survey.artifacts.basic_info)
        self.assertEqual(survey.owner_stages, (5,))
        self.assertEqual(survey.contact_roster_stages, (5,))
        self.assertTrue(survey.contact_catalog)
        self.assertEqual(survey.kb_stage_alias, {})
        self.assertEqual(kb_stage_for('resource_survey', 1), 1)
        self.assertEqual(kb_stage_for('resource_survey', 5), 5)
        self.assertEqual(survey.table_numbering, 'section')
        self.assertFalse(survey.allow_legacy)
        self.assertTrue(survey.require_ordered_stages)
        self.assertFalse(survey.allow_directions)
        self.assertTrue(survey.allow_external_contacts)
        self.assertFalse(survey.allow_external_receptors)
        self.assertTrue(survey.normalize_export_headings)
        self.assertTrue(survey.normalize_table_captions)
        self.assertTrue(survey.title_without_company)
        self.assertTrue(survey.fill_compilation_date)
        self.assertTrue(survey.include_toc)
        self.assertEqual(set(survey.collections), set(range(1, 8)))
        self.assertEqual(set(survey.source_topics), set(range(1, 8)))
        self.assertIn('external_contacts', survey.collections[5])
        self.assertIsNotNone(survey.default_source_topics)

        from app.generation.demands import load_catalog
        catalog = load_catalog('resource_survey')
        self.assertEqual(catalog['version'], 'resource-survey-catalog-v1')
        self.assertEqual(set(catalog['stages']), {f'{n:02d}' for n in range(1, 8)})
        roster = [entry for entry in catalog['stages']['05']
                  if (entry.get('quantity_scope') == 'roster')]
        self.assertEqual({entry['property_key'] for entry in roster},
                         {'name', 'phone'})
        self.assertTrue(all(entry.get('list_level') for entry in roster))
        for number, entries in catalog['stages'].items():
            stage = stage_for('resource_survey', int(number))
            for entry in entries:
                self.assertEqual(entry['source_document'], stage.file)

    def test_stage_and_kb_lookup_are_registry_driven(self):
        self.assertEqual(stage_for('emergency_plan', 12).board, '专项')
        self.assertEqual(stage_for('risk_assessment', 7).name, '第七章 企业突发环境事件风险等级')
        self.assertEqual(kb_stage_for('risk_assessment', 2), 1)
        self.assertEqual(kb_stage_for('risk_assessment', 3), 3)
        self.assertEqual(kb_stage_for('emergency_plan', 2), 2)

    def test_unknown_type_is_rejected(self):
        with self.assertRaises(KeyError):
            get_spec('not_registered')

    def test_legal_knowledge_base_group_follows_registry_aliases(self):
        from app.config import Settings
        settings = Settings(weknora_knowledge_base_ids=('case',),
                            weknora_chapter1_knowledge_base_ids=('legal',))
        for document_type, number in (
                ('emergency_plan', 1), ('risk_assessment', 2),
                ('compilation_notes', 7), ('resource_survey', 1)):
            with self.subTest(document_type=document_type, stage=number):
                kb_stage = kb_stage_for(document_type, number)
                case, legal = settings.knowledge_base_groups_for_stage(kb_stage)
                self.assertEqual(case, ('case',))
                self.assertEqual(legal, ('legal',))
                self.assertEqual(settings.knowledge_base_ids_for_stage(kb_stage),
                                 ('case', 'legal'))
        for document_type, number in (
                ('emergency_plan', 2), ('risk_assessment', 3),
                ('compilation_notes', 1), ('compilation_notes', 2),
                ('compilation_notes', 3), ('compilation_notes', 4),
                ('compilation_notes', 5), ('compilation_notes', 6),
                ('resource_survey', 2), ('resource_survey', 3),
                ('resource_survey', 4), ('resource_survey', 5),
                ('resource_survey', 6), ('resource_survey', 7)):
            with self.subTest(document_type=document_type, stage=number):
                _, legal = settings.knowledge_base_groups_for_stage(
                    kb_stage_for(document_type, number))
                self.assertEqual(legal, ())


class RequestDefaultsTests(unittest.TestCase):
    def test_default_stage_list_comes_from_the_registry(self):
        plan = PlanRequest(title='预案', facts_task_id=uuid4())
        risk = PlanRequest(title='风险', facts_task_id=uuid4(),
                           document_type='risk_assessment')
        self.assertEqual(plan.stages, list(range(1, 14)))
        self.assertEqual(risk.stages, list(range(1, 8)))
        self.assertTrue(plan.supplement_external_contacts)
        self.assertTrue(risk.supplement_external_contacts)
        self.assertFalse(plan.supplement_historical_cases)
        self.assertTrue(risk.supplement_historical_cases)
        no_case_stage = PlanRequest(title='风险', facts_task_id=uuid4(),
                                    document_type='risk_assessment', stages=[1, 2, 3])
        self.assertFalse(no_case_stage.supplement_historical_cases)

    def test_unknown_type_is_a_validation_error(self):
        with self.assertRaises(ValidationError):
            PlanRequest(title='未知', facts_task_id=uuid4(), document_type='not_registered')

    def test_compilation_notes_defaults_follow_the_registry(self):
        notes = PlanRequest(title='编制说明', facts_task_id=uuid4(),
                            document_type='compilation_notes')
        self.assertEqual(notes.stages, [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(notes.generation_mode, 'task')
        self.assertTrue(notes.demand_driven)
        self.assertFalse(notes.supplement_external_contacts)
        self.assertFalse(notes.supplement_historical_cases)
        self.assertEqual(notes.directions, [])

    def test_compilation_notes_rejects_legacy_directions_and_unordered_stages(self):
        task_id = uuid4()
        with self.assertRaises(ValidationError):
            PlanRequest(title='编制说明', facts_task_id=task_id,
                        document_type='compilation_notes', generation_mode='legacy')
        with self.assertRaises(ValidationError):
            PlanRequest(title='编制说明', facts_task_id=task_id,
                        document_type='compilation_notes', directions=['大气污染'])
        with self.assertRaises(ValidationError):
            PlanRequest(title='编制说明', facts_task_id=task_id,
                        document_type='compilation_notes', stages=[2, 1])

    def test_resource_survey_defaults_follow_the_registry(self):
        survey = PlanRequest(title='资源调查报告', facts_task_id=uuid4(),
                             document_type='resource_survey')
        self.assertEqual(survey.stages, [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(survey.generation_mode, 'task')
        self.assertTrue(survey.demand_driven)
        self.assertTrue(survey.supplement_external_contacts)
        self.assertFalse(survey.supplement_external_receptors)
        self.assertFalse(survey.supplement_historical_cases)
        self.assertEqual(survey.directions, [])
        task_id = uuid4()
        with self.assertRaises(ValidationError):
            PlanRequest(title='资源调查报告', facts_task_id=task_id,
                        document_type='resource_survey', generation_mode='legacy')
        with self.assertRaises(ValidationError):
            PlanRequest(title='资源调查报告', facts_task_id=task_id,
                        document_type='resource_survey', directions=['大气污染'])
        with self.assertRaises(ValidationError):
            PlanRequest(title='资源调查报告', facts_task_id=task_id,
                        document_type='resource_survey', stages=[2, 1])
        with self.assertRaises(ValidationError):
            PlanRequest(title='资源调查报告', facts_task_id=task_id,
                        document_type='resource_survey', supplement_external_receptors=True)

    def test_stage_out_of_range_is_a_validation_error(self):
        with self.assertRaises(ValidationError):
            PlanRequest(title='风险', facts_task_id=uuid4(),
                        document_type='risk_assessment', stages=[8])
        with self.assertRaises(ValidationError):
            PlanRequest(title='编制说明', facts_task_id=uuid4(),
                        document_type='compilation_notes', stages=[8])


class ThirdTypeDryRunTests(unittest.TestCase):
    """A third isomorphic report needs registry data, not pipeline code."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        directory = Path(self.tmp.name)
        (directory / '阶段01_演示_需求文档.md').write_text(
            '1.1 演示要求\n只写演示内容。', encoding='utf-8')
        (directory / 'catalog-v1.json').write_text(
            json.dumps({'version': 'demo-v1', 'stages': {'01': []}}),
            encoding='utf-8')
        self.spec = DocumentTypeSpec(
            key='demo_report',
            label='演示报告',
            stages=(Stage(1, '第一章 演示', '阶段01_演示_需求文档.md', '演示',
                          document_type='demo_report'),),
            requirements_dir=directory,
            catalog_path=directory / 'catalog-v1.json',
            agent_field='weknora_agent_id',
            agent_env='WEKNORA_AGENT_ID',
            template_field='v8_template_docx',
            template_env='V8_TEMPLATE_DOCX',
            render_profile='v8',
            artifacts=DocumentArtifacts(),
            collections={1: frozenset({'company'})},
            source_topics={1: frozenset({'企业概况'})},
            owner_stages=(1,),
        )
        DOCUMENT_TYPES['demo_report'] = self.spec

    def tearDown(self):
        DOCUMENT_TYPES.pop('demo_report', None)
        self.tmp.cleanup()

    def test_request_stages_requirements_and_catalog_come_from_registry(self):
        request = PlanRequest(title='演示报告', facts_task_id=uuid4(),
                              document_type='demo_report')
        self.assertEqual(request.stages, [1])
        self.assertEqual(stage_for('demo_report', 1).name, '第一章 演示')
        from app.generation.stages import load_requirements
        self.assertIn('1.1 演示要求', load_requirements(stage_for('demo_report', 1)))
        from app.generation.demands import load_catalog
        self.assertEqual(load_catalog('demo_report')['version'], 'demo-v1')

    def test_full_service_dry_run_writes_a_draft_without_pipeline_changes(self):
        from app.config import Settings
        from app.generation.service import PlanWriter

        task_id = str(uuid4())
        pack = {'task_id': task_id, 'enterprise_id': 'enterprise',
                'enterprise_name': '测试企业', 'review_required_facts': [],
                'entities': [], 'evidence': [], 'calculations': {'entries': []},
                'coverage_summary': {'reliable_for_absence': True}}
        sources = {'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
                   'coverage': {'status': 'available', 'issues': []},
                   'documents': [], 'version': 'test'}
        captured = []

        def write_stage(client, stage, options, *, output_dir, prepared, **kwargs):
            self.assertEqual(stage.document_type, 'demo_report')
            captured.append(stage)
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f'阶段{stage.number:02d}_{stage.name}_v1.md'
            text = f'〔章标题〕{stage.number} {stage.name.split(" ", 1)[1]}\n演示内容〔正文〕'
            path.write_text(text, encoding='utf-8')
            return SimpleNamespace(path=path, text=text, references=[],
                                   session_id='test', retrieval={}, onsite_path=None)

        with TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), weknora_api_key='offline',
                                weknora_agent_id='offline')
            with mock.patch('app.generation.service.KnowledgeRepository.writing_pack',
                            return_value=pack), \
                 mock.patch('app.enterprise_facts.source_catalog.load_source_catalog',
                            return_value=sources), \
                 mock.patch('app.generation.preparation.retrieve',
                            return_value={'status': 'ok', 'hits': []}), \
                 mock.patch('app.generation.service.generate_stage',
                            side_effect=write_stage), \
                 mock.patch('app.generation.service.generate_run_figures',
                            return_value={'figures': []}), \
                 mock.patch('app.generation.service.attach_task_sources',
                            side_effect=lambda text, figures, **kw: figures):
                result = PlanWriter(settings, extraction_model_factory=lambda: None).generate(
                    PlanRequest(title='演示报告', facts_task_id=task_id,
                                document_type='demo_report',
                                supplement_facts=False,
                                supplement_external_contacts=False,
                                supplement_external_receptors=False))

            self.assertEqual(result['status'], 'draft')
            self.assertEqual(result['document_type'], 'demo_report')
            self.assertEqual(len(captured), 1)
            root = Path(tmp) / 'plans' / result['run_id']
            manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['document_type'], 'demo_report')
            self.assertTrue((root / 'plan.md').is_file())


class TableNumberingTests(unittest.TestCase):
    def test_compilation_notes_keep_flat_table_numbers(self):
        from app.generation.orchestrator import GenerationOptions, renumber_stage_tables
        stage = stage_for('compilation_notes', 3)
        text = '\n'.join([
            '〔章标题〕3 征求意见及采纳情况说明',
            '表3 环境应急预案意见调查表〔表题〕',
            '| 序号 | 问题 |',
            '| --- | --- |',
            '| 1 | 是否了解 |',
            '表4 环境应急预案编制意见汇总表〔表题〕',
            '| 项目 | 人数 |',
            '| --- | --- |',
            '| 总人数 | 10 |',
            '正文引用表3和表4。',
        ])
        result = renumber_stage_tables(text, stage, [], GenerationOptions(agent_id='test'))
        self.assertEqual(result, text)

    def test_emergency_plan_still_renumbers_by_section(self):
        from app.generation.orchestrator import GenerationOptions, renumber_stage_tables
        stage = stage_for('emergency_plan', 2)
        text = '\n'.join([
            '〔章标题〕2 基本情况',
            '〔节标题〕2.1 企业概况',
            '表2 企业基本情况表〔表题〕',
            '| 项目 | 内容 |',
            '| --- | --- |',
            '| 名称 | 测试企业 |',
        ])
        result = renumber_stage_tables(text, stage, [], GenerationOptions(agent_id='test'))
        self.assertIn('表2.1-1 企业基本情况表〔表题〕', result)


class AppendixHeadingTests(unittest.TestCase):
    def test_resource_survey_appendix_heading_has_no_chapter_number(self):
        from app.generation.orchestrator import normalize_chapter_heading
        stage = stage_for('resource_survey', 7)
        for raw in (
                '## 7 应急物资维护更新管理制度\n正文',
                '第七章 应急物资维护更新管理制度\n正文',
                '附件 应急物资维护更新管理制度\n正文',
                '〔章标题〕附件 应急物资维护更新管理制度\n正文'):
            with self.subTest(raw=raw.splitlines()[0]):
                result = normalize_chapter_heading(raw, stage)
                self.assertEqual(result.splitlines()[0],
                                 '〔章标题〕附件 应急物资维护更新管理制度')
                self.assertEqual(result.splitlines()[1], '正文')

    def test_numbered_chapters_keep_their_numbers(self):
        from app.generation.orchestrator import normalize_chapter_heading
        stage = stage_for('resource_survey', 4)
        result = normalize_chapter_heading('## 4 公司内部救援资源\n正文', stage)
        self.assertEqual(result.splitlines()[0], '〔章标题〕4 公司内部救援资源')
        figure = stage_for('emergency_plan', 11)
        result = normalize_chapter_heading('## 附图\n正文', figure)
        self.assertEqual(result.splitlines()[0], '〔章标题〕附图')


if __name__ == '__main__':
    unittest.main()
