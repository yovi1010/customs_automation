"""Reproduce classification follow-up answers with post-decision citations."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.config import (
    CustomsConfig,
    LLMProvider,
    ModelConfig,
    reset_config,
    set_config,
)
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
    PostClassificationCitation,
    SessionStage,
    SessionState,
)
from customs_assistant.core.response_formatter import ResponseFormatter


class _FakeProvider:
    """Provider double returning one fixed answer."""

    def __init__(self, response: str) -> None:
        """Initialize the fake provider.

        Args:
            response: Text returned by ``generate``.

        Returns:
            None.

        Raises:
            None.
        """

        self.generate = AsyncMock(return_value=response)


def _run(coro):
    """Run an async coroutine when this file is executed directly."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _handler() -> ConversationHandler:
    """Create a conversation handler with external services mocked."""

    classifier = MagicMock()
    classifier.classify = AsyncMock()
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


def _classification_with_citation() -> ClassificationResult:
    """Return a classification result carrying post-decision citations."""

    return ClassificationResult(
        taric_code="7214200010",
        taric_code_formatted="7214.20.00.10",
        description="Concrete reinforcing bars",
        confidence=ConfidenceLevel.LOW,
        reasoning="The product is steel rebar with an indented surface.",
        post_classification_citations=[
            PostClassificationCitation(
                source_type="bti",
                reference="DEBTI123",
                candidate_code="7214200010",
                title="BTI decision DEBTI123",
                summary="Similar steel reinforcing bars were classified under this code.",
            )
        ],
    )


@pytest.mark.asyncio
async def test_followup_handles_post_classification_citation_fields() -> None:
    """A follow-up should not crash when citations use current model fields."""

    handler = _handler()
    session = SessionState(session_id="citation-followup", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Steel reinforcing bars.")
    session.classification = _classification_with_citation()

    fake_provider = _FakeProvider(
        "The cited BTI supports 7214.20.00.10 for similar reinforcing bars."
    )
    with patch("customs_assistant.core.conversation.get_llm_provider", return_value=fake_provider):
        response = await handler.handle_classification(session, "Why this code?")

    assert response.has_new_result is False
    assert response.classification == session.classification
    assert "7214.20.00.10" in response.message


@pytest.mark.asyncio
async def test_followup_uses_classification_model_config() -> None:
    """Classification follow-ups should use the classification LLM settings."""

    set_config(
        CustomsConfig(
            classification=ModelConfig(
                provider=LLMProvider.NVIDIA,
                model="google/gemma-4-31b-it",
            )
        )
    )
    try:
        handler = _handler()
        session = SessionState(session_id="config-followup", stage=SessionStage.CLASSIFICATION)
        session.item = Item(description="Steel reinforcing bars.")
        session.classification = _classification_with_citation()
        fake_provider = _FakeProvider(
            "The cited BTI supports 7214.20.00.10 for similar reinforcing bars."
        )

        with patch(
            "customs_assistant.core.conversation.get_llm_provider",
            return_value=fake_provider,
        ) as provider_factory:
            await handler.handle_classification(session, "Why this code?")

        used_config = provider_factory.call_args.kwargs["config"]
        assert used_config.provider == LLMProvider.NVIDIA
        assert used_config.model == "google/gemma-4-31b-it"
    finally:
        reset_config()


if __name__ == "__main__":
    _run(test_followup_handles_post_classification_citation_fields())
    _run(test_followup_uses_classification_model_config())
    print("reproduction passed")
