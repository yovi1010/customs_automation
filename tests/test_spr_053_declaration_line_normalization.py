"""Tests for SPR-053 declaration line normalization."""

from customs_assistant.batch.declaration_lines import (
    DeclarationLineControlType,
    ProductMasterRecord,
    normalize_declaration_lines,
)
from customs_assistant.batch.document_intelligence import DocumentInput, DocumentReconciler


def test_normalize_declaration_lines_carries_core_line_fields() -> None:
    """Extracted facts become stable declaration line items."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Seller: Vietnam Laptop Co
        Country of origin: Vietnam
        Product Laptop computer SKU LAP-100 HS code 847130 quantity 10 pcs goods value 18000 EUR
        Gross weight: 120 kg
        Net weight: 100 kg
        Packages: 10 cartons
        """,
        filename="invoice.pdf",
    )

    result = normalize_declaration_lines(bundle.declaration_facts)
    line = result.lines[0]

    assert line.line_id == "decl-line-001"
    assert line.source_line_id == "goods-001"
    assert line.sku == "LAP-100"
    assert line.description == "Laptop computer SKU LAP-100"
    assert line.quantity == 10
    assert line.unit == "pcs"
    assert line.value == "18000 EUR"
    assert line.currency == "EUR"
    assert line.origin_country == "Vietnam"
    assert line.supplier == "Vietnam Laptop Co"
    assert line.hs_code == "847130"
    assert line.net_mass == "100 KG"
    assert line.gross_mass == "120 KG"
    assert line.package_count == "10"
    assert line.package_type == "cartons"
    assert line.document_references[0].source_document == "invoice.pdf"
    assert line.confidence > 0.6


def test_normalize_declaration_lines_detects_duplicates_and_split_controls() -> None:
    """Potential duplicates and multi-product descriptions get reviewer controls."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="invoice-1.pdf",
                text="""
                Commercial Invoice
                Country of origin: China
                Product Steel screws and washers HS code 731815 quantity 100 pcs goods value 500 EUR
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="invoice-2.pdf",
                text="""
                Commercial Invoice
                Country of origin: China
                Product Steel screws and washers HS code 731815 quantity 100 pcs goods value 500 EUR
                """,
            ),
        ]
    )

    result = normalize_declaration_lines(bundle.declaration_facts)

    assert result.duplicate_groups == {
        "dup-001": ["decl-line-001", "decl-line-002"],
    }
    assert result.lines[1].duplicate_of_line_id == "decl-line-001"
    assert any(
        control.control_type == DeclarationLineControlType.DUPLICATE_REVIEW
        and control.blocking
        for control in result.lines[0].controls
    )
    assert any(
        control.control_type == DeclarationLineControlType.SPLIT
        for control in result.split_merge_controls
    )


def test_normalize_declaration_lines_matches_product_master() -> None:
    """Reusable product-master records supply SKU and prior customs context."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Seller: Battery Supplier Ltd
        Product rechargeable lithium ion battery pack quantity 5 pcs goods value 1200 USD
        """,
        filename="invoice.pdf",
    )
    master = [
        ProductMasterRecord(
            sku="BAT-48V",
            description="Rechargeable lithium ion battery pack",
            taric_code="8507600000",
            origin_country="South Korea",
            supplier="Battery Supplier Ltd",
            unit="pcs",
            aliases=["industrial battery pack"],
        )
    ]

    result = normalize_declaration_lines(bundle.declaration_facts, product_master=master)
    line = result.lines[0]

    assert line.sku == "BAT-48V"
    assert line.hs_code == "8507600000"
    assert line.origin_country == "South Korea"
    assert line.product_master_match is not None
    assert line.product_master_match.score >= 0.9
    assert any(
        control.control_type == DeclarationLineControlType.PRODUCT_MASTER_MATCH
        for control in line.controls
    )


def test_normalize_declaration_lines_preserves_missing_source_warnings() -> None:
    """Missing-source warnings from extraction survive normalization."""

    bundle = DocumentReconciler().reconcile_text(
        "Transport Invoice\nProduct Citrus fruit\nFreight 1.850,00 EUR",
        filename="freight.pdf",
    )

    result = normalize_declaration_lines(bundle.declaration_facts)

    assert {warning.field_key for warning in result.missing_source_warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
    }
    assert {warning.field_key for warning in result.lines[0].missing_source_warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
    }
