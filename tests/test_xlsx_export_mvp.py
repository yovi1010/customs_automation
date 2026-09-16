"""Tests for real .xlsx export (MVP-302)."""

import io
from datetime import UTC, datetime

from openpyxl import load_workbook

from customs_assistant.batch.export import generate_csv, generate_excel
from customs_assistant.batch.models import (
    BatchReviewerOverrideRecord,
    ConfidenceLevel,
    ItemStatus,
    OriginEvidenceAttachment,
    OriginProofAcknowledgement,
    ProcessedLineItem,
)
from customs_assistant.core.models import (
    LicenceOrRestrictionRequirement,
    QuotaExposure,
    TaricMeasureRisk,
)


def _make_items() -> list[ProcessedLineItem]:
    return [
        ProcessedLineItem(
            line_number=1,
            description="Frozen boneless beef cuts",
            taric_code="02023019",
            taric_description="Boneless cuts of bovine animals, frozen",
            classification_confidence=ConfidenceLevel.HIGH,
            origin_country="BR",
            preference_eligible=True,
            preference_agreement="EU-Mercosur",
            invoice_value=10000.50,
            currency="EUR",
            duty_rate=12.5,
            duty_amount=1250.06,
            customs_value=10000.50,
            legal_notes=["GIR 1", "Chapter 2 note 1"],
            required_documents=["EUR.1"],
            status=ItemStatus.SUCCESS,
            valuation_method_used="A",
            valuation_confidence=ConfidenceLevel.HIGH,
            classification_reasoning="Classified under heading 0202...",
            classification_decision_id="classification-111",
            classification_model_provider="openai",
            classification_model_id="gpt-5-mini",
            classification_prompt_sha="abc123def456",
            classification_taric_version="2026-01-01",
            classification_decided_at=datetime(2026, 5, 15, 10, 29, 0, tzinfo=UTC),
            classification_correlation_id="batch-1",
            origin_decision_id="origin-222",
            origin_model_provider="anthropic",
            origin_model_id="claude-sonnet",
            origin_prompt_sha="def123abc456",
            origin_taric_version="2026-01-01",
            origin_agreement_version="EU-Mercosur v1",
            origin_decided_at=datetime(2026, 5, 15, 10, 29, 30, tzinfo=UTC),
            origin_correlation_id="batch-1",
            valuation_decision_id="valuation-333",
            valuation_model_provider="google",
            valuation_model_id="gemini-flash",
            valuation_prompt_sha="789abc123def",
            valuation_taric_version="2026-01-01",
            valuation_decided_at=datetime(2026, 5, 15, 10, 30, 0, tzinfo=UTC),
            valuation_correlation_id="batch-1",
            origin_review_required=True,
            origin_evidence=[
                "EUR.1 detected",
                "Origin country BR",
                "Direct transport hint: Through bill of lading",
            ],
            origin_citations=["Certificate p. 1"],
            origin_proof_acknowledgement=OriginProofAcknowledgement(
                acknowledgement_id="ack-origin-1",
                reviewer_identity="session-1",
                origin_country="BR",
            ),
            origin_evidence_attachments=[
                OriginEvidenceAttachment(
                    attachment_id="att-origin-1",
                    filename="origin-proof.pdf",
                    sha256="b" * 64,
                    mime_type="application/pdf",
                    size_bytes=128,
                    extraction_status="extracted",
                    extracted_origin_country="BR",
                    proof_type="EUR.1",
                )
            ],
            origin_override_records=[
                BatchReviewerOverrideRecord(
                    override_id="override-origin-1",
                    field_path="origin.origin_country",
                    old_value="",
                    new_value="BR",
                    reviewer_identity="session-1",
                    reason="Reviewer supplied origin.",
                    recalculation_status="completed",
                )
            ],
            missing_information=["direct_transport"],
            regulatory_measure_type_ids=[122],
            regulatory_warnings=["Tariff-rate quota (measure type 122)"],
            measure_risks=[
                TaricMeasureRisk(
                    label="Tariff-rate quota",
                    measure_type_id=122,
                    risk_category="quota",
                    quota=QuotaExposure(
                        exposed=True,
                        order_number="09.1234",
                        licence_required=True,
                    ),
                ),
                TaricMeasureRisk(
                    label="Import restriction",
                    measure_type_id=277,
                    risk_category="restriction",
                    licence_or_restriction=LicenceOrRestrictionRequirement(
                        required=True,
                        requirement_type="restriction",
                        document_code="Y123",
                    ),
                ),
            ],
            regulatory_citations=["Tariff-rate quota | OJ L 2024/100 | https://example.test/taric"],
            regulatory_proof_or_licence_present=True,
            regulatory_quota_claimed=True,
            regulatory_manual_signoff=True,
            regulatory_review_comment="Quota claim confirmed by reviewer.",
            regulatory_reviewed_at=datetime(2026, 5, 15, 10, 35, 0, tzinfo=UTC),
            reviewed_at=datetime(2026, 5, 15, 10, 30, 0, tzinfo=UTC),
        ),
        ProcessedLineItem(
            line_number=2,
            description="Cotton T-shirt",
            taric_code="61091000",
            classification_confidence=ConfidenceLevel.MEDIUM,
            origin_country="CN",
            preference_eligible=False,
            invoice_value=5000.00,
            currency="EUR",
            duty_rate=None,
            duty_amount=None,
            customs_value=None,
            status=ItemStatus.WARNING,
            error_message="Low confidence classification",
        ),
    ]


