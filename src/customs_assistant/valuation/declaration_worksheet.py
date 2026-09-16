"""Declaration valuation and duty worksheet contracts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, Protocol, TypeAlias

from pydantic import BaseModel, Field, model_validator

from customs_assistant.core.duty_expression import DutyExpression, display_duty_expression
from customs_assistant.core.fact_builders import ValuationCanonicalFacts
from customs_assistant.core.models import (
    EvidenceProvenance,
    MethodAEligibilityFacts,
    ShipmentRouteLeg,
    ValuationAdjustmentReview,
    ValuationCascadeReview,
    ValuationResult,
)
from customs_assistant.core.services import ValuationService
from customs_assistant.valuation.apportionment import allocate_largest_remainder
from customs_assistant.valuation.cascade_review import build_valuation_cascade_review
from customs_assistant.valuation.freight_policy import UNSPLIT_FREIGHT_ASSUMPTION_CODE
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.models import Additions, Deductions, ValuationInput

OverrideScope: TypeAlias = Literal["shipment", "line"]
OverrideValue: TypeAlias = str | int | float | bool | None
ReviewSeverity: TypeAlias = Literal["info", "review_required", "blocking"]
DutyWorksheetStatus: TypeAlias = Literal["calculated", "manual_required", "missing"]
ValuationChargeDecision: TypeAlias = Literal[
    "include",
    "exclude",
    "already_included",
    "review_required",
]
ValuationChargeSectionKey: TypeAlias = Literal[
    "invoice_value",
    "deductions_credit_notes",
    "cif_included_charges",
    "insurance",
    "freight",
    "port_service_charges",
    "post_import_transport",
    "vat_only_charges",
]
ValuationChargeServiceType: TypeAlias = Literal[
    "goods_value",
    "price_adjustment",
    "freight",
    "insurance",
    "terminal_handling",
    "post_import_transport",
    "vat_only_service",
    "other_service",
]
ValuationChargeRouteSegment: TypeAlias = Literal[
    "not_applicable",
    "to_eu_border",
    "pre_entry",
    "post_entry",
    "first_destination",
    "unallocated_pre_post_entry",
    "unknown",
]
ValuationChargeInvoiceInclusion: TypeAlias = Literal[
    "included",
    "not_included",
    "unknown",
]
ValuationChargeBorderScope: TypeAlias = Literal[
    "pre_entry",
    "eu_border",
    "post_entry",
    "not_applicable",
    "unknown",
]
ValuationChargeFirstDestinationScope: TypeAlias = Literal[
    "to_first_destination",
    "beyond_first_destination",
    "not_applicable",
    "unknown",
]
ValuationChargeAssociationStatus: TypeAlias = Literal["linked", "review_required", "excluded"]

_MONEY = Decimal("0.01")
_EUR_TO_BGN_FIXED_RATE = Decimal("1.95583")
_EUR_TO_BGN_FIXED_RATE_SOURCE = "Bulgarian National Bank fixed EUR/BGN rate"


class DeclarationValuationChargeDecision(BaseModel):
    """Source-backed inclusion decision for one valuation amount.

    Args:
        charge_id: Stable charge identifier.
        section_key: Worksheet section that owns the charge.
        label: Reviewer-facing charge label.
        amount: Positive source amount.
        currency: Source currency.
        source_document: Document or segment that supplied the amount.
        source_field: Stable source field path.
        decision: Whether the amount is included, excluded, already included,
            or requires review.
        reason: Reviewer-facing reason for the decision.
        legal_category: UCC or tax-basis category supporting the decision.
        review_required: Whether a reviewer must confirm the treatment.
        service_type: Economic nature of the monetary charge.
        route_segment: Route segment to which transport-related cost applies.
        included_in_invoice: Whether the charge is already included in the
            commercial-invoice transaction value.
        included_in_price: Incoterm-aware alias of included_in_invoice.
        route_leg_id: Ordered shipment route leg owning the charge.
        border_scope: Charge position relative to EU customs entry.
        first_destination_scope: Charge position relative to the import-VAT
            first destination.
        net_amount: Net service amount when separately extracted.
        gross_amount: Gross service amount when separately extracted.
        service_scope: Source-described service or destination scope.
        tax_amount: Tax separately shown on the source charge document.
        tax_currency: Currency of the separately shown tax.
        tax_rate: Tax rate separately shown on the source document.
        evidence_refs: Page/row-level source evidence retained for audit.
        customs_value_decision: Treatment in the customs-value base.
        import_vat_decision: Independent treatment in the import-VAT base.
        customs_value_reason: Reason for the customs-value treatment.
        import_vat_reason: Reason for the import-VAT treatment.
        customs_value_review_required: Whether customs-value treatment needs review.
        import_vat_review_required: Whether import-VAT treatment needs review.
        transaction_id: Selected transaction to which the charge was assessed.
        association_status: Whether the source is linked, ambiguous, or
            explicitly excluded from that transaction.
        association_reason: Source-backed reason for the association status.
        amount_semantic_level: Economic meaning of the source amount.
        inclusion_decision: Explicit treatment applied to this amount.
    """

    charge_id: str = Field(min_length=1)
    section_key: ValuationChargeSectionKey
    label: str = Field(min_length=1)
    amount: Decimal = Field(ge=0)
    currency: str = ""
    source_document: str = Field(min_length=1)
    source_field: str = ""
    decision: ValuationChargeDecision
    reason: str = Field(min_length=1)
    legal_category: str = Field(min_length=1)
    review_required: bool = False
    service_type: ValuationChargeServiceType = "other_service"
    route_segment: ValuationChargeRouteSegment = "unknown"
    included_in_invoice: ValuationChargeInvoiceInclusion = "unknown"
    included_in_price: ValuationChargeInvoiceInclusion = "unknown"
    route_leg_id: str = ""
    border_scope: ValuationChargeBorderScope = "unknown"
    first_destination_scope: ValuationChargeFirstDestinationScope = "unknown"
    net_amount: Decimal | None = Field(default=None, ge=0)
    gross_amount: Decimal | None = Field(default=None, ge=0)
    service_scope: str = ""
    tax_amount: Decimal | None = Field(default=None, ge=0)
    tax_currency: str = ""
    tax_rate: Decimal | None = Field(default=None, ge=0)
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)
    customs_value_decision: ValuationChargeDecision | None = None
    import_vat_decision: ValuationChargeDecision | None = None
    customs_value_reason: str = ""
    import_vat_reason: str = ""
    customs_value_review_required: bool = False
    import_vat_review_required: bool = False
    transaction_id: str = ""
    association_status: ValuationChargeAssociationStatus = "review_required"
    association_reason: str = "Transaction association has not been checked."
    amount_semantic_level: Literal[
        "transaction_value",
        "premium_or_cost",
        "insured_value",
        "service_charge",
        "other",
    ] = "other"
    inclusion_decision: Literal["pending", "include", "exclude", "already_included"] = "pending"

    @model_validator(mode="after")
    def populate_dual_base_compatibility(self) -> DeclarationValuationChargeDecision:
        """Populate dual-base fields for legacy callers of the charge model."""

        legacy_customs_value = self.customs_value_decision is None
        legacy_import_vat = self.import_vat_decision is None
        if legacy_customs_value:
            self.customs_value_decision = self.decision
        if legacy_import_vat:
            self.import_vat_decision = self.customs_value_decision
        if not self.customs_value_reason:
            self.customs_value_reason = self.reason
        if not self.import_vat_reason:
            self.import_vat_reason = self.reason
        if self.included_in_price == "unknown" and self.included_in_invoice != "unknown":
            self.included_in_price = self.included_in_invoice
        elif self.included_in_invoice == "unknown" and self.included_in_price != "unknown":
            self.included_in_invoice = self.included_in_price
        if self.review_required and legacy_customs_value:
            self.customs_value_review_required = True
        if self.review_required and legacy_import_vat:
            self.import_vat_review_required = True
        if self.customs_value_review_required or self.import_vat_review_required:
            self.review_required = True
        return self


class DeclarationValuationChargeSection(BaseModel):
    """Fixed worksheet section containing source-backed charge decisions."""

    section_key: ValuationChargeSectionKey
    label: str
    charges: list[DeclarationValuationChargeDecision] = Field(default_factory=list)


@dataclass(frozen=True)
class _LineAllocation:
    """Shipment-level cost allocations for one declaration line."""

    share: Decimal
    freight_to_eu_border: Decimal | None
    freight_internal_eu: Decimal | None
    insurance_cost: Decimal | None
    additions: Additions
    deductions: Deductions
    audit_note: str


class DeclarationMethodAEvidenceProfile(BaseModel):
    """Document evidence that can support inferred Method A sale-for-export.

    Args:
        primary_commercial_invoice_present: Whether the goods invoice is
            identified as the primary commercial invoice.
        seller_or_exporter_present: Whether seller or exporter details are
            present on aligned documents.
        buyer_or_importer_or_consignee_present: Whether buyer, importer, or
            consignee details are present on aligned documents.
        invoice_number_present: Whether the primary invoice number is present.
        invoice_date_present: Whether the primary invoice date is present.
        invoice_value_present: Whether a goods invoice value is present.
        currency_present: Whether the invoice currency is present.
        goods_line_value_present: Whether the goods line value is present.
        incoterm_present: Whether Incoterm evidence is present.
        destination_or_import_market_present: Whether destination/import market
            evidence is present.
        linked_transport_document_present: Whether linked transport evidence is
            present for the same shipment, buyer/consignee, or destination.
        conflicts: Contradictions that prevent inferred Method A use.
        ignored_non_goods_invoice_refs: Service/customs/review-only invoices
            explicitly excluded from goods transaction value.
        evidence_refs: Source evidence supporting this profile.
        inference_note: Reviewer-facing note for the inferred Method A fact.
    """

    primary_commercial_invoice_present: bool = False
    seller_or_exporter_present: bool = False
    buyer_or_importer_or_consignee_present: bool = False
    invoice_number_present: bool = False
    invoice_date_present: bool = False
    invoice_value_present: bool = False
    currency_present: bool = False
    goods_line_value_present: bool = False
    incoterm_present: bool = False
    destination_or_import_market_present: bool = False
    linked_transport_document_present: bool = False
    conflicts: list[str] = Field(default_factory=list)
    ignored_non_goods_invoice_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)
    inference_note: str = (
        "Sale for export to the EU inferred from aligned commercial invoice, "
        "party, destination, and linked transport evidence; reviewer should "
        "confirm if contrary evidence exists."
    )

    @property
    def missing_required_evidence(self) -> list[str]:
        """Return missing fact keys that prevent inferred sale-for-export.

        Args:
            None.

        Returns:
            Stable fact keys required for evidence-based Method A inference.
        """

        required = {
            "primary_commercial_invoice": self.primary_commercial_invoice_present,
            "seller_or_exporter": self.seller_or_exporter_present,
            "buyer_or_importer_or_consignee": self.buyer_or_importer_or_consignee_present,
            "invoice_number": self.invoice_number_present,
            "invoice_date": self.invoice_date_present,
            "invoice_value": self.invoice_value_present,
            "currency": self.currency_present,
            "goods_line_value": self.goods_line_value_present,
            "incoterm": self.incoterm_present,
            "destination_or_import_market": self.destination_or_import_market_present,
            "linked_transport_document": self.linked_transport_document_present,
        }
        return [key for key, present in required.items() if not present]

    @property
    def supports_method_a_sale_for_export(self) -> bool:
        """Return whether the document pack supports inferred Method A use.

        Args:
            None.

        Returns:
            True when all required facts are present and non-conflicting.
        """

        return not self.conflicts and not self.missing_required_evidence


_DECIMAL_LINE_FIELDS = {
    "invoice_value",
    "freight_to_eu_border",
    "freight_internal_eu",
    "insurance_cost",
    "manual_customs_value",
    "duty_rate_override",
    "duty_amount_override",
}
_DECIMAL_SHIPMENT_FIELDS = {
    "freight_to_eu_border",
    "freight_internal_eu",
    "insurance_cost",
}
_STRING_LINE_FIELDS = {
    "currency",
    "incoterm",
    "incoterm_named_place",
    "unit",
    "taric_code",
    "origin_country",
    "duty_treatment_country",
    "manual_method_details",
}
_STRING_SHIPMENT_FIELDS = {
    "currency",
    "incoterm",
    "incoterm_named_place",
}
_BOOL_LINE_FIELDS = {
    "buyer_seller_related",
    "relationship_justified",
    "reverse_d_e",
    "freight_split_detected",
}
_BOOL_SHIPMENT_FIELDS = {
    "buyer_seller_related",
    "relationship_justified",
    "reverse_d_e",
    "freight_split_detected",
}


class DeclarationValuationShipmentInput(BaseModel):
    """Shipment-level valuation facts and costs for declaration review.

    Args:
        shipment_id: Stable shipment or batch identifier.
        invoice_date: Commercial-invoice date retained as source evidence.
        customs_date: Legal customs date used for historical exchange-rate lookup.
        currency: Default transaction currency for shipment-level amounts.
        incoterm: Shipment Incoterm code.
        incoterm_named_place: Named place associated with the Incoterm.
        freight_to_eu_border: Shipment freight amount to the EU border.
        freight_internal_eu: Shipment freight amount after EU entry.
        freight_split_detected: Whether freight was split by route leg.
        insurance_cost: Shipment insurance premium to apportion.
        additions: Shipment Article 71 additions to apportion.
        deductions: Shipment Article 72 deductions to apportion.
        buyer_seller_related: Whether the parties are related.
        relationship_justified: Whether arm's-length support is confirmed.
        method_a_evidence: Optional document-alignment evidence for Method A.
        reverse_d_e: Whether Method E should be reviewed before Method D.
        valuation_adjustments: Shipment-level valuation adjustments such as
            primary-scope credit notes applied before the worksheet runs.
        charge_decisions: Source-backed inclusion and exclusion decisions.
        declaration_currency: Target declaration currency for customs value
            presentation. EUR preserves the existing worksheet behavior.
        declaration_exchange_rate: Exchange rate from EUR to declaration
            currency when a separate declaration currency is requested.
        declaration_exchange_rate_source: Source label for the declaration
            currency conversion.
        declaration_exchange_rate_date: Date basis for the declaration currency
            conversion.
        notes: Reviewer-facing shipment notes.
        route_legs: Ordered physical and customs-transit legs for charge scope.
        insurance_status: Explicit premium/zero/included/missing evidence state.
    """

    shipment_id: str
    invoice_date: date
    customs_date: date | None = None
    currency: str = ""
    incoterm: str | None = None
    incoterm_named_place: str | None = None
    freight_to_eu_border: Decimal | None = Field(default=None, ge=0)
    freight_internal_eu: Decimal | None = Field(default=None, ge=0)
    freight_split_detected: bool = False
    insurance_cost: Decimal | None = Field(default=None, ge=0)
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    method_a_evidence: DeclarationMethodAEvidenceProfile | None = None
    reverse_d_e: bool = False
    valuation_adjustments: list[DeclarationValuationAdjustment] = Field(default_factory=list)
    charge_decisions: list[DeclarationValuationChargeDecision] = Field(default_factory=list)
    route_legs: list[ShipmentRouteLeg] = Field(default_factory=list)
    insurance_status: Literal[
        "confirmed_zero",
        "premium_observed",
        "included_in_price",
        "excluded",
        "missing",
        "needs_review",
    ] = "missing"
    declaration_currency: str = "EUR"
    declaration_exchange_rate: Decimal | None = Field(default=None, ge=0)
    declaration_exchange_rate_source: str = ""
    declaration_exchange_rate_date: date | None = None
    notes: list[str] = Field(default_factory=list)


class DeclarationValuationAdjustment(BaseModel):
    """Shipment valuation adjustment applied before declaration valuation.

    Args:
        adjustment_id: Stable adjustment identifier.
        adjustment_type: Adjustment family.
        amount: Positive amount of the adjustment.
        currency: Currency of the source adjustment.
        sign: Whether the adjustment adds to or subtracts from invoice value.
        source_document: Source document or segment name.
        reason: Reviewer-facing reason for the adjustment.
        reviewer_status: Whether the adjustment is applied or awaits review.
        evidence_refs: Page/row-level evidence for the adjustment.
    """

    adjustment_id: str
    adjustment_type: Literal["credit_note", "debit_note", "manual"] = "manual"
    amount: Decimal = Field(ge=0)
    currency: str = ""
    sign: Literal["add", "subtract"] = "subtract"
    source_document: str = ""
    reason: str = ""
    reviewer_status: Literal["applied", "needs_review"] = "needs_review"
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)


class DeclarationValuationLineInput(BaseModel):
    """Line-level valuation facts for a declaration worksheet.

    Args:
        line_id: Stable declaration line identifier.
        description: Goods description shown to reviewers.
        invoice_value: Line invoice value before valuation adjustments.
        currency: Optional line currency, defaulting to the shipment currency.
        invoice_date: Optional line invoice date, defaulting to shipment date.
        quantity: Quantity used by specific-duty calculations when available.
        unit: Quantity unit.
        taric_code: Approved TARIC code for duty lookup.
        origin_country: Origin country for duty lookup.
        duty_treatment_country: Country/area for duty treatment lookup when
            different from product origin, e.g. A.TR dispatch country.
        incoterm: Optional line Incoterm override.
        incoterm_named_place: Optional line Incoterm named-place override.
        freight_to_eu_border: Line-specific freight to EU border.
        freight_internal_eu: Line-specific intra-EU freight.
        freight_split_detected: Whether line freight was split.
        insurance_cost: Line-specific insurance cost.
        additions: Line-specific Article 71 additions.
        deductions: Line-specific Article 72 deductions.
        buyer_seller_related: Optional line related-party override.
        relationship_justified: Optional line arm's-length evidence override.
        reverse_d_e: Optional line Method D/E order override.
        manual_customs_value: Reviewer-entered customs value for Method F.
        manual_method_details: Reviewer explanation for manual Method F value.
        duty_rate_override: Reviewer-entered ad valorem duty rate.
        duty_amount_override: Reviewer-entered duty amount.
        source_references: Source anchors or evidence labels.
    """

    line_id: str
    description: str
    invoice_value: Decimal = Field(ge=0)
    currency: str | None = None
    invoice_date: date | None = None
    quantity: Decimal | None = Field(default=None, ge=0)
    unit: str | None = None
    taric_code: str | None = None
    origin_country: str | None = None
    duty_treatment_country: str | None = None
    incoterm: str | None = None
    incoterm_named_place: str | None = None
    freight_to_eu_border: Decimal | None = Field(default=None, ge=0)
    freight_internal_eu: Decimal | None = Field(default=None, ge=0)
    freight_split_detected: bool = False
    insurance_cost: Decimal | None = Field(default=None, ge=0)
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool | None = None
    relationship_justified: bool | None = None
    reverse_d_e: bool | None = None
    manual_customs_value: Decimal | None = Field(default=None, ge=0)
    manual_method_details: str | None = None
    duty_rate_override: Decimal | None = Field(default=None, ge=0)
    duty_amount_override: Decimal | None = Field(default=None, ge=0)
    source_references: list[str] = Field(default_factory=list)


class DeclarationValuationReviewerOverride(BaseModel):
    """Reviewer override applied to shipment or line valuation facts.

    Args:
        override_id: Stable override identifier.
        scope: Shipment-level or line-level override scope.
        field_path: Field path to replace, such as additions.assists.
        value: Replacement scalar value.
        line_id: Required when scope is line.
        reason: Reviewer-facing reason for the override.
        reviewer: Reviewer identity or role label.
        decided_at: Override timestamp.
    """

    override_id: str
    scope: OverrideScope
    field_path: str
    value: OverrideValue
    line_id: str | None = None
    reason: str
    reviewer: str | None = None
    decided_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DeclarationValuationWorksheetInput(BaseModel):
    """Input contract for a shipment declaration valuation worksheet.

    Args:
        shipment: Shipment-level valuation facts.
        lines: Declaration lines to value.
        reviewer_overrides: Reviewer overrides to apply before calculation.
    """

    shipment: DeclarationValuationShipmentInput
    lines: list[DeclarationValuationLineInput] = Field(min_length=1)
    reviewer_overrides: list[DeclarationValuationReviewerOverride] = Field(default_factory=list)


class DeclarationValuationItemInfo(BaseModel):
    """Minimal item context used by the valuation orchestrator.

    Args:
        taric_code: Approved TARIC code.
        country_of_origin: Origin country for duty lookup.
        duty_treatment_country: Optional country/area for duty treatment lookup.
        description: Goods description.
    """

    taric_code: str | None = None
    country_of_origin: str | None = None
    duty_treatment_country: str | None = None
    description: str = ""


class DeclarationValuationCurrencyConversion(BaseModel):
    """Currency conversion evidence for a worksheet line.

    Args:
        source_currency: Original line currency.
        target_currency: Valuation currency, normally EUR.
        exchange_rate: ECB exchange rate used by the valuation result.
        invoice_date: Invoice date used to select the customs rate.
        source: Exchange-rate source label.
        review_required: Whether reviewer action is needed.
    """

    source_currency: str
    target_currency: str = "EUR"
    exchange_rate: Decimal | None = None
    invoice_date: date
    source: str = "ECB customs exchange rate"
    review_required: bool = False


class DeclarationValuationDeclarationCurrencyOutput(BaseModel):
    """Converted declaration-currency values for a worksheet line.

    Args:
        source_currency: Currency of the source worksheet amount, normally EUR.
        currency: Target declaration currency.
        customs_value: Customs value in the declaration currency.
        duty_amount: Duty amount in the declaration currency when available.
        total_landed_cost: Landed cost in declaration currency when available.
        exchange_rate: Exchange rate from source currency to declaration currency.
        exchange_rate_source: Source label for the exchange rate.
        exchange_rate_date: Date basis for the exchange rate.
        review_required: Whether reviewer action is needed before filing.
        notes: Conversion notes shown in audit snapshots.
    """

    source_currency: str = "EUR"
    currency: str = "EUR"
    customs_value: Decimal | None = None
    duty_amount: Decimal | None = None
    total_landed_cost: Decimal | None = None
    exchange_rate: Decimal | None = None
    exchange_rate_source: str = ""
    exchange_rate_date: date | None = None
    review_required: bool = False
    notes: list[str] = Field(default_factory=list)


class DeclarationValuationDutyWorksheet(BaseModel):
    """Duty calculation state for a declaration valuation line.

    Args:
        duty_rate: Ad valorem duty rate percentage, when available.
        duty_amount: Duty amount in EUR, when calculated or overridden.
        total_landed_cost: Customs value plus duty amount.
        duty_expression: Structured TARIC duty expression, if available.
        duty_expression_text: Human-readable duty expression.
        status: Whether duty is calculated, missing, or requires manual calculation.
        overridden: Whether reviewer duty override was applied.
        note: Reviewer-facing duty note.
    """

    duty_rate: Decimal | None = None
    duty_amount: Decimal | None = None
    total_landed_cost: Decimal | None = None
    duty_expression: DutyExpression | None = None
    duty_expression_text: str | None = None
    status: DutyWorksheetStatus = "missing"
    overridden: bool = False
    note: str = ""


class DeclarationValuationReviewAction(BaseModel):
    """Worksheet review action for line or shipment approval.

    Args:
        action_id: Stable action identifier.
        label: Human-readable action label.
        severity: Review severity.
        reason: Reviewer-facing explanation.
        line_id: Line identifier when action is line-specific.
        field_path: Field path related to the action.
        article: UCC article or source basis.
        blocking: Whether approval should wait for this action.
    """

    action_id: str
    label: str
    severity: ReviewSeverity
    reason: str
    line_id: str | None = None
    field_path: str | None = None
    article: str | None = None
    blocking: bool = False


class DeclarationValuationLineWorksheet(BaseModel):
    """Reviewer-facing valuation and duty worksheet for one declaration line.

    Args:
        line_id: Declaration line identifier.
        description: Goods description.
        valuation_input: Valuation input after allocation and overrides.
        valuation_result: Valuation result from the orchestrator.
        cascade_review: Reused SPR-039 Article 70-74 cascade review contract.
        currency_conversion: Currency conversion evidence.
        declaration_currency_output: Converted declaration-currency values
            when the filing currency differs from the EUR worksheet base.
        additions: Article 71 additions from the cascade review.
        deductions: Article 72 deductions from the cascade review.
        duty: Duty calculation state.
        reviewer_overrides: Overrides applied to this line.
        review_actions: Required reviewer actions.
        source_references: Source anchors or evidence labels.
        can_approve: Whether the line can advance without blocking actions.
    """

    line_id: str
    description: str
    valuation_input: ValuationInput
    valuation_result: ValuationResult
    cascade_review: ValuationCascadeReview
    currency_conversion: DeclarationValuationCurrencyConversion
    declaration_currency_output: DeclarationValuationDeclarationCurrencyOutput | None = None
    additions: list[ValuationAdjustmentReview] = Field(default_factory=list)
    deductions: list[ValuationAdjustmentReview] = Field(default_factory=list)
    duty: DeclarationValuationDutyWorksheet = Field(default_factory=DeclarationValuationDutyWorksheet)
    reviewer_overrides: list[DeclarationValuationReviewerOverride] = Field(default_factory=list)
    review_actions: list[DeclarationValuationReviewAction] = Field(default_factory=list)
    source_references: list[str] = Field(default_factory=list)
    can_approve: bool = False


class DeclarationValuationWorksheet(BaseModel):
    """Shipment-level declaration valuation worksheet.

    Args:
        shipment_id: Shipment or batch identifier.
        created_at: Worksheet creation timestamp.
        shipment: Shipment valuation input after overrides.
        lines: Line worksheets.
        reviewer_overrides: All applied reviewer overrides.
        review_actions: Shipment and line review actions.
        charge_sections: Fixed decision sections for every valuation charge family.
        total_customs_value_eur: Sum of line customs values in EUR.
        total_duty_amount_eur: Sum of calculated or overridden duty amounts.
        total_landed_cost_eur: Customs value plus duty where available.
        declaration_currency: Target declaration currency for presentation.
        total_customs_value_declaration_currency: Customs value converted to
            declaration currency when available.
        total_duty_amount_declaration_currency: Duty amount converted to
            declaration currency when available.
        total_landed_cost_declaration_currency: Landed cost converted to
            declaration currency when available.
        declaration_exchange_rate: Exchange rate used for declaration currency.
        declaration_exchange_rate_source: Source label for the rate.
        declaration_exchange_rate_date: Date basis for the rate.
        can_approve: Whether the shipment can advance without blocking actions.
        summary: Compact reviewer-facing summary.
    """

    shipment_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    shipment: DeclarationValuationShipmentInput
    lines: list[DeclarationValuationLineWorksheet] = Field(default_factory=list)
    reviewer_overrides: list[DeclarationValuationReviewerOverride] = Field(default_factory=list)
    review_actions: list[DeclarationValuationReviewAction] = Field(default_factory=list)
    charge_sections: list[DeclarationValuationChargeSection] = Field(default_factory=list)
    total_customs_value_eur: Decimal = Decimal("0")
    total_duty_amount_eur: Decimal | None = Decimal("0")
    total_landed_cost_eur: Decimal | None = None
    declaration_currency: str = "EUR"
    total_customs_value_declaration_currency: Decimal | None = None
    total_duty_amount_declaration_currency: Decimal | None = None
    total_landed_cost_declaration_currency: Decimal | None = None
    declaration_exchange_rate: Decimal | None = None
    declaration_exchange_rate_source: str = ""
    declaration_exchange_rate_date: date | None = None
    can_approve: bool = False
    summary: str = ""


class DeclarationValuationProvider(Protocol):
    """Async valuation provider used by declaration worksheets."""

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: DeclarationValuationItemInfo,
    ) -> ValuationResult:
        """Calculate a valuation result for one declaration line.

        Args:
            input_data: Prepared valuation input.
            item_info: TARIC and origin context.

        Returns:
            Valuation result with cascade and duty details where available.
        """


async def build_declaration_valuation_worksheet(
    worksheet_input: DeclarationValuationWorksheetInput,
    *,
    orchestrator: DeclarationValuationProvider | None = None,
) -> DeclarationValuationWorksheet:
    """Build a shipment valuation worksheet for declaration review.

    Args:
        worksheet_input: Shipment, line, and override facts.
        orchestrator: Optional valuation provider. Defaults to ValuationService.

    Returns:
        Shipment-level valuation worksheet with line totals and review actions.

    Raises:
        ValueError: If an override references an invalid field or line.
    """

    provider = orchestrator or ValuationService()

    shipment, lines = _apply_overrides(worksheet_input)
    _refresh_charge_decisions_after_overrides(
        shipment,
        worksheet_input.reviewer_overrides,
    )
    allocations = _shipment_line_allocations(shipment, lines)
    line_worksheets = await asyncio.gather(
        *(
            _calculate_line_worksheet(
                line,
                shipment,
                allocation=allocations[index],
                provider=provider,
                overrides=[
                    override
                    for override in worksheet_input.reviewer_overrides
                    if override.scope == "line" and override.line_id == line.line_id
                ],
            )
            for index, line in enumerate(lines)
        )
    )
    line_worksheets = _apply_declaration_currency_outputs(shipment, list(line_worksheets))
    shipment_actions = _shipment_review_actions(shipment, line_worksheets)
    all_actions = shipment_actions + [
        action for line_worksheet in line_worksheets for action in line_worksheet.review_actions
    ]
    total_customs = sum((line.valuation_result.customs_value for line in line_worksheets), Decimal("0"))
    total_duty = sum((line.duty.duty_amount or Decimal("0") for line in line_worksheets), Decimal("0"))
    total_landed = (
        total_customs + total_duty if all(line.duty.status == "calculated" for line in line_worksheets) else None
    )
    declaration_currency = _declaration_currency(shipment)
    declaration_rate, declaration_rate_source, declaration_rate_date = _declaration_currency_rate(shipment)
    can_approve = not any(action.blocking for action in all_actions)
    return DeclarationValuationWorksheet(
        shipment_id=shipment.shipment_id,
        shipment=shipment,
        lines=line_worksheets,
        reviewer_overrides=list(worksheet_input.reviewer_overrides),
        review_actions=all_actions,
        charge_sections=_valuation_charge_sections(shipment.charge_decisions),
        total_customs_value_eur=_money(total_customs),
        total_duty_amount_eur=_money(total_duty),
        total_landed_cost_eur=_money(total_landed) if total_landed is not None else None,
        declaration_currency=declaration_currency,
        total_customs_value_declaration_currency=_sum_declaration_currency_values(
            line_worksheets,
            "customs_value",
        ),
        total_duty_amount_declaration_currency=_sum_declaration_currency_values(
            line_worksheets,
            "duty_amount",
        ),
        total_landed_cost_declaration_currency=_sum_declaration_currency_values(
            line_worksheets,
            "total_landed_cost",
        ),
        declaration_exchange_rate=declaration_rate,
        declaration_exchange_rate_source=declaration_rate_source,
        declaration_exchange_rate_date=declaration_rate_date,
        can_approve=can_approve,
        summary=_worksheet_summary(line_worksheets, all_actions, total_customs, total_duty),
    )


_VALUATION_CHARGE_SECTION_LABELS: tuple[
    tuple[ValuationChargeSectionKey, str],
    ...,
] = (
    ("invoice_value", "Invoice value"),
    ("deductions_credit_notes", "Deductions and credit notes"),
    ("cif_included_charges", "Charges already included in CIF/CIP value"),
    ("insurance", "Insurance"),
    ("freight", "Freight to the EU border"),
    ("port_service_charges", "Port and service charges"),
    ("post_import_transport", "Post-import transport"),
    ("vat_only_charges", "VAT-only charges"),
)


def _valuation_charge_sections(
    decisions: list[DeclarationValuationChargeDecision],
) -> list[DeclarationValuationChargeSection]:
    """Group charge decisions into a stable, complete section order."""

    return [
        DeclarationValuationChargeSection(
            section_key=section_key,
            label=label,
            charges=[decision.model_copy(deep=True) for decision in decisions if decision.section_key == section_key],
        )
        for section_key, label in _VALUATION_CHARGE_SECTION_LABELS
    ]


def build_declaration_valuation_line_worksheet(
    line: DeclarationValuationLineInput,
    shipment: DeclarationValuationShipmentInput,
    *,
    valuation_input: ValuationInput,
    result: ValuationResult,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
) -> DeclarationValuationLineWorksheet:
    """Build one line worksheet from an existing valuation result.

    Args:
        line: Line-level declaration valuation input.
        shipment: Shipment-level valuation input.
        valuation_input: Prepared valuation input used for calculation.
        result: Valuation result produced by the valuation orchestrator.
        reviewer_overrides: Overrides applied to this line.

    Returns:
        Reviewer-facing line valuation worksheet.
    """

    item_info = DeclarationValuationItemInfo(
        taric_code=line.taric_code,
        country_of_origin=line.origin_country,
        duty_treatment_country=line.duty_treatment_country,
        description=line.description,
    )
    cascade_review = result.cascade_review or build_valuation_cascade_review(
        valuation_input,
        result,
        item_info=item_info,
    )
    result_copy = result.model_copy(update={"cascade_review": cascade_review}, deep=True)
    duty = _duty_worksheet(result_copy, line)
    review_actions = _line_review_actions(
        line=line,
        result=result_copy,
        cascade_review=cascade_review,
        duty=duty,
    )
    return DeclarationValuationLineWorksheet(
        line_id=line.line_id,
        description=line.description,
        valuation_input=valuation_input,
        valuation_result=result_copy,
        cascade_review=cascade_review,
        currency_conversion=_currency_conversion(valuation_input, result_copy),
        additions=list(cascade_review.additions),
        deductions=list(cascade_review.deductions),
        duty=duty,
        reviewer_overrides=reviewer_overrides or [],
        review_actions=review_actions,
        source_references=list(line.source_references),
        can_approve=not any(action.blocking for action in review_actions),
    )


async def _calculate_line_worksheet(
    line: DeclarationValuationLineInput,
    shipment: DeclarationValuationShipmentInput,
    *,
    allocation: _LineAllocation,
    provider: DeclarationValuationProvider,
    overrides: list[DeclarationValuationReviewerOverride],
) -> DeclarationValuationLineWorksheet:
    valuation_input = _valuation_input_for_line(line, shipment, allocation)
    submitted_valuation_input = valuation_input.model_copy(deep=True)
    result = await provider.calculate(
        valuation_input,
        DeclarationValuationItemInfo(
            taric_code=line.taric_code,
            country_of_origin=line.origin_country,
            duty_treatment_country=line.duty_treatment_country,
            description=line.description,
        ),
    )
    result = _reconcile_transaction_value_result(
        submitted_valuation_input,
        result,
    )
    return build_declaration_valuation_line_worksheet(
        line,
        shipment,
        valuation_input=valuation_input,
        result=result,
        reviewer_overrides=overrides,
    )


def _reconcile_transaction_value_result(
    submitted_input: ValuationInput,
    result: ValuationResult,
) -> ValuationResult:
    """Reconcile Method A arithmetic to the deterministic submitted ledger.

    The provider remains responsible for legal-method selection and FX lookup.
    Once Method A is selected, however, it cannot silently omit a sourced
    Article 71/72 amount from the arithmetic.
    """

    method = result.valuation_method.casefold()
    if "transaction value" not in method and "method a" not in method:
        return result
    if submitted_input.calculation_blockers or result.calculation_blockers:
        return result
    if result.currency.strip().upper() != "EUR":
        return result

    ledger_input = submitted_input.model_copy(deep=True)
    IncotermPreprocessor().enrich(ledger_input)
    if ledger_input.calculation_blockers:
        return result

    source_total = (
        ledger_input.base_price
        + sum(ledger_input.additions.model_dump().values(), Decimal("0"))
        - sum(ledger_input.deductions.model_dump().values(), Decimal("0"))
    )
    if source_total < 0:
        return result

    if ledger_input.currency.strip().upper() == "EUR":
        multiplier = Decimal("1")
    elif (
        result.exchange_rate_used is not None
        and ledger_input.base_price > 0
        and result.transaction_value > 0
    ):
        multiplier = result.transaction_value / ledger_input.base_price
    else:
        return result

    expected_customs_value = _money(source_total * multiplier)
    if _money(result.customs_value) == expected_customs_value:
        return result

    duty_amount = result.duty_amount
    total_landed_cost = result.total_landed_cost
    if result.duty_expression is None and result.duty_rate is not None and result.duty_rate >= 0:
        duty_amount = _money(expected_customs_value * result.duty_rate / Decimal("100"))
        total_landed_cost = _money(expected_customs_value + duty_amount)

    breakdown = result.breakdown
    if breakdown is not None:
        additions_eur = _money(
            sum(ledger_input.additions.model_dump().values(), Decimal("0")) * multiplier
        )
        deductions_eur = _money(
            sum(ledger_input.deductions.model_dump().values(), Decimal("0")) * multiplier
        )
        breakdown = breakdown.model_copy(
            update={
                "base_eur": _money(ledger_input.base_price * multiplier),
                "additions_eur": additions_eur,
                "deductions_eur": deductions_eur,
                "total_eur": expected_customs_value,
            },
            deep=True,
        )

    note = f"customs_value_reconciled_to_valuation_ledger={expected_customs_value:.2f} EUR"
    notes = list(result.notes)
    if note not in notes:
        notes.append(note)
    return result.model_copy(
        update={
            "customs_value": expected_customs_value,
            "duty_amount": duty_amount,
            "total_landed_cost": total_landed_cost,
            "breakdown": breakdown,
            "notes": notes,
        },
        deep=True,
    )


def _valuation_input_for_line(
    line: DeclarationValuationLineInput,
    shipment: DeclarationValuationShipmentInput,
    allocation: _LineAllocation,
) -> ValuationInput:
    additions = _combine_additions(line.additions, allocation.additions)
    deductions = _combine_deductions(line.deductions, allocation.deductions)
    source_provenance = [
        EvidenceProvenance(
            source_document=reference,
            source_type="declaration_reference",
            field_path=f"declaration_valuation.{line.line_id}",
            excerpt=reference,
            confidence=0.75,
        )
        for reference in line.source_references
    ]
    valuation_input = ValuationCanonicalFacts(
        base_price=line.invoice_value,
        currency=line.currency or shipment.currency,
        invoice_date=shipment.customs_date or line.invoice_date or shipment.invoice_date,
        incoterm=line.incoterm or shipment.incoterm,
        incoterm_named_place=line.incoterm_named_place or shipment.incoterm_named_place,
        quantity=line.quantity,
        unit=line.unit,
        freight_to_eu_border=_line_or_allocated(line.freight_to_eu_border, allocation.freight_to_eu_border),
        freight_internal_eu=_line_or_allocated(line.freight_internal_eu, allocation.freight_internal_eu),
        freight_split_detected=line.freight_split_detected or shipment.freight_split_detected,
        insurance_cost=_line_or_allocated(line.insurance_cost, allocation.insurance_cost),
        allow_insurance_estimate=False,
        additions=additions,
        deductions=deductions,
        buyer_seller_related=(
            shipment.buyer_seller_related if line.buyer_seller_related is None else line.buyer_seller_related
        ),
        relationship_justified=(
            shipment.relationship_justified if line.relationship_justified is None else line.relationship_justified
        ),
        manual_customs_value=line.manual_customs_value,
        manual_method_details=line.manual_method_details,
        reverse_d_e=shipment.reverse_d_e if line.reverse_d_e is None else line.reverse_d_e,
        source_provenance=source_provenance,
    ).to_input()
    if shipment.method_a_evidence is not None:
        valuation_input.valuation_execution_mode = "batch_filing"
        apply_method_a_document_evidence(valuation_input, shipment.method_a_evidence)
    apply_dap_no_separable_deduction_warning(valuation_input)
    for note in shipment.notes:
        if note not in valuation_input.warnings:
            valuation_input.warnings.append(note)
        if note == UNSPLIT_FREIGHT_ASSUMPTION_CODE:
            if note not in valuation_input.review_required_assumptions:
                valuation_input.review_required_assumptions.append(note)
            valuation_input.requires_human_review = True
    valuation_input.warnings.append(allocation.audit_note)
    return valuation_input


def apply_method_a_document_evidence(
    valuation_input: ValuationInput,
    evidence: DeclarationMethodAEvidenceProfile,
) -> ValuationInput:
    """Apply document-alignment evidence to Method A eligibility.

    Args:
        valuation_input: Canonical valuation input to annotate.
        evidence: Document evidence profile for Method A use.

    Returns:
        The same valuation input with eligibility facts and warnings updated.
    """

    if not evidence.supports_method_a_sale_for_export:
        missing = ", ".join(evidence.missing_required_evidence)
        if missing:
            warning = f"Method A sale-for-export inference withheld; missing evidence: {missing}."
            if warning not in valuation_input.warnings:
                valuation_input.warnings.append(warning)
        for conflict in evidence.conflicts:
            warning = f"Method A sale-for-export inference withheld; conflicting evidence: {conflict}."
            if warning not in valuation_input.warnings:
                valuation_input.warnings.append(warning)
        return valuation_input

    facts = valuation_input.method_a_eligibility or MethodAEligibilityFacts()
    evidence_refs = [*facts.evidence, *evidence.evidence_refs]
    valuation_input.method_a_eligibility = facts.model_copy(
        update={
            "sale_for_export_to_eu_confirmed": True,
            "evidence": _dedupe_provenance(evidence_refs),
        },
        deep=True,
    )
    for reference in evidence.evidence_refs:
        if reference not in valuation_input.source_provenance:
            valuation_input.source_provenance.append(reference)
    warning = evidence.inference_note
    if warning not in valuation_input.warnings:
        valuation_input.warnings.append(warning)
    if evidence.ignored_non_goods_invoice_refs:
        ignored = ", ".join(evidence.ignored_non_goods_invoice_refs)
        service_warning = f"Excluded non-goods invoice(s) from transaction value: {ignored}."
        if service_warning not in valuation_input.warnings:
            valuation_input.warnings.append(service_warning)
    return valuation_input


def apply_dap_no_separable_deduction_warning(valuation_input: ValuationInput) -> ValuationInput:
    """Record a DAP destination warning without creating a deduction.

    Args:
        valuation_input: Canonical valuation input to annotate.

    Returns:
        The same valuation input with a non-blocking warning when applicable.
    """

    incoterm = (valuation_input.incoterm or "").strip().upper()
    if incoterm != "DAP":
        return valuation_input
    if valuation_input.freight_internal_eu is not None and valuation_input.freight_internal_eu > 0:
        return valuation_input
    place = valuation_input.incoterm_named_place or "destination"
    warning = (
        f"DAP {place} includes delivery to the named destination; no separable post-border deduction was evidenced."
    )
    if warning not in valuation_input.warnings:
        valuation_input.warnings.append(warning)
    return valuation_input


def _apply_overrides(
    worksheet_input: DeclarationValuationWorksheetInput,
) -> tuple[DeclarationValuationShipmentInput, list[DeclarationValuationLineInput]]:
    shipment = worksheet_input.shipment.model_copy(deep=True)
    lines = [line.model_copy(deep=True) for line in worksheet_input.lines]
    line_by_id = {line.line_id: line for line in lines}
    for override in worksheet_input.reviewer_overrides:
        if override.scope == "shipment":
            _apply_override_to_model(shipment, override, shipment_scope=True)
            continue
        if override.line_id is None or override.line_id not in line_by_id:
            raise ValueError(f"line override {override.override_id} references an unknown line")
        _apply_override_to_model(line_by_id[override.line_id], override, shipment_scope=False)
    return shipment, lines


def _refresh_charge_decisions_after_overrides(
    shipment: DeclarationValuationShipmentInput,
    overrides: list[DeclarationValuationReviewerOverride],
) -> None:
    """Refresh the charge ledger after shipment valuation facts are overridden."""

    relevant = {
        override.field_path: override
        for override in overrides
        if override.scope == "shipment"
        and override.field_path
        in {
            "currency",
            "freight_internal_eu",
            "freight_to_eu_border",
            "incoterm",
            "incoterm_named_place",
            "insurance_cost",
        }
    }
    if not relevant:
        return

    decisions = [decision.model_copy(deep=True) for decision in shipment.charge_decisions]
    for field_path, prefix, section_key, label, charge_decision, legal_category in (
        (
            "freight_to_eu_border",
            "freight-to-border",
            "freight",
            "Freight to the EU border",
            "include",
            "UCC Article 71(1)(e)(i)",
        ),
        (
            "freight_internal_eu",
            "freight-internal-eu",
            "post_import_transport",
            "Post-import transport",
            "exclude",
            "UCC Article 72(a)",
        ),
        (
            "insurance_cost",
            "insurance-to-border",
            "insurance",
            "Insurance to the EU border",
            "include",
            "UCC Article 71(1)(e)(i)",
        ),
    ):
        override = relevant.get(field_path)
        if override is None:
            continue
        for index, decision in enumerate(decisions):
            matches_override = decision.charge_id.startswith(prefix) or (
                field_path == "freight_internal_eu" and decision.section_key == "post_import_transport"
            )
            if not matches_override:
                continue
            decisions[index] = decision.model_copy(
                update={
                    "section_key": section_key,
                    "decision": "review_required",
                    "reason": (
                        f"{decision.reason} Original source amount superseded by "
                        f"reviewer override {override.override_id}; retained for audit."
                    ),
                    "review_required": True,
                    "customs_value_decision": "review_required",
                    "import_vat_decision": "review_required",
                    "customs_value_reason": (
                        f"{decision.customs_value_reason} Original source amount "
                        f"superseded by reviewer override {override.override_id}."
                    ),
                    "import_vat_reason": (
                        f"{decision.import_vat_reason} Original source amount "
                        f"superseded by reviewer override {override.override_id}."
                    ),
                    "customs_value_review_required": True,
                    "import_vat_review_required": True,
                }
            )
        amount = getattr(shipment, field_path)
        if amount is None:
            continue
        decisions.append(
            DeclarationValuationChargeDecision(
                charge_id=f"{prefix}-override-{override.override_id}",
                section_key=section_key,
                label=label,
                amount=amount,
                currency=shipment.currency,
                source_document=f"reviewer_override:{override.override_id}",
                source_field=field_path,
                decision=charge_decision,
                reason=f"Reviewer override: {override.reason}",
                legal_category=legal_category,
                review_required=field_path == "freight_internal_eu",
                service_type=(
                    "insurance"
                    if field_path == "insurance_cost"
                    else "post_import_transport"
                    if field_path == "freight_internal_eu"
                    else "freight"
                ),
                route_segment=(
                    "post_entry"
                    if field_path == "freight_internal_eu"
                    else "to_eu_border"
                ),
                included_in_invoice="not_included",
                evidence_refs=[
                    EvidenceProvenance(
                        source_document=f"reviewer_override:{override.override_id}",
                        source_type="reviewer_override",
                        field_path=field_path,
                    )
                ],
                customs_value_decision=charge_decision,
                import_vat_decision=(
                    "review_required"
                    if field_path == "freight_internal_eu"
                    else "already_included"
                ),
                customs_value_reason=f"Reviewer override: {override.reason}",
                import_vat_reason=(
                    "Confirm first-destination inclusion for the reviewed post-entry amount."
                    if field_path == "freight_internal_eu"
                    else "The reviewed addition is represented in customs value and must not be added twice."
                ),
                customs_value_review_required=False,
                import_vat_review_required=field_path == "freight_internal_eu",
            )
        )

    incoterm_changed = bool({"incoterm", "incoterm_named_place"}.intersection(relevant))
    freight_treatment_changed = incoterm_changed or "freight_to_eu_border" in relevant
    insurance_treatment_changed = incoterm_changed or "insurance_cost" in relevant
    refreshed: list[DeclarationValuationChargeDecision] = []
    for decision in decisions:
        refresh_treatment = (freight_treatment_changed and decision.charge_id.startswith("freight-to-border")) or (
            insurance_treatment_changed and decision.charge_id.startswith("insurance-to-border")
        )
        refreshed_decision = _refresh_border_charge_treatment(decision, shipment) if refresh_treatment else decision
        if shipment.currency and refreshed_decision.currency and refreshed_decision.currency != shipment.currency:
            refreshed_decision = refreshed_decision.model_copy(
                update={
                    "reason": (
                        f"{refreshed_decision.reason} Source currency "
                        f"{refreshed_decision.currency} differs from overridden "
                        f"transaction currency {shipment.currency}; confirm conversion."
                    ),
                    "review_required": True,
                    "customs_value_decision": "review_required",
                    "import_vat_decision": "review_required",
                    "customs_value_reason": (
                        f"{refreshed_decision.customs_value_reason} Confirm the overridden currency conversion."
                    ),
                    "import_vat_reason": (
                        f"{refreshed_decision.import_vat_reason} Confirm the overridden currency conversion."
                    ),
                    "customs_value_review_required": True,
                    "import_vat_review_required": True,
                }
            )
        refreshed.append(refreshed_decision)
    shipment.charge_decisions = refreshed


def _refresh_border_charge_treatment(
    decision: DeclarationValuationChargeDecision,
    shipment: DeclarationValuationShipmentInput,
) -> DeclarationValuationChargeDecision:
    """Apply overridden Incoterm treatment to one operational border charge."""

    if "superseded by reviewer override" in decision.reason.casefold():
        return decision
    if decision.charge_id.startswith("freight-to-border"):
        included = _override_incoterm_includes_freight(shipment)
        unallocated = not included and shipment.freight_to_eu_border is None
        allocated_under_included_terms = included and shipment.freight_to_eu_border is not None
        treatment = (
            "review_required"
            if decision.decision == "review_required" or allocated_under_included_terms or unallocated
            else "already_included"
            if included
            else "include"
        )
        treatment_reason = f"{decision.reason} " + (
            "Current reviewed terms include freight, but the operational amount remains allocated into the valuation; confirm whether to remove it to prevent double counting."
            if allocated_under_included_terms
            else "Current reviewed terms include freight to the EU border; do not add it again."
            if included
            else "Current reviewed terms exclude freight from the price, but this source amount is not allocated into the valuation; reviewer action is required."
            if unallocated
            else "Current reviewed terms do not include freight to the EU border; treat it as an Article 71 addition."
        )
        return decision.model_copy(
            update={
                "section_key": (
                    "cif_included_charges" if included and not allocated_under_included_terms else "freight"
                ),
                "decision": treatment,
                "reason": treatment_reason,
                "review_required": (decision.review_required or unallocated or allocated_under_included_terms),
                "route_segment": (
                    "unallocated_pre_post_entry"
                    if unallocated and (shipment.incoterm or "").upper() == "FCA"
                    else "to_eu_border"
                ),
                "included_in_invoice": "included" if included else "not_included",
                "customs_value_decision": treatment,
                "import_vat_decision": (
                    "review_required" if treatment == "review_required" else "already_included"
                ),
                "customs_value_reason": treatment_reason,
                "import_vat_reason": (
                    "Confirm route/first-destination treatment."
                    if treatment == "review_required"
                    else "The freight is already represented in customs value."
                ),
                "customs_value_review_required": treatment == "review_required",
                "import_vat_review_required": treatment == "review_required",
            }
        )
    if decision.charge_id.startswith("insurance-to-border"):
        included = _override_incoterm_includes_insurance(shipment)
        unallocated = not included and shipment.insurance_cost is None
        allocated_under_included_terms = included and shipment.insurance_cost is not None
        treatment = (
            "review_required"
            if decision.decision == "review_required" or allocated_under_included_terms or unallocated
            else "already_included"
            if included
            else "include"
        )
        treatment_reason = f"{decision.reason} " + (
            "Current reviewed terms include insurance, but the operational amount remains allocated into the valuation; confirm whether to remove it to prevent double counting."
            if allocated_under_included_terms
            else "Current reviewed terms include border insurance; do not add it again."
            if included
            else "Current reviewed terms exclude insurance from the price, but this source amount is not allocated into the valuation; reviewer action is required."
            if unallocated
            else "Current reviewed terms do not include border insurance; treat it as an Article 71 addition."
        )
        return decision.model_copy(
            update={
                "section_key": (
                    "cif_included_charges" if included and not allocated_under_included_terms else "insurance"
                ),
                "decision": treatment,
                "reason": treatment_reason,
                "review_required": (decision.review_required or unallocated or allocated_under_included_terms),
                "included_in_invoice": "included" if included else "not_included",
                "customs_value_decision": treatment,
                "import_vat_decision": (
                    "review_required" if treatment == "review_required" else "already_included"
                ),
                "customs_value_reason": treatment_reason,
                "import_vat_reason": (
                    "Confirm premium/import-VAT treatment."
                    if treatment == "review_required"
                    else "The insurance is already represented in customs value."
                ),
                "customs_value_review_required": treatment == "review_required",
                "import_vat_review_required": treatment == "review_required",
            }
        )
    return decision


def _override_incoterm_includes_freight(
    shipment: DeclarationValuationShipmentInput,
) -> bool:
    code = (shipment.incoterm or "").upper()
    if code in {"CFR", "CPT"}:
        return True
    return code in {"CIF", "CIP"} and _override_named_place_is_eu(shipment.incoterm_named_place)


def _override_incoterm_includes_insurance(
    shipment: DeclarationValuationShipmentInput,
) -> bool:
    return (shipment.incoterm or "").upper() in {
        "CIF",
        "CIP",
    } and _override_named_place_is_eu(shipment.incoterm_named_place)


def _override_named_place_is_eu(named_place: str | None) -> bool:
    text = (named_place or "").casefold()
    return any(
        token in text
        for token in (
            "varna",
            "burgas",
            "sofia",
            "bulgaria",
            "българия",
            "rotterdam",
            "hamburg",
            "piraeus",
        )
    )


def _apply_override_to_model(
    target: DeclarationValuationShipmentInput | DeclarationValuationLineInput,
    override: DeclarationValuationReviewerOverride,
    *,
    shipment_scope: bool,
) -> None:
    field_path = override.field_path.strip()
    if field_path.startswith("additions."):
        _set_nested_decimal(target.additions, field_path.split(".", 1)[1], override)
        return
    if field_path.startswith("deductions."):
        _set_nested_decimal(target.deductions, field_path.split(".", 1)[1], override)
        return

    decimal_fields = _DECIMAL_SHIPMENT_FIELDS if shipment_scope else _DECIMAL_LINE_FIELDS
    string_fields = _STRING_SHIPMENT_FIELDS if shipment_scope else _STRING_LINE_FIELDS
    bool_fields = _BOOL_SHIPMENT_FIELDS if shipment_scope else _BOOL_LINE_FIELDS

    if field_path in decimal_fields:
        setattr(target, field_path, _decimal_from_override(override))
        return
    if field_path in string_fields:
        setattr(target, field_path, None if override.value is None else str(override.value))
        return
    if field_path in bool_fields:
        setattr(target, field_path, _bool_from_override(override))
        return
    if not shipment_scope and field_path == "invoice_date":
        setattr(target, field_path, _date_from_override(override))
        return
    raise ValueError(f"unsupported valuation override field: {override.field_path}")


def _set_nested_decimal(
    target: Additions | Deductions,
    field_name: str,
    override: DeclarationValuationReviewerOverride,
) -> None:
    if field_name not in type(target).model_fields:
        raise ValueError(f"unsupported valuation override field: {override.field_path}")
    setattr(target, field_name, _decimal_from_override(override))


def _decimal_from_override(override: DeclarationValuationReviewerOverride) -> Decimal:
    if override.value is None or isinstance(override.value, bool):
        raise ValueError(f"override {override.override_id} requires a numeric value")
    return Decimal(str(override.value))


def _bool_from_override(override: DeclarationValuationReviewerOverride) -> bool:
    if isinstance(override.value, bool):
        return override.value
    if isinstance(override.value, str):
        normalized = override.value.strip().lower()
        if normalized in {"true", "yes", "1"}:
            return True
        if normalized in {"false", "no", "0"}:
            return False
    raise ValueError(f"override {override.override_id} requires a boolean value")


def _date_from_override(override: DeclarationValuationReviewerOverride) -> date:
    if not isinstance(override.value, str):
        raise ValueError(f"override {override.override_id} requires an ISO date value")
    return date.fromisoformat(override.value)


def _line_value_shares(lines: list[DeclarationValuationLineInput]) -> list[Decimal]:
    total = sum((line.invoice_value for line in lines), Decimal("0"))
    if total <= 0:
        equal_share = Decimal("1") / Decimal(len(lines))
        return [equal_share for _line in lines]
    return [line.invoice_value / total for line in lines]


def _shipment_line_allocations(
    shipment: DeclarationValuationShipmentInput,
    lines: list[DeclarationValuationLineInput],
) -> list[_LineAllocation]:
    basis = [line.invoice_value for line in lines]
    if sum(basis, Decimal("0")) <= 0:
        basis = [Decimal("1") for _line in lines]
    shares = _line_value_shares(lines)

    freight_to_border = _allocate_optional(shipment.freight_to_eu_border, basis)
    freight_internal = _allocate_optional(shipment.freight_internal_eu, basis)
    insurance = _allocate_optional(shipment.insurance_cost, basis)
    addition_allocations = {
        field_name: allocate_largest_remainder(
            basis,
            Decimal(str(getattr(shipment.additions, field_name))),
            total_share=sum(basis, Decimal("0")),
        )
        for field_name in Additions.model_fields
    }
    deduction_allocations = {
        field_name: allocate_largest_remainder(
            basis,
            Decimal(str(getattr(shipment.deductions, field_name))),
            total_share=sum(basis, Decimal("0")),
        )
        for field_name in Deductions.model_fields
    }

    audit_note = (
        "Shipment-level valuation costs apportioned by invoice line value using "
        "largest-remainder cent allocation; per-component line sums reconcile exactly "
        "to shipment totals."
    )
    return [
        _LineAllocation(
            share=shares[index],
            freight_to_eu_border=freight_to_border[index],
            freight_internal_eu=freight_internal[index],
            insurance_cost=insurance[index],
            additions=Additions(**{field_name: values[index] for field_name, values in addition_allocations.items()}),
            deductions=Deductions(
                **{field_name: values[index] for field_name, values in deduction_allocations.items()}
            ),
            audit_note=audit_note,
        )
        for index, _line in enumerate(lines)
    ]


def _allocate_optional(
    amount: Decimal | None,
    basis: list[Decimal],
) -> list[Decimal | None]:
    if amount is None:
        return [None for _share in basis]
    return allocate_largest_remainder(
        basis,
        amount,
        total_share=sum(basis, Decimal("0")),
    )


def _line_or_allocated(
    line_amount: Decimal | None,
    allocated_amount: Decimal | None,
) -> Decimal | None:
    if line_amount is not None:
        return line_amount
    return allocated_amount


def _apply_declaration_currency_outputs(
    shipment: DeclarationValuationShipmentInput,
    lines: list[DeclarationValuationLineWorksheet],
) -> list[DeclarationValuationLineWorksheet]:
    """Attach declaration-currency conversions to each line worksheet."""

    currency = _declaration_currency(shipment)
    rate, source, rate_date = _declaration_currency_rate(shipment)
    for line in lines:
        output = _declaration_currency_output(
            line,
            currency=currency,
            rate=rate,
            source=source,
            rate_date=rate_date,
        )
        line.declaration_currency_output = output
        for note in output.notes:
            if note not in line.valuation_result.notes:
                line.valuation_result.notes.append(note)
    return lines


def _declaration_currency(shipment: DeclarationValuationShipmentInput) -> str:
    return (shipment.declaration_currency or "EUR").strip().upper() or "EUR"


def _declaration_currency_rate(
    shipment: DeclarationValuationShipmentInput,
) -> tuple[Decimal | None, str, date | None]:
    currency = _declaration_currency(shipment)
    rate_date = shipment.declaration_exchange_rate_date or shipment.invoice_date
    if currency == "EUR":
        return Decimal("1"), "No declaration currency conversion required", rate_date
    if shipment.declaration_exchange_rate is not None:
        return (
            shipment.declaration_exchange_rate,
            shipment.declaration_exchange_rate_source or "Reviewer-provided declaration exchange rate",
            rate_date,
        )
    if currency == "BGN":
        return _EUR_TO_BGN_FIXED_RATE, _EUR_TO_BGN_FIXED_RATE_SOURCE, rate_date
    return None, "", rate_date


def _declaration_currency_output(
    line: DeclarationValuationLineWorksheet,
    *,
    currency: str,
    rate: Decimal | None,
    source: str,
    rate_date: date | None,
) -> DeclarationValuationDeclarationCurrencyOutput:
    notes: list[str] = []
    if rate is None:
        notes.append(f"declaration_currency_rate_missing=EUR_to_{currency}")
        return DeclarationValuationDeclarationCurrencyOutput(
            currency=currency,
            exchange_rate=None,
            exchange_rate_source=source,
            exchange_rate_date=rate_date,
            review_required=True,
            notes=notes,
        )

    customs_value = _money(line.valuation_result.customs_value * rate)
    duty_amount = _money(line.duty.duty_amount * rate) if line.duty.duty_amount is not None else None
    total_landed = _money(line.duty.total_landed_cost * rate) if line.duty.total_landed_cost is not None else None
    if currency != "EUR":
        notes.append(f"exchange_basis=EUR_to_{currency}_{rate}")
    return DeclarationValuationDeclarationCurrencyOutput(
        currency=currency,
        customs_value=customs_value,
        duty_amount=duty_amount,
        total_landed_cost=total_landed,
        exchange_rate=rate,
        exchange_rate_source=source,
        exchange_rate_date=rate_date,
        notes=notes,
    )


def _sum_declaration_currency_values(
    lines: list[DeclarationValuationLineWorksheet],
    field_name: Literal["customs_value", "duty_amount", "total_landed_cost"],
) -> Decimal | None:
    values: list[Decimal] = []
    for line in lines:
        output = line.declaration_currency_output
        if output is None or output.review_required:
            return None
        value = getattr(output, field_name)
        if value is None:
            return None
        values.append(value)
    return _money(sum(values, Decimal("0")))


def _scale_additions(additions: Additions, share: Decimal) -> Additions:
    return Additions(
        **{field_name: _money(Decimal(str(value)) * share) for field_name, value in additions.model_dump().items()}
    )


def _scale_deductions(deductions: Deductions, share: Decimal) -> Deductions:
    return Deductions(
        **{field_name: _money(Decimal(str(value)) * share) for field_name, value in deductions.model_dump().items()}
    )


def _combine_additions(line_additions: Additions, shipment_additions: Additions) -> Additions:
    return Additions(
        **{
            field_name: Decimal(str(getattr(line_additions, field_name)))
            + Decimal(str(getattr(shipment_additions, field_name)))
            for field_name in Additions.model_fields
        }
    )


def _combine_deductions(line_deductions: Deductions, shipment_deductions: Deductions) -> Deductions:
    return Deductions(
        **{
            field_name: Decimal(str(getattr(line_deductions, field_name)))
            + Decimal(str(getattr(shipment_deductions, field_name)))
            for field_name in Deductions.model_fields
        }
    )


def _currency_conversion(
    valuation_input: ValuationInput,
    result: ValuationResult,
) -> DeclarationValuationCurrencyConversion:
    exchange_rate = Decimal("1") if valuation_input.currency == "EUR" else result.exchange_rate_used
    return DeclarationValuationCurrencyConversion(
        source_currency=valuation_input.currency,
        exchange_rate=exchange_rate,
        invoice_date=valuation_input.invoice_date,
        review_required=valuation_input.currency != "EUR" and exchange_rate is None,
    )


def _duty_worksheet(
    result: ValuationResult,
    line: DeclarationValuationLineInput,
) -> DeclarationValuationDutyWorksheet:
    duty_expression_text = (
        display_duty_expression(result.duty_expression) if result.duty_expression is not None else None
    )
    if line.duty_amount_override is not None:
        duty_amount = line.duty_amount_override
        duty_rate = line.duty_rate_override if line.duty_rate_override is not None else result.duty_rate
        return DeclarationValuationDutyWorksheet(
            duty_rate=duty_rate,
            duty_amount=_money(duty_amount),
            total_landed_cost=_money(result.customs_value + duty_amount),
            duty_expression=result.duty_expression,
            duty_expression_text=duty_expression_text,
            status="calculated",
            overridden=True,
            note="Reviewer duty amount override applied.",
        )
    if line.duty_rate_override is not None:
        duty_amount = result.customs_value * (line.duty_rate_override / Decimal("100"))
        return DeclarationValuationDutyWorksheet(
            duty_rate=line.duty_rate_override,
            duty_amount=_money(duty_amount),
            total_landed_cost=_money(result.customs_value + duty_amount),
            duty_expression=result.duty_expression,
            duty_expression_text=duty_expression_text,
            status="calculated",
            overridden=True,
            note="Reviewer duty rate override applied.",
        )
    if result.duty_expression is not None or result.duty_rate == Decimal("-1"):
        return DeclarationValuationDutyWorksheet(
            duty_rate=result.duty_rate,
            duty_amount=None,
            total_landed_cost=None,
            duty_expression=result.duty_expression,
            duty_expression_text=duty_expression_text,
            status="manual_required",
            note="Specific or compound duty expression requires reviewer calculation.",
        )
    if result.duty_rate is None or result.duty_amount is None:
        return DeclarationValuationDutyWorksheet(
            duty_rate=result.duty_rate,
            duty_amount=None,
            total_landed_cost=None,
            duty_expression=None,
            duty_expression_text=None,
            status="missing",
            note="Duty rate is missing and must be confirmed before declaration.",
        )
    return DeclarationValuationDutyWorksheet(
        duty_rate=result.duty_rate,
        duty_amount=_money(result.duty_amount),
        total_landed_cost=_money(result.total_landed_cost or result.customs_value + result.duty_amount),
        duty_expression=None,
        duty_expression_text=None,
        status="calculated",
        note="Duty amount calculated from customs value and ad valorem rate.",
    )


def _line_review_actions(
    *,
    line: DeclarationValuationLineInput,
    result: ValuationResult,
    cascade_review: ValuationCascadeReview,
    duty: DeclarationValuationDutyWorksheet,
) -> list[DeclarationValuationReviewAction]:
    actions: list[DeclarationValuationReviewAction] = []
    if result.valuation_method == "Failed":
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:valuation_failed",
                line_id=line.line_id,
                label="Resolve valuation failure",
                severity="blocking",
                reason=result.fallback_reason or "Valuation cascade did not produce a usable customs value.",
                blocking=True,
            )
        )
    for index, reason in enumerate(cascade_review.blocking_reasons, 1):
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:cascade_blocker:{index}",
                line_id=line.line_id,
                label="Resolve valuation cascade blocker",
                severity="blocking",
                reason=reason,
                blocking=True,
            )
        )
    if cascade_review.review_required:
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:cascade_review_required",
                line_id=line.line_id,
                label="Review UCC Article 70-74 cascade",
                severity="review_required",
                reason="Valuation cascade contains missing, estimated, or reviewer-controlled data.",
                blocking=False,
            )
        )
    if cascade_review.incoterm.review_required:
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:incoterm_review",
                line_id=line.line_id,
                label="Review Incoterm valuation treatment",
                severity="review_required",
                reason=cascade_review.incoterm.logic,
                field_path="incoterm",
                article="UCC Articles 71-72",
                blocking=False,
            )
        )
    if duty.status == "manual_required":
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:manual_duty_required",
                line_id=line.line_id,
                label="Calculate specific or compound duty",
                severity="blocking",
                reason=duty.note,
                field_path="duty_amount_override",
                blocking=True,
            )
        )
    elif duty.status == "missing":
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:duty_missing",
                line_id=line.line_id,
                label="Confirm duty rate",
                severity="blocking",
                reason=duty.note,
                field_path="duty_rate_override",
                blocking=True,
            )
        )
    if duty.overridden:
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{line.line_id}:duty_override_applied",
                line_id=line.line_id,
                label="Duty override applied",
                severity="info",
                reason=duty.note,
                field_path="duty_amount_override",
            )
        )
    return actions


def _shipment_review_actions(
    shipment: DeclarationValuationShipmentInput,
    lines: list[DeclarationValuationLineWorksheet],
) -> list[DeclarationValuationReviewAction]:
    actions: list[DeclarationValuationReviewAction] = []
    if shipment.buyer_seller_related and not shipment.relationship_justified:
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{shipment.shipment_id}:related_party_support",
                label="Confirm related-party arm's-length support",
                severity="blocking",
                reason="Related-party transactions need transfer-pricing or arm's-length support for Article 70.",
                field_path="relationship_justified",
                article="UCC Article 70(3)(d)",
                blocking=True,
            )
        )
    currencies = {line.valuation_input.currency for line in lines}
    if len(currencies) > 1:
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{shipment.shipment_id}:mixed_currency_apportionment",
                label="Review mixed-currency apportionment",
                severity="review_required",
                reason="Shipment-level costs were apportioned across lines with different source currencies.",
                blocking=False,
            )
        )
    if any(
        line.declaration_currency_output is not None and line.declaration_currency_output.review_required
        for line in lines
    ):
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{shipment.shipment_id}:declaration_exchange_rate_missing",
                label="Provide declaration exchange-rate basis",
                severity="blocking",
                reason=(
                    f"Declaration currency {_declaration_currency(shipment)} requires an auditable "
                    "exchange-rate source before filing."
                ),
                field_path="declaration_exchange_rate",
                blocking=True,
            )
        )
    for charge in shipment.charge_decisions:
        if not charge.review_required:
            continue
        blocks_customs_value = charge.customs_value_decision == "review_required"
        blocks_import_vat = charge.import_vat_decision == "review_required"
        blocks_charge = blocks_customs_value or blocks_import_vat
        actions.append(
            DeclarationValuationReviewAction(
                action_id=f"{shipment.shipment_id}:charge:{charge.charge_id}",
                label=f"Review {charge.label.casefold()} treatment",
                severity="blocking" if blocks_charge else "review_required",
                reason=(f"Customs value: {charge.customs_value_reason} Import VAT: {charge.import_vat_reason}"),
                field_path=charge.source_field or None,
                article=charge.legal_category,
                blocking=blocks_charge,
            )
        )
    return actions


def _worksheet_summary(
    lines: list[DeclarationValuationLineWorksheet],
    actions: list[DeclarationValuationReviewAction],
    total_customs: Decimal,
    total_duty: Decimal,
) -> str:
    blocking_count = sum(1 for action in actions if action.blocking)
    manual_duty_count = sum(1 for line in lines if line.duty.status == "manual_required")
    return (
        f"{len(lines)} line(s); customs value EUR {_money(total_customs)}; "
        f"duty EUR {_money(total_duty)}; {blocking_count} blocking action(s); "
        f"{manual_duty_count} manual duty calculation(s)."
    )


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _dedupe_provenance(records: list[EvidenceProvenance]) -> list[EvidenceProvenance]:
    seen: set[tuple[str, str, str, str, int | None]] = set()
    deduped: list[EvidenceProvenance] = []
    for record in records:
        key = (
            record.source_document,
            record.source_type,
            record.field_path,
            record.excerpt,
            record.page_number,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(record)
    return deduped
