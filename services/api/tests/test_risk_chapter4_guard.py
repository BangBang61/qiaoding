"""第四章防跨章 KB 引用和 agent EOF 重试。"""
import unittest
from types import SimpleNamespace

from app.generation.orchestrator import _is_transient_weknora
from app.generation.profiles.risk_assessment import RiskAssessmentProfile
from app.generation.stages import get_stage, load_requirements
from app.generation.weknora_client import WeKnoraError


class RiskChapter4GuardTests(unittest.TestCase):
    def test_stage4_requirement_bans_cross_chapter_kb(self):
        text = load_requirements(get_stage(4, 'risk_assessment'))
        self.assertIn('KB04-*', text)
        self.assertIn('KB03-*', text)
        self.assertIn('不得写入', text)

    def test_profile_rule_bans_cross_chapter_kb(self):
        parts = []
        RiskAssessmentProfile().enrich_prompt(
            parts, get_stage(4, 'risk_assessment'),
            SimpleNamespace(fact_view=None), 'before_reuse')
        text = '\n'.join(parts)
        self.assertIn('KB03-*', text)
        self.assertIn('[EF-...]', text)

    def test_unexpected_eof_is_transient(self):
        self.assertTrue(_is_transient_weknora(
            WeKnoraError('agent 返回错误：unexpected EOF')))
        self.assertFalse(_is_transient_weknora(
            WeKnoraError('知识库不存在')))


if __name__ == '__main__':
    unittest.main()
