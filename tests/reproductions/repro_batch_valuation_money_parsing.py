"""Reproduce currency-blind batch freight and insurance parsing.

Run with:
    python tests/reproductions/repro_batch_valuation_money_parsing.py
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

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import ConfidenceLevel, Item, ValuationInput, ValuationResult


class RecordingValuationService:
    """Valuation service double that records canonical valuation inputs."""

    def __init__(self) -> None:
        self.last_input: ValuationInput | None = None
        self.last_strict_missing_data: bool | None = None

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Record the batch input and return a successful valuation."""

        self.last_input = input_data
        self.last_strict_missing_data = strict_missing_data
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            duty_rate=Decimal("5"),
            duty_amount=Decimal("50"),
            confidence=ConfidenceLevel.HIGH,
        )

    def apply_transport_data(self, input_data: ValuationInput, transport_data):
        """Keep compatibility with BatchValuator's optional merge hook."""

        return input_data


async def main() -> None:
    """Raise while European decimals or strict mode are wrong."""

    recorder = RecordingValuationService()
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
    )
    job = BatchJob(
        job_id="money-parse",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=SupportingDocContext(
            incoterm_mentioned="FOB",
            freight_to_eu_border="EUR 1.234,56",
            insurance_cost="EUR 100,50",
        ),
    )

    await BatchValuator(recorder).valuate_item(item, job=job)
    if recorder.last_input is None:
        raise SystemExit("REPRODUCED: valuation service was not called")
    if recorder.last_input.freight_to_eu_border != Decimal("1234.56"):
        raise SystemExit(
            "REPRODUCED: European freight decimal parsed as "
            f"{recorder.last_input.freight_to_eu_border!r}"
        )
    if recorder.last_input.insurance_cost != Decimal("100.50"):
        raise SystemExit(
            "REPRODUCED: European insurance decimal parsed as "
            f"{recorder.last_input.insurance_cost!r}"
        )
    if recorder.last_strict_missing_data is not True:
        raise SystemExit("REPRODUCED: batch valuation did not use strict missing-data mode")

    print("PASS: batch money parsing and strict valuation mode are closed")


if __name__ == "__main__":
    asyncio.run(main())
