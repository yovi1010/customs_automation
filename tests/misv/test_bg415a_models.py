from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from customs_assistant.misv.bg415a.field_catalog import MISV_SCHEMA_VERSION
from customs_assistant.misv.bg415a.models import (
    BG415A_STANDARD_IMPORT_DRAFT,
    Bg415ADraftCheckStatus,
    Bg415ADraftDeclaration,
    dump_bg415a_draft_declaration_json,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"


def test_bg415a_complete_synthetic_declaration_model_validates() -> None:
    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())

    assert declaration.schema_profile.profile == BG415A_STANDARD_IMPORT_DRAFT
    assert declaration.schema_profile.misv_schema_version == MISV_SCHEMA_VERSION
    assert declaration.schema_profile.not_for_submission is True
    assert declaration.message_header.message_type == "BG415A"
    assert declaration.dechea.lrn == "260000000008312H900001"
    assert declaration.parties.declarant.tin == "BG-TIN-DECL-001"
    assert declaration.customs_offices.lodging_office.code == "BG005800"
    assert len(declaration.goods_shipment.goods_items) == 2
    assert declaration.goods_shipment.delivery_terms is not None
    assert declaration.goods_shipment.delivery_terms.incoterm == "DAP"
    assert declaration.draft_scope.authorization_request_8f.status is Bg415ADraftCheckStatus.DEFERRED
    assert declaration.draft_scope.guarantee.status is Bg415ADraftCheckStatus.NOT_CHECKED
    assert declaration.source_references == (
        "fixture:bg415a_synthetic_standard_import_h1",
        "fixture:bg415a_synthetic_metadata_complete",
    )


def test_bg415a_model_requires_message_header() -> None:
    payload = _synthetic_declaration_payload()
    payload.pop("message_header")

    with pytest.raises(ValidationError, match="message_header"):
        Bg415ADraftDeclaration.model_validate(payload)


def test_bg415a_model_requires_at_least_one_goods_item() -> None:
    payload = _synthetic_declaration_payload()
    goods_shipment = _require_dict(payload["goods_shipment"])
    goods_shipment["goods_items"] = []

    with pytest.raises(ValidationError, match="goods_items"):
        Bg415ADraftDeclaration.model_validate(payload)


def test_bg415a_model_requires_not_for_submission_true() -> None:
    payload = _synthetic_declaration_payload()
    schema_profile = _require_dict(payload["schema_profile"])
    schema_profile["not_for_submission"] = False

    with pytest.raises(ValidationError, match="not_for_submission"):
        Bg415ADraftDeclaration.model_validate(payload)


def test_bg415a_model_uses_decimal_for_amounts_and_masses() -> None:
    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())
    first_item = declaration.goods_shipment.goods_items[0]

    assert isinstance(declaration.dechea.total_amount_invoiced, Decimal)
    assert isinstance(declaration.dechea.total_gross_mass_kg, Decimal)
    assert isinstance(first_item.measures.gross_mass_kg, Decimal)
    assert isinstance(first_item.measures.net_mass_kg, Decimal)
    assert isinstance(first_item.invoice_line.value, Decimal)
    assert first_item.invoice_line.value == Decimal("1850.00")
    assert first_item.measures.gross_mass_kg == Decimal("1250.000")


@pytest.mark.parametrize(
    "path",
    (
        ("DECHEA", "total_amount_invoiced"),
        ("DECHEA", "total_gross_mass_kg"),
        ("goods_shipment", "goods_items", 0, "measures", "gross_mass_kg"),
        ("goods_shipment", "goods_items", 0, "measures", "net_mass_kg"),
        ("goods_shipment", "goods_items", 0, "invoice_line", "value"),
        ("goods_shipment", "goods_items", 0, "invoice_line", "quantity"),
    ),
)
def test_bg415a_model_rejects_float_decimal_inputs(path: tuple[str | int, ...]) -> None:
    payload = _synthetic_declaration_payload()
    _set_nested(payload, path, 1.25)

    with pytest.raises(ValidationError, match="float values"):
        Bg415ADraftDeclaration.model_validate(payload)


def test_bg415a_model_serializes_to_stable_json() -> None:
    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())

    json_text = dump_bg415a_draft_declaration_json(declaration)
    assert json_text == dump_bg415a_draft_declaration_json(declaration)

    payload = json.loads(json_text)
    assert payload["DECHEA"]["total_amount_invoiced"] == "3350.00"
    assert payload["DECHEA"]["total_gross_mass_kg"] == "2250.000"
    assert payload["message_header"]["message_type"] == "BG415A"
    assert payload["schema_profile"]["profile"] == BG415A_STANDARD_IMPORT_DRAFT
    assert payload["goods_shipment"]["goods_items"][0]["invoice_line"]["value"] == "1850.00"


