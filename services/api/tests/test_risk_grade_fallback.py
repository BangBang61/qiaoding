"""Risk grading without a formal report; chapter-three grade presentation."""
import unittest
from types import SimpleNamespace

from app.calculations.risk_grading import calculate_risk_chain, risk_conclusion
from app.calculations.writing_facts import _input
from app.enterprise_facts.paragraph_assertions import assertion_values
from app.enterprise_facts.schemas import Evidence, Fact, FactField
from app.generation.chapter3_contract import chapter3_issue
from app.generation.materials import bounded_generation_view


def _candidate(value):
    return SimpleNamespace(value=value, site_id=None, as_of=None,
                           evidence=[SimpleNamespace(document_id='doc')])


def _field(value, candidates=None, status='resolved'):
    return SimpleNamespace(value=value, unit=None, status=status,
                           candidates=candidates or [], issues=[])


def _record(record_id, collection, fields):
    return SimpleNamespace(record_id=record_id, collection=collection, fields=fields)


def _facts():
    assessment = _record('a1', 'risk_assessments', {
        'assessment_id': _field(None, [], 'missing'),
        'medium': _field('air', [_candidate('air')]),
        'process_score': _field(10, [_candidate(10)]),
        'population_500m': _field(600, [_candidate(600)]),
        'population_5km': _field(12000, [_candidate(12000)]),
        'special_area_5km': _field(False, [_candidate(False)]),
    })
    substance = _record('s1', 'risk_substances', {
        'assessment_id': _field(None, [], 'missing'),
        'medium': _field('air', [_candidate('air')]),
        'name': _field('甲醇', [_candidate('甲醇')]),
        'mass_t': _field(50, [_candidate(50)]),
        'threshold_t': _field(10, [_candidate(10)]),
        'basis': _field('HJ 941-2018', [_candidate('HJ 941-2018')]),
    })
    def score(record_id, name, value):
        # 表2 的全部适用项都要出现，包括 0 分项；M 是完整合计，不是残表求和。
        return _record(record_id, 'risk_scores', {
            'assessment_id': _field(None, [], 'missing'),
            'medium': _field('air', [_candidate('air')]),
            'name': _field(name, [_candidate(name)]),
            'score': _field(value, [_candidate(value)]),
            'basis': _field('评分依据', [_candidate('评分依据')]),
        })
    scores = [score('m1', '厂界泄漏监控预警系统', 25),
              score('m2', '符合环评及批复防护距离', 0),
              score('m3', '近三年突发大气环境事件', 0)]
    return SimpleNamespace(task_id='t1', report_as_of=None,
                           risk_assessments=[assessment], risk_substances=[substance],
                           risk_scores=scores)


def _read_input(facts, row, name, parameter, documents, value_type='number'):
    field = row.fields.get(name)
    source = {'field_path': f'{row.collection}.{name}', 'record_id': row.record_id,
              'fact_ids': [], 'evidence': [], 'issues': []}
    if field is None or field.status == 'missing' or not field.candidates:
        return None, source, 'missing', None
    return field.candidates[0].value, source, None, None


def _q0_facts():
    substance = _record('s1', 'risk_substances', {
        'assessment_id': _field(None, [], 'missing'),
        'medium': _field('air', [_candidate('air')]),
        'name': _field('废润滑油', [_candidate('废润滑油')]),
        'mass_t': _field(0.1, [_candidate(0.1)]),
        'threshold_t': _field(50, [_candidate(50)]),
        'basis': _field('HJ169-2018', [_candidate('HJ169-2018')]),
    })
    return SimpleNamespace(task_id='t1', report_as_of=None,
                           risk_assessments=[], risk_substances=[substance], risk_scores=[])


def _chain(facts):
    return calculate_risk_chain(facts, {}, _read_input, 'engine', 'adapter')


def _inventory_row(record_id, name, mass, threshold, medium='air'):
    fields = {
        'assessment_id': _field(None, [], 'missing'),
        'medium': _field(medium, [_candidate(medium)]),
        'name': (_field(name, [_candidate(name)]) if name else _field(None, [], 'missing')),
        'mass_t': (_field(mass, [_candidate(mass)]) if mass is not None
                   else _field(None, [], 'missing')),
        'threshold_t': (_field(threshold, [_candidate(threshold)]) if threshold is not None
                        else _field(None, [], 'missing')),
        'basis': _field('来源表', [_candidate('来源表')]),
    }
    return _record(record_id, 'risk_substances', fields)


def _inventory_facts(rows):
    return SimpleNamespace(task_id='t1', report_as_of=None, risk_assessments=[],
                           risk_substances=rows, risk_scores=[])


