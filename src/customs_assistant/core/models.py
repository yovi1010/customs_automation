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

import warnings
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Optional, Self, TypeAlias

from pydantic import BaseModel, Field, computed_field, model_validator

from customs_assistant.core.classification_evidence import EvidenceComparison, ProductProfile
from customs_assistant.core.localization import localized_message

if TYPE_CHECKING:
    from customs_assistant.core.duty_expression import DutyExpression

# ============================================================================
# Enums
# ============================================================================


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class SessionStage(StrEnum):
    GREETING = "greeting"
    CLASSIFICATION = "classification"
    ECJ_SEARCH = "ecj_search"
    ORIGIN = "origin"
    VALUATION = "valuation"
    COMPLETE = "complete"


class OriginSubStage(StrEnum):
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
    CONFIRM_NON_PREFERENTIAL = "confirm_non_preferential"
    DETERMINE = "determine"


CitationLegalWeight: TypeAlias = Literal[
    "binding_law",
    "binding_user_bti",
    "official_source",
    "persuasive_precedent",
    "document_evidence",
    "llm_inferred",
    "unknown",
]


class ValuationSubStage(StrEnum):
    """Sub-stages for conversational valuation."""

    ASK_VALUE = "ask_value"
    ASK_INCOTERM = "ask_incoterm"
    ASK_ADDITIONS = "ask_additions"
    ASK_DEDUCTIONS = "ask_deductions"
    ASK_RELATIONSHIP = "ask_relationship"
    ASK_TRANSFER_PRICING = "ask_transfer_pricing"
    ASK_ORIGIN_COUNTRY = "ask_origin_country"
    ASK_ORIGIN_COUNTRY_CONFIRM = "ask_origin_country_confirm"
    ASK_SALE_FOR_EXPORT = "ask_sale_for_export"
    ASK_ASSISTS_CHECK = "ask_assists_check"  # MVP-207: Art. 71(1)(b)(ii)
    ASK_ROYALTIES_CHECK = "ask_royalties_check"  # MVP-207: Art. 71(1)(c)
    ASK_RELATED_PARTY_CHECK = "ask_related_party_check"  # MVP-207: Art. 71(1)(a)
    ASK_METHOD_D = "ask_method_d"
    ASK_METHOD_E = "ask_method_e"
    CALCULATE = "calculate"


RevisionTurnType: TypeAlias = Literal[
    "factual_correction",
    "disagreement_only",
    "new_information",
]
RevisionDomain: TypeAlias = Literal[
    "classification",
    "origin",
    "valuation",
    "unknown",
]
ClassificationTurnType: TypeAlias = Literal[
    "product_information",
    "factual_correction",
    "disagreement_only",
    "result_question",
    "comparison_question",
    "unsupported_other",
]
ClassificationFactDeltaType: TypeAlias = Literal["additive", "corrective"]


class SuggestedAction(BaseModel):
    """Action chip that can prefill a follow-up chat turn.

    Args:
        id: Stable action identifier for tests and UI handling.
        label: User-visible chip label.
        target_tab: Chat tab the action should route to.
        message: Prefilled message submitted when the action is selected.

    Returns:
        A validated action contract for assistant responses.

    Raises:
        pydantic.ValidationError: If the target tab is outside the supported set.
    """

    id: str
    label: str
    target_tab: Literal["classification", "origin", "valuation"]
    message: str


class ClassificationFactDelta(BaseModel):
    """Sanitized product-fact update extracted from a classification chat turn.

    Args:
        raw_message_hash: Stable hash of the raw user message, not the raw text.
        extracted_fact_phrases: Concise product fact phrases used for reclassification.
        language: Normalized language code for the source turn.
        confidence: Deterministic or model confidence that the phrases are product facts.
        change_type: Whether the turn adds facts or corrects earlier facts.

    Returns:
        A validated fact delta safe to store in session/debug metadata.

    Raises:
        pydantic.ValidationError: If confidence or change type is invalid.
    """

    raw_message_hash: str = Field(min_length=6)
    extracted_fact_phrases: list[str] = Field(default_factory=list)
    language: str = "en"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    change_type: ClassificationFactDeltaType = "additive"


class ClassificationTurnIntent(BaseModel):
    """Detected intent for a classification chat turn.

    Args:
        turn_type: Classification-specific chat behavior to execute.
        confidence: Intent resolver confidence from 0.0 to 1.0.
        source: Resolver source used for auditability.
        referenced_codes: HS/CN/TARIC codes explicitly mentioned by the user.
        reason: Short resolver explanation safe for developer logs.
        message: Original message used by the resolver.
        fact_delta: Sanitized product-fact update when the turn mutates context.

    Returns:
        A validated classification turn intent.

    Raises:
        pydantic.ValidationError: If enum values are outside the supported contract.
    """

    turn_type: ClassificationTurnType
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: Literal["deterministic", "llm", "fallback"] = "deterministic"
    referenced_codes: list[str] = Field(default_factory=list)
    reason: str = ""
    message: str = ""
    fact_delta: ClassificationFactDelta | None = None


class RevisionIntent(BaseModel):
    """Detected intent for a chat turn before domain handling.

    Args:
        turn_type: Whether the turn corrects facts, challenges a decision, or adds information.
        domain: Workflow domain selected by the active tab or inferred from the message.
        corrected_fields: Structured fields that appear to be revised.
        facts: Concise user-supplied facts extracted from the turn.
        message: Original user message used for audit and fallback parsing.

    Returns:
        A validated intent object shared by Classification, Origin, and Valuation.

    Raises:
        pydantic.ValidationError: If enum values are outside the supported contract.
    """

    turn_type: RevisionTurnType = "new_information"
    domain: RevisionDomain = "unknown"
    corrected_fields: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    message: str = ""

    @computed_field  # type: ignore[misc]
    @property
    def has_authoritative_fact(self) -> bool:
        """Return whether the turn includes a fact that can override prior inference."""
        return self.turn_type == "factual_correction" and bool(self.corrected_fields or self.facts)


class RevisionOutcome(BaseModel):
    """Result of applying a revision turn to a workflow decision.

    Args:
        intent: Original detected revision intent.
        domain: Domain that handled the revision.
        changed_fields: Structured fields changed in session state.
        invalidated_domains: Downstream domains cleared because their assumptions became stale.
        result_changed: Whether the selected result/code/value changed.
        recalculated: Whether a domain calculation was rerun.
        label: Short UI label such as Classification Revised or Needs Review.
        summary: User-facing explanation of the change.

    Returns:
        A validated revision outcome attached to assistant responses and session state.

    Raises:
        pydantic.ValidationError: If enum values are outside the supported contract.
    """

    intent: RevisionIntent
    domain: RevisionDomain
    changed_fields: list[str] = Field(default_factory=list)
    invalidated_domains: list[RevisionDomain] = Field(default_factory=list)
    result_changed: bool = False
    recalculated: bool = False
    label: str = ""
    summary: str = ""


