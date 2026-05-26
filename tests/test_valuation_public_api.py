"""Public API and golden behavior tests for valuation refactors."""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.duty_service import DutyResult
from customs_assistant.valuation import (
    CascadeReviewer,
    ValuationInput,
    ValuationOrchestrator,
    ValuationResult,
)
from customs_assistant.valuation.audit import CascadeReviewer as AuditCascadeReviewer
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.models import Additions, DeductiveValueInput, EUResaleData
from customs_assistant.valuation.orchestrator import ValuationOrchestrator as OrchestratorModuleClass


def test_valuation_public_api_re_exports_core_entrypoints() -> None:
    """The valuation package exposes the documented facade and typed models."""

    assert ValuationOrchestrator is OrchestratorModuleClass
    assert ValuationInput.__name__ == "ValuationInput"
    assert ValuationResult.__name__ == "ValuationResult"
    assert CascadeReviewer is AuditCascadeReviewer


@pytest.mark.asyncio
async def test_method_a_golden_fixture_unchanged_after_refactor() -> None:
    """Method A golden fixture guards transaction-value behavior."""

    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock(return_value=DutyResult(rate=5.0, warnings=[]))
    orchestrator = ValuationOrchestrator(
        calculator=ValuationCalculator(),
        historical_repo=MagicMock(),
        duty_service=duty_service,
        llm_provider=AsyncMock(),
    )
    item_info = MagicMock()
    item_info.taric_code = "8471300000"
    item_info.country_of_origin = "CN"
    val_input = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 26),
        additions=Additions(
            transport_to_border=Decimal("120.00"),
            insurance=Decimal("20.00"),
        ),
    )
    val_input.deductions.transport_internal_eu = Decimal("40.00")

    result = await orchestrator.calculate(val_input, item_info)

    golden = {
        "valuation_method": "Method A - Transaction Value",
        "customs_value": Decimal("1100.00"),
        "transaction_value": Decimal("1000.00"),
        "duty_rate": Decimal("5.0"),
        "duty_amount": Decimal("55.000"),
        "total_landed_cost": Decimal("1155.000"),
        "breakdown": {
            "base_eur": Decimal("1000.00"),
            "additions_eur": Decimal("140.00"),
            "deductions_eur": Decimal("40.00"),
            "total_eur": Decimal("1100.00"),
        },
        "cascade_method": "A",
    }
    actual = {
        "valuation_method": result.valuation_method,
        "customs_value": result.customs_value,
        "transaction_value": result.transaction_value,
        "duty_rate": result.duty_rate,
        "duty_amount": result.duty_amount,
        "total_landed_cost": result.total_landed_cost,
        "breakdown": {
            "base_eur": result.breakdown.base_eur if result.breakdown else None,
            "additions_eur": result.breakdown.additions_eur if result.breakdown else None,
            "deductions_eur": result.breakdown.deductions_eur if result.breakdown else None,
            "total_eur": result.breakdown.total_eur if result.breakdown else None,
        },
        "cascade_method": result.cascade_review.selected_method_code if result.cascade_review else None,
    }
    assert actual == golden


@pytest.mark.asyncio
async def test_method_d_golden_fixture_unchanged_after_refactor() -> None:
    """Method D golden fixture guards deductive-value behavior."""

    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock(return_value=DutyResult(rate=5.0, warnings=[]))
    orchestrator = ValuationOrchestrator(
        calculator=ValuationCalculator(),
        historical_repo=MagicMock(),
        duty_service=duty_service,
        llm_provider=AsyncMock(),
    )
    item_info = MagicMock()
    item_info.taric_code = "8471300000"
    item_info.country_of_origin = "CN"
    val_input = ValuationInput(
        base_price=Decimal("100.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 26),
    )
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(unit_price=Decimal("120.00"), quantity_sold=Decimal("10"), sale_date=date(2026, 5, 1)),
            EUResaleData(unit_price=Decimal("100.00"), quantity_sold=Decimal("40"), sale_date=date(2026, 5, 2)),
        ],
        commissions=Decimal("5.00"),
        transport_internal_eu=Decimal("3.00"),
        insurance_internal_eu=Decimal("2.00"),
        import_duties_taxes=Decimal("10.00"),
    )

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    golden = {
        "valuation_method": "Method D - Deductive Value",
        "customs_value": Decimal("80.00"),
        "duty_rate": Decimal("5.0"),
        "duty_amount": Decimal("4.000"),
        "total_landed_cost": Decimal("84.000"),
        "breakdown": {
            "base_eur": Decimal("100.00"),
            "deductions_eur": Decimal("20.00"),
            "total_eur": Decimal("80.00"),
        },
        "cascade_method": "D",
    }
    actual = {
        "valuation_method": result.valuation_method,
        "customs_value": result.customs_value,
        "duty_rate": result.duty_rate,
        "duty_amount": result.duty_amount,
        "total_landed_cost": result.total_landed_cost,
        "breakdown": {
            "base_eur": result.breakdown.base_eur if result.breakdown else None,
            "deductions_eur": result.breakdown.deductions_eur if result.breakdown else None,
            "total_eur": result.breakdown.total_eur if result.breakdown else None,
        },
        "cascade_method": result.cascade_review.selected_method_code if result.cascade_review else None,
    }
    assert actual == golden
