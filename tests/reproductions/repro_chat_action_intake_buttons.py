"""Reproduce chat action intake and classification quick-reply regressions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import WelcomeCard
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.mock_llm_provider import MockLLMProvider
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
    OriginResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)


def _classification() -> ClassificationResult:
    """Return a minimal completed classification for action-chip tests.

    Args:
        None.

    Returns:
        Classification result with a declarable TARIC code.

    Raises:
        None.
    """

    return ClassificationResult(
        taric_code="9608200000",
        taric_code_formatted="9608.20.00.00",
        description="Felt-tipped and other porous-tipped pens and markers",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Heading 9608 covers felt-tipped markers.",
    )


class _NoopContextExtractor:
    """Context extractor test double."""

    def extract_context(self, session: SessionState, message: str) -> None:
        """Leave session context unchanged.

        Args:
            session: Active assistant session.
            message: User message.

        Returns:
            None.

        Raises:
            None.
        """


class _UnexpectedOriginService:
    """Origin service that fails if a fresh-start chip reaches determination."""

    async def determine_origin(self, request: object) -> object:
        """Fail when called by a TARIC-only fresh-start action.

        Args:
            request: Origin request that should not be built yet.

        Returns:
            Nothing; this path is not expected.

        Raises:
            AssertionError: Always, because the action should ask for country first.
        """

        raise AssertionError("Origin determination should not run for a fresh-start action.")


def _handler() -> ConversationHandler:
    """Build a conversation handler with deterministic test doubles.

    Args:
        None.

    Returns:
        Conversation handler wired to fail on premature origin determination.

    Raises:
        None.
    """

    return ConversationHandler(
        classifier=SimpleNamespace(llm=MockLLMProvider()),
        ecj_search=SimpleNamespace(),
        origin_engine=_UnexpectedOriginService(),
        valuation_orchestrator=SimpleNamespace(),
        context_extractor=_NoopContextExtractor(),
        response_formatter=SimpleNamespace(),
    )


def _session_with_stale_origin() -> SessionState:
    """Return a session that already has stale origin state.

    Args:
        None.

    Returns:
        Session with classification complete and Origin previously determined.

    Raises:
        None.
    """

    session = SessionState(session_id="chat-action-intake", stage=SessionStage.ORIGIN)
    session.classification = _classification()
    session.item = Item(
        description="Permanent markers",
        taric_code="9608200000",
    )
    session.origin = OriginResult(
        hs_code="960820",
        agreement="Previous agreement",
        status="likely_does_not_qualify",
        confidence=ConfidenceLevel.LOW,
        explanation="Previous stale result.",
    )
    session.origin_substage = OriginSubStage.DETERMINE
    session.conversation_context.source_country = "Czech preferential origin"
    return session


@pytest.mark.asyncio
async def test_check_origin_action_restarts_origin_intake_when_origin_state_is_stale() -> None:
    """Check Origin chip should ask for import/export country before determining."""

    session = _session_with_stale_origin()

    response = await _handler().handle_origin(session, "Check preferential origin")

    assert response.origin is None
    assert session.origin is None
    assert session.origin_substage == OriginSubStage.ASK_TARGET_MARKET
    prompt = response.input_prompt or response.message
    assert "importing from" in prompt.lower() or "trade direction" in prompt.lower()
    assert "No preferential agreement" not in prompt


@pytest.mark.asyncio
async def test_taric_carryover_restarts_origin_intake_when_origin_state_is_stale() -> None:
    """TARIC carryover should not reuse stale partner-country assumptions."""

    session = _session_with_stale_origin()

    response = await _handler().handle_origin(
        session,
        "Check preferential origin for TARIC code 9608.20.00.00",
    )

    assert response.origin is None
    assert session.origin is None
    assert session.origin_substage == OriginSubStage.ASK_TARGET_MARKET
    prompt = response.input_prompt or response.message
    assert "9608.20.00.00" in prompt
    assert "country" in prompt.lower() or "trade direction" in prompt.lower()
    assert "Czech preferential origin" not in prompt


def test_classification_actions_use_clear_self_contained_explanation_copy() -> None:
    """Classification quick replies must not submit dangling 'Why not' text."""

    session = SessionState(session_id="chat-action-labels", stage=SessionStage.CLASSIFICATION)
    session.classification = _classification()

    actions = _handler()._classification_suggested_actions(session)
    labels = {action.id: action.label for action in actions}
    messages = {action.id: action.message for action in actions}

    assert labels["explain_code_choice"] == "Why this code?"
    assert messages["explain_code_choice"] == "Why did you choose this code?"
    assert "compare_code" not in labels
    assert all(not action.message.strip().casefold().startswith("why not") for action in actions)


def test_bulgarian_classification_actions_use_localized_explanation_copy() -> None:
    """Bulgarian quick replies should carry localized self-contained copy."""

    session = SessionState(
        session_id="chat-action-labels-bg",
        stage=SessionStage.CLASSIFICATION,
        language="bg",
    )
    session.classification = _classification()

    actions = _handler()._classification_suggested_actions(session)
    labels = {action.id: action.label for action in actions}
    messages = {action.id: action.message for action in actions}

    assert labels["explain_code_choice"] == "Защо този код?"
    assert messages["explain_code_choice"] == "Защо избра този код?"
    assert "compare_code" not in labels
    assert all("защо не" not in action.message.casefold() for action in actions)


def test_classification_welcome_card_is_full_initially_and_compact_after_user_turn() -> None:
    """Classification welcome keeps examples initially, then compacts after a user turn."""

    try:
        set_lang("en")
        full_html = to_xml(WelcomeCard("classification"))
        compact_html = to_xml(WelcomeCard("classification", compact=True))
    finally:
        set_lang("en")

    assert "Let's classify your product." in full_html
    assert "I'll find the correct TARIC / CN code based on your description." in full_html
    assert "What are you looking to classify?" in full_html
    assert "Describe it in detail" in full_html
    assert "Wooden Pallets" in full_html
    assert "vibeSubmitSuggestion" in full_html

    assert "Let's classify your product." in compact_html
    assert "I'll find the correct TARIC / CN code based on your description." in compact_html
    assert "What are you looking to classify?" in compact_html
    assert "Describe it in detail" not in compact_html
    assert "Wooden Pallets" not in compact_html
    assert "vibeSubmitSuggestion" not in compact_html
