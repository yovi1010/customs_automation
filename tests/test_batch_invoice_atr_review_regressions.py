"""Regression tests for batch OCR invoice, A.TR, and segment review handling."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.main import (
    _build_verified_documents_context,
    _packet_review_bundle_correction_value,
    _shipment_has_confirmed_primary_invoice,
)
from app.pages.batch.fasthtml_routes import (
    ReviewSecondaryActions,
    _packet_queue_item_choices,
    _packet_review_checklist_label,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    normalize_declaration_lines,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    determine_declaration_origin_preference,
)
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_input_from_bundle,
    value_declaration_lines_from_bundle,
)
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentObjectExtractionAgent,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationEngine,
    build_packet_document_checklist,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    PacketDocumentChecklistStatus,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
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
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.document_intelligence.triage import DocumentTriageClassifier
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.config import get_config
from customs_assistant.core.models import (
    ConfidenceLevel,
    OriginEvidence,
    ValuationResult,
)
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from tests.batch_set1_helpers import hostalen_document_bundle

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


def test_set8_continuation_header_and_subtotal_are_not_goods_rows() -> None:
    """Repeated table structure remains evidence without inflating line count."""

    text = """
    COMMERCIAL INVOICE
    | Description | Quantity | Unit | Unit price USD | Amount USD |
    | --- | ---: | --- | ---: | ---: |
    | PHOSPHORIC ACID 85 PCT | 13.3 | MT | 810.00 | 10773.00 |
    | SUBTOTAL | | | | 10773.00 |
    | Description | Quantity | Unit | Unit price USD | Amount USD |
    | --- | ---: | --- | ---: | ---: |
    | PHOSPHORIC ACID 85 PCT | 39.6 | MT | 785.00 | 31086.00 |
    Invoice total USD 41859.00
    """

    bundle = DocumentReconciler().reconcile_text(
        text,
        filename="SET_8_continuation_invoice.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.invoice_line_extraction.candidates) == 2
    first, second = bundle.invoice_line_extraction.candidates
    assert first.candidate_id != second.candidate_id
    assert [candidate.quantity for candidate in (first, second)] == [13.3, 39.6]
    assert [candidate.unit_price for candidate in (first, second)] == [810.0, 785.0]
    assert all(
        candidate.provenance
        and candidate.provenance[0].source_document == "SET_8_continuation_invoice.pdf"
        and candidate.provenance[0].row_number is not None
        for candidate in (first, second)
    )
    assert sum(
        Decimal(str(candidate.value))
        for candidate in bundle.invoice_line_extraction.candidates
        if candidate.value is not None
    ) == Decimal("41859.00")
    assert all(
        "description" not in candidate.description.casefold()
        and "subtotal" not in candidate.description.casefold()
        for candidate in bundle.invoice_line_extraction.candidates
    )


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


SET4_COMMERCIAL_INVOICE_WITH_FOOTER_STAMP = """
<table><tr><td colspan="4">COMMERCIAL INVOICE</td></tr>
<tr><td>SHIPPER/EXPORTER<br/>HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI<br/>MAHMUTBEY MH. TASOCAGI YOLU CD. No: 19/2 IC KAPI NO:11 34217 BAGCILAR / ISTANBUL</td></tr>
<tr><td>CONSIGNEE / IMPORTER<br/>BULTEM LTD<br/>BG:126705405<br/>City Haskovo, bul. Bulgaria 150, fl.5</td></tr>
<tr><td>"WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT."</td><td>TOTAL FCA</td><td>EUR 20.250,00</td></tr></table>
HUZUR PLASTIK KIMYEVI MADDELER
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


SET4_CMR_FILLED_ENGLISH_BOXES = """
INTERNATIONAL CONSIGNMENT NOTE NO: CMR
1 Sender (name, adress, country)
PLASMAR PLASTIK VE KIMYA SAN VE DIS
FULYA MAH. BUYUKDERE CAD. ISTANBUL / TURKIYE
2 Consignee (name, adress, country)
SAIPOL LTD
98 GOSTE DELCHEV BLVD.BUSINES CENTER
068 BULGARIA SOFIA
SOFIA / BULGARIA
3 Place of delivery of the goods
SOFIA / BULGARIA
4 Place and Date of taking over the goods
ISTANBUL TURKIYE 12.02.2024
16 Carrier (name, adress, country)
RUYA TRANS ULUSLARASI NAKLIYAT VE DIS TICARET LTD.STI.
ISTANBUL
18 Carriers reservations and observations
34 HLB 912
"""


SET4_PACKING_LIST = """
PACKING LIST
SHIPPER/EXPORTER
HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
Mahmutbey, Istanbul TURKIYE
CONSIGNEE / IMPORTER
BULTEM LTD
BG:126705405
City Haskovo, bul. Bulgaria 150, fl.5
COMMODITY DESCRIPTION NET WEIGHT TOTAL GROSS WEIGHT
PVC INOVYN 267 22.500,00 KGS 22.840,00 KGS
HS CODE : 390410
SIGNED BY
"""


SET4_PACKING_LIST_LOG_TABLE = """
PACKING LIST
HUZUR PLASTIK HUZUR PLASTIK KIMYEVI MADDELER ITH.IHR.SAN VE TIC.LTD.STI. Mahmutbey
Mah.Taşocağı Yolu Cad.Balance Güneşli No:19/2 İç Kapı No:11 Bağcılar/İSTANBUL/TURKIYE
<table><tr><td>SHIPPER/EXPORTER<br/>HUZUR PLASTIK KIMYEVI MADDELER ITHALAT IHRACAT SANAYI VE TICARET LIMITED SIRKETI<br/>Mahmutbey Mah.Taşocağı Yolu Cad.Balance Güneşli No:19/2 İç Kapı No:11 Bağcılar/İSTANBUL</td><td>COMMERCIAL INVOICE NO<br/>CI-TR-24-064-2<br/>CONSIGNEE / IMPORTER<br/>BULTEM LTD<br/>BG:126705405<br/>City Haskovo, bul.<br/>Bulgaria 150, fl.5</td></tr></table>
COMMODITY DESCRIPTION NET WEIGHT TOTAL GROSS WEIGHT
PVC INOVYN 267 22.500,00 KGS 22.840,00 KGS
SIGNED BY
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


SET6_SPLIT_RATIO_INVOICE = """
COMMERCIAL INVOICE
13) Description of Goods
14) Quantity/unit
15) Unit-price
16) Amount
DELIVERY TERMS: CIF PORT OF VARNA, INCOTERMS 2010
Soap Noodles 80 / 20
(TFM 78%, Moisture 14%)
22.000 KGS
USD 0,85 /KGS
USD 18.700,00
TOTAL CIF PORT OF VARNA
USD 18.581,20
"""


SET6_DESCRIPTION_WEIGHT_AMOUNT_INVOICE = """
COMMERCIAL INVOICE
Invoice No AKK2020000000174
Invoice Date 22.04.2020
Country of origin Turkey
SOAP NOODLES 80/20 (TFM 78%, MOISTURE 14%)
NET WEIGHT 22.000 KGS
UNIT PRICE USD 0,85/KGS
TOTAL AMOUNT USD 18.700,00
"""


SET6_PACKING_LIST_WITH_RATIO = """
PACKING LIST
Exporter PAZARCIK GLISERIN VE SABUN SANAYI
Commodity Description Net Weight Gross Weight
Soap Noodles 80/20 (TFM 78%, Moisture 14%)
NET WEIGHT 22.000 KGS
GROSS WEIGHT 22.440 KGS
"""


SET6_PAYMENT_ORDER_WITH_COMMODITY_REFERENCE = """
PAYMENT ORDER
Invoice 5000011387
Commodity SOAP NOODLES 80/20
Terminal Handling Charge POD 195.00 EUR
Arkas service fee 25.00 EUR
Total 220.00 EUR
"""


SET6_MISTRAL_HTML_SOAP_INVOICE = """
COMMERCIAL INVOICE
Invoice No AKK2020000000174
Date 22.04.2020
Country of origin Turkey
USD IBAN : TR11 0000 0000 0000 0000 0000 01
EUR IBAN : TR22 0000 0000 0000 0000 0000 02
SWIFT : EXAMPLETXXX
<table>
<tr><th>Description</th><th>Quantity</th><th>Unit</th><th>Price(Usd)</th><th>Total Amount</th></tr>
<tr><td>Soap Noodles 80/20 (TFM 78%, Moisture 14%)<br/>Sea container loading (CIF Port of Varna)</td><td>22.000</td><td>KG</td><td>$0,85000</td><td>$18.700,00</td></tr>
<tr><td>Damage</td><td>132</td><td>Kg</td><td>$0,9000</td><td>$118,80</td></tr>
<tr><td></td><td></td><td></td><td>Credit Note DTD.<br/>28.04.2020</td><td>$118,80</td></tr>
<tr><td></td><td>22.000,00</td><td></td><td>Total CIF</td><td>$18.581,20</td></tr>
</table>
Amount Only : EighteenThousandFiveHundredEightyOneUSDollars%20
Quantity Only : 22 Bigbag 22.000,00 Net/Kgs 22.440,00 Gross/Kgs
"""


SET6_MISTRAL_HTML_SOAP_INVOICE_LIVE_ROW_VALUE = (
    SET6_MISTRAL_HTML_SOAP_INVOICE.replace("$18.700,00", "$16.700,00", 1)
    .replace("18.700,00 USD", "16.700,00 USD", 1)
)


def _set6_html_invoice_with_description(
    description_html: str,
    *,
    extra_rows: str = "",
) -> str:
    """Return a synthetic one-line SET_6-style invoice table."""

    return f"""
