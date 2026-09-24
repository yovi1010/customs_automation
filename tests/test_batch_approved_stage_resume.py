"""Durable post-approval decision-stage resume regressions."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from customs_assistant.batch.action_readiness import (
    BatchWorkflowAction,
    build_action_readiness,
)
from customs_assistant.batch.approved_snapshot_handoff import (
    build_approved_extraction_snapshot_handoff,
)
from customs_assistant.batch.decision_pipeline import BatchDecisionPipelineResult
from customs_assistant.batch.decision_synthesis import BatchDecisionSynthesis
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.snapshots import SnapshotIssue
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityBlockedError,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import (
    ApprovedStageResumeStatus,
    BatchJob,
    BatchReviewerOverrideRecord,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
    UploadedInvoice,
)
from customs_assistant.batch.orchestration import (
    BatchJobRepository,
    LeaseLostError,
    StageState,
)
from customs_assistant.batch.processor import (
    ApprovedStageResumeBlockedError,
    BatchProcessor,
)
from app.routes.batch_review_surface import (
    append_packet_review_command,
    approve_packet_after_flow_diffs,
)

from .batch_set1_helpers import (
    FakeClassifier,
    hostalen_classification_result,
    hostalen_document_bundle,
)
from .test_batch_processor_document_bundle_pipeline import (
    FakeExpansionProvider,
    FakeTaricRiskProvider,
    FakeValuationProvider,
)


def _approved_job(job_id: str = "approved-job") -> tuple[BatchJob, BatchDecisionPipelineResult]:
    bundle = hostalen_document_bundle().model_copy(
        update={
            "schema_extraction_results": [
                SchemaExtractionResult(
                    schema_version="schema_extraction_result.v2",
                    run_id="run-approved-resume",
                    document_id="commercial_invoice.pdf",
                    extractor_profile_version="candidate_r3.contract.v1",
                    status=ExtractionRunStatus.COMPLETE,
                    coverage=ExtractionCoverageReport(
                        status=ExtractionRunStatus.COMPLETE,
                        line_state=InvoiceLineExtractionState.COMPLETE,
                        source_anchor_check_passed=True,
                    ),
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ]
        },
        deep=True,
    )
    validation = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        can_process=True,
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id=job_id,
        owner_id="owner-1",
        bundle=bundle,
        validation_report=validation,
    )
    snapshot = ledger.current_snapshot
    ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="owner-1",
        reason="Reviewed packet is ready for decisions.",
        approved_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        primary_goods_document_id=bundle.primary_goods_document_id,
        entity_graph=bundle.entity_graph,
        document_records=bundle.documents,
    )
    handoff = build_approved_extraction_snapshot_handoff(
        ledger=ledger,
        normalization=normalization,
        bundle=bundle,
        command_log=command_log,
    )
    assert handoff.status == "ready"
    lines = list(handoff.normalized_lines)
    items = [
        ProcessedLineItem(
            line_number=index,
            line_id=line.line_id,
            source_line_id=line.source_line_id,
            description=line.description,
        )
        for index, line in enumerate(lines, start=1)
    ]
    result = BatchDecisionPipelineResult(
        normalized_lines=lines,
        processed_items=items,
        synthesis=BatchDecisionSynthesis(shipment_id=bundle.bundle_id),
        approved_snapshot_handoff=handoff,
        line_set_integrity=LineSetIntegrityReport(
            status=LineSetIntegrityStatus.READY,
        ),
    )
    job = BatchJob(
        job_id=job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
        status=JobStatus.AWAITING_REVIEW,
        document_bundle=bundle,
        document_validation_report=validation,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    return job, result


def _processor(repository: BatchJobRepository, result: BatchDecisionPipelineResult) -> BatchProcessor:
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    processor.decision_pipeline.run = AsyncMock(return_value=result)
    return processor


@pytest.mark.asyncio
async def test_blocked_refresh_persists_current_integrity_diagnostic(tmp_path) -> None:
    """Failed refresh replaces any previous ready report with its actual blocker."""
    from customs_assistant.batch.line_set_integrity import LineSetIntegrityIssue
    repository = BatchJobRepository(tmp_path / "blocked.sqlite")
    job, result = _approved_job("diagnostic-refresh")
    job.line_set_integrity = LineSetIntegrityReport(status="ready")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    report = LineSetIntegrityReport(status="blocked", issues=(LineSetIntegrityIssue(
        issue_id="synthetic.block", code="unmatched_source_rows", severity="blocking",
        affected_source_line_ids=("goods-2",), reason="Missing source row.",
        reviewer_action="Restore goods-2 before retry.",
    ),))
    processor.decision_pipeline.run = AsyncMock(side_effect=LineSetIntegrityBlockedError(report))
    with pytest.raises(ApprovedStageResumeBlockedError):
        await processor.resume_approved_job(job.job_id, owner_id="owner-1", tenant_id="tenant-1")
    persisted = repository.get_scoped(job.job_id, owner_id="owner-1", tenant_id="tenant-1")
    assert persisted.line_set_integrity == report
    assert persisted.status == JobStatus.AWAITING_REVIEW


def test_failed_draft_inputs_keep_source_taric_and_eur_customs_value() -> None:
    """A blocked decision refresh should still show reviewed source values."""

    job, _result = _approved_job("failed-draft-source-values")
    job.items = []
    job.status = JobStatus.AWAITING_REVIEW
    job.error = "Line-set integrity requires review before decisions resume."

    job.restore_failed_draft_inputs()

    assert job.items
    assert job.items[0].taric_code == "39012090"
    assert job.items[0].invoice_value == 25712.5
    assert job.items[0].customs_value == 25712.5


def test_failed_draft_overlay_restores_source_values_on_stale_rows() -> None:
    """Failed refresh fallback enriches stale rows without changing invalidation."""

    job, _result = _approved_job("failed-draft-stale-values")
    row = job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    job.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="decl-line-001",
            source_line_id=row.line_id,
            description=row.description,
            invoice_value=25712.5,
            currency="EUR",
        )
    ]
    job.status = JobStatus.AWAITING_REVIEW
    job.error = "Line-set integrity requires review before decisions resume."

    job.restore_failed_draft_inputs()
    assert job.items[0].taric_code is None
    assert job.items[0].customs_value is None

    job.restore_failed_draft_inputs(overlay_existing=True)

    assert job.items[0].taric_code == "39012090"
    assert job.items[0].customs_value == 25712.5


@pytest.mark.asyncio
async def test_ocr_confirmed_ready_packet_continues_to_classified_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Final OCR confirmation must not introduce a second hidden approval stop."""

    job, result = _approved_job("ocr-confirmed-ready")
    assert job.packet_snapshot_ledger is not None
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.model_copy(
        update={"approvals": (), "audit_events": ()}
    )
    result = result.model_copy(
        update={
            "processed_items": [
                result.processed_items[0].model_copy(
                    update={
                        "taric_code": "3904220090",
                        "origin_country": "BE",
                        "status": ItemStatus.SUCCESS,
                    }
                )
            ]
        }
    )
    processor = BatchProcessor(requests_per_minute=999)
    processor.jobs[job.job_id] = job
    processor.decision_pipeline.run = AsyncMock(return_value=result)
    monkeypatch.setattr(
        "customs_assistant.batch.processor.build_material_approval_gate",
        lambda _job: SimpleNamespace(can_approve=True, blockers=()),
    )
    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"synthetic",
        ocr_verified=True,
        document_bundle=job.document_bundle,
        document_validation_report=job.document_validation_report,
    )

    with patch("customs_assistant.batch.processor.threading.Thread.start"):
        assert processor.start_reserved_job(job.job_id, invoice) is True

    started = processor.get_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    assert started is not None
    assert started.packet_snapshot_ledger is not None
    assert started.packet_snapshot_ledger.active_approval is None

    await processor._process_job(job.job_id, invoice)

    completed = processor.get_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    assert completed is not None
    assert completed.status is JobStatus.COMPLETE
    assert completed.packet_snapshot_ledger is not None
    assert completed.packet_snapshot_ledger.active_approval is not None
    assert completed.items[0].taric_code == "3904220090"
    assert completed.items[0].origin_country == "BE"


