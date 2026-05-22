"""Shared human approval states and reviewer role controls."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ApprovalState(StrEnum):
    """Declaration approval states shared by review, queue, and filing flows."""

    PREPARED = "prepared"
    REVIEWED = "reviewed"
    APPROVED = "approved"
    BLOCKED = "blocked"
    SUPERSEDED = "superseded"
    FILED = "filed"


class ReviewerRole(StrEnum):
    """Human roles allowed to prepare, review, approve, block, or file declarations."""

    PREPARER = "preparer"
    CLASSIFICATION_REVIEWER = "classification_reviewer"
    ORIGIN_REVIEWER = "origin_reviewer"
    VALUATION_REVIEWER = "valuation_reviewer"
    REGULATORY_REVIEWER = "regulatory_reviewer"
    DECLARATION_APPROVER = "declaration_approver"
    FILER = "filer"
    COMPLIANCE_MANAGER = "compliance_manager"


class ApprovalTargetType(StrEnum):
    """Reviewed object families that can carry approval decisions."""

    DECLARATION = "declaration"
    DECLARATION_LINE = "declaration_line"
    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TARIC_MEASURE = "taric_measure"
    FILING_HANDOFF = "filing_handoff"
    OTHER = "other"


_ALL_APPROVAL_STATES: Final[frozenset[ApprovalState]] = frozenset(ApprovalState)
_REVIEWER_STATES: Final[frozenset[ApprovalState]] = frozenset(
    {
        ApprovalState.REVIEWED,
        ApprovalState.BLOCKED,
    }
)
_ROLE_STATE_CONTROLS: Final[dict[ReviewerRole, frozenset[ApprovalState]]] = {
    ReviewerRole.PREPARER: frozenset(
        {
            ApprovalState.PREPARED,
            ApprovalState.BLOCKED,
        }
    ),
    ReviewerRole.CLASSIFICATION_REVIEWER: _REVIEWER_STATES,
    ReviewerRole.ORIGIN_REVIEWER: _REVIEWER_STATES,
    ReviewerRole.VALUATION_REVIEWER: _REVIEWER_STATES,
    ReviewerRole.REGULATORY_REVIEWER: _REVIEWER_STATES,
    ReviewerRole.DECLARATION_APPROVER: frozenset(
        {
            ApprovalState.APPROVED,
            ApprovalState.BLOCKED,
            ApprovalState.SUPERSEDED,
        }
    ),
    ReviewerRole.FILER: frozenset(
        {
            ApprovalState.FILED,
            ApprovalState.BLOCKED,
        }
    ),
    ReviewerRole.COMPLIANCE_MANAGER: _ALL_APPROVAL_STATES,
}
_STATE_TRANSITIONS: Final[dict[ApprovalState, frozenset[ApprovalState]]] = {
    ApprovalState.PREPARED: frozenset(
        {
            ApprovalState.REVIEWED,
            ApprovalState.BLOCKED,
            ApprovalState.SUPERSEDED,
        }
    ),
    ApprovalState.REVIEWED: frozenset(
        {
            ApprovalState.APPROVED,
            ApprovalState.BLOCKED,
            ApprovalState.SUPERSEDED,
        }
    ),
    ApprovalState.APPROVED: frozenset(
        {
            ApprovalState.FILED,
            ApprovalState.BLOCKED,
            ApprovalState.SUPERSEDED,
        }
    ),
    ApprovalState.BLOCKED: frozenset(
        {
            ApprovalState.PREPARED,
            ApprovalState.REVIEWED,
            ApprovalState.SUPERSEDED,
        }
    ),
    ApprovalState.SUPERSEDED: frozenset(),
    ApprovalState.FILED: frozenset({ApprovalState.SUPERSEDED}),
}
_TERMINAL_STATES: Final[frozenset[ApprovalState]] = frozenset(
    {
        ApprovalState.SUPERSEDED,
        ApprovalState.FILED,
    }
)


class ApprovalActor(BaseModel):
    """Human actor responsible for an approval decision.

    Args:
        actor_id: Opaque user, session, or staff identifier.
        role: Reviewer role used for role-based state controls.
        display_name: Optional reviewer-facing label.

    Returns:
        A validated approval actor.

    Raises:
        pydantic.ValidationError: If the actor identifier is blank or the role is invalid.
    """

    model_config = ConfigDict(frozen=True)

    actor_id: str
    role: ReviewerRole
    display_name: str | None = None

    @field_validator("actor_id")
    @classmethod
    def _actor_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("actor_id must not be blank")
        return stripped


class ApprovalDecision(BaseModel):
    """Immutable audit record for one human approval decision.

    Args:
        decision_id: Stable decision identifier.
        target_id: Identifier of the declaration object being decided.
        target_type: Type of declaration object being decided.
        state: Approval state set by this decision.
        actor: Human actor making the decision.
        reason: Human-readable reason for the decision.
        notes: Optional reviewer notes.
        blocker_codes: Stable blocker identifiers when the decision blocks progress.
        superseded_by_decision_id: Replacement decision ID when this decision is superseded.
        filed_reference: Filing or broker handoff reference when known.
        decided_at: UTC timestamp for the decision.

    Returns:
        A validated immutable approval decision.

    Raises:
        pydantic.ValidationError: If role controls or required state metadata fail validation.
    """

    model_config = ConfigDict(frozen=True)

    decision_id: str
    target_id: str
    target_type: ApprovalTargetType = ApprovalTargetType.DECLARATION
    state: ApprovalState
    actor: ApprovalActor
    reason: str = ""
    notes: str = ""
    blocker_codes: tuple[str, ...] = Field(default_factory=tuple)
    superseded_by_decision_id: str | None = None
    filed_reference: str | None = None
    decided_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("decision_id", "target_id")
    @classmethod
    def _identifier_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("approval identifiers must not be blank")
        return stripped

    @field_validator("blocker_codes")
    @classmethod
    def _blocker_codes_not_blank(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(value.strip() for value in values if value.strip())

    @model_validator(mode="after")
    def _validate_role_and_state_metadata(self) -> Self:
        if not reviewer_role_can_set_state(self.actor.role, self.state):
            raise ValueError(
                f"role {self.actor.role.value} cannot set approval state {self.state.value}"
            )
        if self.state is ApprovalState.BLOCKED and not (self.reason.strip() or self.blocker_codes):
            raise ValueError("blocked decisions require a reason or blocker code")
        if self.state is ApprovalState.SUPERSEDED and not self.superseded_by_decision_id:
            raise ValueError("superseded decisions require superseded_by_decision_id")
        return self


class ApprovalRecord(BaseModel):
    """Current approval state and decision history for a declaration object.

    Args:
        target_id: Identifier of the declaration object being tracked.
        target_type: Type of declaration object being tracked.
        current_state: Current approval state.
        decisions: Ordered immutable decision history.
        required_review_roles: Specialist reviewer roles expected before final approval.
        created_at: UTC timestamp when the record was created.
        updated_at: UTC timestamp when the record last changed.

    Returns:
        A validated approval record for downstream review and queue workflows.

    Raises:
        pydantic.ValidationError: If identifiers are blank or the history is inconsistent.
    """

    target_id: str
    target_type: ApprovalTargetType = ApprovalTargetType.DECLARATION
    current_state: ApprovalState = ApprovalState.PREPARED
    decisions: tuple[ApprovalDecision, ...] = Field(default_factory=tuple)
    required_review_roles: tuple[ReviewerRole, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("target_id")
    @classmethod
    def _target_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("target_id must not be blank")
        return stripped

    @field_validator("required_review_roles")
    @classmethod
    def _deduplicate_required_roles(cls, values: tuple[ReviewerRole, ...]) -> tuple[ReviewerRole, ...]:
        return tuple(dict.fromkeys(values))

    @model_validator(mode="after")
    def _validate_decision_history(self) -> Self:
        if not self.decisions:
            return self

        state = ApprovalState.PREPARED
        for decision in self.decisions:
            if decision.target_id != self.target_id or decision.target_type is not self.target_type:
                raise ValueError("approval decisions must target the approval record")
            if not can_transition_approval_state(state, decision.state):
                raise ValueError(
                    f"cannot transition approval state from {state.value} to {decision.state.value}"
                )
            state = decision.state

        if state is not self.current_state:
            raise ValueError("current_state must match the latest approval decision")
        return self

    def with_decision(self, decision: ApprovalDecision) -> ApprovalRecord:
        """Return a new approval record with a validated decision appended.

        Args:
            decision: Approval decision to append to the record.

        Returns:
            New approval record with updated state and decision history.

        Raises:
            ValueError: If the decision targets a different object or violates state transitions.
            pydantic.ValidationError: If the updated record is invalid.
        """

        if decision.target_id != self.target_id or decision.target_type is not self.target_type:
            raise ValueError("approval decision target does not match record target")
        if not can_transition_approval_state(self.current_state, decision.state):
            raise ValueError(
                f"cannot transition approval state from {self.current_state.value} "
                f"to {decision.state.value}"
            )
        return type(self)(
            target_id=self.target_id,
            target_type=self.target_type,
            current_state=decision.state,
            decisions=(*self.decisions, decision),
            required_review_roles=self.required_review_roles,
            created_at=self.created_at,
            updated_at=decision.decided_at,
        )

    def reviewed_roles(self) -> set[ReviewerRole]:
        """Return specialist roles that have recorded a reviewed decision.

        Returns:
            Set of reviewer roles with at least one reviewed decision.
        """

        return {
            decision.actor.role
            for decision in self.decisions
            if decision.state is ApprovalState.REVIEWED
        }

    def missing_required_review_roles(self) -> list[ReviewerRole]:
        """Return required specialist roles that have not reviewed the target.

        Returns:
            Required reviewer roles missing from the reviewed decision history.
        """

        reviewed = self.reviewed_roles()
        return [role for role in self.required_review_roles if role not in reviewed]

    def blocking_reasons(self) -> list[str]:
        """Return reasons and blocker codes from blocking decisions.

        Returns:
            Reviewer-facing blocker labels in decision order.
        """

        reasons: list[str] = []
        for decision in self.decisions:
            if decision.state is not ApprovalState.BLOCKED:
                continue
            if decision.reason.strip():
                reasons.append(decision.reason.strip())
            reasons.extend(decision.blocker_codes)
        return reasons


def allowed_states_for_role(role: ReviewerRole) -> frozenset[ApprovalState]:
    """Return approval states a reviewer role may set.

    Args:
        role: Reviewer role to evaluate.

    Returns:
        Frozen set of approval states allowed for the role.
    """

    return _ROLE_STATE_CONTROLS[role]


def reviewer_role_can_set_state(role: ReviewerRole, state: ApprovalState) -> bool:
    """Return whether a reviewer role may set an approval state.

    Args:
        role: Reviewer role attempting the decision.
        state: Approval state the role wants to set.

    Returns:
        ``True`` when the role is allowed to set the state.
    """

    return state in allowed_states_for_role(role)


def can_transition_approval_state(
    previous_state: ApprovalState,
    next_state: ApprovalState,
) -> bool:
    """Return whether an approval state transition is valid.

    Args:
        previous_state: Current approval state before the decision.
        next_state: Approval state requested by the decision.

    Returns:
        ``True`` when the transition is allowed.
    """

    return previous_state is next_state or next_state in _STATE_TRANSITIONS[previous_state]


def is_terminal_approval_state(state: ApprovalState) -> bool:
    """Return whether a state ends normal approval processing.

    Args:
        state: Approval state to inspect.

    Returns:
        ``True`` for filed or superseded approval records.
    """

    return state in _TERMINAL_STATES
