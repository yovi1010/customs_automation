from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field

from customs_assistant.core.models import (  # noqa: F401  re-export
    Additions,
    Deductions,
    DutyExpressionParsingReport,
    DutyRateSourceReport,
    EvidenceProvenance,
    ExchangeRateSourceReport,
    LandedCostConfidence,
    LineItemApportionment,
    MethodAEligibilityFacts,
    ProvisionalValuation,
    QuotaAssumptionReport,
    RateChoiceReport,
    TaxExclusionReport,
    ValuationAdjustmentReview,
    ValuationBreakdown,
    ValuationCascadeMethodReview,
    ValuationCascadeReview,
    ValuationIncotermReview,
    ValuationInput,
    ValuationManualMethodInputReview,
    ValuationRelatedPartyReview,
    ValuationResult,
    ValuationReviewRequirement,
)


class TransferPricingRequiredError(Exception):
    """
    Raised when a related-party transaction is detected and the system must
    pause to ask the user whether they possess a valid transfer pricing study
    (VAL-302).

    The caller should catch this, prompt the user, and then resume the flow
    with the user's Yes/No answer setting ``relationship_justified``.
    """

    def __init__(
        self,
        message: str,
        valuation_input: Optional["ValuationInput"] = None,
    ):
        super().__init__(message)
        self.valuation_input = valuation_input


class MethodNotApplicable(BaseModel):
    reason: str


class MethodCalculationError(BaseModel):
    """Operational failure from a valuation method calculation.

    Args:
        method: Valuation method identifier.
        error_code: Stable operational error code.
        message: Audit-facing error summary.
        retryable: Whether retrying the calculation may succeed.
        exception_type: Original exception or invalid return type name.

    Returns:
        A typed operational error contract.

    Raises:
        pydantic.ValidationError: If required fields are missing.
    """

    method: str
    error_code: str
    message: str
    retryable: bool = False
    exception_type: str = ""


class MethodDResaleDeductions(BaseModel):
    """Per-unit deductions applicable to an EU resale price for Method D.

    Args:
        commissions: Commissions included in the EU resale price.
        transport_internal_eu: Transport after importation included in the resale price.
        insurance_internal_eu: Insurance after importation included in the resale price.
        import_duties_taxes: Import duties and taxes included in the resale price.

    Returns:
        A validated set of per-unit Method D deductions.

    Raises:
        pydantic.ValidationError: If a deduction is negative.
    """

    commissions: Decimal = Field(default=Decimal(0), ge=0)
    transport_internal_eu: Decimal = Field(default=Decimal(0), ge=0)
    insurance_internal_eu: Decimal = Field(default=Decimal(0), ge=0)
    import_duties_taxes: Decimal = Field(default=Decimal(0), ge=0)


class EUResaleData(BaseModel):
    """One EU resale observation used to find greatest aggregate quantity.

    Args:
        unit_price: Unit selling price for this resale observation.
        quantity_sold: Quantity sold at the unit price.
        sale_date: Sale date in the EU market.
        commercial_level: Commercial level for comparability review.
        buyer_related: Whether the EU buyer is related and must be excluded.
        deductions: Per-unit deductions applicable to this resale observation.
        currency: Currency of the unit price and deductions.

    Returns:
        A validated EU resale observation.

    Raises:
        pydantic.ValidationError: If price or quantity values are invalid.
    """

    unit_price: Decimal = Field(ge=0)
    quantity_sold: Decimal = Field(gt=0)
    sale_date: date
    commercial_level: str | None = None
    buyer_related: bool = False
    deductions: MethodDResaleDeductions = Field(default_factory=MethodDResaleDeductions)
    currency: str = "EUR"


class DeductiveValueInput(BaseModel):
    """Input data for Method D - Deductive Value (UCC Article 74(2)(a)).

    Customs value = Unit selling price in EU
                  - Commissions
                  - Transport within EU
                  - Insurance within EU
                  - Import duties and taxes
    """

    eu_unit_selling_price: Decimal | None = Field(
        default=None, ge=0, description="Unit price at which goods are resold in the EU (greatest aggregate quantity)"
    )
    resale_data: list[EUResaleData] = Field(
        default_factory=list,
        description="EU resale table used to determine the greatest aggregate quantity price.",
    )
    commissions: Decimal = Field(default=Decimal(0), ge=0, description="Commissions paid or payable by the buyer")
    transport_internal_eu: Decimal = Field(
        default=Decimal(0), ge=0, description="Transport costs within the EU after importation"
    )
    insurance_internal_eu: Decimal = Field(
        default=Decimal(0), ge=0, description="Insurance costs within the EU after importation"
    )
    import_duties_taxes: Decimal = Field(
        default=Decimal(0), ge=0, description="Import duties and taxes payable on importation"
    )
    currency: str = "EUR"
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for Method D extraction")
    model_id: str = Field(default="", description="LLM model identifier used for Method D extraction")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the Method D extraction prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of extraction decision")


class ComputedValueInput(BaseModel):
    """Input data for Method E - Computed Value (UCC Article 74(2)(b)).

    Customs value = Cost of materials + Fabrication cost
                  + Profit & general expenses + Transport/insurance to EU border
    """

    cost_of_materials: Decimal = Field(ge=0, description="Cost of materials used in production")
    cost_of_fabrication: Decimal = Field(default=Decimal(0), ge=0, description="Cost of fabrication/processing")
    profit_general_expenses: Decimal = Field(
        default=Decimal(0), ge=0, description="Profit and general expenses (absolute amount)"
    )
    profit_general_expenses_pct: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Profit & general expenses as percentage of (materials + fabrication). Used if absolute amount unknown.",
    )
    transport_to_eu_border: Decimal = Field(default=Decimal(0), ge=0, description="Transport costs to EU border")
    insurance_to_eu_border: Decimal = Field(default=Decimal(0), ge=0, description="Insurance costs to EU border")
    currency: str = "EUR"
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for Method E extraction")
    model_id: str = Field(default="", description="LLM model identifier used for Method E extraction")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the Method E extraction prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of extraction decision")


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
    is_pre_eu_entry: bool | None = Field(
        default=None,
        description=(
            "True if this leg ends at or before the EU entry point, "
            "False if it starts at or after the EU entry point, "
            "None if the system could not determine"
        ),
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
    legs: list[TransportLeg] = Field(default_factory=list, description="Individual transport legs, if itemized")

    # Totals
    total_amount: Decimal = Field(default=Decimal(0), ge=0, description="Total freight amount on the invoice")
    freight_to_eu_border: Decimal | None = Field(
        default=None, ge=0, description="Sum of legs up to and including EU entry point (None if not determinable)"
    )
    freight_internal_eu: Decimal | None = Field(
        default=None,
        ge=0,
        description="Sum of legs from EU entry point to final destination (None if not determinable)",
    )
    freight_split_detected: bool = Field(
        default=False, description="True if the invoice contains an itemized split between pre-EU and intra-EU legs"
    )

    # Metadata
    eu_entry_point: str | None = Field(
        default=None, description="The identified EU entry point (e.g. 'Rotterdam', 'Piraeus', 'Hamburg')"
    )
    origin_location: str | None = Field(default=None, description="Shipment origin (e.g. 'Shanghai')")
    final_destination: str | None = Field(default=None, description="Final delivery destination")
    validation_issues: list[str] = Field(default_factory=list)
    requires_human_review: bool = False
