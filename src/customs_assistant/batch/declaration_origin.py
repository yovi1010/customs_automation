"""Declaration line preferential-origin determination contracts."""

from __future__ import annotations

import asyncio
import re
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.origin_results import (
    CountryOfOriginResult,
    DutyTreatmentResult,
    OriginWorkbenchResult,
    PreferenceOriginResult,
)
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.models import (
    Citation,
    ConfidenceLevel,
    DecisionFinality,
    OriginClaimEvidencePack,
    OriginClaimEvidencePackRequest,
    OriginEvidence,
    OriginFlowResult,
    OriginRequest,
    ReviewerOverride,
    ReviewFieldKey,
)
from customs_assistant.core.services.origin_service import OriginService
from customs_assistant.origin.deterministic_evaluator import (
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginEvaluationResult,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    evaluate_origin_deterministically,
)
from customs_assistant.origin.filing_requirements import OriginClaimRequirementService
from customs_assistant.origin.batch_recommendation import BatchOriginRecommendation
from customs_assistant.origin.rules_data import (
    AGREEMENT_RULES,
    CumulationType,
    get_agreement_rules,
)

if TYPE_CHECKING:
    from customs_assistant.core.content.repository import ContentRepository


class DeclarationOriginPreferenceStatus(StrEnum):
    """Deterministic declaration preference state."""

    QUALIFIES = "qualifies"
    DOES_NOT_QUALIFY = "does_not_qualify"
    MISSING_EVIDENCE = "missing_evidence"
    UNSUPPORTED_RULE = "unsupported_rule"


class DeclarationOriginPsrRule(BaseModel):
    """Product-specific origin rule available for a declaration line.

    Args:
        agreement_slug: Canonical agreement slug.
        agreement_name: Human-readable agreement name.
        hs_range: HS/CN/TARIC range covered by the rule.
        rule_text: Product-specific rule text.
        article_ref: Agreement article or annex reference.
        source_citation: Treaty citation for the rule row.
        source_url: Source URL or file path.
        is_ex_rule: Whether the rule is an ``ex`` rule requiring product match.
    """

    agreement_slug: str
    agreement_name: str = ""
    hs_range: str
    rule_text: str
    article_ref: str | None = None
    source_citation: str | None = None
    source_url: str | None = None
    is_ex_rule: bool = False

    @field_validator("rule_text")
    @classmethod
    def _validate_rule_text(cls, value: str) -> str:
        cleaned = _collapse_spaces(value)
        if not cleaned:
            msg = "rule_text must not be empty"
            raise ValueError(msg)
        return cleaned


class DeclarationOriginMaterial(BaseModel):
    """BOM or input-material fact for declaration origin evaluation.

    Args:
        hs_code: HS/CN/TARIC code for the input material.
        description: Component or material description.
        value: Material value on the same basis as the finished product value.
        weight_kg: Material weight in kilograms for textile tolerance checks.
        origin_country: Country claimed for the input material.
        origin_status: Originating, non-originating, or cumulated status.
        supplier_declaration_available: Whether supplier evidence supports the claim.
        citation: Source document citation for the material fact.
    """

    hs_code: str | None = None
    description: str = ""
    value: Decimal | None = Field(default=None, ge=Decimal("0"))
    weight_kg: Decimal | None = Field(default=None, ge=Decimal("0"))
    origin_country: str | None = None
    origin_status: MaterialOriginStatus = MaterialOriginStatus.NON_ORIGINATING
    supplier_declaration_available: bool | None = None
    citation: str | None = None

    @field_validator("hs_code")
    @classmethod
    def _normalize_hs_code(cls, value: str | None) -> str | None:
        return _normalize_code(value)


class DeclarationOriginReviewAction(BaseModel):
    """Reviewer action required by an origin preference result.

    Args:
        action_id: Stable action identifier.
        label: Human-readable action label.
        category: Origin review category.
        field_key: Shared reviewer field to collect, when applicable.
        blocking: Whether declaration advancement should wait for this action.
        reason: Reviewer-facing explanation.
        citation: Treaty, PSR, or document citation behind the action.
    """

    action_id: str
    label: str
    category: str
    field_key: ReviewFieldKey | None = None
    blocking: bool = True
    reason: str = ""
    citation: str | None = None


class DeclarationOriginLineContext(BaseModel):
    """Approved declaration line context for origin preference determination.

    Args:
        line_id: Stable declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        description: Declaration goods description.
        source_country: Claimed origin, source, or exporting country.
        destination_market: Destination market for the preference claim.
        agreement_slug: Selected preferential agreement slug.
        agreement_name: Human-readable agreement name, when supplied by review.
        psr_rules: Candidate product-specific rules already retrieved.
        product_value: Finished product value, usually EXW for origin checks.
        value_basis: Basis used for product_value and material values.
        total_weight_kg: Finished-product net weight for weight tolerance.
        bom_components: Structured BOM or input-material facts.
        bom_complete: Whether the BOM is complete enough to evaluate the PSR.
        manufacturing_operations: Manufacturing operations performed.
        is_wholly_obtained: Whether the product is claimed wholly obtained.
        supplier_declarations_available: Shipment-level supplier declaration flag.
        cumulation_applied: Whether cumulation is claimed.
        cumulation_type: Bilateral, diagonal, full, or no cumulation.
        cumulation_countries: Explicit allowed cumulation partner countries.
        cumulation_partner_proof_available: Proof from the cumulating partner.
        pem_rule_compatibility_confirmed: PEM diagonal rule compatibility evidence.
        long_term_supplier_declaration_available: LTSD evidence for repeated supplies.
        repeated_supplies: Whether repeated supplies are being claimed.
        direct_transport: Whether direct transport/non-alteration is evidenced.
        direct_transport_evidence: Transport snippets supporting the condition.
        proof_available: Whether proof of origin is available.
        proof_type: Detected or reviewer-selected proof type.
        proof_citation: Source citation for the proof.
        proof_evidence: Proof-of-origin evidence items from documents.
        movement_evidence: Customs-union movement/free-circulation evidence.
        tolerance_percent: Explicit tolerance override, when known.
        tolerance_basis: Explicit tolerance basis override.
    """

    line_id: str
    taric_code: str
    description: str = ""
    source_country: str | None = None
    destination_market: str | None = "EU"
    agreement_slug: str | None = None
    agreement_name: str = ""
    psr_rules: list[DeclarationOriginPsrRule] = Field(default_factory=list)
    product_value: Decimal | None = Field(default=None, ge=Decimal("0"))
    value_basis: Literal["exw", "fob", "unknown"] = "exw"
    total_weight_kg: Decimal | None = Field(default=None, ge=Decimal("0"))
    bom_components: list[DeclarationOriginMaterial] = Field(default_factory=list)
    bom_complete: bool = False
    manufacturing_operations: list[str] = Field(default_factory=list)
    is_wholly_obtained: bool | None = None
    supplier_declarations_available: bool | None = None
    cumulation_applied: bool = False
    cumulation_type: Literal["bilateral", "diagonal", "full", "none"] | None = None
    cumulation_countries: list[str] = Field(default_factory=list)
    cumulation_partner_proof_available: bool | None = None
    pem_rule_compatibility_confirmed: bool | None = None
    long_term_supplier_declaration_available: bool | None = None
    repeated_supplies: bool = False
    direct_transport: bool | None = None
    direct_transport_evidence: list[str] = Field(default_factory=list)
    proof_available: bool | None = None
    proof_type: str | None = None
    proof_citation: str | None = None
    proof_evidence: list[OriginEvidence] = Field(default_factory=list)
    movement_evidence: list[OriginEvidence] = Field(default_factory=list)
    tolerance_percent: Decimal | None = Field(default=None, ge=Decimal("0"))
    tolerance_basis: Literal["value_exw", "weight"] | None = None

    @field_validator("taric_code")
    @classmethod
    def _validate_taric_code(cls, value: str) -> str:
        digits = _normalize_code(value)
        if digits is None or len(digits) < 2:
            msg = "taric_code must contain at least a two-digit HS chapter"
            raise ValueError(msg)
        return digits


