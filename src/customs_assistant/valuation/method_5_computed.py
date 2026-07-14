"""Method 5 computed-value calculator."""

import logging
from datetime import date
from decimal import Decimal

from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import ValuationBreakdown, ValuationResult, ValuationStep
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.method_common import ValuationMethodMetadata
from customs_assistant.valuation.models import ComputedValueInput, ValuationInput

logger = logging.getLogger(__name__)


class ComputedValueCalculator:
    """Calculate Method 5 computed value under UCC Article 74(2)(b).

    Args:
        calculator: Core valuation calculator providing currency conversion.
        metadata: Valuation lineage metadata to apply to results.

    Returns:
        A calculator focused on Method 5 computed value.

    Raises:
        None.
    """

    def __init__(
        self,
        calculator: ValuationCalculator,
        metadata: ValuationMethodMetadata,
    ) -> None:
        self.calculator = calculator
        self.metadata = metadata

    async def calculate(
        self,
        val_input: ValuationInput,
        computed_input: ComputedValueInput,
    ) -> ValuationResult:
        """Calculate customs value using Method 5 computed value.

        Args:
            val_input: Original valuation input for currency and date context.
            computed_input: Production cost, profit, transport, and insurance facts.

        Returns:
            A Method 5 computed-value result.

        Raises:
            None.
        """

        logger.info("Calculating Method E (Computed Value)...")
        currency = computed_input.currency or val_input.currency
        invoice_date = val_input.invoice_date

        materials_eur = await self._convert_to_eur(computed_input.cost_of_materials, currency, invoice_date)
        fabrication_eur = await self._convert_to_eur(computed_input.cost_of_fabrication, currency, invoice_date)

        if computed_input.profit_general_expenses_pct is not None and computed_input.profit_general_expenses == Decimal(
            "0"
        ):
            profit_general_eur = (materials_eur + fabrication_eur) * (
                computed_input.profit_general_expenses_pct / Decimal("100")
            )
        else:
            profit_general_eur = await self._convert_to_eur(
                computed_input.profit_general_expenses, currency, invoice_date
            )

        transport_eur = await self._convert_to_eur(computed_input.transport_to_eu_border, currency, invoice_date)
        insurance_eur = await self._convert_to_eur(computed_input.insurance_to_eu_border, currency, invoice_date)

        customs_value = materials_eur + fabrication_eur + profit_general_eur + transport_eur + insurance_eur

        steps = [
            ValuationStep(
                label="Cost of materials",
                category="addition",
                original_amount=computed_input.cost_of_materials,
                original_currency=currency,
                eur_amount=materials_eur,
                running_total=materials_eur,
            ),
            ValuationStep(
                label="Cost of fabrication",
                category="addition",
                original_amount=computed_input.cost_of_fabrication,
                original_currency=currency,
                eur_amount=fabrication_eur,
                running_total=materials_eur + fabrication_eur,
            ),
            ValuationStep(
                label="Profit & general expenses (Art. 74(2)(b)(ii))",
                category="addition",
                eur_amount=profit_general_eur,
                running_total=materials_eur + fabrication_eur + profit_general_eur,
            ),
            ValuationStep(
                label="Transport to EU border (Art. 74(2)(b)(iii))",
                category="addition",
                original_amount=computed_input.transport_to_eu_border,
                original_currency=currency,
                eur_amount=transport_eur,
                running_total=materials_eur + fabrication_eur + profit_general_eur + transport_eur,
            ),
            ValuationStep(
                label="Insurance to EU border",
                category="addition",
                original_amount=computed_input.insurance_to_eu_border,
                original_currency=currency,
                eur_amount=insurance_eur,
                running_total=customs_value,
            ),
        ]

        result = ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method E - Computed Value",
            breakdown=ValuationBreakdown(
                base_eur=materials_eur + fabrication_eur,
                additions_eur=profit_general_eur + transport_eur + insurance_eur,
                deductions_eur=Decimal("0"),
                total_eur=customs_value,
                steps=steps,
            ),
            notes=[
                "Method E applied: Customs value built from cost of production.",
            ],
        )
        self.metadata.apply_to_result(result)
        return result

    async def _convert_to_eur(
        self,
        amount: Decimal,
        currency: str,
        invoice_date: date,
    ) -> Decimal:
        if currency == "EUR":
            return amount
        try:
            if self.calculator.currency_service:
                return await self.calculator.currency_service.to_eur(amount, currency, invoice_date)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "valuation.method5_currency_conversion_failed",
                content=currency,
                error=exc,
            )
        return amount
