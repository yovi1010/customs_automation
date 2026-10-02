"""Utilities for safe logging of document, OCR, and LLM text."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from customs_assistant.core.config import LogContentMode, get_config
from customs_assistant.observability.redaction import redact_long_text, redact_text

if TYPE_CHECKING:
    from collections.abc import Mapping

TEXT_DIGEST_LENGTH = 12
SAFE_EVENT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]{2,127}$")
SAFE_METRIC_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CONTENT_SAFE_LOG_RECORD_MARKER = "_customs_content_safe_v1"
_SAFE_TRUSTED_LABEL_FIELDS = frozenset(
    {"schema_document_type", "severity", "validation_rule"}
)
_SAFE_TRUSTED_TYPE_NAMES = frozenset(
    {"NoneType", "bool", "bytes", "dict", "float", "int", "list", "str", "tuple"}
)
_SAFE_TRUSTED_LABEL_PATTERN = re.compile(r"^[a-z0-9_.:-]{1,128}$")
_SAFE_TRUSTED_DIGEST_PATTERN = re.compile(r"^(?:doc_)?[0-9a-f]{12,64}$")


def text_digest(value: str, *, length: int = TEXT_DIGEST_LENGTH) -> str:
    """Return a short non-reversible digest for sensitive text."""

    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:length]


def safe_document_log_id(*parts: object) -> str:
    """Return a stable log-only document identifier from sensitive source parts."""

    joined = "|".join("" if part is None else str(part) for part in parts)
    return f"doc_{text_digest(joined)}"


def safe_content_metadata(
    value: object,
    *,
    prefix: str = "content",
) -> dict[str, str | int]:
    """Return non-reversible type, size, and digest metadata for a value.

    Args:
        value: Potentially sensitive content to summarize.
        prefix: Safe field prefix for the returned metadata.

    Returns:
        Metadata containing no raw representation of ``value``.
    """

    safe_prefix = _safe_metric_key(prefix)
    if isinstance(value, bytes):
        payload = value
        value_type = "bytes"
    else:
        text = value if isinstance(value, str) else str(value)
        payload = text.encode("utf-8", errors="replace")
        value_type = type(value).__name__
    return {
        f"{safe_prefix}_type": value_type,
        f"{safe_prefix}_size": len(payload),
        f"{safe_prefix}_sha256": hashlib.sha256(payload).hexdigest()[:TEXT_DIGEST_LENGTH],
    }


def log_safe_event(
    logger: logging.Logger,
    level: int,
    event_id: str,
    *,
    content: object | None = None,
    error: BaseException | None = None,
    metrics: Mapping[str, int | float | bool | None] | None = None,
) -> None:
    """Emit a content-safe operational event.

    Raw content and exception messages are never logged. Potentially sensitive
    content is represented by type, byte size, and a short SHA-256 digest;
    exceptions are represented by class name only.

    Args:
        logger: Destination logger.
        level: Standard ``logging`` level.
        event_id: Stable developer-owned event identifier.
        content: Optional sensitive content to summarize.
        error: Optional exception whose message must not be emitted.
        metrics: Optional numeric/boolean operational dimensions.
    """

    safe_event_id = _safe_event_id(event_id)
    payload: dict[str, str | int | float | bool | None] = {"event": safe_event_id}
    if content is not None:
        payload.update(safe_content_metadata(content))
    if error is not None:
        payload["error_class"] = type(error).__name__
    for key, value in (metrics or {}).items():
        if value is not None and not isinstance(value, int | float | bool):
            raise TypeError("safe log metrics must be numeric, boolean, or None")
        payload[_safe_metric_key(key)] = value
    extra = dict(payload)
    extra[CONTENT_SAFE_LOG_RECORD_MARKER] = True
    logger.log(
        level,
        json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")),
        extra=extra,
    )
    # Reuse the structured sink so handled failures survive content redaction and
    # remain linked to the request/job. Never forward content or exception text.
    if not get_config().journey_enabled:
        return
    from customs_assistant.observability.journey import failure_metadata, mark_outcome
    from customs_assistant.observability.logger import emit_event
    from customs_assistant.observability.models import TelemetrySeverity, TelemetryStatus
    if error is not None and safe_event_id.startswith("flow."):
        mark_outcome("failure")
    emit_event(safe_event_id,
               severity=TelemetrySeverity.ERROR if level >= logging.ERROR else (
                   TelemetrySeverity.WARNING if level >= logging.WARNING else TelemetrySeverity.INFO),
               status=TelemetryStatus.FAILURE if error is not None else None,
               metadata=dict(metrics or {}),
               safe_details=failure_metadata(error) if error is not None else None)


def log_trusted_safe_payload(
    logger: logging.Logger,
    level: int,
    event_id: str,
    payload: Mapping[str, object],
) -> None:
    """Emit a pre-sanitized structured payload through default safe sinks.

    This helper is only for developer-owned payloads whose values have already
    been reduced to allowlisted labels, counts, booleans, or non-reversible
    metadata. It deliberately marks the record so the default formatter can
    preserve the serialized operational fields.
    """

    safe_event_id = _safe_event_id(event_id)
    safe_payload = {
        str(key): _validated_trusted_value(str(key), value)
        for key, value in payload.items()
    }
    safe_payload["event"] = safe_event_id
    logger.log(
        level,
        json.dumps(safe_payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")),
        extra={
            "event": safe_event_id,
            CONTENT_SAFE_LOG_RECORD_MARKER: True,
        },
    )


def _validated_trusted_value(key: str, value: object) -> object:
    """Validate one value before allowing it through the formatter bypass."""

    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, list | tuple):
        if all(item is None or isinstance(item, bool | int | float) for item in value):
            return list(value)
        raise ValueError("trusted safe payload sequences must contain scalars only")
    if not isinstance(value, str):
        raise ValueError("trusted safe payload values must be scalar")
    if key == "event":
        return _safe_event_id(value)
    if key.endswith("_type") and value in _SAFE_TRUSTED_TYPE_NAMES:
        return value
    if key in _SAFE_TRUSTED_LABEL_FIELDS and _SAFE_TRUSTED_LABEL_PATTERN.fullmatch(value):
        return value
    if (
        key.endswith("_sha256")
        or key.endswith("_hash")
        or key in {"document_id", "segment_id_hash", "source_excerpt_hash"}
    ) and (not value or _SAFE_TRUSTED_DIGEST_PATTERN.fullmatch(value)):
        return value
    raise ValueError(f"trusted safe payload field {key!r} requires hashed metadata")


def raw_log_content_allowed() -> bool:
    """Return whether local forensic raw logging is explicitly enabled."""

    config = get_config()
    return (
        config.log_content_mode == LogContentMode.LOCAL_FORENSIC_DEBUG
        and config.local_forensic_debug_enabled
    )


def effective_log_content_mode() -> LogContentMode:
    """Return the active content mode after applying forensic safeguards."""

    config = get_config()
    if raw_log_content_allowed():
        return LogContentMode.LOCAL_FORENSIC_DEBUG
    if config.log_content_mode == LogContentMode.SAFE_DEBUG:
        return LogContentMode.SAFE_DEBUG
    return LogContentMode.DEFAULT


def safe_text_summary(value: str, *, kind: str = "text", source_id: str | None = None) -> str:
    """Return length/hash metadata for sensitive free text."""

    safe_kind = _safe_label(kind)
    source = f" source_id={_safe_source_id(source_id)}" if source_id else ""
    return f"[redacted_{safe_kind} length={len(value)} sha256={text_digest(value)}{source}]"


def safe_debug_text(
    value: str,
    *,
    kind: str = "text",
    source_id: str | None = None,
    max_chars: int | None = None,
) -> str:
    """Return text appropriate for the configured log-content mode.

    Default mode emits metadata only. Safe debug emits a bounded redacted
    preview plus metadata. Local forensic mode returns raw content only when
    both forensic flags are enabled.
    """

    mode = effective_log_content_mode()
    if mode == LogContentMode.LOCAL_FORENSIC_DEBUG:
        return value
    if mode != LogContentMode.SAFE_DEBUG:
        return safe_text_summary(value, kind=kind, source_id=source_id)

    config = get_config()
    preview_limit = max_chars if max_chars is not None else config.safe_debug_snippet_chars
    redacted = redact_long_text(value, label=kind, threshold=preview_limit)
    if redacted.startswith("[redacted_"):
        preview = redacted
    else:
        preview = redact_text(value).replace("\r", "\\r").replace("\n", "\\n")[:preview_limit]
    return (
        f"{safe_text_summary(value, kind=kind, source_id=source_id)} "
        f"preview={preview!r}"
    )


def safe_prompt_log(prompt_text: str, *, source_id: str | None = None) -> str:
    """Return a safe log representation of an LLM prompt."""

    return safe_debug_text(prompt_text, kind="llm_prompt", source_id=source_id)


def safe_llm_response_log(response_text: str, *, source_id: str | None = None) -> str:
    """Return a safe log representation of an LLM response."""

    return safe_debug_text(response_text, kind="llm_response", source_id=source_id)


def safe_evidence_log(evidence_text: str, *, source_id: str | None = None) -> str:
    """Return a safe log representation of OCR evidence."""

    return safe_debug_text(evidence_text, kind="ocr_evidence", source_id=source_id)


def safe_artifact_dir(kind: str = "logs") -> Path:
    """Return a clearly named temp artifact directory outside the repo by default."""

    safe_kind = _safe_label(kind)
    directory = Path(tempfile.gettempdir()) / "customs_assistant_artifacts" / safe_kind
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _safe_label(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", value).strip("_") or "text"


def _safe_source_id(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"[^a-zA-Z0-9_.:-]+", "_", value)[:96]


def _safe_event_id(value: str) -> str:
    if SAFE_EVENT_ID_PATTERN.fullmatch(value):
        return value
    return f"log_event_{text_digest(value)}"


def _safe_metric_key(value: str) -> str:
    if SAFE_METRIC_KEY_PATTERN.fullmatch(value):
        return value
    return f"metric_{text_digest(value)}"