class PendingClassificationRevision(BaseModel):
    """Classification correction waiting for downstream invalidation confirmation.

    Args:
        message: Correction message to apply after confirmation.
        image_base64: Optional image supplied with the correction turn.
        intent: Revision intent captured before pausing.
        invalidated_domains: Downstream domains that will be cleared on confirmation.

    Returns:
        A validated pending revision contract stored in session state.

    Raises:
        pydantic.ValidationError: If nested fields are invalid.
    """

    message: str
    image_base64: str | None = None
    intent: RevisionIntent
    invalidated_domains: list[RevisionDomain] = Field(default_factory=list)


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
        legal_weight: Legal authority band for the citation.
        corpus_version: Corpus or retrieval bundle version for this citation.
        retrieved_at: Timestamp when the citation was retrieved.
        valid_from: First validity date, when known.
        valid_to: Final validity date, when known.
    """

    source_type: str
    title: str
    citation: str
    url_or_path: str | None = None
    effective_date: str | None = None
    excerpt: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    legal_weight: CitationLegalWeight = "unknown"
    corpus_version: str | None = None
    retrieved_at: datetime | None = None
    valid_from: date | None = None
    valid_to: date | None = None

    @model_validator(mode="after")
    def _derive_legal_weight(self) -> Self:
        """Derive a legal-weight band from source type when omitted.

        Args:
            None.

        Returns:
            Citation with a legal-weight band filled where source type is known.

        Raises:
            None.
        """

        if self.legal_weight != "unknown":
            return self

        source = self.source_type.strip().lower().replace("-", "_")
        if any(token in source for token in ("ecb_reference_rate", "taric_official_measures", "official_measures")):
            self.legal_weight = "official_source"
        elif any(
            token in source
            for token in (
                "ucc",
                "regulation",
                "taric_measure",
                "origin_treaty",
                "origin_psr",
                "cjeu",
                "ecj",
                "court",
            )
        ):
            self.legal_weight = "binding_law"
        elif source in {"own_bti", "binding_user_bti", "user_bti"}:
            self.legal_weight = "binding_user_bti"
        elif "bti" in source or "precedent" in source:
            self.legal_weight = "persuasive_precedent"
        elif any(token in source for token in ("document", "invoice", "ocr", "extracted")):
            self.legal_weight = "document_evidence"
        elif any(token in source for token in ("llm", "model", "similarity", "inferred")):
            self.legal_weight = "llm_inferred"
        return self


CustomsMetadataValue: TypeAlias = str | int | float | bool | None | list[object] | dict[str, object]
ReviewSeverity: TypeAlias = Literal["info", "warning", "review_required", "blocked"]
DecisionFinality: TypeAlias = Literal[
    "final",
    "requires_input",
    "requires_review",
    "blocked",
    "provisional",
]
ReviewerOverrideScope: TypeAlias = Literal[
    "annex_22_01_list_rule_required",
    "partial_agreement_corpus_coverage",
    "llm_only_preferential_psr",
    "ddp_pending_reverse_inputs",
    "direct_transport_non_manipulation_evidence",
]
ReviewFieldKey: TypeAlias = Literal[
    "manufacturer",
    "additional_taric_code",
    "proof_or_licence_present",
    "quota_claimed",
    "manual_signoff",
    "review_comment",
    "bom_components",
    "supplier_declaration",
    "direct_transport",
    "manufacturing_notes",
]
EvidenceStatus: TypeAlias = Literal[
    "present",
    "missing",
    "not_applicable",
    "needs_review",
    "conflicting",
]
OriginEvidenceType: TypeAlias = Literal[
    "eur1",
    "eur_med",
    "rex",
    "statement_on_origin",
    "origin_declaration",
    "statement_on_invoice",
    "form_a",
    "atr",
    "importer_knowledge",
    "exporter_authorization",
    "importer_knowledge_records",
    "origin_records",
    "supplier_declaration",
    "long_term_supplier_declaration",
    "bom_component",
    "input_hs_code",
    "exw_value",
    "manufacturing_statement",
    "direct_transport",
    "non_alteration",
    "other",
]
OriginClaimBasis: TypeAlias = Literal[
    "statement_on_origin",
    "origin_declaration",
    "statement_on_invoice",
    "eur1",
    "eur_med",
    "form_a",
    "atr",
    "importers_knowledge",
    "other",
]
ExporterAuthorizationType: TypeAlias = Literal[
    "rex",
    "approved_exporter",
    "japan_corporate_number",
    "authority_certificate",
    "not_required",
    "unknown",
]
OriginFilingReadiness: TypeAlias = Literal[
    "filing_ready",
    "review_required",
    "blocked",
    "not_applicable",
]
OriginDecisionChannel: TypeAlias = Literal["batch_filing", "chat_advisory"]
AdvisoryOriginStatus: TypeAlias = Literal[
    "likely_qualifies",
    "does_not_qualify",
    "needs_more_facts",
]
OriginDocumentRequirementCategory: TypeAlias = Literal[
    "proof_basis",
    "exporter_authorization",
    "supporting_records",
    "transport",
    "origin_corpus",
    "supporting_evidence",
]
DeclarationDocumentHintType: TypeAlias = Literal[
    "additional_reference",
    "document_code",
    "supporting_document",
    "other",
]
TaricRiskCategory: TypeAlias = Literal[
    "add_cvd",
    "quota",
    "suspension",
    "prohibition",
    "restriction",
    "licence",
    "proof",
    "surveillance",
    "additional_code",
    "other",
]
TaricAdditionalCodeType: TypeAlias = Literal["add_cvd", "safeguard", "quota", "suspension", "other"]
ContentCoverageStatus: TypeAlias = Literal["full", "partial", "metadata-only", "missing"]
BTIBindingStatus: TypeAlias = Literal[
    "binding_on_user",
    "persuasive_only",
    "expired",
    "unknown",
]
BTILegalWeight: TypeAlias = Literal[
    "binding",
    "persuasive",
    "expired",
    "unknown",
]
BTIRetrievalChannel: TypeAlias = Literal["keyword", "vector"]
BTIRetrievalGateOutcome: TypeAlias = Literal[
    "display_grade",
    "warning_grade",
    "warning_grade_semantic",
    "rejected",
]
BTIEvidenceTier: TypeAlias = Literal[
    "strong_lexical",
    "warning_lexical",
    "strong_semantic",
    "warning_semantic",
    "rejected",
]
ClassificationEvidenceSource: TypeAlias = Literal["bti", "ecj"]
PreClassificationMatchQuality: TypeAlias = Literal["strong", "weak", "chapter_hint", "unknown"]


class EvidenceProvenance(BaseModel):
    """Source location for a fact extracted from a user document.

    Args:
        source_document: Display file name or logical document label.
        source_document_id: Immutable upload/segment identifier used for joins.
        source_type: OCR, user text, table, model inference, or deterministic parser.
        field_path: Stable field key the evidence supports.
        excerpt: Short source excerpt shown to reviewers.
        page_id: Stable provider-neutral page identifier when available.
        page_number: One-based page number when available.
        table_id: OCR table identifier when available.
        row_number: One-based row number within a table when available.
        line_number: One-based text line number when available.
        source_segment_id: Stable page-segment identifier when the source was
            split from a mixed-content upload.
        source_region: Stable page-local region label such as a table, row,
            line, or full-page fallback.
        confidence: Extraction confidence from 0.0 to 1.0.
    """

    source_document: str = ""
    source_document_id: str = ""
    source_type: str = "ocr"
    field_path: str = ""
    excerpt: str = ""
    page_id: str = ""
    page_number: int | None = None
    table_id: str | None = None
    row_number: int | None = None
    line_number: int | None = None
    source_segment_id: str = ""
    source_region: str = ""
    cell_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    observation_ids: list[str] = Field(
        default_factory=list,
        description="Stable immutable observations supporting this legacy provenance view.",
    )


class ShipmentRouteLeg(BaseModel):
    """One ordered physical or customs-transit leg of an import route.

    Args:
        leg_id: Stable route-leg identifier.
        sequence: One-based route order.
        mode: Physical transport mode or customs-transit movement.
        origin: Leg origin location.
        destination: Leg destination location.
        customs_scope: Position relative to EU entry and first destination.
        transit_procedure: Whether the leg is a customs-transit movement rather
            than a conflicting physical transport mode.
        evidence: Source provenance supporting the leg.
    """

    leg_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    mode: Literal[
        "sea",
        "road",
        "rail",
        "air",
        "inland_waterway",
        "multimodal",
        "customs_transit",
        "unknown",
    ] = "unknown"
    origin: str = ""
    destination: str = ""
    customs_scope: Literal[
        "pre_entry",
        "eu_border",
        "post_entry_to_first_destination",
        "post_first_destination",
        "transit",
        "unknown",
    ] = "unknown"
    transit_procedure: bool = False
    evidence: list[EvidenceProvenance] = Field(default_factory=list)


class EvidenceFact(BaseModel):
    """Structured fact extracted or inferred from shipment documents.

    Args:
        key: Stable field key, such as goods.description or valuation.freight_amount.
        value: JSON-compatible scalar or object value.
        label: User-facing label.
        confidence: Confidence from 0.0 to 1.0.
        provenance: Source snippets supporting the fact.
        material: Whether the fact affects a customs decision.
        requires_confirmation: Whether the user must confirm before use.
        notes: Reviewer-facing explanation.
    """

    key: str
    value: CustomsMetadataValue
    label: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    observation_ids: list[str] = Field(
        default_factory=list,
        description="Stable observation citations for this public fact.",
    )
    material: bool = False
    requires_confirmation: bool = False
    notes: str = ""


class ReviewerOverride(BaseModel):
    """Auditable human override for closed-list review blockers.

    Args:
        override_id: Stable override identifier.
        reviewer_identity: Human reviewer identity or account reference.
        scope: Closed-list blocker scope being overridden.
        justification: Reviewer-supplied policy/legal justification.
        evidence_references: Evidence references supporting the override.
        recorded_at: Timestamp when the override was recorded.
        expiry: Optional expiry timestamp; ``None`` means one-shot for this decision.
        original_decision_id: Decision id that produced the overridden blocker.

    Returns:
        A validated reviewer override contract.

    Raises:
        pydantic.ValidationError: If required fields or scope are invalid.
    """

    override_id: str
    reviewer_identity: str
    scope: ReviewerOverrideScope
    justification: str
    evidence_references: list[str] = Field(default_factory=list)
    recorded_at: datetime = Field(default_factory=datetime.now)
    expiry: datetime | None = None
    original_decision_id: str = ""


class EvidenceConflict(BaseModel):
    """Contradiction or ambiguity found during document reconciliation.

    Args:
        field_key: Field affected by the conflict.
        values: Conflicting values observed.
        severity: Review severity.
        explanation: Human-readable reason for escalation.
        provenance: Evidence locations behind the conflict.
    """

    field_key: str
    values: list[str] = Field(default_factory=list)
    severity: ReviewSeverity = "review_required"
    explanation: str = ""
    provenance: list[EvidenceProvenance] = Field(default_factory=list)


class ConfirmationRequest(BaseModel):
    """User confirmation required before using an inferred material fact.

    Args:
        confirmation_id: Stable identifier for the requested confirmation.
        field_key: Field being confirmed.
        proposed_value: Proposed value to confirm or reject.
        question: Focused reviewer-facing question.
        reason: Why confirmation is required.
        evidence: Supporting facts and snippets.
        required: Whether processing should block without confirmation.
        status: Confirmation state. ``superseded`` records deterministic packet
            reconciliation and is never treated as human confirmation.
        resolution_reason: Stable reason that closed a non-human request.
        authoritative_field_key: Canonical packet field that resolved the request.
        resolution_observation_ids: Immutable observations supporting resolution.
        related_confirmation_ids: Duplicate request identifiers grouped with this request.
    """

    confirmation_id: str
    field_key: str
    proposed_value: CustomsMetadataValue
    question: str
    reason: str = ""
    evidence: list[EvidenceFact] = Field(default_factory=list)
    required: bool = True
    status: Literal["pending", "confirmed", "rejected", "superseded"] = "pending"
    resolution_reason: Literal["", "authoritative_packet_fact", "duplicate_request"] = ""
    authoritative_field_key: str = ""
    resolution_observation_ids: list[str] = Field(default_factory=list)
    related_confirmation_ids: list[str] = Field(default_factory=list)


class AdditionalCodeRequirement(BaseModel):
    """Additional TARIC code or manufacturer review requirement.

    Args:
        required: Whether declaration review must collect or confirm a code.
        additional_code_type: TARIC additional code type such as A or C.
        additional_code: Additional TARIC code supplied by the measure, if known.
        description: Human-readable additional code description.
        manufacturer_name: Manufacturer/exporting producer tied to the code.
        evidence_status: Whether the current declaration evidence satisfies the requirement.
        review_field: Review field key that UI/export layers should collect.
        citation: Source citation supporting the requirement.
    """

    required: bool = False
    additional_code_type: str | None = None
    additional_code: str | None = None
    description: str | None = None
    manufacturer_name: str | None = None
    evidence_status: EvidenceStatus = "not_applicable"
    review_field: ReviewFieldKey = "additional_taric_code"
    citation: Citation | None = None


class TaricAdditionalCode(BaseModel):
    """Separate 4-character TARIC additional code required by a measure.

    Args:
        code: Four-character additional TARIC code, such as A999 or 1234.
        type: Measure family requiring the additional code.
        measure_id: TARIC measure type or measure identifier, when known.
        description: Human-readable additional-code or manufacturer description.
        required: Whether the declaration line must confirm this code.
        source_citation: Source citation supporting the requirement.
        conditions: Measure conditions tied to the additional code.

    Returns:
        A validated TARIC additional-code contract.

    Raises:
        ValueError: If ``code`` is not exactly four alphanumeric characters.
    """

    code: str
    type: TaricAdditionalCodeType = "other"
    measure_id: str | int | None = None
    description: str = ""
    required: bool = False
    source_citation: Citation | None = None
    conditions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _normalize_code(self) -> Self:
        """Normalize and validate the four-character additional code.

        Args:
            None.

        Returns:
            The validated model instance.

        Raises:
            ValueError: If the code is not four alphanumeric characters.
        """

        normalized = str(self.code).strip().upper().replace(" ", "")
        if len(normalized) != 4 or not normalized.isalnum():
            raise ValueError("TARIC additional code must be exactly 4 alphanumeric characters")
        self.code = normalized
        return self


class QuotaExposure(BaseModel):
    """Quota exposure and declaration evidence requirement.

    Args:
        exposed: Whether the goods may be covered by a quota measure.
        order_number: TARIC quota order number.
        balance: Available quota balance, when known.
        unit: Quota balance unit.
        claimed: Whether the declarant intends to claim the quota.
        licence_required: Whether a licence/proof document is required.
        evidence_status: Whether quota/licence evidence has been captured.
        citation: Source citation supporting the quota exposure.
    """

    exposed: bool = False
    order_number: str | None = None
    balance: Decimal | None = None
    unit: str | None = None
    claimed: bool | None = None
    licence_required: bool = False
    evidence_status: EvidenceStatus = "not_applicable"
    citation: Citation | None = None


class LicenceOrRestrictionRequirement(BaseModel):
    """Licence, proof, prohibition, or restriction requirement.

    Args:
        required: Whether declaration evidence must be reviewed.
        requirement_type: Requirement category.
        document_type_code: TARIC document type code, when supplied.
        document_code: TARIC document/certificate code, when supplied.
        document_description: Human-readable document requirement.
        blocking: Whether the measure blocks approval until reviewed.
        evidence_status: Whether the declaration currently satisfies the requirement.
        citation: Source citation supporting the requirement.
    """

    required: bool = False
    requirement_type: Literal["licence", "proof", "restriction", "prohibition", "condition", "other"] = "other"
    document_type_code: str | None = None
    document_code: str | None = None
    document_description: str | None = None
    blocking: bool = False
    evidence_status: EvidenceStatus = "not_applicable"
    citation: Citation | None = None


class TaricConditionEvidence(BaseModel):
    """Reviewable evidence mapped to one TARIC measure condition.

    A condition may be finalized as satisfied only by an explicit reviewer
    determination. Deterministic document matching and LLM suggestions remain
    review evidence and cannot independently select a reduced duty measure.
    """

    condition_key: str = Field(min_length=1)
    status: Literal["satisfied", "not_satisfied", "needs_review"] = "needs_review"
    reason: str = ""
    determination_source: Literal[
        "deterministic_document",
        "reviewer",
        "llm_suggestion",
    ] = "deterministic_document"
    reviewer_confirmed: bool = False
    matched_attributes: list[
        Literal["product_identity", "cas_number", "concentration", "form", "use"]
    ] = Field(default_factory=list)
    source_references: list[EvidenceProvenance] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_reviewer_for_satisfied(self) -> Self:
        """Prevent automated evidence from independently satisfying legal conditions."""

        if self.status == "satisfied" and (
            self.determination_source != "reviewer" or not self.reviewer_confirmed
        ):
            raise ValueError(
                "satisfied TARIC conditions require explicit reviewer confirmation"
            )
        return self


class TaricMeasureRisk(BaseModel):
    """Declaration-facing risk derived from one or more TARIC measures.

    Args:
        code: HS/CN/TARIC code covered by the risk.
        measure_type_id: TARIC measure type ID, when known.
        label: Human-readable measure label.
        risk_category: Stable risk bucket for UI, batch review, and exports.
        severity: User-facing severity.
        origin_country: Country/geographical area scope of the risk.
        valid_from: First date on which the risk applies.
        valid_to: Final date on which the risk applies.
        duty_expression: Raw duty expression.
        regulation_id: Regulation identifier.
        regulation_oj_ref: Official Journal reference.
        source_url: Official source URL.
        additional_code: Additional-code/manufacturer requirement.
        additional_codes: Separate 4-character TARIC additional codes surfaced by the measure.
        quota: Quota exposure details.
        licence_or_restriction: Licence, proof, or restriction requirement.
        review_fields: Stable fields that reviewer UI/export layers should collect.
        citations: Source citations supporting the risk.
        metadata: Additional scalar or JSON-compatible source metadata.
    """

    code: str | None = None
    measure_type_id: int | None = None
    label: str
    risk_category: TaricRiskCategory = "other"
    severity: ReviewSeverity = "warning"
    origin_country: str | None = None
    valid_from: date | str | None = None
    valid_to: date | str | None = None
    duty_expression: str | None = None
    regulation_id: str | None = None
    regulation_oj_ref: str | None = None
    source_url: str | None = None
    additional_code: AdditionalCodeRequirement | None = None
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    quota: QuotaExposure | None = None
    licence_or_restriction: LicenceOrRestrictionRequirement | None = None
    review_fields: list[ReviewFieldKey] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    metadata: dict[str, CustomsMetadataValue] = Field(default_factory=dict)


class OriginEvidence(BaseModel):
    """Evidence item used by preferential-origin workflows.

    Args:
        evidence_type: Stable origin evidence category.
        status: Whether evidence is present, missing, conflicting, or needs review.
        value: Extracted value or short statement.
        country: Country associated with the evidence.
        document_reference: File, page, certificate number, or section reference.
        issuer: Exporter, supplier, manufacturer, or authority.
        hs_code: Input/component HS code when the evidence is a BOM line.
        component_description: Component or manufacturing input description.
        exw_value: EXW value or input value tied to the evidence.
        citation: Source citation or OCR reference.
        notes: Reviewer-facing explanation.
    """

    evidence_type: OriginEvidenceType
    status: EvidenceStatus = "needs_review"
    value: str | None = None
    country: str | None = None
    document_reference: str | None = None
    issuer: str | None = None
    hs_code: str | None = None
    component_description: str | None = None
    exw_value: Decimal | None = None
    citation: Citation | None = None
    notes: str = ""


class OriginEvidenceBundle(BaseModel):
    """Grouped origin evidence captured from chat, OCR, or manual review.

    Args:
        proofs: Proof-of-origin documents such as EUR.1, REX, or statements on origin.
        supplier_declarations: Supplier declaration evidence items.
        bom_components: BOM/component evidence items.
        manufacturing_notes: Manufacturing operation evidence.
        movement_evidence: Customs-union movement/free-circulation evidence.
        direct_transport: Direct transport or non-alteration evidence.
        missing_evidence: Required evidence categories not yet captured.
        review_required: Whether customs staff must review before relying on origin.
    """

    proofs: list[OriginEvidence] = Field(default_factory=list)
    supplier_declarations: list[OriginEvidence] = Field(default_factory=list)
    bom_components: list[OriginEvidence] = Field(default_factory=list)
    manufacturing_notes: list[OriginEvidence] = Field(default_factory=list)
    movement_evidence: list[OriginEvidence] = Field(default_factory=list)
    direct_transport: OriginEvidence | None = None
    missing_evidence: list[ReviewFieldKey | str] = Field(default_factory=list)
    review_required: bool = False


class OriginEvidenceDraft(BaseModel):
    """Reviewable origin facts extracted from an uploaded evidence document.

    Args:
        filenames: Uploaded source filenames represented by this draft.
        summary_lines: Short user-facing summary of extracted evidence.
        claimed_origin_country: Claimed preferential origin country, if found.
        proof_type: Proof-of-origin type, if detected.
        supplier_declaration_present: Whether supplier declaration wording was found.
        bom_components: BOM/component snippets found in the document.
        direct_transport_evidence: Transport or non-manipulation evidence snippets.
        warnings: Extraction warnings that require user review.
        extracted_text_chars: Number of text characters extracted from documents.

    Returns:
        A pending origin evidence summary that must be confirmed before use.

    Raises:
        pydantic.ValidationError: If field types are invalid.
    """

    filenames: list[str] = Field(default_factory=list)
    summary_lines: list[str] = Field(default_factory=list)
    claimed_origin_country: str | None = None
    proof_type: str | None = None
    supplier_declaration_present: bool = False
    bom_components: list[str] = Field(default_factory=list)
    direct_transport_evidence: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    extracted_text_chars: int = Field(default=0, ge=0)


class PendingOriginEvidence(BaseModel):
    """Origin evidence upload waiting for explicit user confirmation.

    Args:
        draft: User-facing extracted evidence summary.
        evidence: Structured evidence bundle to merge after confirmation.
        source_text: Extracted text excerpt used for audit and fallback parsing.

    Returns:
        Pending upload state stored on a chat session.

    Raises:
        pydantic.ValidationError: If nested evidence models are invalid.
    """

    draft: OriginEvidenceDraft
    evidence: OriginEvidenceBundle = Field(default_factory=OriginEvidenceBundle)
    source_text: str = ""


class SharedShipmentDocument(BaseModel):
    """Reusable shipment document summary shared between chat modules.

    Args:
        filename: Uploaded source filename shown to the user.
        document_type: Detected document family, such as commercial_invoice.
        document_type_label: Human-readable document family label.
        role: Recommended downstream role, such as primary_goods_invoice.
        title: Display title produced by document intelligence.
        source_module: Chat module where the document was uploaded.
        source_type: Text extraction source, such as docx or ocr.
        confidence: Detection confidence from 0.0 to 1.0.
        summary: Short reviewer-facing summary.
        warnings: Non-blocking document warnings.

    Returns:
        A normalized document summary safe to carry across chat modules.

    Raises:
        pydantic.ValidationError: If field types are invalid.
    """

    filename: str
    document_type: str = "unknown"
    document_type_label: str = "Uploaded document"
    role: str = "unknown"
    title: str = ""
    source_module: Literal["classification", "origin", "valuation", "batch", "unknown"] = "unknown"
    source_type: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)


class SharedShipmentDocumentContext(BaseModel):
    """Shipment document context reusable across Classification, Origin, and Valuation.

    Args:
        documents: Document summaries collected during the current chat session.
        source_text: Extracted document text retained for downstream Valuation intake.

    Returns:
        A typed context object shared by chat workflows.

    Raises:
        pydantic.ValidationError: If nested document summaries are invalid.
    """

    documents: list[SharedShipmentDocument] = Field(default_factory=list)
    source_text: str = ""


class PendingValuationDocuments(BaseModel):
    """Valuation document upload or carryover waiting for user confirmation.

    Args:
        filenames: Uploaded source filenames represented by this pending intake.
        documents: Detected document summaries from batch document intelligence.
        source_text: Extracted text used only after the user chooses to calculate.
        goods_descriptions: Goods descriptions extracted from commercial invoice evidence.
        mismatch_acknowledged: Whether the user confirmed a classification/evidence mismatch.
        warnings: Extraction warnings that require user review.

    Returns:
        Pending Valuation document intake state for a chat session.

    Raises:
        pydantic.ValidationError: If nested fields are invalid.
    """

    filenames: list[str] = Field(default_factory=list)
    documents: list[SharedShipmentDocument] = Field(default_factory=list)
    source_text: str = ""
    goods_descriptions: list[str] = Field(default_factory=list)
    mismatch_acknowledged: bool = False
    warnings: list[str] = Field(default_factory=list)


class OriginEvidenceChecklistViewItem(BaseModel):
    """UI-safe origin evidence checklist item.

    Args:
        requirement_id: Stable requirement identifier.
        label: Human-readable requirement label.
        status: Present, missing, needs-review, or non-applicable evidence state.
        evidence_types: Structured evidence categories that can satisfy the item.
        prompt: Reviewer-facing collection prompt.
        evidence_summary: Short summary of supplied evidence.
        blocking: Whether the item blocks a confident preferential-origin claim.
    """

    requirement_id: str
    label: str
    status: EvidenceStatus
    evidence_types: list[OriginEvidenceType] = Field(default_factory=list)
    prompt: str = ""
    evidence_summary: str = ""
    blocking: bool = True


class OriginEvidenceChecklistView(BaseModel):
    """UI-safe origin evidence checklist payload.

    Args:
        checklist_items: Reviewable evidence checklist rows.
        missing_fields: Missing evidence field identifiers.
        review_required: Whether blocking items need reviewer attention.
        can_claim_preference: Whether the evidence supports a confident claim.
    """

    checklist_items: list[OriginEvidenceChecklistViewItem] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    review_required: bool = False
    can_claim_preference: bool | None = None


class DeclarationDocumentHint(BaseModel):
    """Declaration-facing document or additional-reference hint.

    Args:
        code: Optional declaration code, such as an EUCDM additional-reference code.
        code_type: Kind of declaration hint.
        label: Human-readable document or reference label.
        applies_when: Condition under which the hint applies.
        citation: Source citation supporting the hint.
        source_backed: Whether the code came from ingested official source context.
    """

    code: str | None = None
    code_type: DeclarationDocumentHintType = "other"
    label: str
    applies_when: str = ""
    citation: Citation | None = None
    source_backed: bool = False


class OriginDocumentRequirement(BaseModel):
    """Single filing-prep origin document requirement.

    Args:
        requirement_id: Stable requirement key used by review and export layers.
        label: Human-readable requirement label.
        category: Requirement family.
        status: Evidence status for the requirement.
        blocking: Whether unresolved evidence blocks filing readiness.
        prompt: Reviewer-facing collection prompt.
        supplied_value: Evidence value supplied by the caller, if any.
        missing_evidence: Canonical missing evidence keys.
        citation: Legal or source citation supporting the requirement.
        document_hints: Declaration hints attached to this requirement.
    """

    requirement_id: str
    label: str
    category: OriginDocumentRequirementCategory
    status: EvidenceStatus = "missing"
    blocking: bool = True
    prompt: str = ""
    supplied_value: str | None = None
    missing_evidence: list[str] = Field(default_factory=list)
    citation: Citation | None = None
    document_hints: list[DeclarationDocumentHint] = Field(default_factory=list)


class OriginClaimEvidencePackRequest(BaseModel):
    """Input contract for origin claim document requirement retrieval.

    Args:
        agreement_slug: Canonical agreement slug.
        agreement_name: Human-readable agreement name.
        source_country: Claimed preferential origin or exporting country.
        destination_market: Destination market for the claim.
        hs_code: Finished-product HS/CN/TARIC code.
        accepted_proofs: Accepted proof descriptions from agreement metadata.
        proof_available: Whether formal proof evidence is present.
        proof_type: Proof or authorization text supplied by OCR/user review.
        proof_citation: Source citation or document reference for the proof.
        direct_transport: Direct transport/non-alteration evidence state.
        direct_transport_evidence: Transport evidence snippets.
        coverage_status: Agreement corpus coverage status.
        missing_corpus_categories: Missing content categories from the corpus.
        checked_at: Optional timestamp for deterministic tests and audit output.
    """

    agreement_slug: str | None = None
    agreement_name: str = ""
    source_country: str | None = None
    destination_market: str | None = None
    hs_code: str | None = None
    accepted_proofs: list[str] = Field(default_factory=list)
    proof_available: bool | None = None
    proof_type: str | None = None
    proof_citation: str | None = None
    direct_transport: bool | None = None
    direct_transport_evidence: list[str] = Field(default_factory=list)
    coverage_status: ContentCoverageStatus | None = None
    missing_corpus_categories: list[str] = Field(default_factory=list)
    checked_at: datetime = Field(default_factory=datetime.now)


class OriginClaimEvidencePack(BaseModel):
    """Filing-prep evidence pack for a preferential-origin claim.

    Args:
        agreement_slug: Canonical agreement slug.
        agreement_name: Human-readable agreement name.
        claim_basis: Formal proof basis used for the claim.
        exporter_authorization_type: Exporter identifier/authorization family.
        readiness: Filing-readiness state for the origin claim.
        requirements: Requirement rows that explain the readiness decision.
        document_hints: Declaration-facing document/additional-reference hints.
        missing_evidence: Canonical missing evidence keys.
        blocking_reasons: Reasons that block relying on the claim.
        review_reasons: Reasons that require broker/customs review.
        citations: Legal/source citations used by the pack.
        source_quality: Agreement corpus quality used for the pack.
    """

    agreement_slug: str | None = None
    agreement_name: str = ""
    claim_basis: OriginClaimBasis | None = None
    exporter_authorization_type: ExporterAuthorizationType = "unknown"
    readiness: OriginFilingReadiness = "review_required"
    requirements: list[OriginDocumentRequirement] = Field(default_factory=list)
    document_hints: list[DeclarationDocumentHint] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    source_quality: ContentCoverageStatus | Literal["unknown"] = "unknown"


class AgreementCoverageReport(BaseModel):
    """Agreement content coverage report for origin workflows.

    Args:
        agreement_slug: Canonical agreement slug.
        display_name: Human-readable agreement name.
        status: Overall content coverage status.
        loaded_categories: Content categories found in the bundle.
        missing_categories: Content categories absent or incomplete.
        article_count: Number of agreement articles loaded.
        psr_rule_count: Number of product-specific rule rows loaded.
        core_rule_count: Number of core origin rule categories loaded.
        source_count: Number of source documents behind the agreement.
        content_manifest_version: Runtime content manifest version.
        warnings: Data-quality or coverage warnings.
        citations: Source citations supporting the coverage assessment.
    """

    agreement_slug: str
    display_name: str = ""
    status: ContentCoverageStatus
    loaded_categories: list[str] = Field(default_factory=list)
    missing_categories: list[str] = Field(default_factory=list)
    article_count: int = 0
    psr_rule_count: int = 0
    core_rule_count: int = 0
    source_count: int = 0
    content_manifest_version: str = ""
    warnings: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class ContentQualityIssue(BaseModel):
    """Single data-quality issue found during content ingestion.

    Args:
        severity: Issue severity.
        source_family: Source family such as TARIC measures or origin treaty.
        source_key: Source path, URL, record ID, or checksum key.
        code: HS/CN/TARIC code, agreement slug, or other affected identifier.
        message: Human-readable issue explanation.
        citation: Source citation, when available.
        metadata: Extra JSON-compatible diagnostic fields.
    """

    severity: ReviewSeverity = "warning"
    source_family: str
    source_key: str = ""
    code: str | None = None
    message: str
    citation: Citation | None = None
    metadata: dict[str, CustomsMetadataValue] = Field(default_factory=dict)


class ContentQualityReport(BaseModel):
    """Data-quality report emitted by ingestion and CI jobs.

    Args:
        source_family: Source family covered by the report.
        corpus_version: Content corpus version.
        generated_at: Report generation timestamp.
        total_records: Number of records inspected.
        valid_records: Number of records accepted.
        invalid_records: Number of records rejected.
        warning_count: Number of non-blocking warnings.
        counts: Named counters for source-specific diagnostics.
        issues: Structured data-quality issues.
    """

    source_family: str
    corpus_version: str = ""
    generated_at: datetime = Field(default_factory=datetime.now)
    total_records: int = 0
    valid_records: int = 0
    invalid_records: int = 0
    warning_count: int = 0
    counts: dict[str, int] = Field(default_factory=dict)
    issues: list[ContentQualityIssue] = Field(default_factory=list)

    @computed_field  # type: ignore[misc]
    @property
    def blocking_issue_count(self) -> int:
        """Return the number of blocking issues.

        Returns:
            Count of issues with ``blocked`` severity plus invalid records.
        """

        return self.invalid_records + sum(1 for issue in self.issues if issue.severity == "blocked")


class LLMProvider(StrEnum):
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    NVIDIA = "nvidia"
    MOCK = "mock"
    OLLAMA = "ollama"


# ============================================================================
# Classification Models
# ============================================================================




class Item(BaseModel):
    """Product to be classified."""

    description: str
    regulatory_effective_date: date | None = None
    product_profile: ProductProfile = Field(default_factory=ProductProfile)
    material: str | None = None
    intended_use: str | None = None
    country_of_origin: str | None = None
    preference_eligible: bool | None = None
    importer_eori: str | None = None
    taric_code: str | None = None  # Expected for valuation
    image_base64: str | None = None  # Optional product image
    language: str | None = None  # Language for response (e.g., "en", "bg")
    additional_context: str | None = None  # Supporting doc context (material specs, intended use, etc.)
    classification_fact_delta: ClassificationFactDelta | None = None
    candidate_codes: list[str] = Field(
        default_factory=list,
        description=(
            "Document-supplied or dossier-derived HS/CN/TARIC candidate codes (digits only). "
            "Used to fetch heading-level CN explanatory notes for the prompt; never trusted as the answer."
        ),
    )


class Alternative(BaseModel):
    """Alternative classification considered."""

    code: str
    description: str
    reason_rejected: str


class ClassificationResult(BaseModel):
    """Result of TARIC classification."""

    evidence_comparison: EvidenceComparison | None = None
    taric_code: str = Field(..., description="10-digit TARIC code")
    taric_code_formatted: str = Field(..., description="Formatted: XXXX.XX.XX.XX")
    description: str = Field(..., description="Official code description")
    llm_description: str | None = Field(
        default=None,
        description="Raw model-supplied description before official child validation.",
    )
    official_description_source: str | None = Field(
        default=None,
        description="Source that last validated or replaced the displayed description.",
    )
    confidence: ConfidenceLevel
    confidence_reasoning: str | None = Field(default=None, description="Why this confidence level was chosen")
    fact_validation_notes: list[str] = Field(
        default_factory=list,
        description="Audit notes for fact/candidate consistency checks.",
    )
    fact_set_summary: dict[str, CustomsMetadataValue] = Field(
        default_factory=dict,
        description="Sanitized summary of normalized facts used by deterministic validation.",
    )
    candidate_validation_summary: dict[str, CustomsMetadataValue] = Field(
        default_factory=dict,
        description="Sanitized deterministic candidate validation summary.",
    )
    clarification_blockers: list[str] = Field(
        default_factory=list,
        description="Specific missing facts that block reliable classification.",
    )
    selection_decision_source: str | None = Field(
        default=None,
        description="Source that selected or confirmed the final classification candidate.",
    )
    missing_classification_attributes: list[str] = Field(
        default_factory=list,
        description="Specific product facts missing or ambiguous for classification confidence",
    )
    reasoning: str = Field(..., description="Step-by-step reasoning citing legal notes")
    alternatives: list[Alternative] = Field(default_factory=list)
    legal_notes_used: list[str] = Field(default_factory=list)
    pre_classification_evidence: list["PreClassificationEvidence"] = Field(
        default_factory=list,
        description="Precedent evidence retrieved before the classification LLM call",
    )
    post_classification_citations: list["PostClassificationCitation"] = Field(
        default_factory=list,
        description="Display-only citations attached after the classification decision",
    )
    pre_classification_retrieval_query_hash: str = Field(
        default="",
        description="Stable hash of the pre-classification retrieval query",
    )
    pre_classification_retrieval_corpus_version: str = Field(
        default="",
        description="BTI/ECJ corpus versions used for pre-classification retrieval",
    )
    classification_warnings: list["ClassificationWarning"] = Field(
        default_factory=list,
        description="Review warnings specific to classification confidence and precedent conflicts",
    )
    requires_final_confirmation: bool = Field(
        default=False,
        description="Whether a human reviewer must confirm before relying on the result",
    )
    final_confirmation_reason: str | None = Field(
        default=None,
        description="Reviewer-facing reason final confirmation is required",
    )
    bti_references: list["BTIDecision"] = Field(default_factory=list)
    ecj_rulings: list["ECJRuling"] = Field(default_factory=list)
    regulatory_warnings: list["RegulatoryWarning"] = Field(default_factory=list)
    measure_risks: list[TaricMeasureRisk] = Field(
        default_factory=list,
        description="Structured TARIC risk contracts for ADD/CVD, quotas, and restrictions",
    )
    additional_codes: list[TaricAdditionalCode] = Field(
        default_factory=list,
        description="Separate 4-character TARIC additional codes required by measures",
    )
    needs_clarification: bool = False
    clarification_question: str | None = None
    gir_rule_applied: str | None = Field(
        default=None,
        description="GIR rule that ultimately resolved the classification",
    )
    essential_character_factors: list[str] = Field(
        default_factory=list,
        description="GIR 3(b) factor analysis for composite goods and sets",
    )
    debug_metadata: dict[str, CustomsMetadataValue] = Field(
        default_factory=dict,
        description="Internal parser/refinement diagnostics for audit debugging",
    )

    # Lineage / audit fields (MVP-107)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used (e.g. openai)")
    model_id: str = Field(default="", description="LLM model identifier (e.g. gpt-5-mini)")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the system prompt")
    context_sha: str = Field(
        default="",
        description=(
            "SHA-256[:12] of the full system + user prompt actually sent to the model "
            "(legal context, evidence dossier, item facts). Reproduces the exact input for audit."
        ),
    )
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
    holder_name: str | None = None
    holder_eori: str | None = None
    holder_match: bool | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    binding_status: BTIBindingStatus = "unknown"
    legal_weight: BTILegalWeight = "unknown"

    @model_validator(mode="after")
    def _derive_binding_status(self) -> Self:
        """Derive BTI binding status from holder and validity metadata.

        Args:
            None.

        Returns:
            The validated BTI decision with legal status fields filled.

        Raises:
            None.
        """

        if self.valid_from is None:
            self.valid_from = self._parse_optional_date(self.start_date)
        if self.valid_to is None:
            self.valid_to = self._parse_optional_date(self.end_date)

        today = date.today()
        status_text = (self.status or "").strip().lower()
        expired = (self.valid_to is not None and self.valid_to < today) or status_text in {
            "cancelled",
            "canceled",
            "expired",
            "invalid",
            "invalidated",
            "not valid",
            "outdated",
            "revoked",
        }
        not_yet_valid = self.valid_from is not None and self.valid_from > today
        valid_now = status_text == "valid" or (
            (self.valid_from is None or self.valid_from <= today)
            and (self.valid_to is None or self.valid_to >= today)
            and (self.valid_from is not None or self.valid_to is not None)
        )

        if expired or not_yet_valid:
            self.binding_status = "expired"
            self.legal_weight = "expired"
            return self

        if self.holder_match is True and valid_now:
            self.binding_status = "binding_on_user"
            self.legal_weight = "binding"
            return self

        if (
            status_text == "valid"
            or self.valid_from is not None
            or self.valid_to is not None
            or self.holder_match is False
        ):
            self.binding_status = "persuasive_only"
            self.legal_weight = "persuasive"
            return self

        self.binding_status = "unknown"
        self.legal_weight = "unknown"
        return self

    def legal_disclaimer(self, language: str | None = None) -> str:
        """Return the user-facing legal disclaimer for this BTI.

        Args:
            language: Optional user-facing language code.

        Returns:
            Human-readable legal status disclaimer.

        Raises:
            None.
        """

        if self.binding_status == "binding_on_user":
            return localized_message("bti.legal.binding_on_user", language)
        if self.binding_status == "expired":
            return localized_message("bti.legal.expired", language)
        if self.binding_status == "persuasive_only":
            return localized_message("bti.legal.persuasive_only", language)
        return localized_message("bti.legal.unknown", language)

    @staticmethod
    def _parse_optional_date(value: str | date | None) -> date | None:
        if value is None or isinstance(value, date):
            return value
        stripped = str(value).strip()
        if not stripped:
            return None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(stripped[:10], fmt).date()
            except ValueError:
                continue
        return None


class BTIRetrievalResult(BaseModel):
    """Internal BTI retrieval candidate with audit-only ranking metadata.

    Args:
        decision: BTI decision loaded from the local EBTI database.
        retrieval_channels: Retrieval paths that produced the candidate.
        keyword_score: Internal deterministic keyword ranking score.
        semantic_score: Internal vector similarity score.
        matched_terms: Product terms matched by keyword retrieval.
        product_overlap_terms: Meaningful product terms shared with the user item.
        product_overlap_score: Deterministic product comparability score.
        relevance_reason: Plain-language explanation safe for audit trails.
        gate_outcome: Deterministic retrieval gate outcome.
        evidence_tier: Structured evidence tier for review and ranking.
    """

    decision: BTIDecision
    retrieval_channels: list[BTIRetrievalChannel] = Field(default_factory=list)
    keyword_score: float | None = Field(default=None, exclude=True)
    semantic_score: float | None = Field(default=None, exclude=True)
    matched_terms: list[str] = Field(default_factory=list)
    product_overlap_terms: list[str] = Field(default_factory=list)
    product_overlap_score: float = Field(default=0.0, exclude=True)
    relevance_reason: str = ""
    gate_outcome: BTIRetrievalGateOutcome = "rejected"
    evidence_tier: BTIEvidenceTier = "rejected"
    retrieval_metadata: dict[str, CustomsMetadataValue] = Field(default_factory=dict)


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
    relevance: str = Field(description="Why this ruling is relevant (supports/contradicts)")
    legal_principle: str | None = Field(default=None, description="Legal principle or OPI rule applied")
    url: str | None = None
    confidence_score: float = Field(
        default=0.0,
        description="Backward-compatible display score. New ECJ results use relevance_score.",
    )
    semantic_score: float = Field(
        default=0.0,
        description="Embedding or discovery similarity score before deterministic ECJ gating.",
    )
    heading_match: bool = Field(
        default=False,
        description="Whether detected ECJ headings match the target or competing heading.",
    )
    classification_issue_match: bool = Field(
        default=False,
        description="Whether the official ECJ text discusses customs classification.",
    )
    product_overlap_score: float = Field(
        default=0.0,
        description="Deterministic overlap between product terms and ECJ context snippets.",
    )
    relevance_score: float = Field(
        default=0.0,
        description="Deterministic ECJ display relevance score after required gates.",
    )
    relevance_reason: str = Field(
        default="",
        description="Deterministic reason explaining why the ECJ case is displayable.",
    )
    detected_headings: list[str] = Field(
        default_factory=list,
        description="HS/CN/TARIC four-digit headings detected from official ECJ text.",
    )
    official_source_verified: bool = Field(
        default=False,
        description="Whether the ECJ case is backed by an official EUR-Lex/Cellar CELEX URL.",
    )


class PreClassificationEvidence(BaseModel):
    """Precedent evidence retrieved before the classification LLM call.

    Args:
        candidate_code: Candidate TARIC/CN/HS code supported or contradicted.
        source_type: Evidence family, currently BTI or ECJ.
        source_reference: BTI reference or ECJ case number.
        jurisdiction: Court or customs jurisdiction.
        member_state: EU member state for BTI decisions, when available.
        evidence_date: Decision or ruling date.
        product_similarity_summary: Short summary of product similarity.
        legal_status: Binding, persuasive, expired, or case-law status.
        reason_may_apply: Why this precedent might support the candidate.
        reason_may_not_apply: Why this precedent may be distinguishable.
        matched_terms: Product query terms matched by the retrieval candidate.
        match_quality: Whether the retrieval candidate had a strong, weak, or
            chapter-hint match.
        evidence_tier: Structured BTI evidence tier when source is BTI.
        normalized_candidate_code: Normalized TARIC/CN/HS code used for conflict
            checks and display.
        bti_decision: Original BTI decision, when the source is BTI.
        ecj_ruling: Original ECJ ruling, when the source is ECJ.
    """

    candidate_code: str
    source_type: ClassificationEvidenceSource
    source_reference: str
    jurisdiction: str | None = None
    member_state: str | None = None
    evidence_date: date | str | None = None
    product_similarity_summary: str
    product_overlap_terms: list[str] = Field(
        default_factory=list,
        description="Meaningful user-product terms also found in the precedent goods.",
    )
    product_overlap_score: float = Field(
        default=0.0,
        description="Deterministic product-overlap score used for precedent warning precision.",
    )
    legal_status: str = "unknown"
    reason_may_apply: str
    reason_may_not_apply: str
    matched_terms: list[str] = Field(default_factory=list)
    match_quality: PreClassificationMatchQuality = "unknown"
    evidence_tier: BTIEvidenceTier | None = None
    normalized_candidate_code: str = ""
    bti_decision: BTIDecision | None = None
    ecj_ruling: ECJRuling | None = None
    retrieval_metadata: dict[str, CustomsMetadataValue] = Field(default_factory=dict)


class PostClassificationCitation(BaseModel):
    """Display-only citation attached after the classification decision.

    Args:
        source_type: Citation family, currently BTI or ECJ.
        reference: BTI reference, ECJ case number, or other source anchor.
        candidate_code: Final classification code the citation was fetched for.
        title: Human-readable title.
        legal_status: Binding, persuasive, expired, or case-law status.
        legal_weight: Legal authority band shown in citation renderers.
        corpus_version: Corpus version or retrieval bundle date for this citation.
        retrieved_at: Retrieval timestamp.
        valid_from: First validity date when known.
        valid_to: Final validity date when known.
        display_enrichment: Always true for post-decision citations.
        summary: Short citation summary for UI and audit display.
    """

    source_type: ClassificationEvidenceSource
    reference: str
    candidate_code: str
    title: str = ""
    legal_status: str = "display_enrichment"
    legal_weight: CitationLegalWeight = "unknown"
    corpus_version: str | None = None
    retrieved_at: datetime | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    display_enrichment: bool = True
    summary: str = ""

    @model_validator(mode="after")
    def _derive_legal_weight(self) -> Self:
        """Derive legal weight from the citation source when omitted.

        Args:
            None.

        Returns:
            Citation with legal weight populated for BTI/ECJ display sources.

        Raises:
            None.
        """

        if self.legal_weight != "unknown":
            return self
        if self.source_type == "ecj":
            self.legal_weight = "binding_law"
        elif self.source_type == "bti":
            self.legal_weight = "persuasive_precedent"
        return self


class ClassificationWarning(BaseModel):
    """Review warning surfaced during classification.

    Args:
        warning_type: Stable machine-readable warning category.
        severity: User-facing warning severity.
        message: Reviewer-facing warning text.
        affected_codes: Candidate codes involved in the warning.
        source_references: BTI/ECJ references behind the warning.
    """

    warning_type: str
    severity: ReviewSeverity = "review_required"
    message: str
    affected_codes: list[str] = Field(default_factory=list)
    source_references: list[str] = Field(default_factory=list)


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

    chapters: list[str] = Field(description="List of chapter ranges (e.g., ['01-24'], ['50-63'])")
    type: str = Field(description="Calculation basis: 'value_exw' (ex-works price) or 'weight'")
    value: float = Field(description="Tolerance percentage")
    notes: str = Field(
        default="", description="Regulatory reference or additional notes"
    )
    rule_text: str = Field(
        default="", description="Raw or normalized agreement tolerance text"
    )
    agricultural_chapters_permitted: bool = Field(
        default=False,
        description="Whether chapters 1-24 are explicitly permitted by the rule",
    )
    restriction: Literal["none", "same_heading_only"] = Field(
        default="none",
        description="Additional restriction such as same_heading_only",
    )


class ToleranceInfo(BaseModel):
    """De minimis / tolerance information with chapter-specific rules."""

    general_percent: float = Field(default=0.0, description="Deprecated: use rules instead")
    textile_percent: float | None = Field(default=None, description="Deprecated: use rules instead")
    applies_to_product: bool = Field(default=True, description="Whether tolerance is applicable to this product")
    notes: str = ""
    rules: list[ChapterToleranceInfo] = Field(default_factory=list, description="Chapter-specific tolerance rules")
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
    # "requires_more_info"        - critical data missing (BOM, input HS codes, EXW price)
    # "likely_qualifies"          - evidence supports preferential origin
    # "likely_does_not_qualify"   - manufacturing insufficient or PSR not met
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
    evidence: OriginEvidenceBundle | None = Field(
        default=None,
        description="Structured proof, BOM, supplier declaration, and transport evidence",
    )
    agreement_coverage: AgreementCoverageReport | None = Field(
        default=None,
        description="Content coverage report for the agreement used in this result",
    )
    non_preferential_result: Optional["NonPreferentialResult"] = Field(
        default=None,
        description="Companion UCC Art. 60 non-preferential origin assessment",
    )
    evidence_checklist: OriginEvidenceChecklistView | None = Field(
        default=None,
        description="Reviewable origin evidence checklist rendered in chat/batch surfaces.",
    )
    origin_evidence_pack: OriginClaimEvidencePack | None = Field(
        default=None,
        description="Filing-prep proof, authorization, and support document requirements.",
    )
    advisory_origin_status: AdvisoryOriginStatus | None = Field(
        default=None,
        description="Chat-oriented advisory conclusion separate from declaration filing readiness.",
    )
    filing_readiness: OriginFilingReadiness | None = Field(
        default=None,
        description="Declaration-filing readiness derived from the origin evidence pack.",
    )
    filing_blocking_reasons: list[str] = Field(
        default_factory=list,
        description="Strict declaration-filing blockers even when Chat remains advisory.",
    )
    filing_required_evidence: list[str] = Field(
        default_factory=list,
        description="Strict declaration-filing evidence still required.",
    )
    preference_eligible: bool | None = Field(
        default=None,
        description="Production eligibility for preferential duty after proof, transport, and review gates.",
    )
    finality: DecisionFinality | None = Field(
        default=None,
        description="Whether the origin decision is final or blocked by missing/review-required evidence.",
    )
    blocking_reasons: list[str] = Field(
        default_factory=list,
        description="Structured reasons preventing a final origin decision.",
    )
    required_evidence: list[str] = Field(
        default_factory=list,
        description="Evidence keys required before preferential or filing-ready origin can be final.",
    )
    legal_basis: list[str] = Field(
        default_factory=list,
        description="Machine-readable legal or derivation basis flags for the origin decision.",
    )
    source_provenance: list[EvidenceProvenance] = Field(
        default_factory=list,
        description="Fact provenance used to apply confidence caps and audit evidence.",
    )
    override_applied: bool = Field(
        default=False,
        description="Whether a reviewer override was applied to this origin decision.",
    )
    applied_override: ReviewerOverride | None = Field(
        default=None,
        description="Reviewer override used to finalise an otherwise blocked/review-required origin decision.",
    )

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
    def is_final_preferential(self) -> bool | None:
        """Return production-safe preferential eligibility.

        Service-produced results populate ``preference_eligible`` and
        ``finality``.  Raw legacy engine results without those fields retain
        the historical tri-state mapping for compatibility.
        """
        if self.preference_eligible is not None:
            return self.preference_eligible if self.finality == "final" else None
        if self.finality is not None and self.finality != "final":
            return None
        if self.status == "likely_qualifies":
            return True
        if self.status == "likely_does_not_qualify":
            return False
        return None  # requires_more_info

    @computed_field  # type: ignore[misc]
    @property
    def qualifies_preferential(self) -> bool | None:
        """Deprecated compatibility alias for ``is_final_preferential``."""

        warnings.warn(
            "OriginResult.qualifies_preferential is deprecated; use "
            "OriginResult.is_final_preferential instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.is_final_preferential


# ============================================================================
# ORIG-009: Trade Direction Models
# ============================================================================


class OriginRequest(BaseModel):
    """Flat, serialisable input model for origin determination.

    Both Chat and Batch flows populate this model and call
    ``OriginEngine.determine_origin()``.  Fields are optional so the engine
    can ask for them incrementally (``next_field`` / ``next_question``).

    Args:
        trade_direction: Import or export workflow.
        hs_code: Finished-product HS/CN/TARIC code.
        partner_country: Origin country for imports or destination for exports.
        agreement_slug: Explicit agreement override.
        proof_of_origin_available: Whether formal proof is held.
        proof_of_origin_type: Proof type, such as EUR.1 or statement on origin.
        manufacturing_description: Manufacturing process description.
        bom_provided: Bill of materials facts supplied by the caller.
        input_hs_codes: Input-material HS codes.
        exw_price: Finished-product EXW value.
        cumulation_applied: Whether the claim uses cumulation.
        cumulation_type: Bilateral, diagonal, full, or no cumulation.
        cumulation_partner_proof_available: Proof from a cumulating partner.
        pem_rule_compatibility_confirmed: PEM diagonal compatibility evidence.
        long_term_supplier_declaration_available: LTSD evidence for repeated supplies.
        repeated_supplies: Whether repeated supplies are being claimed.
        consult_if_no_proof: Import-only opt-in to consult despite no proof.
        direct_transport: Direct transport or non-alteration evidence state.
        evidence: Structured origin evidence bundle.
        origin_decision_channel: Decision context for advisory chat or strict filing.
        language: Language for PSR analysis.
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
    cumulation_applied: bool = False
    cumulation_type: Literal["bilateral", "diagonal", "full", "none"] | None = None
    cumulation_partner_proof_available: bool | None = None
    pem_rule_compatibility_confirmed: bool | None = None
    long_term_supplier_declaration_available: bool | None = None
    repeated_supplies: bool = False
    consult_if_no_proof: bool | None = None  # Import only: user chose "Consult"
    direct_transport: bool | None = None  # MVP-205: Direct transport from partner country to EU
    evidence: OriginEvidenceBundle | None = None
    origin_decision_channel: OriginDecisionChannel = "batch_filing"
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
    origin_result: OriginResult | None = None  # Full result when PSR analysis is done
    accepted_proofs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    explanation: str = ""
    non_preferential_result: Optional["NonPreferentialResult"] = Field(
        default=None,
        description="MVP-206: Non-preferential origin result (Art. 60 LLM assessment)",
    )
    evidence_checklist: OriginEvidenceChecklistView | None = Field(
        default=None,
        description="Reviewable origin evidence checklist for the current workflow result.",
    )
    origin_evidence_pack: OriginClaimEvidencePack | None = Field(
        default=None,
        description="Filing-prep origin claim evidence pack for this workflow result.",
    )
    advisory_origin_status: AdvisoryOriginStatus | None = Field(
        default=None,
        description="Chat-oriented advisory conclusion separate from declaration filing readiness.",
    )
    filing_readiness: OriginFilingReadiness | None = Field(
        default=None,
        description="Declaration-filing readiness derived from the origin evidence pack.",
    )
    filing_blocking_reasons: list[str] = Field(
        default_factory=list,
        description="Strict declaration-filing blockers even when Chat remains advisory.",
    )
    filing_required_evidence: list[str] = Field(
        default_factory=list,
        description="Strict declaration-filing evidence still required.",
    )
    preference_eligible: bool | None = Field(
        default=None,
        description="Production preferential-duty eligibility after finality gates.",
    )
    finality: DecisionFinality | None = Field(
        default=None,
        description="Whether the workflow result is final, requires input, or requires review.",
    )
    blocking_reasons: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    legal_basis: list[str] = Field(default_factory=list)
    override_applied: bool = False
    applied_override: ReviewerOverride | None = None
    decision_id: str = Field(default="", description="Decision id used for one-shot reviewer overrides.")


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
    annex_22_01_check: Literal[
        "not_applicable",
        "applicable_list_rule_required",
        "applicable_list_rule_checked",
    ] = "not_applicable"
    annex_22_01_warning: str | None = None
    manual_review_required: bool = False
    non_preferential_certificate_may_be_required: bool = Field(
        default=False,
        description="Whether Annex 22-02 style non-preferential origin proof may be required.",
    )
    certificate_warning: str | None = Field(
        default=None,
        description="Reviewer-facing warning about possible non-preferential origin certificate requirements.",
    )
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for non-preferential origin")
    model_id: str = Field(default="", description="LLM model identifier used for non-preferential origin")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the non-preferential origin prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of origin assessment")


