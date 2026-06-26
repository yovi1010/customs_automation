# ruff: noqa: RUF001
"""Regression coverage for ticket #333 canonical source-anchor matching."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import DocumentType, get_review_schema
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    SchemaValidationIssue,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def test_exact_source_excerpt_match_still_accepts_material_field() -> None:
    """Exact OCR excerpts remain valid source anchors."""

    valid, issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            fields=[
                SchemaFieldValue(
                    key="invoice.invoice_number",
                    value="INV-333",
                    source_excerpt="Invoice No: INV-333",
                    confidence=0.9,
                )
            ],
            confidence=0.9,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        "Commercial Invoice\nInvoice No: INV-333",
    )

    assert not issues
    assert [field.value for field in valid.fields] == ["INV-333"]


def test_turkish_efatura_reconstructed_anchors_accept_incoterm_and_goods_row() -> None:
    """Visible e-Fatura values should pass when the model reconstructs the row."""

    ocr_text = """
    e-FATURA
    | Malzeme / Hizmet Kodu | Malzeme / Hizmet Açıklaması | Miktar | Birim Fiyat | Malzeme / Hizmet Tutarı | Teslim Şartı | GTİP İhracat |
    | --- | --- | --- | --- | --- | --- | --- |
    | 6105 | PVC İNOVYİ 267RD | 22.500 KG | 0.9000 EUR | 20.250,00 EUR | FCA | 390410000019 |
    TESLİM,FCA İSTANBUL
    """
    valid, issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            fields=[
                SchemaFieldValue(
                    key="incoterm.code",
                    value="FCA",
                    source_excerpt="Delivery term: FCA Istanbul",
                    confidence=0.84,
                )
            ],
            line_items=[
                SchemaLineItem(
                    description="PVC INOVYN 267RD",
                    quantity=22500,
                    unit="KG",
                    unit_price=0.9,
                    line_value=20250.0,
                    currency="EUR",
                    source_excerpt="PVC INOVYN 267RD 22,500 KG 20,250.00 EUR",
                    confidence=0.84,
                )
            ],
            confidence=0.84,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        ocr_text,
    )

    assert not [issue for issue in issues if issue.field_key in {"incoterm.code", "goods.line_items"}]
    assert [field.key for field in valid.fields] == ["incoterm.code"]
    assert "FCA" in valid.fields[0].source_excerpt
    assert valid.fields[0].source_provenance
    assert [item.description for item in valid.line_items] == ["PVC INOVYN 267RD"]
    assert "PVC İNOVYİ 267RD" in valid.line_items[0].source_excerpt
    assert valid.line_items[0].source_provenance


def test_html_table_row_cells_anchor_reconstructed_line_item() -> None:
    """HTML table cells should reconstruct a row anchor for line-item validation."""

    valid, issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            line_items=[
                SchemaLineItem(
                    description="Fresh oranges",
                    quantity=10,
                    unit="KG",
                    line_value=120.0,
                    currency="EUR",
                    source_excerpt="Fresh oranges 10 KG 120.00 EUR",
                    confidence=0.86,
                )
            ],
            confidence=0.86,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        """
        <table>
          <tr><th>Description</th><th>Quantity</th><th>Amount</th></tr>
          <tr><td>Fresh oranges</td><td>10 KG</td><td>120,00 EUR</td></tr>
        </table>
        """,
    )

    assert not issues
    assert valid.line_items[0].source_excerpt == "Fresh oranges | 10 KG | 120,00 EUR"


def test_localized_money_amount_matches_visible_amount_token() -> None:
    """Localized OCR amounts can anchor normalized money values."""

    valid, issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            totals=[
                SchemaFieldValue(
                    key="invoice.goods_value",
                    value="20250.00 EUR",
                    source_excerpt="Goods value 20,250.00 EUR",
                    confidence=0.84,
                )
            ],
            confidence=0.84,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        "Mal Hizmet Toplam Tutarı 20.250,00 EUR",
    )

    assert not issues
    assert [total.key for total in valid.totals] == ["invoice.goods_value"]


def test_freight_amount_requires_freight_or_transport_context() -> None:
    """Freight amounts should anchor only to freight-safe rows."""

    extraction = SchemaExtractionResult(
        document_type=DocumentType.FREIGHT_INVOICE,
        totals=[
            SchemaFieldValue(
                key="valuation.freight_amount",
                value="1250.00 EUR",
                source_excerpt="Total payable 1,250.00 EUR",
                confidence=0.82,
            )
        ],
        confidence=0.82,
    )
    valid, issues = _validate(
        extraction,
        DocumentType.FREIGHT_INVOICE,
        "Freight forwarding invoice\nTransport total 1,250.00 EUR",
    )

    assert not [issue for issue in issues if issue.field_key == "valuation.freight_amount"]
    assert [total.key for total in valid.totals] == ["valuation.freight_amount"]

    rejected, rejected_issues = _validate(
        extraction,
        DocumentType.FREIGHT_INVOICE,
        "Office address\nPostal code 1250 Sofia",
    )

    assert not rejected.totals
    assert any(issue.field_key == "valuation.freight_amount" for issue in rejected_issues)


def test_hallucinated_values_and_address_money_still_fail_validation() -> None:
    """Anchor matching must not promote invisible or address-derived values."""

    hallucinated, hallucinated_issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            fields=[
                SchemaFieldValue(
                    key="incoterm.code",
                    value="DDP",
                    source_excerpt="Delivery term DDP",
                    confidence=0.83,
                )
            ],
            confidence=0.83,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        "Delivery terms FCA Istanbul",
    )
    assert not hallucinated.fields
    assert any(issue.field_key == "incoterm.code" for issue in hallucinated_issues)

    address_money, address_issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            totals=[
                SchemaFieldValue(
                    key="invoice.goods_value",
                    value="1250",
                    source_excerpt="Postal code 1250 Sofia",
                    confidence=0.82,
                )
            ],
            confidence=0.82,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        "Postal code 1250 Sofia",
    )
    assert not address_money.totals
    assert any(
        issue.field_key == "invoice.goods_value"
        and "postal code" in issue.message.casefold()
        for issue in address_issues
    )


def test_incoterm_token_requires_delivery_context_on_source_row() -> None:
    """A stray Incoterm-looking token should not pass from document-wide context."""

    stray_token, issues = _validate(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            fields=[
                SchemaFieldValue(
                    key="incoterm.code",
                    value="FCA",
                    source_excerpt="FCA",
                    confidence=0.83,
                )
            ],
            confidence=0.83,
        ),
        DocumentType.COMMERCIAL_INVOICE,
        """
        Delivery terms
        Notes: buyer will confirm terms later.
        Reference code FCA-001
        """,
    )

    assert not stray_token.fields
    assert any(issue.field_key == "incoterm.code" for issue in issues)


def test_source_anchor_missing_uses_stable_validation_rule() -> None:
    """Source-anchor failures should log the new stable validation rule."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    _valid, issues = agent._validated_extraction(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            fields=[
                SchemaFieldValue(
                    key="incoterm.code",
                    value="CIF",
                    source_excerpt="Incoterm CIF",
                    confidence=0.8,
                )
            ],
        ),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text="Delivery terms FCA Istanbul",
    )

    assert issues
    assert agent._schema_validation_rule(
        issues[0],
        get_review_schema(DocumentType.COMMERCIAL_INVOICE).field_by_key("incoterm.code"),
    ) == "source_anchor_missing"


def _validate(
    extraction: SchemaExtractionResult,
    document_type: DocumentType,
    ocr_text: str,
) -> tuple[SchemaExtractionResult, list[SchemaValidationIssue]]:
    """Run deterministic schema validation for source-anchor tests."""

    return DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    )._validated_extraction(
        extraction,
        schema=get_review_schema(document_type),
        ocr_text=ocr_text,
        filename="ticket_333.pdf",
    )
