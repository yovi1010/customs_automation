"""Remote operations dashboard snapshots and alert contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, Field

from customs_assistant.core.config import get_config
from customs_assistant.observability.declaration import (
    DECLARATION_WORKFLOW_STEP_DEFINITIONS,
    DECLARATION_WORKFLOW_STEPS,
    DeclarationWorkflowStep,
)
from customs_assistant.observability.health import health_registry
from customs_assistant.observability.metrics import metrics_registry
from customs_assistant.observability.models import (
    HealthProbeResult,
    HealthStatus,
    MetricSnapshot,
    TelemetryStatus,
    TelemetryValue,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


class OperationsBatchItem(Protocol):
    """Read-only item fields needed by remote operations snapshots.

    Args:
        None.

    Returns:
        A protocol implemented by batch line item models.

    Raises:
        None.
    """

    status: object
    error_message: str | None
    manual_signoff_required: bool
    manual_signoff_completed: bool

    def missing_regulatory_review_fields(self) -> list[object]:
        """Return missing reviewer fields for the item.

        Returns:
            Missing regulatory review field identifiers.
        """


class OperationsBatchJob(Protocol):
    """Read-only batch job fields needed by remote operations snapshots.

    Args:
        None.

    Returns:
        A protocol implemented by batch job models.

    Raises:
        None.
    """

    job_id: str
    status: object
    upload_timestamp: datetime
    last_accessed: datetime
    total_items: int
    processed_items: int
    items: Sequence[OperationsBatchItem]
    error: str | None
    processing_start_time: datetime | None
    estimated_completion_time: datetime | None


class OperationsAlertSeverity(StrEnum):
    """Alert severity labels for remote operations."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class OperationsAlertSource(StrEnum):
    """Operational subsystems that can emit dashboard alerts."""

    BATCH = "batch"
    CONTENT = "content"
    DECLARATION_STEP = "declaration_step"
    HEALTH = "health"
    QUEUE = "queue"
    WORKER = "worker"


class OperationsAlertHook(BaseModel):
    """Contract for a remote alert integration hook.

    Args:
        hook_name: Stable hook identifier.
        event_name: Stable event name expected by remote integrations.
        description: Human-readable trigger description.
        severity: Default severity for alerts emitted through the hook.
        payload_fields: Required low-cardinality payload fields.
    """

    hook_name: str
    event_name: str
    description: str
    severity: OperationsAlertSeverity
    payload_fields: tuple[str, ...] = Field(default_factory=tuple)


class OperationsAlert(BaseModel):
    """Alert shown on the remote operations dashboard.

    Args:
        alert_id: Stable identifier for the alert instance.
        title: Short operator-facing alert title.
        detail: Actionable alert context without customer-sensitive values.
        severity: Alert severity.
        source: Operational subsystem that produced the alert.
        hook_name: Optional hook contract that should receive this alert.
        metadata: Redacted scalar metadata for remote integrations.
    """

    alert_id: str
    title: str
    detail: str
    severity: OperationsAlertSeverity
    source: OperationsAlertSource
    hook_name: str | None = None
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)


class OperationsThresholds(BaseModel):
    """Config-backed thresholds used to derive remote operations alerts.

    Args:
        queue_depth_warning: Queue depth at or above which an alert is raised.
        error_rate_warning: Item error rate at or above which an alert is raised.
        stuck_step_seconds: Processing age at or above which a job may be stuck.
        health_stale_seconds: Health probe age at or above which data is stale.
    """

    queue_depth_warning: int = Field(ge=0)
    error_rate_warning: float = Field(ge=0, le=1)
    stuck_step_seconds: int = Field(ge=0)
    health_stale_seconds: int = Field(ge=1)