# ============================================================================
# Regulatory Warning Models (MVP-203)
# ============================================================================


class RegulatoryWarning(BaseModel):
    """A regulatory warning surfaced from TARIC measures (ADD/CVD, quotas, restrictions)."""

    measure_type_id: int = Field(..., description="TARIC measure type ID (e.g. 552 for anti-dumping)")
    label: str = Field(..., description="Human-readable label for the measure type")
    regulation_oj_ref: str | None = Field(default=None, description="OJ reference for the regulation")
    manufacturer_required: bool = Field(
        default=False,
        description="Whether a manufacturer name is required for declaration",
    )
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

    def to_measure_risk(self) -> TaricMeasureRisk:
        """Convert a legacy warning into the shared TARIC risk contract.

        Returns:
            Structured declaration-facing TARIC measure risk.
        """

        citation = (
            Citation(
                source_type="taric_measure",
                title=self.label,
                citation=self.regulation_oj_ref or self.document_code or "",
                url_or_path=self.source_url,
                effective_date=_format_validity(self.valid_from, self.valid_to),
                excerpt=self.summary or "",
                confidence=1.0,
                legal_weight="binding_law",
                corpus_version=_metadata_text(self.metadata, "corpus_version", "taric_version"),
                retrieved_at=_metadata_datetime(self.metadata, "retrieved_at", "fetched_at"),
                valid_from=self.valid_from if isinstance(self.valid_from, date) else None,
                valid_to=self.valid_to if isinstance(self.valid_to, date) else None,
            )
            if self.regulation_oj_ref or self.document_code or self.source_url or self.summary
            else None
        )
        additional_code = AdditionalCodeRequirement(
            required=self.additional_code_required or self.manufacturer_required,
            additional_code_type=_metadata_text(
                self.metadata,
                "additional_code_type_id",
                "additional_code_type",
            ),
            additional_code=self.additional_code,
            description=_metadata_text(
                self.metadata,
                "additional_code_description",
                "additional_code_text",
            ),
            manufacturer_name=(
                self.metadata.get("manufacturer_name")
                if isinstance(self.metadata.get("manufacturer_name"), str)
                else None
            ),
            evidence_status="needs_review"
            if self.additional_code_required or self.manufacturer_required
            else "not_applicable",
            citation=citation,
        )
        additional_codes = []
        normalized_additional_code = _coerce_taric_additional_code(self.additional_code)
        if normalized_additional_code:
            additional_codes.append(
                TaricAdditionalCode(
                    code=normalized_additional_code,
                    type=_additional_code_type(
                        self.risk_category,
                        self.measure_type_id,
                        self.label,
                    ),
                    measure_id=self.measure_type_id,
                    description=_metadata_text(
                        self.metadata,
                        "additional_code_description",
                        "additional_code_text",
                        "manufacturer_name",
                    )
                    or "",
                    required=self.additional_code_required or self.manufacturer_required,
                    source_citation=citation,
                    conditions=_metadata_conditions(self.metadata),
                )
            )
        quota = QuotaExposure(
            exposed=bool(self.quota_order_number),
            order_number=self.quota_order_number,
            balance=_metadata_decimal(self.metadata, "quota_balance", "balance"),
            unit=_metadata_text(self.metadata, "quota_unit", "unit"),
            licence_required=self.licence_required,
            evidence_status="needs_review" if self.quota_order_number or self.licence_required else "not_applicable",
            citation=citation,
        )
        requirement_type = _licence_requirement_type(
            risk_category=self.risk_category,
            severity=self.severity,
            licence_required=self.licence_required,
            metadata=self.metadata,
        )
        licence_requirement_required = bool(
            self.licence_required
            or self.risk_category
            in {
                "prohibition",
                "restriction",
                "licence",
                "proof",
                "surveillance",
            }
            or self.document_code
            or self.document_type_code
        )
        licence_or_restriction = LicenceOrRestrictionRequirement(
            required=licence_requirement_required,
            requirement_type=requirement_type,
            document_type_code=self.document_type_code,
            document_code=self.document_code,
            document_description=self.document_description,
            blocking=self.severity == "blocked" or requirement_type == "prohibition",
            evidence_status="needs_review" if licence_requirement_required else "not_applicable",
            citation=citation,
        )
        return TaricMeasureRisk(
            measure_type_id=self.measure_type_id,
            label=self.label,
            risk_category=_normalize_risk_category(
                self.risk_category,
                self.measure_type_id,
            ),
            severity=_normalize_review_severity(self.severity),
            origin_country=self.origin_country,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            duty_expression=self.duty_expression,
            regulation_id=_metadata_text(self.metadata, "regulation_id", "regulationId"),
            regulation_oj_ref=self.regulation_oj_ref,
            source_url=self.source_url,
            additional_code=additional_code,
            additional_codes=additional_codes,
            quota=quota,
            licence_or_restriction=licence_or_restriction,
            review_fields=_normalize_review_fields(self.review_fields),
            citations=[citation] if citation is not None else [],
            metadata=dict(self.metadata),
        )


