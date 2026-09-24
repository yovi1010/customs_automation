"""Declaration classification reviewer workbench contracts."""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, Field, model_validator

from customs_assistant.batch.declaration_lines import (
    classification_eligible_line_hs_code,
    document_code_may_support_classification,
    goods_identity_requires_review,
)
from customs_assistant.classification.attribute_schema import (
    AttributeRequirement,
    AttributeSchemaRegistry,
)
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_config
from customs_assistant.classification.decision_models import CandidateValidationResult
from customs_assistant.classification.evidence_comparison import identity
from customs_assistant.core.classification_evidence import (
    DocumentCode,
    DocumentCoverage,
    EvidenceComparison,
    ProductFact,
    ProductProfile,
)
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, EvidenceProvenance, Item
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_line_grouping import DeclarationClassificationCandidateGroup
    from customs_assistant.batch.declaration_lines import (
        ClassificationEvidenceProfile,
        NormalizedDeclarationLine,
    )
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.models import BatchJob


logger = logging.getLogger(__name__)

SIBLING_CONTEXT_MAX_LINES = 12
SIBLING_CONTEXT_MAX_DESCRIPTION_CHARS = 80


class DeclarationClassificationDecisionStatus(StrEnum):
    """Reviewer decision status for a declaration classification line."""

    PENDING = "pending"
    APPROVED = "approved"
    NEEDS_INFO = "needs_info"
    REJECTED = "rejected"


def synchronize_manual_classification(job: "BatchJob", *, item_index: int) -> None:
    """Synchronize an audited manual selection without granting legal approval.

    Called inside the existing item-save transaction. Original model comparisons
    remain historical evidence, never explanations for a different manual code.
    """
    item = job.items[item_index]
    override = next((record for record in reversed(item.valuation_override_records)
                     if record.field_path == "taric_code"), None)
    if override is None or override.new_value != item.taric_code:
        return
    explanation = f"Reviewer selected {item.taric_code}. The earlier model comparison does not validate this manual selection."
    item.classification_reasoning = explanation
    item.confidence_reasoning = explanation
    item.taric_description = None
    item.reviewer_candidate_code = item.taric_code
    item.reviewer_candidate_reasoning = explanation
    for workbench in job.declaration_classification_workbenches:
        if not item.line_id or workbench.line_id != item.line_id:
            continue
        evidence = workbench.candidate_comparison.evidence_comparison
        if evidence is not None:
            item.taric_description = next((candidate.description for candidate in evidence.official_candidates
                                           if candidate.code == item.taric_code), None)
        if (workbench.decision.selected_taric_code == item.taric_code
                and workbench.decision.status == DeclarationClassificationDecisionStatus.APPROVED):
            continue
        workbench.decision = DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.NEEDS_INFO,
            selected_taric_code=item.taric_code, reviewer=override.reviewer_identity,
            notes=explanation,
        )
        workbench.candidate_comparison.selected_code = item.taric_code
        workbench.candidate_comparison.selected_reasoning = explanation
        workbench.candidate_comparison.selection_decision_source = "reviewer_manual_override"
        workbench.gir_reasoning = ""
        workbench.confidence_reasoning = explanation
        workbench.can_advance_to_taric_enrichment = False
        for candidate in workbench.candidates:
            candidate.selected = candidate.taric_code == item.taric_code


class DeclarationClassificationCandidateSource(StrEnum):
    """Source of a candidate TARIC code shown to reviewers."""

    MODEL_PRIMARY = "model_primary"
    MODEL_ALTERNATIVE = "model_alternative"
    DOCUMENT_SUPPLIED = "document_supplied"
    DOCUMENT_SUPPLIED_EXPANDED = "document_supplied_expanded"
    DETERMINISTIC_RULE = "deterministic_rule"


class DeclarationClassificationCandidateStatus(StrEnum):
    """Declarability status for one classification candidate."""

    DECLARABLE_TARIC = "declarable_taric"
    CN_ONLY = "cn_only"
    HS_ONLY = "hs_only"
    NATIONAL_OR_FOREIGN_SUBDIVISION = "national_or_foreign_subdivision"
    HISTORICAL_OR_UNKNOWN = "historical_or_unknown"
    DOCUMENT_SUPPLIED_UNVERIFIED = "document_supplied_unverified"


class DocumentCodeCandidateExpansion(BaseModel):
    """Expanded TARIC candidate from a document-supplied classification code.

    Args:
        source_code: Original HS/CN/TARIC code extracted from documents.
        taric_code: Expanded 10-digit TARIC candidate.
        description: Official or reviewer-facing candidate description.
        source_document: Source document file name or logical identifier.
        confidence: Expansion confidence from 0.0 to 1.0.
    """

    source_code: str
    taric_code: str
    description: str = "Document-supplied CN expanded to TARIC candidate"
    source_document: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)





class ClassificationEvidenceDossierFact(BaseModel):
    """Sanitized classification fact passed to the classifier.

    Args:
        fact_type: Reviewer-facing fact family.
        value: Sanitized fact value.
        source_document: Source document file name or logical identifier.
        field_path: Source field path.
        confidence: Extraction confidence from 0.0 to 1.0.
        shipment_match_status: Whether the source is linked, needs review, or unlinked.
        source_reliability_for_field: Field-level reliability label.
        evidence_strength: Whether the fact is decisive, corroborating, conflicting, or audit-only.
        usable_for: Workflows allowed to consume this fact.
    """

    fact_type: str
    value: str
    source_document: str = ""
    field_path: str = ""
    page_number: int | None = None
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    shipment_match_status: str = "linked"
    source_reliability_for_field: str = "medium"
    evidence_strength: str = "corroborating"
    usable_for: list[str] = Field(default_factory=lambda: ["classification"])


class ClassificationEvidenceDossierCandidate(BaseModel):
    """Document or expansion candidate the classifier must discuss.

    Args:
        code: HS/CN/TARIC code candidate.
        description: Optional official or source description.
        source: Candidate source family.
        source_document: Source document file name or logical identifier.
        reliability: Source reliability label.
        evidence_strength: Evidence strength label.
        usable_for: Workflows allowed to consume this candidate.
        note: Reviewer-facing limitation or routing note.
        page_number: One-based source page number when available.
        excerpt: Bounded source excerpt supporting the candidate.
        evidence_refs: Full source provenance retained for review and export.
    """

    code: str
    description: str = ""
    source: str
    status: DeclarationClassificationCandidateStatus | None = None
    source_document: str = ""
    reliability: str = "medium"
    evidence_strength: str = "corroborating"
    usable_for: list[str] = Field(default_factory=lambda: ["classification"])
    note: str = ""
    page_number: int | None = None
    excerpt: str = ""
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)

    @model_validator(mode="after")
    def derive_status(self) -> ClassificationEvidenceDossierCandidate:
        """Backfill status when reopening pre-status decision traces."""

        if self.status is None:
            self.status = _dossier_candidate_status(_digits(self.code), self.source)
        return self


class ClassificationEvidenceDossier(BaseModel):
    """Source-weighted classification dossier attached to a declaration line.

    Args:
        line_id: Normalized declaration line identifier.
        product_description: Sanitized declaration product description.
        facts: Source-weighted product facts relevant to classification.
        candidate_codes: Source-supplied or expanded codes the classifier must discuss.
        conflicts: Reviewable classification evidence conflicts.
        rendered_context: Deterministic prompt section passed via Item.additional_context.
    """

    line_id: str
    product_description: str
    facts: list[ClassificationEvidenceDossierFact] = Field(default_factory=list)
    candidate_codes: list[ClassificationEvidenceDossierCandidate] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    rendered_context: str = ""
    product_profile: ProductProfile = Field(default_factory=ProductProfile)

    @model_validator(mode="after")
    def build_product_profile(self) -> ClassificationEvidenceDossier:
        """Keep a compact typed view alongside the legacy dossier."""
        if not self.product_profile.facts and not self.product_profile.coverage:
            self.product_profile = _product_profile(self)
        return self



class DeclarationDocumentCodeExpansionProvider(Protocol):
    """Async expansion provider for document-supplied HS/CN/TARIC codes."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand a document-supplied code to candidate TARIC codes.

        Args:
            code: Document-supplied HS/CN/TARIC code.
            language: Optional UI language for official descriptions.
            reference_date: Legal effective date for the nomenclature lookup.

        Returns:
            Expanded candidate TARIC codes.
        """


