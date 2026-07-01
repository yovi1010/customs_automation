"""Tests for packet readiness lifecycle derivation and serialization."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.packet_readiness import (
    PacketReadinessStatus,
    build_packet_readiness_state,
    mark_packet_approved,
    mark_packet_exported,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.batch.models import BatchJob


def _queue_item(
    issue_id: str,
    severity: str,
    *,
    status: str = "open",
) -> ReviewQueueItem:
    """Return a synthetic review queue item for lifecycle tests."""

    return ReviewQueueItem(
        issue_id=issue_id,
        severity=severity,
        section=PacketReviewIssueSection.OTHER,
        title="Synthetic packet issue",
        message="Synthetic packet issue for readiness lifecycle tests.",
        status=status,
    )


def test_blocking_issue_maps_to_blocked_readiness() -> None:
    """An open blocking queue issue should block packet readiness."""

    queue = ReviewQueue(
        items=[
            _queue_item("missing_primary_goods_invoice", "blocking"),
            _queue_item("ocr_quality:synthetic.pdf:1", "info"),
        ]
    )

    state = build_packet_readiness_state(queue)

    assert state.status == PacketReadinessStatus.BLOCKED
    assert state.open_blocking_issue_ids == ["missing_primary_goods_invoice"]
    assert state.unresolved_issue_ids == [
        "missing_primary_goods_invoice",
        "ocr_quality:synthetic.pdf:1",
    ]


def test_review_issue_maps_to_needs_review_readiness() -> None:
    """An open review-required issue should require human review."""

    queue = ReviewQueue(
        items=[
            _queue_item(
                "missing_fact:invoice.invoice_number",
                "review_required",
            )
        ]
    )

    state = build_packet_readiness_state(queue)

    assert state.status == PacketReadinessStatus.NEEDS_REVIEW
    assert state.open_review_issue_ids == ["missing_fact:invoice.invoice_number"]
    assert state.open_blocking_issue_ids == []


def test_all_blocking_and_review_issues_resolved_maps_to_ready_for_declaration() -> None:
    """Resolved blocking/review issues should allow declaration preparation."""

    queue = ReviewQueue(
        items=[
            _queue_item(
                "missing_primary_goods_invoice",
                "blocking",
                status="resolved",
            ),
            _queue_item(
                "missing_fact:invoice.invoice_number",
                "review_required",
                status="corrected",
            ),
        ]
    )

    state = build_packet_readiness_state(queue, required_documents_present=True)

    assert state.status == PacketReadinessStatus.READY_FOR_DECLARATION
    assert state.open_blocking_issue_ids == []
    assert state.open_review_issue_ids == []
    assert state.unresolved_issue_ids == []
    assert state.all_issue_ids == [
        "missing_primary_goods_invoice",
        "missing_fact:invoice.invoice_number",
    ]


def test_approval_action_marks_packet_approved() -> None:
    """Explicit reviewer approval should advance ready packets to approved."""

    ready_state = build_packet_readiness_state(ReviewQueue(items=[]))

    approved_state = mark_packet_approved(ready_state)

    assert approved_state.status == PacketReadinessStatus.APPROVED
    assert approved_state.reviewer_approved is True
    assert approved_state.export_completed is False


def test_export_action_marks_exported_and_preserves_unresolved_issues() -> None:
    """Export lifecycle state should keep unresolved issue IDs visible."""

    queue = ReviewQueue(
        items=[
            _queue_item(
                "invoice_total_mismatch",
                "review_required",
            )
        ]
    )
    state = build_packet_readiness_state(queue)

    exported_state = mark_packet_exported(state)

    assert exported_state.status == PacketReadinessStatus.EXPORTED
    assert exported_state.export_completed is True
    assert exported_state.unresolved_issue_ids == ["invoice_total_mismatch"]
    assert exported_state.open_review_issue_ids == ["invoice_total_mismatch"]


def test_readiness_state_serializes_in_batch_job_state() -> None:
    """Batch job state should carry serialized packet readiness."""

    state = build_packet_readiness_state(ReviewQueue(items=[]))
    job = BatchJob(job_id="packet-readiness-serialization", packet_readiness=state)

    payload = job.model_dump(mode="json")

    assert payload["packet_readiness"]["status"] == "ready_for_declaration"
    assert payload["packet_readiness"]["required_documents_present"] is True
    assert payload["packet_readiness"]["unresolved_issue_ids"] == []
