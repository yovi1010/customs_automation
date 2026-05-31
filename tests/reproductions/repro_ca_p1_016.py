"""Reproduce CA-P1-016: Method D must reject an unqualified retail price."""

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
from customs_assistant.valuation.models import DeductiveValueInput, ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


async def main() -> None:
    """Run the unqualified Method D price reproduction."""

    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock()
    orchestrator = ValuationOrchestrator(
        duty_service=duty_service,
        llm_provider=object(),
    )
    result = await orchestrator.calculate_method_d(
        ValuationInput(
            base_price=Decimal("100.00"),
            currency="EUR",
            invoice_date=date(2026, 5, 1),
        ),
        DeductiveValueInput(eu_unit_selling_price=Decimal("300.00")),
        Item(description="test goods", taric_code="1234567890", country_of_origin="CN"),
    )

    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "D"
    assert "REQUIRES_MORE_INFO" in (result.fallback_reason or "")


if __name__ == "__main__":
    asyncio.run(main())
