from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from lxml import etree

from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.misv.bg415a.mapper import (
    Bg415ADocumentMapping,
    Bg415AMappingContext,
    Bg415AProcedureMapping,
    map_batch_to_bg415a_draft_declaration,
)
from customs_assistant.misv.bg415a.metadata_profile import load_bg415a_metadata_profile
from customs_assistant.misv.bg415a.models import (
    Bg415ADeliveryTerms,
    Bg415ADocumentGroupType,
    Bg415ADraftDeclaration,
    dump_bg415a_draft_declaration_json,
)
from customs_assistant.misv.bg415a.xml_writer import write_bg415a_draft_xml
from customs_assistant.misv.bg415a.xsd_validator import (
    ROOT_SCHEMA,
    bundled_bg415a_xsd_dir,
    compile_bg415a_schema,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"


def test_bg415a_writer_generates_xml_bytes() -> None:
    declaration = _declaration()
    before = dump_bg415a_draft_declaration_json(declaration)

    xml_bytes = write_bg415a_draft_xml(declaration)

    assert isinstance(xml_bytes, bytes)
    assert xml_bytes.startswith(b"<?xml version='1.0' encoding='UTF-8'?>")
    assert (
        b"BG415A unsigned local review draft; not submitted to MISV; "
        b"not accepted by Bulgarian Customs; not for submission." in xml_bytes
    )
    assert b"<BG415A>" in xml_bytes
    assert dump_bg415a_draft_declaration_json(declaration) == before


def test_bg415a_writer_uses_expected_root_and_sequence() -> None:
    root = _xml_root(write_bg415a_draft_xml(_declaration()))

    assert root.tag == "BG415A"
    assert [child.tag for child in root] == [
        "Sender",
        "SenderCode",
        "Recipient",
        "RecipientCode",
        "preparationDateAndTime",
        "IntConRef",
        "TestIndicator",
        "MessageId",
        "MessageType",
        "DECHEA",
        "DECLARANT",
        "EXPORTER",
        "GOODSSHIPMENT",
        "LODGINGOFFICE",
    ]


def test_bg415a_writer_converts_aware_timestamps_to_sofia_local_time() -> None:
    declaration = _declaration()

    summer = declaration.model_copy(
        update={
            "message_header": declaration.message_header.model_copy(
                update={"preparation_date_and_time": datetime(2026, 7, 15, 12, tzinfo=UTC)}
            )
        }
    )
    winter = declaration.model_copy(
        update={
            "message_header": declaration.message_header.model_copy(
                update={"preparation_date_and_time": datetime(2026, 1, 15, 12, tzinfo=UTC)}
            )
        }
    )

    assert _xml_root(write_bg415a_draft_xml(summer)).findtext("preparationDateAndTime") == (
        "2026-07-15T15:00:00"
    )
    assert _xml_root(write_bg415a_draft_xml(winter)).findtext("preparationDateAndTime") == (
        "2026-01-15T14:00:00"
    )


def test_bg415a_writer_preserves_goods_item_order() -> None:
    root = _xml_root(write_bg415a_draft_xml(_declaration()))

    assert root.xpath("GOODSSHIPMENT/GOODITEM/GoodsItemNo/text()") == ["1", "2"]
    assert root.xpath("GOODSSHIPMENT/GOODITEM/Commodity/descriptionOfGoods/text()") == [
        "Synthetic stainless steel fastener kit for machine assembly",
        "Synthetic regulated DC power supply module",
    ]


def test_bg415a_writer_omits_empty_optional_elements() -> None:
    declaration = _declaration()
    declaration = declaration.model_copy(
        update={
            "message_header": declaration.message_header.model_copy(update={"test_indicator": None}),
            "dechea": declaration.dechea.model_copy(
                update={"total_amount_invoiced": None, "total_packages": None}
            ),
            "goods_shipment": declaration.goods_shipment.model_copy(
                update={"delivery_terms": None, "transport_documents": ()}
            ),
        }
    )

    root = _xml_root(write_bg415a_draft_xml(declaration))

    assert root.find("TestIndicator") is None
    assert root.find("DECHEA/TotalAmountInvoiced") is None
    assert root.find("DECHEA/TotalPackages") is None
    assert root.find("GOODSSHIPMENT/DeliveryTerms") is None
    assert root.find("GOODSSHIPMENT/CONSIGNMENT") is None
    assert root.find("PRESENTATIONOFFICE") is None
    assert root.find("SUPERVISINGOFFICE") is None


def test_bg415a_writer_formats_decimals_canonically() -> None:
    xml_text = write_bg415a_draft_xml(_declaration()).decode("utf-8")

    assert "<TotalAmountInvoiced>3350</TotalAmountInvoiced>" in xml_text
    assert "<TotalGrossMassKg>2250</TotalGrossMassKg>" in xml_text
    assert "<GrossMassKg>1250</GrossMassKg>" in xml_text
    assert "<NetMassKg>1200</NetMassKg>" in xml_text
    assert "3350.00" not in xml_text
    assert "2250.000" not in xml_text
    assert "0000000001" not in xml_text


def test_bg415a_writer_does_not_emit_signature() -> None:
    root = _xml_root(write_bg415a_draft_xml(_declaration()))

    assert not root.xpath("//*[local-name()='Signature']")
    assert root.find("AUTHORIZATIONREQUEST8F") is None


def test_bg415a_writer_output_validates_against_xsd() -> None:
    _assert_valid_bg415a_xml(write_bg415a_draft_xml(_declaration()))


def test_bg415a_writer_snapshot_canonical_xml() -> None:
    canonical = _canonical_xml(write_bg415a_draft_xml(_declaration()))

    assert canonical == EXPECTED_CANONICAL_XML


def test_bg415a_writer_emits_dispatch_without_changing_origin() -> None:
    """CountryOfDispatch is independent of CountryOfOrigin and omitted when missing."""

    metadata_result = load_bg415a_metadata_profile(
        _load_fixture("synthetic_metadata.json"),
        batch_id="syn-bg415a-batch-001",
    )
    assert metadata_result.profile is not None
    context = _synthetic_context().model_copy(update={"country_of_dispatch": "TR"})
    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result.profile,
        lines=_synthetic_lines(),
        context=context,
    )
    assert mapping_result.declaration is not None
    xml_bytes = write_bg415a_draft_xml(mapping_result.declaration)
    root = _xml_root(xml_bytes)
    first_item = root.find("./GOODSSHIPMENT/GOODITEM")
    assert first_item is not None
    assert [child.tag for child in first_item][:4] == [
        "GoodsItemNo",
        "Commodity",
        "EXPORTCOUNTRY",
        "Procedure",
    ]
    assert first_item.findtext("EXPORTCOUNTRY/CountryOfDispatch") == "TR"
    assert first_item.findtext("ORIGIN/CountryOfOrigin") == "RS"
    assert first_item.find("ORIGIN/CountryOfPrefOrigin") is None
    _assert_valid_bg415a_xml(xml_bytes)

    omitted = _xml_root(write_bg415a_draft_xml(_declaration()))
    assert omitted.find("./GOODSSHIPMENT/GOODITEM/EXPORTCOUNTRY") is None


