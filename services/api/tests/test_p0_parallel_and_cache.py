"""P0 parallelism and discovery cache regression tests."""
import io
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from docx import Document
from docx.shared import Inches
from PIL import Image

from app.enterprise_facts.web_search import SearchResult
from app.figures import source_scan
from app.generation import external_contacts
from app.generation.deepseek_contacts import DeepSeekContactLookup
from app.reference_library.pdf import parse_pdf


LOCATION = '新疆维吾尔自治区阿克苏地区乌什县'
PAGE_TEXT = '乌什县应急管理局\n办公电话：0997-5322339\n'


def _search_result(citations):
    return SearchResult(content='', citations=list(citations), usage={}, raw={})


class DiscoveryCacheTests(unittest.TestCase):
    class FakeBackend:
        def __init__(self):
            self.snapshots = {}
            self.calls = 0

        def discover(self, location):
            self.calls += 1
            url = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'
            self.snapshots[url] = PAGE_TEXT
            return {
                'candidates': [{
                    'organization': '乌什县应急管理局',
                    'value': '0997-5322339',
                    'quote': PAGE_TEXT.strip(),
                    'purpose': '办公电话',
                    'url': url,
                }],
                'citations': [url],
                'browser': {'version': 'test', 'status': 'searched', 'searches': [],
                            'pages': [{'url': url, 'text': PAGE_TEXT}],
                            'errors': [], 'fallback': []},
            }

        def read_page(self, url):
            return self.snapshots[url]

    def _requirements(self):
        return [
            {'id': 'req-name', 'kind': 'enterprise_fact',
             'object_type': 'external_contacts', 'applicability': 'applicable',
             'scope': {'quantity_scope': 'roster'}, 'property_key': 'name'},
            {'id': 'req-phone', 'kind': 'enterprise_fact',
             'object_type': 'external_contacts', 'applicability': 'applicable',
             'scope': {'quantity_scope': 'roster'}, 'property_key': 'phone'},
        ]

    def test_second_run_reuses_location_cache_and_rebuilds_task_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / 'discovery-cache'
            requirements = self._requirements()
            with patch.object(external_contacts, '_location', return_value=LOCATION):
                backend1 = self.FakeBackend()
                first = external_contacts.discover_external_contacts(
                    requirements, {'enterprise_id': 'ent-1'},
                    output_dir=root / 'run1', lookup=backend1, cache_dir=cache_dir)
                backend2 = self.FakeBackend()
                second = external_contacts.discover_external_contacts(
                    requirements, {'enterprise_id': 'ent-2'},
                    output_dir=root / 'run2', lookup=backend2, cache_dir=cache_dir)
            self.assertEqual(backend1.calls, 1)
            self.assertEqual(backend2.calls, 0)
            self.assertEqual(first['units'], second['units'])
            self.assertEqual(second['status'], 'discovered')
            self.assertEqual({fact['enterprise_id'] for fact in second['facts']}, {'ent-2'})
            self.assertTrue(all(fact['requirement_ids'] for fact in second['facts']))
            self.assertEqual(second['evidence'][0]['retrieved_at'],
                             first['evidence'][0]['retrieved_at'])
            self.assertTrue(second['evidence'][0]['quote'] in PAGE_TEXT)


class DiscoveryParallelTests(unittest.TestCase):
    def test_seed_queries_run_concurrently(self):
        barrier = threading.Barrier(2)
        passed = []
        lock = threading.Lock()

        def searcher(query, settings):
            if '人民政府 官网' in query:
                return _search_result([])
            barrier.wait(timeout=2.0)
            with lock:
                passed.append(query)
            return _search_result([])

        lookup = DeepSeekContactLookup(
            settings=type('S', (), {'model': 'x'})(),
            fetcher=lambda url: PAGE_TEXT,
            searcher=searcher,
            link_searcher=lambda query: [],
            html_fetcher=lambda url: (_ for _ in ()).throw(ValueError('offline')))
        with patch.dict(os.environ, {'EXTERNAL_CONTACT_SEARCH_WORKERS': '2'}):
            found = lookup.discover(LOCATION, seeds=['应急管理局 电话', '生态环境局 电话'])
        self.assertGreaterEqual(len(passed), 2)
        self.assertEqual(found['browser']['errors'], [])