class DeclarationOriginPreferenceResult(BaseModel):
    """Deterministic origin preference result for one declaration line.

    Args:
        line_id: Declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        source_country: Claimed source or origin country.
        destination_market: Destination market for the claim.
        agreement_slug: Selected agreement slug.
        agreement_name: Human-readable agreement name.
        status: Deterministic declaration preference state.
        preference_eligible: Backward-compatible tri-state eligibility flag.
        selected_rule: PSR row selected for deterministic evaluation.
        deterministic_status: Underlying SPR-025 evaluator status.
        psr_evaluation: Full deterministic PSR audit trail.
        proof_type: Proof type supplied or detected.
        accepted_proofs: Agreement proof types accepted for claims.
        direct_transport: Direct transport/non-alteration evidence state.
        missing_evidence: Evidence or facts needed before claiming preference.
        review_actions: Reviewer actions required before advancing the line.
        treaty_citations: Treaty, PSR, proof, cumulation, and transport citations.
        finality: Canonical finality state for chat/batch parity.
        blocking_reasons: Structured blockers preventing a filing-ready result.
        required_evidence: Canonical evidence keys still required.
        legal_basis: Machine-readable legal/source basis strings.
        override_applied: Whether a reviewer override was applied.
        applied_override: Reviewer override metadata, when used.
        warnings: Non-blocking caveats.
        explanation: Detailed reviewer-facing explanation.
        summary: Compact line summary.
        country_of_origin_result: Product country result independent from preference.
        duty_treatment_result: Duty treatment route/state independent from preference.
        preference_origin_result: Preferential-origin/PSR result state.
        origin_workbench: Reviewer workbench with separate origin and movement evidence.
        origin_evidence_pack: Filing-prep proof, authorization, and document pack.
        non_preferential_origin_country: Product country origin, independent of preference.
        preferential_origin_country: Preferential origin country when filing-ready.
        preferential_origin_statement: Proof/statement used for preference, when present.
        movement_free_circulation_document: A.TR or similar movement evidence.
        preference_claimed: Whether a preference/agreement/treatment is claimed.
        preference_available: Whether preference evidence supports use.
        preference_needs_review: Whether preference/treatment evidence still needs review.
    """

    line_id: str
    taric_code: str
    source_country: str | None = None
    destination_market: str | None = None
    agreement_slug: str | None = None
    agreement_name: str = ""
    status: DeclarationOriginPreferenceStatus
    preference_eligible: bool | None = None
    selected_rule: DeclarationOriginPsrRule | None = None
    deterministic_status: DeterministicOriginStatus | None = None
    psr_evaluation: DeterministicOriginEvaluationResult | None = None
    proof_type: str | None = None
    accepted_proofs: list[str] = Field(default_factory=list)
    direct_transport: bool | None = None
    missing_evidence: list[str] = Field(default_factory=list)
    review_actions: list[DeclarationOriginReviewAction] = Field(default_factory=list)
    treaty_citations: list[Citation] = Field(default_factory=list)
    finality: DecisionFinality | None = None
    blocking_reasons: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    legal_basis: list[str] = Field(default_factory=list)
    override_applied: bool = False
    applied_override: ReviewerOverride | None = None
    warnings: list[str] = Field(default_factory=list)
    explanation: str = ""
    summary: str = ""
    country_of_origin_result: CountryOfOriginResult | None = None
    duty_treatment_result: DutyTreatmentResult | None = None
    preference_origin_result: PreferenceOriginResult | None = None
    origin_workbench: OriginWorkbenchResult | None = None
    origin_evidence_pack: OriginClaimEvidencePack | None = None
    non_preferential_origin_country: str | None = None
    preferential_origin_country: str | None = None
    preferential_origin_statement: str | None = None
    movement_free_circulation_document: str | None = None
    preference_claimed: bool = False
    preference_available: bool = False
    preference_needs_review: bool = False
    batch_recommendation: BatchOriginRecommendation | None = None

    def to_origin_flow_result(self) -> OriginFlowResult:
        """Convert the declaration result to the shared origin flow contract.

        Args:
            None.

        Returns:
            Origin flow result carrying the same finality, evidence, legal-basis,
            and override metadata as this declaration result.

        Raises:
            pydantic.ValidationError: If the mapped flow fields are invalid.
        """

        status_map: dict[DeclarationOriginPreferenceStatus, str] = {
            DeclarationOriginPreferenceStatus.QUALIFIES: "preferential",
            DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY: "non_preferential",
            DeclarationOriginPreferenceStatus.MISSING_EVIDENCE: "requires_more_info",
            DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE: "requires_more_info",
        }
        return OriginFlowResult(
            status=status_map[self.status],
            trade_direction="import",
            agreement=self.agreement_name or self.agreement_slug,
            next_field=self.required_evidence[0] if self.required_evidence else None,
            next_question=self.summary if self.finality in {"requires_input", "requires_review"} else None,
            accepted_proofs=list(self.accepted_proofs),
            warnings=list(self.warnings),
            explanation=self.explanation or self.summary,
            preference_eligible=self.preference_eligible if self.finality == "final" else None,
            finality=self.finality,
            blocking_reasons=list(self.blocking_reasons),
            required_evidence=list(self.required_evidence),
            legal_basis=list(self.legal_basis),
            override_applied=self.override_applied,
            applied_override=self.applied_override,
            origin_evidence_pack=self.origin_evidence_pack,
        )


def attach_batch_origin_recommendation(
    result: DeclarationOriginPreferenceResult,
    recommendation: BatchOriginRecommendation,
) -> DeclarationOriginPreferenceResult:
    """Attach an advisory recommendation and surface conflicts with domain checks."""

    conflicts: list[str] = []
    deterministic_country = result.non_preferential_origin_country
    recommended_country = recommendation.supported_non_preferential_origin
    if (
        deterministic_country
        and recommended_country
        and deterministic_country.strip().casefold() != recommended_country.strip().casefold()
    ):
        conflicts.append(
            "The origin recommendation conflicts with the deterministic non-preferential origin result."
        )
    if (
        recommendation.potential_preference_country
        and result.status
        in {
            DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
            DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE,
        }
    ):
        conflicts.append(
            "The origin recommendation suggests potential preference where deterministic checks do not support it."
        )
    if conflicts:
        conflict_reason = " ".join(conflicts)
        recommendation = recommendation.model_copy(
            update={
                "status": "abstained",
                "missing_evidence": tuple(dict.fromkeys([*recommendation.missing_evidence, *conflicts])),
                "reason": " ".join([recommendation.reason, conflict_reason]),
            },
            deep=True,
        )
        result = result.model_copy(
            update={
                "warnings": list(dict.fromkeys([*result.warnings, *conflicts])),
                "review_actions": [
                    *result.review_actions,
                    DeclarationOriginReviewAction(
                        action_id=f"origin:recommendation-conflict:{result.line_id}",
                        label="Review conflicting origin recommendation",
                        category="recommendation_conflict",
                        reason=conflict_reason,
                        citation=(result.treaty_citations[0].citation if result.treaty_citations else None),
                    ),
                ],
            },
            deep=True,
        )
    return result.model_copy(update={"batch_recommendation": recommendation}, deep=True)


class DeclarationOriginRuleProvider(Protocol):
    """Async provider contract for declaration origin PSR lookup."""

    async def get_origin_rules(
        self,
        agreement_slug: str,
        hs_code: str,
    ) -> list[DeclarationOriginPsrRule]:
        """Fetch product-specific rules for a declaration line.

        Args:
            agreement_slug: Canonical agreement slug.
            hs_code: TARIC/CN/HS code for the finished product.

        Returns:
            Candidate product-specific rules.
        """


