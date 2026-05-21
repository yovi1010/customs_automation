"""Coverage checks for the SPR-014 manual regulatory smoke-test pack."""

from __future__ import annotations

import json
from pathlib import Path


def test_spr_014_smoke_pack_covers_required_regulatory_evidence() -> None:
    """The manual smoke pack covers the agreed chat and batch evidence checks."""

    pack_path = Path("verification/spr_014_regulatory_smoke_pack.json")
    payload = json.loads(pack_path.read_text(encoding="utf-8"))

    assert payload["ticket_id"] == "SPR-014"
    required_checkpoints = set(payload["required_checkpoints"])
    assert required_checkpoints == {
        "origin_citations",
        "taric_warnings",
        "coverage_banners",
        "exports",
        "audit_lineage",
    }

    scenarios = payload["scenarios"]
    assert {scenario["mode"] for scenario in scenarios} == {"chat", "batch"}

    covered_checks = {
        check
        for scenario in scenarios
        for check in scenario["expected_checks"]
    }
    assert required_checkpoints <= covered_checks

    for scenario in scenarios:
        assert scenario["id"]
        assert scenario["product"]
        assert scenario["inputs"]
        assert scenario["expected_checks"]
        assert scenario["evidence_to_capture"]
