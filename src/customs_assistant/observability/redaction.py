"""Redaction helpers for customer-safe observability payloads."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.observability.models import TelemetryValue

REDACTED = "[REDACTED]"
SENSITIVE_KEY_PARTS = {
    "address",
    "amount",
    "api_key",
    "company",
    "customer",
    "document_text",
    "invoice",
    "name",
    "password",
    "raw",
    "secret",
    "supplier",
    "token",
    "value",
}
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)


def redact_mapping(payload: Mapping[str, object]) -> dict[str, TelemetryValue]:
    """Return a redacted scalar-only telemetry mapping.

    Args:
        payload: User, document, or workflow metadata to sanitize.

    Returns:
        Redacted metadata safe for INFO-level structured logs.

    Raises:
        TypeError: If ``payload`` is not a mapping.
    """

    if not isinstance(payload, Mapping):
        raise TypeError("payload must be a mapping")
    return {key: redact_value(key, value) for key, value in payload.items()}


def redact_value(key: str, value: object) -> TelemetryValue:
    """Redact one metadata value according to key and scalar content.

    Args:
        key: Metadata field name.
        value: Metadata value.

    Returns:
        A scalar value safe for structured telemetry.
    """

    if _is_sensitive_key(key):
        return REDACTED
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return EMAIL_PATTERN.sub(REDACTED, value)
    return "[non_scalar]"


def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower())
    return any(part in normalized for part in SENSITIVE_KEY_PARTS)
