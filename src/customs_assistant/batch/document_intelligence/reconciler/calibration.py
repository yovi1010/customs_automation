"""Document reconciler confidence calibration constants."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.models import DocumentType

DOCUMENT_TYPE_CONFIDENCE: dict[DocumentType, float] = {
    DocumentType.CREDIT_NOTE: 0.84,
    DocumentType.SERVICE_INVOICE: 0.78,
    DocumentType.NOTICE_OF_ARRIVAL: 0.84,
    DocumentType.DISPATCH_INSTRUCTION: 0.82,
    DocumentType.SUPPLIER_DECLARATION: 0.82,
    DocumentType.PROOF_OF_ORIGIN: 0.82,
    DocumentType.ATR_MOVEMENT_CERTIFICATE: 0.88,
    DocumentType.CERTIFICATE_OF_ORIGIN: 0.86,
    DocumentType.NON_MANIPULATION_STATEMENT: 0.8,
    DocumentType.BILL_OF_LADING: 0.86,
    DocumentType.SEA_WAYBILL: 0.86,
    DocumentType.TIR_CARNET: 0.82,
    DocumentType.CMR: 0.86,
    DocumentType.AIR_WAYBILL: 0.84,
    DocumentType.INSURANCE_CERTIFICATE: 0.82,
    DocumentType.PACKING_LIST: 0.82,
    DocumentType.BILL_OF_MATERIALS: 0.8,
    DocumentType.CUSTOMS_DECLARATION: 0.84,
    DocumentType.TEMPORARY_STORAGE_DECLARATION: 0.78,
    DocumentType.TARIFF_NOTICE: 0.84,
    DocumentType.PRIOR_CUSTOMS_CALCULATION: 0.82,
    DocumentType.TRANSIT_DECLARATION: 0.82,
    DocumentType.TRANSIT_ITEM_LIST: 0.78,
    DocumentType.CERTIFICATE_OF_ANALYSIS: 0.84,
    DocumentType.CERTIFICATE_OF_QUALITY: 0.84,
    DocumentType.SAFETY_DATA_SHEET: 0.82,
    DocumentType.INSPECTION_CERTIFICATE: 0.82,
    DocumentType.HEALTH_CERTIFICATE: 0.84,
    DocumentType.PAYMENT_ORDER: 0.82,
    DocumentType.TECHNICAL_SHEET: 0.74,
    DocumentType.RULES_OR_GUIDANCE: 0.84,
    DocumentType.INSTRUCTION_PAGE: 0.8,
    DocumentType.CERTIFICATE: 0.64,
    DocumentType.UNKNOWN: 0.45,
}
COMMERCIAL_INVOICE_BASE_CONFIDENCE = 0.68
COMMERCIAL_INVOICE_MAX_CONFIDENCE = 0.92
COMMERCIAL_INVOICE_SCORE_STEP = 0.03
FREIGHT_INVOICE_WITH_PRODUCT_CONFIDENCE = 0.9
FREIGHT_INVOICE_BASE_CONFIDENCE = 0.82
PACKING_LIST_FALLBACK_CONFIDENCE = 0.8

RECONCILER_CONFIDENCE: dict[str, float] = {
    "goods_candidate_commercial_invoice": 0.84,
    "goods_candidate_supporting_document": 0.72,
    "freight_amount": 0.82,
    "insurance_amount": 0.84,
    "insurance_reference": 0.82,
    "insurance_context": 0.78,
    "origin_proof_type": 0.84,
    "origin_proof_alias": 0.78,
    "origin_supplier_declaration": 0.8,
    "origin_claimed_country": 0.78,
    "origin_dispatch_country": 0.76,
    "origin_bom_component": 0.74,
    "transport_route": 0.76,
    "transport_direct_hint": 0.74,
    "shipment_line_description": 0.86,
    "shipment_package_fact": 0.76,
    "shipment_transport_mode": 0.78,
    "shipment_container": 0.72,
    "shipment_direct_transport": 0.78,
    "shipment_reference_number": 0.64,
    "shipment_goods_quantity": 0.68,
    "shipment_goods_value": 0.68,
    "shipment_goods_hs_code": 0.66,
    "shipment_goods_country": 0.7,
    "shipment_goods_currency": 0.7,
    "party_fact": 0.74,
    "country_fact": 0.78,
    "invoice_amount": 0.78,
    "invoice_goods_value": 0.84,
    "invoice_incoterm": 0.82,
    "invoice_named_place": 0.68,
    "invoice_reference_number": 0.76,
}


def fixed_document_confidence(document_type: DocumentType) -> float:
    """Return configured deterministic confidence for a document type.

    Args:
        document_type: Classified document type.

    Returns:
        Confidence value for deterministic document classification.

    Raises:
        KeyError: If the document type has not been calibrated.
    """

    return DOCUMENT_TYPE_CONFIDENCE[document_type]


def commercial_invoice_confidence(commercial_score: int) -> float:
    """Return confidence for commercial invoice signal score.

    Args:
        commercial_score: Weighted deterministic invoice signal score.

    Returns:
        Confidence capped by the commercial invoice calibration maximum.

    Raises:
        None.
    """

    return min(
        COMMERCIAL_INVOICE_MAX_CONFIDENCE,
        COMMERCIAL_INVOICE_BASE_CONFIDENCE + (commercial_score * COMMERCIAL_INVOICE_SCORE_STEP),
    )


def freight_invoice_confidence(*, has_product: bool) -> float:
    """Return confidence for freight invoice classification.

    Args:
        has_product: Whether a product signal is present in the freight document.

    Returns:
        Calibrated freight invoice confidence.

    Raises:
        None.
    """

    return FREIGHT_INVOICE_WITH_PRODUCT_CONFIDENCE if has_product else FREIGHT_INVOICE_BASE_CONFIDENCE


def reconciler_confidence(key: str) -> float:
    """Return calibrated confidence for extraction and fact signals.

    Args:
        key: Named extraction or declaration-fact confidence.

    Returns:
        Calibrated confidence value.

    Raises:
        KeyError: If the named confidence is not registered.
    """

    return RECONCILER_CONFIDENCE[key]
