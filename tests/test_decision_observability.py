"""Tests for decision-tagged structured observability."""

from __future__ import annotations

import json
import logging

from customs_assistant.observability import (
    REDACTED,
    DecisionTelemetry,
    MetricsRegistry,
    TelemetryStatus,
    emit_decision_event,
    record_metric_count,
    record_metric_tag,
)


def test_decision_event_carries_common_fields_and_redacts_payload(caplog) -> None:
    """Decision telemetry keeps canonical fields and strips sensitive metadata."""

    sink = MetricsRegistry()
    with caplog.at_level(logging.INFO, logger="customs_assistant.observability"):
        event = emit_decision_event(
            "classification.decision.completed",
            telemetry=DecisionTelemetry(
                decision_id="dec_123",
                session_id="session_123",
                domain="classification",
                model_provider="openai",
                model_id="gpt-test",
                prompt_sha="abc123",
                taric_version="2026-05-26",
                duration_ms=12.0,
                confidence="high",
                requires_review=False,
                extra={"document_text": "Secret Supplier Ltd invoice value 999 EUR"},
            ),
            metric_tags={
                "classification.confidence_level": "high",
                "classification.refinement_triggered": False,
            },
            metric_sink=sink,
        )

    snapshot = sink.snapshot()
    payload = json.loads(caplog.records[-1].message)

    assert event.metadata["decision_id"] == "dec_123"
    assert payload["metadata"]["decision_id"].startswith("meta_")
    assert payload["metadata"]["document_text"] == REDACTED
    metadata_blob = json.dumps(payload["metadata"], sort_keys=True)
    assert "Secret Supplier" not in metadata_blob
    assert "999" not in metadata_blob
    assert snapshot.counters["classification.decision.success"] == 1
    assert snapshot.counters["classification.confidence_level.high"] == 1
    assert snapshot.counters["classification.refinement_triggered.false"] == 1
    assert snapshot.durations_ms["classification.decision.duration"] == [12.0]


def test_decision_metric_helpers_support_fake_sink_counts() -> None:
    """Metric helpers can be counted with a local fake registry."""

    sink = MetricsRegistry()

    confidence_counter = record_metric_tag(
        "origin.flow_step",
        "ask_direct_transport",
        metric_sink=sink,
    )
    count_counter = record_metric_count(
        "chunker.chunk_count",
        3,
        metric_sink=sink,
    )

    snapshot = sink.snapshot()
    assert confidence_counter == "origin.flow_step.ask_direct_transport"
    assert count_counter == "chunker.chunk_count"
    assert snapshot.counters["origin.flow_step.ask_direct_transport"] == 1
    assert snapshot.counters["chunker.chunk_count"] == 3


def test_decision_event_allows_human_review_status_metrics() -> None:
    """Decision events expose review-required states as structured metrics."""

    sink = MetricsRegistry()
    event = emit_decision_event(
        "triage.decision.review_required",
        telemetry=DecisionTelemetry(
            domain="triage",
            confidence="low",
            requires_review=True,
            extra={"triage.escalation_reason": "ambiguous_family_scores"},
        ),
        status=TelemetryStatus.HUMAN_REVIEW,
        metric_tags={"triage.escalation_reason": "ambiguous_family_scores"},
        metric_sink=sink,
    )

    snapshot = sink.snapshot()
    assert event.status == TelemetryStatus.HUMAN_REVIEW
    assert snapshot.counters["triage.decision.human_review"] == 1
    assert snapshot.counters["triage.escalation_reason.ambiguous_family_scores"] == 1