COMMERCIAL INVOICE
Invoice No AKK2020000000174
Date 22.04.2020
Country of origin Turkey
<table>
<tr><th>Description</th><th>Quantity</th><th>Unit</th><th>Price(Usd)</th><th>Total Amount</th></tr>
<tr><td>{description_html}</td><td>22.000</td><td>KG</td><td>$0,85000</td><td>$18.700,00</td></tr>
{extra_rows}
<tr><td></td><td>22.000,00</td><td></td><td>Total CIF</td><td>$18.581,20</td></tr>
</table>
"""


SET6_NOTIFICATION_LETTER_WITH_GOODS = """
Notificaiton Letter - Global Links
УВЕДОМИТЕЛНО ПИСМО
До митническо учреждение Варна
Относно: препращане на документи по контейнер
Приложение: Commercial Invoice AKK2020000000174 / Invoice date 22.04.2020
Стока: САПУНЕНА БАЗА ЗА ПРОИЗВОДСТВО НА ТОАЛЕТЕН САПУН
Контейнер: ABCD1234567
Моля документите да бъдат приети за обработка.
"""


SET6_IMAGE_ONLY_OCR_ARTIFACT = """
![img-0.jpeg](img-0.jpeg)

1
"""


SET5_COMMERCIAL_INVOICE = """
COMMERCIAL INVOICE
Seller HUZUR PLASTIK KIMYEVI MADDELER
Buyer BULTEM LTD, Bulgaria
DATE 11 MARCH 2024
COMMERCIAL INVOICE NO CI-TR-24-070
COUNTRY OF ORIGIN: BELGIUM
DELIVERY TERMS: FCA ISTANBUL, INCOTERMS 2020
TOTAL OF 18 BIGBAGS
NET WEIGHT : 22.500,00 KGS
GROSS WEIGHT: 22.840,00 KGS
Description of Goods Quantity/unit Unit-price Amount
PVC INOVYN 267RC 22,50 MT EUR 900,00 EUR 20.250,00
HS CODE : 390410
TOTAL FCA EUR 20.250,00
"""


SET5_COMMERCIAL_INVOICE_WITHOUT_QUANTITY = """
Seller Sanitized Exporter A.S., Turkiye
Buyer BULTEM LTD, Bulgaria
DATE 11 MARCH 2024
COMMERCIAL INVOICE NO CI-TR-24-070
COUNTRY OF ORIGIN: BELGIUM
DELIVERY TERMS: FCA ISTANBUL, INCOTERMS 2020
Description of Goods Amount
PVC INOVYN 267RC EUR 20.250,00
HS CODE : 390410
TOTAL FCA EUR 20.250,00
"""


SET5_WEAK_EFATURA = """
e-FATURA
Fatura No: MUH2024000000791
Fatura Tarihi: 11-03-2024
Mal / Hizmet Toplam Tutari 20.250,00 EUR
"""


SET5_EFATURA_GOODS = """
e-FATURA
Fatura No: MUH2024000000791
Fatura Tarihi: 11-03-2024
1 6105 PVC INOVYN 267RD 22.500 KG 0,9000 EUR 20.250,00 EUR GTIP Ihracat
390410000019
Mal / Hizmet Toplam Tutari 20.250,00 EUR
"""


SET5_FREIGHT_INVOICE = """
Freight invoice No 1900869527 / 12.03.2024
Transport service Turkey Arnavutkoy - Bulgaria Haskovo
Total 1.250,00 EUR
"""


SET5_ATR = """
A.TR MOVEMENT CERTIFICATE
Country of exportation TURKIYE
Country of destination BULGARIA
INVOICE NUMBER : CI-TR-24-070
DATE : 11-03-2024
"""


SET5_ORIGIN_CERTIFICATE = """
CERTIFICATE OF ORIGIN
3. Country of Origin
Belgium
"""


SET5_RULES_OF_ORIGIN_GUIDANCE = """
CERTIFICATE OF ORIGIN INSTRUCTIONS
RULES TO BE OBSERVED WHEN COMPLETING A CERTIFICATE OF ORIGIN
Country of origin means the country where goods were obtained.
This page is guidance only and not a certificate for the shipment.
"""


SET5_CARGO_ADMIN_DOCUMENT = """
CUSTOMS DECLARATION CARGO DETAILS
Description of goods PVC INOVYN 267RD
Amount EUR 20.250,00
GTIP 39041000
Temporary storage transit administrative document.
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
9 ZAR
1. Kolilerin markalari, numaralari, sayi ve cinsi; Mallarin tanimi
2. listed in the application and on the certificate must be preceded by an item number.
"""


ATR_INSTRUCTION_PAGE = """
A.TR MOVEMENT CERTIFICATE NOTES
ülkenin iç hukuk hükümleri ile uyumlu olmalıdır.
Belge Türkçe doldurulduğunda Topluluğun resmi dillerinden biri ile de doldurulur.
These instructions explain how the form shall be completed.
"""


class _Set5ValuationProvider:
    """Deterministic valuation provider that applies freight to the invoice value."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a Method A result using the prepared declaration valuation input."""

        _ = item_info
        valuation_input = IncotermPreprocessor().enrich(valuation_input)
        base_price = Decimal(str(getattr(valuation_input, "base_price")))
        additions = getattr(valuation_input, "additions")
        customs_value = (
            base_price
            + Decimal(str(additions.transport_to_border))
            + Decimal(str(additions.insurance))
        )
        return ValuationResult(
            transaction_value=base_price,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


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


def test_set6_split_ratio_invoice_row_keeps_product_grade() -> None:
    """Product grades like 80/20 must not be parsed as money."""

    bundle = DocumentReconciler().reconcile_text(
        SET6_SPLIT_RATIO_INVOICE,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert not any(candidate.value == 20.0 for candidate in bundle.goods_candidates)
    candidate = next(
        candidate
        for candidate in bundle.goods_candidates
        if "Soap Noodles 80 / 20" in candidate.description
    )
    assert "(TFM 78%, Moisture 14%)" in candidate.description
    assert candidate.quantity == 22000.0
    assert candidate.unit == "KGS"
    assert candidate.value == 18700.0
    assert candidate.currency == "USD"


def test_set6_invoice_description_weight_amount_extracts_single_goods_line() -> None:
    """A one-item invoice can state description, weight, and amount on separate lines."""

    bundle = DocumentReconciler().reconcile_text(
        SET6_DESCRIPTION_WEIGHT_AMOUNT_INVOICE,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(bundle.goods_candidates) == 1
    candidate = bundle.goods_candidates[0]
    assert candidate.description == "SOAP NOODLES 80/20 (TFM 78%, MOISTURE 14%)"
    assert candidate.quantity == 22000.0
    assert candidate.unit == "KGS"
    assert candidate.value == 18700.0
    assert candidate.currency == "USD"
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "18.700,00 USD"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "18.700,00 USD"


def test_set6_mistral_html_invoice_keeps_soap_row_and_ignores_bank_artifacts() -> None:
    """SET_6 OCR table logistics tails and bank lines must not block goods or USD."""

    auto_bundle = DocumentReconciler().reconcile_text(
        SET6_MISTRAL_HTML_SOAP_INVOICE,
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
    )
    assert auto_bundle.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert auto_bundle.documents[0].role == DocumentRole.PRIMARY_GOODS_INVOICE
    decision = DocumentTriageClassifier(llm_fallback_enabled=False)._deterministic_decision(
        SET6_MISTRAL_HTML_SOAP_INVOICE,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_ocr",
        page_number=1,
    )
    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.role == DocumentRole.PRIMARY_GOODS_INVOICE

    bundle = DocumentReconciler().reconcile_text(
        SET6_MISTRAL_HTML_SOAP_INVOICE,
        filename="COMMERCIAL INVOICE.pdf#pages=8",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    soap_candidates = [
        candidate
        for candidate in bundle.goods_candidates
        if "Soap Noodles 80/20" in candidate.description
    ]
    assert len(soap_candidates) == 1
    assert [candidate.description for candidate in bundle.goods_candidates] == [
        "Soap Noodles 80/20 (TFM 78%, Moisture 14%)"
    ]
    candidate = soap_candidates[0]
    assert candidate.description == "Soap Noodles 80/20 (TFM 78%, Moisture 14%)"
    assert candidate.quantity == 22000.0
    assert candidate.unit == "KG"
    assert candidate.value == 18700.0
    assert candidate.currency == "USD"

    assert bundle.declaration_facts.invoice.invoice_date is not None
    assert bundle.declaration_facts.invoice.invoice_date.value["parsed_date"] == "2020-04-22"
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.goods_value.value == "18.700,00 USD"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "18.581,20 USD"
    assert bundle.declaration_facts.currencies.transaction_currency is not None
    assert bundle.declaration_facts.currencies.transaction_currency.value == "USD"


@pytest.mark.parametrize(
    "logistics_tail",
    [
        "Sea container loading (CIF Port of Varna)",
        "Container loading",
        "Freight prepaid",
        "Shipping marks ABCD1234567",
        "CIF Port of Varna",
    ],
)
def test_set6_product_logistics_tails_are_trimmed_before_non_goods_gate(
    logistics_tail: str,
) -> None:
    """Product prefixes survive known logistics tails before non-goods filtering."""

    product = "Soap Noodles 80/20 (TFM 78%, Moisture 14%)"
    bundle = DocumentReconciler().reconcile_text(
        _set6_html_invoice_with_description(f"{product}<br/>{logistics_tail}"),
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [product]
    assert bundle.goods_candidates[0].quantity == 22000.0
    assert bundle.goods_candidates[0].value == 18700.0


def test_standalone_sea_container_loading_row_is_rejected() -> None:
    """Standalone logistics rows must not create duplicate declaration goods."""

    product = "Soap Noodles 80/20 (TFM 78%, Moisture 14%)"
    bundle = DocumentReconciler().reconcile_text(
        _set6_html_invoice_with_description(
            product,
            extra_rows=(
                "<tr><td>Sea container loading</td><td>1</td><td>PCS</td>"
                "<td>$20,00</td><td>$20,00</td></tr>"
            ),
        ),
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [product]


def test_plain_invoice_row_logistics_tail_is_trimmed_before_non_goods_gate() -> None:
    """Plain OCR rows also trim logistics tails before non-goods filtering."""

    product = "Synthetic detergent pellets"
    invoice_text = f"""
COMMERCIAL INVOICE
Description Quantity Unit Price Amount USD
{product} Shipping marks ABCD1234567 22000 KG 0.85 18700.00 USD
Invoice Total 18581.20 USD
"""

    bundle = DocumentReconciler().reconcile_text(
        invoice_text,
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [product]
    assert bundle.goods_candidates[0].value == 18700.0


def test_container_product_name_is_not_rejected_without_logistics_evidence() -> None:
    """Container mentions in a true product name are not broad-substring banned."""

    product = "Plastic storage container set"
    bundle = DocumentReconciler().reconcile_text(
        _set6_html_invoice_with_description(product),
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert [candidate.description for candidate in bundle.goods_candidates] == [product]


def test_set6_page_segments_preserve_html_invoice_table_for_goods_value() -> None:
    """Page segmentation must not strip OCR table markup before reconciliation."""

    triage = DocumentTriageResult(
        filename="COMMERCIAL INVOICE.pdf",
        groups=[
            DocumentTriageGroup(
                filename="COMMERCIAL INVOICE.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                needs_human_review=False,
            )
        ],
    )

    segments = build_document_page_segments(
        file_id=6,
        filename="COMMERCIAL INVOICE.pdf",
        full_text=SET6_MISTRAL_HTML_SOAP_INVOICE,
        page_texts=[SET6_MISTRAL_HTML_SOAP_INVOICE],
        triage_result=triage,
        file_is_primary=True,
        primary_file_selected_elsewhere=False,
    )

    assert "<table" in segments[0].text.casefold()
    assert len(segments[0].source_page_texts) == 1
    assert segments[0].source_page_texts[0].page_number == 1
    assert "<table" in segments[0].source_page_texts[0].raw_text.casefold()
    assert "<table" not in segments[0].source_page_texts[0].normalized_text.casefold()
    assert "Description Quantity Unit Price(Usd) Total Amount" in (
        segments[0].source_page_texts[0].normalized_text
    )
    assert len(segments[0].table_metadata) == 1
    assert segments[0].table_metadata[0].source_format == "html"
    assert segments[0].table_metadata[0].page_number == 1
    assert segments[0].table_metadata[0].row_count == 5
    assert segments[0].table_metadata[0].max_column_count == 5
    assert segments[0].table_metadata[0].cell_count == 25
    assert len(segments[0].table_metadata[0].checksum_sha256) == 64

    inputs = document_inputs_from_page_segments(segments)
    assert inputs[0].source_page_texts == segments[0].source_page_texts
    assert inputs[0].table_metadata == segments[0].table_metadata

    bundle = DocumentReconciler().reconcile_documents(inputs)
    assert bundle.primary_goods_document == "COMMERCIAL INVOICE.pdf#pages=1"
    assert [(candidate.description, candidate.quantity, candidate.unit, candidate.value, candidate.currency) for candidate in bundle.goods_candidates] == [
        (
            "Soap Noodles 80/20 (TFM 78%, Moisture 14%)",
            22000.0,
            "KG",
            18700.0,
            "USD",
        )
    ]


def test_set6_single_line_invoice_uses_total_amount_as_valuation_basis() -> None:
    """A single-line CIF invoice should value the line from the adjusted invoice total."""

    bundle = DocumentReconciler().reconcile_text(
        SET6_MISTRAL_HTML_SOAP_INVOICE_LIVE_ROW_VALUE,
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.goods_candidates[0].value == 16700.0
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "18.581,20 USD"

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(),
        document_links=bundle.document_links,
    )

    assert len(normalization.lines) == 1
    assert normalization.lines[0].value == "18.581,20 USD"
    assert normalization.lines[0].currency == "USD"

    valuation_input = declaration_valuation_input_from_bundle(
        normalization.lines,
        bundle,
        fallback_shipment_id="set6-single-line-cif",
    )

    assert valuation_input.lines[0].invoice_value == Decimal("18581.20")
    assert valuation_input.shipment.incoterm == "CIF"


def test_single_line_header_cif_invoice_uses_plain_total_as_valuation_basis() -> None:
    """Header-only CIF evidence should let a plain total value the single line."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No AKK2020000000174
        Invoice Date 22.04.2020
        Terms of Delivery: CIF Burgas
        Description Quantity Unit Price Amount
        Soap Noodles 80/20 (TFM 78%, Moisture 14%) 22000 KG 0.85 USD 16,700.00 USD
        Total 18,581.20 USD
        """,
        filename="COMMERCIAL INVOICE.pdf#pages=1",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.declaration_facts.incoterms.incoterm is not None
    assert bundle.declaration_facts.incoterms.incoterm.value == "CIF"
    assert bundle.declaration_facts.invoice.total_amount is not None
    assert bundle.declaration_facts.invoice.total_amount.value == "18,581.20 USD"

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(),
        document_links=bundle.document_links,
    )

    assert len(normalization.lines) == 1
    assert normalization.lines[0].value == "18,581.20 USD"

    valuation_input = declaration_valuation_input_from_bundle(
        normalization.lines,
        bundle,
        fallback_shipment_id="header-cif-plain-total",
    )

    assert valuation_input.lines[0].invoice_value == Decimal("18581.20")


def test_single_line_invoice_total_with_local_service_charge_keeps_goods_value() -> None:
    """Local/import service charges must not replace the goods row value."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No INV-LOCAL-1
        Invoice Date 2026-05-01
        Delivery terms FCA Istanbul
        Description Quantity Unit Price Amount
        Synthetic resin 100 KG 10.00 USD 1,000.00 USD
        Local import handling service 1 EA 50.00 USD 50.00 USD
        Net invoice total 1,050.00 USD
        """,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(
            include_adjustments=False
        ),
        document_links=bundle.document_links,
    )

    assert [line.description for line in normalization.lines] == ["Synthetic resin"]
    assert normalization.lines[0].value == "1000.0 USD"

    valuation_input = declaration_valuation_input_from_bundle(
        normalization.lines,
        bundle,
        fallback_shipment_id="service-charge-not-goods",
    )

    assert valuation_input.lines[0].invoice_value == Decimal("1000.00")


def test_header_cif_plain_total_with_service_charge_keeps_goods_value() -> None:
    """Header CIF evidence must not promote a service-inclusive plain total."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No INV-CIF-SERVICE-1
        Invoice Date 2026-05-01
        Terms of Delivery: CIF Burgas
        Description Quantity Unit Price Amount
        Synthetic resin 100 KG 10.00 USD 1,000.00 USD
        Local import handling service 1 EA 50.00 USD 50.00 USD
        Total 1,050.00 USD
        """,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(
            include_adjustments=False
        ),
        document_links=bundle.document_links,
    )

    assert [line.description for line in normalization.lines] == ["Synthetic resin"]
    assert normalization.lines[0].value == "1000.0 USD"

    valuation_input = declaration_valuation_input_from_bundle(
        normalization.lines,
        bundle,
        fallback_shipment_id="header-cif-service-charge",
    )

    assert valuation_input.lines[0].invoice_value == Decimal("1000.00")


def test_explicit_cif_total_with_service_charge_keeps_goods_value() -> None:
    """Explicit CIF total evidence must not reintroduce suppressed service charges."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        Invoice No INV-CIF-SERVICE-2
        Invoice Date 2026-05-01
        Terms of Delivery: CIF Burgas
        Description Quantity Unit Price Amount
        Synthetic resin 100 KG 10.00 USD 1,000.00 USD
        Local import handling service 1 EA 50.00 USD 50.00 USD
        Total CIF 1,050.00 USD
        """,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(
            include_adjustments=False
        ),
        document_links=bundle.document_links,
    )

    assert [line.description for line in normalization.lines] == ["Synthetic resin"]
    assert normalization.lines[0].value == "1000.0 USD"

    valuation_input = declaration_valuation_input_from_bundle(
        normalization.lines,
        bundle,
        fallback_shipment_id="explicit-cif-service-charge",
    )

    assert valuation_input.lines[0].invoice_value == Decimal("1000.00")


def test_set6_date_header_fragment_is_not_goods_candidate() -> None:
    """OCR date/header fragments such as DATE :04.2020 are not goods rows."""

    bundle = DocumentReconciler().reconcile_text(
        """
        COMMERCIAL INVOICE
        DATE :04.2020
        Description Quantity Unit Amount
        DATE :04.2020
        Soap Noodles 80/20 (TFM 78%, Moisture 14%) 22000 KG 16700.00 USD
        Total CIF 18581.20 USD
        """,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert not any(
        candidate.description.casefold().startswith("date")
        for candidate in bundle.goods_candidates
    )
    assert any(
        "soap noodles" in candidate.description.casefold()
        for candidate in bundle.goods_candidates
    )


def test_set6_currency_parser_rejects_bank_and_amount_words_artifacts() -> None:
    """IBAN/SWIFT and amount-in-words leftovers must not become valuation facts."""

    reconciler = DocumentReconciler()

    bank_line = "USD IBAN : TR11 0000 0000 0000 0000 0000 01 EUR IBAN : TR22 0000"
    assert reconciler._amount_text_from_line(bank_line) is None
    assert reconciler._currency_from_text(bank_line) is None
    assert reconciler._amount_text_from_line(
        "Amount Only : EighteenThousandFiveHundredEightyOneUSDollars%20"
    ) is None
    assert reconciler._amount_text_from_line("Soap Noodles 80/20 USD") is None
    assert reconciler._amount_text_from_line("USD Soap Noodles 80 / 20") is None
    assert reconciler._currency_from_text("Soap Noodles 80/20 USD") is None
    assert reconciler._currency_from_text("USD Soap Noodles 80 / 20") is None
    assert reconciler._amount_text_from_line("Soap Noodles 80/1000 USD") is None
    assert reconciler._amount_text_from_line("USD Soap Noodles 80 / 1000") is None
    assert reconciler._currency_from_text("Soap Noodles 80/1000 USD") is None
    assert reconciler._currency_from_text("USD Soap Noodles 80 / 1000") is None
    assert reconciler._amount_text_from_line("Blend 5/95 USD") is None
    assert reconciler._amount_text_from_line("Grade 1/2 USD") is None
    assert reconciler._currency_from_text("Blend 5 / 95 USD") is None
    assert reconciler._currency_from_text("Grade 1 / 2 USD") is None
    assert reconciler._amount_text_from_line("Blend 12.5/87.5 USD") is None
    assert reconciler._amount_text_from_line("Blend 12,5/87,5 USD") is None
    assert reconciler._currency_from_text("Blend 12.5 / 87.5 USD") is None
    assert reconciler._currency_from_text("Blend 12,5 / 87,5 USD") is None
    assert reconciler._amount_text_from_line("Blend 1/500 USD") is None
    assert reconciler._currency_from_text("Blend 1 / 500 USD") is None
    assert reconciler._amount_text_from_line("Blend 10/500 USD") is None
    assert reconciler._currency_from_text("Blend 10 / 500 USD") is None
    assert reconciler._amount_text_from_line("10/500 USD") is None
    assert reconciler._currency_from_text("10/500 USD") is None
    assert reconciler._amount_text_from_line("1 Soap Noodles 80/20 USD") is None
    assert reconciler._currency_from_text("1 Soap Noodles 80/20 USD") is None
    assert reconciler._amount_text_from_line("Soap Noodles 80/20 USD 22000 KG") is None
    assert reconciler._currency_from_text("Soap Noodles 80/20 USD 22000 KG") is None
    ratio_with_line_amount = "Soap Noodles 80/20 USD 22000 KG 16700.00"
    assert reconciler._amount_text_from_line(ratio_with_line_amount) == "16700.00 USD"
    assert reconciler._currency_from_text(ratio_with_line_amount) == "USD"

    valid_line = "Total CIF $18.581,20"
    assert reconciler._amount_text_from_line(valid_line) == "18.581,20 USD"
    assert reconciler._currency_from_text(valid_line) == "USD"
    slash_separator_line = "Goods value / 18.581,20 USD"
    assert reconciler._amount_text_from_line(slash_separator_line) == "18.581,20 USD"
    assert reconciler._currency_from_text(slash_separator_line) == "USD"
    numbered_separator_line = "Goods value 1 / 18.581,20 USD"
    assert reconciler._amount_text_from_line(numbered_separator_line) == "18.581,20 USD"
    assert reconciler._currency_from_text(numbered_separator_line) == "USD"
    bare_numbered_separator_line = "1 / 18.581,20 USD"
    assert reconciler._amount_text_from_line(bare_numbered_separator_line) == "18.581,20 USD"
    assert reconciler._currency_from_text(bare_numbered_separator_line) == "USD"
    whole_number_separator_line = "1 / 18581 USD"
    assert reconciler._amount_text_from_line(whole_number_separator_line) == "18581 USD"
    assert reconciler._currency_from_text(whole_number_separator_line) == "USD"
    small_integer_separator_line = "1 / 500 USD"
    assert reconciler._amount_text_from_line(small_integer_separator_line) == "500 USD"
    assert reconciler._currency_from_text(small_integer_separator_line) == "USD"
    multi_digit_separator_line = "10 / 500 USD"
    assert reconciler._amount_text_from_line(multi_digit_separator_line) == "500 USD"
    assert reconciler._currency_from_text(multi_digit_separator_line) == "USD"
    triple_digit_separator_line = "100 / 500 USD"
    assert reconciler._amount_text_from_line(triple_digit_separator_line) == "500 USD"
    assert reconciler._currency_from_text(triple_digit_separator_line) == "USD"
    grouped_integer_separator_line = "Goods value 1 / 18,581 USD"
    assert reconciler._amount_text_from_line(grouped_integer_separator_line) == "18,581 USD"
    assert reconciler._currency_from_text(grouped_integer_separator_line) == "USD"
    eur_per_unit_line = "Unit price EUR 20 / 100 kg"
    assert reconciler._amount_text_from_line(eur_per_unit_line) == "20 EUR"
    assert reconciler._currency_from_text(eur_per_unit_line) == "EUR"
    usd_per_unit_line = "Unit price USD 50 / 1000 pcs"
    assert reconciler._amount_text_from_line(usd_per_unit_line) == "50 USD"
    assert reconciler._currency_from_text(usd_per_unit_line) == "USD"
    suffix_eur_per_unit_line = "Unit price 20 EUR / 100 kg"
    assert reconciler._amount_text_from_line(suffix_eur_per_unit_line) == "20 EUR"
    assert reconciler._currency_from_text(suffix_eur_per_unit_line) == "EUR"
    suffix_usd_per_unit_line = "Unit price 50 USD / 1000 pcs"
    assert reconciler._amount_text_from_line(suffix_usd_per_unit_line) == "50 USD"
    assert reconciler._currency_from_text(suffix_usd_per_unit_line) == "USD"
    compact_suffix_per_unit_line = "Unit price 50USD/1000pcs"
    assert reconciler._amount_text_from_line(compact_suffix_per_unit_line) == "50 USD"
    assert reconciler._currency_from_text(compact_suffix_per_unit_line) == "USD"
    pound_per_unit_line = "Unit price USD 50 / 100 lbs"
    assert reconciler._amount_text_from_line(pound_per_unit_line) == "50 USD"
    assert reconciler._currency_from_text(pound_per_unit_line) == "USD"
    suffix_pound_per_unit_line = "Unit price 50 USD / 100 lb"
    assert reconciler._amount_text_from_line(suffix_pound_per_unit_line) == "50 USD"
    assert reconciler._currency_from_text(suffix_pound_per_unit_line) == "USD"
    carton_per_unit_line = "Unit price USD 20 / 100 cartons"
    assert reconciler._amount_text_from_line(carton_per_unit_line) == "20 USD"
    assert reconciler._currency_from_text(carton_per_unit_line) == "USD"
    box_per_unit_line = "Unit price USD 20 / 100 boxes"
    assert reconciler._amount_text_from_line(box_per_unit_line) == "20 USD"
    assert reconciler._currency_from_text(box_per_unit_line) == "USD"


def test_set6_notification_letter_is_ignored_for_goods_extraction_and_triage() -> None:
    """Notification letters can mention goods but are not declaration goods sources."""

    bundle = DocumentReconciler().reconcile_text(
        SET6_NOTIFICATION_LETTER_WITH_GOODS,
        filename="Notificaiton Letter - Глобъл Линкс.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.OTHER,
    )

    assert bundle.goods_candidates == []
    assert bundle.declaration_facts.goods.lines == []

    decision = DocumentTriageClassifier(llm_fallback_enabled=False)._deterministic_decision(
        SET6_NOTIFICATION_LETTER_WITH_GOODS,
        filename="Notificaiton Letter - Глобъл Линкс.pdf",
        source_type="synthetic_ocr",
        page_number=None,
    )
    assert decision.document_type == DocumentType.OTHER
    assert decision.role == DocumentRole.IGNORE
    assert decision.recommended_extraction_profile.value == "ignore"


def test_set6_image_only_page_is_ignored_before_llm_triage() -> None:
    """Image placeholders and page numbers must not become invoice segments."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=True)

    decision = classifier._deterministic_decision(
        SET6_IMAGE_ONLY_OCR_ARTIFACT,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_ocr",
        page_number=8,
    )

    assert decision.document_type == DocumentType.OTHER
    assert decision.role == DocumentRole.IGNORE
    assert decision.recommended_extraction_profile.value == "ignore"
    assert decision.needs_human_review is True
    assert "ocr_text_missing" in decision.missing_signals
    assert classifier._should_use_llm(SET6_IMAGE_ONLY_OCR_ARTIFACT, decision) is False


def test_set6_packing_list_ratio_does_not_emit_value_or_zar() -> None:
    """Packing-list product ratios and Turkish names must not become ZAR values."""

    bundle = DocumentReconciler().reconcile_text(
        SET6_PACKING_LIST_WITH_RATIO,
        filename="packing_list.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    assert DocumentReconciler()._currency_from_text(SET6_PACKING_LIST_WITH_RATIO) is None
    assert not any(candidate.currency == "ZAR" for candidate in bundle.goods_candidates)
    assert not any(candidate.value == 20.0 for candidate in bundle.goods_candidates)
    assert not any(candidate.description.casefold() in {"net", "gross"} for candidate in bundle.goods_candidates)


def test_payment_and_service_documents_do_not_emit_goods_candidates() -> None:
    """Service/payment documents may mention commodities but are not goods invoices."""

    for document_type in (DocumentType.PAYMENT_ORDER, DocumentType.SERVICE_INVOICE):
        bundle = DocumentReconciler().reconcile_text(
            SET6_PAYMENT_ORDER_WITH_COMMODITY_REFERENCE,
            filename=f"{document_type.value}.pdf",
            source_type="synthetic_ocr",
            document_type_override=document_type,
        )

        assert bundle.goods_candidates == []
        assert bundle.declaration_facts.goods.lines == []


def test_set5_selected_file_resolves_after_triage_against_competing_invoice() -> None:
    """A valid selected upload is preserved after post-triage eligibility checks."""

    triage = DocumentTriageResult(
        filename="commercial_invoice.pdf",
        groups=[
            DocumentTriageGroup(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                needs_human_review=False,
            )
        ],
    )

    segments = build_document_page_segments(
        file_id=51,
        filename="commercial_invoice.pdf",
        full_text=SET5_COMMERCIAL_INVOICE,
        page_texts=[SET5_COMMERCIAL_INVOICE],
        triage_result=triage,
        file_is_primary=True,
        primary_file_selected_elsewhere=False,
    )

    assert segments[0].is_primary is False
    assert segments[0].tentative_primary is True

    bundle = DocumentReconciler().reconcile_documents(
        [
            *document_inputs_from_page_segments(segments),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET5_EFATURA_GOODS,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
        ]
    )

    assert bundle.primary_goods_document == "commercial_invoice.pdf#pages=1"
    assert "commercial_invoice_value" not in bundle.missing_information


def test_set5_competing_commercial_invoices_without_explicit_primary_need_review() -> None:
    """Two commercial invoices must not be silently resolved by score alone."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET5_WEAK_EFATURA,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
        ]
    )

    assert bundle.primary_goods_document is None
    assert "commercial_invoice_value" in bundle.missing_information


def test_set5_shipment_context_lines_do_not_become_goods_candidates() -> None:
    """Bare shipment context must not become split-form goods descriptions."""

    bundle = DocumentReconciler().reconcile_text(
        SET5_COMMERCIAL_INVOICE,
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert not any(
        candidate.description.casefold().startswith(("incoterm", "dispatch country"))
        for candidate in bundle.goods_candidates
    )
    assert not any(
        line.description is not None
        and str(line.description.value).casefold().startswith(
            ("incoterm", "dispatch country")
        )
        for line in bundle.declaration_facts.goods.lines
    )


def test_set5_unconfirmed_triage_disagreement_stays_review_only() -> None:
    """Guidance/admin documents with material triage disagreement need reviewer confirmation."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="origin_certificate.pdf",
                text=SET5_ORIGIN_CERTIFICATE,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="rules_of_origin.pdf",
                text=SET5_RULES_OF_ORIGIN_GUIDANCE,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                triage_disagreement_scope=["family", "role", "legal_use"],
            ),
            DocumentInput(
                filename="cargo_details.pdf",
                text=SET5_CARGO_ADMIN_DOCUMENT,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                triage_disagreement_scope=["family", "role", "legal_use"],
            ),
        ]
    )

    blocked_sources = {"rules_of_origin.pdf", "cargo_details.pdf"}
    assert all(
        all(provenance.source_document not in blocked_sources for provenance in candidate.provenance)
        for candidate in bundle.goods_candidates
    )
    assert all(
        all(
            anchor.source_document not in blocked_sources
            for fact in line.facts()
            for anchor in fact.anchors
        )
        for line in bundle.declaration_facts.goods.lines
    )

    checklist = build_packet_document_checklist(
        bundle,
        expected_document_keys=["origin_proof", "customs_declaration"],
    )
    origin_proof = next(item for item in checklist.items if item.key == "origin_proof")
    customs_declaration = next(item for item in checklist.items if item.key == "customs_declaration")

    assert origin_proof.status is PacketDocumentChecklistStatus.PRESENT
    assert origin_proof.document_refs == ["origin_certificate.pdf"]
    assert customs_declaration.status is PacketDocumentChecklistStatus.MISSING
    assert customs_declaration.document_refs == []

    validation = DocumentValidationEngine().validate(
        bundle,
        expected_document_keys=["origin_proof", "customs_declaration"],
    )
    assert any(issue.issue_id == "triage_disagreement:rules_of_origin.pdf" for issue in validation.issues)
    assert any(issue.issue_id == "triage_disagreement:cargo_details.pdf" for issue in validation.issues)


def test_set5_admin_documents_do_not_satisfy_declaration_checklist_without_confirmation() -> None:
    """Customs/transit admin documents remain review-only until explicitly confirmed."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="transit_documents.pdf",
                text=SET5_CARGO_ADMIN_DOCUMENT,
                confirmed_document_type=DocumentType.TRANSIT_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    checklist = build_packet_document_checklist(
        bundle,
        expected_document_keys=["customs_declaration"],
    )
    customs_declaration = next(item for item in checklist.items if item.key == "customs_declaration")

    assert customs_declaration.status is PacketDocumentChecklistStatus.MISSING
    assert customs_declaration.document_refs == []


def test_set5_missing_primary_quantity_surfaces_supporting_candidate_review_issue() -> None:
    """Do not merge mismatching e-faktura quantity silently; surface candidate evidence."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE_WITHOUT_QUANTITY,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET5_EFATURA_GOODS,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
            ),
        ]
    )

    validation = DocumentValidationEngine().validate_pre_decision(bundle)

    issue = next(
        item
        for item in validation.issues
        if item.issue_id == "pre_decision_goods_line_quantity_unit_needs_review"
    )
    assert issue.severity.value == "review_required"
    assert issue.field_key == "goods.quantity"
    assert issue.document == "commercial_invoice.pdf"
    assert any("e_faktura.pdf" in snippet for snippet in issue.evidence_snippets)
    assert any("267RD" in snippet for snippet in issue.evidence_snippets)


@pytest.mark.asyncio
async def test_set5_atr_with_generic_co_keeps_preferential_statement_empty() -> None:
    """A generic CO is non-preferential origin evidence; A.TR is movement evidence."""

    result = await determine_declaration_origin_preference(
        DeclarationOriginLineContext(
            line_id="set5-line-001",
            taric_code="3904100080",
            description="PVC INOVYN 267RC",
            source_country="BE",
            destination_market="BG",
            proof_type="certificate_of_origin",
            proof_evidence=[
                OriginEvidence(
                    evidence_type="other",
                    status="present",
                    value="certificate_of_origin",
                    country="BE",
                    document_reference="certificate_of_origin.pdf",
                )
            ],
            movement_evidence=[
                OriginEvidence(
                    evidence_type="atr",
                    status="present",
                    value="A.TR",
                    document_reference="a_tr.pdf",
                    notes="A.TR movement/free-circulation evidence.",
                )
            ],
        )
    )

    assert result.non_preferential_origin_country == "BE"
    assert result.preferential_origin_statement is None
    assert result.movement_free_circulation_document == "A.TR"
    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.route == "customs_union"
    assert result.duty_treatment_result.preferential_origin_statement is None
    assert result.duty_treatment_result.movement_free_circulation_document == "A.TR"
    assert result.origin_workbench is not None
    assert result.origin_workbench.non_preferential_origin.country_code == "BE"
    assert result.origin_workbench.preferential_origin.preference_eligible is None
    assert [
        evidence.value for evidence in result.origin_workbench.origin_evidence
    ] == ["certificate_of_origin"]
    assert [
        evidence.value
        for evidence in result.origin_workbench.movement_free_circulation_evidence
    ] == ["A.TR"]
    assert result.origin_workbench.duty_treatment.route == "customs_union"
    assert (
        result.origin_workbench.duty_treatment.non_preferential_origin_country
        == "BE"
    )


@pytest.mark.asyncio
async def test_eu_turkey_selection_with_atr_uses_customs_union_route() -> None:
    """The EU-Turkey selection consumes A.TR as customs-union evidence."""

    result = await determine_declaration_origin_preference(
        DeclarationOriginLineContext(
            line_id="eu-turkey-atr-line",
            taric_code="3904100080",
            description="PVC resin",
            source_country="TR",
            destination_market="BG",
            agreement_slug="eu_turkey",
            movement_evidence=[
                OriginEvidence(
                    evidence_type="atr",
                    status="present",
                    value="A.TR",
                    document_reference="a_tr.pdf",
                )
            ],
        )
    )

    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.route == "customs_union"
    assert result.duty_treatment_result.movement_free_circulation_document == "A.TR"
    assert result.origin_workbench is not None
    assert result.origin_workbench.duty_treatment.route == "customs_union"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "atr_value",
    [
        "A.TR movement certificate",
        "a_tr",
        "A.TR 123456",
        "A.TR NO: G 1156424",
    ],
)
async def test_atr_in_proof_channel_is_normalized_to_movement_workbench(
    atr_value: str,
) -> None:
    """A.TR cannot become product-origin evidence through a misrouted input."""

    result = await determine_declaration_origin_preference(
        DeclarationOriginLineContext(
            line_id="set5-line-misrouted-atr",
            taric_code="3904100080",
            description="PVC INOVYN 267RC",
            source_country="BE",
            destination_market="BG",
            proof_type="A.TR",
            proof_evidence=[
                OriginEvidence(
                    evidence_type="other",
                    status="present",
                    value=atr_value,
                    document_reference="a_tr.pdf",
                    notes="A.TR movement/free-circulation evidence.",
                )
            ],
        )
    )

    assert result.origin_workbench is not None
    assert result.origin_workbench.origin_evidence == []
    assert [
        evidence.value
        for evidence in result.origin_workbench.movement_free_circulation_evidence
    ] == [atr_value]
    assert result.origin_workbench.non_preferential_origin.country_code == "BE"
    assert result.origin_workbench.non_preferential_origin.confidence == ConfidenceLevel.LOW
    assert result.origin_workbench.duty_treatment.route == "customs_union"
    assert result.proof_type is None
    assert result.preferential_origin_statement is None


@pytest.mark.asyncio
async def test_unseparated_atr_model_reference_stays_origin_evidence() -> None:
    """An ATR-prefixed goods/model value is not an A.TR movement certificate."""

    result = await determine_declaration_origin_preference(
        DeclarationOriginLineContext(
            line_id="atr-model-origin-evidence",
            taric_code="8807300090",
            description="ATR 72 aircraft part",
            source_country="FR",
            destination_market="BG",
            proof_evidence=[
                OriginEvidence(
                    evidence_type="other",
                    status="present",
                    value="ATR 72 model certificate of origin",
                    document_reference="certificate_of_origin.pdf",
                )
            ],
        )
    )

    assert result.origin_workbench is not None
    assert [
        evidence.value for evidence in result.origin_workbench.origin_evidence
    ] == ["ATR 72 model certificate of origin"]
    assert result.origin_workbench.movement_free_circulation_evidence == []
    assert result.origin_workbench.duty_treatment.route == "ordinary_duty"


@pytest.mark.asyncio
async def test_mixed_misrouted_atr_preserves_remaining_origin_proof() -> None:
    """Dropping A.TR cannot hide a valid Certificate of Origin."""

    result = await determine_declaration_origin_preference(
        DeclarationOriginLineContext(
            line_id="set5-line-mixed-origin-evidence",
            taric_code="3904100080",
            description="PVC INOVYN 267RC",
            source_country="BE",
            destination_market="BG",
            proof_type="A.TR",
            proof_evidence=[
                OriginEvidence(
                    evidence_type="other",
                    status="present",
                    value="A.TR movement certificate",
                    document_reference="a_tr.pdf",
                ),
                OriginEvidence(
                    evidence_type="other",
                    status="present",
                    value="certificate_of_origin",
                    country="BE",
                    document_reference="certificate_of_origin.pdf",
                ),
            ],
        )
    )

    assert result.origin_workbench is not None
    assert [
        evidence.value for evidence in result.origin_workbench.origin_evidence
    ] == ["certificate_of_origin"]
    assert [
        evidence.value
        for evidence in result.origin_workbench.movement_free_circulation_evidence
    ] == ["A.TR movement certificate"]
    assert result.proof_type == "certificate_of_origin"
    assert result.preferential_origin_statement is None


@pytest.mark.asyncio
async def test_set5_invoice_date_and_freight_value_convert_to_bgn() -> None:
    """SET_5 valuation uses invoice date, freight, and fixed EUR/BGN declaration output."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=SET5_EFATURA_GOODS,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
            ),
            DocumentInput(
                filename="freight_invoice.pdf",
                text=SET5_FREIGHT_INVOICE,
                confirmed_document_type=DocumentType.FREIGHT_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="A_TR.pdf",
                text=SET5_ATR,
                confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                reviewer_confirmed=True,
            ),
        ]
    )

    worksheet = await value_declaration_lines_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="set5-line-001",
                source_line_id="set5-commercial-line-001",
                description="PVC INOVYN 267RC",
                value="20250.00 EUR",
                currency="EUR",
                hs_code="3904100080",
                origin_country="BE",
            )
        ],
        bundle,
        fallback_shipment_id="set5",
        orchestrator=_Set5ValuationProvider(),
        declaration_currency="BGN",
    )

    assert worksheet.lines[0].valuation_result.customs_value == Decimal("20250.00")
    assert worksheet.lines[0].valuation_input.allow_insurance_estimate is False
    assert worksheet.lines[0].valuation_input.insurance_estimated is False
    assert worksheet.lines[0].valuation_input.additions.insurance == Decimal("0")
    assert any(
        "insurance_cost_missing_no_estimate" in warning
        for warning in worksheet.lines[0].valuation_input.warnings
    )
    assert worksheet.total_customs_value_eur == Decimal("20250.00")
    assert worksheet.declaration_currency == "BGN"
    assert worksheet.total_customs_value_declaration_currency == Decimal("39605.56")
    assert worksheet.lines[0].declaration_currency_output is not None
    assert worksheet.lines[0].declaration_currency_output.customs_value == Decimal("39605.56")
    assert worksheet.can_approve is False
    assert any(
        action.blocking
        and "pre-entry" in action.reason
        and "post-entry" in action.reason
        for action in worksheet.review_actions
    )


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


