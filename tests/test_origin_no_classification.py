"""Tests for origin chat behavior before product classification exists."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import OriginSubStage, SessionStage, SessionState


def _run(coro):
    """Run an async coroutine in a fresh event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_origin_asks_for_product_or_taric_when_classification_missing() -> None:
    """Origin flow must not call the engine with the old 0000.00 placeholder."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = SessionState(session_id="missing-classification")
    session.stage = SessionStage.ORIGIN
    session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

    response = _run(handler.handle_turn(session, "import from Japan"))

    assert response.needs_input is True
    assert response.stage == SessionStage.ORIGIN
    assert "product" in (response.input_prompt or "").lower()
    assert "taric" in (response.input_prompt or "").lower()
    engine.determine_origin.assert_not_called()
