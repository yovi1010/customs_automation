"""Tests for trade document invoice-date parsing and downstream use."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import ValuationResult


@pytest.mark.parametrize(
    "raw_date",
    [
        "2026-05-26",
        "26-05-2026",
        "26.05.2026",
        "26/05/2026",
        "May 26, 2026",
        "26 May 2026",
        "26 май 2026",
    ],
)
def test_trade_document_date_parser_supports_common_formats(raw_date: str) -> None:
    """Common EU, ISO, English, and Bulgarian dates parse reliably."""

    result = parse_trade_document_date(f"Invoice Date: {raw_date}")

    assert result.status == TradeDocumentDateStatus.PARSED
    assert result.parsed_date == date(2026, 5, 26)
    assert result.raw_text == raw_date
    assert result.is_reliable is True


def test_trade_document_date_parser_supports_compact_month_day_punctuation() -> None:
    """OCR month-name dates may omit spaces around punctuation."""

    result = parse_trade_document_date("DATE: AUG.10,2020")

    assert result.status == TradeDocumentDateStatus.PARSED
    assert result.parsed_date == date(2020, 8, 10)
    assert result.raw_text == "AUG.10,2020"


def test_trade_document_date_parser_returns_structured_missing_result() -> None:
    """Missing dates are explicit review items and never become today's date."""

    result = parse_trade_document_date("Commercial Invoice without a date")

    assert result.status == TradeDocumentDateStatus.MISSING
    assert result.parsed_date is None
    assert result.requires_confirmation is True
    assert "Invoice date is missing" in result.missing_information[0]


def test_trade_document_date_parser_returns_structured_invalid_result() -> None:
    """Invalid dates are explicit review items and never become today's date."""

    result = parse_trade_document_date("Invoice Date: 31/02/2026")

    assert result.status == TradeDocumentDateStatus.INVALID
    assert result.parsed_date is None
    assert result.requires_confirmation is True
    assert "31/02/2026" in result.missing_information[0]


def test_trade_document_date_parser_flags_ambiguous_slash_date() -> None:
    """Ambiguous slash dates parse day-first but require reviewer confirmation."""

    result = parse_trade_document_date("Invoice Date: 03/04/2026")

    assert result.status == TradeDocumentDateStatus.AMBIGUOUS
    assert result.parsed_date == date(2026, 4, 3)
    assert result.requires_confirmation is True
    assert result.is_reliable is False
    assert "2026-04-03" in (result.ambiguity_reason or "")
    assert "2026-03-04" in (result.ambiguity_reason or "")


@pytest.mark.asyncio
async def test_ocr_missing_invoice_date_does_not_fall_back_to_today() -> None:
    """OCR extraction returns a review item instead of substituting runtime date."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "",
                "items": [{"description": "Widgets", "value": 100, "currency": "EUR"}],
            }
        )
    )
    invoice = UploadedInvoice(
        filename="invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context="Commercial Invoice\nProduct Widgets",
        ocr_verified=True,
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider), patch(
        "customs_assistant.batch.ocr.get_valuation_config"
    ):
        items, invoice_date = await DocumentExtractor().extract_items(invoice)

    assert invoice_date is None
    assert items[0]["invoice_date_parse_status"] == "missing"
    assert items[0]["invoice_date_requires_confirmation"] is True
    assert "Invoice date is missing" in " ".join(items[0]["missing_information"])


@pytest.mark.asyncio
async def test_ocr_uses_parsed_invoice_date_for_extraction_result() -> None:
    """OCR extraction accepts ISO dates without hardcoded DD-MM-YYYY parsing."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "2026-05-26",
                "items": [{"description": "Widgets", "value": 100, "currency": "EUR"}],
            }
        )
    )
    invoice = UploadedInvoice(
        filename="invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context="Commercial Invoice\nInvoice Date: 2026-05-26",
        ocr_verified=True,
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider), patch(
        "customs_assistant.batch.ocr.get_valuation_config"
    ):
        items, invoice_date = await DocumentExtractor().extract_items(invoice)

    assert invoice_date == date(2026, 5, 26)
    assert items[0]["invoice_date_raw"] == "2026-05-26"
    assert items[0]["invoice_date_parsed"] == "2026-05-26"


@pytest.mark.asyncio
async def test_batch_valuation_uses_job_invoice_date_for_exchange_rate() -> None:
    """Batch valuation passes the parsed invoice date into valuation input."""

    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("100"),
            currency="USD",
            customs_value=Decimal("90"),
            valuation_method="Method A",
            duty_rate=Decimal("5"),
            duty_amount=Decimal("4.50"),
        )
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Widgets",
        invoice_value=100,
        currency="USD",
        taric_code="8471300000",
        origin_country="US",
    )
    job = BatchJob(
        job_id="date-job",
        trade_direction="import",
        invoice_date=date(2026, 5, 26),
    )

    await BatchValuator(orchestrator).valuate_item(item, job=job)

    val_input = orchestrator.calculate.call_args.args[0]
    assert val_input.invoice_date == date(2026, 5, 26)


@pytest.mark.asyncio
async def test_batch_valuation_blocks_when_invoice_date_missing() -> None:
    """Batch valuation does not use runtime date when invoice date is missing."""

    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock()
    item = ProcessedLineItem(
        line_number=1,
        description="Widgets",
        invoice_value=100,
        currency="USD",
        taric_code="8471300000",
        origin_country="US",
    )
    job = BatchJob(job_id="date-job", trade_direction="import", invoice_date=None)

    result = await BatchValuator(orchestrator).valuate_item(item, job=job)

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert "invoice_date" in result.missing_information
    orchestrator.calculate.assert_not_called()
