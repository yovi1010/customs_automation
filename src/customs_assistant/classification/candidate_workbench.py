"""Typed side-by-side comparison workbench for classification candidates."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal  # noqa: TC003 - Pydantic resolves this annotation at runtime.
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.core.models import (
    BTIDecision,
    Citation,
    ClassificationResult,
    ClassificationWarning,
    ConfidenceLevel,
    ECJRuling,
    ReviewFieldKey,
    ReviewSeverity,
    TaricAdditionalCode,
    TaricMeasureRisk,
    TaricRiskCategory,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


class CandidateWorkbenchSource(StrEnum):
    """Source family for a classification candidate.

    Args:
        MODEL_PRIMARY: Candidate selected as the model's primary result.
        MODEL_ALTERNATIVE: Alternative candidate considered by the model.
        REVIEWER_SUPPLIED: Candidate added by a reviewer or upstream review surface.

    Returns:
        Stable source value for UI and audit contracts.

    Raises:
        ValueError: If a value outside the enum is supplied.
    """

    MODEL_PRIMARY = "model_primary"
    MODEL_ALTERNATIVE = "model_alternative"
    REVIEWER_SUPPLIED = "reviewer_supplied"


class CandidateConfirmationStatus(StrEnum):
    """Final confirmation state for the candidate workbench.

    Args:
        PENDING: No candidate has been confirmed.
        CONFIRMED: A reviewer confirmed one workbench candidate.

    Returns:
        Stable confirmation status for downstream state machines.

    Raises:
        ValueError: If a value outside the enum is supplied.
    """

    PENDING = "pending"
    CONFIRMED = "confirmed"


class CandidateHierarchy(BaseModel):
    """HS/CN/TARIC hierarchy derived from a candidate code.

    Args:
        chapter: Two-digit HS chapter.
        heading: Four-digit HS heading.
        subheading: Six-digit HS subheading.
        cn_code: Eight-digit Combined Nomenclature code.
        taric_code: Ten-digit TARIC code.

    Returns:
        A validated hierarchy record.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    chapter: str | None = None
    heading: str | None = None
    subheading: str | None = None
    cn_code: str | None = None
    taric_code: str | None = None


class CandidateDutySnapshot(BaseModel):
    """Duty-rate evidence shown beside one classification candidate.

    Args:
        duty_rate: Ad valorem duty rate percentage, when available.
        duty_expression: Raw duty expression for specific or compound duties.
        rate_basis: Rate basis such as MFN, preferential, quota, or unknown.
        source: Citation for the duty-rate source.
        notes: Reviewer-facing duty notes.

    Returns:
        A validated duty snapshot.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    duty_rate: Decimal | None = None
    duty_expression: str | None = None
    rate_basis: str = "unknown"
    source: Citation | None = None
    notes: list[str] = Field(default_factory=list)


class CandidateRegulatoryExposure(BaseModel):
    """Regulatory exposure summary derived from TARIC measure risks.

    Args:
        risk_count: Number of structured TARIC measure risks surfaced.
        categories: Stable risk buckets represented by the candidate.
        highest_severity: Highest reviewer-facing severity across risks.
        review_fields: Declaration review fields required by the risks.
        blocking: Whether any risk blocks confirmation without review.
        summary: Compact reviewer-facing exposure summary.
        risks: Structured TARIC risks behind the summary.
        additional_codes: Separate TARIC additional codes surfaced by the risks.

    Returns:
        A validated exposure summary.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    risk_count: int = 0
    categories: list[TaricRiskCategory] = Field(default_factory=list)
    highest_severity: ReviewSeverity = "info"
    review_fields: list[ReviewFieldKey] = Field(default_factory=list)
    blocking: bool = False
    summary: str = "No regulatory exposure surfaced."
    risks: list[TaricMeasureRisk] = Field(default_factory=list)
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)


