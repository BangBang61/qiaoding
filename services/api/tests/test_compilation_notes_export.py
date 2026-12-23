"""Compilation notes use their own V8 template and render profile."""
import io
import unittest
import zipfile
from pathlib import Path

from docx import Document
from lxml import etree

from app.config import Settings
from app.exports.v8 import COMPILATION_NOTES_PROFILE, render_profile_for
from app.generation.api import render_document

TEMPLATE = (
    Path(__file__).resolve().parents[3]
    / 'templates' / 'v8-compilation-notes-template.docx')
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'


class CompilationNotesExportTests(unittest.TestCase):
    def test_template_and_profile_are_registered(self):
        self.assertTrue(TEMPLATE.is_file())
        self.assertIs(render_profile_for('v8-compilation-notes'),
                      COMPILATION_NOTES_PROFILE)
        self.assertIs(render_profile_for('v8-risk'), render_profile_for('v8-risk'))
        self.assertIsNot(COMPILATION_NOTES_PROFILE, render_profile_for('v8-risk'))

    def test_render_uses_compilation_notes_template(self):
        markdown = '\n'.join([
            '〔章标题〕1 环境应急预案编制过程概述',
            '本段说明企业基本情况与编制缘由。',
            '〔节标题〕1.1 编制依据与程序',
            '本节说明编制依据与程序。',
            '表1 环境应急预案编制计划表〔表题〕',
            '| 职务 | 姓名 | 任务 | 进度计划 | 经费预算 |',
            '| --- | --- | --- | --- | --- |',
            '| 组长 | 张三 | 统筹 | 2026年6月 | 未提供 |',
            '〔章标题〕2 环境应急预案编制重点内容说明',
            '表2 环境预案编制重点内容〔表题〕',
            '| 序号 | 内容 | 备注 |',
            '| --- | --- | --- |',
            '| 1 | 公司基本情况 | 测试 |',
        ])
        output, renderer = render_document(
            Settings(v8_compilation_notes_template_docx=TEMPLATE),
            '测试企业突发环境事件应急预案编制说明', markdown,
            company_name='测试企业', compilation_date='二〇二六年十二月',
            document_type='compilation_notes')
        self.assertEqual(renderer, 'v8-compilation-notes')
        document = Document(io.BytesIO(output))
        texts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        self.assertIn('测试企业', texts)
        self.assertIn('突发环境事件应急预案编制说明', texts)
        self.assertIn('二〇二六年十二月', texts)
        self.assertEqual(texts[4], '环境应急预案编制说明')
        self.assertEqual(texts[5], '1 环境应急预案编制过程概述')
        self.assertIn('1 环境应急预案编制过程概述', texts)
        self.assertIn('1.1 编制依据与程序', texts)
        self.assertEqual(len(document.tables), 2)

        with zipfile.ZipFile(io.BytesIO(output)) as archive:
            for name in archive.namelist():
                if name.endswith('.xml'):
                    content = archive.read(name).decode('utf-8', errors='ignore')
                    self.assertNotIn('{{', content, name)
            root = etree.fromstring(archive.read('word/document.xml'))
            body = root.find(W + 'body')
            page_number = body.find(W + 'sectPr/' + W + 'pgNumType')
            self.assertIsNotNone(page_number)
            self.assertEqual(page_number.get(W + 'fmt'), 'decimal')
            self.assertEqual(page_number.get(W + 'start'), '1')
            footer_ref = body.find(W + 'sectPr/' + W + 'footerReference')
            self.assertIsNotNone(footer_ref)
            rels = etree.fromstring(archive.read('word/_rels/document.xml.rels'))
            rel_id = footer_ref.get(R + 'id')
            footer_rel = next(rel for rel in rels if rel.get('Id') == rel_id)
            footer = archive.read('word/' + footer_rel.get('Target'))
            self.assertIn(b'PAGE', footer)
            instructions = [node.text or '' for node in root.iter(W + 'instrText')]
            self.assertFalse(any('TOC' in text for text in instructions))


if __name__ == '__main__':
    unittest.main()
