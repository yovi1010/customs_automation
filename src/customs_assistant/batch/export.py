"""
Export batch results to CSV and Excel.

Excel export uses openpyxl directly for proper .xlsx format with:
- Two sheets: "Items" (core results) and "Decision Audit" (lineage fields from MVP-107)
- Typed columns: currency for money, percent for rates, date for decided_at
- Auto-fit column widths
"""

import csv
import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from customs_assistant.batch.models import (
    REGULATORY_FIELD_LABELS,
    ProcessedLineItem,
)


def _get_confidence(item: ProcessedLineItem) -> str:
    if item.classification_confidence is not None:
        return item.classification_confidence.value
    return ""


def _yes_no(value: bool | None) -> str:
    """Render an optional boolean as an audit-friendly value."""
    if value is None:
        return ""
    return "Yes" if value else "No"


def _regulatory_review_labels(item: ProcessedLineItem) -> str:
    """Render required regulatory reviewer fields for the audit sheet."""
    return "; ".join(
        REGULATORY_FIELD_LABELS[field] for field in item.regulatory_review_fields()
    )


def _missing_regulatory_review_labels(item: ProcessedLineItem) -> str:
    """Render missing regulatory reviewer fields for the audit sheet."""
    return "; ".join(
        REGULATORY_FIELD_LABELS[field]
        for field in item.missing_regulatory_review_fields()
    )


def _items_rows(items: list[ProcessedLineItem]) -> list[dict]:
    rows = []
    for item in items:
        rows.append({
            "Line Number": item.line_number,
            "Description": item.description,
            "TARIC Code": item.taric_code or "",
            "TARIC Description": item.taric_description or "",
            "Confidence": _get_confidence(item),
            "Origin Country": item.origin_country or "",
            "Preference Eligible": "Yes" if item.preference_eligible else "No" if item.preference_eligible is not None else "",
            "Agreement": item.preference_agreement or "",
            "Invoice Value": item.invoice_value,
            "Currency": item.currency,
            "Duty Rate (%)": item.duty_rate,
            "Duty Amount": item.duty_amount,
            "Customs Value": item.customs_value,
            "Legal Notes": "; ".join(item.legal_notes) if item.legal_notes else "",
            "Required Documents": "; ".join(item.required_documents) if item.required_documents else "",
            "Status": item.status.value if item.status else "",
            "Error Message": item.error_message or "",
        })
    return rows


def _audit_rows(items: list[ProcessedLineItem]) -> list[dict]:
    rows = []
    for item in items:
        rows.append({
            "Line Number": item.line_number,
            "Description": item.description,
            "TARIC Code": item.taric_code or "",
            "Confidence": _get_confidence(item),
            "Origin Country": item.origin_country or "",
            "Origin Flow Status": item.origin_flow_status or "",
            "Preference Eligible": "Yes" if item.preference_eligible else "No" if item.preference_eligible is not None else "",
            "Agreement": item.preference_agreement or "",
            "Origin Rule": item.origin_rule or "",
            "Origin Review Required": "Yes" if item.origin_review_required else "No",
            "Origin Evidence": "; ".join(item.origin_evidence) if item.origin_evidence else "",
            "Origin Citations": "; ".join(item.origin_citations) if item.origin_citations else "",
            "Valuation Method": item.valuation_method_used or "",
            "Valuation Confidence": item.valuation_confidence.value if item.valuation_confidence else "",
            "Classification Reasoning": item.classification_reasoning or "",
            "Confidence Reasoning": item.confidence_reasoning or "",
            "Origin Reasoning": item.origin_reasoning or "",
            "Duty Breakdown": item.duty_breakdown or "",
            "Regulatory Warnings": "; ".join(item.regulatory_warnings) if item.regulatory_warnings else "",
            "Regulatory Citations": "; ".join(item.regulatory_citations) if item.regulatory_citations else "",
            "Regulatory Review Required": _regulatory_review_labels(item),
            "Regulatory Review Missing Fields": _missing_regulatory_review_labels(item),
            "Manufacturer": item.regulatory_manufacturer or "",
            "Additional TARIC Code": item.regulatory_additional_taric_code or "",
            "Proof/Licence Present": _yes_no(item.regulatory_proof_or_licence_present),
            "Quota Claim": _yes_no(item.regulatory_quota_claimed),
            "Manual Signoff": "Yes" if item.regulatory_manual_signoff else "No" if item.regulatory_review_required() else "",
            "Review Comment": item.regulatory_review_comment or "",
            "Regulatory Reviewed At": item.regulatory_reviewed_at,
            "Missing Information": "; ".join(item.missing_information) if item.missing_information else "",
            "Clarification Needed": item.clarification_needed or "",
            "Reviewed At": item.reviewed_at,
            "Status": item.status.value if item.status else "",
        })
    return rows


