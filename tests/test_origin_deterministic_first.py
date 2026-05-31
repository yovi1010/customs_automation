"""Tests for deterministic-first preferential origin routing."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.core.models import (
    ConfidenceLevel,
    HSRuleSource,
    NonPreferentialResult,
    OriginRequest,
)
from customs_assistant.origin.engine import OriginEngine


def _run(coro):
    """Run an async coroutine in an isolated event loop."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_engine() -> OriginEngine:
    with (
        patch("customs_assistant.origin.engine.get_origin_config") as mock_config,
        patch("customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()),
    ):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        return OriginEngine(db_path=":memory:", chroma_path=":memory:")


def test_export_psr_uses_deterministic_evaluator_before_llm() -> None:
    engine = _make_engine()
    engine._query_hs_rules = MagicMock(
        return_value=[
            HSRuleSource(
                agreement="CETA (EU-Canada)",
                hs_range="8501",
                rule_text="CTH",
            )
        ]
    )
    engine._query_articles = AsyncMock(return_value=[])
    engine._run_non_pref_alongside = AsyncMock(return_value=NonPreferentialResult())
    engine.llm.generate = AsyncMock(side_effect=AssertionError("LLM PSR path should not run"))

    result = _run(
        engine.determine_origin(
            OriginRequest(
                trade_direction="export",
                hs_code="850110",
                partner_country="Canada",
                manufacturing_description="Substantial machining and final assembly.",
                input_hs_codes=["731815"],
            )
        )
    )

    assert result.status == "conditions_met_need_proof"
    assert result.origin_result is not None
    assert result.origin_result.status == "likely_qualifies"
    assert result.origin_result.legal_basis == ["deterministic_psr"]
    assert result.origin_result.source_provenance[0].source_type == "deterministic"
    engine.llm.generate.assert_not_called()


def test_deterministic_missing_facts_blocks_without_llm_fallback() -> None:
    engine = _make_engine()
    engine._query_hs_rules = MagicMock(
        return_value=[
            HSRuleSource(
                agreement="CETA (EU-Canada)",
                hs_range="8501",
                rule_text="CTH",
            )
        ]
    )
    engine._query_articles = AsyncMock(return_value=[])
    engine._run_non_pref_alongside = AsyncMock(return_value=NonPreferentialResult())
    engine.llm.generate = AsyncMock(side_effect=AssertionError("LLM PSR path should not run"))

    result = _run(
        engine.determine_origin(
            OriginRequest(
                trade_direction="export",
                hs_code="850110",
                partner_country="Canada",
                manufacturing_description="Substantial machining and final assembly.",
            )
        )
    )

    assert result.status == "requires_more_info"
    assert result.origin_result is not None
    assert result.origin_result.status == "requires_more_info"
    assert "complete bill of materials" in result.origin_result.missing_information
    assert result.origin_result.legal_basis == ["deterministic_psr"]
    engine.llm.generate.assert_not_called()


def test_query_without_encoded_psr_uses_llm_with_preferential_cap() -> None:
    engine = _make_engine()
    engine._query_hs_rules = MagicMock(return_value=[])
    engine._query_articles = AsyncMock(return_value=[])
    engine.llm.generate = AsyncMock(
        return_value=(
            '{"status": "likely_qualifies", "missing_information": [], '
            '"analysis_steps": {"wholly_obtained_check": "No", '
            '"insufficient_operations_check": "No", "psr_check": "Met", '
            '"tolerance_check": "Not needed"}, "confidence": "high", '
            '"explanation": "LLM-only PSR pass.", "conditions": []}'
        )
    )

    result = _run(
        engine.query(
            hs_code="850110",
            question="Does HS 850110 qualify under CETA for Canada?",
            language="en",
        )
    )

    assert result.status == "likely_qualifies"
    assert result.confidence == ConfidenceLevel.MEDIUM
    assert result.legal_basis == ["llm_only_preferential_psr"]
    assert result.source_provenance[0].source_type == "llm_inferred"
    engine.llm.generate.assert_awaited_once()
