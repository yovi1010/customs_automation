"""Origin chat UX contract tests."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import OriginState
from customs_assistant.core.conversation import ConversationHandler, OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    NonPreferentialResult,
    OriginFlowResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)


def _run(coro):
    """Run an async coroutine in a fresh event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _session_with_classification() -> SessionState:
    """Return an origin-stage session with a usable TARIC classification."""
    session = SessionState(session_id="origin-product-surface")
    session.stage = SessionStage.ORIGIN
    session.classification = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable automatic data-processing machines",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test classification.",
    )
    return session


def test_origin_route_parser_stores_clean_partner_country() -> None:
    """Trade route parsing keeps country names clean for later prompts."""
    handler = OriginConversationHandler(MagicMock())

    assert handler._parse_target_market("import from Japan") == ("Japan", "import")
    assert handler._parse_target_market("importing goods from Germany") == (
        "Germany",
        "import",
    )
    assert handler._parse_target_market("export to Canada") == ("Canada", "export")
    assert handler._parse_target_market("внос от Япония") == ("Япония", "import")
    assert handler._parse_target_market("износ за Канада") == ("Канада", "export")


def test_origin_final_result_keeps_non_pref_and_transport_surface() -> None:
    """Final chat origin results carry Art. 60 and direct-transport evidence."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            accepted_proofs=["statement_on_origin"],
            explanation="Preferential origin can be claimed.",
            non_preferential_result=NonPreferentialResult(
                origin_country="JP",
                origin_country_name="Japan",
                is_substantial=True,
                explanation="Last substantial processing is in Japan.",
            ),
        )
    )
    handler = OriginConversationHandler(engine)
    session = _session_with_classification()
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Japan"
    session.conversation_context.proof_of_origin_available = True
    session.origin_substage = OriginSubStage.ASK_DIRECT_TRANSPORT

    response = _run(handler.handle_turn(session, "yes"))

    assert response.stage == SessionStage.VALUATION
    assert session.origin is not None
    assert session.origin.non_preferential_result is not None
    assert session.origin.non_preferential_result.origin_country_name == "Japan"
    assert session.origin.proof_of_origin is not None
    assert session.origin.evidence is not None
    assert session.origin.evidence.direct_transport is not None
    assert session.origin.evidence.direct_transport.status == "present"

    html = to_xml(OriginState({"origin": session.origin.model_dump()})).lower()

    assert "proof of origin" in html
    assert "direct transport confirmed" in html
    assert "non-preferential origin" in html
    assert "japan" in html


def test_origin_skip_transitions_without_attribute_error() -> None:
    """Explicit skip leaves Origin through the nested origin conversation helper."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    handler = ConversationHandler(
        MagicMock(),
        MagicMock(),
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    session = _session_with_classification()

    response = _run(handler.handle_origin(session, "skip"))

    assert response.stage == SessionStage.VALUATION
    assert session.stage == SessionStage.VALUATION
    engine.determine_origin.assert_not_called()


def test_origin_no_answer_stays_in_proof_flow() -> None:
    """A proof-question 'no' means no proof, not skip the whole Origin flow."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="consult_offered",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            next_field="consult_if_no_proof",
            accepted_proofs=["statement_on_origin"],
            explanation="Without proof, preference cannot be claimed yet.",
        )
    )
    handler = ConversationHandler(
        MagicMock(),
        MagicMock(),
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    session = _session_with_classification()
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Japan"
    session.origin_substage = OriginSubStage.ASK_PROOF

    response = _run(handler.handle_origin(session, "no"))

    assert response.stage == SessionStage.ORIGIN
    assert response.needs_input is True
    assert session.origin_substage == OriginSubStage.ASK_CONSULT
    assert session.conversation_context.proof_of_origin_available is False
    engine.determine_origin.assert_called_once()