class ContentRepositoryDeclarationOriginRuleProvider:
    """ContentRepository-backed async PSR provider.

    Args:
        repository: Regulatory content repository that stores origin PSR rows.
    """

    def __init__(self, repository: ContentRepository) -> None:
        self.repository = repository

    async def get_origin_rules(
        self,
        agreement_slug: str,
        hs_code: str,
    ) -> list[DeclarationOriginPsrRule]:
        """Fetch PSR rows without blocking the event loop.

        Args:
            agreement_slug: Canonical agreement slug.
            hs_code: TARIC/CN/HS code for the finished product.

        Returns:
            Candidate product-specific rules mapped to declaration contracts.
        """

        content_rules = await asyncio.to_thread(
            self.repository.get_origin_rules,
            agreement_slug,
            hs_code,
        )
        agreement_name = _agreement_name(agreement_slug, "")
        return [
            DeclarationOriginPsrRule(
                agreement_slug=rule.agreement_slug,
                agreement_name=agreement_name,
                hs_range=rule.hs_range,
                rule_text=rule.rule_text,
                source_citation=rule.source_citation,
                is_ex_rule=rule.is_ex_rule,
            )
            for rule in content_rules
        ]


async def determine_declaration_origin_preference(
    context: DeclarationOriginLineContext,
    *,
    rule_provider: DeclarationOriginRuleProvider | None = None,
    content_repository: "ContentRepository | None" = None,
) -> DeclarationOriginPreferenceResult:
    """Determine preferential origin for one declaration line.

    Args:
        context: Approved declaration line and supporting origin evidence.
        rule_provider: Optional async provider used when context lacks PSR rows.
        content_repository: Optional content repository used for filing evidence packs.

    Returns:
        Deterministic declaration origin preference result.
    """

    if content_repository is None and isinstance(
        rule_provider,
        ContentRepositoryDeclarationOriginRuleProvider,
    ):
        content_repository = rule_provider.repository
    effective_proof_type, effective_proof_citation = _published_origin_proof(
        context
    )
    if (
        effective_proof_type != context.proof_type
        or effective_proof_citation != context.proof_citation
    ):
        context = context.model_copy(
            update={
                "proof_type": effective_proof_type,
                "proof_citation": effective_proof_citation,
            },
            deep=True,
        )
    agreement_slug = _resolve_agreement_slug(context)
    agreement_name = _agreement_name(agreement_slug, context.agreement_name)
    accepted_proofs = _accepted_proofs(agreement_slug)
    missing = _baseline_missing(context, agreement_slug)
    warnings: list[str] = []

    if missing:
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
            missing_evidence=missing,
            warnings=warnings,
            explanation=_baseline_missing_explanation(missing),
        )

    coverage_warning = _agreement_country_warning(context, agreement_slug)
    if coverage_warning is not None:
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
            missing_evidence=[],
            warnings=[coverage_warning],
            explanation=coverage_warning,
        )

    rules = await _candidate_rules(context, agreement_slug, rule_provider)
    selected_rule, rule_warnings = _select_psr_rule(context, rules)
    warnings.extend(rule_warnings)
    if selected_rule is None:
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
            missing_evidence=["product_specific_rule"],
            warnings=warnings,
            explanation="No product-specific rule matched the declaration TARIC code and selected agreement.",
        )

    pre_evaluation_missing = _pre_evaluation_missing(context, selected_rule)
    evaluation = evaluate_origin_deterministically(
        _deterministic_request(context, selected_rule, agreement_slug, agreement_name)
    )
    missing.extend(pre_evaluation_missing)
    missing.extend(_map_deterministic_missing(evaluation.missing_information))
    missing.extend(_supplier_declaration_missing(context))
    citations = _treaty_citations(context, selected_rule, agreement_slug, agreement_name)

    if evaluation.status == DeterministicOriginStatus.UNSUPPORTED_RULE:
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE,
            selected_rule=selected_rule,
            evaluation=evaluation,
            missing_evidence=["manual legal review of unsupported PSR text"],
            warnings=warnings,
            treaty_citations=citations,
            explanation=evaluation.explanation,
        )

    if evaluation.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY:
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
            selected_rule=selected_rule,
            evaluation=evaluation,
            missing_evidence=[],
            warnings=warnings,
            treaty_citations=citations,
            explanation=evaluation.explanation,
        )

    if evaluation.status == DeterministicOriginStatus.LIKELY_QUALIFIES:
        evidence_pack = await OriginClaimRequirementService(
            content_repository=content_repository,
        ).build_evidence_pack(
            _origin_claim_evidence_pack_request(
                context,
                agreement_slug=agreement_slug,
                agreement_name=agreement_name,
                accepted_proofs=accepted_proofs,
            )
        )
        proof_failure, proof_missing = _proof_evidence_state(context, accepted_proofs)
        transport_failure, transport_missing = _transport_evidence_state(context)
        missing.extend(proof_missing)
        missing.extend(transport_missing)
        missing.extend(_missing_from_origin_evidence_pack(evidence_pack))
        if proof_failure or transport_failure:
            return _build_result(
                context=context,
                agreement_slug=agreement_slug,
                agreement_name=agreement_name,
                accepted_proofs=accepted_proofs,
                status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
                selected_rule=selected_rule,
                evaluation=evaluation,
                missing_evidence=[],
                warnings=warnings + _dedupe([proof_failure, transport_failure]),
                treaty_citations=citations,
                origin_evidence_pack=evidence_pack,
                explanation="Origin rule conditions are met, but claim formalities fail on supplied evidence.",
            )
        if evidence_pack.readiness == "blocked":
            return _build_result(
                context=context,
                agreement_slug=agreement_slug,
                agreement_name=agreement_name,
                accepted_proofs=accepted_proofs,
                status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
                selected_rule=selected_rule,
                evaluation=evaluation,
                missing_evidence=[],
                warnings=warnings + evidence_pack.blocking_reasons,
                treaty_citations=citations,
                origin_evidence_pack=evidence_pack,
                explanation="Origin rule conditions are met, but the origin filing evidence pack has blocking gaps.",
            )
        if missing:
            return _build_result(
                context=context,
                agreement_slug=agreement_slug,
                agreement_name=agreement_name,
                accepted_proofs=accepted_proofs,
                status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
                selected_rule=selected_rule,
                evaluation=evaluation,
                missing_evidence=missing,
                warnings=warnings,
                treaty_citations=citations,
                origin_evidence_pack=evidence_pack,
                explanation="Origin rule conditions appear met, but mandatory claim evidence is incomplete.",
            )
        return _build_result(
            context=context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            accepted_proofs=accepted_proofs,
            status=DeclarationOriginPreferenceStatus.QUALIFIES,
            selected_rule=selected_rule,
            evaluation=evaluation,
            missing_evidence=[],
            warnings=warnings,
            treaty_citations=citations,
            origin_evidence_pack=evidence_pack,
            explanation="Preferential origin can be claimed on the supplied deterministic evidence.",
        )

    return _build_result(
        context=context,
        agreement_slug=agreement_slug,
        agreement_name=agreement_name,
        accepted_proofs=accepted_proofs,
        status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
        selected_rule=selected_rule,
        evaluation=evaluation,
        missing_evidence=missing or ["origin_evidence"],
        warnings=warnings,
        treaty_citations=citations,
        explanation=evaluation.explanation,
    )


def _resolve_agreement_slug(context: DeclarationOriginLineContext) -> str | None:
    if context.agreement_slug:
        return context.agreement_slug
    name_key = _country_key(context.agreement_name)
    if not name_key:
        return None
    for slug, rules in AGREEMENT_RULES.items():
        if name_key in {_country_key(slug), _country_key(rules.agreement_name)}:
            return slug
    return None


def _agreement_name(agreement_slug: str | None, fallback: str) -> str:
    if agreement_slug:
        rules = get_agreement_rules(agreement_slug)
        if rules is not None:
            return rules.agreement_name
    return fallback or agreement_slug or ""