class CandidateEvidenceContext(BaseModel):
    """Optional deterministic context overlaid onto a workbench candidate.

    Args:
        taric_code: Candidate code this context applies to.
        legal_notes: Legal notes supporting the candidate.
        cn_notes: CN explanatory notes supporting the candidate.
        bti_references: BTI decisions supporting or contrasting the candidate.
        ecj_references: ECJ rulings supporting or contrasting the candidate.
        citations: Additional typed citations.
        duty: Duty-rate snapshot for the candidate.
        measure_risks: TARIC measure risks for regulatory exposure.
        gir_reasoning: Candidate-specific GIR reasoning.

    Returns:
        A validated candidate evidence context.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    taric_code: str
    legal_notes: list[str] = Field(default_factory=list)
    cn_notes: list[str] = Field(default_factory=list)
    bti_references: list[BTIDecision] = Field(default_factory=list)
    ecj_references: list[ECJRuling] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    duty: CandidateDutySnapshot | None = None
    measure_risks: list[TaricMeasureRisk] = Field(default_factory=list)
    gir_reasoning: str = ""


class CandidateComparison(BaseModel):
    """Side-by-side classification candidate row.

    Args:
        rank: Candidate rank starting at one.
        taric_code: Normalized candidate code digits.
        taric_code_formatted: TARIC code formatted as XXXX.XX.XX.XX when possible.
        description: Candidate nomenclature description.
        source: Source family for the candidate.
        confidence: Classification confidence carried from the primary result.
        hierarchy: Derived HS/CN/TARIC hierarchy.
        gir_reasoning: GIR reasoning for selecting or rejecting the candidate.
        rejection_reason: Model or reviewer reason this candidate was not primary.
        legal_notes: Legal notes supporting the candidate.
        cn_notes: CN explanatory notes supporting the candidate.
        bti_references: BTI decisions surfaced for the candidate.
        ecj_references: ECJ rulings surfaced for the candidate.
        citations: Additional typed citations.
        duty: Duty-rate evidence for the candidate.
        regulatory_exposure: Regulatory exposure summary for the candidate.
        validation_status: Deterministic validation status for the candidate.
        validation_reasons: Deterministic validation reasons for audit/review.
        selected: Whether the candidate is currently selected for confirmation.

    Returns:
        A validated candidate comparison row.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    rank: int = Field(ge=1)
    taric_code: str
    taric_code_formatted: str = ""
    description: str = ""
    source: CandidateWorkbenchSource
    confidence: ConfidenceLevel | None = None
    hierarchy: CandidateHierarchy = Field(default_factory=CandidateHierarchy)
    gir_reasoning: str = ""
    rejection_reason: str = ""
    legal_notes: list[str] = Field(default_factory=list)
    cn_notes: list[str] = Field(default_factory=list)
    bti_references: list[BTIDecision] = Field(default_factory=list)
    ecj_references: list[ECJRuling] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    duty: CandidateDutySnapshot | None = None
    regulatory_exposure: CandidateRegulatoryExposure = Field(default_factory=CandidateRegulatoryExposure)
    validation_status: str = "not_checked"
    validation_reasons: list[str] = Field(default_factory=list)
    selected: bool = False


class CandidateConfirmation(BaseModel):
    """Final reviewer confirmation for a classification candidate.

    Args:
        status: Confirmation status.
        selected_taric_code: Confirmed candidate code.
        reviewer: Reviewer identity or role label.
        notes: Reviewer-facing notes.
        confirmed_at: Confirmation timestamp.

    Returns:
        A validated confirmation record.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    status: CandidateConfirmationStatus = CandidateConfirmationStatus.PENDING
    selected_taric_code: str | None = None
    reviewer: str | None = None
    notes: str = ""
    confirmed_at: datetime | None = None


class ClassificationCandidateWorkbench(BaseModel):
    """Typed candidate comparison workbench before final classification confirmation.

    Args:
        product_description: Product description being classified.
        primary_taric_code: Primary model candidate code.
        candidates: Side-by-side candidate comparisons.
        confidence: Primary result confidence.
        confidence_reasoning: Why the primary confidence was assigned.
        missing_classification_attributes: Specific product facts missing or ambiguous for confidence.
        clarification_required: Whether classification still needs clarification.
        clarification_question: Question to answer before confirmation.
        legal_notes: Legal notes surfaced by the primary result.
        cn_notes: CN notes surfaced across candidate contexts.
        confirmation: Final reviewer confirmation state.
        requires_final_confirmation: Whether downstream flow must wait for confirmation.

    Returns:
        A validated comparison workbench.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    product_description: str = ""
    primary_taric_code: str = ""
    candidates: list[CandidateComparison] = Field(default_factory=list)
    confidence: ConfidenceLevel = ConfidenceLevel.LOW
    confidence_reasoning: str | None = None
    missing_classification_attributes: list[str] = Field(default_factory=list)
    clarification_required: bool = False
    clarification_question: str | None = None
    legal_notes: list[str] = Field(default_factory=list)
    cn_notes: list[str] = Field(default_factory=list)
    warnings: list[ClassificationWarning] = Field(default_factory=list)
    confirmation: CandidateConfirmation = Field(default_factory=CandidateConfirmation)
    requires_final_confirmation: bool = True

    @property
    def confirmed_candidate(self) -> CandidateComparison | None:
        """Return the confirmed candidate row, if any.

        Returns:
            Confirmed candidate comparison or None.

        Raises:
            None.
        """

        selected_code = self.confirmation.selected_taric_code
        if self.confirmation.status is not CandidateConfirmationStatus.CONFIRMED or not selected_code:
            return None
        for candidate in self.candidates:
            if candidate.taric_code == selected_code:
                return candidate
        return None


