"""A chapter's context-budget failure must stay local to that chapter.

Regression for the risk run where one oversized minimum view raised from
``bounded_generation_view``, the identical retry raised again, and the whole
``prepare_plan`` aborted, marking every chapter blocked.
"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.config import Settings
from app.generation import preparation
from app.generation.contracts import PlanRequest
from app.generation.service import PlanWriter


class StageBudgetIsolationTest(unittest.TestCase):
    def _settings(self):
        return SimpleNamespace(fact_shared_char_budget=8000, fact_detail_char_budget=24000)

    def test_budget_error_is_returned_as_stage_local(self):
        with patch.object(preparation, 'generation_pack',
                          side_effect=ValueError(
                              'context_budget: minimum selection manifest exceeds total budget')):
            view, omitted, error = preparation._stage_budget_view(
                {}, 3, [], [], {}, self._settings(), {})
        self.assertIsNone(view)
        self.assertEqual(omitted, [])
        self.assertTrue(error.startswith('context_budget'))

    def test_unrelated_value_error_still_propagates(self):
        with patch.object(preparation, 'generation_pack',
                          side_effect=ValueError('broken input')):
            with self.assertRaises(ValueError):
                preparation._stage_budget_view({}, 3, [], [], {}, self._settings(), {})

    def test_blocked_chapter_does_not_stop_other_chapters(self):
        task_id = str(uuid4())
        pack = {'task_id': task_id, 'enterprise_id': 'enterprise', 'enterprise_name': '测试企业',
                'review_required_facts': [], 'entities': [], 'evidence': [],
                'calculations': {'entries': []},
                'coverage_summary': {'reliable_for_absence': True}}
        sources = {'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
                   'coverage': {'status': 'available', 'issues': []},
                   'documents': [], 'version': 'test'}
        attempted = []

        def write_stage(client, stage, options, *, output_dir, prepared, **kwargs):
            self.assertNotEqual(prepared['readiness'], 'blocked')
            attempted.append(stage.number)
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f'阶段{stage.number:02d}_{stage.name}_v1.md'
            text = f'〔章标题〕{stage.number} {stage.name}\n测试内容〔正文〕'
            path.write_text(text, encoding='utf-8')
            return SimpleNamespace(path=path, text=text, references=[], session_id='test',
                                   retrieval={}, onsite_path=None)

        original = preparation.generation_pack

        def fail_stage_three(pack_arg, stage, **kwargs):
            if stage == 3:
                raise ValueError('context_budget: minimum selection manifest exceeds total budget')
            return original(pack_arg, stage, **kwargs)

        with TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), weknora_api_key='offline',
                                weknora_agent_id='offline',
                                weknora_risk_assessment_agent_id='risk-agent')
            with patch('app.generation.service.KnowledgeRepository.writing_pack', return_value=pack), \
                 patch('app.enterprise_facts.source_catalog.load_source_catalog',
                       return_value=sources), \
                 patch('app.generation.preparation.retrieve',
                       return_value={'status': 'ok', 'hits': []}), \
                 patch('app.generation.preparation.generation_pack',
                       side_effect=fail_stage_three), \
                 patch('app.generation.service.generate_stage', side_effect=write_stage), \
                 patch('app.generation.service.generate_run_figures',
                       return_value={'figures': []}), \
                 patch('app.generation.service.attach_task_sources',
                       side_effect=lambda text, figures, **kw: figures):
                result = PlanWriter(settings, extraction_model_factory=lambda: None).generate(
                    PlanRequest(title='测试企业风险评估', document_type='risk_assessment',
                                facts_task_id=task_id, supplement_facts=False,
                                supplement_external_receptors=False))
            self.assertEqual(result['status'], 'partial')
            self.assertEqual(sorted(attempted), [1, 2, 4, 5, 6, 7])
            failed = [entry for entry in result['stages'] if entry['status'] == 'failed']
            self.assertEqual([entry['number'] for entry in failed], [3])
            self.assertTrue(failed[0]['error'].startswith('demand_preparation_blocked'))
            root = Path(tmp) / 'plans' / result['run_id']
            blocked = json.loads((root / 'preparation' / '03.json').read_text(encoding='utf-8'))
            self.assertEqual(blocked['readiness'], 'blocked')
            self.assertIn('context_budget_exceeded',
                          {issue['code'] for issue in blocked['issues']})
            for number in (1, 2, 4, 5, 6, 7):
                self.assertTrue((root / 'preparation' / f'{number:02d}.json').is_file())


if __name__ == '__main__':
    unittest.main()