_REVIEW_FIELD_KEYS: set[str] = {
    "manufacturer",
    "additional_taric_code",
    "proof_or_licence_present",
    "quota_claimed",
    "manual_signoff",
    "review_comment",
    "bom_components",
    "supplier_declaration",
    "direct_transport",
    "manufacturing_notes",
}

_REVIEW_FIELD_ALIASES: dict[str, ReviewFieldKey] = {
    "manufacturer": "manufacturer",
    "additional_taric_code": "additional_taric_code",
    "proof_or_licence": "proof_or_licence_present",
    "proof_or_licence_present": "proof_or_licence_present",
    "quota_claim": "quota_claimed",
    "quota_claimed": "quota_claimed",
    "manual_signoff": "manual_signoff",
    "review_comment": "review_comment",
    "bom_components": "bom_components",
    "supplier_declaration": "supplier_declaration",
    "direct_transport": "direct_transport",
    "manufacturing_notes": "manufacturing_notes",
}


def _format_validity(
    valid_from: date | str | None,
    valid_to: date | str | None,
) -> str | None:
    if valid_from and valid_to:
        return f"{valid_from} to {valid_to}"
    if valid_from:
        return f"from {valid_from}"
    if valid_to:
        return f"until {valid_to}"
    return None


def _additional_code_type(
    risk_category: str,
    measure_type_id: int,
    label: str,
) -> TaricAdditionalCodeType:
    """Map TARIC measure metadata to an additional-code family."""

    text = f"{risk_category} {label}".lower()
    if risk_category == "add_cvd" or measure_type_id in {552, 554}:
        return "add_cvd"
    if "safeguard" in text:
        return "safeguard"
    if risk_category == "quota" or "quota" in text:
        return "quota"
    if risk_category == "suspension" or "suspension" in text:
        return "suspension"
    return "other"


