"""Risk tables without scope/medium columns must still be recognized."""
import unittest

from app.calculations.writing_facts import calculate_writing_facts
from app.enterprise_facts.rules import extract_rules
from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.enterprise_facts.tables import (classify_table, header_field, logical_rows,
                                         unit_from_header)
from app.enterprise_facts.validation import resolve_facts
from app.reference_library.schemas import (Block, ParsedReport, TableCell, TableData,
                                           TableRow)


def _block(*rows):
    return Block(block_id='t1', order=1, kind='table', text='', table=TableData(
        table_id='t1', rows=[
            TableRow(cells=[TableCell(cell_id=f't1:r{r}:c{c}', text=text, grid_column=c)
                            for c, text in enumerate(cells)])
            for r, cells in enumerate(rows)]))


def _classify(*rows, title):
    collection, header_index, mapping = classify_table(logical_rows(_block(*rows)), title)
    return collection, {field for field, _ in mapping.values()}


class RiskTableRecognitionTests(unittest.TestCase):
    def test_substance_table_without_scope_or_medium(self):
        collection, fields = _classify(
            ('物质名称', '最大存在量(t)', '临界量(t)', '临界量依据'),
            ('甲醇', '50', '10', 'HJ 941-2018 表1'),
            title='3.3 涉及环境风险物质情况 / 表3.3-1 涉气风险物质一览表')
        self.assertEqual(collection, 'risk_substances')
        self.assertEqual(fields, {'name', 'mass_t', 'threshold_t', 'basis'})

    def test_substance_table_without_scope_and_without_basis(self):
        collection, fields = _classify(
            ('风险物质名称', '最大储存量', '临界量'),
            ('甲苯', '20', '10'),
            title='风险物质识别表')
        self.assertEqual(collection, 'risk_substances')
        self.assertEqual(fields, {'name', 'mass_t', 'threshold_t'})

    def test_score_table_without_scope_or_medium(self):
        collection, fields = _classify(
            ('评价指标', '分值', '评分依据'),
            ('生产工艺', '10', '工艺评分'),
            title='表7-2 风险防控措施评分表')
        self.assertEqual(collection, 'risk_scores')
        self.assertEqual(fields, {'name', 'score', 'basis'})

    def test_survey_table_without_scope_or_medium(self):
        collection, fields = _classify(
            ('500米范围人口', '5公里范围人口', '5公里特殊区域'),
            ('600', '12000', '否'),
            title='表7-1 环境风险受体调查表')
        self.assertEqual(collection, 'risk_assessments')
        self.assertEqual(fields, {'population_500m', 'population_5km', 'special_area_5km'})

    def test_generic_material_table_is_not_a_risk_substance_table(self):
        collection, _ = _classify(
            ('名称', '年用量(t/a)', '最大储存量(t)'),
            ('甲醇', '100', '20'),
            title='原辅材料一览表')
        self.assertNotEqual(collection, 'risk_substances')

    def test_generic_quantity_table_is_not_a_risk_score_table(self):
        collection, _ = _classify(
            ('名称', '数量', '规格'),
            ('灭火器', '10', '4kg'),
            title='应急物资清单')
        self.assertNotEqual(collection, 'risk_scores')

    def test_extraction_adds_medium_from_table_caption(self):
        rows = [('物质名称', '最大存在量(t)', '临界量(t)', '临界量依据'),
                ('甲醇', '50', '10', 'HJ 941-2018 表1')]
        table = _block(*rows)
        table.text = '\t'.join(text for row in rows for text in row)
        table.order = 2
        table.section_path = ['3.3 涉及环境风险物质情况']
        caption = Block(block_id='p1', order=1, kind='paragraph',
                        text='表3.3-1 涉气风险物质一览表',
                        section_path=['3.3 涉及环境风险物质情况'])
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[caption, table])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = TaskConfig(task_id='t', target_subject_id='s', report_as_of=None,
                          subjects=[Subject(subject_id='s', name='测试有限公司')],
                          documents=[binding])
        candidates = extract_rules(report, binding, task).candidates
        self.assertEqual([item.value for item in candidates
                          if item.field_path == 'risk_substances.medium'], ['air'])
        self.assertEqual([item.value for item in candidates
                          if item.field_path == 'risk_substances.name'], ['甲醇'])

    def test_q_table_with_formula_symbols_and_title_row(self):
        # The Q-table shape used by the EIA: a merged title row precedes the
        # header row, and the mass header carries both q and (t).
        collection, fields = _classify(
            ('表4-12 本项目危险物质Q值确定表',),
            ('序号', '物质名称', '最大储存量q(t)', '临界量Q', 'q/Q', '存储位置'),
            ('1', '危废', '0.1', '50', '0.002', '危废暂存间'),
            title='表4-12 本项目危险物质Q值确定表')
        self.assertEqual(collection, 'risk_substances')
        self.assertEqual(fields, {'name', 'mass_t', 'threshold_t'})

    def test_q_table_with_subscripted_formula_symbols_and_total_row(self):
        collection, fields = _classify(
            ('序号', '名称', '临界量（t）Q1', '本项目最大储量（t）q1', 'q1/Q1'),
            ('1', '机油', '2500', '0.2', '0.00008'),
            ('2', '废机油', '2500', '0.2', '0.00008'),
            ('Q', 'Q', 'Q', 'Q', '0.00016'),
            title='表4-24 本项目危险物质Q值确定表')
        self.assertEqual(collection, 'risk_substances')
        self.assertEqual(fields, {'name', 'mass_t', 'threshold_t'})

    def test_q_table_with_subscripted_headers_extracts_rule_substances(self):
        rows = [
            ('序号', '名称', '临界量（t）Q1', '本项目最大储量（t）q1', 'q1/Q1'),
            ('1', '机油', '2500', '0.2', '0.00008'),
            ('2', '废机油', '2500', '0.2', '0.00008'),
            ('Q', 'Q', 'Q', 'Q', '0.00016'),
        ]
        table = _block(*rows)
        table.text = '\t'.join(text for row in rows for text in row)
        table.order = 2
        table.section_path = ['3.3 涉及环境风险物质情况']
        caption = Block(block_id='p1', order=1, kind='paragraph',
                        text='表3.3-2 环境风险物质识别表',
                        section_path=['3.3 涉及环境风险物质情况'])
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[caption, table])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = TaskConfig(task_id='t', target_subject_id='s', report_as_of=None,
                          subjects=[Subject(subject_id='s', name='测试有限公司')],
                          documents=[binding])
        candidates = extract_rules(report, binding, task).candidates
        names = [c for c in candidates if c.field_path == 'risk_substances.name']
        self.assertEqual([c.value for c in names if c.value != 'Q'], ['机油', '废机油'])
        self.assertTrue(any(c.value == 'Q' and 'reported_total' in c.issues for c in names))

    def test_q_table_with_subscripted_headers_computes_q0(self):
        rows = [
            ('序号', '名称', '临界量（t）Q1', '本项目最大储量（t）q1', 'q1/Q1'),
            ('1', '机油', '2500', '0.2', '0.00008'),
            ('2', '废机油', '2500', '0.2', '0.00008'),
            ('Q', 'Q', 'Q', 'Q', '0.00016'),
        ]
        table = _block(*rows)
        table.text = '\t'.join(text for row in rows for text in row)
        table.order = 3
        table.section_path = ['3.3 涉及环境风险物质情况']
        identity = Block(block_id='p0', order=1, kind='paragraph', text='测试有限公司Q0')
        caption = Block(block_id='p1', order=2, kind='paragraph',
                        text='表3.3-2 环境风险物质识别表',
                        section_path=['3.3 涉及环境风险物质情况'])
        report = ParsedReport(document_id='d-q0', filename='source-q0.docx',
                              blocks=[identity, caption, table])
        binding = DocumentBinding(path='source-q0.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = TaskConfig(task_id='t', target_subject_id='s', report_as_of='2026-12-02',
                          subjects=[Subject(subject_id='s', name='测试有限公司Q0')],
                          documents=[binding])
        candidates = extract_rules(report, binding, task).candidates
        facts = resolve_facts(task, candidates)
        facts.documents = [{'document_id': 'd-q0', 'filename': 'source-q0.docx',
                            'document_role': 'target_material', 'subject_id': 's',
                            'status': 'processed', 'parser_version': '1.0'}]
        entries = calculate_writing_facts(facts)['entries']
        q_air = next(e for e in entries if e['kind'] == 'q' and e.get('medium') == 'air')
        self.assertEqual(q_air['result']['status'], 'needs_review')
        self.assertAlmostEqual(q_air['result']['values']['q'], 0.00016)
        self.assertEqual(q_air['result']['values']['grade'], 'Q0')
        enterprise = next(e for e in entries if e['kind'] == 'enterprise_risk')
        self.assertEqual(enterprise['result']['values']['grade'], '一般')

    def test_hj941_maximum_total_wording_is_recognized(self):
        for mass_header in ('最大存在总量(t)', '风险物质最大存在总量(t)',
                            '最大存储量(t)', '最大贮存量(t)', '最大存放量(t)'):
            collection, fields = _classify(
                ('物质名称', mass_header, '临界量(t)'),
                ('甲醇', '20', '10'),
                title='风险物质识别表')
            self.assertEqual(collection, 'risk_substances', mass_header)
            self.assertEqual(fields, {'name', 'mass_t', 'threshold_t'}, mass_header)

    def test_score_table_with_control_indicator_wording(self):
        collection, fields = _classify(
            ('序号', '防控指标', '指标分值', '评分依据'),
            ('1', '生产工艺', '10', '低'),
            title='表7-2 风险防控措施评分表')
        self.assertEqual(collection, 'risk_scores')
        self.assertEqual(fields, {'name', 'score', 'basis'})

    def test_receptor_table_with_receptor_name_wording(self):
        collection, fields = _classify(
            ('序号', '受体名称', '方位', '距离(m)', '人口(人)'),
            ('1', '村', '东', '500', '600'),
            title='表3.2-1 环境风险受体调查表')
        self.assertEqual(collection, 'receptors')
        self.assertEqual(fields, {'name', 'direction', 'distance', 'population'})

    def test_header_units_ignore_formula_symbols_and_qualifiers(self):
        cases = {
            '最大储存量q(t)': 't',
            '最大储存量(q/t)': 't',
            '临界量(Q/t)': 't',
            '最大存在量（折纯，t）': 't',
            '最大储存量(吨)': '吨',
            '最大储存量(t/a)': 't/a',
        }
        for header, unit in cases.items():
            self.assertEqual(unit_from_header(header), unit, header)
        for header, field in {
            '最大储存量q(t)': 'mass_t', '临界量Q': 'threshold_t',
            '最大存在量w(t)': 'mass_t', '最大存在总量(t)': 'mass_t',
        }.items():
            self.assertEqual(header_field('risk_substances', header), field, header)

    def test_extraction_binds_threshold_unit_from_mass_and_resolves_name(self):
        rows = [
            ('物危害程度的分级。本项目涉及的风险物质主要为废润滑油。'
             '最大储量按0.1t计算。表4-12 本项目危险物质Q值确定表',),
            ('序号', '物质名称', '最大储存量q(t)', '临界量Q', 'q/Q'),
            ('1', '危废', '0.1', '50', '0.002'),
            ('根据《建设项目环境风险评价技术导则》(HJ169-2018)中的附录C。',),
        ]
        table = _block(*rows)
        table.text = '\t'.join(text for row in rows for text in row)
        table.order = 2
        table.section_path = ['4.2 环境风险评价']
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[table])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = TaskConfig(task_id='t', target_subject_id='s', report_as_of=None,
                          subjects=[Subject(subject_id='s', name='测试有限公司')],
                          documents=[binding])
        candidates = {item.field_path: item for item in extract_rules(report, binding, task).candidates
                      if item.field_path.startswith('risk_substances.')}
        self.assertEqual(candidates['risk_substances.name'].value, '废润滑油')
        self.assertIn('substance_name_from_narrative', candidates['risk_substances.name'].issues)
        self.assertEqual(candidates['risk_substances.mass_t'].value, 0.1)
        self.assertEqual(candidates['risk_substances.mass_t'].unit, 't')
        self.assertEqual(candidates['risk_substances.threshold_t'].value, 50)
        self.assertEqual(candidates['risk_substances.threshold_t'].unit, 't')
        self.assertIn('unit_inferred', candidates['risk_substances.threshold_t'].issues)
        self.assertEqual(candidates['risk_substances.basis'].value, 'HJ169-2018')
        self.assertIn('threshold_standard_mismatch', candidates['risk_substances.basis'].issues)


if __name__ == '__main__':
    unittest.main()
