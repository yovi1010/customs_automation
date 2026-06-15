"""Reproduce Method A operational errors falling through to Methods B/C."""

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
from customs_assistant.core.models import MethodAEligibilityFacts, ValuationResult  # noqa: E402
from customs_assistant.valuation.historical_goods_models import MethodBResult  # noqa: E402
from customs_assistant.valuation.models import MethodNotApplicable, ValuationInput  # noqa: E402
from customs_assistant.valuation.orchestrator import ValuationOrchestrator  # noqa: E402


def _valuation_input() -> ValuationInput:
    return ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date(2026, 6, 1),
        method_a_eligibility=MethodAEligibilityFacts(
            sale_for_export_to_eu_confirmed=True,
            buyer_restrictions_present=False,
            indeterminable_conditions_present=False,
            resale_proceeds_to_seller_present=False,
        ),
    )


def _item() -> MagicMock:
    item = MagicMock()
    item.taric_code = "8479907000"
    item.country_of_origin = "JP"
    item.preference_eligible = False
    item.description = "Industrial machine parts"
    return item


def _historical_match() -> MethodBResult:
    return MethodBResult(
        matched_record=MagicMock(
            taric_code="8479907000",
            customs_value_eur=Decimal("1100"),
            quantity=Decimal("10"),
            unit="pcs",
        ),
        adjusted_value_eur=Decimal("1100"),
        quantity_mismatch_warning=None,
        unit_normalization_warning=None,
    )


def _orchestrator(
    method_a_outcome: Any = None,
    *,
    method_a_exception: Exception | None = None,
    historical_result: MethodBResult | None = None,
) -> tuple[ValuationOrchestrator, MagicMock]:
    calculator = MagicMock()
    calculator.calculate = AsyncMock()
    if method_a_exception is not None:
        calculator.calculate.side_effect = method_a_exception
    else:
        calculator.calculate.return_value = method_a_outcome

    historical_repo = MagicMock()
    historical_repo.find_identical = AsyncMock(return_value=historical_result)
    historical_repo.find_similar = AsyncMock(return_value=None)
    duty_service = MagicMock()
    duty_service.get_duty_rate = AsyncMock(return_value=0.0)
    duty_service.get_duty_rate_with_warnings = AsyncMock(return_value=DutyResult(rate=0.0))
    duty_service.check_declarable = AsyncMock(return_value=True)

    return (
        ValuationOrchestrator(
            calculator=calculator,
            historical_repo=historical_repo,
            duty_service=duty_service,
            llm_provider=MagicMock(),
        ),
        historical_repo,
    )


def _result_text(result: ValuationResult) -> str:
    return " ".join(
        [
            result.valuation_method,
            result.fallback_reason or "",
            " ".join(result.notes),
            " ".join(result.calculation_blockers),
            " ".join(result.missing_information),
        ]
    ).casefold()


def _is_method_a_operational_block(result: ValuationResult, token: str) -> bool:
    text = _result_text(result)
    return (
        result.finality == "blocked"
        and result.review_required
        and bool(result.fallback_reason)
        and bool(result.calculation_blockers)
        and "method a" in text
        and ("operational" in text or "calculation error" in text)
        and token.casefold() in text
    )


async def main() -> None:
    """Run reproduction checks and fail while operational errors fall through."""

    failures: list[str] = []

    currency_orchestrator, currency_repo = _orchestrator(
        method_a_exception=RuntimeError("ECB currency service unavailable"),
        historical_result=_historical_match(),
    )
    currency_result = await currency_orchestrator.calculate(_valuation_input(), _item())
    if not _is_method_a_operational_block(currency_result, "currency"):
        failures.append("REPRODUCED: currency-service failure did not return a typed Method A operational block.")
    if currency_repo.find_identical.called or currency_repo.find_similar.called:
        failures.append("REPRODUCED: currency-service failure cascaded to historical Methods B/C.")

    runtime_orchestrator, runtime_repo = _orchestrator(
        method_a_exception=RuntimeError("calculator exploded"),
        historical_result=_historical_match(),
    )
    runtime_result = await runtime_orchestrator.calculate(_valuation_input(), _item())
    if not _is_method_a_operational_block(runtime_result, "calculator exploded"):
        failures.append("REPRODUCED: Method A runtime exception was not reported as operationally blocked.")
    if runtime_repo.find_identical.called or runtime_repo.find_similar.called:
        failures.append("REPRODUCED: Method A runtime exception called historical Methods B/C.")

    legal_orchestrator, legal_repo = _orchestrator(
        method_a_outcome=MethodNotApplicable(reason="Related-party price not acceptable"),
        historical_result=_historical_match(),
    )
    legal_result = await legal_orchestrator.calculate(_valuation_input(), _item())
    if legal_result.valuation_method != "Method B - Identical Goods" or not legal_repo.find_identical.called:
        failures.append("REGRESSION: legal MethodNotApplicable did not allow Method B/C cascade.")

    unsupported_orchestrator, unsupported_repo = _orchestrator(
        method_a_outcome={"unexpected": "shape"},
        historical_result=_historical_match(),
    )
    unsupported_result = await unsupported_orchestrator.calculate(_valuation_input(), _item())
    if not _is_method_a_operational_block(unsupported_result, "unsupported"):
        failures.append("REPRODUCED: unsupported Method A return type was not a typed operational block.")
    if unsupported_repo.find_identical.called or unsupported_repo.find_similar.called:
        failures.append("REPRODUCED: unsupported Method A return type cascaded to Methods B/C.")

    audit_orchestrator, _ = _orchestrator(
        method_a_exception=RuntimeError("FX timeout"),
        historical_result=_historical_match(),
    )
    audit_result = await audit_orchestrator.calculate(_valuation_input(), _item())
    if not audit_result.fallback_reason or not audit_result.calculation_blockers:
        failures.append("REPRODUCED: Method A operational block lacks fallback reason or calculation blockers.")

    if failures:
        raise SystemExit("\n".join(failures))

    print("PASS: Method A operational errors block without historical fallthrough")


if __name__ == "__main__":
    asyncio.run(main())