class OperationsBatchJobSnapshot(BaseModel):
    """Safe dashboard summary for one batch job.

    Args:
        job_id: Batch job identifier.
        status: Current job status.
        total_items: Total line item count.
        processed_items: Processed line item count.
        queued_items: Remaining items for active work.
        progress_percent: Completion percentage.
        error_items: Count of item-level errors.
        blocked_items: Count of items needing human intervention.
        age_seconds: Seconds since processing started or upload time.
        eta_seconds: Estimated seconds to completion, when known.
        started_at: Upload timestamp.
        updated_at: Last observed access/update timestamp.
        has_error: Whether the job itself carries an error.
    """

    job_id: str
    status: str
    total_items: int
    processed_items: int
    queued_items: int
    progress_percent: int
    error_items: int
    blocked_items: int
    age_seconds: int
    eta_seconds: int | None = None
    started_at: datetime
    updated_at: datetime
    has_error: bool = False


class DeclarationStepOperationsSnapshot(BaseModel):
    """Aggregated telemetry for one declaration workflow step.

    Args:
        step: Stable declaration workflow step identifier.
        label: Human-readable step title.
        started_count: Started event count.
        success_count: Success event count.
        retry_count: Retry event count.
        fallback_count: Fallback event count.
        blocked_count: Blocked event count.
        human_review_count: Human-review event count.
        exported_count: Exported event count.
        failure_count: Failure event count.
        stuck_count: Explicit stuck-step event count, when integrations emit it.
        in_flight_count: Started events without a terminal outcome.
        average_latency_ms: Mean duration observation for the step.
    """

    step: DeclarationWorkflowStep
    label: str
    started_count: int = 0
    success_count: int = 0
    retry_count: int = 0
    fallback_count: int = 0
    blocked_count: int = 0
    human_review_count: int = 0
    exported_count: int = 0
    failure_count: int = 0
    stuck_count: int = 0
    in_flight_count: int = 0
    average_latency_ms: float | None = None


class OperationsHealthProbeSnapshot(BaseModel):
    """Dashboard-safe health probe summary.

    Args:
        name: Probe name.
        status: Probe status.
        message: Human-readable probe summary.
        age_seconds: Seconds since the probe was recorded.
        stale: Whether the probe is older than the configured stale threshold.
        checked_at: Probe timestamp.
        metadata: Redacted probe metadata.
    """

    name: str
    status: HealthStatus
    message: str
    age_seconds: int
    stale: bool
    checked_at: datetime
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)


class OperationsHealthSnapshot(BaseModel):
    """Overall worker and probe health for remote operations.

    Args:
        overall_status: Worst current health state.
        probes: Probe summaries sorted by name.
        last_heartbeat_at: Most recent probe timestamp.
        last_heartbeat_age_seconds: Age of the latest heartbeat.
    """

    overall_status: HealthStatus
    probes: tuple[OperationsHealthProbeSnapshot, ...] = Field(default_factory=tuple)
    last_heartbeat_at: datetime | None = None
    last_heartbeat_age_seconds: int | None = None


class OperationsDashboardSummary(BaseModel):
    """Top-level counters for the remote operations dashboard.

    Args:
        total_jobs: Number of jobs retained in process memory.
        active_jobs: Jobs currently processing.
        completed_jobs: Jobs completed successfully.
        failed_jobs: Jobs with a failed status.
        queue_depth: Remaining active line items.
        blocked_declarations: Items needing review or manual intervention.
        error_rate: Item error rate across retained jobs.
        content_bundle_version: Runtime regulatory content version.
        remote_endpoint_configured: Whether a remote observability endpoint is configured.
        overall_status: Combined health status for the dashboard.
    """

    total_jobs: int
    active_jobs: int
    completed_jobs: int
    failed_jobs: int
    queue_depth: int
    blocked_declarations: int
    error_rate: float
    content_bundle_version: str
    remote_endpoint_configured: bool
    overall_status: HealthStatus


class OperationsDashboardSnapshot(BaseModel):
    """Complete remote operations dashboard payload.

    Args:
        generated_at: UTC snapshot generation timestamp.
        summary: Top-level dashboard counters.
        jobs: Batch job summaries.
        step_progress: Declaration workflow telemetry summaries.
        health: Worker and dependency health.
        alerts: Active operator alerts.
        alert_hooks: Remote alert integration contracts.
        thresholds: Thresholds used to derive alerts.
    """

    generated_at: datetime
    summary: OperationsDashboardSummary
    jobs: tuple[OperationsBatchJobSnapshot, ...] = Field(default_factory=tuple)
    step_progress: tuple[DeclarationStepOperationsSnapshot, ...] = Field(default_factory=tuple)
    health: OperationsHealthSnapshot
    alerts: tuple[OperationsAlert, ...] = Field(default_factory=tuple)
    alert_hooks: tuple[OperationsAlertHook, ...] = Field(default_factory=tuple)
    thresholds: OperationsThresholds


