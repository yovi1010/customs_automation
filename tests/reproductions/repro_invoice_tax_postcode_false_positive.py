"""Reproduce postcode-to-tax false positives in OCR invoice extraction.

Run:
    python -m pytest tests/reproductions/repro_invoice_tax_postcode_false_positive.py

The 1_4.pdf OCR contains a German postcode in the buyer address and a Turkish
zero-VAT line. Before the fix, the schema application accepted the postcode as
``invoice.tax_amount`` and normalized it with the page currency.
"""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import (
    SchemaExtractionResult,
    SchemaFieldValue,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


TURKISH_INVOICE_OCR = """
e-FATURA
SAYIN
OGL Food Trade GmbH
Lohstrasse 25 b
85445 Oberding / Schwaig
Mal Hizmet Toplam Tutarı 22.176,00EUR
Toplam İskonto 0,00EUR
Hesaplanan KDV (%0) 0,00EUR
Vergiler Dahil Toplam Tutar 22.176,00EUR
Ödenecek Tutar 22.176,00EUR
"""


def test_repro_postcode_cannot_be_selected_as_tax_amount() -> None:
    """A postal code in an address must not become the selected VAT field."""

    base = DocumentReconciler().reconcile_text(
        TURKISH_INVOICE_OCR,
        filename="1_4.pdf",
        source_type="mistral_ocr",
    )
    extraction = SchemaExtractionResult(
        document_type=DocumentType.COMMERCIAL_INVOICE,
        totals=[
            SchemaFieldValue(
                key="invoice.tax_amount",
                value="85445",
                source_excerpt="85445 Oberding / Schwaig",
                confidence=0.86,
            )
        ],
        confidence=0.86,
    )

    bundle = DocumentObjectExtractionAgent(enabled=True, repair_enabled=False).apply_extraction(
        base_bundle=base,
        extraction=extraction,
        filename="1_4.pdf",
        source_type="llm_inferred",
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=TURKISH_INVOICE_OCR,
    )

    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "0,00 EUR"
    assert not any(
        fact.key == "invoice.tax_amount" and str(fact.value).startswith("85445")
        for fact in bundle.declaration_facts.alternatives
    )
