from decimal import Decimal

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from customs_assistant.batch.decision_trace import build_packet_decision_trace
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentLinkApplicability,
    DocumentLinkScope,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationStatus,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingEvidenceBucket,
    TransportEvidence,
    ValuationEvidence,
)
from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, LinkDecision
from customs_assistant.batch.document_intelligence.models import (
    GoodsLineCandidate,
    SupportingFactReliability,
    supporting_evidence_bucket_for_field,
)
from customs_assistant.batch.origin import build_ocr_fields_from_context
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance


def test_goods_candidate_merge_preserves_same_description_distinct_invoice_rows() -> None:
    """Shipment candidate de-duplication cannot merge commercial invoice rows."""

    reconciler = DocumentReconciler()
    first = GoodsLineCandidate(
        description="Phosphoric acid 85.19%",
        quantity=13.3,
        unit="MT",
        value=10773,
        currency="USD",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                source_type="table",
                table_id="invoice-lines",
                row_number=1,
            )
        ],
    )
    second = first.model_copy(
        update={
            "quantity": 39.6,
            "value": 31086,
            "provenance": [
                EvidenceProvenance(
                    source_document="commercial_invoice.pdf",
                    source_type="table",
                    table_id="invoice-lines",
                    row_number=2,
                )
            ],
        },
        deep=True,
    )

    merged = reconciler._merge_goods_candidates([first, second])

    assert len(merged) == 2
    assert [(item.quantity, item.value) for item in merged] == [
        (13.3, 10773),
        (39.6, 31086),
    ]


def test_goods_candidate_merge_only_deduplicates_same_source_row_representation() -> None:
    """An exact duplicate representation is merged without erasing physical rows."""

    reconciler = DocumentReconciler()
    candidate = GoodsLineCandidate(
        description="Phosphoric acid 85.19%",
        quantity=13.3,
        unit="MT",
        value=10773,
        currency="USD",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        observation_ids=["obs-invoice-row-1"],
        provenance=[
            EvidenceProvenance(
                source_document="commercial_invoice.pdf",
                source_type="table",
                table_id="invoice-lines",
                row_number=1,
                observation_ids=["obs-invoice-row-1"],
            )
        ],
    )
    duplicate = candidate.model_copy(deep=True)
    other_row = candidate.model_copy(deep=True)
    other_row.provenance[0].row_number = 2
    other_row.observation_ids = ["obs-invoice-row-2"]
    other_row.provenance[0].observation_ids = ["obs-invoice-row-2"]

    merged = reconciler._merge_goods_candidates([candidate, duplicate, other_row])

    assert len(merged) == 2
    assert [item.provenance[0].row_number for item in merged] == [1, 2]


def test_set7_style_coas_create_no_commercial_goods_rows() -> None:
    """Five technical certificates cannot add rows to a five-grade invoice."""

    invoice_rows = "\n".join(
        f"| {index} | Expandable polystyrene {grade} | 20000 | KGM | 25000.00 | USD |"
        for index, grade in enumerate(("BF395M", "BF295", "BF215", "BF105", "BF85"), start=1)
    )
    documents = [
        DocumentInput(
            filename="commercial_invoice.pdf",
            file_id=1,
            is_primary=True,
            text=(
                "COMMERCIAL INVOICE\n"
                "Invoice No: SET7-SYNTHETIC\n"
                "| Line | Description | Quantity | Unit | Amount | Currency |\n"
                "| --- | --- | ---: | --- | ---: | --- |\n"
                f"{invoice_rows}\n"
                "Invoice Total USD 125000.00"
            ),
        )
    ]
    documents.extend(
        DocumentInput(
            filename=f"coa_{grade}.pdf",
            file_id=index + 1,
            text=(
                "CERTIFICATE OF ANALYSIS\n"
                f"Product: Expandable polystyrene {grade}\n"
                f"Batch No: MX-{grade}-0423\n"
                "TEST PARAMETER | SPECIFICATION | RESULT\n"
                "Residual monomer | max 0.10% | 0.04%\n"
                "Moisture | max 0.20% | 0.08%"
            ),
        )
        for index, grade in enumerate(("BF395M", "BF295", "BF215", "BF105", "BF85"), start=1)
    )

    bundle = DocumentReconciler().reconcile_documents(documents)

    assert len(bundle.declaration_facts.goods.lines) == 5
    assert len(bundle.primary_extraction_candidates()) == 5
    coa_documents = [
        document for document in bundle.documents if document.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS
    ]
    assert len(coa_documents) == 5
    assert all(document.role == DocumentRole.SUPPORTING_GOODS_DETAIL for document in coa_documents)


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

VEHICLE_ORIGINAL_INVOICE_TEXT = """
Bill to Party REBEL IMPEX 1 Belmeken Str, apt. 15 Contact: Daniel Angelov Tel: +359889557908 BULSTAT: 205472494
Ship to Party REBEL IMPEX 1 Belmeken Str, apt. 15 Contact: Daniel Angelov Tel: +359889557908 BULSTAT: 205472494
SELLER: 9378-6135 QUEBEC INC 4880 rue Berthlaume Pierrefonds, QC H9J3R9
Invoice Number : RA-E19061103 Invoice Date : 11.06.2019 Container N : GLDU7337000 Terms of Delivery : CIF Burgas Payment Terms : BL+150
ORIGINAL INVOICE
N Make Model Year VIN Details Amount CAD
1 Ford Fusion 2017 3FA6P0LU4HR371331 Accidented Vehicle for Export 2,100.00
2 Chevrolet Volt 2016 1G1RA6S53GU124758 Accidented Vehicle for Export 2,600.00
3 Can-Am Maverick 2017 3JBPVAP22HJ000513 Accidented Vehicle for Export 1,900.00
4 Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00
Subtotal 9,100.00 GST# 829358043 QST# 1219713246 Discount 0.00 Invoice Total, CAD 9,100.00
"""

VEHICLE_ORIGINAL_INVOICE_OCR_AMBIGUOUS_VIN_TEXT = VEHICLE_ORIGINAL_INVOICE_TEXT.replace(
    "3FA6P0LU4HR371331",
    "3FA6POLU4HR371331",
)

VEHICLE_ORIGINAL_INVOICE_MULTILINE_PARTY_TEXT = """
Bill to Party
REBEL IMPEX
1 Belmeken Str, apt. 15
Contact: Daniel Angelov
Tel: +359889557908
BULSTAT: 205472494
Ship to Party
REBEL IMPEX
1 Belmeken Str, apt. 15
Contact: Daniel Angelov
Tel: +359889557908
BULSTAT: 205472494
SELLER:
9378-6135 QUEBEC INC
4880 rue Berthlaume
Pierrefonds, QC H9J3R9
Invoice Number : RA-E19061103
Invoice Date : 11.06.2019
Container N : GLDU7337000
Terms of Delivery : CIF Burgas
Payment Terms : BL+150
ORIGINAL INVOICE
N Make Model Year VIN Details Amount CAD
1 Ford Fusion 2017 3FA6POLU4HR371331 Accidented Vehicle for Export 2,100.00
2 Chevrolet Volt 2016 1G1RA6S53GU124758 Accidented Vehicle for Export 2,600.00
3 Can-Am Maverick 2017 3JBPVAP22HJ000513 Accidented Vehicle for Export 1,900.00
4 Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00
Subtotal 9,100.00
Invoice Total, CAD 9,100.00
"""

