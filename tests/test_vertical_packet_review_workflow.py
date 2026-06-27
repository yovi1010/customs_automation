"""Vertical acceptance scaffold for the future packet-review workflow.

Target end-to-end flow:
fixture/upload boundary -> validation -> packet status -> grouping -> export.

This file intentionally starts with the synthetic golden packet fixtures from
T003/#352 and marks missing product pieces as strict xfail placeholders. Later
tickets can remove those xfail markers as packet review summary, grouping, and
export contracts land.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

import pytest

from customs_assistant.batch.document_intelligence import DocumentValidationStatus
from tests.fixtures.golden_packet_fixtures import (
    GoldenPacketFixture,
    build_all_golden_packet_fixtures,
    build_blocked_golden_packet,
    build_happy_path_golden_packet,
    build_review_required_golden_packet,
)


PacketStatus = Literal["ready", "needs_review", "blocked"]

TARGET_PACKET_REVIEW_FLOW = (
    "fixture_upload_boundary",
    "validation",
    "packet_status",
    "grouping",
    "export",
)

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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Future packet-review summary should group declaration lines by tariff "
        "candidate before export."
    ),
)
def test_future_packet_review_groups_lines_by_tariff_candidate() -> None:
    """Placeholder for deterministic grouping by tariff candidate."""

    from customs_assistant.batch.packet_review import build_packet_review_summary

    summary = build_packet_review_summary(build_happy_path_golden_packet())

    assert [(group.taric_code, group.member_line_ids) for group in summary.groups] == [
        ("3901209000", ("decl-line-001",)),
        ("3902100000", ("decl-line-002",)),
    ]
    assert [group.group_id for group in summary.groups] == [
        "tariff-candidate-3901209000",
        "tariff-candidate-3902100000",
    ]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Future packet-review export should carry packet status, validation "
        "issues, grouping, and audit provenance into an exportable artifact."
    ),
)
def test_future_packet_review_export_preserves_status_issues_groups_and_audit() -> None:
    """Placeholder for the packet-review export DTO/workbook boundary."""

    from customs_assistant.batch.packet_review_export import build_packet_review_export

    export = build_packet_review_export(build_review_required_golden_packet())

    assert export.packet_status == "needs_review"
    assert [issue.issue_id for issue in export.validation_issues] == [
        "ocr_quality:synthetic_invoice.pdf",
        "invoice_total_mismatch",
    ]
    assert [group.group_id for group in export.tariff_groups] == [
        "tariff-candidate-3901209000",
    ]
    assert export.workbook_bytes
    assert export.audit_metadata.fixture_id == "golden_packet_review_required"
    assert export.audit_metadata.workflow == TARGET_PACKET_REVIEW_FLOW


def _upload_boundary_from_fixture(fixture: GoldenPacketFixture) -> PacketUploadBoundary:
    return PacketUploadBoundary(
        fixture_id=fixture.fixture_id,
        packet_id=fixture.document_bundle.bundle_id,
        document_filenames=tuple(
            document.filename for document in fixture.document_bundle.documents
        ),
        normalized_line_ids=tuple(line.line_id for line in fixture.normalized_lines),
        validation_status=fixture.validation_report.status,
        packet_status=cast(PacketStatus, fixture.packet_status),
    )
