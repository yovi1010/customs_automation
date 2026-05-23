"""FastHTML remote operations dashboard."""

from __future__ import annotations

from datetime import UTC, datetime

from fasthtml.common import *

from app.i18n import t
from customs_assistant.observability import (
    DeclarationStepOperationsSnapshot,
    HealthStatus,
    OperationsAlert,
    OperationsAlertHook,
    OperationsAlertSeverity,
    OperationsBatchJobSnapshot,
    OperationsDashboardSnapshot,
    OperationsHealthProbeSnapshot,
)


def render_operations_board(snapshot: OperationsDashboardSnapshot) -> object:
    """Render the user-facing operations board page.

    Args:
        snapshot: Current typed operations snapshot.

    Returns:
        FastHTML element tree for the workflow operations board.

    Raises:
        None.
    """

    return Div(
        Style(_OPERATIONS_CSS),
        Div(
            _board_hero(snapshot),
            render_operations_board_content(snapshot),
            cls="remote-ops-shell",
        ),
        cls="remote-ops-page",
    )


def render_operations_board_content(snapshot: OperationsDashboardSnapshot) -> object:
    """Render the HTMX-refreshable user operations board content.

    Args:
        snapshot: Current typed operations snapshot.

    Returns:
        FastHTML element tree for the refreshable board content fragment.

    Raises:
        None.
    """

    has_history = _has_operational_history(snapshot)
    board_sections: list[object] = (
        [
            _board_summary_grid(snapshot),
            _board_alerts_panel(snapshot.alerts),
            Div(
                _board_jobs_panel(snapshot.jobs),
                _board_step_progress_panel(snapshot),
                cls="remote-ops-main-grid",
            ),
        ]
        if has_history
        else [_board_empty_state()]
    )

    return Div(
        *board_sections,
        id="operations-board-content",
        hx_get="/operations/summary",
        hx_trigger="every 5s",
        hx_swap="outerHTML",
    )


def render_operations_dashboard(snapshot: OperationsDashboardSnapshot) -> object:
    """Render the authenticated remote operations dashboard page.

    Args:
        snapshot: Current typed operations snapshot.

    Returns:
        FastHTML element tree for the full operations page.

    Raises:
        None.
    """

    return Div(
        Style(_OPERATIONS_CSS),
        Div(
            _hero(snapshot),
            render_operations_dashboard_content(snapshot),
            cls="remote-ops-shell",
        ),
        cls="remote-ops-page",
    )


def _board_hero(snapshot: OperationsDashboardSnapshot) -> object:
    """Render the user-facing operations board hero."""

    return Div(
        Div(
            Div(t("operations.eyebrow"), cls="remote-ops-eyebrow"),
            H1(t("operations.title"), cls="remote-ops-title"),
            P(
                t("operations.subtitle"),
                cls="remote-ops-subtitle",
            ),
        ),
        Div(
            Div(t("operations.updated"), cls="remote-ops-label"),
            Div(_format_datetime(snapshot.generated_at), cls="remote-ops-mono"),
            Div(t("operations.refreshes"), cls="remote-ops-refresh"),
            cls="remote-ops-hero-meta",
        ),
        cls="remote-ops-hero",
    )


def render_operations_dashboard_content(snapshot: OperationsDashboardSnapshot) -> object:
    """Render the HTMX-refreshable dashboard content fragment.

    Args:
        snapshot: Current typed operations snapshot.

    Returns:
        FastHTML element tree for the refreshable dashboard fragment.

    Raises:
        None.
    """

    return Div(
        _summary_grid(snapshot),
        _alerts_panel(snapshot.alerts),
        Div(
            _jobs_panel(snapshot.jobs),
            _health_panel(snapshot),
            cls="remote-ops-main-grid",
        ),
        _step_progress_panel(snapshot),
        _alert_hooks_panel(snapshot.alert_hooks),
        id="operations-dashboard-content",
        hx_get="/admin/operations/summary",
        hx_trigger="every 5s",
        hx_swap="outerHTML",
    )


