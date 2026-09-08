"""Best-effort unsigned BG415A XML from current draft job state.

This path never gates on snapshots, readiness, XSD, acknowledgements, TIN, or
LRN. Empty leaves are omitted. Missing identifiers are not invented except
already-generated draft message ids / LRNs stored on the job.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from lxml import etree

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.misv.bg415a.job_adapter import (
    bg415a_export_state_for_job,
    build_bg415a_mapping_context_for_job,
    build_bg415a_metadata_profile_payload_for_job,
)
from customs_assistant.misv.bg415a.mapper import map_batch_to_bg415a_draft_declaration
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
    from customs_assistant.batch.models import ProcessedLineItem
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

    xml_bytes = _try_mapped_xml(job, generated_at=prepared_at)
    if xml_bytes is None:
        xml_bytes = _serialize_from_job(job, generated_at=prepared_at)
    return WorkInProgressBg415AXml(
        xml_bytes=xml_bytes,
        filename=work_in_progress_bg415a_filename(job),
        incomplete=True,
    )


def _try_mapped_xml(job: object, *, generated_at: datetime) -> bytes | None:
    payload = build_bg415a_metadata_profile_payload_for_job(job, generated_at=generated_at)
    if payload is None:
        return None
    lines = _normalized_lines(job)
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
        context=build_bg415a_mapping_context_for_job(job),
    )
    if mapping.declaration is None:
        return None
    try:
        return write_bg415a_draft_xml(mapping.declaration)
    except ValueError:
        return None


def _serialize_from_job(job: object, *, generated_at: datetime) -> bytes:
    state = bg415a_export_state_for_job(job)
    context = build_bg415a_mapping_context_for_job(job)
    profile = state.reviewer_profile
    template = state.procedure_template
    goods = _goods_snapshots(job)
    lrn = _clean_text(state.lrn) or _clean_text(state.generated_lrn)
    message_id = _clean_text(state.message_id)
    lodging_code = _clean_text(state.lodging_office_code) or _clean_text(
        profile.lodging_office_code
    )
    invoice_currency = _clean_text(state.invoice_currency) or _first_currency(goods)
    total_invoiced = _sum_decimals(item.invoice_value for item in goods)
    total_gross = _sum_decimals(item.gross_mass_kg for item in goods)
    mapped_parties = getattr(context, "parties", None)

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

    _append_party(
        root,
        "DECLARANT",
        profile.declarant,
        _mapped_party(mapped_parties, Bg415APartyRole.DECLARANT),
        tin_only=True,
    )
    _append_party(
        root,
        "EXPORTER",
        profile.exporter,
        _mapped_party(mapped_parties, Bg415APartyRole.EXPORTER),
    )

    shipment = etree.SubElement(root, "GOODSSHIPMENT")
    _append_consignment(shipment, context)
    for item in goods:
        _append_goods_item(shipment, item, state=state, context=context)
    _append_party(
        shipment,
        "IMPORTER",
        profile.importer,
        _mapped_party(mapped_parties, Bg415APartyRole.IMPORTER),
    )
    _append_delivery_terms(shipment, context)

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


def _goods_snapshots(job: object) -> tuple[_GoodsSnapshot, ...]:
    items = [item for item in (getattr(job, "items", None) or []) if item is not None]
    if items:
        return tuple(
            _snapshot_from_processed(item, index)
            for index, item in enumerate(items, start=1)
        )
    lines = _normalized_lines(job)
    return tuple(
        _snapshot_from_normalized(line, index)
        for index, line in enumerate(lines, start=1)
    )


def _snapshot_from_processed(item: ProcessedLineItem, index: int) -> _GoodsSnapshot:
    quantity = _as_decimal(getattr(item, "quantity", None))
    unit = _clean_text(getattr(item, "unit", None))
    supplementary = quantity if unit and unit.lower() not in {"kg", "kgs", "kilogram", "kilograms"} else None
    invoice_value = _as_decimal(getattr(item, "customs_value", None))
    if invoice_value is None:
        invoice_value = _as_decimal(getattr(item, "invoice_value", None))
    return _GoodsSnapshot(
        goods_item_no=int(getattr(item, "line_number", None) or index),
        description=_clean_text(getattr(item, "description", None)),
        taric_digits=_digits(getattr(item, "taric_code", None)),
        gross_mass_kg=_as_decimal(getattr(item, "gross_mass", None)),
        net_mass_kg=_as_decimal(getattr(item, "net_mass", None)),
        supplementary_units=supplementary,
        origin_country=_country(getattr(item, "origin_country", None)),
        preferential=bool(getattr(item, "preference_eligible", False)),
        package_count=_clean_text(getattr(item, "package_count", None)),
        package_type=None,
        shipping_marks=None,
        invoice_value=invoice_value,
        currency=_clean_text(getattr(item, "currency", None)),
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
        origin_country=_country(line.origin_country),
        preferential=False,
        package_count=_clean_text(line.package_count),
        package_type=_clean_text(line.package_type),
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
    items = [item for item in (getattr(job, "items", None) or []) if item is not None]
    if items:
        return items
    return _normalized_lines(job)


def _normalized_lines(job: object) -> list[NormalizedDeclarationLine]:
    lines = getattr(job, "normalized_declaration_lines", None) or []
    return [line for line in lines if isinstance(line, NormalizedDeclarationLine)]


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


def _sum_decimals(values: Iterable[Decimal | None]) -> Decimal | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return sum(present, Decimal("0"))


def _as_decimal(value: object | None) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    text = str(value).strip().replace("\u00a0", " ").replace(",", ".")
    if not text:
        return None
    token = text.split()[0]
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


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
