"""Reproduce classification accuracy hardening gaps before deterministic gates."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.decision_models import ClassificationFactSet
from customs_assistant.core.models import ConfidenceLevel, Item


class StaticLLM:
    """LLM double returning queued responses."""

    def __init__(self, responses: list[str]) -> None:
        """Initialize response queue.

        Args:
            responses: Raw response strings to return.

        Returns:
            None.

        Raises:
            None.
        """

        self.responses = responses

    async def generate(self, **_: object) -> str:
        """Return the next queued response.

        Args:
            **_: Ignored generation arguments.

        Returns:
            Raw response string.

        Raises:
            AssertionError: If an unexpected LLM call is made.
        """

        assert self.responses, "Unexpected LLM call"
        return self.responses.pop(0)


def _classifier(
    llm_response: str,
    *,
    children_by_prefix: dict[str, list[tuple[str, str]]],
    chapter: str = "87",
) -> TARICClassifier:
    """Create a classifier with deterministic external I/O fixtures."""

    config = SimpleNamespace(provider=SimpleNamespace(value="mock"), model="mock-model")
    app_config = SimpleNamespace(
        taric_version="fixture-2026",
        classification_deterministic_candidate_pipeline_enabled=True,
        classification_confidence_gate_enabled=True,
        classification_max_candidate_children=50,
        classification_golden_corpus_path="tests/fixtures/golden/classification_accuracy_v1.json",
    )
    with patch(
        "customs_assistant.classification.classifier.get_classification_config",
        return_value=config,
    ), patch(
        "customs_assistant.classification.classifier.get_config",
        return_value=app_config,
    ), patch(
        "customs_assistant.classification.classifier.BTISearchEngine",
    ), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine",
    ), patch(
        "customs_assistant.classification.classifier.TaricDutyService",
    ):
        classifier = TARICClassifier(llm_provider=StaticLLM([llm_response]))

    classifier.context_engine.identify_likely_chapters = MagicMock(return_value=[chapter])
    classifier.context_engine.get_classification_context = AsyncMock(return_value=f"Chapter {chapter} context")
    classifier._retrieve_pre_classification_evidence = AsyncMock(return_value=([], "query", "fixture"))
    classifier.bti_search.search_by_code = MagicMock(return_value=[])
    classifier.bti_search.filter_active_decisions = MagicMock(side_effect=lambda rows: rows)
    classifier.bti_search.filter_code_compatible_decisions = MagicMock(side_effect=lambda rows, *_args, **_kwargs: rows)
    classifier.ecj_search.search = AsyncMock(return_value=[])
    classifier.ecj_search.filter_display_rulings = MagicMock(side_effect=lambda rows: rows)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.get_regulatory_warnings = MagicMock(return_value=[])

    async def get_valid_children(
        prefix: str,
        max_results: int = 30,
        language: str | None = None,
        include_ancestor_descriptions: bool = False,
    ) -> list[tuple[str, str]]:
        return children_by_prefix.get(prefix, [])[:max_results]

    classifier.duty_service.get_valid_children = AsyncMock(side_effect=get_valid_children)
    return classifier


@pytest.mark.asyncio
async def test_bg_used_car_clarification_does_not_reask_known_condition() -> None:
    """Known Bulgarian used-condition and cc facts narrow the clarification question."""

    classifier = _classifier(
        json.dumps(
            {
                "needs_clarification": True,
                "best_guess_code": "8703239090",
                "best_guess_description": "Used passenger vehicle",
                "clarification_question": (
                    "Моля, уточнете вида на двигателя (бензинов или дизелов) "
                    "и дали автомобилът е нов или употребяван."
                ),
                "clarification_reason": "Fuel type is needed for the correct sibling.",
                "missing_classification_attributes": [],
            }
        ),
        children_by_prefix={},
    )

    result = await classifier.classify(
        Item(
            description="Употребяван пътнически автомобил с 1550 кобика мощност.",
            language="bg",
        )
    )

    assert result.needs_clarification is True
    assert result.missing_classification_attributes == ["fuel type"]
    assert "вид на двигателя" in (result.clarification_question or "")
    assert "употребяван" not in (result.clarification_question or "").casefold()
    assert result.fact_set_summary["numeric_fact_count"] == 1
    assert result.debug_metadata["clarification_fact_cleanup"]["remaining_blockers"] == ["fuel type"]


@pytest.mark.asyncio
async def test_bg_kobika_capacity_reranks_wrong_1500cc_sibling() -> None:
    """The Bulgarian cc variant ``кобика`` is a numeric fact for range validation."""

    classifier = _classifier(
        json.dumps(
            {
                "taric_code": "8703221000",
                "description": (
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 "
                    "but not exceeding 1500 cm3: New"
                ),
                "confidence": "high",
                "reasoning": "The model selected the <=1500 cm3 new branch.",
                "needs_clarification": False,
            }
        ),
        children_by_prefix={
            "87032210": [
                (
                    "8703221000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: New",
                )
            ],
            "87032200": [
                (
                    "8703221000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: New",
                ),
                (
                    "8703229000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used",
                ),
            ],
            "870322": [
                (
                    "8703229000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used",
                )
            ],
            "87032": [
                (
                    "8703229000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used",
                ),
                (
                    "8703239000",
                    "Spark-ignition passenger vehicles, exceeding 1500 cm3 but not exceeding 3000 cm3: Used",
                ),
            ],
            "8703": [
                (
                    "8703229000",
                    "Spark-ignition passenger vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used",
                ),
                (
                    "8703239000",
                    "Spark-ignition passenger vehicles, exceeding 1500 cm3 but not exceeding 3000 cm3: Used",
                ),
            ],
        },
    )

    result = await classifier.classify(
        Item(
            description=(
                "Употребяван пътнически автомобил с 1550 кобика мощност. "
                "Двигателят е бензинов и автомобилът е употребяван."
            ),
            language="bg",
        )
    )

    assert result.needs_clarification is False
    assert result.taric_code == "8703239000"
    assert result.debug_metadata["candidate_consistency_rerank"] is True
    assert result.fact_set_summary["numeric_fact_count"] >= 1


@pytest.mark.asyncio
async def test_missing_decisive_fuel_or_capacity_asks_clarification() -> None:
    """A broad used-good fact must not silently default to one technical sibling."""

    classifier = _classifier(
        json.dumps(
            {
                "taric_code": "8703231000",
                "description": "New passenger motor cars with spark-ignition engine",
                "confidence": "high",
                "reasoning": "The model defaulted to a gasoline new car.",
                "needs_clarification": False,
            }
        ),
        children_by_prefix={
            "87032310": [("8703231000", "Spark-ignition vehicles, 1500-3000 cm3: New")],
            "87032300": [
                ("8703231000", "Spark-ignition vehicles, 1500-3000 cm3: New"),
                ("8703239000", "Spark-ignition vehicles, 1500-3000 cm3: Used"),
            ],
            "87032": [
                ("8703229000", "Spark-ignition vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used"),
                ("8703239000", "Spark-ignition vehicles, exceeding 1500 cm3 but not exceeding 3000 cm3: Used"),
            ],
            "8703": [
                ("8703229000", "Spark-ignition vehicles, exceeding 1000 cm3 but not exceeding 1500 cm3: Used"),
                ("8703239000", "Spark-ignition vehicles, exceeding 1500 cm3 but not exceeding 3000 cm3: Used"),
                ("8703329000", "Compression-ignition diesel vehicles, exceeding 1500 cm3 but not exceeding 2500 cm3: Used"),
            ],
        },
    )

    result = await classifier.classify(Item(description="Употребяван лек автомобил.", language="bg"))  # noqa: RUF001

    assert result.needs_clarification is True
    assert result.confidence is ConfidenceLevel.MEDIUM
    assert {"fuel type", "engine capacity"}.issubset(set(result.missing_classification_attributes))
    assert "гориво" in (result.clarification_question or "").casefold()
    assert result.debug_metadata["deterministic_candidate_pipeline"]["decision"] == "clarification_required"
    assert result.clarification_blockers


@pytest.mark.asyncio
async def test_plastic_generic_article_keeps_residual_without_specific_facts() -> None:
    """A residual plastic article must not jump to a specific child without matching facts."""

    classifier = _classifier(
        json.dumps(
            {
                "taric_code": "3926909790",
                "description": "Other articles of plastics",
                "confidence": "high",
                "reasoning": "Only generic plastic article facts are available.",
                "needs_clarification": False,
            }
        ),
        chapter="39",
        children_by_prefix={
            "39269097": [
                ("3926909758", "Plastic ferrules and/or plugs suitable for pressure connectors"),
                ("3926909790", "Other articles of plastics"),
            ],
            "39269000": [
                ("3926909758", "Plastic ferrules and/or plugs suitable for pressure connectors"),
                ("3926909790", "Other articles of plastics"),
            ],
            "3926": [
                ("3926909758", "Plastic ferrules and/or plugs suitable for pressure connectors"),
                ("3926909790", "Other articles of plastics"),
            ],
        },
    )

    result = await classifier.classify(Item(description="Generic plastic laptop article.", language="en"))

    assert result.needs_clarification is False
    assert result.taric_code == "3926909790"
    assert result.fact_set_summary["fact_count"] >= 2
    assert result.candidate_validation_summary["selected_code"] == "3926909790"
    assert result.selection_decision_source == "deterministic_candidate_pipeline"


def test_fact_set_model_contract_is_sanitized() -> None:
    """The typed fact-set contract exposes normalized facts without raw messages."""

    fact_set = ClassificationFactSet(
        facts={"material": "plastic", "function": "connector"},
        fact_sources={"material": "description", "function": "description"},
        numeric_facts=[],
        source_hashes=["abc123def456"],
    )

    assert fact_set.fact_count == 2
    assert "raw_message" not in fact_set.model_dump(mode="json")
