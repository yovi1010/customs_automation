"""Source-priority policy for declaration fact reconciliation."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.models import DocumentType

_INVOICE_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.SUPPLIER_DECLARATION,
)
_PACKING_SOURCES = (
    DocumentType.PACKING_LIST,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.ATR_MOVEMENT_CERTIFICATE,
)
_ORIGIN_SOURCES = (
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.SUPPLIER_DECLARATION,
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
)
_TRANSPORT_SOURCES = (
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.COMMERCIAL_INVOICE,
)
_GOODS_DETAIL_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.PACKING_LIST,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.BILL_OF_MATERIALS,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
)
_TECHNICAL_GOODS_SOURCES = (
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
)
_DOCUMENT_HS_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.BILL_OF_LADING,
    DocumentType.PACKING_LIST,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.TEMPORARY_STORAGE_DECLARATION,
    DocumentType.TRANSIT_DECLARATION,
    DocumentType.TRANSIT_ITEM_LIST,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.SUPPLIER_DECLARATION,
    DocumentType.ATR_MOVEMENT_CERTIFICATE,
)
_DEFAULT_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.ATR_MOVEMENT_CERTIFICATE,
    DocumentType.SUPPLIER_DECLARATION,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.BILL_OF_MATERIALS,
    DocumentType.NON_MANIPULATION_STATEMENT,
    DocumentType.CERTIFICATE,
    DocumentType.OTHER,
    DocumentType.UNKNOWN,
)
_TECHNICAL_GOODS_FIELD_KEYS = {
    "goods.material_family",
    "goods.polymer_type",
    "goods.product_form",
    "goods.grade_or_application",
    "goods.batch_number",
    "goods.density_value",
    "goods.density_unit",
    "goods.specific_gravity",
    "goods.mfr",
    "goods.melt_flow_rate",
    "goods.technical_standard",
    "goods.primary_form_indicators",
    "goods.finished_article_indicators",
    "goods.article_dimensions_present",
}
_PARTY_POLICIES = {
    "party.seller": _INVOICE_SOURCES,
    "party.buyer": _INVOICE_SOURCES,
    "party.exporter": _INVOICE_SOURCES,
    "party.importer": _INVOICE_SOURCES,
    "party.consignee": (
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.COMMERCIAL_INVOICE,
    ),
    "party.shipper": _TRANSPORT_SOURCES,
    "party.carrier": _TRANSPORT_SOURCES,
}


def source_priority_for_field(field_key: str) -> tuple[DocumentType, ...]:
    """Return source priority for a declaration field.

    Args:
        field_key: Stable declaration field key.

    Returns:
        Ordered document types, highest priority first.
    """

    if field_key in _PARTY_POLICIES:
        return _PARTY_POLICIES[field_key]
    if field_key.startswith("invoice.") or field_key.startswith("currency."):
        return _INVOICE_SOURCES
    if field_key.startswith("incoterm."):
        return _INVOICE_SOURCES
    if field_key.startswith("package."):
        return _PACKING_SOURCES
    if field_key in {"country.origin_country", "goods.origin_country"}:
        return _ORIGIN_SOURCES
    if field_key.startswith("country."):
        return _INVOICE_SOURCES
    if field_key.startswith("transport.") or field_key in {
        "reference.transport_reference",
        "reference.container_number",
    }:
        return _TRANSPORT_SOURCES
    if field_key == "goods.document_hs_code":
        return _DOCUMENT_HS_SOURCES
    if field_key in _TECHNICAL_GOODS_FIELD_KEYS:
        return _TECHNICAL_GOODS_SOURCES
    if field_key.startswith("goods."):
        return _GOODS_DETAIL_SOURCES
    if field_key.startswith("reference.invoice_number"):
        return _INVOICE_SOURCES
    return _DEFAULT_SOURCES


def source_rank(field_key: str, document_type: DocumentType) -> int:
    """Return numeric source rank for a field and document type.

    Args:
        field_key: Stable declaration field key.
        document_type: Document type that supplied the fact.

    Returns:
        Zero-based source rank, where lower is higher priority.
    """

    policy = source_priority_for_field(field_key)
    try:
        return policy.index(document_type)
    except ValueError:
        return len(policy) + _DEFAULT_SOURCES.index(document_type) if document_type in _DEFAULT_SOURCES else 999


def policy_explanation(field_key: str, selected_type: DocumentType) -> str:
    """Return a reviewer-facing source-priority explanation.

    Args:
        field_key: Stable declaration field key.
        selected_type: Document type selected by the policy.

    Returns:
        Short explanation for the selected source.
    """

    policy = source_priority_for_field(field_key)
    priority = ", ".join(source.value for source in policy[:3])
    return (
        f"Selected {selected_type.value} evidence for {field_key}; "
        f"source priority starts with {priority}."
    )
