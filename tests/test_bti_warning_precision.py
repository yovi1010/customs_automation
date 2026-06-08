"""Regression tests for BTI warning precision and final-code display scope."""

from __future__ import annotations

from tests.reproductions.repro_bti_warning_precision import *  # noqa: F403

from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.core.models import BTIDecision


def _decision(reference: str, code: str) -> BTIDecision:
    """Build an active BTI decision fixture."""

    return BTIDecision(
        bti_reference=reference,
        issuing_country="DE",
        nomenclature_code=code,
        description_of_goods="Lithium-ion accumulator.",
        classification_justification=f"Classified under {code}.",
        status="VALID",
        start_date="2026-01-01",
        holder_match=False,
    )


def test_final_code_bti_filter_keeps_only_compatible_cn_or_taric_codes() -> None:
    """Final-code BTI display keeps selected CN/TARIC matches only."""

    decisions = [
        _decision("EXACT", "8507600090"),
        _decision("CN", "85076000************"),
        _decision("WRONG", "85444290"),
        _decision("TOO-BROAD", "850760"),
    ]

    filtered = BTISearchEngine.filter_code_compatible_decisions(
        decisions,
        "8507600090",
        min_match_digits=8,
    )

    assert [decision.bti_reference for decision in filtered] == ["EXACT", "CN"]
