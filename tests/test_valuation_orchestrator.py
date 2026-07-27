from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.duty_service import DutyResult, TaricDutyMeasure
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, ValuationBreakdown, ValuationResult
from customs_assistant.valuation.historical_goods_models import HistoricalGoodRecord, MethodBResult
from customs_assistant.valuation.models import (
    ComputedValueInput,
    DeductiveValueInput,
    EUResaleData,
    MethodNotApplicable,
    TransferPricingRequiredError,
    ValuationInput,
)
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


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
    service.get_duty_rate_with_warnings = AsyncMock()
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
        llm_provider=mock_llm_provider,
    )


def test_stamp_result_sanitizes_mock_item_attributes(orchestrator):
    """Lineage stamping should not pass mock-only item attributes to hashing."""
    result = ValuationResult(
        transaction_value=Decimal("100.00"),
        currency="EUR",
        customs_value=Decimal("100.00"),
        valuation_method="Transaction Value",
    )
    input_data = ValuationInput(
        base_price=Decimal("100.00"),
        currency="EUR",
        invoice_date=date.today(),
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"

    orchestrator._stamp_result(result, input_data, item_info)

    assert result.decision_id.startswith("valuation-")


@pytest.mark.asyncio
async def test_analyze_invoice_success(orchestrator, mock_llm_provider):
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "USD",
        "invoice_date": "2023-10-27",
        "missing_fields": [],
    }

    analysis = await orchestrator.analyze_invoice("Invoice text")

    assert analysis.base_price == 1000.0
    assert analysis.currency == "USD"
    assert not analysis.missing_fields
    assert analysis.confidence == ConfidenceLevel.HIGH
    assert analysis.source_provenance
    assert analysis.source_provenance[0].source_type == "llm_extraction"
    assert analysis.source_provenance[0].field_path == "invoice_analysis"
    assert analysis.decision_id.startswith("invoice-analysis-")
    assert analysis.model_provider
    assert analysis.model_id
    assert len(analysis.prompt_sha) == 12
    assert analysis.taric_version


@pytest.mark.asyncio
async def test_analyze_invoice_missing_fields(orchestrator, mock_llm_provider):
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "USD",
        "missing_fields": ["incoterm"],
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
            total_eur=Decimal("120.0"),
        ),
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
        quantity_mismatch_warning=None,
    )

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method B - Identical Goods"
    assert result.customs_value == Decimal("110.0")
    mock_calculator.calculate.assert_called_once()
    mock_historical_repo.find_identical.assert_called_once()


@pytest.mark.asyncio
async def test_missing_country_blocks_method_b_c_lookup(orchestrator, mock_calculator, mock_historical_repo):
    """CA-P1-014: Methods B/C require same-country comparators."""

    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = None

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Reason")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    mock_historical_repo.find_identical.assert_not_called()
    mock_historical_repo.find_similar.assert_not_called()
    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "D"
    assert any("country_of_origin" in note and "REQUIRES_MORE_INFO" in note for note in result.notes)
    assert result.cascade_review is not None
    method_b = next(method for method in result.cascade_review.methods if method.method_code == "B")
    assert method_b.fallback_reason is not None
    assert "country_of_origin" in method_b.fallback_reason


@pytest.mark.asyncio
async def test_present_country_allows_method_b_c_lookup(orchestrator, mock_calculator, mock_historical_repo):
    """CA-P1-014: Present country is normalized and passed to Method B."""

    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "cn"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Reason")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    await orchestrator.calculate(input_data, item_info)

    criteria = mock_historical_repo.find_identical.call_args.args[0]
    assert criteria.country_of_origin == "CN"


@pytest.mark.asyncio
async def test_calculate_all_methods_fail(orchestrator, mock_calculator, mock_historical_repo):
    """When A/B/C fail, calculate() returns typed Method D data collection."""
    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "12345678"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Reason")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "D"
    assert "Method D" in result.fallback_reason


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
            total_eur=Decimal("100.0"),
        ),
    )

    # Duty service returns 5%
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.customs_value == Decimal("100.0")
    assert result.duty_rate == Decimal("5.0")
    assert result.duty_amount == Decimal("5.0")  # 100 * 0.05
    assert result.total_landed_cost == Decimal("105.0")

    mock_duty_service.get_duty_rate_with_warnings.assert_called_with("1234567890", "CN")


