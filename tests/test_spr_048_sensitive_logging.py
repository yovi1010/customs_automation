"""Regression tests for SPR-048 sensitive logging controls."""

from __future__ import annotations

import logging

from app.errors import log_error as log_ui_error
from customs_assistant.core.logging_config import (
    log_clarification_needed,
    log_classification_start,
    log_error,
    log_llm_request,
    log_user_input,
)
from customs_assistant.observability import REDACTED

SENSITIVE_TEXT = (
    "Acme Imports Ltd invoice value 50000 EUR from supplier=Hidden Factory "
    "contact broker@example.com"
)


def test_legacy_info_helpers_summarize_free_text(caplog) -> None:
    """Legacy INFO helpers must not emit raw user or product snippets."""

    with caplog.at_level(logging.INFO):
        log_user_input(SENSITIVE_TEXT, session_id="session-1")
        log_llm_request("openai", "gpt-test", "classification", SENSITIVE_TEXT)
        log_classification_start("session-1", SENSITIVE_TEXT, material="stainless steel")
        log_clarification_needed("session-1", SENSITIVE_TEXT, [SENSITIVE_TEXT])

    assert "Acme Imports" not in caplog.text
    assert "50000" not in caplog.text
    assert "broker@example.com" not in caplog.text
    assert "Hidden Factory" not in caplog.text
    assert "[redacted_text length=" in caplog.text
    assert "Options count: 1" in caplog.text


def test_legacy_error_helper_redacts_message_and_context(caplog) -> None:
    """Legacy ERROR helper must not emit sensitive exception context."""

    with caplog.at_level(logging.ERROR, logger="error"):
        log_error(
            "InvoiceFailure",
            SENSITIVE_TEXT,
            context={
                "supplier_name": "Hidden Supplier Ltd",
                "invoice_amount": "50000 EUR",
                "operator_email": "broker@example.com",
                "line_count": 2,
                "retry_status": "queued",
            },
        )

    assert "Hidden Supplier" not in caplog.text
    assert "50000" not in caplog.text
    assert "broker@example.com" not in caplog.text
    assert f"supplier_name: {REDACTED}" in caplog.text
    assert f"invoice_amount: {REDACTED}" in caplog.text
    assert f"operator_email: {REDACTED}" in caplog.text
    assert "line_count: 2" in caplog.text
    assert "retry_status: queued" in caplog.text


def test_ui_error_logging_omits_raw_exception_message(caplog) -> None:
    """UI traceback logs retain diagnostics without leaking exception values."""

    logger = logging.getLogger("spr_048.ui_error")
    with caplog.at_level(logging.ERROR, logger="spr_048.ui_error"):
        try:
            raise ValueError(SENSITIVE_TEXT)
        except ValueError as exc:
            log_ui_error(exc, "sec123", logger_instance=logger)

    assert "sec123" in caplog.text
    assert "Traceback" in caplog.text
    assert "ValueError" in caplog.text
    assert "Acme Imports" not in caplog.text
    assert "50000" not in caplog.text
    assert "broker@example.com" not in caplog.text