class PartialInventoryQTests(unittest.TestCase):
    """A summary/product row without a quantity must not block other rows."""

    def test_duplicate_summary_and_unresolved_product_do_not_block_q(self):
        rows = [
            _inventory_row('s1', '机油', 0.2, 2500),
            _inventory_row('s2', '废机油', 0.2, 2500),
            _inventory_row('s3', '机油、废机油', None, None),
            _inventory_row('s4', '丙烯酸乳液、水性色浆', None, None),
        ]
        entries = {entry['kind']: entry for entry in _chain(_inventory_facts(rows))}
        self.assertEqual(entries['q']['result']['status'], 'needs_review')
        self.assertAlmostEqual(entries['q']['result']['values']['q'], 0.00016)
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q0')
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '一般')
        warnings = entries['q']['result']['warnings']
        self.assertTrue(any('重复' in warning for warning in warnings))
        self.assertTrue(any('丙烯酸乳液' in warning for warning in warnings))

    def test_missing_mass_for_listed_substance_still_blocks(self):
        rows = [_inventory_row('s1', '废润滑油', None, 50)]
        entries = {entry['kind']: entry for entry in _chain(_inventory_facts(rows))}
        self.assertEqual(entries['q']['result']['status'], 'missing_parameters')

    def test_all_unresolved_rows_still_block(self):
        rows = [_inventory_row('s1', '丙烯酸乳液、水性色浆', None, None)]
        entries = {entry['kind']: entry for entry in _chain(_inventory_facts(rows))}
        self.assertEqual(entries['q']['result']['status'], 'missing_parameters')
        self.assertEqual(entries['enterprise_risk']['result']['status'], 'missing_parameters')

    def test_blocked_model_name_still_classifies_duplicate_and_product(self):
        rows = [
            _inventory_row('s1', '机油', 0.2, 2500),
            _inventory_row('s2', '废机油', 0.2, 2500),
            _inventory_row('s3', '机油、废机油', None, None),
            _inventory_row('s4', '丙烯酸乳液、水性色浆', None, None),
        ]

        def read_input(facts, row, name, parameter, documents, value_type='number'):
            if name == 'name' and row.record_id in {'s3', 's4'}:
                return None, {'field_path': f'{row.collection}.name',
                              'record_id': row.record_id, 'fact_ids': [], 'evidence': [],
                              'issues': ['model_semantics_review']}, \
                       'model_calculation_scope_unverified', None
            return _read_input(facts, row, name, parameter, documents, value_type)

        entries = {entry['kind']: entry for entry in calculate_risk_chain(
            _inventory_facts(rows), {}, read_input, 'engine', 'adapter')}
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q0')
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '一般')
        warnings = entries['q']['result']['warnings']
        self.assertTrue(any('重复' in warning for warning in warnings))
        self.assertTrue(any('丙烯酸乳液' in warning for warning in warnings))




class ParagraphRiskPotentialTests(unittest.TestCase):
    FRAGMENT = ('Q=0.012＜1、E=E3（低敏感）、M=M2（良），'
                '综合判定项目环境风险潜势为Ⅰ级')

    def test_extracts_risk_potential_from_ocr_line_fragment(self):
        # An EIA report may state "风险潜势" with "项目" as the subject; the
        # OCR line has no "本项目" prefix, so the subject gate must allow it.
        values = {value['kind']: value for _, _, value, _ in assertion_values(
            self.FRAGMENT, ['燕泉水电站'])}
        self.assertEqual(values['combined_risk_grade']['grade'], 'Ⅰ级')
        self.assertEqual(values['q_statement']['q_expression'], '0.012＜1')

    def test_project_subject_not_broadened_for_inventory(self):
        self.assertEqual(list(assertion_values('项目最大储存量为10t', ['燕泉水电站'])), [])


class StageThreeViewTests(unittest.TestCase):
    def test_bounded_stage_three_keeps_source_grade(self):
        # Stage 3's collection list has no source_assertions; the grade must
        # still reach risk_conclusion or 3.1.3 cannot state it.
        evidence = {'evidence_id': 'ev1', 'document_id': 'doc', 'filename': '报告.pdf',
                    'block_id': 'page-52-line-5', 'page': 52,
                    'quote': '综合判定项目环境风险潜势为Ⅰ级'}
        attribute = {
            'attribute_id': 'a1', 'entity_id': 'e1',
            'field_path': 'source_assertions.grade',
            'field': {
                'value': 'Ⅰ级', 'unit': None, 'status': 'needs_review',
                'evidence': [evidence], 'issues': [],
                'candidates': [{'value': 'Ⅰ级', 'status': 'needs_review',
                                'evidence': [evidence], 'issues': []}],
            },
            'evidence_ids': ['ev1'],
        }
        pack = {
            'task_id': 't1', 'enterprise_name': '测试企业', 'report_as_of': None,
            'scope_note': '', 'source_materials': [], 'review_required_facts': [attribute],
            'approved_facts': [], 'review_required_relations': [], 'entities': [],
            'evidence': [evidence], 'calculations': {}, 'missing_fields': [], 'issues': [],
        }
        view, _ = bounded_generation_view(
            pack, {}, [], [], 20000, stage=3, source_budget=5000)
        self.assertEqual(risk_conclusion(view)['source_grades'], ['Ⅰ级'])


