"""PII and commercial-content safety tests for extraction run traces."""

from __future__ import annotations

import json
import logging

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentObjectExtractionAgent,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
)
from customs_assistant.observability.document_ai import (
    EXTRACTION_RUN_COMPLETED,
    emit_extraction_run_completed,
)

SENSITIVE_MARKERS = (
    "SECRET-SUPPLIER-ALPHA",
    "INV-PRIVATE-998877",
    "999 Confidential Avenue",
    "DE89370400440532013000",
    "987654.32",
)


class SensitiveFailingProvider:
    """Fake provider whose exception contains content that must be discarded."""

    model = "safe-fake-model"

    async def generate(self, **_kwargs: object) -> str:
        raise RuntimeError(" ".join(SENSITIVE_MARKERS))

    async def generate_with_image(self, **_kwargs: object) -> str:
        raise AssertionError("unexpected image call")


@pytest.mark.asyncio
async def test_failed_trace_and_logs_contain_no_document_or_exception_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only safe IDs, counts, reason codes, and the exception class survive."""

    ocr_text = "\n".join(SENSITIVE_MARKERS)
    filename = f"{SENSITIVE_MARKERS[0]}-{SENSITIVE_MARKERS[1]}.pdf"
    base = DocumentBundle(
        documents=[
            DocumentRecord(
                document_id=filename,
                segment_id=SENSITIVE_MARKERS[3],
                filename=filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                source_artifact_ids=[SENSITIVE_MARKERS[2]],
            )
        ]
    )
    caplog.set_level(logging.INFO)

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=SensitiveFailingProvider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=ocr_text,
        base_bundle=base,
        filename=filename,
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    serialized = bundle.extraction_run_traces[0].model_dump_json()
    logs = caplog.text
    for marker in SENSITIVE_MARKERS:
        assert marker not in serialized
        assert marker not in logs
    assert bundle.extraction_run_traces[0].failure_error_class == "RuntimeError"


def test_extraction_observability_emits_only_low_cardinality_trace_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telemetry references the run ID without exporting document content."""

    emitted: list[dict[str, object]] = []

    def fake_emit_event(event_name: str, **kwargs: object) -> None:
        emitted.append({"event_name": event_name, **kwargs})

    monkeypatch.setattr(
        "customs_assistant.observability.document_ai.emit_event",
        fake_emit_event,
    )
    trace = ExtractionRunTrace(
        run_id="run-safe-123",
        document_id="doc-safe-456",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=100,
        input_page_count=1,
        terminal_status=ExtractionRunStatus.NEEDS_REVIEW,
        issue_codes=["all_candidates_rejected"],
    )

    emit_extraction_run_completed(trace)

    assert emitted[0]["event_name"] == EXTRACTION_RUN_COMPLETED
    metadata = emitted[0]["metadata"]
    assert metadata == {
        "run_id": trace.run_id,
        "document_id": trace.document_id,
        "document_type": "commercial_invoice",
        "terminal_status": "needs_review",
        "first_failing_stage": "not_checked",
        "event_count": 0,
        "issue_count": 1,
        "repair_attempt_count": 0,
        "truncated": False,
        "prompt_version": "prompt-v1",
        "extractor_version": "extractor-v1",
        "extraction_profile_version": "legacy.v1",
    }
    dumped = json.dumps(emitted, sort_keys=True, default=str)
    for marker in SENSITIVE_MARKERS:
        assert marker not in dumped


def test_trace_identity_fields_normalize_or_reject_sensitive_markers() -> None:
    """Public trace construction cannot use identity fields as content storage."""

    trace = ExtractionRunTrace(
        run_id=SENSITIVE_MARKERS[0],
        prior_run_id=SENSITIVE_MARKERS[1],
        packet_snapshot_id=SENSITIVE_MARKERS[2],
        document_id=SENSITIVE_MARKERS[3],
        segment_id=SENSITIVE_MARKERS[4],
        input_artifact_ids=list(SENSITIVE_MARKERS),
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        provider="FixedProvider",
        model_id="fake-model",
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        terminal_status=ExtractionRunStatus.NOT_CHECKED,
    )
    serialized = trace.model_dump_json()
    for marker in SENSITIVE_MARKERS:
        assert marker not in serialized

    common = {
        "run_id": "safe-run",
        "document_id": "safe-document",
        "schema_document_type": DocumentType.COMMERCIAL_INVOICE,
        "schema_role": DocumentRole.PRIMARY_GOODS_INVOICE,
        "provider": "FixedProvider",
        "model_id": "fake-model",
        "prompt_version": "prompt-v1",
        "extractor_version": "extractor-v1",
        "terminal_status": ExtractionRunStatus.NOT_CHECKED,
    }
    for field_name in (
        "provider",
        "model_id",
        "prompt_version",
        "extractor_version",
    ):
        with pytest.raises(ValidationError):
            ExtractionRunTrace(
                **{
                    **common,
                    field_name: "999 Confidential Avenue",
                }
            )
