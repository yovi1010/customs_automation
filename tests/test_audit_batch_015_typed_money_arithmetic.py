"""AUDIT-BATCH-015 typed money and arithmetic gate regressions."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence import (
    PacketReadinessStatus,
    build_packet_readiness_state,
    mark_packet_approved,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    DocumentType,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.money import (
    MoneyReconciliationInput,
    money_candidate_rejection_reason,
    normalize_iso_currency_code,
    normalize_monetary_currency,
    parse_money_amount,
    reconcile_money_equations,
)


@pytest.mark.parametrize(
    ("value", "source", "field_key", "reason_fragment"),
    [
        ("BG123456789", "VAT ID BG123456789", "invoice.tax_amount", "identifier"),
        ("123456789", "EORI number BG123456789", "invoice.goods_value", "identifier"),
        ("20 PEN", "VAT rate 20%", "invoice.tax_amount", "percentage"),
        ("EUR 24", "Transport reference EUR 24", "invoice.goods_value", "reference"),
        ("24 EUR", "Order no. 24 EUR", "valuation.freight_amount", "reference"),
    ],
)
def test_non_money_tokens_cannot_populate_money_fields(
    value: str,
    source: str,
    field_key: str,
    reason_fragment: str,
) -> None:
    reason = money_candidate_rejection_reason(value, source, field_key=field_key)

    assert reason is not None
    assert reason_fragment in reason.casefold()
    assert (
        parse_money_amount(
            value,
            source_excerpt=source,
            field_key=field_key,
        )
        is None
    )


def test_reference_with_explicit_money_label_and_currency_remains_valid() -> None:
    parsed = parse_money_amount(
        "EUR 24.00",
        source_excerpt="Order 88 — goods value EUR 24.00",
        field_key="invoice.goods_value",
    )

    assert parsed is not None
    assert parsed.amount == Decimal("24.00")
    assert parsed.currency == "EUR"


@pytest.mark.parametrize(
    "currency",
    ["AED", "BHD", "BGN", "INR", "KES", "KGS", "RUB", "XAD", "XAU", "ZAR"],
)
def test_shared_currency_normalizer_accepts_global_iso_4217_codes(
    currency: str,
) -> None:
    assert normalize_iso_currency_code(currency) == currency
    parsed = parse_money_amount(f"125.00 {currency}")
    assert parsed is not None
    assert parsed.currency == (None if currency == "KGS" else currency)


def test_generic_currency_normalizer_keeps_ambiguous_kgs_unit_neutral() -> None:
    assert normalize_monetary_currency("KGS") is None
    assert normalize_iso_currency_code("KGS") == "KGS"


@pytest.mark.parametrize(
    "token",
    ["ABC", "VAT", "LTR", "CIF", "KGM", "PCS", "PKG", "TON"],
)
def test_shared_currency_normalizer_rejects_non_iso_three_letter_tokens(
    token: str,
) -> None:
    assert normalize_monetary_currency(token) is None
    parsed = parse_money_amount(f"125.00 {token}")
    assert parsed is not None
    assert parsed.currency is None


@pytest.mark.parametrize("sentinel", ["XXX", "XTS"])
def test_iso_sentinels_are_not_authoritative_transaction_currencies(
    sentinel: str,
) -> None:
    assert normalize_iso_currency_code(sentinel) is None
    assert normalize_monetary_currency(sentinel) is None


def test_exact_decimal_equations_cover_lines_adjustments_and_document_total() -> None:
    result = reconcile_money_equations(
        MoneyReconciliationInput(
            line_subtotal=Decimal("150.00"),
            goods_subtotal=Decimal("150.00"),
            discount=Decimal("10.00"),
            credit=Decimal("5.00"),
            tax=Decimal("30.00"),
            freight=Decimal("20.00"),
            insurance=Decimal("5.00"),
            document_total=Decimal("190.00"),
            currency="EUR",
        )
    )

    assert result.passed is True
    assert result.failures == []

    failed = reconcile_money_equations(
        MoneyReconciliationInput(
            line_subtotal=Decimal("0.10") + Decimal("0.20"),
            goods_subtotal=Decimal("0.30"),
            document_total=Decimal("0.32"),
            currency="EUR",
        )
    )
    assert [failure.issue_id for failure in failed.failures] == ["invoice_arithmetic:document_total"]


def test_set7_five_lines_reconcile_but_impossible_vat_blocks_stage() -> None:
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        line_items=[
            SchemaLineItem(
                description=f"Synthetic SET_7 product {index}",
                line_value=value,
                currency="USD",
                source_excerpt=f"Product {index} | USD {value:.2f}",
            )
            for index, value in enumerate((100.00, 200.00, 300.00, 400.00, 500.00), 1)
        ],
        totals=[
            SchemaFieldValue(key="invoice.goods_value", value="USD 1500.00"),
            SchemaFieldValue(key="invoice.tax_amount", value="USD 131177940.00"),
            SchemaFieldValue(key="invoice.total_amount", value="USD 1500.00"),
        ],
    )

    issues = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)._line_total_issues(
        extraction,
        get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "invoice_arithmetic:document_total"
    assert issues[0].severity == "blocked"
    assert "131177940.00" in issues[0].message


def test_arithmetic_blocker_cannot_be_acknowledged_into_ready_or_approved() -> None:
    queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="invoice_arithmetic:document_total",
                severity="blocking",
                section=PacketReviewIssueSection.TOTALS,
                title="Invoice arithmetic mismatch",
                message="The document total equation failed.",
                status="resolved",
            )
        ]
    )

    state = build_packet_readiness_state(
        queue,
        reviewer_approved=True,
        export_completed=True,
    )

    assert state.status == PacketReadinessStatus.BLOCKED
    assert state.open_blocking_issue_ids == ["invoice_arithmetic:document_total"]
    with pytest.raises(ValueError, match="non-waivable"):
        mark_packet_approved(state)