def default_operations_alert_hooks() -> tuple[OperationsAlertHook, ...]:
    """Return remote alert hook contracts for operations integrations.

    Returns:
        Alert hook contracts for declaration failures, stuck steps, stale
        health probes, and queue pressure.
    """

    return (
        OperationsAlertHook(
            hook_name="declaration-step-failure",
            event_name="declaration.step.failure",
            description="Emit when any declaration workflow step records a failure event.",
            severity=OperationsAlertSeverity.CRITICAL,
            payload_fields=("step", "failure_count", "trace_id", "job_id"),
        ),
        OperationsAlertHook(
            hook_name="declaration-step-stuck",
            event_name="declaration.step.stuck",
            description=(
                "Emit when declaration step heartbeats indicate work has exceeded "
                "the configured stuck-step threshold."
            ),
            severity=OperationsAlertSeverity.WARNING,
            payload_fields=("step", "stuck_seconds", "trace_id", "job_id"),
        ),
        OperationsAlertHook(
            hook_name="health-probe-stale",
            event_name="operations.health.stale",
            description="Emit when worker, content, or dependency health probes stop reporting.",
            severity=OperationsAlertSeverity.WARNING,
            payload_fields=("probe", "age_seconds", "status"),
        ),
        OperationsAlertHook(
            hook_name="queue-depth-warning",
            event_name="operations.queue.depth_warning",
            description="Emit when active queue depth reaches the configured warning threshold.",
            severity=OperationsAlertSeverity.WARNING,
            payload_fields=("queue_depth", "active_jobs", "threshold"),
        ),
    )


def build_operations_snapshot(
    batch_jobs: Iterable[OperationsBatchJob] = (),
    *,
    metrics: MetricSnapshot | None = None,
    health_results: Iterable[HealthProbeResult] | None = None,
    now: datetime | None = None,
) -> OperationsDashboardSnapshot:
    """Build a safe remote operations snapshot from local telemetry.

    Args:
        batch_jobs: Current batch jobs from the running process.
        metrics: Optional metrics snapshot for tests or remote collectors.
        health_results: Optional health probe results for tests or collectors.
        now: Optional snapshot timestamp.

    Returns:
        A typed operations dashboard snapshot.

    Raises:
        pydantic.ValidationError: If derived dashboard data is invalid.
    """

    config = get_config()
    generated_at = now or datetime.now(UTC)
    thresholds = OperationsThresholds(
        queue_depth_warning=config.observability_queue_depth_warning_threshold,
        error_rate_warning=config.observability_error_rate_warning_threshold,
        stuck_step_seconds=config.observability_stuck_step_seconds,
        health_stale_seconds=config.observability_health_stale_seconds,
    )
    metric_snapshot = metrics or metrics_registry.snapshot()
    probe_results = tuple(health_results) if health_results is not None else tuple(health_registry.snapshot())

    jobs = tuple(_build_job_snapshot(job, generated_at) for job in batch_jobs)
    step_progress = tuple(_build_step_snapshot(step, metric_snapshot) for step in DECLARATION_WORKFLOW_STEPS)
    health = _build_health_snapshot(probe_results, generated_at, thresholds)
    summary = _build_summary(jobs, health, config.taric_version, bool(config.observability_remote_endpoint))
    alerts = tuple(_build_alerts(jobs, step_progress, health, summary, thresholds))

    return OperationsDashboardSnapshot(
        generated_at=generated_at,
        summary=summary,
        jobs=jobs,
        step_progress=step_progress,
        health=health,
        alerts=alerts,
        alert_hooks=default_operations_alert_hooks(),
        thresholds=thresholds,
    )