@pytest.mark.asyncio
async def test_ocr_confirmation_waits_for_review_when_snapshot_still_has_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A divergent aggregate gate must never force approval of a blocked snapshot."""

    job, result = _approved_job("ocr-confirmed-blocked-snapshot")
    assert job.packet_snapshot_ledger is not None
    current = job.packet_snapshot_ledger.current_snapshot.model_copy(
        update={
            "issues": (
                SnapshotIssue(
                    issue_id="material-source-conflict",
                    severity="blocking",
                ),
            )
        }
    )
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.model_copy(
        update={
            "snapshots": (current,),
            "approvals": (),
            "audit_events": (),
        }
    )
    processor = BatchProcessor(requests_per_minute=999)
    processor.jobs[job.job_id] = job
    processor.decision_pipeline.run = AsyncMock(return_value=result)
    monkeypatch.setattr(
        "customs_assistant.batch.processor.build_material_approval_gate",
        lambda _job: SimpleNamespace(can_approve=True, blockers=()),
    )
    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"synthetic",
        ocr_verified=True,
        document_bundle=job.document_bundle,
        document_validation_report=job.document_validation_report,
    )

    await processor._process_job(job.job_id, invoice)

    waiting = processor.get_job(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )
    assert waiting is not None
    assert waiting.status is JobStatus.AWAITING_REVIEW
    assert waiting.error is None
    assert waiting.packet_snapshot_ledger is not None
    assert waiting.packet_snapshot_ledger.active_approval is None
    processor.decision_pipeline.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_approved_blocked_before_decision_job_can_resume(tmp_path) -> None:
    """A packet blocked at the approval boundary must resume after exact approval."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("approved-blocked-before-decision")
    job.status = JobStatus.BLOCKED_BEFORE_DECISION
    repository[job.job_id] = job
    processor = _processor(repository, result)

    resumed = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert resumed.status is ApprovedStageResumeStatus.COMPLETED
    assert resumed.job_status is JobStatus.COMPLETE


