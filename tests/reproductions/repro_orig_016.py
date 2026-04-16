"""
Reproduction tests for ORIG-016: Export Flow — Remove Premature manufacturing_description Gate

Test Cases:
1. Export WO product (Ch.01 live animals) to Canada, no manufacturing_description
   Expected: Engine runs query(), WO check passes, returns conditions_met_need_proof
   (not requires_more_info)

2. Export manufactured product (Ch.84) to Canada, no manufacturing_description
   Expected: Engine runs query(), which returns needs_clarification,
   engine returns requires_more_info with next_field="manufacturing_description"

3. Export with full data provided
   Expected: Flow proceeds through PSR → proof check as before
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
    if status == "likely_qualifies":
        wo_check = "Yes - product is wholly obtained in the EU."
        psr_check = "WO check passed, PSR not applicable."
    elif status == "likely_does_not_qualify":
        wo_check = "No."
        psr_check = "Not met - manufacturing description needed."
    else:  # requires_more_info
        wo_check = "Cannot determine - missing information."
        psr_check = "Cannot determine - missing information."

    analysis_steps = {
        "wholly_obtained_check": wo_check,
        "insufficient_operations_check": "Not triggered.",
        "psr_check": psr_check,
        "tolerance_check": "Not reached.",
    }

    return OriginResult(
        hs_code="0101.21",  # Ch.01 - Live horses
        agreement="CETA (EU-Canada)",
        status=status,
        analysis_steps=analysis_steps,
        missing_information=missing_information or [],
        confidence=ConfidenceLevel.HIGH,
        explanation="Test explanation.",
        warnings=[],
    )


class TestCase1WOProductNoManufacturingDesc:
    """
    Test Case 1: Export WO product (Ch.01 live animals) to Canada, no manufacturing_description
    Expected: Engine runs query(), WO check passes, returns conditions_met_need_proof
    (not requires_more_info)
    """

    def test_wo_product_no_manufacturing_desc_conditions_met_need_proof(self):
        """WO product should pass without manufacturing_description."""
        engine = _make_engine()
        # Mock query to return likely_qualifies (WO check passes)
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        # Request WITHOUT manufacturing_description
        req = OriginRequest(
            trade_direction="export",
            hs_code="0101.21",  # Ch.01 - Live horses (WO product)
            partner_country="Canada",
            # NO manufacturing_description
            proof_of_origin_available=None,  # Not yet provided
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        # Should NOT require manufacturing_description
        # Should proceed to conditions_met_need_proof
        assert result.status == "conditions_met_need_proof", (
            f"Expected 'conditions_met_need_proof' but got '{result.status}'. "
            f"The gate should NOT block WO products."
        )
        assert result.trade_direction == "export"
        assert "CETA" in result.agreement or "Canada" in result.agreement
        # Should ask about proof, not manufacturing description
        assert result.next_field == "proof_of_origin_available", (
            f"Expected 'proof_of_origin_available' but got '{result.next_field}'"
        )
        # query() should have been called
        engine.query.assert_called_once()


class TestCase2ManufacturedProductNoManufacturingDesc:
    """
    Test Case 2: Export manufactured product (Ch.84) to Canada, no manufacturing_description
    Expected: Engine runs query(), which returns needs_clarification,
    engine returns requires_more_info with next_field="manufacturing_description"
    """

    def test_manufactured_product_no_manufacturing_desc_requires_more_info(self):
        """Manufactured product should require manufacturing_description."""
        engine = _make_engine()
        # Mock query to return requires_more_info with manufacturing description needed
        origin_result = _make_origin_result(
            "requires_more_info", missing_information=["manufacturing description"]
        )
        origin_result.hs_code = "8471.30"  # Ch.84 - Computer equipment
        engine.query = AsyncMock(return_value=origin_result)

        # Request WITHOUT manufacturing_description
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",  # Ch.84 - Computer equipment (manufactured)
            partner_country="Canada",
            # NO manufacturing_description
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        # Should require manufacturing_description (determined by query())
        assert result.status == "requires_more_info", (
            f"Expected 'requires_more_info' but got '{result.status}'"
        )
        assert result.next_field == "manufacturing_description", (
            f"Expected 'manufacturing_description' but got '{result.next_field}'"
        )
        assert result.trade_direction == "export"
        # query() should have been called
        engine.query.assert_called_once()


class TestCase3FullDataProvided:
    """
    Test Case 3: Export with full data provided
    Expected: Flow proceeds through PSR → proof check as before
    """

    def test_full_data_proceeds_through_psr(self):
        """With full data, flow should proceed normally through PSR."""
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        # Request WITH full data
        req = OriginRequest(
            trade_direction="export",
            hs_code="8471.30",
            partner_country="Canada",
            manufacturing_description="Assembled from EU-sourced components",
            proof_of_origin_available=True,  # Full data
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        assert result.status == "preferential", (
            f"Expected 'preferential' but got '{result.status}'"
        )
        assert result.trade_direction == "export"
        # query() should have been called
        engine.query.assert_called_once()


class TestRegressionNoPrematureBlock:
    """
    Regression tests: Ensure the gate was removed correctly.
    The fix should NOT block WO products from proceeding.
    """

    def test_no_premature_manufacturing_gate(self):
        """
        The key test: WITHOUT the fix, this would return requires_more_info
        immediately without calling query().
        WITH the fix, query() is called and WO products can pass.
        """
        engine = _make_engine()
        engine.query = AsyncMock(return_value=_make_origin_result("likely_qualifies"))

        req = OriginRequest(
            trade_direction="export",
            hs_code="0101.21",  # WO product
            partner_country="Canada",
        )

        result = asyncio.get_event_loop().run_until_complete(engine._export_flow(req))

        # query() MUST have been called - this is the key difference
        assert engine.query.called, (
            "query() was not called! The premature gate is still blocking."
        )

        # And the result should be conditions_met_need_proof, not requires_more_info
        assert result.status == "conditions_met_need_proof", (
            f"Expected 'conditions_met_need_proof' but got '{result.status}'"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