def _build_job_snapshot(
    job: OperationsBatchJob,
    now: datetime,
) -> OperationsBatchJobSnapshot:
    status = _value_label(job.status)
    total_items = max(job.total_items, job.processed_items, len(job.items))
    processed_items = min(job.processed_items, total_items) if total_items else job.processed_items
    queued_items = max(total_items - processed_items, 0) if status == "processing" else 0
    started_at = job.processing_start_time or job.upload_timestamp
    progress_percent = 100 if status == "complete" and total_items == 0 else _progress_percent(processed_items, total_items)

    return OperationsBatchJobSnapshot(
        job_id=job.job_id,
        status=status,
        total_items=total_items,
        processed_items=processed_items,
        queued_items=queued_items,
        progress_percent=progress_percent,
        error_items=sum(1 for item in job.items if _item_has_error(item)),
        blocked_items=sum(1 for item in job.items if _item_is_blocked(item)),
        age_seconds=_seconds_since(now, started_at),
        eta_seconds=_seconds_until(now, job.estimated_completion_time),
        started_at=job.upload_timestamp,
        updated_at=job.last_accessed,
        has_error=bool(job.error or status == "error"),
    )


def _build_step_snapshot(
    step: DeclarationWorkflowStep,
    metrics: MetricSnapshot,
) -> DeclarationStepOperationsSnapshot:
    started_count = _step_status_count(metrics, step, TelemetryStatus.STARTED)
    success_count = _step_status_count(metrics, step, TelemetryStatus.SUCCESS)
    blocked_count = _step_status_count(metrics, step, TelemetryStatus.BLOCKED)
    human_review_count = _step_status_count(metrics, step, TelemetryStatus.HUMAN_REVIEW)
    exported_count = _step_status_count(metrics, step, TelemetryStatus.EXPORTED)
    failure_count = _step_status_count(metrics, step, TelemetryStatus.FAILURE)
    terminal_count = success_count + blocked_count + human_review_count + exported_count + failure_count
    durations = metrics.durations_ms.get(f"declaration.step.{step.value}.duration", [])

    return DeclarationStepOperationsSnapshot(
        step=step,
        label=_step_label(step),
        started_count=started_count,
        success_count=success_count,
        retry_count=_step_status_count(metrics, step, TelemetryStatus.RETRY),
        fallback_count=_step_status_count(metrics, step, TelemetryStatus.FALLBACK),
        blocked_count=blocked_count,
        human_review_count=human_review_count,
        exported_count=exported_count,
        failure_count=failure_count,
        stuck_count=metrics.counters.get(f"declaration.step.{step.value}.stuck", 0),
        in_flight_count=max(started_count - terminal_count, 0),
        average_latency_ms=(sum(durations) / len(durations)) if durations else None,
    )


def _build_health_snapshot(
    probes: Iterable[HealthProbeResult],
    now: datetime,
    thresholds: OperationsThresholds,
) -> OperationsHealthSnapshot:
    probe_snapshots = tuple(
        sorted(
            (
                OperationsHealthProbeSnapshot(
                    name=probe.name,
                    status=probe.status,
                    message=probe.message,
                    age_seconds=_seconds_since(now, probe.checked_at),
                    stale=_seconds_since(now, probe.checked_at) >= thresholds.health_stale_seconds,
                    checked_at=probe.checked_at,
                    metadata=dict(probe.metadata),
                )
                for probe in probes
            ),
            key=lambda probe: probe.name,
        )
    )
    statuses = [probe.status for probe in probe_snapshots]
    if any(probe.stale for probe in probe_snapshots):
        statuses.append(HealthStatus.DEGRADED)

    last_heartbeat_at = max((probe.checked_at for probe in probe_snapshots), default=None)
    return OperationsHealthSnapshot(
        overall_status=_overall_health_status(statuses),
        probes=probe_snapshots,
        last_heartbeat_at=last_heartbeat_at,
        last_heartbeat_age_seconds=_seconds_since(now, last_heartbeat_at) if last_heartbeat_at else None,
    )