BG_INVOICE_TEXT = """
Фактура
Номер на фактура: BG-1001
Дата на фактура: 12.05.2026
Продавач: София Експорт ООД
Купувач: Дунав Импорт ЕООД
Вносител: Дунав Импорт ЕООД
Описание: Пресни портокали
Количество: 100 кашона
Единична цена: 12.00 EUR
Обща сума: 1200.00 EUR
Бруто тегло: 980 kg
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


def test_reconciler_classifies_original_invoice_vehicle_table():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        VEHICLE_ORIGINAL_INVOICE_TEXT,
        filename="inv_1.pdf",
        source_type="ocr_verified",
    )

    document = bundle.documents[0]
    assert document.document_type == DocumentType.COMMERCIAL_INVOICE
    assert document.role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert document.confidence >= 0.8
    assert len(bundle.goods_candidates) == 4
    assert bundle.goods_candidates[0].description == ("Ford Fusion 2017 Accidented Vehicle for Export")
    assert bundle.goods_candidates[0].value == 2100.0
    assert bundle.goods_candidates[0].currency == "CAD"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "9,100.00 CAD"
    assert bundle.declaration_facts.transport.container_number is not None
    assert bundle.declaration_facts.transport.container_number.value == "GLDU7337000"
    assert bundle.declaration_facts.parties.seller is not None
    assert bundle.declaration_facts.parties.seller.value.startswith("9378-6135 QUEBEC INC")
    assert bundle.declaration_facts.parties.buyer is not None
    assert bundle.declaration_facts.parties.buyer.value.startswith("REBEL IMPEX")
    assert not str(bundle.declaration_facts.parties.buyer.value).startswith("Party ")


def test_reconciler_extracts_multiline_invoice_parties_from_mistral_ocr():
    """Mistral OCR often emits party labels and party values on separate lines."""

    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        VEHICLE_ORIGINAL_INVOICE_MULTILINE_PARTY_TEXT,
        filename="inv_1.pdf",
        source_type="mistral_ocr",
    )

    assert bundle.declaration_facts.parties.seller is not None
    assert bundle.declaration_facts.parties.seller.value == (
        "9378-6135 QUEBEC INC 4880 rue Berthlaume Pierrefonds, QC H9J3R9"
    )
    assert bundle.declaration_facts.parties.buyer is not None
    assert bundle.declaration_facts.parties.buyer.value == (
        "REBEL IMPEX 1 Belmeken Str, apt. 15 Contact: Daniel Angelov Tel: +359889557908 BULSTAT: 205472494"
    )
    assert len(bundle.goods_candidates) == 4
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "9,100.00 CAD"


def test_reconciler_extracts_huzur_invoice_counterparties_without_footer_noise():
    """Combined party labels should not leak label fragments or invoice footers."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        SHIPPER/EXPORTER
        HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
        DATE 09 FEB 2024 COMMERCIAL INVOICE NO
        CI-TR-24-064-2
        PLACE OF LOADING
        ISTANBUL/TURKEY
        CONSIGNEE / IMPORTER
        BULTEM LTD
        BG:126705405
        City Haskovo, bul.
        Bulgaria" 150, fl.5 PLACE OF DISCHARGE
        BULGARIA
        TERMS OF SALE
        FCA ISTANBUL WITH ATR
        QUANTITY (MT) DESCRIPTION UNIT PRICE EUR/MT TOTAL PRICE EUR
        22,50 PVC INOVYN 267RD EUR 920,00 EUR 20.700,00
        "WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT." TOTAL FCA EUR 20.700,00
        """,
        filename="commercial_invoice.pdf",
        source_type="mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.exporter is not None
    assert str(parties.exporter.value).startswith("HUZUR PLASTIK KIMYEVI")
    assert "COMMERCIAL INVOICE NO" not in str(parties.exporter.value)
    assert parties.importer is not None
    assert str(parties.importer.value).startswith("BULTEM LTD BG:126705405")
    assert "PLACE OF DISCHARGE" not in str(parties.importer.value)
    assert parties.buyer is not None
    assert str(parties.buyer.value).startswith("BULTEM LTD BG:126705405")
    assert "BE TRUE AND CORRECT" not in str(parties.buyer.value)
    assert parties.shipper is not None
    assert str(parties.shipper.value).startswith("HUZUR PLASTIK KIMYEVI")
    assert parties.consignee is not None
    assert str(parties.consignee.value).startswith("BULTEM LTD BG:126705405")


def test_reconciler_replaces_amount_like_buyer_and_trims_same_line_date():
    """Importer/consignee aliases should replace amount-like buyer fragments."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        SHIPPER/EXPORTER
        HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI MAHMUTBEY MH.
        TASOCAGI YOLU CD. No: 19/2 IC KAPI NO:11 34217 BAGCILAR / ISTANBUL DATE 09 FEB 2024
        COMMERCIAL INVOICE NO
        CI-TR-24-064-2
        CONSIGNEE / IMPORTER
        BULTEM LTD
        BG:126705405
        City Haskovo, bul.
        Bulgaria" 150, fl.5
        BUYER
        HD 485.68
        TERMS OF SALE
        FCA ISTANBUL WITH ATR
        QUANTITY (MT) DESCRIPTION UNIT PRICE EUR/MT TOTAL PRICE EUR
        22,50 PVC INOVYN 267RD EUR 920,00 EUR 20.700,00
        """,
        filename="commercial_invoice.pdf",
        source_type="mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert str(parties.seller.value).startswith("HUZUR PLASTIK KIMYEVI")
    assert "DATE" not in str(parties.seller.value)
    assert parties.buyer is not None
    assert str(parties.buyer.value).startswith("BULTEM LTD BG:126705405")
    assert "HD 485.68" not in str(parties.buyer.value)


def test_reconciler_extracts_invoice_to_and_from_party_lines():
    """Commercial invoices often address the buyer with TO: rather than Buyer:."""

    bundle = DocumentReconciler().reconcile_text(
        """
        # COMMERCIAL INVOICE
        INVOICE NO.: 200702-CY-B124
        DATE: AUG.10,2020
        FROM: Tomriz Kimya San. Ve Tic. A.S.
        TO: Buyer Ltd.
        DESCRIPTION OF GOODS QUANTITY UNIT PRICE AMOUNT
        PHOSPHORIC ACID 85% FOOD GRADE 13.3 MT
        """,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert "Tomriz Kimya" in str(parties.seller.value)
    assert parties.buyer is not None
    assert str(parties.buyer.value).startswith("Buyer Ltd")


def test_reconciler_extracts_two_column_packing_list_shipper_consignee():
    """Packing-list OCR often puts shipper and consignee in a two-column header table."""

    bundle = DocumentReconciler().reconcile_text(
        """
        PACKING LIST
        <table>
          <tr><td>SHIPPER</td><td>BUYER / CONSIGNEE</td></tr>
          <tr>
            <td>Tomriz Kimya San. Ve Tic. A.S. Istanbul Turkey</td>
            <td>Balkan Trade EOOD Varna Bulgaria</td>
          </tr>
        </table>
        COMMODITY DESCRIPTION NET WEIGHT GROSS WEIGHT
        PHOSPHORIC ACID 85% FOOD GRADE 52900 KGS 54838 KGS
        """,
        filename="PACKING LIST.pdf",
        source_type="synthetic_mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert "Tomriz Kimya" in str(parties.seller.value)
    assert "Balkan Trade" not in str(parties.seller.value)
    assert parties.buyer is not None
    assert "Balkan Trade EOOD" in str(parties.buyer.value)
    assert "Tomriz" not in str(parties.buyer.value)


def test_reconciler_extracts_space_aligned_seller_buyer_header():
    """Some invoices print SELLER and BUYER on one line with the names below."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        SELLER                          BUYER / CONSIGNEE
        Tomriz Kimya San. Ve Tic. A.S.  Balkan Trade EOOD
        Istanbul, Turkey                Varna, Bulgaria
        INVOICE NO.: 200702-CY-B124
        """,
        filename="commercial_invoice.pdf",
        source_type="synthetic_mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert "Tomriz Kimya" in str(parties.seller.value)
    assert "Balkan Trade" not in str(parties.seller.value)
    assert parties.buyer is not None
    assert "Balkan Trade EOOD" in str(parties.buyer.value)
    assert "Tomriz" not in str(parties.buyer.value)


def test_reconciler_extracts_messrs_as_invoice_buyer():
    """Older invoices address the buyer as MESSRS instead of Buyer."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        SELLER: Tomriz Kimya San. Ve Tic. A.S.
        MESSRS: Balkan Trade EOOD
        INVOICE NO.: CI-1
        """,
        filename="commercial_invoice.pdf",
        source_type="synthetic_mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert "Tomriz Kimya" in str(parties.seller.value)
    assert parties.buyer is not None
    assert "Balkan Trade EOOD" in str(parties.buyer.value)


def test_reconciler_extracts_turkish_efatura_seller_and_buyer_blocks():
    """Turkish e-fatura OCR usually exposes seller above SAYIN and buyer below it."""

    bundle = DocumentReconciler().reconcile_text(
        """
        HUZUR PLASTIK KIM.MAD.ITH.IHR.SAN.VE TIC.LTD.STI.
        TASOCAGI YOLU CD. BALANCE GUNESLI NO:19/2 IC KAPI NO:11
        34217 BAGCILAR / ISTANBUL
        VKN : 4640121690
        Ticaret Sicil No: 402922
        e-FATURA
        SAYIN
        BULTEM LTD
        BG:126705405 City Haskovo, bul. Bulgaria" 150, fl.5
        E-Posta: muhasebe@huzurplastik.com
        ETTN: 723B0DF3-2934-4182-B6A3-B496E2CD7E0E
        Fatura No: MUH2024000000408
        Fatura Tarihi: 08- 02- 2024
        Sıra No Malzeme / Hizmet Kodu Malzeme / Hizmet Açıklaması Miktar Birim Fiyat Malzeme / Hizmet Tutarı
        1 6105 PVC İNOVYN 267RD 22.500 KG 0,9200 EUR 20.700,00 EUR
        Mal / Hizmet Toplam Tutarı 20.700,00 EUR
        Vergiler Dahil Toplam Tutarı 20.700,00 EUR
        """,
        filename="e_faktura.pdf",
        source_type="mistral_ocr",
    )

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert str(parties.seller.value).startswith("HUZUR PLASTIK")
    assert "SAYIN" not in str(parties.seller.value)
    assert parties.buyer is not None
    assert str(parties.buyer.value).startswith("BULTEM LTD BG:126705405")
    assert "ETTN" not in str(parties.buyer.value)
    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "MUH2024000000408"


def test_reconciler_extracts_bulgarian_invoice_declaration_facts():
    """Bulgarian invoice labels should produce mandatory declaration facts."""

    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(BG_INVOICE_TEXT, filename="bg_invoice.pdf")

    document = bundle.documents[0]
    assert document.document_type == DocumentType.COMMERCIAL_INVOICE
    assert "bg" in document.applied_language_packs
    assert bundle.declaration_facts.parties.seller is not None
    assert bundle.declaration_facts.parties.seller.value == "София Експорт ООД"
    assert bundle.declaration_facts.parties.buyer is not None
    assert bundle.declaration_facts.parties.buyer.value == "Дунав Импорт ЕООД"
    assert bundle.declaration_facts.parties.importer is not None
    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "BG-1001"
    assert bundle.declaration_facts.invoice.invoice_date is not None
    invoice_date_value = bundle.declaration_facts.invoice.invoice_date.value
    assert invoice_date_value["raw_date"] == "12.05.2026"
    assert invoice_date_value["parsed_date"] == "2026-05-12"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "1200.00 EUR"
    assert bundle.declaration_facts.currencies.transaction_currency is not None
    assert bundle.declaration_facts.currencies.transaction_currency.value == "EUR"
    assert bundle.declaration_facts.packages.gross_weight is not None
    assert bundle.declaration_facts.packages.gross_weight.value == "980 KG"
    assert bundle.goods_candidates[0].description == "Пресни портокали"
    assert bundle.goods_candidates[0].provenance[0].line_number == 7
    assert bundle.declaration_facts.parties.seller.anchors[0].line_number == 4


@pytest.mark.parametrize(
    ("amount_line", "expected_amount", "expected_currency"),
    [
        ("Invoice Total CNY 12,345.67", "12,345.67 CNY", "CNY"),
        ("Invoice Total 120000 JPY", "120000 JPY", "JPY"),
        ("Invoice Total RUB 90 000,00", "90 000,00 RUB", "RUB"),
        ("Invoice Total ₹ 10,000.50", "10,000.50 INR", "INR"),
        ("Invoice Total ₴ 1 234,50", "1 234,50 UAH", "UAH"),
        ("Invoice Total ZAR 7,000.00", "7,000.00 ZAR", "ZAR"),
        ("Invoice Total NGN 10,500.00", "10,500.00 NGN", "NGN"),
        ("Invoice Total KES 12,000", "12,000 KES", "KES"),
        ("Invoice Total 1.234,56 BRL", "1.234,56 BRL", "BRL"),
        ("Invoice Total ARS 3,000.00", "3,000.00 ARS", "ARS"),
        ("Invoice Total CLP 50 000", "50 000 CLP", "CLP"),
        ("Invoice Total GTQ 800.00", "800.00 GTQ", "GTQ"),
        ("Invoice Total CRC 90,000.00", "90,000.00 CRC", "CRC"),
        ("Invoice Total XCD 1,500.00", "1,500.00 XCD", "XCD"),
    ],
)
def test_reconciler_extracts_global_currency_amount_patterns(
    amount_line: str,
    expected_amount: str,
    expected_currency: str,
):
    reconciler = DocumentReconciler()
    invoice_text = f"""
    Commercial Invoice
    Invoice Number: INV-GLOBAL-1
    Seller: Global Exporter
    Buyer: EU Importer
    Product Test widgets
    Quantity 1 pcs
    {amount_line}
    """

    bundle = reconciler.reconcile_text(invoice_text, filename="global_invoice.pdf")

    assert bundle.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == expected_amount
    assert bundle.declaration_facts.currencies.transaction_currency is not None
    assert bundle.declaration_facts.currencies.transaction_currency.value == expected_currency


def test_reconciler_avoids_ambiguous_currency_word_false_positive():
    reconciler = DocumentReconciler()

    assert reconciler._currency_from_text("Total ALL goods") is None
    assert reconciler._amount_text_from_line("Total ALL goods") is None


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


def test_reconciler_ignores_cmr_footer_when_rechnung_has_freight_signals():
    """Freight invoices often mention CMR only in legal footer text."""

    reconciler = DocumentReconciler()
    text = FREIGHT_INVOICE_TEXT + ("\nFür Beförderungsleistungen im internationalen Straßenverkehr die CMR.")

    bundle = reconciler.reconcile_text(text, filename="inv_4.pdf")

    assert bundle.documents[0].document_type == DocumentType.FREIGHT_INVOICE
    assert bundle.documents[0].role == DocumentRole.SUPPORTING_TRANSPORT


def test_reconciler_classifies_bill_of_landing_filename_as_bill_of_lading():
    """The common Bill_of_Landing filename must not fall through to freight invoice."""

    text = """
    OCEAN VESSEL: MSC OSCAR
    VOYAGE NUMBER: 024W
    PORT OF LOADING: SHANGHAI
    PORT OF DISCHARGE: VARNA
    FREIGHT PREPAID USD 1,250.00
    SHIPPER: ACME LTD
    CONSIGNEE: BALKAN POLYMERS AD
    CONTAINER NO: ABCD1234567
    """
    freight_named = DocumentReconciler().reconcile_text(
        text,
        filename="ocean_freight.pdf",
        source_type="synthetic_ocr",
    )
    landing_named = DocumentReconciler().reconcile_text(
        text,
        filename="Bill_of_Landing.pdf",
        source_type="synthetic_ocr",
    )

    assert freight_named.documents[0].document_type == DocumentType.FREIGHT_INVOICE
    assert landing_named.documents[0].document_type == DocumentType.BILL_OF_LADING
    assert landing_named.documents[0].role == DocumentRole.SUPPORTING_TRANSPORT
    assert landing_named.declaration_facts.transport.port_of_loading is not None
    assert landing_named.declaration_facts.transport.port_of_loading.value == "SHANGHAI"
    assert landing_named.declaration_facts.transport.port_of_discharge is not None
    assert landing_named.declaration_facts.transport.port_of_discharge.value == "VARNA"
    assert landing_named.declaration_facts.transport.voyage is not None
    assert landing_named.declaration_facts.transport.voyage.value == "024W"


def test_reconciler_extracts_invoice_header_table_number_and_date():
    """Mistral OCR can emit German invoice header labels and values as two rows."""

    bundle = DocumentReconciler().reconcile_text(
        """
        # RECHNUNG
        <table><tr><td>Belegnummer</td><td>Kundennummer</td><td>Belegdatum</td></tr>
        <tr><td>6041962</td><td>2102140</td><td>12.03.2019</td></tr></table>
        Fracht 1.850,00 EUR
        """,
        filename="inv_4.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "6041962"
    assert bundle.declaration_facts.invoice.invoice_date is not None
    assert bundle.declaration_facts.invoice.invoice_date.value["parsed_date"] == "2019-03-12"


def test_reconciler_extracts_tasper_invoice_header_parties_and_line_item():
    """Scanned invoice mini-tables and footer text should stay reviewable."""

    bundle = DocumentReconciler().reconcile_text(
        """
        TASPER PERLIT
        SAN. VE TIC. LTD. STI.
        Ruzgar Sk. A1 Blok 1 No:44 A Da:18
        34720 KADIKOY
        ISTANBUL / TURKIYE

        INVOICE
        Date
        29/11/2024
        Nr.
        M012024000000011

        Globulinks Ltd.
        5 Pozitano Str. 1301 Sofia, Bulgaria

        Description Unit Quantity Unit Price (Euro) Disc.(%) Total (Euro)
        Expanded Perlite kg 500,00 0,63 315,00

        540 kg Gross Weight
        500 kg Net Weight
        1 pallet only
        Only threehundredfifteen EURO

        PAYMENT CONDITIONS : Payment in Advance
        SHIPMENT CONDITIONS : Exworks
        """,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="ocr_verified",
    )

    invoice = bundle.declaration_facts.invoice
    assert invoice.invoice_number is not None
    assert invoice.invoice_number.value == "M012024000000011"
    assert invoice.invoice_date is not None
    assert invoice.invoice_date.value["parsed_date"] == "2024-11-29"

    parties = bundle.declaration_facts.parties
    assert parties.seller is not None
    assert str(parties.seller.value).startswith("TASPER PERLIT")
    assert parties.buyer is not None
    assert str(parties.buyer.value).startswith("Globulinks Ltd.")

    assert bundle.goods_candidates
    candidate = bundle.goods_candidates[0]
    assert candidate.description == "Expanded Perlite"
    assert candidate.quantity == 500.0
    assert candidate.unit is not None
    assert candidate.unit.casefold() == "kg"
    assert candidate.value == 315.0
    assert "SHIPMENT CONDITIONS" not in candidate.description
    assert "threehundredfifteen" not in candidate.description.casefold()
    assert [candidate.description for candidate in bundle.goods_candidates] == ["Expanded Perlite"]


def test_split_invoice_header_uses_label_anchored_number_not_date_fragment():
    """Split OCR headers should not use the date token as the invoice number."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        DATE 09 FEB 2024 COMMERCIAL INVOICE NO
        CI-TR-24-064-2
        PROFORMA INVOICE NO DETAILS:
        PI-TR-24-064
        TOTAL FCA EUR 20.700,00
        """,
        filename="commercial_invoice.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "CI-TR-24-064-2"


def test_date_like_invoice_number_is_valid_when_anchored_to_invoice_label():
    """Invoice IDs may legitimately contain date-shaped tokens."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice No: BG-I-05-05-2025
        Invoice Date: 06.05.2025
        Total EUR 1200.00
        """,
        filename="commercial_invoice.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "BG-I-05-05-2025"


def test_proforma_reference_does_not_override_commercial_invoice_number():
    """A pro-forma reference is retained as an alternative, not selected over CI number."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Pro-forma Invoice No: PI-TR-24-064
        Commercial Invoice No: CI-TR-24-064-2
        Invoice Date: 09 FEB 2024
        Total FCA EUR 20.700,00
        """,
        filename="commercial_invoice.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "CI-TR-24-064-2"
    assert any(str(fact.value) == "PI-TR-24-064" for fact in bundle.declaration_facts.alternatives)


def test_numeric_invoice_number_still_extracts_when_clearly_labelled():
    """Numeric invoice identifiers are valid when the field label is unambiguous."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Commercial Invoice
        Invoice Number: 6041962
        Invoice Date: 12.03.2019
        Total EUR 1850.00
        """,
        filename="numeric_invoice.pdf",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "6041962"


def test_reconciler_extracts_bulgarian_factura_table_rows_and_totals():
    """Bulgarian e-invoice table headers should populate the review grid."""

    bundle = DocumentReconciler().reconcile_text(
        """
        # ФАКТУРА
        № 0000000051
        от дата: 26/02/2017 г.
        Получател:
        Фирма 3
        Фирма издател:
        Демо Архив поинт
        <table><tr><th>№</th><th>Код</th><th>Наименование</th><th>МЕ</th><th>Кол-во</th><th>Цена</th><th>Стойност</th><th>ДДС %</th><th>Стойност ДДС</th><th>Обща стойност</th></tr><tr><td>1</td><td>001</td><td>Артикул 1</td><td>бр</td><td>4.00</td><td>650.00</td><td>2340.00</td><td>20.00</td><td>468.00</td><td>2808.00</td></tr><tr><td>2</td><td>004</td><td>Артикул 4</td><td>бр</td><td>1.00</td><td>120.00</td><td>120.00</td><td>20.00</td><td>24.00</td><td>144.00</td></tr></table>
        Стойност на сделката: 2460.00
        ДДС: 492.00
        Сума за плащане: 2952.00
        словом: две хиляди деветстотин петдесет и два лева
        """,
        filename="faktura.png",
    )

    assert bundle.declaration_facts.invoice.invoice_number is not None
    assert bundle.declaration_facts.invoice.invoice_number.value == "0000000051"
    assert bundle.declaration_facts.currencies.transaction_currency is not None
    assert bundle.declaration_facts.currencies.transaction_currency.value == "BGN"
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "2460.00 BGN"
    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "492.00 BGN"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "2952.00 BGN"
    assert len(bundle.goods_candidates) == 2
    assert bundle.goods_candidates[0].description == "Артикул 1"
    assert bundle.goods_candidates[0].quantity == 4.0
    assert bundle.goods_candidates[0].unit == "бр"
    assert bundle.goods_candidates[0].value == 2340.0


def test_reconciler_extracts_turkish_zero_kdv_without_postcode_tax():
    """Turkish KDV rows should populate tax without using address postcodes."""

    bundle = DocumentReconciler().reconcile_text(
        """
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
        """,
        filename="1_4.pdf",
    )

    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "22.176,00 EUR"
    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "0,00 EUR"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "22.176,00 EUR"


def test_reconciler_separates_freight_amounts_from_goods_value():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    freight_values = {fact.value for fact in bundle.valuation_evidence.freight_amounts}
    assert "1.850,00 EUR" in freight_values
    assert bundle.valuation_evidence.goods_value is None
    assert "commercial_invoice_value" in bundle.valuation_evidence.missing_fields
    assert "commercial_invoice_value" in bundle.missing_information


def test_reconciler_parses_ocr_currency_punctuation_and_thousands_for_freight():
    """OCR text such as 1.700.EURO should remain 1700 EUR, not 1.70."""

    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        """
        FATURA / Invoice
        NAVLUN BEDELI 1.700.EURO
        NAVLUN BEDELI 675.EURO
        TOPLAM 2.375.EURO
        """,
        filename="1_4.pdf",
        document_type_override=DocumentType.FREIGHT_INVOICE,
    )

    freight_values = {fact.value for fact in bundle.valuation_evidence.freight_amounts}
    assert reconciler._parse_decimal_amount("1.700") == 1700.0
    assert bundle.valuation_evidence.freight_amounts[0].value == "2.375 EUR"
    assert "1.700 EUR" in freight_values
    assert "675 EUR" in freight_values


def test_reconciler_treats_german_shipping_costs_as_freight_not_goods():
    """German Versandkosten rows are freight evidence, not goods lines."""

    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        """
        Rechnung
        Beschreibung Menge Stückpreis Zwischensumme
        STABILO Permanent-Marker ASIN B000TKHE8C 1 13,39 EUR
        Versandkosten 4,00 EUR 4,00 EUR
        Gesamtpreis 17,39 EUR
        """,
        filename="815_10dec_17_39_invoice.pdf",
    )

    assert "4,00 EUR" in {fact.value for fact in bundle.valuation_evidence.freight_amounts}
    assert not any("Versandkosten" in candidate.description for candidate in bundle.goods_candidates)


def test_reconciler_merges_wrapped_german_item_before_shipping_row():
    """Wrapped product rows should keep their own amount, not the shipping charge."""

    bundle = DocumentReconciler().reconcile_text(
        """
        Rechnung
        Rechnungsdetails
        Beschreibung Menge Stückpreis USt. % Stückpreis Zwischensumme
        STABILO - Permanent-Marker - Write-4-all - medium - 10er Pack - schwarz
        ASIN: B000TKHE8C 1 13,39 € 0% 13,39 € 13,39 €
        Versandkosten 4,00 € 4,00 € 4,00 €
        Gesamtpreis 17,39 €
        USt. % Zwischensumme USt.
        0% 17,39 € 0,00 €
        USt. Gesamt 17,39 € 0,00 €
        Zahlbetrag 17,39 €
        """,
        filename="815_10dec_17_39_invoice.pdf",
    )

    goods_rows = [candidate for candidate in bundle.goods_candidates if "STABILO" in candidate.description]
    assert len(goods_rows) == 1
    assert goods_rows[0].value == 13.39
    assert "ASIN" in goods_rows[0].description
    assert not any(candidate.value == 4.0 for candidate in bundle.goods_candidates)
    assert not any("Gesamtpreis" in candidate.description for candidate in bundle.goods_candidates)
    assert "4,00 EUR" in {fact.value for fact in bundle.valuation_evidence.freight_amounts}


def test_reconciler_uses_tax_column_for_zero_rate_german_vat_row():
    """A zero-rate VAT row should extract 0,00 EUR, not the taxable base."""

    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(
        """
        Rechnung
        Steuerfreie Lieferung - Vereinigtes Koenigreich Gesetzgebung VATA 1994, s.30
        USt. 0% 17,39 EUR 0,00 EUR
        Gesamtpreis 17,39 EUR
        """,
        filename="815_10dec_17_39_invoice.pdf",
    )

    assert bundle.declaration_facts.invoice.tax_amount is not None
    assert bundle.declaration_facts.invoice.tax_amount.value == "0,00 EUR"


def test_reconciler_creates_confirmation_request_for_support_doc_goods():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    assert len(bundle.confirmation_requests) == 1
    confirmation = bundle.confirmation_requests[0]
    assert confirmation.field_key == "goods.description"
    assert confirmation.proposed_value == "Zitrusfrüchte"
    assert confirmation.status == "pending"
    assert confirmation.evidence[0].provenance[0].source_document == "inv_4.pdf"


def test_reconciler_extraction_items_exclude_freight_invoice_goods_candidates():
    reconciler = DocumentReconciler()

    bundle = reconciler.reconcile_text(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")

    items = bundle.extraction_items()

    assert items == []
    assert bundle.primary_extraction_candidates()
    assert bundle.primary_extraction_candidates()[0].source_document_type == DocumentType.FREIGHT_INVOICE
    assert bundle.valuation_evidence.freight_amounts


def test_reconcile_documents_selects_primary_and_links_supporting_documents():
    reconciler = DocumentReconciler()
    commercial_invoice = """
    Commercial Invoice
    Order number: O11190300291-1
    Product Zitrusfrüchte
    Quantity 100 cartons
    Unit price 12.00 EUR
    Goods value 1.200,00 EUR
    """

    bundle = reconciler.reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=commercial_invoice,
                file_id=1,
                is_primary=True,
            ),
            DocumentInput(filename="freight_invoice.pdf", text=FREIGHT_INVOICE_TEXT, file_id=2),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert bundle.supporting_documents == ["freight_invoice.pdf"]
    link = bundle.entity_graph.approved_links()[0]
    assert link.source_entity_id == "upload:2"
    assert link.target_entity_id == "upload:1"
    assert link.scope == DocumentLinkScope.SHIPMENT.value
    assert DocumentEvidenceUse.TRANSPORT.value in link.usable_for
    assert DocumentEvidenceUse.VALUATION.value in link.usable_for
    assert {candidate.description for candidate in bundle.merged_goods_candidates} == {
        "Zitrusfrüchte",
    }
    assert bundle.transport_evidence.freight_amounts


def test_reconcile_documents_builds_supporting_document_evidence_store():
    """Supporting documents stay reviewable evidence without creating goods lines."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                file_id=11,
                text="""
                Commercial Invoice
                Invoice No CI-2026-431
                Seller: Synthetic Exporter Ltd
                Buyer: Synthetic Importer Ltd
                Product Citrus concentrate
                Quantity 100 cartons
                Goods value 1200.00 EUR
                Invoice Total 1200.00 EUR
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="packing_list.pdf",
                file_id=12,
                text="""
                Packing List
                Invoice No CI-2026-431
                Product Citrus concentrate
                Quantity 100 cartons
                Net Weight 950 kg
                Gross Weight 1000 kg
                """,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
            ),
            DocumentInput(
                filename="certificate_of_analysis.pdf",
                file_id=13,
                text="""
                Certificate of Analysis
                Invoice No CI-2026-431
                Product Citrus concentrate
                Composition: citrus solids 64 percent
                Brix 64
                """,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
            DocumentInput(
                filename="unrelated_certificate_of_analysis.pdf",
                file_id=14,
                text="""
                Certificate of Analysis
                Product Industrial resin pellets
                Composition: polyethylene 95 percent
                """,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
            DocumentInput(
                filename="service_invoice.pdf",
                file_id=15,
                text="""
                Service Invoice
                Customs representation service charge 150.00 EUR
                """,
                confirmed_document_type=DocumentType.SERVICE_INVOICE,
                confirmed_role=DocumentRole.IGNORE,
            ),
            DocumentInput(
                filename="customs_output.pdf",
                text="""
                Customs declaration comparison copy
                Commodity code 2009890000
                """,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.IGNORE,
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert [(item["description"], item["value"], item["currency"]) for item in bundle.extraction_items()] == [
        ("Citrus concentrate", 1200.0, "EUR")
    ]

    store = bundle.supporting_evidence_store
    assert set(store.buckets) == set(SupportingEvidenceBucket)

    quantity_items = store.items_for(SupportingEvidenceBucket.QUANTITY_WEIGHT)
    assert any(item.source_document == "packing_list.pdf" for item in quantity_items)
    assert all(not item.can_create_goods_line for item in quantity_items)
    assert any(
        item.kind == "goods_candidate" and item.source_document == "packing_list.pdf" and item.requires_review
        for item in quantity_items
    )

    analysis_items = store.items_for(SupportingEvidenceBucket.ANALYSIS_CLASSIFICATION)
    assert any(
        item.source_document == "certificate_of_analysis.pdf" and DocumentEvidenceUse.CLASSIFICATION in item.usable_for
        for item in analysis_items
    )
    unrelated_analysis_items = [
        item for item in analysis_items if item.source_document == "unrelated_certificate_of_analysis.pdf"
    ]
    assert unrelated_analysis_items
    assert all(
        item.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]
        and item.link_applicability
        in {
            DocumentLinkApplicability.NEEDS_REVIEW,
            DocumentLinkApplicability.UNLINKED,
        }
        for item in unrelated_analysis_items
    )

    service_items = store.items_for(SupportingEvidenceBucket.SERVICE_CHARGES)
    assert any(item.source_document == "service_invoice.pdf" for item in service_items)
    assert all(item.usable_for == [DocumentEvidenceUse.REVIEW_ONLY] for item in service_items)

    customs_items = store.items_for(SupportingEvidenceBucket.CUSTOMS_OUTPUT_COMPARISON)
    assert any(item.source_document == "customs_output.pdf" for item in customs_items)


def test_linked_service_invoice_charge_retains_valuation_field_use() -> None:
    """Linked service-invoice charge facts should not be downgraded by review-only document links."""

    primary = DocumentRecord(
        document_id="doc-primary",
        filename="commercial_invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    service = DocumentRecord(
        document_id="doc-service",
        filename="service_invoice.pdf",
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.IGNORE,
    )
    service_fact = DeclarationFact(
        key="valuation.service_charge",
        category=DeclarationFactCategory.INVOICE,
        value="150.00 EUR",
        confidence=0.91,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="service_invoice.pdf",
                source_document_id="doc-service",
                source_type=DocumentType.SERVICE_INVOICE.value,
                field_path="valuation.service_charge",
                excerpt="Customs representation service charge 150.00 EUR",
                page_number=1,
                confidence=0.91,
            )
        ],
    )
    service_bundle = DocumentBundle(
        bundle_id="service-charge",
        documents=[service],
        declaration_facts=DeclarationFactBundle(alternatives=[service_fact]),
    )

    store = DocumentReconciler()._build_supporting_evidence_store(
        [service_bundle],
        [primary, service],
        primary,
        [
            EntityGraphLink(
                link_id="service-to-primary",
                source_entity_id="doc-service",
                target_entity_id="doc-primary",
                link_type="same invoice reference; service charge evidence only",
                confidence=Decimal("1"),
                decision=LinkDecision.APPROVED,
                reviewer_command_id="review-service-link",
                usable_for=(DocumentEvidenceUse.REVIEW_ONLY.value,),
            )
        ],
    )

    charge_item = next(
        item
        for item in store.items_for(SupportingEvidenceBucket.SERVICE_CHARGES)
        if item.field_key == "valuation.service_charge"
    )
    assert charge_item.usable_for == [
        DocumentEvidenceUse.VALUATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert charge_item.reliability is SupportingFactReliability.AUTHORITATIVE_FOR_FIELD
    assert "Authoritative only for this field" in charge_item.use_explanation
    assert charge_item.can_create_goods_line is False


def test_carried_forward_service_invoice_charge_retains_valuation_field_use() -> None:
    """Linked carried-forward service charges recover field-level valuation use."""

    primary = DocumentRecord(
        document_id="doc-primary",
        filename="commercial_invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    service = DocumentRecord(
        document_id="doc-service",
        filename="service_invoice.pdf",
        document_type=DocumentType.SERVICE_INVOICE,
        role=DocumentRole.IGNORE,
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
    )
    child_store = SupportingDocumentEvidenceStore()
    child_store.add_item(
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.service_charge",
            source_document="service_invoice.pdf",
            source_document_id="doc-service",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value="150.00 EUR",
            excerpt="Customs representation service charge 150.00 EUR",
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            source_reliability_for_field="review_only",
            evidence_strength="audit_only",
            requires_review=True,
            can_create_goods_line=False,
        )
    )
    service_bundle = DocumentBundle(
        bundle_id="carried-forward-service-charge",
        documents=[service],
        supporting_evidence_store=child_store,
    )

    store = DocumentReconciler()._build_supporting_evidence_store(
        [service_bundle],
        [primary, service],
        primary,
        [
            EntityGraphLink(
                link_id="service-to-primary",
                source_entity_id="doc-service",
                target_entity_id="doc-primary",
                link_type="same invoice reference; service charge evidence only",
                confidence=Decimal("1"),
                decision=LinkDecision.APPROVED,
                reviewer_command_id="review-service-link",
                usable_for=(DocumentEvidenceUse.REVIEW_ONLY.value,),
            )
        ],
    )

    charge_item = next(
        item
        for item in store.items_for(SupportingEvidenceBucket.SERVICE_CHARGES)
        if item.field_key == "valuation.service_charge" and item.kind == "declaration_fact"
    )
    assert charge_item.usable_for == [
        DocumentEvidenceUse.VALUATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]
    assert charge_item.source_reliability_for_field == "low"
    assert charge_item.evidence_strength == "corroborating"
    assert charge_item.reliability is SupportingFactReliability.AUTHORITATIVE_FOR_FIELD
    assert charge_item.can_create_goods_line is False


def test_atr_value_heuristic_does_not_rebucket_goods_or_technical_values():
    """A.TR substring matches in goods text must not override evidence buckets."""

    assert (
        supporting_evidence_bucket_for_field(
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            "goods.candidate",
            value={"description": "matrix polymer"},
        )
        == SupportingEvidenceBucket.ANALYSIS_CLASSIFICATION
    )
    assert (
        supporting_evidence_bucket_for_field(
            DocumentType.PACKING_LIST,
            "goods.candidate",
            value={"description": "patrol spare parts"},
        )
        == SupportingEvidenceBucket.QUANTITY_WEIGHT
    )


def test_atr_value_heuristic_still_routes_movement_reference_fields():
    """A.TR references and A.TR documents stay in movement/free-circulation."""

    assert (
        supporting_evidence_bucket_for_field(
            DocumentType.CERTIFICATE_OF_ORIGIN,
            "origin.proof_type",
            value="A.TR",
        )
        == SupportingEvidenceBucket.MOVEMENT_FREE_CIRCULATION
    )
    assert (
        supporting_evidence_bucket_for_field(
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            "goods.candidate",
            value={"description": "matrix polymer"},
        )
        == SupportingEvidenceBucket.MOVEMENT_FREE_CIRCULATION
    )


def test_carried_document_record_values_refresh_after_metadata_override():
    """Carried child-store document records must not expose stale role metadata."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice No CI-2026-431
                Seller: Synthetic Exporter Ltd
                Buyer: Synthetic Importer Ltd
                Product Citrus concentrate
                Quantity 100 cartons
                Goods value 1200.00 EUR
                Invoice Total 1200.00 EUR
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="certificate_of_analysis.pdf",
                text="""
                Certificate of Analysis
                Invoice No CI-2026-431
                Product Citrus concentrate
                Composition: citrus solids 64 percent
                Brix 64
                """,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                confirmed_role=DocumentRole.IGNORE,
                reviewer_confirmed=True,
            ),
        ]
    )

    document_items = [
        item
        for item in bundle.supporting_evidence_store.all_items()
        if item.kind == "document_record" and item.source_document == "certificate_of_analysis.pdf"
    ]

    assert len(document_items) == 1
    assert document_items[0].source_role == DocumentRole.IGNORE
    assert document_items[0].value == {
        "document_type": DocumentType.CERTIFICATE_OF_ANALYSIS.value,
        "role": DocumentRole.IGNORE.value,
        "legal_function": "technical_quality_evidence",
    }


