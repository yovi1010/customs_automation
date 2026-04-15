"""
Layer 3b tests: Reconciliation integration in ValuationOrchestrator.

Tests apply_transport_data() and calculate_from_reconciliation(),
including the conservative fallback when no split is detected.
"""

import pytest
from decimal import Decimal
from datetime import date
from unittest.mock import AsyncMock, MagicMock

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.valuation.models import (
    ValuationInput,
    TransportInvoiceExtraction,
)
from customs_assistant.valuation.reconciliation import ReconciliationResult
from customs_assistant.core.models import InvoiceAnalysis, ConfidenceLevel, Item


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def orchestrator():
    orc = ValuationOrchestrator(
        calculator=MagicMock(),
        historical_repo=MagicMock(),
        duty_service=MagicMock(),
    )
    orc.calculator.calculate = AsyncMock(return_value=MagicMock(
        valuation_method="Method A", notes=[], customs_value=Decimal("1000")
    ))
    orc.historical_repo.find_identical = AsyncMock(return_value=None)
    orc.historical_repo.find_similar = AsyncMock(return_value=None)
    orc.historical_repo.add_record = AsyncMock(return_value=None)
    orc.duty_service.get_duty_rate = AsyncMock(return_value=None)
    orc.duty_service.check_declarable = AsyncMock(return_value=True)
    return orc


@pytest.fixture
def base_val_input():
    return ValuationInput(
        base_price=Decimal("5000.00"),
        currency="EUR",
        invoice_date=date(2024, 3, 1),
        incoterm="FOB",
    )


@pytest.fixture
def split_transport():
    return TransportInvoiceExtraction(
        freight_to_eu_border=Decimal("800.00"),
        freight_internal_eu=Decimal("200.00"),
        total_amount=Decimal("1000.00"),
        freight_split_detected=True,
        currency="EUR",
    )


@pytest.fixture
def unsplit_transport():
    return TransportInvoiceExtraction(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        total_amount=Decimal("1000.00"),
        freight_split_detected=False,
        currency="EUR",
    )


# ============================================================================
# apply_transport_data tests
# ============================================================================

def test_apply_split_transport_sets_both_fields(orchestrator, base_val_input, split_transport):
    result = orchestrator.apply_transport_data(base_val_input, split_transport)
    assert result.freight_to_eu_border == Decimal("800.00")
    assert result.freight_internal_eu == Decimal("200.00")
    assert result.freight_split_detected is True
    assert result.warnings == []


def test_apply_unsplit_transport_uses_total_conservatively(orchestrator, base_val_input, unsplit_transport):
    result = orchestrator.apply_transport_data(base_val_input, unsplit_transport)
    assert result.freight_to_eu_border == Decimal("1000.00")
    assert result.freight_internal_eu is None
    assert result.freight_split_detected is False
    assert len(result.warnings) == 1
    assert "full freight total" in result.warnings[0].lower()


def test_apply_transport_does_not_overwrite_existing_border_freight(orchestrator, base_val_input, split_transport):
    """Manually-set freight takes precedence over transport document data."""
    base_val_input.freight_to_eu_border = Decimal("750.00")
    result = orchestrator.apply_transport_data(base_val_input, split_transport)
    assert result.freight_to_eu_border == Decimal("750.00")  # unchanged


def test_apply_transport_does_not_overwrite_existing_internal_freight(orchestrator, base_val_input, split_transport):
    base_val_input.freight_internal_eu = Decimal("150.00")
    result = orchestrator.apply_transport_data(base_val_input, split_transport)
    assert result.freight_internal_eu == Decimal("150.00")  # unchanged


def test_apply_empty_transport_no_changes(orchestrator, base_val_input):
    empty = TransportInvoiceExtraction(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_total=None,
        freight_split_detected=False,
        currency="EUR",
    )
    result = orchestrator.apply_transport_data(base_val_input, empty)
    assert result.freight_to_eu_border is None
    assert result.freight_internal_eu is None
    assert result.warnings == []


def test_apply_split_sets_flag(orchestrator, base_val_input, split_transport):
    result = orchestrator.apply_transport_data(base_val_input, split_transport)
    assert result.freight_split_detected is True


def test_apply_unsplit_total_not_applied_if_border_already_set(orchestrator, base_val_input, unsplit_transport):
    """Conservative fallback should NOT fire if freight_to_eu_border was already set."""
    base_val_input.freight_to_eu_border = Decimal("900.00")
    result = orchestrator.apply_transport_data(base_val_input, unsplit_transport)
    assert result.freight_to_eu_border == Decimal("900.00")
    assert result.warnings == []


# ============================================================================
# calculate_from_reconciliation tests
# ============================================================================

@pytest.fixture
def base_analysis():
    return InvoiceAnalysis(
        base_price=5000.0,
        currency="EUR",
        invoice_date="2024-03-01",
        incoterm="FOB",
        detected_additions={},
        detected_deductions={},
        missing_fields=[],
        confidence=ConfidenceLevel.HIGH,
    )


@pytest.fixture
def item_info():
    return Item(
        description="Industrial pump",
        taric_code="8413910000",
        country_of_origin="CN",
    )


@pytest.mark.asyncio
async def test_calculate_from_reconciliation_with_transport(
    orchestrator, base_analysis, item_info, split_transport
):
    recon = ReconciliationResult(
        transport_data=split_transport.model_dump(mode="json")
    )
    # Spy on apply_transport_data
    original = orchestrator.apply_transport_data
    calls = []

    def spy(val_input, transport):
        calls.append((val_input, transport))
        return original(val_input, transport)

    orchestrator.apply_transport_data = spy

    await orchestrator.calculate_from_reconciliation(recon, base_analysis, item_info)
    assert len(calls) == 1
    _, transport_arg = calls[0]
    assert transport_arg.freight_to_eu_border == Decimal("800.00")


@pytest.mark.asyncio
async def test_calculate_from_reconciliation_without_transport(
    orchestrator, base_analysis, item_info
):
    """No transport_data in reconciliation — should proceed without error."""
    recon = ReconciliationResult()
    result = await orchestrator.calculate_from_reconciliation(recon, base_analysis, item_info)
    assert result is not None


@pytest.mark.asyncio
async def test_calculate_from_reconciliation_bad_transport_data_graceful(
    orchestrator, base_analysis, item_info
):
    """Malformed transport_data should not crash — logs warning and continues."""
    recon = ReconciliationResult(transport_data={"broken": "data", "not_valid": True})
    result = await orchestrator.calculate_from_reconciliation(recon, base_analysis, item_info)
    assert result is not None
