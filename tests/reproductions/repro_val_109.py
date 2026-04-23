"""
VAL-109: Correct total_landed_cost Semantics for Specific/Compound Duties

Reproduction test: verifies that when the duty service returns -1.0
(indicating a specific or compound duty that cannot be auto-calculated),
total_landed_cost and duty_amount are set to None (unknown), not to
customs_value or Decimal("0"), which would misleadingly imply zero duty.
"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import ValuationResult, Item


def _make_orchestrator():
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = MagicMock()
    return orch


def _make_result(customs_value=Decimal("5000")):
    return ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=customs_value,
        valuation_method="Method A - Transaction Value",
        notes=[],
    )


def _make_item():
    item = MagicMock()
    item.taric_code = "0201100020"
    item.country_of_origin = "US"
    return item


@pytest.mark.asyncio
async def test_specific_duty_sets_total_landed_cost_none():
    """
    BEFORE FIX: total_landed_cost was set to result.customs_value (implying
    zero duty), and duty_amount was set to Decimal("0").

    AFTER FIX: both total_landed_cost and duty_amount are None to signal
    'unknown / manual calculation required'.
    """
    orch = _make_orchestrator()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=-1.0)

    result = _make_result(customs_value=Decimal("5000"))
    item = _make_item()

    enriched = await orch._enrich_with_duty(result, item)

    assert enriched.total_landed_cost is None, (
        f"Expected total_landed_cost=None for specific duty, got: {enriched.total_landed_cost}"
    )
    assert enriched.duty_amount is None, (
        f"Expected duty_amount=None for specific duty, got: {enriched.duty_amount}"
    )
    assert enriched.duty_rate == Decimal("-1"), (
        f"Expected duty_rate sentinel -1, got: {enriched.duty_rate}"
    )
    assert any("specific" in note.lower() for note in enriched.notes), (
        f"Expected warning note about specific duty, got: {enriched.notes}"
    )


@pytest.mark.asyncio
async def test_normal_ad_valorem_duty_keeps_calculated_total():
    """
    A normal ad-valorem duty (5%) should still produce a valid total_landed_cost.
    """
    orch = _make_orchestrator()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=5.0)

    result = _make_result(customs_value=Decimal("5000"))
    item = _make_item()

    enriched = await orch._enrich_with_duty(result, item)

    assert enriched.total_landed_cost == Decimal("5250"), (
        f"Expected €5250 (5000 + 250 duty), got: {enriched.total_landed_cost}"
    )
    assert enriched.duty_amount == Decimal("250"), (
        f"Expected €250 duty, got: {enriched.duty_amount}"
    )