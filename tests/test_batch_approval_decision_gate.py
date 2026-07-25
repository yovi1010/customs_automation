"""Review approval gate regressions for modern document-bundle jobs."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_surface,
)
from customs_assistant.batch.approved_snapshot_handoff import (
    ApprovedSnapshotHandoffBlockedError,
)
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentType,
    DocumentValidationIssue,
    DocumentValidationSeverity,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    MaterialApprovalStatus,
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PacketReviewIssueSection,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
    SnapshotIssue,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.observations import ExactCustomsNumber

from .batch_set1_helpers import hostalen_document_bundle


def _modern_bundle():
    """Return a passing fixture marked with the current schema extraction contract."""

    extraction = SchemaExtractionResult(
        schema_version="schema_extraction_result.v2",
        run_id="run-review-gate",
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
    return hostalen_document_bundle().model_copy(
        update={"schema_extraction_results": [extraction]},
        deep=True,
    )


def _gate_job(
    *,
    reviewed_rows: tuple[ReviewedGoodsRow, ...] = (),
    snapshot_issues: tuple[SnapshotIssue, ...] = (),
) -> BatchJob:
    """Return a material-gate job with one current immutable review snapshot."""

    bundle = _modern_bundle()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-material-gate",
        packet_id="material-gate-job",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"reconciled_bundle": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=reviewed_rows,
        issues=snapshot_issues,
        actor_id="packet-pipeline",
        created_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    return BatchJob(
        job_id="material-gate-job",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="material-gate-job",
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )


def test_material_gate_honors_resolved_packet_queue_issue() -> None:
    """An explicit warning resolution may resolve the matching validation issue."""

    job = _gate_job(
        snapshot_issues=(
            SnapshotIssue(
                issue_id="confirmation_required:invoice-total",
                severity="warning",
            ),
        )
    )
    job.packet_review_queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id="confirmation_required:invoice-total",
                source_type="validation",
                severity="review_required",
                section=PacketReviewIssueSection.TOTALS,
                title="Confirm invoice total",
                message="Confirm the invoice total.",
                field_keys=["invoice.total_amount"],
                status="resolved",
            )
        ]
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="confirmation_required:invoice-total",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
                message="Confirm the invoice total.",
            )
        ],
    )

    with patch.object(DocumentValidationEngine, "validate_for_approval", return_value=report):
        gate = build_material_approval_gate(job)
        surface = build_packet_review_surface(job)
        approved = append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet",
            reason="Resolved queue item reviewed",
        )

    assert gate.status is MaterialApprovalStatus.READY
    assert gate.blockers == ()
    assert surface.blocker_ids == ()
    assert surface.can_approve is True
    assert approved is True
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is not None
    assert job.packet_snapshot_ledger.current_snapshot.unresolved_blocking_issue_ids == ()


def test_material_gate_does_not_treat_still_failing_correction_as_resolved() -> None:
    """A corrected label cannot hide an issue still emitted by current validation."""

    issue_id = "package_row_incomplete:package-row-1"
    job = _gate_job(
        snapshot_issues=(SnapshotIssue(issue_id=issue_id, severity="blocking"),)
    )
    job.packet_review_queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id=issue_id,
                source_type="validation",
                severity="blocking",
                section=PacketReviewIssueSection.PACKING,
                title="Complete package row",
                message="The package row is incomplete.",
                field_keys=["package.rows[package-row-1].net_weight"],
                status="corrected",
            )
        ]
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        can_process=False,
        blocking_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id=issue_id,
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="package.rows[package-row-1].net_weight",
                message="The package row is incomplete.",
            )
        ],
    )

    with patch.object(DocumentValidationEngine, "validate_for_approval", return_value=report):
        gate = build_material_approval_gate(job)

    assert issue_id in {blocker.issue_id for blocker in gate.blockers}
    assert gate.status is MaterialApprovalStatus.NEEDS_REVIEW


def test_source_bound_reviewed_row_satisfies_invoice_line_coverage() -> None:
    """A promoted source-bound row must satisfy the material line coverage check."""

    row = ReviewedGoodsRow(
        line_id="reviewed-line-1",
        description="PVC INOVYN 267RC",
        line_value=ExactCustomsNumber.parse("20250", locale="en-US", currency="EUR"),
        currency="EUR",
        observation_ids=("obs-invoice-row-1",),
    )
    job = _gate_job(reviewed_rows=(row,))
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        can_process=False,
        blocking_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="invoice_line_coverage_incomplete",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="goods.line_items",
                message="Invoice line coverage is incomplete.",
            )
        ],
    )

    with patch.object(DocumentValidationEngine, "validate_for_approval", return_value=report):
        gate = build_material_approval_gate(job)

    assert gate.status is MaterialApprovalStatus.READY
    assert gate.blockers == ()


def test_confirmed_document_resolves_its_ocr_routing_review() -> None:
    """A hidden OCR-routing item must not block an explicitly confirmed document."""

    bundle = _modern_bundle()
    document = bundle.documents[0]
    issue_id = f"ocr_routing_review:{document.filename}"
    job = _gate_job(
        snapshot_issues=(SnapshotIssue(issue_id=issue_id, severity="warning"),)
    )
    assert job.document_bundle is not None
    job.document_bundle.documents[0] = job.document_bundle.documents[0].model_copy(
        update={"reviewer_confirmed": True}
    )
    job.packet_review_queue = ReviewQueue(
        items=[
            ReviewQueueItem(
                issue_id=issue_id,
                source_type="ocr_quality",
                severity="review_required",
                section=PacketReviewIssueSection.OCR_QUALITY,
                title="OCR quality review",
                message="Review the OCR routing.",
                affected_documents=[document.filename],
                field_keys=["ocr.routing"],
                status="open",
            )
        ]
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id=issue_id,
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="ocr.routing",
                document=document.filename,
                message="Review the OCR routing.",
            )
        ],
    )

    with patch.object(DocumentValidationEngine, "validate_for_approval", return_value=report):
        gate = build_material_approval_gate(job)

    assert gate.status is MaterialApprovalStatus.READY
    assert gate.blockers == ()


def test_authoritative_bundle_conflict_allows_approval_but_blocks_decisions() -> None:
    """A real cross-document conflict appears after evidence approval, before models."""

    issue_id = "bundle_conflict:invoice-goods-value"
    job = _gate_job(
        snapshot_issues=(SnapshotIssue(issue_id=issue_id, severity="warning"),)
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id=issue_id,
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.goods_value",
                message="Two authoritative invoice values require a reviewer choice.",
            )
        ],
    )

    with patch.object(DocumentValidationEngine, "validate_for_approval", return_value=report):
        gate = build_material_approval_gate(job)

    assert gate.can_approve is True
    assert len(gate.blockers) == 1
    assert gate.blockers[0].blocks_stage == "decision"


@pytest.mark.asyncio
async def test_modern_bundle_processor_stops_at_review_before_decision_pipeline() -> None:
    """A finalized modern packet must wait for approval without provider work."""

    bundle = _modern_bundle()
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        can_process=False,
        blocking_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="invoice_line_value_mismatch:goods-001",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="goods.line_items",
                message="The extracted line value needs reviewer correction.",
            )
        ],
    )
    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=validation_report,
    )
    processor = BatchProcessor(requests_per_minute=999)
    processor.decision_pipeline.run = AsyncMock(
        side_effect=AssertionError("decision pipeline must not run before review approval")
    )
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("modern bundles must not use legacy extraction")
    )
    processor.jobs["review-gated-job"] = BatchJob(
        job_id="review-gated-job",
        owner_id="owner-1",
    )

    with patch.object(
        DocumentValidationEngine,
        "validate_pre_decision",
        return_value=validation_report,
    ):
        await processor._process_job("review-gated-job", invoice)

    job = processor.jobs["review-gated-job"]
    assert job.status is JobStatus.AWAITING_REVIEW
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is None
    assert job.approved_extraction_handoff is not None
    assert job.approved_extraction_handoff.status == "needs_review"
    assert set(job.approved_extraction_handoff.domain_states.model_dump().values()) == {
        "not_checked"
    }
    assert job.items == []
    assert job.normalized_declaration_lines == []
    assert job.packet_decision_trace is None
    assert job.provider_report == []
    processor.decision_pipeline.run.assert_not_awaited()
    processor.extractor.extract_items.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipeline_requires_approval_for_current_schema_contract() -> None:
    """Defense in depth must reject current schema state before all domain providers."""

    bundle = hostalen_document_bundle()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-current-unapproved",
        packet_id=bundle.bundle_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"reconciled_bundle": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        schema_versions={
            "document_bundle": "document_bundle.v1",
            "schema_extraction_result": "schema_extraction_result.v2",
        },
        actor_id="packet-pipeline",
        created_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )
    providers = [AsyncMock(name=name) for name in (
        "classifier",
        "document_code_expansion",
        "valuation",
        "origin",
        "taric",
    )]

    with pytest.raises(ApprovedSnapshotHandoffBlockedError) as raised:
        await BatchDecisionPipeline().run(
            job=job,
            document_bundle=bundle,
            classifier=providers[0],
            document_code_expansion_provider=providers[1],
            valuation_provider=providers[2],
            origin_rule_provider=providers[3],
            taric_risk_provider=providers[4],
        )

    handoff = raised.value.handoff
    assert handoff.status == "needs_review"
    assert handoff.issues[0].issue_id == "approved_handoff.snapshot_not_approved"
    assert set(handoff.domain_states.model_dump().values()) == {"not_checked"}
    assert all(provider.mock_calls == [] for provider in providers)
