from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from lxml import etree

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")

from customs_assistant.batch.declaration_export import build_declaration_export_package
from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.misv.bg415a.export_service import (
    BG415A_DRAFT_WARNING,
    Bg415AExportStatus,
    _build_bg415a_draft_export,
    check_bg415a_draft_export_readiness,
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
)
from customs_assistant.misv.bg415a.readiness import (
    Bg415AReadinessStatus,
    evaluate_bg415a_readiness,
)
from customs_assistant.misv.bg415a.xml_writer import write_bg415a_draft_xml
from customs_assistant.misv.bg415a.xsd_validator import (
    ROOT_SCHEMA,
    compile_bg415a_schema,
    validate_bg415a_xml,
)


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"
BATCH_ID = "syn-bg415a-batch-001"
SHIPMENT_ID = "syn-bg415a-shipment-001"
LRN = "260000000008312H900001"
GENERATED_AT = datetime(2026, 6, 20, 9, 45, 30, tzinfo=UTC)


def test_batch_to_bg415a_draft_xml_end_to_end() -> None:
    """Prove the synthetic BATCH fixture can produce XSD-valid BG415A XML."""

    batch = _load_fixture("synthetic_batch.json")
    metadata = _load_fixture("synthetic_metadata.json")
    lines = _synthetic_lines(batch)
    mapping_context = _synthetic_context(batch)
    export_package = build_declaration_export_package(
        declaration_id=SHIPMENT_ID,
        lines=lines,
    )

    metadata_result = load_bg415a_metadata_profile(
        metadata,
        batch_id=BATCH_ID,
        batch_goods_lines=tuple(line.model_dump() for line in lines),
    )
    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result,
        lines=lines,
        context=mapping_context,
    )
    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    assert os.environ["CUSTOMS_USE_MOCK_LLM"] == "true"
    assert export_package.manifest.declaration_id == SHIPMENT_ID
    assert metadata_result.profile is not None
    assert mapping_result.declaration is not None
    assert not mapping_result.blocking_issues
    assert readiness.status == Bg415AReadinessStatus.NEEDS_REVIEW
    assert readiness.can_generate_xml is True
    assert readiness.requires_acknowledgement is True
    assert readiness.can_submit is False

    compile_result = compile_bg415a_schema()
    assert compile_result.compiled is True
    assert compile_result.root_schema == ROOT_SCHEMA

    xml_bytes = write_bg415a_draft_xml(mapping_result.declaration)
    validation = validate_bg415a_xml(
        xml_bytes,
        source_path=f"BG415A_DRAFT_{BATCH_ID}.xml",
    )
    canonical_xml = _canonical_xml(xml_bytes)
    repeated_canonical_xml = _canonical_xml(write_bg415a_draft_xml(mapping_result.declaration))

    assert validation.valid is True
    assert validation.message == "Validation: PASS"
    assert canonical_xml == repeated_canonical_xml
    _assert_stable_bg415a_structure(xml_bytes)

    service_result = _build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=mapping_context,
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert service_result.status == Bg415AExportStatus.NEEDS_REVIEW
    assert service_result.status_code == 200
    assert service_result.content_type == "application/xml"
    assert service_result.filename == (
        "BG415A_DRAFT_syn-bg415a-batch-001_"
        "260000000008312H900001_NEEDS_REVIEW_20260620094530.xml"
    )
    assert service_result.xml_bytes is not None
    assert _canonical_xml(service_result.xml_bytes) == canonical_xml
    assert service_result.xsd_validation is not None
    assert service_result.xsd_validation.valid is True
    assert service_result.audit_metadata.draft_warning == BG415A_DRAFT_WARNING
    assert service_result.audit_metadata.readiness.status == readiness.status
    assert service_result.audit_metadata.acknowledgement_required is True
    assert service_result.audit_metadata.acknowledgement_recorded is True
    assert service_result.audit_metadata.can_submit is False
    assert service_result.audit_metadata.not_submitted_to_misv is True


