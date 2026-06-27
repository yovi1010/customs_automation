"""Tests for manual group TARIC override contracts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDecisionType,
    DeclarationGroupTaricDownstreamStatus,
    build_declaration_group_taric_override,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.core.models import ConfidenceLevel

FIXED_TIMESTAMP = datetime(2026, 6, 27, 10, 30, tzinfo=UTC)


def test_valid_manual_group_taric_override_is_accepted() -> None:
    """A 10-digit manual override produces an auditable group decision."""

    override = build_declaration_group_taric_override(
        _group(["line-001", "line-002"]),
        [
            _workbench("line-001", candidate_codes=["3901209000", "3901909000"]),
            _workbench("line-002", candidate_codes=["3901209000"]),
        ],
        taric_code="3917211010",
        reviewer="senior-customs-reviewer",
        reason="Technical datasheet shows finished pipe rather than polymer granules.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert override.group_id == "group-synthetic-polymer"
    assert override.taric_code == "3917211010"
    assert override.reviewer == "senior-customs-reviewer"
    assert override.reason == "Technical datasheet shows finished pipe rather than polymer granules."
    assert override.decided_at == FIXED_TIMESTAMP


@pytest.mark.parametrize(
    "taric_code",
    [
        "391721101",
        "39172110100",
        "3917.21.10.10",
        "39172110A0",
    ],
)
def test_manual_group_taric_override_rejects_invalid_code_format(
    taric_code: str,
) -> None:
    """Manual TARIC overrides must be exactly 10 digits."""

    with pytest.raises(ValueError, match="exactly 10 digits"):
        build_declaration_group_taric_override(
            _group(["line-001"]),
            [_workbench("line-001")],
            taric_code=taric_code,
            reviewer="senior-customs-reviewer",
            reason="Synthetic reason.",
            decided_at=FIXED_TIMESTAMP,
        )


def test_manual_group_taric_override_rejects_missing_reason() -> None:
    """Manual override audit records require a reviewer reason."""

    with pytest.raises(ValueError, match="must not be blank"):
        build_declaration_group_taric_override(
            _group(["line-001"]),
            [_workbench("line-001")],
            taric_code="3917211010",
            reviewer="senior-customs-reviewer",
            reason="   ",
            decided_at=FIXED_TIMESTAMP,
        )


def test_manual_group_taric_override_preserves_original_candidates_for_audit() -> None:
    """Original line candidates are retained rather than overwritten."""

    override = build_declaration_group_taric_override(
        _group(["line-001", "line-002"]),
        [
            _workbench("line-001", candidate_codes=["3901209000", "3901909000"]),
            _workbench(
                "line-002",
                candidate_codes=["3917211010", "3917390090"],
                decision_code="3917390090",
            ),
        ],
        taric_code="3917211090",
        reviewer="classification-lead",
        reason="Manual code chosen after reviewing product dimensions.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert [
        (
            reference.line_id,
            reference.candidate_rank,
            reference.taric_code,
            reference.source,
            reference.selected,
        )
        for reference in override.original_candidate_references
    ] == [
        (
            "line-001",
            1,
            "3901209000",
            DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
            True,
        ),
        (
            "line-001",
            2,
            "3901909000",
            DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
            False,
        ),
        (
            "line-002",
            1,
            "3917211010",
            DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
            False,
        ),
        (
            "line-002",
            2,
            "3917390090",
            DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
            True,
        ),
    ]
    assert {reference.reasoning for reference in override.original_candidate_references} == {
        "Synthetic evidence supports 3901209000.",
        "Synthetic alternative evidence supports 3901909000.",
        "Synthetic evidence supports 3917211010.",
        "Synthetic alternative evidence supports 3917390090.",
    }


def test_manual_group_taric_override_includes_affected_member_line_ids() -> None:
    """The result carries every group member line affected by the override."""

    override = build_declaration_group_taric_override(
        _group(["line-002", "line-001"]),
        [_workbench("line-001"), _workbench("line-002")],
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Manual override applies to both grouped lines.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert override.affected_member_line_ids == ["line-002", "line-001"]


def test_manual_group_taric_override_is_distinct_from_candidate_approval() -> None:
    """Manual override uses an explicit decision marker, not approval status."""

    override = build_declaration_group_taric_override(
        _group(["line-001"]),
        [_workbench("line-001")],
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Manual override uses a non-candidate code.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert override.decision_type is DeclarationGroupTaricDecisionType.MANUAL_OVERRIDE
    assert override.decision_type.value != DeclarationClassificationDecisionStatus.APPROVED.value


def test_manual_group_taric_override_timestamp_is_deterministic() -> None:
    """Supplying a fixed timestamp produces repeatable output."""

    group = _group(["line-001"])
    workbenches = [_workbench("line-001")]

    first = build_declaration_group_taric_override(
        group,
        workbenches,
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Manual override uses a non-candidate code.",
        decided_at=FIXED_TIMESTAMP,
    )
    second = build_declaration_group_taric_override(
        group,
        workbenches,
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Manual override uses a non-candidate code.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.decided_at == FIXED_TIMESTAMP


def test_manual_group_taric_override_marks_downstream_enrichment_not_checked() -> None:
    """TARIC/NTM enrichment must be rerun after a manual override."""

    override = build_declaration_group_taric_override(
        _group(["line-001"]),
        [_workbench("line-001")],
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Manual override invalidates downstream checks.",
        decided_at=FIXED_TIMESTAMP,
    )

    assert override.downstream_taric_ntm_status is DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    assert override.downstream_taric_ntm_status.value == "not_checked"


def _group(line_ids: list[str]) -> DeclarationLineReviewGroup:
    lines = [_line(line_id) for line_id in line_ids]
    return DeclarationLineReviewGroup(
        group_id="group-synthetic-polymer",
        grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
        grouping_code="3901209000",
        normalized_description_family="synthetic polymer",
        line_ids=line_ids,
        lines=lines,
        line_count=len(lines),
    )


def _line(line_id: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic polymer articles",
        hs_code="39012090",
    )


def _workbench(
    line_id: str,
    *,
    candidate_codes: list[str] | None = None,
    decision_code: str | None = None,
) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic classification workbench",
        candidates=[
            _candidate(code, rank=index + 1)
            for index, code in enumerate(candidate_codes or ["3901209000"])
        ],
        confidence=ConfidenceLevel.HIGH,
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.APPROVED
            if decision_code
            else DeclarationClassificationDecisionStatus.PENDING,
            selected_taric_code=decision_code,
            reviewer="prior-reviewer" if decision_code else None,
            decided_at=FIXED_TIMESTAMP if decision_code else None,
        ),
    )


def _candidate(
    taric_code: str,
    *,
    rank: int,
) -> DeclarationClassificationCandidate:
    return DeclarationClassificationCandidate(
        rank=rank,
        taric_code=taric_code,
        description=f"Synthetic candidate {taric_code}",
        source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
        if rank == 1
        else DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
        reasoning=(
            f"Synthetic evidence supports {taric_code}."
            if rank == 1
            else f"Synthetic alternative evidence supports {taric_code}."
        ),
        selected=rank == 1,
    )
