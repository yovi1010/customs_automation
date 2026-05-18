"""
Unified Pydantic models for all customs assistant components.

This module defines the core data structures used throughout the application,
facilitating the flow of data between the Chat Interface, Batch Processor,
and Valuation logic.

Valuation Cascade Overview:
The models here support the hierarchical valuation process (Article 70-74 UCC):
1. Method A (Transaction Value): Primary method using `InvoiceAnalysis` and `ValuationInput`.
2. Method B (Identical Goods): Fallback using `HistoricalGoodsRepository` if Method A fails.
3. Method C (Similar Goods): Secondary fallback if Method B fails.

The `ValuationOrchestrator` manages this flow, converting `InvoiceAnalysis` -> `ValuationInput`
and generating a final `ValuationResult`.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, computed_field

# ============================================================================
# Enums
# ============================================================================


class ConfidenceLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class SessionStage(str, Enum):
    GREETING = "greeting"
    CLASSIFICATION = "classification"
    ECJ_SEARCH = "ecj_search"
    ORIGIN = "origin"
    VALUATION = "valuation"
    COMPLETE = "complete"


class OriginSubStage(str, Enum):
    """Sub-stages for conversational origin determination."""

    ASK_TARGET_MARKET = "ask_target_market"
    ASK_TRADE_DIRECTION = "ask_trade_direction"  # ORIG-015: Direction question
    ASK_AGREEMENT = "ask_agreement"
    ASK_PROOF = "ask_proof"  # ORIG-012: Proof check sub-stage
    ASK_CONSULT = "ask_consult"  # ORIG-012: Consult prompt for import
    ASK_DIRECT_TRANSPORT = "ask_direct_transport"  # MVP-205: Direct transport question
    ASK_MANUFACTURING = "ask_manufacturing"
    ASK_BOM = "ask_bom"
    ASK_INPUT_HS_CODES = "ask_input_hs_codes"  # ORIG-017: Input HS codes for CTH/CTSH rules
    DETERMINE = "determine"


class ValuationSubStage(str, Enum):
    """Sub-stages for conversational valuation."""

    ASK_VALUE = "ask_value"
    ASK_INCOTERM = "ask_incoterm"
    ASK_ADDITIONS = "ask_additions"
    ASK_DEDUCTIONS = "ask_deductions"
    ASK_RELATIONSHIP = "ask_relationship"
    ASK_TRANSFER_PRICING = "ask_transfer_pricing"
    ASK_ASSISTS_CHECK = "ask_assists_check"  # MVP-207: Art. 71(1)(b)(ii)
    ASK_ROYALTIES_CHECK = "ask_royalties_check"  # MVP-207: Art. 71(1)(c)
    ASK_RELATED_PARTY_CHECK = "ask_related_party_check"  # MVP-207: Art. 71(1)(a)
    ASK_METHOD_D = "ask_method_d"
    ASK_METHOD_E = "ask_method_e"
    CALCULATE = "calculate"


class Citation(BaseModel):
    """User-visible regulatory source citation.

    Args:
        source_type: Source family, such as HS note, agreement article, PSR, BTI, ECJ, or UCC.
        title: Human-readable source title.
        citation: Article, rule, code, or reference anchor.
        url_or_path: Source URL or local source path.
        effective_date: Effective date or date range text.
        excerpt: Short supporting excerpt.
        confidence: Retrieval/source confidence from 0.0 to 1.0.
    """

    source_type: str
    title: str
    citation: str
    url_or_path: str | None = None
    effective_date: str | None = None
    excerpt: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class LLMProvider(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"


# ============================================================================
# Classification Models
# ============================================================================


class Item(BaseModel):
    """Product to be classified."""

    description: str
    material: str | None = None
    intended_use: str | None = None
    country_of_origin: str | None = None
    taric_code: str | None = None  # Expected for valuation
    image_base64: str | None = None  # Optional product image
    language: str | None = None  # Language for response (e.g., "en", "bg")
    additional_context: str | None = (
        None  # Supporting doc context (material specs, intended use, etc.)
    )


class Alternative(BaseModel):
    """Alternative classification considered."""

    code: str
    description: str
    reason_rejected: str


class ClassificationResult(BaseModel):
    """Result of TARIC classification."""

    taric_code: str = Field(..., description="10-digit TARIC code")
    taric_code_formatted: str = Field(..., description="Formatted: XXXX.XX.XX.XX")
    description: str = Field(..., description="Official code description")
    confidence: ConfidenceLevel
    confidence_reasoning: str | None = Field(
        default=None, description="Why this confidence level was chosen"
    )
    reasoning: str = Field(..., description="Step-by-step reasoning citing legal notes")
    alternatives: list[Alternative] = Field(default_factory=list)
    legal_notes_used: list[str] = Field(default_factory=list)
    bti_references: list["BTIDecision"] = Field(default_factory=list)
    ecj_rulings: list["ECJRuling"] = Field(default_factory=list)
    regulatory_warnings: list["RegulatoryWarning"] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str | None = None

    # Lineage / audit fields (MVP-107)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used (e.g. openai)")
    model_id: str = Field(default="", description="LLM model identifier (e.g. gpt-5-mini)")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of decision")
    correlation_id: str = Field(default="", description="Session correlation ID")


class LegalContext(BaseModel):
    """Complete legal backing for a classification decision."""

    bti_decisions: list["BTIDecision"] = Field(default_factory=list)
    ecj_rulings: list["ECJRuling"] = Field(default_factory=list)
    gir_rules_applied: list[str] = Field(default_factory=list)
    cn_explanatory_notes: list[str] = Field(default_factory=list)
    audit_summary: str = ""  # LLM-generated summary for human review


class ClarificationRequest(BaseModel):
    """Request for additional information from user."""

    question: str
    options: list[str] = Field(default_factory=list)  # Suggested answers
    reason: str  # Why this info is needed


# ============================================================================
# ECJ Ruling Models
# ============================================================================

# ============================================================================
# BTI Models
# ============================================================================


class BTIDecision(BaseModel):
    """EU Binding Tariff Information decision."""

    bti_reference: str  # BTI_REFERENCE
    issuing_country: str  # ISSUING_COUNTRY
    nomenclature_code: str  # NOMENCLATURE_CODE
    description_of_goods: str  # DESCRIPTION_OF_GOODS
    classification_justification: str  # CLASSIFICATION_JUSTIFICATION
    keywords: str | None = None  # KEYWORDS
    start_date: str | None = None  # START_DATE_OF_VALIDITY
    end_date: str | None = None  # END_DATE_OF_VALIDITY
    status: str | None = None  # STATUS
    language: str | None = None  # LANGUAGE
    place_of_issue: str | None = None  # PLACE_OF_ISSUE
    date_of_issue: str | None = None  # DATE_OF_ISSUE


# ============================================================================
# ECJ Ruling Models
# ============================================================================


class ECJRuling(BaseModel):
    """European Court of Justice ruling relevant to classification."""

    case_number: str  # e.g., "C-123/20"
    title: str
    date: str | None = None
    taric_codes_discussed: list[str] = Field(default_factory=list)
    summary: str
    relevance: str = Field(
        description="Why this ruling is relevant (supports/contradicts)"
    )
    legal_principle: str | None = Field(
        default=None, description="Legal principle or OPI rule applied"
    )
    url: str | None = None
    confidence_score: float = Field(
        default=0.0, description="Relevance score (0.0-1.0)"
    )


# ============================================================================
# Origin Models
# ============================================================================


class HSRuleSource(BaseModel):
    """Source reference for an HS rule of origin."""

    agreement: str
    hs_range: str
    rule_text: str
    article_ref: str | None = None
    is_ex_rule: bool = Field(
        default=False,
        description="Whether this is an 'ex' rule - specific exception to general rule",
    )


class ArticleSource(BaseModel):
    """Source reference for a trade agreement article."""

    agreement: str
    article_number: str
    title: str
    excerpt: str
    similarity_score: float


class CumulationInfo(BaseModel):
    """Cumulation information for origin determination."""

    type: str = Field(description="bilateral, diagonal, full, or none")
    partner_countries: list[str] = Field(default_factory=list)
    zone: str | None = Field(default=None, description="E.g., 'PEM zone'")
    notes: str = ""


class ChapterToleranceInfo(BaseModel):
    """Chapter-specific tolerance rule information."""

    chapters: list[str] = Field(
        description="List of chapter ranges (e.g., ['01-24'], ['50-63'])"
    )
    type: str = Field(
        description="Calculation basis: 'value_exw' (ex-works price) or 'weight'"
    )
    value: float = Field(description="Tolerance percentage")
    notes: str = Field(
        default="", description="Regulatory reference or additional notes"
    )


class ToleranceInfo(BaseModel):
    """De minimis / tolerance information with chapter-specific rules."""

    general_percent: float = Field(
        default=0.0, description="Deprecated: use rules instead"
    )
    textile_percent: float | None = Field(
        default=None, description="Deprecated: use rules instead"
    )
    applies_to_product: bool = Field(
        default=True, description="Whether tolerance is applicable to this product"
    )
    notes: str = ""
    rules: list[ChapterToleranceInfo] = Field(
        default_factory=list, description="Chapter-specific tolerance rules"
    )
    applicable_rule: ChapterToleranceInfo | None = Field(
        default=None,
        description="The specific rule applicable to this product's HS chapter",
    )


class ProofOfOriginInfo(BaseModel):
    """Proof of origin requirements."""

    accepted_proofs: list[str] = Field(default_factory=list)
    recommended_proof: str | None = None
    requires_approved_exporter: bool = False
    threshold_eur: int | None = None
    notes: str = ""


class OriginResult(BaseModel):
    """Result of origin determination."""

    hs_code: str
    agreement: str

    # ORIG-002: Tri-state status replacing the binary qualifies_preferential bool.
    # "requires_more_info"        – critical data missing (BOM, input HS codes, EXW price)
    # "likely_qualifies"          – evidence supports preferential origin
    # "likely_does_not_qualify"   – manufacturing insufficient or PSR not met
    status: Literal[
        "requires_more_info",
        "likely_qualifies",
        "likely_does_not_qualify",
    ] = "requires_more_info"

    # ORIG-002: Structured 4-step audit trail from LLM methodology
    analysis_steps: dict = Field(
        default_factory=lambda: {
            "wholly_obtained_check": "",
            "insufficient_operations_check": "",
            "psr_check": "",
            "tolerance_check": "",
        },
        description="Step-by-step origin methodology: WO → Insufficient Ops → PSR → Tolerance",
    )

    # ORIG-002: Specific data items needed before a determination can be made
    missing_information: list[str] = Field(
        default_factory=list,
        description="Specific data needed to complete the origin analysis",
    )

    confidence: ConfidenceLevel
    explanation: str
    applicable_rules: list[HSRuleSource] = Field(default_factory=list)
    relevant_articles: list[ArticleSource] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)  # Conditions to meet

    # New fields for customs correctness
    cumulation: CumulationInfo | None = None
    tolerance: ToleranceInfo | None = None
    proof_of_origin: ProofOfOriginInfo | None = None
    insufficient_operations: list[str] = Field(default_factory=list)

    # Warnings and disclaimers
    warnings: list[str] = Field(default_factory=list)
    is_preliminary: bool = Field(
        default=True,
        description="Origin determination requires full BOM and supplier declarations for final assessment",
    )

    # Lineage / audit fields (MVP-107)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used (e.g. openai)")
    model_id: str = Field(default="", description="LLM model identifier (e.g. gpt-5-mini)")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    agreement_version: str | None = Field(default=None, description="Trade agreement version")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of decision")
    correlation_id: str = Field(default="", description="Session correlation ID")

    @computed_field  # type: ignore[misc]
    @property
    def qualifies_preferential(self) -> bool | None:
        """Backward-compat mapping of tri-state status to Optional[bool].

        Used by batch processing, conversation, UI rendering, and response
        formatter code that predates ORIG-002.
        """
        if self.status == "likely_qualifies":
            return True
        if self.status == "likely_does_not_qualify":
            return False
        return None  # requires_more_info


# ============================================================================
# ORIG-009: Trade Direction Models
# ============================================================================


class OriginRequest(BaseModel):
    """Flat, serialisable input model for origin determination.

    Both Chat and Batch flows populate this model and call
    ``OriginEngine.determine_origin()``.  Fields are optional so the engine
    can ask for them incrementally (``next_field`` / ``next_question``).
    """

    trade_direction: Literal["import", "export"]
    hs_code: str
    partner_country: str = ""  # Origin country (import) or destination (export)
    agreement_slug: str | None = None  # Auto-resolved from partner_country if None
    proof_of_origin_available: bool | None = None
    proof_of_origin_type: str | None = None
    manufacturing_description: str | None = None
    bom_provided: dict | None = None  # Bill of Materials
    input_hs_codes: list[str] | None = None
    exw_price: Decimal | None = None
    consult_if_no_proof: bool | None = None  # Import only: user chose "Consult"
    direct_transport: bool | None = None  # MVP-205: Direct transport from partner country to EU
    language: str | None = None  # Language for PSR analysis (defaults to "en")


class OriginFlowResult(BaseModel):
    """Result of a trade-direction-aware origin determination.

    Statuses are split into *intermediate* (more data needed) and *final*
    (a determination has been reached or is not possible).
    """

    status: Literal[
        "no_agreement",  # No FTA/preference scheme covers this country pair
        "proof_required",  # Import: agreement found, need to know if proof exists
        "non_preferential",  # Final: no preferential treatment available/chosen
        "preferential",  # Final: preferential origin confirmed
        "consult_offered",  # Import: no proof — user can opt in to consult
        "direct_transport_required",  # MVP-205: Ask if goods traveled directly
        "conditions_met_need_proof",  # Export: PSR passed, physical proof still required
        "conditions_not_met",  # Export: PSR analysis failed
        "requires_more_info",  # Incomplete data (partner_country, BOM, inputs …)
    ]
    trade_direction: Literal["import", "export"]
    agreement: str | None = None
    next_question: str | None = None  # Human-readable question (Chat renders this)
    next_field: str | None = None  # Field name to populate next (Batch OCR lookup)
    origin_result: OriginResult | None = (
        None  # Full result when PSR analysis is done
    )
    accepted_proofs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    explanation: str = ""
    non_preferential_result: Optional["NonPreferentialResult"] = Field(
        default=None,
        description="MVP-206: Non-preferential origin result (Art. 60 LLM assessment)",
    )


class NonPreferentialResult(BaseModel):
    """Result of a non-preferential origin assessment (UCC Art. 60).

    Determines origin based on where the last substantial, economically
    justified processing or working took place.
    """

    origin_country: str = "undetermined"
    origin_country_name: str = "Undetermined"
    rule_applied: str = "Art. 60 — last substantial processing"
    processing_assessment: str = ""
    is_substantial: bool = False
    confidence: str = "low"
    confidence_reasoning: str = ""
    explanation: str = ""
    art_61_check: str = ""




# ============================================================================
# Regulatory Warning Models (MVP-203)
# ============================================================================


class RegulatoryWarning(BaseModel):
    """A regulatory warning surfaced from TARIC measures (ADD/CVD, quotas, restrictions)."""

    measure_type_id: int = Field(..., description="TARIC measure type ID (e.g. 552 for anti-dumping)")
    label: str = Field(..., description="Human-readable label for the measure type")
    regulation_oj_ref: str | None = Field(default=None, description="OJ reference for the regulation")
    manufacturer_required: bool = Field(default=False, description="Whether a manufacturer name is required for declaration")
    risk_category: str = Field(
        default="other",
        description="Risk bucket such as add_cvd, quota, restriction, licence, or other",
    )
    severity: str = Field(
        default="warning",
        description="User-facing severity: info, warning, review_required, or blocked",
    )
    additional_code_required: bool = Field(
        default=False,
        description="Whether an additional TARIC code/manufacturer code must be reviewed",
    )
    additional_code: str | None = Field(
        default=None,
        description="Additional TARIC code when the source measure provides one",
    )
    origin_country: str | None = Field(
        default=None,
        description="Country or geographical area to which the warning applies",
    )
    valid_from: date | str | None = Field(default=None, description="First date on which the measure applies")
    valid_to: date | str | None = Field(default=None, description="Last date on which the measure applies")
    duty_expression: str | None = Field(default=None, description="Raw ADD/CVD or quota duty expression")
    quota_order_number: str | None = Field(
        default=None,
        description="Quota order number when available from TARIC metadata",
    )
    licence_required: bool = Field(
        default=False,
        description="Whether an import/export licence or comparable proof should be checked",
    )
    document_code: str | None = Field(
        default=None,
        description="TARIC document certificate code when available",
    )
    document_type_code: str | None = Field(default=None, description="Required document type code")
    document_description: str | None = Field(
        default=None,
        description="Short description of the required proof or licence",
    )
    manual_signoff_required: bool = Field(
        default=False,
        description="Whether customs staff should manually sign off before declaration",
    )
    review_fields: list[str] = Field(
        default_factory=list,
        description="Structured review fields the UI should collect for this measure",
    )
    source_url: str | None = Field(default=None, description="Official source URL when available")
    summary: str | None = Field(default=None, description="Short source-text summary or excerpt")
    metadata: dict[str, str | int | float | bool | None] = Field(
        default_factory=dict,
        description="Additional scalar metadata preserved from the content bundle",
    )


# ============================================================================
# Valuation Models
# ============================================================================


class ValuationCondition(BaseModel):
    """A single valuation condition check (Art. 71 UCC).

    Records the user's answer to one of the three condition questions,
    along with the monetary value (if applicable) and an optional note
    for the audit trail.
    """

    condition_type: str = Field(
        ...,
        description="One of 'assists', 'royalties', or 'related_party'",
    )
    applies: bool = Field(
        ...,
        description="Whether this condition applies to the transaction",
    )
    value: Decimal | None = Field(
        default=None,
        description="Monetary value (EUR) if applicable. None for related_party.",
    )
    note: str = Field(
        default="",
        description="Optional explanation or justification for the audit trail",
    )


class ValuationStep(BaseModel):
    """A single step in the customs value calculation audit trail."""

    label: str  # e.g. "Transport to border", "Insurance"
    category: str  # "base", "addition", "deduction", "subtotal", "conversion"
    original_amount: Decimal | None = None  # Amount in original currency
    original_currency: str | None = None  # e.g. "USD"
    eur_amount: Decimal  # Amount converted to EUR
    running_total: Decimal  # Running customs value after this step


class ValuationBreakdown(BaseModel):
    """Breakdown of the customs value calculation."""

    base_eur: Decimal
    additions_eur: Decimal
    deductions_eur: Decimal
    total_eur: Decimal
    steps: list[ValuationStep] = Field(default_factory=list)


class ValuationResult(BaseModel):
    """Result of customs valuation."""

    transaction_value: Decimal
    currency: str
    customs_value: Decimal  # Final value for duty calculation
    valuation_method: str = "Transaction Value (Article 70)"
    fallback_reason: str | None = None
    confidence: ConfidenceLevel | None = None
    notes: list[str] = Field(default_factory=list)
    is_related_party: bool = False

    # Duty and landed cost
    duty_rate: Decimal | None = None
    duty_amount: Decimal | None = None
    total_landed_cost: Decimal | None = None

    # Detailed calculation info
    exchange_rate_used: Decimal | None = None
    breakdown: ValuationBreakdown | None = None

    # Regulatory warnings (ADD/CVD, quotas, prohibitions)
    regulatory_warnings: list[RegulatoryWarning] = Field(default_factory=list)

    # Duty expression (specific/compound duties parsed from TARIC)
    duty_expression: Optional["DutyExpression"] = Field(default=None, description="Parsed DutyExpression for specific/compound duties")

    # MVP-207: Valuation conditions audit trail
    valuation_conditions: list["ValuationCondition"] = Field(
        default_factory=list,
        description="Recorded answers to assists/royalties/related-party checks (Art. 71 UCC)",
    )

    # Lineage / audit fields (MVP-107)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used (e.g. openai)")
    model_id: str = Field(default="", description="LLM model identifier (e.g. gpt-5-mini)")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of decision")
    correlation_id: str = Field(default="", description="Session correlation ID")


class InvoiceAnalysis(BaseModel):
    """LLM analysis of invoice data."""

    base_price: float | None = None
    currency: str | None = None
    invoice_date: str | None = None
    quantity: float | None = None
    unit: str | None = None
    detected_additions: dict[str, float] = Field(default_factory=dict)
    detected_deductions: dict[str, float] = Field(default_factory=dict)
    incoterm: str | None = None
    incoterm_named_place: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    is_related_party: bool | None = None
    commercial_level: str | None = None
    manual_customs_value: Decimal | None = None
    manual_method_details: str | None = None
    confidence: ConfidenceLevel


# ============================================================================
# Session Models
# ============================================================================


class ConversationContext(BaseModel):
    """Tracks collected information during conversational flow."""

    # Origin context
    target_market: str | None = None
    source_country: str | None = None
    trade_agreement: str | None = None
    manufacturing_location: str | None = None
    bill_of_materials: str | None = None
    manufacturing_operations: str | None = None

    # ORIG-012: Trade direction and accumulated origin data
    trade_direction: Literal["import", "export"] | None = None
    proof_of_origin_available: bool | None = None
    consult_if_no_proof: bool | None = None
    direct_transport: bool | None = None  # MVP-205: Direct transport from partner country to EU
    input_hs_codes: list[str] | None = None
    exw_price: Decimal | None = None

    # Valuation context
    invoice_value: float | None = None
    currency: str = "EUR"
    incoterm: str | None = None

    # MVP-207: Valuation conditions (Art. 71 UCC)
    assists_applies: bool | None = None
    assists_value: Decimal | None = None
    royalties_applies: bool | None = None
    royalties_value: Decimal | None = None
    related_party: bool | None = None
    related_party_justified: bool | None = None

    # Method D/E data collection (stored as dicts, deserialized in conversation handler)
    method_d_data: dict | None = None
    method_e_data: dict | None = None
    method_d_e_reversal_requested: bool = False

    # Extracted from user messages (for smart suggestions)
    detected_countries: list[str] = Field(default_factory=list)
    detected_agreement: str | None = None


class SessionState(BaseModel):
    """Current state of a customs assistant session."""

    session_id: str
    language: str = "en"
    stage: SessionStage = SessionStage.GREETING
    origin_substage: OriginSubStage | None = None
    valuation_substage: ValuationSubStage | None = None
    conversation_context: ConversationContext = Field(
        default_factory=ConversationContext
    )
    item: Item | None = None
    classification: ClassificationResult | None = None
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)
    origin: OriginResult | None = None
    valuation: ValuationResult | None = None
    invoice_analysis: InvoiceAnalysis | None = None
    messages: list[dict] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    last_accessed: datetime = Field(default_factory=datetime.now)
    pending_transfer_pricing_input: Any | None = None


# ============================================================================
# API Response Models
# ============================================================================


class AssistantResponse(BaseModel):
    """Unified response from the assistant."""

    stage: SessionStage
    message: str
    classification: ClassificationResult | None = None
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)
    origin: OriginResult | None = None
    valuation: ValuationResult | None = None
    needs_input: bool = False
    input_prompt: str | None = None


# Resolve forward references — DutyExpression is defined in core.duty_expression
# to avoid circular imports, but ValuationResult references it via a forward string.
def _rebuild_models() -> None:
    from customs_assistant.core.duty_expression import DutyExpression  # noqa: F811

    ValuationResult.model_rebuild()


_rebuild_models()
