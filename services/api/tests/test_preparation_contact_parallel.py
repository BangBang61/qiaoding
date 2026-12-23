"""联络表联网发现应与准备阶段的其他补提取任务并行。"""
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.generation import preparation
from app.generation.contracts import PlanRequest


class ContactDiscoveryParallelTests(unittest.TestCase):
    def test_discovery_runs_while_supplement_demands_runs(self):
        task_id = str(uuid4())
        pack = {
            'task_id': task_id, 'enterprise_id': 'enterprise', 'enterprise_name': '测试企业',
            'approved_facts': [], 'review_required_facts': [], 'entities': [],
            'evidence': [], 'calculations': {'entries': []},
            'coverage_summary': {'reliable_for_absence': True},
        }
        sources = {
            'task_id': task_id, 'target': {'enterprise_id': 'enterprise'},
            'coverage': {'status': 'available', 'issues': []},
            'documents': [], 'version': 'test',
        }
        request = PlanRequest(
            title='测试企业风险评估', document_type='risk_assessment', facts_task_id=task_id,
            stages=[3], supplement_facts=True, supplement_external_contacts=True,
            supplement_external_receptors=False, supplement_historical_cases=False)
        started = threading.Event()
        observed = {}

        def fake_discovery(requirements, pack_arg, *, output_dir, cache_dir=None):
            started.set()
            time.sleep(0.3)
            return {'facts': [], 'evidence': [], 'rejected': [], 'calls': [],
                    'status': 'empty', 'units': [], 'location': None, 'can_finalize': False}

        def fake_supplement_demands(*args, **kwargs):
            observed['parallel'] = started.wait(timeout=1.0)
            return {'facts': [], 'evidence': [], 'rejected': [], 'calls': [], 'coverage': {}}

        def fake_external_lookup(requirements, matches, pack_arg, **kwargs):
            return {'facts': [], 'evidence': [], 'rejected': [], 'calls': [],
                    'status': 'not_needed', 'units': [], 'can_finalize': False}

        def fake_view(*args, **kwargs):
            return ({
                'review_required_facts': [], 'shared_facts': [], 'overlay_facts': [],
                'evidence': [], 'presence_index': {}, 'inventories': {}, 'selection_manifest': {},
            }, [], None)

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'run'
            root.mkdir()
            settings = SimpleNamespace(
                data_dir=Path(tmp), fact_shared_char_budget=40000,
                fact_detail_char_budget=40000, reuse_enabled=False,
                knowledge_base_groups_for_stage=lambda _stage: ([], []),
                knowledge_base_ids_for_stage=lambda _stage: [])
            with patch.object(preparation, 'retrieve',
                              return_value={'status': 'ok', 'query': '', 'hits': []}), \
                 patch.object(preparation, 'supplement_demands', side_effect=fake_supplement_demands), \
                 patch.object(preparation, '_stage_budget_view', side_effect=fake_view), \
                 patch('app.generation.external_contacts.discover_external_contacts',
                       side_effect=fake_discovery), \
                 patch('app.generation.external_contacts.supplement_external_contacts',
                       side_effect=fake_external_lookup):
                preparation.prepare_plan(
                    request, pack=pack, source_catalog=sources, client=object(),
                    model=object(), settings=settings, root=root)
        self.assertTrue(observed.get('parallel'),
                        'discover_external_contacts 未与 supplement_demands 并行启动')


if __name__ == '__main__':
    unittest.main()
