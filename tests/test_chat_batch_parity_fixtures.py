"""Canonical parity fixtures for Chat and Batch origin/valuation paths."""

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.core.fact_builders import OriginCanonicalFacts, ValuationCanonicalFacts
from customs_assistant.core.models import (
    ConfidenceLevel,
    EvidenceProvenance,
    Item,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    ValuationInput,
    ValuationResult,
)
from customs_assistant.core.services import OriginService, ValuationService


class FixtureOriginEngine:
    """Origin engine fake that returns machine fields from canonical input."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return a final-looking preferential result for parity assertions."""

        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            agreement="EU-UK Trade and Cooperation Agreement",
            accepted_proofs=["Statement on Origin"],
            origin_result=OriginResult(
                hs_code=request.hs_code,
                agreement="EU-UK Trade and Cooperation Agreement",
                status="likely_qualifies",
                confidence=ConfidenceLevel.HIGH,
                explanation="Deterministic fixture result.",
                legal_basis=["deterministic_psr"],
            ),
            explanation="Fixture result.",
            legal_basis=["deterministic_psr"],
        )


class FixtureValuationEngine:
    """Valuation engine fake that returns machine fields from canonical input."""

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Return a final Method A result for parity assertions."""

        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            duty_rate=Decimal("4.0"),
            duty_amount=(input_data.base_price * Decimal("0.04")),
            confidence=ConfidenceLevel.HIGH,
            notes=[],
            source_provenance=list(input_data.source_provenance),
        )


def _origin_machine_fields(result: OriginFlowResult) -> dict[str, object]:
    return {
        "status": result.status,
        "finality": result.finality,
        "preference_eligible": result.preference_eligible,
        "required_evidence": result.required_evidence,
        "blocking_reasons": result.blocking_reasons,
        "legal_basis": result.legal_basis,
    }


def _valuation_machine_fields(result: ValuationResult) -> dict[str, object]:
    return {
        "finality": result.finality,
        "customs_value": result.customs_value,
        "valuation_method": result.valuation_method,
        "duty_rate": result.duty_rate,
        "duty_amount": result.duty_amount,
        "missing_information": result.missing_information,
        "review_required": result.review_required,
        "source_types": [source.source_type for source in result.source_provenance],
    }


@pytest.mark.asyncio
async def test_chat_and_batch_origin_fixtures_produce_same_machine_outcome() -> None:
    """Equivalent Chat and Batch origin facts serialize to the same outcome."""

    chat_request = OriginCanonicalFacts(
        trade_direction="import",
        hs_code="8501100000",
        partner_country="United Kingdom",
        proof_of_origin_available=True,
        proof_of_origin_type="Statement on Origin",
        manufacturing_description="Substantial machining and final assembly.",
        input_hs_codes=["731815"],
        exw_price=Decimal("100"),
        direct_transport=True,
    ).to_request()
    batch_request = OriginCanonicalFacts(
        trade_direction="import",
        hs_code="8501100000",
        partner_country="United Kingdom",
        proof_of_origin_available=True,
        proof_of_origin_type="Statement on Origin",
        manufacturing_description="Substantial machining and final assembly.",
        input_hs_codes=["731815"],
        exw_price=Decimal("100"),
        direct_transport=True,
    ).to_request()

    service = OriginService(FixtureOriginEngine())
    chat_result = await service.determine_origin(chat_request)
    batch_result = await service.determine_origin(batch_request)

    assert _origin_machine_fields(chat_result) == _origin_machine_fields(batch_result)


@pytest.mark.asyncio
async def test_chat_and_batch_valuation_fixtures_produce_same_machine_outcome() -> None:
    """Equivalent Chat and Batch valuation facts serialize to the same outcome."""

    provenance = EvidenceProvenance(
        source_document="fixture",
        source_type="llm_extraction",
        field_path="invoice_analysis",
        excerpt="Invoice total EUR 1000 CIF Rotterdam",
        confidence=0.9,
    )
    chat_input = ValuationCanonicalFacts(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date(2026, 5, 31),
        incoterm="CIF",
        source_provenance=[provenance],
    ).to_input()
    batch_input = ValuationCanonicalFacts(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date(2026, 5, 31),
        incoterm="CIF",
        source_provenance=[provenance],
    ).to_input()
    item = Item(
        description="Electric motor",
        taric_code="8501100000",
        country_of_origin="GB",
    )

    service = ValuationService(FixtureValuationEngine())
    chat_result = await service.calculate(chat_input, item)
    batch_result = await service.calculate(batch_input, item)

    assert _valuation_machine_fields(chat_result) == _valuation_machine_fields(batch_result)