def test_xlsx_opens_in_libreoffice():
    """Verify the workbook is valid openpyxl output with two sheets."""
    items = _make_items()
    excel_bytes = generate_excel(items)
    assert excel_bytes, "Expected non-empty bytes"

    wb = load_workbook(io.BytesIO(excel_bytes))
    assert "Items" in wb.sheetnames, f"Expected 'Items' sheet, got {wb.sheetnames}"
    assert "Decision Audit" in wb.sheetnames, f"Expected 'Decision Audit' sheet, got {wb.sheetnames}"
    wb.close()


def test_items_sheet_has_correct_data():
    items = _make_items()
    excel_bytes = generate_excel(items)
    wb = load_workbook(io.BytesIO(excel_bytes))
    ws = wb["Items"]

    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Line Number" in headers
    assert "Invoice Value" in headers
    assert "Duty Rate (%)" in headers
    assert "TARIC Code" in headers
    assert "TARIC Code Raw" in headers

    assert ws.cell(row=2, column=1).value == 1
    assert ws.cell(row=2, column=2).value == "Frozen boneless beef cuts"
    assert ws.cell(row=2, column=3).value == "0202.30.19"
    assert ws.cell(row=2, column=4).value == "02023019"

    assert ws.cell(row=3, column=1).value == 2
    assert ws.cell(row=3, column=2).value == "Cotton T-shirt"

    wb.close()


def test_audit_sheet_has_lineage_fields():
    items = _make_items()
    excel_bytes = generate_excel(items)
    wb = load_workbook(io.BytesIO(excel_bytes))
    ws = wb["Decision Audit"]

    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Valuation Method" in headers
    assert "Valuation Confidence" in headers
    assert "Classification Reasoning" in headers
    assert "Classification Decision ID" in headers
    assert "Origin Decision ID" in headers
    assert "Valuation Decision ID" in headers
    assert "Classification Model ID" in headers
    assert "Valuation Prompt SHA" in headers
    assert "Origin Rule" in headers
    assert "Origin Review Required" in headers
    assert "Origin Evidence" in headers
    assert "Origin Citations" in headers
    assert "Origin Physical Proof Acknowledged" in headers
    assert "Origin Proof Acknowledgement" in headers
    assert "Origin Evidence Attachments" in headers
    assert "Origin Override Records" in headers
    assert "Duty Breakdown" in headers
    assert "Regulatory Warnings" in headers
    assert "Regulatory Measure Risks" in headers
    assert "ADD/CVD Exposure" in headers
    assert "Quota Exposure" in headers
    assert "Restriction/Licence/Proof Exposure" in headers
    assert "Regulatory Citations" in headers
    assert "Regulatory Review Required" in headers
    assert "Regulatory Review Missing Fields" in headers
    assert "Manufacturer" in headers
    assert "Additional TARIC Code" in headers
    assert "Proof/Licence Present" in headers
    assert "Quota Claim" in headers
    assert "Manual Signoff Required" in headers
    assert "Manual Signoff Completed" in headers
    assert "Manual Signoff Comment" in headers
    assert "Manual Signoff" in headers
    assert "Review Comment" in headers
    assert "Regulatory Reviewed At" in headers
    assert "Missing Information" in headers
    assert "Reviewed At" in headers

    assert ws.cell(row=2, column=1).value == 1
    method_col = headers.index("Valuation Method") + 1
    classification_id_col = headers.index("Classification Decision ID") + 1
    origin_id_col = headers.index("Origin Decision ID") + 1
    valuation_id_col = headers.index("Valuation Decision ID") + 1
    assert ws.cell(row=2, column=method_col).value == "A"
    assert ws.cell(row=2, column=classification_id_col).value == "classification-111"
    assert ws.cell(row=2, column=origin_id_col).value == "origin-222"
    assert ws.cell(row=2, column=valuation_id_col).value == "valuation-333"
    assert ws.cell(row=2, column=headers.index("Origin Review Required") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Origin Evidence") + 1).value == "EUR.1 detected; Origin country BR; Direct transport hint: Through bill of lading"
    assert ws.cell(row=2, column=headers.index("Origin Citations") + 1).value == "Certificate p. 1"
    assert ws.cell(row=2, column=headers.index("Origin Physical Proof Acknowledged") + 1).value == "Yes"
    assert "physical_proof_acknowledged" in ws.cell(row=2, column=headers.index("Origin Proof Acknowledgement") + 1).value
    assert "origin-proof.pdf" in ws.cell(row=2, column=headers.index("Origin Evidence Attachments") + 1).value
    assert "override-origin-1" in ws.cell(row=2, column=headers.index("Origin Override Records") + 1).value
    assert ws.cell(row=2, column=headers.index("Missing Information") + 1).value == "direct_transport"
    assert ws.cell(row=2, column=headers.index("Regulatory Warnings") + 1).value == "Tariff-rate quota (measure type 122)"
    assert "Tariff-rate quota | measure type 122 | quota | quota 09.1234" in ws.cell(row=2, column=headers.index("Regulatory Measure Risks") + 1).value
    assert ws.cell(row=2, column=headers.index("ADD/CVD Exposure") + 1).value == "No"
    assert ws.cell(row=2, column=headers.index("Quota Exposure") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Restriction/Licence/Proof Exposure") + 1).value == "Yes"
    assert "OJ L 2024/100" in ws.cell(row=2, column=headers.index("Regulatory Citations") + 1).value
    assert ws.cell(row=2, column=headers.index("Proof/Licence Present") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Quota Claim") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Manual Signoff Required") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Manual Signoff Completed") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Regulatory Review Required") + 1).value == "Proof/Licence Present; Quota Claim; Manual Signoff; Review Comment"
    assert ws.cell(row=2, column=headers.index("Regulatory Review Missing Fields") + 1).value is None
    assert ws.cell(row=2, column=headers.index("Manual Signoff") + 1).value == "Yes"
    assert ws.cell(row=2, column=headers.index("Review Comment") + 1).value == "Quota claim confirmed by reviewer."
    assert ws.cell(row=2, column=headers.index("Valuation Method") + 1).value == "A"

    wb.close()


