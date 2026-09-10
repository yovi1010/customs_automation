"""Pin exactly one packet primary to the user-marked upload file."""

from __future__ import annotations

import re
from collections.abc import Sequence

from customs_assistant.batch.document_intelligence.models import (
    DocumentInput,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    document_evidence_uses,
)

_SEGMENT_FILENAME_RE = re.compile(r"^(?P<name>.+)#pages=(?P<pages>.+)$")

_INVOICE_LIKE_TYPES = frozenset(
    {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PROFORMA_INVOICE,
        DocumentType.CREDIT_NOTE,
        DocumentType.SERVICE_INVOICE,
        DocumentType.CUSTOMS_VALUE_DECLARATION,
    }
)

_TRANSPORT_TYPES = frozenset(
    {
        DocumentType.FREIGHT_INVOICE,
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.SEA_WAYBILL,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
        DocumentType.RAIL_WAYBILL,
        DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT,
        DocumentType.CARGO_MANIFEST,
        DocumentType.TIR_CARNET,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }
)

_PACKING_TYPES = frozenset(
    {
        DocumentType.PACKING_LIST,
        DocumentType.DELIVERY_NOTE,
        DocumentType.WEIGHT_CERTIFICATE,
        DocumentType.FUMIGATION_CERTIFICATE,
    }
)

_ORIGIN_TYPES = frozenset(
    {
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.EUR1_MOVEMENT_CERTIFICATE,
        DocumentType.EUR_MED_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentType.SUPPLIER_DECLARATION,
    }
)

_GOODS_DETAIL_TYPES = frozenset(
    {
        DocumentType.BILL_OF_MATERIALS,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.HEALTH_CERTIFICATE,
        DocumentType.VETERINARY_CERTIFICATE,
        DocumentType.PHYTOSANITARY_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_CONFORMITY,
        DocumentType.MILL_TEST_CERTIFICATE,
        DocumentType.SAFETY_DATA_SHEET,
        DocumentType.TECHNICAL_SHEET,
    }
)

_BLOCKED_COMMERCIAL_INVOICE_RESTART_TYPES = (
    {
        DocumentType.SERVICE_INVOICE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.INSURANCE_CERTIFICATE,
        DocumentType.PAYMENT_ORDER,
    }
    | _TRANSPORT_TYPES
    | _PACKING_TYPES
    | _ORIGIN_TYPES
)


def upload_filename(name: str) -> str:
    """Return the uploaded filename, stripping page-segment suffixes."""

    raw = str(name or "").strip()
    match = _SEGMENT_FILENAME_RE.match(raw)
    return match.group("name") if match else raw


def record_upload_filename(record: DocumentRecord) -> str:
    """Return the parent upload name for one reconciled record."""

    parent = str(record.parent_filename or "").strip()
    if parent:
        return parent
    return upload_filename(record.filename)


def filenames_match_upload(left: str, right: str) -> bool:
    """Return whether two names refer to the same uploaded file."""

    first = upload_filename(left)
    second = upload_filename(right)
    if not first or not second:
        return False
    return first.casefold() == second.casefold()


def user_primary_filename(inputs: Sequence[DocumentInput]) -> str:
    """Return the reviewer-marked primary upload filename, if any."""

    for document in inputs:
        if not (document.is_primary or document.primary_selection_intent):
            continue
        name = str(document.parent_filename or document.filename or "").strip()
        if name:
            return upload_filename(name)
    return ""


def supporting_role_for_document_type(document_type: DocumentType) -> DocumentRole:
    """Return the non-primary family role for a document type."""

    if document_type in _INVOICE_LIKE_TYPES:
        return DocumentRole.SUPPORTING_VALUATION
    if document_type in _TRANSPORT_TYPES:
        return DocumentRole.SUPPORTING_TRANSPORT
    if document_type in _PACKING_TYPES:
        return DocumentRole.SUPPORTING_PACKING
    if document_type in _ORIGIN_TYPES:
        return DocumentRole.SUPPORTING_ORIGIN
    if document_type in _GOODS_DETAIL_TYPES:
        return DocumentRole.SUPPORTING_GOODS_DETAIL
    if document_type is DocumentType.INSURANCE_CERTIFICATE:
        return DocumentRole.SUPPORTING_VALUATION
    return DocumentRole.UNKNOWN