class SourceScanParallelTests(unittest.TestCase):
    def test_docx_images_are_recognized_concurrently(self):
        doc = Document()
        for _ in range(2):
            raw = os.urandom(500 * 400 * 3)
            image = Image.frombytes('RGB', (500, 400), raw)
            buf = io.BytesIO()
            image.save(buf, format='PNG')
            doc.add_paragraph().add_run().add_picture(io.BytesIO(buf.getvalue()), width=Inches(2))
        stream = io.BytesIO()
        doc.save(stream)
        barrier = threading.Barrier(2)

        def fake_ocr(engine, blob):
            barrier.wait(timeout=2.0)
            return {'status': 'ok', 'text': '模拟文字', 'confidence': 0.9, 'lines': []}

        with patch.dict(os.environ, {'FIGURE_SCAN_OCR_WORKERS': '2',
                                     'FIGURE_SCAN_OCR_THREADS': '1'}), \
             patch.object(source_scan, '_load_engine', return_value=object()), \
             patch.object(source_scan, '_ocr', side_effect=fake_ocr):
            result = source_scan.scan_docx(stream.getvalue(), 'scan.docx', ocr=True)
        self.assertEqual(len(result['images']), 2)
        self.assertTrue(all(image['ocr']['status'] == 'ok' for image in result['images']))


class FakeOcrPage:
    def __init__(self, number):
        self.number = number
        self.rect = pymupdf.Rect(0, 0, 100, 100)

    def find_tables(self):
        return type('T', (), {'tables': []})()

    def get_text(self, *args, **kwargs):
        return ''

    def get_image_info(self):
        return [{'bbox': (0, 0, 100, 100)}]

    def get_pixmap(self, *args, **kwargs):
        return type('Pixmap', (), {
            'samples': bytes(100 * 100 * 3), 'width': 100, 'height': 100, 'n': 3,
        })()


class FakeOcrDocument:
    def __init__(self):
        self.pages = [FakeOcrPage(index) for index in range(2)]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __len__(self):
        return len(self.pages)

    def __iter__(self):
        return iter(self.pages)

    def __getitem__(self, index):
        return self.pages[index]

    def close(self):
        pass

    needs_pass = False


class PdfOcrParallelTests(unittest.TestCase):
    def _recognize_pdf(self, workers):
        barrier = threading.Barrier(2)
        passed = []

        def fake_recognize(task):
            page_number = task[0]
            if workers > 1:
                barrier.wait(timeout=2.0)
            passed.append(page_number)
            return {
                'engine': 'rapidocr',
                'lines': [{'text': f'第{page_number + 1}页 文本', 'confidence': 0.99,
                           'boxes': [[0, 0], [1, 0], [1, 1], [0, 1]]}],
                'issues': [],
                'attempts': [{'engine': 'tesseract', 'text': ''},
                             {'engine': 'rapidocr', 'rows': []}],
            }

        with patch.dict(os.environ, {'PDF_OCR_WORKERS': str(workers)}), \
             patch('pymupdf.open', side_effect=lambda *args, **kwargs: FakeOcrDocument()), \
             patch('app.reference_library.ocr_recovery.recognize_page',
                   side_effect=fake_recognize):
            report = parse_pdf('scan.pdf', b'%PDF-fake')
        return report, passed

    def test_pages_are_recognized_in_parallel_and_keep_order(self):
        parallel, parallel_order = self._recognize_pdf(2)
        sequential, _ = self._recognize_pdf(1)
        self.assertEqual(len(parallel_order), 2)
        texts = [block.text for block in parallel.blocks]
        self.assertEqual(texts, ['第1页文本', '第2页文本'])
        self.assertEqual([block.order for block in parallel.blocks], [1, 2])
        self.assertEqual([(b.block_id, b.text) for b in parallel.blocks],
                         [(b.block_id, b.text) for b in sequential.blocks])


if __name__ == '__main__':
    unittest.main()
