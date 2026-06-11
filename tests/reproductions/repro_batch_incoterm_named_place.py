"""Reproduce deterministic Incoterm named-place loss in batch valuation."""

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext
from customs_assistant.batch.processor import merge_supporting_context
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import ConfidenceLevel, ValuationResult
from customs_assistant.valuation.models import ValuationInput


class RecordingValuationService:
    """Minimal valuation service that records the generated valuation input."""

    def __init__(self) -> None:
        """Initialize the recorder."""

        self.last_input: ValuationInput | None = None
        self.calculate = AsyncMock(side_effect=self._calculate)

    async def _calculate(
        self,
        val_input: ValuationInput,
        item: object,
        *,
        strict_missing_data: bool,
    ) -> ValuationResult:
        """Record the valuation input and return a successful result."""

        self.last_input = val_input
        return ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method A",
            confidence=ConfidenceLevel.HIGH,
        )


async def main() -> None:
    """Assert CIF named place survives merge and reaches valuation input."""

    extracted = SupportingDocContext(incoterm_mentioned="CIF")
    deterministic = SupportingDocContext(
        incoterm_mentioned="CIF",
        incoterm_named_place="Port of Burgas",
    )
    merged = merge_supporting_context(extracted, deterministic)
    assert merged is not None
    assert merged.incoterm_named_place == "Port of Burgas"

    service = RecordingValuationService()
    item = ProcessedLineItem(
        line_number=1,
        description="Goods",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8708990000",
        origin_country="CA",
    )
    job = BatchJob(
        job_id="named-place",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=merged,
    )

    await BatchValuator(service).valuate_item(item, job=job, language="en")

    assert service.last_input is not None
    assert service.last_input.incoterm == "CIF"
    assert service.last_input.incoterm_named_place == "Port of Burgas"


if __name__ == "__main__":
    asyncio.run(main())
