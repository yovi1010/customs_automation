"""SET8-006 material packet approval gate regressions."""

from datetime import UTC, datetime

import pytest
from fasthtml.core import to_xml

from app.components.batch_review_surface import render_packet_review_surface
from app.routes.batch_review_surface import (
    append_packet_review_command,
    build_packet_review_surface,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    MaterialApprovalStatus,
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    FieldVerificationVerdict,
    GoodsLineCandidate,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType, ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.review_queue import build_review_queue
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.models import EvidenceConflict
from customs_assistant.core.observations import ExactCustomsNumber


def _zero_row_set8_job() -> BatchJob:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="set8-snapshot-0",
        packet_id="SET_8",
        owner_id="synthetic-owner",
        revision=0,
        base_artifact_hashes={"ocr": "8" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    bundle = DocumentBundle(
        bundle_id="SET_8",
        documents=[
            DocumentRecord(
                document_id="set8-primary-invoice",
                segment_id="set8-primary-segment",
                filename="SET_8_synthetic_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
                page_range=[1],
            )
        ],
        primary_goods_document="SET_8_synthetic_invoice.pdf",
        primary_goods_document_id="set8-primary-invoice",
    )
    return BatchJob(
        job_id="SET_8",
        owner_id="synthetic-owner",
        document_bundle=bundle,
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="SET_8",
            owner_id="synthetic-owner",
        ).add_snapshot(snapshot),
    )


def test_set8_zero_row_primary_invoice_is_not_approvable() -> None:
    """A selected invoice with no extracted rows must fail closed."""

    job = _zero_row_set8_job()

    gate = build_material_approval_gate(job)

    assert gate.status is MaterialApprovalStatus.BLOCKED
    assert gate.can_approve is False
    assert {item.issue_id for item in gate.blockers} >= {
        "invoice_line_extraction_not_checked",
        "pre_decision_no_normalized_goods_lines",
    }
    with pytest.raises(ValueError, match="packet approval is blocked"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet",
            reason="Unsafe approval attempt",
        )
    assert job.packet_review_command_log is None
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is None


def test_manual_review_row_uses_command_log_provenance_and_allows_reasoning() -> None:
    """A reviewer-entered row is attributable without a forged OCR observation."""

    job = _zero_row_set8_job()
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="manual-row-1",
        reason="Entered from visible primary invoice row",
        description="Synthetic phosphoric acid",
        line_value="20250.00",
        currency="EUR",
        manual_entry=True,
    )

    gate = build_material_approval_gate(job)

    assert gate.can_approve is True
    assert gate.status in {MaterialApprovalStatus.READY, MaterialApprovalStatus.NEEDS_REVIEW}
    assert not any(
        item.issue_id.startswith("reviewed_row_source_anchor_missing:")
        for item in gate.blockers
    )
    row = job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0]
    assert row == ReviewedGoodsRow(
        line_id="manual-row-1",
        description="Synthetic phosphoric acid",
        line_value=ExactCustomsNumber.parse("20250.00", locale="en", currency="EUR"),
        currency="EUR",
    )


def test_stale_downstream_artifact_does_not_create_a_human_review_problem() -> None:
    """Expected reruns stay audit metadata and do not change the approval gate."""

    job = _zero_row_set8_job()
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="manual-row-1",
        reason="Entered from the visible primary invoice row.",
        description="Synthetic phosphoric acid",
        line_value="20250.00",
        currency="EUR",
        manual_entry=True,
    )
    baseline = build_material_approval_gate(job)
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.derived_snapshot_artifacts = [
        DerivedArtifact(
            artifact_id="stale-classification",
            kind=DerivedArtifactKind.CLASSIFICATION,
            input_snapshot_id=snapshot.snapshot_id,
            input_snapshot_sha256=snapshot.content_sha256,
            dependency_sha256="a" * 64,
            algorithm_version="test.v1",
            stale=True,
            stale_reason="reviewer changed an upstream fact",
        )
    ]

    gate = build_material_approval_gate(job)

    assert gate.status is baseline.status
    assert gate.can_approve is baseline.can_approve
    assert not any(
        item.issue_id.startswith("derived_artifact_stale:")
        for item in gate.blockers
    )


