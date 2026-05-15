"""
VAL-105: Block Zero-Duty on All TARIC Lookup Failures

Reproduction test: verifies that _enrich_with_duty does NOT default to 0.0
when TARIC lookup returns None or raises an exception.
"""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.models import ValuationResult
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def _make_result() -> ValuationResult:
    return ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Transaction Value (Article 70)",
    )


def _make_item(origin="CN"):
    item = MagicMock()
    item.taric_code = "1234567890"
    item.country_of_origin = origin
    item.description = "Test item"
    return item


@pytest.mark.asyncio
async def test_taric_returns_none_blocks_duty():
    """When TARIC returns None, duty must be blocked — not 0%."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = AsyncMock()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=None)

    result = _make_result()
    item = _make_item()

    out = await orch._enrich_with_duty(result, item)

    assert out.duty_rate is None, f"Expected None, got {out.duty_rate}"
    assert out.duty_amount is None, f"Expected None, got {out.duty_amount}"
    assert out.total_landed_cost is None, f"Expected None, got {out.total_landed_cost}"
    assert any("BLOCKED" in n for n in out.notes), f"Missing BLOCKED note: {out.notes}"


@pytest.mark.asyncio
async def test_taric_exception_blocks_duty():
    """When TARIC raises an exception, duty must be blocked — not 0%."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = AsyncMock()
    orch.duty_service.get_duty_rate = AsyncMock(side_effect=ConnectionError("TARIC down"))

    result = _make_result()
    item = _make_item()

    out = await orch._enrich_with_duty(result, item)

    assert out.duty_rate is None, f"Expected None, got {out.duty_rate}"
    assert out.duty_amount is None, f"Expected None, got {out.duty_amount}"
    assert out.total_landed_cost is None, f"Expected None, got {out.total_landed_cost}"
    assert any("BLOCKED" in n for n in out.notes), f"Missing BLOCKED note: {out.notes}"


@pytest.mark.asyncio
async def test_taric_returns_valid_rate_still_works():
    """When TARIC returns a valid rate, duty calculation should still work."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    orch.duty_service = AsyncMock()
    orch.duty_service.get_duty_rate = AsyncMock(return_value=5.5)

    result = _make_result()
    item = _make_item()

    out = await orch._enrich_with_duty(result, item)

    assert out.duty_rate == Decimal("5.5")
    assert out.duty_amount == Decimal("55.0")
    assert out.total_landed_cost == Decimal("1055.0")


if __name__ == "__main__":
    asyncio.run(test_taric_returns_none_blocks_duty())
    asyncio.run(test_taric_exception_blocks_duty())
    asyncio.run(test_taric_returns_valid_rate_still_works())
    print("ALL VAL-105 REPRO TESTS PASSED")
