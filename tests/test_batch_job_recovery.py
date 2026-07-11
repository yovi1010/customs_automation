from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator, StageState


def test_expired_lease_retry_poison_and_review_resume_survive_restart(tmp_path):
    repo = BatchJobRepository(tmp_path / "db")
    repo.save(BatchJob(job_id="j"))
    one = DurableStageOrchestrator(repo)
    stage = one.enqueue("j", "extract", {"v": 1}, max_attempts=2)
    expired = one.claim("j", "extract", stage.input_key, "dead", lease_seconds=-1)
    assert expired
    recovered = DurableStageOrchestrator(BatchJobRepository(tmp_path / "db")).claim(
        "j", "extract", stage.input_key, "live"
    )
    assert recovered
    failed = one.fail(recovered, "secret provider response and document text")
    assert failed.state == StageState.BLOCKED
    assert failed.diagnostic == "stage execution failed; operator review required"
    assert "secret" not in failed.diagnostic

    review = one.enqueue("j", "review", {"v": 1})
    owned = one.claim("j", "review", review.input_key, "w")
    assert owned
    one.wait_for_review(owned)
    restarted = DurableStageOrchestrator(BatchJobRepository(tmp_path / "db"))
    assert restarted.get("j", "review", review.input_key).state == StageState.REVIEW_WAIT
    assert restarted.resume("j", "review", review.input_key).state == StageState.QUEUED


def test_crash_before_and_after_atomic_output_commit(tmp_path):
    repo = BatchJobRepository(tmp_path / "db")
    repo.save(BatchJob(job_id="j"))
    orch = DurableStageOrchestrator(repo)
    stage = orch.enqueue("j", "normalize", {"v": 1})
    dead = orch.claim("j", "normalize", stage.input_key, "dead", lease_seconds=-1)
    assert dead
    live = orch.claim("j", "normalize", stage.input_key, "live")
    assert live
    complete = orch.commit(live, {"lines": [1]})
    assert complete.state == StageState.COMPLETED and orch.artifact(
        complete.artifact_digest,
        job_id="j",
        owner_id="legacy",
        tenant_id="default",
    ) == b'{"lines":[1]}'
    assert (
        DurableStageOrchestrator(BatchJobRepository(tmp_path / "db")).claim("j", "normalize", stage.input_key, "again")
        is None
    )
