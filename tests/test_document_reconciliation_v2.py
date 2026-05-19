from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from fasthtml.core import to_xml


FREIGHT_INVOICE_TEXT = """
GARTNER
THE WORLD OF TRANSPORT

# RECHNUNG

<table>
<tr><td>13.03.2019 Auftragsnr.:</td><td>O11190300291-1</td></tr>
<tr><td>LKW:</td><td>Aufl:</td><td>Cont:</td><td>offen</td></tr>
<tr><td>von:</td><td>Despak Tarim Ürünleri Paketleme</td><td>TR 07200 Muratpasa,Yesilova</td></tr>
<tr><td>nach:</td><td>BG - Grenze</td><td>BG 6500 Svilengrad</td></tr>
<tr><td>Produkt</td><td>0 EWP Zitrusfrüchte</td><td>Gewicht 0 / 0</td></tr>
<tr><td>Fracht</td><td></td><td></td><td>1.850,00 EUR o</td></tr>
<tr><td colspan="2">Die Umsatzsteuer schuldet der Leistungsempfänger !</td><td>Netto</td><td>1.850,00 EUR</td></tr>
</table>

<table>
<tr><td>Produkt 33 EWP Zitrusfrüchte Gewicht 0 / 0 750,00 EUR o</td></tr>
<tr><td>Fracht</td></tr>
</table>
"""


def test_reconciler_classifies_freight_invoice_as_supporting_transport():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        FREIGHT_INVOICE_TEXT,
        filename="inv_4.pdf",
        source_type="ocr_verified",
    )

    assert len(bundle.documents) == 1
    document = bundle.documents[0]
    assert document.document_type == DocumentType.FREIGHT_INVOICE
    assert document.role == DocumentRole.SUPPORTING_TRANSPORT
    assert document.confidence >= 0.8
    assert document.warnings
    assert document.provenance[0].source_document == "inv_4.pdf"


def test_reconciler_extracts_goods_candidate_without_freight_value():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    assert len(bundle.goods_candidates) == 1
    candidate = bundle.goods_candidates[0]
    assert candidate.description == "Zitrusfrüchte"
    assert candidate.value is None
    assert candidate.currency == "EUR"
    assert candidate.source_document_type == DocumentType.FREIGHT_INVOICE
    assert candidate.requires_confirmation is True
    assert "Commercial invoice value missing" in " ".join(candidate.missing_information)
    assert candidate.provenance[0].excerpt.startswith("Produkt")


def test_reconciler_separates_freight_amounts_from_goods_value():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    freight_values = {
        fact.value for fact in bundle.valuation_evidence.freight_amounts
    }
    assert "1.850,00 EUR" in freight_values
    assert bundle.valuation_evidence.goods_value is None
    assert "commercial_invoice_value" in bundle.valuation_evidence.missing_fields
    assert "commercial_invoice_value" in bundle.missing_information


def test_reconciler_creates_confirmation_request_for_support_doc_goods():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    assert len(bundle.confirmation_requests) == 1
    confirmation = bundle.confirmation_requests[0]
    assert confirmation.field_key == "goods.description"
    assert confirmation.proposed_value == "Zitrusfrüchte"
    assert confirmation.status == "pending"
    assert confirmation.evidence[0].provenance[0].source_document == "inv_4.pdf"


def test_reconciler_extraction_items_match_legacy_batch_contract():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    assert bundle.extraction_items() == [
        {
            "description": "Zitrusfrüchte",
            "value": None,
            "currency": "EUR",
            "incoterm": None,
            "origin_country": None,
            "missing_information": [
                "Commercial invoice value missing; product detected from transport/freight document.",
                "Review commercial invoice, quantity, and goods value before valuation.",
            ],
            "manual_signoff_required": True,
        }
    ]


def test_document_evidence_panel_renders_review_contract():
    from app.pages.batch.fasthtml_routes import DocumentEvidencePanel

    html = to_xml(
        DocumentEvidencePanel(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")
    ).lower()

    assert "evidence review" in html
    assert "freight invoice" in html
    assert "supporting transport" in html
    assert "zitrusfrüchte" in html
    assert "1.850,00 eur" in html
    assert "field_document_type" in html
    assert "field_goods_candidates" in html
    assert "commercial invoice value missing" in html
    assert "field_goods_candidate_1" in html
    assert "field_goods_candidate_1_decision" in html
    assert "use for classification" in html
    assert "ignore candidate" in html


def test_ocr_text_panel_refreshes_document_evidence_after_edits():
    from app.pages.batch.fasthtml_routes import OcrTextPanel

    html = to_xml(OcrTextPanel(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")).lower()

    assert "document-evidence-panel" in html
    assert "document_filename" in html
    assert "inv_4.pdf" in html
    assert "/batch/document-evidence/preview" in html
    assert "refreshbatchdocumentevidence" in html
    assert "synchiddentext" in html
