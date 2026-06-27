"""Tests for packet review summaries built from validation reports."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketReviewStatus,
    build_packet_review_summary,
)


def _issue(
    issue_id: str,
    severity: DocumentValidationSeverity,
) -> DocumentValidationIssue:
    """Return a synthetic validation issue."""

    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=severity,
        field_key="invoice.invoice_number",
        message="Synthetic reviewer-facing validation issue.",
    )


def test_pass_without_issues_maps_to_ready() -> None:
    """A clean validation report should become ready for review workflow use."""

    report = DocumentValidationReport(status=DocumentValidationStatus.PASS)

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.READY
    assert summary.can_process is True
    assert summary.issue_count == 0
    assert summary.blocking_issue_count == 0
    assert summary.review_issue_count == 0


def test_review_issues_map_to_needs_review() -> None:
    """Review-required validation output should surface as needs_review."""

    review_issue = _issue(
        "missing_fact:invoice.invoice_number",
        DocumentValidationSeverity.REVIEW_REQUIRED,
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[review_issue],
        review_issue_count=1,
        can_process=True,
    )

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.NEEDS_REVIEW
    assert summary.can_process is True
    assert summary.issues == [review_issue]


def test_blocking_issues_map_to_blocked() -> None:
    """Blocking validation output should surface as blocked."""

    blocking_issue = _issue(
        "missing_primary_goods_invoice",
        DocumentValidationSeverity.BLOCKING,
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[blocking_issue],
        blocking_issue_count=1,
        can_process=False,
    )

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.BLOCKED
    assert summary.can_process is False
    assert summary.issues == [blocking_issue]


def test_blocking_issue_count_overrides_inconsistent_pass_status() -> None:
    """Blocking counts should block even if the source status is stale pass."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        blocking_issue_count=1,
        review_issue_count=2,
        can_process=False,
    )

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.BLOCKED
    assert summary.blocking_issue_count == 1
    assert summary.review_issue_count == 2


def test_review_count_overrides_inconsistent_pass_status_without_blockers() -> None:
    """Review counts should require review when no blocking issues exist."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.PASS,
        review_issue_count=1,
        can_process=True,
    )

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.NEEDS_REVIEW
    assert summary.blocking_issue_count == 0
    assert summary.review_issue_count == 1


def test_counts_and_can_process_are_preserved() -> None:
    """Summary count and process fields should mirror validation report fields."""

    issues = [
        _issue("blocking:1", DocumentValidationSeverity.BLOCKING),
        _issue("blocking:2", DocumentValidationSeverity.BLOCKING),
        _issue("review:1", DocumentValidationSeverity.REVIEW_REQUIRED),
        _issue("review:2", DocumentValidationSeverity.REVIEW_REQUIRED),
        _issue("review:3", DocumentValidationSeverity.REVIEW_REQUIRED),
    ]
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=issues,
        blocking_issue_count=2,
        review_issue_count=3,
        can_process=False,
    )

    summary = build_packet_review_summary(report)

    assert summary.issue_count == 5
    assert summary.blocking_issue_count == 2
    assert summary.review_issue_count == 3
    assert summary.can_process is False


def test_primary_invoice_confirmation_flag_is_preserved() -> None:
    """Primary invoice confirmation flag should carry into packet review."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        blocking_issue_count=1,
        can_process=False,
        requires_primary_invoice_confirmation=True,
    )

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.BLOCKED
    assert summary.requires_primary_invoice_confirmation is True
