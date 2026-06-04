"""Reproduce Ticket 1 batch results workspace clutter before the fix."""

from __future__ import annotations

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.models import ConfidenceLevel

ROOT_DIR = Path(__file__).resolve().parents[2]


def _completed_job() -> BatchJob:
    """Return a completed batch with reviewable rows for the results table."""

    return BatchJob(
        job_id="ticket-1-declutter",
        status=JobStatus.COMPLETE,
        total_items=2,
        processed_items=2,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Industrial timing controller",
                taric_code="8537109899",
                status=ItemStatus.SUCCESS,
                classification_confidence=ConfidenceLevel.MEDIUM,
                origin_country="CN",
                invoice_value=1288.4,
                duty_amount=38.65,
                clarification_needed="Clarification needed",
            ),
            ProcessedLineItem(
                line_number=2,
                description="Steel threaded bolt",
                taric_code="7318159598",
                status=ItemStatus.REQUIRES_INPUT,
                classification_confidence=ConfidenceLevel.LOW,
                regulatory_warnings=[
                    "Anti-dumping duty manufacturer-specific review required"
                ],
            ),
        ],
    )


def test_ticket_1_batch_results_workspace_is_decluttered() -> None:
    """Completed batch results should remove filters and merge noisy columns."""

    set_lang("en")
    html = to_xml(ProgressiveReviewTable("ticket-1-declutter", _completed_job()))
    source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "batch-review-queue-filters" not in html
    assert "Broker workflow feedback" not in html
    assert "batch-review-secondary-actions" in html
    assert "Audit pack" in html
    assert "Audit JSON" in html

    assert '"status": t("batch.status_header").upper()' in source
    assert "headerName: i18n.status" in source
    assert "batch-review-status-cell" in source
    assert "batch-review-status-reason" not in source
    assert "batch-review-status-stack" not in source
    assert "title=\"" in source
    assert "headerName: i18n.review_reason" not in source
    assert "headerName: i18n.owner" not in source
    assert "field: 'assigned_owner'" not in source

    assert "conf-badge" not in source
    assert "batch-review-confidence" in source
    assert ".batch-review-confidence-dot" in css
    assert ".batch-review-status-reason" not in css
