"""Tests for SPR-052 shipment declaration fact extraction."""

from customs_assistant.batch.document_intelligence import (
    DeclarationFactCategory,
    DocumentInput,
    DocumentReconciler,
    DocumentType,
)
from customs_assistant.core.models import EvidenceConflict

DECLARATION_TEXT = """
Commercial Invoice
Invoice No: INV-2026-001
Invoice Date: 2026-05-20
Shipment Reference: SHIP-7788
Seller: Vietnam Laptop Co
Buyer: EU Importer GmbH
Carrier: Ocean Blue Lines
Country of origin: Vietnam
Country of dispatch: Vietnam
Destination country: Bulgaria
Incoterm: FOB Busan
Product Laptop computer HS code 847130 quantity 10 pcs goods value 18000 EUR
Gross weight: 120 kg
Net weight: 100 kg
Packages: 10 cartons
Container No: ABCD1234567
Shipped directly under a single transport document.
"""


def test_reconciler_extracts_grouped_declaration_facts_with_anchors() -> None:
    """Shipment facts are grouped, typed, confident, and source anchored."""

    bundle = DocumentReconciler().reconcile_text(
        DECLARATION_TEXT,
        filename="commercial_invoice.pdf",
        source_type="ocr_verified",
    )

    facts = bundle.declaration_facts
    categories = {fact.category for fact in facts.all_facts()}

    assert facts.invoice.invoice_number is not None
    assert facts.invoice.invoice_number.value == "INV-2026-001"
    assert facts.shipment.shipment_reference is not None
    assert facts.shipment.shipment_reference.value == "SHIP-7788"
    assert facts.parties.seller is not None
    assert facts.parties.seller.value == "Vietnam Laptop Co"
    assert facts.packages.package_count is not None
    assert facts.packages.package_count.value == "10"
    assert facts.transport.container_number is not None
    assert facts.transport.container_number.value == "ABCD1234567"
    assert facts.incoterms.incoterm is not None
    assert facts.incoterms.incoterm.value == "FOB"
    assert facts.countries.origin_country is not None
    assert facts.countries.origin_country.value == "Vietnam"
    assert facts.reference_numbers.invoice_number is not None
    assert facts.goods.lines[0].description is not None
    assert facts.goods.lines[0].description.value == "Laptop computer"
    assert facts.goods.lines[0].hs_code is not None
    assert facts.goods.lines[0].hs_code.value == "847130"
    assert facts.goods.lines[0].quantity is not None
    assert facts.goods.lines[0].quantity.value == "10"
    assert facts.goods.lines[0].currency is not None
    assert facts.goods.lines[0].currency.value == "EUR"

    assert categories >= {
        DeclarationFactCategory.SHIPMENT,
        DeclarationFactCategory.PARTY,
        DeclarationFactCategory.PACKAGE,
        DeclarationFactCategory.TRANSPORT,
        DeclarationFactCategory.INVOICE,
        DeclarationFactCategory.CURRENCY,
        DeclarationFactCategory.INCOTERM,
        DeclarationFactCategory.COUNTRY,
        DeclarationFactCategory.REFERENCE_NUMBER,
        DeclarationFactCategory.GOODS,
    }

    invoice_anchor = facts.invoice.invoice_number.anchors[0]
    assert invoice_anchor.source_document == "commercial_invoice.pdf"
    assert invoice_anchor.source_type == "ocr_verified"
    assert invoice_anchor.line_number == 2
    assert invoice_anchor.row_number == 2
    assert facts.invoice.invoice_number.confidence >= 0.8


def test_reconciler_attaches_missing_source_warnings_to_goods_facts() -> None:
    """Goods facts carry reviewer warnings when supporting sources are absent."""

    bundle = DocumentReconciler().reconcile_text(
        "Transport Invoice\nProduct 33 EWP Citrus fruit\nFreight 1.850,00 EUR",
        filename="freight_invoice.pdf",
    )

    declaration = bundle.declaration_facts
    warnings = declaration.missing_source_warnings

    assert {warning.field_key for warning in warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
        "package.package_count",
        "document.primary_goods_document",
    }
    assert declaration.goods.lines[0].source_document_type == DocumentType.FREIGHT_INVOICE
    description = declaration.goods.lines[0].description
    assert description is not None
    assert {warning.field_key for warning in description.missing_source_warnings} >= {
        "invoice.goods_value",
        "country.origin_country",
    }


def test_reconcile_documents_detects_declaration_fact_contradictions() -> None:
    """Conflicting facts from different documents are surfaced for review."""

    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="Commercial Invoice\nProduct Laptop\nQuantity 1 pcs\nGoods value 1000 EUR\nCountry of origin: Vietnam",
                is_primary=True,
            ),
            DocumentInput(
                filename="certificate.pdf",
                text="Movement Certificate EUR.1\nCountry of origin: China",
            ),
        ]
    )

    conflict = _conflict_for(bundle.declaration_facts.conflicts, "country.origin_country")

    assert conflict.values == ["Vietnam", "China"]
    assert conflict.provenance[0].source_document == "commercial_invoice.pdf"
    assert any(
        item.field_key == "country.origin_country"
        for item in bundle.conflicts
    )
    assert bundle.declaration_facts.countries.origin_country is not None
    assert bundle.declaration_facts.countries.origin_country.contradictions


def _conflict_for(
    conflicts: list[EvidenceConflict],
    field_key: str,
) -> EvidenceConflict:
    """Return one conflict by field key."""

    return next(conflict for conflict in conflicts if conflict.field_key == field_key)
