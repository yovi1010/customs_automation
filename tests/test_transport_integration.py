"""
Tests for Layer 3: Transport data integration across the pipeline.

Tests orchestrator.apply_transport_data, calculate_from_reconciliation,
and BatchValuator transport merging.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.models import (
    ConfidenceLevel,
    InvoiceAnalysis,
    ValuationResult,
)
from customs_assistant.valuation.freight_policy import UNSPLIT_FREIGHT_ASSUMPTION_CODE
from customs_assistant.valuation.models import (
    TransportInvoiceExtraction,
    TransportLeg,
    ValuationInput,
)
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def _review_assumption_codes(val_input: ValuationInput) -> set[str]:
    """Return structured review-required assumption codes from valuation input."""

    codes = getattr(val_input, "review_required_assumptions", None)
    assert codes is not None, "ValuationInput must expose review_required_assumptions"
    return {str(code) for code in codes}


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def orchestrator():
    """Orchestrator with mocked dependencies."""
    calc = MagicMock()
    # Default: calculator returns a valid result
    calc.calculate.return_value = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1200"),
        valuation_method="Method A - Transaction Value",
        notes=[],
    )
    calc.currency_service = MagicMock()

    repo = MagicMock()
    repo.find_identical = AsyncMock(return_value=None)
    repo.find_similar = AsyncMock(return_value=None)

    duty = MagicMock()
    duty.get_duty_rate = AsyncMock(return_value=5.0)
    duty.check_declarable = AsyncMock(return_value=True)

    return ValuationOrchestrator(
        calculator=calc,
        historical_repo=repo,
        duty_service=duty,
        llm_provider=MagicMock(),
    )


@pytest.fixture
def base_val_input():
    return ValuationInput(
        base_price=Decimal("10000"),
        currency="EUR",
        invoice_date=date(2024, 6, 1),
        incoterm="FOB",
    )


@pytest.fixture
def split_transport():
    """Transport extraction with a two-leg split."""
    return TransportInvoiceExtraction(
        transport_invoice_number="TR-2024-001",
        carrier_name="Maersk",
        currency="EUR",
        legs=[
            TransportLeg(
                origin="Shanghai",
                destination="Rotterdam",
                amount=Decimal("1200"),
                currency="EUR",
                is_pre_eu_entry=True,
            ),
            TransportLeg(
                origin="Rotterdam",
                destination="Munich",
                amount=Decimal("300"),
                currency="EUR",
                is_pre_eu_entry=False,
            ),
        ],
        total_amount=Decimal("1500"),
        freight_to_eu_border=Decimal("1200"),
        freight_internal_eu=Decimal("300"),

        freight_split_detected=True,
        eu_entry_point="Rotterdam",
    )


@pytest.fixture
def unsplit_transport():
    """Transport extraction with a single lump-sum freight."""
    return TransportInvoiceExtraction(
        transport_invoice_number="TR-2024-002",
        carrier_name="DHL",
        currency="EUR",
        legs=[
            TransportLeg(
                origin="Shanghai",
                destination="Munich",
                amount=Decimal("1500"),
                currency="EUR",
                is_pre_eu_entry=None,
            ),
        ],
        total_amount=Decimal("1500"),
        freight_to_eu_border=None,
        freight_internal_eu=None,

        freight_split_detected=False,
    )


# ============================================================================
# apply_transport_data tests
# ============================================================================

class TestApplyTransportData:
    def test_split_freight_populates_both_fields(self, orchestrator, base_val_input, split_transport):
        result = orchestrator.apply_transport_data(base_val_input, split_transport)
        assert result.freight_to_eu_border == Decimal("1200")
        assert result.freight_internal_eu == Decimal("300")
        assert result.freight_split_detected is True

    def test_unsplit_freight_uses_total_conservatively(self, orchestrator, base_val_input, unsplit_transport):
        result = orchestrator.apply_transport_data(base_val_input, unsplit_transport)
        assert result.freight_to_eu_border == Decimal("1500")
        assert result.freight_internal_eu is None
        assert any("No freight split detected" in w for w in result.warnings)

    def test_manual_freight_takes_precedence(self, orchestrator, base_val_input, split_transport):
        """Manually-provided freight should not be overwritten by transport data."""
        base_val_input.freight_to_eu_border = Decimal("999")
        result = orchestrator.apply_transport_data(base_val_input, split_transport)
        assert result.freight_to_eu_border == Decimal("999")  # Not overwritten

    def test_manual_internal_freight_takes_precedence(self, orchestrator, base_val_input, split_transport):
        base_val_input.freight_internal_eu = Decimal("50")
        result = orchestrator.apply_transport_data(base_val_input, split_transport)
        assert result.freight_internal_eu == Decimal("50")  # Not overwritten

    def test_empty_transport_no_changes(self, orchestrator, base_val_input):
        empty = TransportInvoiceExtraction()
        result = orchestrator.apply_transport_data(base_val_input, empty)
        assert result.freight_to_eu_border is None
        assert result.freight_internal_eu is None
        assert result.freight_split_detected is False

    def test_split_detected_flag_is_sticky(self, orchestrator, base_val_input, split_transport):
        """Once split is detected, it stays True even if input had it False."""
        base_val_input.freight_split_detected = False
        result = orchestrator.apply_transport_data(base_val_input, split_transport)
        assert result.freight_split_detected is True


class TestSharedUnsplitFreightPolicy:
    def test_split_freight_policy_preserves_pre_eu_and_intra_eu_amounts(
        self,
        orchestrator,
        base_val_input,
        split_transport,
    ):
        """Split freight must preserve border and internal-EU amounts."""

        result = orchestrator.apply_transport_data(base_val_input, split_transport)

        assert result.freight_to_eu_border == Decimal("1200")
        assert result.freight_internal_eu == Decimal("300")
        assert result.freight_split_detected is True
        assert not any("No freight split detected" in warning for warning in result.warnings)

    def test_lump_sum_freight_policy_maps_total_to_border(
        self,
        orchestrator,
        base_val_input,
        unsplit_transport,
    ):
        """Unsplit freight total is conservatively treated as border freight."""

        result = orchestrator.apply_transport_data(base_val_input, unsplit_transport)

        assert result.freight_to_eu_border == Decimal("1500")
        assert result.freight_internal_eu is None
        assert result.freight_split_detected is False

    def test_lump_sum_freight_emits_warning_and_review_required_assumption_code(
        self,
        orchestrator,
        base_val_input,
        unsplit_transport,
    ):
        """Unsplit freight must carry a structured review assumption."""

        result = orchestrator.apply_transport_data(base_val_input, unsplit_transport)

        assert any("No freight split detected" in warning for warning in result.warnings)
        assert result.requires_human_review is True
        assert UNSPLIT_FREIGHT_ASSUMPTION_CODE in _review_assumption_codes(result)
        assert UNSPLIT_FREIGHT_ASSUMPTION_CODE not in result.calculation_blockers

    @pytest.mark.asyncio
    async def test_batch_lump_sum_freight_blocks_filing_readiness_until_acknowledged(self):
        """Batch filing must require reviewer acknowledgement for lump-sum freight."""

        from customs_assistant.batch.filing_readiness import evaluate_batch_line_filing_readiness
        from customs_assistant.batch.models import BatchJob, ProcessedLineItem
        from customs_assistant.batch.valuation import BatchValuator

        class RecordingValuationEngine:
            """Valuation engine that records the input and returns a final value."""

            def __init__(self) -> None:
                self.last_input: ValuationInput | None = None

            async def calculate(
                self,
                input_data: ValuationInput,
                item_info: object,
                strict_missing_data: bool = False,
            ) -> ValuationResult:
                self.last_input = input_data
                return ValuationResult(
                    transaction_value=input_data.base_price,
                    currency=input_data.currency,
                    customs_value=input_data.base_price,
                    valuation_method="Method A - Transaction Value",
                    confidence=ConfidenceLevel.HIGH,
                    duty_rate=Decimal("0"),
                    duty_amount=Decimal("0"),
                    finality="final",
                )

        item = ProcessedLineItem(
            line_number=1,
            description="Machinery parts",
            taric_code="8479907000",
            origin_country="JP",
            invoice_value=1000.0,
            currency="EUR",
            quantity=1,
            unit="pcs",
            incoterm="DAP",
            classification_candidate_confirmed=True,
            classification_confidence=ConfidenceLevel.HIGH,
            origin_flow_status="non_preferential",
        )
        object.__setattr__(item, "origin_finality", "final")

        engine = RecordingValuationEngine()
        result = await BatchValuator(engine).valuate_item(
            item,
            job=BatchJob(
                job_id="unsplit-freight",
                trade_direction="import",
                invoice_date=date(2024, 6, 1),
                transport_data=TransportInvoiceExtraction(
                    total_amount=Decimal("1500"),
                    freight_split_detected=False,
                ).model_dump(),
            ),
            language="en",
        )

        assert engine.last_input is not None
        assert UNSPLIT_FREIGHT_ASSUMPTION_CODE in _review_assumption_codes(engine.last_input)
        readiness = evaluate_batch_line_filing_readiness(result)
        assert readiness.declaration_ready is False
        assert any(blocker.field_key == "valuation.finality" for blocker in readiness.blockers)

        object.__setattr__(
            result,
            "valuation_assumption_acknowledgements",
            [UNSPLIT_FREIGHT_ASSUMPTION_CODE],
        )
        object.__setattr__(result, "valuation_finality", "final")
        acknowledged = evaluate_batch_line_filing_readiness(result)
        assert acknowledged.declaration_ready is True

    @pytest.mark.asyncio
    async def test_transport_invoice_pipeline_preserves_existing_behavior_with_review_flag(
        self,
        orchestrator,
        unsplit_transport,
    ):
        """Reconciliation flow should still calculate while carrying review metadata."""

        analysis = InvoiceAnalysis(
            base_price=10000,
            currency="EUR",
            invoice_date="2024-06-01",
            incoterm="DAP",
            confidence=ConfidenceLevel.HIGH,
        )
        recon = MagicMock()
        recon.transport_data = unsplit_transport.model_dump()
        item = MagicMock()
        item.taric_code = "8471300000"
        item.country_of_origin = "CN"

        await orchestrator.calculate_from_reconciliation(recon, analysis, item)

        assert orchestrator.calculator.calculate.called
        val_input = orchestrator.calculator.calculate.call_args[0][0]
        assert val_input.freight_to_eu_border == Decimal("1500")
        assert val_input.freight_internal_eu is None
        assert any("No freight split detected" in warning for warning in val_input.warnings)
        assert val_input.requires_human_review is True
        assert UNSPLIT_FREIGHT_ASSUMPTION_CODE in _review_assumption_codes(val_input)


# ============================================================================
# calculate_from_reconciliation tests
# ============================================================================

class TestCalculateFromReconciliation:
    @pytest.mark.asyncio
    async def test_with_transport_data(self, orchestrator, split_transport):
        """Reconciliation result with transport data should merge it into valuation."""
        analysis = InvoiceAnalysis(
            base_price=10000,
            currency="EUR",
            invoice_date="2024-06-01",
            incoterm="FOB",
            confidence=ConfidenceLevel.HIGH,
        )
        recon = MagicMock()
        recon.transport_data = split_transport.model_dump()
        item = MagicMock()
        item.taric_code = "8471300000"
        item.country_of_origin = "CN"

        result = await orchestrator.calculate_from_reconciliation(recon, analysis, item)

        # Verify the calculator was called (meaning the pipeline ran)
        assert orchestrator.calculator.calculate.called
        # The val_input passed to calculator should have freight set
        call_args = orchestrator.calculator.calculate.call_args
        val_input = call_args[0][0]
        assert val_input.freight_to_eu_border == Decimal("1200")
        assert val_input.freight_internal_eu == Decimal("300")

    @pytest.mark.asyncio
    async def test_without_transport_data(self, orchestrator):
        """Reconciliation result without transport data should work for non-blocking Incoterms."""
        analysis = InvoiceAnalysis(
            base_price=5000,
            currency="EUR",
            invoice_date="2024-06-01",
            incoterm="DAP",
            confidence=ConfidenceLevel.HIGH,
        )
        recon = MagicMock()
        recon.transport_data = None
        item = MagicMock()
        item.taric_code = "6204430000"
        item.country_of_origin = "BD"

        result = await orchestrator.calculate_from_reconciliation(recon, analysis, item)
        assert orchestrator.calculator.calculate.called

    @pytest.mark.asyncio
    async def test_cif_without_named_place_blocks_before_calculator(self, orchestrator):
        """CIF without a named place requires human input before valuation finality."""
        analysis = InvoiceAnalysis(
            base_price=5000,
            currency="EUR",
            invoice_date="2024-06-01",
            incoterm="CIF",
            confidence=ConfidenceLevel.HIGH,
        )
        recon = MagicMock()
        recon.transport_data = None
        item = MagicMock()
        item.taric_code = "6204430000"
        item.country_of_origin = "BD"

        result = await orchestrator.calculate_from_reconciliation(recon, analysis, item)

        assert not orchestrator.calculator.calculate.called
        assert result.finality == "requires_input"
        assert "incoterm_named_place" in result.missing_information

    @pytest.mark.asyncio
    async def test_corrupt_transport_data_handled_gracefully(self, orchestrator):
        """Bad transport data should log warning but not crash."""
        analysis = InvoiceAnalysis(
            base_price=5000,
            currency="EUR",
            confidence=ConfidenceLevel.HIGH,
            invoice_date="2024-01-15",
        )
        recon = MagicMock()
        recon.transport_data = {"bad_key": "bad_value", "legs": "not_a_list"}
        item = MagicMock()
        item.taric_code = "8471300000"
        item.country_of_origin = "CN"

        # Should not raise
        result = await orchestrator.calculate_from_reconciliation(recon, analysis, item)
        assert orchestrator.calculator.calculate.called


# ============================================================================
# BatchValuator transport integration tests
# ============================================================================

class TestBatchValuatorTransport:
    @pytest.mark.asyncio
    async def test_transport_data_merged_in_batch(self):
        """BatchValuator should merge job.transport_data into ValuationInput."""
        from customs_assistant.batch.models import BatchJob, ProcessedLineItem
        from customs_assistant.batch.valuation import BatchValuator

        mock_orch = MagicMock()
        mock_orch.calculate = AsyncMock(return_value=ValuationResult(
            transaction_value=Decimal("10000"),
            currency="EUR",
            customs_value=Decimal("11200"),
            valuation_method="Method A - Transaction Value",
            notes=[],
        ))
        mock_orch.apply_transport_data = MagicMock(side_effect=lambda vi, t: vi)

        valuator = BatchValuator(valuation_orchestrator=mock_orch)

        item = ProcessedLineItem(
            line_number=1,
            description="Laptop computers",
            taric_code="8471300000",
            invoice_value=10000,
            currency="EUR",
            quantity=100,
            unit="pcs",
        )

        job = BatchJob(
            job_id="test-job",
            invoice_date=date(2024, 6, 1),
            transport_data={
                "freight_to_eu_border": "1200",
                "freight_internal_eu": "300",
                "total_amount": "1500",
                "freight_split_detected": True,
            },
        )

        result = await valuator.valuate_item(item, job=job)

        # Verify apply_transport_data was called
        assert mock_orch.apply_transport_data.called
        call_args = mock_orch.apply_transport_data.call_args
        transport_arg = call_args[0][1]
        assert isinstance(transport_arg, TransportInvoiceExtraction)
        assert transport_arg.freight_split_detected is True

    @pytest.mark.asyncio
    async def test_no_transport_data_skips_merge(self):
        """Without transport_data on job, apply_transport_data should not be called."""
        from customs_assistant.batch.models import BatchJob, ProcessedLineItem
        from customs_assistant.batch.valuation import BatchValuator

        mock_orch = MagicMock()
        mock_orch.calculate = AsyncMock(return_value=ValuationResult(
            transaction_value=Decimal("5000"),
            currency="EUR",
            customs_value=Decimal("5000"),
            valuation_method="Method A - Transaction Value",
            notes=[],
        ))
        mock_orch.apply_transport_data = MagicMock()

        valuator = BatchValuator(valuation_orchestrator=mock_orch)

        item = ProcessedLineItem(
            line_number=1,
            description="Cotton shirts",
            invoice_value=5000,
            currency="EUR",
        )

        job = BatchJob(
            job_id="test-job-2",
            invoice_date=date(2024, 6, 1),
            transport_data=None,
        )

        result = await valuator.valuate_item(item, job=job)
        assert not mock_orch.apply_transport_data.called


# ============================================================================
# End-to-end flow: transport split → preprocessor → calculator
# ============================================================================

class TestEndToEndTransportFlow:
    def test_split_freight_flows_through_preprocessor(self):
        """
        Verify the full data flow:
        TransportInvoiceExtraction → apply_transport_data → ValuationInput
        → IncotermPreprocessor.enrich → additions/deductions
        """
        from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor

        # Start with a FOB valuation input (freight not included in price)
        val_input = ValuationInput(
            base_price=Decimal("10000"),
            currency="EUR",
            invoice_date=date(2024, 6, 1),
            incoterm="FOB",
            insurance_cost=Decimal("15"),
        )

        # Apply transport data
        transport = TransportInvoiceExtraction(
            freight_to_eu_border=Decimal("1200"),
            freight_internal_eu=Decimal("300"),
            freight_split_detected=True,
        )

        orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
        # Manually set up only what apply_transport_data needs
        val_input = orch.apply_transport_data(val_input, transport)

        assert val_input.freight_to_eu_border == Decimal("1200")
        assert val_input.freight_internal_eu == Decimal("300")

        # Now run through preprocessor
        preprocessor = IncotermPreprocessor()
        enriched = preprocessor.enrich(val_input)

        # FOB: freight_to_eu_border → additions.transport_to_border
        assert enriched.additions.transport_to_border == Decimal("1200")
        # Any incoterm: freight_internal_eu → deductions.transport_internal_eu
        assert enriched.deductions.transport_internal_eu == Decimal("300")
        # Insurance provided
        assert enriched.additions.insurance == Decimal("15")

    def test_unsplit_freight_dap_flow(self):
        """
        DAP with unsplit freight: total goes to freight_to_eu_border conservatively.
        Preprocessor should NOT add it to additions (DAP includes freight in price),
        but deduction should be zero since no internal leg was identified.
        """
        from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor

        val_input = ValuationInput(
            base_price=Decimal("15000"),
            currency="EUR",
            invoice_date=date(2024, 6, 1),
            incoterm="DAP",
        )

        transport = TransportInvoiceExtraction(
            total_amount=Decimal("2000"),
            freight_split_detected=False,
        )

        orch = ValuationOrchestrator.__new__(ValuationOrchestrator)
        val_input = orch.apply_transport_data(val_input, transport)

        # Conservative: full total → freight_to_eu_border
        assert val_input.freight_to_eu_border == Decimal("2000")
        assert val_input.freight_internal_eu is None

        preprocessor = IncotermPreprocessor()
        enriched = preprocessor.enrich(val_input)

        # DAP: freight is included in the base price, so no additions
        assert enriched.additions.transport_to_border == Decimal("0")
        # No internal EU freight identified
        assert enriched.deductions.transport_internal_eu == Decimal("0")