def _accepted_proofs(agreement_slug: str | None) -> list[str]:
    if agreement_slug is None:
        return []
    rules = get_agreement_rules(agreement_slug)
    if rules is None:
        return []
    return [proof.value for proof in rules.proof_requirements.accepted_proofs]


def _baseline_missing(
    context: DeclarationOriginLineContext,
    agreement_slug: str | None,
) -> list[str]:
    missing: list[str] = []
    if agreement_slug is None:
        missing.append("agreement_selection")
    if not context.source_country:
        missing.append("source_country")
    if not context.destination_market:
        missing.append("destination_market")
    return missing


def _baseline_missing_explanation(missing: list[str]) -> str:
    if "agreement_selection" in missing:
        return (
            "Select a preferential agreement, choose A.TR customs-union treatment, "
            "or mark no preferential claim. A generic certificate of origin supports "
            "country origin only; it does not prove preferential origin by itself."
        )
    if "source_country" in missing and "destination_market" in missing:
        return "Confirm the source country and destination market before assessing preferential origin."
    if "source_country" in missing:
        return "Confirm the source country before assessing preferential origin."
    if "destination_market" in missing:
        return "Confirm the destination market before assessing preferential origin."
    return "Complete the missing origin context before assessing preferential origin."


async def _candidate_rules(
    context: DeclarationOriginLineContext,
    agreement_slug: str | None,
    rule_provider: DeclarationOriginRuleProvider | None,
) -> list[DeclarationOriginPsrRule]:
    if context.psr_rules:
        return list(context.psr_rules)
    if rule_provider is None or agreement_slug is None:
        return []
    return await rule_provider.get_origin_rules(agreement_slug, context.taric_code)


def _agreement_country_warning(
    context: DeclarationOriginLineContext,
    agreement_slug: str | None,
) -> str | None:
    if agreement_slug is None:
        return None
    rules = get_agreement_rules(agreement_slug)
    if rules is None:
        return None
    partners = rules.cumulation.partner_countries
    if _country_covered(context.source_country, partners) and _country_covered(
        context.destination_market,
        partners,
    ):
        return None
    return (
        f"Selected agreement {rules.agreement_name} does not cover "
        f"{context.source_country} to {context.destination_market} on supplied facts."
    )


def _country_covered(country: str | None, partners: list[str]) -> bool:
    if not country:
        return False
    country_key = _country_key(country)
    if _is_generic_partner_set(partners):
        return True
    for partner in partners:
        partner_key = _country_key(partner)
        if country_key == partner_key or country_key in partner_key or partner_key in country_key:
            return True
        if partner_key == "eu" and _is_eu_market(country_key):
            return True
    return False


def _is_generic_partner_set(partners: list[str]) -> bool:
    text = " ".join(partners).lower()
    return "beneficiary" in text


def _is_eu_market(country_key: str) -> bool:
    return country_key in {
        "eu",
        "europeanunion",
        "austria",
        "belgium",
        "bulgaria",
        "croatia",
        "cyprus",
        "czechia",
        "czechrepublic",
        "denmark",
        "estonia",
        "finland",
        "france",
        "germany",
        "greece",
        "hungary",
        "ireland",
        "italy",
        "latvia",
        "lithuania",
        "luxembourg",
        "malta",
        "netherlands",
        "poland",
        "portugal",
        "romania",
        "slovakia",
        "slovenia",
        "spain",
        "sweden",
    }


def _select_psr_rule(
    context: DeclarationOriginLineContext,
    rules: list[DeclarationOriginPsrRule],
) -> tuple[DeclarationOriginPsrRule | None, list[str]]:
    matching = [rule for rule in rules if _hs_range_matches(context.taric_code, rule.hs_range)]
    if not matching:
        return None, []

    ex_matches = [
        rule
        for rule in matching
        if rule.is_ex_rule and _ex_rule_matches_product(rule, context.description)
    ]
    if ex_matches:
        return _most_specific_rule(ex_matches), []

    general_matches = [rule for rule in matching if not rule.is_ex_rule]
    if general_matches:
        return _most_specific_rule(general_matches), []

    warning = (
        "Only an ex-specific PSR matched this TARIC code; reviewer must confirm "
        "the product description falls within the ex rule before claiming preference."
    )
    return _most_specific_rule(matching), [warning]


def _most_specific_rule(rules: list[DeclarationOriginPsrRule]) -> DeclarationOriginPsrRule:
    return max(rules, key=lambda rule: (_hs_range_specificity(rule.hs_range), int(rule.is_ex_rule)))


def _deterministic_request(
    context: DeclarationOriginLineContext,
    selected_rule: DeclarationOriginPsrRule,
    agreement_slug: str | None,
    agreement_name: str,
) -> DeterministicOriginEvaluationRequest:
    return DeterministicOriginEvaluationRequest(
        hs_code=context.taric_code,
        rule_text=selected_rule.rule_text,
        agreement_slug=agreement_slug,
        agreement_name=agreement_name,
        product_value=context.product_value,
        value_basis=context.value_basis,
        total_weight_kg=context.total_weight_kg,
        materials=[_origin_material(material) for material in context.bom_components],
        manufacturing_operations=context.manufacturing_operations,
        bom_complete=context.bom_complete,
        is_wholly_obtained=context.is_wholly_obtained,
        tolerance_percent=context.tolerance_percent,
        tolerance_basis=context.tolerance_basis,
        cumulation=CumulationClaim(
            applied=context.cumulation_applied,
            cumulation_type=_context_cumulation_type(context, agreement_slug),
            supplier_declarations_available=_supplier_declarations_available(context),
            partner_origin_proof_available=_cumulation_partner_proof_available(context),
            pem_rule_compatibility_confirmed=context.pem_rule_compatibility_confirmed,
            long_term_supplier_declaration_available=_long_term_supplier_declaration_available(context),
            repeated_supplies=context.repeated_supplies,
            allowed_countries=context.cumulation_countries,
        ),
    )


def _context_cumulation_type(
    context: DeclarationOriginLineContext,
    agreement_slug: str | None,
) -> CumulationType | None:
    if context.cumulation_type:
        return CumulationType(context.cumulation_type)
    rules = get_agreement_rules(agreement_slug) if agreement_slug else None
    return rules.cumulation.cumulation_type if rules is not None else None


def _cumulation_partner_proof_available(
    context: DeclarationOriginLineContext,
) -> bool | None:
    if context.cumulation_partner_proof_available is not None:
        return context.cumulation_partner_proof_available
    if not context.cumulation_applied or context.proof_available is not True:
        return None
    return bool(context.proof_type and _proof_key(context.proof_type) in {"eurmed", "eur1"})


def _long_term_supplier_declaration_available(
    context: DeclarationOriginLineContext,
) -> bool | None:
    if context.long_term_supplier_declaration_available is not None:
        return context.long_term_supplier_declaration_available
    if not context.proof_type:
        return None
    proof_key = _proof_key(context.proof_type)
    return proof_key in {"ltsd", "longtermsupplierdeclaration"}


def _origin_material(material: DeclarationOriginMaterial) -> OriginMaterial:
    return OriginMaterial(
        hs_code=material.hs_code,
        description=material.description,
        value=material.value,
        weight_kg=material.weight_kg,
        origin_country=material.origin_country,
        origin_status=material.origin_status,
    )


def _supplier_declarations_available(context: DeclarationOriginLineContext) -> bool:
    if context.supplier_declarations_available is True:
        return True
    relevant = [
        material
        for material in context.bom_components
        if material.origin_status
        in {MaterialOriginStatus.ORIGINATING, MaterialOriginStatus.CUMULATED}
    ]
    return bool(relevant) and all(
        material.supplier_declaration_available is True for material in relevant
    )


