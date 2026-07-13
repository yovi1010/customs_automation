import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest

from customs_assistant.batch import processor as processor_module
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.orchestration import (
    BatchJobRepository,
    DurableStageOrchestrator,
    LeaseLostError,
)
from customs_assistant.batch.processor import BatchProcessor


class SignalingRepository(BatchJobRepository):
    """Repository test double that exposes a deterministic checkpoint barrier."""

    checkpoint: asyncio.Event | None = None

    def save_progress(self, job: BatchJob) -> bool:
        saved = super().save_progress(job)
        if saved and job.processed_items == 1 and job.status is JobStatus.PROCESSING:
            assert self.checkpoint is not None
            self.checkpoint.set()
        return saved


@pytest.mark.asyncio
async def test_repository_reader_observes_in_flight_items_and_progress_before_completion(tmp_path) -> None:
    repository = SignalingRepository(tmp_path / "jobs.sqlite")
    repository.checkpoint = asyncio.Event()
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    job = BatchJob(
        job_id="progress-job",
        owner_id="alice",
        tenant_id="tenant-a",
        status=JobStatus.PROCESSING,
    )
    repository.save(job)
    release_second = asyncio.Event()

    async def extract_items(*_args: object, **_kwargs: object):
        return ([{"description": "first"}, {"description": "second"}], date(2026, 7, 12))

    async def process_item(item: ProcessedLineItem, **_kwargs: object) -> ProcessedLineItem:
        if item.line_number == 2:
            await release_second.wait()
        return item

    processor.extractor.extract_items = extract_items  # type: ignore[method-assign]
    processor._process_single_item = process_item  # type: ignore[method-assign]
    processing = asyncio.create_task(
        processor._process_job(
            "progress-job",
            UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"),
        )
    )

    await repository.checkpoint.wait()
    restarted = BatchProcessor(
        job_repository=BatchJobRepository(tmp_path / "jobs.sqlite"),
        requests_per_minute=999,
    )
    visible = restarted.get_job("progress-job", owner_id="alice", tenant_id="tenant-a")
    assert visible is not None
    assert visible.status is JobStatus.PROCESSING
    assert visible.total_items == 2
    assert len(visible.items) == 2
    assert visible.processed_items == 1
    assert restarted.get_job("progress-job", owner_id="mallory", tenant_id="tenant-a") is None

    release_second.set()
    await processing
    completed = restarted.get_job("progress-job", owner_id="alice", tenant_id="tenant-a")
    assert completed is not None
    assert completed.processed_items == 2


def test_progress_checkpoint_cannot_move_counts_backwards(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="progress-job", processed_items=1, total_items=2))
    stale = BatchJob(job_id="progress-job", processed_items=0, total_items=2)

    assert repository.save_progress(stale) is False
    assert repository["progress-job"].processed_items == 1


def test_scoped_progress_read_does_not_overwrite_newer_checkpoint(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="progress-job", owner_id="alice", processed_items=1, total_items=2))
    stale = repository.get_scoped("progress-job", owner_id="alice", tenant_id="default")
    assert stale is not None
    current = stale.model_copy(update={"processed_items": 2})
    assert repository.save_progress(current) is True

    reader = BatchProcessor(job_repository=repository, requests_per_minute=999)
    visible = reader.get_job("progress-job", owner_id="alice", tenant_id="default")

    assert visible is not None
    assert visible.processed_items == 2
    assert repository["progress-job"].processed_items == 2


