"""Tests for privacy-safe Document AI runtime observability."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
    FieldVerificationVerdict,
    MaterialFieldVerifier,
)
from customs_assistant.batch.document_intelligence.models import (
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssue,
    PacketConsistencyIssueType,
    PacketConsistencyReport,
    PacketConsistencySeverity,
    PacketConsistencyStatus,
)
from customs_assistant.batch.document_intelligence.packet_readiness import (
    build_packet_readiness_state,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueueItem,
    build_review_queue,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.observability import broker_workflow
from customs_assistant.observability.broker_workflow import (
    BrokerWorkflowEventName,
    build_broker_workflow_event,
    emit_broker_workflow_event,
)
from customs_assistant.observability.document_ai import (
    EFFECTIVE_CONFIRMATIONS_RESOLVED,
    EXTRACTION_RUN_COMPLETED,
    MATERIAL_FIELD_VERIFICATION_COMPLETED,
    MATERIAL_FIELD_VERIFICATION_REVIEW_REQUIRED,
    MATERIAL_FIELD_VERIFICATION_STARTED,
    PACKET_CONSISTENCY_REVIEW_COMPLETED,
    PACKET_READINESS_RESOLVED,
    PACKET_REVIEW_QUEUE_BUILT,
    emit_effective_confirmations_resolved,
    emit_extraction_run_completed,
    emit_packet_consistency_review_completed,
    emit_packet_readiness_resolved,
    emit_packet_review_queue_built,
)
from customs_assistant.observability.metrics import metrics_registry
from customs_assistant.observability.models import TelemetryStatus
from customs_assistant.observability.redaction import REDACTED, redact_mapping

if TYPE_CHECKING:
    from collections.abc import Iterator


class MixedVerifierProvider:
    """Mock verifier returning confirmed, disputed, and ambiguous outcomes."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Return deterministic verifier JSON for observability tests."""

        return json.dumps(
            {
                "results": [
                    {
                        "field_key": "invoice.goods_value",
                        "verdict": "confirmed",
                        "verifier_value": "1250 EUR",
                        "evidence_excerpt": "Goods value 1250 EUR",
                        "confidence": 0.95,
                    },
                    {
                        "field_key": "invoice.total_amount",
                        "verdict": "disputed",
                        "verifier_value": "1300 EUR",
                        "evidence_excerpt": "Total amount 1300 EUR",
                        "reason": "Visible total differs.",
                        "confidence": 0.82,
                    },
                    {
                        "field_key": "country.origin_country",
                        "verdict": "ambiguous",
                        "evidence_excerpt": "Origin DE / TR",
                        "reason": "Two origins are visible.",
                        "confidence": 0.5,
                    },
                ]
            }
        )


@pytest.fixture()
def captured_document_ai_events(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[dict[str, object]]]:
    """Capture Document AI observability payloads without writing logs."""

    events: list[dict[str, object]] = []

    def fake_emit_event(event_name: str, **kwargs: object) -> None:
        events.append({"event_name": event_name, **kwargs})

    monkeypatch.setattr(
        "customs_assistant.observability.document_ai.emit_event",
        fake_emit_event,
    )
    yield events


@pytest.mark.asyncio
async def test_material_verifier_emits_count_events_without_raw_values(
    captured_document_ai_events: list[dict[str, object]],
) -> None:
    """Verifier events expose counts and omit OCR, values, and evidence text."""

    batch = await MaterialFieldVerifier(
        llm_provider=MixedVerifierProvider(),
        max_excerpt_chars=80,
    ).verify(
        ocr_text=(
            "Acme Imports Ltd\n"
            "Invoice INV-2026-000123\n"
            "Ship to 123 Main Street Sofia\n"
            "IBAN DE89370400440532013000\n"
            "Goods value 1250 EUR\n"
            "Total amount 1300 EUR\n"
            "Origin DE / TR"
        ),
        filename="invoice.pdf",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        candidates=[
            SchemaFieldValue(
                key="invoice.goods_value",
                value="1250 EUR",
                source_excerpt="Goods value 1250 EUR",
                confidence=0.9,
            ),
            SchemaFieldValue(
                key="invoice.total_amount",
                value="1250 EUR",
                source_excerpt="Total amount 1300 EUR",
                confidence=0.9,
            ),
            SchemaFieldValue(
                key="country.origin_country",
                value="DE",
                source_excerpt="Origin DE / TR",
                confidence=0.9,
            ),
        ],
    )

    assert [result.verdict for result in batch.results] == [
        FieldVerificationVerdict.CONFIRMED,
        FieldVerificationVerdict.DISPUTED,
        FieldVerificationVerdict.AMBIGUOUS,
    ]
    event_names = [event["event_name"] for event in captured_document_ai_events]
    assert event_names == [
        MATERIAL_FIELD_VERIFICATION_STARTED,
        MATERIAL_FIELD_VERIFICATION_COMPLETED,
        MATERIAL_FIELD_VERIFICATION_REVIEW_REQUIRED,
    ]
    completed = captured_document_ai_events[1]["metadata"]
    assert completed == {
        "document_type": "commercial_invoice",
        "candidate_count": 3,
        "result_count": 3,
        "review_required_count": 2,
        "confirmed_count": 1,
        "disputed_count": 1,
        "ambiguous_count": 1,
        "missing_count": 0,
        "not_checked_count": 0,
    }
    emitted_json = json.dumps(captured_document_ai_events, sort_keys=True)
    assert "Acme" not in emitted_json
    assert "INV-2026-000123" not in emitted_json
    assert "Main Street" not in emitted_json
    assert "DE89370400440532013000" not in emitted_json
    assert "1250" not in emitted_json
    assert "1300" not in emitted_json


