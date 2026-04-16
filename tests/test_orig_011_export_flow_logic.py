"""
Tests for ORIG-011: Export Flow Logic
Dedicated test suite for the export trade direction flow.

Covers:
- Agreement resolution and 'no_agreement' status
- PSR analysis delegation and propagation of 'requires_more_info'
- PSR success -> 'conditions_met_need_proof' -> 'preferential' / 'non_preferential'
- PSR failure -> 'conditions_not_met'
- WO products and manufacturing description requirements (post ORIG-016)
- Correct sequencing of proof checks (after PSR)
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.models import (
    ConfidenceLevel,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
)
from customs_assistant.origin.engine import OriginEngine


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    """Run an async coroutine with a fresh event loop (isolated from other tests)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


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


def _make_origin_result(
    status: str, missing_information: list[str] | None = None
) -> OriginResult:
    analysis_steps = {
        "wholly_obtained_check": "No.",
        "insufficient_operations_check": "Not triggered.",
        "psr_check": "Met." if status == "likely_qualifies" else "Not met.",
        "tolerance_check": "Not reached.",
    }

    if status == "requires_more_info":
        analysis_steps["psr_check"] = "Cannot determine - missing information."

    return OriginResult(
        hs_code="8471.30",
        agreement="CETA (EU-Canada)",
        status=status,
        analysis_steps=analysis_steps,
        missing_information=missing_information or [],
        confidence=ConfidenceLevel.HIGH,
        explanation="Test explanation.",
        warnings=[],
    )


# ---------------------------------------------------------------------------
# Ticket Tests
# ---------------------------------------------------------------------------


class TestExportCanadaPSRMetProofAvailable:
    """Ticket test #1: Export to Canada, PSR met, proof=True -> preferential"""

    def test_preferential_when_psr_met_and_proof_available(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            proof_of_origin_available=True,
        )

        result = _run(engine._export_flow(req))
        assert result.status == "preferential"
        assert "preferential treatment can be claimed" in result.explanation.lower()


class TestExportCanadaPSRNotMet:
    """Ticket test #2: PSR not met -> conditions_not_met"""

    def test_conditions_not_met_when_psr_fails(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_does_not_qualify"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Simple assembly of non-originating parts",
        )

        result = _run(engine._export_flow(req))
        assert result.status == "conditions_not_met"


class TestExportCanadaPSRMetNoProof:
    """Ticket test #3: PSR met, proof=False -> non_preferential with explanation"""

    def test_non_preferential_when_psr_met_but_no_proof(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            proof_of_origin_available=False,
        )

        result = _run(engine._export_flow(req))
        assert result.status == "non_preferential"
        assert "no proof available" in result.explanation.lower()


class TestExportNoFTA:
    """Ticket test #4: Country with no FTA -> no_agreement"""

    def test_no_agreement_for_non_fta_country(self):
        engine = _make_engine()
        # Using North Korea which is explicitly handled as no FTA in engine.py
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="North Korea",
        )

        result = _run(engine._export_flow(req))
        assert result.status == "no_agreement"


class TestExportMissingBOM:
    """Ticket test #5: Missing BOM for value-added PSR -> requires_more_info, next_field="bom_provided" """

    def test_requires_more_info_when_bom_missing(self):
        engine = _make_engine()
        # Mock LLM to say it needs BOM
        engine.query = AsyncMock(
            return_value=_make_origin_result(
                "requires_more_info", missing_information=["bill of materials"]
            )
        )

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Complex assembly",
        )

        result = _run(engine._export_flow(req))
        assert result.status == "requires_more_info"
        assert result.next_field == "bom_provided"


class TestExportWhollyObtained:
    """Post ORIG-016: WO product without manufacturing description succeeds (if query says so)"""

    def test_wo_succeeds_without_explicit_description_if_query_allows(self):
        engine = _make_engine()
        # Simulation: LLM determines it's WO based on other info or just accepts it
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description=None, # Missing
        )

        result = _run(engine._export_flow(req))
        # If query() returned likely_qualifies, the flow should proceed to proof check
        assert result.status == "conditions_met_need_proof"


class TestExportProofCheckOnlyAfterPSR:
    """Verify proof is not checked before PSR runs (key export/import difference)"""

    def test_psr_runs_even_if_proof_is_available(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            proof_of_origin_available=True,
        )

        _run(engine._export_flow(req))
        # In export flow, query() MUST be called before returning preferential
        engine.query.assert_called_once()


# ---------------------------------------------------------------------------
# ORIG-018: Language parameter tests
# ---------------------------------------------------------------------------

class TestExportFlowLanguageParameter:
    """ORIG-018: Test that language parameter is passed through export flow."""

    def test_export_flow_with_language_bg(self):
        """Test case #1: Export flow with language="bg" - query() called with language="bg"."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            language="bg",
        )
        _run(engine._export_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "bg"

    def test_export_flow_with_language_en(self):
        """Test case #2: Export flow with language="en" - query() called with language="en"."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            language="en",
        )
        _run(engine._export_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "en"

    def test_export_flow_no_language_defaults_to_en(self):
        """Test case #3: No language specified - defaults to "en" (backward compatible)."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Wholly manufactured in EU",
            # language NOT set - should default to "en"
        )
        _run(engine._export_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "en"
