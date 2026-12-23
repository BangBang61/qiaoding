"""Stage definitions and requirement documents, resolved through the registry.

The actual stage lists live in ``app.document_types``. This module keeps the
historical constant names for callers and provides requirement loading.
"""
from app.document_types import (
    PLAN_REQUIREMENTS_DIR as REQUIREMENTS_DIR,
    RISK_REQUIREMENTS_DIR,
    Stage,
    get_spec,
)


STAGES: tuple[Stage, ...] = get_spec('emergency_plan').stages
RISK_STAGES: tuple[Stage, ...] = get_spec('risk_assessment').stages


def get_stage(number: int, document_type: str = 'emergency_plan') -> Stage:
    from app.document_types import stage_for
    return stage_for(document_type, number)


def load_requirements(stage: Stage, direction: str = "") -> str:
    """读取阶段需求文档全文（UTF-8），作为 query 的【本阶段要求】。

    阶段12按方向追加补充要求；DIRECTION_PROFILES_ENABLED=0 时追加为空，
    恢复为只读原需求文档。
    """
    spec = get_spec(stage.document_type)
    text = (spec.requirements_dir / stage.file).read_text(encoding="utf-8").strip()
    if stage.number == 12 and direction:
        from .direction_profiles import overlay
        extra = overlay(direction)
        if extra:
            text = text + "\n\n" + extra
    return text
