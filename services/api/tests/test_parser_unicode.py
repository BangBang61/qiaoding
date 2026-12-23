"""Invalid extracted Unicode must remain traceable without aborting extraction."""
import io
import unittest
from unittest.mock import MagicMock, patch

from docx import Document

from app.reference_library.parser import parse_report
from app.reference_library.schemas import Block, ParsedReport


class ParserUnicodeTest(unittest.TestCase):
    def test_paragraph_is_safe_for_strict_source_materials_and_json(self):
        report = ParsedReport(document_id='d', filename='source.pdf', blocks=[
            Block(block_id='page-2-line-3', order=1, kind='paragraph',
                  text='危险废物\ud800防泄漏。', position={'page': 2})])
        self.assertEqual(report.blocks[0].text, '危险废物\ufffd防泄漏。')
        issue, = report.issues
        self.assertEqual(issue.code, 'invalid_unicode_replaced')
        self.assertTrue(issue.affects_completeness)
        self.assertEqual(issue.block_ids, ['page-2-line-3'])
        for detail in ['source.pdf', 'page', '2', 'blocks[0].text', '4', 'U+D800']:
            self.assertIn(detail, issue.message)
        report.model_dump_json().encode('utf-8')
        from app.enterprise_facts.source_materials import collect_source_materials
        from app.enterprise_facts.schemas import Subject, TaskConfig, DocumentBinding
        binding = DocumentBinding(path='source.pdf', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = TaskConfig(task_id='t', target_subject_id='s', report_as_of=None,
                          subjects=[Subject(subject_id='s', name='测试有限公司')], documents=[binding])
        materials = collect_source_materials(report, binding, task)
        self.assertEqual(materials[0]['text'], report.blocks[0].text)
        self.assertIn('source_structure_uncertain', materials[0]['issues'])

    def test_table_cells_and_cached_reports_are_normalized(self):
        raw = {'document_id': 'd', 'filename': 'table.pdf', 'blocks': [
            {'block_id': 't1', 'order': 1, 'kind': 'table', 'text': '危险废物\udfff',
             'position': {'page': 7}, 'table': {'table_id': 't1', 'rows': [
                 {'cells': [{'cell_id': 't1:r0:c0', 'grid_column': 0, 'text': '危险废物\udfff'}]}]}}]}
        report = ParsedReport.model_validate(raw)
        self.assertEqual(report.blocks[0].table.rows[0].cells[0].text, '危险废物\ufffd')
        self.assertTrue(any('t1:r0:c0' in i.message for i in report.issues))
        encoded = report.model_dump_json()
        reloaded = ParsedReport.model_validate_json(encoded)
        self.assertEqual(reloaded.model_dump(), report.model_dump())

    def test_valid_unicode_and_whitespace_are_unchanged(self):
        text = '中文\t𠮷😀\n\ufffd'
        report = ParsedReport(document_id='d', filename='ok.docx', blocks=[
            Block(block_id='p1', order=1, kind='paragraph', text=text)])
        self.assertEqual(report.blocks[0].text, text)
        self.assertEqual(report.issues, [])

    def test_pdf_native_text_and_native_table_keep_page_locations(self):
        page = MagicMock()
        page.get_text.return_value = '危险废物\ud800防泄漏。'
        page.get_image_info.return_value = []
        table = MagicMock()
        table.extract.return_value = [['危险废物\udfff']]
        page.find_tables.return_value.tables = [table]
        document = MagicMock()
        document.needs_pass = False
        document.__len__.return_value = 1
        document.__iter__.return_value = iter([page])
        with patch('pymupdf.open', return_value=document):
            report = parse_report('native.pdf', b'%PDF-fixture')
        self.assertEqual(report.blocks[0].text, '危险废物\ufffd防泄漏。')
        self.assertEqual(report.blocks[1].table.rows[0].cells[0].text, '危险废物\ufffd')
        self.assertTrue(all('"page": 1' in i.message for i in report.issues))
        self.assertTrue(any('page-1-table-1-r0-c0' in i.message for i in report.issues))
        report.model_dump_json().encode('utf-8')

    def test_diagnostics_are_bounded_and_offsets_preserve_length(self):
        text = '中' + '\ud800' * 100 + '𠮷'
        report = ParsedReport(document_id='d', filename='many.pdf', blocks=[
            Block(block_id='p1', order=1, kind='paragraph', text=text)])
        self.assertEqual(report.blocks[0].text, '中' + '\ufffd' * 100 + '𠮷')
        self.assertIn('"count": 100', report.issues[0].message)
        self.assertIn('"positions_truncated": true', report.issues[0].message)

    def test_docx_ocr_is_sanitized_before_hashing(self):
        doc = Document()
        doc.add_paragraph('正常正文。')
        stream = io.BytesIO()
        doc.save(stream)
        from app.reference_library.schemas import ImageReference
        image = ImageReference(relationship_id='r', part_path='/word/media/a.png', position=0)
        with patch('app.reference_library.parser._paragraph_images', return_value=[image]), \
             patch('app.reference_library.docx_ocr.ocr_docx_images', return_value={
                 'word/media/a.png': {'text': '危险废物\ud800防泄漏。'}}):
            report = parse_report('ocr.docx', stream.getvalue(), ocr_images=True)
        self.assertEqual(report.blocks[-1].text, '危险废物\ufffd防泄漏。')
        self.assertTrue(any('word/media/a.png' in i.message for i in report.issues
                            if i.code == 'invalid_unicode_replaced'))
        report.model_dump_json().encode('utf-8')


if __name__ == '__main__':
    unittest.main()
