"""Evidence-to-rule matching for preferential-origin compliance review.

This module stays deterministic: it connects structured BOM, supplier,
manufacturing, value, proof, and transport facts to parsed PSR requirements
without invoking an LLM or importing UI/batch domain logic.
"""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, TypeAlias

from pydantic import BaseModel, Field, computed_field, field_validator

from customs_assistant.core.models import (
    OriginEvidenceChecklistView,
    OriginEvidenceChecklistViewItem,
)
from customs_assistant.origin.deterministic_evaluator import (
    CriterionEvaluation,
    CriterionEvaluationStatus,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginEvaluationResult,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    ParsedPsrCondition,
    PsrCriterionType,
    evaluate_origin_deterministically,
)
from customs_assistant.origin.rules_data import CumulationType, get_agreement_rules

if TYPE_CHECKING:
    from customs_assistant.core.models import EvidenceStatus, OriginEvidenceType
else:
    EvidenceStatus: TypeAlias = str
    OriginEvidenceType: TypeAlias = str


class OriginEvidenceField(StrEnum):
    """Structured evidence fields required for origin compliance review.

    Args:
        PRODUCT_HS_CODE: Finished-product HS/CN/TARIC code.
        WHOLLY_OBTAINED_STATUS: Whether the product is wholly obtained.
        BOM_COMPONENTS: Complete bill of materials or input list.
        INPUT_HS_CODES: HS codes for input materials/components.
        MATERIAL_VALUES: Input-material values used in value tests.
        EXW_VALUE: Finished-product ex-works value.
        TOTAL_WEIGHT: Finished-product or material weight facts.
        MANUFACTURING_NOTES: Manufacturing and processing notes.
        SUPPLIER_DECLARATION: Supplier declarations supporting originating or cumulated inputs.
        PROOF_OF_ORIGIN: Formal proof used to claim preference.
        DIRECT_TRANSPORT: Direct transport or non-alteration evidence.
        MANUAL_LEGAL_REVIEW: Manual review for unsupported rule text.
    """

    PRODUCT_HS_CODE = "product_hs_code"
    WHOLLY_OBTAINED_STATUS = "wholly_obtained_status"
    BOM_COMPONENTS = "bom_components"
    INPUT_HS_CODES = "input_hs_codes"
    MATERIAL_VALUES = "material_values"
    EXW_VALUE = "exw_value"
    TOTAL_WEIGHT = "total_weight_kg"
    MANUFACTURING_NOTES = "manufacturing_notes"
    SUPPLIER_DECLARATION = "supplier_declaration"
    PROOF_OF_ORIGIN = "proof_of_origin"
    DIRECT_TRANSPORT = "direct_transport"
    MANUAL_LEGAL_REVIEW = "manual_legal_review"


class OriginEvidenceRequirementKind(StrEnum):
    """Kind of checklist requirement.

    Args:
        PSR: Product-specific rule requirement.
        SUPPORTING_EVIDENCE: Core origin support evidence such as supplier declarations.
        CLAIM_FORMALITY: Formal preference-claim evidence.
    """

    PSR = "psr"
    SUPPORTING_EVIDENCE = "supporting_evidence"
    CLAIM_FORMALITY = "claim_formality"


class OriginEvidenceRequirementStatus(StrEnum):
    """Checklist status for a single evidence requirement.

    Args:
        SATISFIED: Evidence supports the requirement.
        MISSING: Required evidence is absent or incomplete.
        FAILED: Supplied evidence fails the requirement.
        REVIEW_REQUIRED: Evidence exists but needs manual legal or reviewer confirmation.
        NOT_APPLICABLE: Requirement does not apply to the current facts.
    """

    SATISFIED = "satisfied"
    MISSING = "missing"
    FAILED = "failed"
    REVIEW_REQUIRED = "review_required"
    NOT_APPLICABLE = "not_applicable"


class OriginMissingFieldPrompt(BaseModel):
    """Prompt for one missing origin evidence field.

    Args:
        field: Stable evidence field that should be collected.
        prompt: Reviewer-facing prompt for the missing fact.
        requirement_ids: Checklist requirements blocked by this missing fact.
    """

    field: OriginEvidenceField
    prompt: str
    requirement_ids: list[str] = Field(default_factory=list)


class OriginEvidenceChecklistItem(BaseModel):
    """Reviewable checklist item connecting evidence to a rule requirement.

    Args:
        requirement_id: Stable checklist requirement identifier.
        requirement_kind: PSR, supporting evidence, or claim-formality requirement.
        label: Human-readable requirement label.
        status: Deterministic evidence status.
        evidence_fields: Evidence fields that support the requirement.
        evidence_types: Document evidence types that can satisfy the requirement.
        prompt: Reviewer-facing prompt when evidence is missing or needs review.
        alternative_index: One-based PSR alternative index, when applicable.
        criterion_type: Parsed criterion type for PSR requirements.
        rule_text: Rule text associated with the requirement.
        evidence_summary: Short summary of supplied evidence.
        missing_fields: Evidence fields still needed.
        failed_evidence: Evidence values or materials causing failure.
        blocking: Whether preference should not be claimed until resolved.
        evaluation_status: Underlying deterministic evaluator status, when available.
    """

    requirement_id: str
    requirement_kind: OriginEvidenceRequirementKind
    label: str
    status: OriginEvidenceRequirementStatus
    evidence_fields: list[OriginEvidenceField] = Field(default_factory=list)
    evidence_types: list[OriginEvidenceType] = Field(default_factory=list)
    prompt: str = ""
    alternative_index: int | None = None
    criterion_type: PsrCriterionType | None = None
    rule_text: str = ""
    evidence_summary: str = ""
    missing_fields: list[OriginEvidenceField] = Field(default_factory=list)
    failed_evidence: list[str] = Field(default_factory=list)
    blocking: bool = True
    evaluation_status: CriterionEvaluationStatus | None = None

    @computed_field  # type: ignore[misc]
    @property
    def evidence_status(self) -> EvidenceStatus:
        """Return UI-facing evidence status values.

        Returns:
            Evidence status constrained to the shared ``EvidenceStatus`` type.
        """

        if self.status == OriginEvidenceRequirementStatus.SATISFIED:
            return "present"
        if self.status == OriginEvidenceRequirementStatus.MISSING:
            return "missing"
        if self.status == OriginEvidenceRequirementStatus.NOT_APPLICABLE:
            return "not_applicable"
        return "needs_review"


class OriginEvidenceChecklistRequest(BaseModel):
    """Input for deterministic origin evidence-to-rule matching.

    Args:
        evaluation_request: Structured request consumed by the deterministic PSR evaluator.
        input_hs_codes: Input HS codes supplied separately from BOM material rows.
        supplier_declarations_available: Shipment-level supplier declaration flag.
        proof_of_origin_available: Whether formal proof of origin is available.
        proof_of_origin_type: Proof type, such as EUR.1 or statement on origin.
        accepted_proofs: Explicit accepted proof types; agreement defaults are used when empty.
        direct_transport: Whether direct transport or non-alteration is evidenced.
        direct_transport_evidence: Transport evidence snippets or document references.
        cumulation_type: Explicit cumulation type override when not derivable from the agreement.
        cumulation_partner_proof_available: Proof of origin from the cumulating partner.
        pem_rule_compatibility_confirmed: Whether diagonal PEM rule compatibility was checked.
        long_term_supplier_declaration_available: Long-term supplier declaration for repeated supplies.
        repeated_supplies: Whether the origin claim covers repeated supplier deliveries.
        language: Optional language for reviewer-facing labels and prompts.
    """

    evaluation_request: DeterministicOriginEvaluationRequest
    input_hs_codes: list[str] = Field(default_factory=list)
    supplier_declarations_available: bool | None = None
    proof_of_origin_available: bool | None = None
    proof_of_origin_type: str | None = None
    accepted_proofs: list[str] = Field(default_factory=list)
    direct_transport: bool | None = None
    direct_transport_evidence: list[str] = Field(default_factory=list)
    cumulation_type: CumulationType | None = None
    cumulation_partner_proof_available: bool | None = None
    pem_rule_compatibility_confirmed: bool | None = None
    long_term_supplier_declaration_available: bool | None = None
    repeated_supplies: bool = False
    language: str | None = None

    @field_validator("input_hs_codes")
    @classmethod
    def _normalize_input_hs_codes(cls, value: list[str]) -> list[str]:
        return _dedupe([_digits_only(code) for code in value if _digits_only(code)])