def test_bg415a_export_blocked_when_declaration_metadata_missing() -> None:
    """Missing BG415A declaration metadata must block readiness and XML bytes."""

    batch = _load_fixture("synthetic_batch.json")
    lines = _synthetic_lines(batch)
    mapping_context = _synthetic_context(batch)

    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=None,
        mapping_context=mapping_context,
        generated_at=GENERATED_AT,
    )
    blocked_paths = {issue.field_path for issue in readiness_check.readiness.blocking_issues}

    assert readiness_check.readiness.status == Bg415AReadinessStatus.BLOCKED
    assert readiness_check.readiness.can_generate_xml is False
    assert readiness_check.readiness.draft_xml_generation_status == "blocked"
    assert {
        "BG415A/Sender",
        "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
        "BG415A/CUSDEC/DECLARANT/TIN",
        "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN",
    }.issubset(blocked_paths)

    result = _build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=None,
        mapping_context=mapping_context,
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert result.status == Bg415AExportStatus.BLOCKED
    assert result.status_code == 409
    assert result.xml_bytes is None
    assert result.content_type is None
    assert result.filename is None
    assert result.xsd_validation is None
    assert result.audit_metadata.acknowledgement_required is False
    assert result.audit_metadata.acknowledgement_recorded is False
    assert result.audit_metadata.can_submit is False
    assert result.audit_metadata.not_submitted_to_misv is True
    assert result.errors


def test_bg415a_export_blocked_when_procedure_metadata_missing() -> None:
    """Missing BATCH procedure context must block goods-item XML generation."""

    batch = _load_fixture("synthetic_batch.json")
    metadata = _load_fixture("synthetic_metadata.json")
    lines = _synthetic_lines(batch)
    mapping_context = _synthetic_context(batch).model_copy(
        update={"procedure_by_line": {}}
    )

    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=mapping_context,
        generated_at=GENERATED_AT,
    )
    blocked_paths = {issue.field_path for issue in readiness_check.readiness.blocking_issues}

    assert readiness_check.readiness.status == Bg415AReadinessStatus.BLOCKED
    assert readiness_check.readiness.can_generate_xml is False
    assert "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure" in blocked_paths

    result = _build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=mapping_context,
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert result.status == Bg415AExportStatus.BLOCKED
    assert result.status_code == 409
    assert result.xml_bytes is None
    assert result.filename is None
    assert result.xsd_validation is None


def test_bg415a_export_needs_review_acknowledgement_end_to_end() -> None:
    """Review-only readiness must require acknowledgement before XML download."""

    batch = _load_fixture("synthetic_batch.json")
    metadata = _load_fixture("synthetic_metadata.json")
    lines = _synthetic_lines(batch)
    mapping_context = _synthetic_context(batch)

    unacknowledged = _build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=mapping_context,
        acknowledge_review=False,
        generated_at=GENERATED_AT,
    )

    assert unacknowledged.status == Bg415AExportStatus.NEEDS_REVIEW
    assert unacknowledged.status_code == 409
    assert unacknowledged.xml_bytes is None
    assert unacknowledged.xsd_validation is None
    assert unacknowledged.readiness.status == Bg415AReadinessStatus.NEEDS_REVIEW
    assert unacknowledged.readiness.requires_acknowledgement is True
    assert unacknowledged.audit_metadata.acknowledgement_required is True
    assert unacknowledged.audit_metadata.acknowledgement_recorded is False
    assert unacknowledged.errors == (
        "Explicit reviewer acknowledgement is required before draft XML download.",
    )

    acknowledged = _build_bg415a_draft_export(
        batch_id=BATCH_ID,
        lines=lines,
        metadata_profile_data=metadata,
        mapping_context=mapping_context,
        acknowledge_review=True,
        generated_at=GENERATED_AT,
    )

    assert acknowledged.status == Bg415AExportStatus.NEEDS_REVIEW
    assert acknowledged.status_code == 200
    assert acknowledged.content_type == "application/xml"
    assert acknowledged.filename is not None
    assert acknowledged.filename.startswith(f"BG415A_DRAFT_{BATCH_ID}_{LRN}_NEEDS_REVIEW_")
    assert acknowledged.xml_bytes is not None
    assert acknowledged.xsd_validation is not None
    assert acknowledged.xsd_validation.valid is True
    assert acknowledged.audit_metadata.draft_warning == BG415A_DRAFT_WARNING
    assert acknowledged.audit_metadata.acknowledgement_required is True
    assert acknowledged.audit_metadata.acknowledgement_recorded is True
    assert validate_bg415a_xml(acknowledged.xml_bytes).valid is True