@pytest.mark.asyncio
async def test_calculate_carries_selected_taric_measure_metadata(
    orchestrator,
    mock_calculator,
    mock_duty_service,
):
    """Selected official TARIC measure metadata should reach ValuationResult."""

    input_data = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date(2026, 6, 22))
    item_info = MagicMock()
    item_info.taric_code = "3901209000"
    item_info.country_of_origin = "TR"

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
            total_eur=Decimal("100.0"),
        ),
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(
        rate=0.0,
        selected_measure=TaricDutyMeasure(
            measure_type_id=106,
            description="Customs Union Duty",
            duty_expression="0.000 %",
            duty_rate=0.0,
            regulation_id="D0142/96",
            valid_from="2006-01-01",
            valid_to="3000-01-01",
        ),
    )

    result = await orchestrator.calculate(input_data, item_info)

    assert result.duty_rate == Decimal("0.0")
    assert result.duty_measure_type_id == 106
    assert result.duty_measure_description == "Customs Union Duty"
    assert result.duty_measure_regulation_id == "D0142/96"
    assert result.landed_cost_confidence is not None
    assert any(
        "Customs Union Duty" in note
        for note in result.landed_cost_confidence.duty_rate_source.notes
    )


@pytest.mark.asyncio
async def test_calculate_normalizes_country_name_before_duty_lookup(
    orchestrator,
    mock_calculator,
    mock_duty_service,
):
    """Country names collected in chat should be converted to TARIC ISO country codes."""
    input_data = ValuationInput(base_price=Decimal("9100"), currency="CAD", invoice_date=date(2019, 6, 11))
    item_info = MagicMock()
    item_info.taric_code = "8507600048"
    item_info.country_of_origin = "Canada"

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("6986.14"),
        currency="EUR",
        customs_value=Decimal("6986.14"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.4952"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("6986.14"),
            additions_eur=Decimal("0.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("6986.14"),
        ),
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=0.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.duty_rate == Decimal("0.0")
    assert result.duty_amount == Decimal("0.000")
    assert result.total_landed_cost == Decimal("6986.140")
    mock_duty_service.get_duty_rate_with_warnings.assert_called_with("8507600048", "CA")
    assert result.landed_cost_confidence is not None
    assert result.landed_cost_confidence.duty_rate_source.origin_country == "CA"


@pytest.mark.asyncio
async def test_calculate_uses_japan_origin_for_lithium_battery_duty_lookup(
    orchestrator,
    mock_calculator,
    mock_duty_service,
):
    """CHAT-Valuation should use the current item origin when fetching duty."""

    input_data = ValuationInput(base_price=Decimal("10750"), currency="EUR", invoice_date=date(2026, 6, 12))
    item_info = MagicMock()
    item_info.taric_code = "8507600018"
    item_info.country_of_origin = "Япония"

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("10750.0"),
        currency="EUR",
        customs_value=Decimal("10750.0"),
        valuation_method="Transaction Value",
        exchange_rate_used=Decimal("1.0"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("10750.0"),
            additions_eur=Decimal("0.0"),
            deductions_eur=Decimal("0.0"),
            total_eur=Decimal("10750.0"),
        ),
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=0.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    mock_duty_service.get_duty_rate_with_warnings.assert_called_with("8507600018", "JP")
    assert result.duty_rate == Decimal("0.0")
    assert result.landed_cost_confidence is not None
    assert result.landed_cost_confidence.duty_rate_source is not None
    assert result.landed_cost_confidence.duty_rate_source.taric_code == "8507600018"
    assert result.landed_cost_confidence.duty_rate_source.origin_country == "JP"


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
            total_eur=Decimal("100.0"),
        ),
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
        base_price=Decimal("1000"), currency="EUR", invoice_date=date.today(), warnings=["Some warning"]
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
            total_eur=Decimal("1150.0"),
        ),
    )

    result = await orchestrator.calculate(input_data, item_info)

    assert any("WARNING: Some warning" in note for note in result.notes)
    # Check breakdown field instead of text note
    assert result.breakdown.additions_eur == Decimal("150.0")


