"""Structured logging contracts for batch document-intelligence failures."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Iterable
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier
from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    DocumentType,
    SchemaExtractionResult,
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance


def _payload_from_record(record: logging.LogRecord) -> dict[str, object]:
    payload: dict[str, object] = {}
    message = record.getMessage()
    try:
        decoded = json.loads(message)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict):
        payload.update(decoded)

    reserved = set(logging.makeLogRecord({}).__dict__)
    for key, value in record.__dict__.items():
        if key not in reserved and not key.startswith("_"):
            payload[key] = value
    return payload


def _find_log_record(records: Iterable[logging.LogRecord], event_name: str) -> logging.LogRecord:
    for record in records:
        payload = _payload_from_record(record)
        if payload.get("event") == event_name:
            return record
        if record.getMessage() == event_name or record.getMessage().endswith(event_name):
            return record
    raise AssertionError(f"Expected structured log event {event_name!r}")


def _optional_context_kwargs(callable_obj: object, context: dict[str, object]) -> dict[str, object]:
    signature = inspect.signature(callable_obj)
    return {key: value for key, value in context.items() if key in signature.parameters}


def test_schema_validation_warning_log_includes_actionable_field_context(caplog: pytest.LogCaptureFixture) -> None:
    """Schema validation issues should expose enough context for audit triage."""

    caplog.set_level(
        logging.WARNING,
        logger="customs_assistant.batch.document_intelligence.structured_extraction",
    )
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        fields=[
            SchemaFieldValue(
                key="currency.transaction_currency",
                value="EURO",
                source_excerpt="Currency EURO",
                confidence=0.81,
                source_provenance=[
                    EvidenceProvenance(
                        source_document="commercial_invoice.pdf",
                        source_type="ocr_layout",
                        field_path="currency.transaction_currency",
                        excerpt="Currency EURO",
                        page_number=1,
                        confidence=0.81,
                    )
                ],
            )
        ],
        confidence=0.81,
    )
    agent = DocumentObjectExtractionAgent(enabled=False)

    kwargs: dict[str, object] = {
        "schema": schema,
        "ocr_text": "Commercial Invoice\nCurrency EURO\nTotal 25,712.50 EUR",
    }
    kwargs.update(
        _optional_context_kwargs(
            agent._validated_extraction,
            {
                "filename": "commercial_invoice.pdf",
                "segment_id": "commercial_invoice.pdf:pages-1",
                "page_range": [1],
                "schema_document_type": DocumentType.COMMERCIAL_INVOICE.value,
            },
        )
    )

    _validated, issues = agent._validated_extraction(extraction, **kwargs)
    assert issues

    record = _find_log_record(caplog.records, "document_object_agent.schema_validation_failed")
    payload = _payload_from_record(record)

    assert payload["event"] == "document_object_agent.schema_validation_failed"
    assert payload["filename"] == "commercial_invoice.pdf"
    assert payload["segment_id"] == "commercial_invoice.pdf:pages-1"
    assert payload["page_range"] == [1]
    assert payload["schema_document_type"] == DocumentType.COMMERCIAL_INVOICE.value
    assert payload["field_key"] == "currency.transaction_currency"
    assert payload["raw_value"] == "EURO"
    assert payload["normalized_value"] == "EUR"
    assert payload["validation_rule"] in {"currency_iso_code", "field_type.currency"}
    assert payload["severity"] in {"warning", "review_required"}
    assert payload.get("source_excerpt_hash") or payload.get("source_excerpt_ref")


@pytest.mark.asyncio
async def test_triage_disagreement_log_includes_decision_comparison_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Deterministic/LLM disagreements should be actionable from log payloads."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "bill_of_lading",
                "role": "supporting_transport",
                "confidence": 0.95,
                "evidence_snippets": ["Cargo movement document", "Carrier reference CM-334"],
                "missing_signals": [],
                "recommended_extraction_profile": "transport",
                "rationale": "LLM saw bill of lading transport anchors.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)
    caplog.set_level(
        logging.INFO,
        logger="customs_assistant.batch.document_intelligence.triage",
    )

    classify_kwargs: dict[str, object] = {
        "filename": "cargo.pdf",
        "page_number": 2,
    }
    classify_kwargs.update(
        _optional_context_kwargs(
            classifier.classify_document,
            {
                "segment_id": "cargo.pdf:pages-2",
            },
        )
    )

    decision = await classifier.classify_document(
        "Cargo movement document\nCarrier reference CM-334",
        **classify_kwargs,
    )
    assert decision.document_type == DocumentType.BILL_OF_LADING

    record = _find_log_record(
        caplog.records,
        "document_triage_deterministic_llm_disagreement",
    )
    payload = _payload_from_record(record)

    assert payload["event"] == "document_triage_deterministic_llm_disagreement"
    assert payload["filename"] == "cargo.pdf"
    assert payload["page_number"] == 2
    assert payload["segment_id"] == "cargo.pdf:pages-2"
    assert payload["deterministic_document_type"] == DocumentType.UNKNOWN.value
    assert payload["deterministic_document_role"] == DocumentRole.UNKNOWN.value
    assert isinstance(payload["deterministic_confidence"], float)
    assert payload["llm_document_type"] == DocumentType.BILL_OF_LADING.value
    assert payload["llm_document_role"] == DocumentRole.SUPPORTING_TRANSPORT.value
    assert payload["llm_confidence"] == pytest.approx(0.76)
    assert payload["final_document_type"] == DocumentType.BILL_OF_LADING.value
    assert payload["final_document_role"] == DocumentRole.SUPPORTING_TRANSPORT.value
    assert payload["final_confidence"] == pytest.approx(decision.confidence)
    assert payload["final_decision_reason"]
    assert "Cargo movement document" in payload["evidence_snippets"]
