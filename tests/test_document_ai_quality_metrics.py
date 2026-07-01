"""Tests for Document AI quality metrics computed from packet diffs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from customs_assistant.observability.document_ai_quality import (
    build_document_ai_quality_snapshot,
)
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


def test_document_ai_quality_metrics_from_all_pass_diff() -> None:
    """All stage-specific metrics are perfect for an all-pass diff."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    diff = compare_packet_to_contract(contract, _actual_packet())

    snapshot = build_document_ai_quality_snapshot([diff])
    payload = json.loads(snapshot.model_dump_json())

    assert snapshot.packet_count == 1
    assert snapshot.passed_packet_count == 1
    assert payload["metrics"]["document_type_accuracy"]["value"] == 1.0
    assert payload["metrics"]["document_role_accuracy"]["value"] == 1.0
    assert payload["metrics"]["primary_invoice_selection_accuracy"]["value"] == 1.0
    assert payload["metrics"]["material_field_exact_match_accuracy"]["value"] == 1.0
    assert payload["metrics"]["line_item_boundary_precision"]["value"] == 1.0
    assert payload["metrics"]["line_item_boundary_recall"]["value"] == 1.0
    assert payload["metrics"]["customs_value_tolerance_match"]["value"] == 1.0
    assert payload["metrics"]["taric_exact_match"]["value"] == 1.0
    assert payload["metrics"]["origin_exact_match"]["value"] == 1.0
    assert payload["metrics"]["expected_issue_recall"]["value"] == 1.0
    assert payload["metrics"]["unexpected_blocking_issue_count"]["count"] == 0
    assert "Document AI quality snapshot: 1 packet(s), 1 passed, 0 failed." in (
        snapshot.human_readable_summary()
    )
    assert "classification/taric_exact_match: 2/2 (100.0%)" in (
        snapshot.human_readable_summary()
    )


def test_document_ai_quality_metrics_from_mixed_pass_fail_diff() -> None:
    """Mixed packet failures produce stage-specific partial metrics."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.documents[0].document_type = "packing_list"
    actual.documents[1].role = "unexpected_supporting_role"
    actual.documents[0].primary_invoice = False
    actual.documents[1].primary_invoice = True
    actual.primary_invoice_document_id = "doc_packing_001"
    actual.fields[0].value = "SYN-WRONG"
    actual.lines = [
        actual.lines[0].model_copy(
            update={
                "taric": "3917400000",
                "origin": "TR",
                "customs_value": "1300.00",
            }
        ),
        ActualDeclarationLine(
            line_id="line_999",
            description="Unexpected spare goods line",
            taric="7307998000",
            origin="TR",
            customs_value="5.00",
            currency="EUR",
        ),
    ]

    diff = compare_packet_to_contract(contract, actual)
    snapshot = build_document_ai_quality_snapshot([diff])
    metrics = snapshot.metrics

    assert snapshot.passed_packet_count == 0
    assert metrics["document_type_accuracy"].value == pytest.approx(2 / 3)
    assert metrics["document_role_accuracy"].value == pytest.approx(2 / 3)
    assert metrics["primary_invoice_selection_accuracy"].value == 0.0
    assert metrics["material_field_exact_match_accuracy"].value == pytest.approx(2 / 3)
    assert metrics["line_item_boundary_precision"].value == 0.5
    assert metrics["line_item_boundary_recall"].value == 0.5
    assert metrics["customs_value_tolerance_match"].value == 0.0
    assert metrics["taric_exact_match"].value == 0.0
    assert metrics["origin_exact_match"].value == 0.0
    assert snapshot.failure_counts_by_stage["triage"] == 4
    assert snapshot.failure_counts_by_stage["line_normalization"] == 2


def test_document_ai_quality_expected_issue_recall_calculation() -> None:
    """Expected issue recall reports missing expected review issues."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.issue_ids = []

    diff = compare_packet_to_contract(contract, actual)
    snapshot = build_document_ai_quality_snapshot([diff])
    metric = snapshot.metrics["expected_issue_recall"]

    assert metric.stage == "review_issue"
    assert metric.status == "ready"
    assert metric.numerator == 0
    assert metric.denominator == 1
    assert metric.value == 0.0


def test_document_ai_quality_material_field_accuracy_dedupes_same_field_failures() -> None:
    """Value and currency failures on one field should count as one failed field."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.fields[1] = actual.fields[1].model_copy(
        update={
            "value": "999.00",
            "currency": "USD",
        }
    )

    diff = compare_packet_to_contract(contract, actual)
    snapshot = build_document_ai_quality_snapshot([diff])
    metric = snapshot.metrics["material_field_exact_match_accuracy"]

    assert snapshot.failure_counts_by_code["field_value_mismatch"] == 1
    assert snapshot.failure_counts_by_code["field_currency_mismatch"] == 1
    assert metric.numerator == 2
    assert metric.denominator == 3
    assert metric.value == pytest.approx(2 / 3)


def test_document_ai_quality_unexpected_blocking_issue_count() -> None:
    """Unexpected blocking issues are counted from forbidden issue failures."""

    contract = load_golden_packet_contract(FIXTURE_PATH)
    actual = _actual_packet()
    actual.issue_ids.append("missing_primary_invoice")

    diff = compare_packet_to_contract(contract, actual)
    snapshot = build_document_ai_quality_snapshot([diff])
    metric = snapshot.metrics["unexpected_blocking_issue_count"]

    assert metric.stage == "review_issue"
    assert metric.status == "ready"
    assert metric.count == 1
    assert snapshot.failure_counts_by_code["forbidden_issue_present"] == 1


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
