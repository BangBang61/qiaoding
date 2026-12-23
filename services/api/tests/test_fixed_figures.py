"""Fixed figures replace matching placeholders without calling the auto planner."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from app.figures.fixed import (
    fixed_figures_for, load_registry, merge_fixed_records, prepare_fixed_figures)

MARKDOWN = '\n'.join([
    '### 1.2 编制依据与程序',
    '本预案编制程序见图1。',
    '',
    '【图件：环境应急预案编制程序图】（占位）〔图件〕',
    '图1 环境应急预案编制程序图〔图题〕',
])


class FixedFigureTests(unittest.TestCase):
    def test_registry_has_compilation_notes_procedure_figure(self):
        entries = fixed_figures_for('compilation_notes')
        self.assertEqual([item['title'] for item in entries], ['环境应急预案编制程序图'])
        self.assertEqual(fixed_figures_for('emergency_plan'), [])
        for entry in load_registry():
            self.assertTrue(entry['_image_path'].is_file())

    def test_prepare_copies_asset_and_strips_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            figures_dir = Path(tmp) / 'figures'
            markdown, records = prepare_fixed_figures(
                MARKDOWN, 'compilation_notes', figures_dir)
            self.assertNotIn('【图件：', markdown)
            self.assertIn('图1 环境应急预案编制程序图〔图题〕', markdown)
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record['status'], 'rendered')
            self.assertEqual(record['kind'], 'fixed')
            self.assertEqual(record['caption_number'], '1')
            png = figures_dir / record['png_file']
            self.assertTrue(png.is_file())
            digest = hashlib.sha256(png.read_bytes()).hexdigest()
            self.assertEqual(record['extra']['source']['image_sha256'], digest)

    def test_merge_overrides_existing_auto_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            figures_dir = Path(tmp) / 'figures'
            _, records = prepare_fixed_figures(MARKDOWN, 'compilation_notes', figures_dir)
            old = {'version': 1, 'figures': [{
                'figure_id': 'fig-1', 'title': '环境应急预案编制程序图',
                'kind': 'graph', 'status': 'rendered',
                'placeholder': '【图件：环境应急预案编制程序图】（占位）',
                'png_file': 'png/fig-1.png',
            }]}
            merged = merge_fixed_records(old, records)
            self.assertEqual(len(merged['figures']), 1)
            self.assertEqual(merged['figures'][0]['kind'], 'fixed')
            self.assertEqual(merged['fixed_figures'], ['fig-1'])

    def test_other_document_type_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            markdown, records = prepare_fixed_figures(
                MARKDOWN, 'emergency_plan', Path(tmp) / 'figures')
            self.assertEqual(records, [])
            self.assertEqual(markdown, MARKDOWN)


if __name__ == '__main__':
    unittest.main()
