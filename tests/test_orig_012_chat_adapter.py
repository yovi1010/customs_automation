"""
Tests for ORIG-012: Chat Adapter — Multi-Turn Conversation Integration Tests

Covers the six test groups from the ticket:
1. TestFullImportConversation — 2-turn import with EUR.1 proof
2. TestFullImportConversationNoProofConsult — 3-turn import, no proof → consult
3. TestFullExportConversation — 3-turn export with PSR flow
4. TestImportNoFTAEarlyTermination — 1-turn early exit when no FTA
5. TestSubstageTransitions — origin_substage transitions through full sequence
6. TestAccumulationPersistence — context (country, direction, proof) survives turns
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginFlowResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)
from customs_assistant.core.conversation import OriginConversationHandler


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    """Run an async coroutine in a fresh event loop (avoids deprecation warnings)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_engine() -> MagicMock:
    """Create a mock OriginEngine with an async determine_origin method."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    return engine


def _flow(status: str, **kwargs) -> OriginFlowResult:
    """Convenience factory for OriginFlowResult."""
    defaults = {"trade_direction": "import", "explanation": "Test explanation."}
    defaults.update(kwargs)
    return OriginFlowResult(status=status, **defaults)


def _make_session() -> SessionState:
    """Create a session with classification done, stage=ORIGIN, substage=ASK_TARGET_MARKET."""
    session = SessionState(session_id="test-session-orig-012")
    session.classification = ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Portable computers",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test reasoning",
    )
    session.stage = SessionStage.ORIGIN
    session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
    return session


# ---------------------------------------------------------------------------
# TestFullImportConversation — ticket test #1
# ---------------------------------------------------------------------------


class TestFullImportConversation:
    """
    Ticket test #1: Full import conversation
    Turn 1: "import from Norway" → engine returns proof_required, response lists EUR.1
    Turn 2: "yes" (has proof) → engine returns preferential, conversation ends
    Verify: 2 turns total, final status preferential
    """

    def test_turn_1_proof_required_response_lists_eur1(self):
        """Turn 1: 'import from Norway' → proof_required → response prompt contains EUR.1."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "proof_required",
                trade_direction="import",
                agreement="EEA (Norway)",
                accepted_proofs=["EUR.1", "statement_on_origin"],
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        response = _run(handler.handle_turn(session, "import from Norway"))

        assert response.needs_input is True
        assert response.stage == SessionStage.ORIGIN
        assert session.origin_substage == OriginSubStage.ASK_PROOF
        assert "EUR.1" in (response.input_prompt or "")
        engine.determine_origin.assert_called_once()

    def test_turn_2_yes_proof_confirms_preferential(self):
        """Turn 2: 'yes' → engine returns preferential → conversation ends at VALUATION."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "preferential",
                trade_direction="import",
                agreement="EEA (Norway)",
                explanation="EUR.1 accepted.",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-set state as if turn 1 already ran
        session.conversation_context.trade_direction = "import"
        session.conversation_context.source_country = "Norway"
        session.origin_substage = OriginSubStage.ASK_PROOF

        response = _run(handler.handle_turn(session, "yes"))

        assert session.conversation_context.proof_of_origin_available is True
        assert response.stage == SessionStage.VALUATION
        assert session.origin_substage == OriginSubStage.DETERMINE

    def test_full_2_turn_import_flow(self):
        """Full 2-turn flow: proof_required → preferential → exactly 2 engine calls."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow(
                    "proof_required",
                    trade_direction="import",
                    agreement="EEA (Norway)",
                    accepted_proofs=["EUR.1"],
                ),
                _flow(
                    "preferential",
                    trade_direction="import",
                    agreement="EEA (Norway)",
                    explanation="EUR.1 accepted.",
                ),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Turn 1
        response1 = _run(handler.handle_turn(session, "import from Norway"))
        assert response1.needs_input is True
        assert session.origin_substage == OriginSubStage.ASK_PROOF

        # Turn 2
        response2 = _run(handler.handle_turn(session, "yes"))
        assert response2.stage == SessionStage.VALUATION
        assert session.origin_substage == OriginSubStage.DETERMINE
        assert engine.determine_origin.call_count == 2

    def test_final_origin_status_is_preferential(self):
        """After 2-turn flow, session.origin.qualifies_preferential is True."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("preferential", trade_direction="import", explanation="Confirmed."),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "yes"))

        assert session.origin is not None
        assert session.origin.qualifies_preferential is True


# ---------------------------------------------------------------------------
# TestFullImportConversationNoProofConsult — extended import
# ---------------------------------------------------------------------------


class TestFullImportConversationNoProofConsult:
    """
    Extended import: 3-turn no-proof-consult flow
    Turn 1: "import from Norway" → proof_required
    Turn 2: "no" → consult_offered
    Turn 3: "yes" (accept consult) → final result
    Verify: 3 turns, engine called 3 times
    """

    def test_turn_1_proof_required_substage(self):
        """Turn 1 returns proof_required, substage set to ASK_PROOF."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"])
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        response = _run(handler.handle_turn(session, "import from Norway"))

        assert session.origin_substage == OriginSubStage.ASK_PROOF
        assert response.needs_input is True

    def test_turn_2_no_proof_triggers_consult_offer(self):
        """Turn 2: 'no' → engine offers consult → substage=ASK_CONSULT."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("consult_offered", trade_direction="import")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-set state from turn 1
        session.conversation_context.trade_direction = "import"
        session.conversation_context.source_country = "Norway"
        session.origin_substage = OriginSubStage.ASK_PROOF

        response = _run(handler.handle_turn(session, "no"))

        assert session.conversation_context.proof_of_origin_available is False
        assert session.origin_substage == OriginSubStage.ASK_CONSULT
        assert response.needs_input is True

    def test_turn_3_accept_consult_terminates_conversation(self):
        """Turn 3: 'yes' (accept consult) → engine produces final result → VALUATION."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "non_preferential",
                trade_direction="import",
                explanation="Standard MFN rates apply.",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-set state from turns 1-2
        session.conversation_context.trade_direction = "import"
        session.conversation_context.source_country = "Norway"
        session.conversation_context.proof_of_origin_available = False
        session.origin_substage = OriginSubStage.ASK_CONSULT

        response = _run(handler.handle_turn(session, "yes"))

        assert session.conversation_context.consult_if_no_proof is True
        assert response.stage == SessionStage.VALUATION

    def test_full_3_turn_no_proof_consult_flow(self):
        """Full 3-turn flow: proof_required → consult_offered → non_preferential."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("consult_offered", trade_direction="import"),
                _flow("non_preferential", trade_direction="import", explanation="No alternative found."),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Turn 1
        r1 = _run(handler.handle_turn(session, "import from Norway"))
        assert session.origin_substage == OriginSubStage.ASK_PROOF

        # Turn 2
        r2 = _run(handler.handle_turn(session, "no"))
        assert session.origin_substage == OriginSubStage.ASK_CONSULT

        # Turn 3
        r3 = _run(handler.handle_turn(session, "yes"))
        assert r3.stage == SessionStage.VALUATION
        assert engine.determine_origin.call_count == 3

    def test_psr_analysis_called_exactly_3_times(self):
        """PSR analysis (engine.determine_origin) must be called exactly 3 times."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("consult_offered", trade_direction="import"),
                _flow("non_preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "no"))
        _run(handler.handle_turn(session, "yes"))

        assert engine.determine_origin.call_count == 3


# ---------------------------------------------------------------------------
# TestFullExportConversation — ticket test #2
# ---------------------------------------------------------------------------


class TestFullExportConversation:
    """
    Ticket test #2: Full export conversation
    Turn 1: "export to Canada" → engine asks for manufacturing info (requires_more_info)
    Turn 2: User provides description → engine returns requires_more_info (proof) → ASK_PROOF
    Turn 3: "yes" → engine returns conditions_met_need_proof → VALUATION
    Verify: correct substage transitions, PSR ran (3 engine calls)
    """

    def test_turn_1_export_asks_manufacturing(self):
        """Turn 1: 'export to Canada' → engine returns requires_more_info → ASK_MANUFACTURING."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "requires_more_info",
                trade_direction="export",
                next_field="manufacturing_description",
                next_question="Please describe the manufacturing process.",
                agreement="CETA (EU-Canada)",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        response = _run(handler.handle_turn(session, "export to Canada"))

        assert session.conversation_context.trade_direction == "export"
        assert session.origin_substage == OriginSubStage.ASK_MANUFACTURING
        assert response.needs_input is True
        engine.determine_origin.assert_called_once()

    def test_turn_2_manufacturing_description_accumulated(self):
        """Turn 2: manufacturing provided → stored in context → engine runs PSR."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "requires_more_info",
                trade_direction="export",
                next_field="proof_of_origin_available",
                agreement="CETA (EU-Canada)",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-set state from turn 1
        session.conversation_context.trade_direction = "export"
        session.conversation_context.source_country = "Canada"
        session.origin_substage = OriginSubStage.ASK_MANUFACTURING

        response = _run(handler.handle_turn(session, "assembled from EU-origin components"))

        assert session.conversation_context.manufacturing_location == "assembled from EU-origin components"
        assert session.origin_substage == OriginSubStage.ASK_PROOF
        assert response.needs_input is True

    def test_turn_3_conditions_met_need_proof_transitions_to_valuation(self):
        """Turn 3: 'yes' to proof → engine returns conditions_met_need_proof → stage=VALUATION."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "conditions_met_need_proof",
                trade_direction="export",
                agreement="CETA (EU-Canada)",
                explanation="PSR met. EUR.1 certificate required.",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Pre-set state from turns 1-2
        session.conversation_context.trade_direction = "export"
        session.conversation_context.source_country = "Canada"
        session.conversation_context.manufacturing_location = "assembled from EU components"
        session.origin_substage = OriginSubStage.ASK_PROOF

        response = _run(handler.handle_turn(session, "yes"))

        assert session.conversation_context.proof_of_origin_available is True
        assert response.stage == SessionStage.VALUATION
        assert session.origin_substage == OriginSubStage.DETERMINE

    def test_full_export_substage_transitions(self):
        """Full export flow: substage sequence ASK_TARGET_MARKET → ASK_MANUFACTURING → ASK_PROOF → DETERMINE."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow(
                    "requires_more_info",
                    trade_direction="export",
                    next_field="manufacturing_description",
                ),
                _flow(
                    "requires_more_info",
                    trade_direction="export",
                    next_field="proof_of_origin_available",
                ),
                _flow(
                    "conditions_met_need_proof",
                    trade_direction="export",
                    explanation="PSR confirmed.",
                ),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Turn 1: direction + country
        _run(handler.handle_turn(session, "export to Canada"))
        assert session.origin_substage == OriginSubStage.ASK_MANUFACTURING

        # Turn 2: manufacturing description
        _run(handler.handle_turn(session, "assembled from EU-origin components"))
        assert session.origin_substage == OriginSubStage.ASK_PROOF

        # Turn 3: proof answer → terminal
        response = _run(handler.handle_turn(session, "yes"))
        assert response.stage == SessionStage.VALUATION
        assert session.origin_substage == OriginSubStage.DETERMINE
        assert engine.determine_origin.call_count == 3

    def test_export_direction_parsed_from_message(self):
        """'export to Canada' correctly sets trade_direction='export'."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "requires_more_info",
                trade_direction="export",
                next_field="manufacturing_description",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "export to Canada"))

        assert session.conversation_context.trade_direction == "export"


# ---------------------------------------------------------------------------
# TestImportNoFTAEarlyTermination — ticket test #3
# ---------------------------------------------------------------------------


class TestImportNoFTAEarlyTermination:
    """
    Ticket test #3: Import from country with no FTA
    Turn 1: "import from [country with no FTA]" → no_agreement
    Verify: conversation ends in 1 turn (exactly 1 engine call, stage=VALUATION)
    """

    def test_no_fta_ends_in_1_turn(self):
        """Import from country with no FTA → exactly 1 engine call → VALUATION."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "no_agreement",
                trade_direction="import",
                explanation="No preferential agreement with Atlantis.",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        response = _run(handler.handle_turn(session, "import from Atlantis"))

        assert response.stage == SessionStage.VALUATION
        assert engine.determine_origin.call_count == 1

    def test_no_fta_transitions_session_stage_to_valuation(self):
        """no_agreement transitions session.stage to VALUATION."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("no_agreement", trade_direction="import", explanation="No agreement found.")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Atlantis"))

        assert session.stage == SessionStage.VALUATION

    def test_no_fta_sets_origin_substage_determine(self):
        """no_agreement sets origin_substage=DETERMINE (conversation concluded)."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("no_agreement", trade_direction="import", explanation="No agreement.")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Atlantis"))

        assert session.origin_substage == OriginSubStage.DETERMINE

    def test_no_fta_origin_result_stored_as_does_not_qualify(self):
        """no_agreement stores an OriginResult with qualifies_preferential=False."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "no_agreement",
                trade_direction="import",
                explanation="No preferential agreement available.",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Atlantis"))

        assert session.origin is not None
        assert session.origin.qualifies_preferential is False


# ---------------------------------------------------------------------------
# TestSubstageTransitions
# ---------------------------------------------------------------------------


class TestSubstageTransitions:
    """
    Verify session.origin_substage transitions correctly through each status mapping.
    """

    def test_proof_required_maps_to_ask_proof(self):
        """proof_required engine result sets substage to ASK_PROOF."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"])
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))

        assert session.origin_substage == OriginSubStage.ASK_PROOF

    def test_consult_offered_maps_to_ask_consult(self):
        """consult_offered engine result sets substage to ASK_CONSULT."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("consult_offered", trade_direction="import")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.conversation_context.trade_direction = "import"
        session.conversation_context.source_country = "Norway"
        session.origin_substage = OriginSubStage.ASK_PROOF

        _run(handler.handle_turn(session, "no"))

        assert session.origin_substage == OriginSubStage.ASK_CONSULT

    def test_requires_more_info_manufacturing_maps_to_ask_manufacturing(self):
        """requires_more_info(manufacturing_description) sets substage to ASK_MANUFACTURING."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "requires_more_info",
                trade_direction="export",
                next_field="manufacturing_description",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "export to Canada"))

        assert session.origin_substage == OriginSubStage.ASK_MANUFACTURING

    def test_requires_more_info_bom_maps_to_ask_bom(self):
        """requires_more_info(bom_provided) sets substage to ASK_BOM."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow(
                "requires_more_info",
                trade_direction="export",
                next_field="bom_provided",
            )
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.conversation_context.trade_direction = "export"
        session.conversation_context.source_country = "Canada"
        session.conversation_context.manufacturing_location = "assembled"
        session.origin_substage = OriginSubStage.ASK_MANUFACTURING

        _run(handler.handle_turn(session, "assembled from imported components"))

        assert session.origin_substage == OriginSubStage.ASK_BOM

    def test_preferential_maps_to_determine(self):
        """preferential terminal status sets substage to DETERMINE."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("preferential", trade_direction="import")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.conversation_context.trade_direction = "import"
        session.conversation_context.source_country = "Norway"
        session.origin_substage = OriginSubStage.ASK_PROOF

        _run(handler.handle_turn(session, "yes"))

        assert session.origin_substage == OriginSubStage.DETERMINE

    def test_no_agreement_maps_to_determine(self):
        """no_agreement terminal status sets substage to DETERMINE."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("no_agreement", trade_direction="import")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Atlantis"))

        assert session.origin_substage == OriginSubStage.DETERMINE

    def test_conditions_met_need_proof_maps_to_determine(self):
        """conditions_met_need_proof terminal status sets substage to DETERMINE."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow("conditions_met_need_proof", trade_direction="export")
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        session.conversation_context.trade_direction = "export"
        session.conversation_context.source_country = "Canada"
        session.origin_substage = OriginSubStage.ASK_PROOF

        _run(handler.handle_turn(session, "yes"))

        assert session.origin_substage == OriginSubStage.DETERMINE


