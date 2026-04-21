import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from decimal import Decimal
from datetime import date, timedelta

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import (
    InvoiceAnalysis, ValuationResult, ConfidenceLevel, Item, ValuationBreakdown
)
from customs_assistant.valuation.models import (
    ValuationInput, MethodNotApplicable
)
from customs_assistant.valuation.historical_goods_models import (
    MethodBResult, MethodCResult, HistoricalGoodRecord
)

@pytest.fixture
def mock_calculator():
    calc = MagicMock()
    calc.calculate = AsyncMock()
    return calc

@pytest.fixture
def mock_historical_repo():
    repo = MagicMock()
    repo.find_identical = AsyncMock()
    repo.find_similar = AsyncMock()
    repo.add_record = AsyncMock()
    return repo

@pytest.fixture
def mock_duty_service():
    service = MagicMock()
    service.get_duty_rate = AsyncMock()
    service.check_declarable = AsyncMock()
    service.check_exists = AsyncMock()
    service.get_valid_children = AsyncMock()
    return service

@pytest.fixture
def mock_llm_provider():
    provider = AsyncMock()
    provider.generate_json = AsyncMock()
    provider.generate = AsyncMock()
    return provider

@pytest.fixture
def orchestrator(mock_calculator, mock_historical_repo, mock_duty_service, mock_llm_provider):
    return ValuationOrchestrator(
        calculator=mock_calculator,
        historical_repo=mock_historical_repo,
        duty_service=mock_duty_service,
        llm_provider=mock_llm_provider
    )

@pytest.mark.asyncio
async def test_analyze_invoice_success(orchestrator, mock_llm_provider):
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "USD",
        "invoice_date": "2023-10-27",
        "missing_fields": []
    }
    
    analysis = await orchestrator.analyze_invoice("Invoice text")
    
    assert analysis.base_price == 1000.0
    assert analysis.currency == "USD"
    assert not analysis.missing_fields
    assert analysis.confidence == ConfidenceLevel.HIGH

@pytest.mark.asyncio
async def test_analyze_invoice_missing_fields(orchestrator, mock_llm_provider):
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "USD",
        "missing_fields": ["incoterm"]
    }
    
    analysis = await orchestrator.analyze_invoice("Invoice text")
    
    assert "incoterm" in analysis.missing_fields
    assert analysis.confidence == ConfidenceLevel.MEDIUM

@pytest.mark.asyncio
async def test_calculate_method_a_success(orchestrator, mock_calculator):
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    
    # Mock calculator returning ValuationResult
    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("100.0"),
        currency="EUR",
        customs_value=Decimal("120.0"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.0"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("100.0"),
            additions_eur=Decimal("20.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("120.0")
        )
    )
    
    result = await orchestrator.calculate(input_data, item_info)
    
    assert result.customs_value == Decimal("120.0")
    assert result.valuation_method == "Transaction Value"
    mock_calculator.calculate.assert_called_once()

@pytest.mark.asyncio
async def test_calculate_method_a_failure_fallback_b(orchestrator, mock_calculator, mock_historical_repo):
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "CN"
    
    # Method A fails
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Rel. party")
    
    # Method B succeeds
    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=MagicMock(customs_value_eur=Decimal("110.0"), quantity=Decimal("100")),
        adjusted_value_eur=Decimal("110.0"),
        adjustment_factor=None,
        quantity_mismatch_warning=None
    )
    
    result = await orchestrator.calculate(input_data, item_info)
    
    assert result.valuation_method == "Method B - Identical Goods"
    assert result.customs_value == Decimal("110.0")
    mock_calculator.calculate.assert_called_once()
    mock_historical_repo.find_identical.assert_called_once()

@pytest.mark.asyncio
async def test_calculate_all_methods_fail(orchestrator, mock_calculator, mock_historical_repo):
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Reason")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None
    
    result = await orchestrator.calculate(input_data, item_info)
    
    assert result.valuation_method == "Failed"
    assert "All valuation methods (A through F) exhausted" in result.fallback_reason

@pytest.mark.asyncio
async def test_calculate_includes_duty(orchestrator, mock_calculator, mock_duty_service):
    """Test that calculate enriches result with duty info."""
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    # Method A succeeds (Customs Value = 100)
    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("100.0"),
        currency="EUR",
        customs_value=Decimal("100.0"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.0"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("100.0"),
            additions_eur=Decimal("0.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("100.0")
        )
    )

    # Duty service returns 5%
    mock_duty_service.get_duty_rate.return_value = 5.0

    result = await orchestrator.calculate(input_data, item_info)

    assert result.customs_value == Decimal("100.0")
    assert result.duty_rate == Decimal("5.0")
    assert result.duty_amount == Decimal("5.0")  # 100 * 0.05
    assert result.total_landed_cost == Decimal("105.0")

    mock_duty_service.get_duty_rate.assert_called_with("1234567890", "CN")

