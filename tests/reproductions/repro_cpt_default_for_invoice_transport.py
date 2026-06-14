"""Reproduce chat/batch freight handling without implied CPT.

Run:
    python tests/reproductions/repro_cpt_default_for_invoice_transport.py
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext  # noqa: E402
from customs_assistant.batch.valuation import BatchValuator  # noqa: E402
from customs_assistant.core.fact_builders import ValuationCanonicalFacts  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, ValuationResult  # noqa: E402


def reproduce_chat_canonical_gap() -> None:
    """Commercial invoice freight with no Incoterm should stay unresolved."""

    analysis = InvoiceAnalysis(
        base_price=1200.0,
        currency="EUR",
        invoice_date="2026-05-31",
        detected_additions={"transport_to_border": 80.0},
        incoterm=None,
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()
    if val_input.incoterm is not None:
        raise SystemExit(
            "REPRODUCED: chat valuation inferred an Incoterm from transport cost; "
            f"got {val_input.incoterm!r}"
        )


async def reproduce_batch_gap() -> None:
    """Batch supporting freight with no Incoterm should not send CPT."""

    recorder = MagicMock()
    recorder.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("1200"),
            currency="EUR",
            customs_value=Decimal("1200"),
            valuation_method="Method A - Transaction Value",
            notes=[],
        )
    )
    recorder.apply_transport_data = MagicMock(side_effect=lambda val_input, _transport: val_input)
    valuator = BatchValuator(recorder)

    item = ProcessedLineItem(
        line_number=1,
        description="Control units",
        invoice_value=1200.0,
        currency="EUR",
        quantity=2,
        unit="pcs",
    )
    job = BatchJob(
        job_id="repro-cpt-default",
        invoice_date=date(2026, 5, 31),
        supporting_context=SupportingDocContext(freight_total="EUR 80.00"),
    )

    processed = await valuator.valuate_item(item, job=job)

    if recorder.calculate.call_args is not None:
        raise SystemExit(
            "REPRODUCED: batch valuation calculated despite missing explicit Incoterm."
        )
    if "incoterm" not in processed.missing_information:
        raise SystemExit(
            "REPRODUCED: batch valuation did not request explicit Incoterm; "
            f"missing_information={processed.missing_information!r}"
        )


async def main() -> None:
    """Run both reproductions."""

    reproduce_chat_canonical_gap()
    await reproduce_batch_gap()
    print("PASS: transport-cost invoices without Incoterms do not infer CPT")


if __name__ == "__main__":
    asyncio.run(main())