def test_cmr_filled_english_consignee_box_is_not_caption() -> None:
    """Filled CMR Box 2 must yield the printed consignee, not the box caption."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_CMR_FILLED_ENGLISH_BOXES,
        filename="CMR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.CMR,
    )

    parties = bundle.declaration_facts.parties
    consignee = parties.consignee
    assert consignee is not None
    assert str(consignee.value).upper().startswith("SAIPOL")
    assert "adress" not in str(consignee.value).casefold()
    assert "(name" not in str(consignee.value).casefold()
    carrier = parties.carrier
    if carrier is not None:
        assert "RUYA" in str(carrier.value).upper()
        assert "adress" not in str(carrier.value).casefold()
    transport_carrier = bundle.declaration_facts.transport.carrier
    if transport_carrier is not None:
        assert "adress" not in str(transport_carrier.value).casefold()


SET4_CMR_TURKISH_CAPTIONS = """
INTERNATIONAL CONSIGNMENT NOTE NO: CMR
1 Gönderen (isim, adress, memleket)
PLASMAR PLASTIK VE KIMYA SAN VE DIS
FULYA MAH. BUYUKDERE CAD. ISTANBUL / TURKIYE
2 Alacak (isim, adress, memleket)
SAIPOL LTD
98 GOSTE DELCHEV BLVD.BUSINES CENTER
068 BULGARIA SOFIA
SOFIA / BULGARIA
3 Place of delivery of the goods
SOFIA / BULGARIA
"""


def test_cmr_turkish_consignee_caption_is_stripped() -> None:
    """Turkish CMR box captions must not prefix the printed consignee."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_CMR_TURKISH_CAPTIONS,
        filename="CMR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.CMR,
    )

    consignee = bundle.declaration_facts.parties.consignee
    assert consignee is not None
    assert str(consignee.value).upper().startswith("SAIPOL")
    assert "isim" not in str(consignee.value).casefold()
    assert "alacak" not in str(consignee.value).casefold()
    shipper = bundle.declaration_facts.parties.shipper
    if shipper is not None:
        assert "PLASMAR" in str(shipper.value).upper()
        assert "isim" not in str(shipper.value).casefold()


