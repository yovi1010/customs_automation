"""Reviewer-facing packet summaries derived from document validation."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.models import PacketDocumentChecklist
from customs_assistant.batch.document_intelligence.review_questions import (
    EvidenceSpecificReviewQuestion,
    build_evidence_specific_review_questions,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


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
_PACKET_REVIEW_ISSUE_SECTION_INDEX = {section: index for index, section in enumerate(PACKET_REVIEW_ISSUE_SECTION_ORDER)}
_PACKET_REVIEW_ISSUE_SEVERITY_ORDER = {
    DocumentValidationSeverity.BLOCKING: 0,
    DocumentValidationSeverity.REVIEW_REQUIRED: 1,
    DocumentValidationSeverity.INFO: 2,
}

_PRIMARY_INVOICE_ISSUE_IDS = {
    "missing_primary_goods_invoice",
    "multiple_primary_goods_invoices",
}
_OCR_ISSUE_PREFIXES = ("ocr_routing_review:", "ocr_quality:")
_TRIAGE_ISSUE_PREFIXES = ("triage_disagreement:",)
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
_ISSUE_CODE_RE = re.compile(r"[^a-z0-9_]+")


class PacketReviewIssueCard(BaseModel):
    """Reviewer-facing packet issue card with routed checklist section.

    Args:
        issue_id: Stable issue identifier from validation.
        severity: Whether this issue blocks or requires review.
        field_key: Affected declaration/document field.
        document: Source document filename when known.
        page_range: One-based page range when known.
        message: Reviewer-facing issue message.
        evidence_snippets: Short supporting excerpts.
        suggested_action: Suggested reviewer action.
        section: Routed packet review checklist section.
    """

    issue_id: str
    severity: DocumentValidationSeverity
    field_key: str = ""
    document: str = ""
    page_range: list[int] = Field(default_factory=list)
    message: str
    evidence_snippets: list[str] = Field(default_factory=list)
    suggested_action: str = ""
    section: PacketReviewIssueSection


def stable_packet_review_issue_code(issue_id: str) -> str:
    """Return the normalized issue family used by localization and deduplication."""

    raw_code = issue_id.partition(":")[0].strip().casefold().replace("-", "_")
    normalized = _ISSUE_CODE_RE.sub("_", raw_code).strip("_")
    return normalized or "validation_issue"


def packet_review_issue_identity(
    card: PacketReviewIssueCard,
) -> tuple[str, str, str, str, tuple[int, ...]]:
    """Return a source-aware identity that retains distinct review evidence."""

    return (
        stable_packet_review_issue_code(card.issue_id),
        card.issue_id.partition(":")[2].strip().casefold(),
        card.document.strip().casefold(),
        card.field_key.strip().casefold(),
        tuple(card.page_range),
    )


def review_issue_error_class(issue_id: str) -> str:
    """Return a safe error class without preserving exception text."""

    normalized = issue_id.strip().casefold()
    if "schema" in normalized:
        return "SchemaValidationError"
    if "pydantic" in normalized:
        return "PydanticValidationError"
    if normalized.startswith("field_verification:"):
        return "FieldVerificationIssue"
    return "DocumentValidationIssue"


class PacketReviewIssueSectionSummary(BaseModel):
    """Validation issues grouped for one operator checklist section.

    Args:
        section: Stable packet review issue section.
        issue_count: Number of issues in this section.
        issues: Issue cards preserved with source evidence, actions, and
            routed section.
    """

    section: PacketReviewIssueSection
    issue_count: int = Field(default=0, ge=0)
    issues: list[PacketReviewIssueCard] = Field(default_factory=list)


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
        document_checklist: Packet-level expected document-family checklist.
        issues: Issue cards preserved for review and audit context.
        issue_sections: Issue cards grouped into operator checklist sections.
    """

    status: PacketReviewStatus = PacketReviewStatus.READY
    validation_status: DocumentValidationStatus = DocumentValidationStatus.PASS
    can_process: bool = True
    issue_count: int = Field(default=0, ge=0)
    blocking_issue_count: int = Field(default=0, ge=0)
    review_issue_count: int = Field(default=0, ge=0)
    requires_primary_invoice_confirmation: bool = False
    document_checklist: PacketDocumentChecklist = Field(default_factory=PacketDocumentChecklist)
    issues: list[PacketReviewIssueCard] = Field(default_factory=list)
    issue_sections: list[PacketReviewIssueSectionSummary] = Field(default_factory=list)
    review_questions: list[EvidenceSpecificReviewQuestion] = Field(default_factory=list)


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
        or issue_id.startswith("pre_decision_no_normalized_goods_lines")
        or issue_id.startswith("pre_decision_goods_line_")
        or issue_id.startswith("invalid_primary_type:")
        or field_key == "document.primary_goods_document"
        or field_key == "goods.line_items"
    ):
        return PacketReviewIssueSection.PRIMARY_INVOICE

    if issue_id.startswith(_OCR_ISSUE_PREFIXES) or field_key.startswith("ocr."):
        return PacketReviewIssueSection.OCR_QUALITY

    if issue_id.startswith(_TRIAGE_ISSUE_PREFIXES) or field_key == "document.triage":
        return PacketReviewIssueSection.OTHER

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

    if issue_id == "origin_country_mismatch" or field_key.startswith("origin.") or field_key in _ORIGIN_FIELD_KEYS:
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

    issue_cards = _build_packet_review_issue_cards(issues)
    return _build_packet_review_issue_sections_from_cards(issue_cards)


