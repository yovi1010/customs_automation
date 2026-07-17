"""Fail-closed contracts for protected document-AI evaluation and promotion.

The module contains no provider SDK calls. Callers must explicitly authorize a
live run and inject a provider runner, which keeps the default test suite offline.
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    ExtractionRunTrace,
    ExtractionStage,
)
from customs_assistant.core.extraction_profiles import ExtractionPromotionEvidence
from customs_assistant.testing.packet_corpus import (
    CorpusManifest,
    CorpusPrediction,
    CorpusReport,
    QualityMetric,
    evaluate_corpus,
    wilson_interval,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

Readiness = Literal["ready", "needs_review", "blocked", "not_checked"]
MetricStatus = Literal["ready", "not_checked"]
EvaluationKind = Literal["golden", "live"]
EvaluationPopulation = Literal[
    "synthetic_golden",
    "approved_anonymized_golden",
    "approved_redacted_live",
    "authorized_private_pilot",
]
PredictionSource = Literal["runtime_workflow", "saved_runtime_output", "evaluator_contract"]
OpaqueFailureId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
TIER_1_DOCUMENT_FAMILIES = (
    "commercial_invoice",
    "packing_list",
    "bill_of_lading_transport_document",
    "certificate_of_origin",
    "insurance_evidence",
    "freight_service_terminal_invoice",
    "payment_order",
    "health_quality_analysis_certificate",
    "notice_of_arrival",
    "dispatch_instruction",
)
REQUIRED_PROMOTION_APPROVAL_ROLES = (
    "product_owner",
    "customs_compliance_reviewer",
    "engineering_owner",
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LiveEvalConfiguration(_StrictModel):
    """Explicit switch and run authorization for live evaluation."""

    enabled: bool = False
    authorization_token: SecretStr | None = None


class LiveEvalMetadata(_StrictModel):
    """Versions required to reproduce a provider evaluation."""

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    parser_version: str = Field(min_length=1)
    config_version: str = Field(min_length=1)
    code_version: str = Field(min_length=1)
    corpus_version: str = Field(min_length=1)


class LiveEvalExecution(_StrictModel):
    """Safety state returned before or after an explicitly authorized run."""

    status: Literal["completed", "not_checked", "provider_failed"]
    readiness: Readiness
    metadata: LiveEvalMetadata | None = None
    observation_count: int = Field(default=0, ge=0)


def execute_live_evaluation(
    configuration: LiveEvalConfiguration,
    *,
    metadata: LiveEvalMetadata | None,
    provider_runner: Callable[[], list[object]],
) -> LiveEvalExecution:
    """Run an injected provider only after both explicit safety gates pass."""

    if not configuration.enabled:
        return LiveEvalExecution(status="not_checked", readiness="not_checked")
    if not configuration.authorization_token:
        raise ValueError("explicit live evaluation authorization is required")
    if metadata is None:
        raise ValueError("metadata is required for an enabled live evaluation")
    try:
        observations = provider_runner()
    except Exception:  # provider boundaries fail closed without persisting payloads
        return LiveEvalExecution(
            status="provider_failed",
            readiness="needs_review",
            metadata=metadata,
        )
    return LiveEvalExecution(
        status="completed",
        readiness="needs_review",
        metadata=metadata,
        observation_count=len(observations),
    )


class MetricResult(_StrictModel):
    """Measured value with its exact sample size and uncertainty."""

    status: MetricStatus = "ready"
    value: float | None = Field(default=None, ge=0.0, le=1.0)
    sample_count: int = Field(ge=0)
    numerator: int | None = Field(default=None, ge=0)
    denominator: int | None = Field(default=None, ge=0)
    confidence_interval_95: tuple[float, float] | None = None

    @model_validator(mode="after")
    def validate_metric_evidence(self) -> MetricResult:
        """Reject inconsistent checked and not-checked metric payloads."""

        if self.status == "not_checked":
            if (
                any(
                    value is not None
                    for value in (self.value, self.numerator, self.denominator, self.confidence_interval_95)
                )
                or self.sample_count != 0
            ):
                raise ValueError("not_checked metric cannot contain measured evidence")
            return self
        if self.value is None or self.confidence_interval_95 is None or self.sample_count <= 0:
            raise ValueError("ready metric requires value, samples, and a 95% confidence interval")
        low, high = self.confidence_interval_95
        tolerance = 1e-12
        if not (-tolerance <= low <= self.value + tolerance and self.value - tolerance <= high <= 1.0 + tolerance):
            raise ValueError("95% confidence interval must contain the metric value")
        if (self.numerator is None) != (self.denominator is None):
            raise ValueError("metric numerator and denominator must be provided together")
        if self.denominator is not None:
            if self.denominator != self.sample_count:
                raise ValueError("metric denominator must equal sample_count")
            if self.numerator is None or self.numerator > self.denominator:
                raise ValueError("metric numerator cannot exceed denominator")
            if abs(self.value - (self.numerator / self.denominator)) > 1e-12:
                raise ValueError("metric value must equal numerator divided by denominator")
        return self

    @classmethod
    def from_counts(cls, successes: int, total: int) -> MetricResult:
        """Build a checked metric with a two-sided Wilson 95% interval."""

        if total <= 0:
            return cls.not_checked()
        if successes < 0 or successes > total:
            raise ValueError("successes must be between zero and total")
        low, high = wilson_interval(successes, total)
        return cls(
            status="ready",
            value=successes / total,
            sample_count=total,
            numerator=successes,
            denominator=total,
            confidence_interval_95=(max(0.0, low), min(1.0, high)),
        )

    @classmethod
    def not_checked(cls) -> MetricResult:
        """Build an explicit zero-denominator metric state."""

        return cls(status="not_checked", value=None, sample_count=0)


class EvaluationEvidence(_StrictModel):
    """Coverage and provenance required before a report can support release."""

    evaluation_kind: EvaluationKind
    population: EvaluationPopulation
    prediction_source: PredictionSource
    evaluated_packet_count: int = Field(ge=0)
    required_packet_count: int = Field(ge=0)
    evaluated_required_packet_count: int = Field(ge=0)
    missing_required_packet_ids: list[OpaqueFailureId] = Field(default_factory=list)
    failed_required_packet_ids: list[OpaqueFailureId] = Field(default_factory=list)
    critical_silent_error_count: int = Field(default=0, ge=0)
    unknown_critical_failure_count: int = Field(default=0, ge=0)
    declaration_delta_count: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_coverage_counts(self) -> EvaluationEvidence:
        """Reject impossible coverage counts and duplicate opaque packet IDs."""

        if self.evaluated_required_packet_count > self.required_packet_count:
            raise ValueError("evaluated required packets cannot exceed required packets")
        if self.evaluated_required_packet_count > self.evaluated_packet_count:
            raise ValueError("evaluated required packets cannot exceed evaluated packets")
        if len(self.missing_required_packet_ids) != len(set(self.missing_required_packet_ids)):
            raise ValueError("missing required packet IDs must be unique")
        if len(self.failed_required_packet_ids) != len(set(self.failed_required_packet_ids)):
            raise ValueError("failed required packet IDs must be unique")
        return self


class EvaluationCohort(_StrictModel):
    """Metrics for a document-family and template cohort."""

    document_family: str = Field(min_length=1)
    template_cohort: str = Field(min_length=1)
    sample_count: int = Field(ge=0)
    metrics: dict[str, MetricResult]


class ProtectedPopulationEvidence(_StrictModel):
    """Protected-corpus denominators that cannot be borrowed across families."""

    document_family_counts: dict[str, int] = Field(default_factory=dict)
    held_out_document_family_counts: dict[str, int] = Field(default_factory=dict)
    commercial_invoice_count: int = Field(ge=0)
    invoice_row_count: int = Field(ge=0)
    auto_accept_decision_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_family_populations(self) -> ProtectedPopulationEvidence:
        """Require explicit, safe active-family counts for both corpus splits."""

        if not self.document_family_counts:
            raise ValueError("at least one active document family is required")
        if any(not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", family) for family in self.document_family_counts):
            raise ValueError("document family names must be safe technical labels")
        unexpected = set(self.held_out_document_family_counts) - set(self.document_family_counts)
        if unexpected:
            raise ValueError("held-out counts must belong to active document families")
        if any(count < 0 for count in self.document_family_counts.values()):
            raise ValueError("document family counts cannot be negative")
        if any(count < 0 for count in self.held_out_document_family_counts.values()):
            raise ValueError("held-out document family counts cannot be negative")
        return self


class PromotionApproval(_StrictModel):
    """One attributable role approval for a redacted promotion report."""

    role: Literal[
        "product_owner",
        "customs_compliance_reviewer",
        "engineering_owner",
    ]
    actor_id: str = Field(min_length=1, max_length=128)
    report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class EvaluationReport(_StrictModel):
    """Reproducible, redacted candidate or baseline evaluation report."""

    schema_version: Literal["document_ai_eval.v2"] = "document_ai_eval.v2"
    metadata: LiveEvalMetadata
    rollback_metadata: LiveEvalMetadata
    evidence: EvaluationEvidence
    sample_count: int = Field(ge=0)
    metrics: dict[str, MetricResult]
    cohorts: list[EvaluationCohort]
    redacted_failure_ids: list[OpaqueFailureId] = Field(
        default_factory=list,
        description="Opaque IDs only; raw payloads and customer identifiers are forbidden.",
    )
    total_cost_usd: Decimal | None = Field(default=None, ge=0)
    latency_p95_ms: int | None = Field(default=None, ge=0)
    product_owner_cost_exception: bool = False
    evaluator_versions: tuple[str, ...] = ()
    population_evidence: ProtectedPopulationEvidence | None = None
    promotion_approvals: list[PromotionApproval] = Field(default_factory=list)

    def approval_payload_sha256(self) -> str:
        """Hash the canonical redacted report payload excluding its approvals."""

        payload = self.model_dump(mode="json", exclude={"promotion_approvals"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @model_validator(mode="after")
    def validate_promotion_approvals(self) -> EvaluationReport:
        """Reject duplicate roles or actors before evaluating promotion."""

        roles = [approval.role for approval in self.promotion_approvals]
        actors = [approval.actor_id for approval in self.promotion_approvals]
        report_hashes = [approval.report_sha256 for approval in self.promotion_approvals]
        if len(roles) != len(set(roles)):
            raise ValueError("promotion approval roles must be unique")
        if len(actors) != len(set(actors)):
            raise ValueError("promotion approvers must be distinct people")
        if report_hashes and len(set(report_hashes)) != 1:
            raise ValueError("promotion approvals must reference one report hash")
        if report_hashes and report_hashes[0] != self.approval_payload_sha256():
            raise ValueError("promotion approvals must match the redacted report hash")
        return self


class PromotionPolicy(_StrictModel):
    """Hard promotion floors; safety and cohort regressions are never averaged."""

    minimum_sample_count: int = Field(default=50, ge=1)
    minimum_metrics: dict[str, float] = Field(
        default_factory=lambda: {
            "line_item_recall": 0.95,
            "line_item_precision": 0.98,
            "exact_money_currency_match": 0.99,
            "auto_accept_precision": 0.998,
            "classifier_calibration": 0.90,
            "provider_success_rate": 0.98,
        }
    )
    maximum_metrics: dict[str, float] = Field(default_factory=lambda: {"silent_loss_rate": 0.0})
    enforce_lower_confidence_bounds: bool = True
    maximum_cost_increase_ratio: float = Field(default=0.25, ge=0)
    maximum_latency_increase_ratio: float = Field(default=0.20, ge=0)
    maximum_latency_p95_ms: int = Field(default=15_000, ge=1)
    minimum_documents_per_family: int = Field(default=50, ge=1)
    minimum_commercial_invoices: int = Field(default=200, ge=1)
    minimum_invoice_rows: int = Field(default=500, ge=1)
    minimum_auto_accept_decisions: int = Field(default=500, ge=1)
    require_three_role_approval: bool = True


def minimum_perfect_sample_count(threshold: float) -> int:
    """Return the smallest all-success denominator whose Wilson lower bound passes."""

    if not 0.0 < threshold < 1.0:
        raise ValueError("threshold must be strictly between zero and one")
    sample_count = 1
    while wilson_interval(sample_count, sample_count)[0] < threshold:
        sample_count += 1
    return sample_count


class PromotionDecision(_StrictModel):
    """Auditable promotion outcome with stable blocker strings."""

    status: Literal["approved", "rejected", "insufficient_evidence"]
    blockers: list[str]
    rollback_metadata: LiveEvalMetadata
    evaluation_report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def evaluate_report_thresholds(
    report: EvaluationReport,
    policy: PromotionPolicy,
) -> PromotionDecision:
    """Apply absolute statistical, coverage, provenance, and silent-loss gates."""

    evidence_blockers: list[str] = []
    quality_blockers: list[str] = []
    evidence = report.evidence
    if report.sample_count < policy.minimum_sample_count:
        evidence_blockers.append("minimum_sample_count")
    if evidence.required_packet_count <= 0:
        evidence_blockers.append("required_packet_population")
    if evidence.missing_required_packet_ids:
        evidence_blockers.append("missing_required_packets")
    if evidence.evaluated_required_packet_count < evidence.required_packet_count:
        evidence_blockers.append("required_packet_coverage")
    if evidence.failed_required_packet_ids:
        quality_blockers.append("failed_required_packets")
    if evidence.critical_silent_error_count:
        quality_blockers.append("critical_silent_errors")
    if evidence.unknown_critical_failure_count:
        quality_blockers.append("unknown_critical_failures")
    if evidence.declaration_delta_count:
        quality_blockers.append("declaration_deltas")
    if evidence.prediction_source == "evaluator_contract":
        evidence_blockers.append("runtime_predictions_not_evaluated")
    if evidence.evaluation_kind == "live" and evidence.population != "approved_redacted_live":
        evidence_blockers.append("population_not_approved")
    if evidence.evaluation_kind == "live" and report.total_cost_usd is None:
        evidence_blockers.append("cost_evidence")
    if evidence.evaluation_kind == "live" and report.latency_p95_ms is None:
        evidence_blockers.append("latency_evidence")
    if evidence.evaluation_kind == "golden" and evidence.population not in {
        "synthetic_golden",
        "approved_anonymized_golden",
    }:
        evidence_blockers.append("population_not_approved")

    population = report.population_evidence
    if population is None:
        evidence_blockers.append("population_denominators")
    else:
        for family, count in sorted(population.document_family_counts.items()):
            if count < policy.minimum_documents_per_family:
                evidence_blockers.append(f"family_minimum:{family}")
            if population.held_out_document_family_counts.get(family, 0) < policy.minimum_documents_per_family:
                evidence_blockers.append(f"held_out_family_minimum:{family}")
        if population.commercial_invoice_count < policy.minimum_commercial_invoices:
            evidence_blockers.append("minimum_commercial_invoices")
        if population.invoice_row_count < policy.minimum_invoice_rows:
            evidence_blockers.append("minimum_invoice_rows")
        if population.auto_accept_decision_count < policy.minimum_auto_accept_decisions:
            evidence_blockers.append("minimum_auto_accept_decisions")
        cohort_families = {cohort.document_family for cohort in report.cohorts}
        for family in sorted(population.document_family_counts):
            if family not in cohort_families:
                evidence_blockers.append(f"family_metrics:{family}")

    if evidence.evaluation_kind == "live" and policy.require_three_role_approval:
        approved_roles = {approval.role for approval in report.promotion_approvals}
        for role in REQUIRED_PROMOTION_APPROVAL_ROLES:
            if role not in approved_roles:
                evidence_blockers.append(f"missing_approval:{role}")

    for name, floor in sorted(policy.minimum_metrics.items()):
        metric = report.metrics.get(name)
        if (
            metric is None
            or metric.status == "not_checked"
            or metric.value is None
            or metric.confidence_interval_95 is None
        ):
            evidence_blockers.append(f"metric_evidence:{name}")
            continue
        if metric.sample_count < policy.minimum_sample_count:
            evidence_blockers.append(f"metric_evidence:{name}")
        if metric.value < floor:
            quality_blockers.append(name)
            continue
        if policy.enforce_lower_confidence_bounds and metric.confidence_interval_95[0] < floor:
            evidence_blockers.append(f"confidence_lower_bound:{name}")

    for name, ceiling in sorted(policy.maximum_metrics.items()):
        metric = report.metrics.get(name)
        if metric is None or metric.status == "not_checked" or metric.value is None:
            evidence_blockers.append(f"metric_evidence:{name}")
            continue
        if metric.value > ceiling:
            quality_blockers.append(name)

    blockers = sorted(set([*evidence_blockers, *quality_blockers]))
    status: Literal["approved", "rejected", "insufficient_evidence"]
    if quality_blockers:
        status = "rejected"
    elif evidence_blockers:
        status = "insufficient_evidence"
    else:
        status = "approved"
    return PromotionDecision(
        status=status,
        blockers=blockers,
        rollback_metadata=report.rollback_metadata,
        evaluation_report_sha256=report.approval_payload_sha256(),
    )


def evaluate_promotion(
    candidate: EvaluationReport,
    baseline: EvaluationReport,
    policy: PromotionPolicy,
) -> PromotionDecision:
    """Apply hard global, safety, cohort, cost, and latency gates."""

    threshold_decision = evaluate_report_thresholds(candidate, policy)
    blockers: list[str] = list(threshold_decision.blockers)
    has_rejection = threshold_decision.status == "rejected"
    for name in sorted(policy.minimum_metrics):
        candidate_metric = candidate.metrics.get(name)
        baseline_metric = baseline.metrics.get(name)
        if candidate_metric is None or candidate_metric.value is None:
            continue
        if (
            baseline_metric is not None
            and baseline_metric.value is not None
            and candidate_metric.value < baseline_metric.value
        ):
            blockers.append(f"regression:{name}")
            has_rejection = True
    baseline_cohorts = {(cohort.document_family, cohort.template_cohort): cohort for cohort in baseline.cohorts}
    candidate_cohorts = {(cohort.document_family, cohort.template_cohort): cohort for cohort in candidate.cohorts}
    for key in sorted(set(baseline_cohorts) - set(candidate_cohorts)):
        blockers.append(f"missing_candidate_cohort:{'/'.join(key)}")
    for cohort in sorted(candidate.cohorts, key=lambda item: (item.document_family, item.template_cohort)):
        key = (cohort.document_family, cohort.template_cohort)
        reference = baseline_cohorts.get(key)
        if reference is None:
            blockers.append(f"missing_baseline_cohort:{'/'.join(key)}")
            continue
        for name, metric in sorted(cohort.metrics.items()):
            baseline_metric = reference.metrics.get(name)
            if (
                baseline_metric is not None
                and baseline_metric.value is not None
                and metric.value is not None
                and metric.value < baseline_metric.value
            ):
                blockers.append(f"cohort_regression:{'/'.join(key)}:{name}")
                has_rejection = True
    if baseline.total_cost_usd is not None and candidate.total_cost_usd is not None and baseline.total_cost_usd > 0:
        allowed_cost = baseline.total_cost_usd * Decimal(str(1 + policy.maximum_cost_increase_ratio))
        if candidate.total_cost_usd > allowed_cost:
            product_owner_approved = candidate.product_owner_cost_exception and any(
                approval.role == "product_owner"
                for approval in candidate.promotion_approvals
            )
            if not product_owner_approved:
                blockers.append("cost_regression")
                has_rejection = True
    if baseline.latency_p95_ms is not None and candidate.latency_p95_ms is not None and baseline.latency_p95_ms > 0:
        allowed_latency = max(
            policy.maximum_latency_p95_ms,
            baseline.latency_p95_ms * (1 + policy.maximum_latency_increase_ratio),
        )
        if candidate.latency_p95_ms > allowed_latency:
            blockers.append("latency_regression")
            has_rejection = True
    unique_blockers = sorted(set(blockers))
    return PromotionDecision(
        status=(
            "rejected"
            if has_rejection
            else "insufficient_evidence"
            if threshold_decision.status == "insufficient_evidence" or unique_blockers
            else "approved"
        ),
        blockers=unique_blockers,
        rollback_metadata=baseline.metadata,
        evaluation_report_sha256=candidate.approval_payload_sha256(),
    )


def build_extraction_promotion_evidence(
    *,
    report: EvaluationReport,
    decision: PromotionDecision,
    new_failure_clusters_reviewed: bool,
    rollback_profile_version: str,
    rollback_profile_readable_until: datetime,
    product_owner_cost_exception: bool = False,
) -> ExtractionPromotionEvidence:
    """Bind protected evaluation output to profile activation evidence."""

    report_sha256 = report.approval_payload_sha256()
    if decision.evaluation_report_sha256 != report_sha256:
        raise ValueError("promotion decision must match the exact evaluation report")
    cohort_families = {cohort.document_family for cohort in report.cohorts}
    expected_families = (
        set(report.population_evidence.document_family_counts)
        if report.population_evidence is not None
        else set()
    )
    family_blockers = (
        not expected_families
        or not expected_families.issubset(cohort_families)
        or any(
            blocker.startswith(("family_", "held_out_family_", "cohort_regression:"))
            for blocker in decision.blockers
        )
    )
    return ExtractionPromotionEvidence(
        evaluation_status=decision.status,
        evaluation_report_sha256=report_sha256,
        sample_count=report.sample_count,
        global_gates_passed=decision.status == "approved",
        supported_family_gates_passed=not family_blockers,
        new_failure_clusters_reviewed=new_failure_clusters_reviewed,
        unknown_critical_failure_count=report.evidence.unknown_critical_failure_count,
        rollback_profile_version=rollback_profile_version,
        rollback_profile_readable_until=rollback_profile_readable_until,
        product_owner_cost_exception=product_owner_cost_exception,
    )


class EvaluationSuiteDecision(_StrictModel):
    """Combined close-out decision for one golden and one live report."""

    status: Literal["approved", "rejected", "insufficient_evidence"]
    blockers: list[str]
    golden_status: Literal["approved", "rejected", "insufficient_evidence"]
    live_status: Literal["approved", "rejected", "insufficient_evidence"]


def evaluate_evaluation_suite(
    golden: EvaluationReport,
    live: EvaluationReport,
    policy: PromotionPolicy,
) -> EvaluationSuiteDecision:
    """Require independently passing golden and approved live evidence."""

    blockers: list[str] = []
    structural_rejection = False
    if golden.evidence.evaluation_kind != "golden":
        blockers.append("golden:wrong_evaluation_kind")
        structural_rejection = True
    if live.evidence.evaluation_kind != "live":
        blockers.append("live:wrong_evaluation_kind")
        structural_rejection = True
    candidate_fields = (
        "provider",
        "model",
        "prompt_version",
        "parser_version",
        "config_version",
        "code_version",
    )
    if any(getattr(golden.metadata, field) != getattr(live.metadata, field) for field in candidate_fields):
        blockers.append("candidate_metadata_mismatch")
        structural_rejection = True
    golden_decision = evaluate_report_thresholds(golden, policy)
    live_decision = evaluate_report_thresholds(live, policy)
    blockers.extend(f"golden:{blocker}" for blocker in golden_decision.blockers)
    blockers.extend(f"live:{blocker}" for blocker in live_decision.blockers)
    statuses = {golden_decision.status, live_decision.status}
    if structural_rejection or "rejected" in statuses:
        status: Literal["approved", "rejected", "insufficient_evidence"] = "rejected"
    elif "insufficient_evidence" in statuses:
        status = "insufficient_evidence"
    else:
        status = "approved"
    return EvaluationSuiteDecision(
        status=status,
        blockers=sorted(set(blockers)),
        golden_status=golden_decision.status,
        live_status=live_decision.status,
    )


class ExtractionStageMetric(_StrictModel):
    """Aggregated PII-safe outcome for one extraction stage."""

    stage: ExtractionStage
    status: Literal["ready", "not_checked"]
    sample_count: int = Field(ge=0)
    success: MetricResult
    needs_review_count: int = Field(ge=0)
    blocked_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    provider_failure_count: int = Field(ge=0)
    latency_total_ms: int | None = Field(default=None, ge=0)
    latency_p95_ms: int | None = Field(default=None, ge=0)
    candidate_counts: dict[str, int] = Field(default_factory=dict)


class ExtractionStageMetricsReport(_StrictModel):
    """Versioned stage report for generation through reviewer promotion."""

    schema_version: Literal["extraction_stage_metrics.v1"] = "extraction_stage_metrics.v1"
    sample_count: int = Field(ge=0)
    providers: tuple[str, ...]
    models: tuple[str, ...]
    prompt_versions: tuple[str, ...]
    parser_versions: tuple[str, ...]
    extractor_versions: tuple[str, ...]
    evaluator_versions: tuple[str, ...]
    stages: tuple[ExtractionStageMetric, ...]
    cost_estimate_usd: Decimal | None = Field(default=None, ge=0)
    redacted_failure_ids: tuple[OpaqueFailureId, ...] = ()


def build_extraction_stage_metrics(
    traces: list[ExtractionRunTrace],
    *,
    parser_versions: tuple[str, ...] = (),
    evaluator_versions: tuple[str, ...] = (),
    cost_estimate_usd: Decimal | None = None,
) -> ExtractionStageMetricsReport:
    """Aggregate immutable run events without retaining prompts or document text."""

    stage_metrics: list[ExtractionStageMetric] = []
    for stage in ExtractionStage:
        events = [event for trace in traces for event in trace.events if event.stage is stage]
        if not events:
            stage_metrics.append(
                ExtractionStageMetric(
                    stage=stage,
                    status="not_checked",
                    sample_count=0,
                    success=MetricResult.not_checked(),
                    needs_review_count=0,
                    blocked_count=0,
                    failed_count=0,
                    provider_failure_count=0,
                )
            )
            continue
        durations = sorted(event.duration_ms for event in events)
        candidate_counts: dict[str, int] = {}
        for event in events:
            for name, count in event.candidate_counts.items():
                candidate_counts[name] = candidate_counts.get(name, 0) + count
        completed = sum(event.status is ExtractionRunStatus.COMPLETE for event in events)
        stage_metrics.append(
            ExtractionStageMetric(
                stage=stage,
                status="ready",
                sample_count=len(events),
                success=MetricResult.from_counts(completed, len(events)),
                needs_review_count=sum(event.status is ExtractionRunStatus.NEEDS_REVIEW for event in events),
                blocked_count=sum(event.status is ExtractionRunStatus.BLOCKED for event in events),
                failed_count=sum(event.status is ExtractionRunStatus.FAILED for event in events),
                provider_failure_count=sum(
                    max(
                        event.candidate_counts.get("provider_failures", 0),
                        int(any("provider_failed" in code for code in event.reason_codes)),
                    )
                    for event in events
                ),
                latency_total_ms=sum(durations),
                latency_p95_ms=durations[ceil(len(durations) * 0.95) - 1],
                candidate_counts=dict(sorted(candidate_counts.items())),
            )
        )
    return ExtractionStageMetricsReport(
        sample_count=len(traces),
        providers=tuple(sorted({trace.provider for trace in traces if trace.provider})),
        models=tuple(sorted({trace.model_id for trace in traces if trace.model_id})),
        prompt_versions=tuple(sorted({trace.prompt_version for trace in traces})),
        parser_versions=tuple(sorted(set(parser_versions))),
        extractor_versions=tuple(sorted({trace.extractor_version for trace in traces})),
        evaluator_versions=tuple(sorted(set(evaluator_versions))),
        stages=tuple(stage_metrics),
        cost_estimate_usd=cost_estimate_usd,
        redacted_failure_ids=tuple(
            sorted(trace.run_id for trace in traces if trace.terminal_status is not ExtractionRunStatus.COMPLETE)
        ),
    )


def metric_result_from_quality_metric(metric: QualityMetric) -> MetricResult:
    """Convert the corpus metric contract without losing counts or uncertainty."""

    if metric.status == "not_checked":
        return MetricResult.not_checked()
    return MetricResult(
        status="ready",
        value=metric.value,
        sample_count=metric.denominator,
        numerator=metric.numerator,
        denominator=metric.denominator,
        confidence_interval_95=metric.confidence_interval_95,
    )


def build_evaluation_report_from_corpus(
    corpus_report: CorpusReport,
    *,
    metadata: LiveEvalMetadata,
    rollback_metadata: LiveEvalMetadata,
    evaluation_kind: EvaluationKind,
    population: EvaluationPopulation,
    prediction_source: PredictionSource,
    operational_metrics: dict[str, MetricResult] | None = None,
    cohorts: list[EvaluationCohort] | None = None,
    redacted_failure_ids: list[OpaqueFailureId] | None = None,
    total_cost_usd: Decimal | None = None,
    latency_p95_ms: int | None = None,
    evaluator_versions: tuple[str, ...] = (),
    population_evidence: ProtectedPopulationEvidence | None = None,
) -> EvaluationReport:
    """Build a release report from a deterministic packet-corpus result."""

    metrics = {
        name: metric_result_from_quality_metric(metric) for name, metric in sorted(corpus_report.metrics.items())
    }
    metrics.update(operational_metrics or {})
    gate = corpus_report.release_gate
    return EvaluationReport(
        metadata=metadata,
        rollback_metadata=rollback_metadata,
        evidence=EvaluationEvidence(
            evaluation_kind=evaluation_kind,
            population=population,
            prediction_source=prediction_source,
            evaluated_packet_count=corpus_report.evaluated_packet_count,
            required_packet_count=gate.required_packet_count,
            evaluated_required_packet_count=gate.evaluated_required_packet_count,
            missing_required_packet_ids=gate.missing_required_packet_ids,
            failed_required_packet_ids=gate.failed_required_packet_ids,
            critical_silent_error_count=gate.critical_silent_error_count,
            declaration_delta_count=corpus_report.counts["declaration_delta_count"],
        ),
        sample_count=corpus_report.evaluated_packet_count,
        metrics=metrics,
        cohorts=cohorts or [],
        redacted_failure_ids=redacted_failure_ids or [],
        total_cost_usd=total_cost_usd,
        latency_p95_ms=latency_p95_ms,
        evaluator_versions=evaluator_versions,
        population_evidence=population_evidence,
    )


class LiveCorpusEvaluationResult(_StrictModel):
    """Authorized live execution plus its optional redacted release report."""

    execution: LiveEvalExecution
    report: EvaluationReport | None = None
    decision: PromotionDecision | None = None


async def execute_live_corpus_evaluation(
    configuration: LiveEvalConfiguration,
    *,
    metadata: LiveEvalMetadata | None,
    rollback_metadata: LiveEvalMetadata | None,
    manifest: CorpusManifest,
    population: EvaluationPopulation,
    prediction_runner: Callable[[], Awaitable[list[CorpusPrediction]]],
    policy: PromotionPolicy | None = None,
    operational_metrics: dict[str, MetricResult] | None = None,
    cohorts: list[EvaluationCohort] | None = None,
    total_cost_usd: Decimal | None = None,
    latency_p95_ms: int | None = None,
    evaluator_versions: tuple[str, ...] = (),
    population_evidence: ProtectedPopulationEvidence | None = None,
) -> LiveCorpusEvaluationResult:
    """Run an async provider adapter only after explicit live authorization."""

    if not configuration.enabled:
        return LiveCorpusEvaluationResult(execution=LiveEvalExecution(status="not_checked", readiness="not_checked"))
    if not configuration.authorization_token:
        raise ValueError("explicit live evaluation authorization is required")
    if metadata is None or rollback_metadata is None:
        raise ValueError("metadata and rollback metadata are required for an enabled live evaluation")
    if population == "approved_redacted_live" and manifest.privacy_classification != "approved_anonymized":
        raise ValueError("approved live evaluation requires an approved-anonymized corpus manifest")
    try:
        predictions = await prediction_runner()
        corpus_report = evaluate_corpus(manifest, predictions)
        report = build_evaluation_report_from_corpus(
            corpus_report,
            metadata=metadata,
            rollback_metadata=rollback_metadata,
            evaluation_kind="live",
            population=population,
            prediction_source="runtime_workflow",
            operational_metrics=operational_metrics,
            cohorts=cohorts,
            total_cost_usd=total_cost_usd,
            latency_p95_ms=latency_p95_ms,
            evaluator_versions=evaluator_versions,
            population_evidence=population_evidence,
        )
    except Exception:
        return LiveCorpusEvaluationResult(
            execution=LiveEvalExecution(
                status="provider_failed",
                readiness="needs_review",
                metadata=metadata,
            )
        )
    threshold_decision = evaluate_report_thresholds(report, policy or PromotionPolicy())
    return LiveCorpusEvaluationResult(
        execution=LiveEvalExecution(
            status="completed",
            readiness="ready" if threshold_decision.status == "approved" else "needs_review",
            metadata=metadata,
            observation_count=len(predictions),
        ),
        report=report,
        decision=threshold_decision,
    )


def render_evaluation_report_markdown(
    report: EvaluationReport,
    policy: PromotionPolicy,
) -> str:
    """Render a deterministic reviewer report with counts, CIs, and floors."""

    decision = evaluate_report_thresholds(report, policy)
    evidence = report.evidence
    lines = [
        "# Document AI evaluation report",
        "",
        f"Evaluation: `{evidence.evaluation_kind}`  ",
        f"Population: `{evidence.population}`  ",
        f"Prediction source: `{evidence.prediction_source}`  ",
        f"Packets: {evidence.evaluated_packet_count}/{evidence.required_packet_count} required  ",
        f"Cost: {_cost_label(report.total_cost_usd)}  ",
        f"Latency p95: {_latency_label(report.latency_p95_ms)}  ",
        f"Decision: **{decision.status}**",
        "",
        "| Metric | Result | 95% CI | Required floor/ceiling | Gate |",
        "|---|---:|---:|---:|---:|",
    ]
    metric_names = sorted(set(policy.minimum_metrics) | set(policy.maximum_metrics))
    for name in metric_names:
        metric = report.metrics.get(name)
        if metric is None or metric.status == "not_checked" or metric.value is None:
            lines.append(f"| `{name}` | not checked | — | {_policy_limit(name, policy)} | blocked |")
            continue
        if metric.numerator is not None and metric.denominator is not None:
            result = f"{metric.numerator}/{metric.denominator} ({metric.value:.2%})"
        else:
            result = f"n={metric.sample_count} ({metric.value:.2%})"
        low, high = metric.confidence_interval_95 or (0.0, 0.0)
        blocked = any(blocker.endswith(name) for blocker in decision.blockers)
        lines.append(
            f"| `{name}` | {result} | {low:.2%}-{high:.2%} | "
            f"{_policy_limit(name, policy)} | {'blocked' if blocked else 'pass'} |"
        )
    if decision.blockers:
        lines.extend(["", "## Blockers", ""])
        lines.extend(f"- `{blocker}`" for blocker in decision.blockers)
    return "\n".join(lines) + "\n"


def _policy_limit(name: str, policy: PromotionPolicy) -> str:
    if name in policy.minimum_metrics:
        return f">= {policy.minimum_metrics[name]:.2%} lower bound"
    return f"<= {policy.maximum_metrics[name]:.2%} observed"


def _cost_label(value: Decimal | None) -> str:
    return "not checked" if value is None else f"USD {value}"


def _latency_label(value: int | None) -> str:
    return "not checked" if value is None else f"{value} ms"


class ShadowObservation(_StrictModel):
    """Transient shadow comparison input; raw text is never persisted."""

    failure_id: str = Field(min_length=1)
    document_family: str = Field(min_length=1)
    template_cohort: str = Field(min_length=1)
    production_decision: Readiness
    candidate_decision: Readiness
    raw_text: str = Field(exclude=True, repr=False)


class RedactedShadowObservation(_StrictModel):
    failure_id: str
    document_family: str
    template_cohort: str
    production_decision: Readiness
    candidate_decision: Readiness
    disposition: Literal["needs_review"] = "needs_review"


class ShadowReport(_StrictModel):
    """PII-safe shadow output that cannot affect production decisions."""

    schema_version: Literal["document_ai_shadow.v1"] = "document_ai_shadow.v1"
    observations: list[RedactedShadowObservation]


def build_shadow_report(observations: list[ShadowObservation]) -> ShadowReport:
    """Remove raw content and sort shadow comparisons by stable failure ID."""

    return ShadowReport(
        observations=[
            RedactedShadowObservation(
                failure_id=item.failure_id,
                document_family=item.document_family,
                template_cohort=item.template_cohort,
                production_decision=item.production_decision,
                candidate_decision=item.candidate_decision,
            )
            for item in sorted(observations, key=lambda value: value.failure_id)
        ]
    )


def render_evaluation_report_json(report: BaseModel) -> str:
    """Render deterministic JSON for review or artifact storage."""

    return json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


class DriftAlert(_StrictModel):
    """Fail-safe result for a regressing family/template cohort."""

    document_family: str
    template_cohort: str
    metric_name: str
    baseline_value: float
    observed_value: float
    disposition: Literal["needs_review"] = "needs_review"
    quarantined: bool = True


def detect_drift(candidate: EvaluationReport, baseline: EvaluationReport) -> list[DriftAlert]:
    """Quarantine cohort regressions instead of silently accepting them."""

    baseline_by_key = {(item.document_family, item.template_cohort): item for item in baseline.cohorts}
    alerts: list[DriftAlert] = []
    for cohort in candidate.cohorts:
        reference = baseline_by_key.get((cohort.document_family, cohort.template_cohort))
        if reference is None:
            continue
        for name, metric in cohort.metrics.items():
            previous = reference.metrics.get(name)
            if (
                previous is not None
                and previous.value is not None
                and metric.value is not None
                and metric.value < previous.value
            ):
                alerts.append(
                    DriftAlert(
                        document_family=cohort.document_family,
                        template_cohort=cohort.template_cohort,
                        metric_name=name,
                        baseline_value=previous.value,
                        observed_value=metric.value,
                    )
                )
    return sorted(alerts, key=lambda item: (item.document_family, item.template_cohort, item.metric_name))


class IntakeCandidate(_StrictModel):
    candidate_id: str
    path: Path
    status: Literal["quarantined", "approved"]


class CorrectionRegressionIntake:
    """Create deduplicated, metadata-only regression candidates for review."""

    def __init__(self, quarantine_directory: str | Path) -> None:
        self._directory = Path(quarantine_directory).expanduser().resolve()
        repository_root = Path(__file__).resolve().parents[3]
        if self._directory == repository_root or repository_root in self._directory.parents:
            raise ValueError("correction quarantine must remain outside the Git worktree")
        self._directory.mkdir(parents=True, exist_ok=True)

    def create_candidate(
        self,
        *,
        source_bytes: bytes,
        raw_payload: str,
        document_family: str,
        expected_labels: dict[str, str],
    ) -> IntakeCandidate:
        """Hash the source and persist no raw payload or customer content."""

        del raw_payload
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", document_family):
            raise ValueError("document_family must be a safe technical label")
        if any(not re.fullmatch(r"[a-z][a-z0-9_.\[\]-]{0,127}", key) for key in expected_labels):
            raise ValueError("expected label keys must be safe field identifiers")
        digest = hashlib.sha256(source_bytes).hexdigest()
        label_hashes = {
            key: hashlib.sha256(value.encode("utf-8")).hexdigest()
            for key, value in sorted(expected_labels.items())
        }
        candidate_digest = hashlib.sha256(
            json.dumps(
                {
                    "document_family": document_family,
                    "expected_label_hashes": label_hashes,
                    "source_hash": digest,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        candidate_id = f"candidate-{candidate_digest[:16]}"
        path = self._directory / f"{candidate_id}.json"
        payload = {
            "candidate_id": candidate_id,
            "document_family": document_family,
            "expected_field_keys": sorted(expected_labels),
            "expected_label_hashes": label_hashes,
            "source_hash": f"sha256:{digest}",
            "status": "quarantined",
            "reproduction_candidate": {
                "privacy_classification": "synthetic_or_redacted_required",
                "raw_source_copied": False,
                "raw_text_copied": False,
            },
        }
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        except FileExistsError:
            pass
        status = json.loads(path.read_text(encoding="utf-8"))["status"]
        return IntakeCandidate(candidate_id=candidate_id, path=path, status=status)

    def promote(self, candidate_id: str, *, approved_by: str | None) -> IntakeCandidate:
        """Promote only after an identified human explicitly approves."""

        if not re.fullmatch(r"candidate-[0-9a-f]{16}", candidate_id):
            raise ValueError("candidate_id is invalid")
        path = self._directory / f"{candidate_id}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        if approved_by:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}", approved_by):
                raise ValueError("approved_by must be a safe actor identifier")
            payload["status"] = "approved"
            payload["approved_by"] = approved_by
            path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return IntakeCandidate(candidate_id=candidate_id, path=path, status=payload["status"])
