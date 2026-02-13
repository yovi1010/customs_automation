"""
Unified Pydantic models for all customs assistant components.
"""

from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field
from datetime import datetime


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
    ASK_AGREEMENT = "ask_agreement"
    ASK_MANUFACTURING = "ask_manufacturing"
    ASK_BOM = "ask_bom"
    DETERMINE = "determine"


class ValuationSubStage(str, Enum):
    """Sub-stages for conversational valuation."""
    ASK_VALUE = "ask_value"
    ASK_INCOTERM = "ask_incoterm"
    ASK_ADDITIONS = "ask_additions"
    ASK_DEDUCTIONS = "ask_deductions"
    ASK_RELATIONSHIP = "ask_relationship"
    CALCULATE = "calculate"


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
    material: Optional[str] = None
    intended_use: Optional[str] = None
    country_of_origin: Optional[str] = None
    taric_code: Optional[str] = None  # Expected for valuation
    image_base64: Optional[str] = None  # Optional product image
    language: Optional[str] = None  # Language for response (e.g., "en", "bg")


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
    reasoning: str = Field(..., description="Step-by-step reasoning citing legal notes")
    alternatives: list[Alternative] = Field(default_factory=list)
    legal_notes_used: list[str] = Field(default_factory=list)
    bti_references: list["BTIDecision"] = Field(default_factory=list)
    ecj_rulings: list["ECJRuling"] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: Optional[str] = None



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
    bti_reference: str              # BTI_REFERENCE
    issuing_country: str            # ISSUING_COUNTRY
    nomenclature_code: str          # NOMENCLATURE_CODE
    description_of_goods: str       # DESCRIPTION_OF_GOODS
    classification_justification: str  # CLASSIFICATION_JUSTIFICATION
    keywords: Optional[str] = None  # KEYWORDS
    start_date: Optional[str] = None   # START_DATE_OF_VALIDITY
    end_date: Optional[str] = None     # END_DATE_OF_VALIDITY
    status: Optional[str] = None       # STATUS
    language: Optional[str] = None     # LANGUAGE
    place_of_issue: Optional[str] = None  # PLACE_OF_ISSUE
    date_of_issue: Optional[str] = None   # DATE_OF_ISSUE


# ============================================================================
# ECJ Ruling Models
# ============================================================================

class ECJRuling(BaseModel):
    """European Court of Justice ruling relevant to classification."""
    case_number: str  # e.g., "C-123/20"
    title: str
    date: Optional[str] = None
    taric_codes_discussed: list[str] = Field(default_factory=list)
    summary: str
    relevance: str = Field(description="Why this ruling is relevant (supports/contradicts)")
    legal_principle: Optional[str] = Field(default=None, description="Legal principle or OPI rule applied")
    url: Optional[str] = None
    confidence_score: float = Field(default=0.0, description="Relevance score (0.0-1.0)")


# ============================================================================
# Origin Models
# ============================================================================

class HSRuleSource(BaseModel):
    """Source reference for an HS rule of origin."""
    agreement: str
    hs_range: str
    rule_text: str
    article_ref: Optional[str] = None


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
    zone: Optional[str] = Field(default=None, description="E.g., 'PEM zone'")
    notes: str = ""


class ToleranceInfo(BaseModel):
    """De minimis / tolerance information."""
    general_percent: float
    textile_percent: Optional[float] = None
    applies_to_product: bool = Field(default=True, description="Whether tolerance is applicable to this product")
    notes: str = ""


class ProofOfOriginInfo(BaseModel):
    """Proof of origin requirements."""
    accepted_proofs: list[str] = Field(default_factory=list)
    recommended_proof: Optional[str] = None
    requires_approved_exporter: bool = False
    threshold_eur: Optional[int] = None
    notes: str = ""


class OriginResult(BaseModel):
    """Result of origin determination."""
    hs_code: str
    agreement: str
    qualifies_preferential: Optional[bool] = None
    confidence: ConfidenceLevel
    explanation: str
    applicable_rules: list[HSRuleSource] = Field(default_factory=list)
    relevant_articles: list[ArticleSource] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)  # Conditions to meet
    
    # New fields for customs correctness
    cumulation: Optional[CumulationInfo] = None
    tolerance: Optional[ToleranceInfo] = None
    proof_of_origin: Optional[ProofOfOriginInfo] = None
    insufficient_operations: list[str] = Field(default_factory=list)
    
    # Warnings and disclaimers
    warnings: list[str] = Field(default_factory=list)
    is_preliminary: bool = Field(
        default=True, 
        description="Origin determination requires full BOM and supplier declarations for final assessment"
    )


