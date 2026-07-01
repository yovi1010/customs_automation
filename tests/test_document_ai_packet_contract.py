"""Tests for the Document AI golden packet fixture contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.fixtures.document_ai_packet_contract import (
    GoldenPacketContract,
    load_golden_packet_contract,
)

FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "batch"
    / "document_ai_contract_smoke"
    / "packet_contract.json"
)


def test_valid_synthetic_document_ai_packet_contract_loads() -> None:
    """The committed smoke fixture validates and preserves multi-line outputs."""

    contract = load_golden_packet_contract(FIXTURE_PATH)

    assert contract.packet_id == "document_ai_contract_smoke"
    assert contract.source_safety == "synthetic"
    assert contract.scenario_class == "needs_review"
    assert [document.expected_document_type for document in contract.expected_documents] == [
        "commercial_invoice",
        "packing_list",
        "certificate_of_origin",
    ]
    assert [document.expected_role for document in contract.expected_documents] == [
        "primary_goods_invoice",
        "supporting_packing",
        "supporting_origin",
    ]
    assert [line.line_id for line in contract.expected_lines] == [
        "line_001",
        "line_002",
    ]
    assert [line.expected_taric for line in contract.expected_lines] == [
        "3901209000",
        "3902100000",
    ]
    assert {line.expected_origin for line in contract.expected_lines} == {"DE"}
    assert {line.expected_currency for line in contract.expected_lines} == {"EUR"}
    assert {line.expected_duty_treatment for line in contract.expected_lines} == {
        "third_country_standard"
    }
    assert contract.expected_issues.expected_issue_ids == [
        "taric_candidate_review_required"
    ]
    assert contract.expected_issues.forbidden_issue_ids == [
        "missing_primary_invoice",
        "invoice_value_missing",
    ]


def test_duplicate_document_ids_fail_clearly() -> None:
    """Document IDs must be stable and unique within a packet contract."""

    payload = _load_payload()
    payload["expected_documents"][1]["document_id"] = "doc_invoice_001"

    with pytest.raises(ValidationError) as exc_info:
        GoldenPacketContract.model_validate(payload)

    message = str(exc_info.value)
    assert "duplicate expected document IDs" in message
    assert "doc_invoice_001" in message


def test_duplicate_line_ids_fail_clearly() -> None:
    """Declaration line IDs must be stable and unique within a packet contract."""

    payload = _load_payload()
    payload["expected_lines"][1]["line_id"] = "line_001"

    with pytest.raises(ValidationError) as exc_info:
        GoldenPacketContract.model_validate(payload)

    message = str(exc_info.value)
    assert "duplicate expected declaration line IDs" in message
    assert "line_001" in message


def test_missing_required_declaration_expectations_fail_clearly() -> None:
    """Declaration outputs must be explicit, even when the expected value is null."""

    payload = _load_payload()
    del payload["expected_lines"][0]["expected_taric"]

    with pytest.raises(ValidationError) as exc_info:
        GoldenPacketContract.model_validate(payload)

    message = str(exc_info.value)
    assert "declaration line line_001 is missing required expectation keys" in message
    assert "expected_taric" in message


def test_local_private_source_safety_does_not_require_raw_docs() -> None:
    """Local-private contracts may point at uncommitted files without loading them."""

    payload = _load_payload()
    payload["packet_id"] = "local_private_contract"
    payload["source_safety"] = "local_private"
    payload["expected_documents"][0]["filename"] = "private_invoice.pdf"

    contract = GoldenPacketContract.model_validate(payload)

    assert contract.source_safety == "local_private"
    assert contract.expected_documents[0].filename == "private_invoice.pdf"
    assert not (FIXTURE_PATH.parent / "private_invoice.pdf").exists()


def _load_payload() -> dict[str, object]:
    """Return a mutable copy of the smoke fixture payload."""

    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