class OriginEvidenceChecklistResult(BaseModel):
    """Reviewable origin compliance checklist.

    Args:
        status: Underlying deterministic PSR status.
        evaluation: Full deterministic PSR audit trail.
        checklist_items: Evidence requirements tied to PSR and claim formalities.
        missing_field_prompts: Deduplicated prompts for missing evidence fields.
        missing_fields: Deduplicated missing evidence fields.
        review_required: Whether any blocking item requires reviewer action.
        can_claim_preference: Tri-state claim readiness after PSR, proof, and transport checks.
    """

    status: DeterministicOriginStatus
    evaluation: DeterministicOriginEvaluationResult
    checklist_items: list[OriginEvidenceChecklistItem] = Field(default_factory=list)
    missing_field_prompts: list[OriginMissingFieldPrompt] = Field(default_factory=list)
    missing_fields: list[OriginEvidenceField] = Field(default_factory=list)
    review_required: bool = False
    can_claim_preference: bool | None = None


_TARIFF_SHIFT_TYPES = {
    PsrCriterionType.CC,
    PsrCriterionType.CTH,
    PsrCriterionType.CTSH,
}
_VALUE_TYPES = {
    PsrCriterionType.MAX_NOM,
    PsrCriterionType.VALUE_ADDED,
}
_PROCESS_TYPES = {
    PsrCriterionType.SPECIFIC_PROCESS,
    PsrCriterionType.TEXTILE_PROCESS,
}
_READY_STATUSES = {
    OriginEvidenceRequirementStatus.SATISFIED,
    OriginEvidenceRequirementStatus.NOT_APPLICABLE,
}


def build_origin_evidence_checklist(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistResult:
    """Build a reviewable evidence checklist for a preferential-origin claim.

    Args:
        request: Structured PSR facts plus proof and transport evidence.

    Returns:
        Checklist result connecting supplied and missing evidence to rule requirements.
    """

    evaluation = evaluate_origin_deterministically(request.evaluation_request)
    checklist_items = _build_psr_items(request, evaluation)
    checklist_items.append(_build_insufficient_operations_item(request, evaluation))
    checklist_items.append(_build_supplier_declaration_item(request, evaluation))
    checklist_items.extend(_build_cumulation_items(request))
    checklist_items.append(_build_proof_item(request))
    checklist_items.append(_build_transport_item(request))
    checklist_items = _localize_checklist_items(checklist_items, request.language)

    missing_field_prompts = _build_missing_prompts(request, checklist_items)
    missing_fields = _dedupe_fields(
        [
            field
            for item in checklist_items
            if item.status == OriginEvidenceRequirementStatus.MISSING
            for field in item.missing_fields
        ]
    )
    review_required = any(
        item.blocking and item.status not in _READY_STATUSES for item in checklist_items
    )

    return OriginEvidenceChecklistResult(
        status=evaluation.status,
        evaluation=evaluation,
        checklist_items=checklist_items,
        missing_field_prompts=missing_field_prompts,
        missing_fields=missing_fields,
        review_required=review_required,
        can_claim_preference=_claim_preference_state(evaluation, checklist_items),
    )


def origin_evidence_checklist_to_view(
    result: OriginEvidenceChecklistResult,
) -> OriginEvidenceChecklistView:
    """Convert the origin-domain checklist into a UI-safe core payload.

    Args:
        result: Full deterministic checklist result.

    Returns:
        Core checklist view with shared evidence status and evidence types.
    """

    return OriginEvidenceChecklistView(
        checklist_items=[
            OriginEvidenceChecklistViewItem(
                requirement_id=item.requirement_id,
                label=item.label,
                status=item.evidence_status,
                evidence_types=list(item.evidence_types),
                prompt=item.prompt,
                evidence_summary=item.evidence_summary,
                blocking=item.blocking,
            )
            for item in result.checklist_items
        ],
        missing_fields=[field.value for field in result.missing_fields],
        review_required=result.review_required,
        can_claim_preference=result.can_claim_preference,
    )


def _build_psr_items(
    request: OriginEvidenceChecklistRequest,
    evaluation: DeterministicOriginEvaluationResult,
) -> list[OriginEvidenceChecklistItem]:
    items: list[OriginEvidenceChecklistItem] = []
    passing_alternative_indexes = _passing_alternative_indexes(evaluation)
    for alternative in evaluation.parsed_alternatives:
        for condition in alternative.conditions:
            criterion_result = _find_criterion_result(
                evaluation,
                condition.criterion_type,
                alternative.alternative_index,
            )
            blocking = _psr_condition_blocks_claim(
                evaluation,
                condition,
                alternative.alternative_index,
                criterion_result,
                passing_alternative_indexes,
            )
            items.append(
                _build_condition_item(
                    request,
                    condition,
                    alternative.alternative_index,
                    criterion_result,
                    blocking,
                )
            )

    for result in evaluation.criterion_results:
        if result.criterion_type != PsrCriterionType.TOLERANCE:
            continue
        blocking = _tolerance_blocks_claim(
            evaluation,
            result.alternative_index,
            passing_alternative_indexes,
        )
        items.append(_build_tolerance_item(request, result, blocking))
    return items


def _build_condition_item(
    request: OriginEvidenceChecklistRequest,
    condition: ParsedPsrCondition,
    alternative_index: int,
    criterion_result: CriterionEvaluation | None,
    blocking: bool,
) -> OriginEvidenceChecklistItem:
    fields = _fields_for_condition_result(condition.criterion_type, criterion_result)
    missing_fields = _missing_fields_for_condition(request, condition, criterion_result)
    status = _status_for_condition(criterion_result, missing_fields)
    return OriginEvidenceChecklistItem(
        requirement_id=f"psr:alt-{alternative_index}:{condition.criterion_type.value}",
        requirement_kind=OriginEvidenceRequirementKind.PSR,
        label=_condition_label(condition.criterion_type),
        status=status,
        evidence_fields=fields,
        evidence_types=_evidence_types_for_condition(condition.criterion_type),
        prompt=_prompt_for_condition_result(condition.criterion_type, criterion_result),
        alternative_index=alternative_index,
        criterion_type=condition.criterion_type,
        rule_text=condition.raw_text,
        evidence_summary=_condition_evidence_summary(request, condition.criterion_type),
        missing_fields=missing_fields,
        failed_evidence=list(criterion_result.failed_materials) if criterion_result else [],
        blocking=blocking,
        evaluation_status=criterion_result.status if criterion_result else None,
    )


def _build_tolerance_item(
    request: OriginEvidenceChecklistRequest,
    criterion_result: CriterionEvaluation,
    blocking: bool,
) -> OriginEvidenceChecklistItem:
    missing_fields = _missing_fields_from_information(criterion_result.missing_information)
    if missing_fields:
        status = OriginEvidenceRequirementStatus.MISSING
    else:
        status = _status_from_evaluation_status(criterion_result.status)

    evidence_fields = _tolerance_evidence_fields(missing_fields, criterion_result)

    return OriginEvidenceChecklistItem(
        requirement_id=f"psr:alt-{criterion_result.alternative_index}:tolerance",
        requirement_kind=OriginEvidenceRequirementKind.PSR,
        label="Tolerance rescue check",
        status=status,
        evidence_fields=evidence_fields,
        evidence_types=_evidence_types_for_fields(evidence_fields),
        prompt=_prompt_for_tolerance(criterion_result),
        alternative_index=criterion_result.alternative_index,
        criterion_type=PsrCriterionType.TOLERANCE,
        rule_text=criterion_result.rule_text or "Tolerance / de minimis check",
        evidence_summary=_tolerance_evidence_summary(request, evidence_fields),
        missing_fields=missing_fields,
        failed_evidence=list(criterion_result.failed_materials),
        blocking=blocking,
        evaluation_status=criterion_result.status,
    )


def _build_insufficient_operations_item(
    request: OriginEvidenceChecklistRequest,
    evaluation: DeterministicOriginEvaluationResult,
) -> OriginEvidenceChecklistItem:
    criterion_result = _find_criterion_result(
        evaluation,
        PsrCriterionType.INSUFFICIENT_OPERATIONS,
        None,
    )
    evaluation_request = request.evaluation_request
    if evaluation_request.is_wholly_obtained is True:
        status = OriginEvidenceRequirementStatus.NOT_APPLICABLE
        missing_fields: list[OriginEvidenceField] = []
    elif _has_manufacturing_notes(request):
        status = (
            _status_from_evaluation_status(criterion_result.status)
            if criterion_result is not None
            else OriginEvidenceRequirementStatus.SATISFIED
        )
        missing_fields = []
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.MANUFACTURING_NOTES]

    return OriginEvidenceChecklistItem(
        requirement_id="core:insufficient_operations",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Insufficient operations screen",
        status=status,
        evidence_fields=[OriginEvidenceField.MANUFACTURING_NOTES],
        evidence_types=["manufacturing_statement"],
        prompt="Provide manufacturing notes showing the processing steps and production location.",
        criterion_type=PsrCriterionType.INSUFFICIENT_OPERATIONS,
        rule_text="Core origin requirement: processing must not be limited to insufficient operations.",
        evidence_summary=_manufacturing_evidence_summary(request),
        missing_fields=missing_fields,
        failed_evidence=list(criterion_result.failed_materials) if criterion_result else [],
        evaluation_status=criterion_result.status if criterion_result else None,
    )


