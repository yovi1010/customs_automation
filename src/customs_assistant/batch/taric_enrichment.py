"""Declaration line enrichment with TARIC measure risks."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence  # noqa: TC003
from datetime import date  # noqa: TC003
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.core.duty_expression import DutyExpression  # noqa: TC001
from customs_assistant.core.duty_service import DutyResult, TaricDutyService
from customs_assistant.core.models import ReviewFieldKey, TaricAdditionalCode, TaricMeasureRisk
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine


class DeclarationTaricLineContext(BaseModel):
    """Approved declaration line context used for TARIC enrichment.

    Args:
        line_id: Stable declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        origin_country: Origin or geographical context.
        reference_date: Date used to evaluate validity.
        regulatory_context: Complete date/origin/destination/procedure/preference context.
        additional_code: Reviewer-supplied additional TARIC code.
        additional_codes: Reviewer-supplied additional TARIC code contracts.
        preferential_agreements: Potential preferential agreements to review.
        classification_approved: Whether classification approval is final enough for filing.
        alternative_candidate_codes: Other 10-digit workbench candidates shown for review.
    """

    line_id: str
    taric_code: str
    origin_country: str | None = None
    reference_date: date | str | None = None
    destination_country: str | None = None
    customs_procedure: str | None = None
    preference: str | None = None
    regulatory_context: TaricRegulatoryContext | None = None
    additional_code: str | None = None
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    preferential_agreements: list[str] = Field(default_factory=list)
    classification_approved: bool = True
    alternative_candidate_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def build_regulatory_context(self) -> DeclarationTaricLineContext:
        """Build the shared context while preserving legacy constructor fields."""

        if self.regulatory_context is None:
            self.regulatory_context = TaricRegulatoryContext.model_validate(
                {
                    "effective_date": self.reference_date,
                    "origin_country": self.origin_country,
                    "destination_country": self.destination_country,
                    "customs_procedure": self.customs_procedure,
                    "preference": self.preference,
                }
            )
        self.origin_country = self.regulatory_context.origin_country
        self.reference_date = self.regulatory_context.effective_date
        return self


class DeclarationTaricReviewAction(BaseModel):
    """Reviewer action required by enriched TARIC measures.

    Args:
        action_id: Stable action identifier.
        label: Human-readable action label.
        category: Risk category that triggered the action.
        field_key: Reviewer field to collect, when applicable.
        blocking: Whether declaration approval should wait for this action.
        reason: Reviewer-facing explanation.
        measure_type_id: TARIC measure type ID that triggered the action.
        citation: Regulation, OJ, document, or source URL reference.
    """

    action_id: str
    label: str
    category: str
    field_key: ReviewFieldKey | None = None
    blocking: bool = False
    reason: str = ""
    measure_type_id: int | None = None
    citation: str | None = None


class PreferentialOpportunity(BaseModel):
    """Preference or suspension opportunity for a declaration line.

    Args:
        label: Opportunity label.
        reason: Reviewer-facing reason.
        source: Source category, such as agreement context or TARIC suspension.
        review_required: Whether reviewer evidence is needed before use.
    """

    label: str
    reason: str
    source: str
    review_required: bool = True


class DeclarationTaricEnrichment(BaseModel):
    """TARIC measure enrichment result for one declaration line.

    Args:
        line_id: Declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        origin_country: Origin or geographical context.
        regulatory_context: Date-bound legal context used for the lookup.
        mfn_duty_rate: MFN duty rate from duty lookup, when available.
        duty_expression: Parsed duty expression when available.
        measure_risks: Structured TARIC measure risks.
        additional_codes: Separate 4-character TARIC additional codes surfaced by measures.
        preferential_opportunities: Preference/suspension opportunities.
        review_actions: Reviewer actions required before approval/export.
        blocking_action_count: Number of blocking review actions.
        regulatory_summary: Compact reviewer-facing summary.
        status: Enrichment status, including provisional pre-approval lookups.
        failure_reason: Provider failure reason when lookup could not complete.
        alternative_candidate_codes: Other classification candidates preserved for review.
    """

    line_id: str
    taric_code: str
    origin_country: str | None = None
    regulatory_context: TaricRegulatoryContext = Field(default_factory=TaricRegulatoryContext)
    mfn_duty_rate: float | None = None
    duty_expression: DutyExpression | None = None
    measure_risks: list[TaricMeasureRisk] = Field(default_factory=list)
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    preferential_opportunities: list[PreferentialOpportunity] = Field(default_factory=list)
    review_actions: list[DeclarationTaricReviewAction] = Field(default_factory=list)
    blocking_action_count: int = 0
    regulatory_summary: str = ""
    status: Literal["checked", "provisional_not_approved", "not_checked", "lookup_failed"] = "checked"
    failure_reason: str = ""
    alternative_candidate_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def reject_success_without_regulatory_context(self) -> DeclarationTaricEnrichment:
        """Downgrade legacy success records that lack mandatory legal context."""

        if self.status not in {"checked", "provisional_not_approved"}:
            return self
        missing_inputs = self.regulatory_context.missing_required_inputs()
        if not missing_inputs:
            return self
        missing_labels = ", ".join(item.replace("_", " ") for item in missing_inputs)
        reason = (
            "TARIC/NTM enrichment was not checked because the persisted audit record "
            f"is missing mandatory regulatory context: {missing_labels}."
        )
        self.status = "not_checked"
        self.failure_reason = self.failure_reason or reason
        self.regulatory_summary = self.regulatory_summary or reason
        if not any(action.category == "taric_regulatory_context_missing" for action in self.review_actions):
            self.review_actions.append(
                DeclarationTaricReviewAction(
                    action_id=f"taric_enrichment:missing_context:{self.line_id}",
                    label="Complete TARIC regulatory context",
                    category="taric_regulatory_context_missing",
                    field_key="manual_signoff",
                    blocking=True,
                    reason=reason,
                )
            )
        self.blocking_action_count = sum(1 for action in self.review_actions if action.blocking)
        return self


class DeclarationTaricRiskProvider(Protocol):
    """Async provider contract for TARIC duty and risk lookup."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Fetch duty/risk result for one TARIC context.

        Args:
            taric_code: TARIC/CN/HS code.
            origin_country: Origin country or empty string.
            reference_date: Effective date for the legal lookup.

        Returns:
            Duty result with structured measure risks.
        """


async def enrich_approved_declaration_taric_lines(
    lines: Sequence[NormalizedDeclarationLine],
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    duty_service: DeclarationTaricRiskProvider | None = None,
    reference_date: date | str | None = None,
    destination_country: str | None = None,
    customs_procedure: str | None = None,
    preference: str | None = None,
    preferential_agreements: Sequence[str] | None = None,
    include_provisional: bool = False,
) -> list[DeclarationTaricEnrichment]:
    """Enrich approved declaration lines with an injectable TARIC provider.

    Args:
        lines: Normalized declaration lines in workflow order.
        classification_workbenches: Classification workbenches keyed by line ID.
        duty_service: Optional async duty/risk provider. Defaults per line to
            ``enrich_declaration_taric_line`` runtime behavior.
        reference_date: Date used for TARIC validity context when supplied.
        destination_country: Import destination/member-state context.
        customs_procedure: Customs procedure or procedure-code context.
        preference: Explicit preference claim or ``none``.
        preferential_agreements: Optional declaration-level preference context.
        include_provisional: When true, enrich selected pending candidates for
            review-only visibility before classification approval.

    Returns:
        TARIC enrichments for approved and non-blocked line classifications.
        Provider failures are returned as reviewable non-success enrichments.
    """

    contexts = _taric_line_contexts(
        lines,
        classification_workbenches,
        reference_date=reference_date,
        destination_country=destination_country,
        customs_procedure=customs_procedure,
        preference=preference,
        preferential_agreements=preferential_agreements or [],
        include_provisional=include_provisional,
    )
    if not contexts:
        return []
    return list(
        await asyncio.gather(
            *(
                _enrich_taric_context_with_failure_state(
                    context,
                    duty_service=duty_service,
                )
                for context in contexts
            )
        )
    )


async def enrich_declaration_taric_line(
    context: DeclarationTaricLineContext,
    *,
    duty_service: DeclarationTaricRiskProvider | None = None,
) -> DeclarationTaricEnrichment:
    """Enrich an approved declaration line with TARIC duty and measure risks.

    Args:
        context: Approved declaration line context.
        duty_service: Optional async duty/risk provider. Defaults to TaricDutyService.

    Returns:
        Declaration-facing TARIC enrichment with review actions.
    """

    service = duty_service or TaricDutyService()
    regulatory_context = context.regulatory_context or TaricRegulatoryContext()
    missing_inputs = regulatory_context.missing_required_inputs()
    if missing_inputs:
        return _regulatory_context_not_checked(context, missing_inputs)
    result = await service.get_duty_rate_with_warnings(
        context.taric_code,
        context.origin_country or "",
        reference_date=regulatory_context.effective_date,
    )
    risks = list(result.measure_risks)
    additional_codes = _additional_codes_from_context_and_risks(context, risks)
    opportunities = _preferential_opportunities(context, risks)
    review_actions = _review_actions_for_risks(risks)
    status: Literal["checked", "provisional_not_approved"] = (
        "checked" if context.classification_approved else "provisional_not_approved"
    )
    if not context.classification_approved:
        review_actions.append(_provisional_taric_review_action(context))
    return DeclarationTaricEnrichment(
        line_id=context.line_id,
        taric_code=context.taric_code,
        origin_country=context.origin_country,
        regulatory_context=regulatory_context,
        mfn_duty_rate=result.rate,
        duty_expression=result.duty_expression,
        measure_risks=risks,
        additional_codes=additional_codes,
        preferential_opportunities=opportunities,
        review_actions=review_actions,
        blocking_action_count=sum(1 for action in review_actions if action.blocking),
        regulatory_summary=_summary(
            result.rate,
            risks,
            review_actions,
            opportunities,
            provisional=not context.classification_approved,
        ),
        status=status,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
    )


def _taric_line_contexts(
    lines: Sequence[NormalizedDeclarationLine],
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    reference_date: date | str | None,
    destination_country: str | None,
    customs_procedure: str | None,
    preference: str | None,
    preferential_agreements: Sequence[str],
    include_provisional: bool,
) -> list[DeclarationTaricLineContext]:
    workbench_by_line = {
        workbench.line_id: workbench for workbench in classification_workbenches
    }
    contexts: list[DeclarationTaricLineContext] = []
    for line in lines:
        workbench = workbench_by_line.get(line.line_id)
        if workbench is None:
            continue
        classification_approved = _workbench_can_run_taric_enrichment(workbench)
        if not classification_approved and not include_provisional:
            continue
        taric_code = _selected_taric_code(workbench)
        if taric_code is None:
            continue
        if len(taric_code) != 10:
            continue
        contexts.append(
            DeclarationTaricLineContext(
                line_id=line.line_id,
                taric_code=taric_code,
                origin_country=line.origin_country or workbench.origin_country,
                reference_date=reference_date,
                destination_country=destination_country,
                customs_procedure=customs_procedure,
                preference=preference,
                preferential_agreements=list(preferential_agreements),
                classification_approved=classification_approved,
                alternative_candidate_codes=_alternative_candidate_codes(
                    workbench,
                    selected_taric_code=taric_code,
                ),
            )
        )
    return contexts


async def _enrich_taric_context_with_failure_state(
    context: DeclarationTaricLineContext,
    *,
    duty_service: DeclarationTaricRiskProvider | None,
) -> DeclarationTaricEnrichment:
    try:
        return await enrich_declaration_taric_line(context, duty_service=duty_service)
    except Exception:
        logger.warning(
            "taric_enrichment.provider_lookup_failed line_id=%s taric_code=%s provider=%s",
            context.line_id,
            context.taric_code,
            _provider_name(duty_service),
        )
        return _failed_taric_enrichment(context)


def _failed_taric_enrichment(
    context: DeclarationTaricLineContext,
) -> DeclarationTaricEnrichment:
    reason = (
        "TARIC/NTM enrichment was not checked because the provider lookup failed; "
        "retry enrichment or record reviewer evidence before relying on TARIC/NTM status."
    )
    blocking = context.classification_approved
    return DeclarationTaricEnrichment(
        line_id=context.line_id,
        taric_code=context.taric_code,
        origin_country=context.origin_country,
        regulatory_context=context.regulatory_context or TaricRegulatoryContext(),
        review_actions=[
            DeclarationTaricReviewAction(
                action_id=f"taric_enrichment:not_checked:{context.line_id}",
                label="Retry TARIC/NTM enrichment",
                category="taric_enrichment_failure",
                field_key="manual_signoff",
                blocking=blocking,
                reason=reason,
            )
        ],
        blocking_action_count=1 if blocking else 0,
        regulatory_summary=reason,
        status="lookup_failed",
        failure_reason=reason,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
    )


def _regulatory_context_not_checked(
    context: DeclarationTaricLineContext,
    missing_inputs: Sequence[str],
) -> DeclarationTaricEnrichment:
    regulatory_context = context.regulatory_context or TaricRegulatoryContext()
    missing_labels = ", ".join(input_name.replace("_", " ") for input_name in missing_inputs)
    reason = (
        "TARIC/NTM enrichment was not checked because mandatory regulatory context is missing: "
        f"{missing_labels}."
    )
    blocking = context.classification_approved
    return DeclarationTaricEnrichment(
        line_id=context.line_id,
        taric_code=context.taric_code,
        origin_country=context.origin_country,
        regulatory_context=regulatory_context,
        review_actions=[
            DeclarationTaricReviewAction(
                action_id=f"taric_enrichment:missing_context:{context.line_id}",
                label="Complete TARIC regulatory context",
                category="taric_regulatory_context_missing",
                field_key="manual_signoff",
                blocking=blocking,
                reason=reason,
            )
        ],
        blocking_action_count=1 if blocking else 0,
        regulatory_summary=reason,
        status="not_checked",
        failure_reason=reason,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
    )


def _workbench_can_run_taric_enrichment(
    workbench: DeclarationClassificationWorkbench,
) -> bool:
    if workbench.can_advance_to_taric_enrichment:
        return True
    return (
        workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED
        and not any(action.blocking for action in workbench.review_actions)
    )


def _selected_taric_code(workbench: DeclarationClassificationWorkbench) -> str | None:
    decision_code = _digits(workbench.decision.selected_taric_code or "")
    if decision_code:
        return decision_code if len(decision_code) == 10 else None
    selected_candidates = [
        candidate
        for candidate in workbench.candidates
        if candidate.selected
    ]
    if selected_candidates:
        selected_code = _digits(selected_candidates[0].taric_code)
        return selected_code if len(selected_code) == 10 else None
    return None


def _alternative_candidate_codes(
    workbench: DeclarationClassificationWorkbench,
    *,
    selected_taric_code: str,
) -> list[str]:
    selected_digits = _digits(selected_taric_code)
    codes: list[str] = []
    for candidate in workbench.candidates:
        candidate_code = _digits(candidate.taric_code)
        if len(candidate_code) != 10 or candidate_code == selected_digits:
            continue
        if candidate_code not in codes:
            codes.append(candidate_code)
    return codes


def _provisional_taric_review_action(
    context: DeclarationTaricLineContext,
) -> DeclarationTaricReviewAction:
    return DeclarationTaricReviewAction(
        action_id=f"taric_enrichment:provisional_not_approved:{context.line_id}",
        label="Approve classification before relying on TARIC enrichment",
        category="taric_enrichment_provisional",
        field_key="manual_signoff",
        blocking=False,
        reason=(
            "TARIC measures were looked up for reviewer visibility before "
            "classification approval; do not rely on them for final filing until "
            "the selected TARIC code is approved."
        ),
    )


def _provider_name(duty_service: DeclarationTaricRiskProvider | None) -> str:
    if duty_service is None:
        return "TaricDutyService"
    return duty_service.__class__.__name__


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _preferential_opportunities(
    context: DeclarationTaricLineContext,
    risks: list[TaricMeasureRisk],
) -> list[PreferentialOpportunity]:
    opportunities = [
        PreferentialOpportunity(
            label=agreement,
            reason="Potential preferential agreement supplied by declaration context; proof and origin rule evidence must be reviewed.",
            source="agreement_context",
        )
        for agreement in context.preferential_agreements
    ]
    for risk in risks:
        if risk.risk_category != "suspension":
            continue
        opportunities.append(
            PreferentialOpportunity(
                label=risk.label,
                reason="TARIC suspension measure may reduce or suspend duty if conditions are met.",
                source="taric_suspension",
            )
        )
    return opportunities


def _review_actions_for_risks(
    risks: list[TaricMeasureRisk],
) -> list[DeclarationTaricReviewAction]:
    actions: list[DeclarationTaricReviewAction] = []
    seen: set[tuple[str, str | None, int | None]] = set()
    for risk in risks:
        _append_additional_code_actions(actions, seen, risk)
        _append_quota_actions(actions, seen, risk)
        _append_licence_certificate_actions(actions, seen, risk)
        _append_blocking_restriction_actions(actions, seen, risk)
        if risk.risk_category == "suspension":
            _append_action(
                actions,
                seen,
                risk,
                label="Review suspension conditions",
                category="suspension",
                field_key="manual_signoff",
                blocking=False,
                reason="Suspension exposure needs reviewer confirmation before applying reduced duty.",
            )
        if risk.review_fields or risk.severity in {"review_required", "blocked"}:
            _append_action(
                actions,
                seen,
                risk,
                label="Manual TARIC signoff",
                category="manual_signoff",
                field_key="manual_signoff",
                blocking=risk.severity == "blocked",
                reason="Structured TARIC measure requires reviewer signoff.",
            )
    return actions


def _additional_codes_from_context_and_risks(
    context: DeclarationTaricLineContext,
    risks: list[TaricMeasureRisk],
) -> list[TaricAdditionalCode]:
    """Return unique additional TARIC codes from reviewer context and risks."""

    additional_codes: list[TaricAdditionalCode] = []
    seen: set[tuple[str, str]] = set()

    def append(additional_code: TaricAdditionalCode) -> None:
        key = (additional_code.code, str(additional_code.measure_id or ""))
        if key in seen:
            return
        seen.add(key)
        additional_codes.append(additional_code)

    for additional_code in context.additional_codes:
        append(additional_code)
    if context.additional_code:
        normalized = context.additional_code.strip().upper().replace(" ", "")
        if len(normalized) == 4 and normalized.isalnum():
            append(TaricAdditionalCode(code=normalized, type="other", required=True))
    for risk in risks:
        for additional_code in risk.additional_codes:
            append(additional_code)
        requirement = risk.additional_code
        if requirement is None or not requirement.additional_code:
            continue
        try:
            append(
                TaricAdditionalCode(
                    code=requirement.additional_code,
                    type="add_cvd" if risk.risk_category == "add_cvd" else "other",
                    measure_id=risk.measure_type_id,
                    description=requirement.description or "",
                    required=requirement.required,
                    source_citation=requirement.citation,
                )
            )
        except ValueError:
            continue
    return additional_codes


def _append_additional_code_actions(
    actions: list[DeclarationTaricReviewAction],
    seen: set[tuple[str, str | None, int | None]],
    risk: TaricMeasureRisk,
) -> None:
    requirement = risk.additional_code
    if not (
        risk.risk_category == "add_cvd"
        or (requirement is not None and requirement.required)
        or "additional_taric_code" in risk.review_fields
    ):
        return
    _append_action(
        actions,
        seen,
        risk,
        label="Confirm manufacturer/exporter",
        category="add_cvd",
        field_key="manufacturer",
        blocking=True,
        reason="ADD/CVD exposure may be manufacturer-specific.",
    )
    _append_action(
        actions,
        seen,
        risk,
        label="Confirm additional TARIC code",
        category="additional_code",
        field_key="additional_taric_code",
        blocking=True,
        reason="Additional TARIC code is required or likely required for this measure.",
    )


def _append_quota_actions(
    actions: list[DeclarationTaricReviewAction],
    seen: set[tuple[str, str | None, int | None]],
    risk: TaricMeasureRisk,
) -> None:
    if risk.risk_category != "quota" and not (risk.quota and risk.quota.exposed):
        return
    _append_action(
        actions,
        seen,
        risk,
        label="Review quota claim",
        category="quota",
        field_key="quota_claimed",
        blocking=bool(risk.quota and risk.quota.licence_required),
        reason="Quota exposure must be reviewed before using a preferential quota rate.",
    )


def _append_licence_certificate_actions(
    actions: list[DeclarationTaricReviewAction],
    seen: set[tuple[str, str | None, int | None]],
    risk: TaricMeasureRisk,
) -> None:
    requirement = risk.licence_or_restriction
    if not (
        risk.risk_category in {"licence", "proof", "surveillance"}
        or (requirement is not None and requirement.required)
    ):
        return
    _append_action(
        actions,
        seen,
        risk,
        label="Confirm licence or certificate evidence",
        category="licence_certificate",
        field_key="proof_or_licence_present",
        blocking=bool(requirement and requirement.blocking),
        reason="TARIC measure requires proof, licence, certificate, or surveillance evidence.",
    )


def _append_blocking_restriction_actions(
    actions: list[DeclarationTaricReviewAction],
    seen: set[tuple[str, str | None, int | None]],
    risk: TaricMeasureRisk,
) -> None:
    if risk.risk_category not in {"prohibition", "restriction"} and risk.severity != "blocked":
        return
    _append_action(
        actions,
        seen,
        risk,
        label="Resolve prohibition or restriction",
        category="prohibition_restriction",
        field_key="manual_signoff",
        blocking=True,
        reason="A prohibition, restriction, or blocked TARIC measure must be resolved before export.",
    )


def _append_action(
    actions: list[DeclarationTaricReviewAction],
    seen: set[tuple[str, str | None, int | None]],
    risk: TaricMeasureRisk,
    *,
    label: str,
    category: str,
    field_key: ReviewFieldKey | None,
    blocking: bool,
    reason: str,
) -> None:
    key = (category, field_key, risk.measure_type_id)
    if key in seen:
        return
    seen.add(key)
    actions.append(
        DeclarationTaricReviewAction(
            action_id=f"{category}:{field_key or 'review'}:{risk.measure_type_id or 'unknown'}",
            label=label,
            category=category,
            field_key=field_key,
            blocking=blocking,
            reason=reason,
            measure_type_id=risk.measure_type_id,
            citation=_risk_citation(risk),
        )
    )


def _risk_citation(risk: TaricMeasureRisk) -> str | None:
    if risk.regulation_oj_ref:
        return risk.regulation_oj_ref
    if risk.regulation_id:
        return risk.regulation_id
    if risk.source_url:
        return risk.source_url
    if risk.citations:
        return risk.citations[0].citation or risk.citations[0].title
    return None


def _summary(
    rate: float | None,
    risks: list[TaricMeasureRisk],
    actions: list[DeclarationTaricReviewAction],
    opportunities: list[PreferentialOpportunity],
    *,
    provisional: bool = False,
) -> str:
    rate_text = f"MFN duty {rate:g}%" if rate is not None else "MFN duty unavailable"
    risk_count = len(risks)
    blocking_count = sum(1 for action in actions if action.blocking)
    opportunity_count = len(opportunities)
    summary = (
        f"{rate_text}; {risk_count} TARIC measure risk(s); "
        f"{blocking_count} blocking review action(s); "
        f"{opportunity_count} preference/suspension opportunity(ies)."
    )
    if provisional:
        return f"Provisional before classification approval; {summary}"
    return summary