class ReportlessRiskGradeTests(unittest.TestCase):
    def test_computes_grade_without_report_or_completeness_declaration(self):
        entries = {entry['kind']: entry for entry in _chain(_facts())}
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q1')
        self.assertEqual(entries['m']['result']['values']['grade'], 'M2')
        self.assertEqual(entries['e_air']['result']['values']['grade'], 'E2')
        self.assertEqual(entries['risk_grade']['result']['values']['grade'], '较大')
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '较大')
        self.assertEqual(entries['enterprise_risk']['result']['status'], 'needs_review')
        self.assertIn('assessment_scope_unspecified', entries['enterprise_risk']['scope_issues'])

    def test_incomplete_control_indicators_block_m_even_if_declared_complete(self):
        facts = _facts()
        facts.risk_assessments[0].fields['scoring_complete'] = _field(
            True, [_candidate(True)])
        facts.risk_scores = [row for row in facts.risk_scores
                             if row.fields['name'].value != '符合环评及批复防护距离']
        entries = {entry['kind']: entry for entry in _chain(facts)}
        self.assertEqual(entries['m']['result']['status'], 'missing_parameters')
        self.assertEqual(entries['m']['blocked_inputs']['indicators'],
                         'incomplete_control_indicators')
        self.assertEqual(entries['m']['blocked_inputs']['scoring_complete'],
                         'scoring_declared_complete_but_rows_incomplete')
        self.assertEqual(entries['risk_grade']['result']['status'], 'missing_parameters')
        self.assertTrue(any('符合环评及批复防护距离' in warning
                            for warning in entries['m']['result']['warnings']))
        conclusion = risk_conclusion({
            'task_id': 't1', 'calculations': {'entries': list(entries.values())}})
        self.assertIn('protection_distance', conclusion['m_blocked']['air'])

    def test_explicit_incomplete_declaration_still_blocks(self):
        facts = _facts()
        facts.risk_assessments[0].fields['inventory_complete'] = _field(
            False, [_candidate(False)])
        entries = {entry['kind']: entry for entry in _chain(facts)}
        self.assertEqual(entries['q']['result']['status'], 'missing_parameters')
        self.assertEqual(entries['q']['blocked_inputs']['inventory_complete'],
                         'inventory_declared_incomplete')

    def test_split_survey_tables_merge_and_conflicts_block(self):
        facts = _facts()
        second = _record('a2', 'risk_assessments', {
            'assessment_id': _field(None, [], 'missing'),
            'medium': _field('air', [_candidate('air')]),
            'population_500m': _field(600, [_candidate(600)]),
            'population_5km': _field(12000, [_candidate(12000)]),
            'special_area_5km': _field(False, [_candidate(False)]),
        })
        facts.risk_assessments.append(second)
        entries = {entry['kind']: entry for entry in _chain(facts)}
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '较大')
        self.assertIn('assessment_records_merged', entries['enterprise_risk']['scope_issues'])

        second.fields['process_score'] = _field(20, [_candidate(20)])
        entries = {entry['kind']: entry for entry in _chain(facts)}
        self.assertEqual(entries['m']['result']['status'], 'missing_parameters')
        self.assertEqual(entries['m']['blocked_inputs']['process_score'],
                         'conflicting_survey_values')

    def test_conclusion_exposes_computed_grade(self):
        conclusion = risk_conclusion({'task_id': 't1', 'calculations': {'entries': _chain(_facts())}})
        self.assertEqual(conclusion['computed']['grade'], '较大')
        self.assertEqual(conclusion['source_grades'], [])

    def test_q0_grade_does_not_require_m_or_e(self):
        entries = {entry['kind']: entry for entry in _chain(_q0_facts())}
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q0')
        self.assertAlmostEqual(entries['q']['result']['values']['q'], 0.002)
        self.assertEqual(entries['m']['applicability'], 'not_applicable')
        self.assertEqual(entries['e_air']['applicability'], 'not_applicable')
        self.assertEqual(entries['risk_grade']['result']['values']['grade'], '一般')
        self.assertEqual(entries['risk_grade']['result']['values']['q_grade'], 'Q0')
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '一般')
        self.assertTrue(any('HJ 169' in warning for warning in entries['q']['result']['warnings']))

    def test_missing_q_is_the_primary_gap_not_m_or_e(self):
        facts = _q0_facts()
        facts.risk_substances[0].fields['mass_t'] = _field(None, [], 'missing')
        entries = {entry['kind']: entry for entry in _chain(facts)}
        self.assertEqual(entries['q']['result']['status'], 'missing_parameters')
        for kind in ('m', 'risk_grade', 'enterprise_risk'):
            self.assertTrue(any('Q未形成' in warning
                                for warning in entries[kind]['result'].get('warnings', [])),
                            kind)