def _build_supplier_declaration_item(
    request: OriginEvidenceChecklistRequest,
    evaluation: DeterministicOriginEvaluationResult,
) -> OriginEvidenceChecklistItem:
    relevant_materials = [
        material
        for material in request.evaluation_request.materials
        if material.origin_status
        in {MaterialOriginStatus.ORIGINATING, MaterialOriginStatus.CUMULATED}
    ]
    criterion_result = _find_criterion_result(
        evaluation,
        PsrCriterionType.CUMULATION,
        None,
    )
    supplier_declarations_available = _supplier_declarations_available(request)

    if not relevant_materials and not _cumulation_claimed(request):
        status = OriginEvidenceRequirementStatus.NOT_APPLICABLE
        missing_fields: list[OriginEvidenceField] = []
        blocking = False
    elif supplier_declarations_available:
        status = (
            _status_from_evaluation_status(criterion_result.status)
            if criterion_result is not None
            else OriginEvidenceRequirementStatus.SATISFIED
        )
        missing_fields = []
        blocking = True
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.SUPPLIER_DECLARATION]
        blocking = True

    return OriginEvidenceChecklistItem(
        requirement_id="support:supplier_declarations",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Supplier declarations for originating inputs",
        status=status,
        evidence_fields=[OriginEvidenceField.SUPPLIER_DECLARATION],
        evidence_types=["supplier_declaration"],
        prompt="Provide supplier declarations for originating or cumulated input materials.",
        criterion_type=PsrCriterionType.CUMULATION if _cumulation_claimed(request) else None,
        rule_text="Supplier declarations support originating status and cumulation claims.",
        evidence_summary=_supplier_evidence_summary(relevant_materials),
        missing_fields=missing_fields,
        failed_evidence=list(criterion_result.failed_materials) if criterion_result else [],
        blocking=blocking,
        evaluation_status=criterion_result.status if criterion_result else None,
    )


def _build_proof_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    accepted_proofs = _accepted_proofs(request)
    if request.proof_of_origin_available is False:
        status = OriginEvidenceRequirementStatus.FAILED
        missing_fields: list[OriginEvidenceField] = []
        failed_evidence = ["Proof of origin is absent."]
    elif request.proof_of_origin_available is None or not request.proof_of_origin_type:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.PROOF_OF_ORIGIN]
        failed_evidence = []
    elif accepted_proofs and not _proof_type_matches(
        request.proof_of_origin_type,
        accepted_proofs,
    ):
        status = OriginEvidenceRequirementStatus.FAILED
        missing_fields = []
        failed_evidence = [
            f"Proof type {request.proof_of_origin_type} is not accepted."
        ]
    else:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields = []
        failed_evidence = []

    proof_hint = _accepted_proofs_hint(accepted_proofs)
    return OriginEvidenceChecklistItem(
        requirement_id="claim:proof_of_origin",
        requirement_kind=OriginEvidenceRequirementKind.CLAIM_FORMALITY,
        label="Proof of origin",
        status=status,
        evidence_fields=[OriginEvidenceField.PROOF_OF_ORIGIN],
        evidence_types=_proof_evidence_types(accepted_proofs),
        prompt=f"Provide accepted proof of origin{proof_hint}.",
        rule_text="Preference claims require valid proof of origin.",
        evidence_summary=_proof_evidence_summary(request),
        missing_fields=missing_fields,
        failed_evidence=failed_evidence,
    )


def _build_transport_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    if request.direct_transport is True:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields: list[OriginEvidenceField] = []
        failed_evidence: list[str] = []
    elif request.direct_transport_evidence:
        status = OriginEvidenceRequirementStatus.REVIEW_REQUIRED
        missing_fields = []
        failed_evidence = []
    elif request.direct_transport is False:
        status = OriginEvidenceRequirementStatus.FAILED
        missing_fields = []
        failed_evidence = ["Direct transport or non-alteration is not evidenced."]
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.DIRECT_TRANSPORT]
        failed_evidence = []

    return OriginEvidenceChecklistItem(
        requirement_id="claim:direct_transport",
        requirement_kind=OriginEvidenceRequirementKind.CLAIM_FORMALITY,
        label="Direct transport / non-alteration",
        status=status,
        evidence_fields=[OriginEvidenceField.DIRECT_TRANSPORT],
        evidence_types=["direct_transport", "non_alteration"],
        prompt=(
            "Provide direct transport or non-alteration evidence, such as a "
            "through transport document or customs control certificate."
        ),
        rule_text="Preference claims require direct transport or non-alteration evidence.",
        evidence_summary=_transport_evidence_summary(request),
        missing_fields=missing_fields,
        failed_evidence=failed_evidence,
    )


def _build_cumulation_items(
    request: OriginEvidenceChecklistRequest,
) -> list[OriginEvidenceChecklistItem]:
    if not _cumulation_claimed(request):
        return []

    cumulation_type = _resolve_cumulation_type(request)
    if cumulation_type == CumulationType.BILATERAL:
        items = [_build_bilateral_cumulation_item(request)]
    elif cumulation_type == CumulationType.DIAGONAL:
        items = [
            _build_diagonal_partner_proof_item(request),
            _build_diagonal_pem_compatibility_item(request),
        ]
    elif cumulation_type == CumulationType.FULL:
        items = [_build_full_cumulation_item(request)]
    else:
        items = [_build_unknown_cumulation_item(request)]

    if _repeated_supplies(request):
        items.append(_build_long_term_supplier_declaration_item(request))
    return items


def _build_bilateral_cumulation_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    supplier_available = _supplier_declarations_available(request)
    partner_proof_available = _cumulation_partner_proof_available(request)
    if supplier_available or partner_proof_available is True:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields: list[OriginEvidenceField] = []
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.SUPPLIER_DECLARATION]

    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:bilateral_supplier_proof",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Bilateral cumulation supplier proof",
        status=status,
        evidence_fields=[
            OriginEvidenceField.SUPPLIER_DECLARATION,
            OriginEvidenceField.PROOF_OF_ORIGIN,
        ],
        evidence_types=["supplier_declaration", "statement_on_origin"],
        prompt=(
            "Provide supplier declarations or an applicable origin statement "
            "for materials cumulated from the bilateral partner."
        ),
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Bilateral cumulation requires proof that partner inputs are originating.",
        evidence_summary=_cumulation_materials_summary(request),
        missing_fields=missing_fields,
    )


def _build_diagonal_partner_proof_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    partner_proof_available = _cumulation_partner_proof_available(request)
    if partner_proof_available is True:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields: list[OriginEvidenceField] = []
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.PROOF_OF_ORIGIN]

    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:diagonal_partner_proof",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Diagonal cumulation partner proof",
        status=status,
        evidence_fields=[OriginEvidenceField.PROOF_OF_ORIGIN],
        evidence_types=["eur_med", "eur1", "statement_on_origin"],
        prompt=(
            "Provide proof of origin from the cumulating partner, such as "
            "EUR-MED, EUR.1, or an accepted origin statement."
        ),
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Diagonal cumulation requires proof of origin from the cumulating partner.",
        evidence_summary=_cumulation_materials_summary(request),
        missing_fields=missing_fields,
    )


def _build_diagonal_pem_compatibility_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    if not _requires_pem_rule_compatibility(request):
        status = OriginEvidenceRequirementStatus.NOT_APPLICABLE
        missing_fields: list[OriginEvidenceField] = []
        prompt = "PEM rule compatibility is not required for this non-PEM diagonal claim."
        failed_evidence: list[str] = []
    elif _pem_rule_compatibility_confirmed(request) is True:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields = []
        prompt = "Keep the PEM rule-compatibility evidence with the origin file."
        failed_evidence = []
    elif _pem_rule_compatibility_confirmed(request) is False:
        status = OriginEvidenceRequirementStatus.FAILED
        missing_fields = []
        prompt = "PEM diagonal cumulation cannot be claimed until rule compatibility is confirmed."
        failed_evidence = ["PEM rule compatibility was marked not confirmed."]
    else:
        status = OriginEvidenceRequirementStatus.REVIEW_REQUIRED
        missing_fields = [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
        prompt = "Confirm that the cumulating PEM partner applies compatible product-specific rules."
        failed_evidence = []

    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:diagonal_pem_rule_compatibility",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="PEM rule compatibility",
        status=status,
        evidence_fields=[OriginEvidenceField.MANUAL_LEGAL_REVIEW],
        evidence_types=["other"],
        prompt=prompt,
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Diagonal PEM cumulation requires compatible origin rules across cumulating partners.",
        evidence_summary=_cumulation_zone_summary(request),
        missing_fields=missing_fields,
        failed_evidence=failed_evidence,
    )


