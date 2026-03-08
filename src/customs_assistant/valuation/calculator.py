"""
Customs Value Calculator
Calculates customs value according to EU Customs Code (UCC) valuation methods.
"""

import logging
from typing import Optional, Union, Any
from decimal import Decimal

from customs_assistant.valuation.models import (
    ValuationInput,
    ValuationResult,
    MethodNotApplicable,
    ValuationBreakdown
)
from customs_assistant.valuation.currency_service import CurrencyService

logger = logging.getLogger(__name__)


class ValuationCalculator:
    """
    Calculates customs value according to EU valuation rules.
    
    This calculator primarily implements Method A (Transaction Value).
    Other methods are orchestrated by the ValuationOrchestrator.
    """
    
    def __init__(
        self,
        currency_service: Optional[CurrencyService] = None,
    ):
        """
        Initialize the calculator.
        
        Args:
            currency_service: Service for currency conversion (required for Method A)
        """
        self.currency_service = currency_service or CurrencyService()
    
    async def calculate(
        self,
        input_data: ValuationInput,
    ) -> Union[ValuationResult, MethodNotApplicable]:
        """
        Calculate customs value.
        """
        if not isinstance(input_data, ValuationInput):
            raise TypeError(f"Unsupported input type: {type(input_data)}. Expected ValuationInput.")

        # Enrichment is now handled by Orchestrator
        return await self._calculate_method_a(input_data)

    async def _calculate_method_a(self, input: ValuationInput) -> Union[ValuationResult, MethodNotApplicable]:
        """
        Calculate Transaction Value (Method A).
        """
        from customs_assistant.core.models import ValuationStep

        if not self.currency_service:
            raise ValueError("CurrencyService is required for Method A calculation")
            
        # 1. Related party check
        if input.buyer_seller_related and not input.relationship_justified:
            return MethodNotApplicable(
                reason="Buyer and seller are related and relationship is not justified."
            )

        steps: list[ValuationStep] = []

        # 2. Convert base price to EUR
        try:
            rate = await self.currency_service.get_rate(input.currency, input.invoice_date)
            base_eur = await self.currency_service.to_eur(input.base_price, input.currency, input.invoice_date)
        except Exception as e:
            logger.error(f"Currency conversion failed: {e}")
            raise

        running = base_eur
        logger.debug("[VALUATION] Base price: %s %s = %s EUR (rate=%s)", input.base_price, input.currency, base_eur, rate)
        steps.append(ValuationStep(
            label="Invoice value (transaction price)",
            category="base",
            original_amount=input.base_price,
            original_currency=input.currency,
            eur_amount=base_eur,
            running_total=running
        ))

        # If currency ≠ EUR, add an explicit conversion note step
        if input.currency != "EUR":
            logger.debug("[VALUATION] Currency conversion: %s → EUR @ %s", input.currency, rate)
            steps.append(ValuationStep(
                label=f"Currency conversion ({input.currency} → EUR @ {rate})",
                category="conversion",
                eur_amount=Decimal(0),  # informational, no amount change
                running_total=running
            ))

        # Human-readable labels for Additions/Deductions fields
        _addition_labels = {
            "transport_to_border": "Transport to EU border (Art. 71§1(e))",
            "insurance": "Insurance (Art. 71§1(e))",
            "loading_charges": "Loading & handling charges (Art. 71§1(e))",
            "commissions": "Commissions (Art. 71§1(a))",
            "brokerage_fees": "Brokerage fees (Art. 71§1(a))",
            "selling_commissions": "Selling commissions (Art. 71§1(a))",
            "packaging": "Packaging costs (Art. 71§1(b))",
            "assists": "Assists – materials/tools (Art. 71§1(b))",
            "royalties": "Royalties & license fees (Art. 71§1(c))",
            "resale_proceeds": "Resale proceeds accruing to seller (Art. 71§1(d))",
        }
        _deduction_labels = {
            "transport_internal_eu": "Intra-EU transport (Art. 72(a))",
            "installation_costs": "Installation/assembly after import (Art. 72(b))",
            "interest_charges": "Interest charges (Art. 72(c))",
            "buying_commissions": "Buying commissions (Art. 72(a))",
            "eu_duties_taxes": "EU duties & taxes (Art. 72(e))",
        }

        # 3. Additions
        additions_total_eur = Decimal(0)
        for field_name, val in input.additions.model_dump().items():
            if val:
                val_eur = await self.currency_service.to_eur(val, input.currency, input.invoice_date)
                additions_total_eur += val_eur
                running += val_eur
                label = _addition_labels.get(field_name, field_name.replace("_", " ").title())
                logger.debug("[VALUATION]   + %s: %s %s = %s EUR → running=%s EUR", label, val, input.currency, val_eur, running)
                steps.append(ValuationStep(
                    label=label,
                    category="addition",
                    original_amount=val,
                    original_currency=input.currency,
                    eur_amount=val_eur,
                    running_total=running
                ))

        # 4. Deductions
        deductions_total_eur = Decimal(0)
        for field_name, val in input.deductions.model_dump().items():
            if val:
                val_eur = await self.currency_service.to_eur(val, input.currency, input.invoice_date)
                deductions_total_eur += val_eur
                running -= val_eur
                label = _deduction_labels.get(field_name, field_name.replace("_", " ").title())
                logger.debug("[VALUATION]   − %s: %s %s = %s EUR → running=%s EUR", label, val, input.currency, val_eur, running)
                steps.append(ValuationStep(
                    label=label,
                    category="deduction",
                    original_amount=val,
                    original_currency=input.currency,
                    eur_amount=val_eur,
                    running_total=running
                ))

        # 5. Validation
        potential_value = base_eur + additions_total_eur
        if deductions_total_eur > potential_value:
             logger.error("Total deductions exceed base price plus additions.")
             raise ValueError("Total deductions exceed base price plus additions.")

        customs_value = potential_value - deductions_total_eur

        if customs_value < 0:
             raise ValueError("Calculated customs value is negative.")

        # Final subtotal step
        logger.debug("[VALUATION] ═══ Customs value: %s EUR (base=%s + additions=%s − deductions=%s)", customs_value, base_eur, additions_total_eur, deductions_total_eur)
        steps.append(ValuationStep(
            label="Customs value (Art. 70 UCC)",
            category="subtotal",
            eur_amount=customs_value,
            running_total=customs_value
        ))

        return ValuationResult(
            transaction_value=base_eur,
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            exchange_rate_used=rate,
            breakdown=ValuationBreakdown(
                base_eur=base_eur,
                additions_eur=additions_total_eur,
                deductions_eur=deductions_total_eur,
                total_eur=customs_value,
                steps=steps
            )
        )
