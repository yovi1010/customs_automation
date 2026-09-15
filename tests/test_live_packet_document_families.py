"""Anonymized SET_3–SET_10 family routing and extraction regressions."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
    ExtractionProfile,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.models import InsuranceCoverageStatus
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_hard_negative_reason,
)
from customs_assistant.batch.language_detection import detect_document_languages

BG_NOA = """
УВЕДОМЛЕНИЕ ЗА ПРИСТИГАНЕ
Относно: 1 x 40HC
С настоящото Ви уведомяваме, че с м/к SAMPLE VESSEL VOY001
на ПРИСТАНИЩЕ ВАРНА ЗАПАД се очаква да пристигнат следните контейнери:
Коносамент: BLTEST0000001
Контейнер: ABCD1234567
"""

MSC_BG_NOA = """
УВЕДОМЛЕНИЕ ЗА ПРИСТИГАНЕ
дата: 20.4.2023
Vessel No (Кораб, номер на рейс) SAMPLE VESSEL DA316R
ETA (Очаквана дата на пристигане) 23/24.4.2023
POL/POD ALTAMIRA/VARNA
B/L No MEDUX0000001
Cntr no(s): 2x 20' CNTR(S) ABCD1234567, EFGH7654321
"""

BG_NOTIFICATION_LETTER = """
УВЕДОМИТЕЛНО ПИСМО
До митническо учреждение
Относно: препращане на документи по контейнер ABCD1234567
Стока: SAMPLE SOAP BASE
Митнически тарифен номер: 3401201000
Коносамент: BLTEST0000001
Моля документите да бъдат приети за обработка.
"""

HAULAGE_REQUEST = """
ЗАЯВКА ЗА АВТОМОБИЛЕН ТРАНСПОРТ И ПРЕДАВАНЕ НА КОНТЕЙНЕР
Коносамент BLTEST0000001 От кораб SAMPLE VESSEL
КОНТЕЙНЕР ABCD1234567 Тип 40 HC Тегло 22000 КГ
Адрес на доставка SAMPLE WAREHOUSE DISTRICT
Дата и час на пристигане в мястото на доставка 22.05.2020 – 14:00
"""

PORT_DELIVERY_ORDER = """
Митническо учреждение BG2002
НАРЕЖДАНЕ ЗА ОПЕРАЦИИ С КОНТЕЙНЕРИ
Вид операция: ЕКСПЕДИЦИЯ
От кораб: SAMPLE VESSEL VOY001
№ Контейнер/ Пломба ABCD1234567 / 0465759
Тип 40HC
митн.ман: 29733U7
Товар SAMPLE SOAP BASE
Колети 22 Бруто кг 22440
"""

BLANK_HAULAGE_TEMPLATE = """
ЗАЯВКА ЗА АВТОМОБИЛЕН ТРАНСПОРТ НА КОНТЕЙНЕР
дружество : ...............................................................................................................................
Контейнер Тип: ............ Контейнер №: ...................... Коносамент/BKG №: ......................
Адрес на разтоварване : ……………….........................................................................
"""

SPANISH_COA = """
CERTIFICADO DE ANÁLISIS
Nombre del Producto: SAMPLE POLYMER BF 295
Lote: 40C05764K
Cantidad / Kg: 12.800 KG
% Pentano G.C. 6,29 %
The exporter of the products covered by this document (customs or competent
governmental authorization No.MX/0019-18) declares that, except where otherwise
clearly indicated, these products are of MEXICAN preferential origin.
"""

SERVICE_THC_INVOICE = """
Фактура / Invoice No: 7100050001 / 24.4.2023
Н / М ТОВАРИТЕЛНИЦА НОМЕР / H / M BILL OF LADING: MEDUX0000001
Description of the freight forwarding services
Такса оглед/почистване на контейнер/ Cleaning - ABCD1234567 1 32.00 EUR
Документация/ Delivery order fee 1 40.00 EUR
Терминални такси/ Terminal handling charge - ABCD1234567 1 240.00 EUR
TOTAL: BGN 1142.21
"""

SEA_WAYBILL_FACE = """
SEA WAYBILL No. MEDUX0000001
NON-NEGOTIABLE COPY
PORT OF LOADING ALTAMIRA
PORT OF DISCHARGE VARNA
VESSEL SAMPLE VESSEL
Container Numbers ABCD1234567
"""

SEA_WAYBILL_TERMS = """
TERMS AND CONDITIONS
1. DEFINITIONS
Carrier: means Sample Shipping Company S.A.
Conditions of carriage and carrier liability continue on the reverse side.
"""

CHUBB_INSURANCE = """
CERTIFICATE OF INSURANCE – MARINE/CARGO
Policy Number: 50-24069
Maximum Liability Limit: USD $21,000,000.00
Insured Goods: SAMPLE POLYMER GRADES
From: Altamira
To: Varna
Sum Insured: US$ 49,600.00
Invoice Number: F111527
"""

BILINGUAL_NOA = """
Известие за пристигане
Arrival Notice
IMPORT ВНОС
Моторен кораб SAMPLE VESSEL V.0039
Товарно пристанище QINZHOU
Разтоварно пристанище VARNA
Тип контейнер Контейнер No. Коносамент
20ST ABCD1234567 BLTEST0000001
20ST EFGH7654321
"""

MSDS_PERLITE = """
MATERIAL SAFETY DATA SHEET
MSDS perlite
PRODUCT NAME Perlite
CHEMICAL FAMILY: Inorganic
CAS No. 93763-70-3
APPEARANCE/ODOR: White Particulate/ No Odor
"""

QUALITY_CONTROL_CERTIFICATE = """
QUALITY CONTROL CERTIFICATE
Product Expanded Perlite M-300
Grain Size 100 – 300 Micron
Package PP bag
Chemical Composition (%) SiO2 60 - 80%
Al2O3 12 - 16%
"""

NEGATIVE_INSURANCE = """
ДЕКЛАРАЦИЯ
С настоящото декларираме, че стоката:
SAMPLE FILTER AID – 20240 КГ
в камион / контейнер № PB9905CA/ PB5984EH
по фактура INV2020000001
внос от Турция – НЕ Е ЗАСТРАХОВАНА.
"""

TIR_CARNET_HEADING = """
TIR CARNET
Тир карнет No. XZ12345678
Holder SAMPLE HOLDER
Vehicle PB9905CA / PB5984EH
Goods SAMPLE FILTER AID 20240 KG
"""

LOW_CONTENT_SCAN = """
![img-0.jpeg](img-0.jpeg)

