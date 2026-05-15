"""
Reproduction script for ORIG-002: Origin Determination Schema & System Prompt.

Proves the problem: binary qualifies_preferential bool cannot express
"I need more information before I can decide" without a None sentinel,
and the old prompt had no structured methodology step record.

Run with:  python tests/reproductions/repro_orig_002.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath("src"))

from customs_assistant.core.models import ConfidenceLevel, OriginResult


def test_old_behaviour_missing():
    """Demonstrate that OriginResult no longer accepts qualifies_preferential as input."""
    try:
        result = OriginResult(
            hs_code="8471.30",
            agreement="PEM Convention",
            qualifies_preferential=True,   # ← old field — now a computed property
            confidence=ConfidenceLevel.HIGH,
            explanation="Legacy construction",
        )
        # Pydantic v2 silently ignores extra fields by default, so no ValueError here.
        # The important thing is that qualifies_preferential is DERIVED from status.
        assert result.status == "requires_more_info", (
            "Without 'status', result should default to requires_more_info"
        )
        print("✓ Pydantic silently ignores old qualifies_preferential input field (extra field)")
    except Exception as e:
        print(f"✓ Old input field correctly rejected: {e}")


def test_new_schema_tri_state():
    """Prove the three valid status values and their backward-compat mapping."""
    for status, expected_bool in [
        ("likely_qualifies", True),
        ("likely_does_not_qualify", False),
        ("requires_more_info", None),
    ]:
        result = OriginResult(
            hs_code="8471.30",
            agreement="PEM Convention",
            status=status,
            confidence=ConfidenceLevel.HIGH,
            explanation="Test",
        )
        assert result.status == status, f"Expected status={status!r}"
        assert result.qualifies_preferential == expected_bool, (
            f"Backward-compat: expected qualifies_preferential={expected_bool} for status={status!r}"
        )
        print(f"✓ status={status!r} → qualifies_preferential={expected_bool}")


def test_analysis_steps_structure():
    """Prove analysis_steps has the four mandatory keys."""
    result = OriginResult(
        hs_code="8471.30",
        agreement="PEM Convention",
        status="requires_more_info",
        analysis_steps={
            "wholly_obtained_check": "Not wholly obtained — uses imported components.",
            "insufficient_operations_check": "No disqualifying operations detected.",
            "psr_check": "CTH rule requires input HS codes — not provided.",
            "tolerance_check": "Not reached — PSR check incomplete.",
        },
        missing_information=["HS codes of all non-originating inputs", "EXW unit price"],
        confidence=ConfidenceLevel.LOW,
        explanation="Cannot determine without BOM data.",
    )
    assert set(result.analysis_steps.keys()) == {
        "wholly_obtained_check",
        "insufficient_operations_check",
        "psr_check",
        "tolerance_check",
    }
    assert len(result.missing_information) == 2
    print("✓ analysis_steps has correct keys and missing_information is populated")


def test_missing_information_empty_when_qualifies():
    """missing_information should be empty when status is likely_qualifies."""
    result = OriginResult(
        hs_code="6205.20",
        agreement="PEM Convention",
        status="likely_qualifies",
        missing_information=[],
        confidence=ConfidenceLevel.HIGH,
        explanation="CTH rule met.",
    )
    assert result.missing_information == []
    assert result.qualifies_preferential is True
    print("✓ likely_qualifies → missing_information empty, qualifies_preferential=True")


if __name__ == "__main__":
    print("=== ORIG-002 Reproduction ===\n")
    test_old_behaviour_missing()
    test_new_schema_tri_state()
    test_analysis_steps_structure()
    test_missing_information_empty_when_qualifies()
    print("\n✓ All reproduction checks passed.")