def _declaration() -> Bg415ADraftDeclaration:
    metadata_result = load_bg415a_metadata_profile(
        _load_fixture("synthetic_metadata.json"),
        batch_id="syn-bg415a-batch-001",
    )
    assert metadata_result.profile is not None
    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result.profile,
        lines=_synthetic_lines(),
        context=_synthetic_context(),
    )
    assert mapping_result.declaration is not None
    assert not mapping_result.blocking_issues
    return mapping_result.declaration


def _synthetic_context() -> Bg415AMappingContext:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    items = _require_list(goods_shipment["goods_items"])
    delivery_terms = _require_dict(batch["delivery_terms"])
    document_groups = _document_groups(goods_shipment)
    procedures = {
        str(item["line_id"]): Bg415AProcedureMapping(
            requested_procedure=str(_require_dict(item["procedure"])["requested"]),
            previous_procedure=str(_require_dict(item["procedure"])["previous"]),
            additional_procedures=tuple(
                str(code) for code in _require_list(_require_dict(item["procedure"])["additional"])
            ),
            source_references=(f"fixture:synthetic_batch.json#goods_item.{item['line_id']}.procedure",),
        )
        for item in items
        if isinstance(item, dict)
    }
    return Bg415AMappingContext(
        shipment_id=str(goods_shipment["shipment_id"]),
        lodging_office_country="BG",
        procedure_by_line=procedures,
        document_groups=tuple(document_groups),
        delivery_terms=Bg415ADeliveryTerms(
            incoterm=str(delivery_terms["incoterm"]),
            place=str(delivery_terms["place"]),
            country=str(delivery_terms["country"]),
            source_references=("fixture:synthetic_batch.json#delivery_terms",),
        ),
        source_references=("fixture:bg415a_synthetic_standard_import_h1",),
    )