def test_reconcile_documents_preserves_downgraded_supporting_candidate_in_store():
    """Unconfirmed triage disagreements keep extracted support evidence reviewable."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice No CI-2026-431
                Seller: Synthetic Exporter Ltd
                Buyer: Synthetic Importer Ltd
                Product Citrus concentrate
                Quantity 100 cartons
                Goods value 1200.00 EUR
                Invoice Total 1200.00 EUR
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="packing_list.pdf",
                text="""
                Packing List
                Invoice No CI-2026-431
                Product Citrus concentrate
                Quantity 100 cartons
                Net Weight 950 kg
                Gross Weight 1000 kg
                """,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
                triage_disagreement_scope=["legal_use"],
                reviewer_confirmed=False,
            ),
        ]
    )

    assert not any(candidate.source_document_type == DocumentType.PACKING_LIST for candidate in bundle.goods_candidates)
    quantity_items = bundle.supporting_evidence_store.items_for(SupportingEvidenceBucket.QUANTITY_WEIGHT)
    downgraded_candidates = [
        item for item in quantity_items if item.kind == "goods_candidate" and item.source_document == "packing_list.pdf"
    ]
    assert downgraded_candidates
    assert all(item.usable_for == [DocumentEvidenceUse.REVIEW_ONLY] for item in downgraded_candidates)
    assert all(not item.can_create_goods_line for item in downgraded_candidates)


def test_transit_transport_facts_route_to_transport_supporting_evidence_bucket():
    """Transit movement facts should be discoverable through the transport bucket."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice No CI-2026-431
                Seller: Synthetic Exporter Ltd
                Buyer: Synthetic Importer Ltd
                Product Citrus concentrate
                Quantity 100 cartons
                Goods value 1200.00 EUR
                Invoice Total 1200.00 EUR
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="transit_declaration.pdf",
                text="""
                Transit Declaration
                Invoice No CI-2026-431
                Container N : GLDU7337000
                From: Istanbul
                To: Sofia
                """,
                confirmed_document_type=DocumentType.TRANSIT_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    transport_items = bundle.supporting_evidence_store.items_for(SupportingEvidenceBucket.TRANSPORT)
    assert any(
        item.source_document == "transit_declaration.pdf" and item.field_key == "transport.container_number"
        for item in transport_items
    )

    customs_items = bundle.supporting_evidence_store.items_for(SupportingEvidenceBucket.CUSTOMS_OUTPUT_COMPARISON)
    assert not any(
        item.source_document == "transit_declaration.pdf" and item.field_key.startswith("transport.")
        for item in customs_items
    )


