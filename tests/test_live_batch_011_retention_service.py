"""LIVE-BATCH-011 coordinated source/job/cache retention tests."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from starlette.testclient import TestClient

from app.db.batch_files import BatchFileDeletionReason, BatchFileRepository
from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.ocr_artifacts import (
    OcrArtifactStore,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.batch.orchestration import (
    BatchJobDeletionReason,
    BatchJobRepository,
    DurableStageOrchestrator,
    UnreadableBatchJobError,
)
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.retention import (
    BatchRetentionService,
    RetentionArtifactPurgeRequest,
    RetentionWorkCancellationRequest,
)

if TYPE_CHECKING:
    from pathlib import Path

SOURCE_BYTES = b"synthetic customs packet source"
SOURCE_SHA256 = hashlib.sha256(SOURCE_BYTES).hexdigest()


def _insert_source(
    repository: BatchFileRepository,
    *,
    owner_id: str,
    accessed_at: datetime,
) -> int:
    row = repository.insert(
        filename="synthetic.pdf",
        content=SOURCE_BYTES,
        is_primary=True,
        session_id=owner_id,
        tenant_id="default",
        checksum_sha256=SOURCE_SHA256,
        source_type="invoice",
        upload_actor="synthetic",
        intake_job_id="intake",
        evidence_id=f"evidence-{owner_id}",
        mime_type="application/pdf",
        size_bytes=len(SOURCE_BYTES),
        storage_uri="",
        immutable_lineage_json="{}",
        review_state_json="",
        created_at=accessed_at,
        last_accessed_at=accessed_at,
    )
    return int(row["id"])


def _service(
    tmp_path: Path,
) -> tuple[BatchRetentionService, BatchFileRepository, BatchJobRepository]:
    raw = BatchFileRepository(tmp_path / "raw.sqlite")
    jobs = BatchJobRepository(tmp_path / "jobs.sqlite")
    return (
        BatchRetentionService(
            raw_repository=raw,
            job_repository=jobs,
            ttl_minutes=120,
        ),
        raw,
        jobs,
    )


def test_expiry_deletes_source_runtime_cache_filesystem_artifact_and_job_artifacts_together(
    tmp_path: Path,
) -> None:
    """One expiry operation removes every local representation of a packet."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice", last_accessed=old)
    DurableStageOrchestrator(jobs).enqueue("job-1", "extract", {"synthetic": True})
    service.link_owner_packet(owner_id="alice", tenant_id="default", job_id="job-1")
    raw.touch_owner("alice", accessed_at=old)

    store = OcrArtifactStore(tmp_path / "ocr-artifacts")
    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact(
            document_id="opaque-document",
            provider="synthetic",
            source="test",
            normalized_text="synthetic extracted text",
        ),
        source_content=SOURCE_BYTES,
        run_id="retention-test",
    )
    store.save(artifact)
    runtime_cache = {file_id: "synthetic extracted text"}
    purge_requests: list[RetentionArtifactPurgeRequest] = []

    def purge(request: RetentionArtifactPurgeRequest) -> None:
        purge_requests.append(request)
        for cached_file_id in request.file_ids:
            runtime_cache.pop(cached_file_id, None)
        for checksum in request.source_sha256:
            store.delete_by_source_sha256(checksum)

    service.set_artifact_purger(purge)
    assert service.cleanup_expired(now=datetime.now(UTC)) == 2

    assert raw.get_for_owner("alice", file_id) is None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is None
    assert runtime_cache == {}
    assert not (store.root / f"{artifact.artifact_id}.json").exists()
    assert purge_requests[0].file_ids == (file_id,)
    assert purge_requests[0].source_sha256 == (SOURCE_SHA256,)
    with sqlite3.connect(jobs.path) as connection:
        assert connection.execute("SELECT count(*) FROM stages").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 0
        assert connection.execute(
            "SELECT reason FROM deletion_audit WHERE job_id='job-1'"
        ).fetchone()[0] == "retention_expired"
    assert raw.deletion_tombstones()[0].reason.value == "retention_expired"


def test_job_legal_hold_retains_entire_linked_packet_and_all_derivatives(
    tmp_path: Path,
) -> None:
    """A durable job hold conservatively retains linked raw and cache state."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["held"] = BatchJob(
        job_id="held",
        owner_id="alice",
        last_accessed=old,
        legal_hold=True,
    )
    service.link_owner_packet(owner_id="alice", tenant_id="default", job_id="held")
    raw.touch_owner("alice", accessed_at=old)
    purges: list[RetentionArtifactPurgeRequest] = []
    service.set_artifact_purger(purges.append)

    assert service.cleanup_expired(now=datetime.now(UTC)) == 0
    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.retained_for_protection is True
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("held", owner_id="alice", tenant_id="default") is not None
    assert purges == []


def test_cleanup_expired_skips_unreadable_job_payloads(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Schema-incompatible stored jobs must not crash retention or hide readable jobs."""

    service, raw, jobs = _service(tmp_path)
    jobs["good"] = BatchJob(job_id="good", owner_id="alice")
    jobs["stale-schema"] = BatchJob(job_id="stale-schema", owner_id="alice")
    with sqlite3.connect(jobs.path) as connection:
        connection.execute(
            "UPDATE batch_jobs SET payload=? WHERE job_id='stale-schema'",
            ('{"job_id":"stale-schema","status":"not-a-real-status"}',),
        )
        connection.commit()

    with caplog.at_level("WARNING"):
        with pytest.raises(UnreadableBatchJobError):
            jobs["stale-schema"]
        assert jobs.try_get("stale-schema") is None
        assert jobs.get_scoped("stale-schema", owner_id="alice", tenant_id="default") is None
        assert service.cleanup_expired(now=datetime.now(UTC)) == 0
    assert "Persisted batch job is unreadable" not in caplog.text
    assert jobs.get_scoped("good", owner_id="alice", tenant_id="default") is not None


