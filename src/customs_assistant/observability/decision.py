"""Decision-tagged observability helpers for product analytics."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Protocol, TypeAlias

from pydantic import BaseModel, Field, model_validator

from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.metrics import metrics_registry
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetryEvent,
    TelemetryStatus,
    TelemetryValue,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

DecisionMetricValue: TypeAlias = str | int | float | bool | None

_METRIC_LABEL_PATTERN = re.compile(r"[^a-z0-9.]+")


class MetricsSink(Protocol):
    """Minimal sink protocol for tests and future remote metric exporters."""

    def increment(self, name: str, amount: int = 1) -> int:
        """Increment a counter.

        Args:
            name: Counter name.
            amount: Non-negative increment.

        Returns:
            Updated counter value.
        """

    def observe_duration(self, name: str, duration_ms: float) -> None:
        """Record a duration observation.

        Args:
            name: Duration metric name.
            duration_ms: Duration in milliseconds.

        Returns:
            None.
        """


class DecisionTelemetry(BaseModel):
    """Typed metadata for one decision event.

    Args:
        decision_id: Stable decision identifier when available.
        session_id: Chat session identifier when safe.
        bundle_id: Batch bundle or job identifier when safe.
        domain: Decision domain, such as classification or valuation.
        model_provider: LLM provider used for model-backed decisions.
        model_id: Model identifier used for model-backed decisions.
        prompt_sha: Hash of the prompt template, not the prompt text.
        taric_version: TARIC content version used for the decision.
        duration_ms: Decision latency in milliseconds.
        confidence: Coarse or numeric decision confidence.
        requires_review: Whether human review is required.
        extra: Additional scalar metadata subject to redaction.
    """

    decision_id: str | None = None
    session_id: str | None = None
    bundle_id: str | None = None
    domain: str
    model_provider: str | None = None
    model_id: str | None = None
    prompt_sha: str | None = None
    taric_version: str | None = None
    duration_ms: float | None = Field(default=None, ge=0)
    confidence: str | float | None = None
    requires_review: bool | None = None
    extra: dict[str, TelemetryValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_domain(self) -> DecisionTelemetry:
        """Validate the domain label.

        Returns:
            The validated telemetry model.

        Raises:
            ValueError: If the domain is empty.
        """

        if not self.domain.strip():
            raise ValueError("domain is required")
        return self

    def metadata(self) -> dict[str, object]:
        """Build redaction-ready metadata with canonical fields protected.

        Returns:
            Metadata suitable for ``emit_event``.
        """

        payload: dict[str, object] = dict(self.extra)
        payload.update(
            {
                "decision_id": self.decision_id,
                "session_id": self.session_id,
                "bundle_id": self.bundle_id,
                "domain": self.domain,
                "model_provider": self.model_provider,
                "model_id": self.model_id,
                "prompt_sha": self.prompt_sha,
                "taric_version": self.taric_version,
                "duration_ms": self.duration_ms,
                "confidence": self.confidence,
                "requires_review": self.requires_review,
            }
        )
        return {key: value for key, value in payload.items() if value is not None}


def emit_decision_event(
    event_name: str,
    *,
    telemetry: DecisionTelemetry,
    status: TelemetryStatus = TelemetryStatus.SUCCESS,
    context: TelemetryContext | None = None,
    metric_tags: Mapping[str, DecisionMetricValue] | None = None,
    metric_sink: MetricsSink | None = None,
) -> TelemetryEvent:
    """Emit one redacted decision event and count decision-tagged metrics.

    Args:
        event_name: Stable event name.
        telemetry: Canonical decision metadata.
        status: Decision status.
        context: Optional correlation context.
        metric_tags: Metric names and low-cardinality values to count.
        metric_sink: Optional sink, useful for tests.

    Returns:
        The emitted telemetry event.
    """

    sink = metric_sink or metrics_registry
    event = emit_event(
        event_name,
        context=context,
        status=status,
        duration_ms=telemetry.duration_ms,
        metadata=telemetry.metadata(),
    )
    sink.increment(f"{_metric_label(telemetry.domain)}.decision.{status.value}")
    if telemetry.duration_ms is not None:
        sink.observe_duration(f"{_metric_label(telemetry.domain)}.decision.duration", telemetry.duration_ms)
    for metric_name, metric_value in (metric_tags or {}).items():
        record_metric_tag(metric_name, metric_value, metric_sink=sink)
    return event


def record_metric_tag(
    metric_name: str,
    metric_value: DecisionMetricValue,
    *,
    metric_sink: MetricsSink | None = None,
) -> str:
    """Count a low-cardinality metric tag.

    Args:
        metric_name: Metric family name, for example
            ``classification.confidence_level``.
        metric_value: Tag value to normalize and count.
        metric_sink: Optional sink, useful for tests.

    Returns:
        The concrete counter name that was incremented.

    Raises:
        ValueError: If the metric name is empty.
    """

    if not metric_name.strip():
        raise ValueError("metric_name is required")
    label = _metric_value_label(metric_value)
    counter_name = f"{_metric_label(metric_name)}.{label}"
    (metric_sink or metrics_registry).increment(counter_name)
    return counter_name


def record_metric_count(
    metric_name: str,
    amount: int,
    *,
    metric_sink: MetricsSink | None = None,
) -> str:
    """Increment an absolute count metric.

    Args:
        metric_name: Metric counter name.
        amount: Non-negative amount to add.
        metric_sink: Optional sink, useful for tests.

    Returns:
        The concrete counter name that was incremented.

    Raises:
        ValueError: If ``amount`` is negative.
    """

    if amount < 0:
        raise ValueError("amount must be non-negative")
    counter_name = _metric_label(metric_name)
    (metric_sink or metrics_registry).increment(counter_name, amount)
    return counter_name


def record_metric_sequence(
    metric_name: str,
    values: Sequence[DecisionMetricValue],
    *,
    metric_sink: MetricsSink | None = None,
) -> tuple[str, ...]:
    """Count each value in a low-cardinality metric sequence.

    Args:
        metric_name: Metric family name.
        values: Values to count.
        metric_sink: Optional sink, useful for tests.

    Returns:
        Concrete counter names that were incremented.
    """

    return tuple(record_metric_tag(metric_name, value, metric_sink=metric_sink) for value in values)


def _metric_value_label(value: DecisionMetricValue) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int | float):
        return _metric_label(str(value))
    return _metric_label(value)


def _metric_label(value: str) -> str:
    normalized = _METRIC_LABEL_PATTERN.sub("_", value.lower()).strip("_")
    return normalized or "unknown"