def _metadata_conditions(metadata: dict[str, str | int | float | bool | None]) -> list[str]:
    """Return compact additional-code condition text from scalar metadata."""

    conditions: list[str] = []
    for key in ("conditions", "condition", "risk_controls", "risk_rationale"):
        value = metadata.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "none" and text not in conditions:
            conditions.append(text)
    return conditions


def _coerce_taric_additional_code(value: str | None) -> str | None:
    """Return a valid four-character TARIC additional code, if present."""

    if value is None:
        return None
    normalized = str(value).strip().upper().replace(" ", "")
    if len(normalized) == 4 and normalized.isalnum():
        return normalized
    return None


def _normalize_risk_category(
    value: str,
    measure_type_id: int | None = None,
) -> TaricRiskCategory:
    if value in {
        "add_cvd",
        "quota",
        "suspension",
        "prohibition",
        "restriction",
        "licence",
        "proof",
        "surveillance",
        "additional_code",
        "other",
    }:
        normalized = value
    else:
        normalized = "other"

    if normalized != "other":
        return normalized  # type: ignore[return-value]
    if measure_type_id in {552, 554}:
        return "add_cvd"
    if measure_type_id in {122, 123}:
        return "quota"
    if measure_type_id in {277, 410, 430, 477}:
        return "restriction"
    return "other"


