"""Packet readiness lifecycle state for document-packet workflows."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.review_queue import (
        ReviewQueue,
        ReviewQueueItem,
    )


class PacketReadinessStatus(StrEnum):
    """Explicit packet readiness lifecycle states.

    These states describe workflow readiness for human review and export
    workpapers. They do not represent legal advice or autonomous filing.
    """

    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    READY_FOR_DECLARATION = "ready_for_declaration"
    APPROVED = "approved"
    EXPORTED = "exported"


class PacketReadinessState(BaseModel):
    """Serializable packet readiness state derived from review queue state.

    Args:
        status: Current packet readiness lifecycle state.
        required_documents_present: Whether required packet documents are
            present and confirmed by validation.
        reviewer_approved: Whether a reviewer explicitly approved the packet.
        export_completed: Whether an export action completed.
        open_blocking_issue_ids: Open blocking issue IDs that remain visible.
        open_review_issue_ids: Open review-required issue IDs that remain
            visible.
        open_info_issue_ids: Open informational issue IDs carried for audit.
        unresolved_issue_ids: All currently open issue IDs, including info.
        all_issue_ids: All issue IDs known to the queue, resolved or open.
        status_reason: Short reviewer-facing rationale for the status.
    """

    status: PacketReadinessStatus
    required_documents_present: bool = True
    reviewer_approved: bool = False
    export_completed: bool = False
    open_blocking_issue_ids: list[str] = Field(default_factory=list)
    open_review_issue_ids: list[str] = Field(default_factory=list)
    open_info_issue_ids: list[str] = Field(default_factory=list)
    unresolved_issue_ids: list[str] = Field(default_factory=list)
    all_issue_ids: list[str] = Field(default_factory=list)
    status_reason: str = ""


def build_packet_readiness_state(
    review_queue: ReviewQueue | None = None,
    *,
    required_documents_present: bool = True,
    reviewer_approved: bool = False,
    export_completed: bool = False,
) -> PacketReadinessState:
    """Derive packet readiness from queue state and explicit lifecycle flags.

    Args:
        review_queue: Issue-focused packet review queue, when available.
        required_documents_present: Whether required packet documents were
            present/confirmed by validation.
        reviewer_approved: Whether a reviewer explicitly approved the packet.
        export_completed: Whether export generation completed.

    Returns:
        Packet readiness state that preserves unresolved issue IDs for audit.
    """

    items = list(review_queue.items) if review_queue is not None else []
    open_items = [item for item in items if item.status == "open"]
    open_blocking_issue_ids = _issue_ids_for_severity(open_items, "blocking")
    non_waivable_ids = [
        item.issue_id
        for item in items
        if item.issue_id.startswith("invoice_arithmetic:")
    ]
    open_blocking_issue_ids = list(
        dict.fromkeys([*open_blocking_issue_ids, *non_waivable_ids])
    )
    open_review_issue_ids = _issue_ids_for_severity(open_items, "review_required")
    open_info_issue_ids = _issue_ids_for_severity(open_items, "info")
    unresolved_issue_ids = [item.issue_id for item in open_items]
    all_issue_ids = [item.issue_id for item in items]

    status, reason = _derive_readiness_status(
        required_documents_present=required_documents_present,
        reviewer_approved=reviewer_approved,
        export_completed=export_completed,
        open_blocking_issue_ids=open_blocking_issue_ids,
        open_review_issue_ids=open_review_issue_ids,
    )
    return PacketReadinessState(
        status=status,
        required_documents_present=required_documents_present,
        reviewer_approved=reviewer_approved,
        export_completed=export_completed,
        open_blocking_issue_ids=open_blocking_issue_ids,
        open_review_issue_ids=open_review_issue_ids,
        open_info_issue_ids=open_info_issue_ids,
        unresolved_issue_ids=unresolved_issue_ids,
        all_issue_ids=all_issue_ids,
        status_reason=reason,
    )


def mark_packet_approved(state: PacketReadinessState) -> PacketReadinessState:
    """Return readiness state after explicit reviewer approval.

    Args:
        state: Existing packet readiness state.

    Returns:
        Updated state preserving all unresolved issue IDs.
    """

    if _has_non_waivable_arithmetic_blocker(state.open_blocking_issue_ids):
        raise ValueError(
            "non-waivable invoice arithmetic blockers must be corrected and rerun"
        )
    return state.model_copy(
        update={
            "status": PacketReadinessStatus.APPROVED,
            "reviewer_approved": True,
            "status_reason": (
                "Reviewer explicitly approved the packet for declaration "
                "preparation; unresolved issue IDs remain preserved for audit."
            ),
        }
    )


def mark_packet_exported(state: PacketReadinessState) -> PacketReadinessState:
    """Return readiness state after export generation completed.

    Args:
        state: Existing packet readiness state.

    Returns:
        Updated state preserving all unresolved issue IDs.
    """

    if _has_non_waivable_arithmetic_blocker(state.open_blocking_issue_ids):
        raise ValueError(
            "non-waivable invoice arithmetic blockers must be corrected and rerun"
        )
    return state.model_copy(
        update={
            "status": PacketReadinessStatus.EXPORTED,
            "export_completed": True,
            "status_reason": (
                "Export workpaper completed; unresolved issue IDs remain "
                "preserved for human review and audit."
            ),
        }
    )


def _derive_readiness_status(
    *,
    required_documents_present: bool,
    reviewer_approved: bool,
    export_completed: bool,
    open_blocking_issue_ids: list[str],
    open_review_issue_ids: list[str],
) -> tuple[PacketReadinessStatus, str]:
    """Return lifecycle status and reviewer-facing rationale."""

    if _has_non_waivable_arithmetic_blocker(open_blocking_issue_ids):
        return (
            PacketReadinessStatus.BLOCKED,
            "Invoice arithmetic failed; correct source values and rerun validation.",
        )
    if export_completed:
        return (
            PacketReadinessStatus.EXPORTED,
            "Export workpaper completed; this does not imply autonomous filing.",
        )
    if reviewer_approved:
        return (
            PacketReadinessStatus.APPROVED,
            "Reviewer explicitly approved the packet for declaration preparation.",
        )
    if open_blocking_issue_ids:
        return (
            PacketReadinessStatus.BLOCKED,
            "Open blocking packet issues must be resolved before declaration review.",
        )
    if open_review_issue_ids:
        return (
            PacketReadinessStatus.NEEDS_REVIEW,
            "Open review-required packet issues need human action.",
        )
    if not required_documents_present:
        return (
            PacketReadinessStatus.BLOCKED,
            "Required packet documents are missing or not confirmed.",
        )
    return (
        PacketReadinessStatus.READY_FOR_DECLARATION,
        "No open blocking or review-required packet issues remain.",
    )


def _issue_ids_for_severity(
    items: list[ReviewQueueItem],
    severity: str,
) -> list[str]:
    """Return issue IDs for open queue items with the requested severity."""

    return [item.issue_id for item in items if item.severity == severity]


def _has_non_waivable_arithmetic_blocker(issue_ids: list[str]) -> bool:
    """Return whether exact invoice arithmetic must be corrected and rerun."""

    return any(issue_id.startswith("invoice_arithmetic:") for issue_id in issue_ids)
