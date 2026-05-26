"""Reproduce CA-P1-015: DDP reverse duty/VAT formula must be applied."""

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

from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import Item, ValuationBreakdown, ValuationResult
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


async def main() -> None:
    """Run the DDP reverse-calculation reproduction."""

    calculator = MagicMock()
    calculator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("1200.00"),
            currency="EUR",
            customs_value=Decimal("1200.00"),
            valuation_method="Method A - Transaction Value",
            breakdown=ValuationBreakdown(
                base_eur=Decimal("1200.00"),
                additions_eur=Decimal("0.00"),
                deductions_eur=Decimal("0.00"),
                total_eur=Decimal("1200.00"),
            ),
        )
    )
    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock(return_value=DutyResult(rate=12.0, warnings=[]))
    orchestrator = ValuationOrchestrator(
        calculator=calculator,
        duty_service=duty_service,
        llm_provider=object(),
    )
    valuation_input = ValuationInput(
        base_price=Decimal("1200.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 1),
        incoterm="DDP",
    )
    valuation_input.import_vat_rate = Decimal("20.00")
    valuation_input.ddp_price_includes_import_vat = True

    result = await orchestrator.calculate(
        valuation_input,
        Item(description="test goods", taric_code="1234567890", country_of_origin="CN"),
    )

    assert result.customs_value == Decimal("892.86")
    assert any("1200.00 / ((1 + 12" in note for note in result.notes)


if __name__ == "__main__":
    asyncio.run(main())
