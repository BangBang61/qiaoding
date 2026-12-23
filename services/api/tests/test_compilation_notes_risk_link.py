"""编制说明关联风险评估报告结论（risk_assessment_run_id）的回归。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.generation.contracts import PlanRequest
from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.profiles import get_profile
from app.generation.risk_report_link import (
    RISK_CONCLUSION_ARTIFACT, RiskAssessmentLinkError,
    load_linked_conclusion, load_risk_assessment_conclusion,
)
from app.generation.stages import get_stage


def _computed_view(grade='一般', expression='一般[一般-大气（Q0），一般-水（Q0）]'):
    return {
        'task_id': 't1',
        'calculations': {'entries': [{
            'id': 'calc-1', 'task_id': 't1', 'kind': 'enterprise_risk',
            'engine_hash': 'h', 'revision': 'v1',
            'result': {'status': 'computed',
                       'values': {'grade': grade, 'expression': expression}},
        }]},
    }


def _write_run(data_dir: Path, run_id: str, *, document_type='risk_assessment',
               title='示例企业突发环境事件风险评估报告', view=None):
    root = data_dir / 'plans' / run_id
    (root / 'preparation').mkdir(parents=True)
    (root / 'manifest.json').write_text(json.dumps({
        'run_id': run_id, 'document_type': document_type, 'title': title,
        'facts_task_id': 'task-1', 'cover': {'company_name': '示例企业'},
    }, ensure_ascii=False), encoding='utf-8')
    (root / 'preparation' / '07.json').write_text(json.dumps({
        'fact_view': {'text': json.dumps(view if view is not None else {'task_id': 't1'},
                                         ensure_ascii=False)},
    }, ensure_ascii=False), encoding='utf-8')
    return root


class RiskAssessmentLinkLoaderTests(unittest.TestCase):
    def test_extracts_computed_grade_from_risk_run(self):
        with TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            run_id = str(uuid4())
            _write_run(data_dir, run_id, view=_computed_view())
            linked = load_risk_assessment_conclusion(data_dir, run_id)
            self.assertEqual(linked['computed']['grade'], '一般')
            self.assertEqual(linked['computed']['expression'],
                             '一般[一般-大气（Q0），一般-水（Q0）]')
            self.assertEqual(linked['report_title'], '示例企业突发环境事件风险评估报告')
            self.assertEqual(linked['extracted_from'], 'preparation/07.json')
            self.assertEqual(linked['source_grades'], [])

    def test_missing_grade_keeps_media_only_conclusion(self):
        with TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            run_id = str(uuid4())
            _write_run(data_dir, run_id, view={'task_id': 't1', 'calculations': {'entries': []}})
            linked = load_risk_assessment_conclusion(data_dir, run_id)
            self.assertIsNone(linked['computed'])

    def test_rejects_missing_or_wrong_type_run(self):
        with TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            with self.assertRaises(RiskAssessmentLinkError):
                load_risk_assessment_conclusion(data_dir, str(uuid4()))
            plan_run = str(uuid4())
            _write_run(data_dir, plan_run, document_type='emergency_plan')
            with self.assertRaises(RiskAssessmentLinkError) as ctx:
                load_risk_assessment_conclusion(data_dir, plan_run)
            self.assertIn('不是风险评估报告', str(ctx.exception))

    def test_saved_artifact_takes_precedence_over_run_directory(self):
        with TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            run_id = str(uuid4())
            _write_run(data_dir, run_id, view=_computed_view('较大'))
            root = data_dir / 'plans' / 'compilation-run'
            root.mkdir(parents=True)
            (root / RISK_CONCLUSION_ARTIFACT).write_text(json.dumps({
                'run_id': run_id, 'report_title': '留档报告',
                'computed': {'grade': '一般', 'expression': '一般'},
            }, ensure_ascii=False), encoding='utf-8')
            linked = load_linked_conclusion(data_dir, run_id, root=root)
            self.assertEqual(linked['computed']['grade'], '一般')
            self.assertEqual(linked['report_title'], '留档报告')


class RiskAssessmentLinkRequestTests(unittest.TestCase):
    def test_request_field_is_compilation_notes_only(self):
        run_id = uuid4()
        notes = PlanRequest(title='编制说明', facts_task_id=uuid4(),
                            document_type='compilation_notes', risk_assessment_run_id=run_id)
        self.assertEqual(notes.risk_assessment_run_id, run_id)
        for document_type in ('emergency_plan', 'risk_assessment'):
            with self.assertRaises(ValueError) as ctx:
                PlanRequest(title='报告', facts_task_id=uuid4(),
                            document_type=document_type, risk_assessment_run_id=run_id)
            self.assertIn('仅用于编制说明', str(ctx.exception))


class RiskAssessmentLinkProfileTests(unittest.TestCase):
    @staticmethod
    def _linked(grade='一般', expression='一般[一般-大气（Q0），一般-水（Q0）]'):
        computed = ({'grade': grade, 'expression': expression, 'scope': 'enterprise'}
                    if grade else None)
        return {
            'run_id': 'risk-run-1', 'report_title': '示例企业突发环境事件风险评估报告',
            'source': 'risk_assessment_run', 'computed': computed, 'source_grades': [],
        }

    def _check(self, body, linked, view=None):
        profile = get_profile('compilation_notes')
        stage = get_stage(3, 'compilation_notes')
        return profile.validate_chapter(
            body, stage,
            GenerationOptions(agent_id='test', fact_view=view,
                              risk_assessment_conclusion=linked),
            None, None)

    def test_prompt_uses_linked_conclusion_even_when_local_ledger_differs(self):
        query = build_query(
            get_stage(3, 'compilation_notes'), '阶段要求',
            GenerationOptions(agent_id='test', fact_view=_computed_view('较大'),
                              risk_assessment_conclusion=self._linked()))
        self.assertIn('【阶段03风险等级】', query)
        self.assertIn('关联的风险评估报告《示例企业突发环境事件风险评估报告》', query)
        self.assertIn('风险等级为「一般」', query)
        self.assertNotIn('风险等级为「较大」', query)
        self.assertIn('唯一可用来源', query)

    def test_prompt_uses_media_only_when_linked_report_has_no_grade(self):
        query = build_query(
            get_stage(3, 'compilation_notes'), '阶段要求',
            GenerationOptions(agent_id='test', fact_view=_computed_view('较大'),
                              risk_assessment_conclusion=self._linked(grade=None)))
        self.assertIn('未形成企业风险等级结论', query)
        self.assertIn('只说明是否涉及突发大气环境和水环境事件风险', query)
        self.assertNotIn('风险等级为「较大」', query)

    def test_linked_grade_accepts_matching_remark(self):
        body = ('| 2 | 环境风险评估 | 涉及突发大气和水环境风险，依据《示例企业突发环境事件'
                '风险评估报告》，企业突发环境事件风险等级为一般[一般-大气（Q0），一般-水（Q0）]。 |')
        self.assertIsNone(self._check(body, self._linked(), view=_computed_view('较大')))

    def test_linked_grade_rejects_local_conflict_and_pending(self):
        conflict = '| 2 | 环境风险评估 | 涉及突发大气和水环境风险，风险等级为较大。 |'
        self.assertIn('不一致', self._check(conflict, self._linked()) or '')
        missing = '| 2 | 环境风险评估 | 涉及突发大气和水环境风险。 |'
        self.assertIn('一般', self._check(missing, self._linked()) or '')
        pending = '| 2 | 环境风险评估 | 涉及突发大气和水环境风险，风险等级为一般，风险等级待补充。 |'
        self.assertIn('待补充', self._check(pending, self._linked()) or '')

    def test_linked_no_grade_forbids_grade_even_if_local_ledger_has_one(self):
        ok = '| 2 | 环境风险评估 | 涉及突发大气和水环境事件风险。 |'
        self.assertIsNone(self._check(ok, self._linked(grade=None), view=_computed_view('一般')))
        grade = '| 2 | 环境风险评估 | 涉及突发大气和水环境风险，风险等级为一般。 |'
        issue = self._check(grade, self._linked(grade=None), view=_computed_view('一般'))
        self.assertIn('不得写风险等级', issue or '')


if __name__ == '__main__':
    unittest.main()
