"""Fixed MSDS library import: indexing, cache, .docx parsing, and export exemption."""
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from docx import Document

from app.generation.api import strip_excluded_tables
from app.reuse import msds_import
from app.reuse.catalog import apply_source_table_policy


LOCATION = '新疆维吾尔自治区阿克苏地区乌什县'


def _msds_item(chemical: str, digest: str) -> dict:
    title = f"{chemical}理化性质及危险特性表"
    return {
        'item_id': f'msds-{digest[:16]}',
        'item_type': 'table',
        'title': title,
        'caption': title,
        'decision': 'verbatim',
        'confidence': 'high',
        'reason': 'MSDS 化学品安全卡固定资料，按风险物质匹配后原样复用。',
        'rows': 2,
        'cols': 2,
        'table': {'rows': [
            {'grid_before': 0, 'grid_after': 0, 'cells': [
                {'cell_id': 'c0', 'grid_column': 0, 'colspan': 1, 'text': '标识'},
                {'cell_id': 'c1', 'grid_column': 1, 'colspan': 1, 'text': '中文名'},
            ]},
            {'grid_before': 0, 'grid_after': 0, 'cells': [
                {'cell_id': 'c2', 'grid_column': 0, 'colspan': 1, 'text': '理化性质'},
                {'cell_id': 'c3', 'grid_column': 1, 'colspan': 1, 'text': '—'},
            ]},
        ]},
        'origin': 'msds',
        'candidate_stages': [3],
        'chapter_hint': '涉及的环境风险物质',
        'topics': ['物质理化与危险特性', '风险识别与评价', chemical],
        'placement_status': 'unresolved',
        'primary_stage': None,
        'primary_section': None,
        'preferred_number': None,
    }


class MsdsIndexTests(unittest.TestCase):
    def test_index_reads_doc_and_docx_and_normalizes_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / '100-42-5_苯乙烯.doc').write_bytes(b'x')
            (folder / '1532_13463-67-7_二氧化钛.docx').write_bytes(b'y')
            (folder / '(完整版)机油的理化性质及危险特性表.doc').write_bytes(b'z')
            (folder / '~$锁文件.docx').write_bytes(b'w')
            (folder / 'ignore.jpg').write_bytes(b'j')
            index = msds_import._index_folder(folder)
        self.assertEqual({key: [path.name for path in paths] for key, paths in index.items()}, {
            '苯乙烯': ['100-42-5_苯乙烯.doc'],
            '二氧化钛': ['1532_13463-67-7_二氧化钛.docx'],
            '机油': ['(完整版)机油的理化性质及危险特性表.doc'],
        })