def _document_groups(goods_shipment: dict[str, object]) -> list[Bg415ADocumentMapping]:
    document_groups: list[Bg415ADocumentMapping] = []
    for document in _require_list(goods_shipment["previous_documents"]):
        document_groups.append(_document_mapping(Bg415ADocumentGroupType.PREVIOUS_DOCUMENT, document))
    for document in _require_list(goods_shipment["supporting_documents"]):
        document_groups.append(_document_mapping(Bg415ADocumentGroupType.SUPPORTING_DOCUMENT, document))
    document_groups.append(
        Bg415ADocumentMapping(
            group_type=Bg415ADocumentGroupType.TRANSPORT_DOCUMENT,
            type_code="N730",
            reference="SYN-CMR-BG415A-001",
            document_id="doc_transport_001",
            source_references=("fixture:synthetic_batch.json#documents.doc_transport_001",),
        )
    )
    for item in _require_list(goods_shipment["goods_items"]):
        item_payload = _require_dict(item)
        document_groups.append(
            Bg415ADocumentMapping(
                line_id=str(item_payload["line_id"]),
                group_type=Bg415ADocumentGroupType.SUPPORTING_DOCUMENT,
                type_code="N380",
                reference="SYN-INV-BG415A-001",
                document_id="doc_invoice_001",
                source_references=("fixture:synthetic_batch.json#documents.doc_invoice_001",),
            )
        )
    return document_groups


def _document_mapping(
    group_type: Bg415ADocumentGroupType,
    payload: object,
) -> Bg415ADocumentMapping:
    document = _require_dict(payload)
    return Bg415ADocumentMapping(
        group_type=group_type,
        type_code=str(document["type"]),
        reference=str(document["reference"]),
        document_id=str(document["document_id"]),
        source_references=(f"fixture:synthetic_batch.json#documents.{document['document_id']}",),
    )


def _synthetic_lines() -> list[NormalizedDeclarationLine]:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    lines: list[NormalizedDeclarationLine] = []
    for item in _require_list(goods_shipment["goods_items"]):
        item_payload = _require_dict(item)
        commodity = _require_dict(item_payload["commodity"])
        measures = _require_dict(item_payload["measures"])
        package = _require_dict(_require_list(item_payload["packages"])[0])
        invoice_line = _require_dict(item_payload["invoice_line"])
        origin = _require_dict(item_payload["origin"])
        line_id = str(item_payload["line_id"])
        lines.append(
            NormalizedDeclarationLine(
                line_id=line_id,
                source_line_id=f"src-{line_id}",
                description=str(item_payload["description"]),
                quantity=float(str(invoice_line["quantity"])),
                unit=str(invoice_line["quantity_unit"]),
                net_mass=str(measures["net_mass_kg"]),
                gross_mass=str(measures["gross_mass_kg"]),
                package_count=str(package["count"]),
                package_type=str(package["type"]),
                value=str(invoice_line["value"]),
                currency=str(invoice_line["currency"]),
                origin_country=str(origin["country"]),
                hs_code=str(commodity["candidate_taric_code"]),
                document_references=[
                    DeclarationDocumentReference(
                        source_document="doc_invoice_001",
                        field_path="invoice_line.value",
                        page_number=1,
                    ),
                    DeclarationDocumentReference(
                        source_document="doc_packing_001",
                        field_path="measures.gross_mass_kg",
                        page_number=3,
                    ),
                ],
            )
        )
    return lines


def _xml_root(xml_bytes: bytes) -> etree._Element:
    return etree.fromstring(xml_bytes, parser=etree.XMLParser(resolve_entities=False, remove_blank_text=True))


def _canonical_xml(xml_bytes: bytes) -> str:
    return etree.tostring(_xml_root(xml_bytes), method="c14n").decode("utf-8")


def _assert_valid_bg415a_xml(xml_bytes: bytes) -> None:
    compile_result = compile_bg415a_schema()
    assert compile_result.compiled, compile_result.errors
    schema_dir = bundled_bg415a_xsd_dir()
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(schema_dir / ROOT_SCHEMA), parser))
    schema.assertValid(etree.fromstring(xml_bytes, parser=parser))


def _load_fixture(name: str) -> dict[str, object]:
    with (FIXTURE_DIR / name).open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload


def _require_dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def _require_list(value: object) -> list[object]:
    assert isinstance(value, list)
    return value