def _normalize_review_severity(value: str) -> ReviewSeverity:
    if value in {"info", "warning", "review_required", "blocked"}:
        return value  # type: ignore[return-value]
    return "warning"


def _metadata_text(
    metadata: dict[str, CustomsMetadataValue],
    *keys: str,
) -> str | None:
    for key in keys:
        value = metadata.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "none":
            return text
    return None


def _metadata_datetime(
    metadata: dict[str, CustomsMetadataValue],
    *keys: str,
) -> datetime | None:
    for key in keys:
        text = _metadata_text(metadata, key)
        if text is None:
            continue
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            continue
    return None


def _metadata_bool(
    metadata: dict[str, CustomsMetadataValue],
    *keys: str,
) -> bool:
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"1", "true", "yes", "y"}:
                return True
            if lowered in {"0", "false", "no", "n"}:
                return False
    return False


def _metadata_decimal(
    metadata: dict[str, CustomsMetadataValue],
    *keys: str,
) -> Decimal | None:
    for key in keys:
        value = metadata.get(key)
        if value is None or isinstance(value, (bool, list, dict)):
            continue
        text = str(value).strip().replace(",", "")
        if not text:
            continue
        try:
            return Decimal(text)
        except InvalidOperation:
            continue
    return None


def _licence_requirement_type(
    *,
    risk_category: str,
    severity: str,
    licence_required: bool,
    metadata: dict[str, CustomsMetadataValue],
) -> Literal["licence", "proof", "restriction", "prohibition", "condition", "other"]:
    if severity == "blocked" or risk_category == "prohibition":
        return "prohibition"
    if licence_required:
        return "licence"
    if _metadata_bool(metadata, "proof_required", "certificate_required"):
        return "proof"
    if risk_category == "proof":
        return "proof"
    if risk_category == "restriction":
        return "restriction"
    if risk_category == "licence":
        return "licence"
    if risk_category == "surveillance":
        return "condition"
    return "other"


def _normalize_review_fields(values: list[str]) -> list[ReviewFieldKey]:
    normalized: list[ReviewFieldKey] = []
    for value in values:
        mapped = _REVIEW_FIELD_ALIASES.get(value)
        if mapped is not None and mapped not in normalized:
            normalized.append(mapped)
    return normalized


# ============================================================================
# Valuation Models
# ============================================================================

ValuationCascadeMethodCode: TypeAlias = Literal["A", "B", "C", "D", "E", "F"]
ValuationReviewStatus: TypeAlias = Literal[
    "present",
    "missing",
    "needs_review",
    "not_applicable",
]
ValuationAdjustmentSourceState: TypeAlias = Literal[
    "document_extracted",
    "fallback_estimate",
    "reviewer_override",
    "missing",
    "not_applicable",
]
ValuationCascadeMethodStatus: TypeAlias = Literal[
    "selected",
    "attempted",
    "awaiting_data",
    "not_applicable",
    "skipped",
    "blocked",
]
ValuationAdjustmentCategory: TypeAlias = Literal["addition", "deduction"]


class ValuationReviewRequirement(BaseModel):
    """A reviewer-facing valuation data requirement.

    Args:
        key: Stable machine key for the required data point.
        label: Human-readable label shown in review surfaces.
        status: Whether the data is present, missing, needs review, or is not applicable.
        value: Optional scalar or structured value supporting the requirement.
        article: UCC article or implementation note associated with the requirement.
        note: Reviewer-facing explanation.
        manual_input: Whether the data point is expected from a human reviewer.

    Returns:
        A validated requirement record for valuation review.

    Raises:
        pydantic.ValidationError: If status or value types are invalid.
    """

    key: str
    label: str
    status: ValuationReviewStatus
    value: CustomsMetadataValue = None
    article: str | None = None
    note: str = ""
    manual_input: bool = False


class ValuationCascadeMethodReview(BaseModel):
    """Review state for one method in the UCC valuation cascade.

    Args:
        method_code: Method letter A through F.
        method_name: Human-readable method name.
        article: UCC legal basis for the method.
        status: Current state of the method in the cascade.
        required_data: Data requirements needed to use or review this method.
        fallback_reason: Reason this method was skipped or why the next method is needed.
        notes: Reviewer-facing method notes.

    Returns:
        A validated cascade method review record.

    Raises:
        pydantic.ValidationError: If method_code or status is invalid.
    """

    method_code: ValuationCascadeMethodCode
    method_name: str
    article: str
    status: ValuationCascadeMethodStatus = "skipped"
    required_data: list[ValuationReviewRequirement] = Field(default_factory=list)
    fallback_reason: str | None = None
    notes: list[str] = Field(default_factory=list)


