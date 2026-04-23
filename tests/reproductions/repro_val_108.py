"""
VAL-108: Set confidence = LOW When Base Price Was Manually Provided

Reproduction test: verifies that the typed confidence field is set to
ConfidenceLevel.LOW when the base price was manually provided after
extraction failure. Before the fix, only a text note was appended.
"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import ConfidenceLevel, Item
from customs_assistant.valuation.models import ValuationInput


def _make_item(origin="CN", taric="1234567890"):
    item = MagicMock()
    item.taric_code = taric
    item.country_of_origin = origin
    item.description = "Test item"
    return item


def _make_val_input(base_price=Decimal("1000"), manually_provided=False):
    input_data = ValuationInput(
        base_price=base_price,
        currency="EUR",
        invoice_date="2024-01-15",
    )
    input_data.requires_human_review = manually_provided
    return input_data


@pytest.mark.asyncio
async def test_confidence_set_to_low_when_price_manually_provided():
    """
    BEFORE FIX: notes.append contained text saying 'Confidence level is LOW'
    but core_result.confidence was left at its original value (typically HIGH).

    AFTER FIX: core_result.confidence == ConfidenceLevel.LOW is set explicitly.
    """
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.incoterm_preprocessor = MagicMock()
    orch.incoterm_preprocessor.enrich = lambda x: x
    orch.duty_service = MagicMock()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=None)

    val_input = _make_val_input(base_price=Decimal("1000"), manually_provided=True)
    val_input.incoterm = "EXW"
    val_input.incoterm_named_place = "Shanghai"
    item = _make_item()

    with patch.object(orch, "_convert_to_eur", return_value=Decimal("1000")):
        result = await orch.calculate(val_input, item)

    assert result.confidence == ConfidenceLevel.LOW, (
        f"Expected confidence LOW when price manually provided, got: {result.confidence}"
    )


@pytest.mark.asyncio
async def test_confidence_not_degraded_when_price_auto_extracted():
    """
    When price was NOT manually provided, confidence should stay at HIGH
    (assuming no other degradation triggers).
    """
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.incoterm_preprocessor = MagicMock()
    orch.incoterm_preprocessor.enrich = lambda x: x
    orch.duty_service = MagicMock()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=None)

    val_input = _make_val_input(base_price=Decimal("1000"), manually_provided=False)
    val_input.incoterm = "EXW"
    val_input.incoterm_named_place = "Shanghai"
    item = _make_item()

    with patch.object(orch, "_convert_to_eur", return_value=Decimal("1000")):
        result = await orch.calculate(val_input, item)

    assert result.confidence == ConfidenceLevel.HIGH, (
        f"Expected confidence HIGH for auto-extracted price, got: {result.confidence}"
    )