from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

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
