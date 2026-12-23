"""Stage-13 validation must look at the same text the public document shows.

Regression for run b3e49f56: both attempts failed with
``unsupported_definite_quantity:req-aa6dd9ee...`` because the internal review
note "编制2个现场处置方案" was validated as body text. Review notes never reach
the public document, so they must not take part in the body checks either.
"""
import unittest

from app.generation.demand_checks import Usage
from app.generation.onsite_content import to_public_markdown, to_validation_markdown
from app.generation.onsite_contract import (
    OnsiteCard,
    OnsiteCharacteristics,
    OnsiteResponse,
    OnsiteStep,
)

NOTE = '本阶段仅按场景判定清单编制2个现场处置方案，均围绕废机油泄漏及火灾场景。'


def _response() -> OnsiteResponse:
    card = OnsiteCard(
        scenario_id='onsite-001',
        title='废机油泄漏现场处置方案',
        layout='steps',
        source_fact_ids=['fact-1'],
        characteristics=OnsiteCharacteristics(
            event_type='泄漏', location='危废暂存间', signs='油迹', season='全年',
            secondary_impacts='土壤污染'),
        response_procedure='发现后立即报告并围堵。',
        response_levels=['岗位级'],
        steps=[OnsiteStep(action='报警', measure='立即报告值班负责人', responsible='发现人员')],
        precautions=['禁止明火'],
        first_aid=['皮肤接触用清水冲洗'],
        firefighting=['使用干粉灭火器'],
        communication=['联系方式见第8章'],
    )
    return OnsiteResponse(
        schema_version='onsite-response-v1',
        cards=[card],
        review_notes=[NOTE],
        usage=[Usage(requirement_id='req-test', disposition='used',
                     used_fact_ids=['fact-1'])],
    )


class ValidationProjectionTest(unittest.TestCase):
    def test_review_notes_excluded_from_validation_projection(self):
        text = to_validation_markdown(_response(), include_review_notes=False)
        self.assertNotIn('审核说明', text)
        self.assertNotIn('2个现场处置方案', text)
        # The machine block must survive: requirements are validated against it.
        self.assertIn('```demand-usage', text)

    def test_review_notes_still_available_for_internal_audit(self):
        text = to_validation_markdown(_response())
        self.assertIn('审核说明〔节标题〕', text)
        self.assertIn(NOTE, text)

    def test_formal_projection_and_validation_agree_on_body(self):
        # Bounds comments belong to the Word layout, not to the text being checked.
        public = to_public_markdown(_response(), include_bounds=False)
        validation = to_validation_markdown(_response(), include_review_notes=False)
        body = validation.split('\n\n```demand-usage')[0]
        self.assertEqual(body, public)


if __name__ == '__main__':
    unittest.main()