def test_packet_consistency_event_emits_type_counts(
    captured_document_ai_events: list[dict[str, object]],
) -> None:
    """Packet consistency observability includes issue and type counts."""

    report = PacketConsistencyReport(
        status=PacketConsistencyStatus.NEEDS_REVIEW,
        issues=[
            PacketConsistencyIssue(
                issue_id="origin_mismatch:country_origin",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.ORIGIN_MISMATCH,
                explanation="Origin country evidence differs.",
            ),
            PacketConsistencyIssue(
                issue_id="value_mismatch:invoice_total_vs_line_sum",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.VALUE_MISMATCH,
                explanation="Invoice total differs from line values.",
            ),
            PacketConsistencyIssue(
                issue_id="party_mismatch:seller_vs_shipper",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.PARTY_MISMATCH,
                explanation="Seller and shipper differ.",
            ),
            PacketConsistencyIssue(
                issue_id="party_mismatch:buyer_vs_consignee",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.PARTY_MISMATCH,
                explanation="Buyer and consignee differ.",
            ),
        ],
    )

    emit_packet_consistency_review_completed(report)

    assert captured_document_ai_events[0]["event_name"] == (
        PACKET_CONSISTENCY_REVIEW_COMPLETED
    )
    assert captured_document_ai_events[0]["metadata"] == {
        "packet_status": "needs_review",
        "issue_count": 4,
        "blocking_issue_count": 0,
        "review_issue_count": 4,
        "info_issue_count": 0,
        "issue_type_counts": "origin_mismatch=1,party_mismatch=2,value_mismatch=1",
    }


@pytest.mark.parametrize(
    ("terminal_status", "telemetry_status"),
    [
        (ExtractionRunStatus.COMPLETE, TelemetryStatus.SUCCESS),
        (ExtractionRunStatus.NEEDS_REVIEW, TelemetryStatus.HUMAN_REVIEW),
        (ExtractionRunStatus.BLOCKED, TelemetryStatus.BLOCKED),
        (ExtractionRunStatus.FAILED, TelemetryStatus.FAILURE),
        (ExtractionRunStatus.NOT_CHECKED, TelemetryStatus.FALLBACK),
    ],
)
def test_extraction_trace_event_uses_same_safe_run_context_and_status(
    captured_document_ai_events: list[dict[str, object]],
    terminal_status: ExtractionRunStatus,
    telemetry_status: TelemetryStatus,
) -> None:
    """Extraction telemetry correlates to the persisted run without content."""

    trace = ExtractionRunTrace(
        run_id="run-observable",
        document_id="doc-observable",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=1,
        input_page_count=1,
        terminal_status=terminal_status,
    )

    emit_extraction_run_completed(trace)

    event = captured_document_ai_events[0]
    assert event["event_name"] == EXTRACTION_RUN_COMPLETED
    assert event["status"] == telemetry_status
    assert event["context"].trace_id == trace.run_id
    assert event["context"].document_id == trace.document_id
    assert event["metadata"]["run_id"] == trace.run_id
    assert event["metadata"]["terminal_status"] == terminal_status.value


