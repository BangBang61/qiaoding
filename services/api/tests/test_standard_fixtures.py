"""Synthetic chapter paths exercised against the real standard registry and export."""
import io
import json
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from app.exports.docx import export_plan
from app.exports.v8 import RISK_PROFILE, render_bytes
from app.generation.risk_contract import chapter7_issue
from app.standard_blocks.parser import (
    find_standard_placeholders, prepare_standard_export, validate_writing,
)
from app.standard_blocks.registry import load_registry


FIXTURES = Path(__file__).parent / 'fixtures' / 'standard_blocks'
TEMPLATE = Path(__file__).resolve().parents[3] / 'templates' / 'v8-risk-template.docx'


class StandardFixtureTests(unittest.TestCase):
    def fixture(self, name):
        path = FIXTURES / (name + '.json')
        self.assertTrue(path.is_file(), f'Missing synthetic fixture: {path.name}')
        return json.loads(path.read_text(encoding='utf-8'))

    def test_all_fixture_paths_satisfy_contract_and_complete_writing_validation(self):
        for name in ('q0', 'q_ge1', 'missing_fill'):
            with self.subTest(name=name):
                fixture = self.fixture(name)
                self.assertIsNone(chapter7_issue(fixture['markdown'],
                    fixture['conclusion'], fixture['entries']))
                self.assertEqual(validate_writing(fixture['markdown'],
                    q_by_medium=fixture['q_by_medium'], require_complete=True), [])

    def test_q0_has_only_q_blocks_and_shared_water_references(self):
        fixture = self.fixture('q0')
        tokens = find_standard_placeholders(fixture['markdown'])
        self.assertEqual({token.block_id for token in tokens}, {'B-G1', 'B-G2'})
        self.assertEqual([(token.block_id, token.section) for token in tokens if not token.reference],
                         [('B-G1', '7.1.1'), ('B-G2', '7.1.1')])
        self.assertEqual([(token.block_id, token.section) for token in tokens if token.reference],
                         [('B-G1', '7.2.1'), ('B-G2', '7.2.1')])
        forbidden = fixture['markdown'].replace('7.2.4 水环境风险等级',
            '【标准表引用：B-T1】\n7.2.4 水环境风险等级')
        self.assertIsNotNone(chapter7_issue(forbidden, fixture['conclusion'], fixture['entries']))
        self.assertTrue(validate_writing(forbidden, q_by_medium=fixture['q_by_medium'],
                                         require_complete=True))

    def test_q_ge1_owns_each_block_once_and_water_uses_shared_references(self):
        fixture = self.fixture('q_ge1')
        tokens = find_standard_placeholders(fixture['markdown'])
        primary = [token.block_id for token in tokens if not token.reference]
        self.assertCountEqual(primary, ['B-G1', 'B-G2', 'B-T1', 'B-T2', 'B-T3',
                                      'B-T4', 'B-T5', 'B-T6', 'B-T7'])
        self.assertEqual({token.block_id for token in tokens
                          if token.reference and token.section.startswith('7.2.')},
                         {'B-G1', 'B-G2', 'B-T1', 'B-T3', 'B-T5'})
        self.assertEqual(fixture['entries']['ma']['result']['values']['score'], 25)
        self.assertEqual(fixture['entries']['mw']['result']['values']['score'], 6)
        prepared, report = prepare_standard_export(fixture['markdown'])
        self.assertEqual(len(report['numbers']), 7)
        self.assertEqual(len(set(report['numbers'].values())), 7)
        self.assertEqual(report['numbers']['B-T1'], '7.1-2')
        self.assertEqual(report['numbers']['B-T6'], '7.2-2')
        self.assertNotIn('【标准表引用', prepared)
        missing = fixture['markdown'].replace('【标准表：B-T6】', '')
        self.assertIn('B-T6', chapter7_issue(missing, fixture['conclusion'], fixture['entries']) or '')
        self.assertIn('B-T6', ' '.join(validate_writing(missing,
            q_by_medium=fixture['q_by_medium'], require_complete=True)))

    def test_missing_fill_keeps_criteria_and_blocks_enterprise_conclusion(self):
        fixture = self.fixture('missing_fill')
        self.assertEqual(set(fixture['conclusion']['m_blocked']), {'air', 'water'})
        self.assertIsNone(fixture['conclusion']['computed'])
        self.assertNotRegex(fixture['markdown'], r'M\s*(?:=|＝|值为|评分为)\s*\d')
        self.assertIn('企业风险等级待补充', fixture['markdown'])
        self.assertEqual({token.block_id for token in find_standard_placeholders(fixture['markdown'])},
                         {'B-G1', 'B-G2', 'B-T1', 'B-T2', 'B-T3', 'B-T4', 'B-T5', 'B-T6', 'B-T7'})
        bad = fixture['markdown'].replace('M缺少企业事实，待补充。',
                                         'M缺少企业事实，待补充。M=25。', 1)
        self.assertIn('不得给出M分值', chapter7_issue(
            bad, fixture['conclusion'], fixture['entries']) or '')

    def test_q0_and_missing_fill_prepare_and_export_without_token_leaks(self):
        for name, table_count in (('q0', 2), ('missing_fill', 9)):
            fixture = self.fixture(name)
            prepared, preparation = prepare_standard_export(fixture['markdown'])
            self.assertEqual(set(preparation['expanded']), {'B-G1', 'B-G2'})
            self.assertNotIn('【标准表引用', prepared)
            self.assertNotIn('表X-Y', prepared)
            for renderer in (
                lambda report: export_plan('合成标准块示例', prepared, standard_report=report),
                lambda report: render_bytes(prepared, TEMPLATE, profile=RISK_PROFILE,
                                             standard_report=report),
            ):
                with self.subTest(fixture=name, renderer=renderer):
                    report = {}
                    data = renderer(report)
                    with zipfile.ZipFile(io.BytesIO(data)) as archive:
                        xml = archive.read('word/document.xml').decode('utf-8')
                    self.assertNotRegex(xml, r'【(?:标准表|复用表)|表X-Y|（占位）')
                    doc = Document(io.BytesIO(data))
                    self.assertEqual(len(doc.tables), table_count)
                    if name == 'q0':
                        self.assertEqual(report.get('blocked', []), [])
                        continue
                    self.assertEqual(set(report['blocked']), {'B-T1', 'B-T2', 'B-T6'})
                    self.assertIn('未评价', xml)
                    matrix = next(table for table in doc.tables
                                  if len(table.columns) == 6 and len(table.rows) == 11)
                    self.assertEqual([index for index, row in enumerate(matrix.rows)
                                      if row._tr.xpath('./w:trPr/w:tblHeader')], [0, 1])
                    results = [cell.text for row in matrix.rows[2:] for cell in row.cells[2:]]
                    self.assertEqual(len(results), 36)
                    self.assertEqual(set(results), {'一般', '较大', '重大'})
                    self.assertNotIn('Q0', '\n'.join(cell.text for row in matrix.rows for cell in row.cells))

    def test_fill_requires_every_ledger_indicator(self):
        from app.standard_blocks.fill import build_fill
        fixture = self.fixture('q_ge1')
        entries = deepcopy(fixture['entries'])
        entries['mw']['result']['values']['indicators'].pop()
        fill, expected = build_fill(load_registry(), entries)
        self.assertNotIn('B-T6', fill)
        self.assertIn('B-T2', fill)
        self.assertEqual(expected, {'air': 25, 'water': 6})

    def test_run_fill_reads_the_preparation_view(self):
        from app.standard_blocks.fill import load_run_fill
        fixture = self.fixture('q_ge1')
        entries = []
        for key, entry in fixture['entries'].items():
            item = deepcopy(entry)
            item.update(id=key, task_id='task-fill', engine_hash='engine',
                        revision='revision', blocked_inputs={})
            item['result'] = dict(item['result'], engine_status='computed')
            entries.append(item)
        view = {'task_id': 'task-fill', 'calculations': {'entries': entries}}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'preparation').mkdir()
            (root / 'preparation' / '07.json').write_text(json.dumps(
                {'fact_view': {'text': json.dumps(view, ensure_ascii=False)}},
                ensure_ascii=False), encoding='utf-8')
            fill, expected = load_run_fill(root)
        self.assertEqual(set(fill), {'B-T1', 'B-T2', 'B-T6'})
        self.assertEqual(expected, {'air': 25, 'water': 6})

    def test_fixtures_use_validated_runtime_registry_without_company_values(self):
        registry = load_registry()
        for block_id in ('B-T1', 'B-T2', 'B-T6'):
            block = registry[block_id]
            for row in block['table']['rows'][block['header_rows']:]:
                for cell in row['cells']:
                    if cell['grid_column'] in block['fill_column_indices']:
                        self.assertEqual(cell['text'], '')


if __name__ == '__main__':
    unittest.main()
