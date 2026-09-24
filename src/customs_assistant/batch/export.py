"""
Export batch results to CSV and Excel.

Excel export uses openpyxl directly for proper .xlsx format with:
- Two sheets: "Items" (core results) and "Decision Audit" (lineage fields from MVP-107)
- Typed columns: currency for money, percent for rates, date for decided_at
- Auto-fit column widths
"""

import csv
import io
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from customs_assistant.batch.models import (
    REGULATORY_FIELD_LABELS,
    ProcessedLineItem,
)
from customs_assistant.core.display import format_taric_display


def _get_confidence(item: ProcessedLineItem) -> str:
    if item.classification_confidence is not None:
        return item.classification_confidence.value
    return ""


def _yes_no(value: bool | None) -> str:
    """Render an optional boolean as an audit-friendly value."""
    if value is None:
        return ""
    return "Yes" if value else "No"


def _first_text(*values: str | None) -> str:
    """Return the first non-empty text value from canonical or legacy fields."""
    for value in values:
        if value and value.strip():
            return value
    return ""


def _first_bool(*values: bool | None) -> bool | None:
    """Return the first answered boolean from canonical or legacy fields."""
    for value in values:
        if value is not None:
            return value
    return None


def _additional_code_text(item: ProcessedLineItem) -> str:
    """Return reviewer-supplied or structured additional TARIC codes."""

    legacy = _first_text(
        item.regulatory_additional_taric_code,
        item.additional_taric_code,
    )
    if legacy:
        return legacy
    return "; ".join(additional_code.code for additional_code in item.additional_codes)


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


def _regulatory_measure_risk_summary(item: ProcessedLineItem) -> str:
    """Render structured TARIC measure risks for export."""
    summaries: list[str] = []
    for risk in item.measure_risks:
        parts = [risk.label]
        if risk.measure_type_id is not None:
            parts.append(f"measure type {risk.measure_type_id}")
        parts.append(risk.risk_category)
        if risk.quota is not None and risk.quota.order_number:
            parts.append(f"quota {risk.quota.order_number}")
        if risk.additional_code is not None and risk.additional_code.additional_code:
            parts.append(f"additional code {risk.additional_code.additional_code}")
        if (
            risk.licence_or_restriction is not None
            and risk.licence_or_restriction.document_code
        ):
            parts.append(f"document {risk.licence_or_restriction.document_code}")
        summaries.append(" | ".join(parts))
    return "; ".join(summaries)


def _origin_acknowledgement_summary(item: ProcessedLineItem) -> str:
    """Render physical proof acknowledgement metadata for audit export."""

    acknowledgement = item.origin_proof_acknowledgement
    if acknowledgement is None:
        return ""
    return (
        f"{acknowledgement.document_status}; "
        f"id={acknowledgement.acknowledgement_id}; "
        f"reviewer={acknowledgement.reviewer_identity}; "
        f"scope={acknowledgement.scope}; "
        f"country={acknowledgement.origin_country or ''}; "
        f"liability={acknowledgement.liability_statement}"
    )


def _origin_attachment_summary(item: ProcessedLineItem) -> str:
    """Render supplemental Origin evidence attachment metadata for audit export."""

    summaries: list[str] = []
    for attachment in item.origin_evidence_attachments:
        parts = [
            attachment.filename,
            f"id={attachment.attachment_id}",
            f"status={attachment.extraction_status}",
            f"sha256={attachment.sha256}",
            f"scope={attachment.scope}",
        ]
        if attachment.extracted_origin_country:
            parts.append(f"extracted_origin={attachment.extracted_origin_country}")
        if attachment.proof_type:
            parts.append(f"proof_type={attachment.proof_type}")
        if attachment.warnings:
            parts.append(f"warnings={','.join(attachment.warnings)}")
        summaries.append(" | ".join(parts))
    return "; ".join(summaries)