@pytest.mark.asyncio
async def test_decision_stage_inconsistency_does_not_stop_after_packet_approval(
    tmp_path,
) -> None:
    """Packet approval waives decision-stage conflicts so draft resume can run."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("approved-decision-conflict")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    gate = SimpleNamespace(
        blockers=(
            SimpleNamespace(
                issue_id="bundle_conflict:seller",
                blocks_stage="decision",
            ),
        )
    )

    with patch(
        "customs_assistant.batch.processor.build_material_approval_gate",
        return_value=gate,
    ):
        resumed = await processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )

    assert resumed.status is ApprovedStageResumeStatus.COMPLETED
    processor.decision_pipeline.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_approved_resume_runs_real_pipeline_with_only_fake_domain_providers(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, _ = _approved_job("real-approved-resume")
    repository[job.job_id] = job
    classifier = FakeClassifier(hostalen_classification_result())
    processor = BatchProcessor(
        job_repository=repository,
        requests_per_minute=999,
        declaration_classifier=classifier,
        document_code_expansion_provider=FakeExpansionProvider(),
        declaration_valuation_provider=FakeValuationProvider(),
        declaration_taric_risk_provider=FakeTaricRiskProvider(),
    )

    resumed = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert resumed.status is ApprovedStageResumeStatus.COMPLETED
    assert resumed.job_status is JobStatus.COMPLETE
    assert len(classifier.items) == 1
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    assert len(persisted.normalized_declaration_lines) == 1
    assert persisted.approved_extraction_handoff is not None
    assert persisted.approved_extraction_handoff.status == "ready"
    assert persisted.line_set_integrity is not None
    assert persisted.line_set_integrity.status == "ready"
    assert not persisted.decision_outputs_stale
    assert persisted.error is None
    first_stage = processor.stage_orchestrator.enqueue(
        persisted.job_id,
        "approved_decision_pipeline",
        processor._approved_stage_resume_request(persisted),
        stage_version="approved_decision_pipeline.v1",
    )
    assert first_stage.state is StageState.COMPLETED
    prior_revision = persisted.packet_snapshot_ledger.current_snapshot
    assert append_packet_review_command(
        persisted, actor_id="reviewer-1", expected_revision=persisted.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=persisted.items[0].source_line_id, field_key="description",
        description="HDPE resin granules grade R85", reason="Correct product identity",
        idempotency_key="real-pipeline-description-edit",
    )
    assert persisted.items[0].taric_code is None
    approve_packet_after_flow_diffs(persisted, actor_id="reviewer-1", reason="Approve corrected source row")
    repository[persisted.job_id] = persisted
    await processor.resume_approved_job(persisted.job_id, owner_id="owner-1", tenant_id="tenant-1")
    refreshed = repository.get_scoped(persisted.job_id, owner_id="owner-1", tenant_id="tenant-1")
    assert refreshed.decision_output_snapshot_id != prior_revision.snapshot_id
    assert refreshed.decision_output_snapshot_sha256 == refreshed.packet_snapshot_ledger.current_snapshot.content_sha256
    assert not refreshed.decision_outputs_stale
    assert refreshed.error is None
    assert refreshed.line_set_integrity is not None
    assert refreshed.line_set_integrity.status == "ready"
    assert refreshed.normalized_declaration_lines[0].description == "HDPE resin granules grade R85"
    assert len(refreshed.decision_output_history) == 1


@pytest.mark.asyncio
async def test_approved_resume_persists_once_and_survives_processor_restart(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job()
    repository[job.job_id] = job
    first = _processor(repository, result)

    completed = await first.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert completed.status is ApprovedStageResumeStatus.COMPLETED
    assert completed.job_status is JobStatus.COMPLETE
    first.decision_pipeline.run.assert_awaited_once()
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    assert persisted.status is JobStatus.COMPLETE
    assert persisted.approved_extraction_handoff is not None
    assert persisted.approved_extraction_handoff.status == "ready"

    restarted = _processor(repository, result)
    restarted.decision_pipeline.run = AsyncMock(
        side_effect=AssertionError("completed approved stage must not run twice")
    )
    duplicate = await restarted.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert duplicate.status is ApprovedStageResumeStatus.ALREADY_COMPLETED
    assert duplicate.job_status is JobStatus.COMPLETE
    restarted.decision_pipeline.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_completed_draft_can_refresh_against_a_current_approval(tmp_path) -> None:
    """A completed job remains runnable when its current approved input is new."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("completed-revision-refresh")
    job.status = JobStatus.COMPLETE
    repository[job.job_id] = job
    processor = _processor(repository, result)

    refreshed = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert refreshed.status is ApprovedStageResumeStatus.COMPLETED
    assert refreshed.job_status is JobStatus.COMPLETE
    processor.decision_pipeline.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_manual_item_overrides_arriving_during_worker_survive_result_commit(tmp_path) -> None:
    """A worker result cannot erase a reviewer override saved after it started."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("manual-override-during-refresh")
    job.items = [result.processed_items[0].model_copy(deep=True)]
    job.items[0].status = ItemStatus.SUCCESS
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_run(**_: object) -> BatchDecisionPipelineResult:
        started.set()
        await release.wait()
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=blocked_run)
    worker = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await started.wait()

    revised = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert revised is not None
    item = revised.items[0]
    item.origin_country = "JP"
    item.customs_value = 420.0
    item.duty_rate = 3.0
    item.duty_rate_override = 3.0
    item.duty_amount = 12.6
    item.user_edited = True
    item.origin_override_records.append(
        BatchReviewerOverrideRecord(
            override_id="origin-during-worker",
            field_path="origin_country",
            new_value="JP",
            reviewer_identity="reviewer-1",
            reason="flow_draft_manual_override",
        )
    )
    item.valuation_override_records.extend(
        (
            BatchReviewerOverrideRecord(
                override_id="value-during-worker",
                field_path="customs_value",
                new_value="420",
                reviewer_identity="reviewer-1",
                reason="flow_draft_manual_override",
            ),
            BatchReviewerOverrideRecord(
                override_id="duty-during-worker",
                field_path="duty_rate_override",
                new_value="3",
                reviewer_identity="reviewer-1",
                reason="flow_draft_manual_override",
            ),
        )
    )
    repository.save_item(revised, item_index=0)

    release.set()
    await worker

    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    preserved = persisted.items[0]
    assert preserved.origin_country == "JP"
    assert preserved.customs_value == 420.0
    assert preserved.duty_rate_override == 3.0
    assert preserved.duty_amount == 12.6
    assert {record.override_id for record in preserved.origin_override_records} == {
        "origin-during-worker"
    }
    assert {record.override_id for record in preserved.valuation_override_records} == {
        "value-during-worker",
        "duty-during-worker",
    }


def test_schedule_retries_review_wait_approved_stage(tmp_path) -> None:
    """A parked approved-decision stage can be retried after the reviewer proceeds."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("review-wait-retry")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    processor._launch_approved_job_resume = lambda _request: False

    first = processor.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert first.status is ApprovedStageResumeStatus.IN_PROGRESS
    queued = processor.stage_orchestrator.recoverable()[0]
    claimed = processor.stage_orchestrator.claim(
        queued.job_id,
        queued.stage,
        queued.input_key,
        "test-review-wait",
        lease_seconds=60,
    )
    assert claimed is not None
    processor.stage_orchestrator.wait_for_review(claimed)

    retried = processor.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert retried.status is ApprovedStageResumeStatus.IN_PROGRESS
    queued = processor.stage_orchestrator.recoverable()
    assert queued
    assert queued[0].state is StageState.QUEUED