def test_explicit_primary_selection_demotes_other_auto_primary_invoices():
    """A single reviewer-selected invoice should override auto primary roles."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="selected_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice No INV-1
                Product widgets
                Quantity 10 PCS
                Unit price 10.00 EUR
                Goods value 100.00 EUR
                """,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="auto_detected_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice No SUPPORT-1
                Product widgets support reference
                Quantity 10 PCS
                Unit price 10.00 EUR
                Goods value 100.00 EUR
                """,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=False,
            ),
        ]
    )

    assert bundle.primary_goods_document == "selected_invoice.pdf"
    roles_by_filename = {record.filename: record.role for record in bundle.documents}
    assert roles_by_filename == {
        "selected_invoice.pdf": DocumentRole.PRIMARY_GOODS_INVOICE,
        "auto_detected_invoice.pdf": DocumentRole.SUPPORTING_GOODS_DETAIL,
    }
    report = DocumentValidationEngine().validate(bundle)
    assert report.status is not DocumentValidationStatus.BLOCKED
    assert not any(issue.issue_id == "multiple_primary_goods_invoices" for issue in report.issues)


def test_ca03_tentative_upload_primary_does_not_override_later_invoice():
    """A first uploaded support document should not beat invoice evidence."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="analysis.pdf",
                text=(
                    "CERTIFICATE OF ANALYSIS\nProduct Widgets\nCountry of origin Turkey\nNo commercial values shown."
                ),
                tentative_primary=True,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-200\nInvoice Date 2026-05-01\n"
                    "Seller: Exporter Ltd\nBuyer: Importer Ltd\nIncoterms CIF Varna\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Widgets 10 PCS 10.00 EUR 100.00 EUR\nGoods value 100.00 EUR\n"
                    "Total amount 100.00 EUR"
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert bundle.primary_invoice_scope is not None
    assert bundle.primary_invoice_scope.selected_primary_document == "commercial_invoice.pdf"
    roles_by_filename = {record.filename: record.role for record in bundle.documents}
    assert roles_by_filename["analysis.pdf"] != DocumentRole.PRIMARY_GOODS_INVOICE


