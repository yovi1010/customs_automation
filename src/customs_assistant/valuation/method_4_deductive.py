"""Method 4 deductive-value calculator."""

import logging
from datetime import date
from decimal import Decimal

from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    ConfidenceLevel,
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.method_common import (
    ValuationMethodMetadata,
    create_failure_result,
)
from customs_assistant.valuation.method_d import select_greatest_aggregate_quantity
from customs_assistant.valuation.models import DeductiveValueInput, ValuationInput

logger = logging.getLogger(__name__)


class DeductiveValueCalculator:
    """Calculate Method 4 deductive value under UCC Article 74(2)(a).

    Args:
        calculator: Core valuation calculator providing currency conversion.
        metadata: Valuation lineage metadata to apply to results.

    Returns:
        A calculator focused on Method 4 deductive value.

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
        deductive_input: DeductiveValueInput,
    ) -> ValuationResult:
        """Calculate customs value using Method 4 deductive value.

        Args:
            val_input: Original valuation input for currency and date context.
            deductive_input: EU resale observations and deduction amounts.

        Returns:
            A Method 4 result, typed requires-input result, or failure.

        Raises:
            None.
        """

        logger.info("Calculating Method D (Deductive Value)...")
        currency = deductive_input.currency or val_input.currency
        invoice_date = val_input.invoice_date
        selection = select_greatest_aggregate_quantity(deductive_input)
        if selection.requires_more_info or selection.selected_unit_price is None:
            result = ValuationResult(
                transaction_value=Decimal("0"),
                currency=val_input.currency,
                customs_value=Decimal("0"),
                valuation_method="Requires More Information",
                fallback_reason=selection.reason,
                confidence=ConfidenceLevel.LOW,
                notes=[
                    selection.reason,
                    "Method D cannot use a single unqualified retail price; provide an EU resale table.",
                ],
                finality="requires_input",
                missing_information=["method_d_resale_table"],
                review_required=True,
                calculation_blockers=[selection.reason, "method_d_resale_table"],
                next_required_method="D",
                source_provenance=list(deductive_input.source_provenance),
            )
            self.metadata.apply_to_result(result)
            return result

        deductive_input.eu_unit_selling_price = selection.selected_unit_price

        selling_price_eur = await self._convert_to_eur(deductive_input.eu_unit_selling_price, currency, invoice_date)
        commissions_eur = await self._convert_to_eur(deductive_input.commissions, currency, invoice_date)
        transport_eu_eur = await self._convert_to_eur(deductive_input.transport_internal_eu, currency, invoice_date)
        insurance_eu_eur = await self._convert_to_eur(deductive_input.insurance_internal_eu, currency, invoice_date)
        duties_eur = await self._convert_to_eur(deductive_input.import_duties_taxes, currency, invoice_date)

        total_deductions = commissions_eur + transport_eu_eur + insurance_eu_eur + duties_eur
        customs_value = selling_price_eur - total_deductions

        if customs_value < 0:
            result = create_failure_result(
                "Method D calculation resulted in a negative customs value. "
                "Deductions exceed the resale price. "
                "Please verify the data and try Method E or F."
            )
            self.metadata.apply_to_result(result)
            return result

        steps = [
            ValuationStep(
                label="EU unit selling price (greatest aggregate quantity)",
                category="base",
                original_amount=deductive_input.eu_unit_selling_price,
                original_currency=currency,
                eur_amount=selling_price_eur,
                running_total=selling_price_eur,
            ),
            ValuationStep(
                label="Commissions (Art. 74(2)(a)(i))",
                category="deduction",
                original_amount=deductive_input.commissions,
                original_currency=currency,
                eur_amount=commissions_eur,
                running_total=selling_price_eur - commissions_eur,
            ),
            ValuationStep(
                label="Transport within EU (Art. 74(2)(a)(ii))",
                category="deduction",
                original_amount=deductive_input.transport_internal_eu,
                original_currency=currency,
                eur_amount=transport_eu_eur,
                running_total=selling_price_eur - commissions_eur - transport_eu_eur,
            ),
            ValuationStep(
                label="Insurance within EU",
                category="deduction",
                original_amount=deductive_input.insurance_internal_eu,
                original_currency=currency,
                eur_amount=insurance_eu_eur,
                running_total=selling_price_eur - commissions_eur - transport_eu_eur - insurance_eu_eur,
            ),
            ValuationStep(
                label="Import duties & taxes (Art. 74(2)(a)(iii))",
                category="deduction",
                original_amount=deductive_input.import_duties_taxes,
                original_currency=currency,
                eur_amount=duties_eur,
                running_total=customs_value,
            ),
        ]

        result = ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method D - Deductive Value",
            breakdown=ValuationBreakdown(
                base_eur=selling_price_eur,
                additions_eur=Decimal("0"),
                deductions_eur=total_deductions,
                total_eur=customs_value,
                steps=steps,
            ),
            notes=[
                "Method D applied: Customs value derived from EU resale price less deductions.",
                (
                    "Method D greatest aggregate quantity selected "
                    f"{selection.selected_unit_price} from aggregate quantity "
                    f"{selection.selected_aggregate_quantity}."
                ),
                selection.reason,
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
                "valuation.method4_currency_conversion_failed",
                content=currency,
                error=exc,
            )
        return amount
