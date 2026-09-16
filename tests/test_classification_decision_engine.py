"""Tests for deterministic classification decision hardening."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.decision_engine import ClassificationDecisionEngine
from customs_assistant.classification.decision_models import (
    CandidateSelectionDecision,
    ClassificationCandidate,
)
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item


def _candidate(code: str, description: str) -> ClassificationCandidate:
    """Return an official candidate fixture."""

    return ClassificationCandidate(taric_code=code, description=description)


@pytest.mark.asyncio
async def test_additional_digits_reject_non_descendant_lookup_rows() -> None:
    classifier = object.__new__(TARICClassifier)
    classifier._children_cache = {}
    classifier.duty_service = SimpleNamespace(get_valid_children=AsyncMock(return_value=[
        ("3923900000", "Packaging containers"),
    ]))
    result = ClassificationResult(
        taric_code="2809200000", taric_code_formatted="2809.20.00.00",
        description="Synthetic chemical", confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Source identity", reasoning="Source-backed recommendation", legal_notes_used=[],
    )
    await classifier._resolve_additional_digits(Item(description="Synthetic chemical 85%"), result)
    assert result.taric_code == "2809200000"
    assert result.needs_clarification
    assert "Additional-digit validation corrected" not in result.reasoning


@pytest.mark.asyncio
async def test_pipeline_does_not_promote_rejected_cross_heading_alternative(monkeypatch) -> None:
    """Lexical ranking cannot revive a model-rejected product heading."""
    classifier = object.__new__(TARICClassifier)
    classifier.decision_engine = ClassificationDecisionEngine()
    classifier._enumerate_deterministic_candidates = AsyncMock(return_value=[
        _candidate("2809200000", "Phosphoric acid and polyphosphoric acids"),
        _candidate("2106909285", "Other food preparations"),
    ])
    classifier.decision_engine.evaluate = MagicMock(return_value=CandidateSelectionDecision(
        selected_code="2106909285", rule_notes=["Higher lexical score"],
    ))
    monkeypatch.setattr("customs_assistant.classification.classifier.get_config", lambda: SimpleNamespace(
        classification_deterministic_candidate_pipeline_enabled=True,
        classification_max_candidate_children=50,
        classification_confidence_gate_enabled=True,
    ))
    result = ClassificationResult(
        taric_code="2809200000", taric_code_formatted="2809.20.00.00",
        description="Phosphoric acid", confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Chemical identity", reasoning="Classified as an inorganic acid.",
        legal_notes_used=[], alternatives=[Alternative(
            code="2106909285", description="Other food preparations",
            reason_rejected="Food grade does not make this a food preparation.",
        )],
    )
    updated = await classifier._apply_deterministic_candidate_pipeline(
        Item(description="PHOSPHORIC ACID 85% FOOD GRADE"), result,
    )
    assert updated.taric_code == "2809200000"
    assert updated.needs_clarification and updated.requires_final_confirmation
    assert updated.reasoning == "Classified as an inorganic acid."
    assert updated.candidate_validation_summary["proposed_code"] == "2106909285"
    assert updated.candidate_validation_summary["original_code"] == "2809200000"


def _evaluate(
    description: str,
    candidates: list[ClassificationCandidate],
    *,
    selected_code: str | None = None,
    additional_context: str | None = None,
) -> CandidateSelectionDecision:
    """Evaluate candidate fixtures for a product description."""

    engine = ClassificationDecisionEngine()
    return engine.evaluate(
        engine.build_fact_set(Item(description=description, additional_context=additional_context)),
        candidates,
        selected_code=selected_code,
    )


def _validation(decision: CandidateSelectionDecision, code: str):
    """Return the validation record for one candidate code."""

    return next(result for result in decision.validation_results if result.taric_code == code)


def test_generic_shared_tokens_do_not_allow_high_confidence_without_decisive_facts() -> None:
    """Generic shared tokens alone should cap confidence below filing-grade certainty."""

    decision = _evaluate(
        "router apparatus for data communication",
        [
            _candidate("9999000010", "Data communication router apparatus"),
            _candidate("9999000090", "Other data communication apparatus"),
        ],
        selected_code="9999000010",
    )

    assert decision.high_confidence_allowed is False
    assert decision.confidence_cap == "medium"
    assert all(
        result.fact_matches == 0 and result.numeric_matches == 0
        for result in decision.validation_results
    )


def test_explicit_product_fact_selects_correct_official_sibling_candidate() -> None:
    """An explicit decisive product fact should select the matching official sibling."""

    decision = _evaluate(
        "diesel passenger vehicle",
        [
            _candidate("9901000010", "Petrol passenger vehicles"),
            _candidate("9901000020", "Diesel passenger vehicles"),
        ],
        selected_code="9901000010",
    )

    assert decision.selected_code == "9901000020"
    assert decision.needs_clarification is False
    selected = _validation(decision, "9901000020")
    rejected = _validation(decision, "9901000010")
    assert selected.fact_matches > 0
    assert rejected.passed is False
    assert rejected.fact_conflicts
    assert rejected.attribute_conflicts == ["fuel type"]


def test_missing_decisive_attribute_creates_clarification_requirement() -> None:
    """Missing sibling-distinguishing facts should create a targeted clarification."""

    decision = _evaluate(
        "passenger vehicle",
        [
            _candidate("9901000010", "Petrol passenger vehicles"),
            _candidate("9901000020", "Diesel passenger vehicles"),
        ],
        selected_code="9901000010",
    )

    assert decision.needs_clarification is True
    assert decision.high_confidence_allowed is False
    assert "fuel type" in decision.clarification_blockers
    assert decision.clarification_need is not None
    assert "fuel type" in decision.clarification_need.question.casefold()


def test_residual_other_code_is_deprioritized_when_specific_fact_supported_child_exists() -> None:
    """Residual Other should yield to a sibling backed by explicit product facts."""

    decision = _evaluate(
        "plastic ferrule plug for pressure connector",
        [
            _candidate("3926909758", "Plastic ferrules and plugs suitable for pressure connectors"),
            _candidate("3926909790", "Other articles of plastics"),
        ],
        selected_code="3926909790",
    )

    assert decision.selected_code == "3926909758"
    specific = _validation(decision, "3926909758")
    residual = _validation(decision, "3926909790")
    assert specific.fact_matches > residual.fact_matches
    assert "Material" in specific.attribute_matches
    assert "Article form" in specific.attribute_matches
    assert residual.residual is True
    assert residual.score < specific.score


def test_residual_other_code_can_be_selected_only_without_specific_candidate_support() -> None:
    """Residual Other can remain selected when no specific sibling has fact support."""

    decision = _evaluate(
        "plastic article",
        [
            _candidate("3926909758", "Plastic ferrules and plugs suitable for pressure connectors"),
            _candidate("3926909790", "Other articles of plastics"),
        ],
        selected_code="3926909790",
    )

    assert decision.selected_code == "3926909790"
    assert decision.high_confidence_allowed is False
    assert _validation(decision, "3926909758").fact_matches == 0
    assert _validation(decision, "3926909758").numeric_matches == 0
    assert "Article form" in _validation(decision, "3926909790").required_attributes_missing
    assert _validation(decision, "3926909790").residual is True


@pytest.mark.parametrize(
    ("description", "candidates", "selected_code", "expected_code", "unit_kind"),
    [
        (
            "Used diesel passenger vehicle 1550 cm3",
            [
                _candidate("8703319000", "Used diesel vehicles not exceeding 1500 cm3"),
                _candidate(
                    "8703329000",
                    "Used diesel vehicles exceeding 1500 cm3 but not exceeding 2500 cm3",
                ),
            ],
            "8703319000",
            "8703329000",
            "volume_cm3",
        ),
        (
            "machine weighing 2 kg",
            [
                _candidate("9902000010", "Machines weighing not exceeding 1 kg"),
                _candidate("9902000020", "Machines weighing exceeding 1 kg but not exceeding 5 kg"),
            ],
            "9902000010",
            "9902000020",
            "mass_kg",
        ),
        (
            "panel 50 cm",
            [
                _candidate("9903000010", "Panels length not exceeding 30 cm"),
                _candidate("9903000020", "Panels length exceeding 30 cm but not exceeding 100 cm"),
            ],
            "9903000010",
            "9903000020",
            "length_m",
        ),
        (
            "solution 12 percent alcohol",
            [
                _candidate("9904000010", "Preparations alcohol strength not exceeding 10 percent"),
                _candidate("9904000020", "Preparations alcohol strength exceeding 10 percent"),
            ],
            "9904000010",
            "9904000020",
            "percentage",
        ),
        (
            "beer 0 percent",
            [
                _candidate("2202910000", "Non-alcoholic beer, alcohol strength not exceeding 0.5 percent"),
                _candidate("2203000100", "Beer made from malt, alcohol strength exceeding 0.5 percent"),
            ],
            "2203000100",
            "2202910000",
            "percentage",
        ),
    ],
)
def test_numeric_facts_affect_candidate_selection(
    description: str,
    candidates: list[ClassificationCandidate],
    selected_code: str,
    expected_code: str,
    unit_kind: str,
) -> None:
    """Engine capacity, weight, dimensions, percentage, and strength steer selection."""

    engine = ClassificationDecisionEngine()
    fact_set = engine.build_fact_set(Item(description=description))
    decision = engine.evaluate(fact_set, candidates, selected_code=selected_code)

    assert any(fact.unit_kind == unit_kind for fact in fact_set.numeric_facts)
    assert decision.selected_code == expected_code
    assert _validation(decision, expected_code).numeric_matches >= 1
    assert _validation(decision, expected_code).numeric_evidence[0].outcome == "matched"
    assert _validation(decision, selected_code).passed is False
    assert _validation(decision, selected_code).numeric_evidence[0].outcome == "conflict"


def test_multilingual_synonyms_and_bulgarian_capacity_are_preserved() -> None:
    """Existing multilingual synonyms and Bulgarian cc extraction should still work."""

    engine = ClassificationDecisionEngine()
    fact_set = engine.build_fact_set(
        Item(description="Употребяван бензинов автомобил 1550 кобика")
    )
    decision = engine.evaluate(
        fact_set,
        [
            _candidate(
                "9903000010",
                "Spark-ignition vehicles exceeding 1500 cm3 but not exceeding 3000 cm3: New",
            ),
            _candidate(
                "9903000090",
                "Spark-ignition vehicles exceeding 1500 cm3 but not exceeding 3000 cm3: Used",
            ),
        ],
        selected_code="9903000010",
    )

    assert fact_set.facts["condition"] == "used"
    assert any(
        fact.unit_kind == "volume_cm3" and fact.value == 1550
        for fact in fact_set.numeric_facts
    )
    assert decision.selected_code == "9903000090"

    synonym_fact_set = engine.build_fact_set(Item(description="gasoline passenger vehicle"))
    assert synonym_fact_set.facts["fuel_type"] == "petrol"


def test_chapter39_guardrail_selects_polyethylene_primary_form_over_pipe_article() -> None:
    """HDPE material in bags/pallets routes to 3901.20, not finished pipe heading 3917."""

    decision = _evaluate(
        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        [
            _candidate("3917211010", "Tubes, pipes and hoses, rigid, of polymers of ethylene"),
            _candidate("3901209000", "Polyethylene having a specific gravity of 0.94 or more, in primary forms"),
        ],
        selected_code="3917211010",
        additional_context=(
            "Classification evidence: Hostalen CRP 100 Black; material polyethylene/HDPE; "
            "density 0.959 g/cm3; packaging 935 bags on 17 pallets; document HS/CN 39012090; "
            "Primary-form indicators: bags, pallets; Intended-use/application indicators: pipe grade, hdpe pipe; "
            "Finished-article indicators: none evidenced"
        ),
    )

    assert decision.selected_code == "3901209000"
    assert decision.decision_source == "chapter39_primary_form_guardrail"
    rejected = _validation(decision, "3917211010")
    assert rejected.passed is False
    assert "primary-form versus finished-pipe evidence" in rejected.fact_conflicts
    assert any("Heading 3917 covers finished tubes" in reason for reason in rejected.reasons)


def test_chapter39_guardrail_does_not_force_primary_form_for_finished_pipe() -> None:
    """Finished-pipe dimensions and article presentation keep 3917 available."""

    decision = _evaluate(
        "HDPE pipes diameter 110 mm wall thickness 6.6 mm length 6 m, 100 pieces in bundles",
        [
            _candidate("3917211010", "Tubes, pipes and hoses, rigid, of polymers of ethylene"),
            _candidate("3901209000", "Polyethylene having a specific gravity of 0.94 or more, in primary forms"),
        ],
        selected_code="3917211010",
    )

    assert decision.selected_code != "3901209000"
    assert decision.decision_source == "deterministic_candidate_pipeline"
    assert _validation(decision, "3917211010").passed is True


def test_chapter39_guardrail_blocks_conflicting_primary_and_finished_evidence() -> None:
    """Mixed bags/pallets evidence and pipe dimensions require reviewer resolution."""

    decision = _evaluate(
        "HDPE pipes diameter 110 mm in 935 bags on 17 pallets",
        [
            _candidate("3917211010", "Tubes, pipes and hoses, rigid, of polymers of ethylene"),
            _candidate("3901209000", "Polyethylene having a specific gravity of 0.94 or more, in primary forms"),
        ],
        selected_code="3917211010",
        additional_context=(
            "Primary-form indicators: bags, pallets; Finished-article indicators: diameter, wall thickness"
        ),
    )

    assert decision.needs_clarification is True
    assert decision.high_confidence_allowed is False
    assert "primary-form versus finished-article presentation" in decision.clarification_blockers
    assert decision.blocking_rule_reasons


@pytest.mark.asyncio
async def test_classifier_pipeline_blocks_unexpanded_document_cn_without_live_services() -> None:
    """Classifier post-processing blocks rather than inventing a TARIC from document CN."""

    app_config = SimpleNamespace(
        taric_version="fixture-2026",
        classification_deterministic_candidate_pipeline_enabled=True,
        classification_confidence_gate_enabled=True,
        classification_max_candidate_children=50,
    )
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ), patch("customs_assistant.classification.classifier.TaricDutyService"), patch(
        "customs_assistant.classification.classifier.get_config",
        return_value=app_config,
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())

    classifier._enumerate_deterministic_candidates = AsyncMock(
        return_value=[
            _candidate("3917211010", "Tubes, pipes and hoses, rigid, of polymers of ethylene")
        ]
    )
    item = Item(
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        additional_context=(
            "Classification evidence: Hostalen CRP 100 Black; material polyethylene/HDPE; "
            "density 0.959 g/cm3; packaging 935 bags on 17 pallets; document HS/CN 39012090; "
            "Primary-form indicators: bags, pallets; Finished-article indicators: none evidenced"
        ),
    )
    result = ClassificationResult(
        taric_code="3917211010",
        taric_code_formatted="3917.21.10.10",
        description="Tubes, pipes and hoses, rigid, of polymers of ethylene",
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Initial model selection.",
        reasoning="Initial model reasoning.",
        legal_notes_used=[],
    )

    updated = await classifier._apply_deterministic_candidate_pipeline(item, result)

    assert updated.taric_code == "3917211010"
    assert updated.needs_clarification is True
    assert updated.requires_final_confirmation is True
    assert "primary-form versus finished-article presentation" in updated.clarification_blockers
    assert any(
        "no confirmed declarable 3901 TARIC candidate" in note
        for note in updated.fact_validation_notes
    )


@pytest.mark.asyncio
async def test_classifier_pipeline_preserves_resolved_taric_child_when_decision_returns_parent() -> None:
    """Deterministic validation must not downgrade a resolved 10-digit filing code."""

    app_config = SimpleNamespace(
        taric_version="fixture-2026",
        classification_deterministic_candidate_pipeline_enabled=True,
        classification_confidence_gate_enabled=True,
        classification_max_candidate_children=50,
    )
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ), patch("customs_assistant.classification.classifier.TaricDutyService"), patch(
        "customs_assistant.classification.classifier.get_config",
        return_value=app_config,
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())

    classifier._enumerate_deterministic_candidates = AsyncMock(return_value=[])
    classifier.decision_engine.evaluate = MagicMock(
        return_value=CandidateSelectionDecision(
            selected_code="390410",
            confidence_cap="medium",
            high_confidence_allowed=False,
            rule_notes=["Document supplied a shorter HS/CN parent code."],
        )
    )
    item = Item(description="PVC INOVYN 267RD")
    result = ClassificationResult(
        taric_code="3904100015",
        taric_code_formatted="3904.10.00.15",
        description="In the form of granules, for use in certain types of aircraft",
        confidence=ConfidenceLevel.MEDIUM,
        confidence_reasoning="Resolved official child.",
        reasoning="Initial model reasoning.",
        legal_notes_used=[],
    )

    updated = await classifier._apply_deterministic_candidate_pipeline(item, result)

    assert updated.taric_code == "3904100015"
    assert updated.taric_code_formatted == "3904.10.00.15"
    assert (
        updated.selection_decision_source
        == "deterministic_candidate_pipeline_preserved_specific_child"
    )
    assert any("Preserved the resolved 10-digit TARIC child" in note for note in updated.fact_validation_notes)
    assert (
        updated.debug_metadata["deterministic_candidate_pipeline"]["selected_code"]
        == "3904100015"
    )


@pytest.mark.asyncio
async def test_classifier_enumerates_document_supplied_candidates_before_decision() -> None:
    """Document CN codes are expanded before deterministic candidate selection."""

    app_config = SimpleNamespace(taric_version="fixture-2026")
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ), patch("customs_assistant.classification.classifier.TaricDutyService"), patch(
        "customs_assistant.classification.classifier.get_config",
        return_value=app_config,
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())

    classifier._get_cached_children = AsyncMock(
        return_value=[
            (
                "3901209000",
                "Polyethylene having a specific gravity of 0.94 or more, in primary forms",
            )
        ]
    )
    result = ClassificationResult(
        taric_code="3917211010",
        taric_code_formatted="3917.21.10.10",
        description="Tubes, pipes and hoses, rigid, of polymers of ethylene",
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Initial model selection.",
        reasoning="Initial model reasoning.",
        alternatives=[
            Alternative(
                code="3901209000",
                description="Polyethylene in primary forms",
                reason_rejected="Model alternative.",
            )
        ],
        legal_notes_used=[],
    )
    item = Item(
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901.20.90",
        additional_context="Document HS/CN evidence: 39012090 (Bill_of_Landing.pdf)",
    )
    fact_set = classifier.decision_engine.build_fact_set(item)

    candidates = await classifier._enumerate_deterministic_candidates(
        result,
        item,
        fact_set,
        max_candidates=20,
    )

    by_code = {candidate.taric_code: candidate for candidate in candidates}
    assert by_code["39012090"].source_prefix == "document_supplied"
    assert by_code["3901209000"].source_prefix in {
        "model_alternative",
        "document_supplied_expanded",
    }
    assert any(candidate.source_prefix == "document_supplied_expanded" for candidate in candidates)
