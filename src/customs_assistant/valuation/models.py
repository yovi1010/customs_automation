from datetime import date
from decimal import Decimal
from typing import Literal, Optional, Self

from pydantic import BaseModel, Field, model_validator

from customs_assistant.core.models import (  # noqa: F401  re-export
    DutyExpressionParsingReport,
    DutyRateSourceReport,
    ExchangeRateSourceReport,
    LandedCostConfidence,
    QuotaAssumptionReport,
    RateChoiceReport,
    TaxExclusionReport,
    ValuationAdjustmentReview,
    ValuationBreakdown,
    ValuationCascadeMethodReview,
    ValuationCascadeReview,
    ValuationIncotermReview,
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


class LineItemApportionment(BaseModel):
    """Per-line share of apportioned auxiliary costs (UCC IA Art. 138).

    One instance per invoice line; the ``apportioned_amounts`` on the
    parent hold the distributed values.
    """

    gross_weight: Decimal | None = None
    line_value: Decimal | None = None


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


class ProvisionalValuation(BaseModel):
    """UCC Article 73 provisional customs valuation marker.

    Args:
        reason: Why the customs value is provisional.
        expected_adjustment_type: Expected future adjustment category.
        estimated_value_min: Lower bound for expected final customs value.
        estimated_value_max: Upper bound for expected final customs value.
        currency: Currency for the estimated range.
        follow_up_date: Deadline or expected follow-up date in ISO form.
        guarantee_required: Whether a guarantee/security is expected.
        guarantee_amount: Estimated guarantee/security amount.
        supporting_evidence: Evidence references supporting the provisional mark.
        reviewer_confirmed: Whether a reviewer confirmed provisional treatment.

    Raises:
        ValueError: If the estimated max is below the min.
    """

    reason: str
    expected_adjustment_type: Literal[
        "royalty",
        "true_up",
        "post_import_adjustment",
        "transfer_pricing",
        "unknown",
    ] = "unknown"
    estimated_value_min: Decimal | None = Field(default=None, ge=0)
    estimated_value_max: Decimal | None = Field(default=None, ge=0)
    currency: str = "EUR"
    follow_up_date: date | None = None
    guarantee_required: bool = False
    guarantee_amount: Decimal | None = Field(default=None, ge=0)
    supporting_evidence: list[str] = Field(default_factory=list)
    reviewer_confirmed: bool = False

    @model_validator(mode="after")
    def _validate_range(self) -> Self:
        if (
            self.estimated_value_min is not None
            and self.estimated_value_max is not None
            and self.estimated_value_max < self.estimated_value_min
        ):
            raise ValueError("estimated_value_max cannot be below estimated_value_min")
        return self


class ValuationInput(BaseModel):
    """
    Input data for customs valuation calculation (Article 70 UCC).

    Includes optional warnings generated during preprocessing.
    """

    base_price: Decimal = Field(ge=0)
    currency: str
    invoice_date: date
    incoterm: str | None = None
    incoterm_named_place: str | None = None
    incoterms_version: Literal["2010", "2020"] | None = None
    incoterms_version_review_required: bool = False
    quantity: Decimal | None = None
    unit: str | None = None
    freight_to_eu_border: Decimal | None = None
    freight_internal_eu: Decimal | None = None
    freight_split_detected: bool = False
    insurance_cost: Decimal | None = None
    insurance_estimated: bool = False
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    manual_customs_value: Decimal | None = None
    manual_method_details: str | None = None
    provisional_valuation: ProvisionalValuation | None = None
    reverse_d_e: bool = Field(default=False, description="If True, apply Method E before Method D per UCC Art. 74(1)")
    ddp_deduction_pending: bool = Field(
        default=False, description="True if DDP incoterm detected and eu_duties_taxes deduction is missing (Art. 72(e))"
    )
    ddp_price_includes_import_vat: bool | None = Field(
        default=None,
        description=(
            "For DDP, whether the invoice price is confirmed to include import VAT. "
            "VAT is reverse-deducted only when this is true."
        ),
    )
    import_vat_rate: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Import VAT percentage rate used for DDP reverse calculation when VAT is included.",
    )
    ddp_duty_rate: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Reviewer-supplied ad valorem duty percentage for DDP reverse calculation.",
    )
    commercial_level: str | None = Field(
        default=None,
        description="Commercial level of transaction: wholesale, retail, distributor, end_user. None if undetermined.",
    )
    warnings: list[str] = Field(default_factory=list)
    requires_human_review: bool = False
    invoice_date_user_supplied: bool = Field(
        default=False,
        description="True when the invoice date was provided manually by the user (not extracted by LLM).",
    )
    line_items: list[LineItemApportionment] | None = Field(
        default=None,
        description="Multi-line item data for cost apportionment (UCC IA Art. 138). "
        "When present with >1 entry, freight/insurance/etc. are apportioned "
        "rather than applied in full to every line.",
    )
    apportionment_method: str | None = Field(
        default=None,
        description="Method used for apportionment: 'weight', 'value', or None (single-line).",
    )


class MethodNotApplicable(BaseModel):
    reason: str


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