def _pre_evaluation_missing(
    context: DeclarationOriginLineContext,
    selected_rule: DeclarationOriginPsrRule,
) -> list[str]:
    missing: list[str] = []
    if (
        context.is_wholly_obtained is not True
        and _rule_needs_materials(selected_rule.rule_text)
        and not context.bom_complete
    ):
        missing.append("bom_components")
    if context.is_wholly_obtained is not True and not context.manufacturing_operations:
        missing.append("manufacturing_notes")
    return missing


def _supplier_declaration_missing(context: DeclarationOriginLineContext) -> list[str]:
    relevant = [
        material
        for material in context.bom_components
        if material.origin_status
        in {MaterialOriginStatus.ORIGINATING, MaterialOriginStatus.CUMULATED}
    ]
    if not relevant:
        return []
    if _supplier_declarations_available(context):
        return []
    return ["supplier_declaration"]


def _map_deterministic_missing(values: list[str]) -> list[str]:
    mapped: list[str] = []
    for value in values:
        lowered = value.lower()
        if "long-term supplier declaration" in lowered or "supplier declaration" in lowered:
            mapped.append("supplier_declaration")
        elif "cumulating partner" in lowered or "proof of origin" in lowered:
            mapped.append("proof_or_licence_present")
        elif "pem rule compatibility" in lowered:
            mapped.append("manual_signoff")
        elif "bom" in lowered or "material" in lowered or "hs code" in lowered:
            mapped.append("bom_components")
        elif "manufacturing" in lowered or "operation" in lowered or "process" in lowered:
            mapped.append("manufacturing_notes")
        else:
            mapped.append(value)
    return _dedupe(mapped)


def _proof_evidence_state(
    context: DeclarationOriginLineContext,
    accepted_proofs: list[str],
) -> tuple[str | None, list[str]]:
    if context.proof_available is False:
        return "Proof of origin is absent; preference cannot be claimed.", []
    if context.proof_available is None:
        return None, ["proof_or_licence_present"]
    if not context.proof_type:
        return None, ["proof_or_licence_present"]
    if accepted_proofs and not _proof_type_matches(context.proof_type, accepted_proofs):
        accepted = ", ".join(accepted_proofs)
        return f"Proof type {context.proof_type} is not accepted; accepted proofs: {accepted}.", []
    return None, []


def _transport_evidence_state(
    context: DeclarationOriginLineContext,
) -> tuple[str | None, list[str]]:
    if context.direct_transport is True:
        return None, []
    if context.direct_transport is False:
        return "Direct transport or non-alteration evidence is not satisfied.", []
    return None, ["direct_transport"]


def _treaty_citations(
    context: DeclarationOriginLineContext,
    selected_rule: DeclarationOriginPsrRule,
    agreement_slug: str | None,
    agreement_name: str,
) -> list[Citation]:
    citations = [_rule_citation(selected_rule, agreement_name)]
    rules = get_agreement_rules(agreement_slug) if agreement_slug else None
    if rules is not None:
        citations.append(
            Citation(
                source_type="origin_proof",
                title=f"{agreement_name} proof requirements",
                citation="Proof of origin requirements",
                excerpt=rules.proof_requirements.notes,
                confidence=0.85,
            )
        )
        citations.append(
            Citation(
                source_type="origin_transport",
                title=f"{agreement_name} direct transport condition",
                citation="Direct transport / non-alteration",
                excerpt=(
                    "Preferential treatment requires direct transport or "
                    "non-alteration evidence for indirect routes."
                ),
                confidence=0.75,
            )
        )
        if context.cumulation_applied:
            citations.append(
                Citation(
                    source_type="origin_cumulation",
                    title=f"{agreement_name} cumulation",
                    citation="Cumulation provisions",
                    excerpt=rules.cumulation.notes,
                    confidence=0.85,
                )
            )
    return _dedupe_citations(citations)


def _rule_citation(
    selected_rule: DeclarationOriginPsrRule,
    agreement_name: str,
) -> Citation:
    citation = selected_rule.source_citation or selected_rule.article_ref or selected_rule.hs_range
    return Citation(
        source_type="origin_psr",
        title=f"{agreement_name or selected_rule.agreement_slug} PSR {selected_rule.hs_range}",
        citation=citation,
        url_or_path=selected_rule.source_url,
        excerpt=selected_rule.rule_text[:500],
        confidence=1.0,
    )


def _is_atr_evidence(evidence: OriginEvidence) -> bool:
    """Return whether an evidence item belongs to the A.TR movement channel."""

    if evidence.evidence_type == "atr":
        return True
    if evidence.evidence_type != "other":
        return False
    return bool(
        evidence.value and _is_atr_proof_value(str(evidence.value))
    )


def _origin_evidence(context: DeclarationOriginLineContext) -> list[OriginEvidence]:
    """Return product-origin evidence with A.TR items removed."""

    return [
        evidence
        for evidence in context.proof_evidence
        if not _is_atr_evidence(evidence)
    ]


def _movement_evidence(context: DeclarationOriginLineContext) -> list[OriginEvidence]:
    """Return deduplicated movement evidence, including misrouted A.TR items."""

    candidates = [
        *context.movement_evidence,
        *(
            evidence
            for evidence in context.proof_evidence
            if _is_atr_evidence(evidence)
        ),
    ]
    evidence_items: list[OriginEvidence] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for evidence in candidates:
        key = (
            evidence.evidence_type,
            evidence.value,
            evidence.document_reference,
        )
        if key in seen:
            continue
        seen.add(key)
        evidence_items.append(evidence)
    return evidence_items


def _country_of_origin_result(context: DeclarationOriginLineContext) -> CountryOfOriginResult:
    """Return product country result without preference/agreement blockers."""

    country_code = normalize_country_code(context.source_country)
    if country_code is None:
        return CountryOfOriginResult(
            line_id=context.line_id,
            source_value=context.source_country,
            status="missing",
            confidence=ConfidenceLevel.LOW,
            evidence=["Product country of origin is missing or unreadable."],
        )

    origin_evidence = _origin_evidence(context)
    evidence: list[str] = []
    citations: list[str] = []
    for proof in origin_evidence:
        if proof.notes:
            evidence.append(proof.notes)
        if proof.document_reference:
            citations.append(proof.document_reference)
        if proof.citation is not None and proof.citation.citation:
            citations.append(proof.citation.citation)
    if not evidence:
        evidence.append(
            f"Product country of origin determined from declaration/source value {context.source_country!r}."
        )
    return CountryOfOriginResult(
        line_id=context.line_id,
        country_code=country_code,
        source_value=context.source_country,
        status="present",
        confidence=ConfidenceLevel.HIGH if origin_evidence else ConfidenceLevel.LOW,
        evidence=_dedupe(evidence),
        citations=_dedupe(citations),
    )


def _preferential_origin_statement(context: DeclarationOriginLineContext) -> str | None:
    """Return the proof/statement used for preference, excluding A.TR movement evidence."""

    if (
        context.proof_type
        and not _is_atr_proof_value(context.proof_type)
        and not _is_generic_certificate_of_origin_value(context.proof_type)
    ):
        return context.proof_type
    for evidence in _origin_evidence(context):
        if (
            evidence.value
            and not _is_atr_proof_value(str(evidence.value))
            and not _is_generic_certificate_of_origin_value(str(evidence.value))
        ):
            return str(evidence.value)
    return None


def _published_origin_proof(
    context: DeclarationOriginLineContext,
) -> tuple[str | None, str | None]:
    """Return product-origin proof type and matching source citation."""

    candidates: list[tuple[int, str, str | None]] = []
    for evidence in _origin_evidence(context):
        if evidence.value:
            citation = evidence.document_reference
            if citation is None and evidence.citation is not None:
                citation = evidence.citation.citation or None
            proof_type = _canonical_origin_evidence_type(evidence)
            preference_priority = _origin_proof_priority(proof_type)
            candidates.append((preference_priority, proof_type, citation))
    if context.proof_type and not _is_atr_proof_value(context.proof_type):
        candidates.append(
            (
                _origin_proof_priority(context.proof_type),
                context.proof_type,
                context.proof_citation,
            )
        )
    if candidates:
        _priority, proof_type, citation = max(
            candidates,
            key=lambda candidate: candidate[0],
        )
        return proof_type, citation
    return None, None


