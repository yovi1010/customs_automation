"""SET8-009 deterministic runtime-readiness refresh regressions."""

from __future__ import annotations

import gc
import warnings
from datetime import UTC, datetime

import pytest

from customs_assistant.core.config import DeploymentEnvironment
from customs_assistant.core.startup_diagnostics import (
    ProductionReadinessMode,
    ProductionReadinessReport,
    RuntimeReadinessFreshness,
)


def _ready_report(*, checked_at: datetime) -> ProductionReadinessReport:
    """Return a synthetic successful readiness report."""

    return ProductionReadinessReport(
        generated_at=checked_at,
        environment=DeploymentEnvironment.PRODUCTION,
        mode=ProductionReadinessMode.PRODUCTION_READY,
        production_ready=True,
    )


def test_sync_readiness_builder_returns_a_report_without_an_awaitable(monkeypatch) -> None:
    """The synchronous boundary must fully resolve its async builder."""

    from customs_assistant.core import startup_diagnostics

    expected = _ready_report(checked_at=datetime(2026, 7, 17, 8, tzinfo=UTC))

    async def fake_builder(**_kwargs: object) -> ProductionReadinessReport:
        return expected

    monkeypatch.setattr(startup_diagnostics, "build_production_readiness", fake_builder)

    result = startup_diagnostics.build_production_readiness_sync(environment="prod")

    assert result is expected


@pytest.mark.asyncio
async def test_sync_readiness_builder_is_safe_inside_an_async_loop(monkeypatch) -> None:
    """A running event loop must not leak an unawaited readiness coroutine."""

    from customs_assistant.core import startup_diagnostics

    expected = _ready_report(checked_at=datetime(2026, 7, 17, 9, tzinfo=UTC))

    async def fake_builder(**_kwargs: object) -> ProductionReadinessReport:
        return expected

    monkeypatch.setattr(startup_diagnostics, "build_production_readiness", fake_builder)
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        result = startup_diagnostics.build_production_readiness_sync(environment="prod")
        gc.collect()

    assert result is expected
    assert not any("was never awaited" in str(item.message) for item in captured)


@pytest.mark.asyncio
async def test_startup_and_two_refreshes_emit_no_coroutine_warning(monkeypatch) -> None:
    """The application refresh seam remains safe across repeated loop calls."""

    import app.main as main
    from customs_assistant.core import startup_diagnostics

    reports = iter(
        (
            _ready_report(checked_at=datetime(2026, 7, 17, 10, tzinfo=UTC)),
            _ready_report(checked_at=datetime(2026, 7, 17, 11, tzinfo=UTC)),
        )
    )

    async def fake_builder(**_kwargs: object) -> ProductionReadinessReport:
        return next(reports)

    monkeypatch.setattr(startup_diagnostics, "build_production_readiness", fake_builder)
    monkeypatch.setattr(
        main,
        "build_production_readiness_sync",
        startup_diagnostics.build_production_readiness_sync,
    )
    monkeypatch.setattr(main, "_runtime_readiness_report", None)
    monkeypatch.setattr(main, "_runtime_readiness_task", None)
    monkeypatch.setattr(main, "_retention_maintenance_task", None)
    monkeypatch.setattr(main, "_recover_pending_batch_jobs", None)
    monkeypatch.setattr(main, "batch_retention_service", None)
    monkeypatch.setattr(main, "_run_retention_maintenance_once", lambda: None)

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        await main._startup_batch_runtime()
        first = main._refresh_runtime_readiness()
        second = main._refresh_runtime_readiness()
        task = main._runtime_readiness_task
        await main._shutdown_batch_runtime()
        gc.collect()

    assert first is not None
    assert second is not None
    assert second.last_checked_at == datetime(2026, 7, 17, 11, tzinfo=UTC)
    assert task is not None
    assert task.cancelled()
    assert not any("was never awaited" in str(item.message) for item in captured)


def test_refresh_failure_preserves_a_visible_stale_report(monkeypatch) -> None:
    """The last good report remains visible but can no longer look green."""

    import app.main as main

    checked_at = datetime(2026, 7, 17, 12, tzinfo=UTC)
    previous = _ready_report(checked_at=checked_at)
    monkeypatch.setattr(main, "_runtime_readiness_report", previous)
    monkeypatch.setattr(
        main,
        "build_production_readiness_sync",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("private fixture detail")),
    )

    stale = main._refresh_runtime_readiness()

    assert stale is not None
    assert stale.freshness is RuntimeReadinessFreshness.STALE
    assert stale.last_checked_at == checked_at
    assert stale.refresh_failed_at is not None
    assert stale.refresh_error_class == "RuntimeError"
    assert stale.mode is ProductionReadinessMode.DEGRADED_REVIEW
    assert stale.production_ready is False
    assert "private fixture detail" not in stale.model_dump_json()