def _build_summary(
    jobs: Sequence[OperationsBatchJobSnapshot],
    health: OperationsHealthSnapshot,
    content_bundle_version: str,
    remote_endpoint_configured: bool,
) -> OperationsDashboardSummary:
    total_observed_items = sum(max(job.total_items, job.processed_items) for job in jobs)
    error_items = sum(job.error_items for job in jobs)
    failed_jobs = sum(1 for job in jobs if job.status == "error")
    total_error_units = error_items + failed_jobs
    total_units = total_observed_items + failed_jobs

    return OperationsDashboardSummary(
        total_jobs=len(jobs),
        active_jobs=sum(1 for job in jobs if job.status == "processing"),
        completed_jobs=sum(1 for job in jobs if job.status == "complete"),
        failed_jobs=failed_jobs,
        queue_depth=sum(job.queued_items for job in jobs),
        blocked_declarations=sum(job.blocked_items for job in jobs),
        error_rate=(total_error_units / total_units) if total_units else 0.0,
        content_bundle_version=content_bundle_version,
        remote_endpoint_configured=remote_endpoint_configured,
        overall_status=health.overall_status,
    )


def _build_alerts(
    jobs: Sequence[OperationsBatchJobSnapshot],
    step_progress: Sequence[DeclarationStepOperationsSnapshot],
    health: OperationsHealthSnapshot,
    summary: OperationsDashboardSummary,
    thresholds: OperationsThresholds,
) -> list[OperationsAlert]:
    alerts: list[OperationsAlert] = []
    if not health.probes:
        alerts.append(
            OperationsAlert(
                alert_id="worker-health-missing",
                title="Worker health not reporting",
                detail="No worker or dependency heartbeat has been recorded for remote operations.",
                severity=OperationsAlertSeverity.WARNING,
                source=OperationsAlertSource.WORKER,
                hook_name="health-probe-stale",
            )
        )

    for probe in health.probes:
        if probe.stale:
            alerts.append(
                OperationsAlert(
                    alert_id=f"health-stale-{probe.name}",
                    title="Stale health probe",
                    detail=f"{probe.name} has not reported within the configured freshness window.",
                    severity=OperationsAlertSeverity.WARNING,
                    source=OperationsAlertSource.HEALTH,
                    hook_name="health-probe-stale",
                    metadata={"probe": probe.name, "age_seconds": probe.age_seconds, "status": probe.status.value},
                )
            )
        if probe.status == HealthStatus.FAILING:
            alerts.append(
                OperationsAlert(
                    alert_id=f"health-failing-{probe.name}",
                    title="Failing health probe",
                    detail=f"{probe.name} reports a failing state.",
                    severity=OperationsAlertSeverity.CRITICAL,
                    source=OperationsAlertSource.HEALTH,
                    metadata={"probe": probe.name, "status": probe.status.value},
                )
            )

    if summary.queue_depth >= thresholds.queue_depth_warning and thresholds.queue_depth_warning > 0:
        alerts.append(
            OperationsAlert(
                alert_id="queue-depth-warning",
                title="Queue depth warning",
                detail="Active declaration queue depth has reached the configured warning threshold.",
                severity=OperationsAlertSeverity.WARNING,
                source=OperationsAlertSource.QUEUE,
                hook_name="queue-depth-warning",
                metadata={
                    "queue_depth": summary.queue_depth,
                    "active_jobs": summary.active_jobs,
                    "threshold": thresholds.queue_depth_warning,
                },
            )
        )

    if summary.error_rate >= thresholds.error_rate_warning and summary.error_rate > 0:
        alerts.append(
            OperationsAlert(
                alert_id="error-rate-warning",
                title="Error rate warning",
                detail="Retained jobs are showing an elevated item or job error rate.",
                severity=OperationsAlertSeverity.WARNING,
                source=OperationsAlertSource.BATCH,
                metadata={"error_rate": round(summary.error_rate, 4), "threshold": thresholds.error_rate_warning},
            )
        )

    for job in jobs:
        if job.has_error:
            alerts.append(
                OperationsAlert(
                    alert_id=f"batch-job-error-{job.job_id}",
                    title="Batch job failed",
                    detail="A retained batch job has failed and needs operator review.",
                    severity=OperationsAlertSeverity.CRITICAL,
                    source=OperationsAlertSource.BATCH,
                    metadata={"job_id": job.job_id},
                )
            )
        if job.status == "processing" and job.age_seconds >= thresholds.stuck_step_seconds:
            alerts.append(
                OperationsAlert(
                    alert_id=f"batch-job-stuck-{job.job_id}",
                    title="Potential stuck declaration job",
                    detail="A processing job has exceeded the configured stuck-step threshold.",
                    severity=OperationsAlertSeverity.WARNING,
                    source=OperationsAlertSource.BATCH,
                    hook_name="declaration-step-stuck",
                    metadata={"job_id": job.job_id, "age_seconds": job.age_seconds},
                )
            )

    for step in step_progress:
        if step.failure_count:
            alerts.append(
                OperationsAlert(
                    alert_id=f"declaration-step-failure-{step.step.value}",
                    title="Declaration step failures",
                    detail=f"{step.label} has recorded failure events.",
                    severity=OperationsAlertSeverity.CRITICAL,
                    source=OperationsAlertSource.DECLARATION_STEP,
                    hook_name="declaration-step-failure",
                    metadata={"step": step.step.value, "failure_count": step.failure_count},
                )
            )
        if step.stuck_count:
            alerts.append(
                OperationsAlert(
                    alert_id=f"declaration-step-stuck-{step.step.value}",
                    title="Stuck declaration steps",
                    detail=f"{step.label} has explicit stuck-step events.",
                    severity=OperationsAlertSeverity.WARNING,
                    source=OperationsAlertSource.DECLARATION_STEP,
                    hook_name="declaration-step-stuck",
                    metadata={"step": step.step.value, "stuck_count": step.stuck_count},
                )
            )
    return alerts


