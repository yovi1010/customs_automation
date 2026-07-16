"""AUDIT-V3-006 regression specs for invoice total reconciliation."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def test_line_sum_goods_value_and_adjusted_invoice_total_match_without_issue() -> None:
    """Goods value and adjusted invoice total should both be checked and pass."""

    issues = _line_total_issues(
        goods_value="150.00 EUR",
        invoice_total="195.00 EUR",
        tax_amount="30.00 EUR",
        freight_amount="20.00 EUR",
        insurance_amount="5.00 EUR",
        discount_amount="10.00 EUR",
    )

    assert issues == []


def test_matching_goods_value_does_not_hide_conflicting_invoice_total() -> None:
    """A matching goods value must not short-circuit invoice total validation."""

    issues = _line_total_issues(
        goods_value="150.00 EUR",
        invoice_total="196.00 EUR",
        tax_amount="30.00 EUR",
        freight_amount="20.00 EUR",
        insurance_amount="5.00 EUR",
        discount_amount="10.00 EUR",
    )

    assert _messages_for(issues, "invoice.total_reconciliation")
    assert _mentions_invoice_total_check(issues)


def test_goods_value_conflict_is_reported_when_invoice_total_adjustment_matches() -> None:
    """Goods-value mismatches should still be reported when invoice total matches."""

    issues = _line_total_issues(
        goods_value="151.00 EUR",
        invoice_total="195.00 EUR",
        tax_amount="30.00 EUR",
        freight_amount="20.00 EUR",
        insurance_amount="5.00 EUR",
        discount_amount="10.00 EUR",
    )

    assert _messages_for(issues, "invoice.total_reconciliation")
    assert _mentions_goods_value_check(issues)


def test_goods_value_and_invoice_total_conflicts_are_both_preserved() -> None:
    """When both totals conflict, review output should not collapse one check."""

    issues = _line_total_issues(
        goods_value="151.00 EUR",
        invoice_total="196.00 EUR",
        tax_amount="30.00 EUR",
        freight_amount="20.00 EUR",
        insurance_amount="5.00 EUR",
        discount_amount="10.00 EUR",
    )

    messages = _messages_for(issues, "invoice.total_reconciliation")
    assert messages
    assert _mentions_goods_value_check(issues)
    assert _mentions_invoice_total_check(issues)


def test_goods_value_only_reconciliation_keeps_existing_behavior() -> None:
    """Goods value alone should still reconcile directly against line sum."""

    assert _line_total_issues(goods_value="150.00 EUR") == []

    issues = _line_total_issues(goods_value="151.00 EUR")
    assert _messages_for(issues, "invoice.total_reconciliation")


def test_one_cent_goods_value_difference_fails_exact_reconciliation() -> None:
    """A one-cent variation is not accepted without a typed rounding policy."""

    issues = _line_total_issues(goods_value="150.01 EUR")

    assert _messages_for(issues, "invoice.total_reconciliation")


def test_invoice_total_only_reconciliation_keeps_existing_adjusted_behavior() -> None:
    """Invoice total alone should reconcile against adjusted line sum."""

    assert (
        _line_total_issues(
            invoice_total="195.00 EUR",
            tax_amount="30.00 EUR",
            freight_amount="20.00 EUR",
            insurance_amount="5.00 EUR",
            discount_amount="10.00 EUR",
        )
        == []
    )

    issues = _line_total_issues(
        invoice_total="196.00 EUR",
        tax_amount="30.00 EUR",
        freight_amount="20.00 EUR",
        insurance_amount="5.00 EUR",
        discount_amount="10.00 EUR",
    )
    assert _messages_for(issues, "invoice.total_reconciliation")
    assert _mentions_invoice_total_check(issues)


def _line_total_issues(
    *,
    goods_value: str | None = None,
    invoice_total: str | None = None,
    tax_amount: str | None = None,
    freight_amount: str | None = None,
    insurance_amount: str | None = None,
    discount_amount: str | None = None,
) -> list[SchemaValidationIssue]:
    """Return validation issues for a stable synthetic commercial invoice."""

    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        line_items=[
            SchemaLineItem(
                description="Steel bolts",
                line_value=100.0,
                currency="EUR",
                source_excerpt="Steel bolts | EUR 100.00",
                confidence=0.92,
            ),
            SchemaLineItem(
                description="Copper washers",
                line_value=50.0,
                currency="EUR",
                source_excerpt="Copper washers | EUR 50.00",
                confidence=0.92,
            ),
        ],
        totals=_totals(
            goods_value=goods_value,
            invoice_total=invoice_total,
            tax_amount=tax_amount,
            freight_amount=freight_amount,
            insurance_amount=insurance_amount,
            discount_amount=discount_amount,
        ),
        confidence=0.92,
    )
    return DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)._line_total_issues(
        extraction,
        get_review_schema(DocumentType.COMMERCIAL_INVOICE),
    )


def _totals(
    *,
    goods_value: str | None,
    invoice_total: str | None,
    tax_amount: str | None,
    freight_amount: str | None,
    insurance_amount: str | None,
    discount_amount: str | None,
) -> list[SchemaFieldValue]:
    """Return schema totals for present synthetic money values."""

    values = {
        "invoice.goods_value": goods_value,
        "invoice.total_amount": invoice_total,
        "invoice.tax_amount": tax_amount,
        "valuation.freight_amount": freight_amount,
        "valuation.insurance_amount": insurance_amount,
        "invoice.discount_amount": discount_amount,
    }
    return [
        SchemaFieldValue(
            key=key,
            value=value,
            source_excerpt=f"{key}: {value}",
            confidence=0.93,
        )
        for key, value in values.items()
        if value is not None
    ]


def _messages_for(issues: list[SchemaValidationIssue], field_key: str) -> list[str]:
    """Return messages for one validation field key."""

    return [
        issue.message
        for issue in issues
        if getattr(issue, "field_key", "") == field_key
    ]


def _mentions_goods_value_check(issues: list[SchemaValidationIssue]) -> bool:
    """Return whether issue output identifies the goods-value reconciliation."""

    return "goods" in _issue_text(issues)


def _mentions_invoice_total_check(issues: list[SchemaValidationIssue]) -> bool:
    """Return whether issue output identifies the invoice-total reconciliation."""

    text = _issue_text(issues)
    return "invoice" in text and "total" in text


def _issue_text(issues: list[SchemaValidationIssue]) -> str:
    """Return all issue fields as lowercase text for resilient assertions."""

    return " ".join(
        " ".join(
            str(value)
            for value in vars(issue).values()
            if value is not None
        )
        for issue in issues
    ).casefold()
