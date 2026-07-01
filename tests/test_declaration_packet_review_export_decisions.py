"""Tests for DAI-044 packet review decisions in export/audit output."""

from __future__ import annotations

from datetime import UTC, datetime

from customs_assistant.batch.declaration_packet_review_export import (
    UNRESOLVED_REVIEW_ISSUES_WARNING,
    build_declaration_packet_review_export,
    check_declaration_packet_review_audit_completeness,
)
from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    HumanCorrectionEvent,
    build_packet_review_summary,
    build_review_queue,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    MAX_REVIEW_QUEUE_EVIDENCE_SNIPPET_CHARS,
    apply_review_queue_action,
)

FIXED_TIMESTAMP = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


def test_export_includes_unresolved_blocking_issue_with_sources_and_warning() -> None:
    """Open blocking packet issues remain visible with evidence and warning."""

    report = _validation_report(
        severity=DocumentValidationSeverity.BLOCKING,
        status=DocumentValidationStatus.BLOCKED,
    )
    queue = build_review_queue(report)

    export = build_declaration_packet_review_export(
        job_id="job-dai-044-open",
        shipment_id="shipment-dai-044-open",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(report),
        review_queue=queue,
    )

    assert export.packet_readiness_status == "blocked"
    assert export.human_attention_warning == UNRESOLVED_REVIEW_ISSUES_WARNING
    assert UNRESOLVED_REVIEW_ISSUES_WARNING in export.export_warnings
    assert [issue.issue_id for issue in export.open_review_issues] == [
        "missing_primary_goods_invoice"
    ]
    issue = export.open_review_issues[0]
    assert issue.severity == "blocking"
    assert issue.status == "open"
    assert issue.human_attention_required is True
    assert issue.evidence_snippets == ["No primary invoice marker found."]
    assert issue.source_references[0].document == "synthetic_invoice.pdf"
    assert issue.source_references[0].page_range == [1]
    assert issue.source_references[0].field_key == "document.primary_goods_document"

    completeness = check_declaration_packet_review_audit_completeness(export)
    assert completeness.incomplete_count == 1
    finding = next(
        item
        for item in completeness.findings
        if item.finding_id == "reviewer_decision:open_packet_issue:missing_primary_goods_invoice"
    )
    assert finding.issue_ids == ["missing_primary_goods_invoice"]


def test_export_includes_ignored_issue_reason() -> None:
    """Ignored issue decisions carry the reviewer reason into export/audit output."""

    report = _validation_report(
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        status=DocumentValidationStatus.REVIEW_REQUIRED,
    )
    queue = build_review_queue(report)
    updated_queue, event = apply_review_queue_action(
        queue,
        issue_id="missing_primary_goods_invoice",
        action="ignore_issue",
        correction_id="corr-ignore-001",
        packet_id="packet-dai-044",
        reason="Duplicate supporting invoice confirms the same shipment.",
        user_id="reviewer-1",
    )

    export = build_declaration_packet_review_export(
        job_id="job-dai-044-ignored",
        shipment_id="shipment-dai-044-ignored",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(report),
        review_queue=updated_queue,
        human_correction_events=[event],
    )

    assert export.packet_readiness_status == "ready_for_declaration"
    assert export.open_review_issues == []
    assert export.human_attention_warning is None
    assert len(export.review_issue_decisions) == 1
    decision = export.review_issue_decisions[0]
    assert decision.issue_id == "missing_primary_goods_invoice"
    assert decision.status == "ignored"
    assert decision.decision_reason == "Duplicate supporting invoice confirms the same shipment."
    assert export.human_correction_events[0].new_value == {
        "status": "ignored",
        "reason": "Duplicate supporting invoice confirms the same shipment.",
    }