def test_packing_list_kgs_weight_is_not_transaction_currency() -> None:
    """Packing-list kilogram tokens must not become the packet currency."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_PACKING_LIST,
        filename="packing_list.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    currency = bundle.declaration_facts.currencies.transaction_currency
    assert currency is None or str(currency.value).upper() not in {"KG", "KGS", "KGM"}


def test_packing_list_column_weights_are_extracted() -> None:
    """Packing-list net/gross columns become shipment weight facts."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_PACKING_LIST,
        filename="packing_list.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22.500" in str(packages.net_weight.value)
    assert packages.gross_weight is not None
    assert "22.840" in str(packages.gross_weight.value)


def test_incomplete_bl_rows_do_not_wipe_packing_list_weights() -> None:
    """B/L package rows without mass must not clear packing-list weights."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="packing_list.pdf",
                text=SET4_PACKING_LIST,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
            ),
            DocumentInput(
                filename="bill_of_lading.pdf",
                text=(
                    "BILL OF LADING\n"
                    "SHIPPER PLASMAR PLASTIK\n"
                    "CONSIGNEE SAIPOL LTD\n"
                    "SHIPMENT TOTAL | 990 BAGS\n"
                    "SHIPPER'S LOAD, STOW, WEIGHT AND COUNT\n"
                ),
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
        ]
    )

    packages = bundle.declaration_facts.packages
    assert packages.net_weight is not None
    assert "22.500" in str(packages.net_weight.value)
    assert packages.gross_weight is not None
    assert "22.840" in str(packages.gross_weight.value)


def test_bl_load_stow_clause_is_not_the_shipper() -> None:
    """A B/L load/stow clause must not become the shipper name."""

    bundle = DocumentReconciler().reconcile_text(
        (
            "BILL OF LADING\n"
            "SHIPPER\n"
            "'S LOAD, STOW, WEIGHT AND COUNT\n"
            "CONSIGNEE\n"
            "SAIPOL LTD\n"
        ),
        filename="bill_of_lading.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.BILL_OF_LADING,
    )

    shipper = bundle.declaration_facts.parties.shipper
    if shipper is not None:
        assert "STOW" not in str(shipper.value).upper()
        assert "LOAD" not in str(shipper.value).upper()


def test_invoice_goods_value_amount_is_not_goods_description() -> None:
    """Invoice totals such as 25.712,50 EUR must stay off the description field."""

    bundle = DocumentReconciler().reconcile_text(
        (
            "COMMERCIAL INVOICE\n"
            "Seller Plasmar Plastik\n"
            "Buyer SAIPOL LTD\n"
            "Currency EUR\n"
            "Description Quantity Amount\n"
            "PE - HDPE PIPE - HOSTALEN CRP100 BLACK 1000 KG 25.712,50 EUR\n"
            "Goods value 25.712,50 EUR\n"
            "Invoice total 25.712,50 EUR\n"
        ),
        filename="commercial_invoice.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    descriptions = [
        str(line.description.value)
        for line in bundle.declaration_facts.goods.lines
        if line.description is not None
    ]
    assert any("HDPE" in description.upper() for description in descriptions)
    assert all(
        "HDPE" in description.upper() or "25.712,50" not in description
        for description in descriptions
    )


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


def test_atr_instruction_cells_do_not_become_party_facts() -> None:
    """A.TR instruction text in table cells must not be treated as exporter/importer."""

    bundle = DocumentReconciler().reconcile_text(
        """
        A.TR MOVEMENT CERTIFICATE
        <table>
        <tr><td>1. İhracatçı<br/>Exporter</td><td>ülkenin iç hukuk hükümleri ile uyumlu olmalıdır. Belge Türkçe doldurulduğunda Topluluğun resmi dillerinden biri ile de doldurulur</td></tr>
        <tr><td>2. Alıcı<br/>Consignee</td><td>listed in the application and on the certificate must be preceded by an item number. A horizontal line must be drawn immediately below the final entry.</td></tr>
        </table>
        """,
        filename="A_TR.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.ATR_MOVEMENT_CERTIFICATE,
    )

    parties = bundle.declaration_facts.parties
    assert parties.exporter is None
    assert parties.consignee is None
    assert parties.importer is None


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


def test_structured_atr_form_money_marker_does_not_become_invoice_total() -> None:
    """A.TR box markers such as '9 ZAR' must not become invoice totals."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)

    valid, issues = agent._validated_extraction(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            totals=[
                SchemaFieldValue(
                    key="invoice.total_amount",
                    value="9 ZAR",
                    source_excerpt="9 ZAR",
                    confidence=0.74,
                )
            ],
        ),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=ATR_CURRENCY_BOILERPLATE,
        filename="A_TR.pdf",
    )

    assert not valid.totals
    assert any(issue.field_key == "invoice.total_amount" for issue in issues)


