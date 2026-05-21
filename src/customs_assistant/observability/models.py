"""Typed observability models for declaration and batch workflows."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TypeAlias
from uuid import uuid4

from pydantic import BaseModel, Field

TelemetryValue: TypeAlias = str | int | float | bool | None


class TelemetrySeverity(StrEnum):
    """Severity labels for structured telemetry events."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class TelemetryStatus(StrEnum):
    """Outcome labels for workflow telemetry."""

    STARTED = "started"
    SUCCESS = "success"
    RETRY = "retry"
    FALLBACK = "fallback"
    BLOCKED = "blocked"
    HUMAN_REVIEW = "human_review"
    EXPORTED = "exported"
    FAILURE = "failure"


class HealthStatus(StrEnum):
    """Health states for local and remote operations checks."""

    OK = "ok"
    DEGRADED = "degraded"
    FAILING = "failing"
    UNKNOWN = "unknown"


class TelemetryContext(BaseModel):
    """Correlation identifiers attached to every telemetry event.

    Args:
        trace_id: Request or user-flow trace identifier.
        correlation_id: Cross-system correlation identifier.
        job_id: Batch job identifier.
        document_id: Uploaded document identifier.
        line_id: Declaration or invoice line identifier.
        session_id: Chat or browser session identifier.
    """

    trace_id: str = Field(default_factory=lambda: f"trace_{uuid4().hex}")
    correlation_id: str | None = None
    job_id: str | None = None
    document_id: str | None = None
    line_id: str | None = None
    session_id: str | None = None


class TelemetryEvent(BaseModel):
    """A safe structured telemetry event.

    Args:
        event_id: Unique event identifier.
        event_name: Stable event name such as ``declaration.step.started``.
        service_name: Emitting service name from centralized config.
        severity: Event severity.
        status: Workflow status for the event.
        timestamp: UTC event timestamp.
        context: Correlation identifiers.
        duration_ms: Optional operation duration in milliseconds.
        metadata: Redacted low-cardinality event metadata.
    """

    event_id: str = Field(default_factory=lambda: f"event_{uuid4().hex}")
    event_name: str
    service_name: str
    severity: TelemetrySeverity = TelemetrySeverity.INFO
    status: TelemetryStatus | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    context: TelemetryContext = Field(default_factory=TelemetryContext)
    duration_ms: float | None = None
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)


class MetricSnapshot(BaseModel):
    """Point-in-time metrics registry snapshot.

    Args:
        counters: Counter values keyed by metric name.
        durations_ms: Duration observations keyed by metric name.
    """

    counters: dict[str, int] = Field(default_factory=dict)
    durations_ms: dict[str, list[float]] = Field(default_factory=dict)


class HealthProbeResult(BaseModel):
    """Result from one health probe.

    Args:
        name: Stable probe name.
        status: Probe health status.
        checked_at: UTC timestamp when the probe was recorded.
        message: Human-readable diagnostic summary.
        metadata: Redacted probe metadata.
    """

    name: str
    status: HealthStatus = HealthStatus.UNKNOWN
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    message: str = ""
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)