@pytest.mark.parametrize(
    ("path", "placeholder"),
    (
        (("message_header", "sender"), "UNKNOWN"),
        (("DECHEA", "lrn"), "TBD"),
        (("goods_shipment", "goods_items", 0, "description"), "N/A"),
    ),
)
def test_bg415a_model_rejects_required_placeholders(
    path: tuple[str | int, ...],
    placeholder: str,
) -> None:
    payload = _synthetic_declaration_payload()
    _set_nested(payload, path, placeholder)

    with pytest.raises(ValidationError, match="placeholder"):
        Bg415ADraftDeclaration.model_validate(payload)


@pytest.mark.parametrize(
    "path",
    (
        ("message_header", "sender"),
        ("DECHEA", "lrn"),
        ("goods_shipment", "goods_items", 0, "description"),
        ("goods_shipment", "goods_items", 0, "packages", 0, "type_of_packages"),
    ),
)
def test_bg415a_model_rejects_required_blank_strings(path: tuple[str | int, ...]) -> None:
    payload = _synthetic_declaration_payload()
    _set_nested(payload, path, "   ")

    with pytest.raises(ValidationError, match="blank"):
        Bg415ADraftDeclaration.model_validate(payload)


def test_bg415a_model_normalizes_optional_blank_strings() -> None:
    payload = _synthetic_declaration_payload()
    _set_nested(payload, ("message_header", "test_indicator"), " ")
    _set_nested(payload, ("parties", "declarant", "address"), " ")
    _set_nested(
        payload,
        ("goods_shipment", "goods_items", 0, "commodity", "candidate_tariff_code"),
        " ",
    )
    _set_nested(
        payload,
        ("goods_shipment", "goods_items", 0, "packages", 0, "shipping_marks"),
        " ",
    )
    _set_nested(payload, ("goods_shipment", "transport", "reference"), " ")
    payload["source_references"] = (
        "fixture:bg415a_synthetic_standard_import_h1",
        "",
        "fixture:bg415a_synthetic_standard_import_h1",
        "   ",
    )

    declaration = Bg415ADraftDeclaration.model_validate(payload)
    first_item = declaration.goods_shipment.goods_items[0]

    assert declaration.message_header.test_indicator is None
    assert declaration.parties.declarant.address is None
    assert first_item.commodity.candidate_tariff_code is None
    assert first_item.packages[0].shipping_marks is None
    assert declaration.goods_shipment.transport is not None
    assert declaration.goods_shipment.transport.reference is None
    assert declaration.source_references == ("fixture:bg415a_synthetic_standard_import_h1",)


def _synthetic_declaration_payload() -> dict[str, Any]:
    metadata = _load_fixture("synthetic_metadata.json")
    batch = _load_fixture("synthetic_batch.json")
    metadata_message = _require_dict(metadata["message"])
    message_header = _require_dict(metadata["message_header"])
    declaration_metadata = _require_dict(metadata["declaration_metadata"])
    draft_scope = _require_dict(metadata["draft_scope"])
    declaration_header = _require_dict(batch["declaration_header"])
    parties = _require_dict(batch["parties"])
    lodging_office = _require_dict(batch["lodging_office"])
    goods_shipment = _require_dict(batch["goods_shipment"])

    return {
        "schema_profile": {
            "misv_schema_version": MISV_SCHEMA_VERSION,
            "profile": metadata_message["profile"],
            "declaration_profile": metadata_message["declaration_profile"],
            "mode": metadata_message["mode"],
            "submission_status": metadata_message["submission_status"],
            "not_for_submission": metadata["not_for_submission"],
            "source_references": ("fixture:synthetic_metadata.json",),
        },
        "warnings": (
            {
                "warning_id": "bg415a.synthetic.not_for_submission",
                "severity": "warning",
                "message": metadata["warning"],
                "source_references": ("fixture:synthetic_metadata.json",),
            },
        ),
        "message_header": {
            **message_header,
            "source_references": ("fixture:synthetic_metadata.json#message_header",),
        },
        "DECHEA": {
            "declaration_code": declaration_header["declaration_code"],
            "lrn": declaration_header["lrn"],
            "declaration_type": declaration_header["declaration_type"],
            "additional_declaration_type": declaration_header["additional_declaration_type"],
            "total_amount_invoiced": declaration_header["total_amount_invoiced"],
            "invoice_currency": declaration_header["invoice_currency"],
            "total_gross_mass_kg": declaration_header["total_gross_mass_kg"],
            "total_net_mass_kg": declaration_header["total_net_mass_kg"],
            "total_number_of_items": declaration_header["total_number_of_items"],
            "total_packages": declaration_header["total_packages"],
            "source_references": (
                "fixture:synthetic_batch.json#declaration_header",
                "fixture:synthetic_metadata.json#declaration_metadata",
            ),
        },
        "parties": {
            "declarant": _party("declarant", _require_dict(parties["declarant"])),
            "importer": _party("importer", _require_dict(parties["importer"])),
            "exporter": _party("exporter", _require_dict(parties["exporter"])),
            "source_references": ("fixture:synthetic_batch.json#parties",),
        },
        "customs_offices": {
            "lodging_office": {
                "office_type": "lodging",
                "code": declaration_metadata["lodging_office_code"],
                "country": lodging_office["country"],
                "source_references": (
                    "fixture:synthetic_metadata.json#declaration_metadata.lodging_office_code",
                ),
            }
        },
        "goods_shipment": {
            "shipment_id": goods_shipment["shipment_id"],
            "delivery_terms": _require_dict(batch["delivery_terms"]),
            "transport": {
                "reference": "SYN-CMR-BG415A-001",
                "document_refs": ("doc_transport_001",),
                "source_references": ("fixture:synthetic_batch.json#documents.doc_transport_001",),
            },
            "previous_documents": tuple(
                _document_group("previous_document", item)
                for item in _require_list(goods_shipment["previous_documents"])
            ),
            "supporting_documents": tuple(
                _document_group("supporting_document", item)
                for item in _require_list(goods_shipment["supporting_documents"])
            ),
            "transport_documents": (
                {
                    "group_type": "transport_document",
                    "type_code": "N730",
                    "reference": "SYN-CMR-BG415A-001",
                    "document_id": "doc_transport_001",
                    "source_references": ("fixture:synthetic_batch.json#documents.doc_transport_001",),
                },
            ),
            "goods_items": tuple(
                _goods_item(item)
                for item in _require_list(goods_shipment["goods_items"])
            ),
            "source_references": ("fixture:synthetic_batch.json#goods_shipment",),
        },
        "draft_scope": {
            "xml_signature": _scope_item(
                "xml_signature",
                draft_scope["xml_signature"],
                "Unsigned BG415A draft XML keeps XMLDSig out of scope.",
            ),
            "authorization_request_8f": _scope_item(
                "authorization_request_8f",
                draft_scope["authorization_request_8f"],
                "Authorization request 8f is catalogued but deferred for this draft profile.",
            ),
            "guarantee": _scope_item(
                "guarantee",
                "not_checked",
                "Guarantee requirements are not checked by the BGXML-04 model layer.",
            ),
            "taric_enrichment": _scope_item(
                "taric_enrichment",
                draft_scope["taric_enrichment"],
                "TARIC enrichment is not checked by this draft model.",
            ),
            "ntm_enrichment": _scope_item(
                "ntm_enrichment",
                draft_scope["ntm_enrichment"],
                "NTM enrichment is not checked by this draft model.",
            ),
            "live_submission": _scope_item(
                "live_submission",
                draft_scope["live_submission"],
                "Synthetic BG415A draft declarations are not live submissions.",
            ),
            "source_references": ("fixture:synthetic_metadata.json#draft_scope",),
        },
        "source_references": (
            "fixture:bg415a_synthetic_standard_import_h1",
            "fixture:bg415a_synthetic_metadata_complete",
        ),
    }


