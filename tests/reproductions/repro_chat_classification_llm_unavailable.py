"""Reproduce chat behavior when the classification LLM is unavailable."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import SessionStage, SessionState
from customs_assistant.core.response_formatter import ResponseFormatter


def _run(coro):
    """Run an async coroutine when this file is executed directly."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _handler(classifier: MagicMock) -> ConversationHandler:
    """Create a conversation handler with external services mocked."""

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
async def test_classification_llm_failure_returns_chat_message() -> None:
    """A provider outage should not bubble into the generic chat error UI."""

    classifier = MagicMock()
    classifier.classify = AsyncMock(
        side_effect=RuntimeError("Server disconnected without sending a response.")
    )
    handler = _handler(classifier)
    session = SessionState(session_id="llm-down", stage=SessionStage.CLASSIFICATION)

    response = await handler.handle_classification(session, "Wooden pallets")

    assert response.has_new_result is False
    assert response.needs_input is True
    assert "classification model" in response.message
    assert session.classification is None


if __name__ == "__main__":
    _run(test_classification_llm_failure_returns_chat_message())
    print("reproduction passed")
