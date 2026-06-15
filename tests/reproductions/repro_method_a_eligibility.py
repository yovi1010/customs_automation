"""Reproduce missing Method A Article 70 eligibility gates."""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from customs_assistant.core.duty_service import DutyResult  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel, ValuationResult  # noqa: E402
from customs_assistant.valuation.models import ValuationInput  # noqa: E402
from customs_assistant.valuation.orchestrator import ValuationOrchestrator  # noqa: E402


class RecordingMethodACalculator:
    """Method A calculator test double that records canonical input."""

    def __init__(self) -> None:
        self.last_input: ValuationInput | None = None
        self.call_count = 0
        self.currency_service = MagicMock()

    async def calculate(self, input_data: ValuationInput) -> ValuationResult:
        """Return a deterministic final Method A result."""

        self.call_count += 1
        self.last_input = input_data
        customs_value = input_data.base_price + input_data.additions.resale_proceeds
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


def _orchestrator(calculator: RecordingMethodACalculator) -> ValuationOrchestrator:
    historical_repo = MagicMock()
    historical_repo.find_identical = AsyncMock(return_value=None)
    historical_repo.find_similar = AsyncMock(return_value=None)
    duty_service = MagicMock()
    duty_service.get_duty_rate = AsyncMock(return_value=0.0)
    duty_service.get_duty_rate_with_warnings = AsyncMock(return_value=DutyResult(rate=0.0))
    duty_service.check_declarable = AsyncMock(return_value=True)
    return ValuationOrchestrator(
        calculator=calculator,
        historical_repo=historical_repo,
        duty_service=duty_service,
        llm_provider=MagicMock(),
    )


def _item() -> MagicMock:
    item = MagicMock()
    item.taric_code = "8479907000"
    item.country_of_origin = "JP"
    item.preference_eligible = False
    item.description = "Industrial machine parts"
    return item


def _valuation_input(**article70_facts: Any) -> ValuationInput:
    val_input = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date(2026, 6, 1),
    )
    for key, value in article70_facts.items():
        object.__setattr__(val_input, key, value)
    return val_input


async def _calculate(
    val_input: ValuationInput,
    *,
    strict_missing_data: bool,
) -> tuple[ValuationResult, RecordingMethodACalculator]:
    calculator = RecordingMethodACalculator()
    result = await _orchestrator(calculator).calculate(
        val_input,
        _item(),
        strict_missing_data=strict_missing_data,
    )
    return result, calculator


def _is_final_method_a(result: ValuationResult) -> bool:
    return (
        result.finality == "final"
        and result.valuation_method == "Method A - Transaction Value"
        and not result.review_required
        and not result.missing_information
    )


def _result_text(result: ValuationResult) -> str:
    return " ".join(
        [
            str(result.valuation_method),
            str(result.fallback_reason or ""),
            " ".join(result.missing_information),
            " ".join(result.calculation_blockers),
            " ".join(result.notes),
        ]
    ).casefold()


async def main() -> None:
    """Run reproduction checks and exit non-zero while gates are missing."""

    failures: list[str] = []

    blocked_cases = [
        (
            "unknown sale-for-export",
            {"sale_for_export": None},
            "sale_for_export",
        ),
        (
            "restrictions without confirmation",
            {
                "sale_for_export": True,
                "restrictions_present": True,
                "restrictions_permissible": None,
            },
            "restrictions",
        ),
        (
            "unquantified indeterminable conditions",
            {
                "sale_for_export": True,
                "indeterminable_conditions_present": True,
                "indeterminable_conditions_quantified": False,
            },
            "indeterminable",
        ),
        (
            "unquantified resale proceeds",
            {
                "sale_for_export": True,
                "resale_proceeds_to_seller": True,
                "resale_proceeds_amount": None,
            },
            "resale_proceeds",
        ),
    ]
    for label, facts, expected_key in blocked_cases:
        result, _ = await _calculate(_valuation_input(**facts), strict_missing_data=True)
        if _is_final_method_a(result) or expected_key not in _result_text(result):
            failures.append(f"REPRODUCED: {label} produced filing-ready Method A.")

    sale_false, _ = await _calculate(
        _valuation_input(sale_for_export=False),
        strict_missing_data=True,
    )
    if sale_false.valuation_method == "Method A - Transaction Value":
        failures.append("REPRODUCED: sale-for-export false still used Method A.")

    related, related_calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            buyer_seller_related=True,
            relationship_justified=False,
        ),
        strict_missing_data=True,
    )
    if "related_party_justification" not in _result_text(related) or related_calculator.call_count:
        failures.append("REPRODUCED: related-party justification did not block before Method A.")

    proceeds, proceeds_calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            resale_proceeds_to_seller=True,
            resale_proceeds_amount=Decimal("250"),
        ),
        strict_missing_data=True,
    )
    if (
        proceeds_calculator.last_input is None
        or proceeds_calculator.last_input.additions.resale_proceeds != Decimal("250")
        or proceeds.customs_value != Decimal("1250")
    ):
        failures.append("REPRODUCED: quantified resale proceeds were not added under Art. 71(1)(d).")

    chat_result, _ = await _calculate(
        _valuation_input(sale_for_export=None),
        strict_missing_data=False,
    )
    if chat_result.finality == "final" or not any("sale" in note.casefold() for note in chat_result.notes):
        failures.append("REPRODUCED: chat advisory Method A implied filing-ready finality.")

    simple, simple_calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            restrictions_present=False,
            indeterminable_conditions_present=False,
            resale_proceeds_to_seller=False,
            buyer_seller_related=False,
        ),
        strict_missing_data=True,
    )
    if simple_calculator.call_count != 1 or simple.valuation_method != "Method A - Transaction Value":
        failures.append("REGRESSION: satisfied Article 70 facts did not allow simple Method A.")

    if failures:
        raise SystemExit("\n".join(failures))

    print("PASS: Method A Article 70 eligibility gates enforced")


if __name__ == "__main__":
    asyncio.run(main())
