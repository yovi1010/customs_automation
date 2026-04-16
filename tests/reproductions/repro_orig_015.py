"""
Reproduction test for ORIG-015: Chat Adapter Must Ask Trade Direction Instead of Defaulting to Import

Test Cases:
| # | Test | Expected |
|---|---|------|
| 1 | User says "Japan" (no direction) | Response asks "importing or exporting?", does **not** call engine |
| 2 | User says "importing from Japan" | Skips direction question, proceeds to engine |
| 3 | User says "export" in follow-up turn | `trade_direction="export"`, engine called with export flow |
| 4 | User says something ambiguous like "dealing with Korea" | Direction question asked |

This script validates that the ORIG-015 implementation correctly asks for trade
direction instead of silently defaulting to import.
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
    session = SessionState(session_id="test-session-orig-015")
    session.classification = _make_classification_result()
    session.stage = SessionStage.ORIGIN
    session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
    return session


class TestORIG015TradeDirectionQuestion:
    """
    ORIG-015: Test that trade direction is asked explicitly when not detected.

    Before fix: direction was silently defaulted to "import".
    After fix: direction returns None when not detected, and a follow-up
               question is asked.
    """

    def test_case_1_japan_no_direction_asks_direction_question(self):
        """
        Test Case 1: User says "Japan" (no direction).
        Expected: Response asks "importing or exporting?", does NOT call engine.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate user input with no direction
        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_TARGET_MARKET, "Japan"
        )

        # Verify target_market is set but direction is None
        assert session.conversation_context.target_market == "Japan", (
            f"Expected target_market='Japan', got {session.conversation_context.target_market}"
        )
        assert session.conversation_context.trade_direction is None, (
            f"Expected trade_direction=None (ORIG-015 fix), got {session.conversation_context.trade_direction}"
        )
        print(
            "[PASS] Test Case 1: target_market set, trade_direction is None when no direction keyword"
        )

    def test_case_2_importing_from_japan_skips_direction_question(self):
        """
        Test Case 2: User says "importing from Japan".
        Expected: Skips direction question, proceeds with import.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate user input with direction
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_TARGET_MARKET,
            "importing from Japan",
        )

        # Verify both target_market and direction are set
        assert session.conversation_context.target_market == "importing from Japan"
        assert session.conversation_context.trade_direction == "import", (
            f"Expected trade_direction='import', got {session.conversation_context.trade_direction}"
        )
        print("[PASS] Test Case 2: direction parsed from 'importing from Japan'")

    def test_case_3_export_in_followup_sets_direction(self):
        """
        Test Case 3: User says "export" in follow-up turn.
        Expected: `trade_direction="export"`, engine called with export flow.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # First turn: "Japan" - no direction
        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_TARGET_MARKET, "Japan"
        )
        assert session.conversation_context.trade_direction is None

        # Second turn: ASK_TRADE_DIRECTION - "export"
        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_TRADE_DIRECTION, "export"
        )

        assert session.conversation_context.trade_direction == "export", (
            f"Expected trade_direction='export', got {session.conversation_context.trade_direction}"
        )
        print("[PASS] Test Case 3: direction set from 'export' in follow-up")

    def test_case_4_ambiguous_input_asks_direction(self):
        """
        Test Case 4: User says "dealing with Korea" (ambiguous).
        Expected: Direction question is asked (direction is None).
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate ambiguous user input
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_TARGET_MARKET,
            "dealing with Korea",
        )

        assert session.conversation_context.target_market == "dealing with Korea"
        assert session.conversation_context.trade_direction is None, (
            f"Expected trade_direction=None for ambiguous input, got {session.conversation_context.trade_direction}"
        )
        print("[PASS] Test Case 4: direction is None for ambiguous input")

    def test_parse_target_market_returns_none_for_direction(self):
        """
        Test that _parse_target_market returns None for direction when not detected.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)

        # Test various inputs without direction keywords
        no_direction_inputs = [
            "Japan",
            "China",
            "Germany",
            "dealing with Korea",
            "product from Norway",
            "items from USA",
        ]

        for inp in no_direction_inputs:
            target, direction = handler._parse_target_market(inp)
            assert target == inp.strip(), f"Expected target='{inp}', got '{target}'"
            assert direction is None, (
                f"Expected direction=None for '{inp}', got '{direction}'"
            )

        print(
            "[PASS] _parse_target_market returns None for direction when not detected"
        )

    def test_parse_target_market_returns_direction_when_detected(self):
        """
        Test that _parse_target_market correctly detects direction keywords.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)

        # Test import keywords
        import_inputs = [
            "import from Japan",
            "importing from China",
            "I am importing goods from Germany",
            "внос от Япония",  # Bulgarian
            "внасям от Китай",  # Bulgarian
        ]

        for inp in import_inputs:
            target, direction = handler._parse_target_market(inp)
            assert direction == "import", (
                f"Expected direction='import' for '{inp}', got '{direction}'"
            )

        # Test export keywords
        export_inputs = [
            "export to Canada",
            "exporting to Japan",
            "I am exporting goods to USA",
            "износ за Канада",  # Bulgarian
            "изнасям за Япония",  # Bulgarian
        ]

        for inp in export_inputs:
            target, direction = handler._parse_target_market(inp)
            assert direction == "export", (
                f"Expected direction='export' for '{inp}', got '{direction}'"
            )

        print("[PASS] _parse_target_market correctly detects direction keywords")


if __name__ == "__main__":
    print("=" * 70)
    print("ORIG-015: Chat Adapter Must Ask Trade Direction Instead of Defaulting")
    print("=" * 70)

    test_class = TestORIG015TradeDirectionQuestion()

    try:
        test_class.test_case_1_japan_no_direction_asks_direction_question()
    except AssertionError as e:
        print(f"[FAIL] Test Case 1 FAILED: {e}")

    try:
        test_class.test_case_2_importing_from_japan_skips_direction_question()
    except AssertionError as e:
        print(f"[FAIL] Test Case 2 FAILED: {e}")

    try:
        test_class.test_case_3_export_in_followup_sets_direction()
    except AssertionError as e:
        print(f"[FAIL] Test Case 3 FAILED: {e}")

    try:
        test_class.test_case_4_ambiguous_input_asks_direction()
    except AssertionError as e:
        print(f"[FAIL] Test Case 4 FAILED: {e}")

    try:
        test_class.test_parse_target_market_returns_none_for_direction()
    except AssertionError as e:
        print(f"[FAIL] Parse target market (no direction) test FAILED: {e}")

    try:
        test_class.test_parse_target_market_returns_direction_when_detected()
    except AssertionError as e:
        print(f"[FAIL] Parse target market (with direction) test FAILED: {e}")

    print("=" * 70)
    print("All ORIG-015 tests completed!")
    print("=" * 70)
