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
        detected_deductions={"eu_duties_taxes": 12},
        incoterm="CIF",
        is_related_party=True,
        confidence=ConfidenceLevel.HIGH,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.base_price == Decimal("2500.0")
    assert val_input.currency == "USD"
    assert val_input.invoice_date == date(2026, 5, 31)
    assert val_input.freight_to_eu_border == Decimal("125.5")
    assert val_input.insurance_cost == Decimal("30")
    assert val_input.additions.royalties == Decimal("42")
    assert val_input.deductions.eu_duties_taxes == Decimal("12")
    assert val_input.buyer_seller_related is True
    assert val_input.source_provenance[0].source_type == "llm_extraction"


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
