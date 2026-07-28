"""Tests for completed batch jobs with no declarable goods lines."""

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import PacketBlockerState, ProgressiveReviewTable
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsLineCandidate,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityIssue,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from tests.batch_session_scope import bind_job_to_client

NO_NORMALIZED_LINES_MESSAGE = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)


def test_completed_empty_batch_without_canonical_blocker_does_not_blame_ocr() -> None:
    """An unknown zero-row state must not be mislabeled as failed extraction."""
    set_lang("en")
    job = BatchJob(
        job_id="empty-goods",
        status=JobStatus.COMPLETE,
        total_items=0,
        processed_items=0,
        items=[],
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "No goods line items extracted" not in html
    assert "Packet cannot advance" in html
    assert "review-ag-grid" not in html
    assert "approve-selected-btn" not in html


def test_batch_status_complete_zero_items_renders_generic_blocker_state() -> None:
    """The status endpoint must not infer an extraction failure from zero items."""
    from app.main import app, batch_processor

    set_lang("en")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="empty-status",
        status=JobStatus.COMPLETE,
        total_items=0,
        processed_items=0,
        items=[],
    )
    client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "vibe-packet-blocker-card" in response.text
    assert "No goods line items extracted" not in response.text
    assert f"/batch/review/{job.job_id}" not in response.text
    assert "Internal Server Error" not in response.text


def test_batch_status_error_renders_terminal_failure_state() -> None:
    """Failed jobs should stop polling without exposing raw backend errors."""
    from app.main import app, batch_processor

    set_lang("en")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="failed-status",
        status=JobStatus.ERROR,
        total_items=0,
        processed_items=0,
        error=(
            "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': "
            "'Your project has exceeded its monthly spending cap. Please go to AI Studio.'}}"
        ),
    )
    client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "Възникна неочаквана грешка" in response.text
    assert (
        "Системата не успя да обработи заявката поради временно претоварване."
        in response.text
    )
    assert "Какво да направите" not in response.text
    assert "Опитай отново" in response.text
    assert "vibe-batch-error-retry-btn" in response.text
    assert "vibe-batch-error-icon" not in response.text
    assert "vibe-batch-progress-track" not in response.text
    assert "429" not in response.text
    assert "RESOURCE_EXHAUSTED" not in response.text
    assert "AI Studio" not in response.text
    assert "{'error'" not in response.text
    assert "hx-get" not in response.text


def test_batch_status_no_normalized_lines_renders_recovery_state() -> None:
    """No-lines document-bundle failures should reuse the localized recovery UI."""
    from app.main import app, batch_processor

    set_lang("bg")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="no-normalized-lines",
        status=JobStatus.ERROR,
        total_items=0,
        processed_items=0,
        items=[],
        error=NO_NORMALIZED_LINES_MESSAGE,
        document_bundle=DocumentBundle(bundle_id="empty-bundle"),
    )
    client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "vibe-empty-state-card" in response.text
    assert "Не са извлечени стокови редове" in response.text
    assert 'hx-get="/batch/ocr/run"' in response.text
    assert 'onclick="history.back()"' not in response.text
    assert "Използвайте транспортните фактури" not in response.text
    assert NO_NORMALIZED_LINES_MESSAGE not in response.text
    assert "vibe-batch-error-icon" not in response.text


def test_batch_status_blocked_before_decision_renders_actual_packet_blocker() -> None:
    """A generic pre-decision blocker must not impersonate missing goods."""
    from app.main import app, batch_processor

    set_lang("bg")
    batch_processor.clear_jobs()
    job = BatchJob(
        job_id="blocked-before-decision",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        total_items=0,
        processed_items=0,
        items=[],
        error="Packet blocked before decision: Primary commercial invoice did not yield declaration goods lines.",
        document_bundle=DocumentBundle(bundle_id="blocked-before-decision-bundle"),
    )
    client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert "vibe-packet-blocker-card" in response.text
    assert "Пакетът не може да продължи" in response.text
    assert "Не са извлечени стокови редове" not in response.text
    assert "Packet blocked before decision" not in response.text
    assert "vibe-batch-error-icon" not in response.text


