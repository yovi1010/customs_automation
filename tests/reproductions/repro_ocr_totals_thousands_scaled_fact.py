# ruff: noqa: E402
"""Reproduce invoice totals displayed as 25.71 instead of 25,712.50."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from decimal import Decimal

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from customs_assistant.batch.document_intelligence.models import (
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    GoodsLineCandidate,
    InvoiceDeclarationFacts,
)


def test_totals_reconciliation_prefers_source_amount_when_numeric_fact_is_scaled() -> None:
    """A coerced numeric invoice fact must not override the visible source amount."""

    amount_anchor = DeclarationSourceAnchor(
        source_document="invoice.pdf",
        field_path="invoice.total_amount",
        excerpt="TOTAL AMOUNT 25,712.50 EUR",
    )
    bundle = DocumentBundle(
        goods_candidates=[
            GoodsLineCandidate(
                description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                value=25712.50,
                currency="EUR",
            )
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                goods_value=DeclarationFact(
                    key="invoice.goods_value",
                    category=DeclarationFactCategory.INVOICE,
                    value=25.7125,
                    anchors=[amount_anchor],
                ),
                total_amount=DeclarationFact(
                    key="invoice.total_amount",
                    category=DeclarationFactCategory.INVOICE,
                    value=25.7125,
                    anchors=[amount_anchor],
                ),
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=DeclarationFact(
                    key="currency.transaction_currency",
                    category=DeclarationFactCategory.CURRENCY,
                    value="EUR",
                )
            ),
        ),
    )

    html = to_xml(batch_routes._totals_reconciliation(bundle))

    assert batch_routes._decimal_from_fact(bundle.declaration_facts.invoice.total_amount) == Decimal("25712.50")
    assert "25,712.50 EUR" in html
    assert "25.71 EUR" not in html
    assert "vibe-doc-totals-reconciliation success" in html


if __name__ == "__main__":
    test_totals_reconciliation_prefers_source_amount_when_numeric_fact_is_scaled()