@pytest.mark.asyncio
async def test_calculate_method_f_manual_override(orchestrator, mock_calculator, mock_historical_repo):
    """Method F manual override works when called directly via calculate_method_f."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="USD",
        invoice_date=date.today(),
        manual_customs_value=Decimal("950"),
        manual_method_details="Agreed value",
    )
    item_info = MagicMock()

    # Method F is called directly (after D/E are declined by user)
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate_method_f(input_data, item_info)

    assert result.valuation_method == "Method F - Manual Override"
    assert result.customs_value == Decimal("950")
    assert any("Manual override applied: Agreed value" in note for note in result.notes)


@pytest.mark.asyncio
async def test_calculate_method_f_flexible_b(orchestrator, mock_calculator, mock_historical_repo):
    """Method F flexible B works when called directly via calculate_method_f."""
    input_data = ValuationInput(base_price=Decimal("1000"), currency="EUR", invoice_date=date.today(), unit="kg")
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "CN"

    # No manual override — let it fall through to flexible B
    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=HistoricalGoodRecord(
            taric_code="12345678",
            description="Flexible match",
            country_of_origin="US",
            customs_value_eur=Decimal("1100"),
            quantity=Decimal("100"),
            unit="kg",
        ),
        adjusted_value_eur=Decimal("1100"),
        quantity_mismatch_warning=None,
    )
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate_method_f(input_data, item_info)

    assert result.valuation_method == "Method F - Flexible Identical Goods"
    assert result.customs_value == Decimal("1100")
    assert any("Flexible application" in note for note in result.notes)
    # Record origin (US) differs from item origin (CN) — must warn
    assert any("different country of origin" in note for note in result.notes)
    assert any("Human validation required" in note for note in result.notes)

    # Verify the call used flexible criteria (country_of_origin=None)
    call_args = mock_historical_repo.find_identical.call_args_list[0][0][0]
    assert call_args.country_of_origin is None
    assert (call_args.export_date_end - call_args.export_date_start).days >= 360


@pytest.mark.asyncio
async def test_calculate_method_f_same_origin_no_warning(orchestrator, mock_calculator, mock_historical_repo):
    """When Method F matches a record from the SAME country, no origin mismatch warning."""
    input_data = ValuationInput(base_price=Decimal("1000"), currency="EUR", invoice_date=date.today(), unit="kg")
    item_info = MagicMock()
    item_info.taric_code = "12345678"
    item_info.country_of_origin = "CN"

    mock_historical_repo.find_identical.return_value = MethodBResult(
        matched_record=HistoricalGoodRecord(
            taric_code="12345678",
            description="Same-origin match",
            country_of_origin="CN",  # Same as item
            customs_value_eur=Decimal("1100"),
            quantity=Decimal("100"),
            unit="kg",
        ),
        adjusted_value_eur=Decimal("1100"),
        quantity_mismatch_warning=None,
    )
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate_method_f(input_data, item_info)

    assert result.valuation_method == "Method F - Flexible Identical Goods"
    assert not any("different country of origin" in note for note in result.notes)


# ============================================================================
# VAL-201: Method D (Deductive Value) and Method E (Computed Value)
# ============================================================================


@pytest.mark.asyncio
async def test_calculate_method_d_basic(orchestrator, mock_duty_service):
    """Method D: Resale price - commissions - transport - insurance - duties."""
    val_input = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(unit_price=Decimal("300"), quantity_sold=Decimal("10"), sale_date=date.today()),
            EUResaleData(unit_price=Decimal("250"), quantity_sold=Decimal("2"), sale_date=date.today()),
        ],
        commissions=Decimal("30"),
        transport_internal_eu=Decimal("15"),
        insurance_internal_eu=Decimal("5"),
        import_duties_taxes=Decimal("25"),
        currency="EUR",
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    assert result.valuation_method == "Method D - Deductive Value"
    # 300 - 30 - 15 - 5 - 25 = 225
    assert result.customs_value == Decimal("225")
    assert result.breakdown is not None
    assert result.breakdown.base_eur == Decimal("300")
    assert result.breakdown.deductions_eur == Decimal("75")
    assert result.breakdown.total_eur == Decimal("225")


@pytest.mark.asyncio
async def test_calculate_method_d_negative_value(orchestrator):
    """Method D with deductions exceeding resale price returns failure."""
    val_input = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(unit_price=Decimal("100"), quantity_sold=Decimal("10"), sale_date=date.today()),
            EUResaleData(unit_price=Decimal("90"), quantity_sold=Decimal("2"), sale_date=date.today()),
        ],
        commissions=Decimal("200"),  # Exceeds resale price
        currency="EUR",
    )
    item_info = MagicMock()

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    assert result.valuation_method == "Failed"
    assert "negative" in result.fallback_reason.lower()


@pytest.mark.asyncio
async def test_calculate_method_e_basic(orchestrator, mock_duty_service):
    """Method E: Materials + Fabrication + Profit + Transport + Insurance."""
    val_input = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    computed_input = ComputedValueInput(
        cost_of_materials=Decimal("150"),
        cost_of_fabrication=Decimal("50"),
        profit_general_expenses=Decimal("30"),
        transport_to_eu_border=Decimal("20"),
        insurance_to_eu_border=Decimal("3"),
        currency="EUR",
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate_method_e(val_input, computed_input, item_info)

    assert result.valuation_method == "Method E - Computed Value"
    # 150 + 50 + 30 + 20 + 3 = 253
    assert result.customs_value == Decimal("253")
    assert result.breakdown is not None
    assert result.breakdown.base_eur == Decimal("200")  # materials + fabrication
    assert result.breakdown.additions_eur == Decimal("53")  # profit + transport + insurance
    assert result.breakdown.total_eur == Decimal("253")


@pytest.mark.asyncio
async def test_calculate_method_e_pct_profit(orchestrator, mock_duty_service):
    """Method E with percentage-based profit & general expenses."""
    val_input = ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date.today())
    computed_input = ComputedValueInput(
        cost_of_materials=Decimal("100"),
        cost_of_fabrication=Decimal("50"),
        profit_general_expenses=Decimal("0"),
        profit_general_expenses_pct=Decimal("10"),  # 10% of (100+50) = 15
        transport_to_eu_border=Decimal("0"),
        insurance_to_eu_border=Decimal("0"),
        currency="EUR",
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate_method_e(val_input, computed_input, item_info)

    assert result.valuation_method == "Method E - Computed Value"
    # 100 + 50 + 15 + 0 + 0 = 165
    assert result.customs_value == Decimal("165")


# ============================================================================
# VAL-202: Method D/E Reversal (UCC Art. 74(1))
# ============================================================================


@pytest.mark.asyncio
async def test_reverse_d_e_returns_e_sentinel(orchestrator, mock_calculator, mock_historical_repo):
    """With reverse_d_e=True, calculate() requests typed Method E data."""
    input_data = ValuationInput(
        base_price=Decimal("100"),
        currency="EUR",
        invoice_date=date.today(),
        reverse_d_e=True,
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "E"
    assert result.finality == "requires_input"
    assert "method_e_data" in result.missing_information
    assert "UCC Article 74(1)" in result.fallback_reason or any("UCC Art. 74(1)" in note for note in result.notes)


@pytest.mark.asyncio
async def test_standard_order_returns_d_sentinel(orchestrator, mock_calculator, mock_historical_repo):
    """With reverse_d_e=False (default), calculate() requests typed Method D data."""
    input_data = ValuationInput(
        base_price=Decimal("100"),
        currency="EUR",
        invoice_date=date.today(),
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "D"
    assert result.finality == "requires_input"
    assert "method_d_data" in result.missing_information


@pytest.mark.asyncio
async def test_fca_missing_freight_preserves_transaction_value_as_provisional_base(
    orchestrator,
) -> None:
    """Missing Article 71 additions must not be rendered as a zero customs value."""

    input_data = ValuationInput(
        base_price=Decimal("20250.00"),
        currency="EUR",
        invoice_date=date(2024, 3, 11),
        incoterm="FCA",
        incoterm_named_place="ISTANBUL",
        valuation_execution_mode="batch_filing",
    )
    item_info = MagicMock()
    item_info.taric_code = "3904100080"

    result = await orchestrator.calculate(input_data, item_info)

    assert result.finality == "requires_input"
    assert result.customs_value == Decimal("0")
    assert result.provisional_customs_value == Decimal("20250.00")
    assert result.transaction_value == Decimal("20250.00")
    assert "freight_to_eu_border" in result.missing_information


@pytest.mark.asyncio
async def test_reverse_d_e_log_note(orchestrator, mock_calculator, mock_historical_repo):
    """Reversal request is logged in result notes."""
    input_data = ValuationInput(
        base_price=Decimal("100"),
        currency="EUR",
        invoice_date=date.today(),
        reverse_d_e=True,
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"

    mock_calculator.calculate.return_value = MethodNotApplicable(reason="Failed")
    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate(input_data, item_info)

    assert any("E applied before D" in note and "UCC Art. 74(1)" in note for note in result.notes)


@pytest.mark.asyncio
async def test_method_d_extraction_carries_source_provenance(orchestrator, mock_llm_provider):
    """LLM-extracted Method D manual facts are tagged with provenance."""

    mock_llm_provider.generate_json.return_value = {
        "eu_unit_selling_price": 300,
        "commissions": 10,
        "transport_internal_eu": 5,
        "insurance_internal_eu": 2,
        "import_duties_taxes": 20,
        "currency": "EUR",
    }

    result = await orchestrator.extract_method_d_data("EU resale price 300 EUR, commissions 10 EUR.")

    assert result.source_provenance
    assert result.source_provenance[0].source_type == "llm_extraction"
    assert result.source_provenance[0].field_path == "valuation.method_d"
    assert result.decision_id.startswith("method-d-extraction-")
    assert result.model_provider
    assert result.model_id
    assert len(result.prompt_sha) == 12
    assert result.taric_version


@pytest.mark.asyncio
async def test_method_e_extraction_carries_source_provenance(orchestrator, mock_llm_provider):
    """LLM-extracted Method E manual facts are tagged with provenance."""

    mock_llm_provider.generate_json.return_value = {
        "cost_of_materials": 100,
        "cost_of_fabrication": 50,
        "profit_general_expenses": 15,
        "transport_to_eu_border": 20,
        "insurance_to_eu_border": 5,
        "currency": "EUR",
    }

    result = await orchestrator.extract_method_e_data("Materials 100, fabrication 50, profit 15.")

    assert result.source_provenance
    assert result.source_provenance[0].source_type == "llm_extraction"
    assert result.source_provenance[0].field_path == "valuation.method_e"
    assert result.decision_id.startswith("method-e-extraction-")
    assert result.model_provider
    assert result.model_id
    assert len(result.prompt_sha) == 12
    assert result.taric_version


# ============================================================================
# Method F via calculate_method_f()
# ============================================================================


@pytest.mark.asyncio
async def test_calculate_method_f_all_fail(orchestrator, mock_historical_repo):
    """When all Method F priorities fail, returns 'Failed' result."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
    )
    item_info = MagicMock()
    item_info.taric_code = "12345678"

    mock_historical_repo.find_identical.return_value = None
    mock_historical_repo.find_similar.return_value = None

    result = await orchestrator.calculate_method_f(input_data, item_info)

    assert result.valuation_method == "Failed"
    assert "All valuation methods" in result.fallback_reason


