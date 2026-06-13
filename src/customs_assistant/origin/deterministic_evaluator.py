"""Deterministic evaluator for common preferential origin PSR forms.

The evaluator is intentionally standalone: it consumes structured facts and
product-specific rule text, then returns a typed audit trail without invoking an
LLM or crossing into classification, valuation, declaration, or UI modules.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from customs_assistant.origin.rules_data import (
    CumulationType,
    format_tolerance_rule_text,
    get_agreement_rules,
)


class MaterialOriginStatus(StrEnum):
    """Origin status for a material used in the finished product.

    Args:
        ORIGINATING: Material already qualifies as originating.
        NON_ORIGINATING: Material must satisfy the product-specific rule.
        CUMULATED: Material may be treated as originating if cumulation is valid.
    """

    ORIGINATING = "originating"
    NON_ORIGINATING = "non_originating"
    CUMULATED = "cumulated"


class PsrCriterionType(StrEnum):
    """Supported deterministic product-specific rule criterion types.

    Args:
        WHOLLY_OBTAINED: Wholly obtained or entirely produced goods.
        CC: Change of chapter.
        CTH: Change of tariff heading.
        CTSH: Change of tariff subheading.
        MAX_NOM: Maximum non-originating material threshold.
        VALUE_ADDED: Minimum originating or regional value content threshold.
        SPECIFIC_PROCESS: Specific manufacturing or processing requirement.
        TEXTILE_PROCESS: Textile-specific process requirement.
        TOLERANCE: De minimis or simple tolerance rescue check.
        CUMULATION: Cumulation eligibility check.
        INSUFFICIENT_OPERATIONS: Insufficient operations disqualification check.
        UNSUPPORTED: Rule text could not be parsed into a supported form.
    """

    WHOLLY_OBTAINED = "wholly_obtained"
    CC = "cc"
    CTH = "cth"
    CTSH = "ctsh"
    MAX_NOM = "max_non_originating_materials"
    VALUE_ADDED = "value_added"
    SPECIFIC_PROCESS = "specific_process"
    TEXTILE_PROCESS = "textile_process"
    TOLERANCE = "tolerance"
    CUMULATION = "cumulation"
    INSUFFICIENT_OPERATIONS = "insufficient_operations"
    UNSUPPORTED = "unsupported"


class CriterionEvaluationStatus(StrEnum):
    """Status for one deterministic criterion check.

    Args:
        PASSED: The criterion is satisfied on the supplied facts.
        FAILED: The criterion is not satisfied on the supplied facts.
        REQUIRES_MORE_INFO: A deterministic answer needs more structured facts.
        NOT_APPLICABLE: The criterion was considered but did not apply.
    """

    PASSED = "passed"
    FAILED = "failed"
    REQUIRES_MORE_INFO = "requires_more_info"
    NOT_APPLICABLE = "not_applicable"


class DeterministicOriginStatus(StrEnum):
    """Overall deterministic origin outcome.

    Args:
        LIKELY_QUALIFIES: At least one supported PSR alternative is satisfied.
        LIKELY_DOES_NOT_QUALIFY: Supported PSR alternatives are deterministically failed.
        REQUIRES_MORE_INFO: More structured facts are required for a deterministic answer.
        UNSUPPORTED_RULE: The PSR text is outside this evaluator's deterministic scope.
    """

    LIKELY_QUALIFIES = "likely_qualifies"
    LIKELY_DOES_NOT_QUALIFY = "likely_does_not_qualify"
    REQUIRES_MORE_INFO = "requires_more_info"
    UNSUPPORTED_RULE = "unsupported_rule"


class OriginMaterial(BaseModel):
    """Structured material or component fact used by the evaluator.

    Args:
        hs_code: HS/CN code for the material or component.
        description: Human-readable material description.
        value: Material value in the same currency/basis as product_value.
        weight_kg: Material weight in kilograms.
        origin_country: Country claimed for the material.
        origin_status: Whether the material is originating, non-originating, or cumulated.
    """

    hs_code: str | None = None
    description: str = ""
    value: Decimal | None = Field(default=None, ge=Decimal("0"))
    weight_kg: Decimal | None = Field(default=None, ge=Decimal("0"))
    origin_country: str | None = None
    origin_status: MaterialOriginStatus = MaterialOriginStatus.NON_ORIGINATING

    @field_validator("hs_code")
    @classmethod
    def _normalize_hs_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        digits = _digits_only(value)
        return digits or None


class CumulationClaim(BaseModel):
    """Structured facts for materials claimed through cumulation.

    Args:
        applied: Whether the declarant intends to use cumulation.
        cumulation_type: Type of cumulation being claimed.
        supplier_declarations_available: Whether supporting supplier declarations are available.
        partner_origin_proof_available: Whether proof of origin from the cumulating partner is available.
        pem_rule_compatibility_confirmed: Whether PEM diagonal rule compatibility has been confirmed.
        long_term_supplier_declaration_available: Whether a long-term supplier declaration is available.
        repeated_supplies: Whether the claim covers repeated supplies from the same supplier.
        allowed_countries: Optional explicit list of cumulation partners.
        notes: Reviewer-facing note about the cumulation claim.
    """

    applied: bool = False
    cumulation_type: CumulationType | None = None
    supplier_declarations_available: bool = False
    partner_origin_proof_available: bool | None = None
    pem_rule_compatibility_confirmed: bool | None = None
    long_term_supplier_declaration_available: bool | None = None
    repeated_supplies: bool = False
    allowed_countries: list[str] = Field(default_factory=list)
    notes: str = ""


class ApplicableTolerance(BaseModel):
    """Tolerance threshold selected for the finished product.

    Args:
        percent: Tolerance percentage.
        basis: Calculation basis for the tolerance.
        source: Source of the threshold, such as an agreement slug or explicit request value.
        notes: Human-readable regulatory note.
        rule_text: Raw tolerance rule text or normalized agreement text used for audit.
        restriction: Additional agreement restriction for applying the tolerance.
    """

    percent: Decimal = Field(ge=Decimal("0"))
    basis: Literal["value_exw", "weight"]
    source: str
    notes: str = ""
    rule_text: str = ""
    restriction: Literal["none", "same_heading_only"] = "none"


class ParsedPsrCondition(BaseModel):
    """Single parsed condition inside a PSR alternative.

    Args:
        criterion_type: Deterministic criterion type.
        raw_text: Rule segment that produced the condition.
        threshold_percent: Percentage threshold, when applicable.
        required_terms: Processing terms required by specific-process rules.
        excluded_headings: Headings or product-heading exclusions present in
            tariff-shift text that require manual review until implemented.
    """

    criterion_type: PsrCriterionType
    raw_text: str
    threshold_percent: Decimal | None = None
    required_terms: list[str] = Field(default_factory=list)
    excluded_headings: list[str] = Field(default_factory=list)


class ParsedPsrAlternative(BaseModel):
    """Parsed PSR alternative made of one or more conditions.

    Args:
        alternative_index: One-based alternative index in the PSR text.
        raw_text: Raw alternative text.
        conditions: Conditions that must all be satisfied for this alternative.
    """

    alternative_index: int
    raw_text: str
    conditions: list[ParsedPsrCondition] = Field(default_factory=list)


class CriterionEvaluation(BaseModel):
    """Typed audit entry for one criterion check.

    Args:
        criterion_type: Criterion that was evaluated.
        status: Deterministic status for the criterion.
        passed: Boolean pass/fail value, or None when more information is needed.
        alternative_index: PSR alternative index, if applicable.
        explanation: User-visible explanation of the result.
        rule_text: Raw PSR or tolerance text that was evaluated.
        reason_code: Stable machine-readable reason for review or failure.
        missing_information: Structured facts needed to complete the check.
        failed_materials: Materials that caused a criterion failure.
        warnings: Non-blocking caveats for the criterion.
    """

    criterion_type: PsrCriterionType
    status: CriterionEvaluationStatus
    passed: bool | None = None
    alternative_index: int | None = None
    explanation: str = ""
    rule_text: str = ""
    reason_code: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    failed_materials: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DeterministicOriginEvaluationRequest(BaseModel):
    """Input contract for deterministic preferential-origin PSR evaluation.

    Args:
        hs_code: Finished product HS/CN/TARIC code.
        rule_text: Product-specific rule text to evaluate.
        agreement_slug: Optional agreement slug for tolerance/cumulation defaults.
        agreement_name: Optional human-readable agreement name.
        product_value: Finished product value, usually EXW unless value_basis says otherwise.
        value_basis: Value basis used for product_value and material values.
        total_weight_kg: Finished product net weight for weight-based tolerance checks.
        materials: Structured material/component facts.
        manufacturing_operations: Operations carried out on the finished product.
        bom_complete: Whether the material list is complete for deterministic checks.
        is_wholly_obtained: Whether the finished product is wholly obtained.
        tolerance_percent: Optional explicit tolerance threshold override.
        tolerance_basis: Optional explicit tolerance basis override.
        cumulation: Optional cumulation claim for cumulated materials.
    """

    hs_code: str
    rule_text: str
    agreement_slug: str | None = None
    agreement_name: str = ""
    product_value: Decimal | None = Field(default=None, ge=Decimal("0"))
    value_basis: Literal["exw", "fob", "unknown"] = "exw"
    total_weight_kg: Decimal | None = Field(default=None, ge=Decimal("0"))
    materials: list[OriginMaterial] = Field(default_factory=list)
    manufacturing_operations: list[str] = Field(default_factory=list)
    bom_complete: bool = True
    is_wholly_obtained: bool | None = None
    tolerance_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    tolerance_basis: Literal["value_exw", "weight"] | None = None
    cumulation: CumulationClaim | None = None

    @field_validator("hs_code")
    @classmethod
    def _normalize_product_hs_code(cls, value: str) -> str:
        digits = _digits_only(value)
        if len(digits) < 2:
            msg = "hs_code must contain at least a two-digit HS chapter"
            raise ValueError(msg)
        return digits

    @field_validator("rule_text")
    @classmethod
    def _validate_rule_text(cls, value: str) -> str:
        cleaned = _collapse_spaces(value)
        if not cleaned:
            msg = "rule_text must not be empty"
            raise ValueError(msg)
        return cleaned


class DeterministicOriginEvaluationResult(BaseModel):
    """Output contract for deterministic preferential-origin PSR evaluation.

    Args:
        status: Overall deterministic outcome.
        hs_code: Finished product HS code.
        agreement_slug: Agreement slug used for defaults, if any.
        rule_text: Product-specific rule text evaluated.
        parsed_alternatives: Parsed PSR alternatives used by the evaluator.
        criterion_results: Ordered audit trail for deterministic checks.
        selected_criterion: Criterion that determined qualification, if any.
        explanation: Concise user-visible result explanation.
        missing_information: Deduplicated missing facts.
        warnings: Deduplicated caveats.
        non_originating_value: Non-originating value counted after cumulation.
        non_originating_value_percent: Non-originating value as a product-value percentage.
        tolerance_applied: Whether simple tolerance changed the outcome.
        cumulation_applied: Whether valid cumulation changed material treatment.
    """

    status: DeterministicOriginStatus
    hs_code: str
    agreement_slug: str | None = None
    rule_text: str
    parsed_alternatives: list[ParsedPsrAlternative] = Field(default_factory=list)
    criterion_results: list[CriterionEvaluation] = Field(default_factory=list)
    selected_criterion: PsrCriterionType | None = None
    explanation: str = ""
    missing_information: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    non_originating_value: Decimal | None = None
    non_originating_value_percent: Decimal | None = None
    tolerance_applied: bool = False
    cumulation_applied: bool = False


class _CriterionOutcome(BaseModel):
    """Internal criterion result plus material objects needed for tolerance."""

    evaluation: CriterionEvaluation
    failed_materials: list[OriginMaterial] = Field(default_factory=list)


class _MaterialScope(BaseModel):
    """Internal material classification after cumulation checks."""

    non_originating_materials: list[OriginMaterial] = Field(default_factory=list)
    cumulation_evaluation: CriterionEvaluation | None = None
    cumulation_applied: bool = False
    missing_information: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class _AlternativeOutcome(BaseModel):
    """Internal outcome for one PSR alternative."""

    status: DeterministicOriginStatus
    criterion_results: list[CriterionEvaluation] = Field(default_factory=list)
    selected_criterion: PsrCriterionType | None = None
    tolerance_applied: bool = False


_PERCENT = Decimal("100")
_PERCENT_QUANT = Decimal("0.01")
_BOUNDARY_REVIEW_PERCENT_POINTS = Decimal("0.5")
_THRESHOLD_BOUNDARY_REASON = "threshold_boundary_manual_review"
_TEXTILE_WEIGHT_TOLERANCE_REASON = "textile_chapter_requires_weight_tolerance"
_AGRI_HEADING_INFO_REASON = "agricultural_tolerance_requires_heading_details"
_AGRI_PROCESS_INFO_REASON = "agricultural_tolerance_requires_process_details"
_AGRI_SAME_HEADING_REASON = "agricultural_tolerance_same_heading_only"
_AGRI_AGREEMENT_RULE_REASON = "agricultural_tolerance_requires_agreement_rule"
_EXW_VALUE_BASIS_REASON = "exw_value_basis_required"
_NO_TOLERANCE_MATERIALS_REASON = "tolerance_requires_non_conforming_materials"
_TARIFF_SHIFT_TYPES = {
    PsrCriterionType.CC,
    PsrCriterionType.CTH,
    PsrCriterionType.CTSH,
}
_TOLERANCE_ELIGIBLE_TYPES = {
    PsrCriterionType.CC,
    PsrCriterionType.CTH,
    PsrCriterionType.CTSH,
    PsrCriterionType.SPECIFIC_PROCESS,
    PsrCriterionType.TEXTILE_PROCESS,
}
_MAX_NOM_PATTERN = re.compile(
    r"(?:\bmax\s*nom\b|\bmaximum\s+(?:value\s+of\s+)?non[-\s]?originating\s+materials\b|"
    r"\bnon[-\s]?originating\s+materials\s+(?:does\s+)?not\s+exceed\b|"
    r"\bvalue\s+of\s+non[-\s]?originating\s+materials\s+(?:does\s+)?not\s+exceed\b)"
    r"[^0-9]{0,80}(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
_VALUE_ADDED_PATTERN = re.compile(
    r"(?:\brvc\b|\bregional\s+value\s+content\b|\bvalue\s+added\b|\blocal\s+value\s+content\b)"
    r"[^0-9]{0,80}(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
_EXPLICIT_TOLERANCE_PATTERN = re.compile(
    r"(?:\btolerance\b|\bde\s*minimis\b)[^0-9]{0,80}(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
_COUNTRY_ALIASES = {
    "gb": "unitedkingdom",
    "uk": "unitedkingdom",
    "greatbritain": "unitedkingdom",
    "unitedkingdom": "unitedkingdom",
    "eu": "eu",
    "europeanunion": "eu",
}
_INSUFFICIENT_OPERATION_PATTERNS = (
    "simple assembly",
    "assembly of parts",
    "repack",
    "packaging",
    "packing",
    "sorting",
    "classifying",
    "matching",
    "washing",
    "cleaning",
    "sifting",
    "screening",
    "placing in bottles",
    "placing in cans",
    "labelling",
    "labeling",
    "affixing",
    "marking",
    "simple mixing",
    "preserving",
    "drying",
    "chilling",
    "freezing",
    "slaughter",
    "cutting up",
)
_SPECIFIC_PROCESS_TERMS = (
    "yarn",
    "fibre",
    "fiber",
    "fabric",
    "weaving",
    "woven",
    "knitting",
    "knitted",
    "spinning",
    "dyeing",
    "printing",
    "sewing",
    "cutting",
    "chemical reaction",
    "forging",
    "casting",
    "refining",
    "extrusion",
    "moulding",
    "molding",
)


def parse_psr_rule(rule_text: str, hs_code: str = "") -> list[ParsedPsrAlternative]:
    """Parse supported deterministic PSR forms from rule text.

    Args:
        rule_text: Product-specific rule text.
        hs_code: Optional finished product HS code used to tag textile process rules.

    Returns:
        Parsed PSR alternatives and conditions. Unsupported segments are returned
        as ``PsrCriterionType.UNSUPPORTED`` conditions.

    Raises:
        ValueError: If rule_text is empty.
    """

    cleaned = _collapse_spaces(rule_text)
    if not cleaned:
        msg = "rule_text must not be empty"
        raise ValueError(msg)

    alternatives: list[ParsedPsrAlternative] = []
    for index, segment in enumerate(_split_alternatives(cleaned), start=1):
        conditions = _parse_conditions_from_segment(segment, hs_code)
        alternatives.append(
            ParsedPsrAlternative(
                alternative_index=index,
                raw_text=segment,
                conditions=conditions,
            )
        )
    return alternatives


def evaluate_origin_deterministically(
    request: DeterministicOriginEvaluationRequest,
) -> DeterministicOriginEvaluationResult:
    """Evaluate common preferential-origin PSR forms without an LLM.

    Args:
        request: Structured PSR rule and manufacturing facts.

    Returns:
        Deterministic origin evaluation with a typed audit trail.

    Raises:
        ValueError: If the request model contains invalid values.
    """

    parsed_alternatives = parse_psr_rule(request.rule_text, request.hs_code)
    material_scope = _build_material_scope(request)
    criterion_results: list[CriterionEvaluation] = []
    warnings = list(material_scope.warnings)
    missing_information = list(material_scope.missing_information)

    if material_scope.cumulation_evaluation is not None:
        criterion_results.append(material_scope.cumulation_evaluation)

    non_originating_value = _sum_known_values(material_scope.non_originating_materials)
    non_originating_percent = _safe_percent(non_originating_value, request.product_value)

    wholly_obtained_result = _evaluate_wholly_obtained_short_circuit(request)
    if wholly_obtained_result is not None:
        criterion_results.append(wholly_obtained_result)
        return _final_result(
            status=DeterministicOriginStatus.LIKELY_QUALIFIES,
            request=request,
            parsed_alternatives=parsed_alternatives,
            criterion_results=criterion_results,
            selected_criterion=PsrCriterionType.WHOLLY_OBTAINED,
            explanation="The product is declared wholly obtained, so preferential origin is satisfied on supplied facts.",
            missing_information=missing_information,
            warnings=warnings,
            non_originating_value=non_originating_value,
            non_originating_percent=non_originating_percent,
            tolerance_applied=False,
            cumulation_applied=material_scope.cumulation_applied,
        )

    insufficient_result = _evaluate_insufficient_operations(request)
    if insufficient_result.status == CriterionEvaluationStatus.FAILED:
        criterion_results.append(insufficient_result)
        return _final_result(
            status=DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY,
            request=request,
            parsed_alternatives=parsed_alternatives,
            criterion_results=criterion_results,
            selected_criterion=PsrCriterionType.INSUFFICIENT_OPERATIONS,
            explanation=insufficient_result.explanation,
            missing_information=missing_information,
            warnings=warnings,
            non_originating_value=non_originating_value,
            non_originating_percent=non_originating_percent,
            tolerance_applied=False,
            cumulation_applied=material_scope.cumulation_applied,
        )
    if insufficient_result.status == CriterionEvaluationStatus.PASSED:
        criterion_results.append(insufficient_result)

    alternative_outcomes = [
        _evaluate_alternative(alternative, request, material_scope) for alternative in parsed_alternatives
    ]
    for outcome in alternative_outcomes:
        criterion_results.extend(outcome.criterion_results)

    has_missing_cumulation = material_scope.cumulation_evaluation is not None and (
        material_scope.cumulation_evaluation.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    )
    for outcome in alternative_outcomes:
        if (
            outcome.status == DeterministicOriginStatus.LIKELY_QUALIFIES
            and not has_missing_cumulation
        ):
            return _final_result(
                status=DeterministicOriginStatus.LIKELY_QUALIFIES,
                request=request,
                parsed_alternatives=parsed_alternatives,
                criterion_results=criterion_results,
                selected_criterion=outcome.selected_criterion,
                explanation="At least one deterministic PSR alternative is satisfied on supplied facts.",
                missing_information=missing_information,
                warnings=warnings,
                non_originating_value=non_originating_value,
                non_originating_percent=non_originating_percent,
                tolerance_applied=outcome.tolerance_applied,
                cumulation_applied=material_scope.cumulation_applied,
            )

    unsupported_only = all(
        all(condition.criterion_type == PsrCriterionType.UNSUPPORTED for condition in alternative.conditions)
        for alternative in parsed_alternatives
    )
    if unsupported_only:
        return _final_result(
            status=DeterministicOriginStatus.UNSUPPORTED_RULE,
            request=request,
            parsed_alternatives=parsed_alternatives,
            criterion_results=criterion_results,
            selected_criterion=PsrCriterionType.UNSUPPORTED,
            explanation="The PSR text is outside the deterministic evaluator's supported rule forms.",
            missing_information=missing_information,
            warnings=warnings,
            non_originating_value=non_originating_value,
            non_originating_percent=non_originating_percent,
            tolerance_applied=False,
            cumulation_applied=material_scope.cumulation_applied,
        )

    has_missing_outcome = any(
        outcome.status == DeterministicOriginStatus.REQUIRES_MORE_INFO for outcome in alternative_outcomes
    )
    if has_missing_outcome or has_missing_cumulation:
        return _final_result(
            status=DeterministicOriginStatus.REQUIRES_MORE_INFO,
            request=request,
            parsed_alternatives=parsed_alternatives,
            criterion_results=criterion_results,
            selected_criterion=None,
            explanation="More structured origin facts are required before the deterministic PSR can be resolved.",
            missing_information=missing_information,
            warnings=warnings,
            non_originating_value=non_originating_value,
            non_originating_percent=non_originating_percent,
            tolerance_applied=False,
            cumulation_applied=material_scope.cumulation_applied,
        )

    return _final_result(
        status=DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY,
        request=request,
        parsed_alternatives=parsed_alternatives,
        criterion_results=criterion_results,
        selected_criterion=None,
        explanation="No supported PSR alternative is satisfied on supplied facts.",
        missing_information=missing_information,
        warnings=warnings,
        non_originating_value=non_originating_value,
        non_originating_percent=non_originating_percent,
        tolerance_applied=False,
        cumulation_applied=material_scope.cumulation_applied,
    )


def _evaluate_alternative(
    alternative: ParsedPsrAlternative,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> _AlternativeOutcome:
    criterion_results: list[CriterionEvaluation] = []
    selected_criterion: PsrCriterionType | None = None
    tolerance_applied = False
    has_missing = False

    for condition in alternative.conditions:
        outcome = _evaluate_condition(condition, alternative.alternative_index, request, material_scope)
        criterion_results.append(outcome.evaluation)

        if outcome.evaluation.status == CriterionEvaluationStatus.PASSED:
            selected_criterion = condition.criterion_type
            continue

        if (
            outcome.evaluation.status == CriterionEvaluationStatus.FAILED
            and condition.criterion_type in _TOLERANCE_ELIGIBLE_TYPES
        ):
            tolerance_outcome = _evaluate_tolerance(
                alternative.alternative_index,
                request,
                material_scope,
                outcome.failed_materials,
            )
            criterion_results.append(tolerance_outcome.evaluation)
            if tolerance_outcome.evaluation.status == CriterionEvaluationStatus.PASSED:
                selected_criterion = PsrCriterionType.TOLERANCE
                tolerance_applied = True
                continue
            if tolerance_outcome.evaluation.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO:
                has_missing = True
                continue

        if outcome.evaluation.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO:
            has_missing = True
            continue

        return _AlternativeOutcome(
            status=DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY,
            criterion_results=criterion_results,
        )

    if has_missing:
        return _AlternativeOutcome(
            status=DeterministicOriginStatus.REQUIRES_MORE_INFO,
            criterion_results=criterion_results,
        )

    if selected_criterion is not None:
        return _AlternativeOutcome(
            status=DeterministicOriginStatus.LIKELY_QUALIFIES,
            criterion_results=criterion_results,
            selected_criterion=selected_criterion,
            tolerance_applied=tolerance_applied,
        )

    return _AlternativeOutcome(
        status=DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY,
        criterion_results=criterion_results,
    )


def _evaluate_condition(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> _CriterionOutcome:
    if condition.criterion_type == PsrCriterionType.WHOLLY_OBTAINED:
        return _outcome(_evaluate_wholly_obtained(condition, alternative_index, request))
    if condition.criterion_type in _TARIFF_SHIFT_TYPES:
        return _evaluate_tariff_shift(condition, alternative_index, request, material_scope)
    if condition.criterion_type == PsrCriterionType.MAX_NOM:
        return _outcome(_evaluate_max_nom(condition, alternative_index, request, material_scope))
    if condition.criterion_type == PsrCriterionType.VALUE_ADDED:
        return _outcome(_evaluate_value_added(condition, alternative_index, request, material_scope))
    if condition.criterion_type in {PsrCriterionType.SPECIFIC_PROCESS, PsrCriterionType.TEXTILE_PROCESS}:
        return _evaluate_specific_process(condition, alternative_index, request, material_scope)
    return _outcome(
        CriterionEvaluation(
            criterion_type=PsrCriterionType.UNSUPPORTED,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="This PSR segment is not supported by the deterministic evaluator.",
            rule_text=condition.raw_text,
            missing_information=["manual legal review of unsupported PSR text"],
        )
    )


def _evaluate_wholly_obtained_short_circuit(
    request: DeterministicOriginEvaluationRequest,
) -> CriterionEvaluation | None:
    if not request.is_wholly_obtained:
        return None
    return CriterionEvaluation(
        criterion_type=PsrCriterionType.WHOLLY_OBTAINED,
        status=CriterionEvaluationStatus.PASSED,
        passed=True,
        explanation="Finished product is declared wholly obtained.",
        rule_text=request.rule_text,
    )


def _evaluate_wholly_obtained(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
) -> CriterionEvaluation:
    if request.is_wholly_obtained is True:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation="Wholly obtained criterion is satisfied.",
            rule_text=condition.raw_text,
        )
    if request.is_wholly_obtained is False:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.FAILED,
            passed=False,
            alternative_index=alternative_index,
            explanation="Finished product is not wholly obtained.",
            rule_text=condition.raw_text,
        )
    return CriterionEvaluation(
        criterion_type=condition.criterion_type,
        status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
        passed=None,
        alternative_index=alternative_index,
        explanation="Wholly obtained status is not supplied.",
        rule_text=condition.raw_text,
        missing_information=["is_wholly_obtained"],
    )


def _evaluate_tariff_shift(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> _CriterionOutcome:
    prefix_length = _tariff_shift_prefix_length(condition.criterion_type)
    if len(request.hs_code) < prefix_length:
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                alternative_index=alternative_index,
                explanation="Finished product HS code is too short for the tariff-shift test.",
                rule_text=condition.raw_text,
                missing_information=["finished product HS code at required tariff-shift level"],
            )
        )
    if not request.bom_complete:
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                alternative_index=alternative_index,
                explanation="A complete BOM is required for tariff-shift evaluation.",
                rule_text=condition.raw_text,
                missing_information=["complete bill of materials"],
            )
        )

    product_prefix = request.hs_code[:prefix_length]
    missing_materials = [
        _material_label(material)
        for material in material_scope.non_originating_materials
        if material.hs_code is None or len(material.hs_code) < prefix_length
    ]
    if missing_materials:
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                alternative_index=alternative_index,
                explanation="Some non-originating materials lack HS codes at the required tariff-shift level.",
                rule_text=condition.raw_text,
                missing_information=["HS codes for non-originating materials"],
                failed_materials=missing_materials,
            )
        )

    failed_materials = [
        material
        for material in material_scope.non_originating_materials
        if material.hs_code and material.hs_code[:prefix_length] == product_prefix
    ]
    if failed_materials:
        failed_labels = [_material_label(material) for material in failed_materials]
        return _CriterionOutcome(
            evaluation=CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                alternative_index=alternative_index,
                explanation=f"{condition.criterion_type.value.upper()} is not met for one or more non-originating materials.",
                rule_text=condition.raw_text,
                failed_materials=failed_labels,
            ),
            failed_materials=failed_materials,
        )

    return _outcome(
        CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation=f"All non-originating materials change at the {condition.criterion_type.value.upper()} level.",
            rule_text=condition.raw_text,
        )
    )


def _evaluate_max_nom(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> CriterionEvaluation:
    if condition.threshold_percent is None:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="MaxNOM threshold could not be parsed.",
            rule_text=condition.raw_text,
            missing_information=["MaxNOM threshold"],
        )
    if request.value_basis != "exw":
        return _exw_value_basis_evaluation(
            criterion_type=condition.criterion_type,
            alternative_index=alternative_index,
            rule_text=condition.raw_text,
            threshold_label="MaxNOM",
            supplied_basis=request.value_basis,
        )
    percent_result = _non_originating_value_percent(request, material_scope)
    if percent_result is None:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Product value and non-originating material values are required for MaxNOM.",
            rule_text=condition.raw_text,
            missing_information=["product_value", "values for non-originating materials"],
        )
    if _is_threshold_boundary(percent_result, condition.threshold_percent):
        return _threshold_boundary_evaluation(
            criterion_type=condition.criterion_type,
            alternative_index=alternative_index,
            actual_percent=percent_result,
            threshold_percent=condition.threshold_percent,
            threshold_label="MaxNOM",
            rule_text=condition.raw_text,
        )
    if percent_result <= condition.threshold_percent:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation=f"Non-originating materials are {percent_result}% of product value, within MaxNOM {condition.threshold_percent}%.",
            rule_text=condition.raw_text,
        )
    return CriterionEvaluation(
        criterion_type=condition.criterion_type,
        status=CriterionEvaluationStatus.FAILED,
        passed=False,
        alternative_index=alternative_index,
        explanation=f"Non-originating materials are {percent_result}% of product value, exceeding MaxNOM {condition.threshold_percent}%.",
        rule_text=condition.raw_text,
    )


def _evaluate_value_added(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> CriterionEvaluation:
    if condition.threshold_percent is None:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Value-added threshold could not be parsed.",
            rule_text=condition.raw_text,
            missing_information=["value-added threshold"],
        )
    if request.product_value is None or request.product_value <= 0:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Product value is required for value-added calculation.",
            rule_text=condition.raw_text,
            missing_information=["product_value"],
        )
    non_originating_value = _sum_known_values(material_scope.non_originating_materials)
    if non_originating_value is None:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Non-originating material values are required for value-added calculation.",
            rule_text=condition.raw_text,
            missing_information=["values for non-originating materials"],
        )
    originating_share = _safe_percent(request.product_value - non_originating_value, request.product_value)
    if originating_share is None:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Value-added percentage could not be calculated.",
            rule_text=condition.raw_text,
            missing_information=["product_value"],
        )
    if _is_threshold_boundary(originating_share, condition.threshold_percent):
        return _threshold_boundary_evaluation(
            criterion_type=condition.criterion_type,
            alternative_index=alternative_index,
            actual_percent=originating_share,
            threshold_percent=condition.threshold_percent,
            threshold_label="RVC/value-added",
            rule_text=condition.raw_text,
        )
    if originating_share >= condition.threshold_percent:
        return CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation=f"Originating value content is {originating_share}%, meeting the {condition.threshold_percent}% threshold.",
            rule_text=condition.raw_text,
        )
    return CriterionEvaluation(
        criterion_type=condition.criterion_type,
        status=CriterionEvaluationStatus.FAILED,
        passed=False,
        alternative_index=alternative_index,
        explanation=f"Originating value content is {originating_share}%, below the {condition.threshold_percent}% threshold.",
        rule_text=condition.raw_text,
    )


def _evaluate_specific_process(
    condition: ParsedPsrCondition,
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> _CriterionOutcome:
    operations_text = _normalize_text(" ".join(request.manufacturing_operations))
    if not operations_text:
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                alternative_index=alternative_index,
                explanation="Manufacturing operations are required for the specific-process rule.",
                rule_text=condition.raw_text,
                missing_information=["manufacturing_operations"],
            ),
            failed_materials=material_scope.non_originating_materials,
        )

    required_terms = condition.required_terms or _extract_specific_terms(condition.raw_text)
    if required_terms and all(_normalize_text(term) in operations_text for term in required_terms):
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.PASSED,
                passed=True,
                alternative_index=alternative_index,
                explanation=f"Manufacturing operations include the required process terms: {', '.join(required_terms)}.",
                rule_text=condition.raw_text,
            )
        )

    if not required_terms and _has_substantial_process_overlap(condition.raw_text, operations_text):
        return _outcome(
            CriterionEvaluation(
                criterion_type=condition.criterion_type,
                status=CriterionEvaluationStatus.PASSED,
                passed=True,
                alternative_index=alternative_index,
                explanation="Manufacturing operations match the specific process described in the rule text.",
                rule_text=condition.raw_text,
            )
        )

    return _CriterionOutcome(
        evaluation=CriterionEvaluation(
            criterion_type=condition.criterion_type,
            status=CriterionEvaluationStatus.FAILED,
            passed=False,
            alternative_index=alternative_index,
            explanation="Manufacturing operations do not evidence the specific process required by the PSR.",
            rule_text=condition.raw_text,
            failed_materials=[_material_label(material) for material in material_scope.non_originating_materials],
        ),
        failed_materials=material_scope.non_originating_materials,
    )


def _evaluate_tolerance(
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
    failed_materials: list[OriginMaterial],
) -> _CriterionOutcome:
    tolerance = _resolve_tolerance(request)
    if tolerance is None or tolerance.percent <= 0:
        return _outcome(
            CriterionEvaluation(
                criterion_type=PsrCriterionType.TOLERANCE,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                alternative_index=alternative_index,
                explanation="No applicable positive tolerance threshold is available.",
                rule_text=request.rule_text,
            )
        )

    materials_to_tolerate = failed_materials or material_scope.non_originating_materials
    if not materials_to_tolerate:
        return _outcome(
            CriterionEvaluation(
                criterion_type=PsrCriterionType.TOLERANCE,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                alternative_index=alternative_index,
                explanation=(
                    "Tolerance cannot waive this PSR because no non-conforming "
                    "non-originating materials were identified."
                ),
                rule_text=tolerance.rule_text,
                reason_code=_NO_TOLERANCE_MATERIALS_REASON,
            )
        )
    if _is_textile_chapter(request.hs_code) and tolerance.basis != "weight":
        return _outcome(
            CriterionEvaluation(
                criterion_type=PsrCriterionType.TOLERANCE,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                passed=None,
                alternative_index=alternative_index,
                explanation=(
                    "Textile chapters 50-63 require weight-based tolerance evidence; "
                    "value-based tolerance cannot be used for this chapter."
                ),
                rule_text=tolerance.rule_text,
                reason_code=_TEXTILE_WEIGHT_TOLERANCE_REASON,
                missing_information=["weight-based textile tolerance rule and weights for non-conforming materials"],
                failed_materials=[_material_label(material) for material in materials_to_tolerate],
                warnings=[_TEXTILE_WEIGHT_TOLERANCE_REASON],
            )
        )
    restriction_result = _evaluate_tolerance_restrictions(
        alternative_index,
        request,
        tolerance,
        materials_to_tolerate,
    )
    if restriction_result is not None:
        return _outcome(restriction_result)
    if tolerance.basis == "weight":
        return _outcome(_evaluate_weight_tolerance(alternative_index, request, tolerance, materials_to_tolerate))
    return _outcome(_evaluate_value_tolerance(alternative_index, request, tolerance, materials_to_tolerate))


def _evaluate_tolerance_restrictions(
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    tolerance: ApplicableTolerance,
    materials_to_tolerate: list[OriginMaterial],
) -> CriterionEvaluation | None:
    chapter = _hs_chapter(request.hs_code)
    if chapter is None or not _is_agricultural_chapter(chapter):
        return None
    if tolerance.source == "explicit" and not request.agreement_slug:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            passed=None,
            alternative_index=alternative_index,
            explanation="Agricultural tolerance requires an agreement-specific tolerance rule before it can be applied.",
            rule_text=tolerance.rule_text,
            reason_code=_AGRI_AGREEMENT_RULE_REASON,
            missing_information=["manual legal review of agreement-specific agricultural tolerance rule"],
            failed_materials=[_material_label(material) for material in materials_to_tolerate],
            warnings=[_AGRI_AGREEMENT_RULE_REASON],
        )
    if tolerance.restriction == "none":
        return None
    if not any(operation.strip() for operation in request.manufacturing_operations):
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            passed=None,
            alternative_index=alternative_index,
            explanation="Agricultural tolerance requires specific processing details before it can be applied.",
            rule_text=tolerance.rule_text,
            reason_code=_AGRI_PROCESS_INFO_REASON,
            missing_information=["specific processing details for agricultural goods"],
            failed_materials=[_material_label(material) for material in materials_to_tolerate],
            warnings=[_AGRI_PROCESS_INFO_REASON],
        )
    if tolerance.restriction == "same_heading_only":
        product_heading = _hs_heading(request.hs_code)
        material_headings = [_hs_heading(material.hs_code or "") for material in materials_to_tolerate]
        if product_heading is None or any(heading is None for heading in material_headings):
            return CriterionEvaluation(
                criterion_type=PsrCriterionType.TOLERANCE,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                passed=None,
                alternative_index=alternative_index,
                explanation="Agricultural tolerance requires product and non-conforming material HS heading details.",
                rule_text=tolerance.rule_text,
                reason_code=_AGRI_HEADING_INFO_REASON,
                missing_information=[
                    "HS headings for agricultural tolerance materials",
                    "specific processing details for agricultural goods",
                ],
                failed_materials=[_material_label(material) for material in materials_to_tolerate],
                warnings=[_AGRI_HEADING_INFO_REASON],
            )
        if any(heading != product_heading for heading in material_headings):
            return CriterionEvaluation(
                criterion_type=PsrCriterionType.TOLERANCE,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                alternative_index=alternative_index,
                explanation="Agricultural tolerance is restricted to non-conforming materials of the same heading.",
                rule_text=tolerance.rule_text,
                reason_code=_AGRI_SAME_HEADING_REASON,
                failed_materials=[_material_label(material) for material in materials_to_tolerate],
                warnings=[_AGRI_SAME_HEADING_REASON],
            )
    return None


def _evaluate_value_tolerance(
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    tolerance: ApplicableTolerance,
    materials_to_tolerate: list[OriginMaterial],
) -> CriterionEvaluation:
    if request.value_basis != "exw":
        return _exw_value_basis_evaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            alternative_index=alternative_index,
            rule_text=tolerance.rule_text,
            threshold_label="value tolerance",
            supplied_basis=request.value_basis,
        )
    if request.product_value is None or request.product_value <= 0:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Product value is required for value-based tolerance.",
            rule_text=tolerance.rule_text,
            missing_information=["product_value"],
        )
    value = _sum_known_values(materials_to_tolerate)
    if value is None:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Values for non-conforming materials are required for value-based tolerance.",
            rule_text=tolerance.rule_text,
            missing_information=["values for non-conforming materials"],
        )
    percent = _safe_percent(value, request.product_value)
    if percent is None:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Tolerance percentage could not be calculated.",
            rule_text=tolerance.rule_text,
            missing_information=["product_value"],
        )
    if _is_threshold_boundary(percent, tolerance.percent):
        return _threshold_boundary_evaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            alternative_index=alternative_index,
            actual_percent=percent,
            threshold_percent=tolerance.percent,
            threshold_label="value tolerance",
            rule_text=tolerance.rule_text,
        )
    if percent <= tolerance.percent:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation=f"Non-conforming materials are {percent}% of value, within {tolerance.percent}% tolerance.",
            rule_text=tolerance.rule_text,
        )
    return CriterionEvaluation(
        criterion_type=PsrCriterionType.TOLERANCE,
        status=CriterionEvaluationStatus.FAILED,
        passed=False,
        alternative_index=alternative_index,
        explanation=f"Non-conforming materials are {percent}% of value, exceeding {tolerance.percent}% tolerance.",
        rule_text=tolerance.rule_text,
    )


def _evaluate_weight_tolerance(
    alternative_index: int,
    request: DeterministicOriginEvaluationRequest,
    tolerance: ApplicableTolerance,
    materials_to_tolerate: list[OriginMaterial],
) -> CriterionEvaluation:
    if request.total_weight_kg is None or request.total_weight_kg <= 0:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Total finished-product weight is required for weight-based tolerance.",
            rule_text=tolerance.rule_text,
            missing_information=["total_weight_kg"],
        )
    weights = [material.weight_kg for material in materials_to_tolerate]
    if any(weight is None for weight in weights):
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
            alternative_index=alternative_index,
            explanation="Weights for non-conforming materials are required for weight-based tolerance.",
            rule_text=tolerance.rule_text,
            missing_information=["weights for non-conforming materials"],
        )
    weight = sum((weight for weight in weights if weight is not None), Decimal("0"))
    percent = _safe_percent(weight, request.total_weight_kg)
    if percent is not None and _is_threshold_boundary(percent, tolerance.percent):
        return _threshold_boundary_evaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            alternative_index=alternative_index,
            actual_percent=percent,
            threshold_percent=tolerance.percent,
            threshold_label="weight tolerance",
            rule_text=tolerance.rule_text,
        )
    if percent is not None and percent <= tolerance.percent:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.TOLERANCE,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            alternative_index=alternative_index,
            explanation=f"Non-conforming textile materials are {percent}% by weight, within {tolerance.percent}% tolerance.",
            rule_text=tolerance.rule_text,
        )
    return CriterionEvaluation(
        criterion_type=PsrCriterionType.TOLERANCE,
        status=CriterionEvaluationStatus.FAILED,
        passed=False,
        alternative_index=alternative_index,
        explanation=f"Non-conforming textile materials exceed {tolerance.percent}% weight tolerance.",
        rule_text=tolerance.rule_text,
    )


def _evaluate_insufficient_operations(
    request: DeterministicOriginEvaluationRequest,
) -> CriterionEvaluation:
    if request.is_wholly_obtained:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
            status=CriterionEvaluationStatus.NOT_APPLICABLE,
            passed=None,
            explanation="Wholly obtained goods are not disqualified by manufacturing operation checks.",
            rule_text="Core origin requirement: insufficient operations.",
        )

    operations = [_normalize_text(operation) for operation in request.manufacturing_operations if operation.strip()]
    if not operations:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
            status=CriterionEvaluationStatus.NOT_APPLICABLE,
            passed=None,
            explanation="No manufacturing operations supplied for insufficient-operations screening.",
            rule_text="Core origin requirement: insufficient operations.",
        )

    insufficient_operations = [operation for operation in operations if _is_insufficient_operation(operation)]
    if insufficient_operations and len(insufficient_operations) == len(operations):
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
            status=CriterionEvaluationStatus.FAILED,
            passed=False,
            explanation="Only insufficient operations are evidenced; they cannot confer preferential origin.",
            rule_text="Core origin requirement: insufficient operations.",
            failed_materials=list(request.manufacturing_operations),
        )

    if insufficient_operations:
        return CriterionEvaluation(
            criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            explanation="Some insufficient operations are present, but additional substantive processing is also evidenced.",
            rule_text="Core origin requirement: insufficient operations.",
            warnings=["Verify that substantive operations go beyond the agreement's insufficient-operations list."],
        )

    return CriterionEvaluation(
        criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
        status=CriterionEvaluationStatus.PASSED,
        passed=True,
        explanation="Manufacturing operations are not limited to common insufficient operations.",
        rule_text="Core origin requirement: insufficient operations.",
    )


def _build_material_scope(request: DeterministicOriginEvaluationRequest) -> _MaterialScope:
    non_originating_materials: list[OriginMaterial] = []
    cumulated_materials = [
        material for material in request.materials if material.origin_status == MaterialOriginStatus.CUMULATED
    ]
    warnings: list[str] = []
    missing_information: list[str] = []
    cumulation_evaluation: CriterionEvaluation | None = None
    cumulation_applied = False

    for material in request.materials:
        if material.origin_status == MaterialOriginStatus.ORIGINATING:
            continue
        if material.origin_status == MaterialOriginStatus.CUMULATED:
            if _cumulation_material_is_valid(material, request):
                cumulation_applied = True
                continue
            non_originating_materials.append(material)
            continue
        non_originating_materials.append(material)

    if cumulated_materials:
        cumulation_evaluation, cumulation_missing, cumulation_warnings = _evaluate_cumulation(
            request, cumulated_materials
        )
        missing_information.extend(cumulation_missing)
        warnings.extend(cumulation_warnings)

    return _MaterialScope(
        non_originating_materials=non_originating_materials,
        cumulation_evaluation=cumulation_evaluation,
        cumulation_applied=cumulation_applied,
        missing_information=missing_information,
        warnings=warnings,
    )


def _evaluate_cumulation(
    request: DeterministicOriginEvaluationRequest,
    cumulated_materials: list[OriginMaterial],
) -> tuple[CriterionEvaluation, list[str], list[str]]:
    claim = request.cumulation
    if claim is None or not claim.applied:
        warning = (
            "Cumulated materials were supplied but cumulation was not claimed; they were treated as non-originating."
        )
        return (
            CriterionEvaluation(
                criterion_type=PsrCriterionType.CUMULATION,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                explanation=warning,
                rule_text="Cumulation provisions.",
                failed_materials=[_material_label(material) for material in cumulated_materials],
                warnings=[warning],
            ),
            [],
            [warning],
        )
    if not claim.supplier_declarations_available:
        missing = "supplier declarations for cumulated materials"
        return (
            CriterionEvaluation(
                criterion_type=PsrCriterionType.CUMULATION,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                passed=None,
                explanation="Cumulation claim needs supplier declarations before materials can be treated as originating.",
                rule_text="Cumulation provisions.",
                missing_information=[missing],
                failed_materials=[_material_label(material) for material in cumulated_materials],
            ),
            [missing],
            [],
        )

    cumulation_type = _resolve_cumulation_type(request)
    missing_evidence: list[str] = []
    if cumulation_type == CumulationType.DIAGONAL:
        if claim.partner_origin_proof_available is not True:
            missing_evidence.append("proof of origin from cumulating partner")
        if _requires_pem_rule_compatibility(request):
            if claim.pem_rule_compatibility_confirmed is False:
                warning = "PEM diagonal cumulation rule compatibility was not confirmed."
                return (
                    CriterionEvaluation(
                        criterion_type=PsrCriterionType.CUMULATION,
                        status=CriterionEvaluationStatus.FAILED,
                        passed=False,
                        explanation=warning,
                        rule_text="Diagonal PEM cumulation provisions.",
                        failed_materials=[_material_label(material) for material in cumulated_materials],
                        warnings=[warning],
                    ),
                    [],
                    [warning],
                )
            if claim.pem_rule_compatibility_confirmed is not True:
                missing_evidence.append("PEM rule compatibility confirmation")

    if cumulation_type == CumulationType.FULL and not request.manufacturing_operations:
        missing_evidence.append("manufacturing operations evidence for full cumulation")

    if claim.repeated_supplies and claim.long_term_supplier_declaration_available is not True:
        missing_evidence.append("long-term supplier declaration for repeated supplies")

    if missing_evidence:
        return (
            CriterionEvaluation(
                criterion_type=PsrCriterionType.CUMULATION,
                status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
                passed=None,
                explanation="Cumulation claim needs additional evidence before cumulated materials can be treated as originating.",
                rule_text="Cumulation provisions.",
                missing_information=missing_evidence,
                failed_materials=[_material_label(material) for material in cumulated_materials],
            ),
            missing_evidence,
            [],
        )

    disallowed = [
        material
        for material in cumulated_materials
        if not _country_is_allowed_for_cumulation(material.origin_country, request)
    ]
    if disallowed:
        warning = "One or more cumulated material countries are not in the allowed cumulation set."
        return (
            CriterionEvaluation(
                criterion_type=PsrCriterionType.CUMULATION,
                status=CriterionEvaluationStatus.FAILED,
                passed=False,
                explanation=warning,
                rule_text="Cumulation provisions.",
                failed_materials=[_material_label(material) for material in disallowed],
                warnings=[warning],
            ),
            [],
            [warning],
        )

    return (
        CriterionEvaluation(
            criterion_type=PsrCriterionType.CUMULATION,
            status=CriterionEvaluationStatus.PASSED,
            passed=True,
            explanation="Cumulated materials have supplier declarations and fall within the allowed cumulation partners.",
            rule_text="Cumulation provisions.",
        ),
        [],
        [],
    )


def _resolve_cumulation_type(
    request: DeterministicOriginEvaluationRequest,
) -> CumulationType | None:
    """Resolve the cumulation type from the claim or agreement defaults.

    Args:
        request: Deterministic evaluation request containing the cumulation claim.

    Returns:
        Cumulation type when supplied or known from agreement data.
    """

    claim = request.cumulation
    if claim is not None and claim.cumulation_type is not None:
        return claim.cumulation_type
    if request.agreement_slug:
        agreement_rules = get_agreement_rules(request.agreement_slug)
        if agreement_rules is not None:
            return agreement_rules.cumulation.cumulation_type
    return None


def _requires_pem_rule_compatibility(
    request: DeterministicOriginEvaluationRequest,
) -> bool:
    """Return whether a diagonal claim needs explicit PEM compatibility evidence.

    Args:
        request: Deterministic evaluation request containing agreement context.

    Returns:
        ``True`` when the agreement cumulation zone is PEM-like.
    """

    if request.agreement_slug:
        agreement_rules = get_agreement_rules(request.agreement_slug)
        if agreement_rules is not None:
            zone = agreement_rules.cumulation.diagonal_zone or ""
            if "pem" in zone.lower() or "pan-euro-mediterranean" in zone.lower():
                return True
            notes = agreement_rules.cumulation.notes.lower()
            return "pem" in notes
    claim_notes = request.cumulation.notes.lower() if request.cumulation else ""
    return "pem" in claim_notes


def _cumulation_material_is_valid(
    material: OriginMaterial,
    request: DeterministicOriginEvaluationRequest,
) -> bool:
    claim = request.cumulation
    return bool(
        claim is not None
        and claim.applied
        and claim.supplier_declarations_available
        and _cumulation_required_evidence_is_complete(request)
        and _country_is_allowed_for_cumulation(material.origin_country, request)
    )


def _cumulation_required_evidence_is_complete(
    request: DeterministicOriginEvaluationRequest,
) -> bool:
    """Return whether the cumulation claim has type-specific evidence.

    Args:
        request: Deterministic evaluation request containing cumulation facts.

    Returns:
        ``True`` only when the available evidence is enough to treat cumulated
        materials as originating.
    """

    claim = request.cumulation
    if claim is None:
        return False
    cumulation_type = _resolve_cumulation_type(request)
    if cumulation_type == CumulationType.DIAGONAL:
        if claim.partner_origin_proof_available is not True:
            return False
        if _requires_pem_rule_compatibility(request) and claim.pem_rule_compatibility_confirmed is not True:
            return False
    if cumulation_type == CumulationType.FULL and not request.manufacturing_operations:
        return False
    return not (
        claim.repeated_supplies
        and claim.long_term_supplier_declaration_available is not True
    )


def _country_is_allowed_for_cumulation(
    country: str | None,
    request: DeterministicOriginEvaluationRequest,
) -> bool:
    if not country:
        return False
    allowed = list(request.cumulation.allowed_countries) if request.cumulation else []
    if not allowed and request.agreement_slug:
        agreement_rules = get_agreement_rules(request.agreement_slug)
        if agreement_rules is not None:
            allowed = list(agreement_rules.cumulation.partner_countries)
    if not allowed:
        return False

    country_key = _country_key(country)
    allowed_keys = [_country_key(value) for value in allowed]
    return any(country_key == value or country_key in value or value in country_key for value in allowed_keys)


def _resolve_tolerance(
    request: DeterministicOriginEvaluationRequest,
) -> ApplicableTolerance | None:
    explicit_percent = request.tolerance_percent or _parse_explicit_tolerance(request.rule_text)
    chapter = _hs_chapter(request.hs_code)
    agreement_tolerance_rule = None
    if request.agreement_slug and chapter is not None:
        agreement_rules = get_agreement_rules(request.agreement_slug)
        if agreement_rules is not None:
            agreement_tolerance_rule = agreement_rules.tolerance.get_rule_for_chapter(chapter)

    if explicit_percent is not None:
        if (
            request.agreement_slug
            and chapter is not None
            and _is_agricultural_chapter(chapter)
            and (
                agreement_tolerance_rule is None
                or not agreement_tolerance_rule.agricultural_chapters_permitted
            )
        ):
            return None
        explicit_basis: Literal["value_exw", "weight"] = request.tolerance_basis or (
            "weight" if agreement_tolerance_rule is not None and agreement_tolerance_rule.type == "weight" else "value_exw"
        )
        return ApplicableTolerance(
            percent=explicit_percent,
            basis=explicit_basis,
            source="explicit",
            notes="Explicit tolerance supplied in request or PSR text.",
            rule_text=request.rule_text,
            restriction=agreement_tolerance_rule.restriction if agreement_tolerance_rule is not None else "none",
        )

    if not request.agreement_slug:
        return None
    if chapter is None:
        return None
    tolerance_rule = agreement_tolerance_rule
    if tolerance_rule is None:
        return None
    if _is_agricultural_chapter(chapter) and not tolerance_rule.agricultural_chapters_permitted:
        return None
    basis: Literal["value_exw", "weight"] = "weight" if tolerance_rule.type == "weight" else "value_exw"
    return ApplicableTolerance(
        percent=Decimal(str(tolerance_rule.value)),
        basis=basis,
        source=request.agreement_slug,
        notes=tolerance_rule.notes,
        rule_text=format_tolerance_rule_text(tolerance_rule),
        restriction=tolerance_rule.restriction,
    )


def _split_alternatives(rule_text: str) -> list[str]:
    protected = re.sub(
        r"wholly\s+obtained\s+or\s+(?:entirely\s+)?produced",
        "wholly obtained",
        rule_text,
        flags=re.IGNORECASE,
    )
    parts = re.split(r"(?:;|\.)\s*or\s+", protected, flags=re.IGNORECASE)
    return [part.strip(" ;.") for part in parts if part.strip(" ;.")]


def _parse_conditions_from_segment(
    segment: str,
    hs_code: str,
) -> list[ParsedPsrCondition]:
    conditions: list[ParsedPsrCondition] = []
    normalized = _normalize_text(segment)
    if "wholly obtained" in normalized or "entirely produced" in normalized:
        conditions.append(
            ParsedPsrCondition(
                criterion_type=PsrCriterionType.WHOLLY_OBTAINED,
                raw_text=segment,
            )
        )

    tariff_shift = _parse_tariff_shift(segment)
    if tariff_shift is not None:
        conditions.append(tariff_shift)

    max_nom = _parse_threshold_condition(segment, PsrCriterionType.MAX_NOM, _MAX_NOM_PATTERN)
    if max_nom is not None:
        conditions.append(max_nom)

    value_added = _parse_threshold_condition(segment, PsrCriterionType.VALUE_ADDED, _VALUE_ADDED_PATTERN)
    if value_added is not None:
        conditions.append(value_added)

    if _looks_like_specific_process(segment) and not any(
        condition.criterion_type in _TARIFF_SHIFT_TYPES for condition in conditions
    ):
        criterion_type = (
            PsrCriterionType.TEXTILE_PROCESS
            if _hs_chapter(_digits_only(hs_code)) in range(50, 64)
            else PsrCriterionType.SPECIFIC_PROCESS
        )
        conditions.append(
            ParsedPsrCondition(
                criterion_type=criterion_type,
                raw_text=segment,
                required_terms=_extract_specific_terms(segment),
            )
        )

    if not conditions:
        conditions.append(
            ParsedPsrCondition(
                criterion_type=PsrCriterionType.UNSUPPORTED,
                raw_text=segment,
            )
        )
    return conditions


def _parse_tariff_shift(segment: str) -> ParsedPsrCondition | None:
    normalized = _normalize_text(segment)
    if re.search(r"materials\s+of\s+any\s+heading\s+except", normalized):
        return ParsedPsrCondition(
            criterion_type=PsrCriterionType.UNSUPPORTED,
            raw_text=segment,
            excluded_headings=_extract_excluded_headings(segment),
        )
    if re.search(r"\bctsh\b|change\s+of\s+(?:tariff\s+)?subheading", normalized):
        return ParsedPsrCondition(criterion_type=PsrCriterionType.CTSH, raw_text=segment)
    if re.search(r"\bcth\b|change\s+of\s+(?:tariff\s+)?heading", normalized):
        return ParsedPsrCondition(criterion_type=PsrCriterionType.CTH, raw_text=segment)
    if re.search(r"\bcc\b|change\s+of\s+chapter", normalized):
        return ParsedPsrCondition(criterion_type=PsrCriterionType.CC, raw_text=segment)
    return None


def _extract_excluded_headings(segment: str) -> list[str]:
    """Extract heading exclusions from unsupported tariff-shift text."""

    normalized = _normalize_text(segment)
    if "except that of the product" in normalized:
        return ["product_heading"]
    match = re.search(r"except\s+(?P<tail>.+)$", normalized)
    if match is None:
        return []
    headings = re.findall(r"\b\d{4}\b", match.group("tail"))
    return sorted(set(headings))


def _parse_threshold_condition(
    segment: str,
    criterion_type: PsrCriterionType,
    pattern: re.Pattern[str],
) -> ParsedPsrCondition | None:
    match = pattern.search(segment)
    if match is None:
        return None
    return ParsedPsrCondition(
        criterion_type=criterion_type,
        raw_text=segment,
        threshold_percent=_parse_decimal_percent(match.group(1)),
    )


def _parse_explicit_tolerance(rule_text: str) -> Decimal | None:
    match = _EXPLICIT_TOLERANCE_PATTERN.search(rule_text)
    if match is None:
        return None
    return _parse_decimal_percent(match.group(1))


def _looks_like_specific_process(segment: str) -> bool:
    normalized = _normalize_text(segment)
    if "manufacture from materials of any heading" in normalized:
        return False
    return "manufacture from" in normalized or any(term in normalized for term in _SPECIFIC_PROCESS_TERMS)


def _extract_specific_terms(segment: str) -> list[str]:
    normalized = _normalize_text(segment)
    terms: list[str] = []
    manufacture_match = re.search(r"manufacture\s+from\s+([^.;]+)", normalized)
    source_text = manufacture_match.group(1) if manufacture_match else normalized
    for term in _SPECIFIC_PROCESS_TERMS:
        if term in source_text and term not in terms:
            terms.append(term)
    return terms


def _has_substantial_process_overlap(rule_text: str, operations_text: str) -> bool:
    return any(term in _normalize_text(rule_text) and term in operations_text for term in _SPECIFIC_PROCESS_TERMS)


def _is_insufficient_operation(operation: str) -> bool:
    return any(pattern in operation for pattern in _INSUFFICIENT_OPERATION_PATTERNS)


def _tariff_shift_prefix_length(criterion_type: PsrCriterionType) -> int:
    if criterion_type == PsrCriterionType.CC:
        return 2
    if criterion_type == PsrCriterionType.CTH:
        return 4
    return 6


def _non_originating_value_percent(
    request: DeterministicOriginEvaluationRequest,
    material_scope: _MaterialScope,
) -> Decimal | None:
    value = _sum_known_values(material_scope.non_originating_materials)
    return _safe_percent(value, request.product_value)


def _is_threshold_boundary(actual_percent: Decimal, threshold_percent: Decimal) -> bool:
    return abs(actual_percent - threshold_percent) <= _BOUNDARY_REVIEW_PERCENT_POINTS


def _threshold_boundary_evaluation(
    *,
    criterion_type: PsrCriterionType,
    alternative_index: int,
    actual_percent: Decimal,
    threshold_percent: Decimal,
    threshold_label: str,
    rule_text: str,
) -> CriterionEvaluation:
    return CriterionEvaluation(
        criterion_type=criterion_type,
        status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
        passed=None,
        alternative_index=alternative_index,
        explanation=(
            f"{threshold_label} result {actual_percent}% is within "
            f"{_BOUNDARY_REVIEW_PERCENT_POINTS} percentage points of the {threshold_percent}% threshold."
        ),
        rule_text=rule_text,
        reason_code=_THRESHOLD_BOUNDARY_REASON,
        missing_information=["manual legal review of threshold boundary values"],
        warnings=[_THRESHOLD_BOUNDARY_REASON],
    )


def _exw_value_basis_evaluation(
    *,
    criterion_type: PsrCriterionType,
    alternative_index: int,
    rule_text: str,
    threshold_label: str,
    supplied_basis: str,
) -> CriterionEvaluation:
    return CriterionEvaluation(
        criterion_type=criterion_type,
        status=CriterionEvaluationStatus.REQUIRES_MORE_INFO,
        passed=None,
        alternative_index=alternative_index,
        explanation=(
            f"{threshold_label} requires product and material values on an EXW basis; "
            f"supplied value basis is {supplied_basis}."
        ),
        rule_text=rule_text,
        reason_code=_EXW_VALUE_BASIS_REASON,
        missing_information=["product value on EXW basis"],
        warnings=[_EXW_VALUE_BASIS_REASON],
    )


def _sum_known_values(materials: list[OriginMaterial]) -> Decimal | None:
    values = [material.value for material in materials]
    if any(value is None for value in values):
        return None
    return sum((value for value in values if value is not None), Decimal("0"))


def _safe_percent(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return ((numerator / denominator) * _PERCENT).quantize(_PERCENT_QUANT)


def _parse_decimal_percent(value: str) -> Decimal:
    try:
        return Decimal(value.replace(",", "."))
    except InvalidOperation as exc:
        msg = f"Invalid percentage value: {value}"
        raise ValueError(msg) from exc


def _hs_chapter(hs_code: str) -> int | None:
    digits = _digits_only(hs_code)
    if len(digits) < 2:
        return None
    try:
        return int(digits[:2])
    except ValueError:
        return None


def _hs_heading(hs_code: str) -> str | None:
    digits = _digits_only(hs_code)
    if len(digits) < 4:
        return None
    return digits[:4]


def _is_textile_chapter(hs_code: str) -> bool:
    chapter = _hs_chapter(hs_code)
    return chapter is not None and 50 <= chapter <= 63


def _is_agricultural_chapter(chapter: int) -> bool:
    return 1 <= chapter <= 24


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", value)


def _collapse_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _normalize_text(value: str) -> str:
    return _collapse_spaces(value).lower()


def _country_key(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]", "", value.lower())
    return _COUNTRY_ALIASES.get(normalized, normalized)


def _material_label(material: OriginMaterial) -> str:
    parts = [
        material.description.strip(),
        f"HS {material.hs_code}" if material.hs_code else "",
        material.origin_country or "",
    ]
    label = " / ".join(part for part in parts if part)
    return label or "unnamed material"


def _outcome(
    evaluation: CriterionEvaluation,
    failed_materials: list[OriginMaterial] | None = None,
) -> _CriterionOutcome:
    return _CriterionOutcome(
        evaluation=evaluation,
        failed_materials=list(failed_materials or []),
    )


def _dedupe(values: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _final_result(
    *,
    status: DeterministicOriginStatus,
    request: DeterministicOriginEvaluationRequest,
    parsed_alternatives: list[ParsedPsrAlternative],
    criterion_results: list[CriterionEvaluation],
    selected_criterion: PsrCriterionType | None,
    explanation: str,
    missing_information: list[str],
    warnings: list[str],
    non_originating_value: Decimal | None,
    non_originating_percent: Decimal | None,
    tolerance_applied: bool,
    cumulation_applied: bool,
) -> DeterministicOriginEvaluationResult:
    return DeterministicOriginEvaluationResult(
        status=status,
        hs_code=request.hs_code,
        agreement_slug=request.agreement_slug,
        rule_text=request.rule_text,
        parsed_alternatives=parsed_alternatives,
        criterion_results=criterion_results,
        selected_criterion=selected_criterion,
        explanation=explanation,
        missing_information=_dedupe(
            missing_information + [missing for result in criterion_results for missing in result.missing_information]
        ),
        warnings=_dedupe(warnings + [warning for result in criterion_results for warning in result.warnings]),
        non_originating_value=non_originating_value,
        non_originating_value_percent=non_originating_percent,
        tolerance_applied=tolerance_applied,
        cumulation_applied=cumulation_applied,
    )


__all__ = [
    "ApplicableTolerance",
    "CriterionEvaluation",
    "CriterionEvaluationStatus",
    "CumulationClaim",
    "DeterministicOriginEvaluationRequest",
    "DeterministicOriginEvaluationResult",
    "DeterministicOriginStatus",
    "MaterialOriginStatus",
    "OriginMaterial",
    "ParsedPsrAlternative",
    "ParsedPsrCondition",
    "PsrCriterionType",
    "evaluate_origin_deterministically",
    "parse_psr_rule",
]
