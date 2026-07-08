"""Golden packet regression tests for the batch workflow."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.regression.packet_runner import (
    assert_packet_snapshot_matches,
    build_packet_comparison_report,
    load_expected_snapshot,
    run_packet_regression,
    run_packet_regression_report,
)

PACKET_FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "packets"


async def _assert_packet_expected(packet_id: str) -> None:
    packet_dir = PACKET_FIXTURE_ROOT / packet_id
    result = await run_packet_regression(packet_dir)
    assert_packet_snapshot_matches(result.snapshot, load_expected_snapshot(packet_dir))


def test_packet_comparison_report_is_stable_for_mismatches() -> None:
    """Comparison reports should expose deterministic changed paths and diffs."""

    expected = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [
            {"line_id": "decl-line-001", "currency": "EUR"}
        ],
        "removed_section": {"status": "present"},
    }
    actual = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [
            {"line_id": "decl-line-001", "currency": "USD"}
        ],
        "added_section": {"status": "present"},
    }

    report = build_packet_comparison_report(actual, expected)

    assert report.packet_id == "SET_X"
    assert report.matches is False
    assert report.mismatch_count == 3
    assert report.added_paths == ["added_section"]
    assert report.removed_paths == ["removed_section"]
    assert report.changed_paths == ["normalized_declaration_lines[0].currency"]
    assert "--- expected_snapshot.json" in report.diff
    assert "+++ actual_snapshot" in report.diff
    assert '-      "currency": "EUR"' in report.diff
    assert '+      "currency": "USD"' in report.diff


def test_packet_comparison_report_matches_identical_snapshots() -> None:
    """Identical snapshots should produce an empty comparison report."""

    snapshot = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [{"line_id": "decl-line-001"}],
    }

    report = build_packet_comparison_report(snapshot, snapshot)

    assert report.packet_id == "SET_X"
    assert report.matches is True
    assert report.mismatch_count == 0
    assert report.added_paths == []
    assert report.removed_paths == []
    assert report.changed_paths == []
    assert report.diff == ""


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set5_pvc_expected_outcome() -> None:
    """SET_5 PVC packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_5")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_soap_noodles_expected_outcome() -> None:
    """SET_6 soap noodles packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_6")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_runner_produces_matching_comparison_report() -> None:
    """The fixture runner should load SET_6 and report a stable match."""

    report = await run_packet_regression_report(PACKET_FIXTURE_ROOT / "SET_6")

    assert report.packet_id == "SET_6"
    assert report.matches is True
    assert report.mismatch_count == 0
    assert report.added_paths == []
    assert report.removed_paths == []
    assert report.changed_paths == []
    assert report.diff == ""


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_acceptance_guardrails_are_explicit() -> None:
    """SET_6 should keep invoice, goods, currency, support docs, and TARIC safe."""

    result = await run_packet_regression(PACKET_FIXTURE_ROOT / "SET_6")
    snapshot = result.snapshot

    primary_scopes = snapshot["primary_invoice_segments"]
    assert len(primary_scopes) == 1
    assert primary_scopes[0]["selected_primary_document"] == "SET_6_synthetic_packet.pdf#pages=1"

    documents_by_type = {
        document["document_type"]: document
        for document in snapshot["document_types_roles"]
    }
    assert documents_by_type["commercial_invoice"]["role"] == "primary_goods_invoice"
    assert documents_by_type["commercial_invoice"]["is_primary"] is True
    assert documents_by_type["credit_note"]["role"] == "supporting_valuation"
    assert documents_by_type["credit_note"]["is_primary"] is False
    assert documents_by_type["atr_movement_certificate"]["role"] == "supporting_origin"
    assert documents_by_type["atr_movement_certificate"]["is_primary"] is False

    candidates = snapshot["goods_line_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["description"] == "Soap Noodles 80/20"
    assert candidates[0]["currency"] == "USD"
    assert candidates[0]["source_document_type"] == "commercial_invoice"

    lines = snapshot["normalized_declaration_lines"]
    assert len(lines) == 1
    assert lines[0]["description"] == "Soap Noodles 80/20"
    assert lines[0]["currency"] == "USD"
    assert lines[0]["hs_code"] == "3401201000"

    workbenches = snapshot["classification_workbench_candidates"]
    assert len(workbenches) == 1
    assert workbenches[0]["selected_candidate"] == "3401201000"
    assert workbenches[0]["decision_status"] == "pending"
    assert workbenches[0]["can_advance_to_taric_enrichment"] is False
    assert workbenches[0]["review_actions"] == [
        {
            "action_id": "reviewer_decision_required",
            "blocking": True,
            "field_path": None,
        }
    ]

    taric_state = snapshot["taric_enrichment_state"]
    assert taric_state == [
        {
            "alternative_candidate_codes": [],
            "blocking_action_count": 0,
            "failure_reason": "",
            "line_id": "decl-line-001",
            "mfn_duty_rate": 0.0,
            "status": "provisional_not_approved",
            "taric_code": "3401201000",
        }
    ]


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set7_eps_expected_outcome() -> None:
    """SET_7 EPS packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_7")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set8_phosphoric_acid_expected_outcome() -> None:
    """SET_8 phosphoric acid packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_8")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set9_perlite_expected_outcome() -> None:
    """SET_9 perlite packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_9")
