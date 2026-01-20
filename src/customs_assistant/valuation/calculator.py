"""
Customs Value Calculator
Calculates customs value according to EU Customs Code (UCC) valuation methods.
"""

import logging
from typing import Optional

from customs_assistant.core.models import Adjustment, InvoiceData, ValuationResult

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
    
    def __init__(self, default_insurance_rate: float = 0.003):
        """
        Initialize the calculator.
        
        Args:
            default_insurance_rate: Rate for insurance estimation when not provided
                                    (default: 0.003 = 0.3% per WCO guidance)
        """
        self.default_insurance_rate = default_insurance_rate
    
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
        notes = [
            f"Based on {incoterm} terms",
            "Customs value = Invoice value + adjustments to CIF basis",
        ]
        
        # Related party check (Article 70(3)(d) UCC)
        is_related_party = invoice_data.is_related_party or False
        if is_related_party:
            logger.warning(
                "Related party transaction detected. Transaction value may require "
                "additional scrutiny under Article 70(3)(d) UCC."
            )
            notes.append(
                "⚠️ RELATED PARTY: Transaction value accepted but may require "
                "additional documentation to prove price was not influenced."
            )
        
        # Adjust based on Incoterm
        # CIF = Cost, Insurance, Freight - no adjustment needed (includes all)
        # FOB = Free on Board - need to add freight and insurance
        # EXW = Ex Works - need to add all transport costs
        
        if incoterm.upper() in ["FOB", "FCA", "FAS"]:
            # Need to add freight and insurance to EU border
            if freight_cost:
                adjustments.append(Adjustment(
                    type="addition",
                    description="Freight to EU border",
                    amount=round(freight_cost, 2),
                ))
                customs_value += freight_cost
            
            # Insurance: use provided value or estimate
            customs_value, adjustments = self._add_insurance(
                customs_value, adjustments, insurance_cost, transaction_value
            )
        
        elif incoterm.upper() == "EXW":
            # Need to add all transport costs
            if freight_cost:
                adjustments.append(Adjustment(
                    type="addition",
                    description="Freight (Ex Works to EU border)",
                    amount=round(freight_cost, 2),
                ))
                customs_value += freight_cost
            
            # Insurance: use provided value or estimate
            customs_value, adjustments = self._add_insurance(
                customs_value, adjustments, insurance_cost, transaction_value
            )

        elif incoterm.upper() in ["CFR", "CPT"]:
            # Cost and Freight paid to destination. Need to add Insurance only.
            customs_value, adjustments = self._add_insurance(
                customs_value, adjustments, insurance_cost, transaction_value
            )

        elif incoterm.upper() in ["DAP", "DDP"]:
            # Delivered at Place/Duty Paid - apply Article 72 deductions
            customs_value, adjustments = self._apply_article_72_deductions(
                customs_value, adjustments, invoice_data
            )
        
        # Apply Article 71 additions (mandatory if applicable)
        customs_value, adjustments = self._apply_article_71_additions(
            customs_value, adjustments, invoice_data
        )
        
        return ValuationResult(
            transaction_value=transaction_value,
            currency=invoice_data.currency,
            adjustments=adjustments,
            customs_value=round(customs_value, 2),
            valuation_method="Transaction Value (Article 70 UCC)",
            notes=notes,
            is_related_party=is_related_party,
        )
    
    def _add_insurance(
        self,
        customs_value: float,
        adjustments: list[Adjustment],
        insurance_cost: Optional[float],
        base_value: float,
    ) -> tuple[float, list[Adjustment]]:
        """Add insurance cost, estimating if not provided."""
        if insurance_cost is not None:
            adjustments.append(Adjustment(
                type="addition",
                description="Insurance",
                amount=round(insurance_cost, 2),
                is_estimated=False,
            ))
            customs_value += insurance_cost
        else:
            # Estimate insurance at default rate (typically 0.3%)
            estimated_insurance = base_value * self.default_insurance_rate
            logger.warning(
                f"Insurance cost not provided. Estimating at {self.default_insurance_rate*100:.1f}% "
                f"of transaction value: {estimated_insurance:.2f}"
            )
            adjustments.append(Adjustment(
                type="addition",
                description=f"Insurance (estimated at {self.default_insurance_rate*100:.1f}%)",
                amount=round(estimated_insurance, 2),
                is_estimated=True,
            ))
            customs_value += estimated_insurance
        
        return customs_value, adjustments
    
    def _apply_article_71_additions(
        self,
        customs_value: float,
        adjustments: list[Adjustment],
        invoice_data: InvoiceData,
    ) -> tuple[float, list[Adjustment]]:
        """Apply Article 71 UCC mandatory additions."""
        
        # Royalties and license fees (Article 71(1)(c))
        if invoice_data.royalties_and_license_fees:
            adjustments.append(Adjustment(
                type="addition",
                description="Royalties and license fees",
                amount=round(invoice_data.royalties_and_license_fees, 2),
                article_reference="Article 71(1)(c) UCC",
            ))
            customs_value += invoice_data.royalties_and_license_fees
        
        # Assists - tooling, molds, materials (Article 71(1)(b))
        if invoice_data.assists_value:
            adjustments.append(Adjustment(
                type="addition",
                description="Assists (tooling, molds, materials provided)",
                amount=round(invoice_data.assists_value, 2),
                article_reference="Article 71(1)(b) UCC",
            ))
            customs_value += invoice_data.assists_value
        
        # Buying commissions are NOT added (only selling commissions are)
        # But we track if provided for transparency
        if invoice_data.buying_commissions:
            logger.info(
                f"Buying commission of {invoice_data.buying_commissions} noted but not added "
                "(only selling commissions are includable under Article 71)"
            )
        
        return customs_value, adjustments
    
    def _apply_article_72_deductions(
        self,
        customs_value: float,
        adjustments: list[Adjustment],
        invoice_data: InvoiceData,
    ) -> tuple[float, list[Adjustment]]:
        """Apply Article 72 UCC deductions (for DAP/DDP terms)."""
        
        # Post-import transport (Article 72(a))
        if invoice_data.post_import_transport:
            adjustments.append(Adjustment(
                type="deduction",
                description="Post-import transport within EU",
                amount=round(invoice_data.post_import_transport, 2),
                article_reference="Article 72(a) UCC",
            ))
            customs_value -= invoice_data.post_import_transport
        
        # Construction/assembly costs after import (Article 72(b))
        if invoice_data.construction_costs:
            adjustments.append(Adjustment(
                type="deduction",
                description="Construction/assembly costs after import",
                amount=round(invoice_data.construction_costs, 2),
                article_reference="Article 72(b) UCC",
            ))
            customs_value -= invoice_data.construction_costs
        
        return customs_value, adjustments
    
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
