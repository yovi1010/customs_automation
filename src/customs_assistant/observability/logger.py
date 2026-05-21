"""Structured telemetry logging helpers."""

from __future__ import annotations

import json
import logging

from customs_assistant.core.config import get_config
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetryEvent,
    TelemetrySeverity,
    TelemetryStatus,
    TelemetryValue,
)
from customs_assistant.observability.redaction import redact_mapping

LOGGER_NAME = "customs_assistant.observability"
SEVERITY_TO_LOG_LEVEL = {
    TelemetrySeverity.DEBUG: logging.DEBUG,
    TelemetrySeverity.INFO: logging.INFO,
    TelemetrySeverity.WARNING: logging.WARNING,
    TelemetrySeverity.ERROR: logging.ERROR,
}


def build_event(
    event_name: str,
    *,
    context: TelemetryContext | None = None,
    severity: TelemetrySeverity = TelemetrySeverity.INFO,
    status: TelemetryStatus | None = None,
    duration_ms: float | None = None,
    metadata: dict[str, object] | None = None,
) -> TelemetryEvent:
    """Build a redacted structured telemetry event.

    Args:
        event_name: Stable event name.
        context: Optional correlation context.
        severity: Event severity.
        status: Workflow status.
        duration_ms: Optional operation duration in milliseconds.
        metadata: Optional event metadata to redact before logging.

    Returns:
        A structured telemetry event.

    Raises:
        ValueError: If ``event_name`` is empty.
    """

    if not event_name.strip():
        raise ValueError("event_name is required")
    config = get_config()
    redacted_metadata: dict[str, TelemetryValue] = (
        redact_mapping(metadata) if metadata is not None else {}
    )
    return TelemetryEvent(
        event_name=event_name,
        service_name=config.observability_service_name,
        severity=severity,
        status=status,
        context=context or TelemetryContext(),
        duration_ms=duration_ms,
        metadata=redacted_metadata,
    )


def emit_event(
    event_name: str,
    *,
    context: TelemetryContext | None = None,
    severity: TelemetrySeverity = TelemetrySeverity.INFO,
    status: TelemetryStatus | None = None,
    duration_ms: float | None = None,
    metadata: dict[str, object] | None = None,
) -> TelemetryEvent:
    """Build and log a redacted structured telemetry event.

    Args:
        event_name: Stable event name.
        context: Optional correlation context.
        severity: Event severity.
        status: Workflow status.
        duration_ms: Optional operation duration in milliseconds.
        metadata: Optional event metadata to redact before logging.

    Returns:
        The structured event that was emitted or would have been emitted.

    Raises:
        ValueError: If ``event_name`` is empty.
    """

    event = build_event(
        event_name,
        context=context,
        severity=severity,
        status=status,
        duration_ms=duration_ms,
        metadata=metadata,
    )
    config = get_config()
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(_log_level(config.observability_log_level))
    if config.observability_enabled:
        logger.log(
            SEVERITY_TO_LOG_LEVEL[severity],
            json.dumps(event.model_dump(mode="json"), sort_keys=True),
        )
    return event


def _log_level(value: str) -> int:
    level = getattr(logging, value.upper(), logging.INFO)
    return level if isinstance(level, int) else logging.INFO