1
"""

ARABIC_UNKNOWN_LANGUAGE = """
بوليصة الشحن البحري
اسم البضاعة مادة تجريبية
رقم الحاوية ABCD1234567
الوزن القائم 22000 كغ
ميناء التفريغ فارنا
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "text", "document_type", "role", "profile"),
    [
        ("NOA-18.05.2020.pdf", BG_NOA, DocumentType.NOTICE_OF_ARRIVAL, DocumentRole.SUPPORTING_TRANSPORT, ExtractionProfile.TRANSPORT),
        ("NOA MEDUX0000001.pdf", MSC_BG_NOA, DocumentType.NOTICE_OF_ARRIVAL, DocumentRole.SUPPORTING_TRANSPORT, ExtractionProfile.TRANSPORT),
        ("notice-bilingual.pdf", BILINGUAL_NOA, DocumentType.NOTICE_OF_ARRIVAL, DocumentRole.SUPPORTING_TRANSPORT, ExtractionProfile.TRANSPORT),
        (
            "Notificaiton Letter - sample.pdf",
            BG_NOTIFICATION_LETTER,
            DocumentType.OTHER,
            DocumentRole.IGNORE,
            ExtractionProfile.IGNORE,
        ),
        ("Transport Form.pdf", HAULAGE_REQUEST, DocumentType.DISPATCH_INSTRUCTION, DocumentRole.SUPPORTING_TRANSPORT, ExtractionProfile.TRANSPORT),
        (
            "delivery-order.pdf",
            PORT_DELIVERY_ORDER,
            DocumentType.DISPATCH_INSTRUCTION,
            DocumentRole.SUPPORTING_TRANSPORT,
            ExtractionProfile.TRANSPORT,
        ),
        (
            "coa-bf295.pdf",
            SPANISH_COA,
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            ExtractionProfile.TECHNICAL,
        ),
        (
            "a2023-thc-vat.pdf",
            SERVICE_THC_INVOICE,
            DocumentType.SERVICE_INVOICE,
            DocumentRole.SUPPORTING_VALUATION,
            ExtractionProfile.VALUATION,
        ),
        (
            "BLMEDUX0000001.pdf",
            SEA_WAYBILL_FACE,
            DocumentType.SEA_WAYBILL,
            DocumentRole.SUPPORTING_TRANSPORT,
            ExtractionProfile.TRANSPORT,
        ),
        (
            "insurance.pdf",
            CHUBB_INSURANCE,
            DocumentType.INSURANCE_CERTIFICATE,
            DocumentRole.SUPPORTING_VALUATION,
            ExtractionProfile.GENERIC,
        ),
        (
            "MSDS.pdf",
            MSDS_PERLITE,
            DocumentType.SAFETY_DATA_SHEET,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            ExtractionProfile.TECHNICAL,
        ),
        (
            "QUALITY CERTIFICATE.pdf",
            QUALITY_CONTROL_CERTIFICATE,
            DocumentType.CERTIFICATE_OF_QUALITY,
            DocumentRole.SUPPORTING_GOODS_DETAIL,
            ExtractionProfile.TECHNICAL,
        ),
        (
            "insurance-declaration.pdf",
            NEGATIVE_INSURANCE,
            DocumentType.INSURANCE_CERTIFICATE,
            DocumentRole.SUPPORTING_VALUATION,
            ExtractionProfile.GENERIC,
        ),
        (
            "TIR CARNET.pdf",
            TIR_CARNET_HEADING,
            DocumentType.TIR_CARNET,
            DocumentRole.SUPPORTING_TRANSPORT,
            ExtractionProfile.TRANSPORT,
        ),
    ],
)
async def test_live_packet_families_route_to_expected_types(
    filename: str,
    text: str,
    document_type: DocumentType,
    role: DocumentRole,
    profile: ExtractionProfile,
) -> None:
    """Anonymized live-packet headings classify into existing families."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_document(text, filename=filename, page_number=1)

    assert decision.document_type is document_type
    assert decision.role is role
    assert decision.recommended_extraction_profile is profile
    if role is not DocumentRole.IGNORE:
        assert decision.role is not DocumentRole.IGNORE


@pytest.mark.asyncio
async def test_bulgarian_noa_is_not_ignored_as_notification_letter() -> None:
    """Bulgarian arrival notices must remain supporting transport evidence."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    decision = classifier._deterministic_decision(
        BG_NOA,
        filename="NOA-18.05.2020.pdf",
        source_type="synthetic_ocr",
        page_number=1,
    )

    assert decision.document_type is DocumentType.NOTICE_OF_ARRIVAL
    assert decision.role is DocumentRole.SUPPORTING_TRANSPORT
    assert decision.recommended_extraction_profile is ExtractionProfile.TRANSPORT


