"""
MVP-202: Multi-line freight & insurance apportionment (by weight, fallback to value).

Tests that apportionment distributes costs across line items per UCC IA Art. 138
and records the method in the audit trail.
"""

from decimal import Decimal

import pytest

from customs_assistant.core.models import (
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.valuation.apportionment import (
    ApportionmentLine,
    allocate_largest_remainder,
    apportion_auto,
    apportion_by_value,
    apportion_by_weight,
)
from customs_assistant.valuation.models import (
    Additions,
    Deductions,
    LineItemApportionment,
    ValuationInput,
)

# ============================================================================
# apportion_by_weight
# ============================================================================


class TestApportionByWeight:
    """Tests for weight-based apportionment."""

    def test_three_lines_by_weight_sums_to_total(self):
        """Three line items with different weights: shares must sum exactly to total."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("5000")),
            ApportionmentLine(gross_weight=Decimal("300"), line_value=Decimal("15000")),
            ApportionmentLine(gross_weight=Decimal("600"), line_value=Decimal("30000")),
        ]
        total_freight = Decimal("1000.00")

        shares = apportion_by_weight(lines, total_freight)

        assert len(shares) == 3
        assert sum(shares) == total_freight
        # Line 3 (600/1000 = 60%) should get the largest share
        assert shares[2] > shares[1] > shares[0]

    def test_equal_weights_produce_equal_shares(self):
        """Equal weights should produce equal shares."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("100")),
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("200")),
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("300")),
        ]
        total = Decimal("300.00")

        shares = apportion_by_weight(lines, total)

        assert sum(shares) == total
        # All shares should be equal (100.00 each)
        assert shares[0] == shares[1] == shares[2] == Decimal("100.00")

    def test_single_line_gets_full_amount(self):
        """One line item gets the entire amount."""
        lines = [ApportionmentLine(gross_weight=Decimal("500"), line_value=Decimal("5000"))]
        total = Decimal("250.00")

        shares = apportion_by_weight(lines, total)

        assert len(shares) == 1
        assert shares[0] == Decimal("250.00")

    def test_raises_on_missing_weight(self):
        """Lines without gross_weight should raise ValueError."""
        lines = [
            ApportionmentLine(gross_weight=None, line_value=Decimal("5000")),
            ApportionmentLine(gross_weight=Decimal("300"), line_value=Decimal("15000")),
        ]

        with pytest.raises(ValueError, match="no gross_weight"):
            apportion_by_weight(lines, Decimal("1000"))

    def test_raises_on_negative_weight(self):
        """Negative weight should raise ValueError."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("-10"), line_value=Decimal("5000")),
        ]

        with pytest.raises(ValueError, match="negative"):
            apportion_by_weight(lines, Decimal("1000"))

    def test_zero_total_weight_raises(self):
        """Zero total weight should raise ValueError."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("0"), line_value=Decimal("5000")),
        ]

        with pytest.raises(ValueError, match="zero or negative"):
            apportion_by_weight(lines, Decimal("1000"))

    def test_empty_lines_returns_empty(self):
        """Empty line list should return empty list."""
        assert apportion_by_weight([], Decimal("1000")) == []


# ============================================================================
# apportion_by_value
# ============================================================================


