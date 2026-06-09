"""Reproduce chat origin loop and stale tab panel regressions."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginFlowResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)

ROOT = Path(__file__).resolve().parents[2]
CHAT_ROUTES = ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py"
MAIN_APP = ROOT / "app" / "main.py"


def _run(coro):
    """Run an async coroutine for reproduction-style tests."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_session(substage: OriginSubStage) -> SessionState:
    """Create an origin session paused at a required-info substage."""
    session = SessionState(session_id="chat-origin-loop", stage=SessionStage.ORIGIN)
    session.classification = ClassificationResult(
        taric_code="8523800000",
        taric_code_formatted="8523.80.00.00",
        description="Solid-state non-volatile storage media",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test classification.",
    )
    session.origin_substage = substage
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Canada"
    session.conversation_context.proof_of_origin_available = False
    session.conversation_context.consult_if_no_proof = True
    return session


def test_origin_help_question_does_not_become_bom_evidence() -> None:
    """A meta-question at the BOM step should produce guidance, not fake BOM facts."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="CETA (EU-Canada)",
            next_field="bom_provided",
            next_question="Please provide additional information.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _make_session(OriginSubStage.ASK_BOM)

    response = _run(handler.handle_turn(session, "What information do you need more?"))

    assert response.needs_input is True
    assert response.stage == SessionStage.ORIGIN
    assert session.conversation_context.bill_of_materials is None
    assert "BOM" in (response.input_prompt or response.message)
    engine.determine_origin.assert_not_called()


def test_origin_no_more_info_exits_to_reviewable_mfn_position() -> None:
    """A no-more-info answer should stop the loop and mark preference unsupported."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = OriginConversationHandler(engine)
    session = _make_session(OriginSubStage.ASK_BOM)

    response = _run(
        handler.handle_turn(session, "I dont have more additional information")
    )

    assert response.stage == SessionStage.VALUATION
    assert response.origin is not None
    assert response.origin.status == "likely_does_not_qualify"
    assert response.origin.finality == "requires_review"
    assert response.origin.preference_eligible is False
    assert "non-preferential treatment" in response.message.lower()
    assert session.conversation_context.bill_of_materials is None
    engine.determine_origin.assert_not_called()


def test_origin_hs_parser_rejects_plain_language_as_input_codes() -> None:
    """Plain language must not be stored as an input HS code."""
    handler = OriginConversationHandler(MagicMock())

    assert handler._parse_hs_codes("What information do you need more?") == []
    assert handler._parse_hs_codes("5208.11 and 9606.21") == [
        "5208.11",
        "9606.21",
    ]


def test_tab_click_clears_stale_panel_and_guards_late_oob_swaps() -> None:
    """Switching tabs should not leave old Origin content visible under Valuation."""
    routes_source = CHAT_ROUTES.read_text(encoding="utf-8")
    main_source = MAIN_APP.read_text(encoding="utf-8")

    assert "function vibePreparePanelForTab(tabKey)" in routes_source
    assert "vibePreparePanelForTab(tabKey);" in routes_source
    assert "htmx:oobBeforeSwap" in routes_source
    assert "data_panel_tab=active_tab" in main_source
    assert "data_force_panel=\"true\"" in main_source
