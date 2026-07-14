"""Tests for the document-packet issue-focused review queue backend."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from app.i18n import set_lang
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    build_review_queue,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem


def _validation_issue(
    issue_id: str,
    severity: DocumentValidationSeverity,
    *,
    field_key: str = "invoice.invoice_number",
    document: str = "synthetic_invoice.pdf",
    message: str = "Synthetic review issue.",
    evidence_snippets: list[str] | None = None,
) -> DocumentValidationIssue:
    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        document=document,
        page_range=[1],
        message=message,
        evidence_snippets=evidence_snippets or ["Synthetic source evidence."],
        suggested_action="Review the synthetic issue.",
    )


def test_validation_issue_maps_to_review_queue_item() -> None:
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _validation_issue(
                "missing_fact:invoice.invoice_number",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                message="Invoice number is missing.",
            )
        ],
        review_issue_count=1,
    )

    queue = build_review_queue(report)

    assert queue.review_required_count == 1
    assert [item.issue_id for item in queue.items] == [
        "missing_fact:invoice.invoice_number"
    ]
    item = queue.items[0]
    assert item.section == PacketReviewIssueSection.INVOICE_FACTS
    assert item.source_type == "validation"
    assert item.field_keys == ["invoice.invoice_number"]
    assert item.affected_documents == ["synthetic_invoice.pdf"]
    assert item.evidence_snippets == ["Synthetic source evidence."]
    assert item.source_references[0].document == "synthetic_invoice.pdf"


def test_triage_disagreement_issue_maps_to_review_queue_item() -> None:
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _validation_issue(
                "triage_disagreement:synthetic_packet_p2",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="document.triage",
                document="synthetic_packet.pdf",
                message="Document triage passes disagree on document type.",
                evidence_snippets=[
                    "deterministic=commercial_invoice",
                    "llm=packing_list",
                ],
            )
        ],
        review_issue_count=1,
    )

    queue = build_review_queue(report)

    item = queue.items[0]
    assert item.source_type == "triage_disagreement"
    assert item.title == "Document triage disagreement"
    assert item.issue_id == "triage_disagreement:synthetic_packet_p2"
    assert item.section == PacketReviewIssueSection.OTHER
    assert item.source_references[0].field_key == "document.triage"
    assert item.evidence_snippets == [
        "deterministic=commercial_invoice",
        "llm=packing_list",
    ]


def test_packet_consistency_issue_maps_to_review_queue_item() -> None:
    report = {
        "status": "needs_review",
        "issues": [
            {
                "issue_id": "value_mismatch:invoice_total_vs_line_sum",
                "severity": "review_required",
                "issue_type": "value_mismatch",
                "field_keys": ["invoice.total_amount", "goods.line.value"],
                "affected_documents": ["synthetic_invoice.pdf"],
                "source_references": [
                    {
                        "source_document": "synthetic_invoice.pdf",
                        "page_range": [1],
                        "field_key": "invoice.total_amount",
                        "line_id": "line-1",
                    }
                ],
                "evidence_snippets": ["invoice.total_amount=2200"],
                "explanation": "Invoice total does not match line values.",
                "suggested_action": "Review invoice total and goods line values.",
            }
        ],
    }

    queue = build_review_queue(packet_consistency_report=report)

    item = queue.items[0]
    assert item.issue_id == "packet_consistency:value_mismatch:invoice_total_vs_line_sum"
    assert item.source_type == "packet_consistency"
    assert item.section == PacketReviewIssueSection.TOTALS
    assert item.affected_documents == ["synthetic_invoice.pdf"]
    assert item.field_keys == ["invoice.total_amount", "goods.line.value"]
    assert item.source_references[0].line_id == "line-1"
    assert item.evidence_snippets == ["invoice.total_amount=2200"]


def test_document_checklist_issue_maps_to_review_queue_item() -> None:
    checklist = {
        "items": [
            {
                "key": "commercial_invoice",
                "label": "Commercial invoice",
                "status": "missing",
                "issue_id": "document_checklist_missing:commercial_invoice",
                "suggested_action": "Upload the goods commercial invoice.",
            }
        ]
    }

    queue = build_review_queue(packet_document_checklist=checklist)

    item = queue.items[0]
    assert item.issue_id == "document_checklist_missing:commercial_invoice"
    assert item.source_type == "document_checklist"
    assert item.severity == "blocking"
    assert item.section == PacketReviewIssueSection.PRIMARY_INVOICE
    assert item.field_keys == ["document.checklist"]
    assert item.evidence_snippets == ["Expected document: Commercial invoice"]


def test_field_verification_dispute_maps_to_review_queue_item() -> None:
    verification_batch = {
        "filename": "synthetic_invoice.pdf",
        "review_issues": [
            {
                "field_key": "goods.line_value",
                "message": "Field verifier disputed the deterministic value.",
                "severity": "review_required",
                "source_excerpt": "Widget A net weight 10 kg line value 10,000 EUR",
                "line_index": 1,
            }
        ],
    }

    queue = build_review_queue(field_verification_batches=[verification_batch])

    item = queue.items[0]
    assert item.issue_id == (
        "field_verification:synthetic_invoice.pdf:goods.line_value:1"
    )
    assert item.source_type == "field_verification"
    assert item.section == PacketReviewIssueSection.TOTALS
    assert item.affected_documents == ["synthetic_invoice.pdf"]
    assert item.field_keys == ["goods.line_value"]
    assert item.evidence_snippets == [
        "Widget A net weight 10 kg line value 10,000 EUR"
    ]
    assert item.source_references[0].line_id == "1"


def test_review_queue_orders_by_severity_then_stable_section() -> None:
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            _validation_issue(
                "invoice_total_mismatch",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
            ),
            _validation_issue(
                "missing_fact:invoice.invoice_number",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.invoice_number",
            ),
            _validation_issue(
                "ocr_quality:synthetic_invoice.pdf:1",
                DocumentValidationSeverity.INFO,
                field_key="ocr.quality",
            ),
            _validation_issue(
                "missing_primary_goods_invoice",
                DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                document="",
            ),
            _validation_issue(
                "blocking_weight_mismatch:gross_weight",
                DocumentValidationSeverity.BLOCKING,
                field_key="package.gross_weight",
                document="synthetic_packing_list.pdf",
            ),
            _validation_issue(
                "weight_mismatch:gross_weight",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="package.gross_weight",
                document="synthetic_packing_list.pdf",
            ),
        ],
        blocking_issue_count=1,
        review_issue_count=2,
    )

    queue = build_review_queue(report)

    assert [item.issue_id for item in queue.items] == [
        "missing_primary_goods_invoice",
        "blocking_weight_mismatch:gross_weight",
        "missing_fact:invoice.invoice_number",
        "invoice_total_mismatch",
        "weight_mismatch:gross_weight",
        "ocr_quality:synthetic_invoice.pdf:1",
    ]
    assert [section.section for section in queue.sections] == [
        PacketReviewIssueSection.PRIMARY_INVOICE,
        PacketReviewIssueSection.OCR_QUALITY,
        PacketReviewIssueSection.INVOICE_FACTS,
        PacketReviewIssueSection.TOTALS,
        PacketReviewIssueSection.PACKING,
    ]
    assert queue.blocking_count == 2
    assert queue.review_required_count == 3
    assert queue.info_count == 1


def test_review_queue_serializes_in_batch_job_state() -> None:
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _validation_issue(
                "invoice_total_mismatch",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
            )
        ],
        review_issue_count=1,
    )
    queue = build_review_queue(report)

    job = BatchJob(
        job_id="queue-serialization",
        document_validation_report=report,
        packet_review_queue=queue,
    )
    payload = job.model_dump(mode="json")

    assert isinstance(job.packet_review_queue, ReviewQueue)
    assert payload["packet_review_queue"]["items"][0]["issue_id"] == (
        "invoice_total_mismatch"
    )
    assert payload["packet_review_queue"]["items"][0]["section"] == "totals"
    assert payload["packet_review_queue"]["items"][0]["status"] == "open"


@pytest.fixture()
def packet_review_action_client() -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client and in-memory batch processor."""

    from app.main import app, batch_processor

    set_lang("en")
    batch_processor.clear_jobs()
    with TestClient(app) as client:
        yield client, batch_processor
    batch_processor.clear_jobs()


