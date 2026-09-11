from __future__ import annotations

from dataclasses import asdict
import hashlib
import json

from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_FIELD_CATALOG_ID,
    MISV_SCHEMA_VERSION,
    Bg415AFieldCatalogEntry,
    get_bg415a_field_catalog,
)


def test_bg415a_field_catalog_contains_required_root_sequence() -> None:
    catalog = get_bg415a_field_catalog()
    paths = tuple(entry.xml_path for entry in catalog)
    expected_root_sequence = (
        "BG415A/MESSAGE_BG",
        "BG415A/DECHEA",
        "BG415A/CUSDEC",
        "BG415A/AUTHORIZATIONREQUEST8F",
        "BG415A/ds:Signature",
    )

    assert _catalog_paths(catalog, expected_root_sequence) == expected_root_sequence
    assert _by_path(catalog, "BG415A/MESSAGE_BG").kind == "xsd_group"
    assert _by_path(catalog, "BG415A/DECHEA").xsd_required is True
    assert _by_path(catalog, "BG415A/CUSDEC").xsd_required is True
    assert "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity" in paths
    assert "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure" in paths
    assert "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING" in paths
    assert "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER" in paths
    assert "BG415A/CUSDEC/DECLARANT" in paths
    assert "BG415A/CUSDEC/LODGINGOFFICE" in paths


def test_bg415a_field_catalog_marks_message_header_required() -> None:
    catalog = get_bg415a_field_catalog()
    required_header_paths = (
        "BG415A/Sender",
        "BG415A/SenderCode",
        "BG415A/Recipient",
        "BG415A/RecipientCode",
        "BG415A/preparationDateAndTime",
        "BG415A/IntConRef",
        "BG415A/MessageId",
        "BG415A/MessageType",
    )

    for path in required_header_paths:
        entry = _by_path(catalog, path)
        assert entry.schema_version == MISV_SCHEMA_VERSION
        assert entry.catalog_id == BG415A_FIELD_CATALOG_ID
        assert entry.optionality == "R"
        assert entry.xsd_required is True
        assert entry.workbook_required is True
        assert entry.workbook_source is not None

    test_indicator = _by_path(catalog, "BG415A/TestIndicator")
    assert test_indicator.optionality == "O"
    assert test_indicator.xsd_required is False
    assert test_indicator.workbook_required is False


def test_bg415a_field_catalog_distinguishes_xsd_and_workbook_optionality() -> None:
    catalog = get_bg415a_field_catalog()

    for entry in catalog:
        if entry.optionality == "R":
            assert entry.multiplicity is not None, entry.xml_path

    invoice_currency = _by_path(catalog, "BG415A/DECHEA/InvoiceCurrency")
    assert invoice_currency.xsd_required is True
    assert invoice_currency.workbook_required is True
    assert invoice_currency.workbook_dependent is False

    declaration_code = _by_path(catalog, "BG415A/DECHEA/DeclarationCode")
    assert declaration_code.multiplicity == "1x"

    total_amount = _by_path(catalog, "BG415A/DECHEA/TotalAmountInvoiced")
    assert total_amount.xsd_required is False
    assert total_amount.workbook_required is False
    assert total_amount.workbook_dependent is True
    assert total_amount.optionality == "D"

    auth_request = _by_path(catalog, "BG415A/AUTHORIZATIONREQUEST8F")
    assert auth_request.xsd_required is False
    assert auth_request.workbook_dependent is True
    assert auth_request.draft_status == "deferred"

    signature = _by_path(catalog, "BG415A/ds:Signature")
    assert signature.xsd_required is False
    assert signature.workbook_required is True
    assert signature.live_submission_required is True
    assert signature.draft_status == "out_of_scope"
    assert signature.workbook_source is not None
    assert signature.workbook_source.row == 362


def test_bg415a_field_catalog_documents_xsd_group_source_exceptions() -> None:
    catalog = get_bg415a_field_catalog()

    cusdec = _by_path(catalog, "BG415A/CUSDEC")
    assert cusdec.kind == "xsd_group"
    assert cusdec.workbook_source is None
    assert cusdec.note is not None
    assert "imported XSD group from cusdec.xsd" in cusdec.note

    consignment_transport_document = _by_path(
        catalog,
        "BG415A/CUSDEC/GOODSSHIPMENT/CONSIGNMENT/TransportDocument",
    )
    assert consignment_transport_document.kind == "xsd_group"
    assert consignment_transport_document.format_type is None
    assert consignment_transport_document.xsd_source is not None
    assert consignment_transport_document.xsd_source.file == "cusdec.xsd"
    assert consignment_transport_document.workbook_source is not None
    assert consignment_transport_document.workbook_source.row == 103


def test_bg415a_field_catalog_includes_rule_sources() -> None:
    catalog = get_bg415a_field_catalog()
    all_rule_ids = {rule_id for entry in catalog for rule_id in entry.rule_ids}

    assert {
        "RBG007",
        "RBG022",
        "RBG031",
        "RBG198",
        "RBG202",
        "SWV011",
        "SWV012",
    } <= all_rule_ids

    lrn = _by_path(catalog, "BG415A/DECHEA/Lrn")
    assert lrn.rule_ids == ("RBG007",)
    assert lrn.xsd_source is not None
    assert lrn.xsd_source.file == "BG415A.xsd"
    assert lrn.xsd_source.line == 19
    assert lrn.workbook_source is not None
    assert lrn.workbook_source.row == 18

    additional_procedure = _by_path(
        catalog,
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/AdditionalProcedure/additionalProcedure",
    )
    assert "RBG202" in additional_procedure.rule_ids
    assert additional_procedure.code_list == "NL0102"

    supporting_document = _by_path(
        catalog,
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/SupportingDocument",
    )
    assert {"SWV011", "SWV012"} <= set(supporting_document.rule_ids)
    assert supporting_document.workbook_source is not None
    assert supporting_document.workbook_source.row == 198


def test_bg415a_field_catalog_snapshot_is_stable() -> None:
    catalog = get_bg415a_field_catalog()
    payload = json.dumps(
        [asdict(entry) for entry in catalog],
        sort_keys=True,
        separators=(",", ":"),
    )

    assert len(catalog) == 82
    assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == (
        "0d783c328d93c7888307e783ebacd7f6bcb8d7427be8789cebd2baf0286e9c9a"
    )


def _by_path(
    catalog: tuple[Bg415AFieldCatalogEntry, ...],
    xml_path: str,
) -> Bg415AFieldCatalogEntry:
    for entry in catalog:
        if entry.xml_path == xml_path:
            return entry
    raise AssertionError(f"Missing BG415A field catalogue path: {xml_path}")


def _catalog_paths(
    catalog: tuple[Bg415AFieldCatalogEntry, ...],
    expected_paths: tuple[str, ...],
) -> tuple[str, ...]:
    expected = set(expected_paths)
    return tuple(entry.xml_path for entry in catalog if entry.xml_path in expected)
