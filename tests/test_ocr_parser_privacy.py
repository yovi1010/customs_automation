"""OCR parser robustness and privacy documentation tests."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from customs_assistant.batch.ocr import DocumentExtractor, OcrResult


def test_ocr_parser_accepts_direct_json() -> None:
    """Direct JSON responses parse without fallback."""

    payload = json.dumps(
        {
            "invoice_date": "2026-05-26",
            "items": [{"description": "Widget", "value": 100, "currency": "EUR"}],
        }
    )

    data = DocumentExtractor()._parse_llm_json_response(payload)

    assert data["invoice_date"] == "2026-05-26"
    assert data["items"][0]["description"] == "Widget"


def test_ocr_parser_extracts_json_inside_prose() -> None:
    """Balanced object extraction handles prose-wrapped JSON."""

    payload = "Result follows:\n" + json.dumps(
        {
            "invoice_date": "2026-05-26",
            "items": [{"description": "Widget", "value": 100, "currency": "EUR"}],
        }
    )

    data = DocumentExtractor()._parse_llm_json_response(payload)

    assert data["items"][0]["currency"] == "EUR"


def test_ocr_parser_multiple_json_objects_selects_extraction_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Multiple JSON objects do not get greedily combined into invalid JSON."""

    payload = (
        "First "
        + json.dumps(
            {
                "invoice_date": "2026-05-26",
                "items": [{"description": "Widget", "value": 100, "currency": "EUR"}],
            }
        )
        + " diagnostics "
        + json.dumps({"provider": "diagnostic"})
    )

    with caplog.at_level(logging.WARNING):
        data = DocumentExtractor()._parse_llm_json_response(payload)

    assert data["items"][0]["description"] == "Widget"
    assert "response contained 2 JSON objects" in caplog.text


def test_ocr_parser_logs_strict_false_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Control-character JSON fallback is logged explicitly."""

    payload = '{"invoice_date":"2026-05-26","items":[{"description":"Widget \x01","value":100,"currency":"EUR"}]}'

    with caplog.at_level(logging.WARNING):
        data = DocumentExtractor()._parse_llm_json_response(payload)

    assert data["items"][0]["description"].startswith("Widget")
    assert "strict=False fallback" in caplog.text


def test_ocr_parser_rejects_malformed_json() -> None:
    """Malformed non-JSON responses raise a clear parsing error."""

    with pytest.raises(ValueError, match="Could not parse LLM response"):
        DocumentExtractor()._parse_llm_json_response("not json { broken")


def test_ocr_parser_error_does_not_echo_response_text() -> None:
    """Malformed response errors avoid leaking OCR or PII snippets."""

    sensitive = "not json company@example.com EORI BG123456"

    with pytest.raises(ValueError) as exc_info:
        DocumentExtractor()._parse_llm_json_response(sensitive)

    message = str(exc_info.value)
    assert "response_length=" in message
    assert "company@example.com" not in message
    assert "BG123456" not in message


def test_pypdf_failure_returns_structured_ocr_result() -> None:
    """pypdf failures use a structured OcrResult instead of bare empty text."""

    with patch("customs_assistant.batch.ocr.HAS_PYPDF", False):
        result = DocumentExtractor()._extract_pdf_text_result(b"not a pdf")

    assert isinstance(result, OcrResult)
    assert result.success is False
    assert result.source == "pypdf"
    assert result.error == "pypdf_not_installed"


@pytest.mark.asyncio
async def test_mistral_unavailable_returns_structured_ocr_result() -> None:
    """Mistral unavailable mode is represented as OcrResult error data."""

    with patch("customs_assistant.batch.ocr.HAS_MISTRAL", False):
        result = await DocumentExtractor()._extract_with_mistral_ocr_result(b"pdf")

    assert result.success is False
    assert result.source == "mistral_ocr"
    assert result.error == "mistral_unavailable"


def test_privacy_document_mentions_llm_data_flow_and_retention() -> None:
    """Privacy docs cover LLM data flow and provider retention controls."""

    doc_path = Path("docs/security/ocr_llm_privacy.md")
    text = doc_path.read_text(encoding="utf-8")

    assert "LLM provider" in text
    assert "Mistral OCR" in text
    assert "retention" in text.lower()
    assert "EORI" in text
    assert "redact" in text.lower()