def test_triage002_single_strong_invoice_beats_weak_invoice_like_support_page():
    """A weak invoice-like support page must not block the strong goods invoice."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="invoice_reference_page.pdf",
                text=(
                    "INVOICE REFERENCES\nPACKING LIST\n"
                    "Related invoice INV-200\nCartons only\nNo commercial values shown."
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            ),
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-200\nInvoice Date 2026-05-01\n"
                    "Seller: Exporter Ltd\nBuyer: Importer Ltd\nIncoterms CIF Varna\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Widgets 10 PCS 10.00 EUR 100.00 EUR\nGoods value 100.00 EUR\n"
                    "Total amount 100.00 EUR"
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[2],
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    roles_by_filename = {record.filename: record.role for record in bundle.documents}
    assert roles_by_filename["invoice_reference_page.pdf"] != (DocumentRole.PRIMARY_GOODS_INVOICE)

    report = DocumentValidationEngine().validate(bundle)
    assert report.status is not DocumentValidationStatus.BLOCKED

    trace = build_packet_decision_trace(
        job_id="triage002-single-strong",
        status="complete",
        language="en",
        document_bundle=bundle,
        validation_report=report,
        outcome="complete",
    )
    candidates = {candidate.filename: candidate for candidate in trace.primary_invoice_candidates}

    assert candidates["commercial_invoice.pdf"].selected is True
    assert candidates["commercial_invoice.pdf"].selection_score is not None
    assert candidates["invoice_reference_page.pdf"].selection_score is not None
    assert (
        candidates["commercial_invoice.pdf"].selection_score > candidates["invoice_reference_page.pdf"].selection_score
    )
    assert "seller_buyer" in candidates["commercial_invoice.pdf"].decision_reason
    assert "rejected_weak_evidence" in candidates["invoice_reference_page.pdf"].decision_reason


def test_triage002_multiple_strong_invoice_candidates_block_for_review():
    """Multiple strong goods invoices should require reviewer selection."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice_a.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-A\nInvoice Date 2026-05-01\n"
                    "Seller: Exporter Ltd\nBuyer: Importer Ltd\nIncoterms CIF Varna\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Widgets 10 PCS 10.00 EUR 100.00 EUR\nGoods value 100.00 EUR\n"
                    "Total amount 100.00 EUR"
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            ),
            DocumentInput(
                filename="commercial_invoice_b.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-B\nInvoice Date 2026-05-02\n"
                    "Seller: Exporter Ltd\nBuyer: Importer Ltd\nIncoterms CIF Varna\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Gadgets 5 PCS 20.00 EUR 100.00 EUR\nGoods value 100.00 EUR\n"
                    "Total amount 100.00 EUR"
                ),
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[2],
            ),
        ]
    )

    assert bundle.primary_goods_document is None

    report = DocumentValidationEngine().validate(bundle)
    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(
        issue.issue_id == "multiple_primary_goods_invoices" and "Keep one primary invoice" in issue.suggested_action
        for issue in report.issues
    )

    trace = build_packet_decision_trace(
        job_id="triage002-multiple-strong",
        status="blocked_before_decision",
        language="en",
        document_bundle=bundle,
        validation_report=report,
        outcome="blocked",
    )

    assert len(trace.primary_invoice_candidates) == 2
    assert all(
        "rejected_competing_strong_candidate" in candidate.decision_reason
        for candidate in trace.primary_invoice_candidates
    )


