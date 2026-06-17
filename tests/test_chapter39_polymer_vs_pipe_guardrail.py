"""Chapter 39 polyethylene primary-form versus finished-pipe guardrail tests."""

from __future__ import annotations

import json
from pathlib import Path

from customs_assistant.classification.decision_engine import ClassificationDecisionEngine
from customs_assistant.classification.decision_models import ClassificationCandidate
from customs_assistant.classification.rules.chapter_39 import (
    apply_chapter39_primary_form_guardrail,
    infer_chapter39_polymer_profile,
)
from customs_assistant.core.models import Item


COUNTEREXAMPLE_PATH = (
    Path(__file__).parent / "fixtures" / "batch" / "chapter39_polymer_vs_pipe_counterexamples.json"
)


def _candidate(code: str, *, selected_by_model: bool = False) -> ClassificationCandidate:
    return ClassificationCandidate(
        taric_code=code,
        description=(
            "Rigid tubes, pipes and hoses of polymers of ethylene"
            if code.startswith("3917")
            else "Polyethylene having a specific gravity of 0.94 or more"
        ),
        source_prefix=code[:8],
        selected_by_model=selected_by_model,
    )


def _decision(
    *,
    description: str,
    additional_context: str,
    selected_code: str = "3917211010",
) -> object:
    engine = ClassificationDecisionEngine()
    fact_set = engine.build_fact_set(
        Item(
            description=description,
            material="HDPE / polyethylene",
            additional_context=additional_context,
        )
    )
    return engine.evaluate(
        fact_set,
        [_candidate("3917211010", selected_by_model=True), _candidate("3901209000")],
        selected_code=selected_code,
    )


def test_set1_like_hdpe_bags_density_and_document_hs_selects_3901209000() -> None:
    """SET_1-style evidence promotes primary-form HDPE over a pipe article candidate."""

    decision = _decision(
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        additional_context=(
            "material HDPE polyethylene Hostalen; density 0.959 g/cm3; "
            "physical presentation 935 bags on 17 pallets; source HS 39012090; "
            "finished-article indicators none evidenced"
        ),
    )

    assert decision.selected_code == "3901209000"
    assert decision.decision_source == "chapter39_primary_form_guardrail"
    assert decision.high_confidence_allowed is True
    assert any("Heading 3917 covers finished tubes" in note for note in decision.rule_notes)
    assert any("density about 0.959" in note for note in decision.rule_notes)


def test_true_finished_hdpe_pipe_fixture_does_not_force_3901() -> None:
    """A shipment with dimensions and pieces/bundles remains eligible for 3917."""

    fixture = json.loads(COUNTEREXAMPLE_PATH.read_text(encoding="utf-8"))["finished_pipe"]
    decision = _decision(
        description=fixture["description"],
        additional_context=(
            f"material {fixture['material_family']}; "
            f"presentation {fixture['physical_presentation']}; "
            f"dimensions {fixture['dimensions']}; "
            "document HS 39172110"
        ),
    )

    assert decision.selected_code == "3917211010"
    assert decision.decision_source != "chapter39_primary_form_guardrail"
    assert not any(candidate.taric_code == "3901209000" for candidate in decision.generated_candidates)
    pipe_result = next(result for result in decision.validation_results if result.taric_code == "3917211010")
    assert pipe_result.passed is True


def test_conflicting_bags_and_pipe_dimensions_fixture_requires_review() -> None:
    """Mixed primary-form packaging and finished-pipe dimensions blocks automatic selection."""

    fixture = json.loads(COUNTEREXAMPLE_PATH.read_text(encoding="utf-8"))[
        "conflicting_pipe_and_primary_form"
    ]
    decision = _decision(
        description=fixture["description"],
        additional_context=(
            f"material {fixture['material_family']}; "
            f"presentation {fixture['physical_presentation']}; "
            f"dimensions {fixture['dimensions']}; "
            "source HS 39012090"
        ),
    )

    assert decision.needs_clarification is True
    assert decision.high_confidence_allowed is False
    assert decision.confidence_cap == "medium"
    assert any("conflicting" in reason.lower() for reason in decision.blocking_rule_reasons)
    assert decision.clarification_need is not None
    assert any(
        "primary-form versus finished-article" in attribute
        for attribute in decision.clarification_need.missing_attributes
    )


def test_guardrail_can_generate_3901209000_from_document_hs_when_candidate_is_missing() -> None:
    """Document-supplied 39012090 can generate a 10-digit primary-form candidate."""

    engine = ClassificationDecisionEngine()
    fact_set = engine.build_fact_set(
        Item(
            description="HDPE PIPE grade HOSTALEN CRP100 BLACK",
            material="HDPE / polyethylene",
            additional_context=(
                "density 0.959 g/cm3; 935 bags on 17 pallets; source HS 39012090"
            ),
        )
    )
    profile = infer_chapter39_polymer_profile(fact_set)
    outcome = apply_chapter39_primary_form_guardrail(
        [_candidate("3917211010", selected_by_model=True)],
        "3917211010",
        profile,
    )

    assert outcome.selected_code == "3901209000"
    assert outcome.generated_candidate is not None
    assert outcome.generated_candidate.taric_code == "3901209000"
    assert "3917211010" in outcome.rejected_codes
