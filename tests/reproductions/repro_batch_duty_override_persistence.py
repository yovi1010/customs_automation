"""Reproduce batch reviewer duty overrides being overwritten by valuation.

Run with:
    python tests/reproductions/repro_batch_duty_override_persistence.py
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import ConfidenceLevel, Item, ValuationInput, ValuationResult


class FixedDutyOrchestrator:
    """Valuation orchestrator double returning a calculated duty amount."""

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Return a duty amount that differs from the reviewer override."""

        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method A - Transaction Value",
            duty_rate=Decimal("5"),
            duty_amount=Decimal("50"),
            confidence=ConfidenceLevel.HIGH,
        )


async def main() -> None:
    """Raise while a reviewer duty amount is lost after valuation."""

    reviewer_duty_amount = 123.45
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
        duty_amount=reviewer_duty_amount,
    )
    if hasattr(item, "duty_amount_override"):
        item.duty_amount_override = reviewer_duty_amount

    job = BatchJob(
        job_id="duty-override",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
    )

    result = await BatchValuator(FixedDutyOrchestrator()).valuate_item(item, job=job)
    if result.duty_amount != reviewer_duty_amount:
        raise SystemExit(
            "REPRODUCED: reviewer duty amount was overwritten by calculated duty "
            f"{result.duty_amount!r}"
        )

    worksheet = result.declaration_valuation_worksheet
    if worksheet is not None and getattr(worksheet.duty, "overridden", False) is not True:
        raise SystemExit("REPRODUCED: declaration valuation worksheet did not mark duty as overridden")

    print("PASS: batch reviewer duty amount override survives valuation")


if __name__ == "__main__":
    asyncio.run(main())
