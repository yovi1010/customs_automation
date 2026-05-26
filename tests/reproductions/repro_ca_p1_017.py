"""Reproduce CA-P1-017: shipment-level component allocations must reconcile."""

# ruff: noqa: E402

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.models import ValuationResult
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)
from customs_assistant.valuation.models import Additions


class RecordingProvider:
    """Minimal valuation provider that records line inputs."""

    async def calculate(self, input_data, item_info):
        """Return a deterministic result for the supplied line input."""

        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price + input_data.additions.transport_to_border,
            valuation_method="Method A - Transaction Value",
            notes=list(input_data.warnings),
        )


async def main() -> None:
    """Run the apportionment reconciliation reproduction."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="repro-ca-p1-017",
                invoice_date=date(2026, 5, 1),
                additions=Additions(transport_to_border=Decimal("100.00")),
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id=f"line-{index}",
                    description="test goods",
                    invoice_value=Decimal("1.00"),
                )
                for index in range(3)
            ],
        ),
        orchestrator=RecordingProvider(),
    )

    allocated = sum(line.valuation_input.additions.transport_to_border for line in worksheet.lines)
    assert allocated == Decimal("100.00")


if __name__ == "__main__":
    asyncio.run(main())
