"""
Tests for ORIG-009: Trade Direction Routing — Shared Engine Layer

Covers:
- OriginRequest / OriginFlowResult model validation & JSON round-trip
- determine_origin() delegates correctly based on trade_direction
- Import flow: missing partner_country → requires_more_info
- Import flow: country with no FTA → no_agreement
- Import flow: proof_of_origin_available=None → proof_required
- Import flow: proof unavailable, consult not answered → consult_offered
- Import flow: proof unavailable, consult declined → non_preferential
- Import flow: proof available → preferential / non_preferential based on query()
- Export flow: missing partner_country → requires_more_info
- Export flow: country with no FTA → no_agreement
- Export flow: missing manufacturing_description → requires_more_info
- Export flow: PSR met → conditions_met_need_proof
- Export flow: PSR not met → conditions_not_met
"""

import asyncio
import json
from decimal import Decimal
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
        agreement="EU-UK Trade and Cooperation Agreement",
        status=status,
        analysis_steps=analysis_steps,
        missing_information=missing_information or [],
        confidence=ConfidenceLevel.HIGH,
        explanation="Test explanation.",
        warnings=[],
    )


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------


class TestOriginRequestModel:
    def test_minimal_import(self):
        req = OriginRequest(
            trade_direction="import", hs_code="8471.30", partner_country="UK"
        )
        assert req.trade_direction == "import"
        assert req.hs_code == "8471.30"

    def test_minimal_export(self):
        req = OriginRequest(
            trade_direction="export", hs_code="6203.42", partner_country="Japan"
        )
        assert req.trade_direction == "export"

    def test_all_optional_fields_default_none(self):
        req = OriginRequest(trade_direction="import", hs_code="0101.21")
        assert req.partner_country == ""
        assert req.agreement_slug is None
        assert req.proof_of_origin_available is None
        assert req.proof_of_origin_type is None
        assert req.manufacturing_description is None
        assert req.bom_provided is None
        assert req.input_hs_codes is None
        assert req.exw_price is None
        assert req.consult_if_no_proof is None

    def test_decimal_field(self):
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            exw_price=Decimal("1500.50"),
        )
        assert req.exw_price == Decimal("1500.50")

    def test_json_round_trip(self):
        """Ticket test #4: OriginRequest round-trips cleanly through JSON."""
        req = OriginRequest(
            trade_direction="import",
            hs_code="6203.42",
            partner_country="Vietnam",
            agreement_slug="evfta",
            proof_of_origin_available=True,
            proof_of_origin_type="REX",
            manufacturing_description="Cut and sewn from imported fabric.",
            bom_provided={"fabric": "40%", "buttons": "5%"},
            input_hs_codes=["5208.11", "9606.21"],
            exw_price=Decimal("220.00"),
            consult_if_no_proof=None,
        )
        serialised = req.model_dump_json()
        rehydrated = OriginRequest.model_validate_json(serialised)
        assert rehydrated == req
        # Verify it's actually valid JSON
        parsed = json.loads(serialised)
        assert parsed["trade_direction"] == "import"
        assert parsed["hs_code"] == "6203.42"

    def test_json_round_trip_minimal(self):
        """Minimal request also survives a JSON round-trip."""
        req = OriginRequest(trade_direction="export", hs_code="2204.21")
        serialised = req.model_dump_json()
        rehydrated = OriginRequest.model_validate_json(serialised)
        assert rehydrated.trade_direction == "export"
        assert rehydrated.hs_code == "2204.21"


class TestOriginFlowResultModel:
    def test_all_statuses_valid(self):
        valid_statuses = [
            "no_agreement",
            "proof_required",
            "non_preferential",
            "preferential",
            "consult_offered",
            "conditions_met_need_proof",
            "conditions_not_met",
            "requires_more_info",
        ]
        for s in valid_statuses:
            result = OriginFlowResult(status=s, trade_direction="import")
            assert result.status == s

    def test_defaults(self):
        result = OriginFlowResult(status="no_agreement", trade_direction="export")
        assert result.agreement is None
        assert result.next_question is None
        assert result.next_field is None
        assert result.origin_result is None
        assert result.accepted_proofs == []
        assert result.warnings == []
        assert result.explanation == ""


