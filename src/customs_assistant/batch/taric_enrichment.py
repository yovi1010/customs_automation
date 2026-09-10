"""Declaration line enrichment with TARIC measure risks."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence  # noqa: TC003
from datetime import date, datetime  # noqa: TC003
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.document_intelligence.models import TechnicalAnalysisRow
from customs_assistant.core.duty_expression import DutyExpression  # noqa: TC001
from customs_assistant.core.duty_service import (
    DutyResult,
    TaricDutyLookupOutcome,
    TaricDutyMeasure,
    TaricDutyMeasureEvaluation,
    TaricDutyService,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    EvidenceProvenance,
    ReviewFieldKey,
    TaricAdditionalCode,
    TaricConditionEvidence,
    TaricMeasureRisk,
)
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.observability import (
    DeclarationWorkflowStep,
    TelemetryStatus,
    emit_declaration_step_event,
    record_metric_tag,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine


class TaricPrecondition(StrEnum):
    """Stable TARIC inputs that can block provider access."""

    TARIC_CODE = "taric_code"
    EFFECTIVE_DATE = "effective_date"
    ORIGIN_COUNTRY = "origin_country"
    DESTINATION_COUNTRY = "destination_country"
    CUSTOMS_PROCEDURE = "customs_procedure"
    PREFERENCE = "preference"


class DeclarationTaricLineContext(BaseModel):
    """Approved declaration line context used for TARIC enrichment.

    Args:
        line_id: Stable declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        origin_country: Non-preferential product origin retained for display and audit.
        duty_treatment_country: Optional geographical treatment context for the
            duty lookup, such as Türkiye for a supported A.TR movement.
        reference_date: Date used to evaluate validity.
        regulatory_context: Complete date/origin/destination/procedure/preference context.
        additional_code: Reviewer-supplied additional TARIC code.
        additional_codes: Reviewer-supplied additional TARIC code contracts.
        preferential_agreements: Potential preferential agreements to review.
        classification_approved: Whether classification approval is final enough for filing.
        alternative_candidate_codes: Other 10-digit workbench candidates shown for review.
        source_references: Document/page evidence retained on precondition issues.
    """

    line_id: str
    taric_code: str
    origin_country: str | None = None
    duty_treatment_country: str | None = None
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
    source_references: list[EvidenceProvenance] = Field(default_factory=list)
    description: str = ""
    composition: str | None = None
    physical_form: str | None = None
    intended_uses: list[str] = Field(default_factory=list)
    technical_analysis_rows: list[TechnicalAnalysisRow] = Field(default_factory=list)
    condition_evidence: list[TaricConditionEvidence] = Field(default_factory=list)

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
        source_references: Document/page evidence supporting the action context.
    """

    action_id: str
    label: str
    category: str
    field_key: str | None = None
    blocking: bool = False
    reason: str = ""
    measure_type_id: int | None = None
    citation: str | None = None
    source_references: list[EvidenceProvenance] = Field(default_factory=list)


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


TaricReviewComponentState = Literal[
    "checked",
    "conditional",
    "failed",
    "needs_review",
    "not_checked",
]


class TaricReviewComponentStatus(BaseModel):
    """Auditable state for one independent TARIC or duty review component.

    Args:
        status: Conservative outcome for this component only.
        source: Provider or content source used for the check.
        source_version: Provider dataset or content version.
        source_retrieved_at: Timestamp attached by the source/provider.
        reason: Reviewer-facing reason for a non-clean state.
    """

    status: TaricReviewComponentState = "not_checked"
    source: str = ""
    source_version: str = ""
    source_retrieved_at: datetime | None = None
    reason: str = ""


class TaricReviewComponentStatuses(BaseModel):
    """Separate states for discovery, conditions, expression, NTM, and calculation."""

    primary_measure_discovery: TaricReviewComponentStatus = Field(
        default_factory=TaricReviewComponentStatus
    )
    measure_conditions: TaricReviewComponentStatus = Field(default_factory=TaricReviewComponentStatus)
    duty_expression: TaricReviewComponentStatus = Field(default_factory=TaricReviewComponentStatus)
    ntm: TaricReviewComponentStatus = Field(default_factory=TaricReviewComponentStatus)
    calculation: TaricReviewComponentStatus = Field(default_factory=TaricReviewComponentStatus)


