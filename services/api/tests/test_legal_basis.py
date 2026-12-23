"""Shared 编制依据 artifact: section replacement and canonical validation exemption."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app.generation import legal_basis
from app.generation.legal_basis import (
    _sanitize, capture_from_chapter, extract_section, replace_section, store)
from app.generation.retrieval import _legal_source_issue


def make_settings(tmp):
    return SimpleNamespace(
        data_dir=Path(tmp),
        agent_id_for_document=lambda document_type: (
            'emergency-agent' if document_type == 'emergency_plan' else 'risk-agent'),
        knowledge_base_groups_for_stage=lambda stage: (('case',), ('legal',)),
        knowledge_base_ids_for_stage=lambda stage: ('case', 'legal'))


def legal_audit(*, canonical=True):
    return {
        'legal_knowledge_base_ids': ['legal-kb'],
        'canonical_legal_basis': canonical,
        'hits': [{'citation_id': 'KB01-04', 'source_group': 'legal',
                  'content': '1. 《中华人民共和国安全生产法》（2021年修正）'}],
    }


class ReplaceSectionTests(unittest.TestCase):
    def test_replaces_basis_body_and_stops_at_next_section(self):
        markdown = '\n'.join([
            '〔章标题〕2 总则',
            '〔节标题〕2.1 编制原则',
            '原则正文。',
            '〔节标题〕2.2 编制依据',
            '1、《旧法》(2000年)',
            '〔节标题〕2.3 评价范围',
            '范围正文。',
        ])
        result = replace_section(markdown, '2.2',
                                 '1）《中华人民共和国安全生产法》（2021年修正）；')
        self.assertIn('2.1 编制原则', result)
        self.assertIn('原则正文。', result)
        self.assertNotIn('旧法', result)
        self.assertIn('1）《中华人民共和国安全生产法》（2021年修正）；', result)
        self.assertIn('〔节标题〕2.2 编制依据', result)
        self.assertIn('〔节标题〕2.3 评价范围', result)
        self.assertIn('范围正文。', result)

    def test_inserts_missing_section_before_next_section(self):
        markdown = '\n'.join([
            '〔章标题〕2 总则',
            '〔节标题〕2.1 编制原则',
            '原则正文。',
            '〔节标题〕2.3 评价范围',
            '范围正文。',
        ])
        result = replace_section(markdown, '2.2', '1）《中华人民共和国安全生产法》；')
        self.assertIn('〔节标题〕2.2 编制依据', result)
        self.assertIn('1）《中华人民共和国安全生产法》；', result)
        self.assertLess(result.index('2.2 编制依据'), result.index('2.3 评价范围'))

    def test_stops_at_plain_chapter_heading(self):
        markdown = '\n'.join([
            '〔节标题〕2.2 编制依据',
            '旧条目',
            '第3章 资料准备',
            '正文。',
        ])
        result = replace_section(markdown, '2.2', '1）《中华人民共和国安全生产法》；')
        self.assertNotIn('旧条目', result)
        self.assertIn('第3章 资料准备', result)
        self.assertIn('正文。', result)

    def test_emergency_section_one_two_is_replaced(self):
        markdown = '\n'.join([
            '〔章标题〕1 总则',
            '〔节标题〕1.2 编制依据',
            '旧条目',
            '〔节标题〕1.3 适用范围',
            '范围。',
        ])
        result = replace_section(markdown, '1.2', '1）《中华人民共和国安全生产法》；')
        self.assertNotIn('旧条目', result)
        self.assertIn('1）《中华人民共和国安全生产法》；', result)
        self.assertIn('1.3 适用范围', result)

    def test_keeps_model_subheadings_and_only_replaces_items(self):
        markdown = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '〔小节标题〕1.2.1 国家法律法规',
            '1）《旧法》；',
            '〔小节标题〕1.2.2 标准规范',
            '2）旧标准；',
            '〔节标题〕1.3 适用范围',
            '范围。',
        ])
        result = replace_section(
            markdown, '1.2',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章\n'
            '1）《新法》；\n'
            '〔小节标题〕1.2.2 标准、规范、规程\n'
            '2）HJ 1—2020《新标准》；')
        self.assertIn('〔小节标题〕1.2.1 国家法律法规', result)
        self.assertIn('〔小节标题〕1.2.2 标准规范', result)
        self.assertNotIn('国家、地方有关法律、法规、规章', result)
        self.assertIn('1）《新法》；', result)
        self.assertIn('1）HJ 1—2020《新标准》；', result)
        self.assertNotIn('旧法', result)
        self.assertNotIn('旧标准', result)

    def test_matches_rewritten_subheadings_by_kind(self):
        markdown = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '〔小节标题〕1.2.1 标准规范',
            '1）旧标准；',
            '〔小节标题〕1.2.2 国家法律法规',
            '2）旧法；',
            '〔节标题〕1.3 适用范围',
        ])
        result = replace_section(
            markdown, '1.2',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章\n'
            '1）《新法》；\n'
            '〔小节标题〕1.2.2 标准、规范、规程\n'
            '2）HJ 1—2020《新标准》；')
        self.assertLess(result.index('标准规范'), result.index('HJ 1—2020《新标准》；'))
        self.assertLess(result.index('国家法律法规'), result.index('《新法》；'))
        self.assertGreater(result.index('国家法律法规'), result.index('HJ 1—2020《新标准》；'))
        self.assertNotIn('旧法', result)
        self.assertNotIn('旧标准', result)

    def test_law_title_containing_guifan_is_matched_as_law(self):
        markdown = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '〔小节标题〕1.2.1 法律、法规、规章及规范性文件',
            '1）《旧法》；',
            '〔小节标题〕1.2.2 标准、规范',
            '2）旧标准；',
            '〔节标题〕1.3 适用范围',
        ])
        result = replace_section(
            markdown, '1.2',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章\n'
            '1）《新法》；\n'
            '〔小节标题〕1.2.2 标准、规范、规程\n'
            '2）HJ 1—2020《新标准》；')
        self.assertNotIn('1.2.3', result)
        self.assertIn('1）《新法》；', result)
        self.assertIn('1）HJ 1—2020《新标准》；', result)
        self.assertNotIn('旧法', result)
        self.assertNotIn('旧标准', result)

    def test_duplicate_kind_subheading_is_dropped(self):
        markdown = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '〔小节标题〕1.2.1 法律、法规、规章及规范性文件',
            '1）《旧法》；',
            '〔小节标题〕1.2.2 标准、规范',
            '2）旧标准；',
            '〔小节标题〕1.2.3 国家、地方有关法律、法规、规章',
            '3）《重复旧法》；',
            '〔节标题〕1.3 适用范围',
        ])
        result = replace_section(
            markdown, '1.2',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章\n'
            '1）《新法》；\n'
            '〔小节标题〕1.2.2 标准、规范、规程\n'
            '2）HJ 1—2020《新标准》；')
        self.assertNotIn('1.2.3', result)
        self.assertNotIn('重复旧法', result)
        self.assertIn('1）《新法》；', result)
        self.assertIn('1）HJ 1—2020《新标准》；', result)

    def test_keeps_model_heading_level(self):
        markdown = '\n'.join([
            '〔小节标题〕1.2 编制依据',
            '1）《旧法》；',
            '〔节标题〕1.3 适用范围',
        ])
        result = replace_section(markdown, '1.2', '1）《新法》；')
        self.assertIn('〔小节标题〕1.2 编制依据', result)
        self.assertNotIn('〔节标题〕1.2 编制依据', result)

    def test_does_not_add_subheadings_when_model_wrote_none(self):
        markdown = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '1）《旧法》；',
            '〔节标题〕1.3 适用范围',
        ])
        result = replace_section(
            markdown, '1.2',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章\n1）《新法》；')
        self.assertNotIn('〔小节标题〕', result)
        self.assertIn('1）《新法》；', result)

    def test_recognizes_chinese_parenthesized_subheading(self):
        text = '\n'.join([
            '（一）国家法律法规',
            '1）《中华人民共和国安全生产法》；',
            '（二）地方性法规',
            '2）《新疆维吾尔自治区环境保护条例》；',
        ])
        self.assertEqual([group['title'] for group in legal_basis.groups_from_text(text)],
                         ['国家法律法规', '地方性法规'])


class CanonicalValidationTests(unittest.TestCase):
    def test_canonical_basis_section_is_not_required_to_cite_current_run(self):
        body = '\n'.join([
            '〔节标题〕2.1 编制原则',
            '本报告依据《中华人民共和国安全生产法》编制。[KB01-04]',
            '〔节标题〕2.2 编制依据',
            '1）《中华人民共和国安全生产法》（2021年修正）；',
            '〔节标题〕2.3 评价范围',
            '评价范围说明。',
        ])
        self.assertIsNone(_legal_source_issue(body, legal_audit()))

    def test_canonical_basis_with_subheadings_is_exempt(self):
        body = '\n'.join([
            '〔节标题〕1.2 编制依据',
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章',
            '1）《中华人民共和国安全生产法》（2021年修正）；',
            '〔小节标题〕1.2.2 标准、规范、规程',
            '26）HJ 941—2018《企业突发环境事件风险分级方法》；',
            '〔节标题〕1.3 适用范围',
            '范围。',
        ])
        self.assertIsNone(_legal_source_issue(body, legal_audit()))

    def test_other_sections_still_require_citations(self):
        body = '\n'.join([
            '〔节标题〕2.1 编制原则',
            '本报告依据《中华人民共和国安全生产法》编制。',
            '〔节标题〕2.2 编制依据',
            '1）《中华人民共和国安全生产法》（2021年修正）；',
        ])
        issue = _legal_source_issue(body, legal_audit())
        self.assertIsNotNone(issue)
        self.assertIn('2.1 编制原则', issue)


class SanitizeTests(unittest.TestCase):
    def test_strips_title_bullets_citations_and_reference_list(self):
        text = '\n'.join([
            '## 2.2 编制依据',
            '1、《中华人民共和国安全生产法》(2021年修正)[KB01-04]',
            '- 2）《中华人民共和国突发事件应对法》；[KB01-04]',
            '参考来源',
            '[KB01-04] 法规清单',
        ])
        result = _sanitize(text)
        self.assertNotIn('编制依据', result)
        self.assertNotIn('[KB', result)
        self.assertNotIn('参考来源', result)
        self.assertNotIn('法规清单', result)
        self.assertIn('1、《中华人民共和国安全生产法》(2021年修正)', result)
        self.assertIn('2）《中华人民共和国突发事件应对法》；', result)


class GroupingTests(unittest.TestCase):
    def test_parse_items_drops_model_preamble(self):
        text = '\n'.join([
            '综合应急预案',
            '1 总则',
            '1）《中华人民共和国安全生产法》（2021年修正）；',
            '25）HJ 941—2018《企业突发环境事件风险分级方法》；',
            '31）其他相关的法律、法规、规章和标准。',
        ])
        items = legal_basis.parse_items(text)
        self.assertEqual(items, [
            '《中华人民共和国安全生产法》（2021年修正）；',
            'HJ 941—2018《企业突发环境事件风险分级方法》；',
            '其他相关的法律、法规、规章和标准。',
        ])

    def test_name_first_standard_with_parenthesized_code_is_standard(self):
        items = [
            '《中华人民共和国安全生产法》（2021年修正）；',
            '《企业突发环境事件风险分级方法》（HJ 941—2018）；',
            '《地下水质量标准》（GB/T 14848—2017）；',
        ]
        groups = legal_basis.group_items(items)
        self.assertEqual([group['title'] for group in groups],
                         [legal_basis.GROUP_LAWS, legal_basis.GROUP_STANDARDS])
        self.assertEqual(groups[0]['items'],
                         ['《中华人民共和国安全生产法》（2021年修正）；'])
        self.assertEqual(len(groups[1]['items']), 2)

    def test_catch_all_item_is_moved_to_last_group(self):
        text = '\n'.join([
            '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章',
            '1）《中华人民共和国安全生产法》（2021年修正）；',
            '2）其他相关的法律、法规、规章和标准。',
            '〔小节标题〕1.2.2 标准、规范、规程',
            '3）HJ 941—2018《企业突发环境事件风险分级方法》；',
        ])
        groups = legal_basis.groups_from_text(text)
        self.assertEqual(groups[-1]['title'], '标准、规范、规程')
        self.assertEqual(groups[-1]['items'][-1], '其他相关的法律、法规、规章和标准。')

    def test_render_groups_uses_document_section_numbering(self):
        groups = [
            {'title': legal_basis.GROUP_LAWS,
             'items': ['《中华人民共和国安全生产法》（2021年修正）；']},
            {'title': legal_basis.GROUP_STANDARDS,
             'items': ['HJ 941—2018《企业突发环境事件风险分级方法》；']},
        ]
        plan = legal_basis.render_groups(groups, '1.2')
        self.assertIn('〔小节标题〕1.2.1 ' + legal_basis.GROUP_LAWS, plan)
        self.assertIn('〔小节标题〕1.2.2 ' + legal_basis.GROUP_STANDARDS, plan)
        self.assertIn('1）《中华人民共和国安全生产法》', plan)
        self.assertIn('1）HJ 941—2018', plan)
        risk = legal_basis.render_groups(groups, '2.2')
        self.assertIn('〔小节标题〕2.2.1 ', risk)
        self.assertNotIn('1.2.1', risk)


class BuildTests(unittest.TestCase):
    def test_build_sanitizes_and_caches_shared_text(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)

            class Client:
                def search_knowledge(self, query, ids, match_count=6):
                    if 'legal' in ids:
                        return [{'id': 'h1', 'knowledge_title': '法规清单',
                                 'content': '1. 《中华人民共和国安全生产法》（2021年修正）'}]
                    return []

                def create_session(self, title):
                    return 'session'

                def agent_chat(self, session, query, agent_id, ids):
                    return SimpleNamespace(answer=(
                        '## 1.2 编制依据\n'
                        '1）《中华人民共和国安全生产法》（2021年修正）；[KB01-01]\n'
                        '参考来源\n[KB01-01] 法规清单'),
                        references=[])

            data = legal_basis.build(settings, 'task-1', Client())
            self.assertIsNotNone(data)
            self.assertIn('中华人民共和国安全生产法', data['text'])
            self.assertNotIn('[KB', data['text'])
            self.assertNotIn('参考来源', data['text'])
            self.assertEqual(legal_basis.current(settings, 'task-1')['text'], data['text'])


class ProvinceConsistencyTests(unittest.TestCase):
    def _settings(self, tmp):
        return make_settings(tmp)

    def test_build_uses_only_legal_kb(self):
        with TemporaryDirectory() as tmp:
            settings = self._settings(tmp)
            calls = []

            class Client:
                def search_knowledge(self, query, ids, match_count=6):
                    return [{'id': 'h1', 'knowledge_title': '法规清单',
                             'content': '1. 《中华人民共和国安全生产法》（2021年修正）'}]

                def create_session(self, title):
                    return 'session'

                def agent_chat(self, session, query, agent_id, ids):
                    calls.append(list(ids))
                    return SimpleNamespace(
                        answer='1）《中华人民共和国安全生产法》（2021年修正）；[KB01-01]',
                        references=[])

            data = legal_basis.build(settings, 'task-1', Client(),
                                     enterprise_context={'province': '新疆'})
            self.assertIsNotNone(data)
            self.assertEqual(calls, [[]])

    def test_build_rejects_foreign_province_regulation(self):
        with TemporaryDirectory() as tmp:
            settings = self._settings(tmp)
            calls = []

            class Client:
                def search_knowledge(self, query, ids, match_count=6):
                    return [{'id': 'h1', 'knowledge_title': '法规清单',
                             'content': '1. 《山东省水污染防治条例》'}]

                def create_session(self, title):
                    return 'session'

                def agent_chat(self, session, query, agent_id, ids):
                    calls.append(list(ids))
                    return SimpleNamespace(
                        answer='1）《山东省水污染防治条例》；[KB01-01]',
                        references=[])

            data = legal_basis.build(settings, 'task-1', Client(),
                                     enterprise_context={'province': '新疆'})
            self.assertIsNone(data)
            self.assertEqual(calls, [[], []])

    def test_current_rejects_cached_foreign_regulation(self):
        import json
        with TemporaryDirectory() as tmp:
            settings = self._settings(tmp)
            path = legal_basis._cache_path(settings, 'task-1')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'cache_key': legal_basis.cache_key(settings, {'province': '新疆'}),
                'text': '1）《山东省水污染防治条例》；',
            }), encoding='utf-8')
            self.assertIsNone(legal_basis.current(
                settings, 'task-1', enterprise_context={'province': '新疆'}))

    def test_store_rejects_foreign_regulation(self):
        with TemporaryDirectory() as tmp:
            settings = self._settings(tmp)
            self.assertIsNone(legal_basis.store(
                settings, 'task-1', '1）《山东省水污染防治条例》；',
                enterprise_context={'province': '新疆'}))


class ReferenceCatalogTests(unittest.TestCase):
    def test_catalog_and_reference_come_from_shared_artifact(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            context = {'province': '山东'}
            path = legal_basis._cache_path(settings, 'task-1')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'cache_key': legal_basis.cache_key(settings, context),
                'text': '1）《环境空气质量标准》（GB 3095—2026）；',
                'groups': [{'title': '标准、规范、规程', 'items': [
                    '《环境空气质量标准》（GB 3095—2026）；']}],
            }, ensure_ascii=False), encoding='utf-8')

            catalog, items = legal_basis.catalog_for(
                settings, 'task-1', enterprise_context=context)
            self.assertIsNotNone(catalog)
            self.assertEqual(items, ['《环境空气质量标准》（GB 3095—2026）；'])
            self.assertEqual(catalog.by_title['环境空气质量标准'].code, 'GB 3095—2026')

            reference, catalog2 = legal_basis.reference_for(
                settings, 'task-1', enterprise_context=context)
            self.assertIn('【法律法规标准版本约束】', reference)
            self.assertIn('《环境空气质量标准》（GB 3095—2026）', reference)
            self.assertIs(catalog2.__class__, catalog.__class__)

    def test_stale_artifact_is_not_used_for_generation(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            path = legal_basis._cache_path(settings, 'task-1')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                'cache_key': 'stale',
                'text': '1）《环境空气质量标准》（GB 3095-2012）；',
                'groups': [{'title': '标准、规范、规程', 'items': [
                    '《环境空气质量标准》（GB 3095-2012）；']}],
            }, ensure_ascii=False), encoding='utf-8')
            catalog, items = legal_basis.catalog_for(
                settings, 'task-1', enterprise_context={'province': '山东'})
            self.assertIsNone(catalog)
            self.assertEqual(items, [])
            # 导出旧运行允许直接读取，避免旧稿完全没有版本兜底。
            export_catalog, export_items = legal_basis.export_catalog_for(
                settings, 'task-1')
            self.assertIsNotNone(export_catalog)
            self.assertEqual(export_items, ['《环境空气质量标准》（GB 3095-2012）；'])


class ExtractAndStoreTests(unittest.TestCase):
    def test_extract_section_returns_body_without_heading(self):
        markdown = '\n'.join([
            '〔章标题〕1 总则',
            '〔节标题〕1.2 编制依据',
            '1）《中华人民共和国安全生产法》；',
            '〔节标题〕1.3 适用范围',
            '范围。',
        ])
        self.assertEqual(extract_section(markdown, '1.2'),
                         '1）《中华人民共和国安全生产法》；')

    def test_store_sanitizes_chapter_output_and_becomes_current(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            data = store(settings, 'task-1', (
                '1）《中华人民共和国安全生产法》（2021年修正）；[KB01-01]\n'
                '参考来源\n[KB01-01] 法规清单'))
            self.assertIsNotNone(data)
            self.assertEqual(data['source'], 'emergency_plan_chapter')
            self.assertNotIn('[KB', data['text'])
            self.assertNotIn('参考来源', data['text'])
            self.assertEqual(legal_basis.current(settings, 'task-1')['text'], data['text'])

    def test_capture_from_chapter_stores_and_replaces(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            chapter = '\n'.join([
                '〔章标题〕1 总则',
                '〔节标题〕1.2 编制依据',
                '1）《中华人民共和国安全生产法》（2021年修正）；[KB01-01]',
                '〔节标题〕1.3 适用范围',
                '范围。',
            ])
            stored, replaced = capture_from_chapter(settings, 'task-1', chapter)
            self.assertIsNotNone(stored)
            self.assertNotIn('[KB', replaced)
            self.assertIn('1）《中华人民共和国安全生产法》（2021年修正）；', replaced)
            self.assertEqual(legal_basis.current(settings, 'task-1')['text'], stored['text'])

    def test_capture_keeps_name_first_standards_in_standard_section(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            chapter = '\n'.join([
                '〔章标题〕1 总则',
                '〔节标题〕1.2 编制依据',
                '〔小节标题〕1.2.1 法律、法规、规章及规范性文件',
                '1）《中华人民共和国安全生产法》（2021年修正）[KB01-01]；',
                '〔小节标题〕1.2.2 标准、规范',
                '2）《企业突发环境事件风险分级方法》（HJ 941—2018）[KB01-04]；',
                '3）其他相关的法律、法规、规章和标准。',
                '〔节标题〕1.3 适用范围',
                '范围。',
            ])
            stored, replaced = capture_from_chapter(settings, 'task-1', chapter)
            self.assertIsNotNone(stored)
            self.assertEqual([group['title'] for group in stored['groups']],
                             [legal_basis.GROUP_LAWS, legal_basis.GROUP_STANDARDS])
            body = replaced[replaced.index('〔节标题〕1.2'):replaced.index('〔节标题〕1.3')]
            self.assertNotIn('[KB', body)
            self.assertEqual(body.count('《企业突发环境事件风险分级方法》'), 1)
            self.assertLess(body.index('1.2.1'), body.index('《中华人民共和国安全生产法》'))
            self.assertLess(body.index('《中华人民共和国安全生产法》'), body.index('1.2.2'))
            self.assertLess(body.index('1.2.2'),
                            body.index('《企业突发环境事件风险分级方法》'))
            self.assertIn('1）《企业突发环境事件风险分级方法》（HJ 941—2018）；', body)
            self.assertIn('2）其他相关的法律、法规、规章和标准。', body)

    def test_capture_keeps_subsection_titles_from_chapter(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            chapter = '\n'.join([
                '〔章标题〕1 总则',
                '〔节标题〕1.2 编制依据',
                '〔小节标题〕1.2.1 国家、地方有关法律、法规、规章',
                '1）《中华人民共和国安全生产法》（2021年修正）；',
                '〔小节标题〕1.2.2 标准、规范、规程',
                '2）HJ 941—2018《企业突发环境事件风险分级方法》；',
                '〔节标题〕1.3 适用范围',
                '范围。',
            ])
            stored, replaced = capture_from_chapter(settings, 'task-1', chapter)
            self.assertIsNotNone(stored)
            self.assertEqual([group['title'] for group in stored['groups']],
                             ['国家、地方有关法律、法规、规章', '标准、规范、规程'])
            self.assertIn('〔小节标题〕1.2.1 国家、地方有关法律、法规、规章', replaced)
            self.assertIn('〔小节标题〕1.2.2 标准、规范、规程', replaced)


class InjectionTests(unittest.TestCase):
    def test_generate_stage_injects_shared_basis_and_skips_citation_check(self):
        import json
        from app.generation.demand_matching import match_demands
        from app.generation.demands import collect_demands, load_catalog
        from app.generation.orchestrator import GenerationOptions, generate_stage
        from app.generation.stages import get_stage
        from app.generation.weknora_client import AgentChatResult

        stage = get_stage(2, 'risk_assessment')
        prepared = {
            'readiness': 'draft_with_gaps', 'frozen_version': 'test',
            'requirements': [], 'matches': [],
            'fact_view': {'text': json.dumps({'task_id': 'task', 'evidence': []})},
            'retrieval': {'response': {
                'status': 'matched',
                'legal_knowledge_base_ids': ['legal'],
                'hits': [{'citation_id': 'KB02-01', 'source_group': 'legal',
                          'content': '1. 《中华人民共和国安全生产法》（2021年修正）'}]}},
        }
        prepared['requirements'] = collect_demands(
            stage, '', load_catalog('risk_assessment'), {'hits': []},
            {'entities': []}, allow_dynamic=False)['requirements']
        prepared['matches'] = match_demands(prepared['requirements'], {})
        usage = json.dumps([{'requirement_id': row['id'], 'disposition': 'gap'}
                            for row in prepared['requirements']])

        def chat(session, query, *args):
            return AgentChatResult(answer=(
                '〔章标题〕2 总则\n'
                '〔节标题〕2.1 编制原则\n原则。\n'
                '〔节标题〕2.2 编制依据\n1、《旧法》(2000年)\n'
                '〔节标题〕2.3 评价范围\n范围。\n\n'
                '```demand-usage\n' + usage + '\n```'), references=[])

        client = SimpleNamespace(create_session=lambda **kwargs: 'session', agent_chat=chat)
        options = GenerationOptions(
            agent_id='test',
            legal_basis_text='1）《中华人民共和国安全生产法》（2021年修正）；',
            legal_basis_section='2.2')
        with TemporaryDirectory() as tmp:
            result = generate_stage(client, stage, options,
                                    output_dir=Path(tmp) / 'stages', prepared=prepared)
        self.assertIn('1）《中华人民共和国安全生产法》（2021年修正）；', result.text)
        self.assertNotIn('旧法', result.text)
        self.assertIsNone(result.saved_with_issues)


if __name__ == '__main__':
    unittest.main()