def _hero(snapshot: OperationsDashboardSnapshot) -> object:
    return Div(
        Div(
            Div("Remote Operations", cls="remote-ops-eyebrow"),
            H1("Operations dashboard and alerts", cls="remote-ops-title"),
            P(
                "Authenticated remote view for live batch jobs, declaration step telemetry, "
                "queue pressure, stale data, worker health, and alert hook contracts.",
                cls="remote-ops-subtitle",
            ),
        ),
        Div(
            Div("Generated", cls="remote-ops-label"),
            Div(_format_datetime(snapshot.generated_at), cls="remote-ops-mono"),
            Div("Refreshes every 5s", cls="remote-ops-refresh"),
            cls="remote-ops-hero-meta",
        ),
        cls="remote-ops-hero",
    )


def _has_operational_history(snapshot: OperationsDashboardSnapshot) -> bool:
    """Return whether the user-facing operations board has meaningful activity."""

    if snapshot.summary.total_jobs > 0:
        return True
    return any(_step_has_activity(step) for step in snapshot.step_progress)


def _step_has_activity(step: DeclarationStepOperationsSnapshot) -> bool:
    """Return whether a workflow step has any recorded operational activity."""

    return any(
        (
            step.started_count,
            step.success_count,
            step.retry_count,
            step.fallback_count,
            step.blocked_count,
            step.human_review_count,
            step.exported_count,
            step.failure_count,
            step.stuck_count,
            step.in_flight_count,
        )
    )


def _board_summary_grid(snapshot: OperationsDashboardSnapshot) -> object:
    """Render a compact summary grid for user-facing operations."""

    summary = snapshot.summary
    return Div(
        _summary_card(
            t("operations.summary_queue"),
            str(summary.queue_depth),
            t("operations.summary_queue_detail"),
            "warning" if summary.queue_depth else "success",
        ),
        _summary_card(
            t("operations.summary_blocked"),
            str(summary.blocked_declarations),
            t("operations.summary_blocked_detail"),
            "warning" if summary.blocked_declarations else "success",
        ),
        _summary_card(
            t("operations.summary_active_jobs"),
            str(summary.active_jobs),
            t("operations.summary_active_jobs_detail"),
            "warning" if summary.active_jobs else "neutral",
        ),
        _summary_card(
            t("operations.summary_content"),
            summary.content_bundle_version,
            t("operations.summary_content_detail"),
            "neutral",
            mono=True,
        ),
        cls="remote-ops-summary-grid",
    )


