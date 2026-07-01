"""Vertical acceptance tests for the packet-review workflow.

Target end-to-end flow:
fixture/upload boundary -> validation -> packet status -> grouping -> export.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, cast

import pytest
from openpyxl import load_workbook

from customs_assistant.batch.declaration_export import build_declaration_export_package
from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricDownstreamStatus,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_group_classification_summary import (
    GroupClassificationQuestionSource,
    GroupClassificationSummaryStatus,
    build_group_classification_summaries,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    group_declaration_lines_for_review,
)
from customs_assistant.batch.declaration_packet_review_export import (
    DeclarationPacketReviewAuditMetadata,
    build_declaration_packet_review_export,
)
from customs_assistant.batch.document_intelligence import (
    DocumentValidationStatus,
    PacketReviewIssueSection,
    PacketReviewStatus,
    build_packet_review_summary,
)
from tests.fixtures.golden_packet_fixtures import (
    GoldenPacketFixture,
    build_all_golden_packet_fixtures,
    build_blocked_golden_packet,
    build_happy_path_golden_packet,
    build_review_required_golden_packet,
)

if TYPE_CHECKING:
    from openpyxl.workbook.workbook import Workbook


PacketStatus = Literal["ready", "needs_review", "blocked"]

TARGET_PACKET_REVIEW_FLOW = (
    "fixture_upload_boundary",
    "validation",
    "packet_status",
    "grouping",
    "export",
)
FIXED_EXPORT_TIMESTAMP = datetime(2026, 6, 27, 9, 30, tzinfo=UTC)
BASE_WORKBOOK_SHEETS = [
    "Declaration Lines",
    "EUCDM Field Map",
    "Evidence Dossier",
]
PACKET_REVIEW_WORKBOOK_SHEETS = [
    "Packet Summary",
    "Line Groups",
    "Validation Issues",
    "Classification Review",
    "TARIC NTM Status",
    "Review Issues",
    "Correction Events",
]

PACKET_STATUS_BY_VALIDATION: dict[DocumentValidationStatus, PacketStatus] = {
    DocumentValidationStatus.PASS: "ready",
    DocumentValidationStatus.REVIEW_REQUIRED: "needs_review",
    DocumentValidationStatus.BLOCKED: "blocked",
}


@dataclass(frozen=True)
class PacketUploadBoundary:
    """Test-only shape for the synthetic upload boundary used by this scaffold."""

    fixture_id: str
    packet_id: str
    document_filenames: tuple[str, ...]
    normalized_line_ids: tuple[str, ...]
    validation_status: DocumentValidationStatus
    packet_status: PacketStatus


def test_vertical_packet_review_scaffold_documents_target_flow() -> None:
    """The scaffold names the future vertical workflow boundary explicitly."""

    assert TARGET_PACKET_REVIEW_FLOW == (
        "fixture_upload_boundary",
        "validation",
        "packet_status",
        "grouping",
        "export",
    )


@pytest.mark.parametrize(
    "fixture",
    build_all_golden_packet_fixtures(),
    ids=lambda fixture: fixture.fixture_id,
)
def test_fixture_upload_validation_and_packet_status_boundary(
    fixture: GoldenPacketFixture,
) -> None:
    """Golden fixtures execute the current upload, validation, and status boundary."""

    upload = _upload_boundary_from_fixture(fixture)

    assert upload.fixture_id == fixture.fixture_id
    assert upload.packet_id == fixture.document_bundle.bundle_id
    assert upload.document_filenames
    assert all(filename.startswith("synthetic_") for filename in upload.document_filenames)
    assert upload.normalized_line_ids == tuple(
        line.line_id for line in fixture.normalized_lines
    )
    assert upload.validation_status == fixture.validation_report.status
    assert upload.packet_status == fixture.packet_status
    assert upload.packet_status == PACKET_STATUS_BY_VALIDATION[upload.validation_status]


def test_review_and_blocked_packets_preserve_reviewable_issue_evidence() -> None:
    """Review-required and blocked fixtures keep issue IDs, fields, and actions."""

    review_required = build_review_required_golden_packet()
    blocked = build_blocked_golden_packet()

    assert review_required.validation_report.can_process is True
    assert review_required.packet_status == "needs_review"
    assert [issue.issue_id for issue in review_required.validation_report.issues] == [
        "ocr_quality:synthetic_invoice.pdf",
        "invoice_total_mismatch",
    ]
    assert {
        issue.field_key for issue in review_required.validation_report.issues
    } == {"ocr.quality", "invoice.total_amount"}
    assert all(
        issue.evidence_snippets and issue.suggested_action
        for issue in review_required.validation_report.issues
    )

    assert blocked.validation_report.can_process is False
    assert blocked.packet_status == "blocked"
    assert [issue.issue_id for issue in blocked.validation_report.issues] == [
        "multiple_primary_goods_invoices",
        "missing_classification_code:decl-line-blocked-001",
    ]
    assert {
        action.action_id
        for workbench in blocked.classification_workbenches
        for action in workbench.review_actions
    } == {"select_primary_invoice"}


def test_packet_review_groups_lines_by_tariff_candidate() -> None:
    """Golden happy-path lines group deterministically by selected TARIC candidate."""

    fixture = build_happy_path_golden_packet()

    groups = group_declaration_lines_for_review(
        fixture.normalized_lines,
        fixture.classification_workbenches,
    )

    assert [
        (
            group.group_id,
            group.grouping_code_source,
            group.grouping_code,
            group.line_ids,
            str(group.total_value),
            group.currency,
            group.review_required,
        )
        for group in groups
    ] == [
        (
            "dlrg-91b90f08d178",
            DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            "3901209000",
            ["decl-line-001"],
            "1250.00",
            "EUR",
            False,
        ),
        (
            "dlrg-ce1e7d7651d0",
            DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            "3902100000",
            ["decl-line-002"],
            "690.00",
            "EUR",
            False,
        ),
    ]


def test_golden_packet_review_export_acceptance_flow() -> None:
    """Review-required golden packet flows through summary, grouping, and export."""

    fixture = build_review_required_golden_packet()

    packet_summary = build_packet_review_summary(fixture.validation_report)
    assert packet_summary.status is PacketReviewStatus.NEEDS_REVIEW
    assert packet_summary.validation_status is DocumentValidationStatus.REVIEW_REQUIRED
    assert packet_summary.can_process is True
    assert packet_summary.issue_count == 2
    assert packet_summary.blocking_issue_count == 0
    assert packet_summary.review_issue_count == 2
    assert [section.section for section in packet_summary.issue_sections] == [
        PacketReviewIssueSection.OCR_QUALITY,
        PacketReviewIssueSection.TOTALS,
    ]
    assert [issue.issue_id for issue in packet_summary.issues] == [
        "ocr_quality:synthetic_invoice.pdf",
        "invoice_total_mismatch",
    ]

    line_groups = group_declaration_lines_for_review(
        fixture.normalized_lines,
        fixture.classification_workbenches,
    )
    assert [
        (
            group.group_id,
            group.grouping_code_source,
            group.grouping_code,
            group.normalized_description_family,
            group.line_ids,
            group.line_count,
            str(group.total_value),
            group.currency,
        )
        for group in line_groups
    ] == [
        (
            "dlrg-91b90f08d178",
            DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            "3901209000",
            "synthetic hdpe resin granules",
            ["decl-line-review-001"],
            1,
            "1250.00",
            "EUR",
        )
    ]

    classification_summaries = build_group_classification_summaries(
        line_groups,
        fixture.classification_workbenches,
    )
    classification_summary = classification_summaries[0]
    assert classification_summary.status is GroupClassificationSummaryStatus.BLOCKED
    assert classification_summary.review_required is True
    assert classification_summary.selected_candidate is not None
    assert classification_summary.selected_candidate.taric_code == "3901209000"
    assert classification_summary.missing_attributes == [
        "review-confirmed OCR density evidence"
    ]
    assert [question.source for question in classification_summary.review_questions] == [
        GroupClassificationQuestionSource.MISSING_ATTRIBUTE,
        GroupClassificationQuestionSource.REVIEW_ACTION,
    ]
    assert [question.question for question in classification_summary.review_questions] == [
        "What is the review-confirmed OCR density evidence for the products in this group?",
        "Confirm density evidence: Density is present but OCR quality requires reviewer confirmation.",
    ]

    taric_ntm_statuses = build_group_taric_enrichment_statuses(line_groups, [])
    assert [
        (
            status.group_id,
            status.member_line_ids,
            status.status,
            status.review_required,
            status.missing_line_ids,
            status.review_reasons,
        )
        for status in taric_ntm_statuses
    ] == [
        (
            "dlrg-91b90f08d178",
            ["decl-line-review-001"],
            DeclarationGroupTaricDownstreamStatus.NOT_CHECKED,
            True,
            ["decl-line-review-001"],
            [
                "TARIC/NTM enrichment is missing for line IDs: decl-line-review-001."
            ],
        )
    ]

    export = build_declaration_packet_review_export(
        job_id="job-golden-review-required",
        shipment_id=fixture.document_bundle.bundle_id,
        generated_at=FIXED_EXPORT_TIMESTAMP,
        packet_summary=packet_summary,
        line_groups=line_groups,
        group_classification_summaries=classification_summaries,
        taric_ntm_statuses=taric_ntm_statuses,
        export_warnings=[
            "Synthetic vertical acceptance fixture; no live TARIC/NTM enrichment was called."
        ],
        audit_metadata=DeclarationPacketReviewAuditMetadata(
            source="synthetic_test_fixture",
            source_id="vertical_packet_review_workflow",
            workflow=">".join(TARGET_PACKET_REVIEW_FLOW),
            correlation_id="corr-golden-review-required",
            fixture_id=fixture.fixture_id,
            notes=["Synthetic data only; human reviewer must confirm before filing."],
            attributes={"ticket": "T308"},
        ),
    )

    assert export.packet_summary.status is PacketReviewStatus.NEEDS_REVIEW
    assert [issue.issue_id for issue in export.validation_issues] == [
        "ocr_quality:synthetic_invoice.pdf",
        "invoice_total_mismatch",
    ]
    assert [section.section for section in export.validation_issue_sections] == [
        PacketReviewIssueSection.OCR_QUALITY,
        PacketReviewIssueSection.TOTALS,
    ]
    assert [group.group_id for group in export.line_groups] == ["dlrg-91b90f08d178"]
    assert [summary.status for summary in export.group_classification_summaries] == [
        GroupClassificationSummaryStatus.BLOCKED
    ]
    assert [status.status for status in export.taric_ntm_statuses] == [
        DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    ]
    assert export.audit_metadata.fixture_id == "golden_packet_review_required"
    assert export.audit_metadata.workflow == ">".join(TARGET_PACKET_REVIEW_FLOW)

    package = build_declaration_export_package(
        declaration_id=fixture.document_bundle.bundle_id,
        lines=fixture.normalized_lines,
        classifications=fixture.classification_workbenches,
        packet_review_export=export,
    )

    assert package.excel_bytes.startswith(b"PK")
    assert package.broker_package_bytes.startswith(b"PK")
    assert {file.path for file in package.manifest.files} == {
        "declaration.csv",
        "declaration.xlsx",
        "audit.json",
        "eucdm_field_map.json",
        "sad_ready.json",
        "cds_ready.json",
        "evidence_dossier.json",
    }
    audit_payload = json.loads(package.audit_json)
    assert audit_payload["declaration_id"] == "golden-review-packet"
    assert audit_payload["schema_version"] == "SPR-060.declaration_export.v1"
    assert len(audit_payload["field_map"]) > 0

    workbook = _load_workbook(package.excel_bytes)
    try:
        assert workbook.sheetnames == [
            *BASE_WORKBOOK_SHEETS,
            *PACKET_REVIEW_WORKBOOK_SHEETS,
        ]
        assert _sheet_records(workbook, "Packet Summary") == [
            {
                "Job ID": "job-golden-review-required",
                "Shipment ID": "golden-review-packet",
                "Generated At": "2026-06-27T09:30:00+00:00",
                "Packet Status": "needs_review",
                "Packet Readiness Status": "not_checked",
                "Packet Readiness Reason": None,
                "Validation Status": "review_required",
                "Can Process": "true",
                "Issue Count": 2,
                "Blocking Issue Count": 0,
                "Review Issue Count": 2,
                "Requires Primary Invoice Confirmation": "false",
                "Open Blocking Issue IDs": None,
                "Open Review Issue IDs": None,
                "Human Attention Warning": None,
                "Export Warnings": (
                    "Synthetic vertical acceptance fixture; no live TARIC/NTM "
                    "enrichment was called."
                ),
                "Audit Source": "synthetic_test_fixture",
                "Audit Source ID": "vertical_packet_review_workflow",
                "Correlation ID": "corr-golden-review-required",
                "Fixture ID": "golden_packet_review_required",
                "Audit Notes": (
                    "Synthetic data only; human reviewer must confirm before filing."
                ),
            }
        ]
        assert [row["Section"] for row in _sheet_records(workbook, "Validation Issues")] == [
            "ocr_quality",
            "totals",
        ]
        assert _sheet_records(workbook, "Line Groups") == [
            {
                "Group ID": "dlrg-91b90f08d178",
                "Grouping Code Source": "selected_taric",
                "Grouping Code": "3901209000",
                "Description Family": "synthetic hdpe resin granules",
                "Line IDs": "decl-line-review-001",
                "Line Count": 1,
                "Total Value": "1250.00",
                "Currency": "EUR",
                "Review Required": "false",
                "Review Reasons": None,
            }
        ]
        classification_rows = _sheet_records(workbook, "Classification Review")
        assert classification_rows[0]["Status"] == "blocked"
        assert classification_rows[0]["Selected TARIC Code"] == "3901209000"
        assert classification_rows[0]["Review Questions"] == (
            "What is the review-confirmed OCR density evidence for the products in this group?; "
            "Confirm density evidence: Density is present but OCR quality requires reviewer confirmation."
        )
        taric_rows = _sheet_records(workbook, "TARIC NTM Status")
        assert taric_rows == [
            {
                "Group ID": "dlrg-91b90f08d178",
                "Member Line IDs": "decl-line-review-001",
                "Status": "not_checked",
                "Review Required": "true",
                "Missing Line IDs": "decl-line-review-001",
                "Line TARIC Codes": None,
                "Measure Risks": None,
                "Additional Codes": None,
                "Preferential Opportunities": None,
                "Review Actions": None,
                "Blocking Action Count": 0,
                "Regulatory Summaries": None,
                "Review Reasons": (
                    "TARIC/NTM enrichment is missing for line IDs: decl-line-review-001."
                ),
            }
        ]
    finally:
        workbook.close()


def _upload_boundary_from_fixture(fixture: GoldenPacketFixture) -> PacketUploadBoundary:
    return PacketUploadBoundary(
        fixture_id=fixture.fixture_id,
        packet_id=fixture.document_bundle.bundle_id,
        document_filenames=tuple(
            document.filename for document in fixture.document_bundle.documents
        ),
        normalized_line_ids=tuple(line.line_id for line in fixture.normalized_lines),
        validation_status=fixture.validation_report.status,
        packet_status=cast("PacketStatus", fixture.packet_status),
    )


def _load_workbook(excel_bytes: bytes) -> Workbook:
    return load_workbook(io.BytesIO(excel_bytes))


def _sheet_records(workbook: Workbook, sheet_name: str) -> list[dict[str, object]]:
    worksheet = workbook[sheet_name]
    rows = list(worksheet.iter_rows(values_only=True))
    headers = [str(header) for header in rows[0]]
    return [
        {header: value for header, value in zip(headers, row, strict=True)}
        for row in rows[1:]
    ]