def _origin_override_summary(item: ProcessedLineItem) -> str:
    """Render Origin reviewer override records for audit export."""

    summaries: list[str] = []
    for record in item.origin_override_records:
        parts = [
            f"id={record.override_id}",
            f"field={record.field_path}",
            f"old={record.old_value or ''}",
            f"new={record.new_value or ''}",
            f"scope={record.scope}",
            f"reviewer={record.reviewer_identity}",
            f"recalculation={record.recalculation_status}",
        ]
        if record.reason:
            parts.append(f"reason={record.reason}")
        if record.recalculation_message:
            parts.append(f"message={record.recalculation_message}")
        summaries.append(" | ".join(parts))
    return "; ".join(summaries)


def _valuation_override_summary(item: ProcessedLineItem) -> str:
    """Render valuation reviewer override records for audit export."""

    summaries: list[str] = []
    for record in item.valuation_override_records:
        parts = [
            f"id={record.override_id}",
            f"field={record.field_path}",
            f"old={record.old_value or ''}",
            f"new={record.new_value or ''}",
            f"scope={record.scope}",
            f"reviewer={record.reviewer_identity}",
            f"recalculation={record.recalculation_status}",
        ]
        if record.reason:
            parts.append(f"reason={record.reason}")
        if record.recalculation_message:
            parts.append(f"message={record.recalculation_message}")
        summaries.append(" | ".join(parts))
    return "; ".join(summaries)


def _has_add_cvd_exposure(item: ProcessedLineItem) -> bool:
    """Return whether structured or legacy data flags ADD/CVD exposure."""
    return any(
        risk.risk_category == "add_cvd" or risk.measure_type_id in {552, 554}
        for risk in item.measure_risks
    ) or any(
        measure_type_id in {552, 554}
        for measure_type_id in item.regulatory_measure_type_ids
    )


def _has_quota_exposure(item: ProcessedLineItem) -> bool:
    """Return whether structured or legacy data flags quota exposure."""
    return any(
        risk.risk_category == "quota"
        or risk.measure_type_id in {122, 123}
        or (risk.quota is not None and risk.quota.exposed)
        for risk in item.measure_risks
    ) or any(
        measure_type_id in {122, 123}
        for measure_type_id in item.regulatory_measure_type_ids
    )


def _has_proof_licence_restriction_exposure(item: ProcessedLineItem) -> bool:
    """Return whether structured or legacy data flags proof/licence exposure."""
    return any(
        risk.risk_category in {"restriction", "licence", "proof"}
        or risk.measure_type_id in {277, 410, 430, 477}
        or (risk.quota is not None and risk.quota.licence_required)
        or (
            risk.licence_or_restriction is not None
            and (
                risk.licence_or_restriction.required
                or risk.licence_or_restriction.blocking
            )
        )
        for risk in item.measure_risks
    ) or any(
        measure_type_id in {277, 410, 430, 477}
        for measure_type_id in item.regulatory_measure_type_ids
    )


def _manual_signoff_required(item: ProcessedLineItem) -> bool:
    """Return whether either legacy or canonical review state requires signoff."""
    return item.manual_signoff_required or any(
        field.value == "manual_signoff" for field in item.regulatory_review_fields()
    )


def _manual_signoff_completed(item: ProcessedLineItem) -> bool:
    """Return whether either legacy or canonical signoff was completed."""
    return item.regulatory_manual_signoff or item.manual_signoff_completed


def _source_provenance_summary(item: ProcessedLineItem) -> str:
    """Return compact reviewer-facing source anchors for a goods line."""

    return _source_provenance_summary_for(item.source_provenance)


def _source_provenance_summary_for(provenance_items: list[object]) -> str:
    """Return compact reviewer-facing summaries for source anchors."""

    summaries: list[str] = []
    for provenance in provenance_items:
        summaries.append(_format_provenance_anchor(provenance))
    return "; ".join(summary for summary in summaries if summary)


