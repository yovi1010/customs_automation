"""Integration seams for the public runtime-readiness surface."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from starlette.testclient import TestClient

from customs_assistant.core.config import DeploymentEnvironment
from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessMode,
    ProductionReadinessReport,
    PublicStartupDiagnosticItem,
    StartupComponent,
    StartupComponentStatus,
    StartupDiagnosticSeverity,
)
from customs_assistant.observability.health import HealthRegistry
from customs_assistant.observability.models import HealthStatus


def _degraded_report() -> ProductionReadinessReport:
    component = PublicStartupDiagnosticItem(
        component=StartupComponent.ORIGIN_INDEX,
        status=StartupComponentStatus.MISSING,
        severity=StartupDiagnosticSeverity.BLOCKING,
        required=True,
    )
    return ProductionReadinessReport(
        generated_at=datetime(2026, 7, 14, tzinfo=UTC),
        environment=DeploymentEnvironment.PRODUCTION,
        mode=ProductionReadinessMode.DEGRADED_REVIEW,
        production_ready=False,
        components=(component,),
        degraded_components=(StartupComponent.ORIGIN_INDEX,),
    )


def test_readiness_endpoint_is_no_store_content_safe_and_sessionless(monkeypatch) -> None:
    """The health endpoint must not create a reviewer session or leak internals."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as main

    hook_calls = 0

    async def tracking_session_hook(_session: object) -> None:
        nonlocal hook_calls
        hook_calls += 1

    monkeypatch.setattr(main, "ensure_session_id", tracking_session_hook)
    monkeypatch.setattr(main, "_runtime_readiness_report", _degraded_report())

    client = TestClient(main.app)
    try:
        response = client.get("/health/readiness")
    finally:
        client.close()

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert hook_calls == 0
    assert response.json()["mode"] == "degraded_review"
    assert response.json()["production_ready"] is False
    serialized = response.text.casefold()
    assert '"path"' not in serialized
    assert '"message"' not in serialized
    assert "api_key" not in serialized
    assert main._runtime_readiness_task is None


def test_readiness_endpoint_returns_503_when_no_report_exists(monkeypatch) -> None:
    """Missing report construction must never look production-ready."""

    import app.main as main

    monkeypatch.setattr(main, "_runtime_readiness_report", None)
    response = main.get_runtime_readiness()

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert b'"production_ready":false' in response.body


def test_failed_refresh_marks_last_report_stale_and_health_failing(monkeypatch) -> None:
    """A refresh failure keeps last-checked evidence without leaving it green."""

    import app.main as main

    registry = HealthRegistry()
    monkeypatch.setattr(main, "health_registry", registry)
    monkeypatch.setattr(main, "_runtime_readiness_report", _degraded_report())
    monkeypatch.setattr(
        main,
        "build_production_readiness_sync",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic private path")),
    )

    stale = main._refresh_runtime_readiness()
    assert stale is not None
    assert main._runtime_readiness_report is stale
    assert stale.production_ready is False
    assert stale.freshness.value == "stale"
    aggregate = registry.get("platform.readiness")
    assert aggregate is not None
    assert aggregate.status is HealthStatus.FAILING
    assert aggregate.metadata == {
        "error_class": "RuntimeError",
        "stale_report_available": True,
    }
    assert "synthetic private path" not in aggregate.message
    assert "synthetic private path" not in repr(aggregate.metadata)


def test_batch_page_keeps_readiness_banner_outside_swapped_workflow(monkeypatch) -> None:
    """HTMX workflow swaps must not remove the instance capability warning."""

    import app.main as main

    monkeypatch.setattr(main, "_runtime_readiness_report", _degraded_report())
    client = TestClient(main.app)
    try:
        response = client.get("/batch")
    finally:
        client.close()

    assert response.status_code == 200
    banner_at = response.text.index('id="runtime-readiness-banner"')
    batch_view_at = response.text.index('id="batch-view"')
    assert banner_at < batch_view_at
    assert 'data-readiness-mode="degraded_review"' in response.text


@pytest.mark.asyncio
async def test_readiness_refresh_task_starts_and_stops_cleanly(monkeypatch) -> None:
    """Application lifecycle should own exactly one cancellable refresh task."""

    import app.main as main

    monkeypatch.setattr(main, "batch_retention_service", None)
    monkeypatch.setattr(main, "_recover_pending_batch_jobs", None)
    monkeypatch.setattr(main, "_runtime_readiness_task", None)
    monkeypatch.setattr(main, "_retention_maintenance_task", None)

    await main._startup_batch_runtime()
    task = main._runtime_readiness_task
    assert task is not None
    assert task.done() is False

    await main._shutdown_batch_runtime()
    assert task.cancelled()
    assert main._runtime_readiness_task is None
