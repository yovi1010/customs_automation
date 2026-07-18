from __future__ import annotations

import json

import pytest

from customs_assistant.testing.document_ai_eval import CorrectionRegressionIntake


def test_intake_redacts_raw_payload_deduplicates_and_requires_approval(tmp_path) -> None:
    intake = CorrectionRegressionIntake(tmp_path)
    raw = "ACME Ltd invoice customer@example.com total 1200 EUR"

    created = intake.create_candidate(
        source_bytes=b"synthetic source",
        raw_payload=raw,
        document_family="commercial_invoice",
        expected_labels={"currency": "EUR"},
    )
    duplicate = intake.create_candidate(
        source_bytes=b"synthetic source",
        raw_payload="different sensitive payload",
        document_family="commercial_invoice",
        expected_labels={"currency": "EUR"},
    )
    corrected_value = intake.create_candidate(
        source_bytes=b"synthetic source",
        raw_payload="not retained",
        document_family="commercial_invoice",
        expected_labels={"currency": "USD"},
    )

    assert created.path == duplicate.path
    assert corrected_value.path != created.path
    payload = json.loads(created.path.read_text(encoding="utf-8"))
    assert payload["status"] == "quarantined"
    assert raw not in created.path.read_text(encoding="utf-8")
    assert "raw_payload" not in payload
    assert "expected_labels" not in payload
    assert "EUR" not in created.path.read_text(encoding="utf-8")
    assert payload["expected_field_keys"] == ["currency"]
    assert payload["reproduction_candidate"]["raw_source_copied"] is False
    assert payload["reproduction_candidate"]["raw_text_copied"] is False
    assert intake.promote(created.candidate_id, approved_by=None).status == "quarantined"
    assert intake.promote(created.candidate_id, approved_by="reviewer-17").status == "approved"


def test_intake_rejects_quarantine_inside_repository() -> None:
    with pytest.raises(ValueError, match="outside the Git worktree"):
        CorrectionRegressionIntake("tests/fixtures/correction-quarantine")
