"""Report-specific prompt hooks are registered by type, not branched inline."""
import unittest

from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.profiles import DEFAULT_PROFILE, get_profile
from app.generation.retrieval import retrieval_prompt
from app.generation.profiles.compilation_notes import CompilationNotesProfile
from app.generation.profiles.emergency_plan import EmergencyPlanProfile
from app.generation.profiles.resource_survey import (
    STAGE7_REQUIRED_CLAUSES, ResourceSurveyProfile)
from app.generation.profiles.risk_assessment import RiskAssessmentProfile
from app.generation.stages import get_stage


class ProfileRegistryTests(unittest.TestCase):
    def test_known_types_have_their_own_profile(self):
        self.assertIsInstance(get_profile('emergency_plan'), EmergencyPlanProfile)
        self.assertIsInstance(get_profile('risk_assessment'), RiskAssessmentProfile)
        self.assertIsInstance(get_profile('compilation_notes'), CompilationNotesProfile)
        self.assertIsInstance(get_profile('resource_survey'), ResourceSurveyProfile)

    def test_resource_survey_render_profile_is_registered(self):
        from app.exports.v8 import (COMPILATION_NOTES_PROFILE, RESOURCE_SURVEY_PROFILE,
                                    render_profile_for)
        self.assertIs(render_profile_for('v8-resource-survey'), RESOURCE_SURVEY_PROFILE)
        self.assertIsNot(RESOURCE_SURVEY_PROFILE, COMPILATION_NOTES_PROFILE)
        self.assertEqual(RESOURCE_SURVEY_PROFILE.chapter_style, '2')
        self.assertEqual(RESOURCE_SURVEY_PROFILE.section_style, '3')
        self.assertEqual(RESOURCE_SURVEY_PROFILE.subsection_style, '4')
        self.assertEqual(RESOURCE_SURVEY_PROFILE.body_style, '1')
        self.assertTrue(RESOURCE_SURVEY_PROFILE.restart_page_numbering)

    def test_unregistered_type_uses_the_noop_profile(self):
        self.assertIs(get_profile('not_registered'), DEFAULT_PROFILE)

    def test_risk_stage_seven_standard_requirement_follows_options(self):
        profile = get_profile('risk_assessment')
        stage = get_stage(7, 'risk_assessment')
        text = '〔节标题〕7.3 企业等级\n资料不足，风险等级待补充。'
        self.assertIsNone(profile.validate_chapter(
            text, stage, GenerationOptions(agent_id='test'), None, None))
        issue = profile.validate_chapter(
            text, stage, GenerationOptions(agent_id='test', require_standard_blocks=True),
            None, None)
        self.assertIn('标准表占位', issue or '')


class PromptHookTests(unittest.TestCase):
    def test_risk_prompt_gets_risk_rules_and_evaluation_note(self):
        query = build_query(
            get_stage(1, 'risk_assessment'), '阶段要求',
            GenerationOptions(agent_id='test'))
        self.assertIn('【风险评估报告规则】', query)
        self.assertIn('【第一章写作边界】', query)
        self.assertIn('【风险评估结论与缺项说明】', query)
        self.assertNotIn('【第三章风险等级】', query)

    def test_plan_prompt_gets_chapter_three_rules_without_risk_rules(self):
        query = build_query(
            get_stage(3, 'emergency_plan'), '阶段要求',
            GenerationOptions(agent_id='test'))
        self.assertIn('【第三章风险等级】', query)
        self.assertIn('【第三章正文展示】', query)
        self.assertNotIn('【风险评估报告规则】', query)

    def test_profile_hooks_do_not_change_other_types(self):
        # An unregistered type has no profile; its prompt stays generic.
        from app.document_types import DOCUMENT_TYPES, DocumentTypeSpec, Stage
        from app.generation.shared_artifacts import DocumentArtifacts
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            spec = DocumentTypeSpec(
                key='demo_report', label='演示报告',
                stages=(Stage(1, '第一章 演示', 'a.md', '演示', document_type='demo_report'),),
                requirements_dir=directory, catalog_path=directory / 'catalog.json',
                agent_field='weknora_agent_id', agent_env='WEKNORA_AGENT_ID',
                template_field='v8_template_docx', template_env='V8_TEMPLATE_DOCX',
                render_profile='v8', artifacts=DocumentArtifacts(),
                collections={1: frozenset()})
            DOCUMENT_TYPES['demo_report'] = spec
            try:
                query = build_query(spec.stages[0], '阶段要求',
                                    GenerationOptions(agent_id='test'))
            finally:
                DOCUMENT_TYPES.pop('demo_report', None)
        self.assertNotIn('【风险评估报告规则】', query)
        self.assertNotIn('【第三章风险等级】', query)


