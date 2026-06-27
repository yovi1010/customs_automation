"""Tests for group candidate approval delegation."""

from __future__ import annotations

from datetime import UTC

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationReviewAction,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_group_classification import (
    approve_declaration_group_candidate,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.core.models import ConfidenceLevel


def test_group_candidate_approval_delegates_to_line_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Group approval calls existing line approval for each member workbench."""

    calls: list[tuple[str, str, str, str]] = []

    def fake_approve(
        workbench: DeclarationClassificationWorkbench,
        *,
        selected_taric_code: str,
        reviewer: str,
        notes: str = "",
    ) -> DeclarationClassificationWorkbench:
        calls.append((workbench.line_id, selected_taric_code, reviewer, notes))
        return workbench.model_copy(
            update={"description": f"approved {workbench.line_id}"},
            deep=True,
        )

    monkeypatch.setattr(
        "customs_assistant.batch.declaration_group_classification.approve_declaration_classification",
        fake_approve,
    )
    group = _group(["line-001", "line-002"])
    non_member = _workbench("line-999", candidate_codes=["8501101000"])
    workbenches = [
        _workbench("line-001"),
        non_member,
        _workbench("line-002"),
    ]

    updated = approve_declaration_group_candidate(
        group,
        workbenches,
        selected_taric_code="3901.20.90.00",
        reviewer="senior-reviewer",
        notes="Approved at group level from shared synthetic evidence.",
    )

    assert calls == [
        (
            "line-001",
            "3901.20.90.00",
            "senior-reviewer",
            "Approved at group level from shared synthetic evidence.",
        ),
        (
            "line-002",
            "3901.20.90.00",
            "senior-reviewer",
            "Approved at group level from shared synthetic evidence.",
        ),
    ]
    assert [workbench.line_id for workbench in updated] == [
        "line-001",
        "line-999",
        "line-002",
    ]
    assert updated[0].description == "approved line-001"
    assert updated[1] is non_member
    assert updated[2].description == "approved line-002"


def test_group_candidate_approval_updates_each_member_decision() -> None:
    """Approving a shared candidate returns approved member workbenches."""

    group = _group(["line-001", "line-002"])
    workbenches = [_workbench("line-001"), _workbench("line-002")]

    updated = approve_declaration_group_candidate(
        group,
        workbenches,
        selected_taric_code="3901209000",
        reviewer="broker-review",
        notes="Shared candidate approved.",
    )

    for workbench in updated:
        assert workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED
        assert workbench.decision.selected_taric_code == "3901209000"
        assert workbench.decision.reviewer == "broker-review"
        assert workbench.decision.notes == "Shared candidate approved."
        assert workbench.decision.decided_at is not None
        assert workbench.can_advance_to_taric_enrichment is True

    assert all(
        workbench.decision.status is DeclarationClassificationDecisionStatus.PENDING
        for workbench in workbenches
    )


def test_group_candidate_approval_rejects_non_candidate_code() -> None:
    """A code missing from any member workbench is rejected by line validation."""

    group = _group(["line-001", "line-002"])
    workbenches = [
        _workbench("line-001", candidate_codes=["3901209000"]),
        _workbench("line-002", candidate_codes=["3917211010"]),
    ]

    with pytest.raises(
        ValueError,
        match="reviewer must approve one 10-digit workbench candidate",
    ):
        approve_declaration_group_candidate(
            group,
            workbenches,
            selected_taric_code="3901209000",
            reviewer="broker-review",
            notes="Invalid group candidate.",
        )

    assert all(
        workbench.decision.status is DeclarationClassificationDecisionStatus.PENDING
        for workbench in workbenches
    )


def test_group_candidate_approval_preserves_line_audit_and_gate_behavior() -> None:
    """Delegated approval keeps existing decision timestamps and review gates."""

    group = _group(["line-001"])
    workbenches = [
        _workbench(
            "line-001",
            actions=[
                _action(
                    "reviewer_decision_required",
                    "Record reviewer classification decision",
                    "A reviewer must approve the selected classification.",
                ),
                _action(
                    "clarification_required",
                    "Answer classifier clarification",
                    "Confirm polymer density before enrichment.",
                ),
            ],
        )
    ]

    updated = approve_declaration_group_candidate(
        group,
        workbenches,
        selected_taric_code="3901209000",
        reviewer="broker-review",
        notes="Approved but clarification still blocks enrichment.",
    )

    approved = updated[0]
    assert approved.decision.status is DeclarationClassificationDecisionStatus.APPROVED
    assert approved.decision.reviewer == "broker-review"
    assert approved.decision.notes == "Approved but clarification still blocks enrichment."
    assert approved.decision.decided_at is not None
    assert approved.decision.decided_at.tzinfo is UTC
    assert [action.action_id for action in approved.review_actions] == [
        "clarification_required",
    ]
    assert approved.can_advance_to_taric_enrichment is False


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
        description="Synthetic HDPE granules",
        hs_code="39012090",
    )


def _workbench(
    line_id: str,
    *,
    candidate_codes: list[str] | None = None,
    actions: list[DeclarationClassificationReviewAction] | None = None,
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
        review_actions=actions
        if actions is not None
        else [
            _action(
                "reviewer_decision_required",
                "Record reviewer classification decision",
                "A reviewer must approve the selected classification.",
            )
        ],
    )


def _candidate(
    taric_code: str,
    *,
    rank: int,
) -> DeclarationClassificationCandidate:
    return DeclarationClassificationCandidate(
        rank=rank,
        taric_code=taric_code,
        description="Synthetic TARIC candidate",
        source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
        reasoning="Synthetic evidence supports this candidate.",
        selected=rank == 1,
    )


def _action(
    action_id: str,
    label: str,
    reason: str,
) -> DeclarationClassificationReviewAction:
    return DeclarationClassificationReviewAction(
        action_id=action_id,
        label=label,
        reason=reason,
        blocking=True,
    )
