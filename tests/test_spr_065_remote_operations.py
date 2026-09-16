"""Tests for SPR-065 remote operations dashboard and alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.pages.operations.routes import render_operations_dashboard
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.config import get_config, reset_config
from customs_assistant.observability import (
    HealthProbeResult,
    HealthStatus,
    MetricSnapshot,
    build_operations_snapshot,
)


def test_operations_snapshot_derives_queue_health_and_alerts() -> None:
    """Operations snapshots should surface queue depth, stale health, and alert hooks."""

    now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    config = get_config()
    config.observability_queue_depth_warning_threshold = 2
    config.observability_error_rate_warning_threshold = 0.1
    config.observability_stuck_step_seconds = 300
    config.observability_health_stale_seconds = 120
    config.taric_version = "2026-05-22"

    try:
        job = BatchJob(
            job_id="job-remote-ops",
            status=JobStatus.PROCESSING,
            upload_timestamp=now - timedelta(minutes=30),
            last_accessed=now - timedelta(minutes=1),
            total_items=4,
            processed_items=1,
            processing_start_time=now - timedelta(minutes=20),
            items=[
                ProcessedLineItem(
                    line_number=1,
                    description="Line item one",
                    status=ItemStatus.ERROR,
                    error_message="classification failed",
                ),
                ProcessedLineItem(
                    line_number=2,
                    description="Line item two",
                    status=ItemStatus.REQUIRES_INPUT,
                    manual_signoff_required=True,
                ),
            ],
        )
        metrics = MetricSnapshot(
            counters={
                "declaration.step.document_intake.started": 3,
                "declaration.step.document_intake.success": 2,
                "declaration.step.document_intake.failure": 1,
                "declaration.step.classification_workbench.started": 1,
                "declaration.step.classification_workbench.stuck": 1,
            },
            durations_ms={"declaration.step.document_intake.duration": [100.0, 300.0]},
        )
        health = [
            HealthProbeResult(
                name="worker",
                status=HealthStatus.OK,
                checked_at=now - timedelta(seconds=30),
                message="heartbeat received",
            ),
            HealthProbeResult(
                name="content_bundle",
                status=HealthStatus.OK,
                checked_at=now - timedelta(minutes=10),
                message="manifest loaded",
                metadata={"taric_version": "2026-05-22"},
            ),
        ]

        snapshot = build_operations_snapshot(
            [job],
            metrics=metrics,
            health_results=health,
            now=now,
        )
    finally:
        reset_config()

    assert snapshot.summary.queue_depth == 3
    assert snapshot.summary.blocked_declarations == 2
    assert snapshot.summary.error_rate == 0.25
    assert snapshot.summary.content_bundle_version == "2026-05-22"
    assert snapshot.health.overall_status == HealthStatus.DEGRADED
    assert {hook.event_name for hook in snapshot.alert_hooks} >= {
        "declaration.step.failure",
        "declaration.step.stuck",
    }
    alert_titles = {alert.title for alert in snapshot.alerts}
    assert "Queue depth warning" in alert_titles
    assert "Error rate warning" in alert_titles
    assert "Potential stuck declaration job" in alert_titles
    assert "Declaration step failures" in alert_titles
    assert "Stuck declaration steps" in alert_titles
    assert "Stale health probe" in alert_titles


def test_operations_dashboard_renders_remote_ops_sections() -> None:
    """The FastHTML page should expose live jobs, health, telemetry, and hooks."""

    now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    snapshot = build_operations_snapshot(
        [],
        metrics=MetricSnapshot(),
        health_results=[
            HealthProbeResult(
                name="worker",
                status=HealthStatus.OK,
                checked_at=now,
                message="heartbeat received",
            )
        ],
        now=now,
    )

    html = to_xml(render_operations_dashboard(snapshot))

    assert "Remote Operations" in html
    assert "Operations dashboard and alerts" in html
    assert "Queue depth" in html
    assert "Error rate" in html
    assert "Blocked declarations" in html
    assert "Content bundle version" in html
    assert "Stale-data warnings" in html
    assert "Worker health" in html
    assert "Last heartbeat" in html
    assert "Live batch jobs" in html
    assert "Step progress" in html
    assert "Alert hooks" in html
    assert "declaration.step.failure" in html
    assert "declaration.step.stuck" in html
    assert 'hx-trigger="every 5s"' in html


def test_operations_route_requires_auth_and_accepts_owner_session(monkeypatch) -> None:
    """The remote operations route should be gated by owner/admin authentication."""

    monkeypatch.setenv("CUSTOMS_ADMIN_PASSWORD", "ops-secret")
    monkeypatch.setenv("CUSTOMS_SPRINT_PASSWORD", "ops-secret")
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")

    from app.main import app, batch_processor

    monkeypatch.setattr(batch_processor, "jobs", {})

    with TestClient(app) as client:
        denied = client.get("/admin/operations")
        assert denied.status_code == 403

        login = client.post("/sprint/login", data={"password": "ops-secret"})
        assert login.status_code == 200

        allowed = client.get("/admin/operations")
        assert allowed.status_code == 200
        assert "Operations dashboard and alerts" in allowed.text