# ---------------------------------------------------------------------------
# determine_origin — delegation
# ---------------------------------------------------------------------------


class TestDetermineOriginDelegation:
    def test_delegates_import(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="import", hs_code="8471.30")
        called = {}

        async def fake_import(r):
            called["import"] = True
            return OriginFlowResult(
                status="requires_more_info", trade_direction="import"
            )

        async def fake_export(r):
            called["export"] = True
            return OriginFlowResult(
                status="requires_more_info", trade_direction="export"
            )

        engine._import_flow = fake_import
        engine._export_flow = fake_export

        _run(engine.determine_origin(req))
        assert called.get("import") is True
        assert "export" not in called

    def test_delegates_export(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="export", hs_code="8471.30")
        called = {}

        async def fake_import(r):
            called["import"] = True
            return OriginFlowResult(
                status="requires_more_info", trade_direction="import"
            )

        async def fake_export(r):
            called["export"] = True
            return OriginFlowResult(
                status="requires_more_info", trade_direction="export"
            )

        engine._import_flow = fake_import
        engine._export_flow = fake_export

        _run(engine.determine_origin(req))
        assert called.get("export") is True
        assert "import" not in called


# ---------------------------------------------------------------------------
# Ticket test case #1: import, no partner_country → requires_more_info
# ---------------------------------------------------------------------------


class TestImportFlowMissingCountry:
    """Ticket test #1: trade_direction='import', no partner_country."""

    def test_status_requires_more_info(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="import", hs_code="8471.30")
        result = _run(engine._import_flow(req))
        assert result.status == "requires_more_info"

    def test_next_field_is_partner_country(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="import", hs_code="8471.30")
        result = _run(engine._import_flow(req))
        assert result.next_field == "partner_country"

    def test_next_question_present(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="import", hs_code="8471.30")
        result = _run(engine._import_flow(req))
        assert result.next_question and len(result.next_question) > 0

    def test_trade_direction_preserved(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="import", hs_code="8471.30")
        result = _run(engine._import_flow(req))
        assert result.trade_direction == "import"


# ---------------------------------------------------------------------------
# Ticket test case #2: export, country with no FTA → no_agreement
# ---------------------------------------------------------------------------


class TestExportFlowNoAgreement:
    """Ticket test #2: trade_direction='export', country with no FTA."""

    def test_status_no_agreement(self):
        engine = _make_engine()
        # "North Korea" is explicitly handled as having no FTA
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="North Korea",
        )
        result = _run(engine._export_flow(req))
        assert result.status == "no_agreement"

    def test_no_agreement_for_unknown_country(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Atlantis",  # fictional, no alias
        )
        result = _run(engine._export_flow(req))
        assert result.status == "no_agreement"

    def test_trade_direction_preserved(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Atlantis",
        )
        result = _run(engine._export_flow(req))
        assert result.trade_direction == "export"

    def test_explanation_present(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Atlantis",
        )
        result = _run(engine._export_flow(req))
        assert result.explanation and len(result.explanation) > 0


# ---------------------------------------------------------------------------
# Ticket test case #3: full import with proof → preferential
# ---------------------------------------------------------------------------


class TestImportFlowWithProof:
    """ORIG-010: proof=True → preferential immediately (no PSR analysis needed)."""

    def test_preferential_when_proof_available(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
            direct_transport=True,
            proof_of_origin_type="REX",
        )
        result = _run(engine._import_flow(req))
        assert result.status == "preferential"

    def test_no_psr_when_proof_available(self):
        """PSR analysis should NOT run when proof is already available."""
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
            direct_transport=True,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "preferential"
        engine.query.assert_not_called()

    def test_no_origin_result_when_proof_available(self):
        """origin_result should be None when proof is available (no PSR needed)."""
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
        )
        result = _run(engine._import_flow(req))
        assert result.origin_result is None

    def test_agreement_populated(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
        )
        result = _run(engine._import_flow(req))
        assert result.agreement is not None


