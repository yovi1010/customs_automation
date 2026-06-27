"""Route tests for the batch packet review summary partial."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from starlette.testclient import TestClient

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from app.i18n import set_lang
from customs_assistant.batch.document_intelligence import (
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewIssueSectionSummary,
    PacketReviewStatus,
    PacketReviewSummary,
)
from customs_assistant.batch.models import BatchJob, JobStatus


@pytest.fixture()
def packet_review_client() -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client and in-memory batch processor."""

    from app.main import app, batch_processor

    set_lang("en")
    batch_processor.clear_jobs()
    with TestClient(app) as client:
        yield client, batch_processor
    batch_processor.clear_jobs()


def _issue(
    issue_id: str,
    section: PacketReviewIssueSection,
    *,
    severity: DocumentValidationSeverity,
    field_key: str,
    document: str = "synthetic_invoice.pdf",
    page_range: list[int] | None = None,
    message: str = "Synthetic packet review issue.",
    suggested_action: str = "Review the synthetic packet issue.",
) -> PacketReviewIssueCard:
    """Return a synthetic packet issue card for UI tests."""

    return PacketReviewIssueCard(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        document=document,
        page_range=page_range or [],
        message=message,
        suggested_action=suggested_action,
        section=section,
    )


def _summary(
    status: PacketReviewStatus,
    issues: list[PacketReviewIssueCard],
) -> PacketReviewSummary:
    """Return a packet summary with grouped sections derived from issues."""

    sections: list[PacketReviewIssueSectionSummary] = []
    for section in PacketReviewIssueSection:
        section_issues = [issue for issue in issues if issue.section == section]
        if section_issues:
            sections.append(
                PacketReviewIssueSectionSummary(
                    section=section,
                    issue_count=len(section_issues),
                    issues=section_issues,
                )
            )
    return PacketReviewSummary(
        status=status,
        validation_status=(
            DocumentValidationStatus.BLOCKED
            if status == PacketReviewStatus.BLOCKED
            else DocumentValidationStatus.REVIEW_REQUIRED
            if status == PacketReviewStatus.NEEDS_REVIEW
            else DocumentValidationStatus.PASS
        ),
        can_process=status != PacketReviewStatus.BLOCKED,
        issue_count=len(issues),
        blocking_issue_count=sum(
            issue.severity == DocumentValidationSeverity.BLOCKING
            for issue in issues
        ),
        review_issue_count=sum(
            issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
            for issue in issues
        ),
        issues=issues,
        issue_sections=sections,
    )


def _store_job(batch_processor: object, job: BatchJob) -> None:
    """Store a synthetic job in the app batch processor."""

    batch_processor.jobs[job.job_id] = job


def test_packet_review_partial_renders_ready_summary_present(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """A ready packet summary should render status, counts, and empty issue copy."""

    client, batch_processor = packet_review_client
    job = BatchJob(
        job_id="packet-ready",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.READY, []),
    )
    _store_job(batch_processor, job)

    response = client.get("/batch/packet-review/packet-ready")

    assert response.status_code == 200
    assert 'id="packet-review-summary"' in response.text
    assert "Packet review" in response.text
    assert "ready" in response.text
    assert "Issues: 0" in response.text
    assert "Blocking issues: 0" in response.text
    assert "Review issues: 0" in response.text
    assert "No packet review issues." in response.text


def test_packet_review_partial_handles_summary_absent(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """A job without packet review state should render a not-checked empty state."""

    client, batch_processor = packet_review_client
    _store_job(
        batch_processor,
        BatchJob(job_id="packet-absent", status=JobStatus.COMPLETE),
    )

    response = client.get("/batch/packet-review/packet-absent")

    assert response.status_code == 200
    assert "Packet review" in response.text
    assert "not_checked" in response.text
    assert "No packet review summary is available" in response.text


def test_packet_review_partial_renders_blocked_packet_issues(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Blocking packet issues should show status, counts, source, pages, and action."""

    client, batch_processor = packet_review_client
    blocking_issue = _issue(
        "missing_primary_goods_invoice",
        PacketReviewIssueSection.PRIMARY_INVOICE,
        severity=DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
        document="synthetic_invoice.pdf",
        page_range=[1, 2],
        message="Primary commercial invoice is missing.",
        suggested_action="Upload or confirm the primary commercial invoice.",
    )
    job = BatchJob(
        job_id="packet-blocked",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.BLOCKED, [blocking_issue]),
    )
    _store_job(batch_processor, job)

    response = client.get("/batch/packet-review/packet-blocked")

    assert response.status_code == 200
    assert "blocked" in response.text
    assert "Blocking issues: 1" in response.text
    assert "Review issues: 0" in response.text
    assert "Primary invoice (1)" in response.text
    assert "Primary commercial invoice is missing." in response.text
    assert "Document: synthetic_invoice.pdf" in response.text
    assert "Pages: 1-2" in response.text
    assert "Suggested action: Upload or confirm the primary commercial invoice." in response.text


def test_packet_review_partial_renders_review_required_grouped_issues(
    packet_review_client: tuple[TestClient, object],
) -> None:
    """Review-required packet issues should render grouped sections and details."""

    client, batch_processor = packet_review_client
    issues = [
        _issue(
            "missing_fact:invoice.invoice_number",
            PacketReviewIssueSection.INVOICE_FACTS,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="invoice.invoice_number",
            document="synthetic_invoice.pdf",
            page_range=[3],
            message="Invoice number needs reviewer confirmation.",
            suggested_action="Confirm the invoice number from the source document.",
        ),
        _issue(
            "missing_fact:transport.container_number",
            PacketReviewIssueSection.TRANSPORT,
            severity=DocumentValidationSeverity.REVIEW_REQUIRED,
            field_key="transport.container_number",
            document="synthetic_transport.pdf",
            page_range=[4, 5],
            message="Transport reference is missing.",
            suggested_action="Add the transport reference if available.",
        ),
    ]
    job = BatchJob(
        job_id="packet-review-required",
        status=JobStatus.COMPLETE,
        packet_review_summary=_summary(PacketReviewStatus.NEEDS_REVIEW, issues),
    )
    _store_job(batch_processor, job)

    response = client.get("/batch/packet-review/packet-review-required")

    assert response.status_code == 200
    assert "needs_review" in response.text
    assert "Blocking issues: 0" in response.text
    assert "Review issues: 2" in response.text
    assert "Invoice facts (1)" in response.text
    assert "Transport (1)" in response.text
    assert "Invoice number needs reviewer confirmation." in response.text
    assert "Document: synthetic_invoice.pdf" in response.text
    assert "Pages: 3" in response.text
    assert "Suggested action: Confirm the invoice number from the source document." in response.text
    assert "Transport reference is missing." in response.text
    assert "Document: synthetic_transport.pdf" in response.text
    assert "Pages: 4-5" in response.text
