"""Method A Article 70 eligibility reproduction tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ConfidenceLevel, MethodAEligibilityFacts, ValuationResult
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


class RecordingMethodACalculator:
    """Method A calculator test double that records canonical input."""

    def __init__(self) -> None:
        """Initialize the recording calculator."""

        self.last_input: ValuationInput | None = None
        self.call_count = 0
        self.currency_service = MagicMock()

    async def calculate(self, input_data: ValuationInput) -> ValuationResult:
        """Return a deterministic final Method A result.

        Args:
            input_data: Canonical valuation input passed by the orchestrator.

        Returns:
            Final Method A valuation result based on the provided additions.
        """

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
    """Return an orchestrator with deterministic non-LLM collaborators."""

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
    """Return a minimal item for valuation orchestration."""

    item = MagicMock()
    item.taric_code = "8479907000"
    item.country_of_origin = "JP"
    item.preference_eligible = False
    item.description = "Industrial machine parts"
    return item


def _valuation_input(**overrides: Any) -> ValuationInput:
    """Return base valuation input with optional Article 70 facts attached."""

    facts: dict[str, Any] = {
        "base_price": Decimal("1000"),
        "currency": "EUR",
        "invoice_date": date(2026, 6, 1),
    }
    article70_facts = {
        key: overrides.pop(key)
        for key in list(overrides)
        if key
        in {
            "sale_for_export",
            "restrictions_present",
            "restrictions_permissible",
            "indeterminable_conditions_present",
            "indeterminable_conditions_quantified",
            "resale_proceeds_to_seller",
            "resale_proceeds_amount",
        }
    }
    facts.update(overrides)
    val_input = ValuationInput(**facts)
    for key, value in article70_facts.items():
        object.__setattr__(val_input, key, value)
    return val_input


async def _calculate(
    val_input: ValuationInput,
    *,
    strict_missing_data: bool,
) -> tuple[ValuationResult, RecordingMethodACalculator]:
    """Run valuation and return the result plus recording calculator."""

    calculator = RecordingMethodACalculator()
    result = await _orchestrator(calculator).calculate(
        val_input,
        _item(),
        strict_missing_data=strict_missing_data,
    )
    return result, calculator


def _is_filing_ready_method_a(result: ValuationResult) -> bool:
    """Return whether the result represents final filing-ready Method A."""

    return (
        result.finality == "final"
        and result.valuation_method == "Method A - Transaction Value"
        and not result.review_required
        and not result.missing_information
    )


def _result_text(result: ValuationResult) -> str:
    """Return searchable text from a valuation result."""

    return " ".join(
        [
            str(result.valuation_method),
            str(result.fallback_reason or ""),
            " ".join(result.missing_information),
            " ".join(result.calculation_blockers),
            " ".join(result.notes),
        ]
    ).casefold()


def _assert_requires_input_or_review(result: ValuationResult, expected_key: str) -> None:
    """Assert that a result is not a final filing-ready Method A result."""

    assert not _is_filing_ready_method_a(result)
    assert result.finality in {"requires_input", "requires_review", "blocked"} or result.review_required
    assert expected_key.casefold() in _result_text(result)


@pytest.mark.asyncio
async def test_batch_unknown_sale_for_export_blocks_final_method_a() -> None:
    """Batch cannot use final Method A when sale-for-export is unknown."""

    result, _ = await _calculate(
        _valuation_input(sale_for_export=None),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "sale_for_export")


@pytest.mark.asyncio
async def test_batch_structured_unknown_article_70_fact_blocks_final_method_a() -> None:
    """Structured Method A facts must block filing when required facts are unknown."""

    result, calculator = await _calculate(
        _valuation_input(
            method_a_eligibility=MethodAEligibilityFacts(
                sale_for_export_to_eu_confirmed=True,
                buyer_restrictions_present=None,
                indeterminable_conditions_present=False,
                resale_proceeds_to_seller_present=False,
            ),
        ),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "buyer_restrictions_present")
    assert calculator.call_count == 0


@pytest.mark.asyncio
async def test_batch_sale_for_export_only_does_not_request_optional_article_70_facts() -> None:
    """Sale-for-export evidence alone should not opt into every optional Article 70 fact."""

    result, calculator = await _calculate(
        _valuation_input(
            method_a_eligibility=MethodAEligibilityFacts(
                sale_for_export_to_eu_confirmed=True,
            ),
        ),
        strict_missing_data=True,
    )

    assert calculator.call_count == 1
    assert result.valuation_method == "Method A - Transaction Value"
    assert "buyer_restrictions_present" not in _result_text(result)
    assert "indeterminable_conditions_present" not in _result_text(result)
    assert "resale_proceeds" not in _result_text(result)


@pytest.mark.asyncio
async def test_batch_sale_for_export_false_makes_method_a_not_applicable() -> None:
    """If goods were not sold for export to the EU, Method A is not applicable."""

    result, _ = await _calculate(
        _valuation_input(sale_for_export=False),
        strict_missing_data=True,
    )

    assert result.valuation_method != "Method A - Transaction Value"
    assert "sale_for_export" in _result_text(result)


@pytest.mark.asyncio
async def test_batch_related_party_without_price_justification_requires_input() -> None:
    """Related buyer/seller without price acceptability evidence blocks Method A."""

    result, calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            buyer_seller_related=True,
            relationship_justified=False,
        ),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "related_party_justification")
    assert calculator.call_count == 0


@pytest.mark.asyncio
async def test_batch_restrictions_without_permissible_confirmation_require_review() -> None:
    """Article 70 restrictions need confirmation before Method A is final."""

    result, _ = await _calculate(
        _valuation_input(
            sale_for_export=True,
            restrictions_present=True,
            restrictions_permissible=None,
        ),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "restrictions_permissible")


@pytest.mark.asyncio
async def test_batch_unquantified_indeterminable_conditions_require_review() -> None:
    """Unquantified indeterminable conditions block filing-ready Method A."""

    result, _ = await _calculate(
        _valuation_input(
            sale_for_export=True,
            indeterminable_conditions_present=True,
            indeterminable_conditions_quantified=False,
        ),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "indeterminable_conditions")


@pytest.mark.asyncio
async def test_batch_unquantified_resale_proceeds_require_review() -> None:
    """Resale proceeds to seller must be quantified or reviewed before filing."""

    result, _ = await _calculate(
        _valuation_input(
            sale_for_export=True,
            resale_proceeds_to_seller=True,
            resale_proceeds_amount=None,
        ),
        strict_missing_data=True,
    )

    _assert_requires_input_or_review(result, "resale_proceeds")


@pytest.mark.asyncio
async def test_batch_quantified_resale_proceeds_are_added_to_article_71_additions() -> None:
    """Quantified resale proceeds must enter additions.resale_proceeds."""

    result, calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            resale_proceeds_to_seller=True,
            resale_proceeds_amount=Decimal("250"),
        ),
        strict_missing_data=True,
    )

    assert calculator.last_input is not None
    assert calculator.last_input.additions.resale_proceeds == Decimal("250")
    assert result.customs_value == Decimal("1250")


@pytest.mark.asyncio
async def test_chat_advisory_can_calculate_but_finality_does_not_imply_filing_ready() -> None:
    """Chat may calculate advisory output but must carry non-filing finality."""

    result, calculator = await _calculate(
        _valuation_input(sale_for_export=None),
        strict_missing_data=False,
    )

    assert calculator.call_count == 1
    assert result.customs_value == Decimal("1000")
    assert result.finality != "final"
    assert any("sale" in note.casefold() and "export" in note.casefold() for note in result.notes)


@pytest.mark.asyncio
async def test_simple_method_a_success_when_article_70_facts_are_satisfied() -> None:
    """Existing successful Method A valuation still works with satisfied facts."""

    result, calculator = await _calculate(
        _valuation_input(
            sale_for_export=True,
            restrictions_present=False,
            indeterminable_conditions_present=False,
            resale_proceeds_to_seller=False,
            buyer_seller_related=False,
        ),
        strict_missing_data=True,
    )

    assert calculator.call_count == 1
    assert result.valuation_method == "Method A - Transaction Value"
    assert result.customs_value == Decimal("1000")
    assert result.finality == "final"
