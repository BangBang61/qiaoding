"""Task-level shared artifacts are resolved by policy, not by document type."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from app.generation import legal_basis
from app.generation.legal_basis import (
    GROUP_LAWS, GROUP_STANDARDS, capture_from_chapter, section_for)
from app.generation.shared_artifacts import (
    artifacts_for, basic_info_policy, legal_basis_policy)
from app.storage import atomic_json


GROUPS = [
    {'title': GROUP_LAWS,
     'items': ['《中华人民共和国安全生产法》（2021年修正）；']},
    {'title': GROUP_STANDARDS,
     'items': ['HJ 941—2018《企业突发环境事件风险分级方法》；']},
]
PACK = {'enterprise_name': '测试企业', 'entities': [], 'writing_materials': {}}


def make_settings(tmp):
    return SimpleNamespace(
        data_dir=Path(tmp),
        agent_id_for_document=lambda document_type: (
            'emergency-agent' if document_type == 'emergency_plan' else 'risk-agent'),
        knowledge_base_groups_for_stage=lambda stage: (('case',), ('legal',)),
        knowledge_base_ids_for_stage=lambda stage: ('case', 'legal'))


def write_built_cache(settings, task_id, context):
    """Persist a cache shaped exactly like legal_basis.build() does."""
    data = {
        'version': legal_basis.PROMPT_VERSION,
        'cache_key': legal_basis.cache_key(settings, context),
        'task_id': str(task_id),
        'text': '\n'.join(item for group in GROUPS for item in group['items']),
        'groups': GROUPS,
        'source': 'legal_basis_build',
    }
    atomic_json(legal_basis._cache_path(settings, task_id), data)
    return data


class PolicyTests(unittest.TestCase):
    def test_section_mapping_comes_from_policy(self):
        self.assertEqual(section_for('emergency_plan', 1), '1.2')
        self.assertEqual(section_for('emergency_plan', 2), '')
        self.assertEqual(section_for('risk_assessment', 2), '2.2')
        self.assertEqual(section_for('risk_assessment', 1), '')

    def test_placeholder_policy_points_to_expected_stages(self):
        self.assertEqual(legal_basis_policy('emergency_plan').producer, 'chapter')
        self.assertEqual(legal_basis_policy('risk_assessment').producer, 'build')
        self.assertEqual(basic_info_policy('emergency_plan').produce_after_stage, 2)
        self.assertEqual(basic_info_policy('risk_assessment').produce_after_stage, 3)

    def test_unknown_report_type_fails_loudly(self):
        with self.assertRaises(KeyError):
            artifacts_for('not_registered')


class LegalBasisOrderTests(unittest.TestCase):
    def test_risk_first_builds_once_and_plan_reuses_the_same_text(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            calls = []

            def fake_build(settings_, task_id, client, *, enterprise_context=None):
                calls.append(task_id)
                return write_built_cache(settings_, task_id, enterprise_context)

            with mock.patch.object(legal_basis, 'build_or_load', side_effect=fake_build):
                risk_text, _, risk_capture, risk_failed = legal_basis.prepare_shared(
                    settings, 'task-1', object(), PACK,
                    legal_basis_policy('risk_assessment'))

            self.assertIn('2.2.1 ' + GROUP_LAWS, risk_text)
            self.assertFalse(risk_capture)
            self.assertFalse(risk_failed)
            self.assertEqual(calls, ['task-1'])

            # The emergency plan now reads the risk-built cache instead of
            # regenerating 1.2 from its own chapter.
            plan_text, _, plan_capture, plan_failed = legal_basis.prepare_shared(
                settings, 'task-1', object(), PACK,
                legal_basis_policy('emergency_plan'))
            self.assertIn('1.2.1 ' + GROUP_LAWS, plan_text)
            self.assertEqual(plan_text.replace('1.2.', '2.2.'), risk_text)
            self.assertFalse(plan_capture)
            self.assertFalse(plan_failed)
            self.assertEqual(calls, ['task-1'])

    def test_plan_first_captures_and_risk_reuses_without_building(self):
        with TemporaryDirectory() as tmp:
            settings = make_settings(tmp)
            chapter = '\n'.join([
                '〔章标题〕1 总则',
                '〔节标题〕1.2 编制依据',
                '1）《中华人民共和国安全生产法》（2021年修正）；[KB01-01]',
                '〔节标题〕1.3 适用范围',
                '范围。',
            ])
            plan_text, _, plan_capture, _ = legal_basis.prepare_shared(
                settings, 'task-1', object(), PACK,
                legal_basis_policy('emergency_plan'))
            self.assertEqual(plan_text, '')
            self.assertTrue(plan_capture)

            stored, replaced = capture_from_chapter(
                settings, 'task-1', chapter, section='1.2')
            self.assertIsNotNone(stored)
            self.assertNotIn('[KB', replaced)

            def must_not_build(*args, **kwargs):
                raise AssertionError('已有共用编制依据时不得再次调用模型')

            with mock.patch.object(legal_basis, 'build_or_load', side_effect=must_not_build):
                risk_text, _, risk_capture, risk_failed = legal_basis.prepare_shared(
                    settings, 'task-1', object(), PACK,
                    legal_basis_policy('risk_assessment'))
            self.assertIn('2.2.1', risk_text)
            self.assertIn('中华人民共和国安全生产法', risk_text)
            self.assertFalse(risk_capture)
            self.assertFalse(risk_failed)


if __name__ == '__main__':
    unittest.main()