def test_progress_checkpoint_preserves_fresher_persisted_access_time(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    initial = datetime(2026, 7, 12, 8, tzinfo=UTC)
    repository.save(BatchJob(job_id="progress-job", last_accessed=initial))
    stale_worker = repository["progress-job"]
    fresh_access = initial + timedelta(hours=1)

    assert repository.touch_scoped(
        "progress-job",
        owner_id="legacy",
        tenant_id="default",
        accessed_at=fresh_access,
    ) is not None
    stale_worker.total_items = 2
    stale_worker.processed_items = 1
    assert repository.save_progress(stale_worker) is True

    assert repository["progress-job"].last_accessed == fresh_access


def test_extraction_retry_reset_is_durable_before_item_rebuild(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    accessed = datetime(2026, 7, 13, 9, tzinfo=UTC)
    repository.save(
        BatchJob(
            job_id="retry-job",
            processed_items=1,
            total_items=2,
            last_accessed=accessed,
            items=[ProcessedLineItem(line_number=1, description="partial")],
        )
    )
    retry = repository["retry-job"]
    retry.items = []
    retry.processed_items = 0
    retry.total_items = 3

    repository.reset_extraction_progress(retry)

    recovered = BatchJobRepository(tmp_path / "jobs.sqlite")["retry-job"]
    assert recovered.items == []
    assert recovered.processed_items == 0
    assert recovered.total_items == 3
    assert recovered.last_accessed == accessed


def test_extraction_retry_reset_refuses_completed_persisted_job(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="completed-job",
            status=JobStatus.COMPLETE,
            processed_items=1,
            total_items=1,
            items=[ProcessedLineItem(line_number=1, description="complete")],
        )
    )
    stale_retry = BatchJob(
        job_id="completed-job",
        status=JobStatus.PROCESSING,
        total_items=2,
    )

    assert repository.reset_extraction_progress(stale_retry) is False

    persisted = repository["completed-job"]
    assert persisted.status is JobStatus.COMPLETE
    assert persisted.processed_items == persisted.total_items == 1
    assert [item.description for item in persisted.items] == ["complete"]


def test_equal_counter_checkpoint_cannot_regress_completed_job_to_processing(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="completed-zero", status=JobStatus.COMPLETE))

    assert repository.save_progress(
        BatchJob(job_id="completed-zero", status=JobStatus.PROCESSING)
    ) is False
    assert repository["completed-zero"].status is JobStatus.COMPLETE


def test_claimed_retry_stage_allows_error_job_extraction_reset(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="retry-error",
            status=JobStatus.ERROR,
            error="first attempt failed",
            processed_items=1,
            total_items=2,
            items=[ProcessedLineItem(line_number=1, description="partial")],
        )
    )
    orchestrator = DurableStageOrchestrator(repository)
    stage = orchestrator.enqueue("retry-error", "packet_pipeline", {"input": "synthetic"})
    attempt = orchestrator.claim(
        "retry-error", "packet_pipeline", stage.input_key, "retry-worker"
    )
    assert attempt is not None
    retry = repository["retry-error"]
    retry.total_items = 3

    assert repository.reset_extraction_progress(retry, stage_attempt=attempt) is True

    persisted = repository["retry-error"]
    assert persisted.status is JobStatus.PROCESSING
    assert persisted.error is None
    assert retry.error is None
    assert persisted.items == []
    assert persisted.processed_items == 0
    assert persisted.total_items == 3


