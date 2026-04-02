from decimal import Decimal
from datetime import date
from typing import Optional, Union, List
from pydantic import BaseModel, Field
from customs_assistant.core.models import ValuationResult, ValuationBreakdown, InvoiceLineItem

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
    freight_to_eu_border: Optional[Decimal] = None
    freight_internal_eu: Optional[Decimal] = None
    freight_split_detected: bool = False
    insurance_cost: Optional[Decimal] = None
    insurance_estimated: bool = False
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    manual_customs_value: Optional[Decimal] = None
    manual_method_details: Optional[str] = None
    line_items: List[InvoiceLineItem] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)

class MethodNotApplicable(BaseModel):
    reason: str


# ============================================================================
# Transport Document Extraction Models
# ============================================================================

class TransportLeg(BaseModel):
    """
    A single leg of a transport route extracted from a freight/transport invoice.

    Examples of leg descriptions:
    - "Shanghai → Rotterdam" (pre-EU, includable in customs value)
    - "Rotterdam → Munich" (intra-EU, deductible from customs value)
    - "Factory → Shanghai port" (pre-carriage, includable)
    """
    origin: str = Field(description="Starting point of this leg (city, port, or facility)")
    destination: str = Field(description="Ending point of this leg")
    amount: Decimal = Field(ge=0, description="Cost for this leg in the document's currency")
    currency: str = Field(default="EUR", description="ISO currency code")
    is_pre_eu_entry: Optional[bool] = Field(
        default=None,
        description=(
            "True if this leg ends at or before the EU entry point, "
            "False if it starts at or after the EU entry point, "
            "None if the system could not determine"
        )
    )
    description: str = Field(default="", description="Raw description from the transport document")


class TransportInvoiceExtraction(BaseModel):
    """
    Structured extraction from a transport/freight invoice.

    Handles two scenarios:
    1. Split invoice: multiple legs with distinct costs (freight_split_detected=True)
    2. Lump-sum invoice: single total with no breakdown (freight_split_detected=False)
    """
    transport_invoice_number: str = Field(default="", description="Invoice/document reference number")
    transport_invoice_date: str = Field(default="", description="Date of the transport invoice (YYYY-MM-DD)")
    carrier_name: str = Field(default="", description="Name of the freight carrier or forwarder")
    currency: str = Field(default="EUR", description="Primary currency of the transport invoice")

    # Leg breakdown (empty if lump-sum)
    legs: List[TransportLeg] = Field(default_factory=list, description="Individual transport legs, if itemized")

    # Totals
    total_amount: Decimal = Field(default=Decimal(0), ge=0, description="Total freight amount on the invoice")
    freight_to_eu_border: Optional[Decimal] = Field(
        default=None, ge=0,
        description="Sum of legs up to and including EU entry point (None if not determinable)"
    )
    freight_internal_eu: Optional[Decimal] = Field(
        default=None, ge=0,
        description="Sum of legs from EU entry point to final destination (None if not determinable)"
    )
    freight_split_detected: bool = Field(
        default=False,
        description="True if the invoice contains an itemized split between pre-EU and intra-EU legs"
    )

    # Metadata
    eu_entry_point: Optional[str] = Field(
        default=None,
        description="The identified EU entry point (e.g. 'Rotterdam', 'Piraeus', 'Hamburg')"
    )
    origin_location: Optional[str] = Field(default=None, description="Shipment origin (e.g. 'Shanghai')")
    final_destination: Optional[str] = Field(default=None, description="Final delivery destination")
    validation_issues: List[str] = Field(default_factory=list)
    requires_human_review: bool = False
