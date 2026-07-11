import pytest

from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator, LeaseLostError


def test_only_one_worker_owns_lease_and_stale_worker_cannot_commit(tmp_path):
    repo = BatchJobRepository(tmp_path / "db")
    repo.save(BatchJob(job_id="j"))
    a = DurableStageOrchestrator(repo)
    b = DurableStageOrchestrator(BatchJobRepository(tmp_path / "db"))
    stage = a.enqueue("j", "classify", {"line": 1})
    first = a.claim("j", "classify", stage.input_key, "a", lease_seconds=-1)
    assert first
    second = b.claim("j", "classify", stage.input_key, "b")
    assert second
    with pytest.raises(LeaseLostError):
        a.commit(first, {"wrong": True})
    assert b.commit(second, {"right": True}).artifact_digest
