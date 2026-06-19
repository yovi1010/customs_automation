"""
Tests for ORIG-010: Import Flow Logic

Covers:
- Step 1: Agreement check — no agreement → no_agreement with correct explanation
- Step 2: Proof check — proof_of_origin_available=None → proof_required with accepted proofs
- Step 3a: Proof exists → preferential immediately (no PSR)
- Step 3b: No proof, consult not answered → consult_offered
- Step 4a: User declines consult → non_preferential
- Step 4b: User accepts consult → PSR analysis, full origin_result returned
- Norway resolves to eu_switzerland agreement (EFTA/PEM)
- Country with no FTA → no_agreement
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.core.models import (
    ConfidenceLevel,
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
        patch("customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()),
    ):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")
    return engine


def _make_origin_result(status: str) -> OriginResult:
    return OriginResult(
        hs_code="8471.30",
        agreement="EU-Switzerland Free Trade Agreement (via PEM)",
        status=status,
        analysis_steps={
            "wholly_obtained_check": "No.",
            "insufficient_operations_check": "Not triggered.",
            "psr_check": "Met." if status == "likely_qualifies" else "Not met.",
            "tolerance_check": "Not reached.",
        },
        confidence=ConfidenceLevel.HIGH,
        explanation="PSR analysis result.",
        warnings=[],
    )


# ---------------------------------------------------------------------------
# Ticket test case #1: Import from Norway, no proof field
# ---------------------------------------------------------------------------

class TestImportNorwayProofRequired:
    """Import from Norway, proof_of_origin_available is None → proof_required with EUR.1/invoice declaration."""

    def test_status_proof_required(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert result.status == "proof_required"

    def test_next_field_proof_of_origin_available(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert result.next_field == "proof_of_origin_available"

    def test_accepted_proofs_contains_eur1(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert "EUR.1" in result.accepted_proofs

    def test_accepted_proofs_contains_invoice_declaration(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert "statement_on_invoice" in result.accepted_proofs

    def test_next_question_lists_proofs(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert result.next_question is not None
        assert "EUR.1" in result.next_question
        assert "Do you hold any of these?" in result.next_question

    def test_agreement_populated(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert result.agreement is not None

    def test_trade_direction_import(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
        )
        result = _run(engine._import_flow(req))
        assert result.trade_direction == "import"


class TestImportJapanProofRequired:
    """Import from Japan lists EU-Japan proof bases, including importer knowledge."""

    def test_accepted_proofs_contains_importers_knowledge(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8507.60",
            partner_country="Japan",
        )
        result = _run(engine._import_flow(req))
        assert "importers_knowledge" in result.accepted_proofs


# ---------------------------------------------------------------------------
# Ticket test case #2: Import from Norway, proof=True → preferential
# ---------------------------------------------------------------------------

class TestImportNorwayProofTrue:
    """Import from Norway, proof_of_origin_available=True → preferential (no PSR)."""

    def test_status_preferential(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "preferential"

    def test_no_psr_analysis(self):
        """PSR analysis should NOT run when proof is available."""
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "preferential"
        engine.query.assert_not_called()

    def test_no_origin_result(self):
        """origin_result should be None when proof is available."""
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        result = _run(engine._import_flow(req))
        assert result.origin_result is None


# ---------------------------------------------------------------------------
# Ticket test case #3: Import from Norway, proof=False, consult=None
# ---------------------------------------------------------------------------

class TestImportNorwayConsultOffered:
    """Import from Norway, proof=False, consult not answered → consult_offered."""

    def test_status_consult_offered(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=None,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "consult_offered"

    def test_next_field_consult_if_no_proof(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
        )
        result = _run(engine._import_flow(req))
        assert result.next_field == "consult_if_no_proof"

    def test_next_question_present(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
        )
        result = _run(engine._import_flow(req))
        assert result.next_question is not None
        assert len(result.next_question) > 0


# ---------------------------------------------------------------------------
# Ticket test case #4: Import from Norway, proof=False, consult=True → PSR
# ---------------------------------------------------------------------------

class TestImportNorwayConsultTrue:
    """Import from Norway, proof=False, consult=True → PSR analysis with origin_result."""

    def test_psr_analysis_runs(self):
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
        )
        result = _run(engine._import_flow(req))
        engine.query.assert_called_once()

    def test_origin_result_populated(self):
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
        )
        result = _run(engine._import_flow(req))
        assert result.origin_result is not None
        assert result.origin_result.status == "likely_qualifies"

    def test_preferential_when_qualifies(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "preferential"

    def test_non_preferential_when_does_not_qualify(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_does_not_qualify"))
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "non_preferential"

    def test_requires_more_info_when_psr_needs_data(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("requires_more_info"))
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "requires_more_info"


# ---------------------------------------------------------------------------
# Ticket test case #5: Import from country with no FTA → no_agreement
# ---------------------------------------------------------------------------

class TestImportNoAgreement:
    """Import from country with no FTA → no_agreement."""

    def test_no_agreement_for_unknown_country(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Atlantis",
        )
        result = _run(engine._import_flow(req))
        assert result.status == "no_agreement"

    def test_no_agreement_for_north_korea(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="North Korea",
        )
        result = _run(engine._import_flow(req))
        assert result.status == "no_agreement"

    def test_explanation_format(self):
        """Explanation should follow ORIG-010 format: 'No preferential agreement with [country]. Non-preferential origin applies.'"""
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Atlantis",
        )
        result = _run(engine._import_flow(req))
        assert "No preferential agreement with" in result.explanation
        assert "Non-preferential origin applies" in result.explanation


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------

class TestImportFlowEdgeCases:
    """Additional edge cases for the import flow."""

    def test_no_partner_country_requires_more_info(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
        )
        result = _run(engine._import_flow(req))
        assert result.status == "requires_more_info"
        assert result.next_field == "partner_country"

    def test_consult_declined_non_preferential(self):
        """Step 4a: consult_if_no_proof=False → non_preferential."""
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=False,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "non_preferential"

    def test_agreement_slug_override_with_no_proof(self):
        """Explicit agreement_slug should work even if partner_country doesn't match."""
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="SomeUnknownCountry",
            agreement_slug="uk_eu",
            proof_of_origin_available=None,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "proof_required"


# ---------------------------------------------------------------------------
# ORIG-018: Language parameter tests
# ---------------------------------------------------------------------------

class TestImportFlowLanguageParameter:
    """ORIG-018: Test that language parameter is passed through import flow."""

    def test_import_flow_with_language_bg(self):
        """Test case #1: Import consult flow with language="bg" - query() called with language="bg"."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
            language="bg",
        )
        _run(engine._import_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "bg"

    def test_import_flow_with_language_en(self):
        """Test case #2: Export flow with language="en" - query() called with language="en"."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
            language="en",
        )
        _run(engine._import_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "en"

    def test_import_flow_no_language_defaults_to_en(self):
        """Test case #3: No language specified - defaults to "en" (backward compatible)."""
        engine = _make_engine()
        mock_result = _make_origin_result("likely_qualifies")
        engine.query = AsyncMock(return_value=mock_result)
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="Norway",
            proof_of_origin_available=False,
            consult_if_no_proof=True,
            # language NOT set - should default to "en"
        )
        _run(engine._import_flow(req))
        engine.query.assert_called_once()
        call_kwargs = engine.query.call_args.kwargs
        assert call_kwargs.get("language") == "en"