class MsdsImportTests(unittest.TestCase):
    def _facts(self, root: Path, task_id: str, names: list[str]):
        path = root / 'enterprise-facts' / task_id / 'facts.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            'risk_substances': [
                {'fields': {'name': {'value': name}}} for name in names
            ],
        }, ensure_ascii=False), encoding='utf-8')

    def test_cached_card_is_used_and_synonym_shares_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'msds'
            folder.mkdir()
            source = folder / '(完整版)机油的理化性质及危险特性表.doc'
            source.write_bytes(b'fake-doc-bytes')
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            cache_dir = root / 'data' / 'msds-cache'
            cache_dir.mkdir(parents=True)
            (cache_dir / f'{digest}.json').write_text(json.dumps({
                'schema_version': msds_import.SCHEMA_VERSION,
                'item': _msds_item('机油', digest),
            }, ensure_ascii=False), encoding='utf-8')
            self._facts(root / 'data', 'task-1', ['机油', '废机油'])
            catalog = {'version': 1, 'items': [{
                'item_id': 'tbl-source', 'item_type': 'table',
                'title': '机油理化性质及危险特性表', 'decision': 'verbatim',
            }]}
            with patch.object(msds_import, 'default_msds_dir', return_value=folder):
                catalog, report = msds_import.import_msds_tables(
                    catalog, root / 'data', 'task-1', root=root / 'run')
            items = [item for item in catalog['items'] if item.get('origin') == 'msds']
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['title'], '机油理化性质及危险特性表')
            self.assertEqual([row['name'] for row in report['used']], ['机油'])
            self.assertTrue(any(row.get('name') == '废机油' and '共用一张表' in row['reason']
                                for row in report['skipped']))
            self.assertIn('机油理化性质及危险特性表', report['replaced'])
            self.assertFalse(any(item.get('item_id') == 'tbl-source' for item in catalog['items']))

    def test_docx_card_is_parsed_without_word_conversion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'msds'
            folder.mkdir()
            document = Document()
            table = document.add_table(rows=2, cols=2)
            table.cell(0, 0).text = '标识'
            table.cell(0, 1).text = '中文名'
            table.cell(1, 0).text = '理化性质'
            table.cell(1, 1).text = '无色液体'
            path = folder / '100-42-5_苯乙烯.docx'
            document.save(str(path))
            self._facts(root / 'data', 'task-2', ['苯乙烯'])
            with patch.object(msds_import, 'default_msds_dir', return_value=folder), \
                 patch.object(msds_import, '_convert_doc_to_docx',
                              side_effect=AssertionError('docx must not convert')):
                catalog, report = msds_import.import_msds_tables(
                    None, root / 'data', 'task-2', root=root / 'run')
            self.assertEqual(len(report['used']), 1)
            item = catalog['items'][0]
            self.assertEqual(item['origin'], 'msds')
            self.assertEqual(item['decision'], 'verbatim')
            self.assertEqual(item['title'], '苯乙烯理化性质及危险特性表')

    def test_doc_conversion_falls_back_to_libreoffice_outside_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'card.doc'
            source.write_bytes(b'doc')
            target = Path(tmp) / 'card.docx'
            with patch.object(msds_import.os, 'name', 'posix'), \
                 patch('app.reference_library.legacy_doc.convert_doc',
                       return_value=b'converted-docx'):
                msds_import._convert_doc_to_docx(source, target)
            self.assertEqual(target.read_bytes(), b'converted-docx')

    def test_source_policy_downgrades_source_report_tables_but_keeps_msds(self):
        items = [
            {'item_id': 'src', 'item_type': 'table', 'title': '主要原辅材料理化性质表',
             'caption': '主要原辅材料理化性质表', 'decision': 'verbatim', 'confidence': 'medium'},
            {'item_id': 'src2', 'item_type': 'table', 'title': '主要原辅材料理化性质',
             'caption': '', 'decision': 'partial', 'confidence': 'medium'},
            {'item_id': 'msds', 'item_type': 'table', 'title': '机油理化性质及危险特性表',
             'caption': '机油理化性质及危险特性表', 'decision': 'verbatim',
             'confidence': 'high', 'origin': 'msds'},
        ]
        apply_source_table_policy(items)
        by_id = {item['item_id']: item for item in items}
        self.assertEqual(by_id['src']['decision'], 'regenerate')
        self.assertIn('source_physchem_table_not_reused', by_id['src']['risks'])
        self.assertEqual(by_id['src2']['decision'], 'regenerate')
        self.assertEqual(by_id['msds']['decision'], 'verbatim')
        self.assertEqual(by_id['msds']['confidence'], 'high')

    def test_export_filter_keeps_protected_msds_placeholder(self):
        markdown = (
            '表3.1-1 主要原辅材料理化性质表〔表题〕\n'
            '【复用表：主要原辅材料理化性质表】（占位）\n'
            '见表3.1-1。\n\n'
            '表3.1-2 机油理化性质及危险特性表〔表题〕\n'
            '【复用表：机油理化性质及危险特性表】（占位）\n'
            '见表3.1-2。\n'
        )
        filtered = strip_excluded_tables(
            markdown, protected_titles=['机油理化性质及危险特性表'])
        self.assertNotIn('主要原辅材料理化性质表', filtered)
        self.assertIn('相关资料', filtered)
        self.assertIn('【复用表：机油理化性质及危险特性表】（占位）', filtered)
        self.assertIn('表3.1-2 机油理化性质及危险特性表〔表题〕', filtered)
        self.assertIn('见表3.1-2。', filtered)


if __name__ == '__main__':
    unittest.main()
