"""Tests for AUDIT-007: Method D/E cascade in batch valuation."""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.batch.models import BatchJob, ConfidenceLevel, ItemStatus, ProcessedLineItem, SupportingDocContext
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.models import RegulatoryWarning, ValuationResult
from customs_assistant.valuation.cascade_review import build_valuation_cascade_review
from customs_assistant.valuation.models import ValuationInput


def _make_item(**overrides) -> ProcessedLineItem:
    defaults = dict(
        line_number=1,
        description="Test item",
        invoice_value=1000.0,
        currency="EUR",
        taric_code="8471300000",
        origin_country="US",
        quantity=10,
        unit="pcs",
    )
    defaults.update(overrides)
    return ProcessedLineItem(**defaults)


def _make_orchestrator(method: str, **extra) -> MagicMock:
    orchestrator = MagicMock()
    result = MagicMock(
        customs_value=950.0,
        transaction_value=1000.0,
        valuation_method=method,
        currency="EUR",
        duty_rate=5.0,
        duty_amount=50.0,
        notes=[],
        breakdown=None,
        fallback_reason=extra.get("fallback_reason", ""),
        next_required_method=extra.get("next_required_method"),
        missing_information=[],
        calculation_blockers=[],
        source_provenance=[],
    )
    orchestrator.calculate = AsyncMock(return_value=result)
    return orchestrator


@pytest.mark.asyncio
async def test_method_a_success():
    """Method A succeeds → method_used = 'A', status = SUCCESS."""
    valuator = BatchValuator(_make_orchestrator("Method A"))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.valuation_method_used == "Method A"
    assert result.status != ItemStatus.ERROR
    assert result.customs_value == 950.0


@pytest.mark.asyncio
async def test_reviewer_duty_amount_override_survives_batch_valuation():
    """Reviewer-entered duty amount remains final after valuation recalculates."""

    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method A - Transaction Value",
            duty_rate=Decimal("5"),
            duty_amount=Decimal("50"),
            confidence=ConfidenceLevel.HIGH,
        )
    )
    valuator = BatchValuator(orchestrator)
    item = _make_item(duty_amount=123.45, duty_amount_override=123.45)
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))

    result = await valuator.valuate_item(item, job=job)

    assert result.duty_amount == 123.45
    assert result.declaration_valuation_worksheet is not None
    assert result.declaration_valuation_worksheet.duty.overridden is True
    assert result.declaration_valuation_worksheet.duty.duty_amount == Decimal("123.45")
    assert "Reviewer override applied" in (result.duty_breakdown or "")


@pytest.mark.asyncio
async def test_method_b_success():
    """Method B succeeds → method_used = 'B', status = SUCCESS."""
    valuator = BatchValuator(_make_orchestrator("Method B"))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.valuation_method_used == "Method B"
    assert result.status != ItemStatus.ERROR
    assert result.customs_value == 950.0


@pytest.mark.asyncio
async def test_method_c_success():
    """Method C succeeds → method_used = 'C', status = SUCCESS."""
    valuator = BatchValuator(_make_orchestrator("Method C"))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.valuation_method_used == "Method C"
    assert result.status != ItemStatus.ERROR
    assert result.customs_value == 950.0


@pytest.mark.asyncio
async def test_methods_a_to_e_all_exhausted_sets_requires_input():
    """Methods A-E all fail -> status = REQUIRES_INPUT, NOT ERROR."""
    valuator = BatchValuator(_make_orchestrator(
        "Requires More Information",
        next_required_method="D",
        fallback_reason="Methods A/B/C exhausted, Method D requires resale price.",
    ))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.customs_value is None
    assert result.valuation_method_used == "Requires More Information"
    assert result.error_message is not None


@pytest.mark.asyncio
async def test_methods_a_to_e_method_e_requires_input():
    """Method E sentinel → status = REQUIRES_INPUT, NOT ERROR."""
    valuator = BatchValuator(_make_orchestrator(
        "Requires More Information",
        next_required_method="E",
        fallback_reason="Methods A/B/C exhausted, Method E requires fabrication data.",
    ))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.customs_value is None


@pytest.mark.asyncio
async def test_all_methods_fail_sets_error():
    """All methods A-F exhausted → status = ERROR."""
    valuator = BatchValuator(_make_orchestrator("Failed"))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.status == ItemStatus.ERROR
    assert result.customs_value is None
    assert result.duty_rate is None
    assert result.duty_amount is None


