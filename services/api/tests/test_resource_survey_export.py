"""Resource survey uses its own V8 template, render profile and appendix heading."""
import io
import unittest
import zipfile
from pathlib import Path

from docx import Document
from lxml import etree

from app.config import Settings
from app.exports.v8 import (
    COMPILATION_NOTES_PROFILE,
    RESOURCE_SURVEY_PROFILE,
    render_profile_for,
)
from app.generation.api import render_document

TEMPLATE = (
    Path(__file__).resolve().parents[3]
    / 'templates' / 'v8-resource-survey-template.docx')
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'


class ResourceSurveyExportTests(unittest.TestCase):
    def test_template_and_profile_are_registered(self):
        self.assertTrue(TEMPLATE.is_file())
        self.assertIs(render_profile_for('v8-resource-survey'),
                      RESOURCE_SURVEY_PROFILE)
        self.assertIsNot(RESOURCE_SURVEY_PROFILE, COMPILATION_NOTES_PROFILE)

    def test_render_uses_resource_survey_template(self):
        markdown = '\n'.join([
            '〔章标题〕1 环境应急资源调查工作的目的',
            '本段说明调查目的与依据。',
            '〔节标题〕1.1 调查依据',
            '本节说明调查依据。',
            '〔章标题〕4 公司内部救援资源',
            '〔节标题〕4.4 应急物资装备保障',
            '表 4.4-1 企事业单位环境应急资源调查表〔表题〕',
            '| 序号 | 名称 | 储备量 |',
            '| --- | --- | --- |',
            '| 1 | 灭火器 | 10 |',
            '〔章标题〕附件 应急物资维护更新管理制度',
            '本附件说明维护管理制度。',
        ])
        output, renderer = render_document(
            Settings(v8_resource_survey_template_docx=TEMPLATE),
            '测试企业环境应急资源调查报告', markdown,
            company_name='测试企业', compilation_date='二〇二六年十二月',
            document_type='resource_survey')
        self.assertEqual(renderer, 'v8-resource-survey')
        document = Document(io.BytesIO(output))
        texts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        self.assertIn('测试企业', texts)
        self.assertIn('环境应急资源调查报告', texts)
        self.assertIn('二〇二六年十二月', texts)
        self.assertIn('1 环境应急资源调查工作的目的', texts)
        self.assertIn('1.1 调查依据', texts)
        self.assertIn('表4.4-1 企事业单位环境应急资源调查表', texts)
        self.assertIn('附件 应急物资维护更新管理制度', texts)
        self.assertFalse(any(text.startswith('7 ') for text in texts))
        self.assertEqual(len(document.tables), 1)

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
            self.assertTrue(any('TOC' in text for text in instructions))

    def test_multipart_resource_table_keeps_numbers_and_none_block(self):
        """表4.4-1 分三块（块间有加粗小标题）时，不能丢表题或把表4.4-2 重排成 4.4-1。"""
        markdown = '\n'.join([
            '〔章标题〕4 公司内部救援资源',
            '〔节标题〕4.4 应急物资装备保障',
            '公司环境应急资源调查情况见表4.4-1。',
            '表4.4-1 企事业单位环境应急资源调查表〔表题〕',
            '',
            '**（一）企事业单位基本信息**',
            '',
            '| 项目 | 内容 |',
            '| --- | --- |',
            '| 单位名称 | 测试企业 |',
            '',
            '**（二）环境应急资源信息**',
            '',
            '| 序号 | 名称 | 储备量 |',
            '| --- | --- | --- |',
            '| 1 | 灭火器 | 10 |',
            '',
            '**（三）环境应急支持单位信息**',
            '',
            '| 序号 | 类别 | 单位名称 | 主要能力 |',
            '| --- | --- | --- | --- |',
            '| — | 无 | — | — |',
            '',
            '公司环境应急资源调查结果见表4.4-2。',
            '',
            '表4.4-2 企事业单位环境应急资源调查报告表〔表题〕',
            '',
            '| 项目 | 内容 |',
            '| --- | --- |',
            '| 调查结果 | 资源品种数：1种 |',
        ])
        output, _ = render_document(
            Settings(v8_resource_survey_template_docx=TEMPLATE),
            '测试企业环境应急资源调查报告', markdown,
            company_name='测试企业', compilation_date='二〇二六年十二月',
            document_type='resource_survey')
        document = Document(io.BytesIO(output))
        texts = [p.text.strip() for p in document.paragraphs]
        self.assertIn('公司环境应急资源调查情况见表4.4-1。', texts)
        self.assertIn('公司环境应急资源调查结果见表4.4-2。', texts)
        self.assertIn('表4.4-1 企事业单位环境应急资源调查表', texts)
        self.assertIn('表4.4-2 企事业单位环境应急资源调查报告表', texts)
        self.assertIn('（一）企事业单位基本信息', texts)
        self.assertFalse(any('**' in text for text in texts))
        self.assertEqual(len(document.tables), 4)


if __name__ == '__main__':
    unittest.main()
