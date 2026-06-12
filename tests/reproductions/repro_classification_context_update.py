"""Reproduce classification chat context updates and generic candidate reranking."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationFactDelta,
    ClassificationResult,
    ConfidenceLevel,
    Item,
    SessionStage,
    SessionState,
)
from customs_assistant.core.response_formatter import ResponseFormatter


class ProductFactClassifier:
    """Conversation classifier double that exposes descriptions and fact deltas."""

    def __init__(self) -> None:
        """Initialize captured classifier calls."""

        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Classify deterministically from captured product facts.

        Args:
            item: Product item supplied by the conversation handler.

        Returns:
            Classification result with debug metadata preserved by the handler.

        Raises:
            None.
        """

        self.items.append(item.model_copy(deep=True))
        text = item.description.casefold()
        if "steel" in text or "cutting" in text:
            return ClassificationResult(
                taric_code="8205598000",
                taric_code_formatted="8205.59.80.00",
                description="Other hand tools of base metal",
                confidence=ConfidenceLevel.HIGH,
                reasoning="The added material/function facts identify a hand tool.",
            )
        return ClassificationResult(
            taric_code="3926909790",
            taric_code_formatted="3926.90.97.90",
            description="Other articles of plastics",
            confidence=ConfidenceLevel.MEDIUM,
            reasoning="Only a generic article description was available.",
        )


class StaticLLM:
    """LLM double returning queued JSON responses."""

    def __init__(self, responses: list[str]) -> None:
        """Initialize response queue.

        Args:
            responses: Raw responses returned from ``generate``.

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
            AssertionError: If no response remains.
        """

        assert self.responses, "Unexpected LLM call"
        return self.responses.pop(0)