def test_owner_deletion_is_scoped_and_idempotent_across_both_repositories(
    tmp_path: Path,
) -> None:
    """Owner deletion removes only one packet and emits one coordinated purge."""

    service, raw, jobs = _service(tmp_path)
    now = datetime.now(UTC)
    alice_file = _insert_source(raw, owner_id="alice", accessed_at=now)
    bob_file = _insert_source(raw, owner_id="bob", accessed_at=now)
    jobs["alice-job"] = BatchJob(job_id="alice-job", owner_id="alice")
    jobs["bob-job"] = BatchJob(job_id="bob-job", owner_id="bob")
    service.link_owner_packet(owner_id="alice", tenant_id="default", job_id="alice-job")
    service.link_owner_packet(owner_id="bob", tenant_id="default", job_id="bob-job")
    purges: list[RetentionArtifactPurgeRequest] = []
    service.set_artifact_purger(purges.append)

    first = service.clear_owner(owner_id="alice", tenant_id="default")
    second = service.clear_owner(owner_id="alice", tenant_id="default")

    assert first.deleted_file_ids == (alice_file,)
    assert first.deleted_job_ids == ("alice-job",)
    assert second.deleted_count == 0
    assert raw.get_for_owner("bob", bob_file) is not None
    assert jobs.get_scoped("bob-job", owner_id="bob", tenant_id="default") is not None
    assert len(purges) == 1
    assert purges[0].clear_owner_scope is True


