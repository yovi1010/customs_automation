"""Checklist field source gates for packet comparison observations."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from customs_assistant.batch.document_intelligence.models import (
    CURRENT_SHIPMENT_LINKAGES,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_consistency import _FactObservation
from customs_assistant.batch.document_intelligence.primary_pinning import (
    filenames_match_upload,
    upload_filename,
)
from customs_assistant.core.money import looks_like_money_only_text

_GOODS_VALUE_FIELDS = frozenset(
    {
        "invoice.total_amount",
        "invoice.goods_value",
    }
)
_GOODS_DESCRIPTION_FIELDS = frozenset({"goods.description"})
_CURRENCY_FIELDS = frozenset({"currency.transaction_currency"})
_TRANSPORT_IDENTITY_FIELDS = frozenset(
    {
        "transport.mode",
        "transport.vessel_or_vehicle",
    }
)
_WEIGHT_PACKAGE_FIELDS = frozenset(
    {
        "package.gross_weight",
        "package.net_weight",
        "package.package_count",
    }
)
_PARTY_FIELDS = frozenset({"party.seller", "party.buyer"})

_NON_GOODS_CURRENCY_TYPES = frozenset(
    {
        DocumentType.SERVICE_INVOICE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.INSURANCE_CERTIFICATE,
        DocumentType.PAYMENT_ORDER,
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.PRIOR_CUSTOMS_CALCULATION,
        DocumentType.CUSTOMS_VALUE_DECLARATION,
        DocumentType.PACKING_LIST,
        DocumentType.CMR,
        DocumentType.BILL_OF_LADING,
        DocumentType.TRANSPORT_DOCUMENT,
    }
)
_GOODS_CURRENCY_TYPES = frozenset(
    {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
        DocumentType.CREDIT_NOTE,
    }
)
_GOODS_DESCRIPTION_TYPES = frozenset(
    {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.DELIVERY_NOTE,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.EUR1_MOVEMENT_CERTIFICATE,
        DocumentType.EUR_MED_MOVEMENT_CERTIFICATE,
        DocumentType.SUPPLIER_DECLARATION,
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
    }
)
_TRANSPORT_IDENTITY_TYPES = frozenset(
    {
        DocumentType.CMR,
        DocumentType.BILL_OF_LADING,
        DocumentType.SEA_WAYBILL,
        DocumentType.AIR_WAYBILL,
        DocumentType.RAIL_WAYBILL,
        DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT,
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
    }
)
_PREFERRED_WEIGHT_TYPES = frozenset(
    {
        DocumentType.PACKING_LIST,
        DocumentType.WEIGHT_CERTIFICATE,
        DocumentType.DELIVERY_NOTE,
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
    }
)
_SAMPLE_WEIGHT_TYPES = frozenset(
    {
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.HEALTH_CERTIFICATE,
    }
)
_GATED_CURRENT_SHIPMENT_FIELDS = (
    _GOODS_VALUE_FIELDS | _TRANSPORT_IDENTITY_FIELDS | _WEIGHT_PACKAGE_FIELDS
)
_INVOICE_PARTY_TYPES = frozenset(
    {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.DELIVERY_NOTE,
        DocumentType.CREDIT_NOTE,
    }
)
_TRANSPORT_PARTY_TYPES = frozenset(
    {
        DocumentType.CMR,
        DocumentType.BILL_OF_LADING,
        DocumentType.SEA_WAYBILL,
        DocumentType.AIR_WAYBILL,
        DocumentType.RAIL_WAYBILL,
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT,
    }
)


def source_is_user_primary(
    source_document: str,
    primary_documents: set[str],
) -> bool:
    """Return whether an observation comes from the user-marked primary file."""

    if not source_document or source_document == "bundle":
        return False
    if source_document in primary_documents:
        return True
    source_key = upload_filename(source_document)
    return any(
        filenames_match_upload(source_key, item) for item in primary_documents if item
    )


def checklist_source_rank(
    field_key: str,
    observation: _FactObservation,
    *,
    primary_documents: set[str],
) -> int:
    """Return a higher rank for preferred checklist sources."""

    is_primary = source_is_user_primary(observation.source_document, primary_documents)
    document_type = observation.source_document_type
    if field_key in _WEIGHT_PACKAGE_FIELDS:
        if document_type in _PREFERRED_WEIGHT_TYPES or is_primary:
            return 3
        if document_type in _SAMPLE_WEIGHT_TYPES:
            return 0
        return 1
    if is_primary:
        return 2
    return 1


def source_shipment_linkages(bundle: object) -> dict[str, DocumentShipmentLinkage]:
    """Map source filenames to shipment linkage for the current packet.

    Args:
        bundle: Reconciled document bundle.

    Returns:
        Filename to shipment-linkage mapping. Empty when no entity links exist.
    """

    from customs_assistant.batch.document_intelligence.models import DocumentBundle

    if not isinstance(bundle, DocumentBundle):
        return {}
    mapping: dict[str, DocumentShipmentLinkage] = {}
    for record in bundle.documents:
        if record.role == DocumentRole.PRIMARY_GOODS_INVOICE and record.filename:
            mapping[record.filename] = DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
    records_by_id = {
        record.document_id or record.segment_id: record
        for record in bundle.documents
        if record.document_id or record.segment_id
    }
    primary_ids = {
        record.document_id or record.segment_id
        for record in bundle.documents
        if record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        and (record.document_id or record.segment_id)
    }
    for link in bundle.entity_graph.links:
        record = records_by_id.get(link.source_entity_id)
        if record is None or not record.filename:
            continue
        if primary_ids and link.target_entity_id not in primary_ids:
            continue
        try:
            mapping[record.filename] = DocumentShipmentLinkage(link.shipment_linkage)
        except ValueError:
            continue
    if bundle.primary_goods_document:
        mapping.setdefault(
            bundle.primary_goods_document,
            DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT,
        )
    return mapping


def filter_checklist_observations(
    field_key: str,
    observations: Sequence[_FactObservation],
    *,
    primary_documents: set[str],
    source_linkages: Mapping[str, DocumentShipmentLinkage] | None = None,
) -> list[_FactObservation]:
    """Return observations allowed to compete on one checklist field."""

    allowed = [
        observation
        for observation in observations
        if _observation_allowed(
            field_key,
            observation,
            primary_documents=primary_documents,
            source_linkages=source_linkages,
        )
    ]
    if field_key in _WEIGHT_PACKAGE_FIELDS:
        preferred = [
            observation
            for observation in allowed
            if observation.source_document_type in _PREFERRED_WEIGHT_TYPES
            or source_is_user_primary(observation.source_document, primary_documents)
        ]
        if preferred:
            return [
                observation
                for observation in allowed
                if observation.source_document_type not in _SAMPLE_WEIGHT_TYPES
            ]
    return allowed


def _observation_allowed(
    field_key: str,
    observation: _FactObservation,
    *,
    primary_documents: set[str],
    source_linkages: Mapping[str, DocumentShipmentLinkage] | None = None,
) -> bool:
    document_type = observation.source_document_type
    if field_key in {"package.gross_weight", "package.net_weight"} and (
        observation.field_key.startswith(("goods.", "goods["))
        or observation.field_key.startswith("package.row.")
    ):
        # Shipment totals and their component rows are different measurements.
        # Complete row sums are promoted separately by package reconciliation.
        return False
    is_primary = source_is_user_primary(observation.source_document, primary_documents)
    if (
        field_key in _GATED_CURRENT_SHIPMENT_FIELDS
        and source_linkages
        and not is_primary
        and observation.source_document not in {"", "bundle"}
        and observation.source_document in source_linkages
        and source_linkages[observation.source_document] not in CURRENT_SHIPMENT_LINKAGES
    ):
        return False
    if field_key == "incoterm.code" and document_type in _SAMPLE_WEIGHT_TYPES:
        return bool(re.search(r"incoterms?|delivery\s+terms|terms\s+of\s+delivery|условия\s+на\s+доставка", observation.excerpt, re.I))
    if field_key == "invoice.invoice_number":
        # Supporting documents carry many unrelated identifiers. A field name
        # assigned by extraction is insufficient evidence of invoice semantics.
        excerpt = observation.excerpt
        invoice_label = re.search(r"\b(?:invoice|фактур[а-я]*|fatura)\b", excerpt, re.I)
        wrong_label = re.search(r"vehicle|truck|container|approval|камион|контейнер", excerpt, re.I)
        if wrong_label and not invoice_label:
            return False
        return bool(invoice_label) or is_primary or document_type == DocumentType.COMMERCIAL_INVOICE
    if field_key in _GOODS_VALUE_FIELDS:
        if document_type in _NON_GOODS_CURRENCY_TYPES:
            return False
        if observation.source_document in {"", "bundle"}:
            return True
        return is_primary
    if field_key in _GOODS_DESCRIPTION_FIELDS:
        if looks_like_money_only_text(str(observation.value or "")):
            return False
        return is_primary or document_type in _GOODS_DESCRIPTION_TYPES
    if field_key in _CURRENCY_FIELDS:
        if document_type in _NON_GOODS_CURRENCY_TYPES:
            return False
        return is_primary or document_type in _GOODS_CURRENCY_TYPES
    if field_key in _TRANSPORT_IDENTITY_FIELDS:
        return is_primary or document_type in _TRANSPORT_IDENTITY_TYPES
    if field_key in _PARTY_FIELDS:
        if _party_value_is_placeholder(observation.value):
            return False
        if (
            field_key == "party.seller"
            and observation.field_key == "party.exporter"
            and document_type == DocumentType.CERTIFICATE_OF_ORIGIN
        ):
            return True
        if is_primary or document_type in _INVOICE_PARTY_TYPES:
            return True
        return document_type in _TRANSPORT_PARTY_TYPES
    return True


def _party_value_is_placeholder(value: object) -> bool:
    from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.party import (
        party_value_is_placeholder,
    )

    return party_value_is_placeholder(str(value or ""))