class TaricDocumentCodeExpansionProvider:
    """TARIC-backed provider for expanding document HS/CN codes.

    Args:
        duty_service: Optional TARIC duty service instance.
        include_live_declarability_validation: When true, only return children
            confirmed by the live TARIC declarability service.
    """

    def __init__(
        self,
        duty_service: TaricDutyService | None = None,
        *,
        include_live_declarability_validation: bool = False,
    ) -> None:
        """Initialize the expansion provider."""

        self.duty_service = duty_service or TaricDutyService()
        self.include_live_declarability_validation = include_live_declarability_validation

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand 6-digit HS or 8-digit CN codes to valid 10-digit TARIC candidates."""

        digits = _digits(code)
        if len(digits) not in {6, 8}:
            return []
        if reference_date is None:
            children = await self.duty_service.get_valid_children(
                digits,
                max_results=20,
                language=language,
                include_ancestor_descriptions=True,
                validate_declarability=self.include_live_declarability_validation,
            )
        else:
            children = await self.duty_service.get_valid_children(
                digits,
                max_results=20,
                language=language,
                include_ancestor_descriptions=True,
                validate_declarability=self.include_live_declarability_validation,
                reference_date=reference_date,
            )
        expansions = [
            DocumentCodeCandidateExpansion(
                source_code=digits,
                taric_code=_digits(child_code),
                description=description or "Document-supplied CN expanded to TARIC candidate",
            )
            for child_code, description in children
            if _digits(child_code).startswith(digits)
        ]
        return expansions


class DeclarationClassificationHierarchy(BaseModel):
    """Hierarchical view of a candidate customs code.

    Args:
        chapter: Two-digit HS chapter.
        heading: Four-digit HS heading.
        subheading: Six-digit HS subheading.
        cn_code: Eight-digit Combined Nomenclature code.
        taric_code: Ten-digit TARIC code, when available.
    """

    chapter: str | None = None
    heading: str | None = None
    subheading: str | None = None
    cn_code: str | None = None
    taric_code: str | None = None


class DeclarationClassificationCandidate(BaseModel):
    """Candidate classification shown in the declaration workbench.

    Args:
        rank: Reviewer-facing rank, starting at one.
        taric_code: Candidate HS/CN/TARIC code.
        description: Candidate description.
        source: Source that produced the candidate.
        reasoning: Why the candidate was selected or rejected.
        hierarchy: Derived code hierarchy.
        status: Whether the candidate is directly declarable or requires expansion/review.
        selected: Whether this is the current selected candidate.
    """

    rank: int = Field(ge=1)
    taric_code: str
    description: str = ""
    source: DeclarationClassificationCandidateSource
    reasoning: str = ""
    hierarchy: DeclarationClassificationHierarchy = Field(default_factory=DeclarationClassificationHierarchy)
    status: DeclarationClassificationCandidateStatus | None = None
    selected: bool = False

    @model_validator(mode="after")
    def derive_status(self) -> DeclarationClassificationCandidate:
        """Backfill status for existing constructors and persisted payloads."""

        if self.status is None:
            self.status = _candidate_status(_digits(self.taric_code), self.source)
        return self


class DeclarationClassificationReviewAction(BaseModel):
    """Reviewer action required before classification approval.

    Args:
        action_id: Stable action identifier.
        label: Human-readable action label.
        reason: Reviewer-facing explanation.
        blocking: Whether this action blocks advancement.
    """

    action_id: str
    label: str
    reason: str
    blocking: bool = True


class DeclarationClassificationComparison(BaseModel):
    """Persisted explanation of selected and rejected classification candidates."""

    evidence_comparison: EvidenceComparison | None = None

    selected_code: str | None = None
    original_code: str | None = None
    proposed_code: str | None = None
    selection_decision_source: str | None = None
    validation_notes: list[str] = Field(default_factory=list)
    validation_evidence: list[CandidateValidationResult] = Field(default_factory=list)
    selected_reasoning: str = ""
    accepted_facts: list[str] = Field(default_factory=list)
    rejected_facts: list[str] = Field(default_factory=list)
    alternatives_considered: list[str] = Field(default_factory=list)
    source_codes_considered: list[str] = Field(default_factory=list)
    review_requirements: list[str] = Field(default_factory=list)


class DeclarationClassificationDecision(BaseModel):
    """Reviewer decision record for a declaration line classification.

    Args:
        status: Decision status.
        selected_taric_code: Reviewer-selected TARIC code.
        reviewer: Reviewer identity or role label.
        notes: Reviewer notes.
        decided_at: Decision timestamp.
    """

    status: DeclarationClassificationDecisionStatus = DeclarationClassificationDecisionStatus.PENDING
    selected_taric_code: str | None = None
    reviewer: str | None = None
    notes: str = ""
    decided_at: datetime | None = None


class DeclarationClassificationWorkbench(BaseModel):
    """Reviewer workbench state for one declaration line classification.

    Args:
        line_id: Normalized declaration line identifier.
        source_line_id: Source goods-line identifier.
        description: Declaration line description.
        origin_country: Origin context used for classification.
        source_hs_code: HS/CN/TARIC code supplied in source documents.
        candidates: Ranked candidate TARIC codes.
        confidence: Classifier confidence.
        confidence_reasoning: Why the confidence level was assigned.
        missing_classification_attributes: Specific product facts missing or ambiguous for confidence.
        gir_reasoning: GIR/legal reasoning returned by the classifier.
        legal_notes: Legal notes used by the classifier.
        bti_references: BTI references surfaced for review.
        ecj_references: ECJ cases surfaced for review.
        classification_evidence_dossier: Source-weighted evidence dossier
            passed to the classifier.
        classification_group_id: Stable pre-classification product group ID.
        classification_group_member_line_ids: Lines sharing the group result.
        classification_representative_line_id: Line used as the classifier item.
        classification_group_review_reasons: Reasons the product grouping needs review.
        classification_failure_code: Stable safe code for a failed group-local call.
        classification_decision_id: Audit decision identifier of the classifier result.
        classification_prompt_sha: SHA-256[:12] of the classifier system prompt.
        classification_context_sha: SHA-256[:12] of the full system + user prompt
            (legal context, dossier, item facts) sent to the model.
        source_snapshot_id: Reviewed packet snapshot used for this workbench.
        source_snapshot_sha256: Immutable hash of the reviewed packet snapshot.
        chapter_attribute_prompts: Chapter attributes reviewers should verify.
        clarification_required: Whether the classifier asked for clarification.
        clarification_question: Clarification question from the classifier.
        review_actions: Blocking/non-blocking reviewer actions.
        decision: Reviewer decision record.
        can_advance_to_taric_enrichment: Whether step 5 may run for the line.
    """

    line_id: str
    source_line_id: str
    description: str
    origin_country: str | None = None
    source_hs_code: str | None = None
    candidates: list[DeclarationClassificationCandidate] = Field(default_factory=list)
    confidence: ConfidenceLevel = ConfidenceLevel.LOW
    confidence_reasoning: str | None = None
    missing_classification_attributes: list[str] = Field(default_factory=list)
    gir_reasoning: str = ""
    legal_notes: list[str] = Field(default_factory=list)
    bti_references: list[str] = Field(default_factory=list)
    ecj_references: list[str] = Field(default_factory=list)
    classification_evidence_dossier: ClassificationEvidenceDossier | None = None
    classification_group_id: str | None = None
    classification_group_member_line_ids: list[str] = Field(default_factory=list)
    classification_representative_line_id: str | None = None
    classification_group_review_reasons: list[str] = Field(default_factory=list)
    classification_failure_code: str | None = None
    classification_decision_id: str | None = None
    classification_prompt_sha: str | None = None
    classification_context_sha: str | None = None
    source_snapshot_id: str | None = None
    source_snapshot_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    regulatory_context: TaricRegulatoryContext = Field(default_factory=TaricRegulatoryContext)
    candidate_comparison: DeclarationClassificationComparison = Field(
        default_factory=DeclarationClassificationComparison
    )
    chapter_attribute_prompts: list[str] = Field(default_factory=list)
    clarification_required: bool = False
    clarification_question: str | None = None
    review_actions: list[DeclarationClassificationReviewAction] = Field(default_factory=list)
    decision: DeclarationClassificationDecision = Field(default_factory=DeclarationClassificationDecision)
    can_advance_to_taric_enrichment: bool = False


class DeclarationClassificationProvider(Protocol):
    """Async provider contract for declaration line classification."""

    async def classify(self, item: Item) -> ClassificationResult:
        """Classify an item.

        Args:
            item: Product item built from a normalized declaration line.

        Returns:
            Classification result with candidates and legal context.
        """


def _identity_review_workbench(line: NormalizedDeclarationLine) -> DeclarationClassificationWorkbench:
    reason = "Confirm the merchandise description from source evidence; packaging alone does not identify its contents."
    return DeclarationClassificationWorkbench(
        line_id=line.line_id, source_line_id=line.source_line_id,
        description=line.description, clarification_required=True,
        clarification_question=reason,
        missing_classification_attributes=["goods.description"],
        review_actions=[DeclarationClassificationReviewAction(
            action_id="goods.identity_requires_review", label="Review product identity", reason=reason,
        )],
        can_advance_to_taric_enrichment=False,
    )


async def classify_declaration_line(
    line: NormalizedDeclarationLine,
    *,
    classifier: DeclarationClassificationProvider | None = None,
    document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
    language: str = "en",
) -> DeclarationClassificationWorkbench:
    """Classify one normalized declaration line for reviewer approval.

    Args:
        line: Normalized declaration line.
        classifier: Optional async classifier provider. Defaults to TARICClassifier.
        document_code_expansion_provider: Optional provider for expanding document CN codes.
        regulatory_context: Date-bound legal context for nomenclature expansion.
        language: Output language for classification.

    Returns:
        Declaration classification workbench state.
    """

    if goods_identity_requires_review(line.description):
        return _identity_review_workbench(line)
    provider = classifier or TARICClassifier(llm_provider=get_llm_provider(config=get_config().batch_classification))
    line_regulatory_context = _line_regulatory_context(line, regulatory_context)
    source_codes = _source_codes_for_line(line)
    logger.info(
        "classification.normalized_line_id line_id=%s document_hs_cn_codes=%s",
        line.line_id,
        _join_codes(source_codes),
    )
    expansions = await _expand_document_codes_for_workbench(
        line,
        document_code_expansion_provider,
        language=language,
        reference_date=line_regulatory_context.effective_date,
    )
    dossier = build_classification_evidence_dossier(
        line,
        document_code_expansions=expansions,
    )
    item = _item_from_line(line, language=language, dossier=dossier)
    item.regulatory_effective_date = line_regulatory_context.effective_date
    result = await provider.classify(item)
    return build_declaration_classification_workbench(
        line,
        result,
        document_code_expansions=expansions,
        classification_evidence_dossier=dossier,
        regulatory_context=line_regulatory_context,
    )


async def classify_declaration_lines(
    lines: list[NormalizedDeclarationLine],
    *,
    classifier: DeclarationClassificationProvider | None = None,
    document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
    language: str = "en",
) -> list[DeclarationClassificationWorkbench]:
    """Classify declaration lines concurrently for reviewer workbench use.

    Args:
        lines: Normalized declaration lines.
        classifier: Optional async classifier provider. Defaults to TARICClassifier.
        document_code_expansion_provider: Optional provider for expanding document CN codes.
        regulatory_context: Shared date-bound legal context for the lines.
        language: Output language for classification.

    Returns:
        Workbench states in the same order as the supplied lines.
    """

    provider = classifier or TARICClassifier(llm_provider=get_llm_provider(config=get_config().batch_classification))
    return await asyncio.gather(
        *(
            classify_declaration_line(
                line,
                classifier=provider,
                document_code_expansion_provider=document_code_expansion_provider,
                regulatory_context=regulatory_context,
                language=language,
            )
            for line in lines
        )
    )


async def classify_declaration_line_groups(
    groups: list[DeclarationClassificationCandidateGroup],
    *,
    classifier: DeclarationClassificationProvider | None = None,
    document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
    language: str = "en",
    packet_lines: Sequence[NormalizedDeclarationLine] | None = None,
    document_bundle: DocumentBundle | None = None,
    snapshot_id: str | None = None,
    snapshot_sha256: str | None = None,
) -> list[DeclarationClassificationWorkbench]:
    """Classify each product-candidate group once and distribute its result.

    Args:
        groups: Deterministic product groups created before classification.
        classifier: Optional async classifier provider. Defaults to TARICClassifier.
        document_code_expansion_provider: Optional document-code expansion provider.
        regulatory_context: Shared date-bound legal context for product groups.
        language: Output language for classification.
        packet_lines: All normalized lines of the packet; when supplied, a
            capped "other goods lines" block is added to each group's dossier
            context so the classifier sees the consignment around the line.
        snapshot_id: Current reviewed packet snapshot identifier included in
            classifier context and cache identity when available.
        snapshot_sha256: Current snapshot digest included in classifier context
            and cache identity when available.

    Returns:
        Per-line workbenches in deterministic group/member order. Every member
        of a group receives the same candidates, rationale, and evidence dossier.
    """

    provider = classifier or TARICClassifier(llm_provider=get_llm_provider(config=get_config().batch_classification))
    grouped_workbenches = await asyncio.gather(
        *(
            _classify_declaration_line_group(
                group,
                classifier=provider,
                document_code_expansion_provider=document_code_expansion_provider,
                regulatory_context=regulatory_context,
                language=language,
                packet_lines=packet_lines,
                document_bundle=document_bundle,
                snapshot_id=snapshot_id,
                snapshot_sha256=snapshot_sha256,
            )
            for group in groups
        )
    )
    return [workbench for group_workbenches in grouped_workbenches for workbench in group_workbenches]


async def _classify_declaration_line_group(
    group: DeclarationClassificationCandidateGroup,
    *,
    classifier: DeclarationClassificationProvider,
    document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None,
    regulatory_context: TaricRegulatoryContext | None,
    language: str,
    packet_lines: Sequence[NormalizedDeclarationLine] | None = None,
    document_bundle: DocumentBundle | None = None,
    snapshot_id: str | None = None,
    snapshot_sha256: str | None = None,
) -> list[DeclarationClassificationWorkbench]:
    representative = next(
        line for line in group.lines if line.line_id == group.representative_line_id
    )
    if any(goods_identity_requires_review(line.description) for line in group.lines):
        return [_identity_review_workbench(line) for line in group.lines]
    source_codes = list(
        dict.fromkeys(
            digits
            for line in group.lines
            for code in _source_codes_for_line(line)
            if (digits := _digits(code))
        )
    )
    for line in group.lines:
        logger.info(
            "classification.normalized_line_id line_id=%s document_hs_cn_codes=%s",
            line.line_id,
            _join_codes(_source_codes_for_line(line)),
        )
    logger.info(
        "classification.product_group_id group_id=%s member_count=%s document_hs_cn_codes=%s",
        group.group_id,
        len(group.lines),
        _join_codes(source_codes),
    )
    group_regulatory_context = _line_regulatory_context(representative, regulatory_context)
    expansions = await _expand_document_codes(
        source_codes,
        document_code_expansion_provider,
        language=language,
        reference_date=group_regulatory_context.effective_date,
        scope_id=group.group_id,
    )
    dossier = build_group_classification_evidence_dossier(
        group,
        document_code_expansions=expansions,
        packet_lines=packet_lines,
    )
    if document_bundle is not None:
        from customs_assistant.batch.document_intelligence.technical_recovery import add_document_coverage
        add_linked_packet_evidence(dossier, document_bundle,
            source_document=_first_reference_source(representative),
            source_document_id=next((ref.source_document_id for ref in representative.document_references if ref.source_document == _first_reference_source(representative) and ref.source_document_id), None),
            single_product=len(packet_lines or group.lines) == 1)
        add_document_coverage(dossier.product_profile, document_bundle)
    item = _item_from_line(representative, language=language, dossier=dossier)
    item.regulatory_effective_date = group_regulatory_context.effective_date
    identity_context = [f"Classification group ID: {group.group_id}"]
    if snapshot_id and snapshot_sha256:
        identity_context.extend(
            [f"Reviewed packet snapshot ID: {snapshot_id}", f"Reviewed packet snapshot SHA-256: {snapshot_sha256}"]
        )
    item.additional_context = "\n".join(part for part in [item.additional_context, *identity_context] if part)
    result = await classifier.classify(item)
    base_workbench = build_declaration_classification_workbench(
        representative,
        result,
        document_code_expansions=expansions,
        classification_evidence_dossier=dossier,
        regulatory_context=group_regulatory_context,
    )
    return [
        base_workbench.model_copy(
            update={
                "line_id": line.line_id,
                "source_line_id": line.source_line_id,
                "description": line.description,
                "origin_country": line.origin_country,
                "source_hs_code": classification_eligible_line_hs_code(line),
                "classification_group_id": group.group_id,
                "classification_group_member_line_ids": list(group.line_ids),
                "classification_representative_line_id": group.representative_line_id,
                "classification_group_review_reasons": list(group.review_reasons),
            },
            deep=True,
        )
        for line in group.lines
    ]


def build_declaration_classification_workbench(
    line: NormalizedDeclarationLine,
    result: ClassificationResult,
    *,
    decision: DeclarationClassificationDecision | None = None,
    document_code_expansions: list[DocumentCodeCandidateExpansion] | None = None,
    classification_evidence_dossier: ClassificationEvidenceDossier | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
) -> DeclarationClassificationWorkbench:
    """Build reviewer workbench state from a classification result.

    Args:
        line: Normalized declaration line.
        result: Classification result.
        decision: Existing reviewer decision, if any.
        document_code_expansions: Optional expanded candidates from source-document codes.
        classification_evidence_dossier: Optional source-weighted prompt dossier.
        regulatory_context: Date-bound legal context used for expansion.

    Returns:
        Workbench state with candidates, legal context, and review gates.
    """

    candidates = _candidates_for_result(
        line,
        result,
        document_code_expansions=document_code_expansions or [],
    )
    if result.evidence_comparison is not None:
        verified = {candidate.code for candidate in result.evidence_comparison.official_candidates
                    if candidate.declarable is True}
        for candidate in candidates:
            candidate.status = (DeclarationClassificationCandidateStatus.DECLARABLE_TARIC
                if candidate.taric_code in verified else
                DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED)
            candidate.selected = candidate.taric_code == result.taric_code and candidate.taric_code in verified
    decision_record = decision or DeclarationClassificationDecision()
    selected_code = decision_record.selected_taric_code or (
        result.taric_code or None if result.evidence_comparison is not None else _selected_candidate(candidates))
    comparison = _candidate_comparison(
        result,
        candidates,
        classification_evidence_dossier,
        selected_code=selected_code,
    )
    review_actions = _review_actions(line, result, candidates, decision_record)
    context = _line_regulatory_context(line, regulatory_context)
    if _regulatory_origin_conflict(line, regulatory_context):
        review_actions.append(
            DeclarationClassificationReviewAction(
                action_id="regulatory_origin_country_conflict",
                label="Resolve origin-country conflict",
                reason=(
                    "The reviewed declaration-line origin conflicts with the "
                    "declaration regulatory-context origin. Confirm the applicable "
                    "origin before TARIC evaluation."
                ),
            )
        )
    if _historical_nomenclature_not_checked(
        line,
        reference_date=context.effective_date,
        document_code_expansions=document_code_expansions or [],
    ):
        assert context.effective_date is not None
        review_actions.append(
            DeclarationClassificationReviewAction(
                action_id="historical_nomenclature_not_checked",
                label="Check historical nomenclature",
                reason=(
                    "The document-supplied HS/CN code was not expanded against "
                    f"the nomenclature effective on {context.effective_date.isoformat()}. "
                    "A current or generic code cannot replace the historical declarable child."
                ),
            )
        )
    if _candidate_comparison_incomplete(comparison):
        review_actions.append(
            DeclarationClassificationReviewAction(
                action_id="candidate_comparison_required",
                label="Complete candidate comparison",
                reason=(
                    "Classification approval requires selected-code reasoning and "
                    "rejection reasons for every alternative candidate."
                ),
            )
        )
    comparison = comparison.model_copy(
        update={
            "review_requirements": [action.reason for action in review_actions],
            "original_code": result.candidate_validation_summary.get("original_code"),
            "proposed_code": result.candidate_validation_summary.get("proposed_code"),
            "selection_decision_source": result.selection_decision_source,
            "validation_notes": list(result.candidate_validation_summary.get("rule_notes", [])),
            "validation_evidence": [CandidateValidationResult.model_validate(value) for value in result.candidate_validation_summary.get("candidates", [])],
        },
        deep=True,
    )
    return DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        origin_country=line.origin_country,
        source_hs_code=classification_eligible_line_hs_code(line),
        candidates=candidates,
        confidence=result.confidence,
        confidence_reasoning=result.confidence_reasoning,
        missing_classification_attributes=list(result.missing_classification_attributes),
        gir_reasoning=result.reasoning,
        legal_notes=list(result.legal_notes_used),
        bti_references=_bti_references(result),
        ecj_references=_ecj_references(result),
        classification_evidence_dossier=classification_evidence_dossier,
        classification_decision_id=result.decision_id or None,
        classification_prompt_sha=result.prompt_sha or None,
        classification_context_sha=result.context_sha or None,
        regulatory_context=context,
        candidate_comparison=comparison,
        chapter_attribute_prompts=_chapter_attribute_prompts(selected_code),
        clarification_required=result.needs_clarification,
        clarification_question=result.clarification_question,
        review_actions=review_actions,
        decision=decision_record,
        can_advance_to_taric_enrichment=_can_advance(selected_code, review_actions, decision_record),
    )


def _candidate_comparison(
    result: ClassificationResult,
    candidates: list[DeclarationClassificationCandidate],
    dossier: ClassificationEvidenceDossier | None,
    *,
    selected_code: str | None,
) -> DeclarationClassificationComparison:
    """Build a deterministic comparison suitable for audit persistence."""

    accepted_facts = [fact.value for fact in dossier.facts] if dossier is not None else []
    source_codes = [candidate.code for candidate in dossier.candidate_codes] if dossier is not None else []
    selected_digits = _digits(selected_code or "")
    alternatives = [
        f"{candidate.taric_code}: {candidate.reasoning}".rstrip(": ")
        for candidate in candidates
        if _digits(candidate.taric_code) != selected_digits
    ]
    # Candidate rejection explanations are judgments, not rejected source facts.
    rejected_facts: list[str] = []
    selected_candidate = next(
        (candidate for candidate in candidates if _digits(candidate.taric_code) == selected_digits),
        None,
    )
    selected_reasoning = (
        selected_candidate.reasoning.strip() if selected_candidate is not None else result.reasoning.strip()
    )
    return DeclarationClassificationComparison(
        evidence_comparison=result.evidence_comparison,
        selected_code=selected_digits or None,
        selected_reasoning=selected_reasoning,
        accepted_facts=list(dict.fromkeys(accepted_facts)),
        rejected_facts=list(dict.fromkeys(rejected_facts)),
        alternatives_considered=list(dict.fromkeys(alternatives)),
        source_codes_considered=list(dict.fromkeys(source_codes)),
    )


def _candidate_comparison_incomplete(comparison: DeclarationClassificationComparison) -> bool:
    """Return whether comparison omissions must block approval."""

    if not comparison.selected_code or not comparison.selected_reasoning:
        return True
    return any(
        ":" not in alternative or not alternative.split(":", 1)[1].strip()
        for alternative in comparison.alternatives_considered
    )


def _reselect_candidate_comparison(
    comparison: DeclarationClassificationComparison,
    candidates: list[DeclarationClassificationCandidate],
    selected_code: str,
) -> DeclarationClassificationComparison:
    """Rebuild comparison selection fields for a reviewer-selected candidate."""

    selected_digits = _digits(selected_code)
    selected = next(
        candidate for candidate in candidates if _digits(candidate.taric_code) == selected_digits
    )
    candidate_prefixes = tuple(f"{_digits(candidate.taric_code)}:" for candidate in candidates)
    accepted_facts = [
        fact for fact in comparison.accepted_facts if not fact.startswith(candidate_prefixes)
    ]
    alternatives = [
        f"{candidate.taric_code}: {candidate.reasoning}".rstrip(": ")
        for candidate in candidates
        if _digits(candidate.taric_code) != selected_digits
    ]
    return comparison.model_copy(
        update={
            "selected_code": selected_digits,
            "selected_reasoning": selected.reasoning.strip(),
            "accepted_facts": list(dict.fromkeys(accepted_facts)),
            "alternatives_considered": list(dict.fromkeys(alternatives)),
            "rejected_facts": [
                fact for fact in comparison.rejected_facts if not fact.startswith(candidate_prefixes)
            ],
        },
        deep=True,
    )


def approve_declaration_classification(
    workbench: DeclarationClassificationWorkbench,
    *,
    selected_taric_code: str,
    reviewer: str,
    notes: str = "",
) -> DeclarationClassificationWorkbench:
    """Return workbench state with an approved reviewer decision.

    Args:
        workbench: Existing classification workbench.
        selected_taric_code: Reviewer-selected 10-digit TARIC code.
        reviewer: Reviewer identity or role label.
        notes: Optional reviewer notes.

    Returns:
        Updated workbench with approval state.

    Raises:
        ValueError: If the selected code is not a 10-digit candidate.
    """

    selected_digits = _digits(selected_taric_code)
    candidate_codes = {_digits(candidate.taric_code) for candidate in workbench.candidates}
    if len(selected_digits) != 10 or selected_digits not in candidate_codes:
        raise ValueError("reviewer must approve one 10-digit workbench candidate")

    decision = DeclarationClassificationDecision(
        status=DeclarationClassificationDecisionStatus.APPROVED,
        selected_taric_code=selected_digits,
        reviewer=reviewer,
        notes=notes,
        decided_at=datetime.now(UTC),
    )
    actions = [
        action
        for action in workbench.review_actions
        if action.action_id
        not in {"reviewer_decision_required", "prior_customs_code_confirmation"}
    ]
    comparison = _reselect_candidate_comparison(
        workbench.candidate_comparison,
        workbench.candidates,
        selected_digits,
    )
    if _candidate_comparison_incomplete(comparison) and not any(
        action.action_id == "candidate_comparison_required" for action in actions
    ):
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="candidate_comparison_required",
                label="Complete candidate comparison",
                reason=(
                    "Classification approval requires selected-code reasoning and "
                    "rejection reasons for every alternative candidate."
                ),
            )
        )
    comparison = comparison.model_copy(
        update={"review_requirements": [action.reason for action in actions]},
        deep=True,
    )
    return workbench.model_copy(
        update={
            "decision": decision,
            "review_actions": actions,
            "candidate_comparison": comparison,
            "can_advance_to_taric_enrichment": _can_advance(selected_digits, actions, decision),
        },
        deep=True,
    )


def build_classification_evidence_dossier(
    line: NormalizedDeclarationLine,
    *,
    document_code_expansions: list[DocumentCodeCandidateExpansion] | None = None,
) -> ClassificationEvidenceDossier:
    """Build source-weighted classification context for one declaration line."""

    facts: list[ClassificationEvidenceDossierFact] = []
    fact_seen: set[tuple[str, str, str, str]] = set()
    candidates: list[ClassificationEvidenceDossierCandidate] = []
    candidate_seen: set[tuple[str, str, str]] = set()

    _append_dossier_fact(
        facts,
        fact_seen,
        fact_type="product_description",
        value=line.description,
        source_document=_first_reference_source(line),
        field_path="goods.description",
        confidence=line.confidence,
    )
    if line.sku:
        _append_dossier_fact(facts, fact_seen, fact_type="sku", value=line.sku)
    if line.supplier:
        _append_dossier_fact(
            facts,
            fact_seen,
            fact_type="supplier",
            value=line.supplier,
            field_path="parties.seller",
        )
    if line.quantity is not None or line.unit:
        _append_dossier_fact(
            facts,
            fact_seen,
            fact_type="quantity",
            value=f"{line.quantity:g} {line.unit or ''}".strip() if line.quantity is not None else line.unit or "",
        )
    if line.net_mass:
        _append_dossier_fact(facts, fact_seen, fact_type="net_weight", value=line.net_mass)
    if line.gross_mass:
        _append_dossier_fact(facts, fact_seen, fact_type="gross_weight", value=line.gross_mass)
    if line.package_count or line.package_type:
        _append_dossier_fact(
            facts,
            fact_seen,
            fact_type="packaging",
            value=f"{line.package_count or ''} {line.package_type or ''}".strip(),
        )
    source_hs_code = classification_eligible_line_hs_code(line)
    if source_hs_code:
        _append_dossier_candidate(
            candidates,
            candidate_seen,
            code=source_hs_code,
            source="line_source_code",
            note="Source code from normalized declaration line; discuss but verify against legal nomenclature.",
        )

    evidence = line.classification_evidence
    conflicts: list[str] = []
    if evidence is not None:
        _append_profile_facts(evidence, facts, fact_seen)
        for document_code in evidence.document_hs_codes:
            code = _digits(str(document_code.normalized_code or document_code.code))
            if not code:
                continue
            usable_for = [str(use) for use in getattr(document_code, "usable_for", []) or []]
            note = "Document-supplied code; discuss against legal nomenclature."
            if "classification" not in set(usable_for):
                note = "Review-only/audit-only code; discuss, but it cannot be sole authority."
            _append_dossier_candidate(
                candidates,
                candidate_seen,
                code=code,
                description="Document-supplied HS/CN/TARIC code",
                source="document_supplied",
                source_document=str(getattr(document_code, "source_document", "") or ""),
                reliability=str(getattr(document_code, "source_reliability_for_field", "medium") or "medium"),
                evidence_strength=str(
                    getattr(document_code, "evidence_strength", "corroborating") or "corroborating"
                ),
                usable_for=usable_for or ["classification"],
                note=note,
            )
            for prefix in getattr(document_code, "candidate_prefixes", []) or []:
                prefix_digits = _digits(str(prefix))
                if prefix_digits and prefix_digits != code:
                    _append_dossier_candidate(
                        candidates,
                        candidate_seen,
                        code=prefix_digits,
                        description="Candidate prefix from document-supplied code",
                        source="document_supplied_prefix",
                        source_document=str(getattr(document_code, "source_document", "") or ""),
                        reliability=str(getattr(document_code, "source_reliability_for_field", "medium") or "medium"),
                        evidence_strength=str(
                            getattr(document_code, "evidence_strength", "corroborating") or "corroborating"
                        ),
                        usable_for=usable_for or ["classification"],
                        note=note,
                    )
        for prior_code in evidence.prior_customs_codes:
            code = _digits(str(prior_code.normalized_code or prior_code.code))
            if not code:
                continue
            _append_dossier_candidate(
                candidates,
                candidate_seen,
                code=code,
                description="Prior customs-output HS/CN/TARIC code",
                source="prior_customs_output",
                source_document=prior_code.source_document,
                reliability="review_only",
                evidence_strength="audit_only",
                usable_for=["review_only"],
                note=(
                    "Historical customs code retained as an advisory candidate only; "
                    "a reviewer must confirm or reject it against current legal nomenclature."
                ),
                page_number=prior_code.page_number,
                excerpt=prior_code.excerpt,
                evidence_refs=list(prior_code.evidence_refs),
            )
        conflicts = [conflict.explanation for conflict in evidence.contradictions if conflict.explanation]

    for expansion in document_code_expansions or []:
        _append_dossier_candidate(
            candidates,
            candidate_seen,
            code=expansion.taric_code,
            description=expansion.description,
            source="document_supplied_expanded",
            source_document=expansion.source_document,
            reliability="medium",
            evidence_strength="corroborating",
            usable_for=["classification"],
            note=f"Expanded from document-supplied code {_digits(expansion.source_code)}; verify child selection.",
        )

    dossier = ClassificationEvidenceDossier(
        line_id=line.line_id,
        product_description=line.description,
        facts=facts,
        candidate_codes=candidates,
        conflicts=conflicts,
    )
    return dossier.model_copy(update={"rendered_context": render_classification_evidence_dossier(dossier)})


def build_group_classification_evidence_dossier(
    group: DeclarationClassificationCandidateGroup,
    *,
    document_code_expansions: list[DocumentCodeCandidateExpansion] | None = None,
    packet_lines: Sequence[NormalizedDeclarationLine] | None = None,
) -> ClassificationEvidenceDossier:
    """Merge every member line's evidence into one group classifier dossier.

    Args:
        group: Product-candidate group being classified.
        document_code_expansions: Expanded candidates from document codes.
        packet_lines: All packet lines; when supplied, a capped sibling-lines
            block (excluding group members) is appended to the rendered context.

    Returns:
        Group dossier with deterministic rendered prompt context.
    """

    facts: list[ClassificationEvidenceDossierFact] = []
    fact_seen: set[tuple[str, str, str, str]] = set()
    candidates: list[ClassificationEvidenceDossierCandidate] = []
    candidate_seen: set[tuple[str, str, str]] = set()
    conflicts: list[str] = []
    descriptions: list[str] = []
    for line in group.lines:
        line_dossier = build_classification_evidence_dossier(line)
        if line.description not in descriptions:
            descriptions.append(line.description)
        for fact in line_dossier.facts:
            _append_dossier_fact(
                facts,
                fact_seen,
                fact_type=fact.fact_type,
                value=fact.value,
                source_document=fact.source_document,
                field_path=fact.field_path,
                confidence=fact.confidence,
                shipment_match_status=fact.shipment_match_status,
                source_reliability_for_field=fact.source_reliability_for_field,
                evidence_strength=fact.evidence_strength,
                usable_for=list(fact.usable_for),
            )
        for candidate in line_dossier.candidate_codes:
            _append_dossier_candidate(
                candidates,
                candidate_seen,
                code=candidate.code,
                description=candidate.description,
                source=candidate.source,
                source_document=candidate.source_document,
                reliability=candidate.reliability,
                evidence_strength=candidate.evidence_strength,
                usable_for=list(candidate.usable_for),
                note=candidate.note,
                page_number=candidate.page_number,
                excerpt=candidate.excerpt,
                evidence_refs=list(candidate.evidence_refs),
            )
        conflicts.extend(line_dossier.conflicts)

    for expansion in document_code_expansions or []:
        _append_dossier_candidate(
            candidates,
            candidate_seen,
            code=expansion.taric_code,
            description=expansion.description,
            source="document_supplied_expanded",
            source_document=expansion.source_document,
            reliability="medium",
            evidence_strength="corroborating",
            usable_for=["classification"],
            note=(
                f"Expanded from document-supplied code {_digits(expansion.source_code)}; "
                "verify child selection."
            ),
        )

    dossier = ClassificationEvidenceDossier(
        line_id=group.group_id,
        product_description=" | ".join(descriptions),
        facts=facts,
        candidate_codes=candidates,
        conflicts=list(dict.fromkeys(conflicts)),
    )
    rendered_context = render_classification_evidence_dossier(dossier)
    if packet_lines:
        sibling_block = render_sibling_lines_context(
            packet_lines,
            exclude_line_ids=group.line_ids,
        )
        if sibling_block:
            rendered_context = f"{rendered_context}\n{sibling_block}"
    return dossier.model_copy(
        update={"rendered_context": rendered_context},
        deep=True,
    )


def render_classification_evidence_dossier(dossier: ClassificationEvidenceDossier) -> str:
    """Render a deterministic classifier prompt section from a dossier."""

    lines = [
        "## Supporting Document Evidence Dossier",
        f"Declaration line ID: {dossier.line_id}",
        f"Product description: {dossier.product_description}",
    ]
    source_code = next(
        (candidate.code for candidate in dossier.candidate_codes if candidate.source == "line_source_code"),
        "",
    )
    if source_code:
        lines.append(f"Source code: {source_code}")

    fact_values = _fact_values_by_type([f for f in dossier.facts if "classification" in f.usable_for and f.shipment_match_status == "linked"])
    if fact_values.get("sku"):
        lines.append("SKU / article number: " + ", ".join(dict.fromkeys(fact_values["sku"][:6])))
    if fact_values.get("quantity"):
        lines.append("Quantity: " + "; ".join(dict.fromkeys(fact_values["quantity"][:6])))
    if fact_values.get("summary"):
        lines.append("Classification evidence: " + "; ".join(fact_values["summary"]))
    technical = []
    for key in (
        "trade_name",
        "material_family",
        "polymer_type",
        "grade_or_application",
        "composition",
        "manufacturer",
        "technical_standard",
        "melt_flow_rate",
        "density",
        "specific_gravity",
        "technical_analysis",
    ):
        technical.extend(fact_values.get(key, []))
    if technical:
        lines.append("Technical attributes: " + "; ".join(dict.fromkeys(technical)))
    physical = []
    for key in (
        "physical_form",
        "packaging",
        "packaging_summary",
        "package_count",
        "package_type",
        "net_weight",
        "gross_weight",
    ):
        physical.extend(fact_values.get(key, []))
    if physical:
        lines.append("Physical/packing evidence: " + "; ".join(dict.fromkeys(physical)))
    if fact_values.get("primary_form"):
        lines.append("Primary-form indicators: " + ", ".join(dict.fromkeys(fact_values["primary_form"][:6])))
    if fact_values.get("intended_use"):
        lines.append("Intended-use/application indicators: " + ", ".join(dict.fromkeys(fact_values["intended_use"][:6])))
    if fact_values.get("finished_article"):
        lines.append("Finished-article indicators: " + ", ".join(dict.fromkeys(fact_values["finished_article"][:6])))
    elif fact_values.get("primary_form"):
        lines.append("Finished-article indicators: none evidenced")
    document_codes = [
        _render_dossier_candidate(candidate)
        for candidate in dossier.candidate_codes
        if candidate.source != "line_source_code"
    ]
    if document_codes:
        lines.append("Document HS/CN evidence: " + "; ".join(document_codes))
    if dossier.candidate_codes:
        lines.append(
            "Candidate codes to compare: "
            + "; ".join(_render_dossier_candidate(candidate) for candidate in dossier.candidate_codes)
        )
        lines.append(
            "Candidate comparison instruction: explicitly accept or reject each candidate code above; "
            "review-only/audit-only codes must be discussed but cannot be the sole authority."
        )
    if dossier.conflicts:
        lines.append("Classification evidence conflicts: " + " | ".join(dict.fromkeys(dossier.conflicts)))
    return "\n".join(lines)


def _item_from_line(
    line: NormalizedDeclarationLine,
    *,
    language: str,
    dossier: ClassificationEvidenceDossier | None = None,
) -> Item:
    """Build the classifier ``Item`` for a declaration line.

    ``material`` and ``intended_use`` are populated from the line's
    classification evidence so the chapter pre-pass and BTI term extraction
    (which read those fields) see the same facts as the rendered dossier.

    Args:
        line: Representative normalized declaration line.
        language: Output language.
        dossier: Pre-built (group) dossier; built per line when omitted. Its
            ``rendered_context`` (including any sibling-lines block) becomes
            ``Item.additional_context``.

    Returns:
        Item ready for ``TARICClassifier.classify``.
    """

    evidence_dossier = dossier or build_classification_evidence_dossier(line)
    rendered = evidence_dossier.rendered_context or render_classification_evidence_dossier(evidence_dossier)
    profile = _product_profile(evidence_dossier)
    represented = {c.source_document for c in profile.coverage}
    profile.coverage.extend(c for c in evidence_dossier.product_profile.coverage if c.source_document not in represented)
    evidence_dossier.product_profile = profile
    material, intended_use = _material_and_use_from_evidence(line.classification_evidence)
    if line.classification_evidence is not None and line.classification_evidence.shipment_match_status != "linked":
        material, intended_use = None, None
    candidate_codes = list(
        dict.fromkeys(
            digits
            for candidate in evidence_dossier.candidate_codes
            if "classification" in set(candidate.usable_for)
            and len(digits := _digits(candidate.code)) >= 4
        )
    )
    return Item(
        description=line.description,
        material=material,
        intended_use=intended_use,
        # Origin is evaluated per declaration line by the origin domain. A
        # classification group may contain lines with different origins.
        country_of_origin=None,
        taric_code=classification_eligible_line_hs_code(line),
        language=language,
        additional_context=rendered,
        product_profile=profile,
        candidate_codes=candidate_codes,
    )


def _material_and_use_from_evidence(
    evidence: ClassificationEvidenceProfile | None,
) -> tuple[str | None, str | None]:
    """Derive ``Item.material`` / ``Item.intended_use`` from the evidence profile."""

    if evidence is None:
        return None, None
    material: str | None = None
    if evidence.composition:
        material = evidence.composition
    elif evidence.material_family:
        material = evidence.material_family
        if evidence.polymer_type and evidence.polymer_type.lower() not in material.lower():
            material = f"{material} ({evidence.polymer_type})"
    elif evidence.polymer_type:
        material = evidence.polymer_type
    intended_use: str | None = None
    if evidence.grade_or_application:
        intended_use = evidence.grade_or_application
    else:
        for indicator in evidence.intended_use_indicators:
            if indicator.value and "classification" in set(indicator.usable_for):
                intended_use = indicator.value
                break
    return material, intended_use


def render_sibling_lines_context(
    packet_lines: Sequence[NormalizedDeclarationLine],
    *,
    exclude_line_ids: Iterable[str],
    max_lines: int = SIBLING_CONTEXT_MAX_LINES,
    max_description_chars: int = SIBLING_CONTEXT_MAX_DESCRIPTION_CHARS,
) -> str:
    """Render a capped, deterministic block of other goods lines on the same packet.

    Sibling lines help the classifier read an ambiguous description in the
    context of the consignment (for example spare parts next to the machine
    they belong to). Values and prices are deliberately excluded.

    Args:
        packet_lines: All normalized lines in the packet.
        exclude_line_ids: Line IDs of the group being classified.
        max_lines: Maximum sibling lines rendered.
        max_description_chars: Per-line description cap.

    Returns:
        Rendered block, or ``""`` when there are no siblings.
    """

    excluded = set(exclude_line_ids)
    siblings = [line for line in packet_lines if line.line_id not in excluded]
    if not siblings:
        return ""
    siblings.sort(key=lambda line: line.line_id)
    rendered: list[str] = []
    for line in siblings[:max_lines]:
        description = " ".join(line.description.split())
        if len(description) > max_description_chars:
            description = description[: max_description_chars - 1].rstrip() + "…"
        entry = f"- {description}"
        printed_code = classification_eligible_line_hs_code(line)
        if printed_code:
            entry += f" (printed HS/CN: {printed_code})"
        rendered.append(entry)
    header = "Other goods lines on the same invoice"
    if len(siblings) > max_lines:
        header += f" (showing {max_lines} of {len(siblings)})"
    return "\n".join([f"{header}:", *rendered])


def _line_context(line: NormalizedDeclarationLine) -> str:
    return build_classification_evidence_dossier(line).rendered_context


def _append_profile_facts(
    evidence: ClassificationEvidenceProfile,
    facts: list[ClassificationEvidenceDossierFact],
    seen: set[tuple[str, str, str, str]],
) -> None:
    if evidence.summary:
        _append_dossier_fact(
            facts,
            seen,
            fact_type="summary",
            value=evidence.summary,
            shipment_match_status=evidence.shipment_match_status,
        )
    for note in evidence.other_document_notes:
        _append_dossier_fact(
            facts,
            seen,
            fact_type="other_document",
            value=note,
            evidence_strength="corroborating",
            usable_for=["classification"],
        )
    for fact_type, value in (
        ("trade_name", evidence.trade_name),
        ("material_family", evidence.material_family),
        ("polymer_type", evidence.polymer_type),
        ("grade_or_application", evidence.grade_or_application),
        ("composition", evidence.composition),
        ("manufacturer", evidence.manufacturer),
        ("technical_standard", evidence.technical_standard),
        ("melt_flow_rate", evidence.melt_flow_rate),
        ("physical_form", evidence.physical_form),
        ("packaging_summary", evidence.packaging_summary),
        ("package_count", _package_count_text(evidence)),
        ("package_type", evidence.package_type),
        ("net_weight", evidence.net_weight),
        ("gross_weight", evidence.gross_weight),
    ):
        references = [ref for ref in evidence.evidence_refs if fact_type in (ref.field_path or "")]
        if not references and len({ref.source_document for ref in evidence.evidence_refs}) == 1:
            references = evidence.evidence_refs[:1]
        reference = references[0] if references else None
        _append_dossier_fact(facts, seen, fact_type=fact_type, value=value,
            source_document=reference.source_document if reference else "",
            field_path=reference.field_path if reference else fact_type,
            page_number=getattr(reference, "page_number", None),
            shipment_match_status=evidence.shipment_match_status)
    if evidence.density_value is not None:
        unit = f" {evidence.density_unit}" if evidence.density_unit else ""
        _append_dossier_fact(
            facts,
            seen,
            fact_type="density",
            value=f"density {_format_decimal(evidence.density_value)}{unit}",
        )
    if evidence.specific_gravity is not None:
        _append_dossier_fact(
            facts,
            seen,
            fact_type="specific_gravity",
            value=f"specific gravity {_format_decimal(evidence.specific_gravity)}",
        )
    for row in evidence.technical_analysis_rows:
        provenance = row.source_provenance[0] if row.source_provenance else None
        result = f"{row.result}{row.unit or ''}"
        details = [f"{row.analyte} {result}".strip()]
        if row.method:
            details.append(f"method {row.method}")
        if row.specification:
            details.append(f"specification {row.specification}")
        if row.lot_batch_number:
            details.append(f"lot/batch {row.lot_batch_number}")
        _append_dossier_fact(
            facts,
            seen,
            fact_type="technical_analysis",
            value="; ".join(details),
            source_document=(
                provenance.source_document
                if provenance is not None
                else ""
            ),
            field_path=(
                provenance.field_path
                if provenance is not None
                else ""
            ),
            page_number=getattr(provenance, "page_number", None),
            confidence=row.confidence,
            evidence_strength="corroborating",
            usable_for=["classification"],
        )
    for indicator in evidence.primary_form_indicators:
        _append_indicator_fact(facts, seen, indicator, fact_type="primary_form")
    for indicator in evidence.intended_use_indicators:
        _append_indicator_fact(facts, seen, indicator, fact_type="intended_use")
    for indicator in evidence.finished_article_indicators:
        _append_indicator_fact(facts, seen, indicator, fact_type="finished_article")
    if evidence.shipment_match_status != "linked":
        for fact in facts:
            if fact.fact_type not in {"product_description", "quantity", "net_weight", "gross_weight", "packaging", "sku", "supplier"}:
                fact.shipment_match_status = evidence.shipment_match_status



def _append_indicator_fact(
    facts: list[ClassificationEvidenceDossierFact],
    seen: set[tuple[str, str, str, str]],
    indicator: object,
    *,
    fact_type: str,
) -> None:
    _append_dossier_fact(
        facts,
        seen,
        fact_type=fact_type,
        value=str(getattr(indicator, "value", "") or ""),
        source_document=str(getattr(indicator, "source_document", "") or ""),
        field_path=str(getattr(indicator, "field_path", "") or ""),
        confidence=float(getattr(indicator, "confidence", 0.75) or 0.75),
        shipment_match_status=str(getattr(indicator, "shipment_match_status", "linked") or "linked"),
        source_reliability_for_field=str(getattr(indicator, "source_reliability_for_field", "medium") or "medium"),
        evidence_strength=str(getattr(indicator, "evidence_strength", "corroborating") or "corroborating"),
        usable_for=[str(use) for use in getattr(indicator, "usable_for", []) or ["classification"]],
    )


def _append_dossier_fact(
    facts: list[ClassificationEvidenceDossierFact],
    seen: set[tuple[str, str, str, str]],
    *,
    fact_type: str,
    value: object,
    source_document: str = "",
    field_path: str = "",
    page_number: int | None = None,
    confidence: float = 0.75,
    shipment_match_status: str = "linked",
    source_reliability_for_field: str = "medium",
    evidence_strength: str = "corroborating",
    usable_for: list[str] | None = None,
) -> None:
    text = str(value or "").strip()
    if not text:
        return
    key = (fact_type, text.casefold(), source_document, field_path)
    if key in seen:
        return
    seen.add(key)
    facts.append(
        ClassificationEvidenceDossierFact(
            fact_type=fact_type,
            value=text,
            source_document=source_document,
            field_path=field_path,
            page_number=page_number,
            confidence=confidence,
            shipment_match_status=shipment_match_status,
            source_reliability_for_field=source_reliability_for_field,
            evidence_strength=evidence_strength,
            usable_for=usable_for or ["classification"],
        )
    )


def _append_dossier_candidate(
    candidates: list[ClassificationEvidenceDossierCandidate],
    seen: set[tuple[str, str, str]],
    *,
    code: str,
    source: str,
    description: str = "",
    source_document: str = "",
    reliability: str = "medium",
    evidence_strength: str = "corroborating",
    usable_for: list[str] | None = None,
    note: str = "",
    page_number: int | None = None,
    excerpt: str = "",
    evidence_refs: list[EvidenceProvenance] | None = None,
) -> None:
    digits = _digits(code)
    if not digits:
        return
    key = (digits, source, source_document)
    if key in seen:
        return
    seen.add(key)
    candidates.append(
        ClassificationEvidenceDossierCandidate(
            code=digits,
            description=description,
            source=source,
            status=_dossier_candidate_status(digits, source),
            source_document=source_document,
            reliability=reliability,
            evidence_strength=evidence_strength,
            usable_for=usable_for or ["classification"],
            note=note,
            page_number=page_number,
            excerpt=excerpt,
            evidence_refs=list(evidence_refs or []),
        )
    )


def _fact_values_by_type(
    facts: list[ClassificationEvidenceDossierFact],
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for fact in facts:
        grouped.setdefault(fact.fact_type, []).append(fact.value)
    return grouped


def _render_dossier_candidate(candidate: ClassificationEvidenceDossierCandidate) -> str:
    parts = [candidate.code]
    if candidate.description:
        parts.append(candidate.description)
    qualifiers = [
        candidate.source,
        f"status={candidate.status.value}",
        candidate.source_document,
        f"reliability={candidate.reliability}" if candidate.reliability else "",
        f"strength={candidate.evidence_strength}" if candidate.evidence_strength else "",
        "use=" + ",".join(candidate.usable_for) if candidate.usable_for else "",
        f"page={candidate.page_number}" if candidate.page_number is not None else "",
    ]
    parts.append("(" + "; ".join(part for part in qualifiers if part) + ")")
    if candidate.note:
        parts.append(candidate.note)
    if candidate.excerpt:
        parts.append(f"Evidence: {candidate.excerpt}")
    return " - ".join(parts)


def _package_count_text(evidence: object) -> str:
    package_count = getattr(evidence, "package_count", None)
    package_type = getattr(evidence, "package_type", None)
    if package_count and package_type:
        return f"{package_count} {package_type}"
    return str(package_count or "")


def _first_reference_source(line: NormalizedDeclarationLine) -> str:
    for reference in line.document_references:
        if reference.source_document:
            return reference.source_document
    return ""


def _line_regulatory_context(
    line: NormalizedDeclarationLine,
    context: TaricRegulatoryContext | None,
) -> TaricRegulatoryContext:
    """Bind shared regulatory context to a line's evidence-backed origin."""

    base = context or TaricRegulatoryContext()
    line_origin = TaricRegulatoryContext(
        origin_country=line.origin_country
    ).origin_country
    origin_country = (
        None
        if _regulatory_origin_conflict(line, base)
        else line_origin or base.origin_country
    )
    return base.model_copy(
        update={"origin_country": origin_country},
        deep=True,
    )