def test_owner_deletion_clears_raw_links_to_already_deleted_jobs(
    tmp_path: Path,
) -> None:
    """Stale tombstoned job links must not trap New Session behind a 503."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(
        raw,
        owner_id="alice",
        accessed_at=datetime.now(UTC),
    )
    jobs["live-job"] = BatchJob(job_id="live-job", owner_id="alice")
    jobs["deleted-job"] = BatchJob(job_id="deleted-job", owner_id="alice")
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="live-job",
        file_ids=(file_id,),
    )
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="deleted-job",
        file_ids=(file_id,),
    )
    jobs.delete_job(
        "deleted-job",
        reason=BatchJobDeletionReason.OWNER_REQUEST,
    )

    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.work_pending is False
    assert result.deleted_file_ids == (file_id,)
    assert result.deleted_job_ids == ("deleted-job", "live-job")
    assert raw.get_for_owner("alice", file_id) is None
    assert raw.linked_job_ids("alice", file_id, tenant_id="default") == ()
    assert jobs.get_scoped("live-job", owner_id="alice", tenant_id="default") is None


def test_session_clear_route_does_not_delete_retained_owner_data(monkeypatch) -> None:
    """Starting a new session must not invoke owner-record deletion."""

    import app.main as app_main

    calls: list[tuple[str, str]] = []

    class FakeRetentionService:
        def clear_owner(self, *, owner_id: str, tenant_id: str) -> SimpleNamespace:
            calls.append((owner_id, tenant_id))
            return SimpleNamespace(deleted_count=0)

    class FakeMessages:
        def insert(self, **_values: object) -> None:
            return None

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner_id: [])
    monkeypatch.setattr(app_main, "safe_delete", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(app_main, "messages", FakeMessages())
    monkeypatch.setattr(
        app_main,
        "assistant",
        SimpleNamespace(clear_session=lambda _owner_id: None),
    )

    with TestClient(app_main.app) as client:
        response = client.post("/session/clear", follow_redirects=False)

    assert response.status_code == 303
    assert calls == []


def test_new_session_rotates_owner_without_deleting_retained_records(monkeypatch) -> None:
    """New Session must detach from protected history instead of deleting it."""

    import app.main as app_main

    old_session_ids: list[str] = []
    cleared_runtime: list[str] = []
    cleared_assistant: list[str] = []
    inserted: list[dict[str, object]] = []

    class FailingRetentionService:
        def clear_owner(self, *, owner_id: str, tenant_id: str) -> SimpleNamespace:
            pytest.fail(
                f"New Session attempted destructive retention cleanup for {tenant_id}/{owner_id}"
            )

    class FakeMessages:
        def insert(self, **values: object) -> None:
            inserted.append(values)

    def capture_old_session(owner_id: str) -> list[object]:
        old_session_ids.append(owner_id)
        return []

    monkeypatch.setattr(app_main, "batch_retention_service", FailingRetentionService())
    monkeypatch.setattr(app_main, "get_session_batch_files", capture_old_session)
    monkeypatch.setattr(app_main, "_clear_session_ocr_cache", cleared_runtime.append)
    monkeypatch.setattr(
        app_main.batch_processor,
        "clear_owner_jobs",
        lambda **_kwargs: pytest.fail("New Session deleted durable batch jobs"),
    )
    monkeypatch.setattr(
        app_main,
        "safe_delete",
        lambda *_args, **_kwargs: pytest.fail("New Session deleted retained state"),
    )
    monkeypatch.setattr(app_main, "messages", FakeMessages())
    monkeypatch.setattr(
        app_main,
        "assistant",
        SimpleNamespace(clear_session=cleared_assistant.append),
    )

    with TestClient(app_main.app) as client:
        response = client.post(
            "/session/clear",
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/"
    assert len(old_session_ids) == 1
    assert cleared_runtime == old_session_ids
    assert cleared_assistant == old_session_ids
    assert len(inserted) == 1
    assert inserted[0]["session_id"] != old_session_ids[0]


def test_session_clear_forces_htmx_navigation_and_clears_runtime_state(monkeypatch) -> None:
    """New Session should navigate and discard browser-addressable OCR state."""

    import app.main as app_main

    cleared_runtime: list[str] = []
    cleared_jobs: list[tuple[str, str]] = []

    class FakeRetentionService:
        def clear_owner(self, *, owner_id: str, tenant_id: str) -> SimpleNamespace:
            return SimpleNamespace(deleted_count=1)

    class FakeMessages:
        def insert(self, **_values: object) -> None:
            return None

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner_id: [])
    monkeypatch.setattr(app_main, "_clear_session_ocr_cache", cleared_runtime.append)
    monkeypatch.setattr(
        app_main.batch_processor,
        "clear_owner_jobs",
        lambda *, owner_id, tenant_id: cleared_jobs.append((owner_id, tenant_id)),
    )
    monkeypatch.setattr(app_main, "safe_delete", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(app_main, "messages", FakeMessages())
    monkeypatch.setattr(
        app_main,
        "assistant",
        SimpleNamespace(clear_session=lambda _owner_id: None),
    )

    with TestClient(app_main.app) as client:
        response = client.post(
            "/session/clear",
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/"
    assert len(cleared_runtime) == 1
    assert cleared_jobs == []


def test_session_clear_does_not_wait_for_retention(monkeypatch) -> None:
    """New Session should return without entering the retention deletion path."""

    import app.main as app_main

    runtime_loop: list[asyncio.AbstractEventLoop] = []
    retention_ran_off_loop: list[bool] = []
    worker_unwound: list[bool] = []

    def capture_runtime_loop(_owner_id: str) -> list[object]:
        runtime_loop.append(asyncio.get_running_loop())
        return []

    class FakeRetentionService:
        def clear_owner(self, *, owner_id: str, tenant_id: str) -> SimpleNamespace:
            del owner_id, tenant_id
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                retention_ran_off_loop.append(True)
            else:
                retention_ran_off_loop.append(False)

            async def unwind_worker() -> None:
                worker_unwound.append(True)

            future = asyncio.run_coroutine_threadsafe(
                unwind_worker(),
                runtime_loop[0],
            )
            try:
                future.result(timeout=0.5)
            except TimeoutError:
                work_pending = True
            else:
                work_pending = False
            return SimpleNamespace(
                deleted_count=1,
                work_pending=work_pending,
                purge_pending=False,
            )

    class FakeMessages:
        def insert(self, **_values: object) -> None:
            return None

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())
    monkeypatch.setattr(app_main, "get_session_batch_files", capture_runtime_loop)
    monkeypatch.setattr(app_main, "_clear_session_ocr_cache", lambda _owner_id: None)
    monkeypatch.setattr(
        app_main.batch_processor,
        "clear_owner_jobs",
        lambda *, owner_id, tenant_id: 0,
    )
    monkeypatch.setattr(app_main, "safe_delete", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(app_main, "messages", FakeMessages())
    monkeypatch.setattr(
        app_main,
        "assistant",
        SimpleNamespace(clear_session=lambda _owner_id: None),
    )

    with TestClient(app_main.app) as client:
        response = client.post(
            "/session/clear",
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/"
    assert retention_ran_off_loop == []
    assert worker_unwound == []


def test_failed_derivative_purge_is_durable_and_retryable(tmp_path: Path) -> None:
    """A callback failure must not lose the hashes required for a later purge."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    attempts = 0

    def failing_purge(_request: RetentionArtifactPurgeRequest) -> None:
        nonlocal attempts
        attempts += 1
        raise OSError("synthetic purge failure")

    service.set_artifact_purger(failing_purge)
    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.purge_pending is True
    assert raw.get_for_owner("alice", file_id) is None
    pending = raw.pending_purges(owner_id="alice", tenant_id="default")
    assert len(pending) == 1
    assert pending[0].source_sha256 == (SOURCE_SHA256,)
    assert pending[0].attempt_count == 1
    completed: list[RetentionArtifactPurgeRequest] = []
    service.set_artifact_purger(completed.append)
    assert raw.pending_purges(owner_id="alice", tenant_id="default") == ()
    assert completed[0].file_ids == (file_id,)
    assert attempts == 1


