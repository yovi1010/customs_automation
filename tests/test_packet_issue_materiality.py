"""Materiality, component status, and canonical packet report regressions."""

from __future__ import annotations

from datetime import UTC, datetime
import io
from unittest.mock import patch

from openpyxl import load_workbook
import pytest

from customs_assistant.batch.declaration_packet_review_export import (
    build_declaration_packet_review_export_from_batch,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketCheckOutcome,
    PacketCheckReason,
    PacketCheckStatus,
    PacketConsistencyIssue,
    PacketConsistencyIssueType,
    PacketConsistencyReport,
    PacketConsistencySeverity,
    PacketIssueMateriality,
    merge_packet_consistency_reports,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.document_intelligence.review_summary import build_packet_review_summary
from customs_assistant.batch.document_intelligence.review_queue import build_review_queue


def _issue(issue_id: str) -> PacketConsistencyIssue:
    return PacketConsistencyIssue(
        issue_id=issue_id,
        severity=PacketConsistencySeverity.REVIEW_REQUIRED,
        issue_type=PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT,
        field_keys=["goods.description"],
        affected_documents=["invoice.pdf", "spec.pdf"],
        affected_lines=["line-1"],
        explanation=f"Different wording {issue_id}.",
        question_key="classification:line-1:description",
    )


def test_packet_consistency_deduplicates_by_affected_decision() -> None:
    first = PacketConsistencyReport(issues=[_issue("model-note-a")])
    second = PacketConsistencyReport(issues=[_issue("model-note-b")])

    merged = merge_packet_consistency_reports(first, second)

    assert len(merged.issues) == 1
    assert merged.issues[0].issue_id == "model-note-a"
    assert merged.issues[0].supporting_issue_ids == ["model-note-a", "model-note-b"]
    assert merged.issues[0].audit_explanations == [
        "Different wording model-note-a.",
        "Different wording model-note-b.",
    ]


def test_empty_merge_keeps_failed_component_outcome() -> None:
    merged = merge_packet_consistency_reports(
        PacketConsistencyReport(check_outcomes={
            "deterministic": PacketCheckOutcome(status=PacketCheckStatus.COMPLETED),
        }),
        PacketConsistencyReport(check_outcomes={
            "semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.FAILED,
            ),
        }),
    )

    assert merged.status.value == "not_checked"
    assert merged.check_outcomes["semantic"].status is PacketCheckStatus.NOT_CHECKED
    assert merged.check_outcomes["semantic"].reason is PacketCheckReason.FAILED


def test_informational_findings_remain_audit_only() -> None:
    report = PacketConsistencyReport(issues=[
        PacketConsistencyIssue(
            issue_id="package-description-variance",
            severity=PacketConsistencySeverity.INFO,
            issue_type=PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH,
            materiality=PacketIssueMateriality.INFORMATIONAL,
            field_keys=["package.package_type"],
            affected_documents=["packing.pdf", "cmr.pdf"],
            explanation="Package descriptions differ while totals agree.",
        )
    ])

    queue = build_review_queue(packet_consistency_report=report)

    assert report.issues[0].explanation
    assert queue.items == []


def test_validation_surfaces_material_issue_and_keeps_info_in_canonical_report() -> None:
    from customs_assistant.batch.document_intelligence.models import DocumentBundle

    material = _issue("same-role-seller-conflict")
    informational = PacketConsistencyIssue(
        issue_id="package-description-variance",
        severity=PacketConsistencySeverity.INFO,
        issue_type=PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH,
        materiality=PacketIssueMateriality.INFORMATIONAL,
        field_keys=["package.package_type"],
        affected_documents=["packing.pdf", "cmr.pdf"],
        explanation="Package descriptions differ while totals agree.",
    )
    report = PacketConsistencyReport(issues=[material, informational])

    validation = DocumentValidationEngine().validate(
        DocumentBundle(),
        packet_consistency_report=report,
    )

    assert "packet_consistency:same-role-seller-conflict" in {
        issue.issue_id for issue in validation.issues
    }
    assert "packet_consistency:package-description-variance" not in {
        issue.issue_id for issue in validation.issues
    }
    assert [issue.issue_id for issue in report.issues] == [
        "same-role-seller-conflict", "package-description-variance"
    ]