def _step_status_count(
    metrics: MetricSnapshot,
    step: DeclarationWorkflowStep,
    status: TelemetryStatus,
) -> int:
    return metrics.counters.get(f"declaration.step.{step.value}.{status.value}", 0)


def _step_label(step: DeclarationWorkflowStep) -> str:
    for definition in DECLARATION_WORKFLOW_STEP_DEFINITIONS:
        if definition.step == step:
            return definition.title
    return step.value.replace("_", " ").title()


def _overall_health_status(statuses: Sequence[HealthStatus]) -> HealthStatus:
    if not statuses:
        return HealthStatus.UNKNOWN
    if HealthStatus.FAILING in statuses:
        return HealthStatus.FAILING
    if HealthStatus.DEGRADED in statuses:
        return HealthStatus.DEGRADED
    if HealthStatus.UNKNOWN in statuses:
        return HealthStatus.UNKNOWN
    return HealthStatus.OK


def _item_has_error(item: OperationsBatchItem) -> bool:
    return _value_label(item.status) == "error" or bool(item.error_message)


def _item_is_blocked(item: OperationsBatchItem) -> bool:
    if _value_label(item.status) in {"error", "requires_input", "warning"}:
        return True
    if item.manual_signoff_required and not item.manual_signoff_completed:
        return True
    return bool(item.missing_regulatory_review_fields())


def _value_label(value: object) -> str:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _progress_percent(processed_items: int, total_items: int) -> int:
    if total_items <= 0:
        return 0
    return min(100, round((processed_items / total_items) * 100))


def _seconds_since(now: datetime, timestamp: datetime | None) -> int:
    if timestamp is None:
        return 0
    return max(0, int((_normalize_now(now, timestamp) - timestamp).total_seconds()))


def _seconds_until(now: datetime, timestamp: datetime | None) -> int | None:
    if timestamp is None:
        return None
    return max(0, int((timestamp - _normalize_now(now, timestamp)).total_seconds()))


def _normalize_now(now: datetime, reference: datetime) -> datetime:
    if reference.tzinfo is None and now.tzinfo is not None:
        return now.replace(tzinfo=None)
    if reference.tzinfo is not None and now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now
