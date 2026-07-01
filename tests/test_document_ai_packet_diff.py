"""Tests for the Document AI golden packet diff harness."""

from __future__ import annotations

from pathlib import Path

from customs_assistant.testing.document_ai_packet_diff import (
    ActualDeclarationLine,
    ActualDocumentRecord,
    ActualFieldValue,
    ActualPacketResult,
    compare_packet_to_contract,
)
from tests.fixtures.document_ai_packet_contract import load_golden_packet_contract

FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "batch"
    / "document_ai_contract_smoke"
    / "packet_contract.json"
)


def test_packet_diff_exact_match_passes_and_serializes() -> None:
    """Exact synthetic actual output passes and yields machine-readable JSON."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    result = compare_packet_to_contract(contract, _actual_packet())

    assert result.passed is True
    assert result.failures == []
    assert result.human_failure_messages() == []
    assert result.metric_summary["failure_count"] == 0
    assert '"packet_id":"document_ai_contract_smoke"' in result.model_dump_json()


def test_packet_diff_wrong_taric_fails_with_classification_area() -> None:
    """A TARIC mismatch is attributed to classification."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.lines[0].taric = "3917400000"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code) for failure in result.failures] == [
        ("classification", "line_taric_mismatch")
    ]
    assert "classification: line line_001 TARIC" in result.failures[0].message


def test_packet_diff_wrong_origin_fails_with_origin_area() -> None:
    """An origin mismatch is attributed to origin."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.lines[0].origin = "TR"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code) for failure in result.failures] == [
        ("origin", "line_origin_mismatch")
    ]


def test_packet_diff_customs_value_within_tolerance_passes() -> None:
    """Line customs value comparisons allow the configured cent tolerance."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.lines[0].customs_value = "1250.009"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is True


def test_packet_diff_customs_value_outside_tolerance_fails() -> None:
    """Line customs value comparisons fail when outside tolerance."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.lines[0].customs_value = "1250.02"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code) for failure in result.failures] == [
        ("valuation", "line_customs_value_mismatch")
    ]


def test_packet_diff_missing_expected_issue_fails() -> None:
    """Missing expected review issue IDs are explicit failures."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.issue_ids = []

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code, failure.issue_id) for failure in result.failures] == [
        ("review_issue", "expected_issue_missing", "taric_candidate_review_required")
    ]


def test_packet_diff_forbidden_issue_present_fails() -> None:
    """Forbidden issue IDs are explicit failures when present."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.issue_ids.append("missing_primary_invoice")

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code, failure.issue_id) for failure in result.failures] == [
        ("review_issue", "forbidden_issue_present", "missing_primary_invoice")
    ]


def test_packet_diff_multiline_matching_is_order_insensitive_by_line_id() -> None:
    """Multi-line packets match by line ID rather than output order."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.lines = list(reversed(actual.lines))

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is True


def test_packet_diff_document_type_role_and_primary_invoice_failures_are_triage() -> None:
    """Document type, role, and primary invoice mismatches stay in triage."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.documents[0].document_type = "packing_list"
    actual.documents[0].role = "supporting_packing"
    actual.documents[0].primary_invoice = False
    actual.primary_invoice_document_id = "doc_packing_001"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code) for failure in result.failures] == [
        ("triage", "document_type_mismatch"),
        ("triage", "document_role_mismatch"),
        ("triage", "primary_invoice_mismatch"),
        ("triage", "primary_invoice_mismatch"),
    ]


def test_packet_diff_material_field_mismatch_is_extraction() -> None:
    """Material extracted field mismatches are attributed to extraction."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.fields[0].value = "SYN-WRONG"

    result = compare_packet_to_contract(contract, actual)

    assert result.passed is False
    assert [(failure.area, failure.code, failure.field_key) for failure in result.failures] == [
        ("extraction", "field_value_mismatch", "invoice.invoice_number")
    ]


def _actual_packet() -> ActualPacketResult:
    """Return a synthetic actual packet matching the smoke contract."""

    return ActualPacketResult(
        packet_id="document_ai_contract_smoke",
        documents=[
            ActualDocumentRecord(
                document_id="doc_invoice_001",
                filename="synthetic_invoice.pdf",
                document_type="commercial_invoice",
                role="primary_goods_invoice",
                primary_invoice=True,
            ),
            ActualDocumentRecord(
                document_id="doc_packing_001",
                filename="synthetic_packing_list.pdf",
                document_type="packing_list",
                role="supporting_packing",
            ),
            ActualDocumentRecord(
                document_id="doc_origin_001",
                filename="synthetic_origin_statement.pdf",
                document_type="certificate_of_origin",
                role="supporting_origin",
            ),
        ],
        primary_invoice_document_id="doc_invoice_001",
        fields=[
            ActualFieldValue(
                field_key="invoice.invoice_number",
                value="SYN-DAI-001",
                source_document_id="doc_invoice_001",
                source_pages=[1],
            ),
            ActualFieldValue(
                field_key="invoice.total_amount",
                value="1940.009",
                currency="EUR",
                source_document_id="doc_invoice_001",
                source_pages=[1],
            ),
            ActualFieldValue(
                field_key="country.origin_country",
                value="DE",
                source_document_id="doc_origin_001",
                source_pages=[3],
            ),
        ],
        lines=[
            ActualDeclarationLine(
                line_id="line_001",
                source_line_id="invoice-row-001",
                description="Synthetic HDPE granules",
                taric="3901209000",
                origin="DE",
                customs_value="1250.00",
                currency="EUR",
                duty_treatment="third_country_standard",
                source_document_type="commercial_invoice",
                source_document_role="primary_goods_invoice",
                source_document_id="doc_invoice_001",
                source_pages=[1],
                group_id="tariff_group_3901209000_de",
            ),
            ActualDeclarationLine(
                line_id="line_002",
                source_line_id="invoice-row-002",
                description="Synthetic PP pellets",
                taric="3902100000",
                origin="DE",
                customs_value="690.00",
                currency="EUR",
                duty_treatment="third_country_standard",
                source_document_type="commercial_invoice",
                source_document_role="primary_goods_invoice",
                source_document_id="doc_invoice_001",
                source_pages=[1],
                group_id="tariff_group_3902100000_de",
            ),
        ],
        issue_ids=["taric_candidate_review_required"],
    )
