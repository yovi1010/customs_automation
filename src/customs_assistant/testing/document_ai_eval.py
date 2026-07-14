"""Fail-closed contracts for protected document-AI evaluation and promotion.

The module contains no provider SDK calls. Callers must explicitly authorize a
live run and inject a provider runner, which keeps the default test suite offline.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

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
    maximum_latency_increase_ratio: float = Field(default=0.25, ge=0)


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
            blockers.append("cost_regression")
            has_rejection = True
    if baseline.latency_p95_ms is not None and candidate.latency_p95_ms is not None and baseline.latency_p95_ms > 0:
        allowed_latency = baseline.latency_p95_ms * (1 + policy.maximum_latency_increase_ratio)
        if candidate.latency_p95_ms > allowed_latency:
            blockers.append("latency_regression")
            has_rejection = True
    unique_blockers = sorted(set(blockers))
    return PromotionDecision(
        status=(
            "rejected"
            if has_rejection
            else "insufficient_evidence"
            if threshold_decision.status == "insufficient_evidence"
            else "approved"
        ),
        blockers=unique_blockers,
        rollback_metadata=baseline.metadata,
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
        self._directory = Path(quarantine_directory)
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
        digest = hashlib.sha256(source_bytes).hexdigest()
        candidate_id = f"candidate-{digest[:16]}"
        path = self._directory / f"{candidate_id}.json"
        if not path.exists():
            payload = {
                "candidate_id": candidate_id,
                "document_family": document_family,
                "expected_labels": dict(sorted(expected_labels.items())),
                "source_hash": f"sha256:{digest}",
                "status": "quarantined",
            }
            path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        status = json.loads(path.read_text(encoding="utf-8"))["status"]
        return IntakeCandidate(candidate_id=candidate_id, path=path, status=status)

    def promote(self, candidate_id: str, *, approved_by: str | None) -> IntakeCandidate:
        """Promote only after an identified human explicitly approves."""

        path = self._directory / f"{candidate_id}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        if approved_by:
            payload["status"] = "approved"
            payload["approved_by"] = approved_by
            path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return IntakeCandidate(candidate_id=candidate_id, path=path, status=payload["status"])
