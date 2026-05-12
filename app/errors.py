"""Error sanitization module for the Customs Assistant UI.

Ensures raw exception tracebacks are never leaked to the frontend.
Generates short correlation IDs so users can quote them when reporting issues.
"""

from __future__ import annotations

import logging
import traceback
import uuid
from typing import Optional

logger = logging.getLogger(__name__)

#: User-facing messages keyed by exception type.
#: The lookup walks the exception's MRO and returns the first match.
_ERROR_MAP: dict[type[Exception], str] = {
    TimeoutError: "The classifier is busy — please retry in a few seconds.",
    ConnectionError: "A network error occurred — please check your connection and retry.",
    ValueError: "We couldn't process this input. Please check your data and try again.",
    RuntimeError: "A processing error occurred. Please try again in a moment.",
    Exception: "Something went wrong. We're looking into it.",
}


def generate_correlation_id() -> str:
    """Return a short 6-character correlation ID (first chars of a UUID4).

    Returns:
        A 6-character hexadecimal string, e.g. ``"ab12cd"``.
    """
    return uuid.uuid4().hex[:6]


def friendly_message(exc: Optional[BaseException] = None) -> str:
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

    for klass in type(exc).__mro__:
        if klass in _ERROR_MAP:
            return _ERROR_MAP[klass]
    return _ERROR_MAP[Exception]


def log_error(
    exc: BaseException,
    correlation_id: str,
    logger_instance: Optional[logging.Logger] = None,
    extra_context: Optional[str] = None,
) -> None:
    """Log the full exception with a correlation ID.

    Args:
        exc: The exception that was raised.
        correlation_id: Short ID displayed to the user.
        logger_instance: Logger to use. Defaults to the module logger.
        extra_context: Optional extra context string (e.g. endpoint path).
    """
    log = logger_instance or logger
    tb = traceback.format_exc()
    ctx = f" [{extra_context}]" if extra_context else ""
    log.error(
        f"Error code: {correlation_id}{ctx}\n{tb}",
        exc_info=False,  # Already captured above to avoid double tracebacks
    )


def friendly_error(
    exc: BaseException,
    *,
    correlation_id: Optional[str] = None,
    logger_instance: Optional[logging.Logger] = None,
    extra_context: Optional[str] = None,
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
