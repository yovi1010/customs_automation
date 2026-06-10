"""Declaration classification reviewer workbench contracts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, Field

from customs_assistant.classification.attribute_schema import (
    AttributeRequirement,
    AttributeSchemaRegistry,
)
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine


class DeclarationClassificationDecisionStatus(StrEnum):
    """Reviewer decision status for a declaration classification line."""

    PENDING = "pending"
    APPROVED = "approved"
    NEEDS_INFO = "needs_info"
    REJECTED = "rejected"


class DeclarationClassificationCandidateSource(StrEnum):
    """Source of a candidate TARIC code shown to reviewers."""

    MODEL_PRIMARY = "model_primary"
    MODEL_ALTERNATIVE = "model_alternative"
    DOCUMENT_SUPPLIED = "document_supplied"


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
        selected: Whether this is the current selected candidate.
    """

    rank: int = Field(ge=1)
    taric_code: str
    description: str = ""
    source: DeclarationClassificationCandidateSource
    reasoning: str = ""
    hierarchy: DeclarationClassificationHierarchy = Field(default_factory=DeclarationClassificationHierarchy)
    selected: bool = False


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


async def classify_declaration_line(
    line: NormalizedDeclarationLine,
    *,
    classifier: DeclarationClassificationProvider | None = None,
    language: str = "en",
) -> DeclarationClassificationWorkbench:
    """Classify one normalized declaration line for reviewer approval.

    Args:
        line: Normalized declaration line.
        classifier: Optional async classifier provider. Defaults to TARICClassifier.
        language: Output language for classification.

    Returns:
        Declaration classification workbench state.
    """

    provider = classifier or TARICClassifier()
    result = await provider.classify(_item_from_line(line, language=language))
    return build_declaration_classification_workbench(line, result)


async def classify_declaration_lines(
    lines: list[NormalizedDeclarationLine],
    *,
    classifier: DeclarationClassificationProvider | None = None,
    language: str = "en",
) -> list[DeclarationClassificationWorkbench]:
    """Classify declaration lines concurrently for reviewer workbench use.

    Args:
        lines: Normalized declaration lines.
        classifier: Optional async classifier provider. Defaults to TARICClassifier.
        language: Output language for classification.

    Returns:
        Workbench states in the same order as the supplied lines.
    """

    provider = classifier or TARICClassifier()
    return await asyncio.gather(
        *(classify_declaration_line(line, classifier=provider, language=language) for line in lines)
    )


def build_declaration_classification_workbench(
    line: NormalizedDeclarationLine,
    result: ClassificationResult,
    *,
    decision: DeclarationClassificationDecision | None = None,
) -> DeclarationClassificationWorkbench:
    """Build reviewer workbench state from a classification result.

    Args:
        line: Normalized declaration line.
        result: Classification result.
        decision: Existing reviewer decision, if any.

    Returns:
        Workbench state with candidates, legal context, and review gates.
    """

    candidates = _candidates_for_result(line, result)
    decision_record = decision or DeclarationClassificationDecision()
    selected_code = decision_record.selected_taric_code or _selected_candidate(candidates)
    review_actions = _review_actions(line, result, candidates, decision_record)
    return DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        origin_country=line.origin_country,
        source_hs_code=line.hs_code,
        candidates=candidates,
        confidence=result.confidence,
        confidence_reasoning=result.confidence_reasoning,
        missing_classification_attributes=list(result.missing_classification_attributes),
        gir_reasoning=result.reasoning,
        legal_notes=list(result.legal_notes_used),
        bti_references=_bti_references(result),
        ecj_references=_ecj_references(result),
        chapter_attribute_prompts=_chapter_attribute_prompts(selected_code),
        clarification_required=result.needs_clarification,
        clarification_question=result.clarification_question,
        review_actions=review_actions,
        decision=decision_record,
        can_advance_to_taric_enrichment=_can_advance(selected_code, review_actions, decision_record),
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
        if action.action_id != "reviewer_decision_required"
    ]
    return workbench.model_copy(
        update={
            "decision": decision,
            "review_actions": actions,
            "can_advance_to_taric_enrichment": _can_advance(selected_digits, actions, decision),
        },
        deep=True,
    )


def _item_from_line(line: NormalizedDeclarationLine, *, language: str) -> Item:
    return Item(
        description=line.description,
        country_of_origin=line.origin_country,
        taric_code=line.hs_code,
        language=language,
        additional_context=_line_context(line),
    )


def _line_context(line: NormalizedDeclarationLine) -> str:
    parts = [
        f"Declaration line ID: {line.line_id}",
        f"SKU: {line.sku}" if line.sku else "",
        f"Quantity: {line.quantity:g} {line.unit or ''}".strip() if line.quantity is not None else "",
        f"Value: {line.value} {line.currency}".strip() if line.value else "",
        f"Supplier: {line.supplier}" if line.supplier else "",
        f"Source code: {line.hs_code}" if line.hs_code else "",
    ]
    references = [
        f"{reference.source_document}:{reference.field_path}"
        for reference in line.document_references[:3]
        if reference.source_document or reference.field_path
    ]
    if references:
        parts.append("Source references: " + ", ".join(references))
    return "; ".join(part for part in parts if part)


def _candidates_for_result(
    line: NormalizedDeclarationLine,
    result: ClassificationResult,
) -> list[DeclarationClassificationCandidate]:
    candidates: list[DeclarationClassificationCandidate] = []
    seen: set[str] = set()
    _append_candidate(
        candidates,
        seen,
        code=result.taric_code,
        description=result.description,
        source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
        reasoning=result.reasoning,
        selected=True,
    )
    for alternative in result.alternatives:
        _append_alternative_candidate(candidates, seen, alternative)
    if line.hs_code:
        _append_candidate(
            candidates,
            seen,
            code=line.hs_code,
            description="Source-document supplied HS/CN/TARIC code",
            source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
            reasoning="Code was extracted from declaration source documents or product master context.",
            selected=False,
        )
    return candidates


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
            selected=selected,
        )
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
    if not selected_code or len(_digits(selected_code)) != 10:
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
    if line.hs_code and selected_code and not _codes_share_prefix(line.hs_code, selected_code):
        actions.append(
            DeclarationClassificationReviewAction(
                action_id="source_code_mismatch",
                label="Resolve source-code mismatch",
                reason="The classified TARIC code does not align with the code extracted from source documents.",
            )
        )
    return actions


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


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
