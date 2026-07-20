"""Review approval gate regressions for modern document-bundle jobs."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.batch.approved_snapshot_handoff import (
    ApprovedSnapshotHandoffBlockedError,
)
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor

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


@pytest.mark.asyncio
async def test_modern_bundle_processor_stops_at_review_before_decision_pipeline() -> None:
    """A finalized modern packet must wait for approval without provider work."""

    bundle = _modern_bundle()
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        can_process=True,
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
async def test_pipeline_requires_approval_for_current_invoice_contract() -> None:
    """Defense in depth must reject v2 packet state before all domain providers."""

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
            "invoice_line_extraction_result": "invoice_line_extraction_result.v2",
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