def test_triage002_image_only_page_is_not_primary_invoice_candidate():
    """Image-only placeholders cannot become primary invoice candidates."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf#pages=8",
                text="[Page 8 image only. OCR returned no text.]",
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[8],
                page_source_summary="ocr",
                quality_warnings=["OCR returned no text."],
            )
        ]
    )
    report = DocumentValidationEngine().validate(bundle)
    trace = build_packet_decision_trace(
        job_id="triage002-image-only",
        status="blocked_before_decision",
        language="en",
        document_bundle=bundle,
        validation_report=report,
        outcome="blocked",
    )

    assert bundle.primary_goods_document is None
    assert trace.primary_invoice_candidates == []


def test_ca03_primary_scope_includes_credit_note_without_goods_line():
    """Same-parent credit notes should be scoped without creating declaration rows."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="COMMERCIAL INVOICE.pdf#pages=1",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No INV-300\nInvoice Date 2026-05-01\n"
                    "Seller: Exporter Ltd\nBuyer: Importer Ltd\nIncoterms CIF Varna\n"
                    "Description Quantity Unit Price Line Total\n"
                    "Widgets 10 PCS 10.00 EUR 100.00 EUR\nGoods value 100.00 EUR\n"
                    "Total amount 100.00 EUR"
                ),
                source_file_id=88,
                parent_filename="COMMERCIAL INVOICE.pdf",
                page_range=[1],
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="COMMERCIAL INVOICE.pdf#pages=2",
                text="CREDIT NOTE\nCredit note CN-1\nInvoice INV-300\nCredit amount 5.00 EUR",
                source_file_id=88,
                parent_filename="COMMERCIAL INVOICE.pdf",
                page_range=[2],
                confirmed_document_type=DocumentType.CREDIT_NOTE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert bundle.primary_goods_document == "COMMERCIAL INVOICE.pdf#pages=1"
    assert bundle.primary_invoice_scope is not None
    assert bundle.primary_invoice_scope.parent_filename == "COMMERCIAL INVOICE.pdf"
    assert [(segment.filename, segment.included_for) for segment in bundle.primary_invoice_scope.included_segments] == [
        ("COMMERCIAL INVOICE.pdf#pages=1", "primary_invoice"),
        ("COMMERCIAL INVOICE.pdf#pages=2", "valuation_adjustment"),
    ]

    source_document_types = {document.filename: document.document_type for document in bundle.documents}
    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types=source_document_types,
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(include_adjustments=False),
        document_links=bundle.document_links,
    )

    assert len(normalized.lines) == 1
    assert normalized.lines[0].description == "Widgets"


