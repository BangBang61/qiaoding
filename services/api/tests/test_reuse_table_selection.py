"""Reused-table selection: deterministic primary source and orphan caption cleanup."""
import unittest
from io import BytesIO

from docx import Document

from app.reuse.insert import _choose, insert_tables


class ChooseTests(unittest.TestCase):
    def test_prefers_well_formed_candidate(self):
        blob = dict(title='X', decision='verbatim', confidence='medium',
                    rows=1, cols=2, header=['a', 'b'], caption_number='')
        table = dict(title='X', decision='verbatim', confidence='medium',
                     rows=4, cols=6, header=['a', 'b', 'c', 'd', 'e', 'f'],
                     caption_number='')
        self.assertIs(_choose([blob, table], '', 'X'), table)

    def test_prefers_verbatim_over_partial(self):
        partial = dict(title='X', decision='partial', confidence='high',
                       rows=4, cols=6, header=['a', 'b'], caption_number='')
        verbatim = dict(title='X', decision='verbatim', confidence='low',
                        rows=4, cols=6, header=['a', 'b'], caption_number='')
        self.assertIs(_choose([partial, verbatim], '', 'X'), verbatim)


class DropPlaceholderTests(unittest.TestCase):
    def test_drops_sentinel_caption_with_unmatched_placeholder(self):
        document = Document()
        document.add_paragraph('表X-Y 建设项目基本情况表〔表题〕')
        document.add_paragraph('【复用表：建设项目基本情况表】（占位）')
        output, report = insert_tables(document, {'items': []})
        text = '\n'.join(p.text for p in Document(BytesIO(output)).paragraphs)
        self.assertNotIn('表X-Y', text)
        self.assertNotIn('复用表', text)
        self.assertEqual(report['missing'][0]['reason'], 'no_unique_match')


if __name__ == '__main__':
    unittest.main()
