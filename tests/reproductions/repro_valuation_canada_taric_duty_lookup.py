"""Reproduce valuation duty lookup failure for Canada country names."""

from datetime import date
from decimal import Decimal
import pytest

from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import Item, ValuationResult
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


class CountrySensitiveDutyService:
    """Fake TARIC duty service that mirrors the live ISO-country requirement."""

    def __init__(self) -> None:
        """Initialize captured lookup calls."""

        self.calls: list[tuple[str, str, str | None]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
    ) -> DutyResult:
        """Return the Canadian zero duty only when the origin is ISO ``CA``."""

        self.calls.append((taric_code, origin_country, language))
        if taric_code == "8507600048" and origin_country == "CA":
            return DutyResult(rate=0.0, warnings=[])
        return DutyResult(rate=None, warnings=[])


@pytest.mark.asyncio
async def test_canada_country_name_is_normalized_before_taric_duty_lookup() -> None:
    """Country names from chat state must not be sent literally to TARIC."""

    duty_service = CountrySensitiveDutyService()
    orchestrator = ValuationOrchestrator(
        duty_service=duty_service,
        llm_provider=object(),
    )

    result = await orchestrator._enrich_with_duty_for_input(
        ValuationResult(
            transaction_value=Decimal("6986.14"),
            currency="EUR",
            customs_value=Decimal("6986.14"),
            valuation_method="Transaction Value",
        ),
        Item(
            description="lithium-ion accumulators",
            taric_code="8507600048",
            country_of_origin="Canada",
        ),
        ValuationInput(
            base_price=Decimal("9100.00"),
            currency="CAD",
            invoice_date=date(2019, 6, 11),
            incoterm="CIF",
        ),
    )

    assert duty_service.calls[0][:2] == ("8507600048", "CA")
    assert result.duty_rate == Decimal("0.0")
    assert result.duty_amount == Decimal("0.00")
    assert result.total_landed_cost == Decimal("6986.14")