def test_currency_columns_formatted():
    items = _make_items()
    excel_bytes = generate_excel(items)
    wb = load_workbook(io.BytesIO(excel_bytes))
    ws = wb["Items"]

    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    inv_value_col = headers.index("Invoice Value") + 1

    cell = ws.cell(row=2, column=inv_value_col)
    assert cell.value == 10000.5
    assert cell.number_format == "#,##0.00"

    wb.close()


def test_percent_columns_formatted():
    items = _make_items()
    excel_bytes = generate_excel(items)
    wb = load_workbook(io.BytesIO(excel_bytes))
    ws = wb["Items"]

    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    rate_col = headers.index("Duty Rate (%)") + 1

    cell = ws.cell(row=2, column=rate_col)
    assert cell.value == 0.125
    assert cell.number_format == "0.00%"

    wb.close()


def test_auto_fit_columns():
    items = _make_items()
    excel_bytes = generate_excel(items)
    wb = load_workbook(io.BytesIO(excel_bytes))
    ws = wb["Items"]

    desc_col_idx = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)].index("Description") + 1
    col_letter = ws.cell(row=1, column=desc_col_idx).column_letter
    width = ws.column_dimensions[col_letter].width
    assert width > 10, f"Description column width too narrow: {width}"

    wb.close()


def test_empty_items_returns_empty():
    result = generate_excel([])
    assert result == b""


def test_csv_export_uses_module():
    items = _make_items()
    csv_str = generate_csv(items)
    assert "Frozen boneless beef cuts" in csv_str
    assert "Line Number" in csv_str
    assert "TARIC Code" in csv_str


def test_csv_empty_items():
    result = generate_csv([])
    assert result == ""


def test_exports_preserve_candidate_duty_without_presenting_it_as_confirmed():
    import csv

    item = _make_items()[0]
    item.candidate_duty_rate = 2.5
    item.duty_review_reason = "taric_applicability_requires_review"
    row = next(csv.DictReader(io.StringIO(generate_csv([item]))))
    assert row["Candidate Duty Rate (%)"] == "2.5"
    assert row["Duty Review Reason"] == item.duty_review_reason
    assert row["Duty Rate (%)"] == row["Duty Amount"] == ""
    workbook = load_workbook(io.BytesIO(generate_excel([item])))
    sheet = workbook["Items"]
    columns = {cell.value: cell.column for cell in sheet[1]}
    assert sheet.cell(2, columns["Candidate Duty Rate (%)"]).value == 0.025
    assert sheet.cell(2, columns["Duty Review Reason"]).value == item.duty_review_reason
    assert sheet.cell(2, columns["Duty Rate (%)"]).value is None
    workbook.close()
