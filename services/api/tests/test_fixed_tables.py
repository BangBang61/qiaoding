"""Fixed table blocks replace explicit tokens with authored Word tables."""
import io
import unittest

from docx import Document

from app.fixed_tables import (
    FixedTableError, fixed_table_specs, insert_fixed_tables, load_registry)
from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.profiles import get_profile
from app.generation.stages import get_stage


class FixedTableRegistryTests(unittest.TestCase):
    def test_compilation_notes_table4_grid_matches_reference_document(self):
        specs = fixed_table_specs('compilation_notes')
        self.assertIn('compilation-notes-table4', specs)
        item = specs['compilation-notes-table4']
        self.assertEqual(item['cols'], 5)
        self.assertEqual(item['header_rows'], 1)
        rows = item['table']['rows']
        self.assertEqual(len(rows), 22)
        # Header diagonal cell spans the first two rows; question cells merge.
        self.assertEqual(rows[0]['cells'][0]['text'], '人数\n内容')
        self.assertTrue(rows[0]['cells'][0].get('diagonal'))
        self.assertEqual(rows[0]['cells'][0]['vertical_merge'], 'restart')
        self.assertEqual(rows[1]['cells'][0]['vertical_merge'], 'continue')
        self.assertEqual(rows[2]['cells'][0]['text'], '是否了解本厂项目建设？')
        self.assertEqual(rows[17]['cells'][0]['text'], '对本厂环境应急预案编制的意见和建议？')
        self.assertEqual(rows[17]['cells'][1]['colspan'], 4)
        self.assertEqual(rows[-1]['cells'][1]['text'],
                         '5、做好预防工作，避免环境事件发生；做好基础设施建设，应急预案切合实际；定期学习和演练')

    def test_compilation_notes_table3_grid_matches_reference_document(self):
        item = fixed_table_specs('compilation_notes')['compilation-notes-table3']
        self.assertEqual(item['cols'], 4)
        rows = item['table']['rows']
        self.assertEqual(len(rows), 9)
        self.assertEqual([c['text'] for c in rows[0]['cells']],
                         ['姓名', '', '电话', ''])
        self.assertEqual(rows[1]['cells'][2]['colspan'], 2)
        self.assertEqual(rows[2]['cells'][1]['colspan'], 3)
        self.assertEqual(rows[8]['cells'][1]['text'], '请在选项后打√')
        self.assertEqual(rows[8]['cells'][1]['colspan'], 3)

    def test_other_document_types_have_no_fixed_tables(self):
        self.assertEqual(fixed_table_specs('emergency_plan'), {})
        self.assertEqual(fixed_table_specs(None), {})


class FixedTableInsertTests(unittest.TestCase):
    def _docx(self):
        document = Document()
        document.add_paragraph('表4 环境应急预案编制意见汇总表〔表题〕')
        document.add_paragraph('【固定表：编制说明表4】')
        document.add_paragraph('表后正文。')
        stream = io.BytesIO()
        document.save(stream)
        return stream.getvalue()

    def test_token_is_replaced_by_fixed_table_with_merges_and_diagonal(self):
        data, report = insert_fixed_tables(self._docx(), 'compilation_notes')
        self.assertEqual([item['id'] for item in report['inserted']],
                         ['compilation-notes-table4'])
        document = Document(io.BytesIO(data))
        self.assertEqual(len(document.tables), 1)
        table = document.tables[0]
        self.assertEqual(len(table.rows), 22)
        self.assertEqual(len(table.columns), 5)
        texts = [p.text for p in document.paragraphs]
        self.assertNotIn('【固定表：编制说明表4】', '\n'.join(texts))
        xml = table._tbl.xml
        self.assertIn('<w:tl2br ', xml)
        self.assertIn('<w:vMerge w:val="restart"/>', xml)
        self.assertIn('<w:gridSpan w:val="4"/>', xml)

    def test_old_markdown_table_under_caption_is_replaced(self):
        document = Document()
        document.add_paragraph('表4 环境应急预案编制意见汇总表〔表题〕')
        table = document.add_table(rows=2, cols=3)
        table.cell(0, 0).text = '调查内容'
        table.cell(1, 0).text = '旧表'
        document.add_paragraph('表后正文。')
        stream = io.BytesIO()
        document.save(stream)
        data, report = insert_fixed_tables(stream.getvalue(), 'compilation_notes')
        self.assertEqual(report['inserted'][0]['token'], '(caption)')
        result = Document(io.BytesIO(data))
        self.assertEqual(len(result.tables), 1)
        self.assertEqual(len(result.tables[0].rows), 22)
        self.assertEqual(result.tables[0].cell(2, 0).text, '是否了解本厂项目建设？')

    def test_unknown_token_is_rejected(self):
        document = Document()
        document.add_paragraph('【固定表：不存在的表】')
        stream = io.BytesIO()
        document.save(stream)
        with self.assertRaises(FixedTableError):
            insert_fixed_tables(stream.getvalue(), 'compilation_notes')

    def test_other_document_type_leaves_plain_document_unchanged(self):
        document = Document()
        document.add_paragraph('普通正文。')
        stream = io.BytesIO()
        document.save(stream)
        raw = stream.getvalue()
        data, report = insert_fixed_tables(raw, 'emergency_plan')
        self.assertEqual(report['inserted'], [])
        result = Document(io.BytesIO(data))
        self.assertEqual([p.text for p in result.paragraphs], ['普通正文。'])
        with self.assertRaises(FixedTableError):
            insert_fixed_tables(self._docx(), 'emergency_plan')


class FixedTableRequirementTests(unittest.TestCase):
    def test_stage4_requires_fixed_table_token_and_prompt_mentions_it(self):
        profile = get_profile('compilation_notes')
        stage = get_stage(4, 'compilation_notes')
        issue = profile.validate_chapter('表4 环境应急预案编制意见汇总表〔表题〕',
                                         stage, GenerationOptions(agent_id='t'), None, None)
        self.assertIn('固定表', issue or '')
        ok = profile.validate_chapter(
            '表3 环境应急预案意见调查表〔表题〕\n【固定表：编制说明表3】\n'
            '表4 环境应急预案编制意见汇总表〔表题〕\n【固定表：编制说明表4】',
            stage, GenerationOptions(agent_id='t'), None, None)
        self.assertIsNone(ok)
        from app.document_types import COMPILATION_NOTES_REQUIREMENTS_DIR
        text = (COMPILATION_NOTES_REQUIREMENTS_DIR / stage.file).read_text(encoding='utf-8')
        query = build_query(stage, text, GenerationOptions(agent_id='t'))
        self.assertIn('【固定表：编制说明表3】', query)
        self.assertIn('【固定表：编制说明表4】', query)


if __name__ == '__main__':
    unittest.main()
