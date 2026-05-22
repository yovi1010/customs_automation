"""Tests for SPR-036 human approval role controls."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.core.approval import (
    ApprovalActor,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
    allowed_states_for_role,
    can_transition_approval_state,
    is_terminal_approval_state,
    reviewer_role_can_set_state,
)


def _actor(role: ReviewerRole) -> ApprovalActor:
    return ApprovalActor(actor_id=f"actor:{role.value}", role=role)


def _decision(
    state: ApprovalState,
    role: ReviewerRole,
    *,
    decision_id: str,
    target_id: str = "decl-001",
    reason: str = "",
    blocker_codes: tuple[str, ...] = (),
    superseded_by_decision_id: str | None = None,
) -> ApprovalDecision:
    return ApprovalDecision(
        decision_id=decision_id,
        target_id=target_id,
        target_type=ApprovalTargetType.DECLARATION,
        state=state,
        actor=_actor(role),
        reason=reason,
        blocker_codes=blocker_codes,
        superseded_by_decision_id=superseded_by_decision_id,
    )


def test_approval_states_and_roles_are_explicit_contracts() -> None:
    """SPR-036 states and human roles stay stable for later queues."""

    assert [state.value for state in ApprovalState] == [
        "prepared",
        "reviewed",
        "approved",
        "blocked",
        "superseded",
        "filed",
    ]
    assert {
        ReviewerRole.CLASSIFICATION_REVIEWER,
        ReviewerRole.ORIGIN_REVIEWER,
        ReviewerRole.VALUATION_REVIEWER,
        ReviewerRole.REGULATORY_REVIEWER,
        ReviewerRole.DECLARATION_APPROVER,
        ReviewerRole.FILER,
    } <= set(ReviewerRole)


def test_role_controls_restrict_who_can_set_approval_states() -> None:
    """Specialist reviewers cannot bypass final declaration approval."""

    assert reviewer_role_can_set_state(
        ReviewerRole.CLASSIFICATION_REVIEWER,
        ApprovalState.REVIEWED,
    )
    assert not reviewer_role_can_set_state(
        ReviewerRole.CLASSIFICATION_REVIEWER,
        ApprovalState.APPROVED,
    )
    assert allowed_states_for_role(ReviewerRole.FILER) == frozenset(
        {
            ApprovalState.FILED,
            ApprovalState.BLOCKED,
        }
    )

    with pytest.raises(ValidationError, match="cannot set approval state approved"):
        _decision(
            ApprovalState.APPROVED,
            ReviewerRole.CLASSIFICATION_REVIEWER,
            decision_id="dec-invalid-approve",
        )


def test_approval_record_tracks_reviewed_roles_and_final_filing() -> None:
    """Records compose specialist reviews, final approval, and filed state."""

    record = ApprovalRecord(
        target_id="decl-001",
        required_review_roles=(
            ReviewerRole.CLASSIFICATION_REVIEWER,
            ReviewerRole.REGULATORY_REVIEWER,
            ReviewerRole.CLASSIFICATION_REVIEWER,
        ),
    )

    record = record.with_decision(
        _decision(
            ApprovalState.REVIEWED,
            ReviewerRole.CLASSIFICATION_REVIEWER,
            decision_id="dec-classification-reviewed",
        )
    )
    assert record.current_state is ApprovalState.REVIEWED
    assert record.missing_required_review_roles() == [ReviewerRole.REGULATORY_REVIEWER]

    record = record.with_decision(
        _decision(
            ApprovalState.REVIEWED,
            ReviewerRole.REGULATORY_REVIEWER,
            decision_id="dec-regulatory-reviewed",
        )
    )
    assert record.missing_required_review_roles() == []

    record = record.with_decision(
        _decision(
            ApprovalState.APPROVED,
            ReviewerRole.DECLARATION_APPROVER,
            decision_id="dec-approved",
        )
    )
    record = record.with_decision(
        _decision(
            ApprovalState.FILED,
            ReviewerRole.FILER,
            decision_id="dec-filed",
        )
    )

    assert record.current_state is ApprovalState.FILED
    assert is_terminal_approval_state(record.current_state)
    payload = record.model_dump(mode="json")
    assert payload["current_state"] == "filed"
    assert payload["decisions"][-1]["actor"]["role"] == "filer"


def test_approval_state_transitions_prevent_skipping_review() -> None:
    """Final approval must follow reviewed state in the shared state machine."""

    assert can_transition_approval_state(ApprovalState.PREPARED, ApprovalState.REVIEWED)
    assert not can_transition_approval_state(ApprovalState.PREPARED, ApprovalState.APPROVED)

    record = ApprovalRecord(target_id="decl-002")
    approval = _decision(
        ApprovalState.APPROVED,
        ReviewerRole.DECLARATION_APPROVER,
        decision_id="dec-premature-approval",
        target_id="decl-002",
    )

    with pytest.raises(ValueError, match="cannot transition approval state"):
        record.with_decision(approval)


def test_blocked_and_superseded_decisions_require_audit_context() -> None:
    """Blocked and superseded states carry actionable audit metadata."""

    with pytest.raises(ValidationError, match="blocked decisions require"):
        _decision(
            ApprovalState.BLOCKED,
            ReviewerRole.PREPARER,
            decision_id="dec-blocked-empty",
        )

    blocked = _decision(
        ApprovalState.BLOCKED,
        ReviewerRole.PREPARER,
        decision_id="dec-blocked",
        target_id="decl-003",
        blocker_codes=("missing_origin_proof", " "),
    )
    record = ApprovalRecord(target_id="decl-003").with_decision(blocked)

    assert record.current_state is ApprovalState.BLOCKED
    assert record.blocking_reasons() == ["missing_origin_proof"]

    with pytest.raises(ValidationError, match="superseded decisions require"):
        _decision(
            ApprovalState.SUPERSEDED,
            ReviewerRole.DECLARATION_APPROVER,
            decision_id="dec-superseded-empty",
        )