def _run(coro):
    """Run a coroutine in an isolated event loop."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_handler(classifier: ProductFactClassifier) -> ConversationHandler:
    """Create a conversation handler with external lookups mocked."""

    ecj_search = MagicMock()
    ecj_search.search = AsyncMock(return_value=[])
    return ConversationHandler(
        classifier=classifier,
        ecj_search=ecj_search,
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=ResponseFormatter(),
    )


def _make_taric_classifier(
    llm_response: str,
    *,
    children_by_prefix: dict[str, list[tuple[str, str]]] | None = None,
) -> TARICClassifier:
    """Create a real classifier instance with all external I/O mocked."""

    config = SimpleNamespace(provider=SimpleNamespace(value="mock"), model="mock-model")
    app_config = SimpleNamespace(taric_version="fixture-2026")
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

    classifier.context_engine.identify_likely_chapters = MagicMock(return_value=["87"])
    classifier.context_engine.get_classification_context = AsyncMock(return_value="Chapter 87 context")
    classifier._retrieve_pre_classification_evidence = AsyncMock(return_value=([], "query", "fixture"))
    classifier.bti_search.search_by_code = MagicMock(return_value=[])
    classifier.bti_search.filter_active_decisions = MagicMock(side_effect=lambda rows: rows)
    classifier.bti_search.filter_code_compatible_decisions = MagicMock(
        side_effect=lambda rows, *_args, **_kwargs: rows
    )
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
        """Return sibling candidates for a generic used/new inconsistency."""

        if children_by_prefix is not None:
            return children_by_prefix.get(prefix, [])
        if prefix == "87032310":
            return [("8703231000", "New passenger motor cars with spark-ignition engine")]
        if prefix == "87032300":
            return [
                ("8703231000", "New passenger motor cars with spark-ignition engine"),
                ("8703239000", "Used passenger motor cars with spark-ignition engine"),
            ]
        return []

    classifier.duty_service.get_valid_children = AsyncMock(side_effect=get_valid_children)
    return classifier


def test_classification_fact_delta_model_contract() -> None:
    """Fact deltas carry typed audit data without storing raw text in metadata."""

    delta = ClassificationFactDelta(
        raw_message_hash="abc123def456",
        extracted_fact_phrases=["made of steel", "used for cutting"],
        language="en",
        confidence=0.85,
        change_type="additive",
    )

    assert delta.raw_message_hash == "abc123def456"
    assert delta.extracted_fact_phrases == ["made of steel", "used for cutting"]
    assert delta.change_type == "additive"


@pytest.mark.asyncio
async def test_used_second_hand_bulgarian_car_prompt_reranks_generically() -> None:
    """A Bulgarian used-car fact should rerank siblings without a vehicle branch."""

    llm_response = json.dumps(
        {
            "taric_code": "8703231000",
            "description": "New passenger motor cars with spark-ignition engine",
            "confidence": "high",
            "reasoning": "LLM selected a valid but semantically inconsistent child.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 87"],
            "needs_clarification": False,
        }
    )
    classifier = _make_taric_classifier(llm_response)
    item = Item(
        description="Употребяван лек автомобил с бензинов двигател.",  # noqa: RUF001
        language="bg",
        classification_fact_delta=ClassificationFactDelta(
            raw_message_hash="used-car-fixture",
            extracted_fact_phrases=["Употребяван лек автомобил"],
            language="bg",
            confidence=0.9,
            change_type="additive",
        ),
    )

    result = await classifier.classify(item)

    assert result.taric_code == "8703239000"
    assert "Used passenger" in result.description
    assert result.debug_metadata["candidate_consistency_rerank"] is True
    assert result.debug_metadata["classification_fact_delta"]["raw_message_hash"] == "used-car-fixture"


@pytest.mark.asyncio
async def test_initial_turn_used_fact_reranks_without_fact_delta() -> None:
    """Initial product facts should be enforced before the user corrects the result."""

    llm_response = json.dumps(
        {
            "taric_code": "8703231000",
            "description": "New passenger motor cars with spark-ignition engine",
            "confidence": "high",
            "reasoning": "LLM selected a semantically inconsistent child.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 87"],
            "needs_clarification": False,
        }
    )
    classifier = _make_taric_classifier(llm_response)
    item = Item(
        description="Употребяван лек автомобил с бензинов двигател.",  # noqa: RUF001
        language="bg",
    )

    result = await classifier.classify(item)

    assert result.taric_code == "8703239000"
    assert "Used passenger" in result.description
    assert result.debug_metadata["initial_fact_extraction"]["source"] == "item_fields"
    assert result.debug_metadata["candidate_consistency_rerank"] is True


@pytest.mark.asyncio
async def test_other_child_reranks_to_explicit_used_sibling() -> None:
    """A residual child should yield to a sibling that directly satisfies explicit facts."""

    llm_response = json.dumps(
        {
            "taric_code": "8703321900",
            "description": "Diesel passenger vehicles, 1500-2500 cm3: Used",
            "confidence": "high",
            "reasoning": "LLM prose says used but the selected child is Other.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 87"],
            "needs_clarification": False,
        }
    )
    classifier = _make_taric_classifier(
        llm_response,
        children_by_prefix={
            "87033219": [("8703321900", "Diesel vehicles, 1500-2500 cm3: Other")],
            "87033200": [
                ("8703321100", "Diesel vehicles, exceeding 1500 cm3 but not exceeding 2500 cm3: New"),
                ("8703321900", "Diesel vehicles, exceeding 1500 cm3 but not exceeding 2500 cm3: Other"),
                ("8703329000", "Diesel vehicles, exceeding 1500 cm3 but not exceeding 2500 cm3: Used"),
            ],
        },
    )
    item = Item(
        description="Употребяван дизелов автомобил с 1550 кубика.",  # noqa: RUF001
        language="bg",
    )

    result = await classifier.classify(item)

    assert result.taric_code == "8703329000"
    assert result.description.endswith("Used")
    assert result.llm_description == "Diesel passenger vehicles, 1500-2500 cm3: Used"
    assert result.official_description_source == "candidate_fact_consistency_rerank"
    assert result.debug_metadata["description_mismatch_resolved"] is True


@pytest.mark.asyncio
async def test_numeric_range_rejects_candidate_that_excludes_product_value() -> None:
    """Generic numeric range validation should compare product values to sibling ranges."""

    llm_response = json.dumps(
        {
            "taric_code": "8703319000",
            "description": "Used diesel vehicles not exceeding 1500 cm3",
            "confidence": "high",
            "reasoning": "LLM missed that 1550 exceeds the selected range.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 87"],
            "needs_clarification": False,
        }
    )
    classifier = _make_taric_classifier(
        llm_response,
        children_by_prefix={
            "87033190": [("8703319000", "Used diesel vehicles not exceeding 1500 cm3")],
            "87033100": [
                ("8703311000", "New diesel vehicles not exceeding 1500 cm3"),
                ("8703319000", "Used diesel vehicles not exceeding 1500 cm3"),
            ],
            "87033": [
                ("8703319000", "Used diesel vehicles not exceeding 1500 cm3"),
                ("8703329000", "Used diesel vehicles exceeding 1500 cm3 but not exceeding 2500 cm3"),
            ],
        },
    )
    item = Item(
        description="Used diesel passenger vehicle, 1550 cm3.",
        language="en",
    )

    result = await classifier.classify(item)

    assert result.taric_code == "8703329000"
    assert result.debug_metadata["numeric_range_validation"]["selected_conflicted"] is True


def test_residual_detection_does_not_treat_used_90_suffix_as_other() -> None:
    """A code ending in 90 is not residual when the description is specific."""

    assert TARICClassifier._is_residual_code("8703239000", "Used passenger motor cars") is False
    assert TARICClassifier._is_residual_code("8703321900", "Other") is True


def test_candidate_consistency_has_no_vehicle_specific_branch() -> None:
    """Fact enforcement should stay generic rather than hardcoding car examples."""

    implementation = "\n".join(
        [
            inspect.getsource(TARICClassifier._select_fact_consistent_child),
            inspect.getsource(TARICClassifier._rerank_candidate_for_fact_consistency),
            inspect.getsource(TARICClassifier._candidate_sibling_prefixes),
        ]
    )

    assert "8703" not in implementation
    assert "passenger motor" not in implementation.casefold()
    assert "used car" not in implementation.casefold()
    assert "vehicle-specific" not in implementation.casefold()


async def _classify_then_add_material_function_fact() -> tuple[SessionState, ProductFactClassifier]:
    """Run initial classification followed by an additive material/function fact."""

    classifier = ProductFactClassifier()
    handler = _make_handler(classifier)
    session = SessionState(
        session_id="classification-context-update",
        stage=SessionStage.CLASSIFICATION,
    )

    first = await handler.handle_classification(session, "Small handheld article.")
    assert first.classification is not None
    assert first.classification.taric_code == "3926909790"

    second = await handler.handle_classification(
        session,
        "It is made of steel and used for cutting packaging.",
    )
    assert second.classification is not None
    assert second.classification.taric_code == "8205598000"
    return session, classifier


def test_material_function_new_fact_after_classification_triggers_reclassification() -> None:
    """New material/function facts after a result should mutate context and reclassify."""

    session, classifier = _run(_classify_then_add_material_function_fact())

    assert len(classifier.items) == 2
    assert session.latest_classification_fact_delta is not None
    assert session.latest_classification_fact_delta.change_type == "additive"
    assert "steel" in " ".join(session.latest_classification_fact_delta.extracted_fact_phrases).casefold()
    assert session.classification is not None
    assert session.classification.debug_metadata["classification_fact_delta"]["change_type"] == "additive"


def test_disagreement_only_does_not_mutate_classification_context() -> None:
    """A bare challenge should ask for facts without changing item context."""

    classifier = ProductFactClassifier()
    handler = _make_handler(classifier)
    session = SessionState(
        session_id="classification-context-disagreement",
        stage=SessionStage.CLASSIFICATION,
    )

    _run(handler.handle_classification(session, "Small handheld article."))
    original_description = session.item.description if session.item else ""

    response = _run(handler.handle_classification(session, "This classification is wrong."))

    assert response.has_new_result is False
    assert len(classifier.items) == 1
    assert session.item is not None
    assert session.item.description == original_description
    assert session.latest_classification_fact_delta is None


def test_no_hardcoded_vehicle_heading_in_classification_context_sources() -> None:
    """The regression must not be implemented with a hardcoded vehicle heading."""

    source_paths = [
        Path("src/customs_assistant/core/conversation.py"),
        Path("src/customs_assistant/classification/classifier.py"),
    ]
    hardcoded_heading_patterns = (
        '"8703"',
        "'8703'",
        ".startswith(\"8703\")",
        ".startswith('8703')",
        "[:4] == \"8703\"",
        "[:4] == '8703'",
    )
    for source_path in source_paths:
        source = source_path.read_text(encoding="utf-8")
        assert not any(pattern in source for pattern in hardcoded_heading_patterns)