class ValuationAdjustmentReview(BaseModel):
    """Review state for an Article 71 addition or Article 72 deduction.

    Args:
        key: Stable adjustment key from the valuation input.
        label: Human-readable adjustment label.
        category: Whether the adjustment is an addition or deduction.
        article: UCC article associated with the adjustment.
        amount: Amount in the valuation input currency.
        currency: Currency of the original amount.
        eur_amount: EUR amount when a calculation step supplied one.
        status: Whether the adjustment is present, missing, needs review, or not applicable.
        source: Source of the adjustment, such as invoice, incoterm, estimate, or manual input.
        source_state: Normalized source state for review UI and audit.
        note: Reviewer-facing explanation.

    Returns:
        A validated adjustment review record.

    Raises:
        pydantic.ValidationError: If amount or status values are invalid.
    """

    key: str
    label: str
    category: ValuationAdjustmentCategory
    article: str
    amount: Decimal = Decimal("0")
    currency: str = "EUR"
    eur_amount: Decimal | None = None
    status: ValuationReviewStatus = "not_applicable"
    source: str = "invoice"
    source_state: ValuationAdjustmentSourceState = "document_extracted"
    note: str = ""


class ValuationIncotermReview(BaseModel):
    """Incoterm-specific valuation adjustment review.

    Args:
        incoterm: Detected or reviewer-provided Incoterm.
        named_place: Named place associated with the Incoterm.
        logic: Reviewer-facing summary of the valuation treatment.
        freight_to_eu_border: Freight amount included as an Article 71 addition.
        freight_internal_eu: Freight amount treated as an Article 72 deduction.
        insurance_cost: Insurance amount used by the valuation flow.
        insurance_estimated: Whether insurance was estimated instead of evidenced.
        ddp_deduction_pending: Whether DDP was detected without an EU duty/tax deduction.
        review_required: Whether this Incoterm treatment needs manual review.
        warnings: Incoterm preprocessing warnings surfaced to the reviewer.

    Returns:
        A validated Incoterm review record.

    Raises:
        pydantic.ValidationError: If numeric values or flags are invalid.
    """

    incoterm: str | None = None
    named_place: str | None = None
    logic: str = "No Incoterm-specific adjustment was applied."
    freight_to_eu_border: Decimal | None = None
    freight_internal_eu: Decimal | None = None
    insurance_cost: Decimal | None = None
    insurance_estimated: bool = False
    ddp_deduction_pending: bool = False
    review_required: bool = False
    warnings: list[str] = Field(default_factory=list)


class ValuationRelatedPartyReview(BaseModel):
    """Related-party review for Article 70 transaction value eligibility.

    Args:
        buyer_seller_related: Whether a buyer/seller relationship was detected.
        relationship_justified: Whether arm's-length evidence was confirmed.
        status: Review status for the Article 70 related-party check.
        note: Reviewer-facing explanation.

    Returns:
        A validated related-party review record.

    Raises:
        pydantic.ValidationError: If status is invalid.
    """

    buyer_seller_related: bool = False
    relationship_justified: bool = False
    status: ValuationReviewStatus = "not_applicable"
    note: str = "No related-party relationship was identified."


class ValuationManualMethodInputReview(BaseModel):
    """Manual input requirements for Methods D, E, or F.

    Args:
        method_code: Manual method letter.
        label: Human-readable method label.
        provided: Whether enough manual input is already available.
        required_fields: Fields reviewers must provide for the method.
        calculation_table: Optional structured calculation rows for manual method review.
        note: Reviewer-facing explanation.

    Returns:
        A validated manual input review record.

    Raises:
        pydantic.ValidationError: If method_code or requirements are invalid.
    """

    method_code: Literal["D", "E", "F"]
    label: str
    provided: bool = False
    required_fields: list[ValuationReviewRequirement] = Field(default_factory=list)
    calculation_table: list[dict[str, CustomsMetadataValue]] = Field(default_factory=list)
    note: str = ""


class ValuationCascadeReview(BaseModel):
    """Typed review contract for the UCC Article 70-74 valuation cascade.

    Args:
        selected_method_code: Method code selected by the valuation cascade.
        selected_method: Human-readable selected valuation method.
        methods: Ordered method review records for Methods A through F.
        fallback_reasons: Reasons the cascade moved beyond earlier methods.
        blocking_reasons: Reasons the valuation cannot yet be approved.
        additions: Article 71 addition review rows.
        deductions: Article 72 deduction review rows.
        currency_rate: Currency-conversion requirement and exchange-rate evidence.
        incoterm: Incoterm treatment and review state.
        related_party: Article 70 related-party eligibility review.
        manual_inputs: Manual Method D/E/F data requirements.
        review_required: Whether a customs reviewer should inspect the cascade before filing.
        notes: Additional reviewer-facing notes.

    Returns:
        A validated valuation cascade review contract.

    Raises:
        pydantic.ValidationError: If nested review records are invalid.
    """

    selected_method_code: ValuationCascadeMethodCode | None = None
    selected_method: str | None = None
    methods: list[ValuationCascadeMethodReview] = Field(default_factory=list)
    fallback_reasons: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    additions: list[ValuationAdjustmentReview] = Field(default_factory=list)
    deductions: list[ValuationAdjustmentReview] = Field(default_factory=list)
    currency_rate: ValuationReviewRequirement | None = None
    incoterm: ValuationIncotermReview = Field(default_factory=ValuationIncotermReview)
    related_party: ValuationRelatedPartyReview = Field(default_factory=ValuationRelatedPartyReview)
    manual_inputs: list[ValuationManualMethodInputReview] = Field(default_factory=list)
    review_required: bool = False
    notes: list[str] = Field(default_factory=list)


class LineItemApportionment(BaseModel):
    """Per-line share of apportioned auxiliary costs.

    Args:
        gross_weight: Gross weight used for weight-based apportionment.
        line_value: Invoice line value used for value-based apportionment.

    Returns:
        A validated apportionment record.

    Raises:
        pydantic.ValidationError: If decimal fields are invalid.
    """

    gross_weight: Decimal | None = None
    line_value: Decimal | None = None


class Additions(BaseModel):
    """Costs added to the price actually paid or payable under UCC Article 71.

    Args:
        transport_to_border: Freight to the EU border.
        insurance: Insurance to the EU border.
        loading_charges: Loading and handling charges.
        commissions: Commission amounts other than buying commissions.
        brokerage_fees: Brokerage fees.
        selling_commissions: Selling commissions.
        packaging: Packaging costs.
        assists: Buyer-provided assists.
        royalties: Royalties and licence fees.
        resale_proceeds: Proceeds accruing to the seller.

    Returns:
        A validated additions contract.

    Raises:
        pydantic.ValidationError: If a value is negative.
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
    """Costs deducted from the price actually paid or payable under UCC Article 72.

    Args:
        transport_internal_eu: Freight after EU entry.
        installation_costs: Post-import installation costs.
        interest_charges: Separately stated interest.
        buying_commissions: Buying commissions.
        eu_duties_taxes: EU import duties and taxes included in the invoice price.

    Returns:
        A validated deductions contract.

    Raises:
        pydantic.ValidationError: If a value is negative.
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
        follow_up_date: Deadline or expected follow-up date.
        guarantee_required: Whether a guarantee/security is expected.
        guarantee_amount: Estimated guarantee/security amount.
        supporting_evidence: Evidence references supporting the provisional mark.
        reviewer_confirmed: Whether a reviewer confirmed provisional treatment.

    Returns:
        A validated provisional valuation marker.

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
        """Validate the provisional value range."""
        if (
            self.estimated_value_min is not None
            and self.estimated_value_max is not None
            and self.estimated_value_max < self.estimated_value_min
        ):
            raise ValueError("estimated_value_max cannot be below estimated_value_min")
        return self


class MethodAEligibilityFacts(BaseModel):
    """UCC Article 70 eligibility facts for transaction value.

    Args:
        sale_for_export_to_eu_confirmed: Whether sale for export to the EU is confirmed.
        buyer_restrictions_present: Whether buyer disposition/use restrictions are present.
        restrictions_permissible_or_non_influencing: Whether restrictions are allowed or non-influencing.
        indeterminable_conditions_present: Whether unquantifiable sale conditions are present.
        conditions_value_quantified: Whether condition values are quantified for valuation.
        resale_proceeds_to_seller_present: Whether resale proceeds accrue to the seller.
        resale_proceeds_value: Quantified resale proceeds amount.
        relationship_influenced_price: Whether relationship influenced the price.
        evidence: Source evidence for eligibility facts.

    Returns:
        A validated Article 70 eligibility fact set.

    Raises:
        pydantic.ValidationError: If decimal values are invalid.
    """

    sale_for_export_to_eu_confirmed: bool | None = None
    buyer_restrictions_present: bool | None = None
    restrictions_permissible_or_non_influencing: bool | None = None
    indeterminable_conditions_present: bool | None = None
    conditions_value_quantified: bool | None = None
    resale_proceeds_to_seller_present: bool | None = None
    resale_proceeds_value: Decimal | None = Field(default=None, ge=0)
    relationship_influenced_price: bool | None = None
    evidence: list[EvidenceProvenance] = Field(default_factory=list)


