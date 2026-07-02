from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from customs_assistant.misv.bg415a.field_catalog import MISV_SCHEMA_VERSION
from customs_assistant.misv.bg415a.metadata_profile import (
    BG415A_METADATA_SCHEMA_VERSION,
    load_bg415a_metadata_profile,
)
from customs_assistant.misv.bg415a.models import BG415A_STANDARD_IMPORT_DRAFT

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"


def test_bg415a_metadata_profile_loads_for_batch() -> None:
    metadata = _load_fixture("synthetic_metadata.json")

    result = load_bg415a_metadata_profile(metadata, batch_id="batch-bg415a-001")

    assert result.profile is not None
    assert result.batch_id == "batch-bg415a-001"
    assert result.profile.batch_id == "batch-bg415a-001"
    assert result.profile.schema_version == BG415A_METADATA_SCHEMA_VERSION
    assert result.profile.misv_schema_version == MISV_SCHEMA_VERSION
    assert result.profile.profile == BG415A_STANDARD_IMPORT_DRAFT
    assert result.profile.message_header.sender == "SYN-BG415A-SENDER"
    assert result.profile.declaration_metadata.lodging_office_code == "BG005800"
    assert result.readiness.status == "needs_review"
    assert result.readiness.draft_xml_generation_status == "ready"
    assert result.readiness.can_generate_draft_xml is True
    assert result.readiness.can_submit is False
    assert result.source_references == ("fixture:bg415a_synthetic_metadata_complete",)


def test_bg415a_missing_metadata_blocks_readiness() -> None:
    expected = _load_fixture("expected_readiness_blocked.json")
    expected_readiness = _require_dict(expected["readiness"])
    expected_issues = [_require_dict(issue) for issue in _require_list(expected["issues"])]

    result = load_bg415a_metadata_profile(None, batch_id="batch-bg415a-001")

    assert result.profile is None
    assert result.batch_id == "batch-bg415a-001"
    assert result.readiness.status == expected_readiness["status"]
    assert result.readiness.can_generate_draft_xml is expected_readiness["can_generate_draft_xml"]
    assert result.readiness.can_submit is expected_readiness["can_submit"]
    assert result.readiness.reason == expected_readiness["reason"]
    assert len(result.issues) == len(expected_issues)
    for issue, expected_issue in zip(result.issues, expected_issues, strict=True):
        assert issue.issue_id == expected_issue["issue_id"]
        assert issue.severity == expected_issue["severity"]
        assert issue.status == expected_issue["status"]
        assert issue.field_key == expected_issue["field_key"]
        assert issue.xml_path == expected_issue["xml_path"]
        assert issue.document_refs == tuple(expected_issue["document_refs"])
        assert issue.suggested_reviewer_action == expected_issue["suggested_reviewer_action"]
        assert issue.code.startswith("BG415A_METADATA_MISSING_")
        assert issue.message


def test_bg415a_metadata_is_schema_version_scoped() -> None:
    metadata = _load_fixture("synthetic_metadata.json")
    message = _require_dict(metadata["message"])
    message["schema_version"] = BG415A_METADATA_SCHEMA_VERSION

    result = load_bg415a_metadata_profile(metadata, batch_id="batch-bg415a-001")

    assert result.profile is not None
    assert result.profile.schema_version == BG415A_METADATA_SCHEMA_VERSION

    invalid_metadata = _load_fixture("synthetic_metadata.json")
    invalid_message = _require_dict(invalid_metadata["message"])
    invalid_message["schema_version"] = "MISV 5.08"

    with pytest.raises(ValidationError, match=BG415A_METADATA_SCHEMA_VERSION):
        load_bg415a_metadata_profile(invalid_metadata, batch_id="batch-bg415a-001")


def test_bg415a_metadata_does_not_mutate_batch_lines() -> None:
    metadata = _load_fixture("synthetic_metadata.json")
    batch = _load_fixture("synthetic_batch.json")
    shipment = _require_dict(batch["goods_shipment"])
    goods_lines = _require_list(shipment["goods_items"])
    metadata_before = deepcopy(metadata)
    goods_lines_before = deepcopy(goods_lines)

    result = load_bg415a_metadata_profile(
        metadata,
        batch_id="batch-bg415a-001",
        batch_goods_lines=goods_lines,
    )

    assert result.profile is not None
    assert metadata == metadata_before
    assert goods_lines == goods_lines_before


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
