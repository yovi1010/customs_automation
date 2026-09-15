"""Synthetic regressions for source-faithful packet review rows."""

from __future__ import annotations

import pytest

from app.pages.batch.fasthtml_routes import _display_goods_candidates
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    GoodsLineCandidate,
)
from customs_assistant.core.models import EvidenceProvenance


@pytest.mark.parametrize(
    "descriptions",
    [
        ["Expandable polymer AX295", "Expandable polymer AX395M", "Expandable polymer AX495"],
        ["Steel bolts size M8", "Steel bolts size M10", "Steel bolts size M12"],
        ["Identical article", "Identical article", "Identical article"],
    ],
)
def test_review_preserves_distinct_source_rows_with_equal_amounts(descriptions: list[str]) -> None:
    """The UI must not fuse invoice rows using similar wording or amounts."""
    candidates = [
        GoodsLineCandidate(
            candidate_id=f"goods-{index}",
            description=description,
            quantity=10,
            unit="KG",
            value=100,
            currency="EUR",
            provenance=[EvidenceProvenance(
                source_document="invoice.pdf",
                source_type="synthetic",
                page_number=1,
                row_number=index,
            )],
        )
        for index, description in enumerate(descriptions, 1)
    ]
    bundle = DocumentBundle(goods_candidates=candidates)

    displayed = _display_goods_candidates(bundle)

    assert [row.candidate_id for row in displayed] == [row.candidate_id for row in candidates]
    assert sum(row.value for row in displayed) == 300


def test_review_accepts_empty_goods_without_creating_rows() -> None:
    """An empty extraction remains empty and available for review."""
    assert _display_goods_candidates(DocumentBundle()) == []


def test_plain_invoice_fallback_keeps_five_rows_and_excludes_net_price_total():
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    text = "COMMERCIAL INVOICE\nInvoice number SYN-1\nPos. Quantity Description Unit Price (USD) Total Price (USD)\n"
    text += "\n".join(f"{i} {qty:.3f} MT Polymer grade AX{grade} 1,000 {qty * 1000:,.2f}" for i, (grade, qty) in enumerate([
        (295, 10), (395, 10), (396, 3), (397, 1), (495, 1)], 1))
    text += "\nNet-Price 25,000.00 USD"
    candidates = DocumentReconciler().reconcile_text(text, filename="invoice.pdf").goods_candidates
    assert len(candidates) == 5
    assert [row.quantity for row in candidates] == [10, 10, 3, 1, 1]
    assert all(row.unit.upper() == "MT" for row in candidates)
    assert sum(row.value for row in candidates) == 25000
def test_draft_mass_values_match_the_kilogram_column_heading():
    from app.pages.batch_flow.draft import _weight_display

    assert _weight_display("13.3 MT") == "13 300,00"
    assert _weight_display("39.6 MT") == "39 600,00"
