"""Behavioral tests independent of registry text proofreading."""
import io
import unittest
from copy import deepcopy
from unittest.mock import patch

from docx import Document

from app.standard_blocks.parser import (
    StandardBlockError, find_standard_placeholders, prepare_standard_export,
    validate_writing,
)
from app.standard_blocks.insert import insert_standard_tables


def registry():
    blocks = {}
    for ident, title, medium in [('B-T1', '生产工艺', 'shared'),
                                  ('B-T2', '大气防控', 'air'),
                                  ('B-T6', '水防控', 'water')]:
        blocks[ident] = {'id': ident, 'title': title, 'kind': 'table',
                        'medium': medium, 'slot': ident, 'cols': 3,
                        'standard_ref': 'HJ 941-2018', 'header_rows': 1,
                        'fill_columns': ['企业情况', '企业得分'],
                        'table': {'rows': [
                            {'cells': [{'grid_column': i, 'text': text, 'colspan': 1}
                                       for i, text in enumerate(row)]}
                            for row in [('指标', '企业情况', '企业得分'), ('条件', '', '')]]}}
    blocks['B-G1'] = {'id': 'B-G1', 'kind': 'formula', 'title': 'Q计算公式',
                       'slot': 'formula', 'medium': 'shared',
                       'content': {'latex': r'Q=\frac{q_1}{Q_1}', 'plain': 'Q=q1/Q1',
                                   'variables': [{'symbol': 'q1', 'meaning': '最大存在量', 'unit': 't'}]}}
    blocks['B-G2'] = {'id': 'B-G2', 'kind': 'rule', 'title': 'Q分档规则',
                       'slot': 'tiers', 'medium': 'shared',
                       'content': {'plain': 'Q＜1为Q0；1≤Q＜10为Q1。'}}
    blocks['B-G3'] = {'id': 'B-G3', 'kind': 'formula', 'title': '事故水公式',
                       'slot': 'accident', 'medium': 'water',
                       'content': {
                           'latex': r'V_{\mathrm{总}}=(V_1+V_2+V_3)_{\mathrm{max}}-V_4-V_5',
                           'plain': 'V总=(V1+V2+V3)max−V4−V5',
                           'sub_formulas': [
                               {'latex': r'V_2=\sum Q_{\mathrm{消}}t_{\mathrm{消}}',
                                'plain': 'V2=∑Q消t消'}],
                           'variables': [
                               {'symbol': 'V1', 'meaning': '最大设备或储罐物料量', 'unit': 'm³'},
                               {'symbol': 'V5', 'meaning': '事故废水管道容量', 'unit': 'm³'}]}}
    return blocks


