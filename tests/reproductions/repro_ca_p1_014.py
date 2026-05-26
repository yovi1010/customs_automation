"""Reproduce CA-P1-014: Method B/C must not query Unknown origin."""

# ruff: noqa: E402

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.models import Item
from customs_assistant.valuation.models import MethodNotApplicable, ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


async def main() -> None:
    """Run the missing-origin Method B/C reproduction."""

    calculator = MagicMock()
    calculator.calculate = AsyncMock(return_value=MethodNotApplicable(reason="blocked"))
    historical_repo = MagicMock()
    historical_repo.find_identical = AsyncMock(return_value=None)
    historical_repo.find_similar = AsyncMock(return_value=None)
    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock()
    orchestrator = ValuationOrchestrator(
        calculator=calculator,
        historical_repo=historical_repo,
        duty_service=duty_service,
        llm_provider=object(),
    )
    result = await orchestrator.calculate(
        ValuationInput(
            base_price=Decimal("100.00"),
            currency="EUR",
            invoice_date=date(2026, 5, 1),
        ),
        Item(description="test goods", taric_code="1234567890"),
    )

    assert not historical_repo.find_identical.called
    assert not historical_repo.find_similar.called
    assert any("country_of_origin" in note for note in result.notes)


if __name__ == "__main__":
    asyncio.run(main())
