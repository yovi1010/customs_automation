"""Regression tests for batch OCR invoice, A.TR, and segment review handling."""

from __future__ import annotations

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import _build_verified_documents_context, _shipment_has_confirmed_primary_invoice
from app.pages.batch.fasthtml_routes import (
    ReviewSecondaryActions,
    _packet_queue_item_choices,
    _packet_review_checklist_label,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueueItem,
    ReviewQueueSourceReference,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentRecord,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationEngine,
    build_packet_document_checklist,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    PacketDocumentChecklistStatus,
)
from customs_assistant.core.config import get_config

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


SET4_COMMERCIAL_INVOICE = """
COMMERCIAL INVOICE
SHIPPER/EXPORTER
HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
DATE 09 FEB 2024 COMMERCIAL INVOICE NO
CI-TR-24-064-2
CONSIGNEE / IMPORTER
BULTEM LTD
BG:126705405
City Haskovo, bul. Bulgaria" 150, fl.5
COUNTRY OF GOODS ORIGIN:BELGIUM
HS CODE : 390410
22,50 PVC INOVYN 267RD EUR 920,00 EUR 20.700,00
TOTAL FCA EUR 20.700,00
"""


SET4_EFATURA = """
e-FATURA
SAYIN
BULTEM LTD
BG:12670545 City Haskovo, bul., Bulgaria 150, fl.5
Fatura No: MUH2024000000408
Fatura Tarihi: 08- 02- 2024
1 6105 PVC İNOVYN 267RD 22.500 KG 0,9200 EUR 20.700,00 EUR GTİP İhracat
390410000019
Mal / Hizmet Toplam Tutarı 20.700,00 EUR
"""


SET4_FREIGHT_INVOICE = """
Фактура No 1900869526 / 12.02.2024
Доставчик / Deliverer
GOPET TRANS EOOD VAT: BG831689341
Receiver / Получател
BULTEM LTD VAT: BG126705405
Transport service Turkey Arnavutkoy - Bulgaria Haskovo
Дата на данъчно събитие: 15.02.24
Total 1.250,00 EUR
"""


SET4_CMR = """
1 Отправитель (наименование, адрес, страна)
Absender (Name, Anschrift, Land)
HUZUR PLASTIK KIMYEVI MADDELER ITHALAT IHRACAT SANAYI VE TICARET LIMITED SIRKETI
2 Empfänger (Name, Anschrift, Land)
BULTEM LTD
BG : 126705405
CITY HASKOVO, BULGARIA
4 Ort und Tag der Übernahme des Gutes
Место / Ort ISTANBUL
Страна / Land TURKEY
12.02.2024
18 BIGBAGS PVC INOVYN 267 22.840,00 GROSS
"""


SET4_ORIGIN_CERTIFICATE_HTML = """
<table><tr><td>1. İhracatçı<br/>Consignor<br/>Expéditeur</td><td colspan="2">NO A 1668642</td><td>ORJİNAL<br/>ORIGINAL<br/>ORIGINAL</td></tr>
<tr><td>HUZUR PLASTIK KIM.MAD.ITH.IHR.SAN.VE TIC.LTD.STI<br/>Mahmutbey, Tasocagi Yolu Cad. Balance Gunesli, E blok, 34218<br/>Bagcilar/Istanbul Turkiye</td><td colspan="3" rowspan="2">MENŞE ŞAHADETNAMESİ</td></tr>
<tr><td>2. Alıcı<br/>Consignee<br/>Destinataire</td></tr>
<tr><td rowspan="2">BULTEM LTD<br/>BG:126705405 City Haskovo, bul. Bulgaria 150, fl.5</td><td colspan="3">3. Menşe Ülkesi<br/>Country of Origin<br/>Pays d'origine</td></tr>
<tr><td colspan="3">Belgium</td></tr></table>
"""


SET4_ATR_PLACEHOLDER_HTML = """
<table><tr><td>1. İhracatçı<br/>Exporter</td><td>HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI</td></tr>
<tr><td>2. Alıcı<br/>Consignee<br/>Destinataire</td></tr>
<tr><td>(Optional) (Name, full address, country)</td></tr>
<tr><td>(Ad, açık adres, ülke)</td></tr></table>
"""


SET4_EFATURA_INCOTERM_ARTIFACT = """
e-FATURA
Fatura No: MUH2024000000408
Teslim Şekli FCA PX 0,00 BG
Ödeme: Peşin
GTİP İhracat 390410000019
"""


ATR_GOODS_DESCRIPTION_BOILERPLATE = """
A.TR MOVEMENT CERTIFICATE
8. Kolilerin markalari, numaralari, sayi ve cinsi (dokme mallar icin, duruma gore, geminin adi, vagon veya kamyonun numarasi belirtilecektir); Mallarin tanimi
listed in the application and on the certificate must be preceded by an item number.
A horizontal line must be drawn immediately below the final entry.
Lines must be drawn through unused spaces to make any subsequent addition impossible.
"""