def _regulatory_origin_conflict(
    line: NormalizedDeclarationLine,
    context: TaricRegulatoryContext | None,
) -> bool:
    """Return whether explicit declaration and line origins disagree."""

    if context is None or context.origin_country is None or line.origin_country is None:
        return False
    line_origin = TaricRegulatoryContext(
        origin_country=line.origin_country
    ).origin_country
    return line_origin is not None and line_origin != context.origin_country


def _historical_nomenclature_not_checked(
    line: NormalizedDeclarationLine,
    *,
    reference_date: date | None,
    document_code_expansions: list[DocumentCodeCandidateExpansion],
) -> bool:
    """Return whether a historical source code lacks dated child expansion."""

    if reference_date is None or reference_date >= date.today():
        return False
    source_codes = {
        digits
        for code in _source_codes_for_line(line)
        if len(digits := _digits(code)) in {6, 8}
    }
    expanded_sources = {_digits(expansion.source_code) for expansion in document_code_expansions}
    return bool(source_codes - expanded_sources)


async def _expand_document_codes_for_workbench(
    line: NormalizedDeclarationLine,
    provider: DeclarationDocumentCodeExpansionProvider | None,
    *,
    language: str | None,
    reference_date: date | None,
) -> list[DocumentCodeCandidateExpansion]:
    return await _expand_document_codes(
        _source_codes_for_line(line),
        provider,
        language=language,
        scope_id=line.line_id,
        reference_date=reference_date,
    )


