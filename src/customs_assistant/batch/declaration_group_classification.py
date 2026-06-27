"""Group-level declaration classification approval helpers."""

from __future__ import annotations

from collections.abc import Sequence  # noqa: TC003
from datetime import datetime  # noqa: TC003
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationWorkbench,
    approve_declaration_classification,
)
from customs_assistant.batch.declaration_line_grouping import DeclarationLineReviewGroup  # noqa: TC001


class DeclarationGroupTaricDecisionType(StrEnum):
    """Group TARIC decision type recorded for audit."""

    MANUAL_OVERRIDE = "manual_taric_override"


class DeclarationGroupTaricDownstreamStatus(StrEnum):
    """Downstream TARIC/NTM enrichment state after group review."""

    NOT_CHECKED = "not_checked"


class DeclarationGroupTaricOriginalCandidateReference(BaseModel):
    """Original candidate preserved when a manual group override is recorded.

    Args:
        line_id: Member declaration line that carried the candidate.
        candidate_rank: Reviewer-facing candidate rank on that line.
        taric_code: Candidate code as it appeared in the workbench.
        source: Source that produced the candidate.
        description: Reviewer-facing candidate description.
        reasoning: Candidate reasoning preserved for audit.
        selected: Whether the candidate was selected before the override.
    """

    line_id: str
    candidate_rank: int = Field(ge=1)
    taric_code: str
    source: DeclarationClassificationCandidateSource
    description: str = ""
    reasoning: str = ""
    selected: bool = False

    @field_validator("line_id", "taric_code")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("candidate reference text fields must not be blank")
        return stripped


