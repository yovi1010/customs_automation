"""
Reproduction test for ORIG-017: Add ASK_INPUT_HS_CODES Sub-stage to Chat Adapter

Test Cases:
| # | Test | Expected |
|---|------|----------|
| 1 | Engine returns next_field="input_hs_codes" | Chat asks for HS codes, not BOM |
| 2 | User responds "5208.11, 9606.21" | Parsed to ["5208.11", "9606.21"] in request |
| 3 | User responds "5208.11 and 9606.21" | Gracefully parsed (handle "and" separator) |

This script tests the new ASK_INPUT_HS_CODES substage implementation.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginSubStage,
    SessionStage,
    SessionState,
    OriginFlowResult,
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
    session = SessionState(session_id="test-session-orig-017")
    session.classification = _make_classification_result()
    session.stage = SessionStage.ORIGIN
    session.origin_substage = OriginSubStage.ASK_MANUFACTURING
    return session


class TestORIG017AskInputHsCodes:
    """
    ORIG-017: Test that ASK_INPUT_HS_CODES substage is properly handled.

    Before fix: When engine returned next_field="input_hs_codes", the chat adapter
    fell through to ASK_BOM, asking the wrong question.

    After fix: A new ASK_INPUT_HS_CODES substage exists, with proper parsing
    of comma-separated HS codes (including "and" separator handling).
    """

    def test_case_1_input_hs_codes_substage_sets_correct_prompt(self):
        """
        Test Case 1: Engine returns next_field="input_hs_codes".
        Expected: Chat asks for HS codes, not BOM.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate engine result that requires input HS codes
        flow_result = OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="input_hs_codes",
            next_question="What are the HS codes of non-originating inputs?",
            explanation="Need HS codes for CTH rule analysis",
        )

        # Call _handle_requires_more_info to get the response
        response = handler._handle_requires_more_info(session, flow_result)

        # Verify substage is set correctly
        assert session.origin_substage == OriginSubStage.ASK_INPUT_HS_CODES, (
            f"Expected origin_substage=ASK_INPUT_HS_CODES, got {session.origin_substage}"
        )

        # Verify the prompt asks for HS codes (not BOM)
        assert response.needs_input is True
        assert response.input_prompt is not None
        assert "HS" in response.input_prompt.upper() or "HS codes" in response.input_prompt, (
            f"Expected prompt to ask for HS codes, got: {response.input_prompt}"
        )
        assert "BOM" not in response.input_prompt.upper(), (
            f"Prompt should NOT ask for BOM, but got: {response.input_prompt}"
        )

        print("[PASS] Test Case 1 passed: Chat asks for HS codes, not BOM")

    def test_case_2_parse_comma_separated_hs_codes(self):
        """
        Test Case 2: User responds "5208.11, 9606.21".
        Expected: Parsed to ["5208.11", "9606.21"] in context.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Test the _parse_hs_codes method directly
        hs_codes = handler._parse_hs_codes("5208.11, 9606.21")

        assert hs_codes == ["5208.11", "9606.21"], (
            f"Expected ['5208.11', '9606.21'], got {hs_codes}"
        )

        # Also test via _accumulate_answer
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_INPUT_HS_CODES,
            "5208.11, 9606.21",
        )

        assert session.conversation_context.input_hs_codes == ["5208.11", "9606.21"], (
            f"Expected input_hs_codes=['5208.11', '9606.21'], got {session.conversation_context.input_hs_codes}"
        )

        # Verify it gets into the OriginRequest
        request = handler._build_origin_request(session)
        assert request.input_hs_codes == ["5208.11", "9606.21"], (
            f"Expected request.input_hs_codes=['5208.11', '9606.21'], got {request.input_hs_codes}"
        )

        print("[PASS] Test Case 2 passed: Comma-separated HS codes parsed correctly")

    def test_case_3_parse_hs_codes_with_and_separator(self):
        """
        Test Case 3: User responds "5208.11 and 9606.21".
        Expected: Gracefully parsed (handle "and" separator).
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Test the _parse_hs_codes method with "and" separator
        hs_codes = handler._parse_hs_codes("5208.11 and 9606.21")

        assert hs_codes == ["5208.11", "9606.21"], (
            f"Expected ['5208.11', '9606.21'], got {hs_codes}"
        )

        # Also test via _accumulate_answer
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_INPUT_HS_CODES,
            "5208.11 and 9606.21",
        )

        assert session.conversation_context.input_hs_codes == ["5208.11", "9606.21"], (
            f"Expected input_hs_codes=['5208.11', '9606.21'], got {session.conversation_context.input_hs_codes}"
        )

        print("[PASS] Test Case 3 passed: 'and' separator handled correctly")

    def test_additional_parse_variations(self):
        """
        Additional test: Various input formats for robustness.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)

        # Test with extra spaces
        assert handler._parse_hs_codes("  5208.11  ,  9606.21  ") == ["5208.11", "9606.21"]

        # Test with single code
        assert handler._parse_hs_codes("5208.11") == ["5208.11"]

        # Test with multiple "and" separators
        assert handler._parse_hs_codes("5208.11 and 9606.21 and 8471.30") == ["5208.11", "9606.21", "8471.30"]

        # Test with mixed separators
        assert handler._parse_hs_codes("5208.11, 9606.21 and 8471.30") == ["5208.11", "9606.21", "8471.30"]

        print("[PASS] Additional parse variations test passed")

    def test_enum_value_exists(self):
        """
        Test that ASK_INPUT_HS_CODES enum value exists.
        """
        assert hasattr(OriginSubStage, "ASK_INPUT_HS_CODES"), (
            "OriginSubStage should have ASK_INPUT_HS_CODES enum value"
        )
        assert OriginSubStage.ASK_INPUT_HS_CODES.value == "ask_input_hs_codes", (
            f"Expected value 'ask_input_hs_codes', got {OriginSubStage.ASK_INPUT_HS_CODES.value}"
        )
        print("[PASS] Enum value test passed")


if __name__ == "__main__":
    print("=" * 70)
    print("ORIG-017: Add ASK_INPUT_HS_CODES Sub-stage to Chat Adapter")
    print("=" * 70)

    test_class = TestORIG017AskInputHsCodes()

    try:
        test_class.test_enum_value_exists()
    except AssertionError as e:
        print(f"[FAIL] Enum test FAILED: {e}")

    try:
        test_class.test_case_1_input_hs_codes_substage_sets_correct_prompt()
    except AssertionError as e:
        print(f"[FAIL] Test Case 1 FAILED: {e}")

    try:
        test_class.test_case_2_parse_comma_separated_hs_codes()
    except AssertionError as e:
        print(f"[FAIL] Test Case 2 FAILED: {e}")

    try:
        test_class.test_case_3_parse_hs_codes_with_and_separator()
    except AssertionError as e:
        print(f"[FAIL] Test Case 3 FAILED: {e}")

    try:
        test_class.test_additional_parse_variations()
    except AssertionError as e:
        print(f"[FAIL] Additional variations test FAILED: {e}")

    print("=" * 70)
    print("All ORIG-017 tests completed!")
    print("=" * 70)