@pytest.mark.asyncio
async def test_calculate_missing_origin_blocks_duty(orchestrator, mock_calculator):
    """When country_of_origin is missing, duty must be None (not 0) with a BLOCKED note."""
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = None

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("100.0"),
        currency="EUR",
        customs_value=Decimal("100.0"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.0"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("100.0"),
            additions_eur=Decimal("0.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("100.0")
        )
    )

    result = await orchestrator.calculate(input_data, item_info)

    assert result.duty_rate is None
    assert result.duty_amount is None
    assert result.total_landed_cost is None
    assert any("BLOCKED" in note and "Country of origin" in note for note in result.notes)

@pytest.mark.asyncio
async def test_calculate_propagates_warnings_and_breakdown(orchestrator, mock_calculator):
    """Test that preprocessor warnings and breakdown are included in notes."""
    input_data = ValuationInput(
        base_price=Decimal("1000"), 
        currency="EUR", 
        invoice_date=date.today(),
        warnings=["Some warning"]
    )
    item_info = MagicMock()
    
    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("1000.0"),
        currency="EUR",
        customs_value=Decimal("1150.0"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.0"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("1000.0"),
            additions_eur=Decimal("150.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("1150.0")
        )
    )
    
    result = await orchestrator.calculate(input_data, item_info)
    
    assert any("WARNING: Some warning" in note for note in result.notes)
    # Check breakdown field instead of text note
    assert result.breakdown.additions_eur == Decimal("150.0")

@pytest.mark.asyncio
async def test_calculate_method_f_manual_override(orchestrator, mock_calculator):
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="USD",
        invoice_date=date.today(),
        manual_customs_value=Decimal("950"),
        manual_method_details="Agreed value"
    )
    item_info = MagicMock()

    # Method A, B, C fail
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    orchestrator.historical_repo.find_identical.return_value = None
    orchestrator.historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method F - Manual Override"
    assert result.customs_value == Decimal("950")
    assert any("Manual override applied: Agreed value" in note for note in result.notes)

@pytest.mark.asyncio
async def test_calculate_method_f_flexible_b(orchestrator, mock_calculator, mock_historical_repo):
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
        unit="kg"
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "CN"

    # All primary methods fail
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    mock_historical_repo.find_identical.side_effect = [
        None, # Strict Method B fails
        MethodBResult( # Flexible Method B succeeds
            matched_record=HistoricalGoodRecord(
                taric_code="12345678",
                description="Flexible match",
                country_of_origin="US",
                customs_value_eur=Decimal("1100"),
                quantity=Decimal("100"),
                unit="kg"
            ),
            adjusted_value_eur=Decimal("1100"),
            adjustment_factor=None,
            quantity_mismatch_warning=None
        )
    ]
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method F - Flexible Identical Goods"
    assert result.customs_value == Decimal("1100")
    assert any("Flexible application" in note for note in result.notes)
    # Record origin (US) differs from item origin (CN) — must warn
    assert any("different country of origin" in note for note in result.notes)
    assert any("Human validation required" in note for note in result.notes)

    # Verify calls
    assert mock_historical_repo.find_identical.call_count == 2
    # Second call (Flexible) should have country_of_origin=None and 180 day window
    last_call_args = mock_historical_repo.find_identical.call_args_list[1][0][0]
    assert last_call_args.country_of_origin is None
    assert (last_call_args.export_date_end - last_call_args.export_date_start).days >= 360

@pytest.mark.asyncio
async def test_calculate_method_f_same_origin_no_warning(orchestrator, mock_calculator, mock_historical_repo):
    """When Method F matches a record from the SAME country, no origin mismatch warning."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
        unit="kg"
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "CN"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    mock_historical_repo.find_identical.side_effect = [
        None,
        MethodBResult(
            matched_record=HistoricalGoodRecord(
                taric_code="12345678",
                description="Same-origin match",
                country_of_origin="CN",  # Same as item
                customs_value_eur=Decimal("1100"),
                quantity=Decimal("100"),
                unit="kg"
            ),
            adjusted_value_eur=Decimal("1100"),
            adjustment_factor=None,
            quantity_mismatch_warning=None
        )
    ]
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method F - Flexible Identical Goods"
    assert not any("different country of origin" in note for note in result.notes)
