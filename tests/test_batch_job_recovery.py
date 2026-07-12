from unittest.mock import patch

from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator, StageState
from customs_assistant.batch.processor import BatchProcessor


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


def test_non_utf8_uploaded_bytes_survive_enqueue_and_restart(tmp_path):
    path = tmp_path / "db"
    repo = BatchJobRepository(path)
    repo.save(BatchJob(job_id="binary", owner_id="alice"))
    first = DurableStageOrchestrator(repo)
    raw = b"%PDF-\x00\xff\xfe\x80\x01"
    invoice = UploadedInvoice(
        filename="invoice.pdf",
        file_type="application/pdf",
        raw_content=raw,
    )

    stage = first.enqueue("binary", "packet_pipeline", invoice)
    duplicate = first.enqueue("binary", "packet_pipeline", invoice)
    changed = first.enqueue(
        "binary",
        "packet_pipeline",
        invoice.model_copy(update={"raw_content": raw + b"x"}),
    )
    restarted = DurableStageOrchestrator(BatchJobRepository(path))
    restored = UploadedInvoice.model_validate(restarted.input_value(stage))

    assert restored.raw_content == raw
    assert duplicate.input_digest == stage.input_digest
    assert duplicate.input_key == stage.input_key
    assert changed.input_digest != stage.input_digest


def test_nested_binary_values_decode_without_utf8_assumptions(tmp_path):
    repository = BatchJobRepository(tmp_path / "db")
    repository.save(BatchJob(job_id="nested"))
    orchestrator = DurableStageOrchestrator(repository)
    payload = {"documents": [{"content": b"\x00\xff\x80"}]}

    stage = orchestrator.enqueue("nested", "extract", payload)

    assert orchestrator.input_value(stage) == payload


def test_processor_relaunches_binary_packet_stage_after_restart(tmp_path):
    path = tmp_path / "db"
    repository = BatchJobRepository(path)
    repository.save(BatchJob(job_id="recover", owner_id="alice"))
    raw = b"\xff\x00image\x80"
    invoice = UploadedInvoice(
        filename="scan.png",
        file_type="image/png",
        raw_content=raw,
    )
    DurableStageOrchestrator(repository).enqueue(
        "recover", "packet_pipeline", invoice
    )
    restarted = BatchProcessor(job_repository=BatchJobRepository(path))

    with patch("customs_assistant.batch.processor.threading.Thread") as thread:
        assert restarted.recover_pending_jobs() == 1

    _, recovered_invoice = thread.call_args.kwargs["args"]
    assert recovered_invoice.raw_content == raw
    thread.return_value.start.assert_called_once_with()