@pytest.mark.asyncio
async def test_port_delivery_order_is_not_a_customs_declaration() -> None:
    """A customs-office header on a D/O must not become a customs declaration."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_document(PORT_DELIVERY_ORDER, filename="expedition-order.pdf", page_number=1)

    assert decision.document_type is DocumentType.DISPATCH_INSTRUCTION
    assert decision.document_type is not DocumentType.CUSTOMS_DECLARATION


@pytest.mark.asyncio
async def test_blank_haulage_template_stays_review_only() -> None:
    """Unfilled haulage forms stay dispatch-typed but require review."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_document(
        BLANK_HAULAGE_TEMPLATE,
        filename="TTL_HAU_TRANSPORT_ORDER20-ABCD1234567.pdf",
        page_number=1,
    )

    assert decision.document_type is DocumentType.DISPATCH_INSTRUCTION
    assert decision.needs_human_review is True
    assert "blank_form_unfilled" in decision.missing_signals


@pytest.mark.asyncio
async def test_thc_invoice_is_service_not_freight() -> None:
    """Terminal handling invoices must not load freight amounts."""

    decision = await DocumentTriageClassifier(
        llm_fallback_enabled=False,
    ).classify_document(SERVICE_THC_INVOICE, filename="thc-invoice.pdf", page_number=1)

    assert decision.document_type is DocumentType.SERVICE_INVOICE
    assert decision.document_type is not DocumentType.FREIGHT_INVOICE
    assert decision.document_type is not DocumentType.COMMERCIAL_INVOICE


def test_sea_waybill_terms_are_hard_negative() -> None:
    """Sea-waybill reverse pages cannot create transport facts."""

    reason = segment_hard_negative_reason(
        SEA_WAYBILL_TERMS,
        document_type=DocumentType.SEA_WAYBILL,
    )

    assert reason == "bill_of_lading_terms_or_reverse_page"