async def _expand_document_codes(
    source_codes: list[str],
    provider: DeclarationDocumentCodeExpansionProvider | None,
    *,
    language: str | None,
    scope_id: str,
    reference_date: date | None,
) -> list[DocumentCodeCandidateExpansion]:
    if provider is None:
        return []
    expansions: list[DocumentCodeCandidateExpansion] = []
    seen: set[str] = set()
    for code in source_codes:
        digits = _digits(code)
        if len(digits) not in {6, 8}:
            continue
        try:
            if reference_date is None:
                code_expansions = await provider.expand(digits, language=language)
            else:
                code_expansions = await provider.expand(
                    digits,
                    language=language,
                    reference_date=reference_date,
                )
        except Exception as exc:
            logger.info(
                "classification.document_code_expansion input=%s output=(error)",
                digits,
            )
            log_safe_event(
                logger,
                logging.WARNING,
                "batch.document_cn_expansion_failed",
                content=f"{scope_id}|{digits}",
                error=exc,
            )
            continue
        logger.info(
            "classification.document_code_expansion input=%s output=%s",
            digits,
            _join_codes(_digits(expansion.taric_code) for expansion in code_expansions),
        )
        for expansion in code_expansions:
            expansion_digits = _digits(expansion.taric_code)
            if len(expansion_digits) != 10 or expansion_digits in seen:
                continue
            seen.add(expansion_digits)
            expansions.append(
                expansion.model_copy(
                    update={
                        "source_code": digits,
                        "taric_code": expansion_digits,
                    },
                    deep=True,
                )
            )
    return expansions


