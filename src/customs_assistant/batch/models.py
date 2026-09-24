"""
Pydantic models for batch processing.
"""

import re
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from customs_assistant.batch.approved_snapshot_handoff import ApprovedExtractionSnapshotHandoff
from customs_assistant.batch.draft_valuation import DraftValuationState
from customs_assistant.batch.decision_synthesis import BatchDecisionSynthesis
from customs_assistant.batch.decision_trace import PacketDecisionTrace
from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench
from customs_assistant.batch.declaration_completeness import DeclarationCompletenessResolution
from customs_assistant.batch.declaration_group_classification import DeclarationGroupTaricEnrichmentStatus
from customs_assistant.batch.declaration_line_grouping import DeclarationLineReviewGroup
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_origin import DeclarationOriginPreferenceResult
from customs_assistant.origin.batch_recommendation import BatchOriginRecommendation
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    ExtractionRunStatus,
)
from customs_assistant.batch.document_intelligence.packet_readiness import (
    PacketReadinessState,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommandLog,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    HumanCorrectionEvent,
)
from customs_assistant.batch.document_intelligence.review_queue import ReviewQueue
from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary
from customs_assistant.batch.document_intelligence.packet_consistency import PacketConsistencyReport
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    PacketSnapshotLedger,
    ReviewedOcrDraftProjection,
)
from customs_assistant.batch.document_intelligence.validation import DocumentValidationReport
from customs_assistant.batch.domain_confirmation_models import DomainConfirmationRecord
from customs_assistant.batch.domain_failures import DomainFailureOutcome
from customs_assistant.batch.domain_dossiers import SnapshotBoundDomainDossiers
from customs_assistant.batch.domain_readiness import BatchReadinessAggregate
from customs_assistant.batch.line_set_integrity import (
    LineSetChangeEvent,
    LineSetIntegrityReport,
)
from customs_assistant.batch.origin_results import (
    CountryOfOriginResult,
    DutyTreatmentResult,
    PreferenceOriginResult,
)
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.declaration_intake import DeclarationEvidenceLineage
from customs_assistant.core.models import (
    Alternative,
    BTIEvidenceTier,
    ConfidenceLevel,
    DecisionFinality,
    ECJRuling,
    EvidenceProvenance,
    TaricAdditionalCode,
    TaricMeasureRisk,
    ValuationCascadeReview,
)
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.misv.bg415a.export_state import Bg415AExportJobState
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineWorksheet,
    DeclarationValuationWorksheet,
)
from customs_assistant.valuation.models import ProvisionalValuation, TransportInvoiceExtraction


class ProviderStageIdentity(BaseModel):
    """Provider and model/runtime identity used for one packet stage."""

    stage: str
    provider: str
    model: str
    extraction_run_ids: list[str] = Field(default_factory=list)
    prompt_versions: list[str] = Field(default_factory=list)
    extractor_versions: list[str] = Field(default_factory=list)
    terminal_status: ExtractionRunStatus | None = None


class JobStatus(StrEnum):
    PROCESSING = "processing"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETE = "complete"
    BLOCKED_BEFORE_DECISION = "blocked_before_decision"
    ERROR = "error"


class ApprovedStageResumeStatus(StrEnum):
    """Outcome of one idempotent approved-stage resume request."""

    COMPLETED = "completed"
    ALREADY_COMPLETED = "already_completed"
    IN_PROGRESS = "in_progress"


class ApprovedStageResumeRequest(BaseModel):
    """Content-bound durable input for the post-approval decision stage."""

    schema_version: Literal["approved_stage_resume_request.v1"] = (
        "approved_stage_resume_request.v1"
    )
    job_id: str
    owner_id: str
    tenant_id: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approval_id: str


class ApprovedStageResumeResult(BaseModel):
    """Typed result returned by the durable approved-stage resume service."""

    schema_version: Literal["approved_stage_resume_result.v1"] = (
        "approved_stage_resume_result.v1"
    )
    job_id: str
    owner_id: str
    tenant_id: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approval_id: str
    status: ApprovedStageResumeStatus
    job_status: JobStatus


class PacketFinalizationStage(StrEnum):
    """Pre-decision packet stage performed after durable job reservation."""

    QUEUED = "queued"
    TRIAGE = "triage"
    RECONCILIATION = "reconciliation"
    VALIDATION = "validation"
    INVOICE_BUILD = "invoice_build"
    COMPLETE = "complete"


class PacketFinalizationStatus(StrEnum):
    """Lifecycle status for pre-decision packet finalization."""

    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETE = "complete"
    TIMED_OUT = "timed_out"
    FAILED = "failed"


class PacketFinalizationProgress(BaseModel):
    """Durable, PII-safe progress for pre-decision packet finalization."""

    stage: PacketFinalizationStage = PacketFinalizationStage.QUEUED
    status: PacketFinalizationStatus = PacketFinalizationStatus.QUEUED
    percent: int = Field(default=0, ge=0, le=100)
    idempotency_key: str = ""
    input_hash: str = ""
    cache_reused: bool = False
    safe_message: str = "Packet finalization is queued."
    started_at: datetime | None = None
    updated_at: datetime = Field(default_factory=datetime.now)
    completed_at: datetime | None = None


class BatchJobReservation(BaseModel):
    """Result of reserving an owner-scoped durable batch job."""

    job_id: str
    created: bool


class ItemStatus(StrEnum):
    """Processing status for individual line items."""
    PENDING = "pending"
    SUCCESS = "success"
    WARNING = "warning"  # Processed with issues (e.g. placeholder TARIC code)
    ERROR = "error"      # Failed to process
    REVIEWED = "reviewed"  # Manually reviewed and confirmed by user
    REQUIRES_INPUT = "requires_input"  # AUDIT-007: Needs human-provided data (e.g. Methods D/E)


class RegulatoryReviewField(StrEnum):
    """Reviewer fields required before approving a TARIC regulatory measure."""

    MANUFACTURER = "manufacturer"
    ADDITIONAL_TARIC_CODE = "additional_taric_code"
    PROOF_OR_LICENCE_PRESENT = "proof_or_licence_present"
    QUOTA_CLAIMED = "quota_claimed"
    MANUAL_SIGNOFF = "manual_signoff"
    REVIEW_COMMENT = "review_comment"


REGULATORY_ADD_CVD_MEASURE_TYPES: set[int] = {552, 554}
REGULATORY_QUOTA_MEASURE_TYPES: set[int] = {122, 123}
REGULATORY_PROOF_LICENCE_MEASURE_TYPES: set[int] = {277, 410, 430, 477}
REGULATORY_FIELD_LABELS: dict[RegulatoryReviewField, str] = {
    RegulatoryReviewField.MANUFACTURER: "Manufacturer",
    RegulatoryReviewField.ADDITIONAL_TARIC_CODE: "Additional TARIC Code",
    RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT: "Proof/Licence Present",
    RegulatoryReviewField.QUOTA_CLAIMED: "Quota Claim",
    RegulatoryReviewField.MANUAL_SIGNOFF: "Manual Signoff",
    RegulatoryReviewField.REVIEW_COMMENT: "Review Comment",
}
REGULATORY_REVIEW_FIELD_ORDER: tuple[RegulatoryReviewField, ...] = (
    RegulatoryReviewField.MANUFACTURER,
    RegulatoryReviewField.ADDITIONAL_TARIC_CODE,
    RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    RegulatoryReviewField.QUOTA_CLAIMED,
    RegulatoryReviewField.MANUAL_SIGNOFF,
    RegulatoryReviewField.REVIEW_COMMENT,
)


