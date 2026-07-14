import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.currency_service import CurrencyService, CustomsExchangeRateQuote
from customs_assistant.valuation.models import (
    Additions,
    Deductions,
    MethodNotApplicable,
    ValuationInput,
    ValuationResult,
)


@pytest.fixture
def mock_currency_service():
    service = MagicMock(spec=CurrencyService)
    # Mock to_eur to return amount * 1.0 for EUR, and amount / 1.1 for USD
    async def to_eur_side_effect(amount, currency, date):
        if currency == "EUR":
            return amount
        if currency == "USD":
            return amount / Decimal("1.1")
        return amount # Default fallback for simplicity

    service.to_eur = AsyncMock(side_effect=to_eur_side_effect)

    # Mock get_rate
    async def get_rate_side_effect(currency, date):
        if currency == "USD":
            return Decimal("1.1")
        return Decimal("1.0")
    service.get_rate = AsyncMock(side_effect=get_rate_side_effect)

    return service

@pytest.mark.asyncio
async def test_calculate_simple_eur(mock_currency_service):
    calculator = ValuationCalculator(currency_service=mock_currency_service)

    input_data = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=datetime.date(2023, 1, 1),
    )

    result = await calculator.calculate(input_data)

    assert isinstance(result, ValuationResult)
    assert result.customs_value == Decimal("1000.00")
    assert result.valuation_method == "Method A - Transaction Value"

@pytest.mark.asyncio
async def test_calculate_usd_with_adjustments(mock_currency_service):
    calculator = ValuationCalculator(currency_service=mock_currency_service)

    # 1.1 USD = 1 EUR.
    # Base: 1100 USD -> 1000 EUR
    # Addition: 110 USD -> 100 EUR
    # Deduction: 55 USD -> 50 EUR

    # Additions
    additions = Additions(transport_to_border=Decimal("110.00"))
    # Deductions
    deductions = Deductions(transport_internal_eu=Decimal("55.00"))

    input_data = ValuationInput(
        base_price=Decimal("1100.00"),
        currency="USD",
        invoice_date=datetime.date(2023, 1, 1),
        additions=additions,
        deductions=deductions
    )

    result = await calculator.calculate(input_data)

    assert isinstance(result, ValuationResult)
    # Base 1000 + Add 100 - Ded 50 = 1050
    assert result.breakdown.base_eur == Decimal("1000.00")
    assert result.breakdown.additions_eur == Decimal("100.00")
    assert result.breakdown.deductions_eur == Decimal("50.00")
    assert result.customs_value == Decimal("1050.00")
    assert result.exchange_rate_used == Decimal("1.1")


@pytest.mark.asyncio
async def test_batch_filing_uses_strict_typed_quote_without_intermediate_rounding(
    mock_currency_service,
):
    customs_date = datetime.date(2020, 10, 2)
    mock_currency_service.get_customs_exchange_rate_quote = AsyncMock(
        return_value=CustomsExchangeRateQuote(
            transaction_currency="USD",
            declaration_currency="EUR",
            requested_customs_date=customs_date,
            customs_reference_date=datetime.date(2020, 9, 23),
            observed_source_date=datetime.date(2020, 9, 23),
            rate=Decimal("0.598"),
            source="approved test quote",
            status="available",
        )
    )
    calculator = ValuationCalculator(currency_service=mock_currency_service)

    result = await calculator.calculate(
        ValuationInput(
            base_price=Decimal("41859"),
            currency="USD",
            invoice_date=customs_date,
            valuation_execution_mode="batch_filing",
        )
    )

    assert result.customs_value == Decimal("25031.682")
    assert result.exchange_rate_used == Decimal("0.598")
    mock_currency_service.to_eur.assert_not_awaited()

@pytest.mark.asyncio
async def test_related_party_rejection(mock_currency_service):
    calculator = ValuationCalculator(currency_service=mock_currency_service)

    input_data = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=datetime.date(2023, 1, 1),
        buyer_seller_related=True,
        relationship_justified=False
    )

    result = await calculator.calculate(input_data)
    assert isinstance(result, MethodNotApplicable)
    assert "related" in result.reason

@pytest.mark.asyncio
async def test_validation_deductions_exceed_total(mock_currency_service):
    calculator = ValuationCalculator(currency_service=mock_currency_service)

    # 100 base + 0 add < 200 ded
    deductions = Deductions(transport_internal_eu=Decimal("200.00"))

    input_data = ValuationInput(
        base_price=Decimal("100.00"),
        currency="EUR",
        invoice_date=datetime.date(2023, 1, 1),
        deductions=deductions
    )

    # Should raise ValueError because deductions > base
    with pytest.raises(ValueError, match="Total deductions exceed"):
        await calculator.calculate(input_data)

def test_validation_negative_base():
    with pytest.raises(Exception): # Pydantic ValidationError
        ValuationInput(
            base_price=Decimal("-100.00"),
            currency="EUR",
            invoice_date=datetime.date(2023, 1, 1),
        )

@pytest.mark.asyncio
async def test_missing_service():
    # Pass None to force the exception check if needed,
    # but the current implementation of __init__ does self.currency_service = currency_service or CurrencyService()
    # So to actually trigger the ValueError in _calculate_method_a, we'd need to bypass __init__ or change it.
    # Given the implementation, calculate() will only throw if self.currency_service is None.
    calculator = ValuationCalculator(currency_service=None)
    # We need to manually set it to None because __init__ defaults it.
    calculator.currency_service = None
    input_data = ValuationInput(
        base_price=Decimal("100.00"),
        currency="EUR",
        invoice_date=datetime.date(2023, 1, 1),
    )
    with pytest.raises(ValueError, match="CurrencyService is required"):
        await calculator.calculate(input_data)