def _classification_evidence_context(line: NormalizedDeclarationLine) -> list[str]:
    evidence = line.classification_evidence
    if evidence is None:
        return []

    parts: list[str] = []
    if evidence.summary:
        parts.append(f"Classification evidence: {evidence.summary}")
    technical_parts: list[str] = []
    for label, value in (
        ("composition", evidence.composition),
        ("manufacturer", evidence.manufacturer),
        ("technical standard", evidence.technical_standard),
        ("melt flow rate", evidence.melt_flow_rate),
    ):
        if value:
            technical_parts.append(f"{label} {value}")
    if evidence.density_value is not None:
        density = _format_decimal(evidence.density_value)
        unit = f" {evidence.density_unit}" if evidence.density_unit else ""
        technical_parts.append(f"density {density}{unit}")
    if evidence.specific_gravity is not None:
        technical_parts.append(f"specific gravity {_format_decimal(evidence.specific_gravity)}")
    if technical_parts:
        parts.append("Technical attributes: " + ", ".join(technical_parts))

    physical_parts = [
        value
        for value in (
            evidence.physical_form,
            evidence.packaging_summary,
            f"{evidence.package_count} {evidence.package_type or 'packages'}".strip()
            if evidence.package_count
            else "",
            f"net {evidence.net_weight}" if evidence.net_weight else "",
            f"gross {evidence.gross_weight}" if evidence.gross_weight else "",
        )
        if value
    ]
    if physical_parts:
        parts.append("Physical/packing evidence: " + "; ".join(dict.fromkeys(physical_parts)))

    if evidence.document_hs_codes:
        code_parts = [
            f"{code.normalized_code} ({code.source_document or code.document_type.value})"
            for code in evidence.document_hs_codes
            if code.normalized_code
        ]
        if code_parts:
            parts.append("Document HS/CN evidence: " + ", ".join(dict.fromkeys(code_parts)))

    if evidence.prior_customs_codes:
        prior_parts = [
            f"{code.normalized_code} ({code.source_document or code.document_type.value})"
            for code in evidence.prior_customs_codes
            if code.normalized_code
        ]
        if prior_parts:
            parts.append(
                "Prior customs code evidence (review only): "
                + ", ".join(dict.fromkeys(prior_parts))
            )

    if evidence.primary_form_indicators:
        parts.append(
            "Primary-form indicators: "
            + ", ".join(dict.fromkeys(indicator.value for indicator in evidence.primary_form_indicators[:6]))
        )
    if evidence.intended_use_indicators:
        parts.append(
            "Intended-use/application indicators: "
            + ", ".join(dict.fromkeys(indicator.value for indicator in evidence.intended_use_indicators[:6]))
        )
    if evidence.finished_article_indicators:
        parts.append(
            "Finished-article indicators: "
            + ", ".join(dict.fromkeys(indicator.value for indicator in evidence.finished_article_indicators[:6]))
        )
    elif evidence.primary_form_indicators:
        parts.append("Finished-article indicators: none evidenced")
    return parts


def _candidates_for_result(
    line: NormalizedDeclarationLine,
    result: ClassificationResult,
    *,
    document_code_expansions: list[DocumentCodeCandidateExpansion],
) -> list[DeclarationClassificationCandidate]:
    candidates: list[DeclarationClassificationCandidate] = []
    seen: set[str] = set()
    _append_candidate(
        candidates,
        seen,
        code=result.taric_code,
        description=result.description,
        source=(
            DeclarationClassificationCandidateSource.DETERMINISTIC_RULE
            if result.selection_decision_source == "chapter39_primary_form_guardrail"
            else DeclarationClassificationCandidateSource.MODEL_PRIMARY
        ),
        reasoning=result.reasoning,
        selected=True,
    )
    for alternative in result.alternatives:
        _append_alternative_candidate(candidates, seen, alternative)
    source_hs_code = classification_eligible_line_hs_code(line)
    if source_hs_code:
        _append_candidate(
            candidates,
            seen,
            code=source_hs_code,
            description="Source-document supplied HS/CN/TARIC code",
            source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
            reasoning="Code was extracted from declaration source documents or product master context.",
            selected=False,
        )
    for document_code in _source_codes_for_line(line):
        _append_candidate(
            candidates,
            seen,
            code=document_code,
            description="Document-supplied HS/CN/TARIC code",
            source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
            reasoning="Code was extracted from compact classification evidence attached to the declaration line.",
            selected=False,
        )
    evidence = line.classification_evidence
    for prior_code in evidence.prior_customs_codes if evidence is not None else []:
        _append_candidate(
            candidates,
            seen,
            code=prior_code.normalized_code or prior_code.code,
            description="Prior customs-output HS/CN/TARIC code",
            source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
            reasoning=(
                f"Historical code from {prior_code.source_document or prior_code.document_type.value}; "
                "reviewer confirmation is required and the code cannot be selected autonomously."
            ),
            selected=False,
        )
    for expansion in document_code_expansions:
        _append_document_expansion_candidate(
            candidates,
            seen,
            expansion=expansion,
        )
    selected_before = _selected_candidate(candidates)
    logger.info(
        "classification.selected_candidate_before_promotion line_id=%s code=%s",
        line.line_id,
        selected_before or "",
    )
    promoted = _promote_specific_document_expansion(candidates)
    promoted = _promote_primary_form_over_pipe(promoted, line)
    promoted = _promote_pvc_3904_document_guardrail(promoted, line)
    promoted = _apply_taric_child_evidence_gates(promoted, line)
    selected_after = _selected_candidate(promoted)
    if result.evidence_comparison is not None and selected_after != selected_before:
        # A downstream safeguard can block the reviewed recommendation, but must
        # not attach the model's explanation to a different silently promoted code.
        result.evidence_comparison.status = "needs_review"
        result.evidence_comparison.failures = list(dict.fromkeys([
            *result.evidence_comparison.failures, "deterministic_review_required",
        ]))
        result.needs_clarification = True
        result.requires_final_confirmation = True
        result.confidence = ConfidenceLevel.MEDIUM
        result.clarification_question = "Review the candidate flagged by the deterministic classification safeguard."
        return candidates
    logger.info(
        "classification.selected_candidate_after_promotion line_id=%s code=%s",
        line.line_id,
        selected_after or "",
    )
    if (
        selected_before
        and selected_after
        and selected_before != selected_after
        and _generic_hs_placeholder(_digits(selected_before))
    ):
        replacement = next(
            (
                candidate
                for candidate in promoted
                if _digits(candidate.taric_code) == _digits(selected_after)
            ),
            None,
        )
        source = replacement.source.value if replacement is not None else ""
        logger.info(
            "classification.generic_placeholder_superseded from=%s to=%s source=%s",
            _digits(selected_before),
            _digits(selected_after),
            source,
        )
    elif selected_before and _generic_hs_placeholder(_digits(selected_before)):
        logger.info(
            "classification.generic_placeholder_superseded from=%s to=%s source=%s superseded=false",
            _digits(selected_before),
            _digits(selected_before),
            "",
        )
    review_codes = [
        code
        for code in _source_codes_for_line(line, include_review=True)
        if code not in _source_codes_for_line(line)
    ]
    if review_codes:
        promoted_seen = {_digits(candidate.taric_code) for candidate in promoted}
        for document_code in review_codes:
            _append_candidate(
                promoted,
                promoted_seen,
                code=document_code,
                description="Needs-review document-supplied HS/CN/TARIC code",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
                reasoning=(
                    "Code was extracted from a document linked as needs-review; "
                    "it can support review but cannot make the line filing-ready by itself."
                ),
                selected=False,
            )
    return promoted


def _append_alternative_candidate(
    candidates: list[DeclarationClassificationCandidate],
    seen: set[str],
    alternative: Alternative,
) -> None:
    _append_candidate(
        candidates,
        seen,
        code=alternative.code,
        description=alternative.description,
        source=DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE,
        reasoning=alternative.reason_rejected,
        selected=False,
    )


def _append_candidate(
    candidates: list[DeclarationClassificationCandidate],
    seen: set[str],
    *,
    code: str,
    description: str,
    source: DeclarationClassificationCandidateSource,
    reasoning: str,
    selected: bool,
) -> None:
    digits = _digits(code)
    if not digits or digits in seen:
        return
    seen.add(digits)
    candidates.append(
        DeclarationClassificationCandidate(
            rank=len(candidates) + 1,
            taric_code=digits,
            description=description,
            source=source,
            reasoning=reasoning,
            hierarchy=_hierarchy(digits),
            status=_candidate_status(digits, source),
            selected=selected,
        )
    )


def _dossier_candidate_status(
    digits: str,
    source: str,
) -> DeclarationClassificationCandidateStatus:
    """Return declarability for a source-weighted dossier candidate."""

    if source in {
        "document_supplied",
        "document_supplied_prefix",
        "line_source_code",
        "prior_customs_output",
    }:
        return DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED
    return _candidate_status(
        digits,
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
    )


def _candidate_status(
    digits: str,
    source: DeclarationClassificationCandidateSource,
) -> DeclarationClassificationCandidateStatus:
    """Return a deterministic declarability label for a candidate code."""

    if source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED:
        return DeclarationClassificationCandidateStatus.DOCUMENT_SUPPLIED_UNVERIFIED
    if not digits or set(digits) == {"0"}:
        return DeclarationClassificationCandidateStatus.HISTORICAL_OR_UNKNOWN
    if len(digits) == 10:
        return DeclarationClassificationCandidateStatus.DECLARABLE_TARIC
    if len(digits) == 8:
        return DeclarationClassificationCandidateStatus.CN_ONLY
    if len(digits) in {4, 6}:
        return DeclarationClassificationCandidateStatus.HS_ONLY
    if len(digits) > 10:
        return DeclarationClassificationCandidateStatus.NATIONAL_OR_FOREIGN_SUBDIVISION
    return DeclarationClassificationCandidateStatus.HISTORICAL_OR_UNKNOWN


def _append_document_expansion_candidate(
    candidates: list[DeclarationClassificationCandidate],
    seen: set[str],
    *,
    expansion: DocumentCodeCandidateExpansion,
) -> None:
    digits = _digits(expansion.taric_code)
    if not digits:
        return
    reasoning = _document_expansion_reasoning(expansion)
    for index, candidate in enumerate(candidates):
        if _digits(candidate.taric_code) != digits:
            continue
        if (
            candidate.selected
            and candidate.source
            in {
                DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                DeclarationClassificationCandidateSource.DETERMINISTIC_RULE,
            }
        ):
            return
        if candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED:
            return
        candidates[index] = candidate.model_copy(
            update={
                "description": expansion.description or candidate.description,
                "source": DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                "reasoning": reasoning,
                "status": DeclarationClassificationCandidateStatus.DECLARABLE_TARIC,
            },
            deep=True,
        )
        return
    _append_candidate(
        candidates,
        seen,
        code=expansion.taric_code,
        description=expansion.description,
        source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
        reasoning=reasoning,
        selected=False,
    )


def _document_expansion_reasoning(expansion: DocumentCodeCandidateExpansion) -> str:
    return (
        f"Expanded from document-supplied code {_digits(expansion.source_code)}"
        + (f" in {expansion.source_document}." if expansion.source_document else ".")
    )


