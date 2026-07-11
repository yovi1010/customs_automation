from pathlib import Path

import pytest

from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator
from customs_assistant.batch.processor import BatchProcessor


def test_repository_and_processor_enforce_owner_tenant_scope(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo["job"] = BatchJob(job_id="job", owner_id="alice", tenant_id="eu")
    processor = BatchProcessor(job_repository=repo)
    assert processor.get_job("job", owner_id="alice", tenant_id="eu") is not None
    assert processor.get_job("job", owner_id="bob", tenant_id="eu") is None
    assert processor.get_job("job", owner_id="alice", tenant_id="other") is None


def test_every_batch_job_route_uses_single_authorization_helper():
    source = Path("app/main.py").read_text(encoding="utf-8")
    guarded = source[source.index('@rt("/batch/status/{job_id}")') :]
    assert "batch_processor.get_job(job_id)" not in guarded
    assert guarded.count("_authorized_batch_job(job_id, session)") >= 25


def test_owner_clear_does_not_delete_another_owner(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo["a"] = BatchJob(job_id="a", owner_id="alice")
    repo["b"] = BatchJob(job_id="b", owner_id="bob")
    BatchProcessor(job_repository=repo).clear_owner_jobs(owner_id="alice")
    assert repo.get_scoped("a", owner_id="alice", tenant_id="default") is None
    assert repo.get_scoped("b", owner_id="bob", tenant_id="default") is not None


def test_artifact_access_requires_owning_job_scope(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo["alice-job"] = BatchJob(job_id="alice-job", owner_id="alice")
    repo["bob-job"] = BatchJob(job_id="bob-job", owner_id="bob")
    orchestrator = DurableStageOrchestrator(repo)
    attempt = orchestrator.enqueue("alice-job", "extract", {"sensitive": "value"})
    assert orchestrator.artifact(
        attempt.input_digest,
        job_id="alice-job",
        owner_id="alice",
        tenant_id="default",
    )
    for job_id, owner_id in (("alice-job", "bob"), ("bob-job", "bob")):
        with pytest.raises(KeyError):
            orchestrator.artifact(
                attempt.input_digest,
                job_id=job_id,
                owner_id=owner_id,
                tenant_id="default",
            )


def test_authorized_route_helper_has_no_legacy_or_wrong_owner_bypass(monkeypatch):
    import app.main as main

    processor = BatchProcessor()
    processor.jobs["owned"] = BatchJob(job_id="owned", owner_id="alice")
    processor.jobs["legacy"] = BatchJob(job_id="legacy")
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    monkeypatch.setattr(main, "batch_processor", processor)
    assert main._authorized_batch_job("owned", {"session_id": "alice"}) is not None
    assert main._authorized_batch_job("owned", {"session_id": "bob"}) is None
    assert main._authorized_batch_job("legacy", {"session_id": "alice"}) is None