class FilingReadinessStatus(StrEnum):
    """Aggregate batch line filing readiness state.

    Args:
        None.

    Returns:
        String enum values used in serialized filing-readiness payloads.

    Raises:
        None.
    """

    FILING_READY = "filing_ready"
    NOT_READY_FOR_FILING = "not_ready_for_filing"


class DomainReadiness(BaseModel):
    """Structured filing-readiness state for one compliance domain.

    Args:
        domain: Domain covered by this readiness record.
        finality: Canonical finality state for the domain decision.
        field_key: Stable blocker field key for reviewer/action surfaces.
        blocking_reasons: Reasons this domain blocks filing readiness.
        required_evidence: Evidence or reviewer actions still required.
        warnings: Non-blocking warnings to carry forward.
        decision_id: Decision lineage identifier for the domain, when available.

    Returns:
        A validated domain readiness record.

    Raises:
        pydantic.ValidationError: If literals or nested values are invalid.
    """

    domain: Literal["classification", "origin", "valuation", "regulatory"]
    finality: DecisionFinality = "final"
    field_key: str
    blocking_reasons: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    decision_id: str | None = None

    @property
    def blocks_filing(self) -> bool:
        """Return whether this domain prevents declaration filing.

        Args:
            None.

        Returns:
            True when the domain is not final or has blocking reasons/evidence.

        Raises:
            None.
        """

        return self.finality != "final" or bool(self.blocking_reasons or self.required_evidence)


class FilingReadiness(BaseModel):
    """Aggregate structured filing-readiness state for one batch line.

    Args:
        status: Aggregate readiness status.
        declaration_ready: Whether the line can advance to declaration filing.
        domains: Per-domain readiness records.
        blockers: Domain records that currently block filing.
        blocking_reasons: Flattened reviewer-facing blocker reasons.
        required_evidence: Flattened evidence/action keys still required.
        warnings: Flattened non-blocking warnings.

    Returns:
        A validated filing-readiness contract.

    Raises:
        pydantic.ValidationError: If nested readiness records are invalid.
    """

    status: FilingReadinessStatus
    declaration_ready: bool
    domains: list[DomainReadiness] = Field(default_factory=list)
    blockers: list[DomainReadiness] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BatchReviewerOverrideRecord(BaseModel):
    """Reviewer-owned override audit record for batch declaration facts.

    Args:
        override_id: Stable identifier for this reviewer action.
        field_path: Dot-path of the declaration fact changed by the reviewer.
        old_value: Previous normalized value, if one existed.
        new_value: New normalized value supplied by the reviewer.
        scope: Scope used when applying the override.
        reviewer_identity: Session or reviewer identifier recorded for audit.
        recorded_at: Timestamp when the override was recorded.
        reason: Reviewer-facing reason or system-generated audit note.
        source_row_index: Source row index for copied/bulk overrides.
        target_row_index: Target row index that received the override.
        recalculation_status: Downstream recomputation status for this action.
        recalculation_message: Failure or status detail, if applicable.

    Returns:
        A validated override record suitable for export and audit packs.

    Raises:
        pydantic.ValidationError: If field values do not match the contract.
    """

    override_id: str
    field_path: str
    old_value: str | None = None
    new_value: str | None = None
    scope: Literal["item", "all_missing_origin", "bulk"] = "item"
    reviewer_identity: str = "unknown"
    recorded_at: datetime = Field(default_factory=datetime.now)
    reason: str = ""
    source_row_index: int | None = None
    target_row_index: int | None = None
    recalculation_status: Literal["pending", "completed", "failed"] = "pending"
    recalculation_message: str | None = None


class OriginProofAcknowledgement(BaseModel):
    """Reviewer acknowledgement that origin proof exists outside the system.

    Args:
        acknowledgement_id: Stable identifier for this acknowledgement.
        reviewer_identity: Session or reviewer identifier recorded for audit.
        recorded_at: Timestamp when the acknowledgement was recorded.
        scope: Scope covered by the acknowledgement.
        origin_country: Origin country covered by the acknowledgement.
        document_status: Evidence location/status selected by the reviewer.
        liability_statement: Fixed compliance responsibility text.
        filing_ready_override: Whether the acknowledgement clears filing proof blockers.

    Returns:
        A validated physical-proof acknowledgement.

    Raises:
        pydantic.ValidationError: If field values do not match the contract.
    """

    acknowledgement_id: str
    reviewer_identity: str = "unknown"
    recorded_at: datetime = Field(default_factory=datetime.now)
    scope: Literal["item", "all_missing_origin", "bulk"] = "item"
    origin_country: str | None = None
    document_status: Literal["physical_proof_acknowledged"] = "physical_proof_acknowledged"
    liability_statement: str = (
        "Reviewer confirmed physical origin documents are held and accepted "
        "filing responsibility."
    )
    filing_ready_override: bool = True


class OriginEvidenceAttachment(BaseModel):
    """Digital origin evidence attachment metadata and extraction result.

    Args:
        attachment_id: Stable identifier for this uploaded evidence file.
        filename: Sanitized source filename.
        sha256: SHA-256 checksum for the uploaded bytes.
        mime_type: Detected MIME type from upload validation.
        size_bytes: Uploaded file size in bytes.
        scope: Scope selected when applying the document.
        uploaded_at: Timestamp when the file was processed.
        extraction_status: Result of origin evidence extraction.
        extracted_origin_country: Claimed origin country found in the document.
        proof_type: Proof type found in the document, if any.
        summary_lines: Short extraction summary lines.
        warnings: Extraction or conflict warnings requiring review.
        source_text_excerpt: Bounded text excerpt used for audit.
        applied_to_row_indices: Row indices that received this attachment.

    Returns:
        A validated evidence attachment record.

    Raises:
        pydantic.ValidationError: If field values do not match the contract.
    """

    attachment_id: str
    filename: str
    sha256: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    scope: Literal["item", "all_missing_origin"] = "item"
    uploaded_at: datetime = Field(default_factory=datetime.now)
    extraction_status: Literal["extracted", "no_structured_facts", "conflict", "failed"]
    extracted_origin_country: str | None = None
    proof_type: str | None = None
    summary_lines: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    source_text_excerpt: str = ""
    applied_to_row_indices: list[int] = Field(default_factory=list)

_REVIEW_FIELD_ALIASES: dict[str, RegulatoryReviewField] = {
    "manufacturer": RegulatoryReviewField.MANUFACTURER,
    "additional_taric_code": RegulatoryReviewField.ADDITIONAL_TARIC_CODE,
    "additional_code": RegulatoryReviewField.ADDITIONAL_TARIC_CODE,
    "proof_or_licence_present": RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    "proof_or_licence": RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    "proof_or_license": RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    "licence": RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    "license": RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT,
    "quota_claimed": RegulatoryReviewField.QUOTA_CLAIMED,
    "quota_claim": RegulatoryReviewField.QUOTA_CLAIMED,
    "manual_signoff": RegulatoryReviewField.MANUAL_SIGNOFF,
    "review_comment": RegulatoryReviewField.REVIEW_COMMENT,
}


def _extract_measure_type_ids(warnings: list[str]) -> set[int]:
    """Extract TARIC measure type IDs from surfaced warning strings."""
    ids: set[int] = set()
    for warning in warnings:
        for match in re.finditer(r"measure type\s+(\d+)", warning, re.IGNORECASE):
            ids.add(int(match.group(1)))
    return ids


