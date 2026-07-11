"""Invoice row recovery state tests for difficult OCR layouts."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.models import InvoiceLineExtractionState


def test_no_table_is_blocked_without_hallucinated_line() -> None:
    bundle = DocumentReconciler().reconcile_text(
        "COMMERCIAL INVOICE\nInvoice INV-1\nSeller Synthetic\nBuyer Synthetic",
        filename="invoice.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.invoice_line_extraction.candidates == []
    assert bundle.invoice_line_extraction.state == InvoiceLineExtractionState.BLOCKED
    assert bundle.invoice_line_extraction.coverage_invariants_passed is False


def test_repeated_header_and_wrapped_description_do_not_create_extra_goods() -> None:
    text = """
    COMMERCIAL INVOICE
    Description Quantity Unit Price Amount
    Synthetic polymer grade 10 KG 2.00 EUR 20.00 EUR
    Description Quantity Unit Price Amount
    reinforced for industrial moulding
    Synthetic pipe fittings 5 PCS 4.00 EUR 20.00 EUR
    Invoice total 40.00 EUR
    """
    bundle = DocumentReconciler().reconcile_text(
        text,
        filename="invoice.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    descriptions = [item.description for item in bundle.invoice_line_extraction.candidates]
    assert len(descriptions) == 2
    assert all("Description Quantity" not in item for item in descriptions)
    assert bundle.invoice_line_extraction.state == InvoiceLineExtractionState.COMPLETE


def test_unreconciled_invoice_total_is_partial_not_silent_success() -> None:
    text = """
    COMMERCIAL INVOICE
    Description Quantity Unit Price Amount
    Synthetic polymer 10 KG 2.00 EUR 20.00 EUR
    Invoice total 40.00 EUR
    """
    bundle = DocumentReconciler().reconcile_text(
        text,
        filename="invoice.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.invoice_line_extraction.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert bundle.invoice_line_extraction.unresolved_gaps == ["invoice_total_unreconciled"]