def _board_alerts_panel(alerts: tuple[OperationsAlert, ...]) -> object:
    """Render operational alerts with user-facing copy."""

    return Div(
        Div(
            H2(t("operations.alerts_title"), cls="remote-ops-section-title"),
            Span(str(len(alerts)), cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            *[_alert_row(alert) for alert in alerts]
            or [Div(t("operations.alerts_empty"), cls="remote-ops-empty")],
            cls="remote-ops-row-list",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _board_jobs_panel(jobs: tuple[OperationsBatchJobSnapshot, ...]) -> object:
    """Render recent batch jobs for the user-facing operations board."""

    rows = [
        Tr(
            Td(job.job_id[:8], cls="remote-ops-mono"),
            Td(Span(job.status.title(), cls=f"remote-ops-badge {_tone_for_job(job)}")),
            Td(f"{job.processed_items}/{job.total_items}"),
            Td(str(job.queued_items)),
            Td(str(job.blocked_items)),
            Td(str(job.error_items)),
            Td(_format_age(job.age_seconds)),
            Td(_format_age(job.eta_seconds)),
        )
        for job in jobs
    ]
    return Div(
        Div(
            H2(t("operations.jobs_title"), cls="remote-ops-section-title"),
            Span(str(len(jobs)), cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Job"),
                        Th("Status"),
                        Th("Progress"),
                        Th("Queued"),
                        Th("Blocked"),
                        Th("Errors"),
                        Th("Age"),
                        Th("ETA"),
                    )
                ),
                Tbody(*rows)
                if rows
                else Tbody(Tr(Td(t("operations.jobs_empty"), colspan=8, cls="remote-ops-empty"))),
                cls="remote-ops-table",
            ),
            cls="remote-ops-table-wrap",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _board_step_progress_panel(snapshot: OperationsDashboardSnapshot) -> object:
    """Render recorded workflow activity for the user-facing operations board."""

    active_steps = [step for step in snapshot.step_progress if _step_has_activity(step)]
    rows = [
        Tr(
            Td(step.label),
            Td(str(step.started_count)),
            Td(str(step.success_count)),
            Td(str(step.in_flight_count)),
            Td(str(step.blocked_count)),
            Td(str(step.human_review_count)),
            Td(str(step.failure_count)),
            Td(str(step.stuck_count)),
            Td(_format_ms(step.average_latency_ms)),
        )
        for step in active_steps
    ]
    return Div(
        Div(
            H2(t("operations.step_progress_title"), cls="remote-ops-section-title"),
            Span(t("operations.step_progress_caption"), cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Step"),
                        Th("Started"),
                        Th("Success"),
                        Th("In flight"),
                        Th("Blocked"),
                        Th("Human review"),
                        Th("Failures"),
                        Th("Stuck"),
                        Th("Avg latency"),
                    )
                ),
                Tbody(*rows)
                if rows
                else Tbody(Tr(Td(t("operations.step_progress_empty"), colspan=9, cls="remote-ops-empty"))),
                cls="remote-ops-table",
            ),
            cls="remote-ops-table-wrap",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _board_empty_state() -> object:
    """Render an empty state for the operations board."""

    return Div(
        Div(
            Div(I(cls="bi bi-kanban"), cls="remote-ops-empty-icon"),
            H2(t("operations.empty_title"), cls="remote-ops-title remote-ops-empty-title"),
            P(t("operations.empty_body"), cls="remote-ops-subtitle remote-ops-empty-copy"),
            Div(
                A(t("operations.empty_chat"), href="/chat", cls="remote-ops-primary-action"),
                A(t("operations.empty_batch"), href="/batch", cls="remote-ops-secondary-action"),
                cls="remote-ops-inline-actions",
            ),
            P(t("operations.empty_note"), cls="remote-ops-refresh remote-ops-empty-note"),
            cls="remote-ops-card remote-ops-empty-state",
        ),
    )


def _summary_grid(snapshot: OperationsDashboardSnapshot) -> object:
    summary = snapshot.summary
    return Div(
        _summary_card(
            "Queue depth",
            str(summary.queue_depth),
            f"{summary.active_jobs} active jobs retained in memory.",
            "warning" if summary.queue_depth >= snapshot.thresholds.queue_depth_warning else "neutral",
        ),
        _summary_card(
            "Error rate",
            _format_percent(summary.error_rate),
            f"{summary.failed_jobs} failed jobs and item errors across retained work.",
            "danger" if summary.error_rate >= snapshot.thresholds.error_rate_warning and summary.error_rate > 0 else "neutral",
        ),
        _summary_card(
            "Blocked declarations",
            str(summary.blocked_declarations),
            "Items needing reviewer input, signoff, or error recovery.",
            "warning" if summary.blocked_declarations else "success",
        ),
        _summary_card(
            "Content bundle version",
            summary.content_bundle_version,
            "Runtime regulatory content stamped into operations state.",
            "neutral",
            mono=True,
        ),
        _summary_card(
            "Worker health",
            summary.overall_status.value.title(),
            "Worst current health probe state for remote workers.",
            _tone_for_health(summary.overall_status),
        ),
        _summary_card(
            "Last heartbeat",
            _format_age(snapshot.health.last_heartbeat_age_seconds),
            "Most recent worker, content, or dependency probe.",
            "warning" if snapshot.health.last_heartbeat_age_seconds is None else "neutral",
        ),
        _summary_card(
            "Remote endpoint",
            "Configured" if summary.remote_endpoint_configured else "Local only",
            "Exporters can consume the same typed snapshot when enabled.",
            "success" if summary.remote_endpoint_configured else "neutral",
        ),
        _summary_card(
            "Stale-data warnings",
            str(sum(1 for probe in snapshot.health.probes if probe.stale)),
            "Health probes older than the configured freshness window.",
            "warning" if any(probe.stale for probe in snapshot.health.probes) else "success",
        ),
        cls="remote-ops-summary-grid",
    )


def _summary_card(
    label: str,
    value: str,
    detail: str,
    tone: str,
    *,
    mono: bool = False,
) -> object:
    return Div(
        Div(label, cls="remote-ops-label"),
        P(value, cls=f"remote-ops-value {'remote-ops-mono' if mono else ''}".strip()),
        P(detail, cls="remote-ops-detail"),
        cls=f"remote-ops-card remote-ops-card-{tone}",
    )


def _alerts_panel(alerts: tuple[OperationsAlert, ...]) -> object:
    return Div(
        Div(
            H2("Active alerts", cls="remote-ops-section-title"),
            Span(str(len(alerts)), cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            *[_alert_row(alert) for alert in alerts]
            or [
                Div(
                    "No active operations alerts.",
                    cls="remote-ops-empty",
                )
            ],
            cls="remote-ops-row-list",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _alert_row(alert: OperationsAlert) -> object:
    return Div(
        Div(
            P(alert.title, cls="remote-ops-row-title"),
            P(alert.detail, cls="remote-ops-detail"),
            *_metadata_pills(alert.metadata),
        ),
        Span(alert.severity.value.title(), cls=f"remote-ops-badge {_tone_for_alert(alert.severity)}"),
        cls="remote-ops-row",
    )


def _jobs_panel(jobs: tuple[OperationsBatchJobSnapshot, ...]) -> object:
    rows = [
        Tr(
            Td(job.job_id[:8], cls="remote-ops-mono"),
            Td(Span(job.status.title(), cls=f"remote-ops-badge {_tone_for_job(job)}")),
            Td(f"{job.processed_items}/{job.total_items}"),
            Td(str(job.queued_items)),
            Td(str(job.blocked_items)),
            Td(str(job.error_items)),
            Td(_format_age(job.age_seconds)),
            Td(_format_age(job.eta_seconds)),
        )
        for job in jobs
    ]
    return Div(
        Div(
            H2("Live batch jobs", cls="remote-ops-section-title"),
            Span(str(len(jobs)), cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Job"),
                        Th("Status"),
                        Th("Progress"),
                        Th("Queued"),
                        Th("Blocked"),
                        Th("Errors"),
                        Th("Age"),
                        Th("ETA"),
                    )
                ),
                Tbody(*rows) if rows else Tbody(Tr(Td("No retained batch jobs.", colspan=8, cls="remote-ops-empty"))),
                cls="remote-ops-table",
            ),
            cls="remote-ops-table-wrap",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _health_panel(snapshot: OperationsDashboardSnapshot) -> object:
    return Div(
        Div(
            H2("Worker health", cls="remote-ops-section-title"),
            Span(snapshot.health.overall_status.value.title(), cls=f"remote-ops-badge {_tone_for_health(snapshot.health.overall_status)}"),
            cls="remote-ops-section-head",
        ),
        Div(
            *[_health_probe_row(probe) for probe in snapshot.health.probes]
            or [Div("No health probes recorded.", cls="remote-ops-empty")],
            cls="remote-ops-row-list",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _health_probe_row(probe: OperationsHealthProbeSnapshot) -> object:
    return Div(
        Div(
            P(probe.name, cls="remote-ops-row-title remote-ops-mono"),
            P(probe.message or "No diagnostic message.", cls="remote-ops-detail"),
            *_metadata_pills(probe.metadata),
        ),
        Div(
            Span(probe.status.value.title(), cls=f"remote-ops-badge {_tone_for_health(probe.status)}"),
            Span(_format_age(probe.age_seconds), cls="remote-ops-age"),
            cls="remote-ops-row-actions",
        ),
        cls=f"remote-ops-row {'remote-ops-stale' if probe.stale else ''}".strip(),
    )


def _step_progress_panel(snapshot: OperationsDashboardSnapshot) -> object:
    rows = [
        Tr(
            Td(step.label),
            Td(str(step.started_count)),
            Td(str(step.success_count)),
            Td(str(step.in_flight_count)),
            Td(str(step.blocked_count)),
            Td(str(step.human_review_count)),
            Td(str(step.failure_count)),
            Td(str(step.stuck_count)),
            Td(_format_ms(step.average_latency_ms)),
        )
        for step in snapshot.step_progress
    ]
    return Div(
        Div(
            H2("Step progress", cls="remote-ops-section-title"),
            Span("Declaration workflow", cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Step"),
                        Th("Started"),
                        Th("Success"),
                        Th("In flight"),
                        Th("Blocked"),
                        Th("Human review"),
                        Th("Failures"),
                        Th("Stuck"),
                        Th("Avg latency"),
                    )
                ),
                Tbody(*rows),
                cls="remote-ops-table",
            ),
            cls="remote-ops-table-wrap",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _alert_hooks_panel(hooks: tuple[OperationsAlertHook, ...]) -> object:
    rows = [
        Tr(
            Td(hook.hook_name, cls="remote-ops-mono"),
            Td(hook.event_name, cls="remote-ops-mono"),
            Td(hook.description),
            Td(Span(hook.severity.value.title(), cls=f"remote-ops-badge {_tone_for_alert(hook.severity)}")),
            Td(", ".join(hook.payload_fields), cls="remote-ops-mono"),
        )
        for hook in hooks
    ]
    return Div(
        Div(
            H2("Alert hooks", cls="remote-ops-section-title"),
            Span("Remote contracts", cls="remote-ops-count"),
            cls="remote-ops-section-head",
        ),
        Div(
            Table(
                Thead(Tr(Th("Hook"), Th("Event"), Th("Trigger"), Th("Severity"), Th("Payload"))),
                Tbody(*rows),
                cls="remote-ops-table",
            ),
            cls="remote-ops-table-wrap",
        ),
        cls="remote-ops-card remote-ops-section",
    )


def _metadata_pills(metadata: dict[str, object]) -> list[object]:
    return [
        Span(f"{key}: {value}", cls="remote-ops-pill")
        for key, value in metadata.items()
    ]


def _tone_for_health(status: HealthStatus) -> str:
    if status == HealthStatus.OK:
        return "success"
    if status == HealthStatus.FAILING:
        return "danger"
    if status == HealthStatus.DEGRADED:
        return "warning"
    return "neutral"


def _tone_for_alert(severity: OperationsAlertSeverity) -> str:
    if severity == OperationsAlertSeverity.CRITICAL:
        return "danger"
    if severity == OperationsAlertSeverity.WARNING:
        return "warning"
    return "neutral"


def _tone_for_job(job: OperationsBatchJobSnapshot) -> str:
    if job.has_error or job.status == "error":
        return "danger"
    if job.blocked_items:
        return "warning"
    if job.status == "complete":
        return "success"
    return "neutral"


def _format_percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def _format_ms(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.0f} ms"


def _format_age(seconds: int | None) -> str:
    if seconds is None:
        return "n/a"
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    return f"{hours}h {minutes % 60}m"


def _format_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


_OPERATIONS_CSS = """
.remote-ops-page {
    background: #F8FAFC;
    color: #0F172A;
    font-family: Inter, Segoe UI, Roboto, sans-serif;
    min-height: calc(100vh - 56px);
    padding: 24px;
}
.remote-ops-shell {
    max-width: 1280px;
    margin: 0 auto;
}
.remote-ops-hero,
.remote-ops-card {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
}
.remote-ops-hero {
    align-items: flex-start;
    display: flex;
    gap: 24px;
    justify-content: space-between;
    margin-bottom: 24px;
    padding: 24px;
}
.remote-ops-eyebrow,
.remote-ops-label {
    color: #64748B;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
}
.remote-ops-title {
    font-size: 24px;
    font-weight: 700;
    letter-spacing: -0.01em;
    margin: 8px 0;
}
.remote-ops-subtitle,
.remote-ops-detail {
    color: #334155;
    font-size: 14px;
    line-height: 1.5;
    margin: 0;
}
.remote-ops-subtitle {
    max-width: 760px;
}
.remote-ops-hero-meta {
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    min-width: 240px;
    padding: 16px;
}
.remote-ops-refresh,
.remote-ops-age {
    color: #64748B;
    font-size: 12px;
    margin-top: 8px;
}
.remote-ops-summary-grid {
    display: grid;
    gap: 16px;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    margin-bottom: 24px;
}
.remote-ops-card {
    padding: 16px;
}
.remote-ops-card-success {
    border-left: 4px solid #16A34A;
}
.remote-ops-card-warning {
    border-left: 4px solid #D97706;
}
.remote-ops-card-danger {
    border-left: 4px solid #DC2626;
}
.remote-ops-card-neutral {
    border-left: 4px solid #CBD5E1;
}
.remote-ops-value {
    font-size: 24px;
    font-weight: 700;
    line-height: 1.2;
    margin: 8px 0;
}
.remote-ops-mono {
    font-family: JetBrains Mono, SF Mono, monospace;
    word-break: break-all;
}
.remote-ops-section {
    margin-bottom: 24px;
}
.remote-ops-main-grid {
    display: grid;
    gap: 24px;
    grid-template-columns: minmax(0, 1.15fr) minmax(360px, 0.85fr);
}
.remote-ops-section-head {
    align-items: center;
    display: flex;
    gap: 16px;
    justify-content: space-between;
    margin-bottom: 16px;
}
.remote-ops-section-title {
    font-size: 16px;
    font-weight: 700;
    letter-spacing: -0.01em;
    margin: 0;
}
.remote-ops-count {
    color: #64748B;
    font-size: 12px;
    font-weight: 700;
    text-transform: uppercase;
}
.remote-ops-row-list {
    display: grid;
    gap: 8px;
}
.remote-ops-row {
    align-items: flex-start;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    display: flex;
    gap: 16px;
    justify-content: space-between;
    padding: 16px;
}
.remote-ops-stale {
    background: #FEF9C3;
    border-color: #FDE68A;
}
.remote-ops-row-title {
    color: #0F172A;
    font-size: 14px;
    font-weight: 700;
    margin: 0 0 4px 0;
}
.remote-ops-row-actions {
    align-items: flex-end;
    display: flex;
    flex-direction: column;
    gap: 4px;
}
.remote-ops-badge,
.remote-ops-pill {
    border-radius: 999px;
    display: inline-flex;
    font-size: 12px;
    font-weight: 700;
    padding: 4px 8px;
    white-space: nowrap;
}
.remote-ops-badge.success {
    background: #DCFCE7;
    color: #166534;
}
.remote-ops-badge.warning {
    background: #FEF9C3;
    color: #854D0E;
}
.remote-ops-badge.danger {
    background: #FEE2E2;
    color: #991B1B;
}
.remote-ops-badge.neutral,
.remote-ops-pill {
    background: #F1F5F9;
    color: #475569;
}
.remote-ops-pill {
    margin: 8px 8px 0 0;
}
.remote-ops-empty {
    color: #64748B;
    font-size: 14px;
    padding: 16px;
    text-align: center;
}
.remote-ops-empty-state {
    align-items: center;
    display: flex;
    flex-direction: column;
    margin-bottom: 24px;
    padding: 48px 24px;
    text-align: center;
}
.remote-ops-empty-icon {
    align-items: center;
    background: #EFF6FF;
    border-radius: 999px;
    color: #2563EB;
    display: inline-flex;
    font-size: 24px;
    height: 56px;
    justify-content: center;
    margin-bottom: 16px;
    width: 56px;
}
.remote-ops-empty-title {
    margin-bottom: 12px;
}
.remote-ops-empty-copy {
    max-width: 560px;
}
.remote-ops-inline-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    justify-content: center;
    margin-top: 24px;
}
.remote-ops-primary-action,
.remote-ops-secondary-action {
    align-items: center;
    border-radius: 6px;
    display: inline-flex;
    font-size: 14px;
    font-weight: 700;
    justify-content: center;
    min-height: 40px;
    padding: 8px 16px;
    text-decoration: none;
    transition: background-color 0.15s ease, border-color 0.15s ease;
}
.remote-ops-primary-action {
    background: #2563EB;
    border: 1px solid #2563EB;
    color: #FFFFFF;
}
.remote-ops-primary-action:hover {
    background: #1D4ED8;
    border-color: #1D4ED8;
    color: #FFFFFF;
}
.remote-ops-secondary-action {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    color: #334155;
}
.remote-ops-secondary-action:hover {
    background: #F8FAFC;
    border-color: #CBD5E1;
    color: #0F172A;
}
.remote-ops-empty-note {
    margin-top: 16px;
}
.remote-ops-table-wrap {
    overflow-x: auto;
}
.remote-ops-table {
    border-collapse: collapse;
    font-size: 14px;
    width: 100%;
}
.remote-ops-table th {
    background: #F8FAFC;
    color: #64748B;
    font-size: 12px;
    font-weight: 700;
    height: 40px;
    letter-spacing: 0.04em;
    padding: 8px;
    text-align: left;
    text-transform: uppercase;
}
.remote-ops-table td {
    border-top: 1px solid #E2E8F0;
    color: #334155;
    padding: 12px 8px;
    vertical-align: top;
}
@media (max-width: 992px) {
    .remote-ops-hero,
    .remote-ops-main-grid {
        display: block;
    }
    .remote-ops-hero-meta {
        margin-top: 16px;
    }
    .remote-ops-summary-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 640px) {
    .remote-ops-page {
        padding: 16px;
    }
    .remote-ops-summary-grid {
        grid-template-columns: 1fr;
    }
    .remote-ops-row {
        flex-direction: column;
    }
    .remote-ops-empty-state {
        padding: 32px 16px;
    }
}
"""