def _promote_specific_document_expansion(
    candidates: list[DeclarationClassificationCandidate],
) -> list[DeclarationClassificationCandidate]:
    """Select document evidence over a generic same-HS placeholder."""

    selected_index = next(
        (index for index, candidate in enumerate(candidates) if candidate.selected),
        None,
    )
    if selected_index is None:
        return candidates
    selected = candidates[selected_index]
    selected_digits = _digits(selected.taric_code)
    if not _generic_hs_placeholder(selected_digits):
        return candidates

    expanded_index = next(
        (
            index
            for index, candidate in enumerate(candidates)
            if _document_expansion_supersedes_generic(candidate, selected_digits)
        ),
        None,
    )
    if expanded_index is None:
        document_cn_index = next(
            (
                index
                for index, candidate in enumerate(candidates)
                if _document_cn_supersedes_generic(candidate, selected_digits)
            ),
            None,
        )
        if document_cn_index is None:
            return candidates
        return _select_candidate_over_generic(
            candidates,
            selected_index=selected_index,
            replacement_index=document_cn_index,
            replacement_suffix=(
                " Selected for reviewer visibility because the document-supplied "
                "CN is more specific than the generic same-HS classifier candidate, "
                "but it still requires 10-digit TARIC expansion before filing."
            ),
            selected_suffix=(
                " Not selected because it is a generic same-HS placeholder and "
                "the validated document bundle supplies a more specific CN code."
            ),
        )

    return _select_candidate_over_generic(
        candidates,
        selected_index=selected_index,
        replacement_index=expanded_index,
        replacement_suffix=(
            " Selected because the document-supplied CN/TARIC evidence is "
            "more specific than the generic same-HS classifier candidate."
        ),
        selected_suffix=(
            " Superseded by a more specific document-supplied CN/TARIC "
            "candidate from the validated document bundle."
        ),
    )