def _origin_proof_priority(proof_type: str) -> int:
    """Rank filing-valid preferential proofs above generic origin evidence."""

    canonical = _proof_key(proof_type)
    if canonical in {
        "eur1",
        "eurmed",
        "forma",
        "importerknowledge",
        "origindeclaration",
        "statementoninvoice",
        "statementonorigin",
    }:
        return 2
    if _is_generic_certificate_of_origin_value(proof_type):
        return 0
    return 1


def _published_origin_proof_type(context: DeclarationOriginLineContext) -> str | None:
    """Return a product-origin proof type without publishing A.TR movement labels."""

    return _published_origin_proof(context)[0]


def _canonical_origin_evidence_type(evidence: OriginEvidence) -> str:
    """Return a canonical proof type while preserving unrecognized labels."""

    if evidence.evidence_type != "other":
        return evidence.evidence_type
    value = str(evidence.value or "")
    key = re.sub(r"[^a-z0-9]", "", value.casefold())
    for marker, proof_type in (
        ("statementonorigin", "statement_on_origin"),
        ("statementoninvoice", "statement_on_invoice"),
        ("origindeclaration", "origin_declaration"),
        ("importerknowledge", "importer_knowledge"),
    ):
        if marker in key:
            return proof_type
    return value


def _is_generic_certificate_of_origin_value(value: str) -> bool:
    """Return whether a proof value is generic non-preferential COO evidence."""

    key = re.sub(r"[^a-z0-9]", "", value.casefold())
    return key in {
        "certificateoforigin",
        "certoforigin",
        "coo",
        "genericcertificateoforigin",
        "nonpreferentialcertificateoforigin",
    }


def _is_atr_proof_value(value: str) -> bool:
    """Return whether a proof-looking value is actually A.TR movement evidence."""

    key = re.sub(r"[^a-z0-9]", "", value.casefold())
    if key in {
        "atr",
        "atrcertificate",
        "atrmovementcertificate",
        "movementcertificateatr",
    }:
        return True
    text = value.strip().casefold()
    if re.match(
        r"^a(?:[^a-z0-9]+t[^a-z0-9]*r|t[^a-z0-9]+r)(?:$|[^a-z0-9])",
        text,
    ):
        return True
    return bool(re.match(r"^atr\s+(?:certificate|movement\s+certificate|no\.?|number)\b", text))


def _movement_free_circulation_document(context: DeclarationOriginLineContext) -> str | None:
    """Return the movement/free-circulation document type, when present."""

    for evidence in _movement_evidence(context):
        if _is_atr_evidence(evidence):
            return "A.TR"
    return None


def _duty_treatment_result(
    context: DeclarationOriginLineContext,
    *,
    agreement_slug: str | None,
    agreement_name: str,
    status: DeclarationOriginPreferenceStatus,
) -> DutyTreatmentResult:
    """Return minimal duty treatment state separate from country origin."""

    country_code = normalize_country_code(context.source_country)
    preference_claimed = agreement_slug is not None
    preference_available = status is DeclarationOriginPreferenceStatus.QUALIFIES
    preference_needs_review = preference_claimed and status in {
        DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
        DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE,
    }
    preferential_origin_country = country_code if preference_available else None
    preferential_statement = _preferential_origin_statement(context)
    movement_evidence = [
        evidence
        for evidence in _movement_evidence(context)
        if _is_atr_evidence(evidence)
    ]
    customs_union_selected = bool(movement_evidence) and agreement_slug in {
        None,
        "eu_turkey",
    }
    if agreement_slug is not None and not customs_union_selected:
        return DutyTreatmentResult(
            line_id=context.line_id,
            route="preferential_agreement",
            status="selected",
            treatment_name=agreement_name or agreement_slug,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            required_actions=[],
            notes=[
                "Preferential agreement selected; PSR/proof evidence controls preference readiness."
            ],
            non_preferential_origin_country=country_code,
            preferential_origin_country=preferential_origin_country,
            preferential_origin_statement=preferential_statement,
            preference_claimed=preference_claimed,
            preference_available=preference_available,
            preference_needs_review=preference_needs_review,
        )
    if customs_union_selected:
        evidence_values = _dedupe(
            [
                value
                for item in movement_evidence
                for value in (
                    item.notes,
                    item.document_reference,
                    item.citation.citation if item.citation is not None else None,
                )
                if value
            ]
        )
        return DutyTreatmentResult(
            line_id=context.line_id,
            route="customs_union",
            status="requires_review",
            treatment_name="EU-Turkiye customs union (A.TR movement evidence)",
            evidence=evidence_values,
            required_actions=["manual_treatment_review"],
            notes=["A.TR is movement/free-circulation evidence, not product-origin proof."],
            non_preferential_origin_country=country_code,
            preferential_origin_country=preferential_origin_country,
            preferential_origin_statement=preferential_statement,
            movement_free_circulation_document="A.TR",
            preference_claimed=True,
            preference_available=preference_available,
            preference_needs_review=True,
        )
    return DutyTreatmentResult(
        line_id=context.line_id,
        route="ordinary_duty",
        status="not_selected",
        treatment_name="Ordinary duty / no preferential treatment selected",
        required_actions=["agreement_selection"],
        notes=[
            "No preferential agreement or treatment is selected; product country remains available for duty lookup."
        ],
        non_preferential_origin_country=country_code,
        preferential_origin_statement=preferential_statement,
        movement_free_circulation_document="A.TR" if movement_evidence else None,
        preference_claimed=False,
        preference_available=False,
        preference_needs_review=bool(movement_evidence),
    )


def _preference_origin_result(
    result: DeclarationOriginPreferenceResult,
) -> PreferenceOriginResult:
    """Return preferential-origin state from the deterministic preference result."""

    return PreferenceOriginResult(
        line_id=result.line_id,
        status=result.status.value,
        agreement_slug=result.agreement_slug,
        agreement_name=result.agreement_name,
        preference_eligible=result.preference_eligible,
        missing_evidence=list(result.missing_evidence),
        required_evidence=list(result.required_evidence),
        blocking_reasons=list(result.blocking_reasons),
        summary=result.summary,
    )


