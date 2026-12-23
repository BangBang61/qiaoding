"""Prompt view must stay bounded however many source units a task has.

Regression for the 测试文档-1 run: 954 source units produced a ~33k-character
source manifest appended after every budget check, so stage 2 overflowed and the
whole plan failed before writing any chapter.
"""
import json
import unittest
import os
from unittest.mock import patch

from app.generation.materials import (
    SOURCE_MANIFEST_ID_LIMIT,
    bounded_generation_view,
    compact_source_manifest,
    generation_pack,
)


def _evidence(index):
    return {
        'document_id': 'd' * 32,
        'filename': '资料.pdf',
        'parser_version': 'pdf-1.1',
        'section_path': ['第1章'],
        'block_id': f'page-1-line-{index}',
        'start': 0,
        'end': 10,
        'quote': '示例原文',
    }


def _source(index, topic='防控与应急措施'):
    return {
        'material_id': f'{index:032x}',
        'kind': 'paragraph',
        'topics': [topic],
        'subject_id': 's' * 16,
        'text': f'第{index}条来源：厂区应急设施与防控措施说明。' + '内容' * 80,
        'section_path': ['第1章', f'1.{index % 9 + 1}'],
        'context': [],
        'evidence': [_evidence(index)],
        'status': 'needs_review',
        'issues': [],
    }


def _pack(count):
    return {
        'task_id': 'task-budget-test',
        'enterprise_name': '测试企业',
        'report_as_of': None,
        'scope_note': '',
        'source_materials': [_source(i) for i in range(count)],
        'review_required_facts': [],
        'approved_facts': [],
        'review_required_relations': [],
        'entities': [],
        'evidence': [],
        'calculations': {},
        'missing_fields': [],
        'issues': [],
    }


def _risk_pack_with_ledger(entries=10, payload=400):
    pack = _pack(0)
    pack['document_type'] = 'risk_assessment'
    pack['calculations'] = {'entries': [{
        'id': f'calc-{index}',
        'kind': 'q',
        'collection': 'risk_assessments',
        'title': 'Q 值计算',
        'record_id': f'record-{index}',
        'inputs': {
            f'row-{index}.mass_t': {
                'value': 1.0, 'unit': 't', 'record_id': f'record-{index}',
                'fact_ids': [f'fact-{index}'],
                'evidence': [{'evidence_id': f'ev-{i}', 'quote': 'q' * 50}
                             for i in range(10)],
            },
        },
        'result': {
            'status': 'computed',
            'values': {'q': index, 'contributions': [{'value': i} for i in range(20)]},
            'substituted_parameters': {'parameter': 'x' * payload},
            'warnings': [],
        },
    } for index in range(entries)]}
    return pack


