"""
Test the conversational flow changes.
"""

from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.models import (
    ConversationContext,
    OriginSubStage,
    SessionStage,
    SessionState,
    ValuationSubStage,
)
from customs_assistant.core.session import CustomsAssistant


class TestConversationalModels:
    """Test the new models for conversational flow."""

    def test_session_stage_has_greeting(self):
        """Verify GREETING stage exists."""
        assert SessionStage.GREETING == "greeting"

    def test_origin_substages(self):
        """Verify origin sub-stages exist."""
        assert OriginSubStage.ASK_TARGET_MARKET == "ask_target_market"
        assert OriginSubStage.ASK_AGREEMENT == "ask_agreement"
        assert OriginSubStage.ASK_PROOF == "ask_proof"  # ORIG-012
        assert OriginSubStage.ASK_CONSULT == "ask_consult"  # ORIG-012
        assert OriginSubStage.ASK_MANUFACTURING == "ask_manufacturing"
        assert OriginSubStage.ASK_BOM == "ask_bom"
        assert OriginSubStage.DETERMINE == "determine"

    def test_valuation_substages(self):
        """Verify valuation sub-stages exist."""
        assert ValuationSubStage.ASK_VALUE == "ask_value"
        assert ValuationSubStage.ASK_INCOTERM == "ask_incoterm"
        assert ValuationSubStage.ASK_ADDITIONS == "ask_additions"
        assert ValuationSubStage.ASK_METHOD_D == "ask_method_d"
        assert ValuationSubStage.ASK_METHOD_E == "ask_method_e"
        assert ValuationSubStage.CALCULATE == "calculate"

    def test_conversation_context(self):
        """Test ConversationContext model."""
        ctx = ConversationContext()
        assert ctx.target_market is None
        assert ctx.source_country is None
        assert ctx.detected_countries == []
        assert ctx.method_d_data is None
        assert ctx.method_e_data is None
        assert ctx.method_d_e_reversal_requested is False

        ctx.target_market = "EU"
        ctx.detected_countries.append("vn")
        assert ctx.target_market == "EU"
        assert "vn" in ctx.detected_countries

    def test_session_state_has_new_fields(self):
        """Test SessionState includes new fields."""
        state = SessionState(session_id="test-123")
        assert state.stage == SessionStage.GREETING
        assert state.origin_substage is None
        assert state.valuation_substage is None
        assert isinstance(state.conversation_context, ConversationContext)


class TestContextExtraction:
    """Test context extraction from user messages."""

    def test_extract_countries(self):
        """Test country detection."""
        assistant = CustomsAssistant()
        session_id = assistant.create_session()
        session = assistant.get_session(session_id)

        # Test Vietnam detection
        assistant.context_extractor.extract_context(
            session, "importing from Vietnam to EU"
        )
        assert "vn" in session.conversation_context.detected_countries
        assert "eu" in session.conversation_context.detected_countries

    def test_extract_agreement(self):
        """Test trade agreement detection."""
        assistant = CustomsAssistant()
        session_id = assistant.create_session()
        session = assistant.get_session(session_id)

        assistant.context_extractor.extract_context(
            session, "checking under EVFTA rules"
        )
        assert session.conversation_context.detected_agreement == "EVFTA"

    def test_detect_agreement_from_countries(self):
        """Test agreement suggestion based on countries."""
        assistant = CustomsAssistant()

        # EU-Vietnam should suggest EVFTA
        agreement = assistant.context_extractor.detect_agreement("EU", "Vietnam")
        assert agreement == "EVFTA"

        # EU-UK should suggest TCA
        agreement = assistant.context_extractor.detect_agreement("EU", "UK")
        assert agreement == "EU-UK TCA"


class TestConversationalFlow:
    """Test the conversational flow logic."""

    @pytest.mark.asyncio
    async def test_greeting_transitions_to_classification(self):
        """Test that greeting stage transitions to classification."""
        assistant = CustomsAssistant()
        session_id = assistant.create_session()

        # Mock the classifier
        with patch.object(
            assistant.classifier, "classify", new_callable=AsyncMock
        ) as mock_classify:
            from customs_assistant.core.models import (
                ClassificationResult,
                ConfidenceLevel,
            )

            mock_classify.return_value = ClassificationResult(
                taric_code="8471300000",
                taric_code_formatted="8471.30.00.00",
                description="Test product",
                confidence=ConfidenceLevel.HIGH,
                reasoning="Test reasoning",
                needs_clarification=True,
                clarification_question="What is the weight?",
            )

            # Mock ECJ search
            with patch.object(
                assistant.ecj_search, "search", new_callable=AsyncMock
            ) as mock_ecj:
                mock_ecj.return_value = []

                response = await assistant.process_message(
                    session_id, "laptop computer for office use"
                )

        # Should be in classification stage (asking for clarification)
        session = assistant.get_session(session_id)
        assert session.stage == SessionStage.CLASSIFICATION


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