class StandardParserTests(unittest.TestCase):
    def prepare(self, text):
        return prepare_standard_export(text, registry=registry())

    def test_parser_is_separate_from_company_reuse_catalog(self):
        found = find_standard_placeholders('【复用表：旧表】（占位）\n【标准表：B-T1】（占位）')
        self.assertEqual([x.block_id for x in found], ['B-T1'])

    def test_numbered_lists_do_not_reset_primary_standard_block_section(self):
        for line in ('1 普通列表项', '1、普通列表项', '1.2 普通编号内容'):
            with self.subTest(line=line):
                copy, report = self.prepare('7.1.2 M评分\n' + line +
                    '\n表X-Y 工艺〔表题〕\n【标准表：B-T1】')
                self.assertEqual(report['numbers'], {'B-T1': '7.1-1'})
                self.assertIn(line, copy)

    def test_explicit_markdown_and_tagged_headings_do_reset_section(self):
        for heading in ('## 8 其他章', '〔章标题〕8 其他章', '8 其他章〔章标题〕'):
            with self.subTest(heading=heading), self.assertRaises(StandardBlockError):
                self.prepare('7.1.2 M评分\n' + heading +
                             '\n表X-Y 工艺〔表题〕\n【标准表：B-T1】')

    def test_primary_scoring_blocks_reject_current_numeric_m_in_source(self):
        for claim in ('M=25。', '本企业M=25。', 'M总分为25。', '$M=25$。'):
            with self.subTest(claim=claim), self.assertRaises(StandardBlockError):
                prepare_standard_export('7.1.2 M评分\n表X-Y 工艺〔表题〕\n【标准表：B-T1】\n' + claim,
                                        registry=registry(), require_pending_m=True)

    def test_numbering_counts_native_q_table_and_resolves_forward_reference(self):
        text = ('7.1.1 Q计算\n先见【标准表引用：B-T1】。\n'
                '表X-Y Q计算表〔表题〕\n|物质|比值|\n|---|---|\n|甲|2|\n'
                '7.1.2 M评分\n表X-Y 生产工艺〔表题〕\n【标准表：B-T1】（占位）\n'
                '7.2.2 M评分\n见【标准表引用：B-T1】。')
        copy, report = self.prepare(text)
        self.assertIn('表7.1-1 Q计算表', copy)
        self.assertIn('表7.1-2 生产工艺', copy)
        self.assertIn('先见表7.1-2', copy)
        self.assertIn('见表7.1-2', copy)
        self.assertEqual(report['numbers']['B-T1'], '7.1-2')

    def test_pre_numbered_reference_does_not_duplicate_table_number(self):
        text = ('7.2.2 M评分\n表X-Y 生产工艺〔表题〕\n【标准表：B-T1】\n'
                '见表7.2-1【标准表引用：B-T1】，另见表7.2-1表7.2-2。')
        copy, report = self.prepare(text)
        self.assertEqual(report['numbers']['B-T1'], '7.2-1')
        self.assertIn('见表7.2-1，', copy)
        self.assertNotIn('表7.2-1表7.2-1', copy)
        # Different adjacent numbers are intentional and must survive.
        self.assertIn('表7.2-1表7.2-2', copy)

    def test_formula_and_rules_do_not_consume_table_number(self):
        text = ('7.2.1 Q计算\n表X-Y Q公式〔表题〕\n【标准表：B-G1】\n'
                '【标准表：B-G2】\n7.2.2 M评分\n表X-Y 水防控〔表题〕\n【标准表：B-T6】\n'
                '正文见【标准表引用：B-G1】。')
        copy, report = self.prepare(text)
        self.assertIn(r'\frac{q_1}{Q_1}', copy)
        self.assertIn('最大存在量', copy)
        self.assertIn('Q＜1为Q0', copy)
        self.assertIn('第7.2.1节', copy)
        self.assertEqual(report['numbers']['B-T6'], '7.2-1')
        self.assertNotIn('表X-Y', copy)

    def test_accident_water_formula_expands_once_without_table_number(self):
        text = ('〔章标题〕4 突发环境事件及其后果分析\n'
                '### 4.2 突发环境事件情景源强分析\n'
                '#### 4.2.3 事故废水源强分析〔小节标题〕\n'
                '【标准表：B-G3】\n'
                '本项目缺少Q消、t消、V4、V5参数，本次不代入计算。')
        copy, report = self.prepare(text)
        self.assertIn(r'V_{\mathrm{总}}', copy)
        self.assertIn(r'V_2=\sum', copy)
        self.assertIn('V1：最大设备或储罐物料量', copy)
        self.assertIn('V5：事故废水管道容量', copy)
        self.assertNotIn('【标准表', copy)
        self.assertEqual(report['expanded'], ['B-G3'])
        self.assertEqual(report['numbers'], {})

    def test_accident_water_formula_rejects_wrong_section_and_duplicate(self):
        for text in (
                '#### 4.2.2 其他源强〔小节标题〕\n【标准表：B-G3】',
                '#### 4.2.3 事故废水源强分析〔小节标题〕\n'
                '【标准表：B-G3】\n【标准表：B-G3】'):
            with self.subTest(text=text), self.assertRaises(StandardBlockError):
                self.prepare(text)

    def test_water_only_can_own_shared_block(self):
        copy, report = self.prepare('7.2.2 M评分\n表X-Y 生产工艺〔表题〕\n【标准表：B-T1】')
        self.assertEqual(report['numbers']['B-T1'], '7.2-1')

    def test_rejects_unknown_unresolved_duplicate_and_cross_medium(self):
        bad = ['7.1.2 M\n【标准表：B-T9】',
               '7.1.2 M\n见【标准表引用：B-T1】',
               '7.1.2 M\n表X-Y 工艺〔表题〕\n【标准表：B-T1】\n表X-Y 工艺〔表题〕\n【标准表：B-T1】',
               '7.1.2 M\n表X-Y 水防控〔表题〕\n【标准表：B-T6】',
               '7.1.3 E\n表X-Y 工艺〔表题〕\n【标准表：B-T1】',
               '7.1.2 M\n企业情况【标准表：B-T1】',
               '7.1.2 M\n【标准表 B-T1】']
        for text in bad:
            with self.subTest(text=text), self.assertRaises(StandardBlockError):
                self.prepare(text)

    def test_missing_caption_is_reported_not_silently_invented(self):
        with self.assertRaises(StandardBlockError):
            self.prepare('7.1.2 M\n【标准表：B-T1】')

    def test_q0_validation_forbids_scoring_criteria_even_as_reference(self):
        text = '7.1.2 M\n表X-Y 工艺〔表题〕\n【标准表：B-T1】'
        issues = validate_writing(text, q_by_medium={'air': 0.5}, registry=registry())
        self.assertTrue(any('Q0' in issue for issue in issues))

    def test_no_standard_tokens_preserves_legacy_text(self):
        text = '7.1.1 Q\n表3-8 旧表\n|A|B|\n|1|2|'
        self.assertEqual(self.prepare(text)[0], text)

    def test_header_rows_are_all_repeatable(self):
        from app.reuse.insert import table_xml
        from lxml import etree
        block = registry()['B-T1']
        block['header_rows'] = 2
        xml = etree.fromstring(table_xml(block).encode())
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        self.assertEqual(len(xml.findall('.//w:tblHeader', ns)), 2)


