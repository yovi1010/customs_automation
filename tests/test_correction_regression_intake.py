from __future__ import annotations

import json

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

    assert created.path == duplicate.path
    payload = json.loads(created.path.read_text(encoding="utf-8"))
    assert payload["status"] == "quarantined"
    assert raw not in created.path.read_text(encoding="utf-8")
    assert "raw_payload" not in payload
    assert intake.promote(created.candidate_id, approved_by=None).status == "quarantined"
    assert intake.promote(created.candidate_id, approved_by="reviewer-17").status == "approved"