# ---------------------------------------------------------------------------
# TestAccumulationPersistence
# ---------------------------------------------------------------------------


class TestAccumulationPersistence:
    """
    Verify accumulated context (country, direction, proof, manufacturing)
    persists in session.conversation_context across turns.
    """

    def test_trade_direction_persists_after_turn_1(self):
        """trade_direction set in turn 1 is still present after turn 2."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        assert session.conversation_context.trade_direction == "import"

        _run(handler.handle_turn(session, "yes"))
        assert session.conversation_context.trade_direction == "import"

    def test_source_country_passed_to_engine_in_turn_2(self):
        """partner_country set in turn 1 is included in the turn 2 engine request."""
        engine = _make_engine()
        captured_requests = []

        async def capture(req):
            captured_requests.append(req.model_copy(deep=True))
            responses = [
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("preferential", trade_direction="import"),
            ]
            return responses[len(captured_requests) - 1]

        engine.determine_origin = capture
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "yes"))

        assert len(captured_requests) == 2
        # Both requests carry partner_country from the accumulated context
        assert captured_requests[0].partner_country is not None
        assert captured_requests[1].partner_country == captured_requests[0].partner_country

    def test_proof_availability_persists_in_session(self):
        """proof_of_origin_available=True set in turn 2 persists in session.conversation_context."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "yes"))

        assert session.conversation_context.proof_of_origin_available is True

    def test_no_proof_persists_in_session(self):
        """proof_of_origin_available=False set in turn 2 persists in session.conversation_context."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("consult_offered", trade_direction="import"),
                _flow("non_preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "no"))

        assert session.conversation_context.proof_of_origin_available is False

    def test_consult_preference_persists_in_session(self):
        """consult_if_no_proof=True set in turn 3 persists in session.conversation_context."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("consult_offered", trade_direction="import"),
                _flow("non_preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))
        _run(handler.handle_turn(session, "no"))
        _run(handler.handle_turn(session, "yes"))

        assert session.conversation_context.consult_if_no_proof is True

    def test_manufacturing_description_persists_to_turn_3_request(self):
        """manufacturing_location from turn 2 is included in the turn 3 engine request."""
        engine = _make_engine()
        captured_requests = []

        async def capture(req):
            captured_requests.append(req.model_copy(deep=True))
            responses = [
                _flow("requires_more_info", trade_direction="export", next_field="manufacturing_description"),
                _flow("requires_more_info", trade_direction="export", next_field="proof_of_origin_available"),
                _flow("conditions_met_need_proof", trade_direction="export"),
            ]
            return responses[len(captured_requests) - 1]

        engine.determine_origin = capture
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "export to Canada"))
        _run(handler.handle_turn(session, "assembled from EU components"))
        _run(handler.handle_turn(session, "yes"))

        # manufacturing_description from turn 2 must be present in turn 3 request
        assert captured_requests[2].manufacturing_description == "assembled from EU components"

    def test_context_not_reset_between_turns(self):
        """Session context fields are additive: later turns build on earlier ones."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow("proof_required", trade_direction="import", accepted_proofs=["EUR.1"]),
                _flow("preferential", trade_direction="import"),
            ]
        )
        handler = OriginConversationHandler(engine)
        session = _make_session()

        _run(handler.handle_turn(session, "import from Norway"))

        # After turn 1: direction and country must be set
        assert session.conversation_context.trade_direction == "import"
        assert session.conversation_context.source_country is not None

        _run(handler.handle_turn(session, "yes"))

        # After turn 2: proof added, direction/country still intact
        assert session.conversation_context.trade_direction == "import"
        assert session.conversation_context.proof_of_origin_available is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
