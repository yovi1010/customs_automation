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
    
    Valuation Methods (in order of preference):
    1. Transaction value (Article 70 UCC)
    2. Transaction value of identical goods
    3. Transaction value of similar goods
    4. Deductive method
    5. Computed method
    6. Fall-back method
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
    
    def calculate(
        self,
        input_data: ValuationInput,
    ) -> Union[ValuationResult, MethodNotApplicable]:
        """
        Calculate customs value.
        """
        if not isinstance(input_data, ValuationInput):
            raise TypeError(f"Unsupported input type: {type(input_data)}. Expected ValuationInput.")

        # Enrichment is now handled by Orchestrator
        return self._calculate_method_a(input_data)

    def _calculate_method_a(self, input: ValuationInput) -> Union[ValuationResult, MethodNotApplicable]:
        """
        Calculate Transaction Value (Method A).
        """
        if not self.currency_service:
            raise ValueError("CurrencyService is required for Method A calculation")
            
        # 1. Related party check
        if input.buyer_seller_related and not input.relationship_justified:
            return MethodNotApplicable(
                reason="Buyer and seller are related and relationship is not justified."
            )

        # 2. Convert base price to EUR
        try:
            rate = self.currency_service.get_rate(input.currency, input.invoice_date)
            base_eur = self.currency_service.to_eur(input.base_price, input.currency, input.invoice_date)
        except Exception as e:
            logger.error(f"Currency conversion failed: {e}")
            raise e

        # 3. Additions
        additions_total_eur = Decimal(0)
        # Sum all fields in additions
        # We assume all addition fields are monetary and in the same currency
        for val in input.additions.model_dump().values():
            if val:
                val_eur = self.currency_service.to_eur(val, input.currency, input.invoice_date)
                additions_total_eur += val_eur

        # 4. Deductions
        deductions_total_eur = Decimal(0)
        for val in input.deductions.model_dump().values():
            if val:
                val_eur = self.currency_service.to_eur(val, input.currency, input.invoice_date)
                deductions_total_eur += val_eur

        # 5. Validation
        potential_value = base_eur + additions_total_eur
        if deductions_total_eur > potential_value:
             logger.error("Total deductions exceed base price plus additions.")
             raise ValueError("Total deductions exceed base price plus additions.")

        customs_value = potential_value - deductions_total_eur

        if customs_value < 0:
             raise ValueError("Calculated customs value is negative.")

        return ValuationResult(
            customs_value_eur=customs_value,
            method_applied="Method A - Transaction Value",
            exchange_rate_used=rate,
            breakdown=ValuationBreakdown(
                base_eur=base_eur,
                additions_eur=additions_total_eur,
                deductions_eur=deductions_total_eur,
                total_eur=customs_value
            )
        )
