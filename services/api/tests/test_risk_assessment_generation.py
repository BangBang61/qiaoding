"""Risk reports use the evidence pipeline without emergency-plan chapter rules."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from pydantic import ValidationError
from app.generation.contracts import PlanRequest
from app.generation.stages import get_stage, load_requirements
from app.generation.demands import load_catalog, collect_demands
from app.generation.orchestrator import build_query, GenerationOptions


class RiskReportTests(unittest.TestCase):
    def test_risk_legal_retrieval_uses_risk_report_and_current_chapter(self):
        from app.generation.retrieval import retrieve, retrieval_prompt
        from types import SimpleNamespace
        audit = retrieve(SimpleNamespace(search_knowledge=lambda *args, **kwargs: []),
                         get_stage(2, 'risk_assessment'), '', ['case'], legal_kb_ids=['legal'])
        self.assertIn('风险评估报告', audit['query'])
        self.assertNotIn('应急预案', audit['legal_query'])
        self.assertNotIn('第一章', retrieval_prompt(audit))
        self.assertNotIn('1.1', retrieval_prompt(audit))

    def test_risk_writer_uses_generic_evidence_checks_for_chapters_three_and_seven(self):
        from app.generation.orchestrator import generate_stage
        from app.generation.weknora_client import AgentChatResult
        from types import SimpleNamespace
        prepared = {'readiness': 'draft_with_gaps', 'frozen_version': 'test', 'requirements': [], 'matches': [],
                    'fact_view': {'text': json.dumps({'task_id': 'task', 'evidence': []})},
                    'retrieval': {'response': {'status': 'ok', 'hits': []}}}
        from app.generation.demand_matching import match_demands
        prepared['requirements'] = collect_demands(get_stage(1, 'risk_assessment'), '',
            load_catalog('risk_assessment'), {'hits': []}, {'entities': []}, allow_dynamic=False)['requirements']
        prepared['matches'] = match_demands(prepared['requirements'], {})
        usage = json.dumps([{'requirement_id': r['id'], 'disposition': 'gap'} for r in prepared['requirements']])
        answers = []
        def chat(session, query, *args):
            if '第 3 阶段' in query:
                section = '〔节标题〕3.1.3 风险等级\n资料不足，风险等级待补充。\n'
            elif '第 7 阶段' in query:
                section = '〔节标题〕7.3 企业突发环境事件风险等级确定与调整\n'
            else:
                section = ''
            return AgentChatResult(answer='〔章标题〕报告章节\n' + section +
                                   '资料不足，风险等级待补充。〔正文〕\n\n```demand-usage\n' +
                                   usage + '\n```', references=[])
        client = SimpleNamespace(create_session=lambda **kw: 'session', agent_chat=chat)
        with TemporaryDirectory() as tmp, patch('app.generation.profiles.emergency_plan.chapter3_issue', side_effect=AssertionError('预案专用校验不得调用')):
            for n in (3, 7):
                result = generate_stage(client, get_stage(n, 'risk_assessment'), GenerationOptions(agent_id='test'),
                                        output_dir=Path(tmp) / 'stages', prepared=prepared)
                self.assertIsNone(result.saved_with_issues)
                self.assertNotIn('demand-usage', result.text)
                self.assertIn(str(n), result.path.name)
                answers.append(result.text)
        self.assertIn('资料准备与环境风险识别', answers[0])
        self.assertIn('企业突发环境事件风险等级', answers[1])

    def test_grade_demands_bind_to_calculation_ledger(self):
        catalog = load_catalog('risk_assessment')
        derived = [r for r in catalog['stages']['07'] if r['kind'] == 'derived_value']
        self.assertEqual({r['property_key'] for r in derived}, {'q', 'm_score', 'e_grade', 'grade'})
        self.assertTrue(all(r['object_type'] == 'risk' for r in derived))

    def test_real_preparation_and_writer_save_seven_frozen_chapters(self):
        from app.config import Settings
        from app.generation.service import PlanWriter
        from types import SimpleNamespace
        task_id = str(uuid4())
        pack = {'task_id': task_id, 'enterprise_id': 'enterprise', 'enterprise_name': '测试企业',
                'review_required_facts': [], 'entities': [], 'evidence': [], 'calculations': {'entries': []},
                'coverage_summary': {'reliable_for_absence': True}}
        sources = {'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
                   'coverage': {'status': 'available', 'issues': []}, 'documents': [], 'version': 'test'}
        captured = []
        def write_stage(client, stage, options, *, output_dir, prepared, **kwargs):
            self.assertEqual(options.agent_id, 'risk-agent')
            captured.append((stage, options.fact_view, options.prior_context))
            self.assertNotEqual(prepared['readiness'], 'blocked')
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f'阶段{stage.number:02d}_{stage.name}_v1.md'
            text = f'〔章标题〕{stage.number} {stage.name.split(" ", 1)[1]}\n测试内容〔正文〕'
            path.write_text(text, encoding='utf-8')
            return SimpleNamespace(path=path, text=text, references=[], session_id='test', retrieval={}, onsite_path=None)
        with TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), weknora_api_key='offline', weknora_agent_id='offline',
                                weknora_risk_assessment_agent_id='risk-agent')
            with patch('app.generation.service.KnowledgeRepository.writing_pack', return_value=pack), \
                 patch('app.enterprise_facts.source_catalog.load_source_catalog', return_value=sources), \
                 patch('app.generation.preparation.retrieve', return_value={'status': 'ok', 'hits': []}), \
                 patch('app.generation.service.generate_stage', side_effect=write_stage), \
                 patch('app.generation.service.generate_run_figures', return_value={'figures': []}), \
                 patch('app.generation.service.attach_task_sources', side_effect=lambda text, figures, **kw: figures):
                result = PlanWriter(settings, extraction_model_factory=lambda: None).generate(PlanRequest(
                    title='测试企业风险评估', document_type='risk_assessment', facts_task_id=task_id,
                    supplement_facts=False, supplement_external_receptors=False))
            self.assertEqual(result['status'], 'draft')
            self.assertEqual(len(captured), 7)
            self.assertTrue(all(s.document_type == 'risk_assessment' for s, _, _ in captured))
            self.assertTrue(captured[-1][2])
            root = Path(tmp) / 'plans' / result['run_id']
            frozen = json.loads((root / 'frozen-facts.json').read_text(encoding='utf-8'))
            self.assertEqual(frozen['document_type'], 'risk_assessment')
            self.assertTrue((root / 'requirement-matrix.json').is_file())
            self.assertFalse(result['can_finalize'])
            from app.generation.regenerate import _prepare_options
            with patch('app.generation.regenerate.KnowledgeRepository.writing_pack', side_effect=AssertionError('必须复用冻结事实')):
                stage, _, options, chapter, frozen_pack, _, _ = _prepare_options(settings, root, result,
                    PlanRequest.model_validate_json((root / 'request.json').read_text(encoding='utf-8')),
                    result['stages'], 3, '细化调查', '现有正文')
            self.assertEqual(options.agent_id, 'risk-agent')
            self.assertEqual(stage.document_type, 'risk_assessment')
            self.assertNotIn('frozen_basis', chapter)
            self.assertEqual(frozen_pack['document_type'], 'risk_assessment')
            self.assertTrue(options.prior_context)
            from app.generation.resume import resume_plan
            from app.storage import atomic_json
            result['stages'][-1]['status'] = 'failed'
            (root / 'stages' / result['stages'][-1]['file']).unlink()
            atomic_json(root / 'manifest.json', result)
            with patch('app.generation.resume.KnowledgeRepository.writing_pack', side_effect=AssertionError('续跑必须使用冻结事实')), \
                 patch('app.generation.resume.generate_stage', side_effect=write_stage):
                resumed = resume_plan(settings, result['run_id'], client=SimpleNamespace())
            self.assertEqual(resumed['status'], 'draft')
            self.assertEqual(captured[-1][0].document_type, 'risk_assessment')
            self.assertEqual(captured[-1][0].number, 7)

    def test_risk_preface_view_keeps_only_company_name(self):
        """第一章前言只拿企业名称；地址、项目、人员等不得进入事实视图。"""
        from app.generation.materials import generation_pack

        def attr(attribute_id, path, value, entity_id):
            return {'attribute_id': attribute_id, 'entity_id': entity_id,
                    'field_path': path, 'evidence_ids': [f'ev-{attribute_id}'],
                    'field': {'status': 'resolved', 'value': value}}

        pack = {
            'task_id': 'task', 'document_type': 'risk_assessment', 'enterprise_name': '测试企业',
            'review_required_facts': [
                attr('name', 'company.name', '测试企业', 'company-1'),
                attr('address', 'company.address', '测试地址', 'company-1'),
                attr('project', 'projects.name', '测试项目', 'project-1')],
            'review_required_relations': [
                {'relation_id': 'r1', 'subject_id': 'company-1', 'object_id': 'person-1',
                 'evidence_ids': ['ev-person']}],
            'entities': [
                {'entity_id': 'company-1', 'entity_type': 'enterprise', 'name': '测试企业'},
                {'entity_id': 'project-1', 'entity_type': 'projects', 'name': '测试项目'},
                {'entity_id': 'person-1', 'entity_type': 'emergency_people', 'name': '张三'}],
            'evidence': [
                {'evidence_id': f'ev-{key}', 'quote': value}
                for key, value in [('name', '测试企业'), ('address', '测试地址'),
                                   ('project', '测试项目'), ('person', '张三')]]
                        + [{'evidence_id': 'ev-person', 'quote': '张三'}],
            'source_materials': [{'material_id': 'm1', 'kind': 'paragraph', 'topics': ['企业概况'],
                                  'subject_id': 'company-1', 'text': '测试地址 测试项目',
                                  'evidence': [{'document_id': 'doc-1', 'filename': '测试.docx',
                                                'parser_version': 'v1', 'section_path': ['企业概况'],
                                                'block_id': 'b1', 'start': 0, 'end': 4,
                                                'quote': '测试地址'}]}],
            'calculations': {'entries': []},
            'coverage_summary': {'reliable_for_absence': True},
        }
        requirements = collect_demands(
            get_stage(1, 'risk_assessment'), '', load_catalog('risk_assessment'),
            {'hits': []}, pack, allow_dynamic=False)['requirements']
        view = generation_pack(pack, 1, requirement_ids={r['id'] for r in requirements},
                               overlay={'requirements': requirements})
        self.assertEqual({r['path'] for r in view['review_required_facts']}, {'company.name'})
        self.assertEqual({r['path'] for r in view['shared_facts']}, {'company.name'})
        self.assertEqual([row[0] for row in view['fact_digest']], ['company.name'])
        self.assertEqual(view['source_materials'], [])
        self.assertEqual(view['source_material_index'], [])
        self.assertEqual(set(view['presence_index']), {'company.name'})
        self.assertEqual({e['entity_type'] for e in view['entities']}, {'enterprise'})

    def test_stray_chapter_tag_in_prose_does_not_create_a_second_heading(self):
        from app.generation.orchestrator import normalize_chapter_heading
        stage = get_stage(7, 'risk_assessment')
        text = ('〔章标题〕7 企业突发环境事件风险等级\n\n'
                '本次评价对象为厂区，涉气、涉水分别计算，不合并、不拼接。〔章标题〕\n\n'
                '### 7.1 突发大气环境事件风险分级〔节标题〕\n')
        output = normalize_chapter_heading(text, stage)
        self.assertEqual(output.count('〔章标题〕7 企业突发环境事件风险等级'), 1)
        self.assertIn('涉气、涉水分别计算，不合并、不拼接。', output)
        self.assertNotIn('不合并、不拼接。\n〔章标题〕', output)

    def test_markdown_chapter_heading_with_suffix_tag_is_normalized(self):
        from app.generation.orchestrator import normalize_chapter_heading
        stage = get_stage(7, 'risk_assessment')
        output = normalize_chapter_heading(
            '## 第七章 企业突发环境事件风险等级〔章标题〕\n正文。\n', stage)
        self.assertEqual(output.splitlines()[0], '〔章标题〕7 企业突发环境事件风险等级')
        self.assertEqual(output.splitlines()[1], '正文。')

    def test_risk_export_and_stage_api_use_report_configuration(self):
        from app.generation.api import stages, render_document
        from app.config import Settings
        from docx import Document
        from io import BytesIO
        self.assertEqual(len(stages('risk_assessment')), 7)
        self.assertEqual(len(stages()), 13)
        text = '\n'.join(f'〔章标题〕{i} {get_stage(i, "risk_assessment").name.split(" ", 1)[1]}' for i in range(1, 8))
        output, renderer = render_document(Settings(), '企业风险评估报告', text, document_type='risk_assessment')
        paragraphs = [p.text for p in Document(BytesIO(output)).paragraphs]
        self.assertEqual(renderer, 'basic')
        self.assertIn('7 企业突发环境事件风险等级', paragraphs)
        self.assertFalse(any('应急预案草稿' in p for p in paragraphs))

    def test_risk_export_uses_risk_template_when_configured(self):
        from app.generation.api import render_document
        from app.config import Settings
        from docx import Document
        from io import BytesIO
        from pathlib import Path
        template = Path(__file__).resolve().parents[3] / 'templates' / 'v8-risk-template.docx'
        self.assertTrue(template.is_file())
        text = '\n'.join(f'## {i} 测试章{i}' for i in range(1, 8))
        output, renderer = render_document(
            Settings(v8_risk_template_docx=template),
            '测试企业突发环境事件风险评估报告', text,
            company_name='测试企业', document_type='risk_assessment')
        self.assertEqual(renderer, 'v8-risk')
        document = Document(BytesIO(output))
        paragraphs = [p.text for p in document.paragraphs]
        self.assertIn('测试企业', paragraphs)
        headings = [p.text for p in document.paragraphs if p.style.name == 'Heading 1']
        self.assertEqual(len(headings), 7)
        self.assertFalse(any('应急预案版本号' in p or '发布令' in p for p in paragraphs))

    def test_risk_legal_basis_list_is_normalized_like_emergency_plan(self):
        from app.generation.api import render_document
        from app.config import Settings
        from docx import Document
        from io import BytesIO
        text = '\n'.join([
            '〔章标题〕2 总则',
            '〔节标题〕2.1 编制原则',
            '本报告依据相关法律法规编制。',
            '〔节标题〕2.2 编制依据',
            '1、《中华人民共和国突发事件应对法》(2024年修订)',
            '2）《中华人民共和国安全生产法》（2021年修正）；',
            '〔节标题〕2.3 评价范围',
            '1、《不应被改写的文件》（2020年）',
        ])
        output, _ = render_document(Settings(), '测试企业突发环境事件风险评估报告', text,
                                    document_type='risk_assessment')
        paragraphs = [p.text for p in Document(BytesIO(output)).paragraphs]
        # 2.2 下的条目统一为「序号）《名称》（说明）；」
        self.assertIn('1）《中华人民共和国突发事件应对法》（2024年修订）；', paragraphs)
        self.assertIn('2）《中华人民共和国安全生产法》（2021年修正）；', paragraphs)
        # 离开 2.2 后不再改写其他小节里的列表
        self.assertIn('1、《不应被改写的文件》（2020年）', paragraphs)

    def test_risk_table_captions_are_normalized_by_section(self):
        from app.exports.v8 import normalize_heading_tags, normalize_table_captions
        markdown = '\n'.join([
            '〔章标题〕3 资料准备', '',
            '〔节标题〕3.1 企业基本信息', '',
            '**第3章 企业基本情况一览表**', '',
            '| 项目 | 内容 |', '| --- | --- |', '| 名称 | 测试企业 |', '',
            '表5.1-1 环境风险管理制度对照表〔表题〕a', '',
            '| 序号 | 事项 |', '| --- | --- |', '| 1 | 制度 |',
        ])
        result = normalize_table_captions(normalize_heading_tags(markdown))
        self.assertIn('表3.1-1 企业基本情况一览表〔表题〕', result)
        self.assertIn('表3.1-2 环境风险管理制度对照表〔表题〕', result)
        self.assertNotIn('**', result)
        self.assertNotIn('〔表题〕a', result)

    def test_suffix_tagged_section_headings_keep_section_table_numbering(self):
        from app.exports.v8 import normalize_heading_tags, normalize_table_captions
        markdown = '\n'.join([
            '〔章标题〕5 现有环境风险防控和应急措施差距分析', '',
            '### 5.1 环境风险管理制度〔节标题〕', '',
            '表5.1-1 环境风险管理制度对照分析表〔表题〕', '',
            '| 序号 | 事项 |', '| --- | --- |', '| 1 | 制度 |', '',
            '### 5.2 现有环境风险防控与应急措施差距〔节标题〕', '',
            '表5.2-1 现有环境风险防控与应急措施差距分析表〔表题〕', '',
            '| 序号 | 评估项 |', '| --- | --- |', '| 1 | 截流 |', '',
            '### 5.5 需要整改的短期、中期和长期项目内容〔节标题〕', '',
            '表5.5-1 需要整改的短期、中期和长期项目内容〔表题〕', '',
            '| 编号 | 整改内容 |', '| --- | --- |', '| Z1 | 增设围堰 |', '',
            '正文引用表5.5-1。',
        ])
        result = normalize_table_captions(normalize_heading_tags(markdown))
        self.assertIn('表5.1-1 环境风险管理制度对照分析表〔表题〕', result)
        self.assertIn('表5.2-1 现有环境风险防控与应急措施差距分析表〔表题〕', result)
        self.assertIn('表5.5-1 需要整改的短期、中期和长期项目内容〔表题〕', result)
        self.assertIn('正文引用表5.5-1。', result)
        self.assertNotIn('表5-1 ', result)
        self.assertNotIn('表5-2 ', result)
        self.assertNotIn('表5-3 ', result)

    def test_renumber_tables_accepts_suffix_tagged_and_markdown_sections(self):
        from app.reuse.contracts import renumber_tables
        markdown = '\n'.join([
            '〔章标题〕5 现有环境风险防控和应急措施差距分析', '',
            '### 5.1 环境风险管理制度〔节标题〕', '',
            '表5.1-1 环境风险管理制度对照分析表〔表题〕', '',
            '| 序号 | 事项 |', '| --- | --- |', '| 1 | 制度 |', '',
            '### 5.2 现有环境风险防控与应急措施差距', '',
            '表5.2-1 现有环境风险防控与应急措施差距分析表〔表题〕', '',
            '| 序号 | 评估项 |', '| --- | --- |', '| 1 | 截流 |', '',
            '### 5.5 需要整改的短期、中期和长期项目内容〔节标题〕', '',
            '表5.5-1 需要整改的短期、中期和长期项目内容〔表题〕', '',
            '| 编号 | 整改内容 |', '| --- | --- |', '| Z1 | 增设围堰 |', '',
            '正文引用表5.5-1。',
        ])
        result = renumber_tables(markdown)
        self.assertIn('表5.1-1 环境风险管理制度对照分析表〔表题〕', result)
        self.assertIn('表5.2-1 现有环境风险防控与应急措施差距分析表〔表题〕', result)
        self.assertIn('表5.5-1 需要整改的短期、中期和长期项目内容〔表题〕', result)
        self.assertIn('正文引用表5.5-1。', result)
        self.assertNotIn('表5.0-1', result)

    def test_reuse_placeholders_share_table_numbering(self):
        from app.exports.v8 import normalize_heading_tags, normalize_table_captions
        markdown = '\n'.join([
            '〔章标题〕3 资料准备', '',
            '〔节标题〕3.3 涉及环境风险物质情况', '',
            '表3.3-1 危险废物产生与贮存表〔表题〕',
            '【复用表：危险废物产生与贮存表】（占位）', '',
            '表3.3-2 危险废物暂存场所信息表〔表题〕',
            '【复用表：危险废物暂存场所信息表】（占位）', '',
            '表3.3-3 固体废物产生与处置表〔表题〕', '',
            '| 类型 | 产生量 |', '| --- | --- |', '| 生活垃圾 | 4.38 |',
        ])
        result = normalize_table_captions(normalize_heading_tags(markdown))
        self.assertIn('表3.3-1 危险废物产生与贮存表〔表题〕', result)
        self.assertIn('表3.3-2 危险废物暂存场所信息表〔表题〕', result)
        self.assertIn('表3.3-3 固体废物产生与处置表〔表题〕', result)

    def test_risk_template_toc_styles_match_standard(self):
        from docx import Document
        from docx.shared import Pt
        from pathlib import Path
        template = Path(__file__).resolve().parents[3] / 'templates' / 'v8-risk-template.docx'
        styles = Document(template).styles
        self.assertEqual(styles['toc 1'].font.size, Pt(14))
        self.assertTrue(styles['toc 1'].font.bold)
        self.assertEqual(styles['toc 2'].font.size, Pt(12))
        self.assertFalse(styles['toc 2'].font.bold)

    def test_snapshot_is_task_bound_and_preserves_overlay(self):
        from app.generation.snapshots import load_fact_snapshot
        from app.generation.contracts import PlanInputError
        with TemporaryDirectory() as tmp:
            run_id = uuid4()
            root = Path(tmp) / 'plans' / str(run_id)
            root.mkdir(parents=True)
            (root / 'frozen-facts.json').write_text(json.dumps({'base_task_id': 'a',
                'base_pack': {'task_id': 'a'}, 'overlay': {'facts': [{'fact_id': 'supplement'}]}}), encoding='utf-8')
            self.assertEqual(load_fact_snapshot(Path(tmp), run_id, 'a')['snapshot_overlay']['facts'][0]['fact_id'], 'supplement')
            with self.assertRaises(PlanInputError):
                load_fact_snapshot(Path(tmp), run_id, 'b')

    def test_request_defaults_and_invalid_stages(self):
        request = PlanRequest(title='企业风险评估', facts_task_id=uuid4(), document_type='risk_assessment')
        self.assertEqual(request.stages, list(range(1, 8)))
        self.assertTrue(request.supplement_external_contacts)
        with self.assertRaises(ValidationError):
            PlanRequest(title='风险评估', facts_task_id=uuid4(), document_type='risk_assessment', stages=[8])
        self.assertEqual(len(PlanRequest(title='预案', facts_task_id=uuid4()).stages), 13)

    def test_seven_independent_requirements_and_catalog(self):
        catalog = load_catalog('risk_assessment')
        self.assertEqual(set(catalog['stages']), {f'{i:02d}' for i in range(1, 8)})
        for number in range(1, 8):
            stage = get_stage(number, 'risk_assessment')
            self.assertIn(stage.name.split(' ', 1)[-1], load_requirements(stage))
            result = collect_demands(stage, '', catalog, {'hits': []}, {'entities': []}, allow_dynamic=False)
            self.assertTrue(result['requirements'])

    def test_risk_survey_not_plan_chapter_three(self):
        stage = get_stage(3, 'risk_assessment')
        query = build_query(stage, load_requirements(stage), GenerationOptions(agent_id='test'))
        self.assertNotIn('3.1.3不展开', query)
        self.assertNotIn('【第三章风险等级】', query)
        self.assertNotIn('表3.1-2按泄漏', query)

    def test_chapters_three_and_seven_share_the_same_ledger_grade(self):
        view = {'task_id': 'task-grade', 'calculations': {'entries': [{
            'id': 'calc-enterprise', 'task_id': 'task-grade', 'kind': 'enterprise_risk',
            'engine_hash': 'engine', 'revision': 'rev', 'blocked_inputs': {},
            'result': {'status': 'needs_review', 'engine_status': 'computed',
                       'values': {'grade': '一般',
                                  'expression': '一般［一般-大气（Q0）+一般-水（Q0）］'}}}]}}
        queries = {}
        for number in (3, 7):
            stage = get_stage(number, 'risk_assessment')
            queries[number] = build_query(stage, load_requirements(stage),
                                          GenerationOptions(agent_id='test', fact_view=view))
        self.assertIn('【第三章风险等级结论】', queries[3])
        self.assertIn('企业突发环境事件风险等级为「一般」', queries[3])
        self.assertNotIn('等级结论统一留到第七章', queries[3])
        self.assertIn('【第七章风险等级结论】', queries[7])
        self.assertIn('企业突发环境事件风险等级为「一般」', queries[7])
        self.assertIn('同一份台账', queries[7])

    def test_no_ledger_grade_keeps_the_forward_reference_rule(self):
        view = {'task_id': 'task-empty', 'calculations': {'entries': []}}
        stage = get_stage(3, 'risk_assessment')
        query = build_query(stage, load_requirements(stage),
                            GenerationOptions(agent_id='test', fact_view=view))
        self.assertNotIn('【第三章风险等级结论】', query)

    def test_risk_calculations_keep_parameters(self):
        from app.generation.materials import chapter_calculations
        entry = {'kind': 'q', 'stages': ['03'], 'inputs': {'s.mass_t': {'value': 10}},
                 'result': {'substituted_parameters': '10/5', 'values': {'contributions': [2]}}}
        pack = {'document_type': 'risk_assessment', 'calculations': {'entries': [entry]}}
        result = chapter_calculations(pack, 7)
        self.assertEqual(result['entries'][0]['inputs']['s.mass_t']['value'], 10)
        self.assertEqual(result['entries'][0]['result']['substituted_parameters'], '10/5')
        self.assertNotIn('3.1.3', result.get('presentation_note', ''))
        self.assertEqual(entry['result']['values']['contributions'], [2])


if __name__ == '__main__':
    unittest.main()