def _build_result(
    *,
    context: DeclarationOriginLineContext,
    agreement_slug: str | None,
    agreement_name: str,
    accepted_proofs: list[str],
    status: DeclarationOriginPreferenceStatus,
    missing_evidence: list[str],
    warnings: list[str],
    explanation: str,
    selected_rule: DeclarationOriginPsrRule | None = None,
    evaluation: DeterministicOriginEvaluationResult | None = None,
    treaty_citations: list[Citation] | None = None,
    origin_evidence_pack: OriginClaimEvidencePack | None = None,
) -> DeclarationOriginPreferenceResult:
    missing = _dedupe(missing_evidence)
    final_warnings = _dedupe(warnings)
    preference_eligible = _preference_flag(status)
    summary = _summary(status, agreement_name, missing, selected_rule)
    citations = treaty_citations or []
    country_result = _country_of_origin_result(context)
    movement_document = _movement_free_circulation_document(context)
    preference_claimed = agreement_slug is not None or movement_document is not None
    preference_available = status is DeclarationOriginPreferenceStatus.QUALIFIES
    preference_needs_review = preference_claimed and (
        status
        in {
            DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
            DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE,
        }
        or movement_document is not None
    )
    result = DeclarationOriginPreferenceResult(
        line_id=context.line_id,
        taric_code=context.taric_code,
        source_country=context.source_country,
        destination_market=context.destination_market,
        agreement_slug=agreement_slug,
        agreement_name=agreement_name,
        status=status,
        preference_eligible=preference_eligible,
        selected_rule=selected_rule,
        deterministic_status=evaluation.status if evaluation is not None else None,
        psr_evaluation=evaluation,
        proof_type=_published_origin_proof_type(context),
        accepted_proofs=accepted_proofs,
        direct_transport=context.direct_transport,
        missing_evidence=missing,
        review_actions=_review_actions_for_status(status, missing, selected_rule, final_warnings),
        treaty_citations=citations,
        finality=_declaration_finality(status),
        blocking_reasons=_declaration_blockers(status, missing, final_warnings, explanation),
        required_evidence=missing,
        legal_basis=_declaration_legal_basis(citations, selected_rule),
        warnings=final_warnings,
        explanation=explanation,
        summary=summary,
        country_of_origin_result=country_result,
        duty_treatment_result=_duty_treatment_result(
            context,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            status=status,
        ),
        origin_evidence_pack=origin_evidence_pack,
        non_preferential_origin_country=country_result.country_code,
        preferential_origin_country=country_result.country_code if preference_available else None,
        preferential_origin_statement=_preferential_origin_statement(context),
        movement_free_circulation_document=movement_document,
        preference_claimed=preference_claimed,
        preference_available=preference_available,
        preference_needs_review=preference_needs_review,
    )
    canonical_flow = OriginService.apply_finality_to_flow(
        result.to_origin_flow_result(),
        _origin_request_from_declaration_context(context),
    )
    result.preference_eligible = canonical_flow.preference_eligible
    result.finality = canonical_flow.finality
    result.blocking_reasons = list(canonical_flow.blocking_reasons)
    result.required_evidence = list(canonical_flow.required_evidence)
    result.legal_basis = list(canonical_flow.legal_basis)
    result.override_applied = canonical_flow.override_applied
    result.applied_override = canonical_flow.applied_override
    result.preference_origin_result = _preference_origin_result(result)
    if (
        result.country_of_origin_result is not None
        and result.preference_origin_result is not None
        and result.duty_treatment_result is not None
    ):
        result.origin_workbench = OriginWorkbenchResult(
            line_id=result.line_id,
            non_preferential_origin=result.country_of_origin_result,
            preferential_origin=result.preference_origin_result,
            origin_evidence=_origin_evidence(context),
            movement_free_circulation_evidence=_movement_evidence(context),
            duty_treatment=result.duty_treatment_result,
        )
    return result


def _origin_request_from_declaration_context(
    context: DeclarationOriginLineContext,
) -> OriginRequest:
    """Map declaration-origin context to the canonical origin request.

    Args:
        context: Declaration line facts used for deterministic origin review.

    Returns:
        Canonical origin request for shared finality enforcement.

    Raises:
        pydantic.ValidationError: If canonical fields are invalid.
    """

    return OriginRequest(
        trade_direction="import",
        hs_code=context.taric_code,
        partner_country=context.source_country or "",
        agreement_slug=context.agreement_slug,
        proof_of_origin_available=context.proof_available,
        proof_of_origin_type=context.proof_type,
        manufacturing_description="; ".join(context.manufacturing_operations) or None,
        bom_provided={
            "complete": context.bom_complete,
            "components": [material.model_dump(mode="json") for material in context.bom_components],
        }
        if context.bom_components
        else None,
        input_hs_codes=[
            material.hs_code
            for material in context.bom_components
            if material.hs_code and material.origin_status == MaterialOriginStatus.NON_ORIGINATING
        ]
        or None,
        exw_price=context.product_value,
        cumulation_applied=context.cumulation_applied,
        cumulation_type=context.cumulation_type,
        cumulation_partner_proof_available=context.cumulation_partner_proof_available,
        pem_rule_compatibility_confirmed=context.pem_rule_compatibility_confirmed,
        long_term_supplier_declaration_available=context.long_term_supplier_declaration_available,
        repeated_supplies=context.repeated_supplies,
        direct_transport=context.direct_transport,
    )


def _origin_claim_evidence_pack_request(
    context: DeclarationOriginLineContext,
    *,
    agreement_slug: str | None,
    agreement_name: str,
    accepted_proofs: list[str],
) -> OriginClaimEvidencePackRequest:
    """Map declaration-origin context to a filing evidence-pack request.

    Args:
        context: Declaration line facts used for origin review.
        agreement_slug: Resolved agreement slug.
        agreement_name: Human-readable agreement name.
        accepted_proofs: Agreement proof types accepted for preference claims.

    Returns:
        Core filing-prep requirement request.
    """

    proof_type = context.proof_type
    if proof_type and _has_separate_rex_evidence(context):
        proof_type = f"{proof_type}; REX"
    return OriginClaimEvidencePackRequest(
        agreement_slug=agreement_slug,
        agreement_name=agreement_name,
        source_country=context.source_country,
        destination_market=context.destination_market,
        hs_code=context.taric_code,
        accepted_proofs=accepted_proofs,
        proof_available=context.proof_available,
        proof_type=proof_type,
        proof_citation=context.proof_citation,
        direct_transport=context.direct_transport,
        direct_transport_evidence=list(context.direct_transport_evidence),
    )


def _has_separate_rex_evidence(context: DeclarationOriginLineContext) -> bool:
    """Return whether product-origin evidence separately supplies REX authorization."""

    return any(
        evidence.value and "rex" in _proof_key(str(evidence.value))
        for evidence in _origin_evidence(context)
    )


def _missing_from_origin_evidence_pack(
    evidence_pack: OriginClaimEvidencePack,
) -> list[str]:
    """Return declaration review keys from an origin evidence pack.

    Args:
        evidence_pack: Filing-prep origin evidence pack.

    Returns:
        Canonical missing evidence keys used by declaration review actions.
    """

    return _dedupe(evidence_pack.missing_evidence)


def _preference_flag(status: DeclarationOriginPreferenceStatus) -> bool | None:
    if status == DeclarationOriginPreferenceStatus.QUALIFIES:
        return True
    if status == DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY:
        return False
    return None


def _declaration_finality(status: DeclarationOriginPreferenceStatus) -> DecisionFinality:
    if status in {
        DeclarationOriginPreferenceStatus.QUALIFIES,
        DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
    }:
        return "final"
    if status == DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE:
        return "requires_review"
    return "requires_input"


def _declaration_blockers(
    status: DeclarationOriginPreferenceStatus,
    missing: list[str],
    warnings: list[str],
    explanation: str,
) -> list[str]:
    if status in {
        DeclarationOriginPreferenceStatus.QUALIFIES,
        DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
    }:
        return []
    blockers: list[str] = []
    if explanation:
        blockers.append(explanation)
    if missing:
        blockers.append(f"Missing origin evidence: {', '.join(missing)}")
    if status == DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE:
        blockers.append("Manual legal review is required for unsupported origin rule text.")
    blockers.extend(warnings)
    return _dedupe(blockers)


def _declaration_legal_basis(
    citations: list[Citation],
    selected_rule: DeclarationOriginPsrRule | None,
) -> list[str]:
    basis: list[str] = []
    if selected_rule is not None:
        basis.append(f"psr:{selected_rule.agreement_slug}:{selected_rule.hs_range}")
    for citation in citations:
        basis.append(f"{citation.source_type}:{citation.citation}")
    return _dedupe(basis)


def _summary(
    status: DeclarationOriginPreferenceStatus,
    agreement_name: str,
    missing: list[str],
    selected_rule: DeclarationOriginPsrRule | None,
) -> str:
    agreement = agreement_name or "selected agreement"
    if status == DeclarationOriginPreferenceStatus.QUALIFIES:
        return f"Preference qualifies under {agreement}."
    if status == DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY:
        return f"Preference cannot be claimed under {agreement} on supplied facts."
    if status == DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE:
        return f"Manual legal review required for unsupported PSR under {agreement}."
    rule_text = f" PSR {selected_rule.hs_range}" if selected_rule is not None else ""
    missing_text = ", ".join(missing) if missing else "origin evidence"
    return f"Missing evidence for{rule_text}: {missing_text}."


