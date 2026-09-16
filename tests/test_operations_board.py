"""Tests for the public user-facing operations board."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.operations.routes import render_operations_board
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.observability import (
    HealthProbeResult,
    HealthStatus,
    MetricSnapshot,
    OperationsDashboardSnapshot,
    build_operations_snapshot,
)


def _render_operations_board_html(snapshot: OperationsDashboardSnapshot) -> str:
    """Render the operations board in English for deterministic assertions."""

    set_lang("en")
    html = to_xml(render_operations_board(snapshot))
    set_lang("bg")
    return html


def test_operations_board_shows_empty_state_without_history() -> None:
    """The public operations board should stay empty until work has been recorded."""

    now = datetime(2026, 5, 23, 10, 0, tzinfo=UTC)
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

    html = _render_operations_board_html(snapshot)

    assert "No operational history yet" in html
    assert "This board starts filling as batch reviews and recorded workflow activity accumulate." in html
    assert 'href="/chat"' in html
    assert 'href="/batch"' in html
    assert 'hx-get="/operations/summary"' in html


def test_operations_board_renders_summary_when_activity_exists() -> None:
    """Recorded workflow activity should unlock the live board sections."""

    now = datetime(2026, 5, 23, 10, 0, tzinfo=UTC)
    job = BatchJob(
        job_id="job-public-ops",
        status=JobStatus.PROCESSING,
        upload_timestamp=now - timedelta(minutes=20),
        last_accessed=now - timedelta(minutes=1),
        total_items=3,
        processed_items=1,
        processing_start_time=now - timedelta(minutes=15),
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Line item one",
                status=ItemStatus.REQUIRES_INPUT,
                manual_signoff_required=True,
            )
        ],
    )
    snapshot = build_operations_snapshot([job], metrics=MetricSnapshot(), now=now)

    html = _render_operations_board_html(snapshot)

    assert "Queues, blockers, and workflow activity" in html
    assert "Batch queue" in html
    assert "Blocked items" in html
    assert "Active jobs" in html
    assert "Content version" in html
    assert "Operational alerts" in html
    assert "Recent batch jobs" in html
    assert "Workflow activity" in html
    assert "No operational history yet" not in html


def test_public_operations_board_route_is_accessible(monkeypatch) -> None:
    """Normal users should be able to open the public operations board without owner auth."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")

    from app import main

    monkeypatch.setattr(main.batch_processor, "jobs", {})

    with TestClient(main.app) as client:
        response = client.get("/operations")

    assert response.status_code == 200
    assert 'id="operations-board-content"' in response.text


def test_operations_snapshot_skips_unreadable_jobs_without_deleting_them(tmp_path) -> None:
    """One incompatible saved job must not crash the read-only dashboard."""
    import sqlite3
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor

    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository["good"] = BatchJob(job_id="good")
    repository["old-schema"] = BatchJob(job_id="old-schema")
    with sqlite3.connect(repository.path) as connection:
        connection.execute("UPDATE batch_jobs SET payload=? WHERE job_id=?",
                           ('{"job_id":"old-schema","status":"obsolete"}', "old-schema"))
    processor = BatchProcessor(job_repository=repository)
    snapshots = processor.snapshot_jobs()
    assert [job.job_id for job in snapshots] == ["good"]
    snapshots[0].owner_id = "changed"
    assert repository["good"].owner_id != "changed"
    assert "old-schema" in list(repository)
