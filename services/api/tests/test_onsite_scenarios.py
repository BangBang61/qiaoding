"""Stage-13 scenario evidence must reach the bounded generation view."""
import unittest

from app.generation.materials import bounded_generation_view
from app.generation.onsite_scenarios import build_view_evidence, judge_onsite_scenarios


def _evidence(evidence_id, quote):
    return {
        'evidence_id': evidence_id,
        'document_id': 'doc',
        'filename': '资料.pdf',
        'parser_version': 'pdf-1.1',
        'section_path': [],
        'block_id': 'block-' + evidence_id,
        'start': 0,
        'end': len(quote),
        'quote': quote,
    }


def _attribute(attribute_id, entity_id, path, value, evidence_id, status='needs_review'):
    ev = _evidence(evidence_id, value)
    return {
        'attribute_id': attribute_id,
        'entity_id': entity_id,
        'field_path': path,
        'field': {
            'value': value,
            'unit': None,
            'status': status,
            'evidence': [ev],
            'candidates': [{
                'fact_id': attribute_id,
                'field_path': path,
                'value': value,
                'raw': value,
                'unit': None,
                'status': status,
                'evidence': [ev],
                'issues': [],
            }],
            'issues': [],
        },
        'evidence_ids': [evidence_id],
    }


def _pack():
    attributes = [
        _attribute('w1', 'we1', 'wastes.name', '废机油', 'e1'),
        _attribute('w2', 'we1', 'wastes.code', 'HW08 900-214-08', 'e2'),
        _attribute('w3', 'we1', 'wastes.quantity', '0.3', 'e3'),
        _attribute('w4', 'we1', 'wastes.source', '设备定期检修', 'e4'),
        _attribute('w5', 'we1', 'wastes.disposal', '专用危废暂存区暂存，委托资质单位处置', 'e5'),
        _attribute('f1', 'fe1', 'environmental_facilities.name', '8m²专用危险废物暂存间', 'e6'),
        _attribute('f2', 'fe1', 'environmental_facilities.description',
                   '改建8m²专用危险废物暂存间，设防渗托盘和环形收集沟槽', 'e7'),
        _attribute('f3', 'fe1', 'environmental_facilities.location', '厂区东侧', 'e8'),
    ]
    return {
        'task_id': 'task-onsite-test',
        'enterprise_name': '测试企业',
        'report_as_of': None,
        'scope_note': '',
        'source_materials': [],
        'review_required_facts': attributes,
        'approved_facts': [],
        'review_required_relations': [],
        'entities': [],
        'evidence': [a['field']['evidence'][0] for a in attributes],
        'calculations': {},
        'missing_fields': [],
        'issues': [],
    }


class Stage13ScenarioEvidenceTests(unittest.TestCase):
    def test_bounded_view_keeps_waste_and_facility_facts(self):
        # Stage 13's own requirements are legal/plan text; the scenario judge
        # still needs wastes/facilities or it returns an empty stub.
        view, _ = bounded_generation_view(
            _pack(), {}, [], [], 40000, stage=13, source_budget=5000)
        paths = {item['field_path'] for item in build_view_evidence(view)['evidence']}
        self.assertIn('wastes.name', paths)
        self.assertIn('environmental_facilities.name', paths)

    def test_rule_fallback_finds_a_scenario(self):
        view, _ = bounded_generation_view(
            _pack(), {}, [], [], 40000, stage=13, source_budget=5000)
        result = judge_onsite_scenarios(view, model=None)
        self.assertTrue(result['scenarios'], result)
        self.assertTrue(any('危险废物' in str(s.get('scenario_name'))
                            or '危险废物' in str(s.get('event_type'))
                            for s in result['scenarios']))


if __name__ == '__main__':
    unittest.main()
