"""Tests for packet-review sheets in declaration workbook exports."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from decimal import Decimal

from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_export import build_declaration_export_package
from customs_assistant.batch.declaration_group_classification import (
    build_declaration_group_taric_override,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_group_classification_summary import (
    build_group_classification_summaries,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_packet_review_export import (
    DeclarationPacketReviewAuditMetadata,
    DeclarationPacketReviewExport,
    build_declaration_packet_review_export,
)
from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    build_packet_review_summary,
)
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
)
from customs_assistant.core.models import ConfidenceLevel, TaricMeasureRisk
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

FIXED_TIMESTAMP = datetime(2026, 6, 27, 9, 30, tzinfo=UTC)
BASE_SHEETS = ["Declaration Lines", "EUCDM Field Map", "Evidence Dossier"]
PACKET_REVIEW_SHEETS = [
    "Packet Summary",
    "Line Groups",
    "Validation Issues",
    "Classification Review",
    "TARIC NTM Status",
    "Review Issues",
    "Correction Events",
]


def test_declaration_workbook_keeps_existing_sheets_without_packet_review() -> None:
    """Existing workbook sheets are not renamed or expanded by default."""

    package = build_declaration_export_package(
        declaration_id="decl-review-001",
        lines=[_line("line-001")],
    )

    workbook = _load_workbook(package.excel_bytes)

    assert workbook.sheetnames == BASE_SHEETS
    workbook.close()


def test_declaration_workbook_adds_packet_review_sheets_with_details() -> None:
    """Packet-review export data is appended to the existing declaration workbook."""

    packet_review_export = _packet_review_export()
    package = build_declaration_export_package(
        declaration_id="decl-review-001",
        lines=[_line("line-001"), _line("line-002")],
        packet_review_export=packet_review_export,
    )

    workbook = _load_workbook(package.excel_bytes)

    assert workbook.sheetnames == [*BASE_SHEETS, *PACKET_REVIEW_SHEETS]

    packet_summary = _sheet_records(workbook, "Packet Summary")
    assert packet_summary == [
        {
            "Job ID": "job-review-001",
            "Shipment ID": "shipment-review-001",
            "Generated At": "2026-06-27T09:30:00+00:00",
            "Packet Status": "blocked",
            "Packet Readiness Status": "not_checked",
            "Packet Readiness Reason": None,
            "Validation Status": "blocked",
            "Can Process": "false",
            "Issue Count": 1,
            "Blocking Issue Count": 1,
            "Review Issue Count": 0,
            "Requires Primary Invoice Confirmation": "true",
            "Open Blocking Issue IDs": None,
            "Open Review Issue IDs": None,
            "Human Attention Warning": None,
            "Export Warnings": "Synthetic packet has review blockers.",
            "Audit Source": "synthetic_test_fixture",
            "Audit Source ID": "packet-review-workbook",
            "Correlation ID": "corr-review-001",
            "Fixture ID": "synthetic_packet_review_workbook",
            "Audit Notes": "Synthetic data only.",
        }
    ]

    validation_issues = _sheet_records(workbook, "Validation Issues")
    assert validation_issues == [
        {
            "Issue ID": "missing_primary_goods_invoice",
            "Section": "primary_invoice",
            "Severity": "blocking",
            "Field Key": "document.primary_goods_document",
            "Document": "synthetic_invoice.pdf",
            "Page Range": "1",
            "Message": "No primary goods invoice selected.",
            "Evidence Snippets": "No primary invoice marker found.",
            "Suggested Action": "Select the primary goods invoice before export.",
        }
    ]

    line_groups = _sheet_records(workbook, "Line Groups")
    assert line_groups == [
        {
            "Group ID": "group-synthetic-polymer",
            "Grouping Code Source": "selected_taric",
            "Grouping Code": "3901209000",
            "Description Family": "synthetic polymer",
            "Line IDs": "line-001; line-002",
            "Line Count": 2,
            "Total Value": "1250.00",
            "Currency": "EUR",
            "Review Required": "true",
            "Review Reasons": "Synthetic group requires classification review.",
        }
    ]

    classification_review = _sheet_records(workbook, "Classification Review")
    assert classification_review[0]["Selected TARIC Code"] == "3901209000"
    assert classification_review[0]["Top Candidate Codes"] == "3901209000"
    assert classification_review[0]["Review Questions"] == (
        "What is the polymer density for the products in this group?"
    )
    assert classification_review[0]["Override TARIC Code"] == "3917211010"
    assert classification_review[0]["Override Reviewer"] == "classification-lead"
    assert classification_review[0]["Override Downstream TARIC/NTM Status"] == "not_checked"

    taric_status = _sheet_records(workbook, "TARIC NTM Status")
    assert taric_status[0]["Status"] == "needs_review"
    assert taric_status[0]["Review Required"] == "true"
    assert taric_status[0]["Measure Risks"] == "surveillance: Import surveillance (review_required)"
    assert taric_status[0]["Review Actions"] == (
        "Manual TARIC signoff [manual_signoff]: Synthetic surveillance measure requires reviewer signoff."
    )
    assert taric_status[0]["Regulatory Summaries"] == (
        "MFN duty 6.5%; surveillance measure requires review.; "
        "MFN duty 6.5%; no TARIC/NTM risks."
    )
    assert _sheet_records(workbook, "Review Issues") == []
    assert _sheet_records(workbook, "Correction Events") == []

    workbook.close()


def test_packet_review_empty_sections_still_create_headers() -> None:
    """Optional packet-review sections are represented by header-only sheets."""

    empty_packet_review_export = build_declaration_packet_review_export(
        job_id="job-empty",
        shipment_id="shipment-empty",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(
            DocumentValidationReport(status=DocumentValidationStatus.PASS)
        ),
    )
    package = build_declaration_export_package(
        declaration_id="decl-review-empty",
        lines=[_line("line-001")],
        packet_review_export=empty_packet_review_export,
    )

    workbook = _load_workbook(package.excel_bytes)

    assert workbook.sheetnames == [*BASE_SHEETS, *PACKET_REVIEW_SHEETS]
    assert _header_row(workbook, "Line Groups") == [
        "Group ID",
        "Grouping Code Source",
        "Grouping Code",
        "Description Family",
        "Line IDs",
        "Line Count",
        "Total Value",
        "Currency",
        "Review Required",
        "Review Reasons",
    ]
    assert workbook["Line Groups"].max_row == 1
    assert workbook["Validation Issues"].max_row == 1
    assert workbook["Classification Review"].max_row == 1
    assert workbook["TARIC NTM Status"].max_row == 1
    assert workbook["Review Issues"].max_row == 1
    assert workbook["Correction Events"].max_row == 1

    workbook.close()


def test_packet_review_workbook_rows_are_deterministic_with_fixed_data() -> None:
    """The same fixed packet-review export data yields repeatable workbook rows."""

    first = _workbook_snapshot(
        build_declaration_export_package(
            declaration_id="decl-review-001",
            lines=[_line("line-001"), _line("line-002")],
            packet_review_export=_packet_review_export(),
        ).excel_bytes
    )
    second = _workbook_snapshot(
        build_declaration_export_package(
            declaration_id="decl-review-001",
            lines=[_line("line-001"), _line("line-002")],
            packet_review_export=_packet_review_export(),
        ).excel_bytes
    )

    assert first == second


def _packet_review_export() -> DeclarationPacketReviewExport:
    group = _group()
    workbenches = [_workbench("line-001"), _workbench("line-002", second_line=True)]
    group_summaries = build_group_classification_summaries([group], workbenches)
    manual_override = build_declaration_group_taric_override(
        group,
        workbenches,
        taric_code="3917211010",
        reviewer="classification-lead",
        reason="Technical datasheet shows finished pipe rather than polymer granules.",
        decided_at=FIXED_TIMESTAMP,
    )
    taric_statuses = build_group_taric_enrichment_statuses(
        [group],
        [
            _enrichment(
                "line-001",
                measure_risks=[
                    TaricMeasureRisk(
                        code="3901209000",
                        measure_type_id=700,
                        label="Import surveillance",
                        risk_category="surveillance",
                        severity="review_required",
                    )
                ],
                review_actions=[
                    DeclarationTaricReviewAction(
                        action_id="surveillance:manual_signoff:700",
                        label="Manual TARIC signoff",
                        category="manual_signoff",
                        field_key="manual_signoff",
                        blocking=False,
                        reason="Synthetic surveillance measure requires reviewer signoff.",
                        measure_type_id=700,
                        citation="Synthetic OJ L 1/2026",
                    )
                ],
                regulatory_summary="MFN duty 6.5%; surveillance measure requires review.",
            ),
            _enrichment("line-002"),
        ],
    )
    return build_declaration_packet_review_export(
        job_id="job-review-001",
        shipment_id="shipment-review-001",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=_packet_summary(),
        line_groups=[group],
        group_classification_summaries=group_summaries,
        manual_taric_overrides=[manual_override],
        taric_ntm_statuses=taric_statuses,
        export_warnings=["Synthetic packet has review blockers."],
        audit_metadata=DeclarationPacketReviewAuditMetadata(
            source="synthetic_test_fixture",
            source_id="packet-review-workbook",
            workflow="packet_review_export",
            correlation_id="corr-review-001",
            fixture_id="synthetic_packet_review_workbook",
            notes=["Synthetic data only."],
        ),
    )


def _packet_summary():
    issue = DocumentValidationIssue(
        issue_id="missing_primary_goods_invoice",
        severity=DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="No primary goods invoice selected.",
        evidence_snippets=["No primary invoice marker found."],
        suggested_action="Select the primary goods invoice before export.",
    )
    return build_packet_review_summary(
        DocumentValidationReport(
            status=DocumentValidationStatus.BLOCKED,
            issues=[issue],
            blocking_issue_count=1,
            can_process=False,
            requires_primary_invoice_confirmation=True,
        )
    )


def _group() -> DeclarationLineReviewGroup:
    lines = [_line("line-001"), _line("line-002")]
    return DeclarationLineReviewGroup(
        group_id="group-synthetic-polymer",
        grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
        grouping_code="3901209000",
        normalized_description_family="synthetic polymer",
        line_ids=[line.line_id for line in lines],
        lines=lines,
        line_count=len(lines),
        total_value=Decimal("1250.00"),
        currency="EUR",
        review_required=True,
        review_reasons=["Synthetic group requires classification review."],
    )


def _line(line_id: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic HDPE granules",
        hs_code="39012090",
        value="625.00",
        currency="EUR",
        origin_country="TR",
    )


def _workbench(line_id: str, *, second_line: bool = False) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic classification workbench",
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901209000",
                description="Synthetic HDPE in primary forms",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                reasoning=(
                    "Second line evidence supports the same polymer candidate."
                    if second_line
                    else "Synthetic evidence supports classification as HDPE primary forms."
                ),
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
        missing_classification_attributes=["polymer density"],
        bti_references=["DEBTI-2026-001 - synthetic"],
        decision=DeclarationClassificationDecision(selected_taric_code="3901209000"),
    )


def _enrichment(
    line_id: str,
    *,
    measure_risks: list[TaricMeasureRisk] | None = None,
    review_actions: list[DeclarationTaricReviewAction] | None = None,
    regulatory_summary: str = "MFN duty 6.5%; no TARIC/NTM risks.",
) -> DeclarationTaricEnrichment:
    return DeclarationTaricEnrichment(
        line_id=line_id,
        taric_code="3901209000",
        origin_country="TR",
        regulatory_context=TaricRegulatoryContext.model_validate(
            {
                "effective_date": "2024-01-15",
                "origin_country": "TR",
                "destination_country": "BG",
                "customs_procedure": "4000",
                "preference": "customs_union",
            }
        ),
        mfn_duty_rate=6.5,
        measure_risks=measure_risks or [],
        review_actions=review_actions or [],
        regulatory_summary=regulatory_summary,
    )


def _load_workbook(excel_bytes: bytes) -> Workbook:
    return load_workbook(io.BytesIO(excel_bytes))


def _header_row(workbook: Workbook, sheet_name: str) -> list[str]:
    worksheet = workbook[sheet_name]
    return [str(cell.value) for cell in worksheet[1]]


def _sheet_records(workbook: Workbook, sheet_name: str) -> list[dict[str, object]]:
    worksheet = workbook[sheet_name]
    rows = list(worksheet.iter_rows(values_only=True))
    headers = [str(header) for header in rows[0]]
    return [
        {header: value for header, value in zip(headers, row, strict=True)}
        for row in rows[1:]
    ]


def _workbook_snapshot(excel_bytes: bytes) -> dict[str, list[tuple[object, ...]]]:
    workbook = _load_workbook(excel_bytes)
    try:
        return {
            sheet_name: list(workbook[sheet_name].iter_rows(values_only=True))
            for sheet_name in workbook.sheetnames
        }
    finally:
        workbook.close()