def test_chubb_sum_insured_is_not_policy_limit() -> None:
    """Coverage limit must not become the shipment insured value."""

    bundle = DocumentReconciler().reconcile_text(
        CHUBB_INSURANCE,
        filename="insurance.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.INSURANCE_CERTIFICATE,
    )

    assert bundle.valuation_evidence.insurance_documents
    evidence = bundle.valuation_evidence.insurance_documents[0]
    assert evidence.coverage_status is InsuranceCoverageStatus.COVERED
    assert evidence.insured_value is not None
    assert "49,600" in evidence.insured_value.amount.value
    assert "21,000,000" not in evidence.insured_value.amount.value
    assert evidence.premium_or_cost is None


def test_negative_insurance_declaration_sets_not_insured() -> None:
    """A not-insured declaration must not invent a premium."""

    bundle = DocumentReconciler().reconcile_text(
        NEGATIVE_INSURANCE,
        filename="insurance-declaration.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.INSURANCE_CERTIFICATE,
    )

    evidence = bundle.valuation_evidence.insurance_documents[0]
    assert evidence.coverage_status is InsuranceCoverageStatus.NOT_INSURED
    assert evidence.premium_or_cost is None
    assert evidence.insured_value is None


def test_spanish_coa_origin_statement_is_review_only() -> None:
    """CoA origin wording is retained for review, not as decisive origin proof."""

    bundle = DocumentReconciler().reconcile_text(
        SPANISH_COA,
        filename="coa.pdf",
        source_type="synthetic_ocr",
        document_type_override=DocumentType.CERTIFICATE_OF_ANALYSIS,
    )

    origin = bundle.origin_evidence
    assert origin.claimed_origin is not None
    assert origin.claimed_origin.requires_confirmation
    assert str(origin.claimed_origin.value) == "MX"
    assert origin.proof_type is None
    assert origin.origin_needs_review or origin.proofs
    combined = " ".join(
        [
            *(str(fact.value) for fact in origin.origin_needs_review),
            *(proof.value or "" for proof in origin.proofs),
        ]
    )
    assert "MX/0019-18" in combined or "exporter_authorization" in {
        proof.evidence_type for proof in origin.proofs
    }


def test_review_schemas_expose_new_live_packet_fields() -> None:
    """New review fields exist on the families used by the live packets."""

    noa = get_review_schema(DocumentType.NOTICE_OF_ARRIVAL)
    dispatch = get_review_schema(DocumentType.DISPATCH_INSTRUCTION)
    sea = get_review_schema(DocumentType.SEA_WAYBILL)
    sds = get_review_schema(DocumentType.SAFETY_DATA_SHEET)
    insurance = get_review_schema(DocumentType.INSURANCE_CERTIFICATE)
    tir = get_review_schema(DocumentType.TIR_CARNET)

    assert noa.field_by_key("transport.eta") is not None
    assert dispatch.field_by_key("transport.delivery_address") is not None
    assert dispatch.field_by_key("reference.transport_reference") is not None
    assert dispatch.field_by_key("reference.transport_reference").required is False
    assert sea.field_by_key("transport.bl_number") is not None
    assert sds.field_by_key("goods.cas_number") is not None
    assert insurance.field_by_key("insurance.coverage_status") is not None
    assert tir.field_by_key("reference.tir_carnet_number") is not None
    assert tir.field_by_key("transport.vehicle_plates") is not None


def test_low_content_scan_requires_review_but_skips_llm() -> None:
    """Image-only pages stay ignore, but reviewers must see the OCR gap."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=True)
    decision = classifier._deterministic_decision(
        LOW_CONTENT_SCAN,
        filename="COMMERCIAL INVOICE.pdf",
        source_type="synthetic_ocr",
        page_number=8,
    )

    assert decision.document_type is DocumentType.OTHER
    assert decision.role is DocumentRole.IGNORE
    assert decision.needs_human_review is True
    assert "ocr_text_missing" in decision.missing_signals
    assert classifier._should_use_llm(LOW_CONTENT_SCAN, decision) is False


def test_unknown_script_forces_review_and_llm_escalation() -> None:
    """Unsupported scripts must not look like a successful English classification."""

    context = detect_document_languages(ARABIC_UNKNOWN_LANGUAGE)
    assert context.unsupported_language is True
    assert context.detected_script == "arabic"

    classifier = DocumentTriageClassifier(llm_fallback_enabled=True)
    decision = classifier._deterministic_decision(
        ARABIC_UNKNOWN_LANGUAGE,
        filename="unknown-language.pdf",
        source_type="synthetic_ocr",
        page_number=1,
    )

    assert decision.needs_human_review is True
    assert "unsupported_language" in decision.missing_signals
    assert classifier._should_use_llm(ARABIC_UNKNOWN_LANGUAGE, decision) is True
