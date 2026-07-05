"""Focused tests for SPR-039 valuation cascade review contracts."""

from datetime import date
from decimal import Decimal

from customs_assistant.core.models import (
    ValuationBreakdown,
    ValuationCondition,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.valuation.cascade_review import build_valuation_cascade_review
from customs_assistant.valuation.models import ValuationInput


def test_cascade_review_surfaces_method_a_adjustments_and_checks() -> None:
    """Method A review exposes FX, Incoterms, Article 71/72 fields, and checks."""

    val_input = ValuationInput(
        base_price=Decimal("1100.00"),
        currency="USD",
        invoice_date=date(2026, 5, 1),
        incoterm="FOB",
        freight_to_eu_border=Decimal("120.00"),
        buyer_seller_related=True,
        relationship_justified=True,
    )
    val_input.additions.transport_to_border = Decimal("120.00")
    val_input.additions.assists = Decimal("25.00")
    val_input.additions.royalties = Decimal("10.00")
    val_input.deductions.transport_internal_eu = Decimal("40.00")

    result = ValuationResult(
        transaction_value=Decimal("1000.00"),
        currency="EUR",
        customs_value=Decimal("1104.55"),
        valuation_method="Method A - Transaction Value",
        exchange_rate_used=Decimal("1.10"),
        valuation_conditions=[
            ValuationCondition(
                condition_type="assists",
                applies=True,
                value=Decimal("25.00"),
                note="Assists apply.",
            ),
            ValuationCondition(
                condition_type="royalties",
                applies=True,
                value=Decimal("10.00"),
                note="Royalties apply.",
            ),
            ValuationCondition(
                condition_type="related_party",
                applies=True,
                note="Related-party relationship confirmed and price justified.",
            ),
        ],
        breakdown=ValuationBreakdown(
            base_eur=Decimal("1000.00"),
            additions_eur=Decimal("140.91"),
            deductions_eur=Decimal("36.36"),
            total_eur=Decimal("1104.55"),
            steps=[
                ValuationStep(
                    label="Transport to EU border (Art. 71§1(e))",
                    category="addition",
                    original_amount=Decimal("120.00"),
                    original_currency="USD",
                    eur_amount=Decimal("109.09"),
                    running_total=Decimal("1109.09"),
                ),
                ValuationStep(
                    label="Customs value (Art. 70 UCC)",
                    category="subtotal",
                    eur_amount=Decimal("1104.55"),
                    running_total=Decimal("1104.55"),
                ),
            ],
        ),
    )

    review = build_valuation_cascade_review(val_input, result)

    assert review.selected_method_code == "A"
    assert review.currency_rate is not None
    assert review.currency_rate.status == "present"
    assert review.related_party.status == "present"
    assert "Freight to the EU border" in review.incoterm.logic
    assert any(item.key == "assists" and item.status == "present" for item in review.additions)
    assert any(item.key == "royalties" and item.status == "present" for item in review.additions)
    assert any(item.key == "transport_internal_eu" and item.status == "present" for item in review.deductions)
    assert {manual.method_code for manual in review.manual_inputs} == {"D", "E", "F"}


def test_cascade_review_marks_method_d_awaiting_manual_inputs() -> None:
    """Awaiting Method D exposes fallback reasons and missing manual fields."""

    val_input = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 1),
    )
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Requires More Information",
        next_required_method="D",
        fallback_reason="Methods A, B, and C did not produce a result. Method D requires resale data.",
    )

    review = build_valuation_cascade_review(val_input, result)
    method_d = next(method for method in review.methods if method.method_code == "D")
    manual_d = next(manual for manual in review.manual_inputs if manual.method_code == "D")

    assert review.review_required is True
    assert method_d.status == "awaiting_data"
    assert any("Method D requires resale data" in reason for reason in review.blocking_reasons)
    assert all(requirement.status == "missing" for requirement in manual_d.required_fields)
    assert any("Methods B and C" in reason for reason in review.fallback_reasons)


def test_cascade_review_marks_method_a_awaiting_data_for_fca_freight_gap() -> None:
    """FCA missing freight keeps Article 70 as the working method under review."""

    val_input = ValuationInput(
        base_price=Decimal("20700.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 1),
        incoterm="FCA",
        incoterm_named_place="Istanbul",
    )
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Requires More Information",
        finality="requires_input",
        fallback_reason=(
            "REQUIRES_MORE_INFO: The valuation flow still needs explicit "
            "freight_to_eu_border before a filing-ready customs value can be calculated."
        ),
        calculation_blockers=["freight_to_eu_border"],
    )

    review = build_valuation_cascade_review(val_input, result)
    method_a = next(method for method in review.methods if method.method_code == "A")
    method_b = next(method for method in review.methods if method.method_code == "B")

    assert review.selected_method_code is None
    assert review.review_required is True
    assert method_a.status == "awaiting_data"
    assert method_a.fallback_reason is not None
    assert "freight_to_eu_border" in method_a.fallback_reason
    assert method_b.status == "skipped"
    assert any(reason == "freight_to_eu_border" for reason in review.blocking_reasons)


def test_cascade_review_cites_missing_country_for_method_b_c_skip() -> None:
    """CA-P1-014: Review artifact explains B/C same-country data gap."""

    val_input = ValuationInput(
        base_price=Decimal("1000.00"),
        currency="EUR",
        invoice_date=date(2026, 5, 1),
    )
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("0"),
        valuation_method="Requires More Information",
        next_required_method="D",
        fallback_reason="Methods A, B, and C did not produce a result.",
    )
    item_info = type("ItemInfo", (), {"taric_code": "1234567890", "country_of_origin": None})()

    review = build_valuation_cascade_review(val_input, result, item_info=item_info)

    method_b = next(method for method in review.methods if method.method_code == "B")
    method_c = next(method for method in review.methods if method.method_code == "C")
    assert method_b.fallback_reason is not None
    assert "country_of_origin" in method_b.fallback_reason
    assert method_c.fallback_reason is not None
    assert "same-country" in method_c.fallback_reason
    assert any("country_of_origin" in reason for reason in review.fallback_reasons)