def test_interrupted_cross_store_deletion_is_drained_on_service_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash after job deletion leaves durable raw-root work for startup retry."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    original_delete = raw.delete_files_for_owner
    failed_once = False

    def fail_between_roots(*args: object, **kwargs: object) -> int:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError("synthetic interruption between retention roots")
        return original_delete(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(raw, "delete_files_for_owner", fail_between_roots)
    with pytest.raises(OSError, match="synthetic interruption"):
        service.clear_owner(owner_id="alice", tenant_id="default")

    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is None
    assert raw.get_for_owner("alice", file_id) is not None
    pending = raw.pending_deletion_intents(owner_id="alice", tenant_id="default")
    assert len(pending) == 1
    assert pending[0].file_ids == (file_id,)
    assert pending[0].job_ids == ("job-1",)
    assert pending[0].attempt_count == 1

    monkeypatch.setattr(raw, "delete_files_for_owner", original_delete)
    restarted = BatchRetentionService(
        raw_repository=BatchFileRepository(raw.path),
        job_repository=BatchJobRepository(jobs.path),
        ttl_minutes=120,
    )

    assert restarted.raw_repository.pending_deletion_intents() == ()
    assert restarted.raw_repository.retention_inventory(owner_id="alice") == ()
    assert restarted.job_repository.pending_deletion_intent_ids() == ()


def test_prepared_deletion_rejects_cross_process_holds_approvals_saves_and_links(
    tmp_path: Path,
) -> None:
    """Durable DB guards close mutation races after both roots are prepared."""

    _service_instance, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    assert raw.link_to_job("alice", file_id, "job-1")
    raw.prepare_deletion_intent(
        "intent-1",
        owner_id="alice",
        tenant_id="default",
        file_ids=(file_id,),
        job_ids=("job-1",),
        reason=BatchFileDeletionReason.OWNER_REQUEST,
    )
    jobs.prepare_deletion_intent(
        "intent-1",
        owner_id="alice",
        tenant_id="default",
        job_ids=("job-1",),
        reason=BatchJobDeletionReason.OWNER_REQUEST,
    )
    concurrent_raw = BatchFileRepository(raw.path)
    concurrent_jobs = BatchJobRepository(jobs.path)

    with pytest.raises(ValueError, match="deletion is already prepared"):
        concurrent_raw.set_legal_hold_for_owner(
            "alice",
            file_id,
            legal_hold=True,
        )
    with pytest.raises(sqlite3.IntegrityError, match="deletion is already prepared"):
        concurrent_raw.link_to_job("alice", file_id, "late-job")
    with pytest.raises(sqlite3.IntegrityError, match="deletion is already prepared"):
        _insert_source(
            concurrent_raw,
            owner_id="alice",
            accessed_at=datetime.now(UTC),
        )
    with pytest.raises(ValueError, match="deletion is already prepared"):
        concurrent_jobs.save(BatchJob(job_id="job-1", owner_id="alice"))
    with pytest.raises(ValueError, match="deletion is already prepared"):
        concurrent_jobs.save(BatchJob(job_id="late-job", owner_id="alice"))
    with pytest.raises(sqlite3.IntegrityError, match="deletion is already prepared"):
        concurrent_jobs.record_audit(
            "late-approval",
            "job-1",
            {"approved": True},
            approved=True,
        )


def test_approval_winning_between_prepare_roots_aborts_deletion(tmp_path: Path) -> None:
    """A protection committed before job prepare wins and releases raw guards."""

    _service_instance, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    assert raw.link_to_job("alice", file_id, "job-1")
    raw.prepare_deletion_intent(
        "prepare-window",
        owner_id="alice",
        tenant_id="default",
        file_ids=(file_id,),
        job_ids=("job-1",),
        reason=BatchFileDeletionReason.OWNER_REQUEST,
    )
    jobs.record_audit(
        "approval-wins",
        "job-1",
        {"approved": True},
        approved=True,
    )

    BatchRetentionService(
        raw_repository=BatchFileRepository(raw.path),
        job_repository=BatchJobRepository(jobs.path),
        ttl_minutes=120,
    )

    assert raw.pending_deletion_intents() == ()
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is not None
    assert raw.set_legal_hold_for_owner("alice", file_id, legal_hold=True)


def test_expiry_revalidates_fresh_access_after_component_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second repository touch wins before raw expiry prepare."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    fresh = datetime.now(UTC)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice", last_accessed=old)
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    raw.touch_files_for_owner("alice", (file_id,), accessed_at=old)
    concurrent_raw = BatchFileRepository(raw.path)
    concurrent_jobs = BatchJobRepository(jobs.path)
    original_components = service._components
    touched = False
    cancellations: list[RetentionWorkCancellationRequest] = []
    service.set_work_canceller(cancellations.append)

    def snapshot_then_touch(*args: object, **kwargs: object) -> object:
        nonlocal touched
        components = original_components(*args, **kwargs)  # type: ignore[arg-type]
        if not touched:
            touched = True
            assert concurrent_raw.touch_files_for_owner(
                "alice",
                (file_id,),
                accessed_at=fresh,
            ) == 1
            assert concurrent_jobs.touch_scoped(
                "job-1",
                owner_id="alice",
                tenant_id="default",
                accessed_at=fresh,
            ) is not None
        return components

    monkeypatch.setattr(service, "_components", snapshot_then_touch)

    assert service.cleanup_expired(now=fresh) == 0
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is not None
    assert raw.pending_deletion_intents() == ()
    assert cancellations == []


def test_expiry_revalidates_job_touch_between_prepare_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job touch committed after raw prepare aborts the coordinated expiry."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    fresh = datetime.now(UTC)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice", last_accessed=old)
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    raw.touch_files_for_owner("alice", (file_id,), accessed_at=old)
    concurrent_jobs = BatchJobRepository(jobs.path)
    original_prepare = raw.prepare_deletion_intent
    touched = False

    def prepare_then_touch(*args: object, **kwargs: object) -> object:
        nonlocal touched
        intent = original_prepare(*args, **kwargs)  # type: ignore[arg-type]
        if not touched:
            touched = True
            assert concurrent_jobs.touch_scoped(
                "job-1",
                owner_id="alice",
                tenant_id="default",
                accessed_at=fresh,
            ) is not None
        return intent

    monkeypatch.setattr(raw, "prepare_deletion_intent", prepare_then_touch)

    assert service.cleanup_expired(now=fresh) == 0
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is not None
    assert raw.pending_deletion_intents() == ()


