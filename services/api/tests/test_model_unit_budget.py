"""Fact-model unit budget: auto sizing, integer water-filling and a configurable ceiling.

Regression for the 11-23/11-25 runs where a 346-unit batch was clipped to a 200
default: the first documents consumed the budget, later attachments (business
licence, approval letters) sent zero units, and 1986 source blocks were limited
without any visible notice. The budget is now sized to the material volume (up to
a configurable ceiling) and shared by integer water-filling, so small documents
are covered first and the large report gets the rest.
"""
import unittest
from types import SimpleNamespace
from unittest import mock

from app.enterprise_facts import model as model_module
from app.enterprise_facts.model import extract_model
from app.enterprise_facts.pipeline import allocate_unit_quotas, effective_unit_budget
from app.enterprise_facts.upload import DEFAULT_FACT_UNITS, _bounded_fact_units
from fastapi import HTTPException


class EffectiveBudgetTest(unittest.TestCase):
    def test_auto_scale_covers_every_unit(self):
        # 346 units with a 200 request and a 1000 ceiling: process all 346.
        self.assertEqual(effective_unit_budget(200, 1000, 346), 346)

    def test_auto_scale_respects_ceiling(self):
        self.assertEqual(effective_unit_budget(200, 300, 346), 300)

    def test_auto_scale_never_lowers_an_explicit_request(self):
        self.assertEqual(effective_unit_budget(200, 1000, 165), 200)

    def test_auto_scale_without_requested_value(self):
        self.assertEqual(effective_unit_budget(None, 1000, 346), 346)

    def test_auto_scale_disabled_uses_requested_value(self):
        self.assertEqual(effective_unit_budget(200, 1000, 346, auto_scale=False), 200)

    def test_auto_scale_disabled_without_limits_is_uncapped(self):
        self.assertIsNone(effective_unit_budget(None, None, 346, auto_scale=False))


class AllocateUnitQuotasTest(unittest.TestCase):
    def test_uncapped_budget_returns_unit_counts(self):
        self.assertEqual(allocate_unit_quotas([3, 0, 7], None), [3, 0, 7])

    def test_small_documents_are_covered_in_full(self):
        # 100 + 1 + 1 + 1 + 1 = 104 <= 200: every unit can be sent.
        self.assertEqual(allocate_unit_quotas([100, 1, 1, 1, 1], 200),
                         [100, 1, 1, 1, 1])

    def test_remaining_budget_is_split_across_large_documents(self):
        # Four one-unit documents are covered first; the 300-unit document gets
        # the rest instead of being starved by the equal-per-document split.
        self.assertEqual(allocate_unit_quotas([300, 1, 1, 1, 1], 200),
                         [196, 1, 1, 1, 1])

    def test_budget_is_used_exactly_with_integer_remainder(self):
        quotas = allocate_unit_quotas([100, 100, 100], 100)
        self.assertEqual(quotas, [34, 33, 33])
        self.assertEqual(sum(quotas), 100)

    def test_quotas_never_exceed_document_unit_count(self):
        quotas = allocate_unit_quotas([2, 50, 80], 40)
        self.assertEqual(quotas, [2, 19, 19])
        self.assertTrue(all(q <= c for q, c in zip(quotas, [2, 50, 80])))

    def test_zero_unit_documents_get_nothing_and_keep_all_budget(self):
        self.assertEqual(allocate_unit_quotas([0, 0, 5], 2), [0, 0, 2])

    def test_zero_budget_allocates_nothing(self):
        self.assertEqual(allocate_unit_quotas([5, 5], 0), [0, 0])

    def test_tiny_budget_stays_a_hard_cap(self):
        # The old max(1, ...) rule forced one unit per document and exceeded the
        # ceiling; the integer water-filling must never do that.
        quotas = allocate_unit_quotas([10] * 10, 3)
        self.assertEqual(sum(quotas), 3)
        self.assertTrue(all(q <= 1 for q in quotas))

    def test_one_unit_can_go_to_a_small_document(self):
        self.assertEqual(allocate_unit_quotas([100, 1], 1), [0, 1])

    def test_allocation_fills_the_budget_when_demand_exceeds_it(self):
        # 200 units across five documents: every unit of the budget is used and
        # the 279-unit report gets the largest share.
        quotas = allocate_unit_quotas([57, 6, 279, 3, 1], 200)
        self.assertEqual(sum(quotas), 200)
        self.assertEqual(quotas, [57, 6, 133, 3, 1])
        self.assertEqual(quotas[2], max(quotas))

    def test_every_document_with_material_gets_one_unit(self):
        quotas = allocate_unit_quotas([100, 1, 1, 1, 1], 5)
        self.assertEqual(len(quotas), 5)
        self.assertTrue(all(quota >= 1 for quota in quotas))
        self.assertLessEqual(sum(quotas), 5)

    def test_every_allocation_respects_the_budget(self):
        cases = [([10] * 10, 3), ([100, 1, 1, 1, 1], 200), ([300, 1, 1, 1, 1], 200),
                 ([0, 0, 5], 2), ([2, 50, 80], 40), ([1, 1, 1], 1)]
        for counts, budget in cases:
            quotas = allocate_unit_quotas(counts, budget)
            self.assertLessEqual(sum(quotas), budget)
            self.assertTrue(all(0 <= q <= c for q, c in zip(quotas, counts)))


class FactUnitCeilingTest(unittest.TestCase):
    def test_omitted_value_uses_default(self):
        settings = SimpleNamespace(extract_max_fact_units=1000)
        self.assertEqual(_bounded_fact_units(None, settings), DEFAULT_FACT_UNITS)

    def test_omitted_value_respects_lower_ceiling(self):
        settings = SimpleNamespace(extract_max_fact_units=100)
        self.assertEqual(_bounded_fact_units(None, settings), 100)

    def test_explicit_value_within_ceiling_is_kept(self):
        settings = SimpleNamespace(extract_max_fact_units=1000)
        self.assertEqual(_bounded_fact_units(400, settings), 400)

    def test_exceeding_ceiling_fails_loudly(self):
        settings = SimpleNamespace(extract_max_fact_units=1000)
        with self.assertRaises(HTTPException) as ctx:
            _bounded_fact_units(1200, settings)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail['code'], 'max_fact_units_exceeded')

    def test_ceiling_is_configurable(self):
        settings = SimpleNamespace(extract_max_fact_units=600)
        self.assertEqual(_bounded_fact_units(400, settings), 400)


class ZeroQuotaTest(unittest.TestCase):
    """A document with a zero quota must not touch the model at all."""

    def test_zero_quota_never_binds_or_calls_the_model(self):
        report = SimpleNamespace(
            document_id='doc-1',
            blocks=[SimpleNamespace(block_id='b1'), SimpleNamespace(block_id='b2')],
        )
        unit = SimpleNamespace(spans={'b1'}, rows={'b2'})

        class Bomb:
            def bind(self, **kwargs):
                raise AssertionError('model.bind must not run with a zero quota')

        with mock.patch.object(model_module, 'eligible', lambda *a, **k: True), \
                mock.patch.object(model_module, 'make_model_units', lambda report: ([unit], set())):
            result = extract_model(report, SimpleNamespace(), SimpleNamespace(),
                                   Bomb(), max_units=0)

        self.assertEqual(result.candidates, [])
        self.assertEqual(result.issues, [])
        self.assertEqual({row.model_status for row in result.coverage}, {'limited'})


if __name__ == '__main__':
    unittest.main()
