import os
import unittest
from pathlib import Path
from unittest.mock import patch
from app.config import Settings
from app.generation.contracts import PlanRequest
from app.generation.service import PlanWriter
from app.generation.weknora_client import WeKnoraError


class AgentRoutingTests(unittest.TestCase):
    def test_separate_agents_and_no_emergency_fallback(self):
        settings = Settings(weknora_agent_id='plan', weknora_risk_assessment_agent_id='risk',
                            weknora_compilation_notes_agent_id='notes',
                            weknora_resource_survey_agent_id='survey')
        self.assertEqual(settings.agent_id_for_document('emergency_plan'), 'plan')
        self.assertEqual(settings.agent_id_for_document('risk_assessment'), 'risk')
        self.assertEqual(settings.agent_id_for_document('compilation_notes'), 'notes')
        self.assertEqual(settings.agent_id_for_document('resource_survey'), 'survey')
        self.assertEqual(Settings(weknora_agent_id='plan').agent_id_for_document('risk_assessment'), '')
        self.assertEqual(Settings(weknora_agent_id='plan').agent_id_for_document('compilation_notes'), '')
        self.assertEqual(Settings(weknora_agent_id='plan').agent_id_for_document('resource_survey'), '')

    def test_environment_config(self):
        with patch.dict(os.environ, {
                'WEKNORA_RISK_ASSESSMENT_AGENT_ID': 'risk-env',
                'WEKNORA_COMPILATION_NOTES_AGENT_ID': 'notes-env',
                'WEKNORA_RESOURCE_SURVEY_AGENT_ID': 'survey-env',
                'V8_COMPILATION_NOTES_TEMPLATE_DOCX': 'templates/custom-notes.docx',
                'V8_RESOURCE_SURVEY_TEMPLATE_DOCX': 'templates/custom-survey.docx'}):
            settings = Settings.from_env()
            self.assertEqual(settings.weknora_risk_assessment_agent_id, 'risk-env')
            self.assertEqual(settings.weknora_compilation_notes_agent_id, 'notes-env')
            self.assertEqual(settings.weknora_resource_survey_agent_id, 'survey-env')
            self.assertEqual(settings.v8_compilation_notes_template_docx,
                             Path('templates/custom-notes.docx'))
            self.assertEqual(settings.v8_resource_survey_template_docx,
                             Path('templates/custom-survey.docx'))

    def test_missing_risk_agent_fails_before_generation(self):
        settings = Settings(weknora_api_key='key', weknora_agent_id='plan')
        with self.assertRaisesRegex(WeKnoraError, 'WEKNORA_RISK_ASSESSMENT_AGENT_ID'):
            PlanWriter(settings).generate(PlanRequest(title='risk', document_type='risk_assessment',
                facts_task_id='11111111-1111-4111-8111-111111111111'))

    def test_missing_compilation_notes_agent_fails_before_generation(self):
        settings = Settings(weknora_api_key='key', weknora_agent_id='plan',
                            weknora_risk_assessment_agent_id='risk')
        with self.assertRaisesRegex(WeKnoraError, 'WEKNORA_COMPILATION_NOTES_AGENT_ID'):
            PlanWriter(settings).generate(PlanRequest(
                title='编制说明', document_type='compilation_notes',
                facts_task_id='11111111-1111-4111-8111-111111111111'))

    def test_missing_resource_survey_agent_fails_before_generation(self):
        settings = Settings(weknora_api_key='key', weknora_agent_id='plan',
                            weknora_risk_assessment_agent_id='risk',
                            weknora_compilation_notes_agent_id='notes')
        with self.assertRaisesRegex(WeKnoraError, 'WEKNORA_RESOURCE_SURVEY_AGENT_ID'):
            PlanWriter(settings).generate(PlanRequest(
                title='环境应急资源调查报告', document_type='resource_survey',
                facts_task_id='11111111-1111-4111-8111-111111111111',
                supplement_external_contacts=False))
