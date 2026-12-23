"""End-to-end budget flow through build_facts.

The 346-unit 燕子山 batch showed the failure mode: the first documents ate the
200-unit budget and the last two (approval letters, business licence) sent zero
units. This test drives build_facts with stubbed parsers to prove the budget is
sized to the batch, shared by integer water-filling, and reported per document.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.enterprise_facts import pipeline
from app.enterprise_facts.schemas import DocumentBinding, RuleResult, Subject, TaskConfig


class BuildFactsBudgetTest(unittest.TestCase):
    def _build(self, unit_counts, *, requested=200, ceiling=1000, auto=True):
        calls = []
        counts_by_id = {}
        counter = {'next': 0}
        with tempfile.TemporaryDirectory() as tmp:
            bindings = []
            for index in range(len(unit_counts)):
                path = Path(tmp) / f'doc{index}.pdf'
                path.write_text(f'document {index}', encoding='utf-8')
                bindings.append(DocumentBinding(path=str(path), document_role='target_material',
                                                subject_id='S1', material_as_of=None, version='v1'))
            task = TaskConfig(task_id='T1', target_subject_id='S1', report_as_of=None,
                              subjects=[Subject(subject_id='S1', name='测试企业')],
                              documents=bindings)

            def fake_parse(name, content, **_kwargs):
                index = counter['next']
                counter['next'] += 1
                document_id = hashlib.sha256(content).hexdigest()
                counts_by_id[document_id] = unit_counts[index]
                return SimpleNamespace(document_id=document_id, filename=name,
                                       parser_version='test', blocks=[], issues=[],
                                       model_dump=lambda **kw: {})

            def fake_units(report):
                return [object()] * counts_by_id[report.document_id], set()

            def fake_extract(report, binding, task, model, max_units=None, max_workers=1):
                calls.append(max_units)
                return RuleResult()

            with mock.patch.object(pipeline, 'parse_report', fake_parse), \
                    mock.patch.object(pipeline, 'collect_source_materials', lambda *a, **k: []), \
                    mock.patch.object(pipeline, 'extract_rules', lambda *a, **k: RuleResult()), \
                    mock.patch.object(pipeline, 'make_model_units', fake_units), \
                    mock.patch.object(pipeline, 'extract_model', fake_extract):
                facts, _ = pipeline.build_facts(
                    task, Path(tmp), model=object(),
                    max_model_units=requested, unit_ceiling=ceiling, auto_scale_units=auto)
        return facts, calls

    def test_auto_scale_processes_every_unit_when_under_ceiling(self):
        facts, calls = self._build([57, 6, 279], requested=200, ceiling=1000, auto=True)
        self.assertEqual(calls, [57, 6, 279])
        budget = facts.run['model_budget']
        self.assertEqual(budget['max_units'], 342)
        self.assertEqual(budget['requested_units'], 342)
        self.assertEqual(budget['limited_units'], 0)
        self.assertFalse(budget['exhausted'])

    def test_capped_batch_covers_small_documents_then_shares_by_demand(self):
        facts, calls = self._build([57, 6, 279], requested=200, ceiling=200, auto=True)
        self.assertEqual(sum(calls), 200)
        # Water-filling covers the two small attachments in full (57 + 6) and
        # gives the remaining 137 units to the 279-unit report.
        self.assertEqual(calls, [57, 6, 137])
        budget = facts.run['model_budget']
        self.assertEqual(budget['max_units'], 200)
        self.assertEqual(budget['limited_units'], 342 - 200)
        self.assertTrue(budget['exhausted'])

    def test_capped_batch_records_the_shortfall_visibly(self):
        facts, _ = self._build([57, 6, 279], requested=200, ceiling=200, auto=True)
        exceeded = [issue for issue in facts.issues
                    if issue.get('code') == 'model_unit_budget_exceeded']
        self.assertEqual(len(exceeded), 1)
        self.assertTrue(exceeded[0]['affects_completeness'])
        self.assertEqual(exceeded[0]['limited_units'], 142)

    def test_each_document_reports_its_own_quota(self):
        facts, calls = self._build([57, 6, 279], requested=200, ceiling=200, auto=True)
        quotas = [doc['model_quota_units'] for doc in facts.documents]
        requested = [doc['model_requested_units'] for doc in facts.documents]
        self.assertEqual(quotas, calls)
        self.assertEqual(sum(requested), 200)

    def test_disabling_auto_scale_keeps_the_requested_budget(self):
        facts, calls = self._build([57, 6, 279], requested=200, ceiling=1000, auto=False)
        self.assertEqual(sum(calls), 200)
        self.assertEqual(facts.run['model_budget']['max_units'], 200)


if __name__ == '__main__':
    unittest.main()
