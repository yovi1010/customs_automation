"""Best-effort unsigned BG415A XML from current draft job state.

This path never gates on snapshots, readiness, XSD, acknowledgements, TIN, or
LRN. Empty leaves are omitted. Missing identifiers are not invented except
already-generated draft message ids / LRNs stored on the job.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from lxml import etree

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence.review_state import effective_reviewed_rows
from customs_assistant.batch.origin_precedence import (
    effective_origin,
    latest_explicit_origin_override,
)
from customs_assistant.misv.bg415a.codes import bg415a_country_code, bg415a_package_type
from customs_assistant.misv.bg415a.job_adapter import (
    bg415a_export_state_for_job,
    build_bg415a_mapping_context_for_job,
    build_bg415a_metadata_profile_payload_for_job,
    build_bg415a_party_profiles_for_job,
    effective_document_bundle_for_job,
)
from customs_assistant.misv.bg415a.mapper import _decimal_value, map_batch_to_bg415a_draft_declaration
from customs_assistant.misv.bg415a.metadata_profile import load_bg415a_metadata_profile
from customs_assistant.misv.bg415a.models import Bg415ADocumentGroupType, Bg415APartyRole
from customs_assistant.misv.bg415a.xml_writer import (
    _append_decimal,
    _append_text,
    _format_datetime,
    serialize_bg415a_root,
    write_bg415a_draft_xml,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from customs_assistant.misv.bg415a.export_state import Bg415AExportJobState
    from customs_assistant.misv.bg415a.mapper import Bg415AMappingContext

_FILENAME_TOKEN_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")
_MESSAGE_TYPE = "BG415A"


@dataclass(frozen=True)
class WorkInProgressBg415AXml:
    """Unsigned BG415A XML built from whatever is already on the draft job."""

    xml_bytes: bytes
    filename: str
    incomplete: bool = True


class WorkInProgressBg415AExportError(ValueError):
    """Raised when a work-in-progress BG415A XML cannot be built."""


def job_has_draft_lines(job: object) -> bool:
    """Return whether the job has draft goods lines to serialize."""

    return bool(_draft_line_sources(job))


def work_in_progress_bg415a_filename(job: object) -> str:
    """Return the local-review draft XML filename for ``job``."""

    token = _filename_token(getattr(job, "job_id", "job"), fallback="job")
    return f"BG415A_{token}_draft.xml"


def build_work_in_progress_bg415a_xml(
    job: object,
    *,
    generated_at: datetime | None = None,
) -> WorkInProgressBg415AXml:
    """Build unsigned BG415A XML from the current draft job, incomplete included.

    Args:
        job: Batch job carrying draft lines and optional BG415A setup state.
        generated_at: Optional timestamp for deterministic tests.

    Returns:
        XML bytes plus a local-review filename.

    Raises:
        WorkInProgressBg415AExportError: If the job has no draft goods lines.
    """

    if not job_has_draft_lines(job):
        raise WorkInProgressBg415AExportError("Job has no draft lines")

    prepared_at = generated_at or datetime.now(UTC)
    if prepared_at.tzinfo is None:
        prepared_at = prepared_at.replace(tzinfo=UTC)
    else:
        prepared_at = prepared_at.astimezone(UTC)

    lines = current_draft_xml_lines(job)
    xml_bytes = _try_mapped_xml(job, lines=lines, generated_at=prepared_at)
    if xml_bytes is None:
        xml_bytes = _serialize_from_job(job, lines=lines, generated_at=prepared_at)
    # Both complete and incomplete exports retain distinct commercial roles.
    root = deepcopy(etree.fromstring(xml_bytes))
    shipment = root.find("GOODSSHIPMENT")
    if shipment is not None:
        parties = build_bg415a_party_profiles_for_job(job)
        for tag, role, before in (
            ("BUYER", "buyer", {"CONSIGNMENT", "GOODITEM", "IMPORTER", "DeliveryTerms", "SupportingDocument"}),
            ("SELLER", "seller", {"DeliveryTerms", "PreviousDocument", "SupportingDocument", "AdditionalReference", "AdditionalInformation"}),
        ):
            if shipment.find(tag) is None:
                holder = etree.Element("holder")
                _append_party(holder, tag, parties[role])
                if len(holder):
                    index = next((i for i, child in enumerate(shipment) if child.tag in before), len(shipment))
                    shipment.insert(index, holder[0])
    from customs_assistant.misv.bg415a.declaration_edits import apply_declaration_edits
    apply_declaration_edits(root, bg415a_export_state_for_job(job).declaration_field_overrides)
    xml_bytes = serialize_bg415a_root(root)
    return WorkInProgressBg415AXml(
        xml_bytes=xml_bytes,
        filename=work_in_progress_bg415a_filename(job),
        incomplete=True,
    )


def _try_mapped_xml(
    job: object,
    *,
    lines: Sequence[NormalizedDeclarationLine],
    generated_at: datetime,
) -> bytes | None:
    payload = build_bg415a_metadata_profile_payload_for_job(
        job,
        generated_at=generated_at,
        lines=lines,
    )
    if payload is None:
        return None
    metadata_result = load_bg415a_metadata_profile(
        payload,
        batch_id=str(getattr(job, "job_id", "job")),
        batch_goods_lines=tuple(line.model_dump() for line in lines),
    )
    if metadata_result.profile is None:
        return None
    mapping = map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result.profile,
        lines=lines or None,
        context=build_bg415a_mapping_context_for_job(job, lines=lines),
    )
    if mapping.declaration is None:
        return None
    try:
        return write_bg415a_draft_xml(mapping.declaration)
    except ValueError:
        return None


def _serialize_from_job(
    job: object,
    *,
    lines: Sequence[NormalizedDeclarationLine],
    generated_at: datetime,
) -> bytes:
    state = bg415a_export_state_for_job(job)
    context = build_bg415a_mapping_context_for_job(job, lines=lines)
    profile = state.reviewer_profile
    template = state.procedure_template
    goods = _goods_snapshots(lines)
    lrn = _clean_text(state.lrn) or _clean_text(state.generated_lrn)
    message_id = _clean_text(state.message_id)
    lodging_code = _clean_text(state.lodging_office_code) or _clean_text(
        profile.lodging_office_code
    )
    invoice_currency = _clean_text(state.invoice_currency) or _first_currency(goods)
    total_invoiced = _invoice_total_in_currency(goods, invoice_currency)
    total_gross = _sum_decimals(item.gross_mass_kg for item in goods)
    mapped_parties = getattr(context, "parties", None)
    partial_parties = build_bg415a_party_profiles_for_job(job)

    root = etree.Element("BG415A")
    _append_text(root, "Sender", profile.sender)
    _append_text(root, "SenderCode", profile.sender_code)
    _append_text(root, "Recipient", profile.recipient)
    _append_text(root, "RecipientCode", profile.recipient_code)
    _append_text(root, "preparationDateAndTime", _format_datetime(generated_at))
    _append_text(root, "IntConRef", message_id)
    _append_text(root, "TestIndicator", profile.test_indicator)
    _append_text(root, "MessageId", message_id)
    _append_text(root, "MessageType", _MESSAGE_TYPE)

    dechea = etree.SubElement(root, "DECHEA")
    _append_text(dechea, "DeclarationCode", template.declaration_code)
    _append_text(dechea, "Lrn", lrn)
    _append_text(dechea, "DeclarationType", template.declaration_type)
    _append_text(dechea, "AddDeclarationType", template.additional_declaration_type)
    _append_decimal(dechea, "TotalAmountInvoiced", total_invoiced)
    _append_text(dechea, "InvoiceCurrency", invoice_currency)
    _append_decimal(dechea, "TotalGrossMassKg", total_gross)
    _append_text(dechea, "TotalNumberOfItems", len(goods))
    counts = [_as_decimal(item.package_count) for item in goods]
    if counts and all(count is not None and count >= 0 and count == count.to_integral_value() for count in counts):
        _append_decimal(dechea, "TotalPackages", sum(counts, Decimal(0)))

    _append_party(
        root,
        "DECLARANT",
        partial_parties["declarant"],
        _mapped_party(mapped_parties, Bg415APartyRole.DECLARANT),
        tin_only=True,
    )
    _append_party(
        root,
        "EXPORTER",
        partial_parties["exporter"],
        _mapped_party(mapped_parties, Bg415APartyRole.EXPORTER),
    )

    shipment = etree.SubElement(root, "GOODSSHIPMENT")
    _append_consignment(shipment, context)
    for item in goods:
        _append_goods_item(shipment, item, state=state, context=context)
    _append_party(
        shipment,
        "IMPORTER",
        partial_parties["importer"],
        _mapped_party(mapped_parties, Bg415APartyRole.IMPORTER),
    )
    _append_delivery_terms(shipment, context)
    for document in context.document_groups:
        if document.group_type is Bg415ADocumentGroupType.SUPPORTING_DOCUMENT and document.line_id is None:
            element = etree.SubElement(shipment, "SupportingDocument")
            _append_text(element, "referenceNumber", document.reference)
            _append_text(element, "type", document.type_code)

    _append_office(root, "LODGINGOFFICE", lodging_code)
    return serialize_bg415a_root(root)


@dataclass(frozen=True)
class _GoodsSnapshot:
    goods_item_no: int
    description: str | None
    taric_digits: str
    gross_mass_kg: Decimal | None
    net_mass_kg: Decimal | None
    supplementary_units: Decimal | None
    origin_country: str | None
    preferential: bool
    package_count: str | None
    package_type: str | None
    shipping_marks: str | None
    invoice_value: Decimal | None
    currency: str | None


def _goods_snapshots(lines: Sequence[NormalizedDeclarationLine]) -> tuple[_GoodsSnapshot, ...]:
    return tuple(
        _snapshot_from_normalized(line, index)
        for index, line in enumerate(lines, start=1)
    )


def _snapshot_from_normalized(line: NormalizedDeclarationLine, index: int) -> _GoodsSnapshot:
    quantity = _as_decimal(getattr(line, "quantity", None))
    unit = _clean_text(getattr(line, "unit", None))
    supplementary = quantity if unit and unit.lower() not in {"kg", "kgs", "kilogram", "kilograms"} else None
    return _GoodsSnapshot(
        goods_item_no=index,
        description=_clean_text(line.description),
        taric_digits=_digits(line.hs_code),
        gross_mass_kg=_as_decimal(line.gross_mass),
        net_mass_kg=_as_decimal(line.net_mass),
        supplementary_units=supplementary,
        origin_country=bg415a_country_code(line.origin_country),
        preferential=False,
        package_count=_clean_text(line.package_count),
        package_type=bg415a_package_type(line.package_type),
        shipping_marks=None,
        invoice_value=_as_decimal(line.value),
        currency=_clean_text(line.currency),
    )


def _append_goods_item(
    parent: etree._Element,
    item: _GoodsSnapshot,
    *,
    state: Bg415AExportJobState,
    context: Bg415AMappingContext,
) -> None:
    element = etree.SubElement(parent, "GOODITEM")
    _append_text(element, "GoodsItemNo", item.goods_item_no)
    _append_commodity(element, item)
    dispatch = _clean_text(getattr(context, "country_of_dispatch", None))
    if dispatch:
        export_country = etree.SubElement(element, "EXPORTCOUNTRY")
        _append_text(export_country, "CountryOfDispatch", dispatch.upper())
    _append_procedure(element, state)
    if item.origin_country:
        origin = etree.SubElement(element, "ORIGIN")
        tag = "CountryOfPrefOrigin" if item.preferential else "CountryOfOrigin"
        _append_text(origin, tag, item.origin_country)
    if item.package_count or item.package_type or item.shipping_marks:
        packaging = etree.SubElement(element, "PACKAGING")
        _append_text(packaging, "ShippingMarks", item.shipping_marks)
        _append_text(packaging, "NumberOfPackages", item.package_count)
        _append_text(packaging, "TypeOfPackages", item.package_type)


def _append_commodity(parent: etree._Element, item: _GoodsSnapshot) -> None:
    hs6, cn2, taric2 = _commodity_parts(item.taric_digits)
    has_measures = any(
        value is not None
        for value in (item.gross_mass_kg, item.net_mass_kg, item.supplementary_units)
    )
    if not item.description and not hs6 and not cn2 and not taric2 and not has_measures:
        return
    commodity = etree.SubElement(parent, "Commodity")
    _append_text(commodity, "descriptionOfGoods", item.description)
    if hs6 or cn2 or taric2:
        code = etree.SubElement(commodity, "CommodityCode")
        _append_text(code, "harmonizedSystemSubheadingCode", hs6)
        _append_text(code, "combinedNomenclatureCode", cn2)
        _append_text(code, "taricCode", taric2)
    if has_measures:
        measures = etree.SubElement(commodity, "GOODSMEASURE")
        _append_decimal(measures, "GrossMassKg", item.gross_mass_kg)
        _append_decimal(measures, "NetMassKg", item.net_mass_kg)
        _append_decimal(measures, "SupplementaryUnits", item.supplementary_units)


def _append_procedure(parent: etree._Element, state: Bg415AExportJobState) -> None:
    template = state.procedure_template
    element = etree.SubElement(parent, "Procedure")
    _append_text(element, "requestedProcedure", template.requested_procedure)
    _append_text(element, "previousProcedure", template.previous_procedure)
    for code in template.additional_procedures:
        additional = etree.SubElement(element, "AdditionalProcedure")
        _append_text(additional, "additionalProcedure", code)


def _append_party(
    parent: etree._Element,
    tag: str,
    profile_party: object,
    mapped_party: object | None = None,
    *,
    tin_only: bool = False,
) -> None:
    name = _clean_text(getattr(mapped_party, "name", None)) or _clean_text(
        getattr(profile_party, "name", None)
    )
    tin = (
        _clean_text(getattr(mapped_party, "tin", None))
        or _clean_text(getattr(mapped_party, "eori", None))
        or _clean_text(getattr(profile_party, "tin", None))
        or _clean_text(getattr(profile_party, "eori", None))
    )
    if tin_only:
        if not tin:
            return
        element = etree.SubElement(parent, tag)
        _append_text(element, "TIN", tin)
        return
    if not name and not tin:
        return
    element = etree.SubElement(parent, tag)
    _append_text(element, "Name", name)
    _append_text(element, "TIN", tin)


def _mapped_party(parties: object | None, role: Bg415APartyRole) -> object | None:
    if parties is None:
        return None
    attr = {
        Bg415APartyRole.DECLARANT: "declarant",
        Bg415APartyRole.IMPORTER: "importer",
        Bg415APartyRole.EXPORTER: "exporter",
    }.get(role)
    return getattr(parties, attr, None) if attr else None


def _append_office(parent: etree._Element, tag: str, code: str | None) -> None:
    if not code:
        return
    element = etree.SubElement(parent, tag)
    _append_text(element, "CustOfficeCode", code)


def _append_consignment(parent: etree._Element, context: Bg415AMappingContext) -> None:
    transport = getattr(context, "transport", None)
    mode = _clean_text(getattr(transport, "mode", None))
    transport_docs = [
        document
        for document in (getattr(context, "document_groups", ()) or ())
        if getattr(document, "group_type", None) is Bg415ADocumentGroupType.TRANSPORT_DOCUMENT
    ]
    if not mode and not transport_docs:
        return
    consignment = etree.SubElement(parent, "CONSIGNMENT")
    _append_text(consignment, "InlandModeOfTransport", mode)
    for document in transport_docs:
        element = etree.SubElement(consignment, "TransportDocument")
        _append_text(element, "type", getattr(document, "type_code", None))
        _append_text(element, "referenceNumber", getattr(document, "reference", None))


def _append_delivery_terms(parent: etree._Element, context: Bg415AMappingContext) -> None:
    terms = getattr(context, "delivery_terms", None)
    if terms is None:
        return
    incoterm = _clean_text(getattr(terms, "incoterm", None))
    country = _clean_text(getattr(terms, "country", None))
    place = _clean_text(getattr(terms, "place", None))
    if not incoterm and not country and not place:
        return
    element = etree.SubElement(parent, "DeliveryTerms")
    _append_text(element, "incotermCode", incoterm)
    _append_text(element, "country", country)
    _append_text(element, "location", place)


def _draft_line_sources(job: object) -> Sequence[object]:
    return current_draft_xml_lines(job)


def current_draft_xml_lines(job: object) -> tuple[NormalizedDeclarationLine, ...]:
    """Project the single current Draft goods view used by both XML paths.

    Current processed items define membership and declaration order whenever
    they exist.  Their stable normalized/source identity selects one richer
    normalized line for provenance, package type, and document references;
    current item values then replace the declaration fields they carry.  This
    intentionally leaves normalized-only jobs unchanged.

    Raises:
        WorkInProgressBg415AExportError: If a current item could otherwise be
            paired with a different stale normalized line.
    """

    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.provisional_decision import preview_view

    if isinstance(job, BatchJob):
        job = preview_view(job)
    normalized = _normalized_lines(job)
    items = [item for item in (getattr(job, "items", None) or []) if item is not None]
    reviewed_rows = _reviewed_rows_by_source_id(job)
    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshot = getattr(ledger, "current_snapshot", None)
    original_rows = {row.line_id: row for row in getattr(snapshot, "reviewed_rows", ())}
    inactive_ids = set(original_rows) - set(reviewed_rows)
    if not items:
        return tuple(line for line in normalized if line.source_line_id not in inactive_ids)

    normalized_by_line_id = _lines_by_identity(normalized, "line_id")
    normalized_by_source_id = _lines_by_identity(normalized, "source_line_id")
    reviewed_rows = _reviewed_rows_by_source_id(job)
    packet_default = _effective_packet_origin(job)
    current: list[NormalizedDeclarationLine] = []
    selected_line_ids: set[str] = set()

    for index, item in enumerate(items, start=1):
        source_line = _matching_normalized_line(
            item,
            normalized_by_line_id=normalized_by_line_id,
            normalized_by_source_id=normalized_by_source_id,
            normalized_present=bool(normalized),
        )
        line = source_line or _minimal_line_from_item(item, index)
        if line.source_line_id in inactive_ids:
            continue
        if line.line_id in selected_line_ids:
            raise WorkInProgressBg415AExportError(
                "Draft export cannot reconcile duplicate current item identity "
                f"for line '{line.line_id}'."
            )
        selected_line_ids.add(line.line_id)
        reviewed_row = reviewed_rows.get(line.source_line_id)
        current.append(
            _overlay_current_item(
                line,
                item,
                reviewed_row=reviewed_row,
                excluded_fields=_excluded_row_fields(original_rows.get(line.source_line_id), reviewed_row),
                packet_default=packet_default,
            )
        )
    return tuple(current)


def _lines_by_identity(
    lines: Sequence[NormalizedDeclarationLine],
    attribute_name: str,
) -> dict[str, tuple[NormalizedDeclarationLine, ...]]:
    by_identity: dict[str, list[NormalizedDeclarationLine]] = {}
    for line in lines:
        identity = _clean_text(getattr(line, attribute_name, None))
        if identity is not None:
            by_identity.setdefault(identity, []).append(line)
    return {identity: tuple(candidates) for identity, candidates in by_identity.items()}


def _matching_normalized_line(
    item: object,
    *,
    normalized_by_line_id: dict[str, tuple[NormalizedDeclarationLine, ...]],
    normalized_by_source_id: dict[str, tuple[NormalizedDeclarationLine, ...]],
    normalized_present: bool,
) -> NormalizedDeclarationLine | None:
    """Resolve one current item without depending on presentation position."""

    line_id = _clean_text(getattr(item, "line_id", None))
    source_line_id = _clean_text(getattr(item, "source_line_id", None))
    candidates: dict[str, NormalizedDeclarationLine] = {}
    for identity, lookup in (
        (line_id, normalized_by_line_id),
        (source_line_id, normalized_by_source_id),
    ):
        if identity is None:
            continue
        for line in lookup.get(identity, ()):
            candidates[line.line_id] = line
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    if len(candidates) > 1:
        raise WorkInProgressBg415AExportError(
            "Draft export cannot reconcile current item identity to one normalized line."
        )
    if normalized_present:
        identity = source_line_id or line_id or "missing"
        raise WorkInProgressBg415AExportError(
            "Draft export cannot reconcile current item identity "
            f"'{identity}' to the normalized declaration lines."
        )
    return None


def _minimal_line_from_item(item: object, index: int) -> NormalizedDeclarationLine:
    """Build a legacy normalized fallback only when no normalized lines exist."""

    line_id = _clean_text(getattr(item, "line_id", None))
    source_line_id = _clean_text(getattr(item, "source_line_id", None)) or line_id
    if line_id is None or source_line_id is None:
        raise WorkInProgressBg415AExportError(
            "Draft export requires a stable line or source identity for each current item."
        )
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=source_line_id,
        description=str(getattr(item, "description", "") or "").strip(),
        quantity=getattr(item, "quantity", None),
        unit=_clean_text(getattr(item, "unit", None)),
        net_mass=_clean_text(getattr(item, "net_mass", None)),
        gross_mass=_clean_text(getattr(item, "gross_mass", None)),
        package_count=_clean_text(getattr(item, "package_count", None)),
        value=_decimal_text(getattr(item, "invoice_value", None)),
        currency=_clean_text(getattr(item, "currency", None)) or "",
        origin_country=_country(getattr(item, "origin_country", None)),
        hs_code=_clean_text(getattr(item, "taric_code", None)),
    )


def _overlay_current_item(
    line: NormalizedDeclarationLine,
    item: object,
    *,
    reviewed_row: object | None,
    packet_default: str | None,
    excluded_fields: frozenset[str] = frozenset(),
) -> NormalizedDeclarationLine:
    """Overlay declaration values while retaining normalized metadata."""

    updates: dict[str, object] = {}
    for item_attribute, line_attribute in (
        ("description", "description"),
        ("taric_code", "hs_code"),
        ("quantity", "quantity"),
        ("unit", "unit"),
        ("gross_mass", "gross_mass"),
        ("net_mass", "net_mass"),
        ("package_count", "package_count"),
    ):
        value = getattr(item, item_attribute, None)
        if value is not None and (not isinstance(value, str) or value.strip()):
            updates[line_attribute] = value

    invoice_value = _as_decimal(getattr(item, "invoice_value", None))
    if invoice_value is not None:
        updates["value"] = _decimal_text(invoice_value)
    currency = _clean_text(getattr(item, "currency", None))
    if currency is not None:
        updates["currency"] = currency.upper()

    _overlay_reviewed_row(updates, reviewed_row)
    for field in excluded_fields:
        target = "value" if field == "line_value" else field
        updates[target] = "" if target in {"description", "currency"} else None
        if field == "quantity":
            updates["exact_quantity"] = None
        elif field == "line_value":
            updates["exact_value"] = None
    explicit_origin = latest_explicit_origin_override(item)
    origin_source = _clean_text(getattr(item, "origin_country_source", None))
    item_origin = _country(getattr(item, "origin_country", None))
    if explicit_origin is not None or origin_source == "packet_default" or (item_origin is not None and "origin_country" not in excluded_fields):
        updates["origin_country"] = effective_origin(
            item,
            packet_default=packet_default,
        ).country
    return line.model_copy(update=updates, deep=True)


def _overlay_reviewed_row(updates: dict[str, object], row: object | None) -> None:
    """Apply field-scoped reviewed-row decisions, including explicit clears."""

    if row is None:
        return
    description = _clean_text(getattr(row, "description", None))
    if description is not None:
        updates["description"] = description
    quantity = getattr(row, "quantity", None)
    quantity_value = getattr(quantity, "value", None)
    if quantity_value is not None:
        updates["exact_quantity"] = quantity
        updates["quantity"] = float(quantity_value)
    unit = _clean_text(getattr(row, "unit", None))
    if unit is not None:
        updates["unit"] = unit
    currency = _clean_text(getattr(row, "currency", None))
    line_value = getattr(row, "line_value", None)
    line_value_amount = getattr(line_value, "value", None)
    line_value_currency = _clean_text(getattr(line_value, "currency", None))
    if line_value_amount is not None:
        updates["exact_value"] = line_value
        updates["value"] = _decimal_text(line_value_amount)
    if currency is not None or line_value_currency is not None:
        updates["currency"] = (currency or line_value_currency or "").upper()
    row_origin = _country(getattr(row, "origin_country", None))
    if row_origin is not None:
        updates["origin_country"] = row_origin
    cleared_fields = set(getattr(row, "cleared_fields", ()) or ())
    for field_name in ("package_count", "net_mass", "gross_mass"):
        row_value = getattr(row, field_name, None)
        if field_name in cleared_fields:
            updates[field_name] = None
        elif row_value is not None:
            updates[field_name] = row_value


def _excluded_row_fields(original: object | None, effective: object | None) -> frozenset[str]:
    """Identify source values removed by inclusion, without clearing reviewer edits."""

    if original is None or effective is None:
        return frozenset()
    return frozenset(
        field for field in (
            "description", "quantity", "unit", "line_value", "currency",
            "origin_country", "package_count", "net_mass", "gross_mass",
        )
        if getattr(original, field, None) not in (None, "")
        and getattr(effective, field, None) in (None, "")
    )


def _reviewed_rows_by_source_id(job: object) -> dict[str, object]:
    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshot = getattr(ledger, "current_snapshot", None)
    rows = getattr(snapshot, "reviewed_rows", ()) if snapshot is not None else ()
    bundle = effective_document_bundle_for_job(job)
    if snapshot is not None and bundle is not None:
        rows = effective_reviewed_rows(snapshot, bundle)
    return {
        row.line_id: row
        for row in rows
        if _clean_text(getattr(row, "line_id", None)) is not None
    }


def _effective_packet_origin(job: object) -> str | None:
    bundle = effective_document_bundle_for_job(job)
    fact = getattr(getattr(getattr(bundle, "declaration_facts", None), "countries", None), "origin_country", None)
    return _country(getattr(fact, "value", None))


def _normalized_lines(job: object) -> list[NormalizedDeclarationLine]:
    lines = getattr(job, "normalized_declaration_lines", None) or []
    if lines:
        return [line for line in lines if isinstance(line, NormalizedDeclarationLine)]
    # Review can finish before the approved decision stage ever populates the
    # job's normalized rows. Reuse its reviewed packet, never start providers.
    bundle = effective_document_bundle_for_job(job)
    if bundle is None:
        return []
    from customs_assistant.batch.declaration_lines import normalize_declaration_lines

    return list(normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={d.filename: d.document_type for d in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        primary_goods_document_id=bundle.primary_goods_document_id,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(include_adjustments=False),
        entity_graph=bundle.entity_graph, document_records=bundle.documents,
    ).lines)


def _commodity_parts(digits: str) -> tuple[str | None, str | None, str | None]:
    if len(digits) >= 10:
        return digits[:6], digits[6:8], digits[8:10]
    if len(digits) >= 8:
        return digits[:6], digits[6:8], None
    if len(digits) >= 6:
        return digits[:6], None, None
    return None, None, None


def _first_currency(goods: Sequence[_GoodsSnapshot]) -> str | None:
    for item in goods:
        if item.currency:
            return item.currency.upper()
    return None


def _invoice_total_in_currency(
    goods: Sequence[_GoodsSnapshot],
    invoice_currency: str | None,
) -> Decimal | None:
    """Return a complete invoice-only total when all line currencies agree."""

    expected_currency = _currency_key(invoice_currency)
    if expected_currency is None:
        return None
    if any(item.invoice_value is None for item in goods):
        return None
    if any(_currency_key(item.currency) != expected_currency for item in goods):
        return None
    return _sum_decimals(item.invoice_value for item in goods)


def _currency_key(value: str | None) -> str | None:
    cleaned = _clean_text(value)
    return cleaned.upper() if cleaned else None


def _sum_decimals(values: Iterable[Decimal | None]) -> Decimal | None:
    present = list(values)
    if not present or any(value is None for value in present):
        return None
    return sum((value for value in present if value is not None), Decimal("0"))


def _as_decimal(value: object | None) -> Decimal | None:
    if isinstance(value, bool):
        return None
    parsed = _decimal_value(value)
    return parsed if parsed is not None and parsed.is_finite() else None


def _decimal_text(value: object | None) -> str | None:
    """Return a non-scientific decimal string for normalized line fields."""

    decimal_value = _as_decimal(value)
    return format(decimal_value, "f") if decimal_value is not None else None


def _digits(value: object | None) -> str:
    if value is None:
        return ""
    return "".join(ch for ch in str(value) if ch.isdigit())


def _country(value: object | None) -> str | None:
    text = _clean_text(value)
    return text.upper() if text else None


def _clean_text(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _filename_token(value: object, *, fallback: str) -> str:
    cleaned = _FILENAME_TOKEN_PATTERN.sub("_", str(value).strip()).strip("._-")
    return cleaned or fallback


__all__ = [
    "WorkInProgressBg415AExportError",
    "WorkInProgressBg415AXml",
    "build_work_in_progress_bg415a_xml",
    "job_has_draft_lines",
    "work_in_progress_bg415a_filename",
]
