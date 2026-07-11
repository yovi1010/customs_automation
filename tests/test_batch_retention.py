import sqlite3
from datetime import UTC, datetime, timedelta

from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator


def test_expiration_deletes_payload_and_leaves_idempotent_tombstone(tmp_path):
    path = tmp_path / "jobs.sqlite"
    repo = BatchJobRepository(path)
    repo["old"] = BatchJob(job_id="old", owner_id="alice", last_accessed=datetime.now(UTC) - timedelta(days=1))
    assert repo.cleanup_expired(datetime.now(UTC) - timedelta(hours=2)) == 1
    assert repo.cleanup_expired(datetime.now(UTC) - timedelta(hours=2)) == 0
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT owner_id,reason FROM deletion_audit WHERE job_id='old'").fetchone() == (
            "alice",
            "retention_or_owner_request",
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
