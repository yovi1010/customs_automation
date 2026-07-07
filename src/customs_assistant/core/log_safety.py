"""Utilities for safe logging of document, OCR, and LLM text."""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path

from customs_assistant.core.config import LogContentMode, get_config
from customs_assistant.observability.redaction import redact_long_text, redact_text

TEXT_DIGEST_LENGTH = 12


def text_digest(value: str, *, length: int = TEXT_DIGEST_LENGTH) -> str:
    """Return a short non-reversible digest for sensitive text."""

    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:length]


def safe_document_log_id(*parts: object) -> str:
    """Return a stable log-only document identifier from sensitive source parts."""

    joined = "|".join("" if part is None else str(part) for part in parts)
    return f"doc_{text_digest(joined)}"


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