class DeclarationTaricEnrichment(BaseModel):
    """TARIC measure enrichment result for one declaration line.

    Args:
        line_id: Declaration line identifier.
        taric_code: Approved TARIC/CN/HS code.
        origin_country: Non-preferential product origin retained for display and audit.
        duty_treatment_country: Geographical treatment context actually used for
            the duty lookup, when it differs from product origin.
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
        lookup_outcome: Stable outcome used by review logic and telemetry.
    """

    line_id: str
    taric_code: str
    origin_country: str | None = None
    duty_treatment_country: str | None = None
    regulatory_context: TaricRegulatoryContext = Field(default_factory=TaricRegulatoryContext)
    mfn_duty_rate: float | None = None
    base_duty_rate: float | None = None
    duty_measure_evaluation: TaricDutyMeasureEvaluation | None = None
    candidate_duty_rate: float | None = None
    effective_duty_rate: float | None = None
    conditional_duty_rates: list[float] = Field(default_factory=list)
    duty_expression: DutyExpression | None = None
    selected_measure_type_id: int | None = None
    selected_measure_description: str | None = None
    selected_measure_regulation_id: str | None = None
    measure_source: str = ""
    measure_risks: list[TaricMeasureRisk] = Field(default_factory=list)
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    preferential_opportunities: list[PreferentialOpportunity] = Field(default_factory=list)
    condition_evidence: list[TaricConditionEvidence] = Field(default_factory=list)
    review_actions: list[DeclarationTaricReviewAction] = Field(default_factory=list)
    blocking_action_count: int = 0
    regulatory_summary: str = ""
    discovery_status: Literal["checked", "not_checked", "lookup_failed"] = "not_checked"
    applicability_status: Literal["resolved", "needs_review", "not_checked"] = "not_checked"
    status: Literal["checked", "provisional_not_approved", "not_checked", "lookup_failed"] = "checked"
    failure_reason: str = ""
    alternative_candidate_codes: list[str] = Field(default_factory=list)
    lookup_outcome: TaricDutyLookupOutcome = TaricDutyLookupOutcome.NO_MEASURE
    component_statuses: TaricReviewComponentStatuses = Field(
        default_factory=TaricReviewComponentStatuses
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_combined_status(cls, value: object) -> object:
        """Backfill staged statuses when reopening legacy combined records."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        combined = migrated.get("status", "checked")
        if "discovery_status" not in migrated:
            migrated["discovery_status"] = (
                "lookup_failed"
                if combined == "lookup_failed"
                else "checked"
                if combined in {"checked", "provisional_not_approved"}
                else "not_checked"
            )
        if "applicability_status" not in migrated:
            migrated["applicability_status"] = (
                "resolved"
                if combined in {"checked", "provisional_not_approved"}
                else "not_checked"
            )
        return migrated

    @model_validator(mode="after")
    def reject_success_without_regulatory_context(self) -> DeclarationTaricEnrichment:
        """Downgrade legacy success records that lack mandatory legal context."""

        if self.status not in {"checked", "provisional_not_approved"}:
            return self
        if self.candidate_duty_rate is None:
            self.candidate_duty_rate = self.effective_duty_rate if self.effective_duty_rate is not None else self.mfn_duty_rate
        if self.lookup_outcome == TaricDutyLookupOutcome.CONDITIONAL_MEASURE or self.applicability_status == "needs_review":
            self.status = "not_checked"
            self.applicability_status = "needs_review"
            return self
        missing_inputs = self.regulatory_context.missing_required_inputs()
        if not missing_inputs:
            if self.mfn_duty_rate is not None and self.mfn_duty_rate >= 0:
                self.discovery_status = "checked"
                self.applicability_status = "resolved"
                self.lookup_outcome = TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
                return self
            reason = (
                "TARIC/NTM enrichment was not checked because the persisted audit record "
                "does not contain a final duty rate."
            )
            self.status = "not_checked"
            self.discovery_status = "checked"
            self.applicability_status = "needs_review"
            self.lookup_outcome = TaricDutyLookupOutcome.NO_MEASURE
            self.failure_reason = self.failure_reason or reason
            self.regulatory_summary = self.regulatory_summary or reason
            if not any(action.category == "taric_no_measure" for action in self.review_actions):
                self.review_actions.append(
                    DeclarationTaricReviewAction(
                        action_id=f"taric_enrichment:no_measure:{self.line_id}",
                        label="Resolve missing TARIC duty measure",
                        category="taric_no_measure",
                        field_key="taric_code",
                        blocking=True,
                        reason=reason,
                    )
                )
            self.blocking_action_count = sum(
                1 for action in self.review_actions if action.blocking
            )
            return self
        missing_labels = ", ".join(item.replace("_", " ") for item in missing_inputs)
        reason = (
            "TARIC/NTM enrichment was not checked because the persisted audit record "
            f"is missing mandatory regulatory context: {missing_labels}."
        )
        self.status = "not_checked"
        missing_discovery = self.regulatory_context.missing_discovery_inputs()
        self.discovery_status = "not_checked" if missing_discovery else "checked"
        self.applicability_status = (
            "not_checked" if missing_discovery else "needs_review"
        )
        self.mfn_duty_rate = None
        self.lookup_outcome = TaricDutyLookupOutcome.PRECONDITION_FAILURE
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

    @model_validator(mode="after")
    def separate_candidate_and_effective_rates(self) -> DeclarationTaricEnrichment:
        """Keep discovery evidence without publishing unresolved rates as effective."""
        if self.candidate_duty_rate is None:
            self.candidate_duty_rate = self.effective_duty_rate if self.effective_duty_rate is not None else self.mfn_duty_rate
        if self.status != "checked" or self.applicability_status != "resolved":
            self.effective_duty_rate = None
        return self

    @model_validator(mode="after")
    def derive_legacy_component_statuses(self) -> DeclarationTaricEnrichment:
        """Backfill component states for legacy records without a breakdown."""

        components = self.component_statuses
        if any(
            component.status != "not_checked"
            or component.source
            or component.source_version
            or component.source_retrieved_at is not None
            for component in (
                components.primary_measure_discovery,
                components.measure_conditions,
                components.duty_expression,
                components.ntm,
                components.calculation,
            )
        ):
            return self
        if self.status == "lookup_failed":
            self.component_statuses = TaricReviewComponentStatuses(
                primary_measure_discovery=TaricReviewComponentStatus(
                    status="failed",
                    reason=self.failure_reason,
                ),
                measure_conditions=TaricReviewComponentStatus(
                    status="failed",
                    reason=self.failure_reason,
                ),
                duty_expression=TaricReviewComponentStatus(
                    status="failed",
                    reason=self.failure_reason,
                ),
                ntm=TaricReviewComponentStatus(
                    status="failed",
                    reason=self.failure_reason,
                ),
            )
            return self
        if self.discovery_status == "checked":
            components.primary_measure_discovery.status = "checked"
        if self.lookup_outcome is TaricDutyLookupOutcome.CONDITIONAL_MEASURE:
            components.measure_conditions.status = "conditional"
        elif self.applicability_status == "resolved":
            components.measure_conditions.status = "checked"
        elif self.applicability_status == "needs_review":
            components.measure_conditions.status = "needs_review"
        if self.status == "checked" and self.applicability_status == "resolved":
            components.duty_expression.status = "checked"
        if self.measure_risks:
            components.ntm.status = "conditional"
        elif self.discovery_status == "checked":
            components.ntm.status = "checked"
        return self

    def telemetry_metadata(self) -> dict[str, str | bool | int]:
        """Return PII-safe, low-cardinality TARIC lookup telemetry metadata."""

        return {
            "taric_lookup_outcome": self.lookup_outcome.value,
            "taric_enrichment_status": self.status,
            "taric_discovery_status": self.discovery_status,
            "taric_applicability_status": self.applicability_status,
            "rate_available": self.mfn_duty_rate is not None and self.mfn_duty_rate >= 0,
            "blocking_action_count": self.blocking_action_count,
        }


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


class _DiscoveryCachingRiskProvider:
    """Reuse one dated measure-discovery request across grouped lines."""

    def __init__(
        self,
        provider: DeclarationTaricRiskProvider,
        *,
        destination_country: str | None,
    ) -> None:
        self.provider = provider
        self.destination_country = destination_country or ""
        self._tasks: dict[tuple[str, str, str, str], asyncio.Task[DutyResult]] = {}

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return the shared discovery result for one legal lookup key."""

        key = (
            taric_code,
            str(reference_date or ""),
            origin_country,
            self.destination_country,
        )
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.create_task(
                self.provider.get_duty_rate_with_warnings(
                    taric_code,
                    origin_country,
                    reference_date=reference_date,
                )
            )
            self._tasks[key] = task
        return await task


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
    duty_treatment_country_by_line: Mapping[str, str | None] | None = None,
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
        duty_treatment_country_by_line: Optional treatment country by line for
            duty lookup; product origin remains unchanged in the audit contract.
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
        duty_treatment_country_by_line=duty_treatment_country_by_line or {},
        include_provisional=include_provisional,
    )
    if not contexts:
        return []
    cached_provider = _DiscoveryCachingRiskProvider(
        duty_service or TaricDutyService(),
        destination_country=destination_country,
    )
    return list(
        await asyncio.gather(
            *(
                _enrich_taric_context_with_failure_state(
                    context,
                    duty_service=cached_provider,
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

    regulatory_context = context.regulatory_context or TaricRegulatoryContext()
    missing_discovery_inputs = _missing_taric_discovery_preconditions(
        context,
        regulatory_context,
    )
    missing_applicability_inputs = _missing_taric_applicability_preconditions(
        regulatory_context
    )
    if missing_discovery_inputs:
        return _emit_taric_enrichment_telemetry(
            _regulatory_context_not_checked(
                context,
                [*missing_discovery_inputs, *missing_applicability_inputs],
            )
        )
    service = duty_service or TaricDutyService()
    lookup_country = context.duty_treatment_country or context.origin_country or ""
    result = await service.get_duty_rate_with_warnings(
        context.taric_code,
        lookup_country,
        reference_date=regulatory_context.effective_date,
    )
    return build_declaration_taric_enrichment(context, result)


def build_declaration_taric_enrichment(
    context: DeclarationTaricLineContext, result: DutyResult,
) -> DeclarationTaricEnrichment:
    """Build the same auditable snapshot for pipeline and draft lookup results."""
    regulatory_context = context.regulatory_context or TaricRegulatoryContext()
    missing_applicability_inputs = _missing_taric_applicability_preconditions(regulatory_context)
    lookup_country = context.duty_treatment_country or context.origin_country or ""
    condition_evidence = _condition_evidence_for_result(context, result)
    if result.measure_evaluation is not None and condition_evidence:
        reevaluated = TaricDutyService().evaluate_duty_measures(
            list(result.measure_evaluation.measures),
            origin_country=lookup_country,
            reference_date=regulatory_context.effective_date,
            condition_evidence=condition_evidence,
        )
        result.measure_evaluation = reevaluated
        result.base_rate = reevaluated.base_rate
        result.effective_rate = reevaluated.effective_rate
        result.rate = reevaluated.effective_rate
        result.selected_measure = reevaluated.effective_measure
        result.rate_is_final = reevaluated.is_final
        result.lookup_outcome = reevaluated.lookup_outcome
        result.reviewer_questions = list(reevaluated.reviewer_questions)
    risks = list(result.measure_risks)
    additional_codes = _additional_codes_from_context_and_risks(context, risks)
    opportunities = _preferential_opportunities(context, risks)
    review_actions = _review_actions_for_risks(risks)
    lookup_outcome = _duty_result_lookup_outcome(result)
    failure_reason = ""
    if lookup_outcome is not TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION:
        failure_reason = _lookup_outcome_reason(lookup_outcome)
        review_actions.extend(
            _lookup_outcome_review_actions(
                context,
                result,
                lookup_outcome=lookup_outcome,
                reason=failure_reason,
            )
        )
    if missing_applicability_inputs and lookup_outcome is not TaricDutyLookupOutcome.UPSTREAM_FAILURE:
        missing_labels = ", ".join(
            item.value.replace("_", " ") for item in missing_applicability_inputs
        )
        failure_reason = (
            "Historical TARIC measure discovery completed, but the effective duty remains "
            f"unresolved until applicability context is confirmed: {missing_labels}."
        )
        review_actions.extend(
            _precondition_review_actions(
                context,
                missing_applicability_inputs,
                blocking=context.classification_approved,
            )
        )
    status: Literal["checked", "provisional_not_approved"] = (
        "checked" if context.classification_approved else "provisional_not_approved"
    )
    if lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE:
        resolved_status: Literal[
            "checked", "provisional_not_approved", "not_checked", "lookup_failed"
        ] = "lookup_failed"
    elif missing_applicability_inputs:
        resolved_status = "not_checked"
    elif lookup_outcome is not TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION:
        resolved_status = "not_checked"
    else:
        resolved_status = status
    if (
        not context.classification_approved
        and lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    ):
        review_actions.append(_provisional_taric_review_action(context))
    enrichment = DeclarationTaricEnrichment(
        line_id=context.line_id,
        taric_code=context.taric_code,
        origin_country=context.origin_country,
        duty_treatment_country=context.duty_treatment_country,
        regulatory_context=regulatory_context,
        mfn_duty_rate=(
            result.rate
            if not missing_applicability_inputs
            and lookup_outcome
            in {
                TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION,
                TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            }
            and result.rate is not None
            and result.rate >= 0
            else None
        ),
        base_duty_rate=result.base_rate,
        duty_measure_evaluation=result.measure_evaluation,
        candidate_duty_rate=(
            result.measure_evaluation.candidate_measure.duty_rate
            if result.measure_evaluation is not None
            and result.measure_evaluation.candidate_measure is not None
            else None
        ),
        effective_duty_rate=result.effective_rate,
        selected_measure_type_id=(
            result.selected_measure.measure_type_id
            if result.selected_measure is not None
            else None
        ),
        selected_measure_description=(
            result.selected_measure.description
            if result.selected_measure is not None
            else None
        ),
        selected_measure_regulation_id=(
            result.selected_measure.regulation_id
            if result.selected_measure is not None
            else None
        ),
        measure_source=_taric_measure_source(result),
        conditional_duty_rates=(
            [
                measure.duty_rate
                for measure in result.measure_evaluation.conditional_measures
                if measure.duty_rate is not None
            ]
            if result.measure_evaluation is not None
            else []
        ),
        duty_expression=result.duty_expression,
        measure_risks=risks,
        additional_codes=additional_codes,
        preferential_opportunities=opportunities,
        condition_evidence=condition_evidence,
        review_actions=review_actions,
        blocking_action_count=sum(1 for action in review_actions if action.blocking),
        regulatory_summary=(
            failure_reason
            or _summary(
                result.rate,
                risks,
                review_actions,
                opportunities,
                provisional=not context.classification_approved,
            )
        ),
        discovery_status=(
            "lookup_failed"
            if lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
            else "checked"
        ),
        applicability_status=(
            "resolved"
            if not missing_applicability_inputs
            and lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
            else "needs_review"
        ),
        status=resolved_status,
        failure_reason=failure_reason,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
        lookup_outcome=(
            TaricDutyLookupOutcome.CONDITIONAL_MEASURE
            if missing_applicability_inputs
            and lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
            else lookup_outcome
        ),
        component_statuses=_taric_component_statuses(
            context,
            result,
            lookup_outcome=lookup_outcome,
            missing_applicability_inputs=missing_applicability_inputs,
            condition_evidence=condition_evidence,
            measure_risks=risks,
            failure_reason=failure_reason,
        ),
    )
    return _emit_taric_enrichment_telemetry(enrichment)


def _taric_measure_source(result: DutyResult) -> str:
    """Return compact source metadata for a selected TARIC measure."""

    values = [value for value in (result.source, result.source_version) if value]
    return " / ".join(values)


def _taric_component_statuses(
    context: DeclarationTaricLineContext,
    result: DutyResult,
    *,
    lookup_outcome: TaricDutyLookupOutcome,
    missing_applicability_inputs: Sequence[TaricPrecondition],
    condition_evidence: Sequence[TaricConditionEvidence],
    measure_risks: Sequence[TaricMeasureRisk],
    failure_reason: str,
) -> TaricReviewComponentStatuses:
    """Build independent, source-stamped TARIC component outcomes."""

    metadata = {
        "source": result.source,
        "source_version": result.source_version,
        "source_retrieved_at": result.source_retrieved_at,
    }

    def component(status: TaricReviewComponentState, reason: str = "") -> TaricReviewComponentStatus:
        return TaricReviewComponentStatus(status=status, reason=reason, **metadata)

    if lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE:
        reason = failure_reason or _lookup_outcome_reason(lookup_outcome)
        return TaricReviewComponentStatuses(
            primary_measure_discovery=component("failed", reason),
            measure_conditions=component("failed", reason),
            duty_expression=component("failed", reason),
            ntm=component("failed", reason),
            calculation=component("not_checked", reason),
        )

    conditions_unresolved = (
        bool(missing_applicability_inputs)
        or lookup_outcome is TaricDutyLookupOutcome.CONDITIONAL_MEASURE
        or any(item.status == "needs_review" for item in condition_evidence)
    )
    no_measure = lookup_outcome is TaricDutyLookupOutcome.NO_MEASURE
    approval_reason = (
        "Duty expression and calculation are not checked until the selected "
        "classification candidate is approved."
    )
    condition_reason = failure_reason or (
        "One or more TARIC measure conditions require reviewer evidence."
        if conditions_unresolved
        else ""
    )
    expression_checked = (
        context.classification_approved
        and not conditions_unresolved
        and lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    )
    ntm_conditional = bool(measure_risks)
    return TaricReviewComponentStatuses(
        primary_measure_discovery=component("checked"),
        measure_conditions=component(
            "conditional" if conditions_unresolved else "needs_review" if no_measure else "checked",
            condition_reason,
        ),
        duty_expression=component(
            "checked" if expression_checked else "not_checked",
            "" if expression_checked else approval_reason if not context.classification_approved else condition_reason,
        ),
        ntm=component(
            "conditional" if ntm_conditional else "checked",
            "TARIC non-tariff measures require reviewer resolution." if ntm_conditional else "",
        ),
        calculation=component(
            "not_checked",
            approval_reason
            if not context.classification_approved
            else condition_reason or "Duty calculation has not been applied to a customs value.",
        ),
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
    duty_treatment_country_by_line: Mapping[str, str | None],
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
        contexts.append(
            DeclarationTaricLineContext(
                line_id=line.line_id,
                taric_code=taric_code,
                origin_country=line.origin_country or workbench.origin_country,
                duty_treatment_country=duty_treatment_country_by_line.get(line.line_id),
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
                source_references=[
                    reference.to_provenance() for reference in line.document_references
                ],
                description=line.description,
                composition=(
                    line.classification_evidence.composition
                    if line.classification_evidence is not None
                    else None
                ),
                physical_form=(
                    line.classification_evidence.physical_form
                    if line.classification_evidence is not None
                    else None
                ),
                intended_uses=(
                    [
                        indicator.value
                        for indicator in line.classification_evidence.intended_use_indicators
                        if indicator.value
                    ]
                    if line.classification_evidence is not None
                    else []
                ),
                technical_analysis_rows=(
                    list(line.classification_evidence.technical_analysis_rows)
                    if line.classification_evidence is not None
                    else []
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
        log_safe_event(
            logger,
            logging.WARNING,
            "taric_enrichment.provider_lookup_failed",
            content=(
                f"{context.line_id}|{context.taric_code}|"
                f"{_provider_name(duty_service)}"
            ),
        )
        return _emit_taric_enrichment_telemetry(_failed_taric_enrichment(context))


def _missing_taric_discovery_preconditions(
    context: DeclarationTaricLineContext,
    regulatory_context: TaricRegulatoryContext,
) -> list[TaricPrecondition]:
    """Return missing prerequisites for dated measure discovery."""

    missing: list[TaricPrecondition] = []
    if len(context.taric_code) != 10 or not context.taric_code.isdigit():
        missing.append(TaricPrecondition.TARIC_CODE)
    missing.extend(
        TaricPrecondition(input_name)
        for input_name in regulatory_context.missing_discovery_inputs()
    )
    return missing


def _missing_taric_applicability_preconditions(
    regulatory_context: TaricRegulatoryContext,
) -> list[TaricPrecondition]:
    """Return missing inputs that prevent final measure applicability."""

    return [
        TaricPrecondition(input_name)
        for input_name in regulatory_context.missing_applicability_inputs()
    ]


def _condition_evidence_for_result(
    context: DeclarationTaricLineContext,
    result: DutyResult,
) -> list[TaricConditionEvidence]:
    """Map product/COA facts to discovered measure conditions conservatively."""

    evaluation = result.measure_evaluation
    if evaluation is None:
        return list(context.condition_evidence)
    explicit_by_key = {
        evidence.condition_key: evidence for evidence in context.condition_evidence
    }
    derived: list[TaricConditionEvidence] = []
    seen: set[str] = set()
    for measure in evaluation.measures:
        conditions = measure.conditions
        if not conditions and measure.kind.value == "suspension":
            conditions = ("suspension_eligibility",)
        for condition in conditions:
            if condition in seen:
                continue
            seen.add(condition)
            if condition in explicit_by_key:
                derived.append(explicit_by_key[condition].model_copy(deep=True))
                continue
            derived.append(
                _match_taric_condition_to_documents(
                    context,
                    measure=measure,
                    condition=condition,
                )
            )
    derived.extend(
        evidence.model_copy(deep=True)
        for condition, evidence in explicit_by_key.items()
        if condition not in seen
    )
    return derived


def _match_taric_condition_to_documents(
    context: DeclarationTaricLineContext,
    *,
    measure: TaricDutyMeasure,
    condition: str,
) -> TaricConditionEvidence:
    """Return deterministic support/mismatch evidence without legal finalization."""

    legal_text = " ".join(
        value
        for value in (
            condition,
            measure.description or "",
            *measure.footnotes,
        )
        if value
    )
    normalized_legal = _normalized_condition_text(legal_text)
    product_text = _normalized_condition_text(
        " ".join(
            value
            for value in (
                context.description,
                context.composition or "",
                *(row.product_description for row in context.technical_analysis_rows),
            )
            if value
        )
    )
    matched_attributes: list[str] = []
    missing_attributes: list[str] = []
    source_references = list(context.source_references)

    legal_product_tokens = {
        token
        for token in normalized_legal.split()
        if len(token) >= 4
        and token
        not in {
            "condition",
            "confirmed",
            "qualifying",
            "autonomous",
            "tariff",
            "suspension",
            "products",
            "containing",
            "weight",
            "minimum",
        }
    }
    product_overlap = legal_product_tokens & set(product_text.split())
    if len(product_overlap) >= 2 or (
        "phosphoric" in product_overlap and "acid" in product_text.split()
    ):
        matched_attributes.append("product_identity")
    elif legal_product_tokens:
        missing_attributes.append("product identity")

    legal_cas = set(re.findall(r"\b\d{2,7}-\d{2}-\d\b", legal_text))
    if legal_cas:
        product_cas = set(re.findall(r"\b\d{2,7}-\d{2}-\d\b", product_text))
        if legal_cas & product_cas:
            matched_attributes.append("cas_number")
        else:
            missing_attributes.append("CAS number")

    threshold = _minimum_concentration_threshold(legal_text)
    concentration = _document_concentration(context)
    if threshold is not None:
        if concentration is None:
            missing_attributes.append(f"concentration >= {threshold}%")
        elif concentration < threshold:
            return TaricConditionEvidence(
                condition_key=condition,
                status="not_satisfied",
                reason=(
                    f"Documented concentration {concentration}% is below the legal threshold "
                    f"of {threshold}%."
                ),
                matched_attributes=[*matched_attributes, "concentration"],
                source_references=_condition_source_references(context),
            )
        else:
            matched_attributes.append("concentration")
            source_references = _condition_source_references(context)

    if re.search(r"\b(form|granules?|powder|liquid|solid|flakes?)\b", normalized_legal):
        physical_form = _normalized_condition_text(context.physical_form or "")
        if physical_form and any(token in normalized_legal for token in physical_form.split()):
            matched_attributes.append("form")
        else:
            missing_attributes.append("physical form")

    if re.search(r"\b(for use|intended use|manufacture of|used in)\b", normalized_legal):
        uses = _normalized_condition_text(" ".join(context.intended_uses))
        if uses and any(token in normalized_legal for token in uses.split() if len(token) >= 4):
            matched_attributes.append("use")
        else:
            missing_attributes.append("intended use")

    if missing_attributes:
        reason = "Condition evidence is incomplete: " + ", ".join(missing_attributes) + "."
    elif matched_attributes:
        reason = (
            "Deterministic document evidence supports the condition ("
            + ", ".join(matched_attributes)
            + "), but a reviewer must confirm legal applicability."
        )
    else:
        reason = "No deterministic document evidence was sufficient to resolve this condition."
    return TaricConditionEvidence(
        condition_key=condition,
        status="needs_review",
        reason=reason,
        matched_attributes=matched_attributes,
        source_references=source_references,
    )


def _minimum_concentration_threshold(text: str) -> Decimal | None:
    """Return an explicit minimum percentage from legal condition text."""

    patterns = (
        r"(?:not\s+less\s+than|at\s+least|minimum|min\.?|>=|≥)\s*(\d+(?:[.,]\d+)?)\s*%",
        r"(\d+(?:[.,]\d+)?)\s*%\s*(?:or\s+more|and\s+above)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is not None:
            try:
                return Decimal(match.group(1).replace(",", "."))
            except InvalidOperation:
                return None
    return None


def _document_concentration(context: DeclarationTaricLineContext) -> Decimal | None:
    """Return a product-linked assay/purity percentage from technical evidence."""

    preferred_rows = [
        row
        for row in context.technical_analysis_rows
        if re.search(
            r"\b(acid\s+content|purity|assay|concentration|phosphoric)\b",
            row.analyte,
            re.IGNORECASE,
        )
    ]
    for row in [*preferred_rows, *context.technical_analysis_rows]:
        if "%" not in (row.unit or "") and "%" not in row.result:
            continue
        match = re.search(r"[-+]?\d+(?:[.,]\d+)?", row.result)
        if match is None:
            continue
        try:
            return Decimal(match.group(0).replace(",", "."))
        except InvalidOperation:
            continue
    composition_match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*%",
        context.composition or context.description,
    )
    if composition_match is None:
        return None
    try:
        return Decimal(composition_match.group(1).replace(",", "."))
    except InvalidOperation:
        return None


def _condition_source_references(
    context: DeclarationTaricLineContext,
) -> list[EvidenceProvenance]:
    """Return de-duplicated line and COA anchors supporting condition review."""

    references = [
        *context.source_references,
        *(
            reference
            for row in context.technical_analysis_rows
            for reference in row.source_provenance
        ),
    ]
    seen: set[tuple[object, ...]] = set()
    unique: list[EvidenceProvenance] = []
    for reference in references:
        key = (
            reference.source_document,
            reference.page_number,
            reference.table_id,
            reference.row_number,
            reference.field_path,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(reference.model_copy(deep=True))
    return unique


def _normalized_condition_text(value: str) -> str:
    """Return lower-case alphanumeric text for deterministic matching."""

    return " ".join(re.findall(r"[a-z0-9.-]+", value.casefold()))


def _duty_result_lookup_outcome(result: DutyResult) -> TaricDutyLookupOutcome:
    """Resolve typed and legacy provider results to one fail-closed outcome."""

    if result.rate is not None and result.rate >= 0:
        if result.lookup_outcome in {
            TaricDutyLookupOutcome.PRECONDITION_FAILURE,
            TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            TaricDutyLookupOutcome.CONDITIONAL_MEASURE,
        }:
            return result.lookup_outcome
        return TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
    if result.lookup_outcome is not None:
        if result.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION:
            return TaricDutyLookupOutcome.NO_MEASURE
        return result.lookup_outcome
    if result.reviewer_questions or (
        result.measure_evaluation is not None
        and result.measure_evaluation.conditional_measures
    ):
        return TaricDutyLookupOutcome.CONDITIONAL_MEASURE
    if result.fallbacks and result.measure_evaluation is None:
        return TaricDutyLookupOutcome.UPSTREAM_FAILURE
    return TaricDutyLookupOutcome.NO_MEASURE


def _lookup_outcome_reason(outcome: TaricDutyLookupOutcome) -> str:
    """Return a redacted reviewer reason for an unresolved lookup outcome."""

    reasons = {
        TaricDutyLookupOutcome.PRECONDITION_FAILURE: (
            "TARIC/NTM enrichment was not checked because the selected code was not "
            "confirmed as an exact declarable TARIC code."
        ),
        TaricDutyLookupOutcome.UPSTREAM_FAILURE: (
            "TARIC/NTM enrichment was not checked because the official lookup was "
            "unavailable; retry enrichment before relying on duty or measure status."
        ),
        TaricDutyLookupOutcome.NO_MEASURE: (
            "TARIC/NTM enrichment was not checked because no applicable duty measure "
            "or final rate was returned; verify the lookup context and code."
        ),
        TaricDutyLookupOutcome.CONDITIONAL_MEASURE: (
            "TARIC/NTM enrichment was not checked because applicable measure conditions "
            "still require reviewer evidence."
        ),
        TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION: "",
    }
    return reasons[outcome]


def _lookup_outcome_review_actions(
    context: DeclarationTaricLineContext,
    result: DutyResult,
    *,
    lookup_outcome: TaricDutyLookupOutcome,
    reason: str,
) -> list[DeclarationTaricReviewAction]:
    """Build stable reviewer actions for a non-final duty lookup."""

    category_by_outcome = {
        TaricDutyLookupOutcome.PRECONDITION_FAILURE: "taric_precondition_missing",
        TaricDutyLookupOutcome.UPSTREAM_FAILURE: "taric_enrichment_failure",
        TaricDutyLookupOutcome.NO_MEASURE: "taric_no_measure",
        TaricDutyLookupOutcome.CONDITIONAL_MEASURE: "taric_conditional_measure",
    }
    label_by_outcome = {
        TaricDutyLookupOutcome.PRECONDITION_FAILURE: "Confirm declarable TARIC code",
        TaricDutyLookupOutcome.UPSTREAM_FAILURE: "Retry TARIC/NTM enrichment",
        TaricDutyLookupOutcome.NO_MEASURE: "Resolve missing TARIC duty measure",
        TaricDutyLookupOutcome.CONDITIONAL_MEASURE: "Resolve TARIC measure conditions",
    }
    if lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION:
        return []
    questions = (
        result.reviewer_questions
        if lookup_outcome is TaricDutyLookupOutcome.CONDITIONAL_MEASURE
        and result.reviewer_questions
        else [reason]
    )
    return [
        DeclarationTaricReviewAction(
            action_id=(
                f"taric_enrichment:{lookup_outcome.value}:{index}:{context.line_id}"
            ),
            label=label_by_outcome[lookup_outcome],
            category=category_by_outcome[lookup_outcome],
            field_key=(
                "taric_code"
                if lookup_outcome
                in {
                    TaricDutyLookupOutcome.PRECONDITION_FAILURE,
                    TaricDutyLookupOutcome.NO_MEASURE,
                }
                else "manual_signoff"
            ),
            blocking=context.classification_approved,
            reason=question,
            source_references=list(context.source_references),
        )
        for index, question in enumerate(questions, start=1)
    ]


def _emit_taric_enrichment_telemetry(
    enrichment: DeclarationTaricEnrichment,
) -> DeclarationTaricEnrichment:
    """Emit one PII-safe step event and return the enrichment unchanged."""

    record_metric_tag("taric.lookup.outcome", enrichment.lookup_outcome.value)
    if enrichment.lookup_outcome is TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION:
        telemetry_status = TelemetryStatus.SUCCESS
    elif enrichment.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE:
        telemetry_status = TelemetryStatus.FAILURE
    else:
        telemetry_status = TelemetryStatus.HUMAN_REVIEW
    emit_declaration_step_event(
        DeclarationWorkflowStep.TARIC_ENRICHMENT,
        telemetry_status,
        metadata=enrichment.telemetry_metadata(),
    )
    return enrichment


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
                source_references=list(context.source_references),
            )
        ],
        blocking_action_count=1 if blocking else 0,
        regulatory_summary=reason,
        discovery_status="lookup_failed",
        applicability_status="not_checked",
        status="lookup_failed",
        failure_reason=reason,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
        lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE,
    )


def _regulatory_context_not_checked(
    context: DeclarationTaricLineContext,
    missing_inputs: Sequence[TaricPrecondition],
) -> DeclarationTaricEnrichment:
    regulatory_context = context.regulatory_context or TaricRegulatoryContext()
    missing_labels = ", ".join(
        input_name.value.replace("_", " ") for input_name in missing_inputs
    )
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
        review_actions=_precondition_review_actions(
            context,
            missing_inputs,
            blocking=blocking,
        ),
        blocking_action_count=len(missing_inputs) if blocking else 0,
        regulatory_summary=reason,
        discovery_status="not_checked",
        applicability_status="not_checked",
        status="not_checked",
        failure_reason=reason,
        alternative_candidate_codes=list(context.alternative_candidate_codes),
        lookup_outcome=TaricDutyLookupOutcome.PRECONDITION_FAILURE,
    )


def _precondition_review_actions(
    context: DeclarationTaricLineContext,
    missing_inputs: Sequence[TaricPrecondition],
    *,
    blocking: bool,
) -> list[DeclarationTaricReviewAction]:
    """Build one stable, sourced reviewer action per missing prerequisite."""

    field_keys = {
        TaricPrecondition.TARIC_CODE: "taric_code",
        TaricPrecondition.EFFECTIVE_DATE: "regulatory_context.effective_date",
        TaricPrecondition.ORIGIN_COUNTRY: "regulatory_context.origin_country",
        TaricPrecondition.DESTINATION_COUNTRY: "regulatory_context.destination_country",
        TaricPrecondition.CUSTOMS_PROCEDURE: "regulatory_context.customs_procedure",
        TaricPrecondition.PREFERENCE: "regulatory_context.preference",
    }
    labels = {
        TaricPrecondition.TARIC_CODE: "Confirm declarable TARIC code",
        TaricPrecondition.EFFECTIVE_DATE: "Confirm declaration effective date",
        TaricPrecondition.ORIGIN_COUNTRY: "Confirm goods origin country",
        TaricPrecondition.DESTINATION_COUNTRY: "Confirm import destination",
        TaricPrecondition.CUSTOMS_PROCEDURE: "Confirm customs procedure",
        TaricPrecondition.PREFERENCE: "Confirm preference claim",
    }
    return [
        DeclarationTaricReviewAction(
            action_id=(
                f"taric_enrichment:missing:{input_name.value}:{context.line_id}"
            ),
            label=labels[input_name],
            category="taric_precondition_missing",
            field_key=field_keys[input_name],
            blocking=blocking,
            reason=(
                f"Complete {input_name.value.replace('_', ' ')} before "
                + (
                    "the official TARIC measure lookup can run."
                    if input_name
                    in {
                        TaricPrecondition.TARIC_CODE,
                        TaricPrecondition.EFFECTIVE_DATE,
                        TaricPrecondition.ORIGIN_COUNTRY,
                        TaricPrecondition.DESTINATION_COUNTRY,
                    }
                    else "an effective duty measure can be finalized."
                )
            ),
            source_references=list(context.source_references),
        )
        for input_name in missing_inputs
    ]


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
        return decision_code
    selected_candidates = [
        candidate
        for candidate in workbench.candidates
        if candidate.selected
    ]
    if selected_candidates:
        return _digits(selected_candidates[0].taric_code) or None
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
