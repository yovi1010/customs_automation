"""Deterministic BG415A unsigned draft XML writer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final
from zoneinfo import ZoneInfo

from lxml import etree

if TYPE_CHECKING:
    from datetime import datetime
    from decimal import Decimal

    from customs_assistant.misv.bg415a.models import (
        Bg415ADeliveryTerms,
        Bg415ADocumentGroup,
        Bg415ADraftDeclaration,
        Bg415AGoodsItem,
        Bg415AGoodsLocation,
        Bg415AGoodsShipment,
        Bg415APackaging,
        Bg415AParty,
    )

_XML_ENCODING: Final = "UTF-8"
_DRAFT_COMMENT: Final = (
    "BG415A unsigned local review draft; not submitted to MISV; "
    "not accepted by Bulgarian Customs; not for submission."
)


def write_bg415a_draft_xml(declaration: Bg415ADraftDeclaration) -> bytes:
    """Serialize a BG415A draft declaration to deterministic unsigned XML.

    Args:
        declaration: Immutable BG415A draft declaration model to serialize.

    Returns:
        UTF-8 encoded BG415A XML bytes with XSD group children emitted in schema order.
    """

    root = etree.Element("BG415A")
    _append_message_header(root, declaration)
    _append_dechea(root, declaration)
    _append_cusdec_group(root, declaration)
    return serialize_bg415a_root(root)


def serialize_bg415a_root(root: etree._Element) -> bytes:
    """Serialize a BG415A element tree as unsigned UTF-8 draft XML.

    Args:
        root: Populated ``BG415A`` root element.

    Returns:
        UTF-8 encoded XML bytes with the unsigned-draft comment.
    """

    tree = etree.ElementTree(root)
    root.addprevious(etree.Comment(_DRAFT_COMMENT))
    return etree.tostring(
        tree,
        encoding=_XML_ENCODING,
        xml_declaration=True,
        pretty_print=True,
    )


def _append_message_header(parent: etree._Element, declaration: Bg415ADraftDeclaration) -> None:
    header = declaration.message_header
    _append_text(parent, "Sender", header.sender)
    _append_text(parent, "SenderCode", header.sender_code)
    _append_text(parent, "Recipient", header.recipient)
    _append_text(parent, "RecipientCode", header.recipient_code)
    _append_text(parent, "preparationDateAndTime", _format_datetime(header.preparation_date_and_time))
    _append_text(parent, "IntConRef", header.interchange_control_reference)
    _append_text(parent, "TestIndicator", header.test_indicator)
    _append_text(parent, "MessageId", header.message_id)
    _append_text(parent, "MessageType", header.message_type)


def _append_dechea(parent: etree._Element, declaration: Bg415ADraftDeclaration) -> None:
    dechea = declaration.dechea
    element = etree.SubElement(parent, "DECHEA")
    _append_text(element, "DeclarationCode", dechea.declaration_code)
    _append_text(element, "Lrn", dechea.lrn)
    _append_text(element, "DeclarationType", dechea.declaration_type)
    _append_text(element, "AddDeclarationType", dechea.additional_declaration_type)
    _append_decimal(element, "TotalAmountInvoiced", dechea.total_amount_invoiced)
    _append_text(element, "InvoiceCurrency", dechea.invoice_currency)
    _append_decimal(element, "TotalGrossMassKg", dechea.total_gross_mass_kg)
    _append_text(element, "TotalNumberOfItems", dechea.total_number_of_items)
    _append_text(element, "TotalPackages", dechea.total_packages)
    if dechea.compensating_product is not None:
        _append_text(element, "CompensatingProduct", int(dechea.compensating_product))


def _append_cusdec_group(parent: etree._Element, declaration: Bg415ADraftDeclaration) -> None:
    parties = declaration.parties
    _append_declarant(parent, parties.declarant)
    _append_trader(parent, "EXPORTER", parties.exporter)
    _append_goods_shipment(parent, declaration.goods_shipment, parties.importer)
    _append_customs_office(parent, "LODGINGOFFICE", declaration.customs_offices.lodging_office.code)
    presentation = declaration.customs_offices.presentation_office
    if presentation is not None:
        _append_customs_office(parent, "PRESENTATIONOFFICE", presentation.code)
    supervising = declaration.customs_offices.supervising_office
    if supervising is not None:
        _append_customs_office(parent, "SUPERVISINGOFFICE", supervising.code)


def _append_declarant(parent: etree._Element, party: Bg415AParty) -> None:
    identifier = party.tin or party.eori
    if not identifier:
        return
    element = etree.SubElement(parent, "DECLARANT")
    _append_text(element, "TIN", identifier)


def _append_trader(parent: etree._Element, tag: str, party: Bg415AParty) -> None:
    element = etree.SubElement(parent, tag)
    _append_text(element, "Name", party.name)
    _append_text(element, "TIN", party.tin or party.eori)


def _append_goods_shipment(
    parent: etree._Element,
    shipment: Bg415AGoodsShipment,
    importer: Bg415AParty,
) -> None:
    element = etree.SubElement(parent, "GOODSSHIPMENT")
    _append_consignment(element, shipment)
    for item in shipment.goods_items:
        _append_goods_item(element, item)
    _append_trader(element, "IMPORTER", importer)
    if shipment.delivery_terms is not None:
        _append_delivery_terms(element, shipment.delivery_terms)
    _append_shipment_document_groups(element, shipment)


def _append_consignment(parent: etree._Element, shipment: Bg415AGoodsShipment) -> None:
    has_goods_location = _has_goods_location(shipment.goods_location)
    has_transport_documents = bool(shipment.transport_documents)
    has_transport_mode = bool(shipment.transport and shipment.transport.mode)
    if not (has_goods_location or has_transport_documents or has_transport_mode):
        return

    element = etree.SubElement(parent, "CONSIGNMENT")
    if shipment.transport is not None:
        _append_text(element, "InlandModeOfTransport", shipment.transport.mode)
    if shipment.goods_location is not None:
        _append_goods_location(element, shipment.goods_location)
    for document in shipment.transport_documents:
        _append_transport_document(element, document)


def _append_goods_location(parent: etree._Element, location: Bg415AGoodsLocation) -> None:
    if not _has_goods_location(location):
        return
    element = etree.SubElement(parent, "LocationOfGoods")
    _append_text(element, "typeOfLocation", location.location_type)
    _append_text(element, "qualifierOfIdentification", location.qualifier)


def _append_goods_item(parent: etree._Element, item: Bg415AGoodsItem) -> None:
    element = etree.SubElement(parent, "GOODITEM")
    _append_text(element, "GoodsItemNo", item.goods_item_no)
    _append_commodity(element, item)
    _append_export_country(element, item)
    _append_procedure(element, item)
    _append_origin(element, item)
    for package in item.packages:
        _append_packaging(element, package)
    for document in item.previous_documents:
        _append_previous_document(element, document, goods_item_no=item.goods_item_no)
    for document in item.supporting_documents:
        _append_supporting_document(element, document)
    for document in item.transport_documents:
        _append_transport_document(element, document)
    for reference in item.additional_references:
        _append_additional_reference(element, reference)
    for information in item.additional_information:
        _append_additional_information(element, information)


def _append_commodity(parent: etree._Element, item: Bg415AGoodsItem) -> None:
    element = etree.SubElement(parent, "Commodity")
    _append_text(element, "descriptionOfGoods", item.description)
    commodity_code = etree.SubElement(element, "CommodityCode")
    commodity = item.commodity
    _append_text(
        commodity_code,
        "harmonizedSystemSubheadingCode",
        commodity.harmonized_system_subheading_code,
    )
    _append_text(commodity_code, "combinedNomenclatureCode", commodity.combined_nomenclature_code)
    _append_text(commodity_code, "taricCode", commodity.taric_code)

    measures = etree.SubElement(element, "GOODSMEASURE")
    _append_decimal(measures, "GrossMassKg", item.measures.gross_mass_kg)
    _append_decimal(measures, "NetMassKg", item.measures.net_mass_kg)
    _append_decimal(measures, "SupplementaryUnits", item.measures.supplementary_units)


def _append_procedure(parent: etree._Element, item: Bg415AGoodsItem) -> None:
    element = etree.SubElement(parent, "Procedure")
    _append_text(element, "requestedProcedure", item.procedure.requested_procedure)
    _append_text(element, "previousProcedure", item.procedure.previous_procedure)
    for procedure in item.procedure.additional_procedures:
        additional = etree.SubElement(element, "AdditionalProcedure")
        _append_text(additional, "additionalProcedure", procedure.code)


def _append_export_country(parent: etree._Element, item: Bg415AGoodsItem) -> None:
    country = getattr(item, "country_of_dispatch", None)
    if not country:
        return
    element = etree.SubElement(parent, "EXPORTCOUNTRY")
    _append_text(element, "CountryOfDispatch", country)


def _append_origin(parent: etree._Element, item: Bg415AGoodsItem) -> None:
    element = etree.SubElement(parent, "ORIGIN")
    claim_type = getattr(item.origin.claim_type, "value", item.origin.claim_type)
    tag = "CountryOfPrefOrigin" if claim_type == "preferential" else "CountryOfOrigin"
    _append_text(element, tag, item.origin.country)


def _append_packaging(parent: etree._Element, package: Bg415APackaging) -> None:
    element = etree.SubElement(parent, "PACKAGING")
    _append_text(element, "ShippingMarks", package.shipping_marks)
    _append_text(element, "NumberOfPackages", package.number_of_packages)
    _append_text(element, "TypeOfPackages", package.type_of_packages)


def _append_shipment_document_groups(parent: etree._Element, shipment: Bg415AGoodsShipment) -> None:
    for document in shipment.previous_documents:
        _append_previous_document(parent, document)
    for document in shipment.supporting_documents:
        _append_supporting_document(parent, document)
    for reference in shipment.additional_references:
        _append_additional_reference(parent, reference)
    for information in shipment.additional_information:
        _append_additional_information(parent, information)


def _append_previous_document(
    parent: etree._Element,
    document: Bg415ADocumentGroup,
    *,
    goods_item_no: int | None = None,
) -> None:
    element = etree.SubElement(parent, "PreviousDocument")
    _append_text(element, "referenceNumber", document.reference)
    _append_text(element, "type", document.type_code)
    _append_text(element, "goodsItemIdentifier", goods_item_no)


def _append_supporting_document(parent: etree._Element, document: Bg415ADocumentGroup) -> None:
    element = etree.SubElement(parent, "SupportingDocument")
    _append_text(element, "referenceNumber", document.reference)
    _append_text(element, "type", document.type_code)


def _append_transport_document(parent: etree._Element, document: Bg415ADocumentGroup) -> None:
    element = etree.SubElement(parent, "TransportDocument")
    _append_text(element, "type", document.type_code)
    _append_text(element, "referenceNumber", document.reference)


def _append_additional_reference(parent: etree._Element, document: Bg415ADocumentGroup) -> None:
    element = etree.SubElement(parent, "AdditionalReference")
    _append_text(element, "type", document.type_code)
    _append_text(element, "referenceNumber", document.reference)


def _append_additional_information(parent: etree._Element, document: Bg415ADocumentGroup) -> None:
    element = etree.SubElement(parent, "AdditionalInformation")
    _append_text(element, "type", document.type_code)
    _append_text(element, "text", document.reference)


def _append_delivery_terms(parent: etree._Element, delivery_terms: Bg415ADeliveryTerms) -> None:
    element = etree.SubElement(parent, "DeliveryTerms")
    _append_text(element, "incotermCode", delivery_terms.incoterm)
    _append_text(element, "country", delivery_terms.country)
    _append_text(element, "location", delivery_terms.place)


def _append_customs_office(parent: etree._Element, tag: str, code: str) -> None:
    element = etree.SubElement(parent, tag)
    _append_text(element, "CustOfficeCode", code)


def _append_decimal(parent: etree._Element, tag: str, value: Decimal | None) -> None:
    if value is None:
        return
    _append_text(parent, tag, _format_decimal(value))


def _append_text(parent: etree._Element, tag: str, value: object | None) -> None:
    if value is None:
        return
    text = str(value).strip()
    if not text:
        return
    etree.SubElement(parent, tag).text = text


def _format_decimal(value: Decimal) -> str:
    formatted = format(value.normalize(), "f")
    return "0" if formatted == "-0" else formatted


def _format_datetime(value: datetime) -> str:
    """Format the MISV local wall time without silently relabelling UTC.

    A timezone-aware value is converted to Europe/Sofia. A naive value is
    treated as an already reviewed Bulgarian local wall time for backward
    compatibility with retained draft fixtures.
    """

    local_value = value.astimezone(ZoneInfo("Europe/Sofia")) if value.tzinfo else value
    return local_value.replace(tzinfo=None).isoformat(timespec="seconds")


def _has_goods_location(location: Bg415AGoodsLocation | None) -> bool:
    return bool(location and location.location_type and location.qualifier)


__all__ = ["serialize_bg415a_root", "write_bg415a_draft_xml"]