def build_candidate_workbench(
    result: ClassificationResult,
    *,
    product_description: str = "",
    candidate_contexts: list[CandidateEvidenceContext] | None = None,
    reviewer_candidates: list[CandidateEvidenceContext] | None = None,
    max_candidates: int = 5,
) -> ClassificationCandidateWorkbench:
    """Build a deterministic comparison workbench from classification outputs.

    Args:
        result: Classification result containing primary and alternative candidates.
        product_description: Product description displayed above the comparison.
        candidate_contexts: Optional per-code legal, duty, citation, and risk context.
        reviewer_candidates: Optional reviewer-supplied candidates to append.
        max_candidates: Maximum number of candidate rows to include.

    Returns:
        Typed classification candidate workbench.

    Raises:
        ValueError: If max_candidates is less than one.
    """

    if max_candidates < 1:
        raise ValueError("max_candidates must be at least 1")

    contexts = _context_map(candidate_contexts or [])
    validations = _validation_map(result)
    reviewer_contexts = reviewer_candidates or []
    comparisons: list[CandidateComparison] = []
    seen: set[str] = set()

    _append_candidate(
        comparisons,
        seen,
        result=result,
        code=result.taric_code,
        description=result.description,
        source=CandidateWorkbenchSource.MODEL_PRIMARY,
        confidence=result.confidence,
        gir_reasoning=result.reasoning,
        rejection_reason="",
        context=contexts.get(_digits(result.taric_code)),
        validation=validations.get(_digits(result.taric_code)),
        selected=True,
        max_candidates=max_candidates,
    )
    for alternative in result.alternatives:
        _append_candidate(
            comparisons,
            seen,
            result=result,
            code=alternative.code,
            description=alternative.description,
            source=CandidateWorkbenchSource.MODEL_ALTERNATIVE,
            confidence=None,
            gir_reasoning="",
            rejection_reason=alternative.reason_rejected,
            context=contexts.get(_digits(alternative.code)),
            validation=validations.get(_digits(alternative.code)),
            selected=False,
            max_candidates=max_candidates,
        )
    for context in reviewer_contexts:
        _append_candidate(
            comparisons,
            seen,
            result=result,
            code=context.taric_code,
            description="Reviewer-supplied candidate",
            source=CandidateWorkbenchSource.REVIEWER_SUPPLIED,
            confidence=None,
            gir_reasoning="",
            rejection_reason="",
            context=context,
            validation=validations.get(_digits(context.taric_code)),
            selected=False,
            max_candidates=max_candidates,
        )

    primary_code = _digits(result.taric_code)
    return ClassificationCandidateWorkbench(
        product_description=product_description,
        primary_taric_code=primary_code,
        candidates=comparisons,
        confidence=result.confidence,
        confidence_reasoning=result.confidence_reasoning,
        missing_classification_attributes=list(result.missing_classification_attributes),
        clarification_required=result.needs_clarification,
        clarification_question=result.clarification_question,
        legal_notes=list(result.legal_notes_used),
        cn_notes=_unique_note_set(candidate.cn_notes for candidate in comparisons),
        warnings=list(result.classification_warnings),
        requires_final_confirmation=True,
    )


