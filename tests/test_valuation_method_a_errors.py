"""Reproduction tests for Method A operational error handling."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ConfidenceLevel, MethodAEligibilityFacts, ValuationResult
from customs_assistant.valuation.historical_goods_models import MethodBResult
from customs_assistant.valuation.models import MethodNotApplicable, ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def _valuation_input() -> ValuationInput:
    """Return a Method A-ready input with Article 70 facts satisfied."""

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
    """Return an item with enough context for Method B/C to run if called."""

    item = MagicMock()
    item.taric_code = "8479907000"
    item.country_of_origin = "JP"
    item.preference_eligible = False
    item.description = "Industrial machine parts"
    return item


def _historical_match() -> MethodBResult:
    """Return a deterministic Method B match for cascade tests."""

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
) -> tuple[ValuationOrchestrator, MagicMock, MagicMock]:
    """Return an orchestrator and mocks for Method A and historical calls."""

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
        calculator,
        historical_repo,
    )


def _result_text(result: ValuationResult) -> str:
    """Return searchable result text."""

    return " ".join(
        [
            result.valuation_method,
            result.fallback_reason or "",
            " ".join(result.notes),
            " ".join(result.calculation_blockers),
            " ".join(result.missing_information),
        ]
    ).casefold()


def _assert_method_a_operational_block(result: ValuationResult, expected_token: str) -> None:
    """Assert a typed blocked Method A operational error result."""

    text = _result_text(result)
    assert result.finality == "blocked"
    assert result.review_required
    assert result.calculation_blockers
    assert result.fallback_reason
    assert "method a" in text
    assert "operational" in text or "calculation error" in text
    assert expected_token.casefold() in text


@pytest.mark.asyncio
async def test_currency_service_failure_blocks_instead_of_cascading() -> None:
    """Currency-service failures during Method A must return a blocked valuation."""

    orchestrator, _, historical_repo = _orchestrator(
        method_a_exception=RuntimeError("ECB currency service unavailable"),
        historical_result=_historical_match(),
    )

    result = await orchestrator.calculate(_valuation_input(), _item())

    _assert_method_a_operational_block(result, "currency")
    historical_repo.find_identical.assert_not_called()
    historical_repo.find_similar.assert_not_called()


@pytest.mark.asyncio
async def test_method_a_runtime_exception_does_not_call_historical_methods() -> None:
    """Operational Method A exceptions must not fall through to Methods B/C."""

    orchestrator, _, historical_repo = _orchestrator(
        method_a_exception=RuntimeError("calculator exploded"),
        historical_result=_historical_match(),
    )

    result = await orchestrator.calculate(_valuation_input(), _item())

    _assert_method_a_operational_block(result, "calculator exploded")
    historical_repo.find_identical.assert_not_called()
    historical_repo.find_similar.assert_not_called()


@pytest.mark.asyncio
async def test_legal_method_not_applicable_still_allows_cascade() -> None:
    """A legal MethodNotApplicable result remains the intended Method B/C trigger."""

    orchestrator, _, historical_repo = _orchestrator(
        method_a_outcome=MethodNotApplicable(reason="Related-party price not acceptable"),
        historical_result=_historical_match(),
    )

    result = await orchestrator.calculate(_valuation_input(), _item())

    assert result.valuation_method == "Method B - Identical Goods"
    assert result.customs_value == Decimal("1100")
    historical_repo.find_identical.assert_called_once()


@pytest.mark.asyncio
async def test_unsupported_method_a_return_type_becomes_typed_blocked_error() -> None:
    """Unsupported Method A return types must become operational blocked results."""

    orchestrator, _, historical_repo = _orchestrator(
        method_a_outcome={"unexpected": "shape"},
        historical_result=_historical_match(),
    )

    result = await orchestrator.calculate(_valuation_input(), _item())

    _assert_method_a_operational_block(result, "unsupported")
    historical_repo.find_identical.assert_not_called()
    historical_repo.find_similar.assert_not_called()


@pytest.mark.asyncio
async def test_method_a_operational_error_has_audit_friendly_blockers() -> None:
    """Blocked operational results must include a fallback reason and blockers."""

    orchestrator, _, _ = _orchestrator(
        method_a_exception=RuntimeError("FX timeout"),
        historical_result=_historical_match(),
    )

    result = await orchestrator.calculate(_valuation_input(), _item())

    assert result.fallback_reason
    assert "Method A" in result.fallback_reason
    assert result.calculation_blockers
    assert any("FX timeout" in blocker for blocker in result.calculation_blockers)
    assert result.confidence == ConfidenceLevel.LOW