def _append_field(
    fields: list[RegulatoryReviewField],
    field: RegulatoryReviewField,
) -> None:
    """Append a regulatory review field once, preserving display order."""
    if field not in fields:
        fields.append(field)


def _ordered_fields(fields: list[RegulatoryReviewField]) -> list[RegulatoryReviewField]:
    """Return regulatory review fields in stable reviewer-facing order."""
    field_set = set(fields)
    return [field for field in REGULATORY_REVIEW_FIELD_ORDER if field in field_set]


def _review_field_from_key(key: str) -> RegulatoryReviewField | None:
    """Map shared TARIC risk review field keys to batch reviewer fields."""
    return _REVIEW_FIELD_ALIASES.get(key.strip().lower())


def _risk_requires_additional_code(risk: TaricMeasureRisk) -> bool:
    """Return whether a structured risk needs ADD/CVD manufacturer/code review."""
    return bool(
        risk.risk_category == "add_cvd"
        or risk.measure_type_id in REGULATORY_ADD_CVD_MEASURE_TYPES
        or (
            risk.additional_code is not None
            and (
                risk.additional_code.required
                or bool(risk.additional_code.additional_code)
                or bool(risk.additional_code.manufacturer_name)
            )
        )
        or any(additional_code.required for additional_code in risk.additional_codes)
    )


def _risk_requires_quota_review(risk: TaricMeasureRisk) -> bool:
    """Return whether a structured risk needs quota claim review."""
    return bool(
        risk.risk_category == "quota"
        or risk.measure_type_id in REGULATORY_QUOTA_MEASURE_TYPES
        or (risk.quota is not None and risk.quota.exposed)
    )


def _risk_requires_proof_or_licence_review(risk: TaricMeasureRisk) -> bool:
    """Return whether a structured risk needs proof/licence evidence review."""
    return bool(
        risk.risk_category in {"restriction", "licence", "proof"}
        or risk.measure_type_id in REGULATORY_PROOF_LICENCE_MEASURE_TYPES
        or (risk.quota is not None and risk.quota.licence_required)
        or (
            risk.licence_or_restriction is not None
            and (
                risk.licence_or_restriction.required
                or risk.licence_or_restriction.blocking
            )
        )
    )