def confirm_candidate(
    workbench: ClassificationCandidateWorkbench,
    *,
    selected_taric_code: str,
    reviewer: str,
    notes: str = "",
) -> ClassificationCandidateWorkbench:
    """Return a workbench copy with a final candidate confirmation.

    Args:
        workbench: Existing candidate workbench.
        selected_taric_code: Candidate code selected by the reviewer.
        reviewer: Reviewer identity or role label.
        notes: Optional reviewer notes.

    Returns:
        Updated workbench with confirmation state and selected candidate flags.

    Raises:
        ValueError: If selected_taric_code is not a 10-digit workbench candidate.
    """

    selected_digits = _digits(selected_taric_code)
    candidate_codes = {candidate.taric_code for candidate in workbench.candidates}
    if len(selected_digits) != 10 or selected_digits not in candidate_codes:
        raise ValueError("selected_taric_code must be a 10-digit workbench candidate")

    candidates = [
        candidate.model_copy(update={"selected": candidate.taric_code == selected_digits}, deep=True)
        for candidate in workbench.candidates
    ]
    return workbench.model_copy(
        update={
            "candidates": candidates,
            "confirmation": CandidateConfirmation(
                status=CandidateConfirmationStatus.CONFIRMED,
                selected_taric_code=selected_digits,
                reviewer=reviewer,
                notes=notes,
                confirmed_at=datetime.now(UTC),
            ),
            "requires_final_confirmation": False,
        },
        deep=True,
    )


def summarize_regulatory_exposure(
    measure_risks: list[TaricMeasureRisk],
) -> CandidateRegulatoryExposure:
    """Summarize TARIC risks for side-by-side candidate comparison.

    Args:
        measure_risks: Structured TARIC measure risks for one candidate.

    Returns:
        Regulatory exposure summary.

    Raises:
        pydantic.ValidationError: If summary fields cannot be validated.
    """

    categories: list[TaricRiskCategory] = []
    review_fields: list[ReviewFieldKey] = []
    highest_severity: ReviewSeverity = "info"
    blocking = False
    additional_codes: list[TaricAdditionalCode] = []
    seen_additional_codes: set[tuple[str, str]] = set()
    for risk in measure_risks:
        if risk.risk_category not in categories:
            categories.append(risk.risk_category)
        for field in risk.review_fields:
            if field not in review_fields:
                review_fields.append(field)
        highest_severity = _higher_severity(highest_severity, risk.severity)
        blocking = blocking or risk.severity == "blocked"
        for additional_code in _additional_codes_for_risk(risk):
            key = (additional_code.code, str(additional_code.measure_id or ""))
            if key in seen_additional_codes:
                continue
            seen_additional_codes.add(key)
            additional_codes.append(additional_code)

    return CandidateRegulatoryExposure(
        risk_count=len(measure_risks),
        categories=categories,
        highest_severity=highest_severity,
        review_fields=review_fields,
        blocking=blocking,
        summary=_exposure_summary(categories, highest_severity, len(measure_risks)),
        risks=list(measure_risks),
        additional_codes=additional_codes,
    )


def _append_candidate(
    candidates: list[CandidateComparison],
    seen: set[str],
    *,
    result: ClassificationResult,
    code: str,
    description: str,
    source: CandidateWorkbenchSource,
    confidence: ConfidenceLevel | None,
    gir_reasoning: str,
    rejection_reason: str,
    context: CandidateEvidenceContext | None,
    validation: dict[str, object] | None,
    selected: bool,
    max_candidates: int,
) -> None:
    if len(candidates) >= max_candidates:
        return
    digits = _digits(code)
    if not digits or digits in seen:
        return

    seen.add(digits)
    effective_gir_reasoning = context.gir_reasoning if context and context.gir_reasoning else gir_reasoning
    effective_legal_notes = context.legal_notes if context and context.legal_notes else []
    bti_references = context.bti_references if context else []
    ecj_references = context.ecj_references if context else []
    measure_risks = context.measure_risks if context else []
    citations = context.citations if context else []
    if source is CandidateWorkbenchSource.MODEL_PRIMARY:
        effective_legal_notes = effective_legal_notes or list(result.legal_notes_used)
        bti_references = bti_references or list(result.bti_references)
        ecj_references = ecj_references or list(result.ecj_rulings)
        measure_risks = measure_risks or list(result.measure_risks)
    validation_reasons_raw = validation.get("reasons", []) if validation else []
    validation_reasons = [
        str(reason)
        for reason in validation_reasons_raw
        if str(reason).strip()
    ] if isinstance(validation_reasons_raw, list) else []
    validation_status = "not_checked"
    if validation:
        validation_status = "passed" if bool(validation.get("passed", False)) else "blocked"

    candidates.append(
        CandidateComparison(
            rank=len(candidates) + 1,
            taric_code=digits,
            taric_code_formatted=_format_code(digits),
            description=description,
            source=source,
            confidence=confidence,
            hierarchy=_hierarchy(digits),
            gir_reasoning=effective_gir_reasoning,
            rejection_reason=rejection_reason,
            legal_notes=list(effective_legal_notes),
            cn_notes=list(context.cn_notes) if context else [],
            bti_references=list(bti_references),
            ecj_references=list(ecj_references),
            citations=list(citations),
            duty=context.duty if context else None,
            regulatory_exposure=summarize_regulatory_exposure(list(measure_risks)),
            validation_status=validation_status,
            validation_reasons=validation_reasons,
            selected=selected,
        )
    )


