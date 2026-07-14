"""Release-safety guardrails for packet regression and Codex tasking."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytest

from tests.regression.packet_runner import (
    LIVE_LLM_REGRESSION_ENV_VAR,
    LIVE_PROVIDER_ENV_VAR,
    PacketRegressionManifest,
    _assert_live_provider_mode_allowed,
)

ROOT = Path(__file__).parents[2]
PACKET_ROOT = ROOT / "tests" / "fixtures" / "packets"
PACKET_IDS = ("SET_5", "SET_6", "SET_7", "SET_8", "SET_9")
INV006_PACKET_IDS = ("SET_6", "SET_7", "SET_8", "SET_9")
INV006_EMPTY_INVOICE_BLOCKER = "primary commercial invoice did not yield declaration goods lines"
SNAPSHOT_FIELDS = {
    "primary_invoice_segments",
    "document_types_roles",
    "extracted_invoice_facts",
    "goods_line_candidates",
    "normalized_declaration_lines",
    "classification_workbench_candidates",
    "selected_taric",
    "origin_result",
    "duty_treatment",
    "valuation_worksheet",
    "taric_enrichment_state",
    "blocking_review_issues",
}


def test_all_historical_packets_have_committed_sanitized_snapshots() -> None:
    """SET_5 to SET_9 fixtures should be replayable without raw documents."""

    for packet_id in PACKET_IDS:
        packet_dir = PACKET_ROOT / packet_id
        manifest_path = packet_dir / "manifest.json"
        snapshot_path = packet_dir / "expected_snapshot.json"

        assert manifest_path.exists(), f"missing manifest for {packet_id}"
        assert snapshot_path.exists(), f"missing expected snapshot for {packet_id}"
        assert {path.name for path in packet_dir.iterdir()} == {
            "manifest.json",
            "expected_snapshot.json",
        }

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        assert manifest["packet_id"] == packet_id
        assert snapshot["packet_id"] == packet_id
        assert SNAPSHOT_FIELDS.issubset(snapshot)


def test_inv006_packet_snapshots_keep_valued_invoice_derived_lines() -> None:
    """SET_6 to SET_9 snapshots must not regress to empty primary-invoice goods."""

    for packet_id in INV006_PACKET_IDS:
        snapshot_path = PACKET_ROOT / packet_id / "expected_snapshot.json"
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))

        valued_invoice_lines = [
            line
            for line in snapshot["goods_line_candidates"]
            if line["source_document_type"] == "commercial_invoice"
            and line["value"] is not None
            and _positive_snapshot_number(line["value"])
            and line["currency"]
        ]

        assert valued_invoice_lines, f"{packet_id} has no valued commercial-invoice goods lines"
        assert INV006_EMPTY_INVOICE_BLOCKER not in json.dumps(snapshot).casefold()


def _positive_snapshot_number(value: object) -> bool:
    """Return whether a sanitized snapshot value is numeric and positive."""

    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(value))
    if match is None:
        return False
    try:
        return Decimal(match.group(0).replace(",", "")) > 0
    except (InvalidOperation, ValueError):
        return False


def test_ci_has_offline_packet_regression_job() -> None:
    """CI should run packet snapshots in mock/offline mode."""

    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "offline-packet-regression" in workflow
    assert 'CUSTOMS_USE_MOCK_LLM: "true"' in workflow
    assert 'CUSTOMS_PACKET_REGRESSION_LIVE: "0"' in workflow
    assert 'LIVE_LLM_REGRESSION: "0"' in workflow
    assert "tests/regression/test_packet_regression.py" in workflow
    assert "-m packet_regression" in workflow


def test_live_packet_regression_requires_explicit_env_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual live verification must be opt-in through an explicit env var."""

    manifest = PacketRegressionManifest(
        packet_id="TEST",
        documents=[],
        classifications=[],
        valuations=[],
    )
    monkeypatch.delenv(LIVE_LLM_REGRESSION_ENV_VAR, raising=False)
    monkeypatch.delenv(LIVE_PROVIDER_ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=LIVE_LLM_REGRESSION_ENV_VAR):
        _assert_live_provider_mode_allowed(manifest)

    monkeypatch.setenv(LIVE_LLM_REGRESSION_ENV_VAR, "1")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    _assert_live_provider_mode_allowed(manifest)


def test_codex_tasking_docs_cover_required_guardrails() -> None:
    """Developer docs should describe narrow tasks, snapshots, and data safety."""

    codex_doc = (ROOT / "docs" / "codex_tasking.md").read_text(encoding="utf-8")
    matrix_doc = (ROOT / "docs" / "packet_acceptance_matrix.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    required_codex_phrases = [
        "Keep PRs small",
        "Do not change provider configuration",
        "Do not commit raw packet PDFs",
        "Update `tests/fixtures/packets/SET_*/expected_snapshot.json` only",
        "before/after packet summary",
        "Exact commands run",
        "raw document text was committed",
    ]
    for phrase in required_codex_phrases:
        assert phrase in codex_doc

    for packet_id in PACKET_IDS:
        assert packet_id in matrix_doc
    assert "LIVE_LLM_REGRESSION=1" in codex_doc
    assert "LIVE_LLM_REGRESSION=1" in matrix_doc
    assert "tests/regression/test_packet_regression.py" in readme