# ============================================================================
# Valuation Models
# ============================================================================

class InvoiceData(BaseModel):
    """Extracted data from commercial invoice."""
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    seller: Optional[str] = None
    buyer: Optional[str] = None
    currency: str = "EUR"
    items: list[dict] = Field(default_factory=list)
    total_value: Optional[float] = None
    incoterm: Optional[str] = None  # e.g., CIF, FOB, EXW
    
    # Related party (Article 70(3)(d) UCC)
    is_related_party: Optional[bool] = None
    
    # Article 71 additions
    royalties_and_license_fees: Optional[float] = None
    assists_value: Optional[float] = None  # Tooling, molds, materials provided
    buying_commissions: Optional[float] = None
    
    # Article 72 deductions (typically for DAP/DDP)
    post_import_transport: Optional[float] = None
    construction_costs: Optional[float] = None


class Adjustment(BaseModel):
    """A single customs value adjustment."""
    type: str  # "addition" or "deduction"
    description: str
    amount: float
    is_estimated: bool = False
    article_reference: Optional[str] = None  # e.g., "Article 71(1)(c) UCC"


class ValuationResult(BaseModel):
    """Result of customs valuation."""
    transaction_value: float
    currency: str
    adjustments: list[Adjustment] = Field(default_factory=list)
    customs_value: float  # Final value for duty calculation
    valuation_method: str = "Transaction Value (Article 70)"
    fallback_reason: Optional[str] = None
    notes: list[str] = Field(default_factory=list)
    is_related_party: bool = False

    # Duty and landed cost
    duty_rate: Optional[float] = None
    duty_amount: Optional[float] = None
    total_landed_cost: Optional[float] = None


class InvoiceAnalysis(BaseModel):
    """LLM analysis of invoice data."""
    base_price: Optional[float] = None
    currency: Optional[str] = None
    invoice_date: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    detected_additions: dict[str, float] = Field(default_factory=dict)
    detected_deductions: dict[str, float] = Field(default_factory=dict)
    incoterm: Optional[str] = None
    missing_fields: list[str] = Field(default_factory=list)
    is_related_party: Optional[bool] = None
    confidence: ConfidenceLevel


# ============================================================================
# Session Models
# ============================================================================

class ConversationContext(BaseModel):
    """Tracks collected information during conversational flow."""
    # Origin context
    target_market: Optional[str] = None
    source_country: Optional[str] = None
    trade_agreement: Optional[str] = None
    manufacturing_location: Optional[str] = None
    bill_of_materials: Optional[str] = None
    manufacturing_operations: Optional[str] = None
    
    # Valuation context
    invoice_value: Optional[float] = None
    currency: str = "EUR"
    incoterm: Optional[str] = None
    
    # Extracted from user messages (for smart suggestions)
    detected_countries: list[str] = Field(default_factory=list)
    detected_agreement: Optional[str] = None


class SessionState(BaseModel):
    """Current state of a customs assistant session."""
    session_id: str
    language: str = "en"
    stage: SessionStage = SessionStage.GREETING
    origin_substage: Optional[OriginSubStage] = None
    valuation_substage: Optional[ValuationSubStage] = None
    conversation_context: ConversationContext = Field(default_factory=ConversationContext)
    item: Optional[Item] = None
    classification: Optional[ClassificationResult] = None
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)
    origin: Optional[OriginResult] = None
    valuation: Optional[ValuationResult] = None
    invoice_analysis: Optional[InvoiceAnalysis] = None
    messages: list[dict] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


# ============================================================================
# API Response Models
# ============================================================================

class AssistantResponse(BaseModel):
    """Unified response from the assistant."""
    stage: SessionStage
    message: str
    classification: Optional[ClassificationResult] = None
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)
    origin: Optional[OriginResult] = None
    valuation: Optional[ValuationResult] = None
    needs_input: bool = False
    input_prompt: Optional[str] = None
