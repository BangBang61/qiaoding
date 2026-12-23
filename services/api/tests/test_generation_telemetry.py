"""生成监视与用量统计：WeKnora usage 解析、stage-times.jsonl、usage-summary.json。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from app.config import Settings
from app.document_types import DOCUMENT_TYPES, DocumentTypeSpec, Stage
from app.generation.contracts import PlanRequest
from app.generation.shared_artifacts import DocumentArtifacts
from app.generation.telemetry import (
    STAGE_TIMES_FILENAME, USAGE_SUMMARY_FILENAME,
    append_event, build_usage_summary, merge_token_usages, read_events,
)
from app.generation.weknora_client import WeKnoraClient


class FakeStream:
    def __init__(self, lines):
        self.lines = lines

    def __iter__(self):
        return iter([line.encode('utf-8') for line in self.lines])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WeKnoraUsageTests(unittest.TestCase):
    def _complete_event(self):
        return json.dumps({
            'response_type': 'complete', 'content': '', 'done': True,
            'usage': {'prompt_tokens': 1200, 'completion_tokens': 300, 'total_tokens': 1500,
                      'cached_tokens': 100, 'cache_reported': True,
                      'output_tokens': 999},
            'data': {'total_duration_ms': 8450, 'model_id': 'deepseek-chat'},
        })

    def test_agent_chat_captures_complete_usage_duration_and_model(self):
        client = WeKnoraClient('http://localhost:8080/api/v1', 'key')
        stream = FakeStream([
            'data: {"response_type":"answer","content":"正文"}\n',
            '\n',
            'data: ' + self._complete_event() + '\n',
            '\n',
        ])
        with mock.patch.object(client._opener, 'open', return_value=stream):
            result = client.agent_chat('session-1', 'query', 'agent-1')
        self.assertEqual(result.answer, '正文')
        self.assertEqual(result.usage['prompt_tokens'], 1200)
        self.assertEqual(result.usage['completion_tokens'], 300)
        self.assertEqual(result.usage['total_tokens'], 1500)
        self.assertEqual(result.usage['cached_tokens'], 100)
        self.assertNotIn('output_tokens', result.usage)
        self.assertEqual(result.duration_ms, 8450)
        self.assertEqual(result.model_id, 'deepseek-chat')

    def test_agent_chat_reads_usage_from_data_for_older_events(self):
        client = WeKnoraClient('http://localhost:8080/api/v1', 'key')
        event = json.dumps({
            'response_type': 'complete',
            'data': {'usage': {'prompt_tokens': 10, 'completion_tokens': 5,
                               'total_tokens': 15}},
        })
        stream = FakeStream([
            'data: {"response_type":"answer","content":"ok"}\n', '\n',
            'data: ' + event + '\n', '\n',
        ])
        with mock.patch.object(client._opener, 'open', return_value=stream):
            result = client.agent_chat('session-1', 'query', 'agent-1')
        self.assertEqual(result.usage['total_tokens'], 15)
        self.assertIsInstance(result.duration_ms, float)


class TelemetrySummaryTests(unittest.TestCase):
    def test_merge_token_usages_sums_and_fills_total(self):
        merged = merge_token_usages([
            {'prompt_tokens': 100, 'completion_tokens': 20},
            {'prompt_tokens': 50, 'completion_tokens': 10, 'total_tokens': 60},
            None,
        ])
        self.assertEqual(merged, {'prompt_tokens': 150, 'completion_tokens': 30,
                                  'total_tokens': 60})

    def test_build_usage_summary_combines_stage_and_model_calls(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_event(root, {'event': 'stage_start', 'stage': 1, 'direction': '',
                                'name': '第一章', 'started_at': 't0'})
            append_event(root, {
                'event': 'stage_finish', 'stage': 1, 'direction': '', 'name': '第一章',
                'status': 'draft', 'duration_s': 12.5, 'usage_calls': 2,
                'model_id': 'deepseek-chat', 'agent_duration_ms': 11000,
                'usage': {'prompt_tokens': 1000, 'completion_tokens': 500,
                          'total_tokens': 1500},
            })
            append_event(root, {
                'event': 'stage_finish', 'stage': 2, 'direction': '', 'name': '第二章',
                'status': 'draft', 'duration_s': 5.0, 'usage_calls': 1, 'usage': None,
            })
            (root / 'model-calls.jsonl').write_text('\n'.join([
                json.dumps({'purpose': 'dynamic_demands',
                            'usage': {'input_tokens': 200, 'output_tokens': 50,
                                      'total_tokens': 250},
                            'elapsed_seconds': 1.5}),
                json.dumps({'purpose': 'supplement', 'usage': 'unavailable',
                            'elapsed_seconds': 0.5}),
            ]) + '\n', encoding='utf-8')
            summary = build_usage_summary(root, 'run-1', 'emergency_plan', title='报告')
        weknora = summary['weknora']
        self.assertEqual(weknora['calls'], 3)
        self.assertEqual(weknora['prompt_tokens'], 1000)
        self.assertEqual(weknora['completion_tokens'], 500)
        self.assertEqual(weknora['total_tokens'], 1500)
        self.assertEqual(weknora['usage_unavailable_stages'], 1)
        self.assertEqual(len(weknora['stages']), 2)
        other = summary['other_model_calls']
        self.assertEqual(other['calls'], 2)
        self.assertEqual(other['usage_reported_calls'], 1)
        self.assertEqual(other['total_tokens'], 250)
        self.assertEqual(summary['total'], {'prompt_tokens': 1200,
                                            'completion_tokens': 550,
                                            'total_tokens': 1750})
        self.assertIsNone(summary['cost'])

    def test_read_events_ignores_partial_or_corrupt_lines(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / STAGE_TIMES_FILENAME
            path.write_text('{"event":"run_start"}\nnot-json\n{"event":"stage_start"}\n',
                            encoding='utf-8')
            events = read_events(tmp)
        self.assertEqual([e['event'] for e in events], ['run_start', 'stage_start'])


class ServiceTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        directory = Path(self.tmp.name)
        (directory / '阶段01_演示_需求文档.md').write_text(
            '1.1 演示要求\n只写演示内容。', encoding='utf-8')
        (directory / 'catalog-v1.json').write_text(
            json.dumps({'version': 'demo-v1', 'stages': {'01': []}}), encoding='utf-8')
        DOCUMENT_TYPES['demo_report'] = DocumentTypeSpec(
            key='demo_report', label='演示报告',
            stages=(Stage(1, '第一章 演示', '阶段01_演示_需求文档.md', '演示',
                          document_type='demo_report'),),
            requirements_dir=directory, catalog_path=directory / 'catalog-v1.json',
            agent_field='weknora_agent_id', agent_env='WEKNORA_AGENT_ID',
            template_field='v8_template_docx', template_env='V8_TEMPLATE_DOCX',
            render_profile='v8', artifacts=DocumentArtifacts(),
            collections={1: frozenset({'company'})},
            source_topics={1: frozenset({'企业概况'})}, owner_stages=(1,),
        )

    def tearDown(self):
        DOCUMENT_TYPES.pop('demo_report', None)
        self.tmp.cleanup()

    def test_generation_writes_stage_times_and_usage_summary(self):
        from app.generation.service import PlanWriter
        task_id = str(uuid4())
        pack = {'task_id': task_id, 'enterprise_id': 'enterprise',
                'enterprise_name': '测试企业', 'review_required_facts': [],
                'entities': [], 'evidence': [], 'calculations': {'entries': []},
                'coverage_summary': {'reliable_for_absence': True}}
        sources = {'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
                   'coverage': {'status': 'available', 'issues': []},
                   'documents': [], 'version': 'test'}

        def write_stage(client, stage, options, *, output_dir, prepared, **kwargs):
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f'阶段{stage.number:02d}_{stage.name}_v1.md'
            text = f'〔章标题〕{stage.number} {stage.name.split(" ", 1)[1]}\n演示内容〔正文〕'
            path.write_text(text, encoding='utf-8')
            return SimpleNamespace(
                path=path, text=text, references=[], session_id='test', retrieval={},
                onsite_path=None,
                usage={'prompt_tokens': 800, 'completion_tokens': 200, 'total_tokens': 1000},
                usage_calls=1, model_id='deepseek-chat', agent_duration_ms=4200.0)

        with TemporaryDirectory() as data_tmp:
            settings = Settings(data_dir=Path(data_tmp), weknora_api_key='offline',
                                weknora_agent_id='offline')
            with mock.patch('app.generation.service.KnowledgeRepository.writing_pack',
                            return_value=pack), \
                 mock.patch('app.enterprise_facts.source_catalog.load_source_catalog',
                            return_value=sources), \
                 mock.patch('app.generation.preparation.retrieve',
                            return_value={'status': 'ok', 'hits': []}), \
                 mock.patch('app.generation.service.generate_stage',
                            side_effect=write_stage), \
                 mock.patch('app.generation.service.generate_run_figures',
                            return_value={'figures': []}), \
                 mock.patch('app.generation.service.attach_task_sources',
                            side_effect=lambda text, figures, **kw: figures):
                result = PlanWriter(settings, extraction_model_factory=lambda: None).generate(
                    PlanRequest(title='演示报告', facts_task_id=task_id,
                                document_type='demo_report',
                                supplement_facts=False,
                                supplement_external_contacts=False,
                                supplement_external_receptors=False))
            root = Path(data_tmp) / 'plans' / result['run_id']
            events = read_events(root)
            kinds = [event['event'] for event in events]
            self.assertIn('run_start', kinds)
            self.assertIn('stage_start', kinds)
            self.assertIn('stage_finish', kinds)
            self.assertIn('run_end', kinds)
            finish = next(e for e in events if e.get('event') == 'stage_finish')
            self.assertEqual(finish['stage'], 1)
            self.assertEqual(finish['status'], 'draft')
            self.assertEqual(finish['usage']['total_tokens'], 1000)
            self.assertIsInstance(finish['duration_s'], float)
            summary = json.loads((root / USAGE_SUMMARY_FILENAME).read_text(encoding='utf-8'))
            self.assertEqual(summary['weknora']['total_tokens'], 1000)
            self.assertEqual(summary['total']['total_tokens'], 1000)
            manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['stage_times'], STAGE_TIMES_FILENAME)
            self.assertEqual(manifest['usage_summary'], USAGE_SUMMARY_FILENAME)
            self.assertEqual(manifest['usage_totals']['total_tokens'], 1000)
            self.assertIn('duration_s', manifest['stages'][0])
            self.assertEqual(manifest['stages'][0]['usage']['total_tokens'], 1000)


if __name__ == '__main__':
    unittest.main()
