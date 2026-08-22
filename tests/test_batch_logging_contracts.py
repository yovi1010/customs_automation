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
from customs_assistant.core.config import reset_config
from customs_assistant.core.llm_providers import BaseLLMProvider
from customs_assistant.core.logging_config import log_full_prompt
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
                value="PEN",
                source_excerpt="Дата на издаване PEN",
                confidence=0.81,
                source_provenance=[
                    EvidenceProvenance(
                        source_document="commercial_invoice.pdf",
                        source_type="ocr_layout",
                        field_path="currency.transaction_currency",
                        excerpt="Дата на издаване PEN",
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
        "ocr_text": "Commercial Invoice\nДата на издаване PEN\nTotal 25,712.50 EUR",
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
    assert payload["document_id"].startswith("doc_")
    assert payload["segment_id_hash"].startswith("doc_")
    assert payload["page_range"] == [1]
    assert payload["schema_document_type"] == DocumentType.COMMERCIAL_INVOICE.value
    assert payload["field_key_type"] == "str"
    assert payload["field_key_size"] == len("currency.transaction_currency")
    assert payload["field_key_sha256"]
    assert payload["raw_value_type"] == "str"
    assert payload["raw_value_size"] == 3
    assert payload["raw_value_sha256"]
    assert payload["normalized_value_type"] == "str"
    assert payload["normalized_value_size"] == 3
    assert payload["normalized_value_sha256"]
    assert payload["validation_rule"] in {"currency_iso_code", "field_type.currency"}
    assert payload["severity"] in {"warning", "review_required"}
    assert payload.get("source_excerpt_hash") or payload.get("source_excerpt_ref")
    assert "commercial_invoice.pdf" not in caplog.text
    assert "PEN" not in caplog.text
    assert "currency.transaction_currency" not in caplog.text


@pytest.mark.asyncio
async def test_triage_disagreement_log_includes_decision_comparison_context(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deterministic/LLM disagreements should be actionable from log payloads."""

    monkeypatch.setenv("CUSTOMS_LOG_CONTENT_MODE", "default")
    monkeypatch.setenv("CUSTOMS_LOCAL_FORENSIC_DEBUG", "false")
    reset_config()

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
    assert payload["doc_id"].startswith("doc_")
    assert payload["page_number"] == 2
    assert payload["segment_id_hash"]
    assert payload["type_a"] == DocumentType.UNKNOWN.value
    assert payload["type_b"] == DocumentType.BILL_OF_LADING.value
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
    assert payload["evidence_hash"]
    assert payload["evidence_length"] > 0
    assert "evidence_snippets" not in payload
    assert "Cargo movement document" not in record.getMessage()
    assert "Carrier reference CM-334" not in caplog.text


def test_llm_prompt_logging_redacts_content_by_default(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prompt logs should carry metadata, not raw prompt/document text, by default."""

    monkeypatch.setenv("CUSTOMS_LOG_CONTENT_MODE", "default")
    monkeypatch.setenv("CUSTOMS_LOCAL_FORENSIC_DEBUG", "false")
    reset_config()
    caplog.set_level(logging.DEBUG, logger="prompt_builder")
    raw_prompt = (
        "Commercial Invoice\n"
        "Seller: Private Exporter Ltd\n"
        "Product: Soap Noodles 80/20\n"
        "Contact: broker@example.com\n"
        "IBAN: BG80BNBG96611020345678\n"
    )

    try:
        log_full_prompt(raw_prompt)
    finally:
        reset_config()

    assert "Soap Noodles 80/20" not in caplog.text
    assert "Private Exporter" not in caplog.text
    assert "broker@example.com" not in caplog.text
    assert "BG80BNBG96611020345678" not in caplog.text
    assert "redacted_llm_prompt" in caplog.text
    assert "sha256=" in caplog.text


class _InvalidJsonProvider(BaseLLMProvider):
    """Minimal provider returning invalid JSON for logging tests."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        return (
            "Commercial Invoice raw response for Soap Noodles 80/20 "
            "broker@example.com BG80BNBG96611020345678"
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        return await self.generate(prompt, system=system, temperature=temperature, json_mode=json_mode)


@pytest.mark.asyncio
async def test_llm_invalid_json_logs_redact_raw_response_by_default(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider JSON parse failures should not log or raise raw response snippets."""

    monkeypatch.setenv("CUSTOMS_LOG_CONTENT_MODE", "default")
    monkeypatch.setenv("CUSTOMS_LOCAL_FORENSIC_DEBUG", "false")
    reset_config()
    caplog.set_level(logging.ERROR, logger="customs_assistant.core.llm_providers")
    provider = _InvalidJsonProvider()

    try:
        with pytest.raises(ValueError) as excinfo:
            await provider.generate_json("Return JSON")
    finally:
        reset_config()

    combined = f"{caplog.text}\n{excinfo.value}"
    assert "Soap Noodles 80/20" not in combined
    assert "broker@example.com" not in combined
    assert "BG80BNBG96611020345678" not in combined
    assert "redacted_llm_response" in combined
    assert "sha256=" in combined


@pytest.mark.asyncio
async def test_llm_generate_logs_prompt_trace_in_forensic_mode(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local forensic mode keeps the full prompt on the LLM request trace."""

    monkeypatch.setenv("CUSTOMS_LOG_CONTENT_MODE", "local_forensic_debug")
    monkeypatch.setenv("CUSTOMS_LOCAL_FORENSIC_DEBUG", "true")
    reset_config()
    caplog.set_level(logging.DEBUG, logger="customs_assistant.core.llm_providers")
    from customs_assistant.core.llm_providers import _LoggingLLMProvider

    class _EchoProvider(_InvalidJsonProvider):
        async def generate(
            self,
            prompt: str,
            system: str | None = None,
            temperature: float = 0.1,
            max_tokens: int = 4096,
            json_mode: bool = False,
            tools: list | None = None,
        ) -> str:
            return "ok"

    try:
        provider = _LoggingLLMProvider(_EchoProvider())
        await provider.generate(
            "SYNTHETIC_PACKING_LIST_PROMPT_TRACE",
            system="SYNTHETIC_SYSTEM_PROMPT_TRACE",
        )
    finally:
        reset_config()

    assert "llm.request" in caplog.text
    assert "SYNTHETIC_PACKING_LIST_PROMPT_TRACE" in caplog.text
    assert "SYNTHETIC_SYSTEM_PROMPT_TRACE" in caplog.text
    assert "llm.response" in caplog.text