_CURRENCY_COLUMNS = {"Invoice Value", "Duty Amount", "Customs Value"}
_PERCENT_COLUMNS = {"Duty Rate (%)"}
_DATE_COLUMNS = {"Reviewed At", "Regulatory Reviewed At"}

_ITEMS_HEADER_ORDER = [
    "Line Number", "Description", "TARIC Code", "TARIC Description",
    "Confidence", "Origin Country", "Preference Eligible", "Agreement",
    "Invoice Value", "Currency", "Duty Rate (%)", "Duty Amount", "Customs Value",
    "Legal Notes", "Required Documents", "Status", "Error Message",
]

_AUDIT_HEADER_ORDER = [
    "Line Number", "Description", "TARIC Code", "Confidence",
    "Origin Country", "Origin Flow Status", "Preference Eligible", "Agreement",
    "Origin Rule", "Origin Review Required", "Origin Evidence", "Origin Citations",
    "Valuation Method", "Valuation Confidence",
    "Classification Reasoning", "Confidence Reasoning", "Origin Reasoning",
    "Duty Breakdown", "Regulatory Warnings", "Regulatory Citations",
    "Regulatory Review Required", "Regulatory Review Missing Fields",
    "Manufacturer", "Additional TARIC Code", "Proof/Licence Present",
    "Quota Claim", "Manual Signoff", "Review Comment", "Regulatory Reviewed At",
    "Missing Information", "Clarification Needed",
    "Reviewed At", "Status",
]


def _write_sheet(ws: Worksheet, header_order: list[str], rows: list[dict], currency_cols: set[str] | None = None, percent_cols: set[str] | None = None, date_cols: set[str] | None = None) -> None:
    """Write headers and data rows to an openpyxl worksheet with typed columns."""
    if currency_cols is None:
        currency_cols = set()
    if percent_cols is None:
        percent_cols = set()
    if date_cols is None:
        date_cols = set()

    for col_idx, header in enumerate(header_order, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = Font(bold=True)

    for row_idx, row_data in enumerate(rows, 2):
        for col_idx, header in enumerate(header_order, 1):
            val = row_data.get(header)
            if val is None or val == "":
                ws.cell(row=row_idx, column=col_idx, value=None)
                continue

            if isinstance(val, datetime):
                val = val.replace(tzinfo=None)

            cell = ws.cell(row=row_idx, column=col_idx, value=val)

            if header in currency_cols and isinstance(val, (int, float)):
                cell.number_format = '#,##0.00'
            elif header in percent_cols and isinstance(val, (int, float)):
                cell.value = val / 100.0 if val > 1 else val
                cell.number_format = '0.00%'
            elif header in date_cols and isinstance(val, datetime):
                cell.number_format = 'YYYY-MM-DD HH:MM:SS'

    for col_idx, header in enumerate(header_order, 1):
        max_len = len(header)
        for row in ws.iter_rows(min_row=2, min_col=col_idx, max_col=col_idx, max_row=ws.max_row):
            for cell in row:
                if cell.value is not None:
                    cell_len = len(str(cell.value))
                    if cell_len > max_len:
                        max_len = cell_len
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = min(max_len + 2, 50)


def generate_excel(items: list[ProcessedLineItem]) -> bytes:
    """Generate a real .xlsx workbook with Items and Decision Audit sheets."""
    if not items:
        return b""

    wb = Workbook()

    items_rows = _items_rows(items)
    ws_items = wb.active
    ws_items.title = "Items"
    _write_sheet(
        ws_items,
        _ITEMS_HEADER_ORDER,
        items_rows,
        currency_cols=_CURRENCY_COLUMNS,
        percent_cols=_PERCENT_COLUMNS,
    )

    audit_rows = _audit_rows(items)
    ws_audit = wb.create_sheet("Decision Audit")
    _write_sheet(
        ws_audit,
        _AUDIT_HEADER_ORDER,
        audit_rows,
        date_cols=_DATE_COLUMNS,
    )

    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


def generate_csv(items: list[ProcessedLineItem]) -> str:
    """Generate CSV string from processed line items."""
    if not items:
        return ""

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=_ITEMS_HEADER_ORDER)
    writer.writeheader()
    for row in _items_rows(items):
        csv_row = {k: (v if v is not None else "") for k, v in row.items()}
        writer.writerow(csv_row)
    return output.getvalue()
