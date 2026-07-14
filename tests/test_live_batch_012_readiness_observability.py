"""Tests for PII-safe production-readiness publication."""

from __future__ import annotations

from customs_assistant.core.config import DeploymentEnvironment
from customs_assistant.core.startup_diagnostics import (
    PRODUCTION_READINESS_COMPONENTS,
    ProductionReadinessMode,
    ProductionReadinessReport,
    PublicStartupDiagnosticItem,
    StartupComponent,
    StartupComponentStatus,
    StartupDiagnosticSeverity,
)
from customs_assistant.observability.health import HealthRegistry
from customs_assistant.observability.models import HealthStatus
from customs_assistant.observability.readiness import publish_production_readiness


def _report(
    *,
    mode: ProductionReadinessMode,
    status: StartupComponentStatus,
) -> ProductionReadinessReport:
    component = PublicStartupDiagnosticItem(
        component=StartupComponent.PRODUCT_MASTER,
        status=status,
        severity=(
            StartupDiagnosticSeverity.OPTIONAL
            if status is StartupComponentStatus.AVAILABLE
            else StartupDiagnosticSeverity.BLOCKING
        ),
        required=True,
        version="safe-version",
        row_count=17,
    )
    degraded = () if status is StartupComponentStatus.AVAILABLE else (component.component,)
    return ProductionReadinessReport(
        environment=DeploymentEnvironment.PRODUCTION,
        mode=mode,
        production_ready=mode is ProductionReadinessMode.PRODUCTION_READY,
        components=(component,),
        degraded_components=degraded,
    )


def test_readiness_publication_records_safe_component_and_aggregate(monkeypatch) -> None:
    """Health and telemetry should contain fixed metadata, never raw diagnostics."""

    events: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        "customs_assistant.observability.readiness.emit_event",
        lambda event_name, **kwargs: events.append((event_name, kwargs)),
    )
    registry = HealthRegistry()
    report = _report(
        mode=ProductionReadinessMode.DEGRADED_REVIEW,
        status=StartupComponentStatus.ERROR,
    )

    publish_production_readiness(report, registry=registry)

    dependency = registry.get("dependency.product_master")
    aggregate = registry.get("platform.readiness")
    assert dependency is not None
    assert dependency.status is HealthStatus.DEGRADED
    assert dependency.message == "Production capability requires reviewer attention."
    assert dependency.metadata == {"available": False, "required": True, "row_count": 17}
    assert aggregate is not None
    assert aggregate.status is HealthStatus.DEGRADED
    assert [name for name, _ in events] == [
        "platform.dependency.product_master.error",
        "platform.readiness.degraded_review",
    ]
    serialized = repr((registry.snapshot(), events))
    assert "safe-version" not in serialized
    assert "path" not in serialized.casefold()
    assert "provider error" not in serialized.casefold()


def test_readiness_publication_emits_transitions_only(monkeypatch) -> None:
    """Unchanged refreshes should update freshness without repeating telemetry."""

    events: list[str] = []
    monkeypatch.setattr(
        "customs_assistant.observability.readiness.emit_event",
        lambda event_name, **_kwargs: events.append(event_name),
    )
    registry = HealthRegistry()
    report = _report(
        mode=ProductionReadinessMode.PRODUCTION_READY,
        status=StartupComponentStatus.AVAILABLE,
    )

    publish_production_readiness(report, registry=registry)
    checked_at = registry.get("dependency.product_master").checked_at  # type: ignore[union-attr]
    events.clear()
    publish_production_readiness(report, previous=report, registry=registry)

    assert events == []
    refreshed_at = registry.get("dependency.product_master").checked_at  # type: ignore[union-attr]
    assert refreshed_at >= checked_at


def test_readiness_publication_reports_all_six_capabilities(monkeypatch) -> None:
    """Operations health should receive exactly six dependencies plus aggregate."""

    monkeypatch.setattr(
        "customs_assistant.observability.readiness.emit_event",
        lambda _event_name, **_kwargs: None,
    )
    components = tuple(
        PublicStartupDiagnosticItem(
            component=component,
            status=StartupComponentStatus.AVAILABLE,
            severity=StartupDiagnosticSeverity.OPTIONAL,
            required=True,
        )
        for component in PRODUCTION_READINESS_COMPONENTS
    )
    report = ProductionReadinessReport(
        environment=DeploymentEnvironment.PRODUCTION,
        mode=ProductionReadinessMode.PRODUCTION_READY,
        production_ready=True,
        components=components,
    )
    registry = HealthRegistry()

    publish_production_readiness(report, registry=registry)

    assert {result.name for result in registry.snapshot()} == {
        "dependency.product_master",
        "dependency.origin_index",
        "dependency.ocr",
        "dependency.llm",
        "dependency.taric_content",
        "dependency.schema_release",
        "platform.readiness",
    }
