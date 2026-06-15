"""Reproduce missing Batch Article 71/72 adjustment mapping.

Batch valuation currently carries some supporting-document valuation facts as
text prompts instead of mapping them into ``ValuationInput.additions`` and
``ValuationInput.deductions``. This script exits non-zero while assists,
royalties, and post-import installation costs are not mapped canonically.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext  # noqa: E402
from customs_assistant.batch.valuation import BatchValuator  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel, ValuationResult  # noqa: E402
from customs_assistant.valuation.models import ValuationInput  # noqa: E402


class RecordingValuationEngine:
    """Async valuation engine that records canonical batch valuation input."""

    def __init__(self) -> None:
        """Initialize the recorder."""

        self.last_input: ValuationInput | None = None

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: object,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Record input and return a deterministic EUR valuation result."""

        self.last_input = input_data
        additions_total = sum(Decimal(str(value)) for value in input_data.additions.model_dump().values())
        deductions_total = sum(Decimal(str(value)) for value in input_data.deductions.model_dump().values())
        customs_value = input_data.base_price + additions_total - deductions_total
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            finality="final",
        )


def _item() -> ProcessedLineItem:
    """Return a base processed line with valuation prerequisites present."""

    return ProcessedLineItem(
        line_number=1,
        description="Industrial machine parts",
        taric_code="8479907000",
        origin_country="JP",
        invoice_value=1000.0,
        currency="EUR",
        quantity=1,
        unit="pcs",
        classification_candidate_confirmed=True,
    )


def _job(context: SupportingDocContext) -> BatchJob:
    """Return a batch job carrying supporting-document context."""

    return BatchJob(
        job_id="article-71-72-repro",
        trade_direction="import",
        invoice_date=date(2026, 6, 1),
        supporting_context=context,
    )


async def _valuate(context: SupportingDocContext) -> tuple[ProcessedLineItem, ValuationInput]:
    """Run batch valuation and return the recorded canonical input."""

    engine = RecordingValuationEngine()
    result = await BatchValuator(engine).valuate_item(_item(), job=_job(context), language="en")
    if engine.last_input is None:
        raise AssertionError(f"batch valuation did not call valuation engine: {result.error_message}")
    return result, engine.last_input


async def main() -> None:
    """Run the reproduction scenarios."""

    result, val_input = await _valuate(
        SupportingDocContext(assists_or_tooling="Buyer-supplied mould tooling EUR 500")
    )
    if val_input.additions.assists != Decimal("500"):
        raise SystemExit(
            "REPRODUCED: assists/tooling from supporting docs was not mapped to "
            f"additions.assists (got {val_input.additions.assists})."
        )
    if result.customs_value != 1500.0:
        raise SystemExit("REPRODUCED: batch customs value did not include EUR 500 assist.")

    result, val_input = await _valuate(
        SupportingDocContext(
            royalties_or_license_fees="Licence fee EUR 300, condition of sale confirmed by reviewer"
        )
    )
    if val_input.additions.royalties != Decimal("300"):
        raise SystemExit(
            "REPRODUCED: confirmed royalty fee was not mapped to additions.royalties."
        )
    if result.customs_value != 1300.0:
        raise SystemExit("REPRODUCED: batch customs value did not include EUR 300 royalty.")

    engine = RecordingValuationEngine()
    result = await BatchValuator(engine).valuate_item(
        _item(),
        job=_job(
            SupportingDocContext(royalties_or_license_fees="Royalties are payable under the licence agreement")
        ),
        language="en",
    )
    if result.status.value not in {"requires_input", "warning", "error"}:
        raise SystemExit("REPRODUCED: royalty mention without amount did not block/review valuation.")
    if result.customs_value is not None or engine.last_input is not None:
        raise SystemExit("REPRODUCED: royalty mention without confirmed amount still reached calculation.")

    context = SupportingDocContext(
        raw_summary="Installation after import separately evidenced at EUR 300."
    )
    object.__setattr__(context, "installation_after_import", "Separately evidenced EUR 300")
    result, val_input = await _valuate(context)
    if val_input.deductions.installation_costs != Decimal("300"):
        raise SystemExit(
            "REPRODUCED: post-import installation was not mapped to deductions.installation_costs."
        )
    if result.customs_value != 700.0:
        raise SystemExit("REPRODUCED: batch customs value did not deduct EUR 300 installation.")

    print("PASS: Batch Article 71/72 supporting facts map into canonical valuation input")


if __name__ == "__main__":
    asyncio.run(main())
