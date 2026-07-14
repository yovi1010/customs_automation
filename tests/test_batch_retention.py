import sqlite3
import threading
from datetime import UTC, datetime, timedelta

import pytest

from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import (
    BatchJobDeletionReason,
    BatchJobRepository,
    DurableStageOrchestrator,
)


def test_expiration_deletes_payload_and_leaves_idempotent_tombstone(tmp_path):
    path = tmp_path / "jobs.sqlite"
    repo = BatchJobRepository(path)
    repo["old"] = BatchJob(job_id="old", owner_id="alice", last_accessed=datetime.now(UTC) - timedelta(days=1))
    assert repo.cleanup_expired(datetime.now(UTC) - timedelta(hours=2)) == 1
    assert repo.cleanup_expired(datetime.now(UTC) - timedelta(hours=2)) == 0
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT owner_id,reason FROM deletion_audit WHERE job_id='old'").fetchone() == (
            "alice",
            "retention_expired",
        )


def test_legal_hold_prevents_source_and_derived_payload_deletion(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo["held"] = BatchJob(job_id="held", owner_id="alice", legal_hold=True)
    assert repo.clear_owner(owner_id="alice", tenant_id="default") == 0
    assert repo.get_scoped("held", owner_id="alice", tenant_id="default") is not None


def test_deletion_unlinks_artifacts_and_collects_only_unreferenced_content(tmp_path):
    path = tmp_path / "jobs.sqlite"
    repo = BatchJobRepository(path)
    repo["a"] = BatchJob(job_id="a", owner_id="alice")
    repo["b"] = BatchJob(job_id="b", owner_id="bob")
    orchestrator = DurableStageOrchestrator(repo)
    a = orchestrator.enqueue("a", "extract", {"same": True})
    orchestrator.enqueue("b", "extract", {"same": True})
    del repo["a"]
    with sqlite3.connect(path) as connection:
        assert (
            connection.execute("SELECT count(*) FROM artifact_scopes WHERE digest=?", (a.input_digest,)).fetchone()[0]
            == 1
        )
        assert connection.execute("SELECT count(*) FROM artifacts WHERE digest=?", (a.input_digest,)).fetchone()[0] == 1
    del repo["b"]
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT count(*) FROM artifacts WHERE digest=?", (a.input_digest,)).fetchone()[0] == 0


def test_unapproved_export_audit_payload_is_deleted_with_job(tmp_path):
    """Unapproved export payloads must not survive deletion of their owning job."""

    path = tmp_path / "jobs.sqlite"
    repo = BatchJobRepository(path)
    repo["job"] = BatchJob(job_id="job", owner_id="alice")
    repo.record_audit(
        "draft-audit",
        "job",
        {"sensitive_marker": "synthetic-commercial-value"},
        approved=False,
    )

    repo.delete_job("job", reason=BatchJobDeletionReason.OWNER_REQUEST)

    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT count(*) FROM export_audit WHERE job_id='job'"
        ).fetchone()[0] == 0
        assert "synthetic-commercial-value" not in "".join(
            str(row[0])
            for row in connection.execute("SELECT payload FROM export_audit")
        )


def test_approved_export_audit_prevents_job_deletion(tmp_path):
    """Approved audit state remains a hard retention-protection boundary."""

    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo["job"] = BatchJob(job_id="job", owner_id="alice")
    repo.record_audit("approved-audit", "job", {"status": "approved"}, approved=True)

    with pytest.raises(ValueError, match="retention-protected"):
        repo.delete_job("job", reason=BatchJobDeletionReason.OWNER_REQUEST)
    assert repo.get_scoped("job", owner_id="alice", tenant_id="default") is not None


def test_concurrent_approval_and_deletion_never_create_orphan_audit(tmp_path):
    """The serialized race ends with either a protected job or complete deletion."""

    path = tmp_path / "jobs.sqlite"
    repo = BatchJobRepository(path)

    def approve(
        target_job_id: str,
        audit_id: str,
        barrier: threading.Barrier,
        errors: list[BaseException],
    ) -> None:
        barrier.wait()
        try:
            repo.record_audit(
                audit_id,
                target_job_id,
                {"status": "approved"},
                approved=True,
            )
        except BaseException as exc:
            errors.append(exc)

    def delete(
        target_job_id: str,
        barrier: threading.Barrier,
        errors: list[BaseException],
    ) -> None:
        barrier.wait()
        try:
            repo.delete_job(
                target_job_id,
                reason=BatchJobDeletionReason.OWNER_REQUEST,
            )
        except BaseException as exc:
            errors.append(exc)

    for index in range(10):
        job_id = f"job-{index}"
        repo[job_id] = BatchJob(job_id=job_id, owner_id="alice")
        barrier = threading.Barrier(2)
        approval_errors: list[BaseException] = []
        deletion_errors: list[BaseException] = []
        approval_thread = threading.Thread(
            target=approve,
            args=(job_id, f"audit-{index}", barrier, approval_errors),
        )
        deletion_thread = threading.Thread(
            target=delete,
            args=(job_id, barrier, deletion_errors),
        )
        approval_thread.start()
        deletion_thread.start()
        approval_thread.join()
        deletion_thread.join()

        job_exists = repo.get_scoped(
            job_id,
            owner_id="alice",
            tenant_id="default",
        ) is not None
        with sqlite3.connect(path) as connection:
            approved_count = connection.execute(
                "SELECT count(*) FROM export_audit WHERE job_id=? AND approved=1",
                (job_id,),
            ).fetchone()[0]
        if job_exists:
            assert approved_count == 1
            assert approval_errors == []
            assert len(deletion_errors) == 1
            assert isinstance(deletion_errors[0], ValueError)
        else:
            assert approved_count == 0
            assert deletion_errors == []
            assert len(approval_errors) == 1
            assert isinstance(approval_errors[0], KeyError)