def _action_job(job_id: str = "queue-action") -> BatchJob:
    """Return a synthetic job with one source-backed review queue item."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _validation_issue(
                "missing_fact:invoice.invoice_number",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.invoice_number",
                document="synthetic_invoice.pdf",
                message="Invoice number is missing.",
                evidence_snippets=["Synthetic source evidence."],
            )
        ],
        review_issue_count=1,
    )
    return BatchJob(
        job_id=job_id,
        document_validation_report=report,
        packet_review_queue=build_review_queue(report),
    )


def _store_job(client: TestClient, batch_processor: object, job: BatchJob) -> None:
    """Store a synthetic job in the app batch processor."""

    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)


def _persisted_job(batch_processor: object, job: BatchJob) -> BatchJob:
    """Reload the authoritative job after a route persists its mutation."""

    persisted = batch_processor.get_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    assert persisted is not None
    return persisted


def test_review_queue_action_route_accept_updates_status_and_event(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Accepting a queue item should update status and retain source evidence."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-accept")
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-accept/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "accept",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    item = job.packet_review_queue.items[0]
    assert item.status == "accepted"
    assert len(job.human_correction_events) == 1
    event = job.human_correction_events[0]
    assert event.correction_type == "accept"
    assert event.issue_id == "missing_fact:invoice.invoice_number"
    assert event.filename == "synthetic_invoice.pdf"
    assert event.source_excerpt == "Synthetic source evidence."
    assert 'id="packet-review-queue"' in response.text
    assert 'data-packet-queue-status="accepted"' not in response.text
    assert "Synthetic source evidence." not in response.text


def test_review_queue_action_route_edit_updates_status_and_event(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Correcting a queue item should preserve the corrected value in the event."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-edit")
    job.document_bundle = DocumentBundle(
        bundle_id="queue-edit-bundle",
        documents=[
            DocumentRecord(
                filename="synthetic_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="synthetic_invoice.pdf",
        missing_information=["invoice.invoice_number"],
    )
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-edit/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "edit",
            "corrected_value": "INV-106",
            "field_key": "invoice.invoice_number",
            "source_label": "synthetic_invoice.pdf",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "corrected"
    assert len(job.human_correction_events) == 1
    event = job.human_correction_events[0]
    assert event.correction_type == "edit"
    assert event.new_value == "INV-106"
    assert event.field_key == "invoice.invoice_number"
    assert job.document_bundle is not None
    invoice_number = job.document_bundle.declaration_facts.invoice.invoice_number
    assert invoice_number is not None
    assert invoice_number.value == "INV-106"
    assert job.document_validation_report is not None
    assert all(
        issue.field_key != "invoice.invoice_number"
        for issue in job.document_validation_report.issues
    )
    assert 'id="packet-review-queue"' in response.text
    assert 'data-packet-queue-status="corrected"' not in response.text
    assert "Synthetic source evidence." not in response.text


def test_review_queue_action_route_edit_updates_target_row_payload(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Inline queue choices should update supported row fields and audit state."""

    client, batch_processor = packet_review_action_client
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _validation_issue(
                "value_disagreement:invoice.goods_value",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.goods_value",
                message=(
                    "value_disagreement: conflicting declaration values were extracted for "
                    "invoice.goods_value: commercial_invoice.pdf#pages=1: 1250.00 EUR; "
                    "packing_list.pdf#pages=1: 18 KGS."
                ),
                evidence_snippets=["1250.00 EUR", "18 KGS"],
            )
        ],
        review_issue_count=1,
    )
    job = BatchJob(
        job_id="queue-edit-row",
        packet_review_queue=build_review_queue(report),
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                invoice_value=100.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            )
        ],
    )
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-edit-row/queue-action",
        data={
            "issue_id": "value_disagreement:invoice.goods_value",
            "action": "edit",
            "corrected_value": "1250.00",
            "row_idx": "0",
            "field_key": "invoice.goods_value",
            "source_label": "Фактура (commercial_invoice.pdf, стр. 1)",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "corrected"
    assert job.items[0].invoice_value == 1250.0
    assert job.items[0].customs_value == 1250.0
    assert job.items[0].packet_conflict_resolved_fields == ["invoice.goods_value"]
    assert len(job.human_correction_events) == 1
    assert job.human_correction_events[0].new_value == "1250.00"
    assert "✓ Стойността е обновена" not in response.text


def test_review_queue_action_route_reject_updates_status_and_event(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Rejecting a queue item should update status and audit the decision."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-reject")
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-reject/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "reject",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "rejected"
    assert len(job.human_correction_events) == 1
    event = job.human_correction_events[0]
    assert event.correction_type == "reject"
    assert event.new_value == {"status": "rejected"}
    assert event.issue_id == "missing_fact:invoice.invoice_number"
    assert event.filename == "synthetic_invoice.pdf"
    assert event.source_excerpt == "Synthetic source evidence."
    assert 'id="packet-review-queue"' in response.text
    assert 'data-packet-queue-status="rejected"' not in response.text
    assert "Synthetic source evidence." not in response.text


def test_review_queue_action_route_resolve_updates_status_and_event(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Resolving a queue item should update status and audit the decision."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-resolve")
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-resolve/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "resolve_issue",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "resolved"
    assert len(job.human_correction_events) == 1
    event = job.human_correction_events[0]
    assert event.correction_type == "resolve_issue"
    assert event.new_value == {"status": "resolved"}
    assert event.issue_id == "missing_fact:invoice.invoice_number"
    assert event.filename == "synthetic_invoice.pdf"
    assert event.source_excerpt == "Synthetic source evidence."
    assert 'id="packet-review-queue"' in response.text
    assert 'data-packet-queue-status="resolved"' not in response.text
    assert "Synthetic source evidence." not in response.text


def test_review_queue_action_route_ignore_with_reason_updates_status_and_event(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Ignoring a queue item should require and retain a reviewer reason."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-ignore")
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-ignore/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "ignore_issue",
            "reason": "Checked against the invoice packet.",
        },
    )

    assert response.status_code == 200
    job = _persisted_job(batch_processor, job)
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "ignored"
    assert len(job.human_correction_events) == 1
    event = job.human_correction_events[0]
    assert event.correction_type == "ignore_issue"
    assert event.new_value == {
        "reason": "Checked against the invoice packet.",
        "status": "ignored",
    }
    assert 'id="packet-review-queue"' in response.text
    assert 'data-packet-queue-status="ignored"' not in response.text
    assert "Synthetic source evidence." not in response.text


def test_review_queue_action_route_ignore_without_reason_fails_validation(
    packet_review_action_client: tuple[TestClient, object],
) -> None:
    """Ignoring without a short reason should not mutate queue state."""

    client, batch_processor = packet_review_action_client
    job = _action_job("queue-ignore-invalid")
    _store_job(client, batch_processor, job)

    response = client.post(
        "/batch/packet-review/queue-ignore-invalid/queue-action",
        data={
            "issue_id": "missing_fact:invoice.invoice_number",
            "action": "ignore_issue",
        },
    )

    assert response.status_code == 400
    assert "requires a short reason" in response.text
    assert "synthetic_invoice.pdf" in response.text
    assert job.packet_review_queue is not None
    assert job.packet_review_queue.items[0].status == "open"
    assert job.human_correction_events == []
