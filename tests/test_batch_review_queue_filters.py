"""Focused tests for SPR-037 batch review queue filters."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable, ReviewFocusSummary
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    OriginEvidenceAttachment,
    OriginProofAcknowledgement,
    ProcessedLineItem,
)
from customs_assistant.batch.review_queue import (
    BatchReviewQueueFilters,
    ReviewQueueApprovalStatus,
    ReviewQueueIssue,
    available_review_queue_owners,
    build_review_queue_rows,
    filter_review_queue_rows,
    unassigned_owner_filter_value,
)
from customs_assistant.core.models import ConfidenceLevel


def _review_items() -> list[ProcessedLineItem]:
    """Return representative review queue items for filter tests."""

    return [
        ProcessedLineItem(
            line_number=1,
            description="Steel bolt",
            taric_code="7318159598",
            status=ItemStatus.SUCCESS,
            classification_confidence=ConfidenceLevel.LOW,
            regulatory_measure_type_ids=[552],
            regulatory_warnings=["Anti-dumping duty (measure type 552) manufacturer-specific review required"],
        ),
        ProcessedLineItem(
            line_number=2,
            description="Cotton shirt",
            taric_code="6205200000",
            status=ItemStatus.SUCCESS,
            requires_proof_review=True,
            required_documents=["Statement on origin"],
        ),
        ProcessedLineItem(
            line_number=3,
            description="Industrial machine",
            taric_code="8479899790",
            status=ItemStatus.REQUIRES_INPUT,
            valuation_method_used="Awaiting Method D Data",
        ),
        ProcessedLineItem(
            line_number=4,
            description="Laptop computer",
            taric_code="8471300000",
            status=ItemStatus.SUCCESS,
        ),
        ProcessedLineItem(
            line_number=5,
            description="Laptop   computer",
            taric_code="8471300000",
            status=ItemStatus.SUCCESS,
        ),
    ]


def test_review_queue_rows_derive_requested_issue_filters() -> None:
    """Queue metadata covers low confidence, blocked, missing data, and duplicates."""

    rows = build_review_queue_rows(_review_items())

    assert ReviewQueueIssue.LOW_CONFIDENCE in rows[0].issue_keys
    assert ReviewQueueIssue.BLOCKED_REGULATORY_RISK in rows[0].issue_keys
    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF in rows[1].issue_keys
    assert ReviewQueueIssue.MISSING_VALUATION_DATA in rows[2].issue_keys
    assert ReviewQueueIssue.DUPLICATE_PRODUCT in rows[3].issue_keys
    assert ReviewQueueIssue.DUPLICATE_PRODUCT in rows[4].issue_keys

    assert [row.idx for row in filter_review_queue_rows(rows, BatchReviewQueueFilters(issue=ReviewQueueIssue.LOW_CONFIDENCE))] == [0]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(issue=ReviewQueueIssue.BLOCKED_REGULATORY_RISK),
        )
    ] == [0]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(issue=ReviewQueueIssue.MISSING_ORIGIN_PROOF),
        )
    ] == [1]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(issue=ReviewQueueIssue.MISSING_VALUATION_DATA),
        )
    ] == [2]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(issue=ReviewQueueIssue.DUPLICATE_PRODUCT),
        )
    ] == [3, 4]


def test_review_queue_accepts_physical_origin_acknowledgement_not_failed_upload() -> None:
    """Physical acknowledgement clears proof issue; failed upload metadata does not."""

    acknowledged = ProcessedLineItem(
        line_number=1,
        description="Paper proof row",
        taric_code="6205200000",
        required_documents=["Statement on origin"],
        requires_proof_review=True,
        origin_proof_acknowledgement=OriginProofAcknowledgement(
            acknowledgement_id="ack-1",
            origin_country="TR",
        ),
    )
    failed_upload = ProcessedLineItem(
        line_number=2,
        description="Failed upload row",
        taric_code="6205200000",
        required_documents=["Statement on origin"],
        origin_evidence=["Digital origin evidence attached: proof.pdf; status=failed; sha256=abc"],
        origin_citations=["proof.pdf"],
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="att-1",
                filename="proof.pdf",
                sha256="a" * 64,
                mime_type="application/pdf",
                size_bytes=10,
                extraction_status="failed",
            )
        ],
    )

    rows = build_review_queue_rows([acknowledged, failed_upload])

    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF not in rows[0].issue_keys
    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF in rows[1].issue_keys


def test_review_queue_filters_consume_future_assignment_and_approval_fields() -> None:
    """Owner and approval filters consume simple fields without defining contracts."""

    rows = build_review_queue_rows(
        [
            {
                "line_number": 1,
                "description": "Assigned approved item",
                "assignment": {"owner": "Mira"},
                "approval_status": "approved",
            },
            {
                "line_number": 2,
                "description": "Unassigned prepared item",
                "approval": {"status": "prepared"},
            },
        ]
    )

    assert available_review_queue_owners(rows) == ["Mira"]
    assert rows[0].approval_status == ReviewQueueApprovalStatus.APPROVED
    assert rows[1].approval_status == ReviewQueueApprovalStatus.READY
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(assigned_owner="Mira"),
        )
    ] == [0]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(assigned_owner=unassigned_owner_filter_value()),
        )
    ] == [1]
    assert [
        row.idx
        for row in filter_review_queue_rows(
            rows,
            BatchReviewQueueFilters(approval_status=ReviewQueueApprovalStatus.APPROVED),
        )
    ] == [0]


def test_completed_review_table_omits_queue_filter_controls() -> None:
    """Completed batch review table keeps queue metadata out of the MVP workspace."""

    set_lang("en")
    job = BatchJob(
        job_id="queue-filters",
        status=JobStatus.COMPLETE,
        total_items=5,
        processed_items=5,
        items=_review_items(),
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "batch-review-queue-filters" not in html
    assert "Low Confidence 1" not in html
    assert "Regulatory Blocked 1" not in html
    assert "Missing Origin Proof 1" not in html
    assert "Missing Valuation Data 1" not in html
    assert "Duplicate Product 2" not in html
    assert "batch-review-owner-filter" not in html
    assert "batch-review-approval-filter" not in html
    assert "doesExternalFilterPass" not in html
    assert "review_issue_keys" not in html
    assert "window.setBatchReviewWorkflowFilter" not in html
    assert "headerName: i18n.status" in html
    assert "workflow_key" in html


def test_review_focus_summary_counts_reviewed_rows_as_ready() -> None:
    """Reviewed rows should not remain in the 'Need Review' summary bucket."""

    set_lang("en")
    html = to_xml(
        ReviewFocusSummary(
            [
                {"description": "Reviewed row", "approval_status": "reviewed"},
                {"description": "Blocked row", "approval_status": "blocked"},
            ]
        )
    )

    assert "Need Review 0" in html
    assert "Ready for reviewer verification 1" in html
