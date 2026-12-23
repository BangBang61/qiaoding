"""DOCX normalizer: WPS style order, settings flag and ZIP folder entries."""
import io
import re
import unittest
import zipfile

from lxml import etree

from app.exports.normalize import normalize_docx, normalize_word2007

_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

_STYLES = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{_W[1:-1]}">
  <w:style w:type="paragraph" w:styleId="1">
    <w:name w:val="Normal"/>
    <w:qFormat/>
    <w:uiPriority w:val="1"/>
  </w:style>
</w:styles>'''

_SETTINGS = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:settings xmlns:w="{_W[1:-1]}">
  <w:zoom w:percent="100"/>
  <w:uiCompat97To2003/>
</w:settings>'''


def _package(styles: str = _STYLES, settings: str = _SETTINGS,
             folders: bool = True) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        if folders:
            archive.writestr('word/', b'')
        archive.writestr('word/styles.xml', styles)
        archive.writestr('word/settings.xml', settings)
        archive.writestr('word/document.xml', b'<w:document/>')
    return output.getvalue()


class NormalizeDocxTests(unittest.TestCase):
    def test_fixes_wps_quirks(self):
        normalized = normalize_docx(_package())
        with zipfile.ZipFile(io.BytesIO(normalized)) as archive:
            names = archive.namelist()
            self.assertFalse([name for name in names if name.endswith('/')])
            styles = etree.fromstring(archive.read('word/styles.xml'))
            children = [etree.QName(child).localname for child in styles[0]]
            self.assertEqual(children, ['name', 'uiPriority', 'qFormat'])
            settings = etree.fromstring(archive.read('word/settings.xml'))
            local = [etree.QName(child).localname for child in settings]
            self.assertNotIn('uiCompat97To2003', local)
            self.assertIn('zoom', local)

    def test_clean_package_is_returned_unchanged(self):
        clean_styles = _STYLES.replace(
            '<w:qFormat/>\n    <w:uiPriority w:val="1"/>',
            '<w:uiPriority w:val="1"/>\n    <w:qFormat/>')
        clean_settings = _SETTINGS.replace('  <w:uiCompat97To2003/>\n', '')
        content = _package(clean_styles, clean_settings, folders=False)
        self.assertIs(normalize_docx(content), content)

    def test_unknown_style_child_is_left_alone(self):
        styles = _STYLES.replace(
            '<w:qFormat/>', '<w:qFormat/><w:unknownExtension/>')
        normalized = normalize_docx(_package(styles=styles))
        with zipfile.ZipFile(io.BytesIO(normalized)) as archive:
            root = etree.fromstring(archive.read('word/styles.xml'))
            children = [etree.QName(child).localname for child in root[0]]
            self.assertEqual(children, ['name', 'qFormat', 'unknownExtension',
                                        'uiPriority'])


class Word2007NormalizeTests(unittest.TestCase):
    def test_rewrites_start_end_and_keeps_page_numbering_attribute_namespace(self):
        document = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{_W[1:-1]}">
  <w:body>
    <w:sectPr><w:pgNumType w:fmt="decimal" w:start="1"/></w:sectPr>
    <w:ind w:start="120" w:end="60"/>
    <w:tblBorders><w:start w:val="single"/><w:end w:val="single"/></w:tblBorders>
  </w:body>
</w:document>'''
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('word/document.xml', document)
            archive.writestr('word/styles.xml', _STYLES)
        normalized = normalize_word2007(output.getvalue())
        with zipfile.ZipFile(io.BytesIO(normalized)) as archive:
            body = archive.read('word/document.xml')
        self.assertIsNone(re.search(rb'w:(?:start|end)\s*=', body))
        root = etree.fromstring(body)
        page_type = root.find(f'.//{_W}pgNumType')
        self.assertEqual(page_type.get(f'{_W}start'), '1')
        ind = root.find(f'.//{_W}ind')
        self.assertEqual(ind.get(f'{_W}left'), '120')
        self.assertEqual(ind.get(f'{_W}right'), '60')
        self.assertIsNotNone(root.find(f'.//{_W}tblBorders/{_W}left'))
        self.assertIsNotNone(root.find(f'.//{_W}tblBorders/{_W}right'))


if __name__ == '__main__':
    unittest.main()