def test_export_includes_resolved_issue_reason() -> None:
    """Resolved issue decisions carry the reviewer reason into export/audit output."""

    report = _validation_report(
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        status=DocumentValidationStatus.REVIEW_REQUIRED,
    )
    queue = build_review_queue(report)
    updated_queue, event = apply_review_queue_action(
        queue,
        issue_id="missing_primary_goods_invoice",
        action="resolve_issue",
        correction_id="corr-resolve-001",
        packet_id="packet-dai-044",
        reason="Reviewer confirmed the primary invoice in the packet checklist.",
        user_id="reviewer-1",
    )

    export = build_declaration_packet_review_export(
        job_id="job-dai-044-resolved",
        shipment_id="shipment-dai-044-resolved",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(report),
        review_queue=updated_queue,
        human_correction_events=[event],
    )

    assert export.open_review_issues == []
    assert len(export.review_issue_decisions) == 1
    decision = export.review_issue_decisions[0]
    assert decision.issue_id == "missing_primary_goods_invoice"
    assert decision.status == "resolved"
    assert decision.decision_reason == (
        "Reviewer confirmed the primary invoice in the packet checklist."
    )
    assert export.human_correction_events[0].new_value == {
        "status": "resolved",
        "reason": "Reviewer confirmed the primary invoice in the packet checklist.",
    }


def test_export_bounds_long_review_queue_evidence_snippets() -> None:
    """Queue evidence snippets are bounded before they reach audit/export output."""

    long_snippet = "OCR " + ("synthetic invoice text " * 80)
    report = _validation_report(
        severity=DocumentValidationSeverity.BLOCKING,
        status=DocumentValidationStatus.BLOCKED,
        evidence_snippets=[long_snippet],
    )
    queue = build_review_queue(report)

    export = build_declaration_packet_review_export(
        job_id="job-dai-044-bounded-evidence",
        shipment_id="shipment-dai-044-bounded-evidence",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(report),
        review_queue=queue,
    )

    evidence = export.open_review_issues[0].evidence_snippets[0]
    assert evidence == long_snippet[:MAX_REVIEW_QUEUE_EVIDENCE_SNIPPET_CHARS].rstrip()
    assert len(evidence) <= MAX_REVIEW_QUEUE_EVIDENCE_SNIPPET_CHARS


def test_export_includes_correction_event_old_and_new_values() -> None:
    """Human correction events preserve old/new values for audit review."""

    report = DocumentValidationReport(status=DocumentValidationStatus.PASS)
    event = HumanCorrectionEvent(
        correction_id="corr-edit-001",
        packet_id="packet-dai-044",
        document_id="doc-invoice-001",
        filename="synthetic_invoice.pdf",
        field_key="country.origin_country",
        old_value="BG",
        new_value="TR",
        correction_type="edit",
        issue_id="missing_fact:country.origin_country",
        source_excerpt="Country of origin: TR",
        user_id="reviewer-1",
        created_at=FIXED_TIMESTAMP,
    )

    export = build_declaration_packet_review_export(
        job_id="job-dai-044-correction",
        shipment_id="shipment-dai-044-correction",
        generated_at=FIXED_TIMESTAMP,
        packet_summary=build_packet_review_summary(report),
        human_correction_events=[event],
    )

    assert export.packet_readiness_status == "not_checked"
    assert len(export.human_correction_events) == 1
    correction = export.human_correction_events[0]
    assert correction.correction_id == "corr-edit-001"
    assert correction.field_key == "country.origin_country"
    assert correction.old_value == "BG"
    assert correction.new_value == "TR"
    assert correction.source_excerpt == "Country of origin: TR"


def _validation_report(
    *,
    severity: DocumentValidationSeverity,
    status: DocumentValidationStatus,
    evidence_snippets: list[str] | None = None,
) -> DocumentValidationReport:
    issue = DocumentValidationIssue(
        issue_id="missing_primary_goods_invoice",
        severity=severity,
        field_key="document.primary_goods_document",
        document="synthetic_invoice.pdf",
        page_range=[1],
        message="No primary goods invoice selected.",
        evidence_snippets=evidence_snippets or ["No primary invoice marker found."],
        suggested_action="Select the primary goods invoice before export.",
    )
    return DocumentValidationReport(
        status=status,
        issues=[issue],
        blocking_issue_count=1 if severity is DocumentValidationSeverity.BLOCKING else 0,
        review_issue_count=(
            1 if severity is DocumentValidationSeverity.REVIEW_REQUIRED else 0
        ),
        can_process=severity is not DocumentValidationSeverity.BLOCKING,
        requires_primary_invoice_confirmation=True,
    )