def _build_full_cumulation_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    if _has_manufacturing_notes(request):
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields: list[OriginEvidenceField] = []
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.MANUFACTURING_NOTES]

    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:full_manufacturing_operations",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Full cumulation manufacturing evidence",
        status=status,
        evidence_fields=[OriginEvidenceField.MANUFACTURING_NOTES],
        evidence_types=["manufacturing_statement"],
        prompt=(
            "Provide manufacturing-operation evidence from the cumulating parties "
            "so full cumulation can count processing across the chain."
        ),
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Full cumulation requires evidence of manufacturing operations in the cumulation zone.",
        evidence_summary=_manufacturing_evidence_summary(request),
        missing_fields=missing_fields,
    )


def _build_long_term_supplier_declaration_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    if _long_term_supplier_declaration_available(request) is True:
        status = OriginEvidenceRequirementStatus.SATISFIED
        missing_fields: list[OriginEvidenceField] = []
    else:
        status = OriginEvidenceRequirementStatus.MISSING
        missing_fields = [OriginEvidenceField.SUPPLIER_DECLARATION]

    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:long_term_supplier_declaration",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Long-term supplier declaration",
        status=status,
        evidence_fields=[OriginEvidenceField.SUPPLIER_DECLARATION],
        evidence_types=["long_term_supplier_declaration"],
        prompt="Provide a long-term supplier declaration for repeated supplies.",
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Repeated supplies should be supported by a long-term supplier declaration.",
        evidence_summary=_cumulation_materials_summary(request),
        missing_fields=missing_fields,
    )


def _build_unknown_cumulation_item(
    request: OriginEvidenceChecklistRequest,
) -> OriginEvidenceChecklistItem:
    return OriginEvidenceChecklistItem(
        requirement_id="support:cumulation:type_review",
        requirement_kind=OriginEvidenceRequirementKind.SUPPORTING_EVIDENCE,
        label="Cumulation type review",
        status=OriginEvidenceRequirementStatus.REVIEW_REQUIRED,
        evidence_fields=[OriginEvidenceField.MANUAL_LEGAL_REVIEW],
        evidence_types=["other"],
        prompt="Confirm whether the claim uses bilateral, diagonal, or full cumulation.",
        criterion_type=PsrCriterionType.CUMULATION,
        rule_text="Cumulation requirements depend on the agreement and cumulation type.",
        evidence_summary=_cumulation_materials_summary(request),
        missing_fields=[OriginEvidenceField.MANUAL_LEGAL_REVIEW],
    )