def test_packet_blocker_routes_once_to_canonical_review_without_evidence_dump() -> None:
    """Hard stops do not duplicate the canonical field-level decision queue."""

    set_lang("bg")
    job = BatchJob(
        job_id="blocker-resolution",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=DocumentBundle(bundle_id="blocker-resolution-bundle"),
        document_validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.BLOCKED,
            can_process=False,
            blocking_issue_count=1,
            issues=[
                DocumentValidationIssue(
                    issue_id="bundle_conflict:goods_value",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="invoice.goods_value",
                    document="commercial_invoice.pdf",
                    message="Approved evidence conflict: invoice.goods_value",
                    evidence_snippets=["BULTEM LTD BG:126705405 City Haskovo"],
                )
            ],
        ),
    )

    html = to_xml(PacketBlockerState(job.job_id, job))

    assert "Прегледайте необходимите решения" in html
    assert "Отвори прегледа на пакета" in html
    assert f'href="/batch/packet-review/{job.job_id}/surface"' in html
    assert html.count("vibe-packet-blocker-resolution-card") == 1
    assert "commercial_invoice.pdf" not in html
    assert "invoice.goods_value" not in html
    assert "BULTEM LTD BG:126705405 City Haskovo" not in html


def test_multiple_primary_blocker_hides_internal_candidate_metrics() -> None:
    """The blocker should route to review without exposing pipeline metrics."""

    from app.main import app, batch_processor

    set_lang("en")
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            DocumentValidationIssue(
                issue_id="multiple_primary_goods_invoices",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                message="Multiple primary commercial invoice segments are selected.",
                suggested_action=(
                    "Keep one primary invoice and set the others to supporting or ignore."
                ),
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )
    job = BatchJob(
        job_id="multiple-primary-blocker",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        total_items=0,
        processed_items=0,
        items=[],
        error="Packet validation blocked before decisions.",
        document_bundle=DocumentBundle(
            bundle_id="multiple-primary-bundle",
            goods_candidates=[
                GoodsLineCandidate(description="Synthetic goods row A"),
                GoodsLineCandidate(description="Synthetic goods row B"),
            ],
        ),
        document_validation_report=report,
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "No goods line items extracted" not in html
    assert "Review the required decisions" in html
    assert "Open packet review" in html
    assert "Extracted candidate rows" not in html
    assert "Reviewed/normalized rows" not in html

    batch_processor.clear_jobs()
    client = TestClient(app)
    client.post("/i18n/switch/en")
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)
    for path in (
        f"/batch/status/{job.job_id}",
        f"/batch/review/{job.job_id}",
    ):
        response = client.get(path)
        assert response.status_code == 200
        assert "No goods line items extracted" not in response.text
        assert "Review the required decisions" in response.text
        assert "Open packet review" in response.text
        assert "Extracted candidate rows" not in response.text
        assert "Reviewed/normalized rows" not in response.text


def test_line_set_blocker_renders_its_review_issue_not_empty_goods() -> None:
    """Line identity failures retain their own safe issue and reviewer action."""

    set_lang("en")
    job = BatchJob(
        job_id="line-set-blocker",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        total_items=0,
        processed_items=0,
        items=[],
        error="Line-set integrity requires review before decisions.",
        document_bundle=DocumentBundle(bundle_id="line-set-bundle"),
        line_set_integrity=LineSetIntegrityReport(
            status=LineSetIntegrityStatus.BLOCKED,
            issues=(
                LineSetIntegrityIssue(
                    issue_id="line_set.review.normalization.unexplained_line_loss.synthetic",
                    code="unexplained_line_loss",
                    severity="blocking",
                    reason="A reviewed source row is missing after normalization.",
                    reviewer_action="Restore the missing reviewed row before classification.",
                ),
            ),
        ),
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "No goods line items extracted" not in html
    assert "Review the required decisions" in html
    assert "Open packet review" in html
    assert f'href="/batch/packet-review/{job.job_id}/surface"' in html
    assert "line_set_review_normalization_unexplained_line_loss_synthetic" not in html