def test_structured_atr_boilerplate_line_item_is_rejected() -> None:
    """Certificate instructions must not enter field verification as goods choices."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    description = "listed in the application and on the certificate must be preceded by an item number"

    valid, issues = agent._validated_extraction(
        SchemaExtractionResult(
            document_type=DocumentType.COMMERCIAL_INVOICE,
            line_items=[
                SchemaLineItem(
                    description=description,
                    source_excerpt=description,
                    confidence=0.74,
                )
            ],
        ),
        schema=get_review_schema(DocumentType.COMMERCIAL_INVOICE),
        ocr_text=ATR_GOODS_DESCRIPTION_BOILERPLATE,
        filename="A_TR.pdf",
    )

    assert not valid.line_items
    assert any(issue.field_key == "goods.description" for issue in issues)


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


def test_packet_invoice_total_choice_uses_normalized_control_value() -> None:
    """Money choices must submit a numeric value instead of the rendered source label."""

    item = ReviewQueueItem(
        issue_id="value_disagreement:invoice.total_amount",
        source_type="validation",
        severity="review_required",
        section=PacketReviewIssueSection.TOTALS,
        title="Invoice total conflict",
        message=(
            "value_disagreement: conflicting declaration values were extracted for "
            "invoice.total_amount: commercial_invoice.pdf: invoice.total_amount=20.250,00 EUR; "
            "e_faktura.pdf: goods.line_values_sum=20250 EUR."
        ),
        affected_documents=["commercial_invoice.pdf", "e_faktura.pdf"],
        field_keys=["invoice.total_amount"],
    )

    choices = _packet_queue_item_choices(item)

    assert [choice.control_value for choice in choices] == ["20250"]


def test_packet_invoice_total_correction_preserves_transaction_currency() -> None:
    """A numeric queue correction must remain a canonical money fact."""

    job = BatchJob(
        job_id="money-review-job",
        document_bundle=hostalen_document_bundle(),
    )

    value = _packet_review_bundle_correction_value(
        job,
        field_key="invoice.total_amount",
        corrected_value="invoice.total_amount=20700",
    )

    assert value == "20700 EUR"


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


def test_set4_packing_list_importer_aliases_to_buyer_without_goods_heading() -> None:
    """Packing-list importer/consignee labels should produce a clean buyer candidate."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_PACKING_LIST,
        filename="packing_list.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    importer = bundle.declaration_facts.parties.importer
    buyer = bundle.declaration_facts.parties.buyer

    assert importer is not None
    assert buyer is not None
    assert "BULTEM LTD" in str(importer.value)
    assert "BULTEM LTD" in str(buyer.value)
    assert buyer.key == "party.buyer"
    assert "COMMODITY DESCRIPTION" not in str(importer.value)
    assert "COMMODITY DESCRIPTION" not in str(buyer.value)
    assert "PVC INOVYN" not in str(buyer.value)


