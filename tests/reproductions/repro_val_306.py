"""
VAL-306: Warn on Missing/Invalid Invoice Date

Reproduction test: verifies that when invoice_date is None or unparseable,
the orchestrator blocks calculation instead of silently defaulting to
date.today(), and that missing_fields / confidence are set correctly.
"""
import asyncio
import pytest
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import (
    InvoiceAnalysis,
    ConfidenceLevel,
    Item,
)
from customs_assistant.valuation.models import ValuationInput


def _make_orchestrator():
    mock_llm = AsyncMock()
    mock_calc = MagicMock()
    mock_calc.calculate = AsyncMock()
    mock_repo = MagicMock()
    mock_repo.find_identical = AsyncMock()
    mock_repo.find_similar = AsyncMock()
    mock_repo.add_record = AsyncMock()
    mock_duty = MagicMock()
    return ValuationOrchestrator(
        calculator=mock_calc,
        historical_repo=mock_repo,
        duty_service=mock_duty,
        llm_provider=mock_llm,
    )


# ---- analyze_invoice tests ----

@pytest.mark.asyncio
async def test_analyze_invoice_null_date_adds_to_missing_fields():
    orch = _make_orchestrator()
    orch.llm_provider.generate_json = AsyncMock(return_value={
        "base_price": 1000.0,
        "currency": "USD",
        "invoice_date": None,
        "missing_fields": [],
    })
    analysis = await orch.analyze_invoice("some invoice text")
    assert "Invoice Date" in analysis.missing_fields
    assert analysis.invoice_date is None
    assert analysis.confidence == ConfidenceLevel.MEDIUM


@pytest.mark.asyncio
async def test_analyze_invoice_unparseable_date_adds_to_missing_fields():
    orch = _make_orchestrator()
    orch.llm_provider.generate_json = AsyncMock(return_value={
        "base_price": 1000.0,
        "currency": "USD",
        "invoice_date": "not-a-date",
        "missing_fields": [],
    })
    analysis = await orch.analyze_invoice("some invoice text")
    assert "Invoice Date" in analysis.missing_fields
    assert analysis.invoice_date is None


@pytest.mark.asyncio
async def test_analyze_invoice_valid_date_not_in_missing_fields():
    orch = _make_orchestrator()
    orch.llm_provider.generate_json = AsyncMock(return_value={
        "base_price": 1000.0,
        "currency": "USD",
        "invoice_date": "2023-10-27",
        "missing_fields": [],
    })
    analysis = await orch.analyze_invoice("some invoice text")
    assert "Invoice Date" not in analysis.missing_fields
    assert analysis.invoice_date == "2023-10-27"
    assert analysis.confidence == ConfidenceLevel.HIGH


# ---- _create_valuation_input tests ----

def test_create_valuation_input_raises_on_null_invoice_date():
    orch = _make_orchestrator()
    analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="USD",
        invoice_date=None,
        missing_fields=["Invoice Date"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    with pytest.raises(ValueError, match="BLOCKED.*Invoice date"):
        orch._create_valuation_input(analysis)


def test_create_valuation_input_raises_on_unparseable_invoice_date():
    orch = _make_orchestrator()
    analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="USD",
        invoice_date="garbage",
        missing_fields=["Invoice Date"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    with pytest.raises(ValueError, match="BLOCKED.*Invoice date"):
        orch._create_valuation_input(analysis)


def test_create_valuation_input_succeeds_with_valid_date():
    orch = _make_orchestrator()
    analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="USD",
        invoice_date="2023-10-27",
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )
    val_input = orch._create_valuation_input(analysis)
    assert val_input.invoice_date == date(2023, 10, 27)


# ---- _try_parse_date tests ----

def test_try_parse_date_iso_format():
    assert ValuationOrchestrator._try_parse_date("2023-10-27") == date(2023, 10, 27)


def test_try_parse_date_eu_format():
    assert ValuationOrchestrator._try_parse_date("27-10-2023") == date(2023, 10, 27)


def test_try_parse_date_slash_format():
    assert ValuationOrchestrator._try_parse_date("27/10/2023") == date(2023, 10, 27)


def test_try_parse_date_invalid_returns_none():
    assert ValuationOrchestrator._try_parse_date("not-a-date") is None


def test_try_parse_date_empty_returns_none():
    assert ValuationOrchestrator._try_parse_date("") is None


# ---- calculate() integration: blocks on missing date via InvoiceAnalysis ----

@pytest.mark.asyncio
async def test_calculate_blocks_on_missing_invoice_date():
    orch = _make_orchestrator()
    analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="USD",
        invoice_date=None,
        missing_fields=["Invoice Date"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    item = MagicMock()
    result = await orch.calculate(analysis, item)
    assert result.valuation_method == "Failed"
    assert any("Invoice date" in n for n in result.notes)


# ---- standalone runner ----
if __name__ == "__main__":
    asyncio.run(test_analyze_invoice_null_date_adds_to_missing_fields())
    asyncio.run(test_analyze_invoice_unparseable_date_adds_to_missing_fields())
    asyncio.run(test_analyze_invoice_valid_date_not_in_missing_fields())
    test_create_valuation_input_raises_on_null_invoice_date()
    test_create_valuation_input_raises_on_unparseable_invoice_date()
    test_create_valuation_input_succeeds_with_valid_date()
    test_try_parse_date_iso_format()
    test_try_parse_date_eu_format()
    test_try_parse_date_slash_format()
    test_try_parse_date_invalid_returns_none()
    test_try_parse_date_empty_returns_none()
    asyncio.run(test_calculate_blocks_on_missing_invoice_date())
    print("\nALL VAL-306 REPRO TESTS PASSED")
