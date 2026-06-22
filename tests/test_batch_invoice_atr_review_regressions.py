"""Regression tests for batch OCR invoice, A.TR, and segment review handling."""

from __future__ import annotations

from app.main import _build_verified_documents_context, _shipment_has_confirmed_primary_invoice
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
)

PLASMAR_COMMERCIAL_INVOICE = """
COMMERCIAL INVOICE
1) Shipper-Exporter
PLASMAR PLASTIK VE KIMYA SANAYI VE DIS TICARET A.S
FULYA MAH. BUYUKDERE CAD. TORUN CENTER D BLOK NO:74D
IC KAPI NO:58 SISLI ISTANBUL TURKIYE

2) Buyer
SAIPOL LTD
98 GOSTE DELCHEV BLVD.BUSINES CENTER AZIMUT
1404 SOFIA BULGARIA

8) No & Date
PAT2024000000118 09.02.2024

12) Marks and numbers of PKGS 13) Description of Goods 14) Quantity/unit 15) Unit-price 16) Amount
DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
PE - HDPE PIPE - HOSTALEN CRP100 BLACK 23,375 MT EUR 1.100,00/MT EUR 25.712,50
TOTAL 23,375 MT EUR 1.100,00/MT EUR 25.712,50
PAYMENT TERM CASH IN ADVANCE
"""


ATR_MOVEMENT_CERTIFICATE = """
DOLAŞIM BELGESI (MOVEMENT CERTIFICATE)
A.TR
Exporter
PLASMAR PLASTIK VE KIMYA SAN VE DIS TIC A.S
Consignee
SAIPOL LTD
Country of exportation TURKIYE
Country of destination BULGARIA
INVOICE NUMBER : PAT2024000000118
DATE : 09-02-2024
"""


def test_plasmar_invoice_uses_shipper_exporter_and_final_amount() -> None:
    """Commercial invoice review fields should avoid column/unit-price artifacts."""

    bundle = DocumentReconciler().reconcile_text(
        PLASMAR_COMMERCIAL_INVOICE,
        filename="commercial_invoice.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    seller = bundle.declaration_facts.parties.seller
    assert seller is not None
    assert "PLASMAR PLASTIK" in str(seller.value)
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "25.712,50 EUR"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "25.712,50 EUR"
    assert len(bundle.goods_candidates) == 1
    assert bundle.goods_candidates[0].description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert bundle.goods_candidates[0].value == 25712.5
    assert bundle.goods_candidates[0].quantity == 23.375
    assert bundle.origin_evidence.proof_type is None


def test_atr_movement_certificate_reports_atr_proof() -> None:
    """A.TR movement certificates should not be normalized to generic EUR.1."""

    bundle = DocumentReconciler().reconcile_text(
        ATR_MOVEMENT_CERTIFICATE,
        filename="A_TR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "A.TR"
    assert bundle.declaration_facts.countries.dispatch_country is not None
    assert bundle.declaration_facts.countries.dispatch_country.value == "TURKIYE"
    assert bundle.declaration_facts.countries.destination_country is not None
    assert bundle.declaration_facts.countries.destination_country.value == "BULGARIA"
    context = bundle.origin_supporting_context()
    assert context["origin_certificates"][0]["cert_type"] == "A.TR"


def test_atr_country_fields_reject_form_footnotes_and_use_next_line_value() -> None:
    """A.TR country labels should consume adjacent values, not footnote markers."""

    bundle = DocumentReconciler().reconcile_text(
        """
        A.TR MOVEMENT CERTIFICATE
        Country of exportation
        TÜRKİYE
        Country of destination (1)
        BULGARIA
        """,
        filename="movement_certificate.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.declaration_facts.countries.dispatch_country is not None
    assert bundle.declaration_facts.countries.dispatch_country.value == "TÜRKİYE"
    assert bundle.declaration_facts.countries.destination_country is not None
    assert bundle.declaration_facts.countries.destination_country.value == "BULGARIA"
    assert all(
        str(fact.value) != "(1)"
        for fact in bundle.origin_evidence.invalid_country_codes
    )


def test_atr_country_fields_trim_adjacent_box_labels() -> None:
    """A.TR side-by-side OCR labels should not pollute country values."""

    bundle = DocumentReconciler().reconcile_text(
        """
        A.TR MOVEMENT CERTIFICATE
        Country of exportation TÜRKİYE 6. Varış Ülkesi
        Country of destination BULGARIA
        """,
        filename="A_TR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.declaration_facts.countries.dispatch_country is not None
    assert bundle.declaration_facts.countries.dispatch_country.value == "TÜRKİYE"
    assert bundle.origin_evidence.dispatch_country is not None
    assert bundle.origin_evidence.dispatch_country.value == "TÜRKİYE"


def test_atr_german_alias_canonicalizes_to_atr() -> None:
    """A.TR-specific multilingual aliases should render as A.TR proof type."""

    bundle = DocumentReconciler().reconcile_text(
        """
        WARENVERKEHRSBESCHEINIGUNG
        Country of exportation TURKIYE
        Country of destination BULGARIA
        """,
        filename="A_TR_DE.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "A.TR"


def test_supporting_role_override_prevents_primary_selection() -> None:
    """Reviewer role selection should override stale primary state."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf#pages=1",
                text=PLASMAR_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            )
        ]
    )

    assert bundle.primary_goods_document is None


def test_segment_role_override_is_used_by_processing_context() -> None:
    """Segment role changes should block processing when no primary invoice remains."""

    pages = [PLASMAR_COMMERCIAL_INVOICE, ATR_MOVEMENT_CERTIFICATE]
    triage = DocumentTriageResult(
        filename="bundle.pdf",
        groups=[
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
            ),
            DocumentTriageGroup(
                filename="bundle.pdf",
                document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.88,
                page_range=[2],
            ),
        ],
    )
    form = {
        "document_file_id": "12",
        "document_filename": "bundle.pdf",
        "field_segment_1_document_type": DocumentType.COMMERCIAL_INVOICE.value,
        "field_segment_1_role": DocumentRole.SUPPORTING_VALUATION.value,
        "field_segment_1_primary": "true",
        "field_segment_2_document_type": DocumentType.ATR_MOVEMENT_CERTIFICATE.value,
        "field_segment_2_role": DocumentRole.SUPPORTING_ORIGIN.value,
    }

    _context, _active_file_id, bundle = _build_verified_documents_context(
        [{"id": 12, "filename": "bundle.pdf", "is_primary": True}],
        form,
        "\n\n".join(pages),
        {12: "\n\n".join(pages)},
        {12: triage},
        {12: pages},
    )

    assert bundle.primary_goods_document is None
    assert _shipment_has_confirmed_primary_invoice(bundle) is False