@pytest.mark.asyncio
async def test_scheduled_approval_survives_restart_before_worker_launch(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("scheduled-restart-job")
    repository[job.job_id] = job
    first = _processor(repository, result)
    first._launch_approved_job_resume = lambda _request: False

    scheduled = first.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert scheduled.status is ApprovedStageResumeStatus.IN_PROGRESS
    assert len(first.stage_orchestrator.recoverable()) == 1

    restarted = _processor(repository, result)
    assert restarted.recover_pending_jobs() == 1
    for _attempt in range(100):
        persisted = repository.get_scoped(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
        if persisted is not None and persisted.status is JobStatus.COMPLETE:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("recovered approved decision stage did not complete")

    restarted.decision_pipeline.run.assert_awaited_once()


@pytest.mark.parametrize("legacy", [False, True])
def test_revised_completed_draft_recovers_only_its_current_input_key(tmp_path, legacy: bool) -> None:
    """Restart recovery ignores N and relaunches the distinct current N+1 key."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("revised-complete-recovery")
    assert result.approved_snapshot_handoff is not None
    job.status = JobStatus.COMPLETE
    job.approved_extraction_handoff = None if legacy else result.approved_snapshot_handoff
    repository[job.job_id] = job
    first = _processor(repository, result)
    first._launch_approved_job_resume = lambda _request: False
    old_request = first._approved_stage_resume_request(job)
    old_stage = first.stage_orchestrator.enqueue(
        job.job_id,
        "approved_decision_pipeline",
        old_request,
        stage_version="approved_decision_pipeline.v1",
    )

    revised = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert revised is not None
    assert revised.packet_snapshot_ledger is not None
    assert revised.packet_review_command_log is not None
    row = revised.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert append_packet_review_command(
        revised,
        actor_id="reviewer-1",
        expected_revision=revised.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=row.line_id,
        field_key="description",
        description="Restart-safe revised synthetic item",
        reason="flow_draft_goods_edit",
        idempotency_key="revised-complete-recovery-edit",
    )
    assert approve_packet_after_flow_diffs(
        revised, actor_id="reviewer-1", reason="flow_draft_refresh"
    )
    current_approval = revised.packet_snapshot_ledger.active_approval
    assert current_approval is not None
    repository[revised.job_id] = revised
    scheduled = first.schedule_approved_job_resume(
        revised.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert scheduled.status is ApprovedStageResumeStatus.IN_PROGRESS
    current_stage = first.stage_orchestrator.enqueue(
        revised.job_id,
        "approved_decision_pipeline",
        first._approved_stage_resume_request(revised),
        stage_version="approved_decision_pipeline.v1",
    )
    assert current_stage.input_key != old_stage.input_key

    restarted = _processor(repository, result)
    launch = Mock(return_value=True)
    restarted._launch_approved_job_resume = launch

    assert restarted.recover_pending_jobs() == 1
    launch.assert_called_once()
    request = launch.call_args.args[0]
    assert request.approval_id == current_approval.approval_id
    assert request.snapshot_sha256 == current_approval.snapshot_sha256


def test_recovery_does_not_relaunch_queued_approval_for_completed_job(tmp_path) -> None:
    """A duplicate queued approval must not revive a packet that already completed."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("completed-approval-recovery")
    repository[job.job_id] = job
    first = _processor(repository, result)
    first._launch_approved_job_resume = lambda _request: False
    first.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    job.status = JobStatus.COMPLETE
    job.approved_extraction_handoff = result.approved_snapshot_handoff
    repository[job.job_id] = job

    restarted = _processor(repository, result)
    launch = Mock(return_value=True)
    restarted._launch_approved_job_resume = launch

    assert restarted.recover_pending_jobs() == 0
    launch.assert_not_called()


def test_duplicate_approval_schedules_share_one_local_worker(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("duplicate-schedule-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = threading.Event()
    release = threading.Event()

    async def blocked_run(**_: object) -> BatchDecisionPipelineResult:
        started.set()
        await asyncio.to_thread(release.wait)
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=blocked_run)
    first = processor.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert started.wait(timeout=5)
    running = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert running is not None
    assert running.status is JobStatus.PROCESSING
    duplicate = processor.schedule_approved_job_resume(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    release.set()
    for _attempt in range(100):
        persisted = repository.get_scoped(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
        if persisted is not None and persisted.status is JobStatus.COMPLETE:
            break
        time.sleep(0.01)
    else:
        raise AssertionError("scheduled approved decision stage did not complete")

    assert first.status is ApprovedStageResumeStatus.IN_PROGRESS
    assert duplicate.status is ApprovedStageResumeStatus.IN_PROGRESS
    assert processor.decision_pipeline.run.await_count == 1


@pytest.mark.asyncio
async def test_provider_failure_is_reviewable_and_retryable_without_payload_leak(
    tmp_path,
) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("retryable-approved-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    processor.decision_pipeline.run = AsyncMock(
        side_effect=RuntimeError("provider payload must stay private")
    )

    with pytest.raises(RuntimeError, match="provider payload"):
        await processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )

    failed = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert failed is not None
    assert failed.status is JobStatus.AWAITING_REVIEW
    assert failed.error == "Approved decision processing failed. Saved inputs are preserved; retry the calculation."
    assert "provider payload" not in failed.error
    assert len(processor.stage_orchestrator.recoverable()) == 1

    processor.decision_pipeline.run = AsyncMock(return_value=result)
    retried = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert retried.status is ApprovedStageResumeStatus.COMPLETED
    processor.decision_pipeline.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_duplicate_resume_calls_decision_pipeline_once(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("concurrent-approved-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_run(**_: object) -> BatchDecisionPipelineResult:
        started.set()
        await release.wait()
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=blocked_run)
    first_task = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await started.wait()

    duplicate = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    release.set()
    first = await first_task

    assert duplicate.status is ApprovedStageResumeStatus.IN_PROGRESS
    assert first.status is ApprovedStageResumeStatus.COMPLETED
    processor.decision_pipeline.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_slow_approved_pipeline_renews_lease_before_competing_retry(
    tmp_path,
    monkeypatch,
) -> None:
    import customs_assistant.batch.processor as processor_module

    monkeypatch.setattr(processor_module, "_STAGE_LEASE_SECONDS", 0.2)
    monkeypatch.setattr(processor_module, "_STAGE_HEARTBEAT_INTERVAL_SECONDS", 0.02)
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("heartbeat-approved-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = asyncio.Event()
    release = asyncio.Event()
    provider_calls = 0

    async def slow_run(**_: object) -> BatchDecisionPipelineResult:
        nonlocal provider_calls
        provider_calls += 1
        started.set()
        await release.wait()
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=slow_run)
    first = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await started.wait()
    await asyncio.sleep(0.35)
    duplicate = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    try:
        await asyncio.sleep(0.02)
        assert provider_calls == 1
    finally:
        release.set()
        await asyncio.gather(first, duplicate, return_exceptions=True)


@pytest.mark.asyncio
async def test_forced_approved_lease_loss_cancels_provider_and_prevents_commit(
    tmp_path,
    monkeypatch,
) -> None:
    import customs_assistant.batch.processor as processor_module

    monkeypatch.setattr(processor_module, "_STAGE_HEARTBEAT_INTERVAL_SECONDS", 0.01)
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("forced-lease-loss-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_run(**_: object) -> BatchDecisionPipelineResult:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=slow_run)
    running = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await started.wait()
    current = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert current is not None
    request = processor._approved_stage_resume_request(current)
    stage = processor.stage_orchestrator.enqueue(
        job.job_id,
        processor_module._APPROVED_DECISION_STAGE,
        request,
        stage_version=processor_module._APPROVED_DECISION_STAGE_VERSION,
    )
    processor.stage_orchestrator.cancel(job.job_id, stage.stage, stage.input_key)

    with pytest.raises(LeaseLostError):
        await running

    assert cancelled.is_set()
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    assert persisted.items == []
    assert persisted.normalized_declaration_lines == []
    assert processor.stage_orchestrator.get(
        job.job_id,
        stage.stage,
        stage.input_key,
    ).state is StageState.CANCELLED


@pytest.mark.asyncio
async def test_expired_dead_worker_lease_can_be_recovered_once(
    tmp_path,
    monkeypatch,
) -> None:
    import customs_assistant.batch.processor as processor_module

    monkeypatch.setattr(processor_module, "_STAGE_LEASE_SECONDS", 0.05)
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("expired-worker-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    request = processor._approved_stage_resume_request(job)
    stage = processor.stage_orchestrator.enqueue(
        job.job_id,
        processor_module._APPROVED_DECISION_STAGE,
        request,
        stage_version=processor_module._APPROVED_DECISION_STAGE_VERSION,
    )
    abandoned = processor.stage_orchestrator.claim(
        job.job_id,
        stage.stage,
        stage.input_key,
        "dead-worker",
        lease_seconds=0.05,
    )
    assert abandoned is not None
    await asyncio.sleep(0.08)

    recovered = await processor.resume_approved_job(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    assert recovered.status is ApprovedStageResumeStatus.COMPLETED
    processor.decision_pipeline.run.assert_awaited_once()
    completed = processor.stage_orchestrator.get(
        job.job_id,
        stage.stage,
        stage.input_key,
    )
    assert completed.state is StageState.COMPLETED
    assert completed.attempt_count == 2


@pytest.mark.asyncio
async def test_approval_change_during_provider_work_cannot_commit_stale_results(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("approval-race-job")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_run(**_: object) -> BatchDecisionPipelineResult:
        started.set()
        await release.wait()
        return result

    processor.decision_pipeline.run = AsyncMock(side_effect=blocked_run)
    resume = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await started.wait()
    changed = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert changed is not None
    assert changed.packet_snapshot_ledger is not None
    active = changed.packet_snapshot_ledger.active_approval
    assert active is not None
    changed.packet_snapshot_ledger = changed.packet_snapshot_ledger.reopen(
        snapshot_id=active.snapshot_id,
        actor_id="reviewer-2",
        owner_id="owner-1",
        reason="Source correction invalidated the prior approval.",
        reopened_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    repository[changed.job_id] = changed
    release.set()

    with pytest.raises(ApprovedStageResumeBlockedError) as stale:
        await resume

    assert stale.value.issue_id == "approved_resume.stale_approval"
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    assert persisted.status is JobStatus.AWAITING_REVIEW
    assert persisted.packet_snapshot_ledger is not None
    assert persisted.packet_snapshot_ledger.active_approval is None
    assert persisted.normalized_declaration_lines == []


@pytest.mark.asyncio
async def test_stale_worker_does_not_replace_newer_approved_refresh_state(tmp_path) -> None:
    """Revision N cannot mark N+1 stale or commit after N+1 is approved."""

    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("approval-refresh-race")
    repository[job.job_id] = job
    processor = _processor(repository, result)
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    calls = 0

    async def staged_run(**_: object) -> BatchDecisionPipelineResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_started.set()
            await release_first.wait()
            return result
        second_started.set()
        await release_second.wait()
        return next_result

    processor.decision_pipeline.run = AsyncMock(side_effect=staged_run)
    first = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await first_started.wait()

    revised = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert revised is not None
    assert revised.packet_snapshot_ledger is not None
    assert revised.packet_review_command_log is not None
    row = revised.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert append_packet_review_command(
        revised,
        actor_id="reviewer-2",
        expected_revision=revised.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=row.line_id,
        field_key="description",
        description="Revision N plus one synthetic item",
        reason="flow_draft_goods_edit",
        idempotency_key="approval-refresh-race-edit",
    )
    assert approve_packet_after_flow_diffs(
        revised,
        actor_id="reviewer-2",
        reason="flow_draft_refresh",
    )
    current_approval = revised.packet_snapshot_ledger.active_approval
    assert current_approval is not None
    assert result.approved_snapshot_handoff is not None
    next_result = result.model_copy(
        update={
            "approved_snapshot_handoff": result.approved_snapshot_handoff.model_copy(
                update={
                    "approval_id": current_approval.approval_id,
                    "snapshot_id": current_approval.snapshot_id,
                    "snapshot_sha256": current_approval.snapshot_sha256,
                }
            )
        }
    )
    repository[revised.job_id] = revised

    second = asyncio.create_task(
        processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )
    )
    await second_started.wait()
    release_first.set()
    with pytest.raises(ApprovedStageResumeBlockedError) as stale:
        await first
    assert stale.value.issue_id == "approved_resume.stale_approval"

    pending = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert pending is not None
    assert pending.status is JobStatus.PROCESSING
    assert pending.error is None

    release_second.set()
    completed = await second
    assert completed.status is ApprovedStageResumeStatus.COMPLETED
    persisted = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert persisted is not None
    assert persisted.status is JobStatus.COMPLETE


@pytest.mark.asyncio
async def test_resume_fails_closed_for_missing_stale_or_wrong_owner_approval(tmp_path) -> None:
    repository = BatchJobRepository(tmp_path / "batch.sqlite")
    job, result = _approved_job("blocked-approved-job")
    assert job.packet_snapshot_ledger is not None
    approval = job.packet_snapshot_ledger.active_approval
    assert approval is not None
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.reopen(
        snapshot_id=approval.snapshot_id,
        actor_id="reviewer-1",
        owner_id="owner-1",
        reason="Correction required after approval.",
        reopened_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    job.status = JobStatus.PROCESSING
    repository[job.job_id] = job
    processor = _processor(repository, result)

    with pytest.raises(PermissionError):
        await processor.resume_approved_job(
            job.job_id,
            owner_id="owner-2",
            tenant_id="tenant-1",
        )
    with pytest.raises(ApprovedStageResumeBlockedError) as stale:
        await processor.resume_approved_job(
            job.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )

    assert stale.value.issue_id == "approved_resume.stale_approval"
    processor.decision_pipeline.run.assert_not_awaited()
    reopened = repository.get_scoped(
        job.job_id,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    assert reopened is not None
    assert reopened.status is JobStatus.AWAITING_REVIEW

    missing, missing_result = _approved_job("missing-approved-job")
    assert missing.packet_snapshot_ledger is not None
    missing.packet_snapshot_ledger = missing.packet_snapshot_ledger.model_copy(
        update={"approvals": (), "audit_events": ()},
        deep=True,
    )
    repository[missing.job_id] = missing
    missing_processor = _processor(repository, missing_result)

    with pytest.raises(ApprovedStageResumeBlockedError) as unapproved:
        await missing_processor.resume_approved_job(
            missing.job_id,
            owner_id="owner-1",
            tenant_id="tenant-1",
        )

    assert unapproved.value.issue_id == "approved_resume.snapshot_not_approved"
    missing_processor.decision_pipeline.run.assert_not_awaited()


def test_approved_resume_contract_projects_decision_action_readiness() -> None:
    """The action projection must reuse the existing approved-stage contracts."""

    job, result = _approved_job("action-readiness-approved-job")
    job.approved_extraction_handoff = result.approved_snapshot_handoff
    job.line_set_integrity = result.line_set_integrity

    readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)

    assert readiness.allowed is True
    assert readiness.blockers == []