def test_stale_stage_lease_cannot_borrow_recovery_workers_reset_authority(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="retry-race",
            status=JobStatus.ERROR,
            error="first attempt failed",
            processed_items=1,
            total_items=2,
            items=[ProcessedLineItem(line_number=1, description="partial")],
        )
    )
    orchestrator = DurableStageOrchestrator(repository)
    stage = orchestrator.enqueue("retry-race", "packet_pipeline", {"input": "synthetic"})
    stale_attempt = orchestrator.claim(
        "retry-race",
        "packet_pipeline",
        stage.input_key,
        "stale-worker",
        lease_seconds=-1,
    )
    assert stale_attempt is not None
    current_attempt = orchestrator.claim(
        "retry-race", "packet_pipeline", stage.input_key, "recovery-worker"
    )
    assert current_attempt is not None
    retry = repository["retry-race"]
    retry.total_items = 3

    assert repository.reset_extraction_progress(
        retry, stage_attempt=stale_attempt
    ) is False

    unchanged = repository["retry-race"]
    assert unchanged.status is JobStatus.ERROR
    assert unchanged.error == "first attempt failed"
    assert unchanged.processed_items == 1
    assert [item.description for item in unchanged.items] == ["partial"]

    assert repository.reset_extraction_progress(
        retry, stage_attempt=current_attempt
    ) is True
    accepted = repository["retry-race"]
    assert accepted.status is JobStatus.PROCESSING
    assert accepted.error is None
    assert accepted.processed_items == 0
    assert accepted.items == []

    accepted.items = [ProcessedLineItem(line_number=1, description="rebuilt")]
    accepted.processed_items = 1
    assert repository.save_progress(accepted) is True
    assert repository.reset_extraction_progress(
        retry, stage_attempt=stale_attempt
    ) is False
    in_flight = repository["retry-race"]
    assert in_flight.status is JobStatus.PROCESSING
    assert in_flight.processed_items == 1
    assert [item.description for item in in_flight.items] == ["rebuilt"]


def test_async_runner_passes_claimed_attempt_to_processing(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="runner-job", status=JobStatus.PROCESSING))
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    captured_attempts = []

    async def process_job(
        job_id: str,
        _invoice: UploadedInvoice,
        *,
        stage_attempt=None,
    ) -> None:
        captured_attempts.append(stage_attempt)
        completed = repository[job_id]
        completed.status = JobStatus.COMPLETE
        repository.save(completed)

    processor._process_job = process_job  # type: ignore[method-assign]
    processor._run_async_job(
        "runner-job",
        UploadedInvoice(
            filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
        ),
    )

    assert len(captured_attempts) == 1
    attempt = captured_attempts[0]
    assert attempt is not None
    assert attempt.job_id == "runner-job"
    assert attempt.stage == "packet_pipeline"
    assert attempt.lease_token is not None


def test_async_runner_renews_lease_during_slow_processing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="slow-job", status=JobStatus.PROCESSING))
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    assert processor.stage_orchestrator is not None
    orchestrator = processor.stage_orchestrator
    heartbeats = []
    original_heartbeat = orchestrator.heartbeat

    def record_heartbeat(attempt, *, lease_seconds=60):
        heartbeats.append(attempt)
        return original_heartbeat(attempt, lease_seconds=lease_seconds)

    async def slow_process(
        job_id: str,
        _invoice: UploadedInvoice,
        *,
        stage_attempt=None,
    ) -> None:
        await asyncio.sleep(0.04)
        completed = repository[job_id]
        completed.status = JobStatus.COMPLETE
        repository.save(completed)

    monkeypatch.setattr(
        processor_module, "_STAGE_HEARTBEAT_INTERVAL_SECONDS", 0.01, raising=False
    )
    monkeypatch.setattr(
        processor_module, "_STAGE_LEASE_SECONDS", 1, raising=False
    )
    monkeypatch.setattr(orchestrator, "heartbeat", record_heartbeat)
    processor._process_job = slow_process  # type: ignore[method-assign]

    processor._run_async_job(
        "slow-job",
        UploadedInvoice(
            filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
        ),
    )

    assert heartbeats
    assert all(attempt.job_id == "slow-job" for attempt in heartbeats)
    assert all(attempt.stage == "packet_pipeline" for attempt in heartbeats)
    assert len({attempt.input_key for attempt in heartbeats}) == 1
    assert len({attempt.lease_token for attempt in heartbeats}) == 1


