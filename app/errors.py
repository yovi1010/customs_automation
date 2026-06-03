"""Error sanitization module for the Customs Assistant UI.

Ensures raw exception tracebacks are never leaked to the frontend.
Generates short correlation IDs so users can quote them when reporting issues.
"""

from __future__ import annotations

import logging
import traceback
import uuid

from customs_assistant.observability import REDACTED, redact_text

logger = logging.getLogger(__name__)

#: User-facing messages keyed by exception type.
#: The lookup walks the exception's MRO and returns the first match.
_ERROR_MAP: dict[type[Exception], str] = {
    TimeoutError: "The processing service is busy and timed out. Retry the same input in a few seconds.",
    ConnectionError: "A network request failed. Retry once, then contact support if it repeats.",
    ValueError: "We couldn't process this input. Please check your data and try again.",
    RuntimeError: "A processing error occurred. Please try again in a moment.",
    Exception: "Something went wrong. We're looking into it.",
}


def _specific_error_message(exc: BaseException) -> str | None:
    """Return a more actionable sanitized message for common failure classes."""

    text = str(exc).casefold()
    if isinstance(exc, ValueError):
        if "invoice date" in text or "date" in text:
            return "Could not parse the invoice date. Re-enter it as YYYY-MM-DD, DD.MM.YYYY, or a clear written date."
        if "currency" in text:
            return "Could not identify the invoice currency. Provide a three-letter code such as EUR, USD, or JPY."
        if "base price" in text or "invoice value" in text or "total invoice value" in text:
            return "Could not identify the invoice value. Provide the total amount and currency."
        if "document" in text or "ocr" in text or "parse" in text:
            return "Could not parse the uploaded document. Retry, upload a clearer document, or enter the key values manually."
    if isinstance(exc, TimeoutError):
        if "valuation" in text:
            return "The valuation engine timed out. Retry the same input in a few seconds."
        if "document" in text or "ocr" in text:
            return "Document parsing timed out. Retry the upload or use a smaller file."
    return None


def generate_correlation_id() -> str:
    """Return a short 6-character correlation ID (first chars of a UUID4).

    Returns:
        A 6-character hexadecimal string, e.g. ``"ab12cd"``.
    """
    return uuid.uuid4().hex[:6]


def friendly_message(exc: BaseException | None = None) -> str:
    """Return a sanitized, user-facing message for *exc*.

    The lookup walks the exception's MRO and uses the first mapping found.
    If *exc* is ``None`` or no specific mapping exists, the generic message
    from ``Exception`` is returned.

    Args:
        exc: The exception that was raised (may be ``None``).

    Returns:
        A short, UI-safe error description.
    """
    if exc is None:
        return _ERROR_MAP[Exception]

    specific_message = _specific_error_message(exc)
    if specific_message:
        return specific_message

    for klass in type(exc).__mro__:
        if klass in _ERROR_MAP:
            return _ERROR_MAP[klass]
    return _ERROR_MAP[Exception]


def log_error(
    exc: BaseException,
    correlation_id: str,
    logger_instance: logging.Logger | None = None,
    extra_context: str | None = None,
) -> None:
    """Log a sanitized exception traceback with a correlation ID.

    Args:
        exc: The exception that was raised.
        correlation_id: Short ID displayed to the user.
        logger_instance: Logger to use. Defaults to the module logger.
        extra_context: Optional extra context string (e.g. endpoint path).
    """
    log = logger_instance or logger
    frames = traceback.extract_tb(exc.__traceback__)
    stack = "\n".join(
        f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}'
        for frame in frames
    )
    tb = f"Traceback (most recent call last):\n{stack}" if stack else "Traceback unavailable"
    ctx = f" [{redact_text(extra_context)}]" if extra_context else ""
    log.error(
        "Error code: %s%s\n%s: %s\n%s",
        correlation_id,
        ctx,
        type(exc).__name__,
        REDACTED,
        tb,
    )


def friendly_error(
    exc: BaseException,
    *,
    correlation_id: str | None = None,
    logger_instance: logging.Logger | None = None,
    extra_context: str | None = None,
) -> tuple[str, str]:
    """Return a sanitized user message + log the full traceback.

    This is the primary entry point for the ticket. Callers receive:
    - A clean message containing the correlation ID so the user can quote it.
    - Full traceback is written to the log (never to the UI).

    Args:
        exc: The exception that was raised.
        correlation_id: Optional pre-generated ID. One is created if omitted.
        logger_instance: Logger to use. Defaults to the module logger.
        extra_context: Optional extra context (e.g. endpoint path) for logs.

    Returns:
        ``(friendly_user_message, correlation_id)`` — the user message already
        includes the correlation ID sentence.
    """
    cid = correlation_id or generate_correlation_id()
    msg = friendly_message(exc)
    user_msg = f"{msg} (Error code: {cid})"
    log_error(exc, cid, logger_instance, extra_context)
    return user_msg, cid
