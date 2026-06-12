"""Golden-corpus tests for deterministic classification candidate validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from customs_assistant.classification.decision_engine import evaluate_golden_candidate_case


FIXTURE_PATH = Path("tests/fixtures/golden/classification_accuracy_v1.json")


def _cases() -> list[dict[str, Any]]:
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    assert isinstance(cases, list)
    return cases


def test_classification_accuracy_golden_corpus_has_minimum_coverage() -> None:
    """The initial corpus should cover at least 50 executable cases."""

    cases = _cases()

    assert len(cases) >= 50
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        expected = case.get("expected", {})
        assert bool(expected.get("taric_code")) ^ bool(expected.get("clarification_blockers"))


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["id"])
def test_classification_accuracy_golden_case_executes(case: dict[str, Any]) -> None:
    """Every golden case should deterministically select or ask as expected."""

    decision = evaluate_golden_candidate_case(case)
    expected = case["expected"]

    if expected.get("taric_code"):
        assert decision.needs_clarification is False
        assert decision.selected_code == expected["taric_code"]
    else:
        assert decision.needs_clarification is True
        for blocker in expected["clarification_blockers"]:
            assert blocker in decision.clarification_blockers
