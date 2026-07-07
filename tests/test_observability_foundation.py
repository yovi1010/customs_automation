"""Tests for the observability module foundation."""

from __future__ import annotations

import json
import logging

from customs_assistant.core.config import get_config, reset_config
from customs_assistant.observability import (
    REDACTED,
    HealthStatus,
    MetricsRegistry,
    TelemetryContext,
    TelemetryStatus,
    build_event,
    emit_event,
    health_registry,
    redact_long_text,
    redact_mapping,
    redact_text,
)


def test_redaction_removes_sensitive_commercial_metadata() -> None:
    """Sensitive metadata is redacted before it can reach INFO logs."""

    redacted = redact_mapping(
        {
            "supplier_name": "Example Fasteners Ltd",
            "invoice_amount": "50000 EUR",
            "operator_email": "broker@example.com",
            "measure_type": "552",
            "line_count": 3,
        }
    )

    assert redacted["supplier_name"] == REDACTED
    assert redacted["invoice_amount"] == REDACTED
    assert redacted["operator_email"] == REDACTED
    assert redacted["measure_type"] == "552"
    assert redacted["line_count"] == 3


def test_redact_text_masks_sensitive_free_text() -> None:
    """Free-text redaction catches common PII, credential, and value patterns."""

    redacted = redact_text(
        "Acme Imports Ltd invoice value 50000 EUR for broker@example.com "
        "with api_key=sk-test-1234567890abcdef and supplier=Hidden Factory "
        "IBAN BG80BNBG96611020345678 phone +359 88 123 4567 VAT BG123456789"
    )

    assert "Acme Imports" not in redacted
    assert "50000" not in redacted
    assert "broker@example.com" not in redacted
    assert "sk-test" not in redacted
    assert "Hidden Factory" not in redacted
    assert "BG80BNBG96611020345678" not in redacted
    assert "+359 88 123 4567" not in redacted
    assert "BG123456789" not in redacted
    assert REDACTED in redacted


def test_redact_long_text_summarizes_ocr_payloads() -> None:
    """Long OCR/prompt payloads should collapse to length/hash metadata."""

    raw = "OCR text " + ("private invoice line Soap Noodles 80/20 " * 40)
    redacted = redact_long_text(raw, label="ocr_text", threshold=80)

    assert redacted.startswith("[redacted_ocr_text length=")
    assert "sha256=" in redacted
    assert "Soap Noodles" not in redacted


def test_build_event_uses_config_and_context_without_raw_metadata() -> None:
    """Structured events carry correlation IDs and only redacted metadata."""

    config = get_config()
    config.observability_service_name = "customs-test"
    try:
        event = build_event(
            "declaration.step.started",
            context=TelemetryContext(
                trace_id="trace-test",
                correlation_id="corr-test",
                job_id="job-1",
                document_id="doc-1",
                line_id="line-1",
            ),
            status=TelemetryStatus.STARTED,
            metadata={"taric_code": "7318156890", "company_name": "Hidden Importer"},
        )
    finally:
        reset_config()

    assert event.service_name == "customs-test"
    assert event.context.trace_id == "trace-test"
    assert event.context.correlation_id == "corr-test"
    assert event.metadata["taric_code"] == "7318156890"
    assert event.metadata["company_name"] == REDACTED


def test_emit_event_logs_redacted_json_when_enabled(caplog) -> None:
    """Emitted telemetry is JSON and does not include sensitive values."""

    config = get_config()
    config.observability_enabled = True
    config.observability_service_name = "customs-test"
    config.observability_log_level = "INFO"
    try:
        with caplog.at_level(logging.INFO, logger="customs_assistant.observability"):
            event = emit_event(
                "batch.export.success",
                status=TelemetryStatus.EXPORTED,
                duration_ms=12.5,
                metadata={"line_id": "public-line-1", "invoice_value": "12345 EUR"},
            )
    finally:
        reset_config()

    assert event.metadata["invoice_value"] == REDACTED
    assert caplog.records
    payload = json.loads(caplog.records[-1].message)
    assert payload["event_name"] == "batch.export.success"
    assert payload["metadata"]["invoice_value"] == REDACTED
    assert "12345 EUR" not in caplog.records[-1].message


def test_metrics_and_health_registries_capture_local_operational_state() -> None:
    """Metrics and health probes expose local snapshots for remote operations."""

    registry = MetricsRegistry()
    assert registry.increment("declaration.step.success") == 1
    with registry.timer("declaration.step.duration") as timer:
        pass

    snapshot = registry.snapshot()
    assert snapshot.counters["declaration.step.success"] == 1
    assert snapshot.durations_ms["declaration.step.duration"][0] >= 0
    assert timer.elapsed_ms is not None

    health_registry.reset()
    try:
        health_registry.record(
            "content_bundle",
            HealthStatus.OK,
            message="manifest loaded",
            metadata={"supplier_name": "Hidden Supplier", "taric_version": "2026-05"},
        )
        assert health_registry.overall_status() == HealthStatus.OK
        probe = health_registry.get("content_bundle")
        assert probe is not None
        assert probe.metadata["supplier_name"] == REDACTED
        assert probe.metadata["taric_version"] == "2026-05"
    finally:
        health_registry.reset()
