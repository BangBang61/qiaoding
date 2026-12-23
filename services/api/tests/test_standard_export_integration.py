"""Standard blocks must resolve on every public Word export path."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from docx import Document

from app.exports.docx import export_plan
from app.exports.v8 import RISK_PROFILE, normalize_table_captions, render_bytes
from app.standard_blocks.fill import build_fill
from app.standard_blocks.registry import load_registry


TEMPLATE = Path(__file__).resolve().parents[3] / 'templates' / 'v8-risk-template.docx'
FIXTURES = Path(__file__).parent / 'fixtures' / 'standard_blocks'


def document_xml(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read('word/document.xml').decode('utf-8')


class StandardCaptionIntegrationTests(unittest.TestCase):
    def test_plain_numbered_list_does_not_reset_existing_section_scope(self):
        result = normalize_table_captions('〔节标题〕3.3 企业信息\n1 普通列表项\n表0 企业事实表〔表题〕\n| 项目 | 值 |\n| --- | --- |\n| A | 1 |')
        self.assertIn('表3.3-1 企业事实表〔表题〕', result)

    def test_native_q_template_number_is_replaced_without_retaining_sentinel(self):
        result = normalize_table_captions('7.1.1 Q计算\n表X-Y Q计算表〔表题〕\n| 物质 | 值 |\n| --- | --- |\n| A | 1 |')
        self.assertIn('表7.1-1 Q计算表〔表题〕', result)
        self.assertNotIn('表X-Y', result)

    def test_instantiated_placeholder_caption_is_renumbered_with_prose(self):
        result = normalize_table_captions(
            '7.1.1 Q计算\n各物质比值见表X-1。\n表X-1 Q计算表〔表题〕\n'
            '| 物质 | 值 |\n| --- | --- |\n| A | 1 |')
        self.assertIn('表7.1-1 Q计算表〔表题〕', result)
        self.assertIn('各物质比值见表7.1-1。', result)
        self.assertNotIn('表X-1', result)

    def test_reference_caption_is_removed_and_prose_points_to_block(self):
        from app.standard_blocks.parser import prepare_standard_export
        text = ('7.1.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】\n'
                '表X-Y Q计算表〔表题〕\n| 物质 | q |\n| --- | --- |\n| 甲 | 2 |\n'
                '7.1.2 M评价\n表X-Y 企业生产工艺过程评估〔表题〕\n【标准表：B-T1】\n'
                '7.2.2 M评价\n企业生产工艺过程评估见表X-8。\n\n'
                '表X-8 企业生产工艺过程评估〔表题〕\n\n【标准表引用：B-T1】\n')
        prepared, report = prepare_standard_export(text)
        self.assertNotIn('表X-8', prepared)
        self.assertNotIn('表X-Y', prepared)
        self.assertIn('企业生产工艺过程评估见表7.1-2。', prepared)
        self.assertEqual(report['removed_reference_captions'][0]['block_id'], 'B-T1')

    def test_native_q_and_standard_tables_share_parent_scope_numbering(self):
        for heading in ('7.1.2 M评价', '#### 7.1.2 M评价', '〔小节标题〕7.1.2 M评价'):
            with self.subTest(heading=heading):
                text = '\n'.join([
                    '7.1.1 Q计算', '表0 Q计算表〔表题〕',
                    '| 物质 | q/Q |', '| --- | --- |', '| A | 1 |',
                    heading, '表0 生产工艺评分表〔表题〕', '【标准表：B-T1】',
                    '表0 风险防控评分表〔表题〕', '【标准表：B-T2】',
                    '7.2.2 水环境M评价', '表0 水环境评分表〔表题〕', '【标准表：B-T6】',
                ])
                result = normalize_table_captions(text)
                self.assertIn('表7.1-1 Q计算表〔表题〕', result)
                self.assertIn('表7.1-2 生产工艺评分表〔表题〕', result)
                self.assertIn('表7.1-3 风险防控评分表〔表题〕', result)
                self.assertIn('表7.2-1 水环境评分表〔表题〕', result)

    def test_formula_and_rule_tokens_do_not_consume_table_numbers(self):
        result = normalize_table_captions('\n'.join([
            '〔节标题〕7.1 大气环境', 'Q说明〔表题〕', '【标准表：B-G1】',
            '规则说明〔表题〕', '【标准表：B-G2】',
            '表0 评分表〔表题〕', '【标准表：B-T1】',
        ]))
        self.assertIn('Q说明〔表题〕', result)
        self.assertIn('规则说明〔表题〕', result)
        self.assertIn('表7.1-1 评分表〔表题〕', result)


class DirectStandardExportTests(unittest.TestCase):
    def test_unfilled_scoring_tables_reject_numeric_m_before_math_rendering(self):
        from app.standard_blocks.parser import StandardBlockError
        for claim in ('M=25。', '本企业M=25。', 'M总分为25。', '$M=25$。',
                      'M分值为25。', 'M总分25。', 'M得分：25。', '**M**=25。', '$M$=25。'):
            text = '7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】\n' + claim
            for name, renderer in (
                    ('basic', lambda: export_plan('风险评估', text)),
                    ('v8', lambda: render_bytes(text, TEMPLATE, profile=RISK_PROFILE))):
                with self.subTest(claim=claim, renderer=name), self.assertRaises(StandardBlockError):
                    renderer()

    def test_unfilled_scoring_rejects_enterprise_score_label(self):
        from app.standard_blocks.parser import StandardBlockError
        text = '7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】\n企业得分99分。'
        for renderer in (lambda: export_plan('风险评估', text),
                         lambda: render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            with self.subTest(renderer=renderer), self.assertRaises(StandardBlockError):
                renderer()

    def test_filled_export_writes_ledger_values_and_allows_matching_m(self):
        fixture = json.loads((FIXTURES / 'q_ge1.json').read_text(encoding='utf-8'))
        fill, expected = build_fill(load_registry(), fixture['entries'])
        report = {}
        data = export_plan('合成标准块示例', fixture['markdown'],
                           standard_report=report, fill=fill, expected_m=expected)
        xml = document_xml(data)
        self.assertEqual(report['blocked'], [])
        self.assertEqual(set(report['filled']), {'B-T1', 'B-T2', 'B-T6'})
        self.assertNotIn('未评价', xml)
        self.assertIn('不具备厂界有毒有害气体泄漏监控预警系统', xml)
        self.assertIn('生活污水纳管排入城镇污水处理厂', xml)

    def test_filled_export_rejects_mismatched_m(self):
        from app.standard_blocks.parser import StandardBlockError
        fixture = json.loads((FIXTURES / 'q_ge1.json').read_text(encoding='utf-8'))
        fill, expected = build_fill(load_registry(), fixture['entries'])
        text = fixture['markdown'].replace('M=25', 'M=99')
        with self.assertRaises(StandardBlockError):
            export_plan('合成标准块示例', text, fill=fill, expected_m=expected)

    def test_unfilled_scoring_allows_q_and_component_scores_and_qualified_m_history(self):
        text = ('7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】\n'
                'Q=25。工艺得分为10分，防控得分为15分，M待补充。M1表示第一档。\n'
                '原报告记载 M=25。\n标准分档包括 M=0。\n若 M=25，则按相应区间分档。')
        for data in (export_plan('风险评估', text), render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            self.assertNotIn('【标准表', document_xml(data))
            self.assertIn('未评价', document_xml(data))

    def test_formula_and_rule_direct_exports_expand_without_tables(self):
        text = '〔章标题〕7 风险等级\n7.1.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】'
        for data in (export_plan('风险评估', text), render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            self.assertNotIn('【标准表', document_xml(data))
            self.assertEqual(len(Document(io.BytesIO(data)).tables), 0)
            self.assertIn('<m:oMath', document_xml(data))

    def test_formula_variables_and_rule_symbols_render_as_native_equations(self):
        import re
        text = '〔章标题〕7 风险等级\n7.1.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】'
        for data in (export_plan('风险评估', text),
                     render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            xml = document_xml(data)
            self.assertNotIn('$', xml)
            self.assertNotIn('Q＜1', xml)
            self.assertGreaterEqual(xml.count('<m:oMath'), 10)
            math_text = re.findall(r'<m:t[^>]*>(.*?)</m:t>', xml)
            # Variable definitions: q1…qn / Q1…Qn as subscripted equations.
            self.assertIn('q', math_text)
            self.assertIn('…', math_text)
            # Q tiers: Q0–Q3 and ≤/≥ comparisons as equations.
            self.assertIn('≤', math_text)
            self.assertIn('≥', math_text)
            self.assertIn('0', math_text)

    def test_standard_table_cells_render_native_equations(self):
        import re
        text = ('〔章标题〕7 风险等级\n'
                '7.1.2 M评分\n表X-Y M类型〔表题〕\n【标准表：B-T3】\n'
                '7.1.4 等级确定\n表X-Y 矩阵〔表题〕\n【标准表：B-T5】')
        for data in (export_plan('风险评估', text),
                     render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            xml = document_xml(data)
            self.assertNotIn('$', xml)
            self.assertNotIn('M＜25', xml)
            self.assertNotIn('Q＜10', xml)
            self.assertGreaterEqual(xml.count('<m:oMath'), 30)
            math_text = re.findall(r'<m:t[^>]*>(.*?)</m:t>', xml)
            self.assertIn('≤', math_text)
            self.assertIn('≥', math_text)
            self.assertIn('Q', math_text)
            self.assertIn('M', math_text)

    def test_accident_water_formula_exports_without_tables(self):
        text = ('〔章标题〕4 突发环境事件及其后果分析\n'
                '#### 4.2.3 事故废水源强分析〔小节标题〕\n'
                '【标准表：B-G3】\n'
                '本项目缺少Q消、t消、V4、V5参数，本次不代入计算。')
        for data in (export_plan('风险评估', text),
                     render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            xml = document_xml(data)
            self.assertNotIn('【标准表', xml)
            self.assertEqual(len(Document(io.BytesIO(data)).tables), 0)
            self.assertIn('<m:oMath', xml)
            # Variables render as native equations: V with subscript 1, not "V1" text.
            self.assertIn('<m:sSub>', xml)
            self.assertIn('最大一个容量的设备或储罐的物料量', xml)
            self.assertIn('本次不代入计算', xml)

    def test_direct_export_exposes_numbering_and_unfilled_table_report(self):
        text = '7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】'
        for renderer in (lambda report: export_plan('风险评估', text, standard_report=report),
                         lambda report: render_bytes(text, TEMPLATE, profile=RISK_PROFILE,
                                                     standard_report=report)):
            with self.subTest(renderer=renderer):
                report = {}
                data = renderer(report)
                self.assertEqual(report['numbers'], {'B-T1': '7.1-1'})
                self.assertEqual(report['inserted'], [{'block_id': 'B-T1', 'blocked': True}])
                self.assertEqual(report['blocked'], ['B-T1'])
                self.assertIn('未评价', document_xml(data))
                self.assertNotIn('【标准表', document_xml(data))

    def test_basic_direct_export_inserts_standard_table_and_resolves_reference(self):
        data = export_plan('风险评估', '7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】\n参见【标准表引用：B-T1】。')
        doc = Document(io.BytesIO(data))
        self.assertEqual(len(doc.tables), 1)
        self.assertIn('表7.1-1', '\n'.join(p.text for p in doc.paragraphs))
        self.assertNotIn('【标准表', document_xml(data))

    def test_v8_direct_export_inserts_standard_table_and_resolves_reference(self):
        data = render_bytes('〔章标题〕7 风险等级\n7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】\n参见【标准表引用：B-T1】。',
                            TEMPLATE, profile=RISK_PROFILE)
        self.assertEqual(len(Document(io.BytesIO(data)).tables), 1)
        self.assertNotIn('【标准表', document_xml(data))
        self.assertIn('表7.1-1', document_xml(data))

    def test_direct_export_rejects_unbound_references(self):
        for renderer in (lambda text: export_plan('风险评估', text),
                         lambda text: render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            with self.subTest(renderer=renderer):
                with self.assertRaises(ValueError):
                    renderer('〔章标题〕7 风险等级\n参见【标准表引用：B-T1】。')

    def test_plain_exports_keep_existing_content(self):
        text = '〔章标题〕7 风险等级\n普通正文。\n表7-1 企业事实表〔表题〕\n| 项目 | 值 |\n| --- | --- |\n| A | 1 |'
        for data in (export_plan('风险评估', text), render_bytes(text, TEMPLATE, profile=RISK_PROFILE)):
            doc = Document(io.BytesIO(data))
            self.assertIn('普通正文。', [p.text for p in doc.paragraphs])
            self.assertEqual(len(doc.tables), 1)


class StandardExportBoundaryTests(unittest.TestCase):
    def test_render_document_passes_ledger_fill_to_basic_export(self):
        from app.config import Settings
        from app.generation.api import render_document
        fixture = json.loads((FIXTURES / 'q_ge1.json').read_text(encoding='utf-8'))
        fill, expected = build_fill(load_registry(), fixture['entries'])
        data, renderer = render_document(
            Settings(v8_risk_template_docx=None), '风险评估', fixture['markdown'],
            document_type='risk_assessment', fill=fill, expected_m=expected)
        self.assertEqual(renderer, 'basic')
        xml = document_xml(data)
        self.assertNotIn('未评价', xml)
        self.assertIn('不具备厂界有毒有害气体泄漏监控预警系统', xml)

    def test_v8_standard_error_does_not_try_basic_fallback(self):
        from app.config import Settings
        from app.generation.api import render_document
        from app.standard_blocks.parser import StandardBlockError
        with patch('app.generation.api.export_plan', side_effect=AssertionError('unexpected fallback')):
            with self.assertRaises(StandardBlockError):
                render_document(Settings(v8_risk_template_docx=TEMPLATE), '风险评估',
                                '7.1.2 M评价\n【标准表引用：B-T1】', document_type='risk_assessment')

    def test_document_api_persists_standard_report_and_returns_resolved_docx(self):
        from app.config import Settings
        from app.generation.api import document
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'TOC_UPDATE_VIA_WORD': '0'}):
            run_id = uuid4()
            root = Path(directory) / 'plans' / str(run_id)
            root.mkdir(parents=True)
            (root / 'manifest.json').write_text(json.dumps({
                'status': 'complete', 'title': '风险评估', 'document_type': 'risk_assessment'}), encoding='utf-8')
            text = '7.1.2 M评价\n表X-Y 评分表〔表题〕\n【标准表：B-T1】'
            (root / 'plan.md').write_text(text, encoding='utf-8')
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
                settings=Settings(data_dir=Path(directory), figures_enabled=False, reuse_enabled=False))))
            response = document(run_id, request)
            report = json.loads((root / 'standard-blocks-report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['numbers'], {'B-T1': '7.1-1'})
            self.assertEqual(report['blocked'], ['B-T1'])
            self.assertNotIn('【标准表', document_xml(response.body))
            self.assertEqual((root / 'plan.md').read_text(encoding='utf-8'), text)

    def test_render_cli_persists_standard_report_with_completed_docx(self):
        from app.generation.cli import cmd_render
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'TOC_UPDATE_VIA_WORD': '0'}):
            markdown = Path(directory) / 'risk.md'
            markdown.write_text('7.1.2 M评价\n表0 评分表〔表题〕\n【标准表：B-T1】', encoding='utf-8')
            output = markdown.with_suffix('.docx')
            args = SimpleNamespace(md=str(markdown), template=str(TEMPLATE), out=str(output),
                                   document_type='risk_assessment', title='风险评估', company_name=None,
                                   plan_version=None, compilation_date=None, figures_dir=None)
            self.assertEqual(cmd_render(args), 0)
            report = json.loads((markdown.parent / 'standard-blocks-report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['numbers'], {'B-T1': '7.1-1'})
            self.assertEqual(report['blocked'], ['B-T1'])
            self.assertNotIn('【标准表', document_xml(output.read_bytes()))

    def test_document_api_returns_conflict_instead_of_fallback_for_bad_reference(self):
        from app.config import Settings
        from app.generation.api import document
        from fastapi import HTTPException
        for template in (None, TEMPLATE):
            with self.subTest(template=template), tempfile.TemporaryDirectory() as directory:
                run_id = uuid4()
                root = Path(directory) / 'plans' / str(run_id)
                root.mkdir(parents=True)
                (root / 'manifest.json').write_text(json.dumps({
                    'status': 'complete', 'title': '风险评估', 'document_type': 'risk_assessment'}), encoding='utf-8')
                (root / 'plan.md').write_text('〔章标题〕7 风险等级\n【标准表引用：B-T1】', encoding='utf-8')
                request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
                    settings=Settings(data_dir=Path(directory), v8_risk_template_docx=template))))
                with self.assertRaises(HTTPException) as raised:
                    document(run_id, request)
                self.assertEqual(raised.exception.status_code, 409)

    def test_render_cli_maps_bad_standard_reference_to_weknora_error(self):
        from app.generation.cli import cmd_render
        from app.generation.weknora_client import WeKnoraError
        with tempfile.TemporaryDirectory() as directory:
            markdown = Path(directory) / 'risk.md'
            markdown.write_text('〔章标题〕7 风险等级\n【标准表引用：B-T1】', encoding='utf-8')
            output = markdown.with_suffix('.docx')
            args = SimpleNamespace(md=str(markdown), template=str(TEMPLATE), out=str(output),
                                   document_type='risk_assessment', title='风险评估', company_name=None,
                                   plan_version=None, compilation_date=None, figures_dir=None)
            with self.assertRaises(WeKnoraError):
                cmd_render(args)
            self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