@pytest.mark.asyncio
async def test_duty_breakdown_includes_method():
    """Duty breakdown markdown includes the method used."""
    valuator = BatchValuator(_make_orchestrator("Method A"))
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))
    result = await valuator.valuate_item(item, job=job)
    assert result.duty_breakdown is not None
    assert "Method A" in result.duty_breakdown or "Method used" in result.duty_breakdown


@pytest.mark.asyncio
async def test_batch_valuation_blocks_missing_currency_without_default():
    """Batch valuation requires invoice currency instead of defaulting to EUR."""

    orchestrator = _make_orchestrator("Method A")
    valuator = BatchValuator(orchestrator)
    item = _make_item(currency="")
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))

    result = await valuator.valuate_item(item, job=job)

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.customs_value is None
    assert "currency" in result.missing_information
    orchestrator.calculate.assert_not_called()


@pytest.mark.asyncio
async def test_batch_valuation_final_preference_zeroes_missing_duty_rate():
    """Batch preference-eligible lines do not block on missing MFN duty."""

    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method A",
            confidence=ConfidenceLevel.HIGH,
        )
    )
    valuator = BatchValuator(orchestrator)
    item = _make_item(preference_eligible=True, preference_agreement="EU-UK TCA")
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))

    result = await valuator.valuate_item(item, job=job)

    assert result.status != ItemStatus.REQUIRES_INPUT
    assert result.customs_value == 1000.0
    assert result.duty_rate == 0.0
    assert result.duty_amount == 0.0


@pytest.mark.asyncio
async def test_batch_valuation_defaults_missing_incoterm_to_cpt_for_transport_cost():
    """Batch valuation assumes CPT when invoice transport cost exists without Incoterm."""

    orchestrator = _make_orchestrator("Method A")
    valuator = BatchValuator(orchestrator)
    item = _make_item(incoterm=None)
    job = BatchJob(
        job_id="test",
        trade_direction="import",
        invoice_date=date(2026, 5, 26),
        supporting_context=SupportingDocContext(freight_total="EUR 80.00"),
    )

    await valuator.valuate_item(item, job=job)

    val_input = orchestrator.calculate.call_args.args[0]
    assert val_input.incoterm == "CPT"
    assert val_input.freight_to_eu_border == Decimal("80.00")


@pytest.mark.asyncio
async def test_regulatory_warnings_propagate_into_batch_item_and_breakdown():
    """Regulatory warnings from valuation are preserved for review and export."""
    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("950"),
            valuation_method="Method A",
            duty_rate=Decimal("5"),
            duty_amount=Decimal("47.50"),
            regulatory_warnings=[
                RegulatoryWarning(
                    measure_type_id=552,
                    label="Anti-dumping duty",
                    regulation_oj_ref="OJ L 2023/1234",
                    manufacturer_required=True,
                )
            ],
        )
    )
    valuator = BatchValuator(orchestrator)
    item = _make_item(taric_code="7213911000")
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))

    result = await valuator.valuate_item(item, job=job)

    assert result.regulatory_warnings
    assert len(result.measure_risks) == 1
    assert result.measure_risks[0].risk_category == "add_cvd"
    assert "Anti-dumping duty" in result.regulatory_warnings[0]
    assert "manufacturer-specific review required" in result.regulatory_warnings[0]
    assert "additional TARIC code review required" in result.regulatory_warnings[0]
    assert result.manual_signoff_required is True
    assert "manufacturer" in result.missing_information
    assert "additional TARIC code" in result.missing_information
    assert result.regulatory_citations
    assert "OJ L 2023/1234" in result.regulatory_citations[0]
    assert "Taric=7213911000" in result.regulatory_citations[0]
    assert result.duty_breakdown is not None
    assert "Regulatory measures" in result.duty_breakdown


@pytest.mark.asyncio
async def test_valuation_cascade_review_propagates_into_batch_item():
    """Structured valuation cascade review is preserved for batch review UI."""
    val_input = ValuationInput(
        base_price=Decimal("1000"),
        currency="EUR",
        invoice_date=date.today(),
        incoterm="FOB",
    )
    val_result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("5"),
        duty_amount=Decimal("50"),
    )
    val_result.cascade_review = build_valuation_cascade_review(val_input, val_result)
    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(return_value=val_result)
    valuator = BatchValuator(orchestrator)
    item = _make_item()
    job = BatchJob(job_id="test", trade_direction="import", invoice_date=date(2026, 5, 26))

    result = await valuator.valuate_item(item, job=job)

    assert result.valuation_cascade_review is not None
    assert result.valuation_cascade_review.selected_method_code == "A"
    assert any(method.method_code == "A" for method in result.valuation_cascade_review.methods)