def _format_provenance_anchor(provenance: object) -> str:
    """Render one source provenance anchor without internal retrieval scores."""

    source_document = str(getattr(provenance, "source_document", "") or "")
    source_type = str(getattr(provenance, "source_type", "") or "")
    location_parts = [source_document or source_type or "source"]
    page_number = getattr(provenance, "page_number", None)
    table_id = str(getattr(provenance, "table_id", "") or "")
    source_region = str(getattr(provenance, "source_region", "") or "")
    line_number = getattr(provenance, "line_number", None)
    row_number = getattr(provenance, "row_number", None)
    field_path = str(getattr(provenance, "field_path", "") or "")
    observation_ids = [str(value) for value in getattr(provenance, "observation_ids", ()) or () if value]
    if not observation_ids:
        observation_ids = [value for value in getattr(provenance, "cell_ids", ()) or () if value]
    if page_number is not None:
        location_parts.append(f"p.{page_number}")
    if table_id:
        location_parts.append(f"table {table_id}")
    if row_number is not None:
        location_parts.append(f"row {row_number}")
    if line_number is not None:
        location_parts.append(f"line {line_number}")
    if source_region:
        location_parts.append(f"region {source_region}")
    if field_path:
        location_parts.append(f"field {field_path}")
    if observation_ids:
        location_parts.append("source IDs " + ", ".join(observation_ids))
    location = " ".join(location_parts)
    confidence_value = getattr(provenance, "confidence", None)
    confidence = (
        f"confidence {float(confidence_value):.2f}"
        if isinstance(confidence_value, (int, float))
        else ""
    )
    excerpt = _redact_internal_bti_scores(str(getattr(provenance, "excerpt", "") or "").strip())
    details = f" ({confidence})" if confidence else ""
    return f"{location}{details}{': ' + excerpt if excerpt else ''}"


def _redact_internal_bti_scores(text: str) -> str:
    """Remove internal BTI retrieval score metadata from export text."""

    cleaned = text
    patterns = (
        r"\b(?:semantic_score|keyword_score|product_overlap_score|relevance_score|confidence_score)\s*[:=]\s*[-+]?\d+(?:\.\d+)?\b",
        r"\bretrieval score\s*[:=]?\s*[-+]?\d+(?:\.\d+)?\b",
    )
    for pattern in patterns:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
    parts = [part.strip(" ,;") for part in cleaned.split(";")]
    return "; ".join(part for part in parts if part)


def _field_source_summary(item: ProcessedLineItem, category: str) -> str:
    """Return provenance summaries for a reviewer-facing source category."""

    return _source_provenance_summary_for(
        [
            provenance
            for provenance in item.source_provenance
            if _provenance_matches_category(provenance, category)
        ]
    )


def _provenance_matches_category(provenance: object, category: str) -> bool:
    """Return whether provenance belongs in a structured export source column."""

    field_path = str(getattr(provenance, "field_path", "") or "").strip().casefold()
    source_type = str(getattr(provenance, "source_type", "") or "").strip().casefold()
    if category == "description":
        return field_path in {"description", "goods.description", "line.description"}
    if category == "invoice_value":
        return field_path in {
            "invoice_value",
            "commercial_invoice_value",
            "valuation.invoice_value",
            "valuation.base_price",
        }
    if category == "currency":
        return field_path in {"currency", "valuation.currency", "invoice.currency"}
    if category == "incoterm":
        return field_path in {"incoterm", "valuation.incoterm", "shipment.incoterm"}
    if category == "valuation_additions":
        return field_path.startswith(("valuation.additions.", "additions."))
    if category == "valuation_deductions":
        return field_path.startswith(("valuation.deductions.", "deductions."))
    if category == "origin_proof":
        return field_path in {
            "origin.proof",
            "origin.proof_type",
            "proof_of_origin",
            "statement_on_origin",
        } or ("origin" in field_path and "proof" in field_path)
    if category == "classification_evidence":
        return (
            field_path in {"classification.evidence", "classification.bti", "bti"}
            or field_path.startswith("classification.")
            or any(token in source_type for token in ("bti", "ecj", "classification"))
        )
    return False


def _filing_readiness_status(item: ProcessedLineItem) -> str:
    readiness = item.filing_readiness
    if readiness is None:
        return ""
    status = readiness.status
    return str(status.value if hasattr(status, "value") else status)


def _filing_declaration_ready(item: ProcessedLineItem) -> str:
    readiness = item.filing_readiness
    if readiness is None:
        return ""
    return "Yes" if readiness.declaration_ready else "No"


def _filing_readiness_finality(item: ProcessedLineItem) -> str:
    readiness = item.filing_readiness
    if readiness is None:
        return ""
    return "; ".join(
        f"{domain.domain}={domain.finality}"
        for domain in readiness.domains
    )


