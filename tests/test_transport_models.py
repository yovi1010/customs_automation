"""
Tests for transport document extraction models (Layer 1).
Validates the data structures used to represent freight invoice extractions.
"""

import pytest
from decimal import Decimal

from customs_assistant.valuation.models import (
    TransportLeg,
    TransportInvoiceExtraction,
    ValuationInput,
)


# ============================================================================
# TransportLeg tests
# ============================================================================

def test_transport_leg_basic():
    leg = TransportLeg(
        origin="Shanghai",
        destination="Rotterdam",
        amount=Decimal("1200.00"),
        currency="EUR",
        is_pre_eu_entry=True,
        description="Main carriage: Shanghai to Rotterdam",
    )
    assert leg.origin == "Shanghai"
    assert leg.destination == "Rotterdam"
    assert leg.amount == Decimal("1200.00")
    assert leg.is_pre_eu_entry is True


def test_transport_leg_defaults():
    leg = TransportLeg(origin="A", destination="B", amount=Decimal("50"))
    assert leg.currency == "EUR"
    assert leg.is_pre_eu_entry is None
    assert leg.description == ""


def test_transport_leg_negative_amount_rejected():
    with pytest.raises(Exception):
        TransportLeg(origin="A", destination="B", amount=Decimal("-10"))


# ============================================================================
# TransportInvoiceExtraction tests
# ============================================================================

def test_extraction_split_invoice():
    """Two-leg invoice with explicit split."""
    extraction = TransportInvoiceExtraction(
        transport_invoice_number="TRN-2024-001",
        transport_invoice_date="2024-03-15",
        carrier_name="Maersk Line",
        currency="EUR",
        legs=[
            TransportLeg(
                origin="Shanghai",
                destination="Rotterdam",
                amount=Decimal("1200.00"),
                is_pre_eu_entry=True,
                description="Ocean freight Shanghai-Rotterdam",
            ),
            TransportLeg(
                origin="Rotterdam",
                destination="Munich",
                amount=Decimal("350.00"),
                is_pre_eu_entry=False,
                description="Road transport Rotterdam-Munich",
            ),
        ],
        total_amount=Decimal("1550.00"),
        freight_to_eu_border=Decimal("1200.00"),
        freight_internal_eu=Decimal("350.00"),
        freight_split_detected=True,
        eu_entry_point="Rotterdam",
        origin_location="Shanghai",
        final_destination="Munich",
    )

    assert extraction.freight_split_detected is True
    assert extraction.freight_to_eu_border == Decimal("1200.00")
    assert extraction.freight_internal_eu == Decimal("350.00")
    assert extraction.total_amount == Decimal("1550.00")
    assert len(extraction.legs) == 2
    assert extraction.legs[0].is_pre_eu_entry is True
    assert extraction.legs[1].is_pre_eu_entry is False
    assert extraction.eu_entry_point == "Rotterdam"


def test_extraction_lump_sum_invoice():
    """Single-total invoice with no breakdown."""
    extraction = TransportInvoiceExtraction(
        transport_invoice_number="FR-99887",
        carrier_name="DHL Global Forwarding",
        currency="USD",
        total_amount=Decimal("2000.00"),
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_split_detected=False,
        origin_location="Shenzhen",
        final_destination="Berlin",
    )

    assert extraction.freight_split_detected is False
    assert extraction.freight_to_eu_border is None
    assert extraction.freight_internal_eu is None
    assert extraction.total_amount == Decimal("2000.00")
    assert len(extraction.legs) == 0


def test_extraction_defaults():
    extraction = TransportInvoiceExtraction()
    assert extraction.transport_invoice_number == ""
    assert extraction.carrier_name == ""
    assert extraction.currency == "EUR"
    assert extraction.total_amount == Decimal("0")
    assert extraction.freight_split_detected is False
    assert extraction.legs == []
    assert extraction.validation_issues == []
    assert extraction.requires_human_review is False


def test_extraction_with_validation_issues():
    extraction = TransportInvoiceExtraction(
        total_amount=Decimal("1000.00"),
        freight_split_detected=True,
        freight_to_eu_border=Decimal("700.00"),
        freight_internal_eu=Decimal("200.00"),
        validation_issues=[
            "AMOUNT_MISMATCH: legs sum to 900.00 but total is 1000.00",
            "MISSING_EU_ENTRY_POINT: could not determine EU entry point",
        ],
        requires_human_review=True,
    )

    assert len(extraction.validation_issues) == 2
    assert extraction.requires_human_review is True


def test_extraction_three_leg_route():
    """Three-leg route: pre-carriage + main carriage + on-carriage."""
    extraction = TransportInvoiceExtraction(
        legs=[
            TransportLeg(
                origin="Factory Dongguan",
                destination="Shenzhen Port",
                amount=Decimal("150.00"),
                is_pre_eu_entry=True,
                description="Trucking to port",
            ),
            TransportLeg(
                origin="Shenzhen Port",
                destination="Piraeus",
                amount=Decimal("900.00"),
                is_pre_eu_entry=True,
                description="Ocean freight",
            ),
            TransportLeg(
                origin="Piraeus",
                destination="Sofia",
                amount=Decimal("400.00"),
                is_pre_eu_entry=False,
                description="Road freight Piraeus-Sofia",
            ),
        ],
        total_amount=Decimal("1450.00"),
        freight_to_eu_border=Decimal("1050.00"),  # 150 + 900
        freight_internal_eu=Decimal("400.00"),
        freight_split_detected=True,
        eu_entry_point="Piraeus",
    )

    assert extraction.freight_to_eu_border == Decimal("1050.00")
    assert extraction.freight_internal_eu == Decimal("400.00")
    assert len(extraction.legs) == 3
    pre_eu_legs = [l for l in extraction.legs if l.is_pre_eu_entry is True]
    assert len(pre_eu_legs) == 2


# ============================================================================
# ValuationInput freight field tests
# ============================================================================

def test_valuation_input_freight_split_fields():
    """ValuationInput correctly carries split freight data."""
    from datetime import date
    vi = ValuationInput(
        base_price=Decimal("5000.00"),
        currency="EUR",
        invoice_date=date(2024, 3, 15),
        incoterm="FOB",
        freight_to_eu_border=Decimal("1200.00"),
        freight_internal_eu=Decimal("350.00"),
        freight_split_detected=True,
    )

    assert vi.freight_to_eu_border == Decimal("1200.00")
    assert vi.freight_internal_eu == Decimal("350.00")
    assert vi.freight_split_detected is True


def test_valuation_input_no_split_backward_compat():
    """ValuationInput works without split (backward-compatible: only freight_to_eu_border)."""
    from datetime import date
    vi = ValuationInput(
        base_price=Decimal("5000.00"),
        currency="EUR",
        invoice_date=date(2024, 3, 15),
        incoterm="FOB",
        freight_to_eu_border=Decimal("1500.00"),
    )

    assert vi.freight_to_eu_border == Decimal("1500.00")
    assert vi.freight_internal_eu is None
    assert vi.freight_split_detected is False