class CompilationNotesProfileTests(unittest.TestCase):
    @staticmethod
    def _computed_view(grade='一般', expression='一般［一般-大气（Q0）+一般-水（Q0）］'):
        return {
            'task_id': 't1',
            'calculations': {'entries': [{
                'id': 'calc-1', 'task_id': 't1', 'kind': 'enterprise_risk',
                'engine_hash': 'h', 'revision': 'v1',
                'result': {'status': 'computed',
                           'values': {'grade': grade, 'expression': expression}},
            }]},
        }

    @staticmethod
    def _source_view():
        return {
            'task_id': 't1', 'calculations': {'entries': []},
            'shared_facts': [{'path': 'source_assertions.grade', 'value': '风险潜势Ⅰ级'}],
        }

    @staticmethod
    def _empty_view():
        return {'task_id': 't1', 'calculations': {'entries': []}}

    def _check(self, body, view):
        profile = get_profile('compilation_notes')
        stage = get_stage(3, 'compilation_notes')
        return profile.validate_chapter(
            body, stage, GenerationOptions(agent_id='test', fact_view=view), None, None)

    def test_stage_two_prompt_uses_ledger_grade(self):
        query = build_query(
            get_stage(3, 'compilation_notes'), '阶段要求',
            GenerationOptions(agent_id='test', fact_view=self._computed_view()))
        self.assertIn('【阶段03风险等级】', query)
        self.assertIn('企业突发环境事件风险等级为「一般」', query)
        self.assertIn('HJ 941-2018', query)
        self.assertNotIn('【第三章风险等级】', query)

    def test_stage_two_prompt_uses_source_grade_without_ledger(self):
        query = build_query(
            get_stage(3, 'compilation_notes'), '阶段要求',
            GenerationOptions(agent_id='test', fact_view=self._source_view()))
        self.assertIn('【阶段03风险等级】', query)
        self.assertIn('风险潜势Ⅰ级', query)
        self.assertIn('来源报告名称', query)

    def test_stage_two_prompt_forbids_grade_without_any_conclusion(self):
        query = build_query(
            get_stage(3, 'compilation_notes'), '阶段要求',
            GenerationOptions(agent_id='test', fact_view=self._empty_view()))
        self.assertIn('未形成冻结台账等级结论', query)
        self.assertIn('不写风险等级', query)

    def test_computed_grade_accepts_matching_table_remark(self):
        body = ('表2 环境预案编制重点内容表〔表题〕\n'
                '| 序号 | 内容 | 备注 |\n|---|---|---|\n'
                '| 2 | 环境风险评估 | 涉及突发大气和水环境风险，风险等级为一般[一般-大气（Q0），一般-水（Q0）]。 |')
        self.assertIsNone(self._check(body, self._computed_view()))

    def test_computed_grade_rejects_conflicting_or_missing_grade(self):
        conflict = '| 2 | 环境风险评估 | 风险等级为较大。 |'
        self.assertIn('不一致', self._check(conflict, self._computed_view()) or '')
        missing = '| 2 | 环境风险评估 | 涉及突发大气和水环境风险。 |'
        self.assertIn('一般', self._check(missing, self._computed_view()) or '')
        pending = '| 2 | 环境风险评估 | 风险等级为一般，风险等级待补充。 |'
        self.assertIn('待补充', self._check(pending, self._computed_view()) or '')
        detail = '| 2 | 环境风险评估 | 风险等级为一般，Q=0.5。 |'
        self.assertIn('Q/M/E', self._check(detail, self._computed_view()) or '')

    def test_source_grade_requires_conclusion_and_report_name(self):
        ok = '| 2 | 环境风险评估 | 据《环境影响报告书》第6章，环境风险潜势Ⅰ级。 |'
        self.assertIsNone(self._check(ok, self._source_view()))
        no_name = '| 2 | 环境风险评估 | 环境风险潜势Ⅰ级。 |'
        self.assertIn('来源报告名称', self._check(no_name, self._source_view()) or '')
        no_grade = '| 2 | 环境风险评估 | 据《环境影响报告书》第6章评价。 |'
        self.assertIn('风险潜势', self._check(no_grade, self._source_view()) or '')

    def test_no_conclusion_allows_media_only(self):
        ok = '| 2 | 环境风险评估 | 涉及突发大气和水环境事件风险。 |'
        self.assertIsNone(self._check(ok, self._empty_view()))
        grade = '| 2 | 环境风险评估 | 涉及大气环境风险，风险等级为一般。 |'
        self.assertIn('不得写风险等级', self._check(grade, self._empty_view()) or '')
        code = '| 2 | 环境风险评估 | 涉及大气环境风险（Q0）。 |'
        self.assertIn('Q/M/E', self._check(code, self._empty_view()) or '')
        no_media = '| 2 | 环境风险评估 | 本项目环境风险较低。 |'
        self.assertIn('风险介质', self._check(no_media, self._empty_view()) or '')


