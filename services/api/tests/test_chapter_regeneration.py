"""单章重写：提示词注入、请求校验、成功替换与失败保留原章节。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.generation.contracts import ChapterRegenerationRequest
from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.regenerate import ChapterRegenerationError, _excerpt, regenerate_run_chapter
from app.generation.stages import get_stage
from app.generation.weknora_client import WeKnoraError
from app.main import create_app

RUN_ID = '11111111-1111-1111-1111-111111111111'


class PromptInjectionTests(unittest.TestCase):
    def test_revision_sections_are_included(self):
        options = GenerationOptions(
            agent_id='agent',
            revision_instruction='保留组织架构，细化各岗位职责，减少重复描述',
            revision_excerpt='〔章标题〕4 组织指挥体系及职责\n原章节正文')
        query = build_query(get_stage(4), '【阶段需求】职责分工', options)
        self.assertIn('【本章修改要求】', query)
        self.assertIn('保留组织架构，细化各岗位职责，减少重复描述', query)
        self.assertIn('【本章原文】', query)
        self.assertIn('原章节正文', query)

    def test_plain_generation_has_no_revision_sections(self):
        query = build_query(get_stage(4), '【阶段需求】职责分工',
                            GenerationOptions(agent_id='agent'))
        self.assertNotIn('【本章修改要求】', query)
        self.assertNotIn('【本章原文】', query)


class ExcerptTests(unittest.TestCase):
    def test_reference_list_and_old_kb_ids_are_removed(self):
        text = ('正文引用〔KB01-01〕与[KB02-02]。\n\n'
                '参考来源（本章实际引用）〔节标题〕\n[KB01-01] 来源；文档：d；片段：f\n')
        self.assertEqual(_excerpt(text), '正文引用与。')


class RequestValidationTests(unittest.TestCase):
    def test_instruction_is_required_and_trimmed(self):
        self.assertEqual(ChapterRegenerationRequest(instruction='  保留架构  ').instruction,
                         '保留架构')
        with self.assertRaises(ValidationError):
            ChapterRegenerationRequest(instruction='   ')
        with self.assertRaises(ValidationError):
            ChapterRegenerationRequest(instruction='要' * 2001)


class _Result:
    def __init__(self, path, text, *, saved_with_issues=None):
        self.path = Path(path)
        self.text = text
        self.references = [{'citation_id': 'KB01-01', 'knowledge_title': '示例来源',
                            'id': 'fragment-1'}]
        self.session_id = 'session-2'
        self.retrieval = {'status': 'ok'}
        self.onsite_path = None
        self.saved_with_issues = saved_with_issues


class RegenerateRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'data' / 'plans' / RUN_ID
        (self.root / 'stages').mkdir(parents=True)
        self.settings = Settings(data_dir=Path(self.temp.name) / 'data',
                                 weknora_base_url='http://127.0.0.1:8080/api/v1',
                                 weknora_api_key='key', weknora_agent_id='agent')
        self.chapter1 = '〔章标题〕1 总则\n第一章原文。\n'
        self.chapter2 = '〔章标题〕2 基本情况\n第二章原文。\n'
        (self.root / 'stages' / '阶段01_第一章 总则_v1.md').write_text(self.chapter1, encoding='utf-8')
        (self.root / 'stages' / '阶段02_第二章 基本情况_v1.md').write_text(self.chapter2, encoding='utf-8')
        self.request = {'title': '某某有限公司突发环境事件应急预案', 'facts': '企业事实',
                        'generation_mode': 'legacy', 'stages': [1, 2], 'directions': []}
        (self.root / 'request.json').write_text(json.dumps(self.request, ensure_ascii=False),
                                                encoding='utf-8')
        self.manifest = {
            'run_id': RUN_ID, 'title': self.request['title'], 'generation_mode': 'legacy',
            'status': 'draft', 'cover': {'company_name': '某某有限公司'},
            'stages': [
                {'number': 1, 'direction': '', 'name': '第一章 总则', 'status': 'draft',
                 'file': '阶段01_第一章 总则_v1.md'},
                {'number': 2, 'direction': '', 'name': '第二章 基本情况', 'status': 'draft',
                 'file': '阶段02_第二章 基本情况_v1.md'},
            ],
            'quality_report_url': f'/plans/{RUN_ID}/quality-report',
        }
        (self.root / 'manifest.json').write_text(
            json.dumps(self.manifest, ensure_ascii=False), encoding='utf-8')
        (self.root / 'plan.md').write_text(self.chapter1 + self.chapter2, encoding='utf-8')

    def tearDown(self):
        self.temp.cleanup()

    def _manifest(self):
        return json.loads((self.root / 'manifest.json').read_text(encoding='utf-8'))

    def _fake_generate(self, text, *, saved_with_issues=None):
        def fake(client, stage, options, *, output_dir, version=None, variables=None,
                 prepared=None):
            path = Path(output_dir) / '阶段02_第二章 基本情况_v2.md'
            path.write_text(text, encoding='utf-8')
            return _Result(path, text, saved_with_issues=saved_with_issues)
        return fake

    def test_success_replaces_only_the_target_chapter(self):
        new_text = '〔章标题〕2 基本情况\n第二章已按修改要求重写。\n'
        captured = {}

        def fake(client, stage, options, **kwargs):
            captured['instruction'] = options.revision_instruction
            captured['excerpt'] = options.revision_excerpt
            path = Path(kwargs['output_dir']) / '阶段02_第二章 基本情况_v2.md'
            path.write_text(new_text, encoding='utf-8')
            return _Result(path, new_text)

        with patch('app.generation.regenerate.generate_stage', side_effect=fake):
            response = regenerate_run_chapter(
                self.settings, UUID(RUN_ID), 2,
                '保留组织架构，细化各岗位职责', root=self.root, manifest=self.manifest)

        self.assertEqual(response['status'], 'draft')
        self.assertEqual(response['chapter']['content'], new_text.strip())
        self.assertEqual(captured['instruction'], '保留组织架构，细化各岗位职责')
        self.assertIn('第二章原文', captured['excerpt'])
        plan = (self.root / 'plan.md').read_text(encoding='utf-8')
        self.assertIn('第一章原文', plan)
        self.assertIn('第二章已按修改要求重写', plan)
        self.assertNotIn('第二章原文', plan)
        manifest = self._manifest()
        self.assertEqual(manifest['stages'][1]['file'], '阶段02_第二章 基本情况_v2.md')
        self.assertEqual(manifest['stages'][1]['status'], 'draft')
        self.assertEqual(manifest['stages'][0]['file'], '阶段01_第一章 总则_v1.md')
        report = json.loads((self.root / 'quality-report.json').read_text(encoding='utf-8'))
        self.assertIn('第二章已按修改要求重写', report['normalized_text'])

    def test_generation_error_keeps_original_chapter_and_plan(self):
        before_plan = (self.root / 'plan.md').read_text(encoding='utf-8')
        before_manifest = (self.root / 'manifest.json').read_text(encoding='utf-8')

        def fake(*args, **kwargs):
            raise WeKnoraError('连接超时')

        with patch('app.generation.regenerate.generate_stage', side_effect=fake):
            with self.assertRaises(ChapterRegenerationError) as raised:
                regenerate_run_chapter(self.settings, UUID(RUN_ID), 2,
                                       '重写本章', root=self.root, manifest=self.manifest)

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn('连接超时', str(raised.exception))
        self.assertEqual((self.root / 'plan.md').read_text(encoding='utf-8'), before_plan)
        self.assertEqual((self.root / 'manifest.json').read_text(encoding='utf-8'),
                         before_manifest)

    def test_validation_salvage_is_rejected_and_discarded(self):
        before_plan = (self.root / 'plan.md').read_text(encoding='utf-8')

        with patch('app.generation.regenerate.generate_stage',
                   side_effect=self._fake_generate('未通过正文', saved_with_issues='引用校验未通过')):
            with self.assertRaises(ChapterRegenerationError) as raised:
                regenerate_run_chapter(self.settings, UUID(RUN_ID), 2,
                                       '重写本章', root=self.root, manifest=self.manifest)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn('引用校验未通过', str(raised.exception))
        self.assertFalse((self.root / 'stages' / '阶段02_第二章 基本情况_v2.md').exists())
        self.assertEqual((self.root / 'plan.md').read_text(encoding='utf-8'), before_plan)


class RegenerationRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp.name) / 'data'
        self.run_root = data_dir / 'plans' / RUN_ID
        (self.run_root / 'stages').mkdir(parents=True)
        self.settings = Settings(data_dir=data_dir,
                                 weknora_base_url='http://127.0.0.1:8080/api/v1',
                                 weknora_api_key='key', weknora_agent_id='agent')
        (self.run_root / 'request.json').write_text(json.dumps(
            {'title': '预案', 'facts': '事实', 'generation_mode': 'legacy',
             'stages': [1], 'directions': []}, ensure_ascii=False), encoding='utf-8')
        (self.run_root / 'manifest.json').write_text(json.dumps({
            'run_id': RUN_ID, 'title': '预案', 'status': 'draft',
            'stages': [{'number': 1, 'direction': '', 'name': '第一章 总则',
                        'status': 'draft', 'file': '阶段01_第一章 总则_v1.md'}],
        }, ensure_ascii=False), encoding='utf-8')
        (self.run_root / 'stages' / '阶段01_第一章 总则_v1.md').write_text(
            '〔章标题〕1 总则\n原文。\n', encoding='utf-8')
        self.client = TestClient(create_app(self.settings))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_blank_instruction_is_rejected(self):
        response = self.client.post(f'/plans/{RUN_ID}/chapters/1/regenerate',
                                    json={'instruction': '   '})
        self.assertEqual(response.status_code, 422)

    def test_unknown_run_is_404(self):
        response = self.client.post('/plans/22222222-2222-2222-2222-222222222222'
                                    '/chapters/1/regenerate', json={'instruction': '重写'})
        self.assertEqual(response.status_code, 404)

    def test_out_of_range_chapter_is_404(self):
        response = self.client.post(f'/plans/{RUN_ID}/chapters/2/regenerate',
                                    json={'instruction': '重写'})
        self.assertEqual(response.status_code, 404)
        self.assertIn('章节序号无效', response.json()['detail'])

    def test_markdown_route_keeps_evidence_ids_for_review(self):
        """网页隐藏 EF 标记，但后台 plan.md 仍保留证据编号供核查。"""
        evidence_id = '0123456789abcdef0123456789abcdef'
        (self.run_root / 'plan.md').write_text(
            f'〔章标题〕1 总则\n原文[EF-{evidence_id}]。\n', encoding='utf-8')
        response = self.client.get(f'/plans/{RUN_ID}/markdown')
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'[EF-{evidence_id}]', response.text)


if __name__ == '__main__':
    unittest.main()