def _promote_primary_form_over_pipe(
    candidates: list[DeclarationClassificationCandidate],
    line: NormalizedDeclarationLine,
) -> list[DeclarationClassificationCandidate]:
    """Select a valid 3901 candidate over 3917 for primary-form polyethylene."""

    selected_index = next(
        (index for index, candidate in enumerate(candidates) if candidate.selected),
        None,
    )
    if selected_index is None:
        return candidates
    selected = candidates[selected_index]
    if not _digits(selected.taric_code).startswith("3917"):
        return candidates
    if not _has_strong_primary_form_without_finished_article(line):
        return candidates

    replacement_index = _strongest_primary_form_candidate_index(candidates)
    if replacement_index is None:
        return candidates

    promoted: list[DeclarationClassificationCandidate] = []
    for index, candidate in enumerate(candidates):
        if index == replacement_index:
            suffix = (
                " Selected because linked document evidence shows HDPE/polyethylene "
                "in primary-form packing and no finished pipe/article indicators."
            )
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": True,
                        "reasoning": (
                            candidate.reasoning
                            if suffix in candidate.reasoning
                            else f"{candidate.reasoning}{suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        elif index == selected_index:
            suffix = (
                " Superseded because linked primary-form evidence supports heading "
                "3901 and no finished pipe dimensions, pieces, coils, bundles, or "
                "cut lengths are evidenced."
            )
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": False,
                        "reasoning": (
                            candidate.reasoning
                            if suffix in candidate.reasoning
                            else f"{candidate.reasoning}{suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        else:
            promoted.append(candidate.model_copy(update={"selected": False}, deep=True))
    return promoted


def _promote_pvc_3904_document_guardrail(
    candidates: list[DeclarationClassificationCandidate],
    line: NormalizedDeclarationLine,
) -> list[DeclarationClassificationCandidate]:
    """Select a reviewable 3904-family candidate for PVC lines with linked evidence."""

    selected_index = next(
        (index for index, candidate in enumerate(candidates) if candidate.selected),
        None,
    )
    if selected_index is None:
        return candidates
    selected = candidates[selected_index]
    selected_digits = _digits(selected.taric_code)
    if selected_digits.startswith("3904") and len(selected_digits) >= 8:
        return candidates
    if not _has_pvc_3904_document_evidence(line):
        return candidates

    replacement_index = _strongest_pvc_3904_candidate_index(candidates)
    if replacement_index is None:
        return candidates

    logger.info(
        "classification.pvc_3904_guardrail candidate_blocked=%s candidate_promoted=%s line_id=%s",
        selected_digits,
        _digits(candidates[replacement_index].taric_code),
        line.line_id,
    )
    promoted: list[DeclarationClassificationCandidate] = []
    for index, candidate in enumerate(candidates):
        if index == replacement_index:
            suffix = (
                " Selected by PVC/3904 guardrail because linked PVC/polyvinyl chloride "
                "product evidence agrees with document-supplied 3904 code evidence."
            )
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": True,
                        "reasoning": (
                            candidate.reasoning
                            if suffix in candidate.reasoning
                            else f"{candidate.reasoning}{suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        elif index == selected_index:
            suffix = (
                " Blocked by PVC/3904 guardrail because linked PVC/polyvinyl chloride "
                "product evidence and document-supplied 3904 code evidence make this "
                "chapter implausible without reviewer override."
            )
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": False,
                        "reasoning": (
                            candidate.reasoning
                            if suffix in candidate.reasoning
                            else f"{candidate.reasoning}{suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        else:
            promoted.append(candidate.model_copy(update={"selected": False}, deep=True))
    return promoted


def _has_pvc_3904_document_evidence(line: NormalizedDeclarationLine) -> bool:
    """Return whether linked evidence supports PVC under heading 3904."""

    evidence = line.classification_evidence
    if evidence is None or not _line_has_pvc_evidence(line):
        return False
    return any(
        any(prefix.startswith("3904") for prefix in _document_code_candidate_inputs(document_code))
        for document_code in evidence.document_hs_codes
        if _document_code_can_feed_classification(document_code, include_review=False)
    )


def _line_has_pvc_evidence(line: NormalizedDeclarationLine) -> bool:
    """Return whether line text and evidence identify PVC goods."""

    evidence = line.classification_evidence
    values = [
        line.description,
        getattr(evidence, "trade_name", None),
        getattr(evidence, "material_family", None),
        getattr(evidence, "polymer_type", None),
        getattr(evidence, "grade_or_application", None),
        getattr(evidence, "summary", None),
    ]
    text = _fold_text(value for value in values if value)
    return any(
        token in text
        for token in (
            "pvc",
            "polyvinyl chloride",
            "poly vinyl chloride",
            "inovyn",
            "inovy",
        )
    )


def _strongest_pvc_3904_candidate_index(
    candidates: list[DeclarationClassificationCandidate],
) -> int | None:
    """Return the strongest candidate in the PVC 3904 family."""

    source_rank = {
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED: 0,
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED: 1,
        DeclarationClassificationCandidateSource.DETERMINISTIC_RULE: 2,
        DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE: 3,
        DeclarationClassificationCandidateSource.MODEL_PRIMARY: 4,
    }
    ranked: list[tuple[int, int, int, int]] = []
    for index, candidate in enumerate(candidates):
        digits = _digits(candidate.taric_code)
        if not digits.startswith("3904") or len(digits) < 8:
            continue
        specificity_rank = 3
        if len(digits) == 10 and not _generic_hs_placeholder(digits):
            specificity_rank = 0
        elif len(digits) == 10:
            specificity_rank = 1
        elif len(digits) >= 8:
            specificity_rank = 2
        ranked.append(
            (
                specificity_rank,
                source_rank.get(candidate.source, 9),
                -len(digits),
                index,
            )
        )
    if not ranked:
        return None
    return min(ranked)[3]


def _apply_taric_child_evidence_gates(
    candidates: list[DeclarationClassificationCandidate],
    line: NormalizedDeclarationLine,
) -> list[DeclarationClassificationCandidate]:
    """Apply deterministic TARIC child gates before workbench persistence."""

    gated = _ensure_known_taric_child_candidates(candidates, line)

    if _line_supports_pvc_390410_ordinary_child(line, gated):
        if _candidate_index(gated, "3904100080") is not None:
            return _select_taric_child_candidate(
                gated,
                replacement_code="3904100080",
                replacement_suffix=(
                    " Selected by TARIC child evidence gate: PVC/polyvinyl chloride "
                    "evidence supports ordinary 3904100080, and no aircraft/end-use "
                    "authorization evidence is present."
                ),
                rejected_suffix_by_code={
                    "3904100015": (
                        " Rejected by TARIC child evidence gate: aircraft/end-use "
                        "child requires explicit aircraft use, end-use authorization, "
                        "or additional-procedure evidence; none was present."
                    ),
                    "3904100000": (
                        " Rejected by TARIC child evidence gate: 8-digit/CN heading "
                        "padded with 00 is incomplete because sibling 10-digit TARIC "
                        "splits are available."
                    ),
                },
            )

    if _line_has_aircraft_end_use_evidence(line):
        gated = _append_reason_for_taric_code(
            gated,
            "3904100015",
            (
                " Evidence gate retained aircraft/end-use child because linked "
                "evidence explicitly indicates aircraft use or authorized end use."
            ),
        )

    if _line_supports_phosphoric_acid_85_child(line, gated):
        return _select_taric_child_candidate(
            gated,
            replacement_code="2809200010",
            replacement_suffix=(
                " Selected by TARIC child evidence gate: phosphoric acid "
                "concentration/CAS evidence supports specific child 2809200010."
            ),
            rejected_suffix_by_code={
                "2809200000": (
                    " Rejected by TARIC child evidence gate: 8-digit/CN heading "
                    "padded with 00 is incomplete because sibling 10-digit TARIC "
                    "splits are available."
                )
            },
        )

    if _line_supports_expanded_perlite_child(line, gated):
        return _select_taric_child_candidate(
            gated,
            replacement_code="6806209000",
            replacement_suffix=(
                " Selected by TARIC child evidence gate: expanded perlite evidence "
                "supports residual/ordinary child 6806209000 over generic 6806200000."
            ),
            rejected_suffix_by_code={
                "6806200000": (
                    " Rejected by TARIC child evidence gate: 8-digit/CN heading "
                    "padded with 00 is incomplete because sibling 10-digit TARIC "
                    "splits are available."
                )
            },
        )

    selected_index = _selected_candidate_index(gated)
    if selected_index is None:
        return gated
    selected_digits = _digits(gated[selected_index].taric_code)
    if _padded_parent_with_sibling_split(selected_digits, gated):
        replacement_index = _strongest_non_padded_sibling_index(gated, selected_digits)
        if replacement_index is not None:
            return _select_taric_child_candidate(
                gated,
                replacement_code=gated[replacement_index].taric_code,
                replacement_suffix=(
                    " Selected by TARIC child evidence gate because this 10-digit "
                    "child is more specific than the padded parent candidate."
                ),
                rejected_suffix_by_code={
                    selected_digits: (
                        " Rejected by TARIC child evidence gate: 8-digit/CN heading "
                        "padded with 00 is incomplete because sibling 10-digit TARIC "
                        "splits are available."
                    )
                },
            )

    return gated


def _ensure_known_taric_child_candidates(
    candidates: list[DeclarationClassificationCandidate],
    line: NormalizedDeclarationLine,
) -> list[DeclarationClassificationCandidate]:
    """Add deterministic known child candidates when packet evidence supports them."""

    gated = [candidate.model_copy(deep=True) for candidate in candidates]
    seen = {_digits(candidate.taric_code) for candidate in gated}

    if _should_generate_pvc_ordinary_child(line, gated) and "3904100080" not in seen:
        _append_candidate(
            gated,
            seen,
            code="3904100080",
            description="Poly(vinyl chloride), not mixed with any other substances",
            source=DeclarationClassificationCandidateSource.DETERMINISTIC_RULE,
            reasoning=(
                "Added by TARIC child evidence gate from PVC/polyvinyl chloride "
                "evidence under 3904.10 with no aircraft/end-use evidence."
            ),
            selected=False,
        )
    if _line_supports_phosphoric_acid_85_child(line, gated) and "2809200010" not in seen:
        _append_candidate(
            gated,
            seen,
            code="2809200010",
            description="Phosphoric acid and polyphosphoric acids",
            source=DeclarationClassificationCandidateSource.DETERMINISTIC_RULE,
            reasoning=(
                "Added by TARIC child evidence gate from phosphoric acid "
                "concentration/CAS evidence."
            ),
            selected=False,
        )
    if _line_supports_expanded_perlite_child(line, gated) and "6806209000" not in seen:
        _append_candidate(
            gated,
            seen,
            code="6806209000",
            description=(
                "Exfoliated vermiculite, expanded clays, foamed slag and similar "
                "expanded mineral materials"
            ),
            source=DeclarationClassificationCandidateSource.DETERMINISTIC_RULE,
            reasoning="Added by TARIC child evidence gate from expanded perlite evidence.",
            selected=False,
        )

    return gated


def _line_supports_pvc_390410_ordinary_child(
    line: NormalizedDeclarationLine,
    candidates: list[DeclarationClassificationCandidate],
) -> bool:
    has_pvc_family_evidence = (
        _line_has_pvc_evidence(line)
        or _candidate_index(candidates, "3904100015") is not None
    )
    return (
        has_pvc_family_evidence
        and _line_or_candidates_have_prefix(line, candidates, "390410")
        and not _line_has_aircraft_end_use_evidence(line)
    )


def _should_generate_pvc_ordinary_child(
    line: NormalizedDeclarationLine,
    candidates: list[DeclarationClassificationCandidate],
) -> bool:
    if not _line_supports_pvc_390410_ordinary_child(line, candidates):
        return False
    if any(
        len(_digits(candidate.taric_code)) == 10 and _digits(candidate.taric_code).startswith("390410")
        for candidate in candidates
    ):
        return True
    return any(
        raw_digits.startswith("390410") and len(raw_digits) > 10
        for raw_digits in _raw_document_codes_for_line(line)
    )


def _line_supports_phosphoric_acid_85_child(
    line: NormalizedDeclarationLine,
    candidates: list[DeclarationClassificationCandidate],
) -> bool:
    text = _taric_child_gate_evidence_text(line)
    return (
        _line_or_candidates_have_prefix(line, candidates, "280920")
        and ("phosphoric acid" in text or "orthophosphoric" in text)
        and (
            bool(re.search(r"\b8[5-9](?:[.,]\d+)?\s*(?:%|pct|percent|per cent)\b", text))
            or "7664-38-2" in text
            or "7664 38 2" in text
        )
    )


def _line_supports_expanded_perlite_child(
    line: NormalizedDeclarationLine,
    candidates: list[DeclarationClassificationCandidate],
) -> bool:
    text = _taric_child_gate_evidence_text(line)
    return (
        _line_or_candidates_have_prefix(line, candidates, "680620")
        and "perlite" in text
        and ("expanded" in text or "exfoliated" in text)
    )


def _line_or_candidates_have_prefix(
    line: NormalizedDeclarationLine,
    candidates: list[DeclarationClassificationCandidate],
    prefix: str,
) -> bool:
    return any(_digits(candidate.taric_code).startswith(prefix) for candidate in candidates) or any(
        _digits(code).startswith(prefix)
        for code in _source_codes_for_line(line, include_review=True)
    )


def _line_has_aircraft_end_use_evidence(line: NormalizedDeclarationLine) -> bool:
    text = _taric_child_gate_evidence_text(line)
    evidence_terms = (
        "aircraft",
        "airplane",
        "aeroplane",
        "helicopter",
        "aviation",
        "aerospace",
        "end-use certificate",
        "end use certificate",
        "authorized end use",
        "authorised end use",
        "additional procedure",
    )
    return any(_contains_unnegated_term(text, term) for term in evidence_terms)


def _taric_child_gate_evidence_text(line: NormalizedDeclarationLine) -> str:
    evidence = line.classification_evidence
    values: list[object] = [
        line.description,
        classification_eligible_line_hs_code(line),
        line.sku,
    ]
    if evidence is not None:
        values.extend(
            [
                evidence.trade_name,
                evidence.material_family,
                evidence.polymer_type,
                evidence.grade_or_application,
                evidence.physical_form,
                evidence.packaging_summary,
                evidence.package_type,
                evidence.summary,
            ]
        )
        values.extend(indicator.value for indicator in evidence.primary_form_indicators)
        values.extend(indicator.value for indicator in evidence.finished_article_indicators)
        values.extend(indicator.value for indicator in evidence.intended_use_indicators)
        values.extend(code.normalized_code for code in evidence.document_hs_codes)
    return _fold_text(value for value in values if value)


def _contains_unnegated_term(text: str, term: str) -> bool:
    pattern = rf"(?<![\w'-]){re.escape(term)}(?![\w'-])"
    for match in re.finditer(pattern, text):
        prefix = text[max(0, match.start() - 40) : match.start()]
        if re.search(r"\b(no|not|without|absent|non)\s+(?:\w+\s+){0,4}$", prefix):
            continue
        return True
    return False


def _select_taric_child_candidate(
    candidates: list[DeclarationClassificationCandidate],
    *,
    replacement_code: str,
    replacement_suffix: str,
    rejected_suffix_by_code: dict[str, str],
) -> list[DeclarationClassificationCandidate]:
    replacement_digits = _digits(replacement_code)
    if _candidate_index(candidates, replacement_digits) is None:
        return candidates
    selected_index = _selected_candidate_index(candidates)
    promoted: list[DeclarationClassificationCandidate] = []
    for index, candidate in enumerate(candidates):
        digits = _digits(candidate.taric_code)
        if digits == replacement_digits:
            promoted.append(
                _candidate_with_reason(
                    candidate,
                    replacement_suffix,
                    selected=True,
                )
            )
            continue
        suffix = rejected_suffix_by_code.get(digits)
        should_clear = candidate.selected or index == selected_index
        if suffix:
            promoted.append(_candidate_with_reason(candidate, suffix, selected=False))
        elif should_clear:
            promoted.append(candidate.model_copy(update={"selected": False}, deep=True))
        else:
            promoted.append(candidate.model_copy(update={"selected": False}, deep=True))
    return promoted


def _append_reason_for_taric_code(
    candidates: list[DeclarationClassificationCandidate],
    code: str,
    suffix: str,
) -> list[DeclarationClassificationCandidate]:
    digits = _digits(code)
    return [
        _candidate_with_reason(candidate, suffix) if _digits(candidate.taric_code) == digits else candidate
        for candidate in candidates
    ]


def _candidate_with_reason(
    candidate: DeclarationClassificationCandidate,
    suffix: str,
    *,
    selected: bool | None = None,
) -> DeclarationClassificationCandidate:
    reasoning = candidate.reasoning
    update: dict[str, object] = {}
    if suffix not in reasoning:
        update["reasoning"] = f"{reasoning}{suffix}" if reasoning else suffix.strip()
    if selected is not None:
        update["selected"] = selected
    return candidate.model_copy(update=update, deep=True) if update else candidate


def _candidate_index(
    candidates: list[DeclarationClassificationCandidate],
    code: str,
) -> int | None:
    digits = _digits(code)
    return next(
        (index for index, candidate in enumerate(candidates) if _digits(candidate.taric_code) == digits),
        None,
    )


def _selected_candidate_index(
    candidates: list[DeclarationClassificationCandidate],
) -> int | None:
    return next((index for index, candidate in enumerate(candidates) if candidate.selected), None)


def _padded_parent_with_sibling_split(
    selected_digits: str,
    candidates: list[DeclarationClassificationCandidate],
) -> bool:
    return (
        len(selected_digits) == 10
        and selected_digits.endswith("00")
        and any(
            len(_digits(candidate.taric_code)) == 10
            and _digits(candidate.taric_code)[:8] == selected_digits[:8]
            and _digits(candidate.taric_code) != selected_digits
            for candidate in candidates
        )
    )


def _strongest_non_padded_sibling_index(
    candidates: list[DeclarationClassificationCandidate],
    selected_digits: str,
) -> int | None:
    source_rank = {
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED: 0,
        DeclarationClassificationCandidateSource.DETERMINISTIC_RULE: 1,
        DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE: 2,
        DeclarationClassificationCandidateSource.MODEL_PRIMARY: 3,
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED: 4,
    }
    ranked: list[tuple[int, int]] = []
    for index, candidate in enumerate(candidates):
        digits = _digits(candidate.taric_code)
        if len(digits) != 10 or digits[:8] != selected_digits[:8] or digits == selected_digits:
            continue
        ranked.append((source_rank.get(candidate.source, 9), index))
    if not ranked:
        return None
    return min(ranked)[1]


def _has_strong_primary_form_without_finished_article(
    line: NormalizedDeclarationLine,
) -> bool:
    """Return whether line evidence supports primary forms, not finished articles."""

    evidence = line.classification_evidence
    if evidence is None:
        return False
    primary_indicators = [
        indicator
        for indicator in evidence.primary_form_indicators
        if getattr(indicator, "shipment_match_status", "linked") == "linked"
        and "classification" in set(getattr(indicator, "usable_for", ["classification"]))
        and getattr(indicator, "evidence_strength", "corroborating") != "audit_only"
    ]
    finished_indicators = [
        indicator
        for indicator in evidence.finished_article_indicators
        if getattr(indicator, "shipment_match_status", "linked") == "linked"
        and "classification" in set(getattr(indicator, "usable_for", ["classification"]))
        and getattr(indicator, "evidence_strength", "corroborating") != "audit_only"
    ]
    if not primary_indicators or finished_indicators:
        return False
    material_text = " ".join(
        value
        for value in (
            evidence.material_family,
            evidence.polymer_type,
            evidence.physical_form,
            evidence.packaging_summary,
            line.description,
        )
        if value
    ).casefold()
    has_polyethylene = any(
        term in material_text
        for term in ("polyethylene", "hdpe", "high density polyethylene", "hostalen")
    )
    has_3901_document_code = any(
        code.normalized_code.startswith("3901")
        for code in evidence.document_hs_codes
        if code.normalized_code
    )
    return has_polyethylene or has_3901_document_code


def _strongest_primary_form_candidate_index(
    candidates: list[DeclarationClassificationCandidate],
) -> int | None:
    """Return the strongest non-generic 3901 TARIC candidate index."""

    ranked: list[tuple[int, int]] = []
    source_rank = {
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED: 0,
        DeclarationClassificationCandidateSource.DETERMINISTIC_RULE: 1,
        DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE: 2,
        DeclarationClassificationCandidateSource.MODEL_PRIMARY: 3,
    }
    for index, candidate in enumerate(candidates):
        digits = _digits(candidate.taric_code)
        if len(digits) != 10 or not digits.startswith("3901") or _generic_hs_placeholder(digits):
            continue
        ranked.append((source_rank.get(candidate.source, 9), index))
    if not ranked:
        return None
    return min(ranked)[1]


def _select_candidate_over_generic(
    candidates: list[DeclarationClassificationCandidate],
    *,
    selected_index: int,
    replacement_index: int,
    replacement_suffix: str,
    selected_suffix: str,
) -> list[DeclarationClassificationCandidate]:
    promoted: list[DeclarationClassificationCandidate] = []
    for index, candidate in enumerate(candidates):
        if index == replacement_index:
            reasoning = candidate.reasoning
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": True,
                        "reasoning": (
                            reasoning
                            if replacement_suffix in reasoning
                            else f"{reasoning}{replacement_suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        elif index == selected_index:
            reasoning = candidate.reasoning
            promoted.append(
                candidate.model_copy(
                    update={
                        "selected": False,
                        "reasoning": (
                            reasoning
                            if selected_suffix in reasoning
                            else f"{reasoning}{selected_suffix}"
                        ),
                    },
                    deep=True,
                )
            )
        else:
            promoted.append(candidate.model_copy(update={"selected": False}, deep=True))
    return promoted


def _generic_hs_placeholder(code: str) -> bool:
    return len(code) == 10 and code[6:] == "0000"


def _generic_placeholder_has_more_specific_source_code(
    line: NormalizedDeclarationLine,
    selected_code: str,
) -> bool:
    """Return whether source evidence supersedes a generic same-HS placeholder."""

    selected_digits = _digits(selected_code)
    if not _generic_hs_placeholder(selected_digits):
        return False
    if _generic_placeholder_from_national_source_code(line, selected_digits):
        return True
    return any(
        len(source_digits) >= 8
        and source_digits[:6] == selected_digits[:6]
        and source_digits[:8] != selected_digits[:8]
        for source_digits in (_digits(code) for code in _source_codes_for_line(line, include_review=True))
    )


def _generic_placeholder_from_national_source_code(
    line: NormalizedDeclarationLine,
    selected_digits: str,
) -> bool:
    """Return whether selected placeholder was derived from a national code."""

    return any(
        len(raw_digits) > 10 and raw_digits[:10] == selected_digits
        for raw_digits in _raw_document_codes_for_line(line)
    )


def _document_expansion_supersedes_generic(
    candidate: DeclarationClassificationCandidate,
    selected_digits: str,
) -> bool:
    candidate_digits = _digits(candidate.taric_code)
    return (
        candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
        and len(candidate_digits) == 10
        and candidate_digits[:6] == selected_digits[:6]
        and candidate_digits[:8] != selected_digits[:8]
    )


def _document_cn_supersedes_generic(
    candidate: DeclarationClassificationCandidate,
    selected_digits: str,
) -> bool:
    candidate_digits = _digits(candidate.taric_code)
    return (
        candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
        and len(candidate_digits) == 8
        and candidate_digits[:6] == selected_digits[:6]
        and candidate_digits != selected_digits[:8]
    )


def _hierarchy(code: str) -> DeclarationClassificationHierarchy:
    return DeclarationClassificationHierarchy(
        chapter=code[:2] if len(code) >= 2 else None,
        heading=code[:4] if len(code) >= 4 else None,
        subheading=code[:6] if len(code) >= 6 else None,
        cn_code=code[:8] if len(code) >= 8 else None,
        taric_code=code[:10] if len(code) >= 10 else None,
    )


def _review_actions(
    line: NormalizedDeclarationLine,
    result: ClassificationResult,
    candidates: list[DeclarationClassificationCandidate],
    decision: DeclarationClassificationDecision,
) -> list[DeclarationClassificationReviewAction]:
    actions: list[DeclarationClassificationReviewAction] = []
    selected_code = decision.selected_taric_code or _selected_candidate(candidates)
    if (
        not selected_code
        or len(_digits(selected_code)) != 10
        or _digits(selected_code) == "0000000000"
        or _generic_placeholder_has_more_specific_source_code(line, selected_code)
    ):
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="declarable_taric_required",
                label="Select a declarable 10-digit TARIC code",
                reason="Declaration approval requires a complete 10-digit TARIC code.",
            )
        )
    if decision.status != DeclarationClassificationDecisionStatus.APPROVED:
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="reviewer_decision_required",
                label="Record reviewer classification decision",
                reason="A human reviewer must approve or reject the selected classification before TARIC enrichment.",
            )
        )
        prior_codes = (
            line.classification_evidence.prior_customs_codes
            if line.classification_evidence is not None
            else []
        )
        if prior_codes:
            displayed_codes = ", ".join(
                dict.fromkeys(
                    code.normalized_code or _digits(code.code)
                    for code in prior_codes
                    if code.normalized_code or _digits(code.code)
                )
            )
            actions.append(
                DeclarationClassificationReviewAction(
                    action_id="prior_customs_code_confirmation",
                    label="Confirm or reject prior customs code evidence",
                    reason=(
                        f"Prior customs code candidate(s) {displayed_codes} require an explicit "
                        "reviewer selection; historical outputs are never autonomous authority."
                    ),
                )
            )
    if result.needs_clarification and result.clarification_question:
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="clarification_required",
                label="Answer classifier clarification",
                reason=result.clarification_question,
            )
        )
    if result.confidence is ConfidenceLevel.LOW:
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="low_confidence_review",
                label="Review low-confidence classification",
                reason=result.confidence_reasoning or "Classifier confidence is low.",
            )
        )
    for warning in result.classification_warnings:
        actions.append(
            DeclarationClassificationReviewAction(
                action_id=f"classification_warning_{warning.warning_type}",
                label="Review classification warning",
                reason=warning.message,
                blocking=warning.severity in {"review_required", "blocked"},
            )
        )
    if line.classification_evidence and line.classification_evidence.contradictions:
        actions.extend(
            _review_actions_for_classification_contradictions(
                line,
                selected_code=selected_code,
            )
        )
    code_conflict_reason = _competing_tariff_code_conflict_reason(line)
    if code_conflict_reason and not _has_review_action(
        actions,
        "competing_tariff_code_conflict",
    ):
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="competing_tariff_code_conflict",
                label="Resolve competing tariff code conflict",
                reason=code_conflict_reason,
            )
        )
    source_codes = _source_codes_for_line(line)
    if (
        not code_conflict_reason
        and source_codes
        and selected_code
        and not any(_codes_share_prefix(source_code, selected_code) for source_code in source_codes)
    ):
        reason = "The classified TARIC code does not align with the code extracted from source documents."
        if line.classification_evidence and line.classification_evidence.primary_form_indicators:
            reason = (
                "The classified TARIC code conflicts with high-confidence document-supplied "
                "classification evidence, and the physical evidence supports the document code."
            )
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="source_code_mismatch",
                label="Resolve source-code mismatch",
                reason=reason,
            )
        )
    physical_form_conflict = _physical_form_review_reason(line, selected_code)
    if physical_form_conflict:
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="physical_form_conflict",
                label="Resolve product physical form",
                reason=physical_form_conflict,
            )
        )
    return actions


def _has_review_action(
    actions: list[DeclarationClassificationReviewAction],
    action_id: str,
) -> bool:
    """Return whether a review action ID is already present."""

    return any(action.action_id == action_id for action in actions)


