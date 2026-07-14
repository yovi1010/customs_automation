"""PII-safe publication of production dependency readiness."""

from __future__ import annotations

from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessMode,
    ProductionReadinessReport,
    StartupComponentStatus,
)
from customs_assistant.observability.health import HealthRegistry, health_registry
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import (
    HealthStatus,
    TelemetrySeverity,
    TelemetryStatus,
)


def publish_production_readiness(
    report: ProductionReadinessReport,
    *,
    previous: ProductionReadinessReport | None = None,
    registry: HealthRegistry = health_registry,
) -> None:
    """Publish a public readiness report to health and transition telemetry.

    Only stable component identifiers, enumerated states, booleans, and counts
    leave the readiness boundary. Diagnostic paths and provider errors are not
    accepted by the public report and cannot reach this publisher.

    Args:
        report: Current content-safe readiness report.
        previous: Previously published report, when one exists.
        registry: Health registry receiving the current probe snapshot.
    """

    previous_statuses = (
        {item.component: item.status for item in previous.components}
        if previous is not None
        else {}
    )
    for item in report.components:
        available = item.status is StartupComponentStatus.AVAILABLE
        registry.record(
            f"dependency.{item.component.value}",
            HealthStatus.OK if available else HealthStatus.DEGRADED,
            message=(
                "Production capability is available."
                if available
                else "Production capability requires reviewer attention."
            ),
            metadata={
                "available": available,
                "required": item.required,
                "row_count": item.row_count,
            },
        )
        if previous_statuses.get(item.component) is not item.status:
            emit_event(
                f"platform.dependency.{item.component.value}.{item.status.value}",
                severity=(
                    TelemetrySeverity.INFO if available else TelemetrySeverity.WARNING
                ),
                status=(
                    TelemetryStatus.SUCCESS if available else TelemetryStatus.HUMAN_REVIEW
                ),
                metadata={
                    "available": available,
                    "required": item.required,
                    "row_count": item.row_count,
                },
            )

    mode_ok = report.mode is ProductionReadinessMode.PRODUCTION_READY
    registry.record(
        "platform.readiness",
        HealthStatus.OK if mode_ok else HealthStatus.DEGRADED,
        message=(
            "Runtime is production-ready."
            if mode_ok
            else "Runtime is available for review with capability restrictions."
        ),
        metadata={
            "production_ready": report.production_ready,
            "review_available": report.review_available,
            "degraded_component_count": len(report.degraded_components),
        },
    )
    if previous is None or previous.mode is not report.mode:
        emit_event(
            f"platform.readiness.{report.mode.value}",
            severity=(
                TelemetrySeverity.INFO if mode_ok else TelemetrySeverity.WARNING
            ),
            status=(
                TelemetryStatus.SUCCESS if mode_ok else TelemetryStatus.HUMAN_REVIEW
            ),
            metadata={
                "production_ready": report.production_ready,
                "review_available": report.review_available,
                "component_count": len(report.components),
                "degraded_component_count": len(report.degraded_components),
            },
        )
