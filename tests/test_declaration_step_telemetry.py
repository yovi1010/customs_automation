"""Tests for declaration workflow step-level telemetry."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.observability import (
    DECLARATION_STEP_EVENT_STATUSES,
    DECLARATION_STEP_NUMBERS,
    DECLARATION_WORKFLOW_STEP_DEFINITIONS,
    DECLARATION_WORKFLOW_STEPS,
    REDACTED,
    DeclarationConfidenceBand,
    DeclarationStepTelemetry,
    DeclarationWorkflowStep,
    TelemetryStatus,
    build_declaration_step_event,
    emit_declaration_step_event,
    metrics_registry,
    redact_mapping,
)


def test_declaration_workflow_defines_exactly_steps_1_to_11() -> None:
    """The ideal declaration flow exposes stable typed steps 1-11."""

    numbers = [definition.number for definition in DECLARATION_WORKFLOW_STEP_DEFINITIONS]

    assert numbers == list(range(1, 12))
    assert len(DECLARATION_WORKFLOW_STEPS) == 11
    assert set(DECLARATION_STEP_NUMBERS.values()) == set(range(1, 12))
    assert DECLARATION_STEP_NUMBERS[DeclarationWorkflowStep.DOCUMENT_INTAKE] == 1
    assert DECLARATION_STEP_NUMBERS[DeclarationWorkflowStep.FILING_HANDOFF] == 11


def test_declaration_step_event_statuses_cover_required_lifecycle_events() -> None:
    """Declaration telemetry supports the required step lifecycle statuses."""

    assert DECLARATION_STEP_EVENT_STATUSES == (
        TelemetryStatus.STARTED,
        TelemetryStatus.SUCCESS,
        TelemetryStatus.RETRY,
        TelemetryStatus.FALLBACK,
        TelemetryStatus.BLOCKED,
        TelemetryStatus.HUMAN_REVIEW,
        TelemetryStatus.EXPORTED,
        TelemetryStatus.FAILURE,
    )


def test_build_declaration_step_event_captures_safe_operational_metadata() -> None:
    """Step events retain safe operational metadata and redact sensitive extras."""

    event = build_declaration_step_event(
        DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
        TelemetryStatus.SUCCESS,
        llm_provider="openai",
        model_family="gpt-4.1",
        retrieval_source_counts={"BTI": 3, "supplier_name": 4},
        taric_content_version="2026-05-20",
        confidence_band=DeclarationConfidenceBand.HIGH,
        latency_ms=123.4,
        input_tokens=100,
        output_tokens=25,
        cost_estimate_usd=0.0123,
        metadata={"company_name": "Hidden Importer Ltd", "line_count": 2},
    )

    assert event.event_name == "declaration.step.success"
    assert event.status == TelemetryStatus.SUCCESS
    assert event.duration_ms == 123.4
    assert event.metadata["declaration_step"] == "classification_workbench"
    assert event.metadata["declaration_step_number"] == 4
    assert event.metadata["llm_provider"] == "openai"
    assert event.metadata["model_family"] == "gpt-4.1"
    assert event.metadata["retrieval_source_count_bti"] == 3
    assert event.metadata["retrieval_source_count_other"] == 4
    assert event.metadata["taric_content_version"] == "2026-05-20"
    assert event.metadata["confidence_band"] == DeclarationConfidenceBand.HIGH
    assert event.metadata["latency_ms"] == 123.4
    assert event.metadata["input_tokens"] == 100
    assert event.metadata["output_tokens"] == 25
    assert event.metadata["total_tokens"] == 125
    assert event.metadata["cost_estimate_usd"] == 0.0123
    assert event.metadata["company_name"] == REDACTED
    assert event.metadata["line_count"] == 2


def test_retrieval_source_metadata_uses_coarse_allowlisted_keys() -> None:
    """Arbitrary retrieval source names must not leak into telemetry keys."""

    event = build_declaration_step_event(
        DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
        TelemetryStatus.SUCCESS,
        retrieval_source_counts={
            "BTI": 3,
            "bti_cache": 2,
            "Acme Imports Ltd BTI cache": 4,
        },
    )

    assert event.metadata["retrieval_source_count_bti"] == 5
    assert event.metadata["retrieval_source_count_other"] == 4
    assert "retrieval_source_count_acme_imports_ltd_bti_cache" not in event.metadata


def test_extra_metadata_cannot_override_canonical_step_fields() -> None:
    """Caller metadata must not spoof canonical declaration event fields."""

    event = build_declaration_step_event(
        DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
        TelemetryStatus.SUCCESS,
        retrieval_source_counts={"BTI": 3},
        latency_ms=123.4,
        metadata={
            "declaration_step": "spoofed",
            "declaration_step_number": 999,
            "latency_ms": 999.0,
            "retrieval_source_count_bti": 999,
        },
    )

    assert event.metadata["declaration_step"] == "classification_workbench"
    assert event.metadata["declaration_step_number"] == 4
    assert event.metadata["latency_ms"] == 123.4
    assert event.metadata["retrieval_source_count_bti"] == 3


def test_failure_event_derives_exception_class_and_warning_error_severity() -> None:
    """Failure and intervention events map to safe severity and exception metadata."""

    failure_event = build_declaration_step_event(
        DeclarationWorkflowStep.TARIC_ENRICHMENT,
        TelemetryStatus.FAILURE,
        exception=TimeoutError("TARIC request timed out"),
    )
    blocked_event = build_declaration_step_event(
        DeclarationWorkflowStep.COMPLETENESS_RESOLVER,
        TelemetryStatus.BLOCKED,
    )

    assert failure_event.severity.value == "error"
    assert failure_event.metadata["exception_class"] == "TimeoutError"
    assert blocked_event.severity.value == "warning"


def test_emit_declaration_step_event_updates_counters_and_duration_metrics() -> None:
    """Emitting a step event records local operational counters and durations."""

    metrics_registry.reset()
    try:
        event = emit_declaration_step_event(
            DeclarationWorkflowStep.DECLARATION_EXPORT,
            TelemetryStatus.EXPORTED,
            latency_ms=40.0,
        )
        snapshot = metrics_registry.snapshot()

        assert event.event_name == "declaration.step.exported"
        assert snapshot.counters["declaration.step.declaration_export.exported"] == 1
        assert snapshot.durations_ms["declaration.step.declaration_export.duration"] == [40.0]
    finally:
        metrics_registry.reset()


def test_declaration_step_telemetry_rejects_unsupported_status_and_bad_counts() -> None:
    """Declaration source counts, token totals, and statuses are validated."""

    with pytest.raises(ValidationError):
        DeclarationStepTelemetry(
            step=DeclarationWorkflowStep.FACT_EXTRACTION,
            status=TelemetryStatus.EXPORTED,
            retrieval_source_counts={"taric": -1},
        )
    with pytest.raises(ValidationError, match="total_tokens"):
        DeclarationStepTelemetry(
            step=DeclarationWorkflowStep.FACT_EXTRACTION,
            status=TelemetryStatus.SUCCESS,
            input_tokens=3,
            output_tokens=4,
            total_tokens=999,
        )
    with pytest.raises(ValidationError, match="exported is not valid"):
        DeclarationStepTelemetry(
            step=DeclarationWorkflowStep.DOCUMENT_INTAKE,
            status=TelemetryStatus.EXPORTED,
        )
    with pytest.raises(ValidationError, match="human_review is not valid"):
        DeclarationStepTelemetry(
            step=DeclarationWorkflowStep.DOCUMENT_INTAKE,
            status=TelemetryStatus.HUMAN_REVIEW,
        )


def test_redaction_preserves_token_estimates_and_cost_estimates() -> None:
    """Sensitive-value redaction must not remove token counts or cost metadata."""

    redacted = redact_mapping(
        {
            "input_tokens": 100,
            "output_token_estimate": 30,
            "total_tokens": 130,
            "cost_estimate_usd": 0.02,
            "invoice_value": "500 EUR",
        }
    )

    assert redacted["input_tokens"] == 100
    assert redacted["output_token_estimate"] == 30
    assert redacted["total_tokens"] == 130
    assert redacted["cost_estimate_usd"] == 0.02
    assert redacted["invoice_value"] == REDACTED
