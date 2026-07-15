from __future__ import annotations

import json
from pathlib import Path

import pytest

from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_FIELD_CATALOG_ID,
    MISV_SCHEMA_VERSION,
)


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"
FIXTURE_FILES = (
    "synthetic_batch.json",
    "synthetic_metadata.json",
    "expected_readiness_blocked.json",
    "expected_readiness_ready_or_review.json",
    "conformance_fixture_corpus.json",
)


def test_bg415a_synthetic_batch_fixture_loads() -> None:
    batch = _load_fixture("synthetic_batch.json")

    message = _require_dict(batch["message"])
    header = _require_dict(batch["declaration_header"])
    documents = _require_list(batch["documents"])
    shipment = _require_dict(batch["goods_shipment"])
    goods_items = _require_list(shipment["goods_items"])

    assert batch["fixture_id"] == "bg415a_synthetic_standard_import_h1"
    assert message["message_type"] == "BG415A"
    assert message["schema_version"] == f"MISV {MISV_SCHEMA_VERSION}"
    assert message["profile"] == "BG415A_STANDARD_IMPORT_DRAFT"
    assert message["declaration_profile"] == "standard_import_h1_draft"
    assert header["declaration_code"] == "H1"
    assert header["declaration_type"] == "IM"
    assert header["invoice_currency"] == "EUR"
    assert header["total_number_of_items"] == 2
    assert {
        document["document_type"] for document in map(_require_dict, documents)
    } == {
        "commercial_invoice",
        "packing_list",
        "transport_document",
    }
    assert [
        document["primary_invoice"] for document in map(_require_dict, documents)
    ].count(True) == 1
    assert all(
        _require_dict(_require_dict(item)["invoice_line"])["currency"] == "EUR"
        for item in goods_items
    )
    assert all(
        _require_dict(_require_dict(item)["procedure"])["requested"] == "40"
        for item in goods_items
    )


def test_bg415a_synthetic_metadata_fixture_loads() -> None:
    metadata = _load_fixture("synthetic_metadata.json")
    blocked = _load_fixture("expected_readiness_blocked.json")
    ready_or_review = _load_fixture("expected_readiness_ready_or_review.json")

    message = _require_dict(metadata["message"])
    catalog = _require_dict(metadata["catalog"])
    declaration_metadata = _require_dict(metadata["declaration_metadata"])
    draft_scope = _require_dict(metadata["draft_scope"])
    negative_scenarios = _require_list(metadata["negative_readiness_scenarios"])
    blocked_readiness = _require_dict(blocked["readiness"])
    blocked_issues = [
        _require_dict(issue) for issue in _require_list(blocked["issues"])
    ]
    ready_readiness = _require_dict(ready_or_review["readiness"])

    assert metadata["fixture_id"] == "bg415a_synthetic_metadata_complete"
    assert message["message_type"] == "BG415A"
    assert message["schema_version"] == f"MISV {MISV_SCHEMA_VERSION}"
    assert message["profile"] == "BG415A_STANDARD_IMPORT_DRAFT"
    assert catalog["catalog_id"] == BG415A_FIELD_CATALOG_ID
    assert declaration_metadata["declaration_code"] == "H1"
    assert declaration_metadata["declaration_type"] == "IM"
    assert declaration_metadata["invoice_currency"] == "EUR"
    assert declaration_metadata["lodging_office_code"] == "BG005800"
    assert len(str(declaration_metadata["lodging_office_code"])) == 8
    assert draft_scope["live_submission"] == "not_allowed"
    assert _require_dict(negative_scenarios[0])["expected_fixture"] == (
        "expected_readiness_blocked.json"
    )
    assert blocked["scenario_id"] == "bg415a_missing_metadata_blocked"
    assert blocked_readiness["status"] == "blocked"
    assert blocked_readiness["can_generate_draft_xml"] is False
    assert [issue["issue_id"] for issue in blocked_issues] == [
        "bg415a_metadata_missing_sender",
        "bg415a_metadata_missing_lodging_office",
        "bg415a_metadata_missing_declarant_tin",
        "bg415a_metadata_missing_importer_tin",
    ]
    assert ready_or_review["scenario_id"] == "bg415a_complete_metadata_ready_or_review"
    assert ready_readiness["draft_xml_generation_status"] == "ready"
    assert ready_readiness["can_submit"] is False


@pytest.mark.parametrize("fixture_name", FIXTURE_FILES)
def test_bg415a_fixture_contains_no_customer_data_marker(fixture_name: str) -> None:
    payload = _load_fixture(fixture_name)

    assert payload["fixture_kind"] == "synthetic"
    assert payload["contains_customer_data"] is False
    assert payload["not_for_submission"] is True
    warning = payload["warning"]
    assert isinstance(warning, str)
    assert "synthetic" in warning.lower()
    assert "not for submission" in warning.lower()


def test_bg415a_fixture_has_two_goods_items() -> None:
    batch = _load_fixture("synthetic_batch.json")

    batch_summary = _require_dict(batch["batch"])
    shipment = _require_dict(batch["goods_shipment"])
    goods_items = [
        _require_dict(item) for item in _require_list(shipment["goods_items"])
    ]

    assert batch_summary["goods_item_count"] == 2
    assert [item["goods_item_no"] for item in goods_items] == [1, 2]
    assert [item["line_id"] for item in goods_items] == [
        "syn-line-001",
        "syn-line-002",
    ]
    assert all(
        _require_dict(item["commodity"])["candidate_tariff_code"]
        for item in goods_items
    )
    assert all(
        _require_dict(item["measures"])["gross_mass_kg"] for item in goods_items
    )
    assert all(_require_list(item["packages"]) for item in goods_items)
    assert all(_require_list(item["document_references"]) for item in goods_items)


def _load_fixture(name: str) -> dict[str, object]:
    fixture_path = FIXTURE_DIR / name
    with fixture_path.open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload


def _require_dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def _require_list(value: object) -> list[object]:
    assert isinstance(value, list)
    return value