def _review_actions_for_classification_contradictions(
    line: NormalizedDeclarationLine,
    *,
    selected_code: str | None,
) -> list[DeclarationClassificationReviewAction]:
    """Return typed review actions for classification contradictions."""

    evidence = line.classification_evidence
    if evidence is None:
        return []
    actions: list[DeclarationClassificationReviewAction] = []
    for conflict in evidence.contradictions:
        if _conflict_is_description_typo(conflict, line, selected_code):
            actions.append(
                DeclarationClassificationReviewAction(
                    action_id="source_document_description_typo",
                    label="Review source-document description typo",
                    reason=conflict.explanation
                    or "A supporting document description appears inconsistent with stronger product evidence.",
                    blocking=False,
                )
            )
            continue
        if _conflict_is_tariff_code_conflict(conflict):
            actions.append(
                DeclarationClassificationReviewAction(
                    action_id="competing_tariff_code_conflict",
                    label="Resolve competing tariff code conflict",
                    reason=conflict.explanation
                    or "Source documents contain competing tariff codes that require reviewer resolution.",
                )
            )
            continue
        if _conflict_is_product_form_conflict(conflict):
            continue
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="classification_evidence_conflict",
                label="Resolve classification evidence conflict",
                reason=conflict.explanation
                or "Conflicting classification evidence requires reviewer resolution.",
            )
        )
    return actions


def _conflict_is_description_typo(
    conflict: object,
    line: NormalizedDeclarationLine,
    selected_code: str | None,
) -> bool:
    """Return whether a description conflict is a non-blocking source typo."""

    field_key = getattr(conflict, "field_key", "").casefold()
    if "description" not in field_key and "material" not in field_key:
        return False
    if _competing_tariff_code_conflict_reason(line):
        return False
    evidence = line.classification_evidence
    if evidence is None:
        return False
    selected_digits = _digits(selected_code or "")
    source_codes = _source_codes_for_line(line)
    if source_codes and selected_digits and not any(
        _codes_share_prefix(source_code, selected_digits)
        for source_code in source_codes
    ):
        return False
    has_positive_primary_evidence = bool(evidence.primary_form_indicators or evidence.document_hs_codes)
    return has_positive_primary_evidence


def _conflict_is_tariff_code_conflict(conflict: object) -> bool:
    """Return whether a contradiction is specifically about tariff codes."""

    field_key = getattr(conflict, "field_key", "").casefold()
    return any(token in field_key for token in ("tariff", "taric", "hs_code", "cn_code", "document_hs_code"))


def _conflict_is_product_form_conflict(conflict: object) -> bool:
    """Return whether a contradiction belongs to product-form review."""

    field_key = getattr(conflict, "field_key", "").casefold()
    return any(token in field_key for token in ("product_form", "physical_form", "finished_article", "primary_form"))


def _can_advance(
    selected_code: str | None,
    actions: list[DeclarationClassificationReviewAction],
    decision: DeclarationClassificationDecision,
) -> bool:
    return (
        decision.status == DeclarationClassificationDecisionStatus.APPROVED
        and selected_code is not None
        and len(_digits(selected_code)) == 10
        and not any(action.blocking for action in actions)
    )


def _selected_candidate(candidates: list[DeclarationClassificationCandidate]) -> str | None:
    for candidate in candidates:
        if candidate.selected:
            return candidate.taric_code
    return candidates[0].taric_code if candidates else None


def _chapter_attribute_prompts(code: str | None) -> list[str]:
    if not code:
        return []
    try:
        match = AttributeSchemaRegistry().get_schema_for_chapter(code)
    except ValueError:
        return []
    prompts: list[str] = []
    for attribute in match.attribute_schema.attributes:
        if attribute.requirement not in {AttributeRequirement.REQUIRED, AttributeRequirement.CONDITIONAL}:
            continue
        prompts.append(f"{attribute.label}: {attribute.prompt}")
    return prompts


def _bti_references(result: ClassificationResult) -> list[str]:
    references: list[str] = []
    for decision in result.bti_references:
        label = decision.bti_reference
        if decision.issuing_country:
            label = f"{label} ({decision.issuing_country})"
        if decision.binding_status:
            label = f"{label} - {decision.binding_status.replace('_', ' ')}"
        references.append(label)
    return references


def _ecj_references(result: ClassificationResult) -> list[str]:
    references: list[str] = []
    for ruling in result.ecj_rulings:
        label = ruling.case_number
        if ruling.title:
            label = f"{label}: {ruling.title}"
        references.append(label)
    return references


def _codes_share_prefix(left: str, right: str) -> bool:
    left_digits = _digits(left)
    right_digits = _digits(right)
    if len(left_digits) < 4 or len(right_digits) < 4:
        return True
    prefix_length = min(len(left_digits), len(right_digits), 8)
    return left_digits[:prefix_length] == right_digits[:prefix_length]


def _source_codes_for_line(
    line: NormalizedDeclarationLine,
    *,
    include_review: bool = False,
) -> list[str]:
    codes: list[str] = []
    source_hs_code = classification_eligible_line_hs_code(line)
    if source_hs_code:
        codes.append(source_hs_code)
    if line.classification_evidence is not None:
        for document_code in line.classification_evidence.document_hs_codes:
            if not _document_code_can_feed_classification(
                document_code,
                include_review=include_review,
            ):
                continue
            codes.extend(_document_code_candidate_inputs(document_code))
    return list(dict.fromkeys(codes))


def _raw_document_codes_for_line(line: NormalizedDeclarationLine) -> list[str]:
    """Return raw normalized document codes, including national suffixes."""

    if line.classification_evidence is None:
        return []
    return list(
        dict.fromkeys(
            _digits(str(getattr(document_code, "normalized_code", "") or getattr(document_code, "code", "")))
            for document_code in line.classification_evidence.document_hs_codes
            if _digits(str(getattr(document_code, "normalized_code", "") or getattr(document_code, "code", "")))
            and _document_code_can_feed_classification(document_code, include_review=True)
        )
    )


def _document_code_candidate_inputs(document_code: object) -> list[str]:
    """Return safe candidate inputs for a document-supplied code."""

    prefixes = [
        _digits(str(prefix))
        for prefix in getattr(document_code, "candidate_prefixes", []) or []
        if _digits(str(prefix))
    ]
    if prefixes:
        return list(dict.fromkeys(prefixes))
    normalized_code = _digits(str(getattr(document_code, "normalized_code", "") or getattr(document_code, "code", "")))
    if len(normalized_code) > 10:
        return list(dict.fromkeys([normalized_code[:10], normalized_code[:8], normalized_code[:6], normalized_code[:4]]))
    return [normalized_code] if normalized_code else []


def _competing_tariff_code_conflict_reason(
    line: NormalizedDeclarationLine,
) -> str | None:
    """Return a blocking reason when source documents provide competing codes."""

    evidence = line.classification_evidence
    if evidence is None:
        return None
    source_codes = [
        document_code
        for document_code in evidence.document_hs_codes
        if document_code.normalized_code
        and _document_code_can_feed_classification(document_code, include_review=False)
    ]
    for left_index, left_code in enumerate(source_codes):
        for right_code in source_codes[left_index + 1 :]:
            if _codes_share_prefix(left_code.normalized_code, right_code.normalized_code):
                continue
            return (
                "Source documents contain competing HS/CN/TARIC codes "
                f"{left_code.normalized_code} ({left_code.source_document or left_code.document_type.value}) "
                f"and {right_code.normalized_code} ({right_code.source_document or right_code.document_type.value}); "
                "a reviewer must resolve the tariff conflict before filing."
            )
    return None


def _document_code_can_feed_classification(
    document_code: object,
    *,
    include_review: bool,
) -> bool:
    status = getattr(document_code, "shipment_match_status", "linked")
    usable_for = set(getattr(document_code, "usable_for", ["classification"]))
    evidence_strength = getattr(document_code, "evidence_strength", "corroborating")
    normalization_status = getattr(document_code, "normalization_status", "normalized")
    source_reliability = getattr(document_code, "source_reliability_for_field", "medium")
    document_type = getattr(document_code, "document_type", "")
    document_type_value = getattr(document_type, "value", document_type)
    if normalization_status != "normalized":
        return False
    if status == "unlinked" or evidence_strength == "audit_only":
        return False
    if "classification" not in usable_for:
        return False
    if not document_code_may_support_classification(document_code):
        if (
            document_type_value == "bill_of_lading"
            and include_review
            and status == "needs_review"
            and source_reliability == "low"
        ):
            return True
        return False
    return status != "needs_review" or include_review


def _physical_form_review_reason(
    line: NormalizedDeclarationLine,
    selected_code: str | None,
) -> str | None:
    evidence = line.classification_evidence
    if evidence is None:
        return None
    primary_linked = [
        indicator
        for indicator in evidence.primary_form_indicators
        if getattr(indicator, "shipment_match_status", "linked") == "linked"
        and "classification" in set(getattr(indicator, "usable_for", ["classification"]))
        and getattr(indicator, "evidence_strength", "corroborating") != "audit_only"
    ]
    finished_linked = [
        indicator
        for indicator in evidence.finished_article_indicators
        if getattr(indicator, "shipment_match_status", "linked") == "linked"
        and "classification" in set(getattr(indicator, "usable_for", ["classification"]))
        and getattr(indicator, "evidence_strength", "corroborating") != "audit_only"
    ]
    if primary_linked and finished_linked:
        return (
            "Matched documents contain both primary-form and finished-article "
            "physical-form indicators; a reviewer must resolve the presentation "
            "before filing."
        )
    selected_digits = _digits(selected_code or "")
    if selected_digits.startswith("3917") and primary_linked and not finished_linked:
        return (
            "The selected 3917 pipe/article candidate conflicts with linked "
            "primary-form evidence and no linked finished pipe dimensions, "
            "pieces, coils, bundles, or cut lengths are evidenced."
        )
    return None


def _join_codes(values: Iterable[object]) -> str:
    codes = [_digits(str(value)) for value in values if _digits(str(value))]
    return ",".join(dict.fromkeys(codes)) if codes else "(none)"


def _fold_text(values: Iterable[object]) -> str:
    """Return ASCII-folded case-insensitive text for evidence matching."""

    text = " ".join(str(value) for value in values if value)
    return (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )


def _format_decimal(value: object) -> str:
    text = str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def add_linked_packet_evidence(
    dossier: ClassificationEvidenceDossier, bundle: DocumentBundle, *,
    source_document: str, single_product: bool, source_document_id: str | None = None,
) -> None:
    """Carry linked typed source facts and attributed codes across the batch boundary.

    A shipment-level connection is insufficient to assign technical facts to one
    product in a multi-product packet. Review-only evidence is never promoted.
    """
    if not single_product:
        return
    from customs_assistant.batch.document_intelligence.legacy_link_migration import approved_item_linked_documents

    linked = approved_item_linked_documents(bundle, source_document=source_document,
                                           source_document_id=source_document_id)
    code_keys = {"goods.document_hs_code", "goods.hs_code", "goods.taric_code", "classification.taric_code"}
    technical = {"material", "composition", "material_family", "polymer_type", "product_form", "physical_form",
                 "intended_use", "grade_or_application", "density", "density_value", "specific_gravity"}
    for document, link in linked:
        restricted = ("classification" not in document.usable_for or "review_only" in document.usable_for
                      or "classification" not in link.usable_for or "review_only" in link.usable_for
                      or link.shipment_linkage != "primary_current_shipment" or bool(link.exclusion_reasons)
                      or ((document.triage_disagreement_scope or document.triage_needs_human_review)
                          and not document.reviewer_confirmed))
        for fact in document.facts:
            if not isinstance(fact.value, (str, int, float)) or not str(fact.value).strip():
                continue
            if fact.key in code_keys:
                code = _digits(str(fact.value))
                if len(code) in {4, 6, 8, 10} and not any(c.code == code and c.source_document == document.filename for c in dossier.candidate_codes):
                    dossier.candidate_codes.append(ClassificationEvidenceDossierCandidate(
                        code=code, source="document_supplied", source_document=document.filename,
                        usable_for=["review_only"] if restricted else ["classification"],
                        note="Attributed document proposal; not an authoritative classification.",
                        evidence_refs=fact.provenance,
                    ))
            field = fact.key.rsplit(".", 1)[-1]
            if field not in technical or restricted or fact.requires_confirmation:
                continue
            dossier.facts.append(ClassificationEvidenceDossierFact(
                fact_type=field, value=str(fact.value), source_document=document.filename,
                field_path=fact.key, confidence=fact.confidence,
                page_number=next((p.page_number for p in fact.provenance if p.page_number), None),
                usable_for=["classification"],
            ))
    dossier.product_profile = _product_profile(dossier)
    dossier.rendered_context = render_classification_evidence_dossier(dossier)


def _product_profile(dossier: ClassificationEvidenceDossier) -> ProductProfile:
    """Build deduplicated evidence without administrative narrative noise."""
    profile = ProductProfile()
    seen: set[str] = set()
    for fact in dossier.facts:
        if fact.fact_type in {
            "supplier",
            "sku",
            "other_document_reference",
            "document_reference",
            "other_document",
            "manufacturer",
            "reviewer_other",
            "reviewer_other_document",
        }:
            continue
        category = (
            "material_composition"
            if fact.fact_type
            in {"composition", "material", "material_family", "polymer", "polymer_type", "technical_analysis"}
            else "physical_form"
            if fact.fact_type in {"physical_form", "product_form", "processing_state", "primary_form", "finished_article"}
            else "function"
            if fact.fact_type in {"intended_use", "grade_or_application"}
            else "packaging"
            if fact.fact_type in {"packaging", "packaging_summary", "package_count", "package_type"}
            else "measurements"
            if fact.fact_type
            in {"quantity", "net_weight", "gross_weight", "density", "melt_flow", "melt_flow_rate", "specific_gravity"}
            else "product_description"
        )
        reference = identity([fact.fact_type, fact.value.casefold().strip(), fact.source_document, fact.field_path])[
            :20
        ]
        if reference in seen:
            continue
        seen.add(reference)
        admissibility = (
            "included"
            if "classification" in fact.usable_for and fact.shipment_match_status == "linked"
            else "review_required"
        )
        profile.facts.append(
            ProductFact(
                reference=reference,
                category=category,
                field=fact.fact_type,
                value=fact.value,
                source_document=fact.source_document,
                source_field=fact.field_path,
                page=fact.page_number,
                admissibility=admissibility,
            )
        )
    profile.document_codes = [
        DocumentCode(code=c.code, source_document=c.source_document, source=c.source) for c in dossier.candidate_codes
    ]
    for source in dict.fromkeys(f.source_document for f in profile.facts):
        facts = [f for f in profile.facts if f.source_document == source]
        included = [f.reference for f in facts if f.admissibility == "included"]
        profile.coverage.append(
            DocumentCoverage(
                source_document=source,
                status="included" if included else "awaiting_review",
                fact_refs=included,
                reason="" if included else "unresolved_source_authority_or_product_linkage",
                review_action="" if included else "Confirm source authority and product/lot linkage.",
            )
        )
    return profile