def test_expiry_prepares_both_roots_before_cancellation_and_aborts_on_timeout(
    tmp_path: Path,
) -> None:
    """A cancellation timeout releases prepared guards without deleting roots."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    now = datetime.now(UTC)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice", last_accessed=old)
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    raw.touch_files_for_owner("alice", (file_id,), accessed_at=old)
    cancellation_calls = 0

    def fail_to_unwind(_request: RetentionWorkCancellationRequest) -> None:
        nonlocal cancellation_calls
        cancellation_calls += 1
        pending_raw = raw.pending_deletion_intents(
            owner_id="alice",
            tenant_id="default",
        )
        assert len(pending_raw) == 1
        assert pending_raw[0].file_ids == (file_id,)
        assert pending_raw[0].job_ids == ("job-1",)
        assert jobs.pending_deletion_intent_ids() == (pending_raw[0].intent_id,)
        raise TimeoutError("synthetic worker did not unwind")

    service.set_work_canceller(fail_to_unwind)

    assert service.cleanup_expired(now=now) == 0
    assert cancellation_calls == 1
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is not None
    assert raw.pending_deletion_intents() == ()
    assert jobs.pending_deletion_intent_ids() == ()
    assert raw.set_legal_hold_for_owner("alice", file_id, legal_hold=True)


def test_reservation_link_race_compensates_job_under_owner_prepare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cross-process deletion appearing before link cannot orphan a job."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )
    concurrent_raw = BatchFileRepository(raw.path)
    concurrent_jobs = BatchJobRepository(jobs.path)
    original_link = service.link_owner_packet

    def prepare_owner_deletion_then_link(**kwargs: object) -> int:
        concurrent_raw.prepare_deletion_intent(
            "link-race",
            owner_id="alice",
            tenant_id="default",
            file_ids=(file_id,),
            job_ids=(),
            reason=BatchFileDeletionReason.OWNER_REQUEST,
        )
        concurrent_jobs.prepare_deletion_intent(
            "link-race",
            owner_id="alice",
            tenant_id="default",
            job_ids=(),
            reason=BatchJobDeletionReason.OWNER_REQUEST,
        )
        return original_link(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "link_owner_packet", prepare_owner_deletion_then_link)

    with pytest.raises(sqlite3.IntegrityError, match="deletion is already prepared"):
        processor.reserve_job(
            owner_id="alice",
            tenant_id="default",
            intake_idempotency_key="cross-process-link-race",
            packet_input_hash="f" * 64,
            source_file_ids=(file_id,),
        )

    assert list(jobs) == []
    assert raw.linked_job_ids("alice", file_id) == ()
    assert raw.abort_deletion_intent("link-race")
    assert jobs.abort_deletion_intent("link-race")


def test_worker_cancellation_is_registered_before_thread_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retention sees a worker synchronously before the background thread runs."""

    import customs_assistant.batch.processor as processor_module

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )
    reservation = processor.reserve_job(
        owner_id="alice",
        tenant_id="default",
        intake_idempotency_key="sync-worker-registration",
        packet_input_hash="e" * 64,
        source_file_ids=(file_id,),
    )
    captured: list[tuple[object, ...]] = []

    class BarrierThread:
        def __init__(
            self,
            *,
            target: object,
            args: tuple[object, ...],
            daemon: bool,
        ) -> None:
            assert target
            assert daemon is True
            captured.append(args)

        def start(self) -> None:
            assert processor.owner_work_active(
                owner_id="alice",
                tenant_id="default",
                job_ids=(reservation.job_id,),
            )

    monkeypatch.setattr(processor_module.threading, "Thread", BarrierThread)
    invoice = UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"x")

    assert processor.start_reserved_job(reservation.job_id, invoice) is True
    assert processor.start_reserved_job(reservation.job_id, invoice) is False
    assert len(captured) == 1
    assert captured[0] == (reservation.job_id, invoice)
    cancellation = processor._active_job_cancellations[reservation.job_id][2]
    assert isinstance(cancellation, threading.Event)
    processor._unregister_job_cancellation(reservation.job_id, cancellation)


