"""Full legal-library catalog: list documents/chunks, cache, province filtering."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app.generation import legal_catalog


def settings(tmp):
    return SimpleNamespace(
        data_dir=Path(tmp),
        legal_kb_version='test-v1',
        knowledge_base_groups_for_stage=lambda stage: (('case',), ('legal-kb',)),
    )


class FakeClient:
    def list_knowledge(self, kb_id):
        self.kb_id = kb_id
        return [
            {'id': 'doc-05', 'title': '05-国家标准.md'},
            {'id': 'doc-06', 'title': '06-行业标准.md'},
            {'id': 'doc-08', 'title': '08-地方性法规-山东省.md'},
            {'id': 'doc-07', 'title': '07-地方性法规-江苏省.md'},
            {'id': 'doc-99', 'title': '99-已废止-禁止引用-不要上传.md'},
        ]

    def list_chunks(self, knowledge_id):
        return {
            'doc-05': [{'chunk_index': 1, 'content': (
                '# 五、国家标准\n'
                '> 本文件为《应急预案法律法规标准库》的组成部分。\n'
                '- 《环境空气质量标准》（GB 3095—2026）：环境空气功能区。\n'
                '- 《挥发性有机物无组织排放控制标准》（GB 37822—2019）：VOCs 控制。\n'
                '- 《区域性大气污染物综合排放标准》（DB37/2376—2019）：山东地方标准。\n'
            )}],
            'doc-06': [{'chunk_index': 1, 'content': (
                '- 《企业突发环境事件风险分级方法》（HJ 941—2018）：Q/M/E 分级。\n'
                '- 《建设项目环境风险评价技术导则》（HJ 169—2018）：风险识别。\n'
            )}],
            'doc-08': [{'chunk_index': 1, 'content': (
                '- 《山东省水污染防治条例》（2026年8月15日起施行）：水污染防治。\n'
            )}],
            'doc-07': [{'chunk_index': 1, 'content': (
                '- 《江苏省生态环境保护条例》（2024年6月5日起施行）：江苏综合法规。\n'
            )}],
            'doc-99': [{'chunk_index': 1, 'content': (
                '- 【已废止】《环境空气质量标准》（GB 3095—2012）：旧版本。\n'
            )}],
        }[knowledge_id]


class CatalogBuildTests(unittest.TestCase):
    def test_build_lists_all_documents_and_skips_deprecated(self):
        with TemporaryDirectory() as tmp:
            data = legal_catalog.build(settings(tmp), FakeClient(), force=True)
            self.assertIsNotNone(data)
            self.assertEqual(len(data['documents']), 4)
            values = legal_catalog.items(data)
            self.assertTrue(any('HJ 941—2018' in item for item in values))
            self.assertTrue(any('GB 3095—2026' in item for item in values))
            self.assertTrue(any('GB 37822—2019' in item for item in values))
            self.assertFalse(any('GB 3095—2012' in item for item in values))
            self.assertFalse(any('99-已废止' in doc['title'] for doc in data['documents']))

    def test_cache_round_trip(self):
        with TemporaryDirectory() as tmp:
            config = settings(tmp)
            first = legal_catalog.build(config, FakeClient(), force=True)
            second = legal_catalog.load(config)
            self.assertIsNotNone(second)
            self.assertEqual(first['items'], second['items'])
            self.assertTrue(legal_catalog.cache_path(config).is_file())

    def test_catalog_includes_government_plan_and_db_code(self):
        with TemporaryDirectory() as tmp:
            client = FakeClient()

            def list_chunks(knowledge_id):
                if knowledge_id == 'doc-04':
                    return [{'chunk_index': 1, 'content': (
                        '- 《国家突发环境事件应急预案》（国办函〔2014〕119 号）：分级。\n')}]
                return FakeClient().list_chunks(knowledge_id)

            client.list_knowledge = lambda kb_id: [
                {'id': 'doc-04', 'title': '04-规范性文件.md'},
                {'id': 'doc-05', 'title': '05-国家标准.md'},
            ]
            client.list_chunks = list_chunks
            data = legal_catalog.build(settings(tmp), client, force=True)
            catalog = legal_catalog.catalog(data)
            self.assertIn('国家突发环境事件应急预案', catalog.by_title)
            self.assertEqual(catalog.by_title['区域性大气污染物综合排放标准'].code,
                             'DB37/2376—2019')


class ProvinceFilterTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            '《环境空气质量标准》（GB 3095—2026）：全国标准。',
            '《山东省水污染防治条例》（2026年8月15日起施行）：山东法规。',
            '《江苏省生态环境保护条例》（2024年6月5日起施行）：江苏法规。',
            '《区域性大气污染物综合排放标准》（DB37/2376—2019）：山东地方标准。',
        ]

    def test_shandong_keeps_national_and_shandong_only(self):
        filtered = legal_catalog.filter_items(self.items, '山东')
        self.assertTrue(any('GB 3095' in item for item in filtered))
        self.assertTrue(any('山东省水污染防治条例' in item for item in filtered))
        self.assertTrue(any('DB37/2376' in item for item in filtered))
        self.assertFalse(any('江苏省生态环境保护条例' in item for item in filtered))

    def test_jiangsu_excludes_shandong_and_db37(self):
        filtered = legal_catalog.filter_items(self.items, '江苏')
        self.assertFalse(any('山东省水污染防治条例' in item for item in filtered))
        self.assertFalse(any('DB37/2376' in item for item in filtered))
        self.assertTrue(any('江苏省生态环境保护条例' in item for item in filtered))

    def test_reference_text_mentions_library_constraint(self):
        text = legal_catalog.reference_text(self.items, '山东')
        self.assertIn('【法律法规标准引用约束】', text)
        self.assertIn('WeKnora 法规库', text)
        self.assertIn('GB 3095—2026', text)
        self.assertNotIn('江苏省生态环境保护条例', text)


if __name__ == '__main__':
    unittest.main()