def _add_structured_risk_review_fields(
    fields: list[RegulatoryReviewField],
    measure_risks: list[TaricMeasureRisk],
) -> None:
    """Add reviewer fields required by structured TARIC measure risks."""
    for risk in measure_risks:
        for review_field in risk.review_fields:
            mapped = _review_field_from_key(str(review_field))
            if mapped is not None:
                _append_field(fields, mapped)

        if _risk_requires_additional_code(risk):
            _append_field(fields, RegulatoryReviewField.MANUFACTURER)
            _append_field(fields, RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
        if _risk_requires_proof_or_licence_review(risk):
            _append_field(fields, RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
        if _risk_requires_quota_review(risk):
            _append_field(fields, RegulatoryReviewField.QUOTA_CLAIMED)

    if measure_risks:
        _append_field(fields, RegulatoryReviewField.MANUAL_SIGNOFF)
        _append_field(fields, RegulatoryReviewField.REVIEW_COMMENT)


def determine_regulatory_review_fields(
    measure_type_ids: list[int],
    warnings: list[str],
    measure_risks: list[TaricMeasureRisk] | None = None,
) -> list[RegulatoryReviewField]:
    """Determine reviewer fields required for surfaced TARIC measures.

    Args:
        measure_type_ids: Structured TARIC measure type IDs from duty lookup.
        warnings: Human-readable TARIC warning strings.
        measure_risks: Structured TARIC measure risk contracts from duty lookup.

    Returns:
        Ordered list of reviewer fields required before approval.
    """
    fields: list[RegulatoryReviewField] = []
    _add_structured_risk_review_fields(fields, measure_risks or [])

    ids = set(measure_type_ids) | _extract_measure_type_ids(warnings)
    warning_text = " ".join(warnings).lower()
    has_regulatory_risk = bool(ids or warning_text.strip())
    requires_add_cvd = bool(ids & REGULATORY_ADD_CVD_MEASURE_TYPES) or any(
        marker in warning_text
        for marker in (
            "anti-dumping",
            "countervailing",
            "manufacturer-specific",
        )
    )
    requires_quota = bool(ids & REGULATORY_QUOTA_MEASURE_TYPES) or "quota" in warning_text
    requires_proof_or_licence = bool(ids & REGULATORY_PROOF_LICENCE_MEASURE_TYPES) or any(
        marker in warning_text
        for marker in (
            "prohibition",
            "restriction",
            "licence",
            "license",
            "proof",
        )
    )

    if requires_add_cvd:
        _append_field(fields, RegulatoryReviewField.MANUFACTURER)
        _append_field(fields, RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
    if requires_proof_or_licence:
        _append_field(fields, RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
    if requires_quota:
        _append_field(fields, RegulatoryReviewField.QUOTA_CLAIMED)
    if has_regulatory_risk:
        _append_field(fields, RegulatoryReviewField.MANUAL_SIGNOFF)
        _append_field(fields, RegulatoryReviewField.REVIEW_COMMENT)
    return _ordered_fields(fields)

class OriginCertificateEvidence(BaseModel):
    """Proof-of-origin document metadata extracted from supporting documents.

    Args:
        country: Country shown on the proof document, if present.
        cert_type: Detected proof type such as EUR.1, EUR-MED, REX, LTSD, or
            statement on origin.
        details: Short evidence snippet from the document.
        citation: Page, section, or file reference for the evidence.
        number: Certificate or authorization number, if shown.

    Returns:
        A structured proof document record.

    Raises:
        pydantic.ValidationError: If field values cannot be coerced.
    """

    model_config = ConfigDict(extra="allow")

    country: str | None = None
    cert_type: str | None = None
    proof_type: str | None = None
    document_type: str | None = None
    details: str | None = None
    citation: str | None = None
    number: str | None = None


class BomComponentEvidence(BaseModel):
    """BOM or input-material evidence extracted from supporting documents.

    Args:
        component: Component or input material name.
        description: Component description if different from the name.
        country: Component country of origin or supply, if shown.
        hs_code: HS/TARIC code printed for the component.
        value: Component value, percentage, weight, or quantity contribution.
        citation: Page, section, or file reference for the component line.

    Returns:
        A structured BOM component record.

    Raises:
        pydantic.ValidationError: If field values cannot be coerced.
    """

    model_config = ConfigDict(extra="allow")

    component: str | None = None
    name: str | None = None
    description: str | None = None
    country: str | None = None
    origin_country: str | None = None
    hs_code: str | None = None
    input_hs_code: str | None = None
    taric_code: str | None = None
    value: str | None = None
    exw_value: str | None = None
    supplier: str | None = None
    manufacturer: str | None = None
    citation: str | None = None


class SupportingContextSuppression(BaseModel):
    """Audit record for supporting facts withheld from line-level prompts.

    Args:
        field_name: Supporting context field where the fact originated.
        value: Human-readable fact value that was withheld.
        reason: Short reviewer-facing reason for suppression.
        line_number: Batch line number the fact was withheld from, when known.
        line_description: Batch line description the fact was checked against.

    Raises:
        pydantic.ValidationError: If field values cannot be coerced.
    """

    field_name: str
    value: str
    reason: str
    line_number: int | None = None
    line_description: str | None = None


class SupportingDocContext(BaseModel):
    """Structured metadata extracted from supporting documents (one-time LLM extraction)."""
    # Origin evidence
    origin_certificates: list[OriginCertificateEvidence | str] = Field(default_factory=list, description="e.g. [{country: 'CN', cert_type: 'EUR.1', details: '...'}]")
    supplier_declarations: list[str] = Field(default_factory=list)
    seller_country: str | None = None
    exporter_country: str | None = None
    manufacturer_country: str | None = None
    country_of_dispatch: str | None = None
    country_of_origin: str | None = None
    claimed_origin_country: str | None = None
    bom_components: list[BomComponentEvidence | str] = Field(default_factory=list)
    input_hs_codes: list[str] = Field(default_factory=list)
    exw_price: str | None = None
    origin_evidence: list[str] = Field(default_factory=list)
    origin_citations: list[str] = Field(default_factory=list)
    shipping_route: str | None = None  # From Bill of Lading
    direct_transport_hint: bool | None = None
    direct_transport_evidence: list[str] = Field(default_factory=list)
    excluded_supporting_documents: list[str] = Field(default_factory=list)

    # Material & technical info
    material_specs: list[dict[str, str]] = Field(default_factory=list, description="e.g. [{product: '...', material: '95% polyester, 5% elastane'}]")
    technical_details: list[str] = Field(default_factory=list, description="Technical data sheet info")
    intended_use_notes: list[str] = Field(default_factory=list, description="Usage context from POs, emails")

    # Valuation-relevant
    incoterm_mentioned: str | None = None
    incoterm_named_place: str | None = None
    freight_to_eu_border: str | None = None
    freight_internal_eu: str | None = None
    freight_total: str | None = None
    freight_split_detected: bool = False
    insurance_cost: str | None = None
    buyer_seller_related: bool | None = None
    royalties_or_license_fees: str | None = None
    assists_or_tooling: str | None = None
    valuation_additions: dict[str, str] = Field(default_factory=dict)
    valuation_deductions: dict[str, str] = Field(default_factory=dict)

    # Raw summary for fallback injection
    raw_summary: str | None = None
    suppressed_context: list[SupportingContextSuppression] = Field(default_factory=list)


class PageInfo(BaseModel):
    """A single page extracted from a document."""
    page_num: int              # 1-based page number
    text: str                  # Full text content of this page
    char_count: int            # len(text), precomputed for chunking math
    source: str                # "mistral_ocr", "pypdf", "excel", "csv"


class DocumentChunk(BaseModel):
    """A group of consecutive pages to be processed as one unit."""
    chunk_index: int           # 0-based position in chunk sequence
    total_chunks: int          # Total number of chunks (set after all chunks created)
    pages: list[PageInfo]      # The pages in this chunk
    start_page: int            # First page number (1-based)
    end_page: int              # Last page number (1-based)
    is_overlap_start: bool     # True if first page(s) are overlap from previous chunk
    is_overlap_end: bool       # True if last page(s) are overlap into next chunk

    @property
    def text(self) -> str:
        """Concatenated text of all pages"""
        return "\n\n".join(p.text for p in self.pages)

    @property
    def char_count(self) -> int:
        """Total chars in this chunk"""
        return sum(p.char_count for p in self.pages)


class InvoiceHeader(BaseModel):
    """Invoice-level metadata, extracted per-chunk and merged."""
    invoice_number: str = ""
    invoice_date: str = ""        # DD-MM-YYYY
    currency: str = ""            # ISO code
    incoterm: str = ""            # CIF, FOB, etc.
    seller_name: str = ""
    seller_country: str = ""
    buyer_name: str = ""
    buyer_country: str = ""

    def completeness_score(self) -> int:
        """Count of non-empty fields. Used to pick the best header across chunks."""
        return sum(1 for f in type(self).model_fields if getattr(self, f, ""))


class ChunkResult(BaseModel):
    """Result from a single chunk extraction."""
    chunk_index: int
    header: InvoiceHeader | None = None
    items: list[dict] = Field(default_factory=list)
    raw_response: str = ""     # For debugging: the raw LLM output


class UploadedInvoice(BaseModel):
    """Represents an uploaded invoice file."""
    filename: str
    file_type: str  # pdf, csv, xlsx, image
    raw_content: bytes
    language: str = "en"
    additional_context: str | None = None  # User-provided context (emails, instructions)
    supporting_docs_context: str | None = None  # Full context incl. transport/other docs (for supporting context extraction)
    supporting_context: SupportingDocContext | None = None  # Deterministic context from document reconciliation
    upload_timestamp: datetime = Field(default_factory=datetime.now)
    ocr_verified: bool = False  # Whether OCR text was verified by user
    transport_data: TransportInvoiceExtraction | None = None  # Extracted transport invoice data (from Layer 2 ingestion)
    declaration_evidence_lineage: list[DeclarationEvidenceLineage] = Field(default_factory=list)
    document_bundle: DocumentBundle | None = None
    document_validation_report: DocumentValidationReport | None = None
    reviewed_ocr_draft: ReviewedOcrDraftProjection | None = None
    reviewed_ocr_rows: tuple[ReviewedGoodsRow, ...] | None = None

class ProcessedLineItem(BaseModel):
    """A single line item from an invoice with processing results."""
    _duty_refresh_generation: int = PrivateAttr(default=0)

    line_number: int
    line_id: str | None = None
    source_line_id: str | None = None
    source_identity_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    description: str

    # Classification
    taric_code: str | None = None
    taric_description: str | None = None
    classification_reasoning: str | None = None
    confidence_reasoning: str | None = None  # Why this confidence level was chosen
    missing_classification_attributes: list[str] = Field(default_factory=list)
    classification_confidence: ConfidenceLevel | None = None
    legal_notes: list[str] = Field(default_factory=list)
    alternatives: list[Alternative] = Field(default_factory=list)
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)  # AUDIT-008: Relevant ECJ court rulings
    classification_decision_id: str | None = None
    classification_candidate_confirmed: bool = False
    classification_confirmation_notes: str | None = None
    reviewer_candidate_code: str | None = None
    reviewer_candidate_description: str | None = None
    reviewer_candidate_reasoning: str | None = None
    classification_model_provider: str | None = None
    classification_model_id: str | None = None
    classification_prompt_sha: str | None = None
    classification_context_sha: str | None = None
    classification_taric_version: str | None = None
    classification_decided_at: datetime | None = None
    classification_correlation_id: str | None = None
    classification_semantic_bti_tier: BTIEvidenceTier | None = None
    classification_semantic_bti_confirmed: bool = False
    classification_failure_code: str | None = None

    # Origin
    origin_country: str | None = None
    # Persisted source of the currently effective origin.  The matching
    # override record remains the audit authority for an explicit decision;
    # this marker only distinguishes a packet-default inheritance from a
    # line-specific source value after JSON reload.
    origin_country_source: Literal["source", "packet_default", "explicit"] = "source"
    preference_eligible: bool | None = None
    preference_agreement: str | None = None
    origin_rule: str | None = None
    origin_reasoning: str | None = None
    origin_recommendation: BatchOriginRecommendation | None = None
    origin_recommendation_review_reasons: list[str] = Field(default_factory=list)
    proof_of_origin: str | None = None
    required_documents: list[str] = Field(default_factory=list)
    origin_confidence: ConfidenceLevel | None = None
    origin_flow_status: str | None = None  # OriginFlowResult.status from batch adapter (ORIG-013)
    country_of_origin_result: CountryOfOriginResult | None = None
    duty_treatment_result: DutyTreatmentResult | None = None
    preference_origin_result: PreferenceOriginResult | None = None
    missing_information: list[str] = Field(default_factory=list)  # Fields needing human review
    requires_proof_review: bool = False  # AUDIT-005: True when OCR missed proof but preference may apply
    origin_review_required: bool = False  # True when missing origin evidence blocks determination
    origin_evidence: list[str] = Field(default_factory=list)
    origin_citations: list[str] = Field(default_factory=list)
    origin_proof_risk_acknowledged: bool = False
    origin_proof_risk_acknowledged_at: datetime | None = None
    origin_proof_risk_note: str | None = None
    origin_override_records: list[BatchReviewerOverrideRecord] = Field(default_factory=list)
    origin_proof_acknowledgement: OriginProofAcknowledgement | None = None
    origin_evidence_attachments: list[OriginEvidenceAttachment] = Field(default_factory=list)
    origin_decision_id: str | None = None
    origin_reviewer_confirmed: bool = False
    origin_model_provider: str | None = None
    origin_model_id: str | None = None
    origin_prompt_sha: str | None = None
    origin_taric_version: str | None = None
    origin_agreement_version: str | None = None
    origin_decided_at: datetime | None = None
    origin_correlation_id: str | None = None

    # Valuation
    extraction_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    invoice_value: float | None = None
    currency: str = ""
    quantity: float | None = None
    unit: str | None = None
    package_count: str | None = None
    net_mass: str | None = None
    gross_mass: str | None = None
    incoterm: str | None = None
    customs_value: float | None = None
    duty_rate: float | None = None
    duty_amount: float | None = None
    duty_treatment_basis: str | None = None
    duty_measure_source: str | None = None
    duty_evidence_used: list[str] = Field(default_factory=list)
    duty_treatment_review_required: bool = False
    why_not_preferential: str | None = None
    duty_rate_override: float | None = Field(default=None, ge=0)
    duty_amount_override: float | None = Field(default=None, ge=0)
    duty_breakdown: str | None = None  # Markdown string explaining calculation
    regulatory_measure_type_ids: list[int] = Field(default_factory=list)
    regulatory_warnings: list[str] = Field(default_factory=list)
    measure_risks: list[TaricMeasureRisk] = Field(default_factory=list)
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    regulatory_citations: list[str] = Field(default_factory=list)
    # Legacy names kept while valuation and older exports migrate to regulatory_*.
    manufacturer_name: str | None = None
    additional_taric_code: str | None = None
    proof_or_licence_present: bool | None = None
    quota_claim: bool | None = None
    manual_signoff_required: bool = False
    manual_signoff_completed: bool = False
    manual_signoff_comment: str | None = None
    regulatory_manufacturer: str | None = None
    regulatory_additional_taric_code: str | None = None
    regulatory_proof_or_licence_present: bool | None = None
    regulatory_quota_claimed: bool | None = None
    regulatory_manual_signoff: bool = False
    regulatory_review_comment: str | None = None
    regulatory_reviewed_at: datetime | None = None
    valuation_confidence: ConfidenceLevel | None = None
    valuation_method_used: str | None = None  # AUDIT-007: e.g. "A", "B", "C", "D", "E", "F"
    valuation_decision_id: str | None = None
    valuation_reviewer_confirmed: bool = False
    valuation_model_provider: str | None = None
    valuation_model_id: str | None = None
    valuation_prompt_sha: str | None = None
    valuation_taric_version: str | None = None
    valuation_decided_at: datetime | None = None
    valuation_correlation_id: str | None = None
    valuation_cascade_review: ValuationCascadeReview | None = None
    valuation_review_required_assumptions: list[str] = Field(default_factory=list)
    valuation_assumption_acknowledgements: list[str] = Field(default_factory=list)
    valuation_override_records: list[BatchReviewerOverrideRecord] = Field(default_factory=list)
    declaration_valuation_worksheet: DeclarationValuationLineWorksheet | None = None
    provisional_valuation: ProvisionalValuation | None = None
    draft_valuation_state: DraftValuationState | None = None
    draft_valuation_override_records: list[BatchReviewerOverrideRecord] = Field(default_factory=list)
    filing_readiness: FilingReadiness | None = None

    # Declaration evidence lineage captured during document intake
    declaration_evidence_ids: list[str] = Field(default_factory=list)
    declaration_source_types: list[str] = Field(default_factory=list)
    declaration_lineage_json: list[str] = Field(default_factory=list)

    # Overall status
    candidate_duty_rate: float | None = None
    duty_taric_snapshot: DeclarationTaricEnrichment | None = None
    duty_lookup_failed: bool = False
    duty_lookup_error_code: str | None = Field(default=None, description="Redacted TARIC transport or SOAP failure category.")
    duty_review_reason: str | None = None
    status: ItemStatus = ItemStatus.PENDING
    error_message: str | None = None

    # Clarification for low-confidence items
    clarification_needed: str | None = None

    # Structured additional context (for reclassification)
    material_info: str | None = None
    intended_use_info: str | None = None

    # Edit tracking
    user_edited: bool = False
    is_reclassification: bool = False  # Flag to distinguish initial vs reclassification
    reviewed_at: datetime | None = None  # Timestamp when user marked as reviewed
    approved: bool = False  # Explicitly approved by user via approval workflow
    resolution_status: str | None = None
    additional_details: str | None = None
    packet_conflict_resolved_fields: list[str] = Field(default_factory=list)

    def regulatory_review_fields(self) -> list[RegulatoryReviewField]:
        """Return the TARIC regulatory reviewer fields required for this item.

        Returns:
            Ordered list of required regulatory review fields.
        """
        fields = determine_regulatory_review_fields(
            self.regulatory_measure_type_ids,
            self.regulatory_warnings,
            self.measure_risks,
        )
        missing_text = " ".join(self.missing_information).lower()
        if "manufacturer" in missing_text and RegulatoryReviewField.MANUFACTURER not in fields:
            fields.append(RegulatoryReviewField.MANUFACTURER)
        if (
            "additional taric" in missing_text or "additional code" in missing_text
        ) and RegulatoryReviewField.ADDITIONAL_TARIC_CODE not in fields:
            fields.append(RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
        if (
            "proof" in missing_text or "licence" in missing_text or "license" in missing_text
        ) and RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT not in fields:
            fields.append(RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
        if "quota" in missing_text and RegulatoryReviewField.QUOTA_CLAIMED not in fields:
            fields.append(RegulatoryReviewField.QUOTA_CLAIMED)
        if (
            self.manual_signoff_required or "manual signoff" in missing_text
        ) and RegulatoryReviewField.MANUAL_SIGNOFF not in fields:
            fields.append(RegulatoryReviewField.MANUAL_SIGNOFF)
        if (
            self.manual_signoff_required or "manual signoff" in missing_text
        ) and RegulatoryReviewField.REVIEW_COMMENT not in fields:
            fields.append(RegulatoryReviewField.REVIEW_COMMENT)
        return _ordered_fields(fields)

    def classification_confirmation_required(self) -> bool:
        """Return whether candidate confirmation is required before approval.

        Returns:
            True when alternatives, low confidence, or clarification require a
            reviewer to confirm the final candidate.
        """

        return bool(self.taric_code)

    def classification_confirmation_complete(self) -> bool:
        """Return whether the selected classification candidate is confirmed.

        Returns:
            True when no confirmation is required or a reviewer confirmed the
            selected candidate.
        """

        if not self.classification_confirmation_required():
            return True
        return self.classification_candidate_confirmed

    def missing_classification_confirmation(self) -> bool:
        """Return whether classification confirmation blocks approval.

        Returns:
            True when candidate confirmation is required and missing.
        """

        return not self.classification_confirmation_complete()

    def regulatory_review_required(self) -> bool:
        """Return whether this item needs TARIC regulatory review before approval.

        Returns:
            True when one or more regulatory reviewer fields are required.
        """
        return bool(self.regulatory_review_fields())

    def missing_regulatory_review_fields(self) -> list[RegulatoryReviewField]:
        """Return required TARIC regulatory reviewer fields that are not complete.

        Returns:
            Ordered list of missing regulatory review fields.
        """
        required = self.regulatory_review_fields()
        missing: list[RegulatoryReviewField] = []

        if (
            RegulatoryReviewField.MANUFACTURER in required
            and not (self.regulatory_manufacturer or self.manufacturer_name or "").strip()
        ):
            missing.append(RegulatoryReviewField.MANUFACTURER)
        if (
            RegulatoryReviewField.ADDITIONAL_TARIC_CODE in required
            and not (
                self.regulatory_additional_taric_code
                or self.additional_taric_code
                or ""
            ).strip()
        ):
            missing.append(RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
        if (
            RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT in required
            and self.regulatory_proof_or_licence_present is None
            and self.proof_or_licence_present is None
        ):
            missing.append(RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
        if (
            RegulatoryReviewField.QUOTA_CLAIMED in required
            and self.regulatory_quota_claimed is None
            and self.quota_claim is None
        ):
            missing.append(RegulatoryReviewField.QUOTA_CLAIMED)
        if (
            RegulatoryReviewField.MANUAL_SIGNOFF in required
            and not (self.regulatory_manual_signoff or self.manual_signoff_completed)
        ):
            missing.append(RegulatoryReviewField.MANUAL_SIGNOFF)
        if (
            RegulatoryReviewField.REVIEW_COMMENT in required
            and not (
                self.regulatory_review_comment
                or self.manual_signoff_comment
                or ""
            ).strip()
        ):
            missing.append(RegulatoryReviewField.REVIEW_COMMENT)

        return missing

    def regulatory_review_complete(self) -> bool:
        """Return whether all required TARIC regulatory reviewer fields are complete.

        Returns:
            True when no regulatory fields are required or all required fields are present.
        """
        return not self.missing_regulatory_review_fields()

class PacketReviewArchive(BaseModel):
    """Review decisions and approvals retained before explicit re-extraction."""

    archived_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str = "document_reextraction"
    ledger: PacketSnapshotLedger
    command_log: PacketReviewCommandLog | None = None


class DecisionOutputArchive(BaseModel):
    """Previous decision outputs retained only as revision-bound audit history."""

    snapshot_id: str | None = None
    snapshot_sha256: str | None = None
    archived_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str
    items: list[ProcessedLineItem] = Field(default_factory=list)
    normalized_lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    groups: list[DeclarationLineReviewGroup] = Field(default_factory=list)
    classifications: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    origins: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    enrichments: list[DeclarationTaricEnrichment] = Field(default_factory=list)
    valuation: DeclarationValuationWorksheet | None = None
    synthesis: BatchDecisionSynthesis | None = None
    trace: PacketDecisionTrace | None = None
    integrity: LineSetIntegrityReport | None = None
    export_state: Bg415AExportJobState | None = None


class BatchDecisionPipelineResult(BaseModel):
    """Hardened batch decision outputs plus UI-compatible line items.

    Args:
        normalized_lines: Declaration lines normalized from the document bundle.
        classification_workbenches: Per-line classification reviewer workbenches.
        valuation_worksheet: Shipment valuation worksheet, when valuation can run.
        origin_preferences: Per-line origin preference determinations.
        taric_enrichments: Per-line TARIC enrichment results, when available.
        completeness_resolution: Declaration completeness result, when available.
        line_groups: Review groups built from classified declaration lines.
        group_taric_statuses: Group-level TARIC/NTM status summaries.
        processed_items: UI-grid compatibility items mapped from hardened outputs.
        synthesis: Shipment-level broker decision synthesis.
    """

    normalized_lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    classification_workbenches: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    valuation_worksheet: DeclarationValuationWorksheet | None = None
    origin_preferences: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    taric_enrichments: list[DeclarationTaricEnrichment] = Field(default_factory=list)
    completeness_resolution: DeclarationCompletenessResolution | None = None
    line_groups: list[DeclarationLineReviewGroup] = Field(default_factory=list)
    group_taric_statuses: list[DeclarationGroupTaricEnrichmentStatus] = Field(default_factory=list)
    processed_items: list[ProcessedLineItem] = Field(default_factory=list)
    synthesis: BatchDecisionSynthesis
    provider_report: list[ProviderStageIdentity] = Field(default_factory=list)
    domain_failures: list[DomainFailureOutcome] = Field(default_factory=list)
    domain_dossiers: SnapshotBoundDomainDossiers | None = None
    approved_snapshot_handoff: ApprovedExtractionSnapshotHandoff | None = None
    derived_snapshot_artifacts: list[DerivedArtifact] = Field(default_factory=list)
    line_set_integrity: LineSetIntegrityReport



class ProvisionalDecisionPreview(BaseModel):
    """Unapproved, revision-bound calculation results for draft review only."""

    snapshot_sha256: str
    input_sha256: str
    status: Literal["running", "completed", "failed"] = "running"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    items: list[ProcessedLineItem] = Field(default_factory=list)
    classifications: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    origins: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    valuation: DeclarationValuationWorksheet | None = None
    failure_code: str | None = None
    failure_stage: str | None = None
    correlation_id: str | None = None
    duration_ms: int | None = None
    calculation: BatchDecisionPipelineResult | None = None


def _restored_reviewed_row_taric_code(
    snapshot: object,
    row: ReviewedGoodsRow,
    bundle: DocumentBundle | None = None,
) -> str | None:
    """Return a reviewed row's source HS/CN/TARIC value when one is available."""

    for attribute in ("document_hs_code", "hs_code", "taric_code"):
        value = getattr(row, attribute, None)
        if value:
            return str(value)
    line_id = str(getattr(row, "line_id", "") or "")
    candidates = (
        f"classification.{line_id}.taric_code",
        f"classification.{line_id}.document_hs_code",
        f"goods.{line_id}.document_hs_code",
        f"{line_id}.document_hs_code",
        "goods.document_hs_code",
        "document_hs_code",
        "classification.taric_code",
        "taric_code",
    )
    reviewed_values = getattr(snapshot, "reviewed_values", {}) or {}
    for key in candidates:
        value = reviewed_values.get(key)
        if value:
            return str(value)
    if bundle is not None:
        row_id = str(getattr(row, "line_id", "") or "")
        goods = getattr(getattr(bundle, "declaration_facts", None), "goods", None)
        for line in getattr(goods, "lines", ()) or ():
            if row_id != getattr(line, "line_id", "") and row_id not in (
                getattr(line, "source_candidate_ids", None) or ()
            ):
                continue
            value = _fact_value_text(getattr(line, "hs_code", None))
            if value:
                return value
            for fact in getattr(line, "supporting_facts", ()) or ():
                if str(getattr(fact, "key", "") or "") in {
                    "goods.document_hs_code",
                    "document_hs_code",
                    "goods.hs_code",
                    "hs_code",
                }:
                    value = _fact_value_text(fact)
                    if value:
                        return value
        for candidate in tuple(getattr(bundle, "merged_goods_candidates", ()) or ()) + tuple(
            getattr(getattr(bundle, "invoice_line_extraction", None), "candidates", ()) or ()
        ) + tuple(getattr(bundle, "goods_candidates", ()) or ()):
            if row_id and row_id != str(getattr(candidate, "candidate_id", "") or ""):
                continue
            value = str(getattr(candidate, "document_hs_code", "") or "").strip()
            if value:
                return value
    return None


def _fact_value_text(fact: object | None) -> str:
    """Return a fact value as text without importing document models at runtime."""

    value = getattr(fact, "value", fact)
    return str(value or "").strip()


def _reviewed_row_invoice_value(row: ReviewedGoodsRow) -> float | None:
    """Return the reviewed row invoice value as a float when numeric."""

    line_value = getattr(row, "line_value", None)
    value = getattr(line_value, "value", None)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _reviewed_row_fallback_customs_value(
    row: ReviewedGoodsRow,
    invoice_value: float | None,
) -> float | None:
    """Use EUR transaction value as a provisional draft customs value."""

    currency = str(
        getattr(row, "currency", None)
        or getattr(getattr(row, "line_value", None), "currency", None)
        or ""
    ).upper()
    if currency != "EUR":
        return None
    return invoice_value


def _failed_draft_item_from_reviewed_row(
    index: int,
    snapshot: object,
    row: ReviewedGoodsRow,
    bundle: DocumentBundle | None,
) -> ProcessedLineItem:
    """Expose approved review input on the draft page after decision refresh fails."""

    invoice_value = _reviewed_row_invoice_value(row)
    return ProcessedLineItem(
        line_number=index,
        line_id=f"decl-line-{index:03d}",
        source_line_id=row.line_id,
        description=row.description,
        quantity=float(row.quantity.value) if row.quantity is not None else None,
        unit=row.unit,
        invoice_value=invoice_value,
        currency=row.currency,
        package_count=row.package_count,
        net_mass=row.net_mass,
        gross_mass=row.gross_mass,
        customs_value=_reviewed_row_fallback_customs_value(row, invoice_value),
        taric_code=_restored_reviewed_row_taric_code(snapshot, row, bundle),
        status=ItemStatus.REQUIRES_INPUT,
    )


class BatchJob(BaseModel):
    """A batch processing job.

    Origin checking behaviour (when check_origin=True):
    All items are routed through OriginBatchProcessor (ORIG-013 state-machine
    flow). If trade_direction is not set at job creation, classify_item()
    defaults it to "import" and logs a warning. Setting trade_direction
    explicitly is recommended to avoid this fallback.
    """
    job_id: str
    owner_id: str = "legacy"
    tenant_id: str = "default"
    extraction_profile_name: str = "legacy"
    extraction_profile_version: str = "legacy.v1"
    legal_hold: bool = False
    status: JobStatus = JobStatus.PROCESSING
    language: str = "en"
    upload_timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_accessed: datetime = Field(default_factory=lambda: datetime.now(UTC))
    total_items: int = 0
    processed_items: int = 0
    items: list[ProcessedLineItem] = Field(default_factory=list)
    error: str | None = None
    packet_finalization_history: list[PacketFinalizationProgress] = Field(default_factory=list)
    packet_finalization: PacketFinalizationProgress = Field(
        default_factory=PacketFinalizationProgress
    )
    packet_pipeline_started: bool = False

    # Invoice metadata (extracted from document)
    invoice_date: date | None = None  # Extracted invoice date for FX rate lookup
    regulatory_effective_date: date | None = None  # Explicit legal date for TARIC/customs rules
    regulatory_context: TaricRegulatoryContext = Field(
        default_factory=TaricRegulatoryContext
    )

    # Structured context from supporting documents (extracted once by LLM)
    supporting_context: SupportingDocContext | None = None
    document_bundle: DocumentBundle | None = None
    document_validation_report: DocumentValidationReport | None = None
    packet_consistency_report: PacketConsistencyReport | None = None
    packet_review_summary: PacketReviewSummary | None = None
    human_correction_events: list[HumanCorrectionEvent] = Field(default_factory=list)
    packet_review_queue: ReviewQueue | None = None
    packet_readiness: PacketReadinessState | None = None
    domain_readiness: BatchReadinessAggregate | None = None
    normalized_declaration_lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    decision_output_snapshot_id: str | None = None
    decision_output_snapshot_sha256: str | None = None
    decision_outputs_stale: bool = False
    provisional_decision_preview: ProvisionalDecisionPreview | None = None
    decision_output_history: list[DecisionOutputArchive] = Field(default_factory=list)
    line_set_change_events: list[LineSetChangeEvent] = Field(default_factory=list)
    line_set_integrity: LineSetIntegrityReport | None = None
    declaration_line_groups: list[DeclarationLineReviewGroup] = Field(default_factory=list)
    classification_workbenches: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    declaration_classification_workbenches: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    declaration_origin_preferences: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    declaration_taric_enrichments: list[DeclarationTaricEnrichment] = Field(default_factory=list)
    declaration_group_taric_statuses: list[DeclarationGroupTaricEnrichmentStatus] = Field(
        default_factory=list
    )
    declaration_valuation_worksheet: DeclarationValuationWorksheet | None = None
    declaration_completeness_resolution: DeclarationCompletenessResolution | None = None
    decision_synthesis: BatchDecisionSynthesis | None = None
    domain_failures: list[DomainFailureOutcome] = Field(default_factory=list)
    domain_failure_history: list[DomainFailureOutcome] = Field(default_factory=list)
    packet_decision_trace: PacketDecisionTrace | None = None
    provider_report: list[ProviderStageIdentity] = Field(default_factory=list)
    bg415a_export_state: Bg415AExportJobState | None = None
    packet_review_history: list[PacketReviewArchive] = Field(default_factory=list)
    packet_snapshot_ledger: PacketSnapshotLedger | None = None
    reviewed_ocr_draft: ReviewedOcrDraftProjection | None = None
    reviewed_ocr_rows: tuple[ReviewedGoodsRow, ...] | None = None
    packet_review_command_log: PacketReviewCommandLog | None = None
    derived_snapshot_artifacts: list[DerivedArtifact] = Field(default_factory=list)
    approved_extraction_handoff: ApprovedExtractionSnapshotHandoff | None = None
    domain_confirmations: list[DomainConfirmationRecord] = Field(default_factory=list)

    # Transport invoice data (extracted via Layer 2 ingestion pipeline)
    transport_data: TransportInvoiceExtraction | None = None

    # Declaration evidence lineage retained for audit/export handoff
    declaration_evidence_lineage: list[DeclarationEvidenceLineage] = Field(default_factory=list)

    # Origin context (collected from user before processing)
    check_origin: bool = False
    target_market: str | None = None
    trade_agreement: str | None = None
    customs_procedure: str | None = None
    preference_claim: str | None = None
    manufacturing_location: str | None = None
    trade_direction: Literal["import", "export"] | None = None  # Defaults to "import" if None and check_origin is True (see classify_item)

    # Timing for ETA calculation
    processing_start_time: datetime | None = None
    estimated_completion_time: datetime | None = None

    # ECJ rulings (AUDIT-008): include in output; disable for perf-sensitive runs
    include_ecj_rulings: bool = True

    def invalidate_decision_outputs(self, *, reason: str) -> None:
        """Archive derived results and expose only review inputs until refresh."""
        if not self.decision_outputs_stale and (
            self.items or self.declaration_classification_workbenches or self.decision_synthesis
        ):
            self.decision_output_history.append(DecisionOutputArchive(
                snapshot_id=self.decision_output_snapshot_id,
                snapshot_sha256=self.decision_output_snapshot_sha256,
                reason=reason, items=self.items, normalized_lines=self.normalized_declaration_lines,
                groups=self.declaration_line_groups, classifications=self.declaration_classification_workbenches,
                origins=self.declaration_origin_preferences, enrichments=self.declaration_taric_enrichments,
                valuation=self.declaration_valuation_worksheet, synthesis=self.decision_synthesis,
                trace=self.packet_decision_trace, integrity=self.line_set_integrity,
                export_state=self.bg415a_export_state,
            ).model_copy(deep=True))
        self.items = [ProcessedLineItem(
            line_number=item.line_number, line_id=item.line_id, source_line_id=item.source_line_id,
            description=item.description, quantity=item.quantity, unit=item.unit,
            invoice_value=item.invoice_value, currency=item.currency,
            net_mass=item.net_mass, gross_mass=item.gross_mass, package_count=item.package_count,
            user_edited=item.user_edited,
            origin_country=(item.origin_country if item.origin_country_source == "explicit"
                            and item.origin_override_records else None),
            origin_country_source=item.origin_country_source,
            origin_override_records=[record.model_copy(deep=True) for record in item.origin_override_records],
        ) for item in self.items]
        if self.packet_snapshot_ledger is not None and self.packet_snapshot_ledger.snapshots:
            rows = {row.line_id: row for row in self.packet_snapshot_ledger.current_snapshot.reviewed_rows}
            for item in self.items:
                row = rows.get(item.source_line_id or "")
                if row is not None:
                    item.description = row.description
                    item.quantity = float(row.quantity.value) if row.quantity is not None else None
                    item.unit = row.unit
                    item.invoice_value = _reviewed_row_invoice_value(row)
                    item.currency = row.currency
                    item.net_mass = row.net_mass
                    item.gross_mass = row.gross_mass
                    item.package_count = row.package_count
        self.normalized_declaration_lines = []
        self.declaration_line_groups = []
        self.classification_workbenches = []
        self.declaration_classification_workbenches = []
        self.declaration_origin_preferences = []
        self.declaration_taric_enrichments = []
        self.declaration_group_taric_statuses = []
        self.declaration_valuation_worksheet = None
        self.declaration_completeness_resolution = None
        self.decision_synthesis = None
        self.packet_decision_trace = None
        self.line_set_integrity = None
        self.bg415a_export_state = None
        self.approved_extraction_handoff = None
        self.domain_confirmations = []
        self.domain_readiness = None
        self.decision_output_snapshot_id = None
        self.decision_output_snapshot_sha256 = None
        self.decision_outputs_stale = True
        self.processed_items = 0
        self.status = JobStatus.AWAITING_REVIEW
        self.error = "Packet inputs changed; refresh decisions for the current approved revision."

    def provisional_draft_items(self) -> list[ProcessedLineItem]:
        """Project saved source rows for display without approving or persisting them."""
        from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
        from customs_assistant.batch.declaration_lines import normalize_declaration_lines

        ledger = self.packet_snapshot_ledger
        if ledger is None or not ledger.snapshots:
            return []
        items = [
            _failed_draft_item_from_reviewed_row(index, ledger.current_snapshot, row, self.document_bundle)
            for index, row in enumerate(ledger.current_snapshot.reviewed_rows, 1)
        ]
        if self.document_bundle is None:
            return items
        bundle = project_reviewed_packet(self.document_bundle, ledger.current_snapshot)
        normalization = normalize_declaration_lines(bundle.declaration_facts,
            source_document_types={d.filename: d.document_type for d in bundle.documents},
            primary_goods_document=bundle.primary_goods_document,
            primary_goods_document_id=bundle.primary_goods_document_id,
            primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(include_adjustments=False),
            entity_graph=bundle.entity_graph, document_records=bundle.documents)
        by_source = {line.source_line_id: line for line in normalization.lines}
        for item, row in zip(items, ledger.current_snapshot.reviewed_rows):
            line = by_source.get(row.line_id)
            if line is None:
                continue
            for field in ("package_count", "net_mass", "gross_mass"):
                if getattr(item, field) is None and field not in row.cleared_fields:
                    setattr(item, field, getattr(line, field))
            item.source_provenance = [ref.to_provenance() for ref in line.document_references]
            item.origin_country = line.origin_country
            # A code printed on a source is evidence, not a completed suggestion.
            item.taric_code = None
        return items

    def restore_failed_draft_inputs(self, *, overlay_existing: bool = False) -> None:
        """Expose saved review rows after failure without inventing decisions."""
        ledger = self.packet_snapshot_ledger
        if not self.error or ledger is None or not ledger.snapshots:
            return
        if self.status is not JobStatus.AWAITING_REVIEW:
            return
        if self.items:
            if not overlay_existing:
                return
            rows = {row.line_id: row for row in ledger.current_snapshot.reviewed_rows}
            for item in self.items:
                row = rows.get(item.source_line_id or "") or rows.get(item.line_id or "")
                if row is None:
                    continue
                item.taric_code = _restored_reviewed_row_taric_code(
                    ledger.current_snapshot,
                    row,
                    self.document_bundle,
                )
                invoice_value = item.invoice_value
                if invoice_value is None:
                    invoice_value = _reviewed_row_invoice_value(row)
                    item.invoice_value = invoice_value
                item.customs_value = _reviewed_row_fallback_customs_value(row, invoice_value)
            self.decision_outputs_stale = True
            return
        self.items = [
            _failed_draft_item_from_reviewed_row(
                index,
                ledger.current_snapshot,
                row,
                self.document_bundle,
            )
            for index, row in enumerate(ledger.current_snapshot.reviewed_rows, 1)
        ]
        self.decision_outputs_stale = True

    def ensure_decision_outputs_current(self) -> None:
        """Quarantine unverified saved outputs without changing their source packet."""
        if self.decision_outputs_stale:
            # These are already quarantined review inputs, potentially restored
            # after a worker failure. Do not erase them or its diagnostic again.
            return
        ledger = self.packet_snapshot_ledger
        if ledger is None or not ledger.snapshots or self.status == JobStatus.PROCESSING:
            return
        if not any(item.taric_code or item.customs_value is not None for item in self.items) and not self.decision_synthesis:
            return
        approval = ledger.active_approval
        if approval is None or (
            self.decision_output_snapshot_id != approval.snapshot_id
            or self.decision_output_snapshot_sha256 != approval.snapshot_sha256
        ):
            self.invalidate_decision_outputs(reason="Saved decision output revision is unverified or outdated.")

    @model_validator(mode="after")
    def sync_classification_workbench_aliases(self) -> "BatchJob":
        """Keep legacy and declaration-prefixed workbench fields compatible.

        Returns:
            This job with both workbench field names populated when either
            compatibility name is supplied.
        """

        if self.classification_workbenches and not self.declaration_classification_workbenches:
            self.declaration_classification_workbenches = list(self.classification_workbenches)
        elif self.declaration_classification_workbenches and not self.classification_workbenches:
            self.classification_workbenches = list(self.declaration_classification_workbenches)
        return self