ATR_CURRENCY_BOILERPLATE = """
A.TR MOVEMENT CERTIFICATE NOTES
ZAR
1. Kolilerin markalari, numaralari, sayi ve cinsi; Mallarin tanimi
2. listed in the application and on the certificate must be preceded by an item number.
"""


ATR_INSTRUCTION_PAGE = """
A.TR MOVEMENT CERTIFICATE NOTES
ülkenin iç hukuk hükümleri ile uyumlu olmalıdır.
Belge Türkçe doldurulduğunda Topluluğun resmi dillerinden biri ile de doldurulur.
These instructions explain how the form shall be completed.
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


def test_atr_instruction_page_does_not_emit_party_or_invoice_facts() -> None:
    """A.TR notes pages are boilerplate and must not become packet party facts."""

    bundle = DocumentReconciler().reconcile_text(
        ATR_INSTRUCTION_PAGE,
        filename="A_TR.pdf#pages=2",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    facts = bundle.declaration_facts
    assert facts.invoice.invoice_number is None
    assert facts.invoice.invoice_date is None
    assert not facts.parties.facts()
    assert not bundle.goods_candidates


def test_cmr_party_label_placeholders_are_rejected() -> None:
    """CMR label text such as '(Name, Anschrift, Land)' is not a consignee value."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_CMR,
        filename="cmr_1.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.CMR,
    )

    consignee = bundle.declaration_facts.parties.consignee
    assert consignee is not None
    assert str(consignee.value).startswith("BULTEM LTD")
    assert "Name, Anschrift, Land" not in str(consignee.value)


def test_origin_certificate_table_extracts_parties_from_boxes_without_invoice_roles() -> None:
    """Certificate box labels should yield exporter/consignee, not seller/buyer."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_ORIGIN_CERTIFICATE_HTML,
        filename="origin_certificate.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )

    parties = bundle.declaration_facts.parties
    assert parties.exporter is not None
    assert "HUZUR PLASTIK" in str(parties.exporter.value)
    assert parties.consignee is not None
    assert "BULTEM LTD" in str(parties.consignee.value)
    assert parties.seller is None
    assert parties.buyer is None
    assert "Consignor" not in str(parties.exporter.value)
    assert "Destinataire" not in str(parties.consignee.value)


def test_atr_certificate_placeholders_do_not_become_buyer_or_consignee() -> None:
    """A.TR blank receiver boxes must not produce party facts from form placeholders."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_ATR_PLACEHOLDER_HTML,
        filename="A_TR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    parties = bundle.declaration_facts.parties
    assert parties.exporter is not None
    assert "HUZUR PLASTIK" in str(parties.exporter.value)
    assert parties.consignee is None
    assert parties.buyer is None


def test_atr_boilerplate_description_does_not_become_goods_candidate() -> None:
    """A.TR form labels and notes are not classifiable goods descriptions."""

    bundle = DocumentReconciler().reconcile_text(
        ATR_GOODS_DESCRIPTION_BOILERPLATE,
        filename="A_TR.pdf#pages=2",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    assert bundle.goods_candidates == []
    assert not bundle.declaration_facts.goods.lines
    assert bundle.confirmation_requests == []


def test_certificate_currency_like_boilerplate_does_not_conflict_with_invoice_currency() -> None:
    """Certificate text must not create a transaction-currency conflict."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET4_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="A_TR.pdf",
                text=ATR_CURRENCY_BOILERPLATE,
                confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert bundle.declaration_facts.currencies.transaction_currency is not None
    assert bundle.declaration_facts.currencies.transaction_currency.value == "EUR"
    assert all(
        conflict.field_key != "currency.transaction_currency"
        for conflict in bundle.declaration_facts.conflicts
    )
    assert all(
        not (
            fact.key == "currency.transaction_currency"
            and str(fact.value).upper() == "ZAR"
        )
        for fact in bundle.declaration_facts.alternatives
    )


def test_efatura_incoterm_numeric_column_artifact_is_not_named_place() -> None:
    """e-faktura invoice-column fragments such as PX 0,00 BG are not Incoterm places."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET4_COMMERCIAL_INVOICE + "\nDELIVERY TERMS: FCA ISTANBUL INCOTERMS 2020",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET4_EFATURA_INCOTERM_ARTIFACT,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert bundle.declaration_facts.incoterms.incoterm is not None
    assert bundle.declaration_facts.incoterms.incoterm.value == "FCA"
    assert bundle.declaration_facts.incoterms.named_place is not None
    assert bundle.declaration_facts.incoterms.named_place.value == "ISTANBUL"
    assert all(
        not (
            fact.key == "incoterm.named_place"
            and str(fact.value).upper() == "PX 0,00 BG"
        )
        for fact in bundle.declaration_facts.alternatives
    )
    assert all(
        conflict.field_key != "incoterm.named_place"
        for conflict in bundle.declaration_facts.conflicts
    )


def test_packet_checklist_uses_confirmed_primary_invoice_only() -> None:
    """Supporting invoice-like or certificate documents must not create a primary invoice choice."""

    checklist = build_packet_document_checklist(
        DocumentBundle(
            primary_goods_document="commercial_invoice.pdf",
            documents=[
                DocumentRecord(
                    filename="A_TR.pdf",
                    document_type=DocumentType.CERTIFICATE,
                    role=DocumentRole.SUPPORTING_ORIGIN,
                    confidence=0.8,
                    page_range=[2],
                ),
                DocumentRecord(
                    filename="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    confidence=0.94,
                    page_range=[1],
                ),
                DocumentRecord(
                    filename="e_faktura.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.SUPPORTING_VALUATION,
                    confidence=0.9,
                    page_range=[1],
                ),
            ],
        )
    )

    commercial_invoice = next(item for item in checklist.items if item.key == "commercial_invoice")
    assert commercial_invoice.status is PacketDocumentChecklistStatus.PRESENT
    assert commercial_invoice.document_refs == ["commercial_invoice.pdf"]


def test_validation_single_document_choice_is_not_rendered_as_radio_question() -> None:
    """A validation issue backed by one document should not show duplicate source choices."""

    item = ReviewQueueItem(
        issue_id="certificate_markers_missing:origin_certificate.pdf",
        source_type="validation",
        severity="review_required",
        section=PacketReviewIssueSection.ORIGIN,
        title="Certificate completeness",
        message="Certificate-style document may be missing visible date markers.",
        affected_documents=["origin_certificate.pdf"],
        field_keys=["origin.certificate_completeness"],
        evidence_snippets=[],
        source_references=[
            ReviewQueueSourceReference(
                document="origin_certificate.pdf",
                page_range=[1, 2],
                field_key="origin.certificate_completeness",
            )
        ],
    )

    assert _packet_queue_item_choices(item) == ()


def test_packet_conflict_currency_choices_are_deduped_by_value() -> None:
    """Repeated EUR/ZAR evidence should render as one option per distinct currency."""

    item = ReviewQueueItem(
        issue_id="conflict:currency.transaction_currency",
        source_type="validation",
        severity="review_required",
        section=PacketReviewIssueSection.OTHER,
        title="Currency conflict",
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "currency.transaction_currency: commercial_invoice.pdf: EUR; "
            "e_faktura.pdf: EUR; A_TR.pdf: ZAR; origin_certificate.pdf: ZAR."
        ),
        affected_documents=[
            "commercial_invoice.pdf",
            "e_faktura.pdf",
            "A_TR.pdf",
            "origin_certificate.pdf",
        ],
        field_keys=["currency.transaction_currency"],
    )

    choices = _packet_queue_item_choices(item)

    assert [choice.value for choice in choices] == ["EUR", "ZAR"]


