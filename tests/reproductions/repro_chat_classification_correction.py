"""Reproduce classification chat corrections being appended as conflicting facts."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
    SessionStage,
    SessionState,
)
from customs_assistant.core.response_formatter import ResponseFormatter


class DescriptionSensitiveClassifier:
    """Classifier test double that exposes the item description it received."""

    def __init__(self) -> None:
        """Initialize the captured descriptions list."""
        self.descriptions: list[str] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Classify from description terms and preserve contradictory-context failure.

        Args:
            item: Item provided by the conversation handler.

        Returns:
            Deterministic classification based on whether corrected facts replaced
            or merely appended to the original product description.

        Raises:
            None.
        """

        self.descriptions.append(item.description)
        text = item.description.casefold()
        has_blank_fact = any(term in text for term in ("blank", "unrecorded", "празни"))
        has_recorded_fact = any(
            term in text
            for term in (
                "pre-recorded",
                "prerecorded",
                "recorded with music",
                "имат музика",
                "записани",
            )
        )
        if has_recorded_fact and not has_blank_fact:
            return ClassificationResult(
                taric_code="8523809000",
                taric_code_formatted="8523.80.90.00",
                description="Other recorded media",
                confidence=ConfidenceLevel.HIGH,
                reasoning="The corrected product facts state the records contain music.",
            )
        return ClassificationResult(
            taric_code="8523801000",
            taric_code_formatted="8523.80.10.00",
            description="Unrecorded media",
            confidence=ConfidenceLevel.MEDIUM,
            reasoning="The product description still contains blank or unrecorded media facts.",
        )


def _run(coro):
    """Run an async coroutine for reproduction-style tests."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_handler(classifier: DescriptionSensitiveClassifier) -> ConversationHandler:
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


async def _classify_then_correct(
    initial_message: str,
    correction_message: str,
    language: str = "en",
) -> tuple[SessionState, DescriptionSensitiveClassifier]:
    """Run a two-turn classification correction sequence."""
    classifier = DescriptionSensitiveClassifier()
    handler = _make_handler(classifier)
    session = SessionState(
        session_id="chat-classification-correction",
        stage=SessionStage.CLASSIFICATION,
        language=language,
    )

    first = await handler.handle_classification(session, initial_message)
    assert first.classification is not None
    assert first.classification.taric_code == "8523801000"

    second = await handler.handle_classification(session, correction_message)
    assert second.classification is not None
    assert second.classification.taric_code == "8523809000"
    assert second.has_new_result is True
    return session, classifier


def test_english_classification_correction_replaces_conflicting_facts() -> None:
    """Corrected facts should drive a re-check instead of preserving old conflict."""
    session, classifier = _run(
        _classify_then_correct(
            "Blank vinyl records for music.",
            "I made a mistake, the vinyl records are pre-recorded with music.",
        )
    )

    corrected_description = classifier.descriptions[-1].casefold()
    assert "pre-recorded" in corrected_description
    assert "blank" not in corrected_description
    assert "unrecorded" not in corrected_description
    assert session.item is not None
    assert session.item.description == classifier.descriptions[-1]


def test_bulgarian_classification_correction_replaces_conflicting_facts() -> None:
    """Bulgarian correction wording should also trigger a clean re-check."""
    session, classifier = _run(
        _classify_then_correct(
            "Празни плочи за музика, винилени.",
            "Всъщност се обърках, плочите имат музика на тях.",  # noqa: RUF001
            language="bg",
        )
    )

    corrected_description = classifier.descriptions[-1].casefold()
    assert "имат музика" in corrected_description
    assert "празни" not in corrected_description
    assert session.classification is not None
    assert session.classification.taric_code == "8523809000"
