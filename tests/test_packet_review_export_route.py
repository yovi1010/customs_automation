"""Route tests for packet-review workbook downloads."""

from __future__ import annotations

import io
import os
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from openpyxl import load_workbook
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_group_classification import (
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    build_packet_review_summary,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
)
from customs_assistant.core.models import ConfidenceLevel, TaricMeasureRisk
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

if TYPE_CHECKING:
    from collections.abc import Iterator

    from openpyxl.workbook.workbook import Workbook


def test_packet_review_excel_route_downloads_workbook_with_packet_sheets(
    packet_review_export_client: tuple[TestClient, object],
) -> None:
    """Packet-review job state should download a declaration workbook with review sheets."""

    client, batch_processor = packet_review_export_client
    job = _packet_review_job("packet-route-success")
    _store_job(client, batch_processor, job)

    response = client.get(f"/batch/export/{job.job_id}/excel")

    assert response.status_code == 200
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="packet_review_packet-route-success.xlsx"'
    )

    workbook = _load_workbook(response.content)
    try:
        assert "Declaration Lines" in workbook.sheetnames
        assert "Packet Summary" in workbook.sheetnames
        assert "Line Groups" in workbook.sheetnames
        assert "Validation Issues" in workbook.sheetnames
        assert "Classification Review" in workbook.sheetnames
        assert "TARIC NTM Status" in workbook.sheetnames

        packet_summary = _sheet_records(workbook, "Packet Summary")
        assert packet_summary[0]["Job ID"] == "packet-route-success"
        assert packet_summary[0]["Shipment ID"] == "packet-route-success"
        assert packet_summary[0]["Packet Status"] == "needs_review"
        assert packet_summary[0]["Review Issue Count"] == 1

        validation_issues = _sheet_records(workbook, "Validation Issues")
        assert validation_issues[0]["Issue ID"] == "missing_fact:invoice.invoice_number"
        assert validation_issues[0]["Field Key"] == "invoice.invoice_number"
        assert validation_issues[0]["Document"] == "synthetic_invoice.pdf"

        line_groups = _sheet_records(workbook, "Line Groups")
        assert line_groups[0]["Group ID"] == "group-synthetic-polymer"
        assert line_groups[0]["Grouping Code"] == "3901209000"

        classification_review = _sheet_records(workbook, "Classification Review")
        assert classification_review[0]["Selected TARIC Code"] == "3901209000"

        taric_status = _sheet_records(workbook, "TARIC NTM Status")
        assert taric_status[0]["Status"] == "needs_review"
        assert taric_status[0]["Review Actions"] == (
            "Manual TARIC signoff [manual_signoff]: Synthetic surveillance measure requires reviewer signoff."
        )
    finally:
        workbook.close()


def test_packet_review_excel_route_falls_back_without_packet_review_data(
    packet_review_export_client: tuple[TestClient, object],
) -> None:
    """Jobs without packet-review state should keep the existing Excel fallback."""

    client, batch_processor = packet_review_export_client
    job = BatchJob(
        job_id="legacy-no-packet-summary",
        status=JobStatus.COMPLETE,
        items=[_processed_item()],
    )
    _store_job(client, batch_processor, job)

    response = client.get(f"/batch/export/{job.job_id}/excel")

    assert response.status_code == 200
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="results_legacy-no-packet-summary.xlsx"'
    )

    workbook = _load_workbook(response.content)
    try:
        assert workbook.sheetnames == ["Items", "Decision Audit"]
        assert "Packet Summary" not in workbook.sheetnames
    finally:
        workbook.close()


def test_packet_review_excel_route_preserves_existing_export_values(
    packet_review_export_client: tuple[TestClient, object],
) -> None:
    """Legacy export rows should remain intact when packet review is unavailable."""

    client, batch_processor = packet_review_export_client
    job = BatchJob(
        job_id="legacy-values",
        status=JobStatus.COMPLETE,
        items=[_processed_item()],
    )
    _store_job(client, batch_processor, job)

    response = client.get(f"/batch/export/{job.job_id}/excel")

    workbook = _load_workbook(response.content)
    try:
        items_row = _sheet_records(workbook, "Items")[0]
        assert items_row["Line Number"] == 1
        assert items_row["Description"] == "Synthetic HDPE granules"
        assert items_row["TARIC Code"] == "3901.20.90.00"
        assert items_row["TARIC Code Raw"] == "3901209000"
        assert items_row["Invoice Value"] == 100.0
        assert items_row["Currency"] == "EUR"

        audit_headers = _header_row(workbook, "Decision Audit")
        assert "Classification Decision ID" in audit_headers
        assert "Regulatory Review Required" in audit_headers
    finally:
        workbook.close()