class ChapterThreeGradeTests(unittest.TestCase):
    TABLE = '''## 3.1 风险源识别与风险等级
### 3.1.2 环境风险源及风险因素辨识
表3.1-2 环境风险源及风险因素辨识表〔表题〕
| 事件类型 | 风险源 | 风险物质 | 严重程度 | 发生可能性 | 影响范围 |
|---|---|---|---|---|---|
| 泄漏 | 储罐 | 甲醇 | 较大 | 可能 | 厂区及周边 |
| 火灾 | 储罐 | 甲醇 | 较大 | 可能 | 厂区及周边 |
| 爆炸 | 储罐 | 甲醇 | 较大 | 可能 | 厂区及周边（依据：常压储罐按泄漏/火灾评价） |
### 3.1.3 风险等级确定
'''
    COMPUTED = {'source_grades': [], 'computed': {'grade': '较大'}}
    REPORTED = {'source_grades': ['较大'], 'computed': {'grade': '较大'}}

    def test_accepts_computed_grade_with_basis(self):
        text = self.TABLE + '根据本次资料，按《企业突发环境事件风险分级方法》（HJ 941-2018）评价，企业突发环境风险等级为较大。\n'
        self.assertIsNone(chapter3_issue(text, self.COMPUTED))

    def test_rejects_wrong_computed_grade(self):
        text = self.TABLE + '根据本次资料，按HJ 941-2018评价，企业突发环境风险等级为一般。\n'
        self.assertIn('较大', chapter3_issue(text, self.COMPUTED))

    def test_rejects_qme_details(self):
        text = self.TABLE + '根据本次资料，按HJ 941-2018评价，企业环境风险等级为较大（Q1-M2-E2）。\n'
        self.assertIn('Q/M/E', chapter3_issue(text, self.COMPUTED))

    def test_rejects_report_claim_when_no_source_grade(self):
        text = self.TABLE + '根据《环境风险评估报告》第7章结论，企业环境风险等级为较大。\n'
        self.assertIsNotNone(chapter3_issue(text, self.COMPUTED))

    def test_report_path_still_accepts_report_citation(self):
        text = self.TABLE + '根据《某企业环境风险评估报告》第7章结论，企业环境风险等级为较大。\n'
        self.assertIsNone(chapter3_issue(text, self.REPORTED))

    def test_source_path_accepts_eia_report_with_page(self):
        text = (self.TABLE + '据《新疆乌什县燕子山水电站增效扩容改造工程环境影响报告书》'
                '第6章第52页，项目风险潜势为Ⅰ级（极低风险）。'
                '该结论为来源报告结论，本预案不据此反推参数。\n')
        self.assertIsNone(chapter3_issue(
            text, {'source_grades': ['Ⅰ级'], 'computed': None}))


class RuleModelCorroborationTests(unittest.TestCase):
    """A model value may corroborate a rule value without unlocking model-only data."""

    EVIDENCE = Evidence(document_id='doc', filename='f.docx', parser_version='1.0',
                        section_path=[], block_id='t', start=0, end=3, quote='0.1')

    def _input(self, method, issues):
        fact = Fact(fact_id='f', field_path='risk_substances.mass_t', record_id='r1',
                    value=0.1, raw='0.1', unit='t', subject_id='s', method=method,
                    implementation_status='existing', evidence=[self.EVIDENCE], issues=issues)
        field = FactField(value=0.1, unit='t', status='needs_review',
                          candidates=[fact], issues=issues)
        record = SimpleNamespace(record_id='r1', collection='risk_substances',
                                 fields={'mass_t': field})
        facts = SimpleNamespace(target_subject_id='s', documents=[])
        return _input(facts, record, 'mass_t', 'mass_t', {'doc'}, 'number')

    def test_model_review_issue_does_not_block_rule_value(self):
        value, _source, reason, _scope = self._input('rule', ['model_semantics_review'])
        self.assertEqual(value, 0.1)
        self.assertIsNone(reason)

    def test_model_only_value_is_still_blocked(self):
        value, _source, reason, _scope = self._input('model', ['model_semantics_review'])
        self.assertIsNone(value)
        self.assertEqual(reason, 'model_calculation_scope_unverified')


if __name__ == '__main__':
    unittest.main()