def test_corrected_queue_conflict_does_not_block_decision_resume() -> None:
    """A reviewer-corrected conflict must not cancel the approved handoff."""

    job = _zero_row_set8_job()
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="manual-row-1",
        reason="Entered from the visible primary invoice row.",
        description="Synthetic phosphoric acid",
        line_value="20250.00",
        currency="EUR",
        manual_entry=True,
    )
    assert job.document_bundle is not None
    job.document_bundle.conflicts = [
        EvidenceConflict(
            field_key="invoice.goods_value",
            values=["20250.00", "20000.00"],
            explanation="Choose the authoritative invoice goods value.",
        )
    ]
    validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="bundle_conflict:1",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.goods_value",
                message="Choose the authoritative invoice goods value.",
            )
        ],
    )
    review_queue = build_review_queue(validation_report)
    job.document_validation_report = validation_report
    job.packet_review_queue = review_queue.model_copy(
        update={
            "items": [
                item.model_copy(update={"status": "corrected"})
                for item in review_queue.items
            ]
        }
    )

    gate = build_material_approval_gate(job)

    assert gate.can_approve is True
    assert "bundle_conflict:1" not in {item.issue_id for item in gate.blockers}


def test_approval_control_names_canonical_decision_count_and_first_source_focus() -> None:
    """The disabled control should expose actionable grouped blocker evidence."""

    surface = build_packet_review_surface(_zero_row_set8_job())
    html = to_xml(render_packet_review_surface(surface))

    assert surface.can_approve is False
    assert surface.approval_blockers
    assert surface.decisions
    assert f'data-approval-blocker-count="{len(surface.decisions)}"' in html
    assert 'data-approval-blocker="' not in html
    assert f'data-packet-decision="{surface.decisions[0].decision_id}"' in html
    assert f'href="{surface.decisions[0].focus_href}"' in html
    assert 'aria-disabled="true"' in html


def test_missing_bundle_renders_not_checked_instead_of_ready() -> None:
    """No canonical material check may render as ready or issue-free."""

    job = _zero_row_set8_job().model_copy(update={"document_bundle": None})
    surface = build_packet_review_surface(job)
    html = to_xml(render_packet_review_surface(surface))

    assert surface.readiness == "not_checked"
    assert surface.can_approve is False
    assert "packet_material_validation_not_checked" in html
    assert "Material approval checks passed" not in html


@pytest.mark.parametrize(
    ("extraction_update", "expected_issue"),
    [
        ({"status": ExtractionRunStatus.FAILED}, "invoice_line_extraction_failed"),
        (
            {"status": ExtractionRunStatus.NEEDS_REVIEW},
            "invoice_line_coverage_incomplete",
        ),
        (
            {
                "status": ExtractionRunStatus.COMPLETE,
                "coverage_invariants_passed": True,
                "candidates": [
                    GoodsLineCandidate(
                        candidate_id="set8-row-1",
                        description="Synthetic phosphoric acid",
                        verification_status=FieldVerificationVerdict.DISPUTED,
                    )
                ],
            },
            "invoice_material_verifier_dispute",
        ),
    ],
)
def test_failed_incomplete_and_disputed_extraction_states_block_approval(
    extraction_update: dict[str, object],
    expected_issue: str,
) -> None:
    """Every named material extraction failure remains an approval blocker."""

    job = _zero_row_set8_job()
    assert job.document_bundle is not None
    extraction = job.document_bundle.invoice_line_extraction.model_copy(
        update=extraction_update,
        deep=True,
    )
    job.document_bundle = job.document_bundle.model_copy(
        update={"invoice_line_extraction": extraction},
        deep=True,
    )

    gate = build_material_approval_gate(job)

    assert gate.can_approve is False
    assert expected_issue in {item.issue_id for item in gate.blockers}
