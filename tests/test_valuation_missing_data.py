from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from customs_assistant.core.fact_builders import ValuationCanonicalFacts
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


@pytest.fixture
def mock_llm_provider():
    provider = AsyncMock()
    provider.generate_json = AsyncMock()
    return provider

@pytest.fixture
def orchestrator(mock_llm_provider):
    # We only need llm_provider for collect_missing_data
    return ValuationOrchestrator(
        llm_provider=mock_llm_provider
    )

@pytest.mark.asyncio
async def test_collect_missing_data_base_price_success(orchestrator, mock_llm_provider):
    """Test that missing base_price is collected and updated."""
    # Initial analysis with missing base_price
    initial_analysis = InvoiceAnalysis(
        missing_fields=["base_price"],
        confidence=ConfidenceLevel.LOW,
        currency="EUR",
        invoice_date="2024-01-15",
    )

    # LLM returns the missing price
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "EUR"
    }

    user_response = "The invoice value is 1000 EUR."

    result = await orchestrator.collect_missing_data(initial_analysis, user_response)

    assert isinstance(result, ValuationInput)
    assert result.base_price == Decimal("1000")
    assert result.currency == "EUR"

@pytest.mark.asyncio
async def test_collect_missing_data_validation_error(orchestrator, mock_llm_provider):
    """Test that if base_price is still missing/zero, ValueError is raised."""
    initial_analysis = InvoiceAnalysis(
        missing_fields=["base_price"],
        confidence=ConfidenceLevel.LOW,
        currency="EUR",
        invoice_date="2024-01-15",
    )

    # LLM fails to extract price
    mock_llm_provider.generate_json.return_value = {
        "base_price": None,
        "currency": "EUR"
    }

    user_response = "I don't know the price."

    with pytest.raises(ValueError, match="BLOCKED.*base price"):
        await orchestrator.collect_missing_data(initial_analysis, user_response)

@pytest.mark.asyncio
async def test_collect_missing_data_merges_additions(orchestrator, mock_llm_provider):
    """Test that additions are merged correctly."""
    initial_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        confidence=ConfidenceLevel.MEDIUM,
        detected_additions={"insurance": 50.0},
        invoice_date="2024-01-15",
    )

    # LLM extracts freight
    mock_llm_provider.generate_json.return_value = {
        "detected_additions": {
            "transport_to_border": 100.0
        }
    }

    user_response = "Freight cost was 100 EUR."

    result = await orchestrator.collect_missing_data(initial_analysis, user_response)

    assert result.base_price == Decimal("1000")
    assert result.insurance_cost == Decimal("50.0")
    assert result.freight_to_eu_border == Decimal("100.0")
    assert result.additions.insurance == Decimal("0")
    assert result.additions.transport_to_border == Decimal("0")


@pytest.mark.asyncio
async def test_collect_missing_data_labelled_freight_does_not_overwrite_base_price(orchestrator, mock_llm_provider):
    """Labelled freight extraction must not overwrite invoice value."""

    initial_analysis = InvoiceAnalysis(
        base_price=18000.0,
        currency="EUR",
        confidence=ConfidenceLevel.MEDIUM,
        invoice_date="2026-05-26",
        incoterm="FCA",
    )
    mock_llm_provider.generate_json.return_value = {
        "base_price": 400.0,
        "currency": "EUR",
        "detected_additions": {
            "transport_to_border": 400.0,
        },
    }

    result = await orchestrator.collect_missing_data(
        initial_analysis,
        "Транспорт до границата на ЕС 400 EUR.",
        language="bg",
    )

    assert result.base_price == Decimal("18000.0")
    assert result.freight_to_eu_border == Decimal("400.0")

