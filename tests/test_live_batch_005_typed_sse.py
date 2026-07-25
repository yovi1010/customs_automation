"""Regression tests for typed, resumable BATCH review SSE events."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

from fasthtml.core import to_xml
from pydantic import BaseModel
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ProgressiveReviewTable
from customs_assistant.batch.document_intelligence import (
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewIssueSectionSummary,
    PacketReviewStatus,
    PacketReviewSummary,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from customs_assistant.batch.sse_events import json_safe_model_payload
from customs_assistant.core.models import Alternative, ConfidenceLevel
from tests.batch_session_scope import bind_job_to_client


class _ComplexPayload(BaseModel):
    """Payload containing values rejected by plain ``json.dumps``."""

    amount: Decimal
    declaration_date: date
    decided_at: datetime
    status: ItemStatus
    alternative: Alternative


def _event_payloads(body: str, event_name: str) -> list[dict[str, object]]:
    """Return decoded payloads for one SSE event type."""

    blocks = [block for block in body.split("\n\n") if block.strip()]
    payloads: list[dict[str, object]] = []
    for block in blocks:
        lines = block.splitlines()
        if f"event: {event_name}" not in lines:
            continue
        data_line = next(line for line in lines if line.startswith("data: "))
        payloads.append(json.loads(data_line.removeprefix("data: ")))
    return payloads


def test_json_safe_model_payload_serializes_complex_pydantic_values() -> None:
    """Typed SSE payloads must be JSON-safe before entering the transport."""

    payload = json_safe_model_payload(
        _ComplexPayload(
            amount=Decimal("616.09"),
            declaration_date=date(2024, 12, 4),
            decided_at=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
            status=ItemStatus.SUCCESS,
            alternative=Alternative(
                code="6806209000",
                description="Expanded mineral materials",
                reason_rejected="Reviewer confirmation required",
            ),
        )
    )

    assert payload == {
        "amount": "616.09",
        "declaration_date": "2024-12-04",
        "decided_at": "2026-07-14T12:30:00Z",
        "status": "success",
        "alternative": {
            "code": "6806209000",
            "description": "Expanded mineral materials",
            "reason_rejected": "Reviewer confirmation required",
        },
    }


def test_completed_stream_delivers_item_once_and_resumes_from_cursor() -> None:
    """A reconnect cursor must not replay an item already applied to the grid."""

    from app.main import app, batch_processor

    set_lang("en")
    batch_processor.clear_jobs()
    client = TestClient(app)
    invoice_issue = PacketReviewIssueCard(
        issue_id="missing_fact:invoice.invoice_number",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="invoice.invoice_number",
        document="commercial_invoice.pdf",
        page_range=[1],
        message="Invoice number needs reviewer confirmation.",
        suggested_action="Confirm the invoice number.",
        section=PacketReviewIssueSection.INVOICE_FACTS,
    )
    packet_summary = PacketReviewSummary(
        status=PacketReviewStatus.NEEDS_REVIEW,
        validation_status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        issue_count=1,
        review_issue_count=1,
        issues=[invoice_issue],
        issue_sections=[
            PacketReviewIssueSectionSummary(
                section=PacketReviewIssueSection.INVOICE_FACTS,
                issue_count=1,
                issues=[invoice_issue],
            )
        ],
    )
    job = BatchJob(
        job_id="typed-sse-complete",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Expanded perlite",
                taric_code="6806209000",
                invoice_value=Decimal("616.09"),
                currency="EUR",
                status=ItemStatus.SUCCESS,
                classification_confidence=ConfidenceLevel.HIGH,
                classification_decided_at=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
                alternatives=[
                    Alternative(
                        code="6806209000",
                        description="Expanded mineral materials",
                        reason_rejected="More specific evidence selected",
                    )
                ],
            )
        ],
        packet_review_summary=packet_summary,
    )
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    first = client.get(f"/batch/stream/{job.job_id}")
    resumed = client.get(
        f"/batch/stream/{job.job_id}?cursor=1",
        headers={"Last-Event-ID": "1"},
    )

    assert first.status_code == 200
    assert first.text.count("event: item") == 1
    assert "id: 1" in first.text
    item_payload = _event_payloads(first.text, "item")[0]
    assert item_payload["cursor"] == 1
    assert item_payload["item"]["classification_confidence"] == "high"
    assert item_payload["item"]["classification_decided_at"] == "2026-07-14T12:30:00Z"
    assert item_payload["item"]["alternatives"][0]["code"] == "6806209000"
    assert item_payload["row"]["description"] == "Expanded perlite"
    assert item_payload["row"]["taric_code"] == "6806.20.90"
    assert item_payload["row"]["packet_review_sections"] == ["invoice_facts"]
    assert resumed.status_code == 200
    assert "event: item" not in resumed.text
    assert _event_payloads(resumed.text, "complete") == [
        {"status": "complete", "total": 1, "processed": 1}
    ]


def test_progressive_review_client_deduplicates_inserts_and_polls_on_failure() -> None:
    """The client must add absent rows once and expose its polling recovery state."""

    set_lang("en")
    job = BatchJob(
        job_id="typed-sse-processing",
        status=JobStatus.PROCESSING,
        total_items=1,
        processed_items=0,
        items=[],
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "const deliveredItemEventIds = new Set();" in html
    assert "if (deliveredItemEventIds.has(eventId)) return;" in html
    assert "const streamedRow = data.row;" in html
    assert "?cursor=${lastItemCursor}" in html
    assert "applyTransaction({ add: [rowData] })" in html
    assert "batch-stream-recovery" in html
    assert "/batch/progress/${jobId}" in html
    assert "activatePollingFallback" in html
    assert "Live updates were interrupted" in html
