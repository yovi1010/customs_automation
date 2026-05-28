"""Reproduce chat assistant session state leaking through process globals."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from customs_assistant.core.models import AssistantResponse, SessionStage
from customs_assistant.core.session import CustomsAssistant


@pytest.mark.asyncio
async def test_process_message_uses_supplied_http_session_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assistant state should be keyed by the FastHTML session id."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    assistant = CustomsAssistant()
    assistant.conversation_handler.handle_classification = AsyncMock(
        return_value=AssistantResponse(
            stage=SessionStage.CLASSIFICATION,
            message="ok",
        )
    )

    await assistant.process_message(
        session_id="browser-session-a",
        message="Laptop",
        active_tab="classification",
    )
    await assistant.process_message(
        session_id="browser-session-b",
        message="Shoes",
        active_tab="classification",
    )

    assert "browser-session-a" in assistant.sessions
    assert "browser-session-b" in assistant.sessions
    assert len(assistant.sessions) == 2


def test_chat_routes_do_not_use_process_global_chat_state() -> None:
    """Chat routes should not store active tab or assistant id on the app object."""

    source = Path("app/main.py").read_text(encoding="utf-8")

    assert "app.chat_session_id" not in source
    assert "app.active_tab" not in source
    assert 'getattr(app, "chat_session_id"' not in source
    assert 'getattr(app, "active_tab"' not in source
