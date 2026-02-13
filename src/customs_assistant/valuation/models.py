from decimal import Decimal
from datetime import date
from typing import Optional, Union, List
from pydantic import BaseModel, Field

class Additions(BaseModel):
    """
    Costs to be added to the price actually paid or payable (Article 71 UCC).
    """
    transport_to_border: Decimal = Field(default=Decimal(0), ge=0)
    insurance: Decimal = Field(default=Decimal(0), ge=0)
    loading_charges: Decimal = Field(default=Decimal(0), ge=0)
    commissions: Decimal = Field(default=Decimal(0), ge=0)
    brokerage_fees: Decimal = Field(default=Decimal(0), ge=0)
    selling_commissions: Decimal = Field(default=Decimal(0), ge=0)
    packaging: Decimal = Field(default=Decimal(0), ge=0)
    assists: Decimal = Field(default=Decimal(0), ge=0)
    royalties: Decimal = Field(default=Decimal(0), ge=0)
    resale_proceeds: Decimal = Field(default=Decimal(0), ge=0)

class Deductions(BaseModel):
    """
    Costs to be deducted from the price actually paid or payable (Article 72 UCC).
    """
    transport_internal_eu: Decimal = Field(default=Decimal(0), ge=0)
    installation_costs: Decimal = Field(default=Decimal(0), ge=0)
    interest_charges: Decimal = Field(default=Decimal(0), ge=0)
    buying_commissions: Decimal = Field(default=Decimal(0), ge=0)
    eu_duties_taxes: Decimal = Field(default=Decimal(0), ge=0)

class ValuationInput(BaseModel):
    """
    Input data for customs valuation calculation (Article 70 UCC).

    Includes optional warnings generated during preprocessing.
    """
    base_price: Decimal = Field(ge=0)
    currency: str
    invoice_date: date
    incoterm: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit: Optional[str] = None
    freight_cost: Optional[Decimal] = None
    insurance_cost: Optional[Decimal] = None
    insurance_estimated: bool = False
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    warnings: List[str] = Field(default_factory=list)

class ValuationBreakdown(BaseModel):
    base_eur: Decimal
    additions_eur: Decimal
    deductions_eur: Decimal
    total_eur: Decimal

class ValuationResult(BaseModel):
    customs_value_eur: Decimal
    method_applied: str
    exchange_rate_used: Decimal
    breakdown: ValuationBreakdown

class MethodNotApplicable(BaseModel):
    reason: str
