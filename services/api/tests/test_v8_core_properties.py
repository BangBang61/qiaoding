"""V8 渲染的文档属性：core.xml 不能带 xml:space，w:t 仍保留。"""
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from lxml import etree

from app.exports.v8 import _fill_placeholders

XMLSPACE = '{http://www.w3.org/XML/1998/namespace}space'
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
DC = '{http://purl.org/dc/elements/1.1/}'


class CorePropertiesPlaceholderTests(unittest.TestCase):
    def test_core_properties_do_not_get_xml_space(self):
        # Word 会把 core.xml 上的 xml:space 判为损坏；占位符替换不应写该属性。
        core = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties '
            'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:creator>{{企业名称}}</dc:creator>'
            '<dc:title>{{标题}}</dc:title>'
            '</cp:coreProperties>'
        ).encode('utf-8')
        out = _fill_placeholders(core, {'{{企业名称}}': '测试企业', '{{标题}}': '测试标题'})
        root = etree.fromstring(out)
        creator = root.find(DC + 'creator')
        title = root.find(DC + 'title')
        self.assertEqual(creator.text, '测试企业')
        self.assertEqual(title.text, '测试标题')
        self.assertNotIn(XMLSPACE, creator.attrib)
        self.assertNotIn(XMLSPACE, title.attrib)

    def test_word_text_keeps_xml_space(self):
        paragraph = (
            '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:r><w:t>{{企业名称}}</w:t></w:r></w:p>'
        ).encode('utf-8')
        out = _fill_placeholders(paragraph, {'{{企业名称}}': '测试企业'})
        root = etree.fromstring(out)
        text = root.find('.//' + W + 't')
        self.assertEqual(text.text, '测试企业')
        self.assertEqual(text.get(XMLSPACE), 'preserve')


class RiskRenderCorePropertiesTests(unittest.TestCase):
    def test_rendered_risk_docx_has_word_openable_core_properties(self):
        from app.config import Settings
        from app.generation.api import render_document

        template = Path(__file__).resolve().parents[3] / 'templates' / 'v8-risk-template.docx'
        self.assertTrue(template.is_file())
        text = '\n'.join(f'## {i} 测试章{i}' for i in range(1, 8))
        output, renderer = render_document(
            Settings(v8_risk_template_docx=template),
            '测试企业突发环境事件风险评估报告', text,
            company_name='测试企业', document_type='risk_assessment')
        self.assertEqual(renderer, 'v8-risk')
        with zipfile.ZipFile(BytesIO(output)) as archive:
            core = archive.read('docProps/core.xml').decode('utf-8')
            document = etree.fromstring(archive.read('word/document.xml'))
            rels = etree.fromstring(archive.read('word/_rels/document.xml.rels'))
            footer_ref = document.find(
                W + 'body/' + W + 'sectPr/' + W + 'footerReference')
            self.assertIsNotNone(footer_ref)
            rel_id = footer_ref.get(R + 'id')
            footer_rel = next(rel for rel in rels if rel.get('Id') == rel_id)
            self.assertTrue(footer_rel.get('Type').endswith('/footer'))
            footer = archive.read('word/' + footer_rel.get('Target'))
            self.assertIn(b'PAGE', footer)
        self.assertIn('测试企业', core)
        self.assertNotIn('xml:space="preserve"', core)
        body = document.find(W + 'body')
        page_number = body.find(W + 'sectPr/' + W + 'pgNumType')
        self.assertIsNotNone(page_number)
        self.assertEqual(page_number.get(W + 'fmt'), 'decimal')
        self.assertEqual(page_number.get(W + 'start'), '1')
        for paragraph in document.iter(W + 'p'):
            if paragraph.find(W + 'pPr/' + W + 'sectPr') is None:
                continue
            page_breaks = [br for br in paragraph.findall('.//' + W + 'br')
                           if br.get(W + 'type') == 'page']
            self.assertEqual(page_breaks, [])


if __name__ == '__main__':
    unittest.main()