def _context_map(contexts: list[CandidateEvidenceContext]) -> dict[str, CandidateEvidenceContext]:
    return {_digits(context.taric_code): context for context in contexts if _digits(context.taric_code)}


def _validation_map(result: ClassificationResult) -> dict[str, dict[str, object]]:
    summary = result.candidate_validation_summary or {}
    raw_candidates = summary.get("candidates") if isinstance(summary, dict) else None
    if not isinstance(raw_candidates, list):
        return {}
    validations: dict[str, dict[str, object]] = {}
    for raw_candidate in raw_candidates:
        if not isinstance(raw_candidate, dict):
            continue
        code = _digits(str(raw_candidate.get("taric_code", "")))
        if code:
            validations[code] = raw_candidate
    return validations


def _hierarchy(code: str) -> CandidateHierarchy:
    return CandidateHierarchy(
        chapter=code[:2] if len(code) >= 2 else None,
        heading=code[:4] if len(code) >= 4 else None,
        subheading=code[:6] if len(code) >= 6 else None,
        cn_code=code[:8] if len(code) >= 8 else None,
        taric_code=code[:10] if len(code) >= 10 else None,
    )


def _format_code(code: str) -> str:
    if len(code) >= 10:
        return f"{code[:4]}.{code[4:6]}.{code[6:8]}.{code[8:10]}"
    if len(code) >= 8:
        return f"{code[:4]}.{code[4:6]}.{code[6:8]}"
    if len(code) >= 6:
        return f"{code[:4]}.{code[4:6]}"
    return code


def _unique_note_set(note_groups: Iterable[Iterable[str]]) -> list[str]:
    notes: list[str] = []
    for group in note_groups:
        for note in group:
            if note and note not in notes:
                notes.append(note)
    return notes


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


_SEVERITY_RANK: dict[ReviewSeverity, int] = {
    "info": 0,
    "warning": 1,
    "review_required": 2,
    "blocked": 3,
}


def _higher_severity(left: ReviewSeverity, right: ReviewSeverity) -> ReviewSeverity:
    return right if _SEVERITY_RANK[right] > _SEVERITY_RANK[left] else left


def _exposure_summary(
    categories: list[TaricRiskCategory],
    highest_severity: ReviewSeverity,
    risk_count: int,
) -> str:
    if risk_count == 0:
        return "No regulatory exposure surfaced."
    category_text = ", ".join(category.replace("_", "/") for category in categories)
    return f"{risk_count} regulatory exposure(s): {category_text}. Highest severity: {highest_severity}."


def _additional_codes_for_risk(risk: TaricMeasureRisk) -> list[TaricAdditionalCode]:
    if risk.additional_codes:
        return list(risk.additional_codes)
    requirement = risk.additional_code
    if requirement is None or not requirement.additional_code:
        return []
    try:
        return [
            TaricAdditionalCode(
                code=requirement.additional_code,
                type="add_cvd" if risk.risk_category == "add_cvd" else "other",
                measure_id=risk.measure_type_id,
                description=requirement.description or "",
                required=requirement.required,
                source_citation=requirement.citation,
            )
        ]
    except ValueError:
        return []