def _fields_for_condition(
    criterion_type: PsrCriterionType,
) -> list[OriginEvidenceField]:
    if criterion_type == PsrCriterionType.WHOLLY_OBTAINED:
        return [OriginEvidenceField.WHOLLY_OBTAINED_STATUS]
    if criterion_type in _TARIFF_SHIFT_TYPES:
        return [
            OriginEvidenceField.BOM_COMPONENTS,
            OriginEvidenceField.INPUT_HS_CODES,
        ]
    if criterion_type in _VALUE_TYPES:
        return [
            OriginEvidenceField.BOM_COMPONENTS,
            OriginEvidenceField.MATERIAL_VALUES,
            OriginEvidenceField.EXW_VALUE,
        ]
    if criterion_type in _PROCESS_TYPES:
        return [
            OriginEvidenceField.BOM_COMPONENTS,
            OriginEvidenceField.MANUFACTURING_NOTES,
        ]
    if criterion_type == PsrCriterionType.UNSUPPORTED:
        return [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    return []


def _fields_for_condition_result(
    criterion_type: PsrCriterionType,
    criterion_result: CriterionEvaluation | None,
) -> list[OriginEvidenceField]:
    if criterion_result is not None and criterion_result.reason_code == "threshold_boundary_manual_review":
        return [OriginEvidenceField.MANUAL_LEGAL_REVIEW]
    return _fields_for_condition(criterion_type)


def _missing_fields_for_condition(
    request: OriginEvidenceChecklistRequest,
    condition: ParsedPsrCondition,
    criterion_result: CriterionEvaluation | None,
) -> list[OriginEvidenceField]:
    missing_fields: list[OriginEvidenceField] = []
    criterion_type = condition.criterion_type
    evaluation_request = request.evaluation_request

    if criterion_type == PsrCriterionType.WHOLLY_OBTAINED:
        if evaluation_request.is_wholly_obtained is None:
            missing_fields.append(OriginEvidenceField.WHOLLY_OBTAINED_STATUS)
    elif criterion_type in _TARIFF_SHIFT_TYPES:
        if not _has_complete_bom(request):
            missing_fields.append(OriginEvidenceField.BOM_COMPONENTS)
        if not _has_input_hs_codes_for_materials(request, criterion_type):
            missing_fields.append(OriginEvidenceField.INPUT_HS_CODES)
    elif criterion_type in _VALUE_TYPES:
        if not _has_complete_bom(request):
            missing_fields.append(OriginEvidenceField.BOM_COMPONENTS)
        if not _has_exw_value(request):
            missing_fields.append(OriginEvidenceField.EXW_VALUE)
        if not _has_material_values(request):
            missing_fields.append(OriginEvidenceField.MATERIAL_VALUES)
    elif criterion_type in _PROCESS_TYPES:
        if not _has_complete_bom(request):
            missing_fields.append(OriginEvidenceField.BOM_COMPONENTS)
        if not _has_manufacturing_notes(request):
            missing_fields.append(OriginEvidenceField.MANUFACTURING_NOTES)
    elif criterion_type == PsrCriterionType.UNSUPPORTED:
        missing_fields.append(OriginEvidenceField.MANUAL_LEGAL_REVIEW)

    if criterion_result is not None:
        missing_fields.extend(
            _missing_fields_from_information(criterion_result.missing_information)
        )
    return _dedupe_fields(missing_fields)


def _missing_fields_from_information(values: list[str]) -> list[OriginEvidenceField]:
    fields: list[OriginEvidenceField] = []
    for value in values:
        lowered = value.lower()
        if "supplier declaration" in lowered:
            fields.append(OriginEvidenceField.SUPPLIER_DECLARATION)
        elif "finished product hs" in lowered:
            fields.append(OriginEvidenceField.PRODUCT_HS_CODE)
        elif "hs code" in lowered or "hs heading" in lowered or "heading" in lowered:
            fields.append(OriginEvidenceField.INPUT_HS_CODES)
        elif "bom" in lowered or "bill of materials" in lowered:
            fields.append(OriginEvidenceField.BOM_COMPONENTS)
        elif "product_value" in lowered or "product value" in lowered:
            fields.append(OriginEvidenceField.EXW_VALUE)
        elif "values for" in lowered or "material values" in lowered:
            fields.append(OriginEvidenceField.MATERIAL_VALUES)
        elif "total_weight" in lowered or "weight" in lowered:
            fields.append(OriginEvidenceField.TOTAL_WEIGHT)
        elif "manufacturing" in lowered or "operation" in lowered or "process" in lowered:
            fields.append(OriginEvidenceField.MANUFACTURING_NOTES)
        elif "unsupported" in lowered or "manual legal review" in lowered:
            fields.append(OriginEvidenceField.MANUAL_LEGAL_REVIEW)
    return _dedupe_fields(fields)


def _status_for_condition(
    criterion_result: CriterionEvaluation | None,
    missing_fields: list[OriginEvidenceField],
) -> OriginEvidenceRequirementStatus:
    if missing_fields:
        return OriginEvidenceRequirementStatus.MISSING
    if criterion_result is None:
        return OriginEvidenceRequirementStatus.REVIEW_REQUIRED
    return _status_from_evaluation_status(criterion_result.status)


def _status_from_evaluation_status(
    status: CriterionEvaluationStatus,
) -> OriginEvidenceRequirementStatus:
    if status == CriterionEvaluationStatus.PASSED:
        return OriginEvidenceRequirementStatus.SATISFIED
    if status == CriterionEvaluationStatus.FAILED:
        return OriginEvidenceRequirementStatus.FAILED
    if status == CriterionEvaluationStatus.REQUIRES_MORE_INFO:
        return OriginEvidenceRequirementStatus.MISSING
    return OriginEvidenceRequirementStatus.NOT_APPLICABLE


def _find_criterion_result(
    evaluation: DeterministicOriginEvaluationResult,
    criterion_type: PsrCriterionType,
    alternative_index: int | None,
) -> CriterionEvaluation | None:
    for result in evaluation.criterion_results:
        if result.criterion_type != criterion_type:
            continue
        if result.alternative_index == alternative_index:
            return result
    if alternative_index is not None:
        for result in evaluation.criterion_results:
            if result.criterion_type == criterion_type and result.alternative_index is None:
                return result
    return None


def _passing_alternative_indexes(
    evaluation: DeterministicOriginEvaluationResult,
) -> list[int]:
    passing_indexes: list[int] = []
    if evaluation.status != DeterministicOriginStatus.LIKELY_QUALIFIES:
        return passing_indexes

    for alternative in evaluation.parsed_alternatives:
        tolerance_passed = _tolerance_passed_for_alternative(
            evaluation,
            alternative.alternative_index,
        )
        alternative_passed = True
        for condition in alternative.conditions:
            result = _find_criterion_result(
                evaluation,
                condition.criterion_type,
                alternative.alternative_index,
            )
            if result is not None and result.status == CriterionEvaluationStatus.PASSED:
                continue
            if (
                result is not None
                and result.status == CriterionEvaluationStatus.FAILED
                and tolerance_passed
            ):
                continue
            alternative_passed = False
            break
        if alternative_passed:
            passing_indexes.append(alternative.alternative_index)
    return passing_indexes


def _psr_condition_blocks_claim(
    evaluation: DeterministicOriginEvaluationResult,
    condition: ParsedPsrCondition,
    alternative_index: int,
    criterion_result: CriterionEvaluation | None,
    passing_alternative_indexes: list[int],
) -> bool:
    if evaluation.status != DeterministicOriginStatus.LIKELY_QUALIFIES:
        return True
    if passing_alternative_indexes and alternative_index not in passing_alternative_indexes:
        return False
    return not (
        criterion_result is not None
        and criterion_result.status == CriterionEvaluationStatus.FAILED
        and condition.criterion_type in _TARIFF_SHIFT_TYPES | _PROCESS_TYPES
        and _tolerance_passed_for_alternative(evaluation, alternative_index)
    )


def _tolerance_blocks_claim(
    evaluation: DeterministicOriginEvaluationResult,
    alternative_index: int | None,
    passing_alternative_indexes: list[int],
) -> bool:
    if evaluation.status != DeterministicOriginStatus.LIKELY_QUALIFIES:
        return True
    if alternative_index is None or not passing_alternative_indexes:
        return True
    return alternative_index in passing_alternative_indexes


def _tolerance_passed_for_alternative(
    evaluation: DeterministicOriginEvaluationResult,
    alternative_index: int,
) -> bool:
    return any(
        result.criterion_type == PsrCriterionType.TOLERANCE
        and result.alternative_index == alternative_index
        and result.status == CriterionEvaluationStatus.PASSED
        for result in evaluation.criterion_results
    )


def _condition_label(criterion_type: PsrCriterionType) -> str:
    labels = {
        PsrCriterionType.WHOLLY_OBTAINED: "Wholly obtained criterion",
        PsrCriterionType.CC: "Change of chapter PSR",
        PsrCriterionType.CTH: "Change of tariff heading PSR",
        PsrCriterionType.CTSH: "Change of tariff subheading PSR",
        PsrCriterionType.MAX_NOM: "Maximum non-originating materials PSR",
        PsrCriterionType.VALUE_ADDED: "Value-added content PSR",
        PsrCriterionType.SPECIFIC_PROCESS: "Specific manufacturing process PSR",
        PsrCriterionType.TEXTILE_PROCESS: "Textile processing PSR",
        PsrCriterionType.UNSUPPORTED: "Unsupported PSR text",
    }
    return labels.get(criterion_type, f"{criterion_type.value} requirement")


def _prompt_for_condition(criterion_type: PsrCriterionType) -> str:
    if criterion_type in _TARIFF_SHIFT_TYPES:
        return "Provide a complete BOM with HS codes for all non-originating input materials."
    if criterion_type in _VALUE_TYPES:
        return "Provide EXW value plus values for all non-originating input materials."
    if criterion_type in _PROCESS_TYPES:
        return "Provide manufacturing notes showing the process required by the PSR."
    if criterion_type == PsrCriterionType.WHOLLY_OBTAINED:
        return "Confirm whether the finished product is wholly obtained."
    if criterion_type == PsrCriterionType.UNSUPPORTED:
        return "Route this PSR text to manual legal review."
    return "Provide the evidence needed for this origin rule requirement."


def _prompt_for_condition_result(
    criterion_type: PsrCriterionType,
    criterion_result: CriterionEvaluation | None,
) -> str:
    if criterion_result is not None and criterion_result.reason_code == "threshold_boundary_manual_review":
        return "Route the threshold-boundary result to manual legal review before claiming preference."
    return _prompt_for_condition(criterion_type)


def _prompt_for_tolerance(criterion_result: CriterionEvaluation) -> str:
    if criterion_result.reason_code == "textile_chapter_requires_weight_tolerance":
        return (
            "Provide the applicable weight-based textile tolerance rule plus finished-product "
            "and non-conforming material weights."
        )
    if criterion_result.reason_code in {
        "agricultural_tolerance_requires_heading_details",
        "agricultural_tolerance_requires_process_details",
        "agricultural_tolerance_same_heading_only",
        "agricultural_tolerance_requires_agreement_rule",
    }:
        return (
            "Provide the agreement-specific agricultural tolerance rule, agricultural processing "
            "details, and HS headings for the finished product and non-conforming materials."
        )
    if criterion_result.reason_code == "exw_value_basis_required":
        return "Provide product and non-conforming material values on an EXW basis."
    if criterion_result.reason_code == "tolerance_requires_non_conforming_materials":
        return "Identify the non-conforming non-originating materials before applying tolerance."
    if criterion_result.reason_code == "threshold_boundary_manual_review":
        return "Route the threshold-boundary result to manual legal review before claiming tolerance."
    return "Provide the values or weights needed to test the applicable origin tolerance."


def _condition_evidence_summary(
    request: OriginEvidenceChecklistRequest,
    criterion_type: PsrCriterionType,
) -> str:
    if criterion_type in _TARIFF_SHIFT_TYPES:
        return _tariff_shift_evidence_summary(request)
    if criterion_type in _VALUE_TYPES:
        return _value_evidence_summary(request)
    if criterion_type in _PROCESS_TYPES:
        return _manufacturing_evidence_summary(request)
    if criterion_type == PsrCriterionType.WHOLLY_OBTAINED:
        value = request.evaluation_request.is_wholly_obtained
        return "Wholly obtained status: missing." if value is None else f"Wholly obtained status: {value}."
    if criterion_type == PsrCriterionType.UNSUPPORTED:
        return "Rule text is outside deterministic coverage."
    return ""


def _tariff_shift_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    non_originating_materials = _non_originating_materials(request.evaluation_request.materials)
    hs_codes = _material_and_input_hs_codes(request)
    hs_summary = ", ".join(hs_codes) if hs_codes else "none supplied"
    completeness = "complete" if request.evaluation_request.bom_complete else "incomplete"
    return (
        f"BOM is {completeness}; {len(non_originating_materials)} non-originating "
        f"materials; input HS codes: {hs_summary}."
    )


def _value_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    product_value = request.evaluation_request.product_value
    non_originating_value = _sum_known_values(
        _non_originating_materials(request.evaluation_request.materials)
    )
    product_text = "missing" if product_value is None else str(product_value)
    material_text = "missing" if non_originating_value is None else str(non_originating_value)
    return (
        f"Finished-product value: {product_text}; "
        f"non-originating material value: {material_text}."
    )


def _weight_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    total_weight = request.evaluation_request.total_weight_kg
    material_weights = [
        material.weight_kg
        for material in _non_originating_materials(request.evaluation_request.materials)
    ]
    total_text = "missing" if total_weight is None else str(total_weight)
    material_text = "missing" if any(weight is None for weight in material_weights) else str(sum(material_weights))
    return (
        f"Finished-product weight: {total_text}; "
        f"non-originating material weight: {material_text}."
    )


def _tolerance_evidence_summary(
    request: OriginEvidenceChecklistRequest,
    evidence_fields: list[OriginEvidenceField],
) -> str:
    parts: list[str] = []
    if OriginEvidenceField.TOTAL_WEIGHT in evidence_fields:
        parts.append(_weight_evidence_summary(request))
    if (
        OriginEvidenceField.EXW_VALUE in evidence_fields
        or OriginEvidenceField.MATERIAL_VALUES in evidence_fields
    ):
        parts.append(_value_evidence_summary(request))
    if OriginEvidenceField.INPUT_HS_CODES in evidence_fields:
        parts.append(_tariff_shift_evidence_summary(request))
    if OriginEvidenceField.MANUFACTURING_NOTES in evidence_fields:
        parts.append(_manufacturing_evidence_summary(request))
    return " ".join(parts) if parts else _value_evidence_summary(request)


def _tolerance_evidence_fields(
    missing_fields: list[OriginEvidenceField],
    criterion_result: CriterionEvaluation,
) -> list[OriginEvidenceField]:
    fields: list[OriginEvidenceField] = []
    if (
        criterion_result.reason_code == "textile_chapter_requires_weight_tolerance"
        or OriginEvidenceField.TOTAL_WEIGHT in missing_fields
    ):
        fields.append(OriginEvidenceField.TOTAL_WEIGHT)
    if (
        criterion_result.reason_code
        in {
            "agricultural_tolerance_requires_heading_details",
            "agricultural_tolerance_same_heading_only",
        }
        or OriginEvidenceField.INPUT_HS_CODES in missing_fields
    ):
        fields.append(OriginEvidenceField.INPUT_HS_CODES)
    if (
        criterion_result.reason_code
        in {
            "agricultural_tolerance_requires_heading_details",
            "agricultural_tolerance_requires_process_details",
            "agricultural_tolerance_same_heading_only",
        }
        or OriginEvidenceField.MANUFACTURING_NOTES in missing_fields
    ):
        fields.append(OriginEvidenceField.MANUFACTURING_NOTES)
    if not fields and criterion_result.reason_code == "threshold_boundary_manual_review":
        fields.append(OriginEvidenceField.MANUAL_LEGAL_REVIEW)
    if OriginEvidenceField.MANUAL_LEGAL_REVIEW in missing_fields:
        fields.append(OriginEvidenceField.MANUAL_LEGAL_REVIEW)
    if not fields:
        fields.extend(
            [
                OriginEvidenceField.EXW_VALUE,
                OriginEvidenceField.MATERIAL_VALUES,
            ]
        )
    return _dedupe_fields(fields)


def _manufacturing_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    operations = [
        operation.strip()
        for operation in request.evaluation_request.manufacturing_operations
        if operation.strip()
    ]
    if not operations:
        return "No manufacturing notes supplied."
    return f"{len(operations)} manufacturing operation(s) supplied."


def _supplier_evidence_summary(materials: list[OriginMaterial]) -> str:
    if not materials:
        return "No originating or cumulated input materials supplied."
    labels = ", ".join(_material_label(material) for material in materials)
    return f"Supplier declarations required for: {labels}."


def _proof_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    if request.proof_of_origin_available is False:
        return "Proof of origin marked absent."
    if request.proof_of_origin_available is None:
        return "Proof of origin availability not supplied."
    proof_type = request.proof_of_origin_type or "type missing"
    return f"Proof of origin supplied: {proof_type}."


def _transport_evidence_summary(request: OriginEvidenceChecklistRequest) -> str:
    if request.direct_transport is True:
        return "Direct transport/non-alteration confirmed."
    if request.direct_transport is False:
        return "Direct transport/non-alteration not satisfied."
    if request.direct_transport_evidence:
        return f"{len(request.direct_transport_evidence)} transport evidence item(s) need confirmation."
    return "No direct transport evidence supplied."


def _has_complete_bom(request: OriginEvidenceChecklistRequest) -> bool:
    return request.evaluation_request.bom_complete and bool(
        request.evaluation_request.materials or request.input_hs_codes
    )


def _has_input_hs_codes_for_materials(
    request: OriginEvidenceChecklistRequest,
    criterion_type: PsrCriterionType,
) -> bool:
    prefix_length = _tariff_shift_prefix_length(criterion_type)
    non_originating_materials = _non_originating_materials(request.evaluation_request.materials)
    if not non_originating_materials:
        return bool(request.input_hs_codes or request.evaluation_request.materials)
    return all(
        material.hs_code is not None and len(material.hs_code) >= prefix_length
        for material in non_originating_materials
    )


def _has_exw_value(request: OriginEvidenceChecklistRequest) -> bool:
    value = request.evaluation_request.product_value
    return value is not None and value > 0 and request.evaluation_request.value_basis == "exw"


def _has_material_values(request: OriginEvidenceChecklistRequest) -> bool:
    non_originating_materials = _non_originating_materials(request.evaluation_request.materials)
    return all(material.value is not None for material in non_originating_materials)


def _has_manufacturing_notes(request: OriginEvidenceChecklistRequest) -> bool:
    return any(
        operation.strip()
        for operation in request.evaluation_request.manufacturing_operations
    )


def _supplier_declarations_available(request: OriginEvidenceChecklistRequest) -> bool:
    if request.supplier_declarations_available is not None:
        return request.supplier_declarations_available
    claim = request.evaluation_request.cumulation
    return bool(claim is not None and claim.applied and claim.supplier_declarations_available)


def _cumulation_claimed(request: OriginEvidenceChecklistRequest) -> bool:
    claim = request.evaluation_request.cumulation
    return bool(claim is not None and claim.applied)


def _accepted_proofs(request: OriginEvidenceChecklistRequest) -> list[str]:
    if request.accepted_proofs:
        return list(request.accepted_proofs)
    agreement_slug = request.evaluation_request.agreement_slug
    if not agreement_slug:
        return []
    rules = get_agreement_rules(agreement_slug)
    if rules is None:
        return []
    return [proof.value for proof in rules.proof_requirements.accepted_proofs]


def _accepted_proofs_hint(accepted_proofs: list[str]) -> str:
    if not accepted_proofs:
        return ""
    return f" ({', '.join(accepted_proofs)})"


def _proof_type_matches(proof_type: str, accepted_proofs: list[str]) -> bool:
    proof_key = _proof_key(proof_type)
    accepted_keys = {_proof_key(value) for value in accepted_proofs}
    if proof_key in accepted_keys:
        return True
    statement_keys = {
        "statementonorigin",
        "originstatement",
        "statementoninvoice",
        "origindeclaration",
    }
    if proof_key in statement_keys and accepted_keys & statement_keys:
        return True
    if proof_key == "eur1" and "eur1" in accepted_keys:
        return True
    return proof_key == "eurmed" and "eurmed" in accepted_keys


def _proof_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _evidence_types_for_condition(
    criterion_type: PsrCriterionType,
) -> list[OriginEvidenceType]:
    return _evidence_types_for_fields(_fields_for_condition(criterion_type))


def _evidence_types_for_fields(
    fields: list[OriginEvidenceField],
) -> list[OriginEvidenceType]:
    evidence_types: list[OriginEvidenceType] = []
    for field in fields:
        if field == OriginEvidenceField.BOM_COMPONENTS:
            evidence_types.append("bom_component")
        elif field == OriginEvidenceField.INPUT_HS_CODES:
            evidence_types.append("input_hs_code")
        elif field == OriginEvidenceField.EXW_VALUE:
            evidence_types.append("exw_value")
        elif field == OriginEvidenceField.MANUFACTURING_NOTES:
            evidence_types.append("manufacturing_statement")
        elif field == OriginEvidenceField.SUPPLIER_DECLARATION:
            evidence_types.append("supplier_declaration")
        elif field == OriginEvidenceField.PROOF_OF_ORIGIN:
            evidence_types.extend(["eur1", "eur_med", "statement_on_origin", "rex"])
        elif field == OriginEvidenceField.DIRECT_TRANSPORT:
            evidence_types.extend(["direct_transport", "non_alteration"])
        elif field == OriginEvidenceField.MANUAL_LEGAL_REVIEW:
            evidence_types.append("other")
    return _dedupe(evidence_types)


def _proof_evidence_types(accepted_proofs: list[str]) -> list[OriginEvidenceType]:
    if not accepted_proofs:
        return ["eur1", "eur_med", "statement_on_origin", "rex"]

    evidence_types: list[OriginEvidenceType] = []
    for proof in accepted_proofs:
        proof_key = _proof_key(proof)
        if proof_key == "eur1":
            evidence_types.append("eur1")
        elif proof_key == "eurmed":
            evidence_types.append("eur_med")
        elif proof_key == "rex":
            evidence_types.append("rex")
        elif proof_key in {
            "statementonorigin",
            "statementoninvoice",
            "origindeclaration",
            "originstatement",
        }:
            evidence_types.append("statement_on_origin")
        else:
            evidence_types.append("other")
    return _dedupe(evidence_types)


def _resolve_cumulation_type(
    request: OriginEvidenceChecklistRequest,
) -> CumulationType | None:
    if request.cumulation_type is not None:
        return request.cumulation_type
    claim = request.evaluation_request.cumulation
    if claim is not None and claim.cumulation_type is not None:
        return claim.cumulation_type
    agreement_slug = request.evaluation_request.agreement_slug
    if agreement_slug:
        agreement_rules = get_agreement_rules(agreement_slug)
        if agreement_rules is not None:
            return agreement_rules.cumulation.cumulation_type
    return None


def _cumulation_partner_proof_available(
    request: OriginEvidenceChecklistRequest,
) -> bool | None:
    if request.cumulation_partner_proof_available is not None:
        return request.cumulation_partner_proof_available
    claim = request.evaluation_request.cumulation
    return claim.partner_origin_proof_available if claim is not None else None


def _pem_rule_compatibility_confirmed(
    request: OriginEvidenceChecklistRequest,
) -> bool | None:
    if request.pem_rule_compatibility_confirmed is not None:
        return request.pem_rule_compatibility_confirmed
    claim = request.evaluation_request.cumulation
    return claim.pem_rule_compatibility_confirmed if claim is not None else None


def _long_term_supplier_declaration_available(
    request: OriginEvidenceChecklistRequest,
) -> bool | None:
    if request.long_term_supplier_declaration_available is not None:
        return request.long_term_supplier_declaration_available
    claim = request.evaluation_request.cumulation
    if claim is None:
        return None
    return claim.long_term_supplier_declaration_available


def _repeated_supplies(request: OriginEvidenceChecklistRequest) -> bool:
    claim = request.evaluation_request.cumulation
    return request.repeated_supplies or bool(claim is not None and claim.repeated_supplies)


def _requires_pem_rule_compatibility(
    request: OriginEvidenceChecklistRequest,
) -> bool:
    if _resolve_cumulation_type(request) != CumulationType.DIAGONAL:
        return False
    agreement_slug = request.evaluation_request.agreement_slug
    if agreement_slug:
        agreement_rules = get_agreement_rules(agreement_slug)
        if agreement_rules is not None:
            zone = agreement_rules.cumulation.diagonal_zone or ""
            if "pem" in zone.lower() or "pan-euro-mediterranean" in zone.lower():
                return True
            return "pem" in agreement_rules.cumulation.notes.lower()
    claim = request.evaluation_request.cumulation
    claim_notes = claim.notes.lower() if claim is not None else ""
    return "pem" in claim_notes


def _cumulation_zone_summary(request: OriginEvidenceChecklistRequest) -> str:
    agreement_slug = request.evaluation_request.agreement_slug
    if agreement_slug:
        agreement_rules = get_agreement_rules(agreement_slug)
        if agreement_rules is not None:
            zone = agreement_rules.cumulation.diagonal_zone
            if zone:
                return f"Cumulation zone: {zone}."
    return "Cumulation zone evidence not supplied."


def _cumulation_materials_summary(request: OriginEvidenceChecklistRequest) -> str:
    materials = [
        material
        for material in request.evaluation_request.materials
        if material.origin_status == MaterialOriginStatus.CUMULATED
    ]
    if not materials:
        return "No cumulated materials supplied."
    labels = ", ".join(_material_label(material) for material in materials)
    return f"Cumulated materials: {labels}."


def _build_missing_prompts(
    request: OriginEvidenceChecklistRequest,
    checklist_items: list[OriginEvidenceChecklistItem],
) -> list[OriginMissingFieldPrompt]:
    requirement_ids_by_field: dict[OriginEvidenceField, list[str]] = {}
    for item in checklist_items:
        if item.status != OriginEvidenceRequirementStatus.MISSING:
            continue
        for field in item.missing_fields:
            requirement_ids_by_field.setdefault(field, [])
            requirement_ids_by_field[field].append(item.requirement_id)

    return [
        OriginMissingFieldPrompt(
            field=field,
            prompt=_prompt_for_field(field, request),
            requirement_ids=_dedupe(requirement_ids),
        )
        for field, requirement_ids in requirement_ids_by_field.items()
    ]


def _prompt_for_field(
    field: OriginEvidenceField,
    request: OriginEvidenceChecklistRequest,
) -> str:
    if _is_bg(request.language):
        prompts_bg = {
            OriginEvidenceField.PRODUCT_HS_CODE: "Посочете HS/CN/TARIC кода на готовия продукт.",
            OriginEvidenceField.WHOLLY_OBTAINED_STATUS: "Потвърдете дали стоките са изцяло получени.",
            OriginEvidenceField.BOM_COMPONENTS: (
                "Предоставете пълен BOM/списък на материалите с описания на компонентите, "
                "статус на произход, HS кодове и стойности."
            ),
            OriginEvidenceField.INPUT_HS_CODES: (
                "Посочете HS кодове/позиции за всеки непреференциален входящ материал, използван в производството."
            ),
            OriginEvidenceField.MATERIAL_VALUES: (
                "Посочете стойностите на всички непреференциални входящи материали на същата база като EXW."
            ),
            OriginEvidenceField.EXW_VALUE: "Посочете EXW стойността на готовия продукт.",
            OriginEvidenceField.TOTAL_WEIGHT: (
                "Посочете теглата на готовия продукт и входящите материали за проверката на текстилния толеранс."
            ),
            OriginEvidenceField.MANUFACTURING_NOTES: (
                "Предоставете производствени бележки с етапите на обработка, мястото на производство, "
                "конкретните земеделски процеси и дали операциите надхвърлят минимална обработка."
            ),
            OriginEvidenceField.SUPPLIER_DECLARATION: (
                "Предоставете декларации от доставчици за материали с произход или кумулирани материали."
            ),
            OriginEvidenceField.PROOF_OF_ORIGIN: (
                "Предоставете прието доказателство за произход"
                + (
                    f" ({', '.join(_accepted_proofs(request))})"
                    if _accepted_proofs(request)
                    else ""
                )
                + "."
            ),
            OriginEvidenceField.DIRECT_TRANSPORT: (
                "Предоставете доказателство за директен транспорт или неманипулация, например "
                "единен транспортен документ или сертификат за митнически контрол."
            ),
            OriginEvidenceField.MANUAL_LEGAL_REVIEW: (
                "Насочете това изискване за произход към ръчен правен преглед."
            ),
        }
        return prompts_bg[field]
    prompts = {
        OriginEvidenceField.PRODUCT_HS_CODE: "Provide the finished-product HS/CN/TARIC code.",
        OriginEvidenceField.WHOLLY_OBTAINED_STATUS: "Confirm whether the goods are wholly obtained.",
        OriginEvidenceField.BOM_COMPONENTS: (
            "Provide a complete BOM with component descriptions, origin status, "
            "HS codes, and values."
        ),
        OriginEvidenceField.INPUT_HS_CODES: (
            "Provide HS codes/headings for every non-originating input material used in production."
        ),
        OriginEvidenceField.MATERIAL_VALUES: (
            "Provide values for all non-originating input materials on the same basis as EXW."
        ),
        OriginEvidenceField.EXW_VALUE: "Provide the finished product EXW value.",
        OriginEvidenceField.TOTAL_WEIGHT: (
            "Provide finished-product and input-material weights for the textile tolerance check."
        ),
        OriginEvidenceField.MANUFACTURING_NOTES: (
            "Provide manufacturing notes showing processing steps, production location, "
            "specific agricultural processes, and whether operations go beyond minimal processing."
        ),
        OriginEvidenceField.SUPPLIER_DECLARATION: (
            "Provide supplier declarations for originating or cumulated input materials."
        ),
        OriginEvidenceField.PROOF_OF_ORIGIN: (
            f"Provide accepted proof of origin{_accepted_proofs_hint(_accepted_proofs(request))}."
        ),
        OriginEvidenceField.DIRECT_TRANSPORT: (
            "Provide direct transport or non-alteration evidence such as a through "
            "bill of lading or customs control certificate."
        ),
        OriginEvidenceField.MANUAL_LEGAL_REVIEW: (
            "Route this origin requirement to manual legal review."
        ),
    }
    return prompts[field]


def _is_bg(language: str | None) -> bool:
    """Return whether Bulgarian reviewer-facing copy was requested."""

    return (language or "").strip().lower() == "bg"


def _localize_checklist_items(
    checklist_items: list[OriginEvidenceChecklistItem],
    language: str | None,
) -> list[OriginEvidenceChecklistItem]:
    """Localize deterministic checklist item copy for reviewer surfaces."""

    if not _is_bg(language):
        return checklist_items
    return [
        item.model_copy(
            update={
                "label": _localized_checklist_label(item.label),
                "prompt": _localized_checklist_prompt(item.prompt),
                "rule_text": _localized_checklist_rule_text(item.rule_text),
                "evidence_summary": _localized_checklist_summary(item.evidence_summary),
                "failed_evidence": [
                    _localized_checklist_summary(value) for value in item.failed_evidence
                ],
            }
        )
        for item in checklist_items
    ]


def _localized_checklist_label(value: str) -> str:
    labels = {
        "Bilateral cumulation supplier proof": "Доказателство от доставчик при двустранна кумулация",
        "Cumulation type review": "Преглед на типа кумулация",
        "Diagonal cumulation partner proof": "Доказателство от партньор при диагонална кумулация",
        "Direct transport / non-alteration": "Директен транспорт / неманипулация",
        "Full cumulation manufacturing evidence": "Производствени доказателства при пълна кумулация",
        "Insufficient operations screen": "Проверка за недостатъчни операции",
        "Long-term supplier declaration": "Дългосрочна декларация от доставчик",
        "PEM rule compatibility": "Съвместимост на PEM правилата",
        "Proof of origin": "Доказателство за произход",
        "Supplier declarations for originating inputs": "Декларации от доставчици за материали с произход",
        "Wholly obtained criterion": "Критерий за изцяло получени стоки",
        "Change of chapter PSR": "PSR за промяна на глава",
        "Change of tariff heading PSR": "PSR за промяна на тарифна позиция",
        "Change of tariff subheading PSR": "PSR за промяна на тарифна подпозиция",
        "Maximum non-originating materials PSR": "PSR за максимален дял непреференциални материали",
        "Value-added content PSR": "PSR за добавена стойност",
        "Specific manufacturing process PSR": "PSR за специфичен производствен процес",
        "Textile processing PSR": "PSR за текстилна обработка",
        "Unsupported PSR text": "Неподдържан текст на PSR",
    }
    return labels.get(value, value)


def _localized_checklist_prompt(value: str) -> str:
    prompts = {
        "Confirm that the cumulating PEM partner applies compatible product-specific rules.": (
            "Потвърдете, че кумулиращият PEM партньор прилага съвместими продуктово-специфични правила."
        ),
        "Confirm whether the claim uses bilateral, diagonal, or full cumulation.": (
            "Потвърдете дали претенцията използва двустранна, диагонална или пълна кумулация."
        ),
        "Confirm whether the finished product is wholly obtained.": (
            "Потвърдете дали готовият продукт е изцяло получен."
        ),
        "Identify the non-conforming non-originating materials before applying tolerance.": (
            "Идентифицирайте несъответстващите непреференциални материали преди прилагане на толеранс."
        ),
        "Keep the PEM rule-compatibility evidence with the origin file.": (
            "Запазете доказателството за съвместимост на PEM правилата в досието за произход."
        ),
        "PEM diagonal cumulation cannot be claimed until rule compatibility is confirmed.": (
            "Диагонална PEM кумулация не може да се претендира, докато съвместимостта на правилата не бъде потвърдена."
        ),
        "PEM rule compatibility is not required for this non-PEM diagonal claim.": (
            "Съвместимост на PEM правилата не е необходима за тази непемска диагонална претенция."
        ),
        "Provide a complete BOM with HS codes for all non-originating input materials.": (
            "Предоставете пълен BOM/списък на материалите с HS кодове за всички непреференциални входящи материали."
        ),
        "Provide EXW value plus values for all non-originating input materials.": (
            "Предоставете EXW стойност и стойностите на всички непреференциални входящи материали."
        ),
        "Provide manufacturing notes showing the process required by the PSR.": (
            "Предоставете производствени бележки, показващи процеса, изискван от PSR."
        ),
        "Provide manufacturing notes showing the processing steps and production location.": (
            "Предоставете производствени бележки с етапите на обработка и мястото на производство."
        ),
        "Provide product and non-conforming material values on an EXW basis.": (
            "Предоставете стойности на продукта и несъответстващите материали на база EXW."
        ),
        "Provide supplier declarations for originating or cumulated input materials.": (
            "Предоставете декларации от доставчици за материали с произход или кумулирани входящи материали."
        ),
        "Provide the evidence needed for this origin rule requirement.": (
            "Предоставете доказателството, необходимо за това изискване за произход."
        ),
        "Provide the finished product EXW value.": "Посочете EXW стойността на готовия продукт.",
        "Provide the values or weights needed to test the applicable origin tolerance.": (
            "Предоставете стойностите или теглата, необходими за проверка на приложимия толеранс за произход."
        ),
        "Route the threshold-boundary result to manual legal review before claiming preference.": (
            "Насочете граничния резултат към ръчен правен преглед преди претенция за преференция."
        ),
        "Route the threshold-boundary result to manual legal review before claiming tolerance.": (
            "Насочете граничния резултат към ръчен правен преглед преди прилагане на толеранс."
        ),
        "Route this PSR text to manual legal review.": (
            "Насочете този текст на PSR към ръчен правен преглед."
        ),
    }
    if value.startswith("Provide accepted proof of origin"):
        return "Предоставете прието доказателство за произход."
    return prompts.get(value, value)


def _localized_checklist_rule_text(value: str) -> str:
    rules = {
        "Bilateral cumulation requires proof that partner inputs are originating.": (
            "Двустранната кумулация изисква доказателство, че материалите от партньора са с произход."
        ),
        "Core origin requirement: processing must not be limited to insufficient operations.": (
            "Основно изискване за произход: обработката не трябва да се ограничава до недостатъчни операции."
        ),
        "Cumulation requirements depend on the agreement and cumulation type.": (
            "Изискванията за кумулация зависят от споразумението и типа кумулация."
        ),
        "Diagonal PEM cumulation requires compatible origin rules across cumulating partners.": (
            "Диагоналната PEM кумулация изисква съвместими правила за произход между кумулиращите партньори."
        ),
        "Diagonal cumulation requires proof of origin from the cumulating partner.": (
            "Диагоналната кумулация изисква доказателство за произход от кумулиращия партньор."
        ),
        "Full cumulation requires evidence of manufacturing operations in the cumulation zone.": (
            "Пълната кумулация изисква доказателства за производствени операции в зоната на кумулация."
        ),
        "Preference claims require direct transport or non-alteration evidence.": (
            "Преференциалните претенции изискват доказателство за директен транспорт или неманипулация."
        ),
        "Preference claims require valid proof of origin.": (
            "Преференциалните претенции изискват валидно доказателство за произход."
        ),
        "Repeated supplies should be supported by a long-term supplier declaration.": (
            "Повтарящите се доставки следва да бъдат подкрепени с дългосрочна декларация от доставчик."
        ),
        "Supplier declarations support originating status and cumulation claims.": (
            "Декларациите от доставчици подкрепят статуса на произход и претенциите за кумулация."
        ),
    }
    return rules.get(value, value)


def _localized_checklist_summary(value: str) -> str:
    summaries = {
        "Direct transport or non-alteration is not evidenced.": (
            "Няма доказателство за директен транспорт или неманипулация."
        ),
        "No cumulated materials supplied.": "Не са посочени кумулирани материали.",
        "No direct transport evidence supplied.": "Не е предоставено доказателство за директен транспорт.",
        "No manufacturing evidence supplied.": "Не са предоставени производствени доказателства.",
        "No supplier declarations supplied.": "Не са предоставени декларации от доставчици.",
        "PEM rule compatibility was marked not confirmed.": (
            "Съвместимостта на PEM правилата е отбелязана като непотвърдена."
        ),
        "Proof of origin is absent.": "Липсва доказателство за произход.",
        "Rule text is outside deterministic coverage.": (
            "Текстът на правилото е извън детерминистичното покритие."
        ),
        "Wholly obtained status: missing.": "Статусът за изцяло получени стоки липсва.",
    }
    return summaries.get(value, value)


def _claim_preference_state(
    evaluation: DeterministicOriginEvaluationResult,
    checklist_items: list[OriginEvidenceChecklistItem],
) -> bool | None:
    if evaluation.status in {
        DeterministicOriginStatus.REQUIRES_MORE_INFO,
        DeterministicOriginStatus.UNSUPPORTED_RULE,
    }:
        return None
    if evaluation.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY:
        return False
    if any(
        item.blocking and item.status == OriginEvidenceRequirementStatus.FAILED
        for item in checklist_items
    ):
        return False
    if evaluation.status == DeterministicOriginStatus.LIKELY_QUALIFIES and all(
        item.status in _READY_STATUSES for item in checklist_items if item.blocking
    ):
        return True
    return None


def _non_originating_materials(materials: list[OriginMaterial]) -> list[OriginMaterial]:
    return [
        material
        for material in materials
        if material.origin_status == MaterialOriginStatus.NON_ORIGINATING
    ]


def _material_and_input_hs_codes(request: OriginEvidenceChecklistRequest) -> list[str]:
    material_codes = [
        material.hs_code
        for material in request.evaluation_request.materials
        if material.hs_code is not None
    ]
    return _dedupe(material_codes + request.input_hs_codes)


def _sum_known_values(materials: list[OriginMaterial]) -> Decimal | None:
    values = [material.value for material in materials]
    if any(value is None for value in values):
        return None
    return sum((value for value in values if value is not None), Decimal("0"))


def _tariff_shift_prefix_length(criterion_type: PsrCriterionType) -> int:
    if criterion_type == PsrCriterionType.CC:
        return 2
    if criterion_type == PsrCriterionType.CTH:
        return 4
    return 6


def _material_label(material: OriginMaterial) -> str:
    parts = [
        material.description.strip(),
        f"HS {material.hs_code}" if material.hs_code else "",
        material.origin_country or "",
    ]
    label = " / ".join(part for part in parts if part)
    return label or "unnamed material"


def _digits_only(value: str) -> str:
    return re.sub(r"\D", "", value)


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


def _dedupe_fields(values: list[OriginEvidenceField]) -> list[OriginEvidenceField]:
    deduped: list[OriginEvidenceField] = []
    seen: set[OriginEvidenceField] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped


__all__ = [
    "OriginEvidenceChecklistItem",
    "OriginEvidenceChecklistRequest",
    "OriginEvidenceChecklistResult",
    "OriginEvidenceField",
    "OriginEvidenceRequirementKind",
    "OriginEvidenceRequirementStatus",
    "OriginMissingFieldPrompt",
    "build_origin_evidence_checklist",
    "origin_evidence_checklist_to_view",
]
