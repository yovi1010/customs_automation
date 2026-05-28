"""Reproduce grounded classification follow-up chat behavior."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    Alternative,
    ClassificationResult,
    ConfidenceLevel,
    Item,
    OriginResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)
from customs_assistant.core.response_formatter import ResponseFormatter


class _FakeProvider:
    """Small provider double returning a fixed chat completion."""

    def __init__(self, response: str) -> None:
        """Initialize the fake with one response.

        Args:
            response: Text returned by ``generate``.

        Returns:
            None.

        Raises:
            None.
        """

        self.response = response
        self.generate = AsyncMock(return_value=response)


def _run(coro):
    """Run an async coroutine for reproduction-style tests."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classification() -> ClassificationResult:
    """Return a minimal classification result with one rejected alternative."""

    return ClassificationResult(
        taric_code="8523801000",
        taric_code_formatted="8523.80.10.00",
        description="Unrecorded media",
        confidence=ConfidenceLevel.HIGH,
        reasoning="The item is blank media and has no recorded content.",
        alternatives=[
            Alternative(
                code="8523809000",
                description="Other recorded media",
                reason_rejected="The supplied facts say the media is blank.",
            )
        ],
    )


def _origin() -> OriginResult:
    """Return a minimal origin result."""

    return OriginResult(
        hs_code="852380",
        agreement="CETA",
        status="requires_more_info",
        confidence=ConfidenceLevel.MEDIUM,
        explanation="Origin is in progress.",
    )


def _handler(classifier: MagicMock | None = None) -> ConversationHandler:
    """Create a conversation handler with external services mocked."""

    if classifier is None:
        classifier = MagicMock()
        classifier.classify = AsyncMock(return_value=_classification())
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


@pytest.mark.asyncio
async def test_followup_question_does_not_reclassify_or_mutate_description() -> None:
    """A post-result explanation question should answer from evidence only."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(return_value=_classification())
    handler = _handler(classifier)
    session = SessionState(session_id="followup", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()

    fake_provider = _FakeProvider(
        "The current code 8523.80.10.00 fits because the evidence says the media is blank."
    )
    with patch("customs_assistant.core.conversation.get_llm_provider", return_value=fake_provider):
        response = await handler.handle_classification(session, "Why did you choose this code?")

    classifier.classify.assert_not_awaited()
    assert session.item.description == "Blank vinyl records."
    assert response.has_new_result is False
    assert response.classification == session.classification
    assert "8523.80.10.00" in response.message


@pytest.mark.asyncio
async def test_unsupported_claims_are_removed_from_followup_answer() -> None:
    """Follow-up validation should strip unsupported codes, rates, and citations."""

    handler = _handler()
    session = SessionState(session_id="guarded", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()

    fake_provider = _FakeProvider(
        "This is 8471.30.00.00 with 5% duty under Article 99."
    )
    with patch("customs_assistant.core.conversation.get_llm_provider", return_value=fake_provider):
        response = await handler.handle_classification(session, "What duty rate applies?")

    assert "8471.30.00.00" not in response.message
    assert "5%" not in response.message
    assert "Article 99" not in response.message
    assert "authoritative data" in response.message


@pytest.mark.asyncio
async def test_comparison_question_fetches_missing_referenced_code_context() -> None:
    """Unknown comparison codes should trigger a focused lookup before answering."""

    handler = _handler()
    handler._lookup_classification_code_evidence = AsyncMock(
        return_value=["Compared code 8471: Automatic data-processing machines."]
    )
    session = SessionState(session_id="compare", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()

    fake_provider = _FakeProvider(
        "Code 8471 covers automatic data-processing machines, while 8523.80.10.00 is for blank media."
    )
    with patch("customs_assistant.core.conversation.get_llm_provider", return_value=fake_provider):
        response = await handler.handle_classification(session, "Why not 8471?")

    handler._lookup_classification_code_evidence.assert_awaited_once()
    assert response.has_new_result is False
    assert "8471" in response.message


@pytest.mark.asyncio
async def test_new_product_information_after_result_still_reclassifies() -> None:
    """A concrete product-detail turn should remain a classification update."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(return_value=_classification())
    handler = _handler(classifier)
    session = SessionState(session_id="new-facts", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Laptop sleeve.")
    session.classification = _classification()

    response = await handler.handle_classification(session, "It is made of neoprene with a zipper.")

    classifier.classify.assert_awaited_once()
    assert "neoprene" in session.item.description
    assert response.has_new_result is True


@pytest.mark.asyncio
async def test_intent_llm_failure_defaults_to_non_mutating_question() -> None:
    """Ambiguous intent failures must not fall back to product-info mutation."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(return_value=_classification())
    handler = _handler(classifier)
    session = SessionState(session_id="intent-fail", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()

    fake_provider = _FakeProvider("{}")
    fake_provider.generate.side_effect = RuntimeError("provider unavailable")
    with patch("customs_assistant.core.conversation.get_llm_provider", return_value=fake_provider):
        response = await handler.handle_classification(session, "Can you walk me through it")

    classifier.classify.assert_not_awaited()
    assert session.item.description == "Blank vinyl records."
    assert response.has_new_result is False


@pytest.mark.asyncio
async def test_classification_revision_with_origin_state_requires_confirmation() -> None:
    """Downstream Origin state should not be cleared until the user confirms."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(return_value=_classification())
    handler = _handler(classifier)
    session = SessionState(session_id="confirm", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()
    session.origin = _origin()
    session.origin_substage = OriginSubStage.ASK_BOM

    response = await handler.handle_classification(
        session,
        "I made a mistake, the vinyl records are pre-recorded with music.",
    )

    classifier.classify.assert_not_awaited()
    assert response.has_new_result is False
    assert session.origin is not None
    assert session.origin_substage == OriginSubStage.ASK_BOM
    assert session.pending_classification_revision is not None
    assert any(action.id == "continue_revision" for action in response.suggested_actions)


@pytest.mark.asyncio
async def test_confirmed_classification_revision_clears_downstream_state() -> None:
    """Confirmed Classification corrections should clear stale downstream work."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(return_value=_classification())
    handler = _handler(classifier)
    session = SessionState(session_id="confirm-apply", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Blank vinyl records.")
    session.classification = _classification()
    session.origin = _origin()
    session.origin_substage = OriginSubStage.ASK_BOM

    await handler.handle_classification(
        session,
        "I made a mistake, the vinyl records are pre-recorded with music.",
    )
    response = await handler.handle_classification(session, "continue_revision")

    classifier.classify.assert_awaited_once()
    assert response.has_new_result is True
    assert session.origin is None
    assert session.origin_substage is None
    assert session.pending_classification_revision is None