def test_packet_component_outcomes_survive_job_serialization_and_export() -> None:
    canonical = PacketConsistencyReport(
        status="ready",
        issues=[
            PacketConsistencyIssue(
                issue_id="package-note:description",
                severity=PacketConsistencySeverity.INFO,
                issue_type=PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH,
                materiality=PacketIssueMateriality.INFORMATIONAL,
                field_keys=["package.package_type"],
                affected_documents=["packing.pdf", "cmr.pdf"],
                source_references=[],
                explanation="Package descriptions differ while totals agree.",
            )
        ],
        check_outcomes={
            "deterministic": PacketCheckOutcome(
                status=PacketCheckStatus.COMPLETED,
                issue_count=1,
            ),
            "semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.FAILED,
                explanation="Semantic packet review request failed.",
            ),
        },
    )
    job = BatchJob(
        job_id="packet-report-round-trip",
        packet_consistency_report=canonical,
        packet_review_summary=build_packet_review_summary(
            DocumentValidationReport(status=DocumentValidationStatus.PASS)
        ),
    )

    restored = BatchJob.model_validate_json(job.model_dump_json())
    export = build_declaration_packet_review_export_from_batch(
        batch=restored,
        generated_at=datetime(2026, 9, 23, tzinfo=UTC),
    )

    assert restored.packet_consistency_report == canonical
    assert export.packet_consistency_report == canonical
    assert export.packet_consistency_report.check_outcomes["semantic"].status == PacketCheckStatus.NOT_CHECKED
    assert export.packet_consistency_report.check_outcomes["semantic"].reason == PacketCheckReason.FAILED
    assert export.packet_consistency_report.issues[0].materiality == PacketIssueMateriality.INFORMATIONAL


def test_review_ui_matrix_refreshes_deterministic_checks_and_keeps_current_report() -> None:
    """Fresh checks retain persisted finding IDs while the inputs are unchanged."""

    from app.routes.batch_flow_resolution import comparison_matrix_for_job
    from tests.test_packet_comparison_matrix import _happy_bundle

    canonical = PacketConsistencyReport(
        issues=[
            PacketConsistencyIssue(
                issue_id="party_mismatch:seller",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.PARTY_MISMATCH,
                field_keys=["party.seller"],
                affected_documents=["invoice.pdf", "packing.pdf"],
                explanation="Same-role seller evidence conflicts.",
            )
        ],
    )
    job = BatchJob(
        job_id="canonical-ui-report",
        document_bundle=_happy_bundle(),
        packet_consistency_report=canonical,
    )

    with patch(
        "customs_assistant.batch.document_intelligence.packet_consistency.PacketConsistencyReviewer.review",
        return_value=PacketConsistencyReport(),
    ) as review:
        matrix = comparison_matrix_for_job(job)
        review.assert_called_once()

    seller = next(field for field in matrix.fields if field.field_key == "party.seller")
    assert seller.issue_ids == ["party_mismatch:seller"]


@pytest.mark.asyncio
async def test_precomputed_validation_keeps_canonical_report_through_job_and_workbook() -> None:
    """Finalization propagates one canonical finding into UI state and Excel."""

    from tests.test_batch_processor_document_bundle_pipeline import (
        _processor,
        _run_document_bundle_job,
        _uploaded_invoice,
        hostalen_document_bundle,
    )

    bundle = hostalen_document_bundle()
    selected = bundle.declaration_facts.parties.seller
    selected.value = {"name": "Seller GmbH", "vkn": "1234567890"}
    alternative = selected.model_copy(deep=True)
    alternative.value = {"name": "Seller GmbH", "vkn": "9999999999"}
    bundle.declaration_facts.alternatives.append(alternative)
    supplied_validation = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        can_process=True,
    )

    processor = _processor()
    job = await _run_document_bundle_job(
        processor,
        _uploaded_invoice(bundle, validation_report=supplied_validation),
        job_id="precomputed-validation-canonical-report",
    )

    issue_id = "packet_consistency:party_mismatch:seller"
    assert job.packet_consistency_report is not None
    assert [issue.issue_id for issue in job.document_validation_report.issues].count(issue_id) == 1
    assert [card.issue_id for card in job.packet_review_summary.issues].count(issue_id) == 1
    assert [item.issue_id for item in job.packet_review_queue.items].count(issue_id) == 1
    assert job.packet_review_summary.validation_status is DocumentValidationStatus.REVIEW_REQUIRED
    assert job.packet_review_summary.review_questions
    export = build_declaration_packet_review_export_from_batch(
        batch=job,
        generated_at=datetime(2026, 9, 23, tzinfo=UTC),
    )
    assert [issue.issue_id for issue in export.validation_issues].count(issue_id) == 1
    assert issue_id in {item.issue_id for item in export.open_review_issues}
    assert export.packet_consistency_report == job.packet_consistency_report

    from app.main import _packet_review_workbook_bytes

    workbook_bytes = _packet_review_workbook_bytes(job)
    assert workbook_bytes
    workbook = load_workbook(io.BytesIO(workbook_bytes))
    try:
        validation_ids = {
            row[0]
            for row in workbook["Validation Issues"].iter_rows(min_row=2, values_only=True)
        }
        assert issue_id in validation_ids
        comparison_records = list(
            workbook["Packet Comparison"].iter_rows(min_row=2, values_only=True)
        )
        assert any(row[0] == "party_mismatch:seller" for row in comparison_records)
        check_records = list(workbook["Packet Checks"].iter_rows(min_row=2, values_only=True))
        checks_by_component = {row[0]: row for row in check_records}
        assert checks_by_component["deterministic"][1] == "completed"
        assert checks_by_component["semantic"][1] == "not_checked"
        assert checks_by_component["semantic"][2] in {"disabled", "failed"}
    finally:
        workbook.close()