def test_direct_submit_holds_retention_coordination_through_worker_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deletion cannot enter the reserve-to-start boundary of direct submit."""

    import customs_assistant.batch.processor as processor_module

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )
    reserved = threading.Event()
    deletion_started = threading.Event()
    deletion_finished = threading.Event()
    cancellation_saw_worker = False
    deletion_results: list[object] = []
    original_reserve = processor.reserve_job

    def cancel_after_start(request: RetentionWorkCancellationRequest) -> None:
        nonlocal cancellation_saw_worker
        cancellation_saw_worker = processor.owner_work_active(
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
            job_ids=request.job_ids,
        )
        raise TimeoutError("synthetic worker remains active")

    def delete_owner() -> None:
        assert reserved.wait(timeout=2)
        deletion_started.set()
        deletion_results.append(
            service.clear_owner(owner_id="alice", tenant_id="default")
        )
        deletion_finished.set()

    deletion_worker = threading.Thread(target=delete_owner)
    deletion_worker.start()

    def reserve_with_barrier(*args: object, **kwargs: object) -> object:
        result = original_reserve(*args, **kwargs)  # type: ignore[arg-type]
        reserved.set()
        assert deletion_started.wait(timeout=2)
        time.sleep(0.05)
        assert not deletion_finished.is_set()
        return result

    class BarrierThread:
        def __init__(
            self,
            *,
            target: object,
            args: tuple[object, ...],
            daemon: bool,
        ) -> None:
            assert target
            assert args
            assert daemon is True

        def start(self) -> None:
            return None

    service.set_work_canceller(cancel_after_start)
    monkeypatch.setattr(processor, "reserve_job", reserve_with_barrier)
    monkeypatch.setattr(processor_module.threading, "Thread", BarrierThread)
    invoice = UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"x")

    job_id = processor.submit_job(
        invoice,
        owner_id="alice",
        tenant_id="default",
        source_file_ids=(file_id,),
    )
    assert deletion_finished.wait(timeout=2)
    deletion_worker.join(timeout=2)

    assert cancellation_saw_worker is True
    assert len(deletion_results) == 1
    result = deletion_results[0]
    assert result.work_pending is True
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped(job_id, owner_id="alice", tenant_id="default") is not None
    cancellation = processor._active_job_cancellations[job_id][2]
    processor._unregister_job_cancellation(job_id, cancellation)


def test_owner_delete_revalidates_link_topology_before_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cross-process job link after snapshot prevents stale-component deletion."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    concurrent_raw = BatchFileRepository(raw.path)
    concurrent_jobs = BatchJobRepository(jobs.path)
    original_components = service._components
    injected = False
    cancellations: list[RetentionWorkCancellationRequest] = []
    service.set_work_canceller(cancellations.append)

    def snapshot_then_link(*args: object, **kwargs: object) -> object:
        nonlocal injected
        components = original_components(*args, **kwargs)  # type: ignore[arg-type]
        if not injected:
            injected = True
            concurrent_jobs.save(BatchJob(job_id="late-job", owner_id="alice"))
            assert concurrent_raw.link_to_job("alice", file_id, "late-job")
        return components

    monkeypatch.setattr(service, "_components", snapshot_then_link)

    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.deleted_count == 0
    assert result.work_pending is True
    assert cancellations == []
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("late-job", owner_id="alice", tenant_id="default") is not None
    assert raw.linked_job_ids("alice", file_id) == ("late-job",)


def test_missing_protected_job_reference_fails_closed(tmp_path: Path) -> None:
    """A mirrored protected reference is retained when its job cannot be resolved."""

    service, raw, _jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    assert raw.link_to_job(
        "alice",
        file_id,
        "missing-held-job",
        retention_protected=True,
    )
    purges: list[RetentionArtifactPurgeRequest] = []
    service.set_artifact_purger(purges.append)

    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.retained_for_protection is True
    assert result.deleted_count == 0
    assert raw.get_for_owner("alice", file_id) is not None
    assert purges == []


def test_expiry_uses_exact_linked_packet_components(tmp_path: Path) -> None:
    """Fresh access to one packet must not extend another packet for the same owner."""

    service, raw, jobs = _service(tmp_path)
    old = datetime.now(UTC) - timedelta(days=1)
    fresh = datetime.now(UTC)
    old_file = _insert_source(raw, owner_id="alice", accessed_at=old)
    fresh_file = _insert_source(raw, owner_id="alice", accessed_at=old)
    jobs["old-job"] = BatchJob(job_id="old-job", owner_id="alice", last_accessed=old)
    jobs["fresh-job"] = BatchJob(
        job_id="fresh-job",
        owner_id="alice",
        last_accessed=fresh,
    )
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="old-job",
        file_ids=(old_file,),
    )
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="fresh-job",
        file_ids=(fresh_file,),
    )
    raw.touch_files_for_owner("alice", (old_file,), accessed_at=old)
    raw.touch_files_for_owner("alice", (fresh_file,), accessed_at=fresh)

    assert service.cleanup_expired(now=fresh) == 2
    assert raw.get_for_owner("alice", old_file) is None
    assert jobs.get_scoped("old-job", owner_id="alice", tenant_id="default") is None
    assert raw.get_for_owner("alice", fresh_file) is not None
    assert jobs.get_scoped("fresh-job", owner_id="alice", tenant_id="default") is not None


def test_existing_idempotent_job_repairs_exact_source_linkage(tmp_path: Path) -> None:
    """An idempotent reservation retry repairs a previously interrupted raw link."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )
    first = processor.reserve_job(
        owner_id="alice",
        tenant_id="default",
        intake_idempotency_key="confirmation-1",
        packet_input_hash="a" * 64,
        source_file_ids=(file_id,),
    )
    assert raw.unlink_job(first.job_id) == 1

    second = processor.reserve_job(
        owner_id="alice",
        tenant_id="default",
        intake_idempotency_key="confirmation-1",
        packet_input_hash="a" * 64,
        source_file_ids=(file_id,),
    )

    assert second.job_id == first.job_id
    assert second.created is False
    assert raw.file_ids_for_job(
        second.job_id,
        owner_id="alice",
        tenant_id="default",
    ) == (file_id,)


