"""Reproduce the remaining PR 293 origin/valuation parity gaps.

Run with:
    python tests/reproductions/repro_origin_valuation_gap_closure.py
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

from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import ConfidenceLevel, Item, OriginRequest, ValuationInput, ValuationResult
from customs_assistant.core.services import ValuationService
from customs_assistant.origin.engine import OriginEngine


class NoDutyValuationEngine:
    """Valuation engine double that returns a customs value without duty."""

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Return a result that needs the service finality gate."""

        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
        )


class RecordingValuationEngine:
    """Valuation engine double that records the canonical input."""

    def __init__(self) -> None:
        self.last_input: ValuationInput | None = None

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Record the input and return a final-looking valuation."""

        self.last_input = input_data
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            duty_rate=Decimal("5"),
            duty_amount=input_data.base_price * Decimal("0.05"),
            confidence=ConfidenceLevel.HIGH,
        )


class PreferentialItem:
    """Minimal item wrapper carrying final preferential origin facts."""

    description = "Preferential goods"
    taric_code = "8708990000"
    country_of_origin = "JP"
    preference_eligible = True


async def main() -> None:
    """Raise SystemExit while any parity gap is still reproducible."""

    valuation_input = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date(2026, 5, 31),
    )

    preferential_result = await ValuationService(NoDutyValuationEngine()).calculate(
        valuation_input,
        PreferentialItem(),
    )
    if preferential_result.finality != "final" or preferential_result.duty_rate != Decimal("0"):
        raise SystemExit(
            "REPRODUCED: final preferential valuation still blocks before zero duty is applied"
        )

    country_result = await ValuationService(NoDutyValuationEngine()).calculate(
        valuation_input,
        Item(description="Missing origin goods", taric_code="8708990000", country_of_origin=None),
    )
    if "country_of_origin" not in country_result.missing_information:
        raise SystemExit(
            "REPRODUCED: missing country of origin is not surfaced as a structured blocker"
        )

    recorder = RecordingValuationEngine()
    missing_currency_item = ProcessedLineItem(
        line_number=1,
        description="Missing currency goods",
        invoice_value=1000.0,
        currency="",
        taric_code="8708990000",
        origin_country="JP",
    )
    job = BatchJob(job_id="currency-gap", trade_direction="import", invoice_date=date(2026, 5, 31))
    batch_result = await BatchValuator(recorder).valuate_item(missing_currency_item, job=job)
    if batch_result.status != ItemStatus.REQUIRES_INPUT or "currency" not in batch_result.missing_information:
        seen = recorder.last_input.currency if recorder.last_input is not None else None
        raise SystemExit(f"REPRODUCED: missing batch currency reached valuation as {seen!r}")

    origin_result = await OriginEngine().determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="870899",
            partner_country="Japan",
            proof_of_origin_available=True,
            proof_of_origin_type="Statement on Origin",
            direct_transport=False,
        )
    )
    if origin_result.status == "preferential":
        raise SystemExit(
            "REPRODUCED: raw origin engine still returns preferential without direct transport evidence"
        )

    print("PASS: origin and valuation parity gaps are closed")


if __name__ == "__main__":
    asyncio.run(main())