def test_set4_supporting_document_identifiers_do_not_conflict_with_primary_invoice() -> None:
    """Different identifiers on e-faktura, freight invoice, and CMR are legitimate."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET4_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET4_EFATURA,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="freight_forward.pdf",
                text=SET4_FREIGHT_INVOICE,
                confirmed_document_type=DocumentType.FREIGHT_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="cmr_1.pdf",
                text=SET4_CMR,
                confirmed_document_type=DocumentType.CMR,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "CI-TR-24-064-2"
    assert any(
        fact.key == "invoice.invoice_number"
        and str(fact.value) in {"MUH2024000000408", "1900869526"}
        for fact in bundle.declaration_facts.alternatives
    )
    conflict_fields = {conflict.field_key for conflict in bundle.declaration_facts.conflicts}
    assert "invoice.invoice_number" not in conflict_fields
    assert "invoice.invoice_date" not in conflict_fields
    assert "party.seller" not in conflict_fields
    assert "party.buyer" not in conflict_fields

    consistency = PacketConsistencyReviewer().review(bundle)
    validation = DocumentValidationEngine().validate(
        bundle,
        packet_consistency_report=consistency,
    )
    validation_fields = {issue.field_key for issue in validation.issues}
    assert "invoice.invoice_number" not in validation_fields
    assert "invoice.invoice_date" not in validation_fields
    assert "party.seller" not in validation_fields
    assert "party.buyer" not in validation_fields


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


def test_packet_checklist_label_treats_atr_as_origin_not_freight() -> None:
    """A.TR filenames must not make origin-proof checklist items look like freight invoices."""

    set_lang("en")
    try:
        item = ReviewQueueItem(
            issue_id="document_checklist_ambiguous:origin_proof",
            source_type="document_checklist",
            severity="review_required",
            section=PacketReviewIssueSection.ORIGIN,
            title="Origin proof checklist",
            message="Origin proof has multiple possible packet documents and needs confirmation.",
            affected_documents=["A_TR.pdf"],
            field_keys=["document.checklist"],
            evidence_snippets=["A_TR.pdf"],
        )

        assert _packet_review_checklist_label(item) == "Origin proof"
    finally:
        set_lang("en")


def test_xml_export_action_is_visible_when_feature_flag_is_enabled(monkeypatch) -> None:
    """The compact review menu should expose XML setup when the XML feature is enabled."""

    config = get_config()
    monkeypatch.setattr(config, "feature_xml_export", True)

    html = to_xml(ReviewSecondaryActions("xml-enabled-job"))

    assert "/batch/export/xml-enabled-job/xml/setup" in html