@pytest.fixture()
def packet_review_export_client() -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client and in-memory batch processor."""

    from app.main import app, batch_processor

    batch_processor.clear_jobs()
    with TestClient(app) as client:
        yield client, batch_processor
    batch_processor.clear_jobs()


def _packet_review_job(job_id: str) -> BatchJob:
    """Return a synthetic completed packet-review job for route tests."""

    line = _line()
    workbench = _workbench(line.line_id)
    group = _group(line)
    enrichment = _enrichment(line.line_id)
    return BatchJob(
        job_id=job_id,
        status=JobStatus.COMPLETE,
        items=[_processed_item()],
        packet_review_summary=build_packet_review_summary(
            DocumentValidationReport(
                status=DocumentValidationStatus.REVIEW_REQUIRED,
                issues=[
                    DocumentValidationIssue(
                        issue_id="missing_fact:invoice.invoice_number",
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key="invoice.invoice_number",
                        document="synthetic_invoice.pdf",
                        page_range=[1],
                        message="Invoice number needs reviewer confirmation.",
                        evidence_snippets=["Synthetic invoice header is unreadable."],
                        suggested_action="Confirm the invoice number from the source document.",
                    )
                ],
                review_issue_count=1,
                can_process=True,
            )
        ),
        normalized_declaration_lines=[line],
        declaration_line_groups=[group],
        classification_workbenches=[workbench],
        declaration_classification_workbenches=[workbench],
        declaration_taric_enrichments=[enrichment],
        declaration_group_taric_statuses=build_group_taric_enrichment_statuses(
            [group],
            [enrichment],
        ),
    )


def _line() -> NormalizedDeclarationLine:
    """Return one synthetic declaration line."""

    return NormalizedDeclarationLine(
        line_id="line-001",
        source_line_id="src-line-001",
        description="Synthetic HDPE granules",
        hs_code="39012090",
        value="100.00",
        currency="EUR",
        origin_country="TR",
    )


def _group(line: NormalizedDeclarationLine) -> DeclarationLineReviewGroup:
    """Return a deterministic single-line packet-review group."""

    return DeclarationLineReviewGroup(
        group_id="group-synthetic-polymer",
        grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
        grouping_code="3901209000",
        normalized_description_family="synthetic polymer",
        line_ids=[line.line_id],
        lines=[line],
        line_count=1,
        total_value=Decimal("100.00"),
        currency="EUR",
    )


def _workbench(line_id: str) -> DeclarationClassificationWorkbench:
    """Return one synthetic classification workbench."""

    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic HDPE granules",
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901209000",
                description="Synthetic HDPE in primary forms",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                reasoning="Synthetic evidence supports classification as HDPE primary forms.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
        decision=DeclarationClassificationDecision(selected_taric_code="3901209000"),
    )


def _enrichment(line_id: str) -> DeclarationTaricEnrichment:
    """Return one synthetic TARIC/NTM enrichment result."""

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
    )


def _processed_item() -> ProcessedLineItem:
    """Return one legacy export line item."""

    return ProcessedLineItem(
        line_number=1,
        line_id="line-001",
        description="Synthetic HDPE granules",
        taric_code="3901209000",
        taric_description="Synthetic HDPE in primary forms",
        classification_confidence=ConfidenceLevel.HIGH,
        invoice_value=100.0,
        currency="EUR",
        status=ItemStatus.SUCCESS,
    )


def _store_job(client: TestClient, batch_processor: object, job: BatchJob) -> None:
    """Store a synthetic job in the app batch processor."""

    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)


def _load_workbook(excel_bytes: bytes) -> Workbook:
    """Open workbook bytes for assertions."""

    return load_workbook(io.BytesIO(excel_bytes))


def _header_row(workbook: Workbook, sheet_name: str) -> list[str]:
    """Return worksheet headers."""

    worksheet = workbook[sheet_name]
    return [str(cell.value) for cell in worksheet[1]]


def _sheet_records(workbook: Workbook, sheet_name: str) -> list[dict[str, object]]:
    """Return worksheet records keyed by header."""

    worksheet = workbook[sheet_name]
    rows = list(worksheet.iter_rows(values_only=True))
    headers = [str(header) for header in rows[0]]
    return [
        {header: value for header, value in zip(headers, row, strict=True)}
        for row in rows[1:]
    ]
