"""Policies for task-level shared artifacts.

The policies themselves live on each entry in ``app.document_types`` so one
report type has a single configuration card. This module only defines the
policy shapes and the accessors used by generation code.

To add a report type, register it in ``app.document_types.DOCUMENT_TYPES`` with
its ``DocumentArtifacts``; generation code never asks which document type is
running.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class LegalBasisPolicy:
    """Where the shared 编制依据 goes and who produces it.

    ``producer='chapter'``: the report writes the section itself; capture it
    after that chapter finishes. ``producer='build'``: build it on the spot
    when no acceptable cached artifact exists.
    """

    section: str
    stage: int
    producer: Literal['chapter', 'build']
    # None accepts any cached producer. A tuple restricts by the stored
    # ``source`` value; both current producers already store the same
    # ``text`` + ``groups`` shape, so both reports accept each other's output.
    accept_sources: tuple[str, ...] | None = None


@dataclass(frozen=True)
class BasicInfoPolicy:
    """Where the shared 企业基本情况表 is produced and placed."""

    produce_after_stage: int
    primary_stage: int
    primary_section: str


@dataclass(frozen=True)
class DocumentArtifacts:
    legal_basis: LegalBasisPolicy | None = None
    basic_info: BasicInfoPolicy | None = None


def artifacts_for(document_type: str = 'emergency_plan') -> DocumentArtifacts:
    # Imported lazily: document_types imports the policy dataclasses above.
    from app.document_types import get_spec
    return get_spec(document_type).artifacts


def legal_basis_policy(document_type: str = 'emergency_plan') -> LegalBasisPolicy | None:
    return artifacts_for(document_type).legal_basis


def basic_info_policy(document_type: str = 'emergency_plan') -> BasicInfoPolicy | None:
    return artifacts_for(document_type).basic_info
