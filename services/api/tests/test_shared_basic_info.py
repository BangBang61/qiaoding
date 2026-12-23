"""Task-level shared 企业基本情况一览表."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from app.generation import shared_basic_info as sbi


PLAN = '\n'.join([
    '〔章标题〕2 基本情况',
    '〔节标题〕2.1 企业基本情况',
    '表2.1-1 企业基本情况一览表〔表题〕',
    '| 项目 | 内容 |',
    '| --- | --- |',
    '| 单位名称 | 测试企业 |',
    '| 法定代表人 | 张三 |',
    '| 成立日期 | 2021年6月7日 |',
    '| 职工人数 | 20人 |',
    '〔节标题〕2.2 企业周边及敏感点分布',
])


def settings(tmp):
    return SimpleNamespace(data_dir=Path(tmp))


class SharedBasicInfoTests(unittest.TestCase):
    def test_captures_only_after_real_labels_and_reuses_verbatim(self):
        with TemporaryDirectory() as tmp:
            store = settings(tmp)
            pack = {'task_id': 't1', 'enterprise_id': 'e1',
                    'schema_version': '1.1', 'rules_version': 'r1'}
            data = sbi.capture(store, 't1', PLAN, pack=pack,
                               document_type='emergency_plan')
            self.assertIsNotNone(data)
            self.assertEqual(len(data['rows']), 4)
            item = sbi.item_for(store, 't1', pack=pack,
                                document_type='risk_assessment')
            self.assertEqual(item['primary_stage'], 3)
            self.assertEqual(item['primary_section'], '3.1')
            self.assertEqual(item['title'], sbi.TITLE)
            self.assertEqual(item['table']['cols'], 2)
            self.assertEqual(len(item['table']['rows']), 5)

    def test_ignores_non_basic_tables(self):
        with TemporaryDirectory() as tmp:
            store = settings(tmp)
            markdown = '\n'.join([
                '表2.1-2 产品方案表〔表题〕',
                '| 序号 | 名称 | 数量 |',
                '| --- | --- | --- |',
                '| 1 | 产品A | 10 |',
            ])
            self.assertIsNone(sbi.capture(store, 't1', markdown))

    def test_capture_keeps_first_frozen_table(self):
        with TemporaryDirectory() as tmp:
            store = settings(tmp)
            first = sbi.capture(store, 't1', PLAN)
            second_markdown = PLAN.replace('测试企业', '改写企业')
            second = sbi.capture(store, 't1', second_markdown)
            self.assertEqual(first['rows'], second['rows'])
            self.assertIn('测试企业', second['rows'][0][1])

    def test_build_uses_canonical_template_once(self):
        table = '\n'.join([
            '| 项目 | 内容 |',
            '| --- | --- |',
            '| 企业名称 | 测试企业 |',
            '| 法定代表人 | 张三 |',
            '| 成立日期 | 2021年6月7日 |',
            '| 职工人数 | 20人 |',
            '| 事故历史 | 无 |',
        ])

        class Model:
            def __init__(self):
                self.calls = 0

            def invoke(self, messages):
                self.calls += 1
                return SimpleNamespace(content=table)

        with TemporaryDirectory() as tmp:
            store = SimpleNamespace(
                data_dir=Path(tmp), fact_shared_char_budget=8000,
                fact_detail_char_budget=24000)
            pack = {'task_id': 't1', 'enterprise_id': 'e1',
                    'schema_version': '1.1', 'rules_version': 'r1'}
            model = Model()
            with mock.patch('app.generation.materials.generation_pack',
                            return_value={'task_id': 't1'}):
                first = sbi.build(store, 't1', pack, model)
                second = sbi.build(store, 't1', pack, model)
            self.assertEqual(model.calls, 1)
            self.assertEqual(first['rows'], second['rows'])
            self.assertEqual(first['header'], ['项目', '内容'])
            self.assertEqual(len(first['rows']), 5)

    def test_signature_mismatch_invalidates_cache(self):
        with TemporaryDirectory() as tmp:
            store = settings(tmp)
            pack = {'task_id': 't1', 'enterprise_id': 'e1',
                    'schema_version': '1.1', 'rules_version': 'r1'}
            sbi.capture(store, 't1', PLAN, pack=pack)
            changed = {**pack, 'rules_version': 'r2'}
            self.assertIsNone(sbi.item_for(store, 't1', pack=changed))


if __name__ == '__main__':
    unittest.main()
