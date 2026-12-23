"""正文法律法规版本白名单：旧标准编号自动对齐与清单外名称拦截。"""
import unittest

from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.retrieval import (
    LegalCatalog, align_legal_versions, resolve_citations)
from app.generation.stages import get_stage, load_requirements
from app.generation.weknora_client import WeKnoraError


ITEMS = [
    '《中华人民共和国安全生产法》（2021年修正，2026年11月6日再次修正）；',
    '《环境空气质量标准》（GB 3095—2026，2026年3月1日起实施）；',
    '《国家危险废物名录（2025年版）》（五部门令第36号，2025年1月1日起施行）；',
    '《建筑设计防火规范》（GB 50016—2014，2018年版）；',
    '《工作场所有害因素职业接触限值 第1部分：化学有害因素》'
    '（GBZ 2.1—2019，含第1号、第2号修改单）；',
]


def catalog():
    return LegalCatalog.from_items(ITEMS)


class CatalogParsingTests(unittest.TestCase):
    def test_entries_keep_title_code_and_version(self):
        data = catalog()
        self.assertEqual(len(data.entries), len(ITEMS))
        entry = data.by_title['环境空气质量标准']
        self.assertEqual(entry.code, 'GB 3095—2026')
        self.assertEqual(entry.code_prefix, 'GB3095')
        self.assertEqual(entry.version_year, '2026')

    def test_title_with_standard_code_is_kept_even_without_legal_suffix(self):
        entry = next(item for item in catalog().entries
                     if item.base_title.startswith('工作场所有害因素职业接触限值'))
        self.assertEqual(entry.code, 'GBZ 2.1—2019')

    def test_title_year_is_parsed_from_title(self):
        self.assertEqual(catalog().by_title['国家危险废物名录'].title_year, '2025')

    def test_db_province_standard_code_is_parsed(self):
        data = LegalCatalog.from_items([
            '《区域性大气污染物综合排放标准》（DB37/2376—2019）：山东省地方标准。'])
        entry = data.by_title['区域性大气污染物综合排放标准']
        self.assertEqual(entry.code, 'DB37/2376—2019')
        self.assertEqual(entry.code_prefix, 'DB37/2376')

    def test_government_plan_title_is_kept_in_full_library_catalog(self):
        items = ['《国家突发环境事件应急预案》（国办函〔2014〕119 号）：事件分级。']
        data = LegalCatalog.from_items(items, include_all_titles=True)
        self.assertIn('国家突发环境事件应急预案', data.by_title)
        self.assertIsNone(data.issue('依据《国家突发环境事件应急预案》执行。'))
        self.assertNotIn('国家突发环境事件应急预案',
                         LegalCatalog.from_items(items).by_title)


class VersionAlignmentTests(unittest.TestCase):
    def test_outdated_code_after_title_is_aligned(self):
        text = '环境空气执行《环境空气质量标准》（GB 3095-2012）二级标准。'
        fixed, fixes = align_legal_versions(text, catalog())
        self.assertIn('GB 3095—2026', fixed)
        self.assertNotIn('GB 3095-2012', fixed)
        self.assertEqual(fixes[0]['old'], 'GB 3095-2012')

    def test_bare_outdated_code_is_aligned(self):
        fixed, fixes = align_legal_versions('执行 GB 3095-2012 二级标准。', catalog())
        self.assertEqual(fixed, '执行 GB 3095—2026 二级标准。')
        self.assertEqual(len(fixes), 1)

    def test_outdated_title_year_is_aligned(self):
        fixed, fixes = align_legal_versions(
            '危险废物按《国家危险废物名录》（2021年版）识别。', catalog())
        self.assertIn('《国家危险废物名录》（2025年版）', fixed)
        self.assertEqual(fixes[0]['new'], '2025')

    def test_unknown_code_is_not_changed(self):
        text = '执行 GB 37822-2019 相关要求。'
        fixed, fixes = align_legal_versions(text, catalog())
        self.assertEqual(fixed, text)
        self.assertEqual(fixes, [])

    def test_different_standard_family_is_not_auto_replaced(self):
        text = '《环境空气质量标准》（GB 50016-2014）。'
        fixed, _ = align_legal_versions(text, catalog())
        self.assertEqual(fixed, text)

    def test_old_db_code_is_aligned(self):
        data = LegalCatalog.from_items([
            '《区域性大气污染物综合排放标准》（DB37/2376—2019）：山东省地方标准。'])
        fixed, fixes = align_legal_versions('执行 DB37/2376—2014 标准。', data)
        self.assertEqual(fixed, '执行 DB37/2376—2019 标准。')
        self.assertEqual(fixes[0]['old'], 'DB37/2376—2014')


class VersionIssueTests(unittest.TestCase):
    def test_outdated_code_is_reported(self):
        issue = catalog().issue(
            '环境空气执行《环境空气质量标准》（GB 3095-2012）二级标准。')
        self.assertIn('GB 3095-2012', issue)
        self.assertIn('GB 3095—2026', issue)

    def test_name_outside_catalog_is_reported(self):
        issue = catalog().issue('依据《企业突发环境事件风险分级方法》分级。')
        self.assertIn('不在编制依据清单内', issue)

    def test_code_outside_catalog_is_reported(self):
        issue = catalog().issue('依据 HJ 941-2018 分级。')
        self.assertIn('HJ 941-2018', issue)

    def test_whitelisted_name_without_code_passes(self):
        self.assertIsNone(catalog().issue(
            '环境空气执行《环境空气质量标准》相关要求。'))

    def test_aligned_text_passes(self):
        text, _ = align_legal_versions(
            '环境空气执行《环境空气质量标准》（GB 3095-2012）二级标准。',
            catalog())
        self.assertIsNone(catalog().issue(text))


class PromptInjectionTests(unittest.TestCase):
    def test_legal_reference_is_injected_into_chapter_query(self):
        stage = get_stage(2, 'emergency_plan')
        options = GenerationOptions(
            agent_id='test', legal_reference='【法律法规标准版本约束】\n- 测试条目')
        query = build_query(stage, load_requirements(stage), options)
        self.assertIn('【法律法规标准版本约束】', query)
        self.assertIn('测试条目', query)


class ResolveCitationCatalogTests(unittest.TestCase):
    def _audit(self):
        return {'hits': [], 'legal_knowledge_base_ids': []}

    def test_out_of_list_name_is_rejected(self):
        with self.assertRaisesRegex(WeKnoraError, '不在编制依据清单内'):
            resolve_citations('依据《企业突发环境事件风险分级方法》分级。',
                              self._audit(), catalog())

    def test_whitelisted_name_passes_without_kb_marker(self):
        body, refs = resolve_citations(
            '环境空气执行《环境空气质量标准》（GB 3095—2026）二级标准。',
            self._audit(), catalog())
        self.assertIn('环境空气质量标准', body)
        self.assertEqual(refs, [])

    def test_outdated_code_is_rejected_when_not_aligned(self):
        with self.assertRaisesRegex(WeKnoraError, 'GB 3095-2012'):
            resolve_citations(
                '环境空气执行《环境空气质量标准》（GB 3095-2012）二级标准。',
                self._audit(), catalog())


if __name__ == '__main__':
    unittest.main()
