"""Coverage checks for the SPR-020 compliance smoke-test pack."""

from __future__ import annotations

import json
from pathlib import Path

from app.pages.sprint.routes import SPRINT_TASKS, SprintStatus

PACK_PATH = Path("verification/spr_020_compliance_smoke_pack.json")
REQUIRED_FAMILIES = {"electronics", "textiles", "steel", "wine", "beef", "battery"}
REQUIRED_EVIDENCE = {
    "wording",
    "citations",
    "origin_warnings",
    "regulatory_risks",
    "review_gates",
    "exports",
    "lineage",
}
REQUIRED_LOG_FIELDS = {
    "scenario_id",
    "run_timestamp",
    "flow",
    "product_family",
    "observed_wording",
    "observed_citations",
    "observed_origin_warning",
    "observed_regulatory_risks",
    "observed_review_gate",
    "export_artifact",
    "lineage_reference",
    "pass_fail",
    "notes",
}


def _as_object(value: object) -> dict[str, object]:
    """Return a JSON value as an object for schema-oriented assertions."""

    assert isinstance(value, dict)
    return value


def _as_list(value: object) -> list[object]:
    """Return a JSON value as a list for schema-oriented assertions."""

    assert isinstance(value, list)
    return value


def _as_str_set(value: object) -> set[str]:
    """Return a JSON array as a string set."""

    items = _as_list(value)
    assert all(isinstance(item, str) for item in items)
    return {str(item) for item in items}


def _load_pack() -> dict[str, object]:
    """Load the SPR-020 smoke pack manifest."""

    return _as_object(json.loads(PACK_PATH.read_text(encoding="utf-8")))


def test_spr_020_pack_covers_all_required_flows_and_families() -> None:
    """The smoke pack covers chat, batch, and all requested product families."""

    pack = _load_pack()
    scenarios = [_as_object(item) for item in _as_list(pack["scenarios"])]

    assert pack["ticket_id"] == "SPR-020"
    assert _as_str_set(pack["required_product_families"]) == REQUIRED_FAMILIES
    assert _as_str_set(pack["required_evidence_categories"]) == REQUIRED_EVIDENCE
    assert {scenario["mode"] for scenario in scenarios} == {"chat", "batch"}
    assert {scenario["product_family"] for scenario in scenarios} == REQUIRED_FAMILIES


def test_spr_020_pack_requires_repeatable_evidence_capture() -> None:
    """Every scenario contains enough structured checks to repeat a local run."""

    pack = _load_pack()
    scenarios = [_as_object(item) for item in _as_list(pack["scenarios"])]
    evidence_schema = _as_str_set(pack["evidence_log_schema"])

    assert evidence_schema >= REQUIRED_LOG_FIELDS
    assert "pass_fail" in evidence_schema

    covered_evidence: set[str] = set()
    for scenario in scenarios:
        assert isinstance(scenario["id"], str)
        assert isinstance(scenario["mode"], str)
        assert isinstance(scenario["product"], str)
        assert _as_list(scenario["expected_focus"])
        assert isinstance(scenario["review_gate"], str)
        assert isinstance(scenario["export_check"], str)

        required_capture = _as_str_set(scenario["required_capture"])
        assert required_capture <= REQUIRED_EVIDENCE
        assert {"wording", "citations", "lineage"} <= required_capture
        covered_evidence.update(required_capture)

        if scenario["mode"] == "chat":
            assert _as_list(scenario["inputs"])
        else:
            assert "exports" in required_capture
            assert _as_list(scenario["fixture_lines"])

    assert covered_evidence >= REQUIRED_EVIDENCE


def test_spr_020_sprint_board_reflects_local_review_state() -> None:
    """The sprint board should point reviewers to the structured smoke pack."""

    task = next(task for task in SPRINT_TASKS if task.ticket_id == "SPR-020")

    assert task.status is SprintStatus.REVIEW
    assert task.branch == "ticket-SPR-020"
    assert "verification" in task.notes
    assert "smoke-test manifest" in task.notes
