"""Reviewer-facing packet summaries derived from document validation."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)


class PacketReviewStatus(StrEnum):
    """Top-level packet review status for human-in-the-loop workflows."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"


class PacketReviewIssueSection(StrEnum):
    """Stable operator checklist section for packet validation issues."""

    PRIMARY_INVOICE = "primary_invoice"
    OCR_QUALITY = "ocr_quality"
    INVOICE_FACTS = "invoice_facts"
    PARTIES = "parties"
    MISSING_INFORMATION = "missing_information"
    TOTALS = "totals"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TRANSPORT = "transport"
    PACKING = "packing"
    CERTIFICATES = "certificates"
    OTHER = "other"


PACKET_REVIEW_ISSUE_SECTION_ORDER: tuple[PacketReviewIssueSection, ...] = (
    PacketReviewIssueSection.PRIMARY_INVOICE,
    PacketReviewIssueSection.OCR_QUALITY,
    PacketReviewIssueSection.INVOICE_FACTS,
    PacketReviewIssueSection.PARTIES,
    PacketReviewIssueSection.MISSING_INFORMATION,
    PacketReviewIssueSection.TOTALS,
    PacketReviewIssueSection.ORIGIN,
    PacketReviewIssueSection.VALUATION,
    PacketReviewIssueSection.TRANSPORT,
    PacketReviewIssueSection.PACKING,
    PacketReviewIssueSection.CERTIFICATES,
    PacketReviewIssueSection.OTHER,
)

_PRIMARY_INVOICE_ISSUE_IDS = {
    "missing_primary_goods_invoice",
    "multiple_primary_goods_invoices",
}
_OCR_ISSUE_PREFIXES = ("ocr_routing_review:", "ocr_quality:")
_TOTAL_FIELD_KEYS = {
    "invoice.goods_value",
    "invoice.tax_amount",
    "invoice.discount_amount",
    "invoice.total_amount",
}
_ORIGIN_FIELD_KEYS = {
    "country.origin_country",
    "country.destination_country",
    "country.dispatch_country",
    "country.manufacturer_country",
}
_TRANSPORT_FIELD_KEYS = {
    "reference.transport_reference",
}


class PacketReviewIssueSectionSummary(BaseModel):
    """Validation issues grouped for one operator checklist section.

    Args:
        section: Stable packet review issue section.
        issue_count: Number of issues in this section.
        issues: Validation issues preserved with source evidence and actions.
    """

    section: PacketReviewIssueSection
    issue_count: int = Field(default=0, ge=0)
    issues: list[DocumentValidationIssue] = Field(default_factory=list)


class PacketReviewSummary(BaseModel):
    """Packet-level summary for reviewer and downstream workflow gates.

    Args:
        status: Packet status after validation status and issue override mapping.
        validation_status: Source document validation status.
        can_process: Whether downstream processing may continue.
        issue_count: Total number of validation issues surfaced to the reviewer.
        blocking_issue_count: Count of blocking validation issues.
        review_issue_count: Count of review-required validation issues.
        requires_primary_invoice_confirmation: Whether primary invoice review is
            required.
        issues: Validation issues preserved for review and audit context.
        issue_sections: Validation issues grouped into operator checklist
            sections.
    """

    status: PacketReviewStatus = PacketReviewStatus.READY
    validation_status: DocumentValidationStatus = DocumentValidationStatus.PASS
    can_process: bool = True
    issue_count: int = Field(default=0, ge=0)
    blocking_issue_count: int = Field(default=0, ge=0)
    review_issue_count: int = Field(default=0, ge=0)
    requires_primary_invoice_confirmation: bool = False
    issues: list[DocumentValidationIssue] = Field(default_factory=list)
    issue_sections: list[PacketReviewIssueSectionSummary] = Field(default_factory=list)


