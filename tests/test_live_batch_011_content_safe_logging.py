"""LIVE-BATCH-011 content-safe default logging regressions."""

from __future__ import annotations

import io
import json
import logging
from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.document_intelligence.models import DocumentType
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.models import PacketFinalizationStage
from customs_assistant.batch.ocr import OcrFallbackRouter, OcrResult
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import reset_config
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.logging_config import SensitiveDataFormatter, setup_logging
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import TelemetryContext, TelemetrySeverity, TelemetryStatus

if TYPE_CHECKING:
    from pathlib import Path

SENSITIVE_MARKERS = (
    "PRODUCT-GRADE ALPHA",
    "DEMO INDUSTRIES",
    "TESTVILLE",
    "twenty thousand",
)
SENSITIVE_TEXT = (
    "PRODUCT-GRADE ALPHA supplied by DEMO INDUSTRIES in TESTVILLE, "
    "amount twenty thousand units"
)


class _FixedOcrProvider:
    """Return one synthetic OCR result without observing its input."""

    def __init__(self, result: OcrResult) -> None:
        self.result = result

    async def extract(self, content: bytes, **_kwargs: object) -> OcrResult:
        """Return the configured result."""

        _ = content
        return self.result


def test_default_console_and_file_sinks_fail_closed_for_short_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Short raw messages and exception text must not survive either default sink."""

    monkeypatch.setenv("CUSTOMS_LOG_CONTENT_MODE", "default")
    monkeypatch.setenv("CUSTOMS_LOCAL_FORENSIC_DEBUG", "false")
    reset_config()
    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    console = io.StringIO()
    monkeypatch.setattr("sys.stderr", console)
    try:
        log_path = setup_logging(logging.DEBUG, str(tmp_path))
        logger = logging.getLogger("live_batch_011.sink_test")
        logger.warning("Malformed model response: %s", SENSITIVE_TEXT)
        try:
            raise ValueError(SENSITIVE_TEXT)
        except ValueError:
            logger.exception("Provider failed for %s", SENSITIVE_TEXT)
        for handler in root.handlers:
            handler.flush()
        file_text = log_path.read_text(encoding="utf-8")
        console_text = console.getvalue()
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = previous_handlers
        root.setLevel(previous_level)
        reset_config()

    for sink_text in (file_text, console_text):
        assert all(marker not in sink_text for marker in SENSITIVE_MARKERS)
        assert "[redacted_log_event length=" in sink_text
        assert "sha256=" in sink_text


def test_safe_event_helper_emits_only_event_hash_size_metrics_and_error_class(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Call-site helper records must be safe before formatter processing."""

    logger = logging.getLogger("live_batch_011.safe_event")
    caplog.set_level(logging.WARNING, logger=logger.name)
    log_safe_event(
        logger,
        logging.WARNING,
        "batch.synthetic_provider_failure",
        content=SENSITIVE_TEXT,
        error=ValueError(SENSITIVE_TEXT),
        metrics={"attempt": 2},
    )

    record = caplog.records[-1]
    payload = json.loads(record.getMessage())
    assert payload["event"] == "batch.synthetic_provider_failure"
    assert payload["content_size"] == len(SENSITIVE_TEXT.encode("utf-8"))
    assert payload["content_sha256"]
    assert payload["error_class"] == "ValueError"
    assert payload["attempt"] == 2
    assert record.event == "batch.synthetic_provider_failure"
    assert record.content_type == "str"
    assert record.content_size == len(SENSITIVE_TEXT.encode("utf-8"))
    assert record.content_sha256
    assert record.error_class == "ValueError"
    assert record.attempt == 2
    assert all(marker not in repr(vars(record)) for marker in SENSITIVE_MARKERS)


def test_safe_event_metadata_survives_default_formatter() -> None:
    """Trusted safe-event fields remain useful in the default sink output."""

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SensitiveDataFormatter("%(message)s"))
    logger = logging.getLogger("live_batch_011.safe_formatter")
    previous_handlers = list(logger.handlers)
    previous_propagate = logger.propagate
    logger.handlers = [handler]
    logger.propagate = False
    try:
        log_safe_event(
            logger,
            logging.WARNING,
            "batch.synthetic_provider_failure",
            content=SENSITIVE_TEXT,
            error=ValueError(SENSITIVE_TEXT),
            metrics={"attempt": 2},
        )
    finally:
        logger.handlers = previous_handlers
        logger.propagate = previous_propagate

    payload = json.loads(stream.getvalue())
    assert payload["event"] == "batch.synthetic_provider_failure"
    assert payload["attempt"] == 2
    assert payload["error_class"] == "ValueError"
    assert all(marker not in stream.getvalue() for marker in SENSITIVE_MARKERS)