def commercial_invoice_restart_allowed(
    current_type: DocumentType,
    target_type: DocumentType,
    *,
    filename: str,
    user_primary_filename: str,
) -> bool:
    """Return whether an editor may restart this file onto a commercial invoice."""

    if target_type is not DocumentType.COMMERCIAL_INVOICE:
        return True
    if user_primary_filename:
        return filenames_match_upload(filename, user_primary_filename)
    if current_type not in _BLOCKED_COMMERCIAL_INVOICE_RESTART_TYPES:
        return True
    return filenames_match_upload(filename, user_primary_filename)


def schema_role_for_record(
    schema_role: DocumentRole,
    *,
    filename: str,
    user_primary_filename: str,
    document_type: DocumentType,
) -> DocumentRole:
    """Return the role a schema may stamp without creating a second primary."""

    if schema_role is not DocumentRole.PRIMARY_GOODS_INVOICE:
        return schema_role
    if filenames_match_upload(filename, user_primary_filename):
        return DocumentRole.PRIMARY_GOODS_INVOICE
    return supporting_role_for_document_type(document_type)


def pin_user_primary_records(
    records: Sequence[DocumentRecord],
    user_primary_filename: str,
) -> DocumentRecord | None:
    """Keep ``PRIMARY_GOODS_INVOICE`` on one goods-invoice segment.

    Reviewer primary marks an uploaded file, not every page segment inside
    it. Only a record that is already ``PRIMARY_GOODS_INVOICE`` on that
    file is kept as primary, preferring a commercial invoice and then any
    other invoice-like primary. Reviewer-overridden supporting invoices
    are not promoted. Extra invoice-like primaries on other files become
    supporting valuation records.

    Args:
        records: Shipment document records after merge or editor enrich.
        user_primary_filename: Upload radio filename, if the reviewer marked one.

    Returns:
        One remaining primary record, or ``None`` when no primary remains.
    """

    primary_name = upload_filename(user_primary_filename)
    if primary_name:
        selected = next(
            (
                record
                for record in records
                if record.role is DocumentRole.PRIMARY_GOODS_INVOICE
                and filenames_match_upload(record_upload_filename(record), primary_name)
                and record.document_type is DocumentType.COMMERCIAL_INVOICE
            ),
            None,
        )
        if selected is None:
            selected = next(
                (
                    record
                    for record in records
                    if record.role is DocumentRole.PRIMARY_GOODS_INVOICE
                    and filenames_match_upload(record_upload_filename(record), primary_name)
                    and record.document_type in _INVOICE_LIKE_TYPES
                ),
                None,
            )
        for record in records:
            if record.role is DocumentRole.IGNORE:
                continue
            if record is selected:
                continue
            if record.role is DocumentRole.PRIMARY_GOODS_INVOICE or (
                record.document_type is DocumentType.COMMERCIAL_INVOICE
                and not filenames_match_upload(record_upload_filename(record), primary_name)
            ):
                _demote_extra_primary_invoice(record)
        return _first_primary_record(records)

    kept_file = ""
    for record in records:
        if record.role is not DocumentRole.PRIMARY_GOODS_INVOICE:
            continue
        file_key = record_upload_filename(record)
        if not kept_file:
            kept_file = file_key
            continue
        if filenames_match_upload(file_key, kept_file):
            continue
        _demote_extra_primary_invoice(record)
    for record in records:
        if (
            record.document_type is DocumentType.COMMERCIAL_INVOICE
            and record.role is not DocumentRole.PRIMARY_GOODS_INVOICE
        ):
            _demote_extra_primary_invoice(record)
    return _first_primary_record(records)


def _first_primary_record(records: Sequence[DocumentRecord]) -> DocumentRecord | None:
    return next(
        (
            record
            for record in records
            if record.role is DocumentRole.PRIMARY_GOODS_INVOICE
        ),
        None,
    )


def _set_role(record: DocumentRecord, role: DocumentRole) -> None:
    if record.role is role:
        return
    record.role = role
    record.usable_for = document_evidence_uses(record.document_type, record.role)


def _demote_extra_primary_invoice(record: DocumentRecord) -> None:
    if record.document_type is DocumentType.COMMERCIAL_INVOICE:
        record.document_type = DocumentType.SERVICE_INVOICE
    record.role = supporting_role_for_document_type(record.document_type)
    record.usable_for = document_evidence_uses(record.document_type, record.role)