def _filing_blockers(item: ProcessedLineItem) -> str:
    readiness = item.filing_readiness
    if readiness is None:
        return ""
    reasons = list(readiness.blocking_reasons)
    if not reasons:
        reasons = [
            reason
            for blocker in readiness.blockers
            for reason in blocker.blocking_reasons
        ]
    return "; ".join(_redact_internal_bti_scores(str(reason)) for reason in reasons)


def _filing_required_evidence(item: ProcessedLineItem) -> str:
    readiness = item.filing_readiness
    if readiness is None:
        return ""
    required = list(readiness.required_evidence)
    if not required:
        required = [
            evidence
            for blocker in readiness.blockers
            for evidence in blocker.required_evidence
        ]
    return "; ".join(str(evidence) for evidence in required)


def _items_rows(items: list[ProcessedLineItem]) -> list[dict]:
    rows = []
    for item in items:
        rows.append({
            "Line Number": item.line_number,
            "Description": item.description,
            "TARIC Code": format_taric_display(item.taric_code),
            "TARIC Code Raw": item.taric_code or "",
            "TARIC Description": item.taric_description or "",
            "Confidence": _get_confidence(item),
            "Origin Country": item.origin_country or "",
            "Preference Eligible": "Yes" if item.preference_eligible else "No" if item.preference_eligible is not None else "",
            "Agreement": item.preference_agreement or "",
            "Invoice Value": item.invoice_value,
            "Currency": item.currency,
            "Duty Rate (%)": None if item.duty_review_reason else item.duty_rate,
            "Duty Amount": None if item.duty_review_reason else item.duty_amount,
            "Candidate Duty Rate (%)": item.candidate_duty_rate,
            "Duty Review Reason": item.duty_review_reason,
            "Duty Amount Override": item.duty_amount_override,
            "Customs Value": item.customs_value,
            "Legal Notes": "; ".join(item.legal_notes) if item.legal_notes else "",
            "Required Documents": "; ".join(item.required_documents) if item.required_documents else "",
            "Extraction Confidence": item.extraction_confidence,
            "Source Provenance": _source_provenance_summary(item),
            "Filing Readiness Status": _filing_readiness_status(item),
            "Filing Readiness Finality": _filing_readiness_finality(item),
            "Filing Declaration Ready": _filing_declaration_ready(item),
            "Filing Blockers": _filing_blockers(item),
            "Filing Required Evidence": _filing_required_evidence(item),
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
            "TARIC Code": format_taric_display(item.taric_code),
            "TARIC Code Raw": item.taric_code or "",
            "Confidence": _get_confidence(item),
            "Origin Country": item.origin_country or "",
            "Origin Flow Status": item.origin_flow_status or "",
            "Preference Eligible": "Yes" if item.preference_eligible else "No" if item.preference_eligible is not None else "",
            "Agreement": item.preference_agreement or "",
            "Origin Rule": item.origin_rule or "",
            "Origin Review Required": "Yes" if item.origin_review_required else "No",
            "Origin Evidence": "; ".join(item.origin_evidence) if item.origin_evidence else "",
            "Origin Citations": "; ".join(item.origin_citations) if item.origin_citations else "",
            "Origin Physical Proof Acknowledged": "Yes"
            if item.origin_proof_acknowledgement is not None
            and item.origin_proof_acknowledgement.filing_ready_override
            else "No",
            "Origin Proof Acknowledgement": _origin_acknowledgement_summary(item),
            "Origin Evidence Attachments": _origin_attachment_summary(item),
            "Origin Override Records": _origin_override_summary(item),
            "Valuation Method": item.valuation_method_used or "",
            "Valuation Confidence": item.valuation_confidence.value if item.valuation_confidence else "",
            "Classification Reasoning": item.classification_reasoning or "",
            "Confidence Reasoning": item.confidence_reasoning or "",
            "Classification Decision ID": item.classification_decision_id or "",
            "Classification Model Provider": item.classification_model_provider or "",
            "Classification Model ID": item.classification_model_id or "",
            "Classification Prompt SHA": item.classification_prompt_sha or "",
            "Classification Context SHA": item.classification_context_sha or "",
            "Classification TARIC Version": item.classification_taric_version or "",
            "Classification Decided At": item.classification_decided_at,
            "Classification Correlation ID": item.classification_correlation_id or "",
            "Origin Reasoning": item.origin_reasoning or "",
            "Origin Decision ID": item.origin_decision_id or "",
            "Origin Model Provider": item.origin_model_provider or "",
            "Origin Model ID": item.origin_model_id or "",
            "Origin Prompt SHA": item.origin_prompt_sha or "",
            "Origin TARIC Version": item.origin_taric_version or "",
            "Origin Agreement Version": item.origin_agreement_version or "",
            "Origin Decided At": item.origin_decided_at,
            "Origin Correlation ID": item.origin_correlation_id or "",
            "Duty Breakdown": item.duty_breakdown or "",
            "Duty Amount Override": item.duty_amount_override,
            "Valuation Override Records": _valuation_override_summary(item),
            "Valuation Decision ID": item.valuation_decision_id or "",
            "Valuation Model Provider": item.valuation_model_provider or "",
            "Valuation Model ID": item.valuation_model_id or "",
            "Valuation Prompt SHA": item.valuation_prompt_sha or "",
            "Valuation TARIC Version": item.valuation_taric_version or "",
            "Valuation Decided At": item.valuation_decided_at,
            "Valuation Correlation ID": item.valuation_correlation_id or "",
            "Extraction Confidence": item.extraction_confidence,
            "Source Provenance": _source_provenance_summary(item),
            "Description Source": _field_source_summary(item, "description"),
            "Invoice Value Source": _field_source_summary(item, "invoice_value"),
            "Currency Source": _field_source_summary(item, "currency"),
            "Incoterm Source": _field_source_summary(item, "incoterm"),
            "Valuation Additions Source": _field_source_summary(item, "valuation_additions"),
            "Valuation Deductions Source": _field_source_summary(item, "valuation_deductions"),
            "Origin Proof Source": _field_source_summary(item, "origin_proof"),
            "Classification Evidence Source": _field_source_summary(
                item,
                "classification_evidence",
            ),
            "Filing Readiness Status": _filing_readiness_status(item),
            "Filing Readiness Finality": _filing_readiness_finality(item),
            "Filing Declaration Ready": _filing_declaration_ready(item),
            "Filing Blockers": _filing_blockers(item),
            "Filing Required Evidence": _filing_required_evidence(item),
            "Declaration Evidence IDs": "; ".join(item.declaration_evidence_ids),
            "Declaration Source Types": "; ".join(item.declaration_source_types),
            "Declaration Lineage JSON": "\n".join(item.declaration_lineage_json),
            "Regulatory Warnings": "; ".join(item.regulatory_warnings) if item.regulatory_warnings else "",
            "Regulatory Measure Risks": _regulatory_measure_risk_summary(item),
            "ADD/CVD Exposure": "Yes" if _has_add_cvd_exposure(item) else "No",
            "Quota Exposure": "Yes" if _has_quota_exposure(item) else "No",
            "Restriction/Licence/Proof Exposure": "Yes"
            if _has_proof_licence_restriction_exposure(item)
            else "No",
            "Regulatory Citations": "; ".join(item.regulatory_citations) if item.regulatory_citations else "",
            "Regulatory Review Required": _regulatory_review_labels(item),
            "Regulatory Review Missing Fields": _missing_regulatory_review_labels(item),
            "Manufacturer": _first_text(item.regulatory_manufacturer, item.manufacturer_name),
            "Additional TARIC Code": _additional_code_text(item),
            "Proof/Licence Present": _yes_no(
                _first_bool(
                    item.regulatory_proof_or_licence_present,
                    item.proof_or_licence_present,
                )
            ),
            "Quota Claim": _yes_no(
                _first_bool(item.regulatory_quota_claimed, item.quota_claim)
            ),
            "Manual Signoff Required": "Yes" if _manual_signoff_required(item) else "No",
            "Manual Signoff Completed": "Yes" if _manual_signoff_completed(item) else "No",
            "Manual Signoff Comment": item.manual_signoff_comment or "",
            "Manual Signoff": "Yes" if _manual_signoff_completed(item) else "No" if item.regulatory_review_required() else "",
            "Review Comment": _first_text(
                item.regulatory_review_comment,
                item.manual_signoff_comment,
            ),
            "Regulatory Reviewed At": item.regulatory_reviewed_at,
            "Missing Information": "; ".join(item.missing_information) if item.missing_information else "",
            "Clarification Needed": item.clarification_needed or "",
            "Reviewed At": item.reviewed_at,
            "Status": item.status.value if item.status else "",
        })
    return rows


