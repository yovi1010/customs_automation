"""
Customs Value Calculator
Calculates customs value according to EU Customs Code (UCC) valuation methods.

Status: Placeholder for future development
"""

import logging
from typing import Optional

from customs_assistant.core.models import InvoiceData, ValuationResult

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
    
    def __init__(self):
        pass
    
    def calculate(
        self,
        invoice_data: InvoiceData,
        incoterm: str = None,
        freight_cost: float = None,
        insurance_cost: float = None,
    ) -> ValuationResult:
        """
        Calculate customs value from invoice data.
        
        Args:
            invoice_data: Extracted invoice data
            incoterm: Delivery terms (CIF, FOB, EXW, etc.)
            freight_cost: Freight cost if not in invoice
            insurance_cost: Insurance cost if not in invoice
            
        Returns:
            ValuationResult with customs value and adjustments
        """
        incoterm = incoterm or invoice_data.incoterm or "CIF"
        transaction_value = invoice_data.total_value or 0.0
        
        adjustments = []
        customs_value = transaction_value
        
        # Adjust based on Incoterm
        # CIF = Cost, Insurance, Freight - no adjustment needed (includes all)
        # FOB = Free on Board - need to add freight and insurance
        # EXW = Ex Works - need to add all transport costs
        
        if incoterm.upper() in ["FOB", "FCA", "FAS"]:
            # Need to add freight and insurance to EU border
            if freight_cost:
                adjustments.append({
                    "type": "addition",
                    "description": "Freight to EU border",
                    "amount": round(freight_cost, 2),
                })
                customs_value += freight_cost
            if insurance_cost:
                adjustments.append({
                    "type": "addition",
                    "description": "Insurance",
                    "amount": round(insurance_cost, 2),
                })
                customs_value += insurance_cost
        
        elif incoterm.upper() == "EXW":
            # Need to add all transport costs
            if freight_cost:
                adjustments.append({
                    "type": "addition",
                    "description": "Freight (Ex Works to EU border)",
                    "amount": round(freight_cost, 2),
                })
                customs_value += freight_cost
            if insurance_cost:
                adjustments.append({
                    "type": "addition",
                    "description": "Insurance",
                    "amount": round(insurance_cost, 2),
                })
                customs_value += insurance_cost

        elif incoterm.upper() in ["CFR", "CPT"]:
            # Cost and Freight paid to destination. Need to add Insurance only.
            if insurance_cost:
                adjustments.append({
                    "type": "addition",
                    "description": "Insurance",
                    "amount": round(insurance_cost, 2),
                })
                customs_value += insurance_cost

        elif incoterm.upper() in ["DAP", "DDP"]:
            # Delivered at Place/Duty Paid.
            # Technically should separate EU transport costs if distinguished, 
            # but for MVP basic import, we assume transaction value matches unless specified.
            pass
        
        return ValuationResult(
            transaction_value=transaction_value,
            currency=invoice_data.currency,
            adjustments=adjustments,
            customs_value=customs_value,
            valuation_method="Transaction Value (Article 70 UCC)",
            notes=[
                f"Based on {incoterm} terms",
                "Customs value = Invoice value + adjustments to CIF basis",
            ],
        )
    
    def calculate_duty(
        self,
        customs_value: float,
        duty_rate: float,
        currency: str = "EUR",
    ) -> dict:
        """
        Calculate duty amount.
        
        Args:
            customs_value: Customs value in EUR
            duty_rate: Duty rate as percentage (e.g., 12.0 for 12%)
            
        Returns:
            Dict with duty calculation details
        """
        duty_amount = customs_value * (duty_rate / 100)
        
        return {
            "customs_value": customs_value,
            "duty_rate_percent": duty_rate,
            "duty_amount": round(duty_amount, 2),
            "currency": currency,
        }