def _assert_stable_bg415a_structure(xml_bytes: bytes) -> None:
    root = _xml_root(xml_bytes)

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
    assert root.xpath("DECHEA/Lrn/text()") == [LRN]
    assert root.xpath("GOODSSHIPMENT/GOODITEM/GoodsItemNo/text()") == ["1", "2"]
    assert root.xpath("GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode/taricCode/text()") == [
        "00",
        "90",
    ]
    assert root.xpath("GOODSSHIPMENT/IMPORTER/TIN/text()") == ["BG-TIN-IMPR-001"]
    assert root.xpath("LODGINGOFFICE/CustOfficeCode/text()") == ["BG005800"]
    assert not root.xpath("//*[local-name()='Signature']")


def _synthetic_context(batch: dict[str, object]) -> Bg415AMappingContext:
    goods_shipment = _require_dict(batch["goods_shipment"])
    items = _require_list(goods_shipment["goods_items"])
    delivery_terms = _require_dict(batch["delivery_terms"])
    procedures = {
        str(item["line_id"]): Bg415AProcedureMapping(
            requested_procedure=str(_require_dict(item["procedure"])["requested"]),
            previous_procedure=str(_require_dict(item["procedure"])["previous"]),
            additional_procedures=tuple(
                str(code) for code in _require_list(_require_dict(item["procedure"])["additional"])
            ),
            source_references=(
                f"fixture:synthetic_batch.json#goods_item.{item['line_id']}.procedure",
            ),
        )
        for item in map(_require_dict, items)
    }
    return Bg415AMappingContext(
        shipment_id=str(goods_shipment["shipment_id"]),
        lodging_office_country="BG",
        procedure_by_line=procedures,
        document_groups=tuple(_document_groups(goods_shipment)),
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
        document_groups.append(
            _document_mapping(Bg415ADocumentGroupType.PREVIOUS_DOCUMENT, document)
        )
    for document in _require_list(goods_shipment["supporting_documents"]):
        document_groups.append(
            _document_mapping(Bg415ADocumentGroupType.SUPPORTING_DOCUMENT, document)
        )
    document_groups.append(
        Bg415ADocumentMapping(
            group_type=Bg415ADocumentGroupType.TRANSPORT_DOCUMENT,
            type_code="N730",
            reference="SYN-CMR-BG415A-001",
            document_id="doc_transport_001",
            source_references=("fixture:synthetic_batch.json#documents.doc_transport_001",),
        )
    )
    for item in map(_require_dict, _require_list(goods_shipment["goods_items"])):
        document_groups.append(
            Bg415ADocumentMapping(
                line_id=str(item["line_id"]),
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


def _synthetic_lines(batch: dict[str, object]) -> list[NormalizedDeclarationLine]:
    goods_shipment = _require_dict(batch["goods_shipment"])
    lines: list[NormalizedDeclarationLine] = []
    for item in map(_require_dict, _require_list(goods_shipment["goods_items"])):
        commodity = _require_dict(item["commodity"])
        measures = _require_dict(item["measures"])
        package = _require_dict(_require_list(item["packages"])[0])
        invoice_line = _require_dict(item["invoice_line"])
        origin = _require_dict(item["origin"])
        line_id = str(item["line_id"])
        lines.append(
            NormalizedDeclarationLine(
                line_id=line_id,
                source_line_id=f"src-{line_id}",
                description=str(item["description"]),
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
                    DeclarationDocumentReference(
                        source_document="doc_invoice_001",
                        field_path="origin.country",
                        page_number=1,
                    ),
                ],
            )
        )
    return lines


def _xml_root(xml_bytes: bytes) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=True)
    return etree.fromstring(xml_bytes, parser=parser)


def _canonical_xml(xml_bytes: bytes) -> str:
    return etree.tostring(_xml_root(xml_bytes), method="c14n").decode("utf-8")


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