class ResourceSurveyProfileTests(unittest.TestCase):
    @staticmethod
    def _row(path, value, entity):
        return {'id': f'{path}-{entity}', 'entity_id': entity, 'path': path,
                'value': value, 'status': 'needs_review', 'candidates': []}

    @classmethod
    def _view(cls):
        return {
            'review_required_facts': [
                cls._row('company.name', '测试企业', 'c1'),
                cls._row('company.emergency_phone', '13900000000', 'c1'),
                cls._row('resources.name', '手提式干粉灭火器', 'r1'),
                cls._row('resources.quantity', '20', 'r1'),
                cls._row('resources.name', '应急沙袋', 'r2'),
                cls._row('resources.quantity', '50', 'r2'),
                cls._row('emergency_people.name', '张三', 'p1'),
                cls._row('emergency_people.duty', '总指挥', 'p1'),
                cls._row('emergency_people.mobile_phone', '13811112222', 'p1'),
                cls._row('external_contacts.name', '某镇人民政府', 'e1'),
                cls._row('external_contacts.category', '属地政府', 'e1'),
            ],
            'shared_facts': [],
            'overlay_facts': [],
            'entities': [],
            'source_materials': [
                {'text': '调查记录：2026年6月1日开展调查，负责人张三。'}],
        }

    @staticmethod
    def _options(**extra):
        options = {'agent_id': 'test', 'fact_view': ResourceSurveyProfileTests._view()}
        options.update(extra)
        return GenerationOptions(**options)

    @classmethod
    def _check(cls, number, body, **extra):
        profile = get_profile('resource_survey')
        return profile.validate_chapter(
            body, get_stage(number, 'resource_survey'), cls._options(**extra), None, None)

    @staticmethod
    def _stage4_body():
        return '\n'.join([
            '〔章标题〕4 公司内部救援资源',
            '表4.3-1 企业指挥部成员一览表〔表题〕',
            '| 序号 | 部门（职务/组别） | 姓名 | 电话 |',
            '| --- | --- | --- | --- |',
            '| 1 | 总指挥 | 张三 | 13811112222 |',
            '表4.4-1 企事业单位环境应急资源调查表〔表题〕',
            '| 序号 | 名称 | 品牌 | 型号/规格 | 储备量 | 报废日期 | 主要功能 | 备注 |',
            '| --- | --- | --- | --- | --- | --- | --- | --- |',
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 20 |  |  |  |',
            '| 2 | 应急沙袋 |  |  | 50 |  |  |  |',
            '| 序号 | 类别 | 单位名称 | 主要能力 |',
            '| --- | --- | --- | --- |',
            '| 1 | 属地政府 | 某镇人民政府 | 协调支援 |',
            '表4.4-2 企事业单位环境应急资源调查报告表〔表题〕',
            '| 项目 | 内容 |',
            '| --- | --- |',
            '| 调查概述 | 调查开始时间：2026年6月1日 |',
            '| 调查负责人 | 张三 |',
            '| 资源品种数 | 2种 |',
            '| 是否有外部环境应急支持单位及家数 | 有，1家 |',
            '| 资源储备与应急需求匹配的分析结论 | □完全满足 ☑基本满足 □满足 □不能满足 |',
        ])

    def test_stage_one_legal_prompt_covers_survey_basis(self):
        profile = get_profile('resource_survey')
        lines = profile.legal_prompt_lines(
            {'stage_number': 1, 'has_legal_sources': True})
        self.assertIn('调查依据', '\n'.join(lines))
        self.assertIn('[KB编号]', '\n'.join(lines))
        fallback = profile.legal_prompt_lines(
            {'stage_number': 1, 'has_legal_sources': False})
        self.assertIn('国家有关法律法规及预案管理规定', '\n'.join(fallback))
        self.assertIsNone(profile.legal_prompt_lines(
            {'stage_number': 2, 'has_legal_sources': True}))

    def test_stage_four_valid_body_passes(self):
        self.assertIsNone(self._check(4, self._stage4_body()))

    def test_stage_four_rejects_fabricated_resource_and_quantity(self):
        body = self._stage4_body().replace('手提式干粉灭火器', '不存在的物资')
        self.assertIn('未见于当前任务应急资源事实', self._check(4, body) or '')
        body = self._stage4_body().replace(
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 20 |',
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 10 |')
        self.assertIn('储备量', self._check(4, body) or '')

    def test_stage_four_checks_matching_conclusion_and_counts(self):
        body = self._stage4_body().replace('☑基本满足', '☑完全满足 ☑基本满足')
        self.assertIn('只能勾选一项', self._check(4, body) or '')
        body = self._stage4_body().replace('☑基本满足', '基本满足')
        self.assertIn('勾选一项', self._check(4, body) or '')
        body = self._stage4_body().replace('| 资源品种数 | 2种 |', '| 资源品种数 | 3种 |')
        self.assertIn('资源品种数', self._check(4, body) or '')
        body = self._stage4_body().replace(
            '| 是否有外部环境应急支持单位及家数 | 有，1家 |',
            '| 是否有外部环境应急支持单位及家数 | 有，2家 |')
        self.assertIn('支持单位家数', self._check(4, body) or '')

    def test_stage_four_checks_people_table_and_record_sources(self):
        body = self._stage4_body().replace(
            '| 1 | 总指挥 | 张三 | 13811112222 |', '| 1 | 总指挥 |  |  |')
        self.assertIn('骨架', self._check(4, body) or '')
        body = self._stage4_body().replace('| 调查负责人 | 张三 |', '| 调查负责人 | 李四 |')
        self.assertIn('李四', self._check(4, body) or '')
        body = self._stage4_body().replace(
            '| 调查概述 | 调查开始时间：2026年6月1日 |',
            '| 调查开始时间 | 2025年1月1日 |')
        self.assertIn('2025年1月1日', self._check(4, body) or '')
        body = self._stage4_body().replace('总指挥', '组长')
        self.assertIn('总指挥/副总指挥', self._check(4, body) or '')

    def test_stage_four_allows_generic_table_fill_but_rejects_empty_labels(self):
        body = self._stage4_body().replace(
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 20 |  |  |  |',
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 20 |  | 灭火 |  |')
        self.assertIsNone(self._check(4, body))
        body = self._stage4_body().replace(
            '| 调查概述 | 调查开始时间：2026年6月1日 |',
            '| 调查概述 | 调查过程：清点核对物资，登记名称、规格、数量、存放地点及保管人 |')
        self.assertIsNone(self._check(4, body))
        body = self._stage4_body().replace(
            '| 调查负责人 | 张三 |',
            '| 调查质量控制与管理 | 是否进行了调查信息审核：是；是否建立调查信息档案：是；'
            '是否建立调查更新机制：是 |')
        self.assertIsNone(self._check(4, body))
        body = self._stage4_body().replace(
            '| 调查概述 | 调查开始时间：2026年6月1日 |',
            '| 调查概述 | 调查开始时间：；调查联系人及电话：张三 13811112222 |')
        self.assertIn('空标签', self._check(4, body) or '')

    def test_stage_four_accepts_people_phone_from_source_material(self):
        view = self._view()
        view['review_required_facts'].append(
            self._row('emergency_people.name', '李四', 'p2'))
        view['source_materials'].append(
            {'text': '序列\t部门\t姓名\t电话\n2\t副总指挥\t李四\t13912345678'})
        body = self._stage4_body().replace(
            '| 1 | 总指挥 | 张三 | 13811112222 |',
            '| 1 | 总指挥 | 张三 | 13811112222 |\n| 2 | 副总指挥 | 李四 | 13912345678 |')
        profile = get_profile('resource_survey')
        options = GenerationOptions(agent_id='test', fact_view=view)
        self.assertIsNone(profile.validate_chapter(
            body, get_stage(4, 'resource_survey'), options, None, None))

    def test_stage_three_rejects_foreign_industry_and_contradiction(self):
        body = '〔章标题〕3 存在的问题\n井下空气质量监测不足。'
        self.assertIn('井下', self._check(3, body) or '')
        body = '〔章标题〕3 存在的问题\n公司未配备手提式干粉灭火器。'
        self.assertIn('与事实矛盾', self._check(3, body) or '')

    def test_stage_five_requires_reuse_placeholder_and_rejects_rewrite(self):
        reuse = [{'item_type': 'table', 'role': 'owner',
                  'title': '当地突发环境事件应急救援力量联系方式一览表'}]
        ok = '\n'.join([
            '〔章标题〕5 外部救援资源',
            '表5.2-1 当地突发环境事件应急救援力量联系方式一览表〔表题〕',
            '【复用表：当地突发环境事件应急救援力量联系方式一览表】（占位）',
        ])
        self.assertIsNone(self._check(5, ok, reuse_items=reuse))
        missing = '〔章标题〕5 外部救援资源\n表5.2-1 外部应急有关单位联系方式〔表题〕\n正文。'
        self.assertIn('复用表占位', self._check(5, missing, reuse_items=reuse) or '')
        reference_title = ok.replace(
            '当地突发环境事件应急救援力量联系方式一览表',
            '应急救援有关单位联系方式一览表')
        self.assertIn('沿用预案原表题', self._check(
            5, reference_title, reuse_items=reuse) or '')
        handwritten = ok + '\n| 序号 | 单位名称 | 联系方式 |\n| --- | --- | --- |\n| 1 | 某单位 | 123 |'
        self.assertIn('不得另写 Markdown 表体', self._check(
            5, handwritten, reuse_items=reuse) or '')

    def test_stage_five_roster_table_matches_roster_units(self):
        roster = [{'name': '某镇人民政府', 'phone': '0734-1234567'}]
        options = {'fact_view': {'external_contact_roster': roster}}
        ok = '\n'.join([
            '〔章标题〕5 外部救援资源',
            '表5.2-1 当地突发环境事件应急救援力量联系方式一览表〔表题〕',
            '| 序号 | 单位名称 | 联系方式 |',
            '| --- | --- | --- |',
            '| 1 | 某镇人民政府 | 0734-1234567 |',
        ])
        self.assertIsNone(self._check(5, ok, **options))
        bad_name = ok.replace('某镇人民政府', '编造单位')
        self.assertIn('不在资料包联络清单中', self._check(5, bad_name, **options) or '')
        bad_phone = ok.replace('0734-1234567', '0734-9999999')
        self.assertIn('与联络清单不一致', self._check(5, bad_phone, **options) or '')

    def test_stage_five_neighbor_equipment_needs_source_evidence(self):
        ok = '\n'.join([
            '〔章标题〕5 外部救援资源',
            '表5.1-1 邻厂应急救援器材一览表〔表题〕',
            '| 序号 | 器材名称 | 数量 | 设备位置 | 责任人 |',
            '| --- | --- | --- | --- | --- |',
            '| 1 | 应急沙袋 | 50条 | 邻厂仓库 | 王五 |',
        ])
        self.assertIsNone(self._check(5, ok))
        bad = ok.replace('应急沙袋', '防毒面具')
        self.assertIn('未见于当前任务资料', self._check(5, bad) or '')

    def test_stage_six_matching_conclusion_follows_prior_table(self):
        prior = ('{"excerpt":"","coordination":'
                 '["资源储备与应急需求匹配的分析结论：☑基本满足"],"table_index":[]}')
        ok = '〔章标题〕6 应急资源调查结论\n资源储备与应急需求匹配的分析结论为基本满足。'
        self.assertIsNone(self._check(6, ok, prior_context=prior))
        conflict = '〔章标题〕6 应急资源调查结论\n资源储备与应急需求匹配的分析结论为完全满足。'
        self.assertIn('须与表4.4-2勾选的结论', self._check(6, conflict, prior_context=prior) or '')
        missing = '〔章标题〕6 应急资源调查结论\n资源储备基本充足。'
        self.assertIn('基本满足', self._check(6, missing, prior_context=prior) or '')

    @staticmethod
    def _stage7_body():
        return ('〔章标题〕附件 应急物资维护更新管理制度\n'
                '### 1、目的〔节标题〕\n'
                + '\n'.join(STAGE7_REQUIRED_CLAUSES))

    def test_stage_seven_rejects_chapter_number_and_other_stages_reject_tables(self):
        required = '\n'.join(STAGE7_REQUIRED_CLAUSES)
        self.assertIn('附件标题', self._check(
            7, '## 第七章 应急物资维护更新管理制度\n' + required) or '')
        self.assertIsNone(self._check(7, self._stage7_body()))
        missing = self._stage7_body().replace(STAGE7_REQUIRED_CLAUSES[0], '', 1)
        self.assertIn('缺少', self._check(7, missing) or '')
        self.assertIn('不设表格', self._check(
            2, '〔章标题〕2 开展情况\n| 项目 | 内容 |\n| --- | --- |\n| 1 | 2 |') or '')
        self.assertIn('待核实', self._check(1, '〔章标题〕1 目的\n情况待核实。') or '')

    def test_concise_prompt_and_prose_limit(self):
        profile = get_profile('resource_survey')
        for number, target in ((1, 350), (2, 350), (3, 260),
                               (5, 400), (6, 300), (7, 450)):
            query = build_query(
                get_stage(number, 'resource_survey'), '阶段要求',
                GenerationOptions(agent_id='test'))
            self.assertIn('【简要写作要求】', query)
            self.assertIn(f'控制在 {target} 字以内', query)
        stage4_query = build_query(
            get_stage(4, 'resource_survey'), '阶段要求',
            GenerationOptions(agent_id='test'))
        self.assertIn('【简要写作要求】', stage4_query)
        self.assertIn('不限制汉字总数', stage4_query)
        self.assertNotIn('控制在', stage4_query)
        self.assertIn('主要功能可依据物资名称', stage4_query)
        self.assertIn('质量控制项按本次调查实际开展情况', stage4_query)
        long_stage4 = self._stage4_body() + '\n' + '公司应急管理工作持续提升。' * 120
        self.assertIsNone(self._check(4, long_stage4))
        verbose = '〔章标题〕6 应急资源调查结论\n' + '公司应急管理工作持续提升。' * 60
        self.assertIn('过于冗长', self._check(6, verbose) or '')
        concise = ('〔章标题〕6 应急资源调查结论\n'
                   '公司应急组织指挥体系健全，职责明确。资源储备与应急需求匹配的分析结论为基本满足。')
        prior = ('{"excerpt":"","coordination":'
                 '["资源储备与应急需求匹配的分析结论：☑基本满足"],"table_index":[]}')
        self.assertIsNone(self._check(6, concise, prior_context=prior))

    def test_unrecorded_generic_content_is_rejected(self):
        drill = '〔章标题〕2 公司环境应急救援工作的开展情况\n演练内容涵盖火灾、泄漏等情景，演练结束后进行总结。'
        self.assertIn('资料未记载', self._check(2, drill) or '')
        form = '〔章标题〕2 公司环境应急救援工作的开展情况\n公司通过班前会开展应急知识宣传。'
        self.assertIn('班前会', self._check(2, form) or '')
        problem = '〔章标题〕3 存在的问题\n公司应急小组组长多为兼职，缺乏专业背景。'
        self.assertIn('资料未记载', self._check(3, problem) or '')
        structure = (self._stage4_body() +
                     '\n公司设立应急指挥办公室，承担日常应急事务。')
        self.assertIn('应急指挥办公室', self._check(4, structure) or '')
        reuse = [{'item_type': 'table', 'role': 'owner',
                  'title': '当地突发环境事件应急救援力量联系方式一览表'}]
        standard = '\n'.join([
            '〔章标题〕5 外部救援资源',
            '委托监测参照《突发环境事件应急监测技术规范》（HJ 589—2021）执行。',
            '表5.2-1 当地突发环境事件应急救援力量联系方式一览表〔表题〕',
            '【复用表：当地突发环境事件应急救援力量联系方式一览表】（占位）',
        ])
        self.assertIn('标准名称或标准号', self._check(5, standard, reuse_items=reuse) or '')
        agreement = '〔章标题〕6 应急资源调查结论\n公司尚未与周边企业签订应急互助协议。'
        self.assertIn('资料未记载', self._check(6, agreement) or '')
        method = '〔章标题〕1 环境应急资源调查工作的目的\n本次调查采用现场核查和人员访谈方式。'
        self.assertIn('调查方式', self._check(1, method) or '')

    def test_stage_seven_rejects_knowledge_base_copy_and_generic_clauses(self):
        kb = {'stage_number': 7, 'document_type': 'resource_survey',
              'hits': [{'citation_id': 'KB07-01',
                        'content': '安环管理人员负责应急物资的日常管理。'
                                   '应急物资定期检查，并定期更换过期物资。'
                                   '各部门负责对应急救援器材定期检查、维护保养，确保满足使用要求。'}]}
        # 需求文档要求纳入的本企业制度条文与知识库同文时，不作照抄拦截。
        valid = self._stage7_body()
        self.assertIsNone(self._check(7, valid, retrieval_audit=kb))
        copied = valid + '\n各部门负责对应急救援器材定期检查、维护保养，确保满足使用要求。'
        self.assertIn('知识库', self._check(7, copied, retrieval_audit=kb) or '')
        # 同一句若确在本企业来源资料中，则允许作为本企业事实引用。
        view = self._view()
        view['source_materials'].append(
            {'text': '各部门负责对应急救援器材定期检查、维护保养，确保满足使用要求。'})
        self.assertIsNone(self._check(
            7, copied, fact_view=view, retrieval_audit=kb))
        generic = valid + '\n使用后补充：应急物资使用后应及时补充，恢复储备数量。'
        self.assertIn('通用制度条文', self._check(7, generic) or '')
        view['source_materials'].append({'text': '应急物资使用后应当补充。'})
        self.assertIsNone(self._check(7, generic, fact_view=view))

    def test_knowledge_base_copy_rules_are_in_prompts(self):
        from app.generation.stages import load_requirements
        requirements = load_requirements(get_stage(7, 'resource_survey'))
        self.assertIn('制度条文（必须纳入）', requirements)
        for clause in STAGE7_REQUIRED_CLAUSES:
            self.assertIn(clause, requirements)
        query = build_query(
            get_stage(7, 'resource_survey'), '阶段要求',
            GenerationOptions(agent_id='test'))
        self.assertIn('不得照抄、拼接或改写其他企业的制度原文', query)
        self.assertIn('为规范公司应急物资储备管理', query)
        self.assertIn('「制度条文（必须纳入）」', query)
        prompt = retrieval_prompt({
            'status': 'matched', 'document_type': 'resource_survey',
            'stage_number': 7, 'hits': [], 'legal_knowledge_base_ids': []})
        self.assertIn('不得照抄或近似改写', prompt)
        self.assertIn('不得从知识库片段', prompt)
        other = retrieval_prompt({
            'status': 'matched', 'document_type': 'emergency_plan',
            'stage_number': 1, 'hits': [], 'legal_knowledge_base_ids': []})
        self.assertNotIn('不得照抄或近似改写', other)
        self.assertNotIn('不得从知识库片段', other)
        survey_stage1 = build_query(
            get_stage(1, 'resource_survey'), '阶段要求',
            GenerationOptions(agent_id='test'))
        self.assertNotIn('不得照抄、拼接或改写其他企业的制度原文', survey_stage1)

    def test_fact_digest_rows_are_visible_to_validation(self):
        view = self._view()
        view['review_required_facts'] = [
            row for row in view['review_required_facts']
            if not row['path'].startswith('resources.')]
        view['fact_digest'] = [
            ['resources.name', '手提式干粉灭火器', None, 'needs_review'],
            ['resources.quantity', 20, None, 'needs_review'],
            ['resources.name', '应急沙袋', None, 'needs_review'],
            ['resources.quantity', 50, None, 'needs_review'],
        ]
        options = GenerationOptions(agent_id='test', fact_view=view)
        profile = get_profile('resource_survey')
        issue = profile.validate_chapter(
            self._stage4_body(), get_stage(4, 'resource_survey'), options, None, None)
        self.assertIsNone(issue)
        body = self._stage4_body().replace(
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 20 |',
            '| 1 | 手提式干粉灭火器 |  | MF/ABC8 | 99 |')
        self.assertIn('储备量', profile.validate_chapter(
            body, get_stage(4, 'resource_survey'), options, None, None) or '')


if __name__ == '__main__':
    unittest.main()