def test_set4_explicit_invoice_importer_overrides_unlabelled_footer_stamp() -> None:
    """An exporter stamp below the totals must not replace the labelled buyer."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_COMMERCIAL_INVOICE_WITH_FOOTER_STAMP,
        filename="commercial_invoice.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    buyer = bundle.declaration_facts.parties.buyer
    importer = bundle.declaration_facts.parties.importer

    assert importer is not None
    assert buyer is not None
    assert "BULTEM LTD" in str(importer.value)
    assert "BULTEM LTD" in str(buyer.value)
    assert "HUZUR PLASTIK KIMYEVI MADDELER" not in str(buyer.value)


def test_set4_packing_list_table_importer_wins_over_unlabelled_shipper_header() -> None:
    """Packing-list buyer must come from labelled importer/consignee, not logo text."""

    bundle = DocumentReconciler().reconcile_text(
        SET4_PACKING_LIST_LOG_TABLE,
        filename="packing_list.pdf",
        source_type="mistral_ocr",
        document_type_override=DocumentType.PACKING_LIST,
    )

    parties = bundle.declaration_facts.parties

    assert parties.importer is not None
    assert parties.buyer is not None
    assert "BULTEM LTD" in str(parties.importer.value)
    assert "BULTEM LTD" in str(parties.buyer.value)
    assert "HUZUR" not in str(parties.buyer.value)
    assert parties.exporter is not None
    assert "HUZUR" in str(parties.exporter.value)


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


def test_triage_disagreement_renders_document_type_role_choice() -> None:
    """Document triage review cards should ask for the real document type/role."""

    set_lang("bg")
    try:
        item = ReviewQueueItem(
            issue_id="triage_disagreement:origin_certificate.pdf#pages=1-2",
            source_type="triage_disagreement",
            severity="review_required",
            section=PacketReviewIssueSection.OTHER,
            title="Document triage disagreement",
            message=(
                "Document triage needs review because automated triage passes disagree on "
                "document type, document role, legal use, and extraction profile: "
                "certificate_of_origin / supporting_origin vs unknown / unknown."
            ),
            affected_documents=["origin_certificate.pdf"],
            field_keys=["document.triage"],
            evidence_snippets=[
                "certificate_of_origin / supporting_origin vs unknown / unknown",
                "Mahmutbey, Tasocagi Yolu Cad.",
            ],
            source_references=[
                ReviewQueueSourceReference(
                    document="origin_certificate.pdf",
                    page_range=[1, 2],
                    field_key="document.triage",
                )
            ],
        )

        choices = _packet_queue_item_choices(item)

        assert len(choices) == 1
        assert choices[0].control_value == "certificate_of_origin / supporting_origin"
        assert choices[0].value == "Сертификат за произход / доказателство за произход"
        assert choices[0].source == "Сертификат (origin_certificate.pdf, стр. 1-2)"
        assert "unknown" not in choices[0].value.casefold()
        assert "Mahmutbey" not in choices[0].value
    finally:
        set_lang("en")


def test_triage_disagreement_without_real_candidate_has_no_placeholder_choices() -> None:
    """Unknown-only triage output must not become an empty radio question."""

    item = ReviewQueueItem(
        issue_id="triage_disagreement:A_TR.pdf#pages=2",
        source_type="triage_disagreement",
        severity="review_required",
        section=PacketReviewIssueSection.OTHER,
        title="Document triage disagreement",
        message=(
            "Document triage needs review because automated triage passes disagree on "
            "document type, document role, legal use, and extraction profile: "
            "unknown / unknown vs unknown / unknown."
        ),
        affected_documents=["A_TR.pdf"],
        field_keys=["document.triage"],
    )

    assert _packet_queue_item_choices(item) == ()


def test_field_verification_choice_uses_real_source_document_label() -> None:
    """Evidence choices should name their source document instead of a generic placeholder."""

    set_lang("bg")
    try:
        item = ReviewQueueItem(
            issue_id="field_verification:packing_list.pdf:goods.description:1",
            source_type="field_verification",
            severity="review_required",
            section=PacketReviewIssueSection.OTHER,
            title="Field verification dispute",
            message="Confirm the goods description.",
            affected_documents=["packing_list.pdf"],
            field_keys=["goods.description"],
            evidence_snippets=["PVC INOVYN 267"],
            source_references=[
                ReviewQueueSourceReference(
                    document="packing_list.pdf",
                    page_range=[1],
                    field_key="goods.description",
                )
            ],
        )

        choices = _packet_queue_item_choices(item)

        assert [choice.value for choice in choices] == ["PVC INOVYN 267"]
        assert choices[0].source == "Опаковъчен лист (packing_list.pdf, стр. 1)"
        assert "Източник от документ" not in choices[0].source
    finally:
        set_lang("en")


def test_package_count_choice_drops_filenames_paths_and_other_package_fields() -> None:
    """Package count triage should expose only the numeric fact for the target field."""

    set_lang("bg")
    try:
        item = ReviewQueueItem(
            issue_id="field_verification:cmr.pdf:package_count:1",
            source_type="field_verification",
            severity="review_required",
            section=PacketReviewIssueSection.PACKING,
            title="Package count review",
            message="Confirm the package count.",
            affected_documents=["cmr.pdf"],
            field_keys=["package.rows[656f2bd3598c1706].package_count"],
            evidence_snippets=[
                "cmr.pdf",
                "package.row.656f2bd3598c1706.package_count from cmr.pdf 18",
                "package.row.656f2bd3598c1706.package_type from cmr.pdf BIGBAGS",
            ],
            source_references=[
                ReviewQueueSourceReference(
                    document="cmr.pdf",
                    page_range=[1],
                    field_key="package.rows[656f2bd3598c1706].package_count",
                )
            ],
        )

        choices = _packet_queue_item_choices(item)

        assert [choice.value for choice in choices] == ["18"]
        assert [choice.control_value for choice in choices] == ["18"]
        assert choices[0].source == "Транспортен документ (cmr.pdf, стр. 1)"
        assert all("package.row" not in choice.value for choice in choices)
        assert all(choice.value != "cmr.pdf" for choice in choices)
        assert all("BIGBAGS" not in choice.value for choice in choices)
    finally:
        set_lang("en")


def test_origin_country_choice_separates_source_and_canonical_value() -> None:
    """Origin triage should strip backend paths and OCR tail noise from the value."""

    set_lang("bg")
    try:
        item = ReviewQueueItem(
            issue_id="field_verification:e_faktura.pdf:origin_country:1",
            source_type="field_verification",
            severity="review_required",
            section=PacketReviewIssueSection.ORIGIN,
            title="Origin country review",
            message="Confirm the origin country.",
            affected_documents=["e_faktura.pdf"],
            field_keys=["country.origin_country"],
            evidence_snippets=[
                "e_faktura.pdf",
                (
                    "country.origin_country from e_faktura.pdf "
                    "BELÇİKA/ÖDEME/PEŞİN/BANKA/VAKİFBANK/POLİVİNİL"
                ),
            ],
            source_references=[
                ReviewQueueSourceReference(
                    document="e_faktura.pdf",
                    page_range=[1],
                    field_key="country.origin_country",
                )
            ],
        )

        choices = _packet_queue_item_choices(item)

        assert [choice.value for choice in choices] == ["BELGIUM"]
        assert [choice.control_value for choice in choices] == ["BE"]
        assert choices[0].source == "Фактура (e_faktura.pdf, стр. 1)"
        assert "country.origin_country" not in choices[0].value
        assert "ÖDEME" not in choices[0].value
    finally:
        set_lang("en")


def test_field_verification_without_source_does_not_render_generic_document_choice() -> None:
    """Field verification choices need real document provenance, not generic labels."""

    set_lang("bg")
    try:
        item = ReviewQueueItem(
            issue_id="field_verification:unknown:goods.description:1",
            source_type="field_verification",
            severity="review_required",
            section=PacketReviewIssueSection.OTHER,
            title="Field verification dispute",
            message="Confirm the goods description.",
            affected_documents=[],
            field_keys=["goods.description"],
            evidence_snippets=["PVC INOVYN 267"],
        )

        assert _packet_queue_item_choices(item) == ()
    finally:
        set_lang("en")


def test_xml_export_action_is_visible_when_feature_flag_is_enabled(monkeypatch) -> None:
    """The compact review menu should expose XML setup when the XML feature is enabled."""

    config = get_config()
    monkeypatch.setattr(config, "feature_xml_export", True)

    html = to_xml(ReviewSecondaryActions("xml-enabled-job"))

    assert "/batch/export/xml-enabled-job/xml/setup" in html
