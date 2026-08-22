"""Logging configuration for Customs Assistant."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING

from customs_assistant.core.config import get_settings
from customs_assistant.core.log_safety import (
    CONTENT_SAFE_LOG_RECORD_MARKER,
    raw_log_content_allowed,
    safe_artifact_dir,
    safe_llm_response_log,
    safe_prompt_log,
    safe_text_summary,
)
from customs_assistant.observability import REDACTED, redact_mapping, redact_text, redact_value
from customs_assistant.observability.redaction import redact_long_text

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from customs_assistant.observability.models import TelemetryValue

# Create temp log directory if it doesn't exist. Explicit log_dir overrides are
# still honored by setup_logging().
LOGS_DIR = safe_artifact_dir("logs")

# Generate timestamped log file
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_FILE = LOGS_DIR / f"customs_assistant_{timestamp}.log"
SAFE_CONTEXT_TEXT_PATTERN = re.compile(r"^[A-Za-z0-9_.:/\\-]{1,96}$")
SAFE_EVENT_MESSAGE_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]{2,127}$")


class SensitiveDataFormatter(logging.Formatter):
    """Formatter that redacts recognizable sensitive text at INFO and above.

    Args:
        fmt: Logging format string.
        datefmt: Optional datetime format string.
        style: Logging format style.
        validate: Whether to validate the format string.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Format a log record and redact sensitive default content.

        Args:
            record: Log record to format.

        Returns:
            A formatted log line safe for default sinks.
        """

        if raw_log_content_allowed():
            return super().format(record)
        return super().format(_content_safe_default_record(record))


def setup_logging(
    log_level: int | str = logging.DEBUG,
    log_dir: str | None = None,
    *,
    max_bytes: int | None = None,
    backup_count: int | None = None,
) -> Path:
    """Set up logging configuration for the entire application.

    Args:
        log_level: Logging level or standard level name.
        log_dir: Custom log directory. Defaults to ``CUSTOMS_LOG_DIR`` and
            then a safe temporary artifact directory.
        max_bytes: Maximum active log-file size before rotation.
        backup_count: Number of rotated files to retain.

    Returns:
        Path to the active log file.
    """
    global LOGS_DIR, LOG_FILE

    settings = get_settings()
    configured_log_dir = log_dir if log_dir is not None else settings.log_dir
    LOGS_DIR = (
        Path(configured_log_dir).expanduser().resolve()
        if configured_log_dir
        else safe_artifact_dir("logs").resolve()
    )
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    LOG_FILE = LOGS_DIR / f"customs_assistant_{timestamp}.log"
    rotation_max_bytes = max_bytes if max_bytes is not None else settings.log_max_bytes
    rotation_backup_count = (
        backup_count if backup_count is not None else settings.log_backup_count
    )
    if rotation_max_bytes < 1024:
        raise ValueError("max_bytes must be at least 1024")
    if rotation_backup_count < 1:
        raise ValueError("backup_count must be at least 1")

    # Create formatter
    formatter = SensitiveDataFormatter(
        fmt='%(asctime)s | %(levelname)-8s | %(name)s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # File handler - logs everything
    file_handler = RotatingFileHandler(
        LOG_FILE,
        mode="a",
        maxBytes=rotation_max_bytes,
        backupCount=rotation_backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    # Console handler - only INFO and above
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    # Root logger configuration
    root_logger = logging.getLogger()
    root_logger.setLevel(_coerce_log_level(log_level))

    # Clear existing handlers to avoid duplicates
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    logging.getLogger("customs_assistant.core.llm_providers").setLevel(logging.DEBUG)

    logging.getLogger(__name__).info(
        "logging.initialized",
        extra={"event": "logging.initialized"},
    )

    return LOG_FILE


def _coerce_log_level(value: int | str) -> int:
    """Return a standard logging level from an integer or level name."""

    if isinstance(value, int):
        return value
    normalized = value.strip().upper()
    candidate = logging.getLevelName(normalized)
    if isinstance(candidate, int):
        return candidate
    raise ValueError(f"unsupported log level: {value!r}")


def log_separator(logger: logging.Logger, title: str = "") -> None:
    """Add a visual separator in logs for readability."""
    logger.info("=" * 80)
    if title:
        logger.info("  %s", title)
        logger.info("=" * 80)


def _safe_text_summary(value: str) -> str:
    """Return non-reversible metadata for sensitive free text.

    Args:
        value: Text to summarize without disclosing content.

    Returns:
        Length and SHA-256 digest prefix for correlating repeated values.
    """

    return safe_text_summary(value)


def _redact_debug_log_line(formatted: str) -> str:
    """Redact or summarize DEBUG log lines that may carry raw text."""

    lowered = formatted.casefold()
    sensitive_debug_markers = (
        "full prompt",
        "llm prompt",
        "llm response",
        "ocr text",
        "ocr preview",
        "raw llm",
        "raw response",
        "document text",
    )
    if any(marker in lowered for marker in sensitive_debug_markers):
        return safe_text_summary(formatted, kind="debug_log_line")
    return redact_long_text(formatted, label="debug_log_line", threshold=1000)


def _content_safe_default_record(record: logging.LogRecord) -> logging.LogRecord:
    """Return a record safe for default console and file sinks."""

    message = record.getMessage()
    is_trusted_safe_event = (
        getattr(record, CONTENT_SAFE_LOG_RECORD_MARKER, False) is True
        and isinstance(record.msg, str)
        and not record.args
    )
    is_legacy_safe_event = (
        isinstance(record.msg, str)
        and not record.args
        and SAFE_EVENT_MESSAGE_PATTERN.fullmatch(record.msg) is not None
        and getattr(record, "event", None) == record.msg
    )
    if is_trusted_safe_event or is_legacy_safe_event:
        safe_message = message
    else:
        safe_message = safe_text_summary(message, kind="log_event")
    values = record.__dict__.copy()
    values.update(
        {
            "msg": safe_message,
            "args": (),
            "exc_info": None,
            "exc_text": None,
            "stack_info": None,
        }
    )
    return logging.makeLogRecord(values)


def _safe_context_value(key: str, value: object) -> TelemetryValue:
    """Return a value safe for ERROR-level context logging.

    Args:
        key: Context field name.
        value: Context field value.

    Returns:
        Redacted scalar value or a non-reversible summary for free text.
    """

    redacted = redact_value(key, value)
    if redacted == REDACTED or not isinstance(value, str):
        return redacted
    safe_text = redact_text(value)
    if safe_text == REDACTED or SAFE_CONTEXT_TEXT_PATTERN.fullmatch(safe_text):
        return safe_text
    return _safe_text_summary(value)


# ============================================================================
# User Input Logging
# ============================================================================

def log_user_input(
    user_message: str,
    session_id: str | None = None,
    input_type: str = "initial",
) -> None:
    """Log user input."""
    logger = logging.getLogger('user_input')
    log_separator(logger, f"NEW USER INPUT - Session: {session_id or 'N/A'}")
    logger.info("Input type: %s", redact_text(input_type))
    logger.info("User message: %s", _safe_text_summary(user_message))


# ============================================================================
# Prompt & LLM Logging
# ============================================================================

def log_prompt_construction(level: str, context_length: int, candidates_count: int = 0) -> None:
    """Log prompt construction details."""
    logger = logging.getLogger('prompt_builder')
    logger.debug(f"Building prompt for: {level}")
    if candidates_count:
        logger.debug(f"  - Candidates: {candidates_count}")
    logger.debug(f"  - Context length: {context_length} characters")


def log_full_prompt(prompt_text: str) -> None:
    """Log the complete prompt sent to LLM."""
    logger = logging.getLogger('prompt_builder')
    log_separator(logger, "FULL PROMPT TO LLM")
    logger.debug("LLM prompt content: %s", safe_prompt_log(prompt_text, source_id="prompt_builder"))
    log_separator(logger)


def log_llm_request(
    provider: str,
    model: str,
    task: str,
    item_description: str | None = None,
) -> None:
    """Log LLM request details."""
    logger = logging.getLogger('llm_call')
    logger.info("Calling LLM: %s/%s", redact_text(provider), redact_text(model))
    logger.info("  - Task: %s", redact_text(task))
    if item_description:
        logger.info("  - Item: %s", _safe_text_summary(item_description))


def log_llm_response(
    response_text: str,
    tokens_used: int | None = None,
    duration_ms: int | None = None,
) -> None:
    """Log LLM response."""
    logger = logging.getLogger('llm_call')
    log_separator(logger, "LLM RESPONSE")
    logger.debug("LLM response content: %s", safe_llm_response_log(response_text, source_id="llm_call"))
    if tokens_used:
        logger.info(f"Tokens used: {tokens_used}")
    if duration_ms:
        logger.info(f"Duration: {duration_ms}ms")
    log_separator(logger)


# ============================================================================
# Classification Logging
# ============================================================================

def log_classification_start(
    session_id: str,
    description: str,
    material: str | None = None,
) -> None:
    """Log start of classification."""
    logger = logging.getLogger('classification')
    log_separator(logger, f"CLASSIFICATION START - Session: {session_id}")
    logger.info("Description: %s", _safe_text_summary(description))
    if material:
        logger.info("Material: %s", _safe_text_summary(material))


def log_context_retrieved(
    chapters: Sequence[str],
    hs_notes_length: int,
    cn_notes_length: int,
) -> None:
    """Log context retrieval."""
    logger = logging.getLogger('classification')
    logger.info(f"Retrieved context for chapters: {chapters}")
    logger.debug(f"  - HS notes: {hs_notes_length} chars")
    logger.debug(f"  - CN notes: {cn_notes_length} chars")


def log_classification_result(
    session_id: str,
    taric_code: str,
    confidence: str,
    reasoning: str,
    duration_s: float
) -> None:
    """Log the classification result."""
    logger = logging.getLogger('classification')
    log_separator(logger, f"CLASSIFICATION RESULT - Session: {session_id}")
    logger.info(f"TARIC code: {taric_code}")
    logger.info(f"Confidence: {confidence}")
    logger.info(f"Duration: {duration_s:.2f}s")
    logger.debug(f"Reasoning: {reasoning}")
    log_separator(logger)


def log_clarification_needed(
    session_id: str,
    question: str,
    options: Sequence[str] | None = None,
) -> None:
    """Log when clarification is needed."""
    logger = logging.getLogger('classification')
    logger.info(f"Session {session_id}: Clarification needed")
    logger.info("  Question: %s", _safe_text_summary(question))
    if options:
        logger.info("  Options count: %s", len(options))


# ============================================================================
# ECJ Search Logging
# ============================================================================

def log_ecj_search(taric_code: str, description: str) -> None:
    """Log ECJ search initiation."""
    logger = logging.getLogger('ecj_search')
    logger.info(f"Searching ECJ rulings for: {taric_code}")
    logger.debug(f"Product: {description}")


def log_ecj_results(rulings_count: int, case_numbers: Sequence[str] | None = None) -> None:
    """Log ECJ search results."""
    logger = logging.getLogger('ecj_search')
    logger.info(f"Found {rulings_count} relevant ECJ rulings")
    if case_numbers:
        for case in case_numbers:
            logger.info(f"  - {case}")


# ============================================================================
# Origin Logging
# ============================================================================

def log_origin_query(hs_code: str, agreement: str | None = None) -> None:
    """Log origin determination query."""
    logger = logging.getLogger('origin')
    logger.info(f"Origin query for HS: {hs_code}")
    if agreement:
        logger.info(f"  Agreement: {agreement}")


def log_origin_result(qualifies: bool, agreement: str, rule_summary: str) -> None:
    """Log origin determination result."""
    logger = logging.getLogger('origin')
    logger.info(f"Origin result: {'QUALIFIES' if qualifies else 'DOES NOT QUALIFY'}")
    logger.info(f"  Agreement: {agreement}")
    logger.debug(f"  Rule: {rule_summary}")


# ============================================================================
# Session Logging
# ============================================================================

def log_session_event(
    session_id: str,
    event_type: str,
    details: Mapping[str, object] | None = None,
) -> None:
    """Log session state changes and events."""
    logger = logging.getLogger('session')
    logger.info(f"Session {session_id}: {event_type}")
    if details:
        for key, value in details.items():
            logger.debug(f"  - {key}: {value}")


def log_stage_transition(session_id: str, from_stage: str, to_stage: str) -> None:
    """Log session stage transitions."""
    logger = logging.getLogger('session')
    logger.info(f"Session {session_id}: {from_stage} -> {to_stage}")


# ============================================================================
# Error Logging
# ============================================================================

def log_error(
    error_type: str,
    error_message: str,
    context: Mapping[str, object] | None = None,
) -> None:
    """Log errors with context."""
    logger = logging.getLogger('error')
    logger.error("ERROR: %s", redact_text(error_type))
    logger.error("Message: %s", _safe_text_summary(error_message))
    if context:
        redacted_context = redact_mapping(context)
        for key in redacted_context:
            safe_value = _safe_context_value(key, context[key])
            logger.error("  %s: %s", redact_text(key), safe_value)
