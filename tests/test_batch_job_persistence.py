from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from customs_assistant.batch.document_intelligence.snapshots import (
    ApprovedPacketSnapshot,
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
)
from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor


def test_job_round_trip_is_deterministic_and_processor_restart_reads_it(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    job = BatchJob(job_id="j1", language="bg")
    repo.save(job)
    first = repo["j1"].model_dump_json()
    assert BatchJobRepository(tmp_path / "jobs.sqlite")["j1"].model_dump_json() == first

    with patch("customs_assistant.batch.processor.threading.Thread"):
        job_id = BatchProcessor(job_repository=repo).submit_job(
            UploadedInvoice(filename="x.pdf", file_type="pdf", raw_content=b"x")
        )
    assert BatchProcessor(job_repository=BatchJobRepository(tmp_path / "jobs.sqlite")).get_job(job_id)


def test_empty_injected_repository_is_authoritative_on_first_submission(tmp_path):
    repo = BatchJobRepository(tmp_path / "empty.sqlite")
    with patch("customs_assistant.batch.processor.threading.Thread"):
        job_id = BatchProcessor(job_repository=repo).submit_job(
            UploadedInvoice(filename="x.pdf", file_type="pdf", raw_content=b"x")
        )
    assert repo[job_id].job_id == job_id


def test_extraction_run_trace_survives_job_repository_round_trip(tmp_path):
    """The technical trace ID and versions persist with the authoritative job."""

    trace = ExtractionRunTrace(
        run_id="run-persisted",
        document_id="doc-persisted",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=50,
        input_page_count=1,
        terminal_status=ExtractionRunStatus.COMPLETE,
    )
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo.save(
        BatchJob(
            job_id="trace-job",
            document_bundle=DocumentBundle(extraction_run_traces=[trace]),
        )
    )

    restored = BatchJobRepository(tmp_path / "jobs.sqlite")["trace-job"]
    assert restored.document_bundle is not None
    assert restored.document_bundle.extraction_run_traces == [trace]


def test_processor_restart_automatically_relaunches_persisted_input(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    processor = BatchProcessor(job_repository=repo)
    invoice = UploadedInvoice(filename="x.pdf", file_type="pdf", raw_content=b"x")
    repo.save(BatchJob(job_id="restart"))
    processor.stage_orchestrator.enqueue("restart", "packet_pipeline", invoice)

    class ImmediateThread:
        def __init__(self, *, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    async def no_provider_process(job_id, recovered_invoice, *, stage_attempt=None):
        assert recovered_invoice.raw_content == b"x"
        assert stage_attempt is not None
        assert stage_attempt.job_id == job_id
        assert stage_attempt.stage == "packet_pipeline"

    restarted = BatchProcessor(job_repository=BatchJobRepository(tmp_path / "jobs.sqlite"))
    with (
        patch.object(restarted, "_process_job", side_effect=no_provider_process),
        patch("customs_assistant.batch.processor.threading.Thread", ImmediateThread),
    ):
        assert restarted.recover_pending_jobs() == 1
    stages = restarted.stage_orchestrator.recoverable()
    assert stages == []


def test_approved_audit_prevents_cleanup(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo.save(BatchJob(job_id="approved"))
    repo.save(BatchJob(job_id="temporary"))
    repo.record_audit("a1", "approved", {"snapshot": "s1"}, approved=True)
    assert repo.clear_unprotected() == 1
    assert repo["approved"].job_id == "approved"


def test_active_snapshot_approval_and_child_stages_are_cleanup_safe(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="s",
        packet_id="p",
        owner_id="o",
        revision=1,
        base_artifact_hashes={},
        command_log_position=1,
        reviewed_values={},
        actor_id="actor",
        created_at=datetime.now(UTC),
    )
    approval = ApprovedPacketSnapshot(
        approval_id="a",
        snapshot_id="s",
        snapshot_sha256=snapshot.content_sha256,
        packet_id="p",
        owner_id="o",
        actor_id="actor",
        reason="approved",
        approved_at=datetime.now(UTC),
    )
    protected = BatchJob(
        job_id="protected",
        last_accessed=datetime.now() - timedelta(days=2),
        packet_snapshot_ledger=PacketSnapshotLedger(
            packet_id="p", owner_id="o", snapshots=(snapshot,), approvals=(approval,)
        ),
    )
    repo.save(protected)
    repo.save(BatchJob(job_id="with-stage", last_accessed=datetime.now() - timedelta(days=2)))
    from customs_assistant.batch.orchestration import DurableStageOrchestrator

    DurableStageOrchestrator(repo).enqueue("with-stage", "stage", {"x": 1})
    assert repo.cleanup_expired(datetime.now(UTC) - timedelta(days=1)) == 1
    assert repo["protected"]
