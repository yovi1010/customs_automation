"""
Reproduction test for ORIG-014: Fix `source_country` / `target_market` Mapping Bug

Test Cases:
| # | Test | Expected |
|---|---|------|
| 1 | User says "import from Japan" at `ASK_TARGET_MARKET` | `OriginRequest.partner_country` contains "Japan" (or the full message); engine does **not** return `requires_more_info` for `partner_country` |
| 2 | User says "export to Canada" at `ASK_TARGET_MARKET` | `partner_country` populated, `trade_direction="export"` |
| 3 | User says just "Norway" (no direction keyword) | `partner_country` populated, `trade_direction` set (see ORIG-015 for default behaviour) |

This script reproduces the ORIG-014 bug and validates the fix.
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
    session = SessionState(session_id="test-session-orig-014")
    session.classification = _make_classification_result()
    session.stage = SessionStage.ORIGIN
    session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
    return session


class TestORIG014SourceTargetMarketFix:
    """
    ORIG-014: Test that `source_country` / `target_market` mapping bug is fixed.

    Before fix: `partner_country` was empty because `source_country` was only
    set during `ASK_AGREEMENT` substage, not `ASK_TARGET_MARKET`.

    After fix: When `ASK_TARGET_MARKET` is processed, both `target_market`
    and `source_country` are set, ensuring `partner_country` is populated.
    """

    def test_case_1_import_from_japan_populates_partner_country(self):
        """
        Test Case 1: User says "import from Japan" at ASK_TARGET_MARKET.
        Expected: partner_country contains "import from Japan" (or Japan);
                  source_country is also set.
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate user input at ASK_TARGET_MARKET substage
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_TARGET_MARKET,
            "import from Japan",
        )

        # Verify both target_market and source_country are set
        assert session.conversation_context.target_market == "import from Japan", (
            f"Expected target_market='import from Japan', got {session.conversation_context.target_market}"
        )
        assert session.conversation_context.source_country == "import from Japan", (
            f"Expected source_country='import from Japan' (ORIG-014 fix), got {session.conversation_context.source_country}"
        )
        assert session.conversation_context.trade_direction == "import", (
            f"Expected trade_direction='import', got {session.conversation_context.trade_direction}"
        )

        # Build OriginRequest and verify partner_country is populated
        request = handler._build_origin_request(session)
        assert request.partner_country == "import from Japan", (
            f"Expected partner_country='import from Japan', got '{request.partner_country}'"
        )
        print(
            "[PASS] Test Case 1 passed: partner_country is populated for 'import from Japan'"
        )

    def test_case_2_export_to_canada_populates_partner_country(self):
        """
        Test Case 2: User says "export to Canada" at ASK_TARGET_MARKET.
        Expected: partner_country populated, trade_direction="export"
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate user input at ASK_TARGET_MARKET substage
        handler._accumulate_answer(
            session.conversation_context,
            OriginSubStage.ASK_TARGET_MARKET,
            "export to Canada",
        )

        # Verify both target_market and source_country are set
        assert session.conversation_context.target_market == "export to Canada"
        assert session.conversation_context.source_country == "export to Canada", (
            f"Expected source_country='export to Canada' (ORIG-014 fix), got {session.conversation_context.source_country}"
        )
        assert session.conversation_context.trade_direction == "export"

        # Build OriginRequest and verify partner_country is populated
        request = handler._build_origin_request(session)
        assert request.partner_country == "export to Canada", (
            f"Expected partner_country='export to Canada', got '{request.partner_country}'"
        )
        print(
            "[PASS] Test Case 2 passed: partner_country is populated for 'export to Canada'"
        )

    def test_case_3_norway_no_direction_keyword(self):
        """
        Test Case 3: User says just "Norway" (no direction keyword).
        Expected: partner_country populated, trade_direction is None (ORIG-015: ask instead of default)
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Simulate user input at ASK_TARGET_MARKET substage
        handler._accumulate_answer(
            session.conversation_context, OriginSubStage.ASK_TARGET_MARKET, "Norway"
        )

        # Verify both target_market and source_country are set
        assert session.conversation_context.target_market == "Norway"
        assert session.conversation_context.source_country == "Norway", (
            f"Expected source_country='Norway' (ORIG-014 fix), got {session.conversation_context.source_country}"
        )
        # ORIG-015: Direction is None (will ask user) instead of defaulting to import
        assert session.conversation_context.trade_direction is None, (
            f"Expected trade_direction=None (ORIG-015 fix), got {session.conversation_context.trade_direction}"
        )

        # partner_country should still be populated via fallback
        request = handler._build_origin_request(session)
        assert request.partner_country == "Norway", (
            f"Expected partner_country='Norway', got '{request.partner_country}'"
        )
        print(
            "[PASS] Test Case 3 passed: partner_country is populated for 'Norway', direction=None (will be asked)"
        )

    def test_build_origin_request_fallback_order(self):
        """
        Test that _build_origin_request falls back correctly:
        source_country or target_market or ""
        """
        engine = _make_engine()
        handler = OriginConversationHandler(engine)
        session = _make_session()

        # Case 1: Only source_country set
        session.conversation_context.source_country = "Germany"
        session.conversation_context.target_market = None
        request = handler._build_origin_request(session)
        assert request.partner_country == "Germany", (
            f"Expected partner_country='Germany' (from source_country), got '{request.partner_country}'"
        )

        # Case 2: Only target_market set (simulates the bug scenario before full fix)
        session.conversation_context.source_country = None
        session.conversation_context.target_market = "France"
        request = handler._build_origin_request(session)
        assert request.partner_country == "France", (
            f"Expected partner_country='France' (from target_market fallback), got '{request.partner_country}'"
        )

        # Case 3: Both set - source_country takes precedence
        session.conversation_context.source_country = "Italy"
        session.conversation_context.target_market = "France"
        request = handler._build_origin_request(session)
        assert request.partner_country == "Italy", (
            f"Expected partner_country='Italy' (source_country takes precedence), got '{request.partner_country}'"
        )

        # Case 4: Neither set
        session.conversation_context.source_country = None
        session.conversation_context.target_market = None
        request = handler._build_origin_request(session)
        assert request.partner_country == "", (
            f"Expected partner_country='', got '{request.partner_country}'"
        )

        print(
            "[PASS] Fallback order test passed: source_country or target_market or ''"
        )


if __name__ == "__main__":
    print("=" * 70)
    print("ORIG-014: Fix source_country / target_market Mapping Bug")
    print("=" * 70)

    test_class = TestORIG014SourceTargetMarketFix()

    try:
        test_class.test_case_1_import_from_japan_populates_partner_country()
    except AssertionError as e:
        print(f"[FAIL] Test Case 1 FAILED: {e}")

    try:
        test_class.test_case_2_export_to_canada_populates_partner_country()
    except AssertionError as e:
        print(f"[FAIL] Test Case 2 FAILED: {e}")

    try:
        test_class.test_case_3_norway_no_direction_keyword()
    except AssertionError as e:
        print(f"[FAIL] Test Case 3 FAILED: {e}")

    try:
        test_class.test_build_origin_request_fallback_order()
    except AssertionError as e:
        print(f"[FAIL] Fallback order test FAILED: {e}")

    print("=" * 70)
    print("All ORIG-014 tests completed!")
    print("=" * 70)