class StandardInsertionTests(unittest.TestCase):
    @staticmethod
    def document(text):
        doc = Document()
        for line in text.splitlines():
            doc.add_paragraph(line)
        return doc

    def test_inserts_without_company_catalog_and_marks_missing_fill(self):
        blocks = registry()
        before = deepcopy(blocks)
        with patch('app.standard_blocks.insert.load_registry', return_value=blocks):
            data, report = insert_standard_tables(self.document('表7.1-1 生产工艺\n【标准表：B-T1】（占位）'))
        doc = Document(io.BytesIO(data))
        self.assertEqual(len(doc.tables), 1)
        self.assertEqual(doc.tables[0].cell(1, 1).text, '未评价')
        self.assertTrue(report['blocked'])
        self.assertEqual(blocks, before)
        self.assertNotIn('【标准表', '\n'.join(p.text for p in doc.paragraphs))

    def test_blank_preview_and_duplicate_failure(self):
        with patch('app.standard_blocks.insert.load_registry', return_value=registry()):
            data, _ = insert_standard_tables(self.document('【标准表：B-T1】'), preview_blank=True)
            self.assertEqual(Document(io.BytesIO(data)).tables[0].cell(1, 1).text, '')
            with self.assertRaises(StandardBlockError):
                insert_standard_tables(self.document('【标准表：B-T1】\n【标准表：B-T1】'))

    def test_unresolved_references_unknown_and_nested_tokens_block_export(self):
        with patch('app.standard_blocks.insert.load_registry', return_value=registry()):
            for text in ['【标准表引用：B-T1】', '【标准表：B-T9】']:
                with self.subTest(text=text), self.assertRaises(StandardBlockError):
                    insert_standard_tables(self.document(text))
            doc = Document()
            doc.add_table(rows=1, cols=1).cell(0, 0).text = '【标准表：B-T1】'
            with self.assertRaises(StandardBlockError):
                insert_standard_tables(doc)

    def test_missing_fill_cannot_be_exported_with_a_definite_m_number(self):
        with patch('app.standard_blocks.insert.load_registry', return_value=registry()):
            with self.assertRaises(StandardBlockError):
                insert_standard_tables(self.document('7.1.2 M评分\nM=25。\n【标准表：B-T1】'))

    def test_missing_fill_guard_reads_native_equations_and_chinese_adjacent_m(self):
        from app.exports.omml import latex_to_omml
        from docx.oxml import parse_xml
        with patch('app.standard_blocks.insert.load_registry', return_value=registry()):
            for claim in ('M=25', 'M总分为25'):
                for blank in (False, True):
                    with self.subTest(claim=claim, blank=blank):
                        doc = self.document('【标准表：B-T1】')
                        paragraph = doc.add_paragraph('本企业')
                        paragraph._p.append(parse_xml(latex_to_omml(claim)))
                        paragraph.add_run('。')
                        with self.assertRaises(StandardBlockError):
                            insert_standard_tables(doc, preview_blank=blank)

    def test_missing_fill_guard_reads_equations_in_table_and_header_footer(self):
        from app.exports.omml import latex_to_omml
        from docx.oxml import parse_xml
        with patch('app.standard_blocks.insert.load_registry', return_value=registry()):
            for location in ('table', 'header', 'footer'):
                with self.subTest(location=location):
                    doc = self.document('【标准表：B-T1】')
                    if location == 'table':
                        paragraph = doc.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0]
                    else:
                        paragraph = getattr(doc.sections[0], location).paragraphs[0]
                    paragraph._p.append(parse_xml(latex_to_omml('M=25')))
                    with self.assertRaises(StandardBlockError):
                        insert_standard_tables(doc)

    def test_no_token_bytes_are_returned_byte_identical(self):
        document = self.document('普通内容')
        stream = io.BytesIO()
        document.save(stream)
        original = stream.getvalue()
        self.assertEqual(insert_standard_tables(original)[0], original)


if __name__ == '__main__':
    unittest.main()