def test_ca03_selected_primary_without_goods_value_table_is_blocked():
    """A weak reviewer-selected invoice must not pass into decision processing."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="weak_invoice.pdf",
                text="COMMERCIAL INVOICE\nSeller: Exporter Ltd\nBuyer: Importer Ltd",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            )
        ]
    )

    assert bundle.primary_goods_document == "weak_invoice.pdf"
    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id == "primary_invoice_missing_goods_value_table" for issue in report.issues)


def test_reconcile_documents_marks_unrelated_support_documents_review_only():
    """Uploaded together is not enough to use a document as customs evidence."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="inv_1.pdf",
                file_id=21,
                text=VEHICLE_ORIGINAL_INVOICE_TEXT,
                is_primary=True,
            ),
            DocumentInput(filename="turkish_freight.pdf", text=FREIGHT_INVOICE_TEXT, file_id=22),
            DocumentInput(filename="orange_invoice.pdf", text=BG_INVOICE_TEXT, file_id=23),
            DocumentInput(
                filename="unrelated_bl.pdf",
                file_id=24,
                text=(
                    "BILL OF LADING\n"
                    "Shipper: OTHER SUPPLIER GMBH\n"
                    "Ocean vessel MSC ANYWHERE\n"
                    "NET WEIGHT : 24750.0000 KGS\n"
                    "GROSS WEIGHT : 25330.500 KGS\n"
                    "990 BAGS\n"
                ),
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert bundle.primary_goods_document == "inv_1.pdf"
    support_links = {
        link.source_entity_id: link
        for link in bundle.entity_graph.links
        if link.source_entity_id in {"upload:22", "upload:23"}
    }
    assert {source_id: link.decision.value for source_id, link in support_links.items()} == {
        "upload:22": "rejected",
        "upload:23": "rejected",
    }
    assert all(link.usable_for == (DocumentEvidenceUse.REVIEW_ONLY.value,) for link in support_links.values())

    bl_link = next(link for link in bundle.entity_graph.links if link.source_entity_id == "upload:24")
    assert bl_link.decision.value == "rejected"
    assert bl_link.usable_for == (DocumentEvidenceUse.REVIEW_ONLY.value,)
    net = bundle.declaration_facts.packages.net_weight
    if net is not None:
        assert "24750" not in str(net.value).replace(" ", "")
        assert "unrelated_bl.pdf" not in {anchor.source_document for anchor in net.anchors}
    vessel = bundle.declaration_facts.transport.vessel_or_vehicle
    if vessel is not None:
        assert "MSC" not in str(vessel.value).upper()
        assert "unrelated_bl.pdf" not in {anchor.source_document for anchor in vessel.anchors}

    scoped_context = bundle.origin_supporting_context_for_primary()
    assert scoped_context.get("country_of_dispatch") is None
    assert scoped_context.get("shipping_route") is None
    assert "Zitrus" not in str(scoped_context)
    assert any(
        "turkish_freight.pdf was not applied" in note for note in scoped_context["excluded_supporting_documents"]
    )


def test_reconcile_documents_extraction_items_use_only_primary_invoice():
    """Batch extraction rows come from the commercial invoice, not support docs."""

    main_invoice = """
    # ФАКТУРА
    № 0000000051
    от дата: 26/02/2017 г.
    Валута: BGN

    № Код Наименование МЕ Кол-во Цена Отст. % Отст. ст-т Стойност ДДС % Стойност ДДС Обща стойност
    1 001 Артикул 1 бр 4.00 650.00 10.00 65.0000 2340.00 20.00 468.00 2808.00
    2 004 Артикул 4 бр 1.00 120.00 0.00 0.0000 120.00 20.00 24.00 144.00
    3 005 Артикул 5 тон 1.25 300.00 20.00 60.0000 300.00 20.00 60.00 360.00
    4 006 Артикул 6 бр 2.00 80.00 0.00 0.0000 160.00 20.00 32.00 192.00

    Стойност на сделката: 2920.00
    Сума за плащане: 3504.00
    """
    support_doc = """
    Supporting document reference only
    Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00 CAD
    """

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="main_commercial_invoice.pdf",
                text=main_invoice,
                is_primary=True,
            ),
            DocumentInput(filename="supporting_reference.pdf", text=support_doc),
        ]
    )

    assert bundle.primary_goods_document == "main_commercial_invoice.pdf"
    assert not any(
        candidate.description == "Jeep Wrangler 2015 Accidented Vehicle for Export"
        for candidate in bundle.merged_goods_candidates
    )
    extraction_items = bundle.extraction_items()
    assert [(item["description"], item["value"], item["currency"]) for item in extraction_items] == [
        ("Артикул 1", 2340.0, "BGN"),
        ("Артикул 4", 120.0, "BGN"),
        ("Артикул 5", 300.0, "BGN"),
        ("Артикул 6", 160.0, "BGN"),
    ]
    assert all(item["extraction_confidence"] is not None for item in extraction_items)
    assert all(item["source_provenance"] for item in extraction_items)


def test_reconciler_extracts_origin_proof_and_direct_transport():
    reconciler = DocumentReconciler()
    origin_text = """
    Movement Certificate EUR.1
    Country of origin: Norway
    Country of dispatch: Norway
    Goods transported directly under a single transport document.
    Through bill of lading confirms no transshipment.
    """

    bundle = reconciler.reconcile_text(origin_text, filename="eur1.pdf")

    assert bundle.documents[0].document_type == DocumentType.PROOF_OF_ORIGIN
    assert bundle.origin_evidence.proof_type is not None
    assert bundle.origin_evidence.proof_type.value == "EUR.1"
    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "Norway"
    assert bundle.origin_evidence.dispatch_country is not None
    assert bundle.origin_evidence.dispatch_country.value == "Norway"
    assert len(bundle.transport_evidence.direct_transport_hints) == 2


def test_document_bundle_origin_context_feeds_existing_origin_bridge():
    reconciler = DocumentReconciler()
    origin_text = """
    Movement Certificate EUR.1
    Country of origin: Norway
    Country of dispatch: Norway
    Goods transported directly under a single transport document.
    """

    bundle = reconciler.reconcile_text(origin_text, filename="eur1.pdf")
    fields = build_ocr_fields_from_context(supporting_context=bundle.origin_supporting_context())

    assert fields.proof_type_detected == "EUR.1"
    assert fields.claimed_origin_country == "NO"
    assert fields.country_of_dispatch == "Norway"
    assert fields.direct_transport is True
    assert fields.direct_transport_evidence == ["Goods transported directly under a single transport document."]
    assert "Proof type detected: EUR.1" in fields.evidence
    assert "eur1.pdf line 2" in fields.citations


def test_reconciler_extracts_supplier_declaration_and_bom_components():
    reconciler = DocumentReconciler()
    supplier_text = """
    Long-term supplier declaration confirms EU preferential origin.
    BOM Component: Circuit board HS 8534.00 origin KR value EUR 22.50
    Input material: Electric motor HS code 8501.10 country CN 18%
    """

    bundle = reconciler.reconcile_text(supplier_text, filename="supplier_decl.pdf")
    context = bundle.origin_supporting_context()
    fields = build_ocr_fields_from_context(supporting_context=context)

    assert bundle.origin_evidence.supplier_declaration is not None
    assert len(bundle.origin_evidence.bom_facts) == 2
    assert fields.proof_type_detected == "LTSD"
    assert fields.bom_component_list is not None
    assert "853400" in fields.bom_component_list
    assert "850110" in fields.bom_component_list
    assert fields.input_hs_codes == ["853400", "850110"]


def test_document_evidence_panel_renders_review_contract():
    from app.pages.batch.fasthtml_routes import DocumentEvidencePanel

    set_lang("en")
    html = to_xml(DocumentEvidencePanel(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf")).lower()

    assert "verify data" in html
    assert "freight invoice" in html
    assert "supporting transport" in html
    assert "zitrusfrüchte" in html
    assert "1.850,00 eur" in html
    assert "origin evidence" in html
    assert "field_document_type" in html
    assert "field_goods_candidates" in html
    assert "field_origin_context" in html
    assert "commercial invoice value missing" not in html
    assert "vibe-doc-evidence-issue" not in html
    assert "field_goods_candidate_1" in html
    assert "field_goods_candidate_1_decision" in html
    assert "vibe-doc-line-grid" in html
    assert "vibe-doc-line-grid-row" in html


def test_document_evidence_panel_renders_excluded_support_notes():
    from app.pages.batch.fasthtml_routes import DocumentEvidencePanel

    set_lang("en")
    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="inv_1.pdf",
                file_id=31,
                text=VEHICLE_ORIGINAL_INVOICE_TEXT,
                is_primary=True,
            ),
            DocumentInput(filename="turkish_freight.pdf", text=FREIGHT_INVOICE_TEXT, file_id=32),
        ]
    )

    html = to_xml(
        DocumentEvidencePanel(
            VEHICLE_ORIGINAL_INVOICE_TEXT,
            filename="inv_1.pdf",
            evidence_bundle=bundle,
        )
    )

    assert "turkish_freight.pdf was not applied" not in html
    assert "no shared shipment reference" not in html
    assert "vibe-doc-evidence-issue" not in html


def test_document_evidence_panel_renders_original_invoice_as_invoice():
    from app.pages.batch.fasthtml_routes import DocumentEvidencePanel

    set_lang("en")
    html = to_xml(DocumentEvidencePanel(VEHICLE_ORIGINAL_INVOICE_TEXT, filename="inv_1.pdf")).lower()

    assert "commercial invoice" in html
    assert "primary goods invoice" in html
    assert "ford fusion 2017 accidented vehicle for export" in html
    assert "2,100.00 cad" in html
    assert "unknown document" not in html


def test_document_evidence_panel_keeps_vehicle_row_with_ocr_ambiguous_vin():
    """The OCR review cards should not drop rows with 0/O VIN ambiguity."""

    from app.pages.batch.fasthtml_routes import DocumentEvidencePanel

    set_lang("en")
    html = to_xml(
        DocumentEvidencePanel(
            VEHICLE_ORIGINAL_INVOICE_OCR_AMBIGUOUS_VIN_TEXT,
            filename="inv_1.pdf",
        )
    ).lower()

    assert html.count("vibe-doc-line-grid-row") == 4
    assert "ford fusion 2017 accidented vehicle for export" in html
    assert "2,100.00 cad" in html


def test_ocr_text_panel_refreshes_document_evidence_after_edits():
    from app.pages.batch.fasthtml_routes import OcrTextPanel

    set_lang("en")
    html = to_xml(OcrTextPanel(FREIGHT_INVOICE_TEXT, filename="inv_4.pdf", file_id=7)).lower()

    assert "document-evidence-panel" in html
    assert "document_filename" in html
    assert "document_file_id" in html
    assert "inv_4.pdf" in html
    assert 'value="7"' in html
    assert "/batch/document-evidence/preview" in html
    assert "refreshbatchdocumentevidence" in html
    assert "synchiddentext" in html
    assert "ocr-text-hidden" in html
    assert "vibe-ocr-source-drawer" not in html