def test_review_queue_and_readiness_events_emit_severity_counts(
    captured_document_ai_events: list[dict[str, object]],
) -> None:
    """Queue and readiness events expose scalar status and severity counts."""

    queue = build_review_queue()
    queue.items.extend(
        [
            ReviewQueueItem(
                issue_id="missing_primary_goods_invoice",
                source_type="validation",
                severity="blocking",
                section=PacketReviewIssueSection.PRIMARY_INVOICE,
                title="Primary invoice missing",
                message="Upload the primary goods invoice.",
            ),
            ReviewQueueItem(
                issue_id="field_verification:invoice:goods.line_value:1",
                source_type="field_verification",
                severity="review_required",
                section=PacketReviewIssueSection.TOTALS,
                title="Field verification dispute",
                message="Confirm the line value.",
            ),
        ]
    )
    queue.blocking_count = 1
    queue.review_required_count = 1
    readiness = build_packet_readiness_state(queue, required_documents_present=False)

    metrics_registry.reset()
    emit_packet_review_queue_built(queue)
    emit_packet_readiness_resolved(readiness)

    queue_event = captured_document_ai_events[0]
    readiness_event = captured_document_ai_events[1]
    assert queue_event["event_name"] == PACKET_REVIEW_QUEUE_BUILT
    assert queue_event["metadata"]["queue_item_count"] == 2
    assert queue_event["metadata"]["blocking_count"] == 1
    assert queue_event["metadata"]["review_required_count"] == 1
    assert queue_event["metadata"]["packet_status"] == "blocked"
    assert queue_event["metadata"]["source_type_counts"] == (
        "field_verification=1,validation=1"
    )
    assert readiness_event["event_name"] == PACKET_READINESS_RESOLVED
    assert readiness_event["metadata"]["packet_status"] == "blocked"
    assert readiness_event["metadata"]["open_blocking_issue_count"] == 1
    assert readiness_event["metadata"]["open_review_issue_count"] == 1
    assert readiness_event["metadata"]["unresolved_issue_count"] == 2
    assert (
        metrics_registry.snapshot().counters[
            "document_ai.packet_review.genuine_decisions"
        ]
        == 2
    )


def test_effective_confirmation_telemetry_is_count_only(
    captured_document_ai_events: list[dict[str, object]],
) -> None:
    """Confirmation disposition counters never expose values or documents."""

    metrics_registry.reset()
    requests = [
        {
            "status": "superseded",
            "question": "Sensitive company and invoice value",
            "proposed_value": "1250 EUR",
        },
        {
            "status": "pending",
            "question": "Sensitive freight amount",
            "proposed_value": "500 EUR",
        },
    ]

    emit_effective_confirmations_resolved(requests)

    event = captured_document_ai_events[0]
    assert event["event_name"] == EFFECTIVE_CONFIRMATIONS_RESOLVED
    assert event["metadata"] == {
        "confirmation_count": 2,
        "superseded_count": 1,
        "genuine_decision_count": 1,
        "confirmed_count": 0,
        "rejected_count": 0,
    }
    assert "Sensitive" not in json.dumps(event)
    counters = metrics_registry.snapshot().counters
    assert counters["document_ai.confirmations.superseded"] == 1
    assert counters["document_ai.confirmations.genuine_decisions"] == 1


def test_broker_events_flatten_safe_scalar_summaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Broker emission exposes scalar summaries instead of nested metadata only."""

    emitted: list[dict[str, object]] = []

    def fake_emit_event(event_name: str, **kwargs: object) -> None:
        emitted.append({"event_name": event_name, **kwargs})

    monkeypatch.setattr(broker_workflow, "emit_event", fake_emit_event)
    event = build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.PACKET_SUMMARY_READY,
        job_id="job-observability",
        session_id="session-observability",
        document_types=("Commercial Invoice", "Packing List", "Packing List"),
        packet_status="needs_review",
        document_count=3,
        issue_count=7,
        blocking_issue_count=0,
        review_issue_count=7,
        metadata={
            "packet_consistency_issue_count": 2,
            "field_verification_disputed_count": 1,
            "document_text": (
                "Acme Imports Ltd invoice INV-2026-000123 "
                "123 Main Street Sofia IBAN DE89370400440532013000 "
                "50000 EUR"
            ),
        },
    )

    emit_broker_workflow_event(event)

    metadata = emitted[0]["metadata"]
    redacted = redact_mapping(metadata)
    assert "metadata" not in metadata
    assert redacted["document_type_counts"] == "commercial_invoice=1,packing_list=2"
    assert redacted["packet_status"] == "needs_review"
    assert redacted["document_count"] == 3
    assert redacted["issue_count"] == 7
    assert redacted["review_issue_count"] == 7
    assert redacted["packet_consistency_issue_count"] == 2
    assert redacted["field_verification_disputed_count"] == 1
    assert redacted["document_text"] == REDACTED
    emitted_json = json.dumps(redacted, sort_keys=True)
    assert "Acme" not in emitted_json
    assert "INV-2026-000123" not in emitted_json
    assert "Main Street" not in emitted_json
    assert "DE89370400440532013000" not in emitted_json
    assert "50000" not in emitted_json