# ---------------------------------------------------------------------------
# Import flow intermediate states
# ---------------------------------------------------------------------------


class TestImportFlowProofRequired:
    def test_proof_required_when_available_is_none(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=None,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "proof_required"
        assert result.next_field == "proof_of_origin_available"

    def test_consult_offered_when_no_proof_and_consult_not_answered(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=False,
            consult_if_no_proof=None,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "consult_offered"
        assert result.next_field == "consult_if_no_proof"

    def test_non_preferential_when_no_proof_and_consult_declined(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="United Kingdom",
            proof_of_origin_available=False,
            consult_if_no_proof=False,
        )
        result = _run(engine._import_flow(req))
        assert result.status == "non_preferential"


# ---------------------------------------------------------------------------
# Export flow intermediate & final states
# ---------------------------------------------------------------------------


class TestExportFlow:
    def test_missing_country(self):
        engine = _make_engine()
        req = OriginRequest(trade_direction="export", hs_code="6203.42")
        result = _run(engine._export_flow(req))
        assert result.status == "requires_more_info"
        assert result.next_field == "partner_country"

    def test_missing_manufacturing_description(self):
        """Test that query() determines if manufacturing_description is needed."""
        engine = _make_engine()
        # ORIG-016: The gate was removed - now query() determines if
        # manufacturing_description is needed.
        engine.query = AsyncMock(
            return_value=_make_origin_result(
                "requires_more_info", missing_information=["manufacturing description"]
            )
        )
        req = OriginRequest(
            trade_direction="export",
            hs_code="6203.42",
            partner_country="Japan",
        )
        result = _run(engine._export_flow(req))
        # query() was called and determined that manufacturing_description is needed
        assert result.status == "requires_more_info"
        assert result.next_field == "manufacturing_description"

    def test_conditions_met_need_proof(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))
        req = OriginRequest(
            trade_direction="export",
            hs_code="6203.42",
            partner_country="Japan",
            manufacturing_description="Cut and sewn entirely in the EU from EU-origin fabric.",
        )
        result = _run(engine._export_flow(req))
        assert result.status == "conditions_met_need_proof"

    def test_conditions_not_met(self):
        engine = _make_engine()
        engine.query = AsyncMock(
            return_value=_make_origin_result("likely_does_not_qualify")
        )
        req = OriginRequest(
            trade_direction="export",
            hs_code="6203.42",
            partner_country="Japan",
            manufacturing_description="Simple labelling and repackaging.",
        )
        result = _run(engine._export_flow(req))
        assert result.status == "conditions_not_met"

    def test_requires_more_info_propagated(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("requires_more_info"))
        req = OriginRequest(
            trade_direction="export",
            hs_code="6203.42",
            partner_country="Japan",
            manufacturing_description="Complex assembly from various inputs.",
        )
        result = _run(engine._export_flow(req))
        assert result.status == "requires_more_info"


# ---------------------------------------------------------------------------
# Agreement slug override
# ---------------------------------------------------------------------------


class TestAgreementSlugOverride:
    def test_explicit_slug_bypasses_extraction(self):
        engine = _make_engine()
        req = OriginRequest(
            trade_direction="import",
            hs_code="8471.30",
            partner_country="SomeUnknownCountry",  # would not match any alias
            agreement_slug="uk_eu",
            proof_of_origin_available=None,
        )
        result = _run(engine._import_flow(req))
        # Should find the explicit agreement and proceed to proof_required
        assert result.status == "proof_required"
        assert (
            "EU-UK" in (result.agreement or "")
            or "uk" in (result.agreement or "").lower()
        )
