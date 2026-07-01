"""Tests for routing packet review issues into operator checklist sections."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationSeverity,
    PacketReviewIssueSection,
    build_packet_review_issue_sections,
    build_packet_review_summary,
    route_packet_review_issue,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)


def _issue(
    issue_id: str,
    field_key: str,
    *,
    severity: DocumentValidationSeverity = DocumentValidationSeverity.REVIEW_REQUIRED,
) -> DocumentValidationIssue:
    """Return a synthetic validation issue for router tests."""

    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        message="Synthetic reviewer-facing validation issue.",
        suggested_action="Review the synthetic issue.",
    )


@pytest.mark.parametrize(
    ("issue", "expected_section"),
    [
        (
            _issue(
                "missing_primary_goods_invoice",
                "document.primary_goods_document",
                severity=DocumentValidationSeverity.BLOCKING,
            ),
            PacketReviewIssueSection.PRIMARY_INVOICE,
        ),
        (
            _issue("ocr_routing_review:synthetic_invoice.pdf", "ocr.routing"),
            PacketReviewIssueSection.OCR_QUALITY,
        ),
        (
            _issue("ocr_quality:synthetic_invoice.pdf:1", "ocr.quality"),
            PacketReviewIssueSection.OCR_QUALITY,
        ),
        (
            _issue("missing_fact:invoice.invoice_number", "invoice.invoice_number"),
            PacketReviewIssueSection.INVOICE_FACTS,
        ),
        (
            _issue("missing_fact:party.seller", "party.seller"),
            PacketReviewIssueSection.PARTIES,
        ),
        (
            _issue("missing_information:1", "unknown_required_document"),
            PacketReviewIssueSection.MISSING_INFORMATION,
        ),
        (
            _issue("invoice_total_mismatch", "invoice.total_amount"),
            PacketReviewIssueSection.TOTALS,
        ),
        (
            _issue("origin_country_mismatch", "country.origin_country"),
            PacketReviewIssueSection.ORIGIN,
        ),
        (
            _issue("missing_fact:valuation.adjustment_amount", "valuation.adjustment_amount"),
            PacketReviewIssueSection.VALUATION,
        ),
        (
            _issue("missing_fact:transport.container_number", "transport.container_number"),
            PacketReviewIssueSection.TRANSPORT,
        ),
        (
            _issue("missing_fact:package.gross_weight", "package.gross_weight"),
            PacketReviewIssueSection.PACKING,
        ),
        (
            _issue(
                "certificate_markers_missing:synthetic_origin_certificate.pdf",
                "origin.certificate_completeness",
            ),
            PacketReviewIssueSection.CERTIFICATES,
        ),
        (
            _issue("triage_disagreement:synthetic_invoice.pdf", "document.triage"),
            PacketReviewIssueSection.OTHER,
        ),
        (
            _issue("bundle_conflict:synthetic", "unmapped.synthetic_field"),
            PacketReviewIssueSection.OTHER,
        ),
    ],
)
def test_packet_review_issue_router_maps_expected_sections(
    issue: DocumentValidationIssue,
    expected_section: PacketReviewIssueSection,
) -> None:
    """Validation issue IDs and field keys should route to stable sections."""

    assert route_packet_review_issue(issue) == expected_section


def test_packet_review_issue_sections_are_deterministically_ordered() -> None:
    """Grouped issue sections should follow checklist order, not input order."""

    issues = [
        _issue("bundle_conflict:unknown", "unmapped.synthetic_field"),
        _issue("invoice_total_mismatch", "invoice.total_amount"),
        _issue("missing_fact:party.buyer", "party.buyer"),
        _issue("missing_primary_goods_invoice", "document.primary_goods_document"),
        _issue("ocr_quality:synthetic_invoice.pdf:1", "ocr.quality"),
        _issue("missing_information:1", "free_text_unknown"),
        _issue("missing_fact:party.seller", "party.seller"),
    ]

    sections = build_packet_review_issue_sections(issues)

    assert [section.section for section in sections] == [
        PacketReviewIssueSection.PRIMARY_INVOICE,
        PacketReviewIssueSection.OCR_QUALITY,
        PacketReviewIssueSection.PARTIES,
        PacketReviewIssueSection.MISSING_INFORMATION,
        PacketReviewIssueSection.TOTALS,
        PacketReviewIssueSection.OTHER,
    ]
    assert [
        issue.issue_id
        for section in sections
        if section.section == PacketReviewIssueSection.PARTIES
        for issue in section.issues
    ] == ["missing_fact:party.buyer", "missing_fact:party.seller"]


def test_packet_review_summary_exposes_routed_issue_sections() -> None:
    """Packet review summaries should expose the same routed checklist sections."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _issue("ocr_quality:synthetic_invoice.pdf:1", "ocr.quality"),
            _issue("invoice_total_mismatch", "invoice.total_amount"),
        ],
        review_issue_count=2,
    )

    summary = build_packet_review_summary(report)

    assert [section.section for section in summary.issue_sections] == [
        PacketReviewIssueSection.OCR_QUALITY,
        PacketReviewIssueSection.TOTALS,
    ]
    assert [section.issue_count for section in summary.issue_sections] == [1, 1]


def test_packet_review_summary_keeps_triage_disagreement_in_stable_section() -> None:
    """Triage disagreement issues should keep deterministic review routing."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _issue(
                "triage_disagreement:synthetic_invoice.pdf",
                "document.triage",
            )
        ],
        review_issue_count=1,
    )

    summary = build_packet_review_summary(report)

    assert summary.issue_sections[0].section == PacketReviewIssueSection.OTHER
    assert summary.issue_sections[0].issues[0].issue_id == (
        "triage_disagreement:synthetic_invoice.pdf"
    )
