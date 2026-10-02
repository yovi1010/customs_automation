"""Structured telemetry logging helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import re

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
CONTENT_SAFE_LOG_RECORD_MARKER = "_customs_content_safe_v1"
SAFE_EVENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]{2,127}$")
SAFE_LOG_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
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
        ValueError: If ``event_name`` is not a stable developer-owned ID.
    """

    if not SAFE_EVENT_NAME_PATTERN.fullmatch(event_name):
        raise ValueError("event_name must be a stable developer-owned event ID")
    config = get_config()
    redacted_metadata: dict[str, TelemetryValue] = (
        redact_mapping(metadata) if metadata is not None else {}
    )
    from customs_assistant.observability.journey import current_context
    inherited = current_context()
    if context is not None:
        inherited = inherited.model_copy(update=context.model_dump(exclude_none=True))
    return TelemetryEvent(
        event_name=event_name,
        service_name=config.observability_service_name,
        severity=severity,
        status=status,
        context=inherited,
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
    safe_details: dict[str, object] | None = None,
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
        ValueError: If ``event_name`` is not a stable developer-owned ID.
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
        payload = event.model_dump(mode="json")
        payload["context"] = {
            key: _safe_context_identifier(value)
            for key, value in payload["context"].items()
        }
        payload["metadata"] = {
            _safe_log_key(key): _safe_log_metadata_value(value)
            for key, value in payload["metadata"].items()
        }
        if safe_details:
            # Only explicit diagnostic call sites may supply these developer-owned
            # labels. User strings, DOM text, values, and raw URLs are forbidden.
            allowed = {"route", "method", "action", "control", "reason_code", "error_class",
                       "stack_frames", "stage", "provider", "model", "attempt", "timeout_seconds",
                       "http_status", "revision", "expected_revision", "field", "source",
                       "file_count", "file_id", "duration_ms", "sequence", "element_index",
                       "disabled", "kind", "outcome", "app_revision", "call_id"}
            payload["diagnostics"] = {k: v for k, v in safe_details.items() if k in allowed}
        from customs_assistant.observability.journey import persist_event
        persist_event(payload)
        logger.log(
            SEVERITY_TO_LOG_LEVEL[severity],
            json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")),
            extra={
                "event": event.event_name,
                CONTENT_SAFE_LOG_RECORD_MARKER: True,
            },
        )
    return event


def _log_level(value: str) -> int:
    level = getattr(logging, value.upper(), logging.INFO)
    return level if isinstance(level, int) else logging.INFO


def _safe_context_identifier(value: object) -> str | None:
    """Return a stable non-reversible correlation identifier."""

    if value is None:
        return None
    payload = str(value).encode("utf-8", errors="replace")
    return f"ctx_{hashlib.sha256(payload).hexdigest()[:12]}"


def _safe_log_key(value: object) -> str:
    """Return a developer label or a digest for an arbitrary metadata key."""

    text = str(value)
    if SAFE_LOG_KEY_PATTERN.fullmatch(text):
        return text
    return f"field_{hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()[:12]}"


def _safe_log_metadata_value(value: object) -> object:
    """Return a content-safe scalar for the trusted observability sink."""

    if value is None or isinstance(value, bool | int | float):
        return value
    if value == "[REDACTED]":
        return value
    payload = str(value).encode("utf-8", errors="replace")
    return f"meta_{hashlib.sha256(payload).hexdigest()[:12]}"