class DeclarationGroupTaricManualOverride(BaseModel):
    """Audit contract for a manual group-level TARIC override.

    Args:
        group_id: Declaration line review group identifier.
        decision_type: Explicit marker distinguishing this from candidate approval.
        taric_code: Manually entered 10-digit TARIC code.
        reviewer: Reviewer identity or role label.
        reason: Reviewer reason for entering a non-candidate TARIC code.
        decided_at: Timestamp supplied by the caller for audit determinism.
        affected_member_line_ids: Member line IDs affected by the override.
        original_candidate_references: Candidate references preserved for audit.
        downstream_taric_ntm_status: TARIC/NTM enrichment state after override.
    """

    group_id: str
    decision_type: DeclarationGroupTaricDecisionType = (
        DeclarationGroupTaricDecisionType.MANUAL_OVERRIDE
    )
    taric_code: str
    reviewer: str
    reason: str
    decided_at: datetime
    affected_member_line_ids: list[str]
    original_candidate_references: list[DeclarationGroupTaricOriginalCandidateReference] = Field(
        default_factory=list
    )
    downstream_taric_ntm_status: DeclarationGroupTaricDownstreamStatus = (
        DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    )

    @field_validator("group_id", "reviewer", "reason")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("manual override audit text fields must not be blank")
        return stripped

    @field_validator("taric_code")
    @classmethod
    def _validate_taric_code(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) != 10 or not stripped.isdigit():
            raise ValueError("manual override TARIC code must be exactly 10 digits")
        return stripped

    @field_validator("affected_member_line_ids")
    @classmethod
    def _member_line_ids_not_blank(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            line_id = value.strip()
            if not line_id:
                raise ValueError("affected member line IDs must not be blank")
            if line_id not in cleaned:
                cleaned.append(line_id)
        if not cleaned:
            raise ValueError("manual override must affect at least one member line")
        return cleaned


def build_declaration_group_taric_override(
    group: DeclarationLineReviewGroup,
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    taric_code: str,
    reviewer: str,
    reason: str,
    decided_at: datetime,
) -> DeclarationGroupTaricManualOverride:
    """Build a manual TARIC override audit record for a review group.

    Args:
        group: Declaration line review group being overridden.
        classification_workbenches: Workbenches for the batch or group.
        taric_code: Manually entered 10-digit TARIC code.
        reviewer: Reviewer identity or role label.
        reason: Reviewer reason for entering a non-candidate TARIC code.
        decided_at: Caller-supplied timestamp for deterministic audit output.

    Returns:
        Manual override contract with affected line IDs, original candidates,
        and downstream TARIC/NTM status marked as not checked.

    Raises:
        ValueError: If group member workbenches are missing, or if Pydantic
            validation rejects the manual override contract fields.
    """

    workbench_by_line = _workbench_by_line_id(classification_workbenches)
    missing_line_ids = [
        line_id
        for line_id in group.line_ids
        if line_id not in workbench_by_line
    ]
    if missing_line_ids:
        raise ValueError(
            "group member workbenches are missing for line IDs: "
            + ", ".join(missing_line_ids)
        )

    return DeclarationGroupTaricManualOverride(
        group_id=group.group_id,
        taric_code=taric_code,
        reviewer=reviewer,
        reason=reason,
        decided_at=decided_at,
        affected_member_line_ids=list(group.line_ids),
        original_candidate_references=_original_candidate_references(
            group,
            workbench_by_line,
        ),
    )


def approve_declaration_group_candidate(
    group: DeclarationLineReviewGroup,
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    selected_taric_code: str,
    reviewer: str,
    notes: str = "",
) -> list[DeclarationClassificationWorkbench]:
    """Approve a group candidate by delegating to line-level approval.

    Args:
        group: Declaration line review group whose member lines are approved.
        classification_workbenches: Workbenches for the batch or group.
        selected_taric_code: Reviewer-selected group candidate TARIC code.
        reviewer: Reviewer identity or role label.
        notes: Optional reviewer notes copied to each member approval.

    Returns:
        Workbenches in the same order as supplied, with group member
        workbenches replaced by their delegated approval results.

    Raises:
        ValueError: If any group member has no workbench, or if the selected
            code is rejected by existing line-level candidate validation.
    """

    member_line_ids = set(group.line_ids)
    workbench_line_ids = {workbench.line_id for workbench in classification_workbenches}
    missing_line_ids = [
        line_id
        for line_id in group.line_ids
        if line_id not in workbench_line_ids
    ]
    if missing_line_ids:
        raise ValueError(
            "group member workbenches are missing for line IDs: "
            + ", ".join(missing_line_ids)
        )

    updated_workbenches: list[DeclarationClassificationWorkbench] = []
    for workbench in classification_workbenches:
        if workbench.line_id not in member_line_ids:
            updated_workbenches.append(workbench)
            continue
        updated_workbenches.append(
            approve_declaration_classification(
                workbench,
                selected_taric_code=selected_taric_code,
                reviewer=reviewer,
                notes=notes,
            )
        )
    return updated_workbenches


def _workbench_by_line_id(
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> dict[str, DeclarationClassificationWorkbench]:
    by_line: dict[str, DeclarationClassificationWorkbench] = {}
    for workbench in workbenches:
        by_line.setdefault(workbench.line_id, workbench)
    return by_line


def _original_candidate_references(
    group: DeclarationLineReviewGroup,
    workbench_by_line: dict[str, DeclarationClassificationWorkbench],
) -> list[DeclarationGroupTaricOriginalCandidateReference]:
    references: list[DeclarationGroupTaricOriginalCandidateReference] = []
    for line_id in group.line_ids:
        workbench = workbench_by_line[line_id]
        for candidate in sorted(workbench.candidates, key=_candidate_sort_key):
            references.append(
                DeclarationGroupTaricOriginalCandidateReference(
                    line_id=line_id,
                    candidate_rank=candidate.rank,
                    taric_code=candidate.taric_code,
                    source=candidate.source,
                    description=candidate.description,
                    reasoning=candidate.reasoning,
                    selected=_candidate_was_selected(candidate, workbench),
                )
            )
    return references


def _candidate_sort_key(candidate: DeclarationClassificationCandidate) -> tuple[int, str, str]:
    return (candidate.rank, _digits(candidate.taric_code), candidate.taric_code)


def _candidate_was_selected(
    candidate: DeclarationClassificationCandidate,
    workbench: DeclarationClassificationWorkbench,
) -> bool:
    decision_code = _digits(workbench.decision.selected_taric_code or "")
    candidate_code = _digits(candidate.taric_code)
    if decision_code:
        return candidate_code == decision_code
    return candidate.selected


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
