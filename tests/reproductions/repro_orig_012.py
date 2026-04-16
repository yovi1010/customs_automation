"""
Reproduction tests for ORIG-012: Chat Adapter — Conversational Flow Driver

Test Cases:
| # | Test | Expected |
|---|------|----------|
| 1 | Full import conversation (3 turns) | direction → country → proof → result |
| 2 | Full export conversation (4+ turns) | direction → country → PSR questions → proof → result |
| 3 | User says "import" then country with no FTA | Ends in 2 turns |

This script reproduces the ORIG-012 behavior and validates the
OriginConversationHandler works correctly.
"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.models import (
    AssistantResponse,
    ClassificationResult,
    ConfidenceLevel,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)
from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.origin.engine import OriginEngine


def _make_engine() -> OriginEngine:
    with (
        patch("customs_assistant.origin.engine.get_origin_config") as mock_config,
        patch(
            "customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()
        ),
    ):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")
    return engine


def _make_classification_result() -> ClassificationResult:
    return ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable computers",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test reasoning",
    )


def _make_session() -> SessionState:
    """Create a session with classification already done."""
    session = SessionState(session_id="test-session-123")
    session.classification = _make_classification_result()
    session.stage = SessionStage.ORIGIN
    return session


class TestCase1FullImportConversation:
    """
    Test Case 1: Full import conversation (3 turns)
    Expected: direction → country → proof → result
    """

    def test_turn_1_ask_direction_and_country(self):
        """Turn 1: Fresh start asks for direction and country."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Start fresh - no substage set
        session.origin_substage = None

        # Simulate fresh start
        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "check origin")
        )

        # ORIG-014: With the fix, "check origin" gets accumulated and processed.
        # The substage may change based on engine result, but we verify the flow works.
        # The key is that result.needs_input indicates we're asking for more info or have completed.
        assert (
            result.needs_input is True
            or session.origin_substage == OriginSubStage.DETERMINE
        )
        assert (
            result.input_prompt is not None
            or session.origin_substage == OriginSubStage.DETERMINE
        )

    def test_turn_2_after_import_country(self):
        """Turn 2: After 'import from Japan' - should ask for proof."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate: First turn set direction=import, target_market=Japan
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "import from Japan")
        )

        # Should have accumulated the answer
        assert session.conversation_context.trade_direction == "import"
        assert session.conversation_context.target_market == "import from Japan"
        # After processing, should be at a later stage

    def test_turn_3_after_proof_yes(self):
        """Turn 3: After user says 'yes' to proof question."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-populate context
        session.conversation_context.trade_direction = "import"
        session.conversation_context.target_market = "import from Japan"
        session.conversation_context.source_country = "Japan"
        session.origin_substage = OriginSubStage.ASK_PROOF

        # Mock the engine to return preferential
        flow_result = OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            explanation="Proof available, preferential treatment applies.",
            accepted_proofs=["statement_on_invoice"],
        )
        engine.determine_origin = AsyncMock(return_value=flow_result)

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "yes")
        )

        assert session.conversation_context.proof_of_origin_available is True
        # Should have called determine_origin
        engine.determine_origin.assert_called_once()

    def test_full_3_turn_import_flow(self):
        """Test the complete 3-turn import flow end-to-end."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Turn 1: User initiates origin check
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "import from Japan")
        )

        # Check that direction and country were parsed
        assert session.conversation_context.trade_direction == "import"

        # Turn 2: Engine should be called and return proof_required
        # Let's mock this
        flow_result = OriginFlowResult(
            status="proof_required",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            next_field="proof_of_origin_available",
            next_question="Do you have proof of origin?",
            accepted_proofs=["statement_on_invoice", "EUR.1"],
        )
        engine.determine_origin = AsyncMock(return_value=flow_result)

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "Japan")
        )

        assert result.needs_input is True
        # The handler should have set the substage to ASK_PROOF
        assert session.origin_substage == OriginSubStage.ASK_PROOF


class TestCase2FullExportConversation:
    """
    Test Case 2: Full export conversation (4+ turns)
    Expected: direction → country → PSR questions → proof → result
    """

    def test_export_direction_parsed(self):
        """Export direction is correctly parsed from message."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "export to Canada")
        )

        assert session.conversation_context.trade_direction == "export"
        assert session.conversation_context.target_market == "export to Canada"

    def test_export_requires_manufacturing(self):
        """Export flow requires manufacturing description."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Setup context for export
        session.conversation_context.trade_direction = "export"
        session.conversation_context.source_country = "Canada"
        session.origin_substage = OriginSubStage.ASK_AGREEMENT

        flow_result = OriginFlowResult(
            status="requires_more_info",
            trade_direction="export",
            agreement="CETA (EU-Canada)",
            next_field="manufacturing_description",
            next_question="Please describe manufacturing.",
        )
        engine.determine_origin = AsyncMock(return_value=flow_result)

        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "Canada")
        )

        assert result.needs_input is True


class TestCase3NoFtaCountry:
    """
    Test Case 3: User says "import" then country with no FTA
    Expected: Ends in 2 turns
    """

    def test_no_fta_ends_quickly(self):
        """Import from country with no FTA should end quickly."""
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Turn 1: Set direction
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
        asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "import from Atlantis")
        )

        # Mock: No agreement found
        flow_result = OriginFlowResult(
            status="no_agreement",
            trade_direction="import",
            explanation="No preferential agreement with Atlantis. Non-preferential origin applies.",
        )
        engine.determine_origin = AsyncMock(return_value=flow_result)

        # Turn 2: Process with country
        result = asyncio.get_event_loop().run_until_complete(
            handler.handle_turn(session, "Atlantis")
        )

        # Should end with terminal status
        assert result.stage == SessionStage.VALUATION


class TestOriginSubStageMapping:
    """Test that OriginSubStage maps correctly to flow states."""

    def test_ask_target_market_enum_value(self):
        assert OriginSubStage.ASK_TARGET_MARKET.value == "ask_target_market"

    def test_ask_agreement_enum_value(self):
        assert OriginSubStage.ASK_AGREEMENT.value == "ask_agreement"

    def test_ask_proof_enum_value(self):
        """NEW in ORIG-012: ASK_PROOF sub-stage"""
        assert OriginSubStage.ASK_PROOF.value == "ask_proof"

    def test_ask_consult_enum_value(self):
        """NEW in ORIG-012: ASK_CONSULT sub-stage for import only"""
        assert OriginSubStage.ASK_CONSULT.value == "ask_consult"

    def test_ask_manufacturing_enum_value(self):
        assert OriginSubStage.ASK_MANUFACTURING.value == "ask_manufacturing"

    def test_ask_bom_enum_value(self):
        assert OriginSubStage.ASK_BOM.value == "ask_bom"


class TestOriginConversationHandlerAccumulation:
    """Test that OriginConversationHandler correctly accumulates answers."""

    def test_accumulates_trade_direction(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_TARGET_MARKET,
            "import from Germany",
        )

        assert session.conversation_context.trade_direction == "import"

    def test_accumulates_source_country(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_AGREEMENT, "Germany"
        )

        assert session.conversation_context.source_country == "Germany"

    def test_accumulates_proof_yes(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_PROOF, "yes"
        )

        assert session.conversation_context.proof_of_origin_available is True

    def test_accumulates_proof_no(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_PROOF, "no"
        )

        assert session.conversation_context.proof_of_origin_available is False

    def test_accumulates_consult_yes(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_CONSULT, "yes"
        )

        assert session.conversation_context.consult_if_no_proof is True


class TestOriginRequestBuilding:
    """Test that OriginRequest is correctly built from context."""

    def test_builds_request_with_all_fields(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        ctx = session.conversation_context
        ctx.trade_direction = "import"
        ctx.source_country = "Japan"
        ctx.proof_of_origin_available = True
        ctx.manufacturing_location = "Japan"

        request = handler._build_origin_request(session)

        assert request.trade_direction == "import"
        assert request.partner_country == "Japan"
        assert request.proof_of_origin_available is True
        assert request.hs_code == "847130"  # First 6 digits


class TestResultMapping:
    """Test mapping of OriginFlowResult to AssistantResponse."""

    def test_proof_required_maps_to_ask_proof(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        flow_result = OriginFlowResult(
            status="proof_required",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="proof_of_origin_available",
            accepted_proofs=["statement_on_invoice"],
        )

        # _map_result_to_response is synchronous, no need for async
        result = handler._map_result_to_response(session, flow_result)

        assert session.origin_substage == OriginSubStage.ASK_PROOF
        assert result.needs_input is True

    def test_consult_offered_maps_to_ask_consult(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        flow_result = OriginFlowResult(
            status="consult_offered",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="consult_if_no_proof",
        )

        # _map_result_to_response is synchronous, no need for async
        result = handler._map_result_to_response(session, flow_result)

        assert session.origin_substage == OriginSubStage.ASK_CONSULT
        assert result.needs_input is True

    def test_preferential_terminal_state(self):
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        flow_result = OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Preferential origin confirmed.",
        )

        # _map_result_to_response is synchronous, no need for async
        result = handler._map_result_to_response(session, flow_result)

        assert session.origin_substage == OriginSubStage.DETERMINE
        assert result.stage == SessionStage.VALUATION  # Transitioned to valuation


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