EXPECTED_CANONICAL_XML = (
    "<BG415A><Sender>TRA.APP</Sender><SenderCode>BG000000008312</SenderCode>"
    "<Recipient>MISV.BG</Recipient><RecipientCode>BG005800</RecipientCode>"
    "<preparationDateAndTime>2026-06-20T09:30:00</preparationDateAndTime>"
    "<IntConRef>26000123456789</IntConRef><TestIndicator>1</TestIndicator>"
    "<MessageId>26000123456789</MessageId><MessageType>BG415A</MessageType>"
    "<DECHEA><DeclarationCode>H1</DeclarationCode><Lrn>260000000008312H900001</Lrn>"
    "<DeclarationType>IM</DeclarationType><AddDeclarationType>A</AddDeclarationType>"
    "<TotalAmountInvoiced>3350</TotalAmountInvoiced><InvoiceCurrency>EUR</InvoiceCurrency>"
    "<TotalGrossMassKg>2250</TotalGrossMassKg><TotalNumberOfItems>2</TotalNumberOfItems>"
    "<TotalPackages>90</TotalPackages></DECHEA><DECLARANT><TIN>BG-TIN-DECL-001</TIN></DECLARANT>"
    "<EXPORTER><TIN>RS-TIN-EXPR-001</TIN></EXPORTER><GOODSSHIPMENT><CONSIGNMENT>"
    "<TransportDocument><type>N730</type><referenceNumber>SYN-CMR-BG415A-001</referenceNumber>"
    "</TransportDocument></CONSIGNMENT><GOODITEM><GoodsItemNo>1</GoodsItemNo><Commodity>"
    "<descriptionOfGoods>Synthetic stainless steel fastener kit for machine assembly</descriptionOfGoods>"
    "<CommodityCode><harmonizedSystemSubheadingCode>731815</harmonizedSystemSubheadingCode>"
    "<combinedNomenclatureCode>95</combinedNomenclatureCode><taricCode>00</taricCode>"
    "</CommodityCode><GOODSMEASURE><GrossMassKg>1250</GrossMassKg><NetMassKg>1200</NetMassKg>"
    "</GOODSMEASURE></Commodity><Procedure><requestedProcedure>40</requestedProcedure>"
    "<previousProcedure>00</previousProcedure><AdditionalProcedure><additionalProcedure>000</additionalProcedure>"
    "</AdditionalProcedure></Procedure><ORIGIN><CountryOfOrigin>RS</CountryOfOrigin></ORIGIN>"
    "<PACKAGING><NumberOfPackages>50</NumberOfPackages><TypeOfPackages>BX</TypeOfPackages></PACKAGING>"
    "<SupportingDocument><referenceNumber>SYN-INV-BG415A-001</referenceNumber><type>N380</type>"
    "</SupportingDocument></GOODITEM><GOODITEM><GoodsItemNo>2</GoodsItemNo><Commodity>"
    "<descriptionOfGoods>Synthetic regulated DC power supply module</descriptionOfGoods><CommodityCode>"
    "<harmonizedSystemSubheadingCode>850440</harmonizedSystemSubheadingCode>"
    "<combinedNomenclatureCode>90</combinedNomenclatureCode><taricCode>90</taricCode></CommodityCode>"
    "<GOODSMEASURE><GrossMassKg>1000</GrossMassKg><NetMassKg>950</NetMassKg></GOODSMEASURE>"
    "</Commodity><Procedure><requestedProcedure>40</requestedProcedure><previousProcedure>00</previousProcedure>"
    "<AdditionalProcedure><additionalProcedure>000</additionalProcedure></AdditionalProcedure></Procedure>"
    "<ORIGIN><CountryOfOrigin>TR</CountryOfOrigin></ORIGIN><PACKAGING>"
    "<NumberOfPackages>40</NumberOfPackages><TypeOfPackages>CT</TypeOfPackages></PACKAGING>"
    "<SupportingDocument><referenceNumber>SYN-INV-BG415A-001</referenceNumber><type>N380</type>"
    "</SupportingDocument></GOODITEM><IMPORTER><TIN>BG-TIN-IMPR-001</TIN></IMPORTER>"
    "<DeliveryTerms><incotermCode>DAP</incotermCode><country>BG</country>"
    "<location>Synthetic Sofia Test Place</location></DeliveryTerms><PreviousDocument>"
    "<referenceNumber>SYN-PREV-001</referenceNumber><type>N355</type></PreviousDocument>"
    "<SupportingDocument><referenceNumber>SYN-INV-BG415A-001</referenceNumber><type>N380</type>"
    "</SupportingDocument><SupportingDocument><referenceNumber>SYN-PL-BG415A-001</referenceNumber>"
    "<type>N271</type></SupportingDocument><SupportingDocument>"
    "<referenceNumber>SYN-CMR-BG415A-001</referenceNumber><type>N730</type></SupportingDocument>"
    "</GOODSSHIPMENT><LODGINGOFFICE><CustOfficeCode>BG005800</CustOfficeCode></LODGINGOFFICE></BG415A>"
)
