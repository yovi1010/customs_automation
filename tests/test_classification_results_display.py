"""Regression tests for the end-user classification results renderer."""

from datetime import UTC, datetime

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import BatchJob, JobStatus


def _approved_job_waiting_for_classification(
    status: JobStatus = JobStatus.AWAITING_REVIEW,
) -> BatchJob:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-results-pending",
        packet_id="classification-results-pending",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=1,
        reviewed_values={},
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="goods-001",
                description="PVC INOVYN 267RC",
                currency="EUR",
                origin_country="BE",
            ),
        ),
        actor_id="reviewer-1",
        created_at=datetime.now(UTC),
    )
    ledger = PacketSnapshotLedger.empty(
        packet_id="classification-results-pending",
        owner_id="owner-1",
    ).add_snapshot(snapshot)
    ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="owner-1",
        reason="Reviewed packet approved",
        approved_at=datetime.now(UTC),
    )
    return BatchJob(
        job_id="classification-results-pending",
        owner_id="owner-1",
        status=status,
        total_items=1,
        processed_items=0,
        items=[],
        packet_snapshot_ledger=ledger,
    )


def test_approved_transition_displays_pending_classification_row_and_polls() -> None:
    """The approval-to-classification handoff must never render an empty grid."""

    set_lang("bg")
    html = to_xml(
        ProgressiveReviewTable(
            "classification-results-pending",
            _approved_job_waiting_for_classification(),
        )
    )

    assert '"description": "PVC INOVYN 267RC"' in html
    assert '"classification_confidence": "pending"' in html
    assert 'id="classification-results-poller"' in html
    assert 'hx-get="/batch/review/classification-results-pending"' in html
    assert "if (event.data.workflow_key === 'processing') return;" in html
    assert "Обработват се данни: 0 от 1 артикула" in html


def test_processing_transition_keeps_pending_classification_row_visible() -> None:
    """Starting the worker must not make the approved row disappear again."""

    set_lang("bg")
    html = to_xml(
        ProgressiveReviewTable(
            "classification-results-pending",
            _approved_job_waiting_for_classification(JobStatus.PROCESSING),
        )
    )

    assert '"description": "PVC INOVYN 267RC"' in html
    assert '"classification_confidence": "pending"' in html
    assert 'id="classification-results-poller"' not in html
    assert "new EventSource(`/batch/stream/${jobId}?cursor=${lastItemCursor}`)" in html
