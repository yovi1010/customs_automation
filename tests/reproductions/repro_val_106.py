"""
VAL-106: Block Calculations on Zero/Missing Base Price

Reproduction test: verifies that the system blocks valuation when
base_price is None, 0, or negative, instead of silently producing
a €0 customs declaration.
"""
import asyncio
import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import InvoiceAnalysis, ConfidenceLevel


def _make_item(origin="CN", taric="1234567890"):
    item = MagicMock()
    item.taric_code = taric
    item.country_of_origin = origin
    item.description = "Test item"
    return item


@pytest.mark.asyncio
async def test_create_valuation_input_raises_on_none_base_price():
    """_create_valuation_input must raise ValueError when base_price is None."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    analysis = InvoiceAnalysis(
        base_price=None,
        currency="EUR",
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )
    with pytest.raises(ValueError, match="BLOCKED.*base price"):
        orch._create_valuation_input(analysis)


@pytest.mark.asyncio
async def test_create_valuation_input_raises_on_zero_base_price():
    """_create_valuation_input must raise ValueError when base_price is 0."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    analysis = InvoiceAnalysis(
        base_price=0,
        currency="EUR",
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )
    with pytest.raises(ValueError, match="BLOCKED.*base price"):
        orch._create_valuation_input(analysis)


@pytest.mark.asyncio
async def test_create_valuation_input_raises_on_negative_base_price():
    """_create_valuation_input must raise ValueError when base_price is negative."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    analysis = InvoiceAnalysis(
        base_price=-100,
        currency="EUR",
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )
    with pytest.raises(ValueError, match="BLOCKED.*base price"):
        orch._create_valuation_input(analysis)


@pytest.mark.asyncio
async def test_calculate_returns_failed_on_zero_base_price():
    """calculate() must return a Failed result when base_price is 0."""
    from customs_assistant.valuation.models import ValuationInput

    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = AsyncMock()

    val_input = ValuationInput(
        base_price=Decimal("0"),
        currency="EUR",
        invoice_date=__import__("datetime").date.today(),
    )
    item = _make_item()

    result = await orch.calculate(val_input, item)

    assert result.valuation_method == "Failed", f"Expected Failed, got {result.valuation_method}"
    assert any("BLOCKED" in n for n in result.notes), f"Missing BLOCKED note: {result.notes}"


@pytest.mark.asyncio
async def test_calculate_with_invoice_analysis_blocks_zero_price():
    """calculate() must return a Failed result when InvoiceAnalysis has base_price=0."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = AsyncMock()

    analysis = InvoiceAnalysis(
        base_price=0,
        currency="EUR",
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )
    item = _make_item()

    result = await orch.calculate(analysis, item)

    assert result.valuation_method == "Failed"
    assert any("BLOCKED" in n for n in result.notes)


@pytest.mark.asyncio
async def test_batch_valuate_item_blocks_zero_invoice_value():
    """BatchValuator.valuate_item must mark item as ERROR when invoice_value is 0."""
    from customs_assistant.batch.valuation import BatchValuator
    from customs_assistant.batch.models import ProcessedLineItem, ItemStatus

    valuator = BatchValuator.__new__(BatchValuator)
    item = ProcessedLineItem(
        line_number=1,
        description="Test",
        taric_code="1234567890",
        origin_country="CN",
        invoice_value=0,
        currency="EUR",
    )

    result = await valuator.valuate_item(item)

    assert result.status == ItemStatus.ERROR
    assert result.error_message and "BLOCKED" in result.error_message


if __name__ == "__main__":
    asyncio.run(test_create_valuation_input_raises_on_none_base_price())
    asyncio.run(test_create_valuation_input_raises_on_zero_base_price())
    asyncio.run(test_create_valuation_input_raises_on_negative_base_price())
    asyncio.run(test_calculate_returns_failed_on_zero_base_price())
    asyncio.run(test_calculate_with_invoice_analysis_blocks_zero_price())
    asyncio.run(test_batch_valuate_item_blocks_zero_invoice_value())
    print("ALL VAL-106 REPRO TESTS PASSED")