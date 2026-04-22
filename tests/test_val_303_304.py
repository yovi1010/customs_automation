import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from decimal import Decimal
from datetime import date, timedelta

from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.core.models import (
    InvoiceAnalysis, ValuationResult, ConfidenceLevel, Item
)
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.historical_goods_models import (
    MethodBResult, HistoricalGoodRecord
)
from customs_assistant.core.config import set_config, CustomsConfig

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
    return repo

@pytest.fixture
def mock_duty_service():
    service = MagicMock()
    service.get_duty_rate = AsyncMock(return_value=5.0)
    return service

@pytest.fixture
def mock_llm_provider():
    provider = AsyncMock()
    provider.generate_json = AsyncMock()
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
async def test_val_303_commercial_level_extraction_and_passing(orchestrator, mock_llm_provider, mock_historical_repo, mock_calculator):
    # Setup: LLM returns "retail"
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "EUR",
        "invoice_date": "2024-01-01",
        "commercial_level": "retail",
        "missing_fields": []
    }
    
    # Method A fails to trigger Method B
    mock_calculator.calculate.return_value = MagicMock(reason="Not applicable") # Using simple Mock instead of MethodNotApplicable for simplicity in this test
    # Actually, orchestrator checks: if isinstance(result, ValuationResult): core_result = result
    # So let's make it not a ValuationResult
    from customs_assistant.valuation.models import MethodNotApplicable
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Fail")

    item_info = Item(description="Test", taric_code="12345678", country_of_origin="CN")
    
    # Analysis
    analysis = await orchestrator.analyze_invoice(" Invoicecontaining retail clues ")
    assert analysis.commercial_level == "retail"
    
    # Calculation
    val_input = orchestrator._create_valuation_input(analysis)
    assert val_input.commercial_level == "retail"
    
    # Mock finding a record
    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=HistoricalGoodRecord(
            taric_code="12345678", description="Match", country_of_origin="CN",
            export_date=date.today(), customs_value_eur=Decimal("1000"), quantity=Decimal("1"), unit="kg"
        ),
        adjusted_value_eur=Decimal("1000")
    )
    
    result = await orchestrator.calculate(val_input, item_info)
    
    # Verify criteria passed to repo
    args, _ = mock_historical_repo.find_identical.call_args
    criteria = args[0]
    assert criteria.commercial_level == "retail"
    assert "WARNING" not in "".join(result.notes) # Should not have commercial level warning if determined

@pytest.mark.asyncio
async def test_val_303_commercial_level_none_warning(orchestrator, mock_llm_provider, mock_historical_repo, mock_calculator):
    # Setup: LLM returns null for commercial_level
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "EUR",
        "invoice_date": "2024-01-01",
        "commercial_level": None,
        "missing_fields": []
    }
    
    from customs_assistant.valuation.models import MethodNotApplicable
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Fail")

    item_info = Item(description="Test", taric_code="12345678", country_of_origin="CN")
    
    analysis = await orchestrator.analyze_invoice(" Invoice with no clues ")
    val_input = orchestrator._create_valuation_input(analysis)
    
    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=HistoricalGoodRecord(
            taric_code="12345678", description="Match", country_of_origin="CN",
            export_date=date.today(), customs_value_eur=Decimal("1000"), quantity=Decimal("1"), unit="kg"
        ),
        adjusted_value_eur=Decimal("1000")
    )
    
    result = await orchestrator.calculate(val_input, item_info)
    
    # Verify criteria passed is None
    args, _ = mock_historical_repo.find_identical.call_args
    criteria = args[0]
    assert criteria.commercial_level is None
    
    # Verify warning is present
    assert any("Commercial level could not be determined" in note for note in result.notes)

@pytest.mark.asyncio
async def test_val_304_configurable_window(orchestrator, mock_calculator, mock_historical_repo):
    # Test custom config
    config = CustomsConfig()
    config.method_b_c_days = 45
    set_config(config)
    
    # Re-init orchestrator to pick up new config (it reads in __init__)
    orchestrator._app_config = config
    
    val_input = ValuationInput(
        base_price=Decimal("100"), currency="EUR", 
        invoice_date=date(2024, 1, 1), quantity=Decimal("1"), unit="kg"
    )
    item_info = Item(description="Test", taric_code="12345678", country_of_origin="CN")
    
    from customs_assistant.valuation.models import MethodNotApplicable
    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Fail")
    
    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=HistoricalGoodRecord(
            taric_code="12345678", description="Match", country_of_origin="CN",
            export_date=date(2024, 1, 1), customs_value_eur=Decimal("100"), quantity=Decimal("1"), unit="kg"
        ),
        adjusted_value_eur=Decimal("100")
    )
    
    result = await orchestrator.calculate(val_input, item_info)
    
    # Check window in criteria
    args, _ = mock_historical_repo.find_identical.call_args
    criteria = args[0]
    expected_start = date(2024, 1, 1) - timedelta(days=45)
    expected_end = date(2024, 1, 1) + timedelta(days=45)
    assert criteria.export_date_start == expected_start
    assert criteria.export_date_end == expected_end
    
    # Check note
    assert any("Method B/C search window used: ±45 days" in note for note in result.notes)
