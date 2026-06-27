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
SAFE_TOKEN_COUNT_KEYS = {
    "input_token_estimate",
    "input_tokens",
    "output_token_estimate",
    "output_tokens",
    "total_token_estimate",
    "total_tokens",
    "prompt_tokens",
    "completion_tokens",
    "token_count",
    "token_count_estimate",
    "estimated_tokens",
}
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
BEARER_TOKEN_PATTERN = re.compile(
    r"\bBearer\s+[A-Z0-9._~+/-]+=*",
    re.IGNORECASE,
)
API_TOKEN_PATTERN = re.compile(
    r"\b(?:sk|pk|rk|tok|key|secret|sess)[-_][A-Z0-9_-]{12,}\b",
    re.IGNORECASE,
)
CURRENCY_AMOUNT_PATTERN = re.compile(
    r"""
    (?:
        (?:EUR|USD|GBP|BGN|CHF|CNY|JPY|CAD|AUD)\s*
        [+-]?\d[\d,]*(?:\.\d+)?
        |
        [€$£]\s*[+-]?\d[\d,]*(?:\.\d+)?
        |
        [+-]?\d[\d,]*(?:\.\d+)?\s*
        (?:EUR|USD|GBP|BGN|CHF|CNY|JPY|CAD|AUD|€|\$|£)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"""
    \b
    (
        api[_\-\s]?key
        | token
        | secret
        | password
        | supplier(?:[_\-\s]?name)?
        | company(?:[_\-\s]?name)?
        | customer(?:[_\-\s]?name)?
        | delivery[_\-\s]?address
        | ship[_\-\s]?to
        | address
        | invoice(?:[_\-\s]?(?:amount|value|number|no))?
        | amount
        | value
    )
    \s*[:=]\s*
    [^,;\n]+
    """,
    re.IGNORECASE | re.VERBOSE,
)
COMPANY_SUFFIX_PATTERN = re.compile(
    r"""
    \b
    (?:[A-Z][A-Za-z0-9&.'-]*\s+){0,4}
    [A-Z][A-Za-z0-9&.'-]*\s+
    (?:Ltd|Limited|LLC|Inc|Corp|Corporation|GmbH|AG|BV|B\.V\.|S\.A\.|SARL|SRL|S\.r\.l\.|OOD|EOOD|AD|EAD)
    \b
    """,
    re.VERBOSE,
)
ADDRESS_TEXT_PATTERN = re.compile(
    r"""
    \b
    \d{1,6}
    (?:\s+[A-Za-z0-9.'-]+){1,5}
    \s+
    (?:street|str|st|avenue|ave|road|rd|boulevard|blvd|drive|dr|lane|ln)
    (?:\s+[A-Za-z.'-]+){0,3}
    \b
    """,
    re.IGNORECASE | re.VERBOSE,
)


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
        return redact_text(value)
    return "[non_scalar]"


def redact_text(value: str) -> str:
    """Redact sensitive scalar content from a free-text log field.

    Args:
        value: Free text that may contain credentials, PII, or commercial data.

    Returns:
        Text with recognizable sensitive snippets replaced by ``REDACTED``.
    """

    redacted = BEARER_TOKEN_PATTERN.sub(f"Bearer {REDACTED}", value)
    redacted = API_TOKEN_PATTERN.sub(REDACTED, redacted)
    redacted = EMAIL_PATTERN.sub(REDACTED, redacted)
    redacted = CURRENCY_AMOUNT_PATTERN.sub(REDACTED, redacted)
    redacted = SENSITIVE_ASSIGNMENT_PATTERN.sub(
        lambda match: f"{match.group(1)}={REDACTED}",
        redacted,
    )
    redacted = ADDRESS_TEXT_PATTERN.sub(REDACTED, redacted)
    return COMPANY_SUFFIX_PATTERN.sub(REDACTED, redacted)


def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower())
    if normalized in SAFE_TOKEN_COUNT_KEYS:
        return False
    return any(part in normalized for part in SENSITIVE_KEY_PARTS)