class ContextBudgetTest(unittest.TestCase):
    def test_minimum_view_compacts_oversized_calculation_ledger(self):
        """完整计算台账不能在下限校验处直接压垮整章视图。"""
        budget = 8000
        pack = _risk_pack_with_ledger()
        view, _ = bounded_generation_view(pack, {}, [], [], budget, stage=3, source_budget=0)
        total = len(json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
        self.assertLessEqual(total, budget + 2)
        self.assertIn('calculations_compacted',
                      view['selection_manifest']['budget_trimmed'])
        entry = view['calculations']['entries'][0]
        # 结论与标量保留；审计用的代入参数、证据明细被压缩成计数/位置说明。
        self.assertEqual(entry['result']['values']['q'], 0)
        self.assertNotIn('substituted_parameters', entry['result'])
        self.assertEqual(entry['result']['values']['contributions_count'], 20)
        self.assertEqual(entry['inputs']['row-0.mass_t']['value'], 1.0)
        self.assertNotIn('evidence', entry['inputs']['row-0.mass_t'])
        self.assertEqual(entry['input_record_count'], 1)

    def test_minimum_view_drops_ledger_when_compaction_still_overflows(self):
        budget = 1500
        pack = _risk_pack_with_ledger()
        view, _ = bounded_generation_view(pack, {}, [], [], budget, stage=3, source_budget=0)
        total = len(json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
        self.assertLessEqual(total, budget + 2)
        self.assertEqual(view['calculations']['entries'], [])
        self.assertEqual(view['calculations']['omitted_entry_count'], 10)
        self.assertTrue(view['selection_manifest']['calculations_omitted'])
        self.assertIn('calculations_omitted',
                      view['selection_manifest']['budget_trimmed'])

    def test_trimming_metadata_fits_inside_final_view_budget(self):
        pack = _pack(100)
        pack['missing_fields'] = [f'extensions.field_{i}' for i in range(100)]
        with patch.dict(os.environ, {'SOURCE_INDEX_CHAR_BUDGET': '0'}):
            for budget in (2000, 2500, 3000):
                with self.subTest(budget=budget):
                    view, _ = bounded_generation_view(
                        pack, {}, [], [], budget, stage=11, source_budget=0)
                    total = len(json.dumps(view, ensure_ascii=False, sort_keys=True,
                                           separators=(',', ':'), allow_nan=False))
                    self.assertLessEqual(total, budget + 2)  # Empty source index: [].
                    self.assertTrue(view['selection_manifest']['budget_trimmed'])

    def test_manifest_is_compact_and_keeps_counts(self):
        manifest = {
            'budget_omitted_source_material_ids': [f'{i:032x}' for i in range(900)],
            'irrelevant_source_material_ids': [f'{i:032x}' for i in range(500)],
        }
        compact = compact_source_manifest(manifest)
        self.assertEqual(len(compact['budget_omitted_source_material_ids']),
                         SOURCE_MANIFEST_ID_LIMIT)
        self.assertEqual(compact['budget_omitted_source_material_count'], 900)
        self.assertEqual(compact['irrelevant_source_material_count'], 500)
        self.assertLess(len(json.dumps(compact, ensure_ascii=False)), 5000)

    def test_large_task_never_overflows_any_stage(self):
        pack = _pack(2000)
        shared, detail, source = 8000, 24000, 30000
        for stage in range(1, 14):
            audit = {}
            view, omitted = bounded_generation_view(
                pack, {}, [], [], shared + detail, stage=stage,
                source_budget=source, audit=audit)
            index_size = len(json.dumps(view.get('source_material_index', []),
                                        ensure_ascii=False, separators=(',', ':')))
            total = len(json.dumps(view, ensure_ascii=False, sort_keys=True,
                                   separators=(',', ':')))
            self.assertLessEqual(total, shared + detail + source + index_size,
                                 f'stage {stage} view overflowed')
            manifest = view['selection_manifest']
            for key, value in manifest.items():
                if key.endswith('_ids'):
                    self.assertLessEqual(len(value), SOURCE_MANIFEST_ID_LIMIT, key)
            self.assertEqual(json.loads(json.dumps(audit, ensure_ascii=False))['stage'], stage)
            self.assertIn('source_manifest', audit)

    def test_full_audit_is_persistable_and_larger_than_prompt_sample(self):
        pack = _pack(1200)
        audit = {}
        bounded_generation_view(pack, {}, [], [], 32000, stage=6,
                                source_budget=30000, audit=audit)
        full = audit['source_manifest']
        self.assertGreater(len(full['budget_omitted_source_material_ids'])
                           + len(full['partially_expanded_source_material_ids']),
                           SOURCE_MANIFEST_ID_LIMIT)
        json.dumps(audit, ensure_ascii=False, allow_nan=False)

    def test_generation_pack_returns_bounded_view_with_audit(self):
        pack = _pack(1200)
        audit = {}
        view = generation_pack(pack, 6, audit=audit)
        total = len(json.dumps(view, ensure_ascii=False, sort_keys=True,
                               separators=(',', ':')))
        index_size = len(json.dumps(view.get('source_material_index', []),
                                    ensure_ascii=False, separators=(',', ':')))
        self.assertLessEqual(total, 8000 + 24000 + 30000 + index_size)
        self.assertTrue(audit.get('source_manifest'))
        self.assertEqual(audit['stage'], 6)


if __name__ == '__main__':
    unittest.main()
