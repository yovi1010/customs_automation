"""Tests for completed batch jobs with no declarable goods lines."""

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable
from customs_assistant.batch.document_intelligence import DocumentBundle
from customs_assistant.batch.models import BatchJob, JobStatus
from tests.batch_session_scope import bind_job_to_client

NO_NORMALIZED_LINES_MESSAGE = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)


def test_completed_empty_batch_renders_recovery_state() -> None:
    """A zero-item batch should not show an empty approval grid."""
    set_lang("en")
    job = BatchJob(
        job_id="empty-goods",
        status=JobStatus.COMPLETE,
        total_items=0,
        processed_items=0,
        items=[],
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "No goods line items extracted" in html
    assert "Freight, transport, service, and vehicle rows" in html
    assert "review-ag-grid" not in html
    assert "approve-selected-btn" not in html


def test_batch_status_complete_zero_items_renders_empty_state() -> None:
    """The status endpoint must visibly render complete jobs with no items."""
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
    assert "vibe-empty-state-card" in response.text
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


def test_batch_status_blocked_before_decision_renders_recovery_state() -> None:
    """Pre-decision blockers should surface the packet recovery state."""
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
    assert "vibe-empty-state-card" in response.text
    assert "Не са извлечени стокови редове" in response.text
    assert "Packet blocked before decision" not in response.text
    assert "vibe-batch-error-icon" not in response.text
