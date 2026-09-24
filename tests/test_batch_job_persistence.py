from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from customs_assistant.batch.document_intelligence import DocumentReconciler
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentInput,
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    ExtractionRunTrace,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    ApprovedPacketSnapshot,
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.ocr_artifacts import canonicalize_layout_artifact
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.config import CustomsConfig, reset_config, set_config
from customs_assistant.core.extraction_profiles import (
    CANDIDATE_R3_EXTRACTION_PROFILE,
    LEGACY_EXTRACTION_PROFILE,
)
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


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


def test_new_job_pins_profile_across_config_change_and_repository_restart(tmp_path):
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    set_config(CustomsConfig(extraction_profile=CANDIDATE_R3_EXTRACTION_PROFILE.name))
    try:
        reservation = BatchProcessor(job_repository=repo).reserve_job(
            owner_id="owner",
            tenant_id="tenant",
        )
        created = repo[reservation.job_id]

        set_config(CustomsConfig(extraction_profile=LEGACY_EXTRACTION_PROFILE.name))
        restored = BatchJobRepository(tmp_path / "jobs.sqlite")[reservation.job_id]
    finally:
        reset_config()

    assert created.extraction_profile_name == CANDIDATE_R3_EXTRACTION_PROFILE.name
    assert created.extraction_profile_version == CANDIDATE_R3_EXTRACTION_PROFILE.version
    assert restored.extraction_profile_name == created.extraction_profile_name
    assert restored.extraction_profile_version == created.extraction_profile_version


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


def test_schema_extraction_result_survives_job_repository_round_trip(tmp_path):
    """Value-plus-coverage artifacts persist with the authoritative job."""

    extraction = SchemaExtractionResult(
        schema_version="schema_extraction_result.v2",
        run_id="run-schema-persisted",
        document_id="doc-schema-persisted",
        input_artifact_ids=["artifact-schema-persisted"],
        extractor_profile_version="candidate-r3-v1",
        status=ExtractionRunStatus.BLOCKED,
        coverage=ExtractionCoverageReport(
            status=ExtractionRunStatus.BLOCKED,
            line_state=InvoiceLineExtractionState.BLOCKED,
            material_field_missing=["invoice.total_amount"],
        ),
        requested_keys=["invoice.total_amount"],
        not_found_keys=["invoice.total_amount"],
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo.save(
        BatchJob(
            job_id="schema-extraction-job",
            document_bundle=DocumentBundle(
                schema_extraction_results=[extraction],
            ),
        )
    )

    restored = BatchJobRepository(tmp_path / "jobs.sqlite")["schema-extraction-job"]
    assert restored.document_bundle is not None
    assert restored.document_bundle.schema_extraction_results == [extraction]
    assert restored.document_bundle.schema_extraction_results[0].content_sha256 == extraction.content_sha256


def test_authoritative_layout_row_identity_survives_job_repository_round_trip(tmp_path):
    """Joined schema/invoice row identities persist after segment metadata rebuild."""

    artifact = canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(invoice_layout_payload()),
        source_content=b"authoritative-layout-job",
        run_id="run-authoritative-layout-job",
    )
    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_layout_artifact(
        artifact,
        filename="invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    document = DocumentInput(
        filename="invoice.pdf",
        text=artifact.normalized_text,
        source_file_id=81,
        segment_id="packet-81-pages-3",
        page_range=[3],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
        layout_artifacts=[artifact],
    )
    reconciler._apply_document_input_metadata(bundle, document)

    repo = BatchJobRepository(tmp_path / "jobs.sqlite")
    repo.save(BatchJob(job_id="authoritative-layout-job", document_bundle=bundle))
    restored = BatchJobRepository(tmp_path / "jobs.sqlite")["authoritative-layout-job"]

    assert restored.document_bundle is not None
    restored_bundle = restored.document_bundle
    invoice_extraction = restored_bundle.invoice_line_extraction
    schema_extraction = restored_bundle.schema_extraction_results[0]
    candidate_id = invoice_extraction.candidates[0].candidate_id
    observation_ids = invoice_extraction.candidates[0].observation_ids
    assert invoice_extraction.document_id == document.segment_id
    assert invoice_extraction.segment_id == document.segment_id
    assert schema_extraction.line_items[0].candidate_id == candidate_id
    assert restored_bundle.goods_candidates[0].candidate_id == candidate_id
    assert restored_bundle.merged_goods_candidates[0].candidate_id == candidate_id
    assert schema_extraction.line_items[0].observation_ids == observation_ids
    assert restored_bundle.goods_candidates[0].observation_ids == observation_ids
    assert artifact.artifact_id in invoice_extraction.input_artifact_ids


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