@pytest.mark.asyncio
async def test_collect_missing_data_overwrites_fields(orchestrator, mock_llm_provider):
    """Test that fields in updates overwrite initial analysis."""
    initial_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="USD",
        confidence=ConfidenceLevel.MEDIUM,
        invoice_date="2024-01-15",
    )

    # User corrects currency
    mock_llm_provider.generate_json.return_value = {
        "currency": "EUR"
    }

    user_response = "Actually it is in EUR."

    result = await orchestrator.collect_missing_data(initial_analysis, user_response)

    assert result.currency == "EUR"
    assert result.base_price == Decimal("1000")


@pytest.mark.asyncio
async def test_collect_missing_data_extracts_incoterm_named_place(orchestrator, mock_llm_provider):
    """User-supplied Incoterm place should populate canonical valuation input."""

    initial_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        confidence=ConfidenceLevel.MEDIUM,
        invoice_date="2024-01-15",
        incoterm="CIF",
        missing_fields=["incoterm_named_place"],
    )
    mock_llm_provider.generate_json.return_value = {
        "incoterm_named_place": "Burgas",
    }

    result = await orchestrator.collect_missing_data(initial_analysis, "Burgas")

    assert result.incoterm == "CIF"
    assert result.incoterm_named_place == "Burgas"


def test_direct_addition_costs_satisfy_strict_cost_check() -> None:
    """Explicit direct freight and insurance additions should not remain blockers."""

    analysis = InvoiceAnalysis(
        base_price=10000.0,
        invoice_total_payable=10623.0,
        invoice_total_includes_tax=False,
        currency="EUR",
        invoice_date="2026-06-14",
        incoterm="CIF",
        incoterm_named_place="Singapore",
        detected_additions={"transport_to_border": 500.0, "insurance": 123.0},
        confidence=ConfidenceLevel.MEDIUM,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert ValuationOrchestrator._missing_explicit_costs(val_input) == []


def test_direct_zero_insurance_satisfies_strict_cost_check() -> None:
    """An explicitly supplied zero insurance cost should not be treated as missing."""

    analysis = InvoiceAnalysis(
        base_price=10000.0,
        invoice_total_payable=10500.0,
        invoice_total_includes_tax=False,
        currency="EUR",
        invoice_date="2026-06-14",
        incoterm="CFR",
        detected_additions={"transport_to_border": 500.0, "insurance": 0.0},
        confidence=ConfidenceLevel.MEDIUM,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert ValuationOrchestrator._missing_explicit_costs(val_input) == []


@pytest.mark.asyncio
async def test_analyze_invoice_prefers_vat_exclusive_value(orchestrator, mock_llm_provider):
    """VAT-inclusive payable totals must not become the customs base."""

    mock_llm_provider.generate_json.return_value = {
        "base_price": 3312.0,
        "net_goods_value": 2760.0,
        "tax_vat_amount": 552.0,
        "invoice_total_payable": 3312.0,
        "invoice_total_includes_tax": True,
        "currency": "BGN",
        "invoice_date": "2017-02-26",
        "missing_fields": [],
    }

    analysis = await orchestrator.analyze_invoice("Сума за плащане 3312.00, ДДС 552.00")

    assert analysis.base_price == 2760.0
    assert analysis.net_goods_value == 2760.0
    assert analysis.tax_vat_amount == 552.0
    assert analysis.invoice_total_payable == 3312.0
    assert analysis.invoice_total_includes_tax is True


@pytest.mark.asyncio
async def test_analyze_invoice_blocks_tax_inclusive_total_without_net(orchestrator, mock_llm_provider):
    """Total-only VAT-inclusive extraction should require net value review."""

    mock_llm_provider.generate_json.return_value = {
        "base_price": 3312.0,
        "invoice_total_payable": 3312.0,
        "invoice_total_includes_tax": True,
        "currency": "BGN",
        "invoice_date": "2017-02-26",
        "missing_fields": [],
    }

    analysis = await orchestrator.analyze_invoice("Сума за плащане 3312.00 с ДДС")

    assert analysis.base_price is None
    assert "VAT-exclusive invoice value" in analysis.missing_fields
