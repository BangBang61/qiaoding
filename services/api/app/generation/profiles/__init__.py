"""Registry of report-specific prompt and validation profiles.

``document_types`` owns the data (stages, templates, agents, materials); this
package owns the behaviour that belongs to one report type. A new isomorphic
report with no special rules can use :class:`ReportProfile` unchanged.
"""
from __future__ import annotations

from .base import ReportProfile
from .compilation_notes import CompilationNotesProfile
from .emergency_plan import EmergencyPlanProfile
from .resource_survey import ResourceSurveyProfile
from .risk_assessment import RiskAssessmentProfile

DEFAULT_PROFILE = ReportProfile()

PROFILES = {
    'emergency_plan': EmergencyPlanProfile(),
    'risk_assessment': RiskAssessmentProfile(),
    'compilation_notes': CompilationNotesProfile(),
    'resource_survey': ResourceSurveyProfile(),
}


def get_profile(document_type: str = 'emergency_plan') -> ReportProfile:
    return PROFILES.get(document_type, DEFAULT_PROFILE)
