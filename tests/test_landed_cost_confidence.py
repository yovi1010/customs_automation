from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.duty_expression import DutyExpression, DutyType
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import (
    ConfidenceLevel,
    Item,
    RegulatoryWarning,
    ValuationResult,
)
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


@pytest.fixture
def duty_service() -> MagicMock:
    service = MagicMock()
    service.get_duty_rate_with_warnings = AsyncMock()
    return service


@pytest.fixture
def orchestrator(duty_service: MagicMock) -> ValuationOrchestrator:
    return ValuationOrchestrator(
        calculator=MagicMock(),
        historical_repo=MagicMock(),
        duty_service=duty_service,
        llm_provider=AsyncMock(),
    )


def _valuation_result(
    customs_value: Decimal = Decimal("1000"),
    exchange_rate_used: Decimal | None = None,
) -> ValuationResult:
    return ValuationResult(
        transaction_value=customs_value,
        currency="EUR",
        customs_value=customs_value,
        valuation_method="Method A - Transaction Value",
        exchange_rate_used=exchange_rate_used,
        notes=[],
    )


def _valuation_input(currency: str = "EUR") -> ValuationInput:
    return ValuationInput(
        base_price=Decimal("1000"),
        currency=currency,
        invoice_date=date(2024, 3, 15),
    )


@pytest.mark.asyncio
async def test_ad_valorem_landed_cost_confidence_is_final(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])
    item = Item(description="Laptop", taric_code="8471300000", country_of_origin="CN")

    result = await orchestrator._enrich_with_duty(
        _valuation_result(),
        item,
        _valuation_input(),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "final"
    assert report.calculation_confidence == ConfidenceLevel.HIGH
    assert report.duty_rate_source.source_type == "taric_service"
    assert report.duty_rate_source.duty_rate == Decimal("5.0")
    assert report.duty_expression_parsing.status == "ad_valorem_rate"
    assert report.exchange_rate_source.source_type == "not_applicable"
    assert report.quota_assumptions.quota_applicable is False
    assert report.rate_choice.selected_basis == "mfn"
    assert report.tax_exclusions.vat_excluded is True
    assert report.tax_exclusions.excise_excluded is True
    assert report.unresolved_assumptions == []
    assert result.confidence == ConfidenceLevel.HIGH


@pytest.mark.asyncio
async def test_exchange_rate_source_reports_ecb_customs_reference_date(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])
    item = Item(description="Laptop", taric_code="8471300000", country_of_origin="US")

    result = await orchestrator._enrich_with_duty(
        _valuation_result(exchange_rate_used=Decimal("1.1")),
        item,
        _valuation_input(currency="USD"),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "final"
    assert report.exchange_rate_source.source_type == "ecb"
    assert report.exchange_rate_source.exchange_rate == Decimal("1.1")
    assert report.exchange_rate_source.reference_date == date(2024, 2, 21)


@pytest.mark.asyncio
async def test_quota_exposure_makes_landed_cost_provisional(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    quota_warning = RegulatoryWarning(
        measure_type_id=122,
        label="Tariff-rate quota",
        risk_category="quota",
        quota_order_number="09.1234",
        licence_required=True,
    )
    duty_service.get_duty_rate_with_warnings.return_value = DutyResult(
        rate=3.0,
        warnings=[quota_warning],
    )
    item = Item(description="Sugar", taric_code="1701991000", country_of_origin="BR")

    result = await orchestrator._enrich_with_duty(
        _valuation_result(),
        item,
        _valuation_input(),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "provisional"
    assert report.calculation_confidence == ConfidenceLevel.MEDIUM
    assert report.quota_assumptions.review_required is True
    assert report.quota_assumptions.quota_order_numbers == ["09.1234"]
    assert report.rate_choice.selected_basis == "mfn"
    assert any("quota" in assumption.lower() for assumption in report.unresolved_assumptions)
    assert result.total_landed_cost == Decimal("1030.00")
    assert result.confidence == ConfidenceLevel.MEDIUM


@pytest.mark.asyncio
async def test_preferential_claim_makes_mfn_rate_choice_provisional(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=8.0, warnings=[])
    item = MagicMock()
    item.taric_code = "6205200000"
    item.country_of_origin = "KR"
    item.preference_eligible = True
    item.preference_agreement = "EU-Korea FTA"

    result = await orchestrator._enrich_with_duty(
        _valuation_result(),
        item,
        _valuation_input(),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "provisional"
    assert report.rate_choice.preferential_claimed is True
    assert report.rate_choice.preferential_agreement == "EU-Korea FTA"
    assert report.rate_choice.selected_basis == "mfn"
    assert report.rate_choice.review_required is True
    assert any("preferential" in assumption.lower() for assumption in report.unresolved_assumptions)


@pytest.mark.asyncio
async def test_specific_duty_blocks_landed_cost_until_manual_calculation(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    expression = DutyExpression(
        duty_type=DutyType.SPECIFIC,
        specific_amount=Decimal("203.3"),
        specific_currency="EUR",
        specific_unit="100 kg",
        raw_text="203.3 EUR/100 kg",
    )
    duty_service.get_duty_rate_with_warnings.return_value = DutyResult(
        rate=-1.0,
        warnings=[],
        duty_expression=expression,
    )
    item = Item(description="Beef", taric_code="0201100020", country_of_origin="US")

    result = await orchestrator._enrich_with_duty(
        _valuation_result(customs_value=Decimal("5000")),
        item,
        _valuation_input(),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "blocked"
    assert report.calculation_confidence == ConfidenceLevel.LOW
    assert report.duty_rate_source.duty_rate_unit == "specific_or_compound"
    assert report.duty_expression_parsing.status == "parsed_specific"
    assert report.duty_expression_parsing.manual_calculation_required is True
    assert result.total_landed_cost is None
    assert result.confidence == ConfidenceLevel.LOW


@pytest.mark.asyncio
async def test_missing_origin_blocks_landed_cost_confidence(
    orchestrator: ValuationOrchestrator,
    duty_service: MagicMock,
) -> None:
    item = Item(description="Laptop", taric_code="8471300000")

    result = await orchestrator._enrich_with_duty(
        _valuation_result(),
        item,
        _valuation_input(),
    )

    report = result.landed_cost_confidence
    assert report is not None
    assert report.status == "blocked"
    assert report.calculation_confidence == ConfidenceLevel.LOW
    assert report.duty_rate_source.source_type == "not_attempted"
    assert any("country of origin" in assumption.lower() for assumption in report.unresolved_assumptions)
    assert result.total_landed_cost is None
    assert result.confidence == ConfidenceLevel.LOW
    duty_service.get_duty_rate_with_warnings.assert_not_called()