def _party(role: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": role,
        "name": payload["name"],
        "country": payload["country"],
        "tin": payload["tin"],
        "eori": payload["eori"],
        "source_references": (f"fixture:synthetic_batch.json#parties.{role}",),
    }


def _goods_item(payload: object) -> dict[str, Any]:
    item = _require_dict(payload)
    commodity = _require_dict(item["commodity"])
    measures = _require_dict(item["measures"])
    invoice_line = _require_dict(item["invoice_line"])
    origin = _require_dict(item["origin"])
    procedure = _require_dict(item["procedure"])

    return {
        "goods_item_no": item["goods_item_no"],
        "line_id": item["line_id"],
        "description": item["description"],
        "commodity": commodity,
        "measures": measures,
        "packages": tuple(
            {
                "number_of_packages": _require_dict(package)["count"],
                "type_of_packages": _require_dict(package)["type"],
                "shipping_marks": _require_dict(package)["marks"],
            }
            for package in _require_list(item["packages"])
        ),
        "invoice_line": invoice_line,
        "origin": origin,
        "procedure": {
            "requested_procedure": procedure["requested"],
            "previous_procedure": procedure["previous"],
            "additional_procedures": tuple(
                {"code": code} for code in _require_list(procedure["additional"])
            ),
        },
        "document_references": tuple(
            {
                "document_id": _require_dict(reference)["document_id"],
                "field_keys": tuple(_require_list(_require_dict(reference)["field_keys"])),
            }
            for reference in _require_list(item["document_references"])
        ),
        "source_references": (f"fixture:synthetic_batch.json#goods_item.{item['line_id']}",),
    }


def _document_group(group_type: str, payload: object) -> dict[str, Any]:
    item = _require_dict(payload)
    return {
        "group_type": group_type,
        "type_code": item["type"],
        "reference": item["reference"],
        "document_id": item["document_id"],
    }


def _scope_item(area: str, status: object, reason: str) -> dict[str, Any]:
    return {"area": area, "status": status, "reason": reason}


def _set_nested(payload: dict[str, Any], path: tuple[str | int, ...], value: object) -> None:
    target: Any = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


def _load_fixture(name: str) -> dict[str, Any]:
    fixture_path = FIXTURE_DIR / name
    with fixture_path.open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload


def _require_dict(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value


def _require_list(value: object) -> list[Any]:
    assert isinstance(value, list)
    return value