def test_incomplete_source_linkage_compensates_new_job_without_partial_refs(
    tmp_path: Path,
) -> None:
    """A new reservation must not survive a partial raw-source link failure."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )

    with pytest.raises(RuntimeError, match="source linkage is incomplete"):
        processor.reserve_job(
            owner_id="alice",
            tenant_id="default",
            intake_idempotency_key="confirmation-incomplete",
            packet_input_hash="b" * 64,
            source_file_ids=(file_id, file_id + 999),
        )

    assert list(jobs) == []
    assert raw.linked_job_ids("alice", file_id, tenant_id="default") == ()


def test_cancellation_callback_runs_before_component_roots_are_deleted(
    tmp_path: Path,
) -> None:
    """Workers receive cancellation while their durable roots are still resolvable."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )
    requests: list[RetentionWorkCancellationRequest] = []

    def cancel(request: RetentionWorkCancellationRequest) -> None:
        assert raw.get_for_owner("alice", file_id) is not None
        assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default")
        requests.append(request)

    service.set_work_canceller(cancel)
    service.clear_owner(owner_id="alice", tenant_id="default")

    assert requests[0].job_ids == ("job-1",)
    assert raw.get_for_owner("alice", file_id) is None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is None


def test_cancellation_timeout_retains_roots_for_retry(tmp_path: Path) -> None:
    """Deletion must not proceed while an active worker has not unwound."""

    service, raw, jobs = _service(tmp_path)
    file_id = _insert_source(raw, owner_id="alice", accessed_at=datetime.now(UTC))
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    service.link_owner_packet(
        owner_id="alice",
        tenant_id="default",
        job_id="job-1",
        file_ids=(file_id,),
    )

    def still_running(_request: RetentionWorkCancellationRequest) -> None:
        raise TimeoutError("synthetic active worker")

    service.set_work_canceller(still_running)
    result = service.clear_owner(owner_id="alice", tenant_id="default")

    assert result.work_pending is True
    assert result.deleted_count == 0
    assert raw.get_for_owner("alice", file_id) is not None
    assert jobs.get_scoped("job-1", owner_id="alice", tenant_id="default") is not None


def test_processor_cancellation_waits_for_worker_unregistration(tmp_path: Path) -> None:
    """Retention gets a bounded handoff window before deleting worker roots."""

    service, _raw, jobs = _service(tmp_path)
    jobs["job-1"] = BatchJob(job_id="job-1", owner_id="alice")
    processor = BatchProcessor(
        requests_per_minute=1,
        job_repository=jobs,
        retention_service=service,
    )
    cancellation = processor._register_job_cancellation("job-1")
    assert cancellation is not None

    def unwind_worker() -> None:
        assert cancellation.wait(timeout=1)
        time.sleep(0.05)
        processor._unregister_job_cancellation("job-1", cancellation)

    worker = threading.Thread(target=unwind_worker)
    worker.start()
    started_at = time.monotonic()
    assert processor.cancel_owner_work(
        owner_id="alice",
        tenant_id="default",
        job_ids=("job-1",),
        wait_timeout_seconds=1,
    ) == 1
    elapsed = time.monotonic() - started_at
    worker.join(timeout=1)

    assert 0.04 <= elapsed < 1
    assert "job-1" not in processor._active_job_cancellations


def test_held_session_starts_fresh_without_deleting_protected_history(monkeypatch) -> None:
    """Retention-protected history must not block a fresh browser session."""

    import app.main as app_main

    cleared: list[str] = []
    inserted: list[dict[str, object]] = []

    class FakeRetentionService:
        def clear_owner(self, *, owner_id: str, tenant_id: str) -> SimpleNamespace:
            return SimpleNamespace(
                retained_for_protection=True,
                purge_pending=False,
            )

    class FakeMessages:
        def insert(self, **values: object) -> None:
            inserted.append(values)

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _owner_id: [])
    monkeypatch.setattr(
        app_main,
        "safe_delete",
        lambda *_args, **_kwargs: pytest.fail("held session state was deleted"),
    )
    monkeypatch.setattr(app_main, "messages", FakeMessages())
    monkeypatch.setattr(
        app_main,
        "assistant",
        SimpleNamespace(clear_session=cleared.append),
    )

    with TestClient(app_main.app) as client:
        response = client.post("/session/clear", follow_redirects=False)

    assert response.status_code == 303
    assert len(inserted) == 1
    assert len(cleared) == 1
    assert inserted[0]["session_id"] != cleared[0]


def test_startup_runs_retention_before_recovery_and_launches_periodic_task(
    monkeypatch,
) -> None:
    """Startup expires stale roots before recovering durable stages."""

    import app.main as app_main

    order: list[str] = []

    class FakeRetentionService:
        ttl = timedelta(minutes=120)

        def cleanup_expired(self) -> int:
            order.append("retention")
            return 0

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())
    monkeypatch.setattr(
        app_main,
        "_recover_pending_batch_jobs",
        lambda: order.append("recovery"),
    )

    async def exercise() -> None:
        await app_main._startup_batch_runtime()
        assert app_main._retention_maintenance_task is not None
        await app_main._shutdown_batch_runtime()

    asyncio.run(exercise())
    assert order[:2] == ["retention", "recovery"]