def test_confirmed_batch_context_includes_all_available_ocr_documents():
    from app.main import (
        _build_verified_documents_context,
        _linked_supporting_verified_text,
        _primary_verified_invoice_text,
    )

    files = [
        {
            "id": 1,
            "filename": "commercial_invoice.pdf",
            "is_primary": True,
        },
        {
            "id": 2,
            "filename": "freight_invoice.pdf",
            "is_primary": False,
        },
    ]
    form = {
        "document_file_id": "2",
        "document_filename": "freight_invoice.pdf",
        "field_document_type": "Freight invoice",
        "field_document_role": "Supporting transport",
        "field_goods_candidate_1": "Zitrusfrüchte",
        "field_goods_candidate_1_decision": "ignore",
        "field_origin_context": '{"origin_certificates": [{"cert_type": "EUR.1"}]}',
        "field_review_state_json": (
            '{"1":{"field_document_type":"Commercial invoice",'
            '"field_document_role":"Primary goods invoice",'
            '"field_goods_candidate_1":"Fresh oranges corrected",'
            '"field_goods_candidate_1_value":"1300.0 EUR",'
            '"field_goods_candidate_1_decision":"use"}}'
        ),
    }
    primary_ocr = """
    <table>
    <tr><td>Product</td><td>Fresh oranges</td><td>1.200,00 EUR</td></tr>
    </table>
    """

    context, active_file_id, bundle = _build_verified_documents_context(
        files,
        form,
        FREIGHT_INVOICE_TEXT,
        {1: primary_ocr},
    )

    assert active_file_id == 2
    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert "--- commercial_invoice.pdf ---" in context
    assert "--- freight_invoice.pdf ---" in context
    assert "=== Shipment Evidence Bundle ===" in context
    assert "PRIMARY GOODS DOCUMENT: commercial_invoice.pdf" in context
    assert "Fresh oranges corrected" in context
    assert "GOODS CANDIDATE 1 VALUE: 1300.0 EUR" in context
    assert "<table>" not in context
    assert "GOODS CANDIDATE 1: Zitrusfrüchte" in context
    assert "GOODS CANDIDATE 1 DECISION: ignore" in context
    assert "ORIGIN CONTEXT:" not in context

    primary_text = _primary_verified_invoice_text(
        files,
        active_file_id=active_file_id,
        active_ocr_text=FREIGHT_INVOICE_TEXT,
        ocr_cache={1: primary_ocr},
        shipment_bundle=bundle,
    )

    assert "Fresh oranges" in primary_text
    assert "Zitrusfrüchte" not in primary_text

    linked_support_text = _linked_supporting_verified_text(
        files,
        active_file_id=active_file_id,
        active_ocr_text=FREIGHT_INVOICE_TEXT,
        ocr_cache={1: primary_ocr},
        shipment_bundle=bundle,
    )
    assert linked_support_text == ""
    scoped_context = bundle.origin_supporting_context_for_primary()
    assert scoped_context.get("country_of_dispatch") is None
    assert any(
        "freight_invoice.pdf was not applied" in note for note in scoped_context["excluded_supporting_documents"]
    )


def test_confirmed_batch_bundle_carries_origin_context_from_all_documents():
    from app.main import _build_verified_documents_context

    files = [
        {
            "id": 1,
            "filename": "commercial_invoice.pdf",
            "is_primary": True,
        },
        {
            "id": 2,
            "filename": "eur1.pdf",
            "is_primary": False,
        },
    ]
    primary_ocr = """
    Commercial Invoice
    Product Fresh oranges
    Quantity 100 cartons
    Unit price 12.00 EUR
    Goods value 1.200,00 EUR
    """
    origin_doc = """
    Movement Certificate EUR.1
    Country of origin: Norway
    Country of dispatch: Norway
    Goods transported directly under a single transport document.
    """

    context, active_file_id, bundle = _build_verified_documents_context(
        files,
        {"document_file_id": "1", "document_filename": "commercial_invoice.pdf"},
        primary_ocr,
        {2: origin_doc},
    )
    origin_context = bundle.origin_supporting_context()

    assert active_file_id == 1
    assert origin_context["claimed_origin_country"] == "Norway"
    assert origin_context["country_of_dispatch"] == "Norway"
    assert origin_context["origin_certificates"] == [
        {
            "cert_type": "EUR.1",
            "details": "Movement Certificate EUR.1",
            "citation": "eur1.pdf line 1",
        }
    ]
    assert "SHIPMENT ORIGIN PROOF: EUR.1" in context
    assert "SHIPMENT DIRECT TRANSPORT EVIDENCE:" in context


def test_reconcile_documents_uses_source_priority_across_bundle():
    """CI value, packing data, and proof-of-origin country merge by authority."""

    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_documents(
        [
            DocumentInput(
                filename="packing_list.pdf",
                text="""
                Packing List
                Product Widgets
                Package count: 20 cartons
                Gross weight: 100 KG
                Goods value 120.00 EUR
                """,
            ),
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Invoice Number: CI-1
                Invoice Date: 2026-05-26
                Product Widgets
                Package count: 10 cartons
                Goods value 100.00 EUR
                Country of origin: China
                """,
                is_primary=True,
            ),
            DocumentInput(
                filename="eur1.pdf",
                text="""
                Movement Certificate EUR.1
                Country of origin: Norway
                """,
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf"
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "100.00 EUR"
    assert bundle.declaration_facts.packages.package_count is not None
    assert bundle.declaration_facts.packages.package_count.value == "20"
    assert bundle.declaration_facts.countries.origin_country is not None
    assert bundle.declaration_facts.countries.origin_country.value == "Norway"
    assert "commercial_invoice_value" not in bundle.missing_information
    assert "commercial_invoice_value" not in bundle.valuation_evidence.missing_fields
    assert any(
        fact.key == "country.origin_country" and fact.value == "China" for fact in bundle.declaration_facts.alternatives
    )
    assert any(
        conflict.field_key == "country.origin_country" and "Norway" in conflict.values[0] and "China" in conflict.values
        for conflict in bundle.conflicts
    )


def test_reconcile_documents_source_priority_is_upload_order_invariant():
    """Shuffling documents does not change selected declaration facts."""

    import random

    documents = [
        DocumentInput(
            filename="commercial_invoice.pdf",
            text="""
            Commercial Invoice
            Product Widgets
            Goods value 100.00 EUR
            Country of origin: China
            """,
            is_primary=True,
        ),
        DocumentInput(
            filename="packing_list.pdf",
            text="""
            Packing List
            Product Widgets
            Goods value 120.00 EUR
            Package count: 20 cartons
            """,
        ),
        DocumentInput(
            filename="eur1.pdf",
            text="""
            Movement Certificate EUR.1
            Country of origin: Norway
            """,
        ),
    ]
    rng = random.Random(42)
    selected_values: set[tuple[str, str, str]] = set()

    for _ in range(100):
        shuffled = list(documents)
        rng.shuffle(shuffled)
        bundle = DocumentReconciler().reconcile_documents(shuffled)
        assert bundle.declaration_facts.invoice.goods_value is not None
        assert bundle.declaration_facts.packages.package_count is not None
        assert bundle.declaration_facts.countries.origin_country is not None
        selected_values.add(
            (
                str(bundle.declaration_facts.invoice.goods_value.value),
                str(bundle.declaration_facts.packages.package_count.value),
                str(bundle.declaration_facts.countries.origin_country.value),
            )
        )

    assert selected_values == {("100.00 EUR", "20", "Norway")}


def test_ca04_valuation_evidence_lists_are_source_gated() -> None:
    """Freight/insurance evidence lists keep only source-authoritative facts."""

    def fact(key: str, value: str, source_document: str) -> EvidenceFact:
        return EvidenceFact(
            key=key,
            value=value,
            label=key,
            confidence=0.9,
            material=True,
            provenance=[
                EvidenceProvenance(
                    source_document=source_document,
                    source_type="ocr",
                    field_path=key,
                    excerpt=f"{key}: {value}",
                    confidence=0.9,
                )
            ],
        )

    invoice_freight = fact("valuation.freight_amount", "1250.00 EUR", "invoice.pdf")
    freight_invoice = fact("valuation.freight_amount", "1280.00 EUR", "freight.pdf")
    invoice_insurance = fact("valuation.insurance_amount", "50240.00 USD", "invoice.pdf")
    insurance_certificate = fact(
        "valuation.insurance_amount",
        "21000000.00 USD",
        "insurance.pdf",
    )
    bundles = [
        DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
            valuation_evidence=ValuationEvidence(
                freight_amounts=[invoice_freight],
                insurance_amounts=[invoice_insurance],
            ),
            transport_evidence=TransportEvidence(freight_amounts=[invoice_freight]),
        ),
        DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="freight.pdf",
                    document_type=DocumentType.FREIGHT_INVOICE,
                    role=DocumentRole.SUPPORTING_TRANSPORT,
                )
            ],
            valuation_evidence=ValuationEvidence(freight_amounts=[freight_invoice]),
            transport_evidence=TransportEvidence(freight_amounts=[freight_invoice]),
        ),
        DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="insurance.pdf",
                    document_type=DocumentType.INSURANCE_CERTIFICATE,
                    role=DocumentRole.SUPPORTING_VALUATION,
                )
            ],
            valuation_evidence=ValuationEvidence(
                insurance_amounts=[insurance_certificate],
            ),
        ),
    ]

    reconciler = DocumentReconciler()

    valuation = reconciler._merge_valuation_evidence(bundles)
    transport = reconciler._merge_transport_evidence(bundles)

    assert [fact.value for fact in valuation.freight_amounts] == ["1280.00 EUR"]
    assert [fact.value for fact in transport.freight_amounts] == ["1280.00 EUR"]
    assert [fact.value for fact in valuation.insurance_amounts] == ["21000000.00 USD"]


def test_post_merge_missing_source_warnings_use_whole_bundle():
    """A primary invoice source suppresses support-document-only warnings."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="packing_list.pdf",
                text="Packing List\nProduct Widgets\nPackage count: 20 cartons",
            ),
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="Commercial Invoice\nProduct Widgets\nGoods value 100.00 EUR\nCountry of origin: China",
                is_primary=True,
            ),
        ]
    )

    warning_keys = {warning.field_key for warning in bundle.declaration_facts.missing_source_warnings}
    assert "document.primary_goods_document" not in warning_keys
    assert "invoice.goods_value" not in warning_keys
    assert "country.origin_country" not in warning_keys
