"""Regression coverage for generalized OCR invoice goods extraction."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor


HTML_PRODUCE_INVOICE = """
Commercial Invoice
Invoice Number: TOM-100
<table>
<tr><th>No</th><th>Description</th><th>Qty</th><th>Unit</th><th>Unit Price</th><th>Amount EUR</th></tr>
<tr><td>1</td><td>Fresh tomatoes, class I</td><td>1000</td><td>kg</td><td>1.20</td><td>1200.00</td></tr>
<tr><td>2</td><td>Cherry tomatoes in cartons</td><td>250</td><td>kg</td><td>2.00</td><td>500.00</td></tr>
<tr><td></td><td>Freight</td><td></td><td></td><td></td><td>100.00</td></tr>
</table>
Invoice Total EUR 1800.00
"""

MARKDOWN_CHEMICALS_INVOICE = """
Commercial Invoice
| Line | Goods Description | HS Code | Quantity | Unit | Unit Price | Total USD |
| --- | --- | --- | ---: | --- | ---: | ---: |
| 1 | NPK fertilizer 15-15-15 granular | 310520 | 20 | MT | 450.00 | 9000.00 |
| 2 | Ammonium nitrate fertilizer, technical grade | 310230 | 5 | MT | 500.00 | 2500.00 |
|   | Insurance | | | | | 75.00 |
"""

PLAIN_MIXED_GOODS_INVOICE = """
Commercial Invoice
No Description Qty Unit Unit Price Amount USD
1 Hardcover books ISBN 9783161484100 50 pcs 8.00 400.00
2 Mobile phones model X200 10 pcs 120.00 1200.00
3 Adult silicone massager model AX-9 12 pcs 20.00 240.00
Subtotal 1840.00
VAT 0.00
"""

MARKDOWN_WRAPPED_DESCRIPTION_INVOICE = """
Commercial Invoice
| No | Description | Qty | Unit | Amount EUR |
| --- | --- | ---: | --- | ---: |
| 1 | Adult silicone massager | 12 | pcs | 240.00 |
|   | rechargeable, model AX-9 | | | |
"""


def test_html_table_invoice_extracts_produce_goods_and_excludes_freight() -> None:
    """HTML OCR tables should produce goods rows, not charges or totals."""

    bundle = DocumentReconciler().reconcile_text(
        HTML_PRODUCE_INVOICE,
        filename="produce_invoice.pdf",
        source_type="ocr_verified",
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "Fresh tomatoes, class I",
        "Cherry tomatoes in cartons",
    ]
    assert [candidate.value for candidate in bundle.goods_candidates] == [1200.0, 500.0]
    assert [candidate.quantity for candidate in bundle.goods_candidates] == [1000.0, 250.0]
    assert [candidate.unit for candidate in bundle.goods_candidates] == ["kg", "kg"]


def test_markdown_table_invoice_extracts_chemical_goods_and_hs_excerpts() -> None:
    """Markdown OCR tables should retain technical descriptions and source excerpts."""

    bundle = DocumentReconciler().reconcile_text(
        MARKDOWN_CHEMICALS_INVOICE,
        filename="chemicals_invoice.pdf",
        source_type="ocr_verified",
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "NPK fertilizer 15-15-15 granular",
        "Ammonium nitrate fertilizer, technical grade",
    ]
    assert [candidate.value for candidate in bundle.goods_candidates] == [9000.0, 2500.0]
    assert "310520" in bundle.goods_candidates[0].provenance[0].excerpt
    assert "Insurance" not in [candidate.description for candidate in bundle.goods_candidates]


def test_plain_invoice_table_extracts_mixed_goods_categories() -> None:
    """Plain OCR tables should work across unrelated product categories."""

    bundle = DocumentReconciler().reconcile_text(
        PLAIN_MIXED_GOODS_INVOICE,
        filename="mixed_invoice.pdf",
        source_type="ocr_verified",
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "Hardcover books ISBN 9783161484100",
        "Mobile phones model X200",
        "Adult silicone massager model AX-9",
    ]
    assert [candidate.value for candidate in bundle.goods_candidates] == [
        400.0,
        1200.0,
        240.0,
    ]


def test_wrapped_table_description_merges_into_previous_goods_row() -> None:
    """OCR continuation rows should enrich the previous goods description."""

    bundle = DocumentReconciler().reconcile_text(
        MARKDOWN_WRAPPED_DESCRIPTION_INVOICE,
        filename="wrapped_invoice.pdf",
        source_type="ocr_verified",
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "Adult silicone massager rechargeable, model AX-9"
    ]
    assert bundle.goods_candidates[0].value == 240.0


@pytest.mark.asyncio
async def test_batch_extractor_uses_deterministic_goods_before_llm() -> None:
    """Text invoices with strong deterministic rows should not spend an LLM call."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps({"invoice_date": "01-01-2023", "items": []})
    )
    invoice = UploadedInvoice(
        filename="mixed_invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=PLAIN_MIXED_GOODS_INVOICE,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await DocumentExtractor().extract_items(invoice)

    provider.generate.assert_not_called()
    assert [item["description"] for item in items] == [
        "Hardcover books ISBN 9783161484100",
        "Mobile phones model X200",
        "Adult silicone massager model AX-9",
    ]


@pytest.mark.asyncio
async def test_llm_fallback_goods_are_marked_for_review() -> None:
    """LLM fallback rows should be visibly review-required."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "01-01-2023",
                "items": [{"description": "Unstructured goods", "value": 100, "currency": "EUR"}],
            }
        )
    )
    invoice = UploadedInvoice(
        filename="unstructured_invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context="Commercial Invoice\nGoods listed in attached photo only\n",
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await DocumentExtractor().extract_items(invoice)

    assert provider.generate.await_count == 1
    assert items[0]["manual_signoff_required"] is True
    assert "Deterministic OCR table extraction" in " ".join(items[0]["missing_information"])
