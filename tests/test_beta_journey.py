"""Synthetic beta journeys: capture, isolation, failures, redaction, and expiry."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from customs_assistant.core.config import get_config
from customs_assistant.observability.journey import (
    current_context,
    identifier,
    journey_context,
    read_timeline,
)
from customs_assistant.observability.logger import emit_event


@pytest.fixture
def journey_db(monkeypatch, tmp_path):
    config = get_config()
    path = tmp_path / "journey.sqlite"
    monkeypatch.setattr(config, "journey_enabled", True)
    monkeypatch.setattr(config, "observability_enabled", True)
    monkeypatch.setattr(config, "journey_db_path", str(path))
    return path


def test_context_and_failure_survive_redaction_without_customer_content(journey_db):
    from customs_assistant.core.log_safety import log_safe_event

    with journey_context(session_id="owner", job_id="job", correlation_id="action"):
        try:
            raise ValueError("Private Company invoice 12345 EUR secret")
        except ValueError as exc:
            log_safe_event(logging.getLogger("test"), logging.WARNING, "flow.draft_review_failed", error=exc)
    event = read_timeline(str(journey_db), job_id="job")[0]
    assert event["context"]["session_id"] == identifier("owner")
    assert event["context"]["correlation_id"] == identifier("action")
    assert event["diagnostics"]["reason_code"] == "invalid_input"
    assert "test_beta_journey.py" in event["diagnostics"]["stack_frames"]
    assert "Private Company" not in json.dumps(event)
    assert current_context().session_id is None


@pytest.mark.asyncio
async def test_parallel_workers_keep_separate_sessions(journey_db):
    async def worker(owner):
        with journey_context(session_id=owner, job_id=f"job-{owner}"):
            await asyncio.sleep(0)
            emit_event("test.worker.finished")

    await asyncio.gather(worker("a"), worker("b"))
    for owner in ("a", "b"):
        events = read_timeline(str(journey_db), session_id=owner)
        assert len(events) == 1
        assert events[0]["context"]["job_id"] == identifier(f"job-{owner}")


def _app():
    from app.factory import create_app
    from customs_assistant.core.log_safety import log_safe_event

    async def before(session):
        pass

    app, rt = create_app(hdrs=(), before_hook=before, secret_key="synthetic-test-secret")

    @rt("/batch/flow")
    async def get(session):
        from fasthtml.common import Div

        session["flow_job_id"] = "synthetic-job"
        return Div("synthetic")

    @rt("/batch/flow/{job_id}/draft/preview")
    async def post(job_id: str, session):
        log_safe_event(
            logging.getLogger("test"), logging.WARNING, "flow.draft_review_failed", error=ValueError("revision_changed")
        )
        return "handled failure"

    @rt("/health/readiness", methods=["GET"])
    async def health():
        return "ok"

    return app


def test_button_to_http200_rejection_has_same_action_and_session(journey_db):
    client = TestClient(_app())
    page = client.get("/batch/flow")
    assert "journey.js" in page.text
    labels = client.get("/observability/labels")
    assert labels.status_code == 200
    assert "flow.draft_refresh_retry" in labels.text
    assert "set-cookie" not in labels.headers
    action = str(uuid4())
    event = {
        "kind": "click",
        "path": "/batch/flow",
        "target_path": "/batch/flow/synthetic-job/draft/preview",
        "action_id": action,
        "sequence": 1,
        "control": "sensitive arbitrary content",
    }
    captured = client.post("/observability/interaction", json=[event])
    assert captured.status_code == 204
    assert "set-cookie" not in captured.headers  # Never overwrite a concurrent workflow's newer session.
    response = client.post("/batch/flow/synthetic-job/draft/preview", headers={"X-Journey-Action": action})
    assert response.status_code == 200
    events = read_timeline(str(journey_db), job_id="synthetic-job")
    linked = [e for e in events if e["context"]["correlation_id"] == identifier(action)]
    assert {e["event_name"] for e in linked} >= {
        "journey.browser.click",
        "journey.request.started",
        "journey.request.completed",
        "flow.draft_review_failed",
    }
    assert len({e["context"]["session_id"] for e in linked}) == 1
    completed = next(e for e in linked if e["event_name"] == "journey.request.completed")
    assert completed["diagnostics"]["http_status"] == 200
    assert completed["status"] == "failure"
    assert "sensitive arbitrary content" not in json.dumps(events)


def test_capture_rejects_cross_origin_oversize_and_content_fields(journey_db):
    client = TestClient(_app())
    assert client.post("/observability/interaction", json=[]).status_code == 403
    client.get("/batch/flow")
    assert (
        client.post("/observability/interaction", json=[], headers={"Origin": "https://other.invalid"}).status_code
        == 403
    )
    assert client.post("/observability/interaction", content=b"x" * 17000).status_code == 413
    event = {"kind": "click", "path": "/batch/flow", "action_id": str(uuid4()), "sequence": 1, "text": "private"}
    assert client.post("/observability/interaction", json=[event]).status_code == 400
    assert "private" not in json.dumps(read_timeline(str(journey_db)))


def test_health_probes_create_no_session_or_events(journey_db):
    response = TestClient(_app()).get("/health/readiness")
    assert response.status_code == 200
    assert "set-cookie" not in response.headers
    assert not journey_db.exists()


def test_telemetry_store_failure_does_not_break_user_action(journey_db, monkeypatch):
    monkeypatch.setattr(get_config(), "journey_db_path", str(journey_db.parent))
    assert TestClient(_app()).get("/batch/flow").status_code == 200


@pytest.mark.asyncio
async def test_provider_deadline_records_attempt_and_timeout_reason(journey_db, monkeypatch):
    from customs_assistant.core.llm_providers import BaseLLMProvider

    monkeypatch.setattr(get_config(), "llm_timeout_seconds", 0.02)

    async def slow():
        await asyncio.sleep(1)

    with journey_context(session_id="owner", job_id="timeout-job"), pytest.raises(TimeoutError):
        await BaseLLMProvider._call_with_retry(slow)
    events = read_timeline(str(journey_db), job_id="timeout-job")
    call = next(e for e in events if e["event_name"] == "llm.call.completed")
    assert call["diagnostics"]["reason_code"] == "timeout"
    assert call["diagnostics"]["attempt"] == 1
    assert any(e["event_name"] == "llm.attempt.failed" for e in events)


def test_four_day_cap_deletes_active_packet_and_derivatives(tmp_path):
    from app.db.batch_files import BatchFileRepository
    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.retention import BatchRetentionService
    from tests.test_live_batch_011_retention_service import _insert_source

    raw, jobs = BatchFileRepository(tmp_path / "raw.sqlite"), BatchJobRepository(tmp_path / "jobs.sqlite")
    service = BatchRetentionService(raw_repository=raw, job_repository=jobs, ttl_minutes=5760, max_age_minutes=5760)
    start = datetime.now(UTC) - timedelta(days=4)
    file_id = _insert_source(raw, owner_id="owner", accessed_at=start)
    jobs["job"] = BatchJob(job_id="job", owner_id="owner", upload_timestamp=start)
    service.link_owner_packet(owner_id="owner", tenant_id="default", job_id="job")
    raw.touch_owner("owner")
    purges = []
    service.set_artifact_purger(purges.append)
    assert service.cleanup_expired(now=start + timedelta(days=4, seconds=-1)) == 0
    assert service.cleanup_expired(now=start + timedelta(days=4, seconds=1)) == 2
    assert raw.get_for_owner("owner", file_id) is None
    assert jobs.get_scoped("job", owner_id="owner", tenant_id="default") is None
    assert purges and purges[0].file_ids == (file_id,)


def test_diagnostic_history_outlives_document_retention_and_expires(journey_db):
    from customs_assistant.observability.journey import _maintenance

    emit_event("test.retention.old")
    with sqlite3.connect(journey_db) as db:
        db.execute("UPDATE journey_events SET timestamp=?", ((datetime.now(UTC) - timedelta(days=31)).isoformat(),))
    _maintenance.clear()
    emit_event("test.retention.new")
    assert [e["event_name"] for e in read_timeline(str(journey_db))] == ["test.retention.new"]
