"""Source-priority policy for declaration fact reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from customs_assistant.batch.document_intelligence.models import DocumentRole, DocumentType

SourceAuthoritySeverity = Literal[
    "selected",
    "corroborating",
    "review",
    "informational",
    "ignored_ocr_artifact",
]


@dataclass(frozen=True)
class SourceAuthorityDecision:
    """Field-level authority decision for one candidate fact source."""

    selectable: bool
    severity: SourceAuthoritySeverity
    reason: str

_INVOICE_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.CREDIT_NOTE,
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
    DocumentType.CMR,
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.BILL_OF_LADING,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.FREIGHT_INVOICE,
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
    DocumentType.INSURANCE_CERTIFICATE,
    DocumentType.PACKING_LIST,
    DocumentType.COMMERCIAL_INVOICE,
)
_FREIGHT_AMOUNT_SOURCES = (
    DocumentType.FREIGHT_INVOICE,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
    DocumentType.COMMERCIAL_INVOICE,
)
_INSURANCE_AMOUNT_SOURCES = (
    DocumentType.INSURANCE_CERTIFICATE,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.COMMERCIAL_INVOICE,
)
_GOODS_DETAIL_SOURCES = (
    DocumentType.COMMERCIAL_INVOICE,
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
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
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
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
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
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
    DocumentType.CREDIT_NOTE,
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
    DocumentType.INSURANCE_CERTIFICATE,
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.BILL_OF_MATERIALS,
    DocumentType.NON_MANIPULATION_STATEMENT,
    DocumentType.CERTIFICATE,
    DocumentType.RULES_OR_GUIDANCE,
    DocumentType.INSTRUCTION_PAGE,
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
_PRIMARY_INVOICE_ONLY_FIELDS = {
    "invoice.invoice_number",
    "invoice.invoice_date",
    "invoice.total_amount",
    "currency.transaction_currency",
    "party.seller",
    "party.buyer",
    "reference.invoice_number",
}
_TRANSPORT_AUTHORITY_FIELDS = {
    "valuation.freight_amount",
    "transport.route_from",
    "transport.route_to",
    "transport.route_summary",
    "transport.container_number",
    "currency.freight_currency",
    "reference.transport_reference",
    "reference.container_number",
    "transport.bl_number",
    "transport.voyage",
    "transport.port_of_loading",
    "transport.port_of_discharge",
    "transport.place_of_receipt",
    "transport.place_of_delivery",
}
_TRANSPORT_AUTHORITY_TYPES = {
    DocumentType.FREIGHT_INVOICE,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.BILL_OF_LADING,
    DocumentType.CMR,
    DocumentType.AIR_WAYBILL,
}
_TRANSPORT_CONTEXT_ONLY_FIELDS = {
    "transport.route_from",
    "transport.route_to",
    "transport.route_summary",
    "transport.container_number",
    "reference.transport_reference",
    "reference.container_number",
}
_TRANSPORT_CONTEXT_ONLY_TYPES = {
    DocumentType.TRANSIT_DECLARATION,
    DocumentType.TRANSIT_ITEM_LIST,
}
_REVIEW_ONLY_DECLARATION_INPUT_TYPES = {
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.TEMPORARY_STORAGE_DECLARATION,
    DocumentType.RULES_OR_GUIDANCE,
    DocumentType.INSTRUCTION_PAGE,
}
_NON_DECLARATION_GOODS_LINE_TYPES = {
    DocumentType.CREDIT_NOTE,
    DocumentType.FREIGHT_INVOICE,
    DocumentType.SERVICE_INVOICE,
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.TEMPORARY_STORAGE_DECLARATION,
    DocumentType.TRANSIT_DECLARATION,
    DocumentType.TRANSIT_ITEM_LIST,
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.CERTIFICATE,
    DocumentType.PAYMENT_ORDER,
    DocumentType.RULES_OR_GUIDANCE,
    DocumentType.INSTRUCTION_PAGE,
    DocumentType.OTHER,
    DocumentType.UNKNOWN,
}
_DECLARATION_GOODS_LINE_SUFFIXES = {
    "description",
    "quantity",
    "unit",
    "value",
    "currency",
    "origin_country",
    "hs_code",
    "package_count",
}
_DECLARATION_GOODS_LINE_FIELDS = {
    "goods.line_items",
    *{f"goods.{suffix}" for suffix in _DECLARATION_GOODS_LINE_SUFFIXES},
}
_DECLARATION_GOODS_ROW_AUTHORITY_SUFFIXES = {
    "description",
    "quantity",
    "unit",
    "value",
    "currency",
}
_ORIGIN_AUTHORITY_FIELDS = {
    "country.origin_country",
    "goods.origin_country",
}
_ORIGIN_AUTHORITY_TYPES = {
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.SUPPLIER_DECLARATION,
    DocumentType.COMMERCIAL_INVOICE,
}
_INSURANCE_AUTHORITY_FIELDS = {
    "valuation.insurance_amount",
    "insurance.premium",
    "insurance.insured_amount",
    "insurance.premium_or_cost",
    "insurance.insured_value",
}
_PRIMARY_ROLE = DocumentRole.PRIMARY_GOODS_INVOICE


def source_authority_for_field(
    field_key: str,
    document_type: DocumentType,
    document_role: DocumentRole = DocumentRole.UNKNOWN,
    *,
    source_document: str = "",
    primary_source_documents: set[str] | None = None,
) -> SourceAuthorityDecision:
    """Return field-level source authority for one candidate fact.

    Args:
        field_key: Stable declaration field key.
        document_type: Document family that supplied the fact.
        document_role: Document role that supplied the fact.
        source_document: Source filename for primary-scope checks.
        primary_source_documents: Selected primary commercial invoice scope.

    Returns:
        Source authority decision used for selection, conflict routing, and
        reviewer/audit notes.
    """

    normalized = field_key.strip().casefold()
    primary_documents = primary_source_documents or set()
    if document_type in _REVIEW_ONLY_DECLARATION_INPUT_TYPES:
        return SourceAuthorityDecision(
            selectable=False,
            severity="ignored_ocr_artifact",
            reason=f"{document_type.value}_is_review_only_until_reviewer_confirmed",
        )
    if document_type in _TRANSPORT_CONTEXT_ONLY_TYPES:
        if normalized in _TRANSPORT_CONTEXT_ONLY_FIELDS:
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="transit_document_transport_context_only",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="informational",
            reason=f"{document_type.value}_cannot_populate_goods_origin_or_valuation_fields",
        )
    if normalized in _PRIMARY_INVOICE_ONLY_FIELDS:
        if _is_primary_invoice_source(
            document_type,
            document_role,
            source_document=source_document,
            primary_source_documents=primary_documents,
        ):
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="primary_commercial_invoice_authority",
            )
        if document_type == DocumentType.COMMERCIAL_INVOICE:
            return SourceAuthorityDecision(
                selectable=False,
                severity="review",
                reason="non_primary_commercial_invoice_requires_reviewer_promotion",
            )
        if document_type in {
            DocumentType.FREIGHT_INVOICE,
            DocumentType.INSURANCE_CERTIFICATE,
            DocumentType.SERVICE_INVOICE,
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
            DocumentType.PAYMENT_ORDER,
            DocumentType.RULES_OR_GUIDANCE,
            DocumentType.INSTRUCTION_PAGE,
        }:
            return SourceAuthorityDecision(
                selectable=False,
                severity="ignored_ocr_artifact",
                reason=f"{document_type.value}_cannot_populate_primary_invoice_field",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="informational",
            reason="supporting_document_can_only_corroborate_primary_invoice_field",
        )
    if _is_declaration_goods_row_authority_field(normalized):
        if _is_primary_invoice_source(
            document_type,
            document_role,
            source_document=source_document,
            primary_source_documents=primary_documents,
        ):
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="primary_commercial_invoice_goods_row_authority",
            )
        if document_type is DocumentType.COMMERCIAL_INVOICE:
            return SourceAuthorityDecision(
                selectable=False,
                severity="review",
                reason="non_primary_invoice_goods_row_requires_reviewer_promotion",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="informational",
            reason="supporting_document_goods_text_cannot_create_declaration_row",
        )
    if normalized in _TRANSPORT_AUTHORITY_FIELDS:
        if document_type in _TRANSPORT_AUTHORITY_TYPES:
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="transport_or_freight_document_authority",
            )
        if document_type == DocumentType.COMMERCIAL_INVOICE:
            return SourceAuthorityDecision(
                selectable=False,
                severity="informational",
                reason="commercial_invoice_transport_fact_is_context_only",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="informational",
            reason="document_type_not_authoritative_for_transport_or_freight",
        )
    if (
        document_type in _NON_DECLARATION_GOODS_LINE_TYPES
        and _is_declaration_goods_line_field(normalized)
    ):
        return SourceAuthorityDecision(
            selectable=False,
            severity="ignored_ocr_artifact",
            reason="document_type_cannot_create_declaration_goods_line",
        )
    if document_type == DocumentType.FREIGHT_INVOICE:
        return SourceAuthorityDecision(
            selectable=False,
            severity="ignored_ocr_artifact",
            reason="freight_invoice_cannot_populate_non_freight_field",
        )
    if normalized in _INSURANCE_AUTHORITY_FIELDS:
        if document_type == DocumentType.INSURANCE_CERTIFICATE:
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="insurance_certificate_authority",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="informational",
            reason="document_type_not_authoritative_for_insurance_amount",
        )
    if normalized in _ORIGIN_AUTHORITY_FIELDS:
        if document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
            return SourceAuthorityDecision(
                selectable=True,
                severity="review",
                reason="atr_movement_certificate_is_free_circulation_not_product_origin",
            )
        if document_type in _ORIGIN_AUTHORITY_TYPES:
            return SourceAuthorityDecision(
                selectable=True,
                severity="selected",
                reason="origin_source_authority",
            )
        return SourceAuthorityDecision(
            selectable=False,
            severity="review",
            reason="document_type_not_authoritative_for_product_origin",
        )
    return SourceAuthorityDecision(
        selectable=True,
        severity="selected",
        reason="source_priority_policy",
    )


def _is_primary_invoice_source(
    document_type: DocumentType,
    document_role: DocumentRole,
    *,
    source_document: str,
    primary_source_documents: set[str],
) -> bool:
    """Return whether a source is in the selected primary invoice authority scope."""

    if document_type != DocumentType.COMMERCIAL_INVOICE:
        return False
    if source_document and source_document in primary_source_documents:
        return True
    if not primary_source_documents and document_role in {_PRIMARY_ROLE, DocumentRole.UNKNOWN}:
        return True
    return document_role == _PRIMARY_ROLE


def _is_declaration_goods_line_field(normalized_field: str) -> bool:
    """Return whether a field can authorize a declaration goods row."""

    if normalized_field in _DECLARATION_GOODS_LINE_FIELDS:
        return True
    parts = normalized_field.split(".")
    return (
        len(parts) == 3
        and parts[0] == "goods"
        and parts[2] in _DECLARATION_GOODS_LINE_SUFFIXES
    )


def _is_declaration_goods_row_authority_field(normalized_field: str) -> bool:
    """Return whether a field can establish the existence of an invoice row."""

    if normalized_field == "goods.line_items":
        return True
    parts = normalized_field.split(".")
    suffix = parts[-1] if parts else ""
    return normalized_field.startswith("goods.") and suffix in _DECLARATION_GOODS_ROW_AUTHORITY_SUFFIXES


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
    if field_key == "valuation.freight_amount":
        return _FREIGHT_AMOUNT_SOURCES
    if field_key in {
        "valuation.insurance_amount",
        "insurance.premium",
        "insurance.insured_amount",
        "insurance.premium_or_cost",
        "insurance.insured_value",
    }:
        return _INSURANCE_AMOUNT_SOURCES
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