def test_async_runner_cancels_processing_when_heartbeat_loses_lease(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="lost-lease", status=JobStatus.PROCESSING))
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    assert processor.stage_orchestrator is not None
    cancelled = False

    async def slow_process(
        _job_id: str,
        _invoice: UploadedInvoice,
        *,
        stage_attempt=None,
    ) -> None:
        nonlocal cancelled
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            cancelled = True
            raise

    def lose_lease(*_args: object, **_kwargs: object):
        raise LeaseLostError("lease replaced")

    monkeypatch.setattr(
        processor_module, "_STAGE_HEARTBEAT_INTERVAL_SECONDS", 0.01, raising=False
    )
    monkeypatch.setattr(processor.stage_orchestrator, "heartbeat", lose_lease)
    processor._process_job = slow_process  # type: ignore[method-assign]

    processor._run_async_job(
        "lost-lease",
        UploadedInvoice(
            filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
        ),
    )

    assert cancelled is True
    assert repository["lost-lease"].status is JobStatus.PROCESSING


@pytest.mark.asyncio
async def test_cancelled_stale_processing_does_not_overwrite_newer_job_state(
    tmp_path,
) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="cancelled-job", status=JobStatus.PROCESSING))
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    extraction_started = asyncio.Event()

    async def wait_during_extraction(*_args: object, **_kwargs: object):
        extraction_started.set()
        await asyncio.Event().wait()

    processor.extractor.extract_items = wait_during_extraction  # type: ignore[method-assign]
    processing = asyncio.create_task(
        processor._process_job(
            "cancelled-job",
            UploadedInvoice(
                filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
            ),
        )
    )
    await extraction_started.wait()
    completed = repository["cancelled-job"]
    completed.status = JobStatus.COMPLETE
    repository.save(completed)

    processing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await processing

    assert repository["cancelled-job"].status is JobStatus.COMPLETE


@pytest.mark.asyncio
async def test_finished_stale_processing_cannot_persist_without_live_lease(
    tmp_path,
) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(BatchJob(job_id="stale-final", status=JobStatus.PROCESSING))
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    assert processor.stage_orchestrator is not None
    stage = processor.stage_orchestrator.enqueue(
        "stale-final", "packet_pipeline", {"input": "synthetic"}
    )
    stale_attempt = processor.stage_orchestrator.claim(
        "stale-final",
        "packet_pipeline",
        stage.input_key,
        "stale-worker",
        lease_seconds=-1,
    )
    assert stale_attempt is not None
    current_attempt = processor.stage_orchestrator.claim(
        "stale-final", "packet_pipeline", stage.input_key, "current-worker"
    )
    assert current_attempt is not None
    completed = repository["stale-final"]
    completed.status = JobStatus.COMPLETE
    repository.save(completed)

    async def fail_extraction(*_args: object, **_kwargs: object):
        raise RuntimeError("stale worker failure")

    processor.extractor.extract_items = fail_extraction  # type: ignore[method-assign]
    with pytest.raises(LeaseLostError):
        await processor._process_job(
            "stale-final",
            UploadedInvoice(
                filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
            ),
            stage_attempt=stale_attempt,
        )

    persisted = repository["stale-final"]
    assert persisted.status is JobStatus.COMPLETE
    assert persisted.error is None


@pytest.mark.asyncio
async def test_recovered_legacy_extraction_rebuilds_partial_items_without_duplicates(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository.save(
        BatchJob(
            job_id="recovered-job",
            owner_id="alice",
            tenant_id="tenant-a",
            status=JobStatus.PROCESSING,
            total_items=2,
            items=[ProcessedLineItem(line_number=1, description="first")],
        )
    )
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    recovered = repository["recovered-job"]

    async def extract_items(*_args: object, **_kwargs: object):
        return ([{"description": "first"}, {"description": "second"}], date(2026, 7, 12))

    async def process_item(item: ProcessedLineItem, **_kwargs: object) -> ProcessedLineItem:
        return item

    processor.extractor.extract_items = extract_items  # type: ignore[method-assign]
    processor._process_single_item = process_item  # type: ignore[method-assign]

    await processor._process_job(
        "recovered-job",
        UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"),
    )

    persisted = repository["recovered-job"]
    assert [item.description for item in persisted.items] == ["first", "second"]
    assert persisted.processed_items == persisted.total_items == 2