def route_packet_review_issue(issue: DocumentValidationIssue) -> PacketReviewIssueSection:
    """Route a validation issue to a stable packet review checklist section.

    Args:
        issue: Validation issue produced by document packet validation.

    Returns:
        Deterministic operator-facing checklist section.
    """

    issue_id = issue.issue_id.strip().casefold()
    field_key = issue.field_key.strip().casefold()

    if (
        issue_id in _PRIMARY_INVOICE_ISSUE_IDS
        or issue_id.startswith("invalid_primary_type:")
        or field_key == "document.primary_goods_document"
    ):
        return PacketReviewIssueSection.PRIMARY_INVOICE

    if issue_id.startswith(_OCR_ISSUE_PREFIXES) or field_key.startswith("ocr."):
        return PacketReviewIssueSection.OCR_QUALITY

    if issue_id.startswith("certificate_markers_missing") or "certificate" in field_key:
        return PacketReviewIssueSection.CERTIFICATES

    if issue_id == "invoice_total_mismatch":
        return PacketReviewIssueSection.TOTALS

    if issue_id.startswith("missing_information:"):
        return PacketReviewIssueSection.MISSING_INFORMATION

    if issue_id.startswith("missing_fact:invoice."):
        return PacketReviewIssueSection.INVOICE_FACTS

    if field_key.startswith("invoice.") and field_key not in _TOTAL_FIELD_KEYS:
        return PacketReviewIssueSection.INVOICE_FACTS

    if issue_id.startswith("missing_fact:party.") or field_key.startswith("party."):
        return PacketReviewIssueSection.PARTIES

    if field_key in _TOTAL_FIELD_KEYS:
        return PacketReviewIssueSection.TOTALS

    if (
        issue_id == "origin_country_mismatch"
        or field_key.startswith("origin.")
        or field_key in _ORIGIN_FIELD_KEYS
    ):
        return PacketReviewIssueSection.ORIGIN

    if field_key.startswith("valuation.") or field_key.startswith("incoterm."):
        return PacketReviewIssueSection.VALUATION

    if field_key.startswith("transport.") or field_key in _TRANSPORT_FIELD_KEYS:
        return PacketReviewIssueSection.TRANSPORT

    if field_key.startswith("package."):
        return PacketReviewIssueSection.PACKING

    if issue_id.startswith(("missing_fact:", "confirmation_required:")):
        return PacketReviewIssueSection.MISSING_INFORMATION

    return PacketReviewIssueSection.OTHER


def build_packet_review_issue_sections(
    issues: Iterable[DocumentValidationIssue],
) -> list[PacketReviewIssueSectionSummary]:
    """Group validation issues by deterministic packet review checklist section.

    Args:
        issues: Validation issues to route.

    Returns:
        Non-empty section summaries ordered by the packet review checklist order.
    """

    grouped: dict[PacketReviewIssueSection, list[DocumentValidationIssue]] = {
        section: [] for section in PACKET_REVIEW_ISSUE_SECTION_ORDER
    }
    for issue in issues:
        grouped[route_packet_review_issue(issue)].append(issue)

    return [
        PacketReviewIssueSectionSummary(
            section=section,
            issue_count=len(section_issues),
            issues=section_issues,
        )
        for section in PACKET_REVIEW_ISSUE_SECTION_ORDER
        if (section_issues := grouped[section])
    ]


def packet_review_status_from_validation(
    report: DocumentValidationReport,
) -> PacketReviewStatus:
    """Map document validation output to a packet review status.

    Args:
        report: Validation report produced by the document validation engine.

    Returns:
        Reviewer-facing packet status. Blocking and review issue evidence takes
        precedence over a stale or inconsistent passing validation status.
    """

    has_blocking_issue = report.blocking_issue_count > 0 or any(
        issue.severity == DocumentValidationSeverity.BLOCKING
        for issue in report.issues
    )
    if has_blocking_issue or report.status == DocumentValidationStatus.BLOCKED:
        return PacketReviewStatus.BLOCKED

    has_review_issue = report.review_issue_count > 0 or any(
        issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
        for issue in report.issues
    )
    if has_review_issue or report.status == DocumentValidationStatus.REVIEW_REQUIRED:
        return PacketReviewStatus.NEEDS_REVIEW

    return PacketReviewStatus.READY


def build_packet_review_summary(
    report: DocumentValidationReport,
) -> PacketReviewSummary:
    """Build a packet review summary from a validation report.

    Args:
        report: Validation report to summarize.

    Returns:
        Pydantic-backed packet review summary with validation counts and review
        flags preserved from the source report.
    """

    return PacketReviewSummary(
        status=packet_review_status_from_validation(report),
        validation_status=report.status,
        can_process=report.can_process,
        issue_count=len(report.issues),
        blocking_issue_count=report.blocking_issue_count,
        review_issue_count=report.review_issue_count,
        requires_primary_invoice_confirmation=(
            report.requires_primary_invoice_confirmation
        ),
        issues=list(report.issues),
        issue_sections=build_packet_review_issue_sections(report.issues),
    )