def _review_actions_for_status(
    status: DeclarationOriginPreferenceStatus,
    missing: list[str],
    selected_rule: DeclarationOriginPsrRule | None,
    warnings: list[str],
) -> list[DeclarationOriginReviewAction]:
    actions: list[DeclarationOriginReviewAction] = []
    seen: set[str] = set()
    for missing_key in missing:
        _append_missing_action(actions, seen, missing_key, selected_rule)
    if status == DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE:
        _append_action(
            actions,
            seen,
            action_id="origin:manual_legal_review",
            label="Review unsupported origin rule",
            category="manual_origin_review",
            field_key="manual_signoff",
            reason="The PSR text is outside deterministic evaluator coverage.",
            citation=selected_rule.source_citation if selected_rule else None,
        )
    for warning in warnings:
        if "ex-specific" in warning.lower():
            _append_action(
                actions,
                seen,
                action_id="origin:confirm_ex_rule",
                label="Confirm ex-rule product scope",
                category="psr_selection",
                field_key="manual_signoff",
                reason=warning,
                citation=selected_rule.source_citation if selected_rule else None,
            )
    return actions


def _append_missing_action(
    actions: list[DeclarationOriginReviewAction],
    seen: set[str],
    missing_key: str,
    selected_rule: DeclarationOriginPsrRule | None,
) -> None:
    labels: dict[str, tuple[str, str, ReviewFieldKey | None]] = {
        "agreement_selection": (
            "Select preference agreement or no-preference treatment",
            "agreement_selection",
            None,
        ),
        "source_country": ("Confirm source country", "country_context", None),
        "destination_market": ("Confirm destination market", "country_context", None),
        "product_specific_rule": ("Load product-specific rule", "psr_selection", None),
        "bom_components": ("Provide complete BOM", "origin_evidence", "bom_components"),
        "supplier_declaration": (
            "Provide supplier declaration",
            "origin_evidence",
            "supplier_declaration",
        ),
        "manufacturing_notes": (
            "Provide manufacturing operations",
            "origin_evidence",
            "manufacturing_notes",
        ),
        "proof_or_licence_present": (
            "Provide proof of origin",
            "proof_of_origin",
            "proof_or_licence_present",
        ),
        "statement_on_origin": (
            "Provide statement on origin",
            "proof_of_origin",
            "proof_or_licence_present",
        ),
        "exporter_authorization": (
            "Confirm exporter authorization",
            "proof_of_origin",
            "proof_or_licence_present",
        ),
        "importer_knowledge_records": (
            "Provide importer knowledge records",
            "origin_evidence",
            "proof_or_licence_present",
        ),
        "origin_corpus_coverage": (
            "Review agreement corpus coverage",
            "manual_origin_review",
            "manual_signoff",
        ),
        "direct_transport": (
            "Provide direct transport evidence",
            "transport",
            "direct_transport",
        ),
        "manual legal review of unsupported PSR text": (
            "Review unsupported origin rule",
            "manual_origin_review",
            "manual_signoff",
        ),
    }
    label, category, field_key = labels.get(
        missing_key,
        (f"Review origin evidence: {missing_key}", "origin_evidence", None),
    )
    _append_action(
        actions,
        seen,
        action_id=f"origin:{missing_key}",
        label=label,
        category=category,
        field_key=field_key,
        reason=_missing_action_reason(missing_key),
        citation=selected_rule.source_citation if selected_rule else None,
    )


def _missing_action_reason(missing_key: str) -> str:
    if missing_key == "agreement_selection":
        return (
            "Choose a preferential agreement, A.TR customs-union treatment, "
            "or no preference claim before relying on origin preference."
        )
    return f"Origin preference determination requires {missing_key}."


def _append_action(
    actions: list[DeclarationOriginReviewAction],
    seen: set[str],
    *,
    action_id: str,
    label: str,
    category: str,
    field_key: ReviewFieldKey | None,
    reason: str,
    citation: str | None,
) -> None:
    if action_id in seen:
        return
    seen.add(action_id)
    actions.append(
        DeclarationOriginReviewAction(
            action_id=action_id,
            label=label,
            category=category,
            field_key=field_key,
            blocking=True,
            reason=reason,
            citation=citation,
        )
    )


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
        "declarationoforigin",
    }
    if proof_key in statement_keys and accepted_keys & statement_keys:
        return True
    if any(statement_key in proof_key for statement_key in statement_keys):
        return bool(accepted_keys & (statement_keys | {"rex"}))
    if "rex" in proof_key and "rex" in accepted_keys:
        return True
    importer_knowledge_keys = {"importerknowledge", "importersknowledge"}
    if any(key in proof_key for key in importer_knowledge_keys):
        return bool(accepted_keys & importer_knowledge_keys)
    if proof_key == "eur1" and "eur1" in accepted_keys:
        return True
    return proof_key == "eurmed" and "eurmed" in accepted_keys


def _proof_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _rule_needs_materials(rule_text: str) -> bool:
    lowered = rule_text.lower()
    return any(
        marker in lowered
        for marker in (
            "cth",
            "ctsh",
            "change of",
            "maxnom",
            "non-originating material",
            "non originating material",
            "rvc",
            "regional value",
            "value added",
            "manufacture from",
        )
    )


def _hs_range_matches(hs_code: str, hs_range: str) -> bool:
    normalized = _normalize_code(hs_code)
    if normalized is None:
        return False
    range_match = re.search(r"(\d{1,10})\D*-\D*(\d{1,10})", hs_range)
    if range_match:
        start, end = range_match.groups()
        length = max(len(start), len(end), min(len(normalized), max(len(start), len(end))))
        candidate = normalized[:length].ljust(length, "0")
        return start.ljust(length, "0") <= candidate <= end.ljust(length, "9")
    for token in re.findall(r"\d{1,10}", hs_range):
        if normalized.startswith(token) or token.startswith(normalized):
            return True
    return False


def _hs_range_specificity(hs_range: str) -> int:
    tokens = re.findall(r"\d{1,10}", hs_range)
    return max((len(token) for token in tokens), default=0)


def _ex_rule_matches_product(
    rule: DeclarationOriginPsrRule,
    description: str,
) -> bool:
    description_tokens = set(_tokens(description))
    if not description_tokens:
        return False
    rule_tokens = set(_tokens(rule.hs_range)) - {
        "chapter",
        "heading",
        "subheading",
        "rule",
        "origin",
    }
    return bool(description_tokens & rule_tokens)


def _normalize_code(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", value)
    return digits or None


def _country_key(value: str | None) -> str:
    if value is None:
        return ""
    normalized = re.sub(r"[^a-z0-9]", "", value.lower())
    aliases = {
        "gb": "unitedkingdom",
        "uk": "unitedkingdom",
        "greatbritain": "unitedkingdom",
        "southkorea": "southkorea",
        "korea": "southkorea",
        "kr": "southkorea",
        "japan": "japan",
        "jp": "japan",
        "canada": "canada",
        "ca": "canada",
        "europeanunion": "eu",
    }
    return aliases.get(normalized, normalized)


def _tokens(value: str) -> list[str]:
    return [token for token in re.split(r"\W+", value.lower()) if len(token) > 3]


def _collapse_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _dedupe(values: list[str | None]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _collapse_spaces(str(value)) if value else ""
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _dedupe_citations(citations: list[Citation]) -> list[Citation]:
    deduped: list[Citation] = []
    seen: set[tuple[str, str, str]] = set()
    for citation in citations:
        key = (citation.source_type, citation.title, citation.citation)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(citation)
    return deduped


__all__ = [
    "ContentRepositoryDeclarationOriginRuleProvider",
    "DeclarationOriginLineContext",
    "DeclarationOriginMaterial",
    "DeclarationOriginPreferenceResult",
    "DeclarationOriginPreferenceStatus",
    "DeclarationOriginPsrRule",
    "DeclarationOriginReviewAction",
    "DeclarationOriginRuleProvider",
    "determine_declaration_origin_preference",
]
