"""Strict localization for reviewer validation and approval issues."""

from __future__ import annotations

from dataclasses import dataclass

from app.i18n import t_strict
from customs_assistant.batch.document_intelligence.review_summary import (
    stable_packet_review_issue_code,
)


@dataclass(frozen=True)
class LocalizedReviewIssue:
    """Localized consequence and action selected from a stable issue code."""

    issue_code: str
    consequence: str
    action: str


_ISSUE_CATEGORY_BY_CODE: dict[str, str] = {
    "missing_primary_goods_invoice": "missing_primary",
    "multiple_primary_goods_invoices": "multiple_primary",
    "invalid_primary_type": "invalid_primary",
    "invalid_primary_selection": "primary_selection",
    "invoice_line_coverage_incomplete": "line_extraction",
    "invoice_line_extraction_failed": "line_extraction",
    "invoice_line_extraction_not_checked": "line_extraction",
    "invoice_material_verifier_dispute": "field_verification",
    "pre_decision_goods_line_missing_quantity_or_value": "line_extraction",
    "pre_decision_goods_line_quantity_unit_needs_review": "line_extraction",
    "pre_decision_invoice_value_currency_missing": "missing_information",
    "pre_decision_no_normalized_goods_lines": "line_extraction",
    "primary_invoice_missing_goods_value_table": "line_extraction",
    "origin_country_mismatch": "conflict",
    "bundle_conflict": "conflict",
    "packet_consistency": "conflict",
    "certificate_goods_row_coverage": "certificate",
    "certificate_markers_missing": "certificate",
    "certificate_origin_country_conflict": "certificate",
    "document_checklist_ambiguous": "document_choice",
    "document_checklist_missing": "missing_information",
    "missing_fact": "missing_information",
    "missing_information": "missing_information",
    "ocr_quality": "ocr_review",
    "ocr_routing_review": "ocr_review",
    "field_verification": "field_verification",
    "schema_validation_error": "field_verification",
    "pydantic_validation_error": "field_verification",
}


def localize_review_issue(issue_id: str) -> LocalizedReviewIssue:
    """Return strict reviewer guidance without consulting raw backend text."""

    issue_code = stable_packet_review_issue_code(issue_id)
    category = _ISSUE_CATEGORY_BY_CODE.get(issue_code)
    if "package_row_incomplete" in issue_id or "package_total_scope_gap" in issue_id:
        category = "missing_information"
    if category is None and issue_code.startswith("line_set_"):
        category = "line_extraction"
    category = category or "generic"
    return LocalizedReviewIssue(
        issue_code=issue_code,
        consequence=t_strict(f"batch.review_issue_{category}_consequence"),
        action=t_strict(f"batch.review_issue_{category}_action"),
    )


def review_issue_document_label(document: str) -> str:
    """Return a source document label with a localized packet fallback."""

    return document.strip() or t_strict("batch.review_issue_packet_fallback")


def review_issue_field_label(field_key: str) -> str:
    """Return a localized field/row label without exposing internal paths."""

    normalized = field_key.strip().casefold()
    package_labels = {"package_count": "count", "package_type": "type", "net_weight": "net", "gross_weight": "gross", "container_number": "container", "complete": "scope"}
    if normalized.startswith("package.") and normalized.rsplit(".", 1)[-1] in package_labels:
        return t_strict(f"flow.packet_{package_labels[normalized.rsplit('.', 1)[-1]]}_label")
    if normalized == "invoice.tax_amount":
        return t_strict("flow.packet_tax_label")
    keys = {
        "document.primary_goods_document": "batch.review_issue_primary_invoice_field",
        "document.checklist": "batch.review_issue_packet_document_field",
        "document.triage": "batch.review_issue_document_type_field",
        "goods.line_items": "batch.review_issue_goods_rows_field",
        "goods.description": "batch.review_issue_goods_description_field",
        "goods.line_value": "batch.review_issue_goods_value_field",
        "goods.line.value": "batch.review_issue_goods_value_field",
        "goods.quantity": "batch.review_issue_quantity_field",
        "invoice.goods_value": "batch.review_issue_goods_value_field",
        "invoice.total_amount": "batch.review_issue_invoice_total_field",
        "invoice.invoice_number": "batch.review_issue_invoice_number_field",
        "party.shipper": "batch.review_issue_shipper_field",
        "country.origin_country": "batch.review_issue_origin_country_field",
        "origin.claimed_origin": "batch.review_issue_origin_country_field",
        "certificate.goods_rows": "batch.review_issue_certificate_goods_rows_field",
    }
    return t_strict(keys.get(normalized, "batch.review_issue_field_fallback"))
