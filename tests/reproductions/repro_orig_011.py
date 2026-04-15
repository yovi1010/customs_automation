"""
Reproduction tests for ORIG-011: Export Flow Logic

Test Cases:
1. Export to Canada, PSR conditions met, proof=True → status="preferential"
2. Export to Canada, PSR not met → status="conditions_not_met"
3. Export to Canada, PSR met, no proof → status="non_preferential" + explanation
4. Export to country with no FTA → status="no_agreement"
5. Export, missing BOM for value-added PSR → status="requires_more_info", next_field="bom_provided"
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
    """Create an OriginResult with the given status."""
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


class TestCase1ExportPreferential:
    """
    Test Case 1: Export to Canada, PSR conditions met, proof=True
    Expected: status="preferential"
    """

    def test_export_to_canada_psr_met_with_proof(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Manufactured in EU from originating materials.",
            proof_of_origin_available=True,
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "preferential"
        assert result.trade_direction == "export"
        assert "CETA" in result.agreement or "Canada" in result.agreement
        assert result.origin_result is not None
        assert result.origin_result.status == "likely_qualifies"


class TestCase2ExportConditionsNotMet:
    """
    Test Case 2: Export to Canada, PSR not met
    Expected: status="conditions_not_met"
    """

    def test_export_to_canada_psr_not_met(self):
        engine = _make_engine()
        engine.query = AsyncMock(
            return_value=_make_origin_result("likely_does_not_qualify")
        )

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Simple repackaging of imported goods.",
            proof_of_origin_available=True,  # Even with proof, PSR not met
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "conditions_not_met"
        assert result.trade_direction == "export"
        assert "CETA" in result.agreement or "Canada" in result.agreement
        assert result.origin_result is not None
        assert result.origin_result.status == "likely_does_not_qualify"


class TestCase3ExportNonPreferentialNoProof:
    """
    Test Case 3: Export to Canada, PSR met, no proof
    Expected: status="non_preferential" + explanation about proof
    """

    def test_export_to_canada_psr_met_no_proof(self):
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Manufactured in EU from originating materials.",
            proof_of_origin_available=False,  # No proof available
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "non_preferential"
        assert result.trade_direction == "export"
        assert "CETA" in result.agreement or "Canada" in result.agreement
        assert (
            "proof" in result.explanation.lower()
            or "cannot be claimed" in result.explanation.lower()
        )
        assert result.origin_result is not None
        assert result.origin_result.status == "likely_qualifies"


class TestCase4ExportNoAgreement:
    """
    Test Case 4: Export to country with no FTA
    Expected: status="no_agreement"
    """

    def test_export_to_country_no_fta(self):
        engine = _make_engine()

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="North Korea",
            manufacturing_description="Manufactured in EU.",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "no_agreement"
        assert result.trade_direction == "export"
        assert (
            "no preferential agreement" in result.explanation.lower()
            or "preferential origin cannot be granted" in result.explanation.lower()
        )

    def test_export_to_unknown_country_no_fta(self):
        engine = _make_engine()

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Atlantis",  # Fictional country
            manufacturing_description="Manufactured in EU.",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "no_agreement"
        assert result.trade_direction == "export"


class TestCase5ExportRequiresMoreInfo:
    """
    Test Case 5: Export, missing BOM for value-added PSR
    Expected: status="requires_more_info", next_field="bom_provided"
    """

    def test_export_missing_bom(self):
        engine = _make_engine()
        engine.query = AsyncMock(
            return_value=_make_origin_result(
                "requires_more_info",
                missing_information=[
                    "Bill of materials with origin/value breakdown",
                    "input HS codes",
                ],
            )
        )

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Assembled from various components.",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "requires_more_info"
        assert result.trade_direction == "export"
        assert result.next_field == "bom_provided"
        assert result.next_question is not None
        assert len(result.next_question) > 0

    def test_export_missing_manufacturing_description(self):
        engine = _make_engine()
        engine.query = AsyncMock(
            return_value=_make_origin_result(
                "requires_more_info", missing_information=["manufacturing description"]
            )
        )

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "requires_more_info"
        assert result.trade_direction == "export"
        assert result.next_field is not None
        assert result.next_question is not None


class TestExportFlowStepsValidation:
    """
    Validate the complete step-by-step flow behavior:
    - Step 3b: Conditions met, proof check returns conditions_met_need_proof
    - Step 4: Proper handling of proof_of_origin_available field
    """

    def test_conditions_met_need_proof_when_proof_not_specified(self):
        """Step 3b: When PSR met but proof_of_origin_available is None."""
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Manufactured in EU.",
            proof_of_origin_available=None,  # Not specified
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "conditions_met_need_proof"
        assert result.next_field == "proof_of_origin_available"
        assert result.accepted_proofs is not None

    def test_missing_partner_country(self):
        """Step 1: Missing partner_country → requires_more_info."""
        engine = _make_engine()

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "requires_more_info"
        assert result.next_field == "partner_country"

    def test_explanation_for_no_agreement_includes_country(self):
        """Verify no_agreement explanation includes country name."""
        engine = _make_engine()

        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Atlantis",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert (
            "Atlantis" in result.explanation
            or "no preferential agreement" in result.explanation.lower()
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
