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

from pydantic import BaseModel, ConfigDict, Field, SecretStr

if TYPE_CHECKING:
    from collections.abc import Callable

Readiness = Literal["ready", "needs_review", "blocked", "not_checked"]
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

    value: float = Field(ge=0.0, le=1.0)
    sample_count: int = Field(ge=0)
    confidence_interval_95: tuple[float, float]


class EvaluationCohort(_StrictModel):
    """Metrics for a document-family and template cohort."""

    document_family: str = Field(min_length=1)
    template_cohort: str = Field(min_length=1)
    sample_count: int = Field(ge=0)
    metrics: dict[str, MetricResult]


class EvaluationReport(_StrictModel):
    """Reproducible, redacted candidate or baseline evaluation report."""

    schema_version: Literal["document_ai_eval.v1"] = "document_ai_eval.v1"
    metadata: LiveEvalMetadata
    rollback_metadata: LiveEvalMetadata
    sample_count: int = Field(ge=0)
    metrics: dict[str, MetricResult]
    cohorts: list[EvaluationCohort]
    redacted_failure_ids: list[OpaqueFailureId] = Field(
        default_factory=list,
        description="Opaque IDs only; raw payloads and customer identifiers are forbidden.",
    )
    total_cost_usd: Decimal = Field(ge=0)
    latency_p95_ms: int = Field(ge=0)


class PromotionPolicy(_StrictModel):
    """Hard promotion floors; safety and cohort regressions are never averaged."""

    minimum_sample_count: int = Field(default=50, ge=1)
    minimum_metrics: dict[str, float] = Field(
        default_factory=lambda: {
            "line_item_recall": 0.95,
            "line_item_precision": 0.95,
            "exact_money_currency_match": 0.95,
            "auto_accept_precision": 1.0,
            "classifier_calibration": 0.90,
            "provider_success_rate": 0.98,
        }
    )
    maximum_cost_increase_ratio: float = Field(default=0.25, ge=0)
    maximum_latency_increase_ratio: float = Field(default=0.25, ge=0)


class PromotionDecision(_StrictModel):
    """Auditable promotion outcome with stable blocker strings."""

    status: Literal["approved", "rejected", "insufficient_evidence"]
    blockers: list[str]
    rollback_metadata: LiveEvalMetadata


def evaluate_promotion(
    candidate: EvaluationReport,
    baseline: EvaluationReport,
    policy: PromotionPolicy,
) -> PromotionDecision:
    """Apply hard global, safety, cohort, cost, and latency gates."""

    if candidate.sample_count < policy.minimum_sample_count:
        return PromotionDecision(
            status="insufficient_evidence",
            blockers=["minimum_sample_count"],
            rollback_metadata=baseline.metadata,
        )
    blockers: list[str] = []
    for name, floor in sorted(policy.minimum_metrics.items()):
        candidate_metric = candidate.metrics.get(name)
        baseline_metric = baseline.metrics.get(name)
        if candidate_metric is None or candidate_metric.sample_count < policy.minimum_sample_count:
            blockers.append(f"metric_evidence:{name}")
            continue
        if candidate_metric.value < floor:
            blockers.append(name)
        if baseline_metric is not None and candidate_metric.value < baseline_metric.value:
            blockers.append(f"regression:{name}")
    baseline_cohorts = {
        (cohort.document_family, cohort.template_cohort): cohort for cohort in baseline.cohorts
    }
    for cohort in sorted(candidate.cohorts, key=lambda item: (item.document_family, item.template_cohort)):
        key = (cohort.document_family, cohort.template_cohort)
        reference = baseline_cohorts.get(key)
        if reference is None:
            blockers.append(f"missing_baseline_cohort:{'/'.join(key)}")
            continue
        for name, metric in sorted(cohort.metrics.items()):
            baseline_metric = reference.metrics.get(name)
            if baseline_metric is not None and metric.value < baseline_metric.value:
                blockers.append(f"cohort_regression:{'/'.join(key)}:{name}")
    if baseline.total_cost_usd > 0:
        allowed_cost = baseline.total_cost_usd * Decimal(str(1 + policy.maximum_cost_increase_ratio))
        if candidate.total_cost_usd > allowed_cost:
            blockers.append("cost_regression")
    if baseline.latency_p95_ms > 0:
        allowed_latency = baseline.latency_p95_ms * (1 + policy.maximum_latency_increase_ratio)
        if candidate.latency_p95_ms > allowed_latency:
            blockers.append("latency_regression")
    unique_blockers = sorted(set(blockers))
    return PromotionDecision(
        status="rejected" if unique_blockers else "approved",
        blockers=unique_blockers,
        rollback_metadata=baseline.metadata,
    )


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

    baseline_by_key = {
        (item.document_family, item.template_cohort): item for item in baseline.cohorts
    }
    alerts: list[DriftAlert] = []
    for cohort in candidate.cohorts:
        reference = baseline_by_key.get((cohort.document_family, cohort.template_cohort))
        if reference is None:
            continue
        for name, metric in cohort.metrics.items():
            previous = reference.metrics.get(name)
            if previous is not None and metric.value < previous.value:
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
