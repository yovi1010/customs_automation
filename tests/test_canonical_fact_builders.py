"""Tests for shared canonical fact builders."""

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.core.fact_builders import (
    OriginCanonicalFacts,
    ValuationCanonicalFacts,
    parse_valuation_date,
)
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis
from customs_assistant.valuation.calculator import ValuationCalculator


class _OneToOneCurrencyService:
    """Test currency service that keeps EUR values unchanged."""

    async def get_rate(self, _currency: str, _date: date) -> Decimal:
        """Return a one-to-one rate."""

        return Decimal("1")

    async def to_eur(self, amount: Decimal, _currency: str, _date: date) -> Decimal:
        """Return the supplied amount as EUR."""

        return Decimal(str(amount))


def test_valuation_fact_builder_maps_invoice_analysis_to_canonical_input() -> None:
    """Invoice analysis conversion preserves canonical valuation facts."""

    analysis = InvoiceAnalysis(
        base_price=2500.0,
        currency="USD",
        invoice_date="31/05/2026",
        quantity=10,
        unit="pcs",
        detected_additions={
            "freight_cost": 125.5,
            "insurance": 30,
            "royalties": 42,
        },
        detected_deductions={"eu_duties_taxes": 12, "transport_internal_eu": 7.5},
        incoterm="CIF",
        is_related_party=True,
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.base_price == Decimal("2500.0")
    assert val_input.currency == "USD"
    assert val_input.invoice_date == date(2026, 5, 31)
    assert val_input.freight_to_eu_border == Decimal("125.5")
    assert val_input.freight_internal_eu == Decimal("7.5")
    assert val_input.insurance_cost == Decimal("30")
    assert val_input.additions.royalties == Decimal("42")
    assert val_input.deductions.eu_duties_taxes == Decimal("12")
    assert val_input.buyer_seller_related is True
    assert val_input.source_provenance[0].source_type == "llm_extraction"


def test_valuation_fact_builder_preserves_missing_incoterm_when_transport_cost_present() -> None:
    """Invoice transport charges do not imply an Incoterm."""

    analysis = InvoiceAnalysis(
        base_price=2500.0,
        currency="EUR",
        invoice_date="2026-05-31",
        detected_additions={"transport_to_border": 125.5},
        incoterm=None,
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.incoterm is None
    assert val_input.freight_to_eu_border == Decimal("125.5")


def test_valuation_fact_builder_preserves_explicit_incoterm_when_transport_cost_present() -> None:
    """Explicit Incoterms take precedence over the transportation-cost default."""

    facts = ValuationCanonicalFacts(
        base_price=Decimal("2500"),
        currency="EUR",
        invoice_date=date(2026, 5, 31),
        incoterm="FOB",
        freight_to_eu_border=Decimal("125.5"),
    )

    assert facts.to_input().incoterm == "FOB"


def test_valuation_fact_builder_uses_separate_additions_when_payable_total_matches() -> None:
    """Base value plus explicit charges should calculate as payable customs value."""

    analysis = InvoiceAnalysis(
        base_price=10000.0,
        invoice_total_payable=10750.0,
        invoice_total_includes_tax=False,
        currency="EUR",
        invoice_date="2026-06-12",
        detected_additions={"transport_to_border": 500.0, "insurance": 250.0},
        incoterm="CIF",
        incoterm_named_place="Burgas",
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.base_price == Decimal("10000.0")
    assert val_input.additions.transport_to_border == Decimal("500.0")
    assert val_input.additions.insurance == Decimal("250.0")
    assert val_input.freight_to_eu_border is None
    assert val_input.insurance_cost is None


def test_valuation_fact_builder_uses_payable_total_when_base_is_unit_price() -> None:
    """A payable invoice total should supersede an extracted unit price."""

    analysis = InvoiceAnalysis(
        base_price=1.0,
        invoice_total_payable=9100.0,
        invoice_total_includes_tax=False,
        currency="CAD",
        invoice_date="2019-06-11",
        quantity=4,
        unit="pcs",
        detected_additions={},
        incoterm="CIF",
        incoterm_named_place="Burgas",
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.base_price == Decimal("9100.0")
    assert val_input.currency == "CAD"
    assert val_input.quantity == Decimal("4")


@pytest.mark.asyncio
async def test_valuation_calculation_adds_confirmed_separate_transport_and_insurance() -> None:
    """Confirmed separate transport and insurance should produce a 10,750 EUR customs value."""

    analysis = InvoiceAnalysis(
        base_price=10000.0,
        invoice_total_payable=10750.0,
        invoice_total_includes_tax=False,
        currency="EUR",
        invoice_date="2026-06-12",
        detected_additions={"transport_to_border": 500.0, "insurance": 250.0},
        incoterm="CIF",
        incoterm_named_place="Burgas",
        confidence=ConfidenceLevel.HIGH,
    )
    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    result = await ValuationCalculator(_OneToOneCurrencyService()).calculate(val_input)

    assert not isinstance(result, str)
    assert result.customs_value == Decimal("10750.0")
    assert result.breakdown is not None
    labels = [step.label for step in result.breakdown.steps]
    assert "Transport to EU border (Art. 71§1(e))" in labels
    assert "Insurance (Art. 71§1(e))" in labels


def test_valuation_fact_builder_does_not_default_cpt_for_precomputed_additions() -> None:
    """Shipment-level addition buckets do not imply an invoice Incoterm."""

    facts = ValuationCanonicalFacts(
        base_price=Decimal("2500"),
        currency="EUR",
        invoice_date=date(2026, 5, 31),
    )
    facts.additions.transport_to_border = Decimal("125.5")

    assert facts.to_input().incoterm is None


def test_valuation_fact_builder_rejects_missing_structural_fields() -> None:
    """Structural valuation facts must be present before canonical input exists."""

    analysis = InvoiceAnalysis(
        base_price=None,
        currency="EUR",
        invoice_date="2026-05-31",
        confidence=ConfidenceLevel.LOW,
    )

    with pytest.raises(ValueError, match="Invoice base price"):
        ValuationCanonicalFacts.from_invoice_analysis(analysis)


def test_origin_fact_builder_maps_to_origin_request() -> None:
    """Origin facts flow through the canonical OriginRequest model."""

    request = OriginCanonicalFacts(
        trade_direction="import",
        hs_code="620342",
        partner_country="Norway",
        agreement_slug="eea",
        proof_of_origin_available=True,
        proof_of_origin_type="EUR.1",
        manufacturing_description="Cut and sewn in Norway",
        bom_provided="Sewn shell from non-originating cotton fabric.",
        input_hs_codes=["5208"],
        exw_price=Decimal("100"),
        direct_transport=True,
        language="en",
    ).to_request()

    assert request.trade_direction == "import"
    assert request.hs_code == "620342"
    assert request.partner_country == "Norway"
    assert request.proof_of_origin_type == "EUR.1"
    assert request.bom_provided == {"bom": "Sewn shell from non-originating cotton fabric."}
    assert request.input_hs_codes == ["5208"]
    assert request.direct_transport is True


def test_parse_valuation_date_accepts_common_invoice_formats() -> None:
    """Common invoice-date formats parse consistently."""

    assert parse_valuation_date("2026-05-31") == date(2026, 5, 31)
    assert parse_valuation_date("31.05.2026") == date(2026, 5, 31)
    assert parse_valuation_date("") is None