def test_background_retention_marshals_active_task_cancellation_to_runtime_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Background expiry must cancel loop-owned OCR work on its owning loop."""

    import app.main as app_main

    file_id = 987_654
    request = RetentionArtifactPurgeRequest(
        owner_id="runtime-loop-owner",
        tenant_id="default",
        file_ids=(file_id,),
    )

    class FakeRetentionService:
        ttl = timedelta(minutes=120)

        def cleanup_expired(self) -> int:
            app_main._purge_retention_artifacts(request)
            return 1

    monkeypatch.setattr(app_main, "batch_retention_service", FakeRetentionService())

    async def exercise() -> None:
        blocker = asyncio.Event()
        task = asyncio.create_task(blocker.wait())
        app_main._ocr_task_cache[file_id] = task
        monkeypatch.setattr(
            app_main, "_retention_runtime_loop", asyncio.get_running_loop()
        )

        deleted = await asyncio.to_thread(app_main._run_retention_maintenance_once)
        await asyncio.sleep(0)

        assert deleted == 1
        assert task.cancelled()
        assert file_id not in app_main._ocr_task_cache

    asyncio.run(exercise())


def test_retention_purges_review_drafts_before_ocr_artifacts(monkeypatch) -> None:
    """Source-bound drafts remain discoverable until their purge has completed."""

    import app.main as app_main

    order: list[tuple[str, str]] = []
    source_sha256 = "a" * 64

    class DraftStore:
        def delete_by_source_sha256(self, checksum: str) -> int:
            order.append(("draft", checksum))
            return 2

    class ArtifactStore:
        def delete_by_source_sha256(self, checksum: str) -> int:
            order.append(("artifact", checksum))
            return 1

    monkeypatch.setattr(app_main, "_retention_runtime_loop", None)
    monkeypatch.setattr(app_main, "_purge_runtime_retention_artifacts", lambda _: None)
    monkeypatch.setattr(
        app_main,
        "batch_files",
        SimpleNamespace(is_checksum_referenced=lambda _: False),
    )
    monkeypatch.setattr(app_main, "_ocr_review_draft_store", DraftStore())
    monkeypatch.setattr(app_main, "_ocr_layout_artifact_store", ArtifactStore())

    app_main._purge_retention_artifacts(
        RetentionArtifactPurgeRequest(
            owner_id="retention-order-owner",
            tenant_id="default",
            source_sha256=(source_sha256,),
        )
    )

    assert order == [("draft", source_sha256), ("artifact", source_sha256)]


def test_cancelled_finalization_generation_cannot_continue(monkeypatch) -> None:
    """A worker from an older owner generation stops before invoking its stage."""

    import app.main as app_main

    owner_id = "retention-generation-test"
    job_id = "deleted-job"
    app_main._retention_epoch_by_job[job_id] = 0
    invoked = False

    async def operation() -> None:
        nonlocal invoked
        invoked = True

    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=job_id,
        session_id=owner_id,
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="a" * 64,
        retention_epoch=0,
    )
    app_main._cancel_retention_work(
        RetentionWorkCancellationRequest(
            owner_id=owner_id,
            tenant_id="default",
            job_ids=(job_id,),
        )
    )

    async def exercise() -> None:
        with pytest.raises(app_main._PacketFinalizationStopped):
            await app_main._run_packet_finalization_stage(
                request,
                stage=app_main.PacketFinalizationStage.TRIAGE,
                percent=10,
                safe_message="Synthetic stage.",
                operation=operation,
            )

    asyncio.run(exercise())
    assert invoked is False
    app_main._retention_epoch_by_job.pop(job_id, None)


def test_retention_cancellation_generation_is_scoped_to_exact_job(
    monkeypatch,
) -> None:
    """Deleting one packet must not cancel another packet in the same session."""

    import app.main as app_main

    monkeypatch.setattr(
        app_main.batch_processor,
        "cancel_owner_work",
        lambda **_kwargs: 0,
        raising=False,
    )
    app_main._retention_epoch_by_job.update({"job-a": 0, "job-b": 0})

    app_main._cancel_retention_work(
        RetentionWorkCancellationRequest(
            owner_id="shared-owner",
            tenant_id="default",
            job_ids=("job-a",),
        )
    )

    assert app_main._retention_epoch_by_job["job-a"] == 1
    assert app_main._retention_epoch_by_job["job-b"] == 0
    app_main._retention_epoch_by_job.pop("job-a", None)
    app_main._retention_epoch_by_job.pop("job-b", None)


def test_retention_cancellation_signals_and_joins_finalization_worker(
    monkeypatch,
) -> None:
    """Root deletion waits for the matching packet-finalization thread to exit."""

    import app.main as app_main

    job_id = "finalization-job"
    cancellation = threading.Event()

    def finalization_worker() -> None:
        assert cancellation.wait(timeout=1)

    worker = threading.Thread(target=finalization_worker)
    with app_main._confirmed_finalization_lock:
        app_main._confirmed_finalization_threads[job_id] = worker
        app_main._confirmed_finalization_cancellations[job_id] = cancellation
    monkeypatch.setattr(
        app_main.batch_processor,
        "cancel_owner_work",
        lambda **_kwargs: 0,
        raising=False,
    )
    monkeypatch.setattr(
        app_main.batch_processor,
        "owner_work_active",
        lambda **_kwargs: False,
        raising=False,
    )
    worker.start()

    app_main._cancel_retention_work(
        RetentionWorkCancellationRequest(
            owner_id="shared-owner",
            tenant_id="default",
            job_ids=(job_id,),
        )
    )

    assert cancellation.is_set()
    assert not worker.is_alive()
    with app_main._confirmed_finalization_lock:
        app_main._confirmed_finalization_threads.pop(job_id, None)
        app_main._confirmed_finalization_cancellations.pop(job_id, None)
    app_main._retention_epoch_by_job.pop(job_id, None)
