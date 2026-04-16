"""
Tests for ORIG-018: Language Parameter in Chat Adapter

Covers:
- Chat adapter populates request.language from session's detected language
- Session language is correctly passed through to OriginRequest
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.models import (
    SessionState,
    SessionStage,
    OriginSubStage,
    ConversationContext,
    ClassificationResult,
    ConfidenceLevel,
    OriginRequest,
)
from customs_assistant.core.conversation import OriginConversationHandler


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    """Run an async coroutine with a fresh event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_session(language: str = "en") -> SessionState:
    """Create a test session with the given language."""
    return SessionState(
        session_id="test-session-123",
        language=language,
        stage=SessionStage.ORIGIN,
        origin_substage=OriginSubStage.ASK_MANUFACTURING,
        conversation_context=ConversationContext(
            trade_direction="import",
            source_country="Japan",
            target_market="Japan",
            manufacturing_location="Assembled from imported components",
        ),
        classification=ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Test classification",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Test reasoning",
            explanation="Test explanation",
        ),
    )


def _make_origin_engine() -> MagicMock:
    """Create a mock OriginEngine."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    return engine


# ---------------------------------------------------------------------------
# Chat adapter language parameter tests
# ---------------------------------------------------------------------------


class TestChatAdapterLanguageParameter:
    """ORIG-018: Test that Chat adapter populates language from session."""

    def test_build_origin_request_populates_language_from_session_en(self):
        """Chat adapter: request.language is populated from session.language (en)."""
        engine = _make_origin_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session(language="en")

        request = handler._build_origin_request(session)

        assert isinstance(request, OriginRequest)
        assert request.language == "en"

    def test_build_origin_request_populates_language_from_session_bg(self):
        """Chat adapter: request.language is populated from session.language (bg)."""
        engine = _make_origin_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session(language="bg")

        request = handler._build_origin_request(session)

        assert isinstance(request, OriginRequest)
        assert request.language == "bg"

    def test_build_origin_request_with_other_language(self):
        """Chat adapter: request.language is populated from session.language (any)."""
        engine = _make_origin_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session(language="de")

        request = handler._build_origin_request(session)

        assert isinstance(request, OriginRequest)
        assert request.language == "de"

    @pytest.mark.asyncio
    async def test_handle_turn_passes_language_to_engine(self):
        """Chat adapter: handle_turn passes session language to engine."""
        engine = _make_origin_engine()

        # Mock determine_origin to return a result
        from customs_assistant.core.models import OriginFlowResult
        mock_result = OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="Test Agreement",
            explanation="Test explanation",
        )
        engine.determine_origin = AsyncMock(return_value=mock_result)

        handler = OriginConversationHandler(engine)
        session = _make_session(language="bg")

        # Set substage to DETERMINE to skip question building
        session.origin_substage = OriginSubStage.DETERMINE

        await handler.handle_turn(session, "Test message")

        # Check that determine_origin was called with language="bg"
        engine.determine_origin.assert_called_once()
        call_args = engine.determine_origin.call_args
        request_arg = call_args.args[0]
        assert isinstance(request_arg, OriginRequest)
        assert request_arg.language == "bg"