class ValuationInput(BaseModel):
    """Canonical input data for customs valuation calculation.

    Args:
        base_price: Invoice price actually paid or payable.
        currency: Invoice currency.
        invoice_date: Invoice date for currency and duty lookup.
        incoterm: Contract Incoterm.
        incoterm_named_place: Named place associated with the Incoterm.
        incoterms_version: Incoterms version, if known.
        quantity: Item quantity.
        unit: Item unit of measure.
        freight_to_eu_border: Freight to EU border when separately evidenced.
        freight_internal_eu: Freight after EU entry when separately evidenced.
        freight_split_detected: Whether freight is split by route leg.
        insurance_cost: Actual insurance cost.
        allow_insurance_estimate: Whether missing insurance may be estimated
            by advisory incoterm enrichment.
        additions: Article 71 additions.
        deductions: Article 72 deductions.
        buyer_seller_related: Whether buyer and seller are related.
        relationship_justified: Whether related-party price acceptability is justified.
        method_a_eligibility: Article 70 eligibility facts for Method A.
        valuation_execution_mode: Whether valuation runs as chat advisory or batch filing.
        manual_customs_value: Reviewer-entered customs value.
        manual_method_details: Reviewer-entered method detail.
        provisional_valuation: Optional provisional valuation marker.
        reverse_d_e: Whether Method E is applied before Method D.
        ddp_deduction_pending: Whether DDP duty/tax exclusion facts are incomplete.
        warnings: Non-blocking reviewer warnings.
        calculation_blockers: Structured blockers preventing final valuation.
        review_required_assumptions: Structured non-blocking assumptions requiring review.

    Returns:
        A validated canonical valuation input.

    Raises:
        pydantic.ValidationError: If required fields or values are invalid.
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
    allow_insurance_estimate: bool = True
    insurance_estimated: bool = False
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    method_a_eligibility: MethodAEligibilityFacts | None = None
    valuation_execution_mode: Literal["chat_advisory", "batch_filing"] = "chat_advisory"
    manual_customs_value: Decimal | None = None
    manual_method_details: str | None = None
    provisional_valuation: ProvisionalValuation | None = None
    reverse_d_e: bool = Field(default=False, description="If True, apply Method E before Method D per UCC Art. 74(1)")
    ddp_deduction_pending: bool = Field(
        default=False, description="True if DDP incoterm detected and eu_duties_taxes deduction is missing."
    )
    ddp_price_includes_import_vat: bool | None = Field(
        default=None,
        description="For DDP, whether the invoice price is confirmed to include import VAT.",
    )
    import_vat_rate: Decimal | None = Field(default=None, ge=0, le=100)
    ddp_duty_rate: Decimal | None = Field(default=None, ge=0, le=100)
    commercial_level: str | None = None
    warnings: list[str] = Field(default_factory=list)
    calculation_blockers: list[str] = Field(default_factory=list)
    requires_human_review: bool = False
    review_required_assumptions: list[str] = Field(default_factory=list)
    invoice_date_user_supplied: bool = False
    line_items: list[LineItemApportionment] | None = None
    apportionment_method: str | None = None
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)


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


LandedCostStatus: TypeAlias = Literal["final", "provisional", "blocked"]
DutyRateSourceType: TypeAlias = Literal["taric_service", "not_attempted", "unavailable"]
DutyRateUnit: TypeAlias = Literal["percent", "specific_or_compound", "unknown"]
DutyExpressionParseStatus: TypeAlias = Literal[
    "ad_valorem_rate",
    "parsed_ad_valorem",
    "parsed_specific",
    "parsed_compound",
    "unparsed",
    "not_available",
    "not_required",
]
ExchangeRateSourceType: TypeAlias = Literal["ecb", "not_applicable", "unavailable"]
RateChoiceBasis: TypeAlias = Literal["mfn", "preferential", "quota", "unknown"]


class DutyRateSourceReport(BaseModel):
    """Source details for the duty rate used in landed-cost calculation.

    Args:
        source_type: Source family used to obtain the rate.
        source_name: Human-readable source name.
        taric_code: TARIC code submitted for duty lookup.
        origin_country: Country of origin submitted for duty lookup.
        duty_rate: Percentage rate when an ad-valorem rate is available.
        duty_rate_unit: Whether the returned duty is percentage-based or specific/compound.
        source_reference: Source URL or stable reference for reviewer follow-up.
        evidence_status: Whether the source evidence is present or still missing.
        notes: Reviewer-facing notes about the lookup source.
    """

    source_type: DutyRateSourceType = "unavailable"
    source_name: str = "Duty rate unavailable"
    taric_code: str | None = None
    origin_country: str | None = None
    duty_rate: Decimal | None = None
    duty_rate_unit: DutyRateUnit = "unknown"
    source_reference: str | None = None
    evidence_status: EvidenceStatus = "missing"
    notes: list[str] = Field(default_factory=list)


class DutyExpressionParsingReport(BaseModel):
    """Parsing status for the TARIC duty expression behind the duty calculation.

    Args:
        status: Stable parsing outcome for the expression.
        raw_expression: Original expression text when available.
        parsed_type: Parsed duty type, such as ad_valorem, specific, or compound.
        display_text: Reviewer-facing formatted expression.
        manual_calculation_required: Whether a reviewer must calculate duty manually.
        notes: Reviewer-facing parsing notes.
    """

    status: DutyExpressionParseStatus = "not_available"
    raw_expression: str | None = None
    parsed_type: str | None = None
    display_text: str | None = None
    manual_calculation_required: bool = False
    notes: list[str] = Field(default_factory=list)


class ExchangeRateSourceReport(BaseModel):
    """Source details for the exchange rate used in valuation.

    Args:
        source_type: Source family used for exchange rates.
        source_name: Human-readable source name.
        currency: Original invoice currency.
        invoice_date: Invoice date used to derive the customs reference date.
        reference_date: ECB customs reference date when applicable.
        exchange_rate: Exchange rate applied to convert the invoice currency to EUR.
        evidence_status: Whether the exchange-rate evidence is present or missing.
        notes: Reviewer-facing notes about the exchange-rate rule.
    """

    source_type: ExchangeRateSourceType = "unavailable"
    source_name: str = "Exchange rate unavailable"
    currency: str | None = None
    invoice_date: date | None = None
    reference_date: date | None = None
    exchange_rate: Decimal | None = None
    evidence_status: EvidenceStatus = "missing"
    notes: list[str] = Field(default_factory=list)


class QuotaAssumptionReport(BaseModel):
    """Quota assumptions affecting the landed-cost calculation.

    Args:
        quota_applicable: Whether a quota measure was surfaced for the line.
        quota_order_numbers: Quota order numbers found in TARIC risk metadata.
        assumption: Human-readable statement of how quota was treated.
        evidence_status: Whether quota evidence is present, missing, or not applicable.
        review_required: Whether a reviewer must confirm quota eligibility before final use.
        notes: Reviewer-facing notes about quota treatment.
    """

    quota_applicable: bool = False
    quota_order_numbers: list[str] = Field(default_factory=list)
    assumption: str = "No tariff-rate quota was surfaced by the duty lookup."
    evidence_status: EvidenceStatus = "not_applicable"
    review_required: bool = False
    notes: list[str] = Field(default_factory=list)


class RateChoiceReport(BaseModel):
    """Preferential, quota, or MFN rate-choice decision for landed cost.

    Args:
        selected_basis: Rate basis used by the calculation.
        preferential_claimed: Whether preferential treatment was claimed by upstream data.
        preferential_agreement: Agreement label when supplied by upstream data.
        explanation: Human-readable reason for the selected basis.
        review_required: Whether preference or quota evidence must be reviewed.
    """

    selected_basis: RateChoiceBasis = "unknown"
    preferential_claimed: bool = False
    preferential_agreement: str | None = None
    explanation: str = ""
    review_required: bool = False


class TaxExclusionReport(BaseModel):
    """Taxes intentionally excluded from the landed-cost calculation.

    Args:
        vat_excluded: Whether import VAT is excluded from the landed-cost total.
        excise_excluded: Whether excise duties are excluded from the landed-cost total.
        excluded_taxes: Human-readable list of excluded tax categories.
        explanation: Reviewer-facing explanation of the exclusion.
    """

    vat_excluded: bool = True
    excise_excluded: bool = True
    excluded_taxes: list[str] = Field(default_factory=lambda: ["import VAT", "excise duties"])
    explanation: str = (
        "Total landed cost includes customs value plus import duty only. "
        "Import VAT, excise, and other national charges are excluded and must be calculated separately."
    )


class LandedCostConfidence(BaseModel):
    """Confidence and assumption contract for landed-cost outputs.

    Args:
        status: Whether the landed-cost output is final, provisional, or blocked.
        calculation_confidence: Overall confidence for the duty and landed-cost calculation.
        summary: Short reviewer-facing confidence summary.
        duty_rate_source: Source report for the duty rate.
        duty_expression_parsing: Parsing report for specific, compound, or ad-valorem duties.
        exchange_rate_source: Source report for exchange-rate conversion.
        quota_assumptions: Quota assumptions used by the calculation.
        rate_choice: Preferential, quota, or MFN rate-choice report.
        tax_exclusions: VAT and excise exclusions from the landed-cost total.
        unresolved_assumptions: Assumptions that must be resolved before final use.
        review_required: Whether a reviewer must resolve assumptions before declaration use.
    """

    status: LandedCostStatus = "blocked"
    calculation_confidence: ConfidenceLevel = ConfidenceLevel.LOW
    summary: str = ""
    duty_rate_source: DutyRateSourceReport = Field(default_factory=DutyRateSourceReport)
    duty_expression_parsing: DutyExpressionParsingReport = Field(default_factory=DutyExpressionParsingReport)
    exchange_rate_source: ExchangeRateSourceReport = Field(default_factory=ExchangeRateSourceReport)
    quota_assumptions: QuotaAssumptionReport = Field(default_factory=QuotaAssumptionReport)
    rate_choice: RateChoiceReport = Field(default_factory=RateChoiceReport)
    tax_exclusions: TaxExclusionReport = Field(default_factory=TaxExclusionReport)
    unresolved_assumptions: list[str] = Field(default_factory=list)
    review_required: bool = True


class ValuationResult(BaseModel):
    """Result of customs valuation."""

    transaction_value: Decimal
    currency: str
    customs_value: Decimal  # Final value for duty calculation
    provisional_customs_value: Decimal | None = Field(
        default=None,
        description=(
            "Review-only transaction-value base retained while required additions "
            "or eligibility inputs are outstanding."
        ),
    )
    valuation_method: str = "Transaction Value (Article 70)"
    fallback_reason: str | None = None
    confidence: ConfidenceLevel | None = None
    notes: list[str] = Field(default_factory=list)
    is_related_party: bool = False
    finality: DecisionFinality | None = Field(
        default=None,
        description="Whether valuation is final, blocked, review-required, or awaiting input.",
    )
    missing_information: list[str] = Field(
        default_factory=list,
        description="Canonical facts still needed before the valuation can be final.",
    )
    review_required: bool = Field(
        default=False,
        description="Whether a human reviewer must inspect this valuation before filing.",
    )
    calculation_blockers: list[str] = Field(
        default_factory=list,
        description="Structured blockers preventing final customs value or landed-cost calculation.",
    )
    next_required_method: Literal["D", "E"] | None = Field(
        default=None,
        description="Next valuation method data required before the cascade can continue.",
    )
    source_provenance: list[EvidenceProvenance] = Field(
        default_factory=list,
        description="Source provenance for facts used in valuation.",
    )
    override_applied: bool = Field(
        default=False,
        description="Whether a reviewer override was applied to this valuation decision.",
    )
    applied_override: ReviewerOverride | None = Field(
        default=None,
        description="Reviewer override used to finalise an otherwise blocked valuation.",
    )

    # Duty and landed cost
    duty_rate: Decimal | None = None
    duty_amount: Decimal | None = None
    total_landed_cost: Decimal | None = None
    duty_measure_type_id: int | None = None
    duty_measure_description: str | None = None
    duty_measure_regulation_id: str | None = None
    duty_measure_valid_from: str | None = None
    duty_measure_valid_to: str | None = None

    # Detailed calculation info
    exchange_rate_used: Decimal | None = None
    breakdown: ValuationBreakdown | None = None
    landed_cost_confidence: LandedCostConfidence | None = Field(
        default=None,
        description=(
            "Transparent duty, FX, quota, preference, and tax-exclusion confidence contract for landed-cost outputs"
        ),
    )

    # Regulatory warnings (ADD/CVD, quotas, prohibitions)
    regulatory_warnings: list[RegulatoryWarning] = Field(default_factory=list)
    measure_risks: list[TaricMeasureRisk] = Field(
        default_factory=list,
        description="Structured TARIC risk contracts for ADD/CVD, quotas, and restrictions",
    )

    # Duty expression (specific/compound duties parsed from TARIC)
    duty_expression: Optional["DutyExpression"] = Field(
        default=None,
        description="Parsed DutyExpression for specific/compound duties",
    )

    # MVP-207: Valuation conditions audit trail
    valuation_conditions: list["ValuationCondition"] = Field(
        default_factory=list,
        description="Recorded answers to assists/royalties/related-party checks (Art. 71 UCC)",
    )

    # SPR-039: Reviewer-facing Article 70-74 valuation cascade contract
    cascade_review: ValuationCascadeReview | None = Field(
        default=None,
        description="Transparent UCC Article 70-74 method cascade review state",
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
    net_goods_value: float | None = None
    tax_vat_amount: float | None = None
    invoice_total_payable: float | None = None
    invoice_total_includes_tax: bool | None = None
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
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for extraction")
    model_id: str = Field(default="", description="LLM model identifier used for extraction")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the extraction system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of extraction decision")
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
    proof_of_origin_type: str | None = None
    consult_if_no_proof: bool | None = None
    direct_transport: bool | None = None  # MVP-205: Direct transport from partner country to EU
    origin_evidence: OriginEvidenceBundle = Field(default_factory=OriginEvidenceBundle)
    input_hs_codes: list[str] | None = None
    exw_price: Decimal | None = None
    origin_last_prompt_field: str | None = None
    origin_last_prompt_text: str | None = None
    origin_repeat_count: int = 0

    # Valuation context
    invoice_value: float | None = None
    currency: str = "EUR"
    incoterm: str | None = None
    freight_to_eu_border: Decimal | None = None
    freight_internal_eu: Decimal | None = None
    insurance_cost: Decimal | None = None

    # MVP-207: Valuation conditions (Art. 71 UCC)
    assists_applies: bool | None = None
    assists_value: Decimal | None = None
    royalties_applies: bool | None = None
    royalties_value: Decimal | None = None
    sale_for_export_to_eu_confirmed: bool | None = None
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
    conversation_context: ConversationContext = Field(default_factory=ConversationContext)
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
    last_revision_intent: RevisionIntent | None = None
    last_revision_outcome: RevisionOutcome | None = None
    stale_domains: list[RevisionDomain] = Field(default_factory=list)
    pending_classification_revision: PendingClassificationRevision | None = None
    latest_classification_fact_delta: ClassificationFactDelta | None = None
    pending_origin_evidence: PendingOriginEvidence | None = None
    shared_document_context: SharedShipmentDocumentContext = Field(default_factory=SharedShipmentDocumentContext)
    pending_valuation_documents: PendingValuationDocuments | None = None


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
    pending_question_summary: str | None = None
    has_new_result: bool = False
    revision_intent: RevisionIntent | None = None
    revision_outcome: RevisionOutcome | None = None
    stale_domains: list[RevisionDomain] = Field(default_factory=list)
    classification_turn_intent: ClassificationTurnIntent | None = None
    suggested_actions: list[SuggestedAction] = Field(default_factory=list)
    origin_evidence_draft: OriginEvidenceDraft | None = None
    origin_assumptions: list[str] = Field(default_factory=list)


# Resolve forward references — DutyExpression is defined in core.duty_expression
# to avoid circular imports, but ValuationResult references it via a forward string.
def _rebuild_models() -> None:
    from customs_assistant.core.duty_expression import DutyExpression

    ClassificationResult.model_rebuild()
    OriginResult.model_rebuild()
    OriginFlowResult.model_rebuild()
    ValuationResult.model_rebuild(_types_namespace={"DutyExpression": DutyExpression})


_rebuild_models()