@pytest.mark.asyncio
async def test_packet_finalization_failure_keeps_exception_class_in_default_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage failures must keep class/stage visible without the exception message."""

    import app.main as app_main

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SensitiveDataFormatter("%(message)s"))
    logger = logging.getLogger("app.main")
    previous_handlers = list(logger.handlers)
    previous_propagate = logger.propagate
    logger.handlers = [handler]
    logger.propagate = False
    monkeypatch.setattr(
        app_main.batch_processor,
        "update_packet_finalization",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        app_main.batch_processor,
        "mark_packet_finalization_blocked",
        lambda *_args, **_kwargs: None,
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id="job-log-test",
        session_id="sess",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="hash",
    )

    async def boom() -> None:
        raise ValueError("document_file_id is required for immutable document identity")

    try:
        with pytest.raises(app_main._PacketFinalizationStopped):
            await app_main._run_packet_finalization_stage(
                request,
                stage=PacketFinalizationStage.RECONCILIATION,
                percent=45,
                safe_message="reconciling",
                operation=boom,
            )
    finally:
        logger.handlers = previous_handlers
        logger.propagate = previous_propagate

    payload = json.loads(stream.getvalue())
    assert payload["event"] == "batch.packet_finalization.failed.reconciliation"
    assert payload["error_class"] == "ValueError"
    assert "document_file_id" not in stream.getvalue()
    assert "[redacted_log_event" not in stream.getvalue()


def test_observability_payload_survives_default_formatter_with_hashed_context() -> None:
    """Redacted telemetry remains structured while correlation IDs are hashed."""

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SensitiveDataFormatter("%(message)s"))
    logger = logging.getLogger("customs_assistant.observability")
    previous_handlers = list(logger.handlers)
    previous_propagate = logger.propagate
    logger.handlers = [handler]
    logger.propagate = False
    try:
        emit_event(
            "batch.synthetic_observability",
            context=TelemetryContext(session_id=SENSITIVE_TEXT),
            severity=TelemetrySeverity.WARNING,
            status=TelemetryStatus.FAILURE,
            metadata={
                "attempt_count": 2,
                "document_name": SENSITIVE_TEXT,
                "note": SENSITIVE_TEXT,
            },
        )
    finally:
        logger.handlers = previous_handlers
        logger.propagate = previous_propagate

    payload = json.loads(stream.getvalue())
    assert payload["event_name"] == "batch.synthetic_observability"
    assert payload["status"] == "failure"
    assert payload["metadata"]["attempt_count"] == 2
    assert payload["metadata"]["note"].startswith("meta_")
    assert payload["context"]["session_id"].startswith("ctx_")
    assert all(marker not in stream.getvalue() for marker in SENSITIVE_MARKERS)


def test_observability_logger_rejects_content_bearing_event_name() -> None:
    """Event names cannot use the trusted sink to carry user content."""

    with pytest.raises(ValueError, match="developer-owned event ID"):
        emit_event(f"PRODUCT-GRADE {SENSITIVE_TEXT}")


@pytest.mark.asyncio
async def test_ocr_fallback_warning_hashes_uploaded_filename(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The fallback router must not put an uploaded filename in a raw record."""

    primary = OcrResult(
        text="synthetic",
        source="primary",
        provider="primary",
        success=True,
        pages=1,
        page_results=[
            OcrPageResult(page_number=1, text="synthetic", quality_score=0.1)
        ],
    )
    fallback = OcrResult(
        source="fallback",
        provider="fallback",
        success=False,
        error=SENSITIVE_TEXT,
        pages=1,
    )
    router = OcrFallbackRouter(
        primary_provider=_FixedOcrProvider(primary),
        fallback_provider=_FixedOcrProvider(fallback),
        fallback_enabled=True,
        confidence_threshold=0.75,
    )
    caplog.set_level(logging.WARNING, logger="customs_assistant.batch.ocr")

    await router.route_document(b"synthetic", filename=SENSITIVE_TEXT)

    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "ocr.fallback_unusable"
    )
    payload = json.loads(record.getMessage())
    assert payload["content_sha256"]
    assert payload["content_size"] == len(SENSITIVE_TEXT.encode("utf-8"))
    assert all(marker not in repr(vars(record)) for marker in SENSITIVE_MARKERS)


def test_unknown_model_schema_key_is_hashed_in_raw_warning_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed model-controlled field names must be metadata-only."""

    agent = DocumentObjectExtractionAgent(enabled=False)
    schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    caplog.set_level(
        logging.WARNING,
        logger="customs_assistant.batch.document_intelligence.structured_extraction",
    )
    raw = json.dumps(
        {
            "document_type": "invalid-model-value",
            "fields": [{"key": SENSITIVE_TEXT, "value": "synthetic"}],
        }
    )

    assert agent._parse_response(raw, schema=schema) is None

    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "")
        == "document_object_agent.schema_validation_failed"
    )
    payload = json.loads(record.getMessage())
    assert payload["field_key_sha256"]
    assert payload["field_key_size"] == len(SENSITIVE_TEXT.encode("utf-8"))
    assert all(marker not in repr(vars(record)) for marker in SENSITIVE_MARKERS)


def test_classifier_malformed_response_log_contains_no_response_substring(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Classification parse fallback must summarize the full model response."""

    classifier = object.__new__(TARICClassifier)
    caplog.set_level(
        logging.DEBUG,
        logger="customs_assistant.classification.classifier",
    )
    classifier._parse_response(SENSITIVE_TEXT)

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "classification.response_parse_failed"
    ]
    assert records
    assert records[-1].error_class == "JSONDecodeError"
    assert records[-1].content_sha256
    assert all(marker not in caplog.text for marker in SENSITIVE_MARKERS)


@pytest.mark.asyncio
async def test_ecj_malformed_response_log_contains_no_response_substring(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ECJ JSON parse errors must expose metadata rather than response snippets."""

    engine = object.__new__(ECJSearchEngine)
    caplog.set_level(
        logging.ERROR,
        logger="customs_assistant.classification.ecj_search",
    )
    assert await engine._parse_structured_response(SENSITIVE_TEXT) == []

    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "ecj.response_parse_failed"
    )
    assert record.error_class == "JSONDecodeError"
    assert record.content_sha256
    assert all(marker not in caplog.text for marker in SENSITIVE_MARKERS)
