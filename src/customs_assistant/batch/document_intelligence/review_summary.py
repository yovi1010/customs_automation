"""Reviewer-facing packet summaries derived from document validation."""

from __future__ import annotations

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
    """

    status: PacketReviewStatus = PacketReviewStatus.READY
    validation_status: DocumentValidationStatus = DocumentValidationStatus.PASS
    can_process: bool = True
    issue_count: int = Field(default=0, ge=0)
    blocking_issue_count: int = Field(default=0, ge=0)
    review_issue_count: int = Field(default=0, ge=0)
    requires_primary_invoice_confirmation: bool = False
    issues: list[DocumentValidationIssue] = Field(default_factory=list)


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
    )
