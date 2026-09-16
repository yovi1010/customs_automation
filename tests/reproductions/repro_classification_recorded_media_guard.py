"""Reproduce recorded/unrecorded media child-code contradictions."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Item


def _run(coro):
    """Run an async coroutine for reproduction-style tests."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classifier() -> TARICClassifier:
    """Create a classifier with external services mocked."""
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())
    classifier.duty_service = MagicMock()
    classifier._children_cache = {}
    return classifier


def _result(code: str, description: str, reasoning: str = "GIR 1.") -> ClassificationResult:
    """Build a classification result for additional-digit reproduction tests."""
    return ClassificationResult(
        taric_code=code,
        taric_code_formatted=TARICClassifier._format_code(code),
        description=description,
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Test confidence.",
        reasoning=reasoning,
    )


def _media_children() -> list[tuple[str, str]]:
    """Return the 8523.80 TARIC children seen in the runtime log."""
    return [
        ("8523801000", "Unrecorded"),
        ("8523809000", "Other"),
    ]


def test_recorded_media_rejects_llm_unrecorded_child_selection() -> None:
    """A recorded vinyl record must not be disambiguated to Unrecorded."""
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(return_value=_media_children())
    classifier.llm.generate = AsyncMock(
        return_value=json.dumps(
            {
                "selected_code": "8523801000",
                "reasoning": "Incorrectly selected despite recorded music.",
            }
        )
    )

    result = _run(
        classifier._resolve_additional_digits(
            Item(description="I got it wrong. Actually the vinyl has music on it."),
            _result("8523800000", "Other media, recorded"),
        )
    )

    # The supplied leaves are outside CN 85238000: retain the provisional
    # parent for review rather than inventing a hierarchy or choosing unrecorded.
    assert result.taric_code == "8523800000"
    assert result.needs_clarification
    assert result.debug_metadata["additional_digit_disagreement"]["original_code"] == "8523800000"


def test_recorded_media_backtracks_from_single_unrecorded_child() -> None:
    """A wrong 8523.80.10 LLM answer should be checked against sibling children."""
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [("8523801000", "Unrecorded")],
            _media_children(),
        ]
    )

    result = _run(
        classifier._resolve_additional_digits(
            Item(description="The vinyl is recorded."),
            _result(
                "8523801000",
                "Gramophone records",
                reasoning="The item is a vinyl disc with recorded music.",
            ),
        )
    )

    assert result.taric_code == "8523809000"
    assert result.description == "Other"


def test_unrecorded_media_backtracks_from_single_other_child() -> None:
    """An empty vinyl disc should not remain under residual Other."""
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [("8523809000", "Other")],
            _media_children(),
        ]
    )

    result = _run(
        classifier._resolve_additional_digits(
            Item(description="Empty vinyl plate for music."),
            _result("8523809000", "Other media, unrecorded"),
        )
    )

    assert result.taric_code == "8523801000"
    assert result.description == "Unrecorded"


def test_recording_state_terms_are_negation_aware() -> None:
    """Recorded/unrecorded fact extraction must respect local negation."""
    assert TARICClassifier._recording_state_from_product("empty vinyl records") == "unrecorded"
    assert TARICClassifier._recording_state_from_product("not empty vinyl records") == "recorded"
    assert TARICClassifier._recording_state_from_product("blank discs") == "unrecorded"
    assert TARICClassifier._recording_state_from_product("not blank discs") == "recorded"
    assert TARICClassifier._recording_state_from_product("unrecorded media") == "unrecorded"
    assert TARICClassifier._recording_state_from_product("not unrecorded media") == "recorded"
    assert TARICClassifier._recording_state_from_product("recorded with music") == "recorded"