_CURRENCY_COLUMNS = {"Invoice Value", "Duty Amount", "Duty Amount Override", "Customs Value"}
_PERCENT_COLUMNS = {"Duty Rate (%)", "Candidate Duty Rate (%)"}
_DATE_COLUMNS = {
    "Reviewed At",
    "Regulatory Reviewed At",
    "Classification Decided At",
    "Origin Decided At",
    "Valuation Decided At",
}

_ITEMS_HEADER_ORDER = [
    "Line Number", "Description", "TARIC Code", "TARIC Code Raw", "TARIC Description",
    "Confidence", "Origin Country", "Preference Eligible", "Agreement",
    "Invoice Value", "Currency", "Duty Rate (%)", "Candidate Duty Rate (%)", "Duty Review Reason",
    "Duty Amount", "Duty Amount Override", "Customs Value",
    "Legal Notes", "Required Documents", "Extraction Confidence", "Source Provenance",
    "Filing Readiness Status", "Filing Readiness Finality", "Filing Declaration Ready",
    "Filing Blockers", "Filing Required Evidence", "Status", "Error Message",
]

_AUDIT_HEADER_ORDER = [
    "Line Number", "Description", "TARIC Code", "TARIC Code Raw", "Confidence",
    "Origin Country", "Origin Flow Status", "Preference Eligible", "Agreement",
    "Origin Rule", "Origin Review Required", "Origin Evidence", "Origin Citations",
    "Origin Physical Proof Acknowledged", "Origin Proof Acknowledgement",
    "Origin Evidence Attachments", "Origin Override Records",
    "Valuation Method", "Valuation Confidence",
    "Classification Reasoning", "Confidence Reasoning", "Origin Reasoning",
    "Classification Decision ID", "Classification Model Provider",
    "Classification Model ID", "Classification Prompt SHA", "Classification Context SHA",
    "Classification TARIC Version", "Classification Decided At",
    "Classification Correlation ID", "Origin Decision ID",
    "Origin Model Provider", "Origin Model ID", "Origin Prompt SHA",
    "Origin TARIC Version", "Origin Agreement Version", "Origin Decided At",
    "Origin Correlation ID", "Duty Breakdown", "Duty Amount Override",
    "Valuation Override Records", "Valuation Decision ID",
    "Valuation Model Provider", "Valuation Model ID", "Valuation Prompt SHA",
    "Valuation TARIC Version", "Valuation Decided At",
    "Valuation Correlation ID", "Extraction Confidence", "Source Provenance",
    "Description Source", "Invoice Value Source", "Currency Source",
    "Incoterm Source", "Valuation Additions Source", "Valuation Deductions Source",
    "Origin Proof Source", "Classification Evidence Source",
    "Filing Readiness Status", "Filing Readiness Finality",
    "Filing Declaration Ready", "Filing Blockers", "Filing Required Evidence",
    "Duty Breakdown", "Declaration Evidence IDs", "Declaration Source Types",
    "Declaration Lineage JSON", "Regulatory Warnings",
    "Regulatory Measure Risks", "ADD/CVD Exposure", "Quota Exposure",
    "Restriction/Licence/Proof Exposure", "Regulatory Citations", "Regulatory Review Required",
    "Regulatory Review Missing Fields", "Manufacturer", "Additional TARIC Code",
    "Proof/Licence Present", "Quota Claim", "Manual Signoff Required",
    "Manual Signoff Completed", "Manual Signoff Comment", "Manual Signoff",
    "Review Comment", "Regulatory Reviewed At", "Missing Information",
    "Clarification Needed",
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