def _build_packet_review_issue_cards(
    issues: Iterable[DocumentValidationIssue],
) -> list[PacketReviewIssueCard]:
    """Return issue cards sorted by section, severity, then source order."""

    indexed_cards: list[tuple[int, PacketReviewIssueCard]] = []
    identity_indexes: dict[tuple[str, str, str, str, tuple[int, ...]], int] = {}
    for index, issue in enumerate(issues):
        card = _packet_review_issue_card_from_validation(issue)
        identity = packet_review_issue_identity(card)
        existing_index = identity_indexes.get(identity)
        if existing_index is None:
            identity_indexes[identity] = len(indexed_cards)
            indexed_cards.append((index, card))
            continue

        source_index, existing = indexed_cards[existing_index]
        merged_snippets = list(dict.fromkeys([*existing.evidence_snippets, *card.evidence_snippets]))
        indexed_cards[existing_index] = (
            source_index,
            existing.model_copy(update={"evidence_snippets": merged_snippets}),
        )
    return [
        card
        for _, card in sorted(
            indexed_cards,
            key=_packet_review_issue_card_sort_key,
        )
    ]


def _packet_review_issue_card_from_validation(
    issue: DocumentValidationIssue,
) -> PacketReviewIssueCard:
    """Copy a validation issue into a routed packet review issue card."""

    return PacketReviewIssueCard(
        issue_id=issue.issue_id,
        severity=issue.severity,
        field_key=issue.field_key,
        document=issue.document,
        page_range=list(issue.page_range),
        message=issue.message,
        evidence_snippets=list(issue.evidence_snippets),
        suggested_action=issue.suggested_action,
        section=route_packet_review_issue(issue),
    )


def _packet_review_issue_card_sort_key(
    indexed_card: tuple[int, PacketReviewIssueCard],
) -> tuple[int, int, int]:
    """Return deterministic section and severity sort key for an issue card."""

    source_index, card = indexed_card
    return (
        _PACKET_REVIEW_ISSUE_SECTION_INDEX[card.section],
        _PACKET_REVIEW_ISSUE_SEVERITY_ORDER[card.severity],
        source_index,
    )


def _build_packet_review_issue_sections_from_cards(
    issue_cards: Iterable[PacketReviewIssueCard],
) -> list[PacketReviewIssueSectionSummary]:
    """Group pre-routed issue cards into non-empty deterministic sections."""

    grouped: dict[PacketReviewIssueSection, list[PacketReviewIssueCard]] = {
        section: [] for section in PACKET_REVIEW_ISSUE_SECTION_ORDER
    }
    for issue_card in issue_cards:
        grouped[issue_card.section].append(issue_card)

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
        issue.severity == DocumentValidationSeverity.BLOCKING for issue in report.issues
    )
    if has_blocking_issue or report.status == DocumentValidationStatus.BLOCKED:
        return PacketReviewStatus.BLOCKED

    has_review_issue = report.review_issue_count > 0 or any(
        issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED for issue in report.issues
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
        Pydantic-backed packet review summary with validation counts, review
        flags, routed sections, and issue cards copied from the source report.
    """

    issue_cards = _build_packet_review_issue_cards(report.issues)
    return PacketReviewSummary(
        status=packet_review_status_from_validation(report),
        validation_status=report.status,
        can_process=report.can_process,
        issue_count=len(issue_cards),
        blocking_issue_count=(
            sum(card.severity == DocumentValidationSeverity.BLOCKING for card in issue_cards)
            if report.issues
            else report.blocking_issue_count
        ),
        review_issue_count=(
            sum(card.severity == DocumentValidationSeverity.REVIEW_REQUIRED for card in issue_cards)
            if report.issues
            else report.review_issue_count
        ),
        requires_primary_invoice_confirmation=(report.requires_primary_invoice_confirmation),
        document_checklist=report.document_checklist.model_copy(deep=True),
        issues=issue_cards,
        issue_sections=_build_packet_review_issue_sections_from_cards(issue_cards),
        review_questions=build_evidence_specific_review_questions(report),
    )