# ============================================================================
# VAL-301: DDP duty/tax deduction (Art. 72(e))
# ============================================================================


@pytest.mark.asyncio
async def test_ddp_without_deduction_adds_low_confidence_warning(orchestrator, mock_calculator, mock_duty_service):
    """VAL-301: DDP without reverse inputs returns a strict requires-input result."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Transaction Value",
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.finality == "requires_input"
    assert result.valuation_method == "Method A - DDP Requires More Info"
    assert "ddp_price_includes_import_vat" in result.missing_information
    assert any("DDP term detected" in note and "Art. 72(e)" in note for note in result.notes)


@pytest.mark.asyncio
async def test_ddp_with_deduction_no_low_confidence_warning(orchestrator, mock_calculator, mock_duty_service):
    """VAL-301: DDP with eu_duties_taxes provided does NOT lower confidence."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
    )
    input_data.deductions.eu_duties_taxes = Decimal("80.00")
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("920"),
        valuation_method="Transaction Value",
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert not any("DDP term detected" in note and "Confidence level is LOW" in note for note in result.notes)
    assert result.confidence != ConfidenceLevel.LOW


@pytest.mark.asyncio
async def test_ddp_reverse_formula_deducts_duty_and_vat(orchestrator, mock_duty_service):
    """CA-P1-015: DDP 1200 with 12% duty and 20% VAT reverses to 892.86."""

    input_data = ValuationInput(
        base_price=Decimal("1200.00"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
        ddp_price_includes_import_vat=True,
        import_vat_rate=Decimal("20"),
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=12.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.customs_value == Decimal("892.86")
    assert result.duty_rate == Decimal("12.0")
    assert result.duty_amount == Decimal("107.14")
    assert result.valuation_method == "Method A - Transaction Value (DDP reverse calculation)"
    assert any("1200.00 / ((1 + 12.0% duty) * (1 + 20% VAT))" in note for note in result.notes)


@pytest.mark.asyncio
async def test_ddp_reverse_requires_vat_confirmation(orchestrator):
    """CA-P1-015: DDP without VAT inclusion facts requests more information."""

    input_data = ValuationInput(
        base_price=Decimal("1200.00"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method A - DDP Requires More Info"
    assert result.confidence == ConfidenceLevel.LOW
    assert "ddp_price_includes_import_vat" in (result.notes[1])


@pytest.mark.asyncio
async def test_ddp_reverse_zero_duty_with_vat(orchestrator, mock_duty_service):
    """CA-P1-015: DDP reverse formula handles zero duty."""

    input_data = ValuationInput(
        base_price=Decimal("1200.00"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
        ddp_price_includes_import_vat=True,
        import_vat_rate=Decimal("20"),
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=0.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.customs_value == Decimal("1000.00")
    assert result.duty_amount == Decimal("0.00")


@pytest.mark.asyncio
async def test_ddp_reverse_duty_without_vat(orchestrator, mock_duty_service):
    """CA-P1-015: VAT is not deducted when DDP facts say import VAT is excluded."""

    input_data = ValuationInput(
        base_price=Decimal("1120.00"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
        ddp_price_includes_import_vat=False,
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=12.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.customs_value == Decimal("1000.00")
    assert any("without VAT deduction" in note for note in result.notes)


@pytest.mark.asyncio
async def test_ddp_compound_duty_triggers_review(orchestrator, mock_duty_service):
    """CA-P1-015: Non-ad-valorem DDP duty expressions require review."""

    input_data = ValuationInput(
        base_price=Decimal("1200.00"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="DDP",
        ddp_price_includes_import_vat=True,
        import_vat_rate=Decimal("20"),
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=-1.0, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.valuation_method == "Method A - DDP Requires More Info"
    assert "specific or compound" in (result.fallback_reason or "")


# ============================================================================
# VAL-302: Transfer pricing burden shifted to user
# ============================================================================


@pytest.mark.asyncio
async def test_collect_missing_data_raises_transfer_pricing_error_when_related(orchestrator, mock_llm_provider):
    """VAL-302: TransferPricingRequiredError is raised (not swallowed) when LLM confirms a relationship exists."""
    analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        invoice_date="2024-01-01",
        is_related_party=True,
        confidence=ConfidenceLevel.MEDIUM,
    )
    mock_llm_provider.generate_json.return_value = {
        "base_price": 1000.0,
        "currency": "EUR",
        "invoice_date": "2024-01-01",
        "is_related_party": True,
    }
    orchestrator.llm_provider.generate_json = AsyncMock(
        return_value={
            "base_price": 1000.0,
            "currency": "EUR",
            "invoice_date": "2024-01-01",
            "is_related_party": True,
        }
    )
    orchestrator.assess_relationship_justification = AsyncMock(
        return_value={
            "is_related": True,
            "confidence": "high",
            "relationship_type": "subsidiary",
            "reasoning": "Buyer is a wholly-owned subsidiary of the seller.",
        }
    )

    with pytest.raises(TransferPricingRequiredError) as exc_info:
        await orchestrator.collect_missing_data(analysis, "We are a subsidiary of the seller.")

    assert "transfer pricing" in str(exc_info.value).lower()
    assert exc_info.value.valuation_input is not None
    assert exc_info.value.valuation_input.buyer_seller_related is True
    assert exc_info.value.valuation_input.relationship_justified is False


@pytest.mark.asyncio
async def test_collect_missing_data_no_error_when_llm_determines_not_related(orchestrator, mock_llm_provider):
    """VAL-302: No error raised when LLM determines parties are not actually related."""
    analysis = InvoiceAnalysis(
        base_price=500.0,
        currency="EUR",
        invoice_date="2024-01-01",
        is_related_party=True,
        confidence=ConfidenceLevel.MEDIUM,
    )
    orchestrator.llm_provider.generate_json = AsyncMock(
        return_value={
            "base_price": 500.0,
            "currency": "EUR",
            "invoice_date": "2024-01-01",
            "is_related_party": True,
        }
    )
    orchestrator.assess_relationship_justification = AsyncMock(
        return_value={
            "is_related": False,
            "confidence": "high",
            "relationship_type": "none",
            "reasoning": "Parties are independent arm's-length traders.",
        }
    )

    val_input = await orchestrator.collect_missing_data(analysis, "We have no corporate link.")

    assert val_input.relationship_justified is True
    assert any("not related" in w.lower() for w in val_input.warnings)


@pytest.mark.asyncio
async def test_relationship_assessment_prompt_no_price_influence_fields(orchestrator):
    """VAL-302: assess_relationship_justification no longer returns influence_on_price or method_1_applicable."""
    orchestrator.llm_provider.generate_json = AsyncMock(
        return_value={
            "is_related": True,
            "confidence": "high",
            "relationship_type": "parent-subsidiary",
            "reasoning": "Shared directors confirmed.",
        }
    )

    result = await orchestrator.assess_relationship_justification("We share the same board of directors.")

    assert "influence_on_price" not in result
    assert "method_1_applicable" not in result
    assert "is_related" in result
    assert "relationship_type" in result


# ============================================================================
# VAL-107: Origin mismatch warning when item origin is unknown
# ============================================================================


def test_append_origin_mismatch_warning_when_item_origin_is_none():
    """VAL-107: warns when Method F matched a record but item origin is unknown."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = MagicMock()
    item.country_of_origin = None
    record = MagicMock()
    record.country_of_origin = "CN"

    orch._append_origin_mismatch_warning(result, record, item)

    assert any("unknown" in note.lower() and "audit risk" in note.lower() for note in result.notes)


def test_append_origin_mismatch_warning_when_origins_differ():
    """VAL-107: existing cross-origin mismatch warning still works."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = MagicMock()
    item.country_of_origin = "US"
    record = MagicMock()
    record.country_of_origin = "CN"

    orch._append_origin_mismatch_warning(result, record, item)

    assert any("different country of origin" in note.lower() for note in result.notes)


def test_append_origin_mismatch_warning_no_warning_when_match():
    """VAL-107: no warning when origins match."""
    orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method F - Flexible Identical Goods",
        notes=[],
    )
    item = MagicMock()
    item.country_of_origin = "CN"
    record = MagicMock()
    record.country_of_origin = "CN"

    orch._append_origin_mismatch_warning(result, record, item)

    assert len(result.notes) == 0


# ============================================================================
# VAL-108: Confidence set to LOW when base price manually provided
# ============================================================================


@pytest.mark.asyncio
async def test_confidence_low_when_price_manually_provided(orchestrator, mock_calculator, mock_duty_service):
    """VAL-108: confidence field is set to LOW, not just mentioned in a note."""
    input_data = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
    )
    input_data.requires_human_review = True
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    mock_calculator.calculate.return_value = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Transaction Value",
    )
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=None, warnings=[])

    result = await orchestrator.calculate(input_data, item_info)

    assert result.confidence == ConfidenceLevel.LOW
    assert any("manually provided" in note.lower() for note in result.notes)


# ============================================================================
# VAL-109: Specific/compound duty semantics
# ============================================================================


@pytest.mark.asyncio
async def test_specific_duty_sets_total_landed_cost_none(orchestrator, mock_duty_service):
    """VAL-109: duty_rate -1.0 → total_landed_cost=None, duty_amount=None."""
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("5000"),
        valuation_method="Method A - Transaction Value",
        notes=[],
    )
    item_info = MagicMock()
    item_info.taric_code = "0201100020"
    item_info.country_of_origin = "US"

    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=-1.0, warnings=[])

    enriched = await orchestrator._enrich_with_duty(result, item_info)

    assert enriched.total_landed_cost is None
    assert enriched.duty_amount is None
    assert enriched.duty_rate == Decimal("-1")
    assert any("specific" in note.lower() for note in enriched.notes)


@pytest.mark.asyncio
async def test_method_d_selects_greatest_aggregate_quantity(orchestrator, mock_duty_service):
    """CA-P1-016: Method D selects the price level with greatest aggregate quantity."""

    val_input = ValuationInput(base_price=Decimal("0"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(
                unit_price=Decimal("120"),
                quantity_sold=Decimal("10"),
                sale_date=date(2026, 5, 1),
                commercial_level="retail",
            ),
            EUResaleData(
                unit_price=Decimal("100"),
                quantity_sold=Decimal("40"),
                sale_date=date(2026, 5, 2),
                commercial_level="retail",
            ),
            EUResaleData(
                unit_price=Decimal("95"),
                quantity_sold=Decimal("5"),
                sale_date=date(2026, 5, 3),
                commercial_level="retail",
            ),
        ],
        commissions=Decimal("5"),
        transport_internal_eu=Decimal("3"),
        insurance_internal_eu=Decimal("2"),
        import_duties_taxes=Decimal("10"),
    )

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    assert result.valuation_method == "Method D - Deductive Value"
    assert result.customs_value == Decimal("80")
    assert result.cascade_review is not None
    manual_d = next(manual for manual in result.cascade_review.manual_inputs if manual.method_code == "D")
    assert any(row["selected"] is True and row["unit_price"] == "100" for row in manual_d.calculation_table)


@pytest.mark.asyncio
async def test_method_d_tie_break_selects_lowest_price(orchestrator, mock_duty_service):
    """CA-P1-016: Method D tie-break behavior is deterministic and conservative."""

    val_input = ValuationInput(base_price=Decimal("0"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=0.0, warnings=[])
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(unit_price=Decimal("120"), quantity_sold=Decimal("10"), sale_date=date(2026, 5, 1)),
            EUResaleData(unit_price=Decimal("100"), quantity_sold=Decimal("10"), sale_date=date(2026, 5, 2)),
        ],
    )

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    assert result.customs_value == Decimal("100")
    assert any("Tie-break applied" in note for note in result.notes)


@pytest.mark.asyncio
async def test_method_d_excludes_related_buyer_sales(orchestrator, mock_duty_service):
    """CA-P1-016: Related-buyer sales are excluded from aggregate quantity."""

    val_input = ValuationInput(base_price=Decimal("0"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"
    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=0.0, warnings=[])
    deductive_input = DeductiveValueInput(
        resale_data=[
            EUResaleData(
                unit_price=Decimal("80"), quantity_sold=Decimal("100"), sale_date=date(2026, 5, 1), buyer_related=True
            ),
            EUResaleData(
                unit_price=Decimal("110"), quantity_sold=Decimal("10"), sale_date=date(2026, 5, 2), buyer_related=False
            ),
        ],
    )

    result = await orchestrator.calculate_method_d(val_input, deductive_input, item_info)

    assert result.customs_value == Decimal("110")
    manual_d = next(manual for manual in result.cascade_review.manual_inputs if manual.method_code == "D")
    assert not any(row["unit_price"] == "80" for row in manual_d.calculation_table)


@pytest.mark.asyncio
async def test_method_d_single_unqualified_price_requires_more_info(orchestrator):
    """CA-P1-016: A bare EU resale price is not accepted for Method D."""

    val_input = ValuationInput(base_price=Decimal("0"), currency="EUR", invoice_date=date.today())
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    result = await orchestrator.calculate_method_d(
        val_input,
        DeductiveValueInput(eu_unit_selling_price=Decimal("300")),
        item_info,
    )

    assert result.valuation_method == "Requires More Information"
    assert result.next_required_method == "D"
    assert "REQUIRES_MORE_INFO" in (result.fallback_reason or "")


@pytest.mark.asyncio
async def test_ad_valorem_duty_calculates_total_landed_cost(orchestrator, mock_duty_service):
    """VAL-109: normal ad-valorem duty still produces valid landed cost."""
    result = ValuationResult(
        transaction_value=Decimal("0"),
        currency="EUR",
        customs_value=Decimal("5000"),
        valuation_method="Method A - Transaction Value",
        notes=[],
    )
    item_info = MagicMock()
    item_info.taric_code = "1234567890"
    item_info.country_of_origin = "CN"

    mock_duty_service.get_duty_rate_with_warnings.return_value = DutyResult(rate=5.0, warnings=[])

    enriched = await orchestrator._enrich_with_duty(result, item_info)

    assert enriched.total_landed_cost == Decimal("5250")
    assert enriched.duty_amount == Decimal("250")