class TestApportionByValue:
    """Tests for value-based apportionment."""

    def test_falls_back_to_value_when_weights_missing(self):
        """When weights are not available, value apportionment should work."""
        lines = [
            ApportionmentLine(gross_weight=None, line_value=Decimal("5000")),
            ApportionmentLine(gross_weight=None, line_value=Decimal("15000")),
            ApportionmentLine(gross_weight=None, line_value=Decimal("30000")),
        ]
        total_freight = Decimal("1000.00")

        shares = apportion_by_value(lines, total_freight)

        assert len(shares) == 3
        assert sum(shares) == total_freight
        # Line 3 (30000/50000 = 60%) should get the largest share
        assert shares[2] > shares[1] > shares[0]

    def test_value_proportional_shares(self):
        """Shares should be proportional to line values."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("1"), line_value=Decimal("100")),
            ApportionmentLine(gross_weight=Decimal("1"), line_value=Decimal("300")),
        ]
        total = Decimal("400.00")

        shares = apportion_by_value(lines, total)

        assert sum(shares) == total
        # 100/400 = 100, 300/400 = 300
        assert shares[0] == Decimal("100.00")
        assert shares[1] == Decimal("300.00")


class TestLargestRemainderAllocator:
    """Tests for exact-cent largest-remainder allocation."""

    def test_three_lines_split_one_hundred_exactly(self):
        """CA-P1-017: Three equal shares of 100 EUR reconcile to the cent."""

        shares = allocate_largest_remainder(
            [Decimal("1"), Decimal("1"), Decimal("1")],
            Decimal("100.00"),
        )

        assert shares == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]
        assert sum(shares) == Decimal("100.00")

    def test_many_lines_repeating_decimals_reconcile(self):
        """CA-P1-017: Many repeating decimal shares still sum to total."""

        basis = [Decimal(str(index + 1)) for index in range(17)]
        allocations = allocate_largest_remainder(basis, Decimal("1234.56"))

        assert sum(allocations) == Decimal("1234.56")
        assert len(allocations) == len(basis)

    def test_zero_value_lines_receive_zero_when_positive_basis_exists(self):
        """CA-P1-017: Zero-value lines do not receive component allocations."""

        allocations = allocate_largest_remainder(
            [Decimal("0"), Decimal("10"), Decimal("30")],
            Decimal("100.00"),
        )

        assert allocations[0] == Decimal("0.00")
        assert sum(allocations) == Decimal("100.00")

    def test_randomized_allocations_reconcile(self):
        """CA-P1-017: Property-style random component allocations reconcile."""

        import random

        rng = random.Random(57017)
        for _case in range(100):
            line_count = rng.randint(1, 40)
            basis = [Decimal(str(rng.randint(0, 10000))) for _line in range(line_count)]
            if sum(basis, Decimal("0")) <= 0:
                basis[0] = Decimal("1")
            total = Decimal(str(rng.randint(0, 100000))) / Decimal("100")

            allocations = allocate_largest_remainder(basis, total)

            assert sum(allocations) == total.quantize(Decimal("0.01"))


# ============================================================================
# apportion_auto
# ============================================================================


class TestApportionAuto:
    """Tests for automatic method selection."""

    def test_prefers_weight_when_available(self):
        """When all lines have weight, apportion_auto should use weight."""
        lines = [
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("5000")),
            ApportionmentLine(gross_weight=Decimal("300"), line_value=Decimal("15000")),
        ]
        total = Decimal("800.00")

        shares, method = apportion_auto(lines, total)

        assert method == "weight"
        assert sum(shares) == total

    def test_falls_back_to_value(self):
        """When some lines lack weight, apportion_auto should fall back to value."""
        lines = [
            ApportionmentLine(gross_weight=None, line_value=Decimal("5000")),
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("15000")),
        ]
        total = Decimal("800.00")

        shares, method = apportion_auto(lines, total)

        assert method == "value"
        assert sum(shares) == total

    def test_raises_when_both_missing(self):
        """When some lines lack both weight and value, should raise."""
        lines = [
            ApportionmentLine(gross_weight=None, line_value=None),
            ApportionmentLine(gross_weight=Decimal("100"), line_value=Decimal("15000")),
        ]

        with pytest.raises(ValueError, match="Cannot apportion"):
            apportion_auto(lines, Decimal("800"))


# ============================================================================
# Audit trail (ValuationStep with category "apportionment_method")
# ============================================================================


class TestAuditStepRecordsMethod:
    """Tests that the apportionment method is recorded in the audit trail.

    The orchestrator must insert a ValuationStep of category
    'apportionment_method' into core_result.breakdown.steps when
    multi-line apportionment is applied.
    """

    def test_audit_step_records_method(self):
        """
        When apportionment is applied, the audit trail should include a
        ValuationStep of category 'apportionment_method'.
        """
        step = ValuationStep(
            label="Freight apportionment (weight method, 3 lines)",
            category="apportionment_method",
            original_amount=Decimal("1000.00"),
            original_currency="EUR",
            eur_amount=Decimal("333.33"),
            running_total=Decimal("8333.33"),
        )

        assert step.category == "apportionment_method"
        assert "3 lines" in step.label
        assert "weight" in step.label

    def test_apportionment_method_in_breakdown(self):
        """Apportionment step should integrate into ValuationBreakdown."""
        steps = [
            ValuationStep(
                label="Invoice value (transaction price)",
                category="base",
                original_amount=Decimal("10000"),
                original_currency="EUR",
                eur_amount=Decimal("10000"),
                running_total=Decimal("10000"),
            ),
            ValuationStep(
                label="Freight apportionment (weight method, 3 lines)",
                category="apportionment_method",
                original_amount=Decimal("1000"),
                original_currency="EUR",
                eur_amount=Decimal("333.33"),
                running_total=Decimal("10333.33"),
            ),
        ]

        breakdown = ValuationBreakdown(
            base_eur=Decimal("10000"),
            additions_eur=Decimal("333.33"),
            deductions_eur=Decimal("0"),
            total_eur=Decimal("10333.33"),
            steps=steps,
        )

        apportionment_steps = [s for s in breakdown.steps if s.category == "apportionment_method"]
        assert len(apportionment_steps) == 1
        assert "weight" in apportionment_steps[0].label

    @pytest.mark.asyncio
    async def test_orchestrator_inserts_apportionment_step_into_breakdown(self):
        """
        MVP-202 audit fix: When the orchestrator processes multi-line items
        with apportionment, it must insert a ValuationStep of category
        'apportionment_method' into core_result.breakdown.steps.
        """
        from datetime import date as date_type
        from unittest.mock import AsyncMock, MagicMock, patch

        from customs_assistant.core.models import Item
        from customs_assistant.valuation.orchestrator import ValuationOrchestrator

        val_input = ValuationInput(
            base_price=Decimal("10000"),
            currency="EUR",
            invoice_date=date_type(2025, 1, 15),
            incoterm="CIF",
            incoterm_named_place="Rotterdam",
            additions=Additions(
                transport_to_border=Decimal("600"),
                insurance=Decimal("200"),
                loading_charges=Decimal("100"),
                brokerage_fees=Decimal("100"),
            ),
            deductions=Deductions(),
            line_items=[
                LineItemApportionment(gross_weight=Decimal("100"), line_value=Decimal("5000")),
                LineItemApportionment(gross_weight=Decimal("300"), line_value=Decimal("15000")),
                LineItemApportionment(gross_weight=Decimal("600"), line_value=Decimal("30000")),
            ],
        )

        item_info = Item(
            description="Laptop",
            taric_code="8471300000",
            country_of_origin="CN",
        )

        mock_calc_result = ValuationResult(
            transaction_value=Decimal("10000"),
            currency="EUR",
            customs_value=Decimal("11000"),
            valuation_method="Transaction Value (Article 70)",
            breakdown=ValuationBreakdown(
                base_eur=Decimal("10000"),
                additions_eur=Decimal("1000"),
                deductions_eur=Decimal("0"),
                total_eur=Decimal("11000"),
                steps=[
                    ValuationStep(
                        label="Invoice value (transaction price)",
                        category="base",
                        eur_amount=Decimal("10000"),
                        running_total=Decimal("10000"),
                    ),
                    ValuationStep(
                        label="Additions",
                        category="addition",
                        eur_amount=Decimal("1000"),
                        running_total=Decimal("11000"),
                    ),
                ],
            ),
        )

        calc_mock = MagicMock()
        calc_mock.calculate = AsyncMock(return_value=mock_calc_result)

        orchestrator = ValuationOrchestrator(calculator=calc_mock)

        with patch.object(orchestrator, "_enrich_with_duty", new_callable=AsyncMock) as mock_duty:
            mock_duty.side_effect = lambda r, i: r

            result = await orchestrator.calculate(val_input, item_info)

        assert result.breakdown is not None
        apportionment_steps = [s for s in result.breakdown.steps if s.category == "apportionment_method"]
        assert len(apportionment_steps) == 1, (
            f"Expected exactly 1 apportionment_method step, got {len(apportionment_steps)}: "
            f"{[s.label for s in result.breakdown.steps]}"
        )
        step = apportionment_steps[0]
        assert "weight" in step.label
        assert "3 lines" in step.label
        assert step.eur_amount > Decimal("0")
        assert step.running_total == result.breakdown.base_eur
